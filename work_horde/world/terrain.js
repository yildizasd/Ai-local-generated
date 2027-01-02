// @ts-check
import {
  BRIDGE_SEGS, DELTA_CELL, TERRAIN_CELL, TERRAIN_RADIUS,
} from '../config/constants.js';
import { clamp, mix, smoothstep } from '../core/math.js';
import { bridgeSegIntact, worldOrigin } from '../core/state.js';
import { deltaAtWorldCell, hasDeltaAtWorld } from './deltaChunks.js';

// Analytical river, shallow ford, and modular stone arch bridge (world coordinates).
const RIVER_WATER_Y = -0.55;
const FORD_Z = 22.0, FORD_WIDTH = 8.5;
const BRIDGE_Z = -18.0;
/**
 * @param {number} wz
 */
function riverCenterX(wz) {
  return 23.5 + 8.5 * Math.sin(wz * 0.036 + 0.45) + 3.8 * Math.sin(wz * 0.081 - 0.7);
}
/**
 * @param {number} wz
 */
function riverSlopeX(wz) {
  return 8.5 * 0.036 * Math.cos(wz * 0.036 + 0.45) + 3.8 * 0.081 * Math.cos(wz * 0.081 - 0.7);
}
/**
 * @param {number} wz
 */
function riverHalfWidth(wz) {
  return 5.4 + 1.15 * Math.sin(wz * 0.055 + 1.1);
}
const BRIDGE_X = riverCenterX(BRIDGE_Z);
const BRIDGE_SLOPE = riverSlopeX(BRIDGE_Z);
const BRIDGE_LEN = Math.hypot(BRIDGE_SLOPE, 1);
const BRIDGE_TX = BRIDGE_SLOPE / BRIDGE_LEN, BRIDGE_TZ = 1 / BRIDGE_LEN;
const BRIDGE_UX = BRIDGE_TZ, BRIDGE_UZ = -BRIDGE_TX;
const BRIDGE_HALF_SPAN = 9.0, BRIDGE_HALF_WIDTH = 3.4;
const BRIDGE_CROWN_Y = RIVER_WATER_Y + 0.92, BRIDGE_ARCH_DROP = 0.78;
const BRIDGE_YAW = Math.atan2(BRIDGE_UX, BRIDGE_UZ);
const BRIDGE_SEG_LEN = (BRIDGE_HALF_SPAN * 2) / BRIDGE_SEGS;
const BRIDGE_SEG_MAX_HP = 135, BRIDGE_LINTEL_MAX_HP = 175;

/**
 * @param {number} px
 * @param {number} pz
 */
function bridgeDeckHeight(px, pz) {
  const wx = px + worldOrigin.originX, wz = pz + worldOrigin.originZ;
  const dx = wx - BRIDGE_X, dz = wz - BRIDGE_Z;
  const u = dx * BRIDGE_UX + dz * BRIDGE_UZ;
  if (Math.abs(u) > BRIDGE_HALF_SPAN) return -1e9;
  const v = dx * BRIDGE_TX + dz * BRIDGE_TZ;
  if (Math.abs(v) > BRIDGE_HALF_WIDTH) return -1e9;
  const seg = clamp(Math.floor((u + BRIDGE_HALF_SPAN) / BRIDGE_SEG_LEN), 0, BRIDGE_SEGS - 1);
  if (!bridgeSegIntact[seg]) return -1e9;
  const t = u / BRIDGE_HALF_SPAN;
  return BRIDGE_CROWN_Y - BRIDGE_ARCH_DROP * t * t;
}
/**
 * @param {number} px
 * @param {number} pz
 */
function isOnBridge(px, pz) {
  return bridgeDeckHeight(px, pz) > RIVER_WATER_Y - 0.05;
}
/**
 * @param {number} wx
 * @param {number} wz
 */
function isOnBridgeWorld(wx, wz) {
  const dx = wx - BRIDGE_X, dz = wz - BRIDGE_Z;
  const u = dx * BRIDGE_UX + dz * BRIDGE_UZ;
  const v = dx * BRIDGE_TX + dz * BRIDGE_TZ;
  return Math.abs(u) <= BRIDGE_HALF_SPAN && Math.abs(v) <= BRIDGE_HALF_WIDTH;
}

