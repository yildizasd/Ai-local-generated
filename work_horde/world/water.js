// @ts-check
import { clamp, mix, smoothstep } from '../core/math.js';
import { simulationHooks, waterSample, worldOrigin } from '../core/state.js';
import {
  FORD_WIDTH, FORD_Z, RIVER_WATER_Y, isOnBridge, riverCenterX, riverHalfWidth, riverSlopeX,
  sampleBedHeightAndNormal,
} from './terrain.js';

// =========================================================================
// Dynamic Virtual-Pipe Shallow-Water Solver (96x96 @ 1.875 m = 180x180 m)
// Zero float-texture extension needed: packs RGBA8 with manual bilinear decode.
// =========================================================================
const WATER_N = 96, WATER_CELL = 1.875;
const WATER_CELLS = WATER_N * WATER_N;
const WATER_SPAN = WATER_N * WATER_CELL; // 180.0 m
const WATER_SNAP = WATER_CELL * 8; // 15.0 m (divides REBASE_STEP = 480 exactly)
const WATER_STEP_DT = 1 / 20;
const wTerrain = new Float32Array(WATER_CELLS);
const wDepth = new Float32Array(WATER_CELLS);
const wDepthNext = new Float32Array(WATER_CELLS);
const wFluxL = new Float32Array(WATER_CELLS);
const wFluxR = new Float32Array(WATER_CELLS);
const wFluxT = new Float32Array(WATER_CELLS);
const wFluxB = new Float32Array(WATER_CELLS);
const wVx = new Float32Array(WATER_CELLS);
const wVz = new Float32Array(WATER_CELLS);
const wFoam = new Float32Array(WATER_CELLS);
const wBaseVx = new Float32Array(WATER_CELLS);
const wBaseVz = new Float32Array(WATER_CELLS);
const wInChannel = new Uint8Array(WATER_CELLS); // 0=dry outer, 1=channel edge, 2=main channel center
const wTexBytes = new Uint8Array(WATER_CELLS * 4);
const wTmpTerrain = new Float32Array(WATER_CELLS);
const wTmpDepth = new Float32Array(WATER_CELLS);
const wTmpVx = new Float32Array(WATER_CELLS);
const wTmpVz = new Float32Array(WATER_CELLS);
const wTmpFoam = new Float32Array(WATER_CELLS);
let wWinX = -60, wWinZ = -90; // world-space min corner of solver grid
let wDirtyMinX = WATER_N, wDirtyMinZ = WATER_N, wDirtyMaxX = -1, wDirtyMaxZ = -1;
let wDirtyFull = true;
let waterSleeping = true, waterWakeTimer = 0, waterActiveCells = 0, waterCpuMs = 0;
let waterStepAccum = 0, waterSplashTick = 0;

/** Live solver diagnostics and world-space grid origin. */
export const waterState = Object.freeze({
  get sleeping() { return waterSleeping; },
  get activeCells() { return waterActiveCells; },
  get cpuMs() { return waterCpuMs; },
  get winX() { return wWinX; },
  get winZ() { return wWinZ; },
});

/** Borrow the packed RGBA8 bytes for synchronous upload. The solver owns the buffer. */
export const waterTexture = Object.freeze({
  bytes: /** @type {Readonly<typeof wTexBytes>} */ (wTexBytes),
  get dirty() { return wDirtyFull || wDirtyMaxX >= 0; },
  get full() { return wDirtyFull; },
  get minX() { return wDirtyMinX; },
  get minZ() { return wDirtyMinZ; },
  get maxX() { return wDirtyMaxX; },
  get maxZ() { return wDirtyMaxZ; },
});

export function markWaterTextureUploaded() {
  wDirtyFull = false;
  wDirtyMinX = wDirtyMinZ = WATER_N;
  wDirtyMaxX = wDirtyMaxZ = -1;
}

function markWaterTextureFull() {
  wDirtyFull = true;
  wDirtyMinX = wDirtyMinZ = 0;
  wDirtyMaxX = wDirtyMaxZ = WATER_N - 1;
}

/**
 * @param {number} wx
 * @param {number} wz
 * @param {Float32Array} out
 */