// Smooth unbounded moor height in world coordinates (identical feel in central arena, bounded outer hills).
/**
 * @param {number} wx
 * @param {number} wz
 */
function moorHeight(wx, wz) {
  const edgeRaw = Math.max(0, Math.hypot(wx * 0.9, wz) - 50);
  const edge = 48 * Math.tanh(edgeRaw / 48);
  const hBase = 1.18*Math.sin(wx*.059+wz*.038)+.89*Math.sin(wz*.101-wx*.048)
    +.44*Math.sin(wx*.17+wz*.106)+.21*Math.cos(wz*.21-wx*.18)
    +edge*.039*(1+.62*Math.sin(wx*.085-wz*.063));
  const cx = riverCenterX(wz), sl = riverSlopeX(wz);
  const rDist = Math.abs(wx - cx) / Math.hypot(sl, 1);
  const hw = riverHalfWidth(wz);
  const shelfWeight = 1 - smoothstep(hw + 2.2, hw + 12.5, rDist);
  const bankTarget = RIVER_WATER_Y + 0.98 + 0.28 * Math.sin(wz * 0.07 + wx * 0.05);
  const withBank = mix(hBase, Math.max(bankTarget, hBase * 0.35 + bankTarget * 0.65), shelfWeight);
  const keepDry = (1 - smoothstep(hw + 9.0, hw + 16.5, rDist)) * smoothstep(hw * 0.86, hw * 1.12, rDist);
  const safeBank = mix(withBank, Math.max(withBank, RIVER_WATER_Y + 0.40), keepDry);
  const channelWeight = 1 - smoothstep(hw * 0.42, hw * 1.12, rDist);
  const ford = Math.exp(-(((wz - FORD_Z) / FORD_WIDTH) ** 2));
  const bedDepth = mix(1.52, 0.24, ford);
  const bedY = RIVER_WATER_Y - bedDepth + 0.09 * Math.sin(wx * 0.45 + wz * 0.32);
  return mix(safeBank, bedY, channelWeight);
}
const TERRAIN_SIDE = TERRAIN_RADIUS*2/TERRAIN_CELL+1;
const terrainHeights = new Float32Array(TERRAIN_SIDE*TERRAIN_SIDE);
for (let iz=0; iz<TERRAIN_SIDE; iz++) for (let ix=0; ix<TERRAIN_SIDE; ix++) {
  terrainHeights[iz*TERRAIN_SIDE+ix] = moorHeight(ix*TERRAIN_CELL-TERRAIN_RADIUS,iz*TERRAIN_CELL-TERRAIN_RADIUS);
}

/**
 * @param {number} px
 * @param {number} pz
 * @param {Float32Array | null} normal
 */
function sampleBedHeightAndNormal(px, pz, normal = null) {
  const wx = px + worldOrigin.originX, wz = pz + worldOrigin.originZ;
  const gx = (wx + TERRAIN_RADIUS) / TERRAIN_CELL, gz = (wz + TERRAIN_RADIUS) / TERRAIN_CELL;
  const ix = Math.floor(gx), iz = Math.floor(gz), u = gx - ix, v = gz - iz;
  const bx = ix * TERRAIN_CELL - TERRAIN_RADIUS, bz = iz * TERRAIN_CELL - TERRAIN_RADIUS;
  const index = iz * TERRAIN_SIDE + ix;
  const cached = ix >= 0 && iz >= 0 && ix < TERRAIN_SIDE - 1 && iz < TERRAIN_SIDE - 1;
  const e = cached ? terrainHeights[index + 1] : moorHeight(bx + TERRAIN_CELL, bz);
  const n = cached ? terrainHeights[index + TERRAIN_SIDE] : moorHeight(bx, bz + TERRAIN_CELL);
  const first = u + v <= 1;
  const corner = first ? (cached ? terrainHeights[index] : moorHeight(bx, bz)) :
    (cached ? terrainHeights[index + TERRAIN_SIDE + 1] : moorHeight(bx + TERRAIN_CELL, bz + TERRAIN_CELL));
  let height = first ? corner + (e - corner) * u + (n - corner) * v : corner + (n - corner) * (1 - u) + (e - corner) * (1 - v);
  let dx = (first ? e - corner : corner - n) / TERRAIN_CELL;
  let dz = (first ? n - corner : corner - e) / TERRAIN_CELL;
  if (hasDeltaAtWorld(wx, wz)) {
    const fx = wx / DELTA_CELL, fz = wz / DELTA_CELL;
    const ax = Math.floor(fx), az = Math.floor(fz), sx = fx - ax, sz = fz - az;
    const a = deltaAtWorldCell(ax, az), b = deltaAtWorldCell(ax + 1, az);
    const c = deltaAtWorldCell(ax, az + 1), d = deltaAtWorldCell(ax + 1, az + 1);
    height += mix(mix(a, b, sx), mix(c, d, sx), sz);
    dx += mix(b - a, d - c, sz) / DELTA_CELL;
    dz += mix(c - a, d - b, sx) / DELTA_CELL;
  }
  if (normal) {
    const scale = 1 / Math.hypot(dx, 1, dz);
    normal[0] = height;
    normal[1] = -dx * scale;
    normal[2] = scale;
    normal[3] = -dz * scale;
  }
  return height;
}
/**
 * @param {number} px
 * @param {number} pz
 * @param {Float32Array | null} normal
 */