function riverBaseFlow(wx, wz, out) {
  const cx = riverCenterX(wz), sl = riverSlopeX(wz);
  const len = Math.hypot(sl, 1);
  const rDist = Math.abs(wx - cx) / len;
  const hw = riverHalfWidth(wz);
  if (rDist > hw + 2.8) { out[0] = 0; out[1] = 0; return 0; }
  const ford = Math.exp(-(((wz - FORD_Z) / FORD_WIDTH) ** 2));
  const mask = 1 - smoothstep(hw * 0.65, hw + 2.4, rDist);
  const spd = mix(1.38, 1.92, ford) * mask;
  out[0] = (sl / len) * spd;
  out[1] = (1 / len) * spd;
  return mask;
}
/**
 * @param {number} idx
 * @param {number} wx
 * @param {number} wz
 */
function precomputeWaterChannelCell(idx, wx, wz) {
  const rcx = riverCenterX(wz), sl = riverSlopeX(wz);
  const rLen = Math.hypot(sl, 1), hw = riverHalfWidth(wz);
  const rDist = Math.abs(wx - rcx) / rLen;
  if (rDist < hw + 2.6) {
    const chMask = 1 - smoothstep(hw * 0.58, hw + 1.8, rDist);
    const ford = Math.exp(-(((wz - FORD_Z) / FORD_WIDTH) ** 2));
    const baseSpd = mix(1.38, 1.92, ford) * chMask;
    wBaseVx[idx] = (sl / rLen) * baseSpd;
    wBaseVz[idx] = (1 / rLen) * baseSpd;
    wInChannel[idx] = rDist < hw * 0.72 ? 2 : 1;
  } else {
    wBaseVx[idx] = 0;
    wBaseVz[idx] = 0;
    wInChannel[idx] = 0;
  }
}
const _bf = new Float32Array(2);
/**
 * @param {number} idx
 * @param {number} ix
 * @param {number} iz
 */
function packWaterCell(idx, ix, iz) {
  const d = wDepth[idx], vx = wVx[idx], vz = wVz[idx], f = wFoam[idx];
  const r = clamp(Math.round((d * 0.25) * 255), 0, 255);
  const g = clamp(Math.round((vx * 0.0833333 + 0.5) * 255), 0, 255);
  const b = clamp(Math.round((vz * 0.0833333 + 0.5) * 255), 0, 255);
  const a = clamp(Math.round(f * 255), 0, 255);
  const o = idx * 4;
  if (wTexBytes[o] !== r || wTexBytes[o+1] !== g || wTexBytes[o+2] !== b || wTexBytes[o+3] !== a) {
    wTexBytes[o] = r; wTexBytes[o+1] = g; wTexBytes[o+2] = b; wTexBytes[o+3] = a;
    if (ix < wDirtyMinX) wDirtyMinX = ix; if (ix > wDirtyMaxX) wDirtyMaxX = ix;
    if (iz < wDirtyMinZ) wDirtyMinZ = iz; if (iz > wDirtyMaxZ) wDirtyMaxZ = iz;
  }
}
/**
 * @param {number} ix
 * @param {number} iz
 */
function initWaterCellSteady(ix, iz) {
  const idx = iz * WATER_N + ix;
  const wx = wWinX + (ix + 0.5) * WATER_CELL;
  const wz = wWinZ + (iz + 0.5) * WATER_CELL;
  const bed = sampleBedHeightAndNormal(wx - worldOrigin.originX, wz - worldOrigin.originZ);
  wTerrain[idx] = bed;
  precomputeWaterChannelCell(idx, wx, wz);
  const d = wInChannel[idx] > 0 ? Math.max(0, RIVER_WATER_Y - bed) : 0;
  wDepth[idx] = d;
  wFluxL[idx] = wFluxR[idx] = wFluxT[idx] = wFluxB[idx] = 0;
  if (d > 0.01) {
    wVx[idx] = wBaseVx[idx]; wVz[idx] = wBaseVz[idx];
  } else {
    wVx[idx] = 0; wVz[idx] = 0;
  }
  wFoam[idx] = 0;
  packWaterCell(idx, ix, iz);
}
function initWaterSolver() {
  wWinX = -60; wWinZ = -90;
  wTexBytes.fill(0);
  for (let i = 0; i < WATER_CELLS; i++) { wTexBytes[i*4+1] = 128; wTexBytes[i*4+2] = 128; }
  for (let iz = 0; iz < WATER_N; iz++) for (let ix = 0; ix < WATER_N; ix++) {
    initWaterCellSteady(ix, iz);
  }
  markWaterTextureFull();
  waterSleeping = true;
  waterWakeTimer = 0;
  waterActiveCells = 0;
  waterCpuMs = 0;
  waterStepAccum = 0;
}
/**
 * Shift the grid around a world-space focus, keeping overlapping cells through origin rebases.
 * @param {number} focusWX
 * @param {number} focusWZ
 */
function recenterWaterWindow(focusWX, focusWZ) {
  const cX = wWinX + WATER_SPAN * 0.5, cZ = wWinZ + WATER_SPAN * 0.5;
  if (Math.abs(focusWX - cX) <= 44 && Math.abs(focusWZ - cZ) <= 44) return;
  const newX = Math.floor((focusWX - WATER_SPAN * 0.5) / WATER_SNAP) * WATER_SNAP;
  const newZ = Math.floor((focusWZ - WATER_SPAN * 0.5) / WATER_SNAP) * WATER_SNAP;
  const shiftX = Math.round((newX - wWinX) / WATER_CELL);
  const shiftZ = Math.round((newZ - wWinZ) / WATER_CELL);
  if (!shiftX && !shiftZ) return;
  wTmpTerrain.set(wTerrain); wTmpDepth.set(wDepth);
  wTmpVx.set(wVx); wTmpVz.set(wVz); wTmpFoam.set(wFoam);
  wWinX = newX; wWinZ = newZ;
  for (let iz = 0; iz < WATER_N; iz++) for (let ix = 0; ix < WATER_N; ix++) {
    const ox = ix + shiftX, oz = iz + shiftZ;
    const dst = iz * WATER_N + ix;
    if (ox >= 0 && ox < WATER_N && oz >= 0 && oz < WATER_N) {
      const src = oz * WATER_N + ox;
      wTerrain[dst] = wTmpTerrain[src];
      wDepth[dst] = wTmpDepth[src];
      wVx[dst] = wTmpVx[src];
      wVz[dst] = wTmpVz[src];
      wFoam[dst] = wTmpFoam[src];
      wFluxL[dst] = wFluxR[dst] = wFluxT[dst] = wFluxB[dst] = 0;
      precomputeWaterChannelCell(dst, wWinX + (ix + 0.5) * WATER_CELL, wWinZ + (iz + 0.5) * WATER_CELL);
      packWaterCell(dst, ix, iz);
    } else {
      initWaterCellSteady(ix, iz);
    }
  }
  markWaterTextureFull();
  waterWakeTimer = Math.max(waterWakeTimer, 1.5);
  waterSleeping = false;
}
/**
 * Resample the bed after delta edits and wake the solver with the existing water volume.
 * @param {number} lx
 * @param {number} lz
 * @param {number} radius
 */
function syncWaterTerrain(lx, lz, radius) {
  const wx = lx + worldOrigin.originX, wz = lz + worldOrigin.originZ;
  const reach = radius + 3.5;
  const x0 = clamp(Math.floor((wx - reach - wWinX) / WATER_CELL), 0, WATER_N - 1);
  const x1 = clamp(Math.ceil((wx + reach - wWinX) / WATER_CELL), 0, WATER_N - 1);
  const z0 = clamp(Math.floor((wz - reach - wWinZ) / WATER_CELL), 0, WATER_N - 1);
  const z1 = clamp(Math.ceil((wz + reach - wWinZ) / WATER_CELL), 0, WATER_N - 1);
  if (x1 < x0 || z1 < z0) return;
  for (let iz = z0; iz <= z1; iz++) for (let ix = x0; ix <= x1; ix++) {
    const idx = iz * WATER_N + ix;
    const cwx = wWinX + (ix + 0.5) * WATER_CELL;
    const cwz = wWinZ + (iz + 0.5) * WATER_CELL;
    wTerrain[idx] = sampleBedHeightAndNormal(cwx - worldOrigin.originX, cwz - worldOrigin.originZ);
    if (!Number.isFinite(wDepth[idx]) || wDepth[idx] < 0) wDepth[idx] = 0;
  }
  waterSleeping = false;
  waterWakeTimer = 8.0;
}
/**
 * @param {number} wDt
 */