function sampleTerrainHeightAndNormal(px, pz, normal = null) {
  const bedH = sampleBedHeightAndNormal(px, pz, normal);
  const deckH = bridgeDeckHeight(px, pz);
  if (deckH > bedH) {
    if (normal) {
      const u = (px + worldOrigin.originX - BRIDGE_X) * BRIDGE_UX + (pz + worldOrigin.originZ - BRIDGE_Z) * BRIDGE_UZ;
      const dhdu = (-2 * BRIDGE_ARCH_DROP * u) / (BRIDGE_HALF_SPAN * BRIDGE_HALF_SPAN);
      const dx = dhdu * BRIDGE_UX, dz = dhdu * BRIDGE_UZ;
      const scale = 1 / Math.hypot(dx, 1, dz);
      normal[0] = deckH; normal[1] = -dx * scale; normal[2] = scale; normal[3] = -dz * scale;
    }
    return deckH;
  }
  return bedH;
}

// Reused ground normal and collision result for unit bodies and debris.
const groundSample = new Float32Array(4);
const contactVelocity = new Float32Array(3);

/**
 * @param {number} vx
 * @param {number} vy
 * @param {number} vz
 * @param {number} bounce
 * @param {number} friction
 * @param {number} threshold
 */
function resolveGroundVelocity(vx, vy, vz, bounce, friction, threshold) {
  const nx=groundSample[1], ny=groundSample[2], nz=groundSample[3];
  const approach=vx*nx+vy*ny+vz*nz;
  if (approach<0) {
    const tx=vx-nx*approach, ty=vy-ny*approach, tz=vz-nz*approach;
    const speed=Math.hypot(tx,ty,tz), steep=Math.hypot(nx,nz);
    const drag=friction*(1-smoothstep(.26,.54,steep)*.83);
    const keep=Math.max(0,1-drag*-approach/Math.max(.001,speed));
    const rebound=approach < -threshold ? -approach*bounce : 0;
    vx=tx*keep+nx*rebound; vy=ty*keep+ny*rebound; vz=tz*keep+nz*rebound;
  }
  contactVelocity[0]=vx; contactVelocity[1]=vy; contactVelocity[2]=vz;
  return approach;
}

export {
  groundSample, contactVelocity, resolveGroundVelocity,
  RIVER_WATER_Y, FORD_Z, FORD_WIDTH, BRIDGE_Z, riverCenterX, riverSlopeX, riverHalfWidth,
  BRIDGE_X, BRIDGE_TX, BRIDGE_TZ, BRIDGE_UX, BRIDGE_UZ, BRIDGE_HALF_SPAN, BRIDGE_HALF_WIDTH,
  BRIDGE_CROWN_Y, BRIDGE_ARCH_DROP, BRIDGE_YAW, BRIDGE_SEG_LEN, BRIDGE_SEG_MAX_HP,
  BRIDGE_LINTEL_MAX_HP, bridgeDeckHeight, isOnBridge, isOnBridgeWorld, moorHeight,
  sampleBedHeightAndNormal, sampleTerrainHeightAndNormal,
};