function stepWaterPipe(wDt) {
  const t0 = performance.now();
  const N = WATER_N;
  const accelDt = 18.5 * wDt;
  const damp = 0.945;
  const MAX_FLUX = 3.6;
  const invDtCap = 1.0 / wDt;
  // Pass 1: virtual pipe outflow fluxes with strict CFL clamp & dry-cell fast skip.
  for (let iz = 1; iz < N - 1; iz++) {
    const row = iz * N;
    for (let ix = 1; ix < N - 1; ix++) {
      const i = row + ix;
      const d = wDepth[i];
      if (d <= 0.0002) {
        if (wFluxL[i] || wFluxR[i] || wFluxT[i] || wFluxB[i]) {
          wFluxL[i] = wFluxR[i] = wFluxT[i] = wFluxB[i] = 0;
        }
        continue;
      }
      const h = wTerrain[i] + d;
      let fL = wFluxL[i] * damp + accelDt * (h - (wTerrain[i - 1] + wDepth[i - 1]));
      let fR = wFluxR[i] * damp + accelDt * (h - (wTerrain[i + 1] + wDepth[i + 1]));
      let fT = wFluxT[i] * damp + accelDt * (h - (wTerrain[i - N] + wDepth[i - N]));
      let fB = wFluxB[i] * damp + accelDt * (h - (wTerrain[i + N] + wDepth[i + N]));
      if (fL < 0) fL = 0; else if (fL > MAX_FLUX) fL = MAX_FLUX;
      if (fR < 0) fR = 0; else if (fR > MAX_FLUX) fR = MAX_FLUX;
      if (fT < 0) fT = 0; else if (fT > MAX_FLUX) fT = MAX_FLUX;
      if (fB < 0) fB = 0; else if (fB > MAX_FLUX) fB = MAX_FLUX;
      const sum = fL + fR + fT + fB;
      if (sum > d * invDtCap) {
        const k = d * invDtCap / (sum + 1e-6);
        fL *= k; fR *= k; fT *= k; fB *= k;
      }
      wFluxL[i] = fL; wFluxR[i] = fR; wFluxT[i] = fT; wFluxB[i] = fB;
    }
  }
  // Pass 2: depth update, precomputed channel flow & inline dirty byte packing.
  let maxChange = 0, maxPipeSpd = 0, activeCells = 0, splashBudget = 4;
  const replenishK = Math.min(1, 0.28 * wDt);
  waterSplashTick++;
  for (let iz = 1; iz < N - 1; iz++) {
    const row = iz * N;
    for (let ix = 1; ix < N - 1; ix++) {
      const i = row + ix;
      const oldD = wDepth[i];
      const inflow = wFluxR[i - 1] + wFluxL[i + 1] + wFluxB[i - N] + wFluxT[i + N];
      if (oldD <= 0.0001 && inflow <= 0.0001) {
        wDepthNext[i] = 0;
        continue;
      }
      const outflow = wFluxL[i] + wFluxR[i] + wFluxT[i] + wFluxB[i];
      let dNew = oldD + wDt * (inflow - outflow);
      if (dNew < 0 || dNew !== dNew) dNew = 0;
      else if (dNew > 5.5) dNew = 5.5;
      if (wInChannel[i] === 2) {
        const target = RIVER_WATER_Y - wTerrain[i];
        if (target > dNew) dNew += (target - dNew) * replenishK;
      }
      wDepthNext[i] = dNew;
      const chg = dNew > oldD ? dNew - oldD : oldD - dNew;
      if (chg > maxChange) maxChange = chg;
      const dSum = oldD + dNew;
      const invDAvg = dSum > 0.40 ? 2.0 / dSum : 5.0;
      const pipeVx = 1.1 * ((wFluxR[i - 1] - wFluxL[i]) + (wFluxR[i] - wFluxL[i + 1])) * invDAvg;
      const pipeVz = 1.1 * ((wFluxB[i - N] - wFluxT[i]) + (wFluxB[i] - wFluxT[i + N])) * invDAvg;
      const pipeSpd2 = pipeVx * pipeVx + pipeVz * pipeVz;
      const pipeSpd = pipeSpd2 > 0.0001 ? Math.sqrt(pipeSpd2) : 0;
      if (dNew > 0.025) {
        if (pipeSpd > maxPipeSpd) maxPipeSpd = pipeSpd;
        if (chg > 0.0005 || pipeSpd > 0.08) activeCells++;
      }
      let vx = 0, vz = 0, targetFoam = 0;
      if (dNew >= 0.02) {
        vx = pipeVx + wBaseVx[i];
        vz = pipeVz + wBaseVz[i];
        const s2 = vx * vx + vz * vz;
        if (s2 > 33.64) { const inv = 5.8 / Math.sqrt(s2); vx *= inv; vz *= inv; }
        targetFoam = pipeSpd * 0.52 + chg * 22.0;
        if (targetFoam > 1) targetFoam = 1;
      }
      const nvx = wVx[i] + (vx - wVx[i]) * 0.48;
      const nvz = wVz[i] + (vz - wVz[i]) * 0.48;
      const nf = wFoam[i] + (targetFoam - wFoam[i]) * 0.30;
      wVx[i] = nvx; wVz[i] = nvz; wFoam[i] = nf;
      const r = (dNew * 63.75) | 0;
      const g = ((nvx * 0.0833333 + 0.5) * 255) | 0;
      const b = ((nvz * 0.0833333 + 0.5) * 255) | 0;
      const a = (nf * 255) | 0;
      const rb = r > 255 ? 255 : r < 0 ? 0 : r;
      const gb = g > 255 ? 255 : g < 0 ? 0 : g;
      const bb = b > 255 ? 255 : b < 0 ? 0 : b;
      const ab = a > 255 ? 255 : a < 0 ? 0 : a;
      const o = i * 4;
      if (wTexBytes[o] !== rb || wTexBytes[o+1] !== gb || wTexBytes[o+2] !== bb || wTexBytes[o+3] !== ab) {
        wTexBytes[o] = rb; wTexBytes[o+1] = gb; wTexBytes[o+2] = bb; wTexBytes[o+3] = ab;
        if (ix < wDirtyMinX) wDirtyMinX = ix; if (ix > wDirtyMaxX) wDirtyMaxX = ix;
        if (iz < wDirtyMinZ) wDirtyMinZ = iz; if (iz > wDirtyMaxZ) wDirtyMaxZ = iz;
      }
      if (splashBudget > 0 && dNew > 0.03 && pipeSpd > 1.25 && ((waterSplashTick + i) % 13 === 0)) {
        const wx = wWinX + (ix + 0.5) * WATER_CELL;
        const wz = wWinZ + (iz + 0.5) * WATER_CELL;
        simulationHooks.emitGpuBurst(wx - worldOrigin.originX, wTerrain[i] + dNew + 0.06, wz - worldOrigin.originZ, 2, 3);
        splashBudget--;
      }
    }
  }
  wDepth.set(wDepthNext);
  // Boundary rows: supply steady upstream river level & allow soft downstream outflow.
  for (let ix = 0; ix < N; ix++) {
    const top = ix, bot = (N - 1) * N + ix;
    wDepth[top] = wInChannel[top] > 0 ? Math.max(0, RIVER_WATER_Y - wTerrain[top]) : 0;
    wDepth[bot] = wInChannel[bot] > 0 ? Math.max(0, RIVER_WATER_Y - wTerrain[bot]) : 0;
    wDepth[N + ix] = wDepth[top];
    wDepth[(N - 2) * N + ix] = mix(wDepth[(N - 2) * N + ix], wDepth[bot], 0.35);
    packWaterCell(top, ix, 0); packWaterCell(bot, ix, N - 1);
  }
  waterActiveCells = activeCells;
  waterWakeTimer = Math.max(0, waterWakeTimer - wDt);
  if (waterWakeTimer <= 0 && maxChange < 0.00035 && maxPipeSpd < 0.06) {
    waterSleeping = true;
    waterActiveCells = 0;
  }
  const dtMs = performance.now() - t0;
  waterCpuMs = waterCpuMs ? mix(waterCpuMs, dtMs, 0.2) : dtMs;
}
/**
 * @param {number} dt
 */
function stepWater(dt) {
  if (waterSleeping) {
    waterCpuMs *= 0.85;
    return;
  }
  waterStepAccum += dt;
  if (waterStepAccum < WATER_STEP_DT) return;
  waterStepAccum -= WATER_STEP_DT;
  if (waterStepAccum > WATER_STEP_DT) waterStepAccum = 0;
  stepWaterPipe(WATER_STEP_DT);
}
/**
 * Sample local coordinates into a reusable buffer: depth, surface Y, flow X and flow Z.
 * @param {number} px
 * @param {number} pz
 * @param {Float32Array} [out]
 */
function sampleWaterAt(px, pz, out = waterSample) {
  if (isOnBridge(px, pz)) {
    out[0] = 0; out[1] = -1e9; out[2] = 0; out[3] = 0;
    return out;
  }
  const wx = px + worldOrigin.originX, wz = pz + worldOrigin.originZ;
  const fx = (wx - wWinX) / WATER_CELL - 0.5;
  const fz = (wz - wWinZ) / WATER_CELL - 0.5;
  if (fx >= 0 && fz >= 0 && fx < WATER_N - 1 && fz < WATER_N - 1) {
    const ix = Math.floor(fx), iz = Math.floor(fz);
    const tx = fx - ix, tz = fz - iz;
    const i00 = iz * WATER_N + ix, i10 = i00 + 1, i01 = i00 + WATER_N, i11 = i01 + 1;
    const d = mix(mix(wDepth[i00], wDepth[i10], tx), mix(wDepth[i01], wDepth[i11], tx), tz);
    if (d <= 0.02) { out[0] = 0; out[1] = -1e9; out[2] = 0; out[3] = 0; return out; }
    const bed = mix(mix(wTerrain[i00], wTerrain[i10], tx), mix(wTerrain[i01], wTerrain[i11], tx), tz);
    const vx = mix(mix(wVx[i00], wVx[i10], tx), mix(wVx[i01], wVx[i11], tx), tz);
    const vz = mix(mix(wVz[i00], wVz[i10], tx), mix(wVz[i01], wVz[i11], tx), tz);
    out[0] = d; out[1] = bed + d; out[2] = vx; out[3] = vz;
    return out;
  }
  // Analytical river fallback outside solver window.
  const cx = riverCenterX(wz), sl = riverSlopeX(wz);
  const rDist = Math.abs(wx - cx) / Math.hypot(sl, 1);
  if (rDist > riverHalfWidth(wz) + 3.0) {
    out[0] = 0; out[1] = -1e9; out[2] = 0; out[3] = 0;
    return out;
  }
  const bed = sampleBedHeightAndNormal(px, pz);
  const d = Math.max(0, RIVER_WATER_Y - bed);
  if (d <= 0.02) { out[0] = 0; out[1] = -1e9; out[2] = 0; out[3] = 0; return out; }
  riverBaseFlow(wx, wz, _bf);
  out[0] = d; out[1] = RIVER_WATER_Y; out[2] = _bf[0]; out[3] = _bf[1];
  return out;
}
/**
 * @param {number} px
 * @param {number} pz
 */
function waterDepthAt(px, pz) {
  return sampleWaterAt(px, pz, waterSample)[0];
}


function getWaterStats() {
  let maxDepth = 0, nanCount = 0;
  for (let i = 0; i < WATER_CELLS; i++) {
    if (!Number.isFinite(wDepth[i])) nanCount++;
    else if (wDepth[i] > maxDepth) maxDepth = wDepth[i];
  }
  return { maxDepth, nanCount, activeCells: waterActiveCells, sleeping: waterSleeping, cpuMs: waterCpuMs };
}

export {
  WATER_N, WATER_SPAN, initWaterSolver, recenterWaterWindow, syncWaterTerrain,
  stepWater, sampleWaterAt, waterDepthAt, getWaterStats,
};
