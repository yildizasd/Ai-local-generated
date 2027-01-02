// @ts-check
import {
  BRIDGE_SEGS, TAU, SFX_STONE_BREAK, SFX_WOOD_CRACK, DELTA_CELL, SFX_WATER_SPLASH, STREAM_CHUNK,
  PORTAL_CAP,
} from '../config/constants.js';
import { clamp, smoothstep, distance2 } from '../core/math.js';
import { worldOrigin, simulationHooks, bridgeSegIntact, player, playerMotion } from '../core/state.js';
import { unitPool, active, x, z, wakeBody, vy } from '../sim/units.js';
import {
  DEBRIS_STONE_SLAB, DEBRIS_STONE_BLOCK, spawnDebrisPiece, DEBRIS_TWIG, DEBRIS_WOOD_LOG,
} from './debris.js';
import { deltaAtWorldCell, writeDeltaWorld } from './deltaChunks.js';
import {
  BRIDGE_SEG_MAX_HP, BRIDGE_X, BRIDGE_UX, BRIDGE_TX, BRIDGE_Z, BRIDGE_UZ, BRIDGE_TZ, riverCenterX,
  riverHalfWidth, BRIDGE_CROWN_Y, BRIDGE_HALF_SPAN, BRIDGE_SEG_LEN, BRIDGE_ARCH_DROP,
  sampleBedHeightAndNormal, BRIDGE_HALF_WIDTH, moorHeight, RIVER_WATER_Y, BRIDGE_YAW, FORD_Z,
  isOnBridgeWorld,
} from './terrain.js';

// Static collision and the destructible prop pool share the same obstacle indices.

const bridgeSegHp = new Float32Array(BRIDGE_SEGS);
bridgeSegHp.fill(BRIDGE_SEG_MAX_HP);
const bridgeSegJiggle = new Float32Array(8);
const bridgeSegObsStart = new Int16Array(BRIDGE_SEGS);
const bridgeSegObsCount = new Uint8Array(BRIDGE_SEGS);
const bridgeMask = new Float32Array(8);
bridgeMask.fill(1);

let bridgeLintelIntact = 1;

/** @type {[number, number][]} */
const PIER_POSITIONS = [];
for (const su of [-4.2, 4.2]) {
  for (const sv of [-2.4, 2.4]) {
    PIER_POSITIONS.push([
      BRIDGE_X + BRIDGE_UX * su + BRIDGE_TX * sv,
      BRIDGE_Z + BRIDGE_UZ * su + BRIDGE_TZ * sv
    ]);
  }
}

// Static obstacle spatial hash with active flag and prop link (for instant destruction unlock).
const OBS_CAP = 2048, OBS_TREE = 0, OBS_RUIN = 1, OBS_BRIDGE_CURB = 2;
const OBS_CELL = 4, OBS_HASH_SIZE = 4096;
const obsX = new Float32Array(OBS_CAP), obsZ = new Float32Array(OBS_CAP);
const obsR = new Float32Array(OBS_CAP), obsTopY = new Float32Array(OBS_CAP);
const obsKind = new Uint8Array(OBS_CAP), obsActive = new Uint8Array(OBS_CAP);
const obsPropIdx = new Int16Array(OBS_CAP);
const obsHeads = new Int16Array(OBS_HASH_SIZE), obsStamp = new Uint32Array(OBS_HASH_SIZE);
const obsNext = new Int16Array(OBS_CAP);
const obsFree = new Int16Array(OBS_CAP);

let obsStampNow = 1, obsCount = 0, obsFreeCount = 0, obsNeedsRebuild = false;

/**
 * @param {number} cx
 * @param {number} cz
 */
const obsHash = (cx, cz) => (Math.imul(cx, 73856093) ^ Math.imul(cz, 19349663)) & (OBS_HASH_SIZE - 1);
function rebuildObstacleHash() {
  if (++obsStampNow === 0) { obsStamp.fill(0); obsStampNow = 1; }
  for (let id = 0; id < obsCount; id++) {
    if (!obsActive[id]) continue;
    const bucket = obsHash(Math.floor(obsX[id] / OBS_CELL), Math.floor(obsZ[id] / OBS_CELL));
    obsNext[id] = obsStamp[bucket] === obsStampNow ? obsHeads[bucket] : -1;
    obsHeads[bucket] = id;
    obsStamp[bucket] = obsStampNow;
  }
  obsNeedsRebuild = false;
}
/**
 * @param {number} px
 * @param {number} pz
 * @param {number} radius
 * @param {number} topY
 * @param {number} type
 * @param {number} [propIdx]
 */
function addObstacle(px, pz, radius, topY, type, propIdx = -1) {
  let id;
  if (obsFreeCount > 0) {
    if (obsNeedsRebuild) rebuildObstacleHash();
    id = obsFree[--obsFreeCount];
  } else if (obsCount < OBS_CAP) id = obsCount++;
  else return -1;
  obsX[id] = px; obsZ[id] = pz; obsR[id] = radius; obsTopY[id] = topY;
  obsKind[id] = type; obsActive[id] = 1; obsPropIdx[id] = propIdx;
  const bucket = obsHash(Math.floor(px / OBS_CELL), Math.floor(pz / OBS_CELL));
  obsNext[id] = obsStamp[bucket] === obsStampNow ? obsHeads[bucket] : -1;
  obsHeads[bucket] = id;
  obsStamp[bucket] = obsStampNow;
  return id;
}
/**
 * @param {number} id
 */
function deactivateObstacle(id) {
  if (id < 0 || id >= obsCount || !obsActive[id]) return;
  obsActive[id] = 0;
  obsFree[obsFreeCount++] = id;
  obsNeedsRebuild = true;
}
function resetObstacles() {
  if (++obsStampNow === 0) { obsStamp.fill(0); obsStampNow = 1; }
  obsActive.fill(0);
  obsCount = 0;
  obsFreeCount = 0;
  obsNeedsRebuild = false;
}
/**
 * @param {number} gx
 * @param {number} gz
 */
function obsHeadAt(gx, gz) {
  const b = obsHash(gx, gz);
  return obsStamp[b] === obsStampNow ? obsHeads[b] : -1;
}
const safePos = new Float32Array(2);
const slideOut = new Float32Array(4);
/**
 * @param {number} px
 * @param {number} pz
 * @param {number} radius
 * @param {number} vxVal
 * @param {number} vzVal
 * @param {number} [goalDx]
 * @param {number} [goalDz]
 * @param {Float32Array} [out]
 */
function resolveStaticCollision(px, pz, radius, vxVal, vzVal, goalDx = 0, goalDz = 0, out = slideOut) {
  let xNow = px, zNow = pz, vxn = vxVal, vzn = vzVal;
  if (obsCount) {
    const cx0 = Math.floor((xNow - radius - 2.6) / OBS_CELL), cx1 = Math.floor((xNow + radius + 2.6) / OBS_CELL);
    const cz0 = Math.floor((zNow - radius - 2.6) / OBS_CELL), cz1 = Math.floor((zNow + radius + 2.6) / OBS_CELL);
    for (let gz = cz0; gz <= cz1; gz++) for (let gx = cx0; gx <= cx1; gx++) {
      for (let oid = obsHeadAt(gx, gz); oid !== -1; oid = obsNext[oid]) {
        if (!obsActive[oid]) continue;
        const ox = obsX[oid], oz = obsZ[oid], minR = obsR[oid] + radius;
        const dx = xNow - ox, dz = zNow - oz, d2 = dx * dx + dz * dz;
        if (d2 >= minR * minR) continue;
        const d = Math.sqrt(d2);
        let nx, nz;
        if (d > 0.001) { nx = dx / d; nz = dz / d; }
        else { nx = 1; nz = 0; }
        const overlap = minR - d;
        xNow += nx * overlap;
        zNow += nz * overlap;
        const vn = vxn * nx + vzn * nz;
        if (vn < 0) {
          vxn -= nx * vn;
          vzn -= nz * vn;
        }
        const gLen = Math.hypot(goalDx, goalDz);
        if (gLen > 0.05) {
          const tx = -nz, tz = nx;
          const proj = (goalDx * tx + goalDz * tz) / gLen;
          const slide = Math.sign(proj || 1) * Math.min(2.2, Math.abs(proj) * 1.4 + 0.35);
          vxn += tx * slide;
          vzn += tz * slide;
        }
      }
    }
  }
  out[0] = xNow; out[1] = zNow; out[2] = vxn; out[3] = vzn;
  return out;
}
/**
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {number} radius
 */
function hitStaticProp(px, py, pz, radius) {
  if (!obsCount) return -1;
  const cx0 = Math.floor((px - radius - 2.6) / OBS_CELL), cx1 = Math.floor((px + radius + 2.6) / OBS_CELL);
  const cz0 = Math.floor((pz - radius - 2.6) / OBS_CELL), cz1 = Math.floor((pz + radius + 2.6) / OBS_CELL);
  for (let gz = cz0; gz <= cz1; gz++) for (let gx = cx0; gx <= cx1; gx++) {
    for (let oid = obsHeadAt(gx, gz); oid !== -1; oid = obsNext[oid]) {
      if (!obsActive[oid]) continue;
      if (py > obsTopY[oid] + radius) continue;
      const dx = px - obsX[oid], dz = pz - obsZ[oid], r = obsR[oid] + radius;
      if (dx * dx + dz * dz <= r * r) return obsPropIdx[oid] >= 0 ? obsPropIdx[oid] : 99999;
    }
  }
  return -1;
}
/**
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {number} radius
 */
function hitStaticRuin(px, py, pz, radius) {
  if (!obsCount) return false;
  const cx0 = Math.floor((px - radius - 2.6) / OBS_CELL), cx1 = Math.floor((px + radius + 2.6) / OBS_CELL);
  const cz0 = Math.floor((pz - radius - 2.6) / OBS_CELL), cz1 = Math.floor((pz + radius + 2.6) / OBS_CELL);
  for (let gz = cz0; gz <= cz1; gz++) for (let gx = cx0; gx <= cx1; gx++) {
    for (let oid = obsHeadAt(gx, gz); oid !== -1; oid = obsNext[oid]) {
      if (!obsActive[oid] || obsKind[oid] === OBS_TREE) continue;
      if (py > obsTopY[oid] + radius) continue;
      const dx = px - obsX[oid], dz = pz - obsZ[oid], r = obsR[oid] + radius;
      if (dx * dx + dz * dz <= r * r) return true;
    }
  }
  return false;
}
/**
 * @param {number} px
 * @param {number} pz
 * @param {number} [clearance]
 * @param {Float32Array} [out]
 */
function ensureSafeSpot(px, pz, clearance = 2.6, out = safePos) {
  let sx = px, sz = pz;
  for (let iter = 0; iter < 5; iter++) {
    const wz = sz + worldOrigin.originZ;
    if (simulationHooks.waterDepthAt(sx, sz) > 0.35) {
      const rcx = riverCenterX(wz) - worldOrigin.originX;
      const side = sx >= rcx ? 1 : -1;
      sx = rcx + side * (riverHalfWidth(wz) + clearance + 1.8);
    }
    if (obsCount) {
      const cx0 = Math.floor((sx - clearance - 3) / OBS_CELL), cx1 = Math.floor((sx + clearance + 3) / OBS_CELL);
      const cz0 = Math.floor((sz - clearance - 3) / OBS_CELL), cz1 = Math.floor((sz + clearance + 3) / OBS_CELL);
      let pushed = false;
      for (let gz = cz0; gz <= cz1; gz++) for (let gx = cx0; gx <= cx1; gx++) {
        for (let oid = obsHeadAt(gx, gz); oid !== -1; oid = obsNext[oid]) {
          if (!obsActive[oid]) continue;
          const minR = obsR[oid] + clearance;
          const dx = sx - obsX[oid], dz = sz - obsZ[oid], d2 = dx * dx + dz * dz;
          if (d2 >= minR * minR) continue;
          const d = Math.sqrt(d2);
          const nx = d > 0.001 ? dx / d : 1, nz = d > 0.001 ? dz / d : 0;
          sx += nx * (minR - d + 0.15);
          sz += nz * (minR - d + 0.15);
          pushed = true;
        }
      }
      if (!pushed && simulationHooks.waterDepthAt(sx, sz) <= 0.35) break;
    } else if (simulationHooks.waterDepthAt(sx, sz) <= 0.35) break;
  }
  out[0] = sx; out[1] = sz;
  return out;
}

// SoA Destructible Prop Pool + Deterministic Outer-Chunk Streaming
// =========================================================================
const PROP_CAP = 1536;
const PROP_PINE = 0, PROP_OAK = 1, PROP_BUSH = 2, PROP_PILLAR = 3, PROP_WALL = 4, PROP_MONOLITH = 5, PROP_STUMP = 6, PROP_TREE_LOD = 7;
const MAT_WOOD = 0, MAT_STONE = 1, MAT_BUSH = 2;
const P_INTACT = 0, P_FALLING = 1, P_DESTROYED = 2, P_STUMP = 3;
const CENTRAL_CHUNK_KEY = -999999999;

const propId = new Float64Array(PROP_CAP);
const propType = new Uint8Array(PROP_CAP); propType.fill(255);
const propMat = new Uint8Array(PROP_CAP);
const propState = new Uint8Array(PROP_CAP);
const propX = new Float32Array(PROP_CAP), propY = new Float32Array(PROP_CAP), propZ = new Float32Array(PROP_CAP);
const propScaleXZ = new Float32Array(PROP_CAP), propScaleY = new Float32Array(PROP_CAP);
const propYaw = new Float32Array(PROP_CAP), propSeed = new Float32Array(PROP_CAP);
const propHp = new Float32Array(PROP_CAP), propMaxHp = new Float32Array(PROP_CAP);
const propFallAngle = new Float32Array(PROP_CAP), propFallAngVel = new Float32Array(PROP_CAP);
const propFallDirX = new Float32Array(PROP_CAP), propFallDirZ = new Float32Array(PROP_CAP);
const propHitJiggle = new Float32Array(PROP_CAP);
const propObsCount = new Uint8Array(PROP_CAP);
const propObsList = new Int16Array(PROP_CAP * 6);
const propChunkKey = new Int32Array(PROP_CAP);
const propFree = new Int16Array(PROP_CAP);

const propStats = {
  count: 0, falling: 0, trees: 0, ruins: 0, bushes: 0,
  destroyedTrees: 0, destroyedBridgeSegments: 0, destroyedStone: 0,
};
let propFreeCount = 0;

const fallingProps = new Uint16Array(128);

/** @type {Set<number>} */
const destroyedPropIds = new Set();
/** @type {Set<number>} */
const stumpPropIds = new Set();
/** @type {Map<number, number[]>} */
const loadedChunks = new Map();
let lastStreamCX = 999999, lastStreamCZ = 999999;
const centralGatePillarIdx = [-1, -1];

/**
 * @param {number} cx
 * @param {number} cz
 */
function propHashKey(cx, cz) {
  return (cx + 16384) * 32768 + (cz + 16384);
}
/**
 * @param {number} id
 * @param {number} type
 * @param {number} mat
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {number} sXZ
 * @param {number} sY
 * @param {number} yawAng
 * @param {number} seed
 * @param {number} maxHp
 * @param {number} chunkKey
 */
function allocProp(id, type, mat, px, py, pz, sXZ, sY, yawAng, seed, maxHp, chunkKey) {
  let idx;
  if (propFreeCount > 0) idx = propFree[--propFreeCount];
  else if (propStats.count < PROP_CAP) idx = propStats.count++;
  else return -1;
  propId[idx] = id; propType[idx] = type; propMat[idx] = mat;
  propX[idx] = px; propY[idx] = py; propZ[idx] = pz;
  propScaleXZ[idx] = sXZ; propScaleY[idx] = sY; propYaw[idx] = yawAng; propSeed[idx] = seed;
  propMaxHp[idx] = maxHp; propHp[idx] = maxHp;
  propFallAngle[idx] = 0; propFallAngVel[idx] = 0;
  propFallDirX[idx] = 1; propFallDirZ[idx] = 0; propHitJiggle[idx] = 0;
  propObsCount[idx] = 0; propChunkKey[idx] = chunkKey;
  if (destroyedPropIds.has(id)) propState[idx] = P_DESTROYED;
  else if (stumpPropIds.has(id)) propState[idx] = P_STUMP;
  else propState[idx] = P_INTACT;
  return idx;
}
/**
 * @param {number} idx
 * @param {number} oid
 */
function attachPropObs(idx, oid) {
  if (oid < 0 || propObsCount[idx] >= 6) return;
  propObsList[idx * 6 + propObsCount[idx]++] = oid;
}
/**
 * @param {number} idx
 */
function clearPropObs(idx) {
  const n = propObsCount[idx];
  for (let k = 0; k < n; k++) deactivateObstacle(propObsList[idx * 6 + k]);
  propObsCount[idx] = 0;
}
/**
 * @param {number} idx
 */
function freeProp(idx) {
  clearPropObs(idx);
  propType[idx] = 255;
  propFree[propFreeCount++] = idx;
}

/**
 * @param {number} idx
 * @param {number} hitX
 * @param {number} hitZ
 * @param {number} power
 */
function shatterRuinProp(idx, hitX, hitZ, power) {
  const px = propX[idx], py = propY[idx], pz = propZ[idx];
  const type = propType[idx], sXZ = propScaleXZ[idx], sY = propScaleY[idx];
  propState[idx] = P_DESTROYED;
  destroyedPropIds.add(propId[idx]);
  clearPropObs(idx);
  propStats.destroyedStone++;
  const pieces = type === PROP_WALL ? 22 : type === PROP_PILLAR ? 16 : 10;
  const hTop = type === PROP_WALL ? 2.6 * sY : type === PROP_PILLAR ? 4.1 * sY : 2.5 * sY;
  for (let j = 0; j < pieces; j++) {
    const a = (j + Math.random()) * TAU / pieces;
    const dx = px - hitX, dz = pz - hitZ, dl = Math.hypot(dx, dz) || 1;
    const spd = (1.6 + Math.random() * 4.4) * clamp(power / 350, 0.7, 2.0);
    const sx = px + Math.cos(a) * (0.4 + Math.random() * 0.9) * sXZ;
    const sz = pz + Math.sin(a) * (0.4 + Math.random() * 0.9) * sXZ;
    const sy = py + 0.4 + Math.random() * hTop;
    const mat = j % 3 === 0 ? DEBRIS_STONE_SLAB : DEBRIS_STONE_BLOCK;
    spawnDebrisPiece(sx, sy, sz,
      Math.cos(a) * spd * 0.65 + (dx / dl) * spd * 0.55,
      2.2 + Math.random() * 4.8,
      Math.sin(a) * spd * 0.65 + (dz / dl) * spd * 0.55,
      mat, 0.28 + Math.random() * 0.34, 8.5 + Math.random() * 3.5);
  }
  simulationHooks.emitGpuBurst(px, py + 1.5 * sY, pz, 16, 4);
  simulationHooks.shakeAt(px, pz, 0.14, 14);
  simulationHooks.playSfx(SFX_STONE_BREAK, px, pz);
  if (bridgeLintelIntact && (idx === centralGatePillarIdx[0] || idx === centralGatePillarIdx[1])) {
    bridgeLintelIntact = 0;
    bridgeMask[6] = 0;
    propStats.destroyedStone++;
    const gX = (BRIDGE_X + BRIDGE_UX * -10.5) - worldOrigin.originX;
    const gZ = (BRIDGE_Z + BRIDGE_UZ * -10.5) - worldOrigin.originZ;
    simulationHooks.emitGpuBurst(gX, BRIDGE_CROWN_Y + 4.3, gZ, 16, 4);
    for (let j = 0; j < 14; j++) {
      spawnDebrisPiece(gX + (Math.random()-0.5)*6, BRIDGE_CROWN_Y + 4.2, gZ + (Math.random()-0.5)*2,
        (Math.random()-0.5)*4, 1+Math.random()*3, (Math.random()-0.5)*4,
        j%2 ? DEBRIS_STONE_SLAB : DEBRIS_STONE_BLOCK, 0.38+Math.random()*0.28, 9.0);
    }
  }
}

/**
 * @param {number} idx
 * @param {number} hitX
 * @param {number} hitZ
 * @param {number} power
 */
function shatterBushProp(idx, hitX, hitZ, power) {
  const px = propX[idx], py = propY[idx], pz = propZ[idx];
  propState[idx] = P_DESTROYED;
  destroyedPropIds.add(propId[idx]);
  propStats.destroyedTrees++;
  for (let j = 0; j < 6; j++) {
    const a = Math.random() * TAU, spd = 1.5 + Math.random() * 3.2;
    spawnDebrisPiece(px, py + 0.55, pz, Math.cos(a)*spd, 2.0+Math.random()*2.5, Math.sin(a)*spd, DEBRIS_TWIG, 0.25+Math.random()*0.2, 5.5);
  }
  simulationHooks.emitGpuBurst(px, py + 0.7, pz, 12, 6);
}

/**
 * @param {number} idx
 * @param {number} amount
 * @param {number} hitX
 * @param {number} hitZ
 * @param {number} [power]
 */
function damagePropByIdx(idx, amount, hitX, hitZ, power = 320) {
  if (idx < 0 || idx >= propStats.count || propType[idx] === 255 || propState[idx] !== P_INTACT) return;
  propHp[idx] -= amount;
  propHitJiggle[idx] = 1.0;
  if (propHp[idx] > 0) return;
  const mat = propMat[idx];
  if (mat === MAT_BUSH) {
    shatterBushProp(idx, hitX, hitZ, power);
  } else if (mat === MAT_STONE) {
    shatterRuinProp(idx, hitX, hitZ, power);
  } else {
    propState[idx] = P_FALLING;
    stumpPropIds.add(propId[idx]);
    clearPropObs(idx);
    const dx = propX[idx] - hitX, dz = propZ[idx] - hitZ;
    const len = Math.hypot(dx, dz) || 1;
    propFallDirX[idx] = dx / len;
    propFallDirZ[idx] = dz / len;
    propFallAngle[idx] = 0.08;
    propFallAngVel[idx] = 0.75 + Math.random() * 0.45;
    fallingProps[propStats.falling++] = idx;
    simulationHooks.playSfx(SFX_WOOD_CRACK, propX[idx], propZ[idx]);
    simulationHooks.emitGpuBurst(propX[idx], propY[idx] + 1.1, propZ[idx], 8, 6);
  }
}

/**
 * @param {number} px
 * @param {number} pz
 * @param {number} radius
 * @param {number} baseDmg
 * @param {number} power
 */
function damagePropsInRadius(px, pz, radius, baseDmg, power) {
  const r2 = radius * radius;
  for (let i = 0; i < propStats.count; i++) {
    if (propType[i] === 255 || propState[i] !== P_INTACT) continue;
    const dx = propX[i] - px, dz = propZ[i] - pz;
    const d2 = dx * dx + dz * dz;
    if (d2 > r2) continue;
    const d = Math.sqrt(d2);
    const falloff = 1 - smoothstep(radius * 0.2, radius, d) * 0.72;
    damagePropByIdx(i, baseDmg * falloff, px, pz, power);
  }
}

/**
 * @param {number} seg
 * @param {number} amount
 * @param {number} hitX
 * @param {number} hitZ
 */
function damageBridgeSegment(seg, amount, hitX, hitZ) {
  if (seg < 0 || seg >= BRIDGE_SEGS || !bridgeSegIntact[seg]) return;
  bridgeSegHp[seg] -= amount;
  bridgeSegJiggle[seg] = 1.0;
  if (bridgeSegHp[seg] > 0) return;
  bridgeSegIntact[seg] = 0;
  bridgeMask[seg] = 0;
  propStats.destroyedBridgeSegments++;
  const uCenter = -BRIDGE_HALF_SPAN + (seg + 0.5) * BRIDGE_SEG_LEN;
  const cx = BRIDGE_X + BRIDGE_UX * uCenter - worldOrigin.originX;
  const cz = BRIDGE_Z + BRIDGE_UZ * uCenter - worldOrigin.originZ;
  const deckY = BRIDGE_CROWN_Y - BRIDGE_ARCH_DROP * (uCenter / BRIDGE_HALF_SPAN) ** 2;
  const os = bridgeSegObsStart[seg], on = bridgeSegObsCount[seg];
  for (let k = 0; k < on; k++) deactivateObstacle(os + k);
  if (Math.hypot(player.x - cx, player.z - cz) < 4.5 && player.y > sampleBedHeightAndNormal(player.x, player.z) + 0.3) {
    playerMotion.grounded = false;
    player.vy = Math.min(player.vy, -0.8);
  }
  for (let i = 0; i < unitPool.activeCount; i++) {
    const id = active[i];
    const du = ((x[id] + worldOrigin.originX) - BRIDGE_X) * BRIDGE_UX + ((z[id] + worldOrigin.originZ) - BRIDGE_Z) * BRIDGE_UZ;
    const dv = ((x[id] + worldOrigin.originX) - BRIDGE_X) * BRIDGE_TX + ((z[id] + worldOrigin.originZ) - BRIDGE_Z) * BRIDGE_TZ;
    if (Math.abs(du - uCenter) <= BRIDGE_SEG_LEN * 0.65 && Math.abs(dv) <= BRIDGE_HALF_WIDTH + 0.6) {
      wakeBody(id);
      vy[id] = Math.min(vy[id], -0.8);
    }
  }
  for (let j = 0; j < 18; j++) {
    const su = (Math.random() - 0.5) * BRIDGE_SEG_LEN;
    const sv = (Math.random() - 0.5) * BRIDGE_HALF_WIDTH * 1.8;
    const sx = cx + BRIDGE_UX * su + BRIDGE_TX * sv;
    const sz = cz + BRIDGE_UZ * su + BRIDGE_TZ * sv;
    spawnDebrisPiece(sx, deckY - 0.1 + Math.random() * 0.4, sz,
      (Math.random() - 0.5) * 3.0, -0.4 + Math.random() * 2.2, (Math.random() - 0.5) * 3.0,
      j % 2 === 0 ? DEBRIS_STONE_SLAB : DEBRIS_STONE_BLOCK, 0.34 + Math.random() * 0.32, 10.0);
  }
  const wx = cx + worldOrigin.originX, wz = cz + worldOrigin.originZ;
  const loX = Math.floor((wx - 2.6) / DELTA_CELL), hiX = Math.ceil((wx + 2.6) / DELTA_CELL);
  const loZ = Math.floor((wz - 2.6) / DELTA_CELL), hiZ = Math.ceil((wz + 2.6) / DELTA_CELL);
  for (let iz = loZ; iz <= hiZ; iz++) for (let ix = loX; ix <= hiX; ix++) {
    const d = Math.hypot(ix * DELTA_CELL - wx, iz * DELTA_CELL - wz);
    if (d > 2.4) continue;
    const bump = (1 - smoothstep(0.3, 2.4, d)) * 0.36;
    const bedNow = moorHeight(ix * DELTA_CELL, iz * DELTA_CELL) + deltaAtWorldCell(ix, iz);
    if (bedNow + bump < RIVER_WATER_Y - 0.42) writeDeltaWorld(ix, iz, deltaAtWorldCell(ix, iz) + bump);
  }
  simulationHooks.syncWaterTerrain(cx, cz, 4.8);
  simulationHooks.emitGpuBurst(cx, RIVER_WATER_Y + 0.12, cz, 22, 3);
  simulationHooks.emitGpuBurst(cx, deckY + 0.25, cz, 12, 4);
  simulationHooks.shakeAt(cx, cz, 0.22, 18);
  simulationHooks.playSfx(SFX_STONE_BREAK, cx, cz);
  simulationHooks.playSfx(SFX_WATER_SPLASH, cx, cz);
  simulationHooks.announce(`Segmen jembatan ${seg + 1} runtuh!`);
}

/**
 * @param {number} px
 * @param {number} pz
 * @param {number} radius
 * @param {number} baseDmg
 */
function damageBridgeInRadius(px, pz, radius, baseDmg) {
  const wx = px + worldOrigin.originX, wz = pz + worldOrigin.originZ;
  for (let seg = 0; seg < BRIDGE_SEGS; seg++) {
    if (!bridgeSegIntact[seg]) continue;
    const uCenter = -BRIDGE_HALF_SPAN + (seg + 0.5) * BRIDGE_SEG_LEN;
    const sx = BRIDGE_X + BRIDGE_UX * uCenter;
    const sz = BRIDGE_Z + BRIDGE_UZ * uCenter;
    const d = Math.hypot(wx - sx, wz - sz);
    if (d <= radius + BRIDGE_SEG_LEN * 0.55) {
      const f = 1 - smoothstep(1.2, radius + BRIDGE_SEG_LEN * 0.55, d) * 0.6;
      damageBridgeSegment(seg, baseDmg * f, px, pz);
    }
  }
}

/**
 * @param {number} dt
 */
function stepProps(dt) {
  for (let i = 0; i < 8; i++) if (bridgeSegJiggle[i] > 0) bridgeSegJiggle[i] = Math.max(0, bridgeSegJiggle[i] - dt * 3.8);
  for (let i = 0; i < propStats.count; i++) {
    if (propHitJiggle[i] > 0) propHitJiggle[i] = Math.max(0, propHitJiggle[i] - dt * 4.2);
  }
  for (let k = propStats.falling - 1; k >= 0; k--) {
    const idx = fallingProps[k];
    if (propType[idx] === 255 || propState[idx] !== P_FALLING) {
      fallingProps[k] = fallingProps[--propStats.falling];
      continue;
    }
    propFallAngVel[idx] += Math.sin(Math.max(0.24, propFallAngle[idx])) * 7.6 * dt;
    propFallAngle[idx] += propFallAngVel[idx] * dt;
    if (propFallAngle[idx] >= 1.48) {
      propState[idx] = P_STUMP;
      propStats.destroyedTrees++;
      const px = propX[idx], py = propY[idx], pz = propZ[idx];
      const dx = propFallDirX[idx], dz = propFallDirZ[idx];
      const sY = propScaleY[idx];
      let splashed = false;
      const pieces = propType[idx] === PROP_OAK ? 12 : 10;
      for (let j = 0; j < pieces; j++) {
        const dist = 1.4 + (j / pieces) * 7.2 * sY;
        const lx = px + dx * dist + (Math.random() - 0.5) * 1.4;
        const lz = pz + dz * dist + (Math.random() - 0.5) * 1.4;
        const ly = sampleBedHeightAndNormal(lx, lz) + 0.35 + Math.random() * 0.5;
        const isLog = j < 6;
        spawnDebrisPiece(lx, ly, lz,
          dx * (0.8 + Math.random() * 1.6) + (Math.random() - 0.5) * 1.8,
          1.4 + Math.random() * 2.4,
          dz * (0.8 + Math.random() * 1.6) + (Math.random() - 0.5) * 1.8,
          isLog ? DEBRIS_WOOD_LOG : DEBRIS_TWIG,
          isLog ? 0.34 + Math.random() * 0.24 : 0.28 + Math.random() * 0.22,
          12.0 + Math.random() * 5.0);
        if (!splashed && simulationHooks.waterDepthAt(lx, lz) > 0.08) {
          splashed = true;
          simulationHooks.emitGpuBurst(lx, RIVER_WATER_Y + 0.14, lz, 22, 3);
          simulationHooks.playSfx(SFX_WATER_SPLASH, lx, lz);
        }
      }
      simulationHooks.emitGpuBurst(px + dx * 4.5 * sY, py + 0.8, pz + dz * 4.5 * sY, 16, 6);
      simulationHooks.emitGpuBurst(px + dx * 4.0 * sY, py + 0.5, pz + dz * 4.0 * sY, 8, 4);
      simulationHooks.shakeAt(px + dx * 4.0, pz + dz * 4.0, 0.10, 12);
      simulationHooks.playSfx(SFX_WOOD_CRACK, px + dx * 3.0, pz + dz * 3.0);
      fallingProps[k] = fallingProps[--propStats.falling];
    }
  }
}

/**
 * @param {number} seed
 */
function chunkRng(seed) {
  let s = seed >>> 0;
  return () => { s = (Math.imul(1664525, s) + 1013904223) >>> 0; return s / 4294967296; };
}
/**
 * @param {number} cx
 * @param {number} cz
 */
function spawnStreamChunk(cx, cz) {
  const key = propHashKey(cx, cz);
  if (loadedChunks.has(key)) return;
  /** @type {number[]} */
  const list = [];
  loadedChunks.set(key, list);
  const seedBase = (Math.imul(cx, 73856093) ^ Math.imul(cz, 19349663) ^ 0x51a3c7) >>> 0;
  const rng = chunkRng(seedBase);
  const baseWX = cx * STREAM_CHUNK, baseWZ = cz * STREAM_CHUNK;
  for (let i = 0; i < 8; i++) {
    const wx = baseWX + rng() * STREAM_CHUNK;
    const wz = baseWZ + rng() * STREAM_CHUNK;
    if (Math.hypot(wx, wz) < 114) continue;
    const lx = wx - worldOrigin.originX, lz = wz - worldOrigin.originZ;
    if (simulationHooks.waterDepthAt(lx, lz) > 0.04) continue;
    const py = sampleBedHeightAndNormal(lx, lz) - 0.12;
    const isOak = rng() < 0.36;
    const sXZ = (isOak ? 0.88 : 0.80) + rng() * 0.56;
    const sY = sXZ * (0.94 + rng() * 0.42);
    const id = key * 32 + i;
    const idx = allocProp(id, isOak ? PROP_OAK : PROP_PINE, MAT_WOOD, lx, py, lz, sXZ, sY, rng() * TAU, rng(), isOak ? 95 : 80, key);
    if (idx < 0) break;
    if (propState[idx] === P_INTACT) {
      attachPropObs(idx, addObstacle(lx, lz, (isOak ? 0.5 : 0.4) * sXZ, py + 7 * sY, OBS_TREE, idx));
    }
    list.push(idx);
  }
  for (let i = 0; i < 3; i++) {
    const wx = baseWX + rng() * STREAM_CHUNK;
    const wz = baseWZ + rng() * STREAM_CHUNK;
    if (Math.hypot(wx, wz) < 114) continue;
    const lx = wx - worldOrigin.originX, lz = wz - worldOrigin.originZ;
    if (simulationHooks.waterDepthAt(lx, lz) > 0.04) continue;
    const py = sampleBedHeightAndNormal(lx, lz) - 0.05;
    const sc = 0.78 + rng() * 0.82;
    const id = key * 32 + 16 + i;
    const idx = allocProp(id, PROP_BUSH, MAT_BUSH, lx, py, lz, sc, sc * 0.9, rng() * TAU, rng(), 30, key);
    if (idx >= 0) list.push(idx);
  }
  if (rng() < 0.55) {
    const wx = baseWX + (0.2 + rng() * 0.6) * STREAM_CHUNK;
    const wz = baseWZ + (0.2 + rng() * 0.6) * STREAM_CHUNK;
    if (Math.hypot(wx, wz) >= 118) {
      const lx = wx - worldOrigin.originX, lz = wz - worldOrigin.originZ;
      if (simulationHooks.waterDepthAt(lx, lz) <= 0.04) {
        const py = sampleBedHeightAndNormal(lx, lz);
        const type = rng() < 0.35 ? PROP_PILLAR : PROP_MONOLITH;
        const sc = 0.82 + rng() * 0.48;
        const id = key * 32 + 24;
        const idx = allocProp(id, type, MAT_STONE, lx, py, lz, sc, sc, rng() * TAU, rng(), type === PROP_PILLAR ? 120 : 90, key);
        if (idx >= 0) {
          if (propState[idx] === P_INTACT) {
            attachPropObs(idx, addObstacle(lx, lz, (type === PROP_PILLAR ? 0.85 : 0.65) * sc, py + 4.0 * sc, OBS_RUIN, idx));
          }
          list.push(idx);
        }
      }
    }
  }
}
/**
 * @param {number} focusWX
 * @param {number} focusWZ
 * @param {boolean} [force]
 */
function updateStreamChunks(focusWX, focusWZ, force = false) {
  const pcx = Math.floor(focusWX / STREAM_CHUNK);
  const pcz = Math.floor(focusWZ / STREAM_CHUNK);
  if (!force && pcx === lastStreamCX && pcz === lastStreamCZ) return;
  lastStreamCX = pcx; lastStreamCZ = pcz;
  const loadR = 3, unloadR = 4;
  let unloaded = false;
  for (const [key, list] of loadedChunks.entries()) {
    const cx = Math.floor(key / 32768) - 16384;
    const cz = (key % 32768) - 16384;
    if (Math.abs(cx - pcx) > unloadR || Math.abs(cz - pcz) > unloadR) {
      for (let i = 0; i < list.length; i++) freeProp(list[i]);
      loadedChunks.delete(key);
      unloaded = true;
    }
  }
  if (unloaded) rebuildObstacleHash();
  for (let dz = -loadR; dz <= loadR; dz++) for (let dx = -loadR; dx <= loadR; dx++) {
    spawnStreamChunk(pcx + dx, pcz + dz);
  }
}

function populateCentralProps() {
  resetObstacles();
  propType.fill(255);
  propStats.count = propFreeCount = propStats.falling = 0;
  loadedChunks.clear();
  lastStreamCX = lastStreamCZ = 999999;
  propStats.trees = propStats.ruins = propStats.bushes = 0;
  bridgeSegIntact.fill(1);
  bridgeSegHp.fill(BRIDGE_SEG_MAX_HP);
  bridgeSegJiggle.fill(0);
  bridgeMask.fill(1);
  bridgeLintelIntact = 1;
  /** @type {[number, number, number][]} */
  const ruinPoints = [];
  let nextCentralId = 1;

  for (let seg = 0; seg < BRIDGE_SEGS; seg++) {
    bridgeSegObsStart[seg] = obsCount;
    const u0 = -BRIDGE_HALF_SPAN + seg * BRIDGE_SEG_LEN + 0.75;
    const u1 = u0 + BRIDGE_SEG_LEN - 1.5;
    for (const side of [-1, 1]) {
      for (const u of [u0, u1]) {
        const px = BRIDGE_X + BRIDGE_UX * u + BRIDGE_TX * (side * (BRIDGE_HALF_WIDTH + 0.15));
        const pz = BRIDGE_Z + BRIDGE_UZ * u + BRIDGE_TZ * (side * (BRIDGE_HALF_WIDTH + 0.15));
        addObstacle(px, pz, 0.42, BRIDGE_CROWN_Y + 0.7, OBS_BRIDGE_CURB, -1);
      }
    }
    bridgeSegObsCount[seg] = obsCount - bridgeSegObsStart[seg];
  }
  propStats.ruins++;

  /** @param {number} px @param {number} pz @param {number} scale @param {number} yawAng @param {number} seed */
  const addPillar = (px, pz, scale, yawAng, seed) => {
    const py = sampleBedHeightAndNormal(px, pz);
    const idx = allocProp(nextCentralId++, PROP_PILLAR, MAT_STONE, px, py, pz, scale, scale, yawAng, seed, 120, CENTRAL_CHUNK_KEY);
    if (idx >= 0 && propState[idx] === P_INTACT) {
      attachPropObs(idx, addObstacle(px, pz, 0.85 * scale, py + 4.4 * scale, OBS_RUIN, idx));
    }
    ruinPoints.push([px, py, pz]);
    propStats.ruins++;
    return idx;
  };
  /** @param {number} px @param {number} pz @param {number} scaleXZ @param {number} scaleY @param {number} yawAng @param {number} seed */
  const addWall = (px, pz, scaleXZ, scaleY, yawAng, seed) => {
    const py = sampleBedHeightAndNormal(px, pz);
    const idx = allocProp(nextCentralId++, PROP_WALL, MAT_STONE, px, py, pz, scaleXZ, scaleY, yawAng, seed, 155, CENTRAL_CHUNK_KEY);
    if (idx >= 0 && propState[idx] === P_INTACT) {
      const c = Math.cos(yawAng), s = Math.sin(yawAng);
      for (const off of [-2.05, -0.85, 0.35, 1.55, 2.35]) {
        attachPropObs(idx, addObstacle(px + c * off * scaleXZ, pz - s * off * scaleXZ, 0.82 * scaleXZ, py + (off < 0 ? 2.8 : 1.75) * scaleY, OBS_RUIN, idx));
      }
    }
    ruinPoints.push([px, py, pz]);
    propStats.ruins++;
    return idx;
  };
  /** @param {number} px @param {number} pz @param {number} scale @param {number} yawAng @param {number} seed */
  const addMonolith = (px, pz, scale, yawAng, seed) => {
    const py = sampleBedHeightAndNormal(px, pz);
    const idx = allocProp(nextCentralId++, PROP_MONOLITH, MAT_STONE, px, py, pz, scale, scale, yawAng, seed, 90, CENTRAL_CHUNK_KEY);
    if (idx >= 0 && propState[idx] === P_INTACT) {
      attachPropObs(idx, addObstacle(px, pz, 0.65 * scale, py + 2.9 * scale, OBS_RUIN, idx));
    }
    ruinPoints.push([px, py, pz]);
    propStats.ruins++;
    return idx;
  };

  const gateU = -10.5;
  centralGatePillarIdx[0] = addPillar(BRIDGE_X + BRIDGE_UX*gateU - BRIDGE_TX*3.9, BRIDGE_Z + BRIDGE_UZ*gateU - BRIDGE_TZ*3.9, 1.05, BRIDGE_YAW, 0.21);
  centralGatePillarIdx[1] = addPillar(BRIDGE_X + BRIDGE_UX*gateU + BRIDGE_TX*3.9, BRIDGE_Z + BRIDGE_UZ*gateU + BRIDGE_TZ*3.9, 1.05, BRIDGE_YAW, 0.63);
  addPillar(BRIDGE_X + BRIDGE_UX*(gateU-3.2) - BRIDGE_TX*6.4, BRIDGE_Z + BRIDGE_UZ*(gateU-3.2) - BRIDGE_TZ*6.4, 0.72, 0.4, 0.41);
  addPillar(BRIDGE_X + BRIDGE_UX*(gateU-2.8) + BRIDGE_TX*6.2, BRIDGE_Z + BRIDGE_UZ*(gateU-2.8) + BRIDGE_TZ*6.2, 0.68, 1.1, 0.88);
  addWall(BRIDGE_X + BRIDGE_UX*12.5 - BRIDGE_TX*7.2, BRIDGE_Z + BRIDGE_UZ*12.5 - BRIDGE_TZ*7.2, 0.92, 0.88, BRIDGE_YAW + 0.55, 0.35);
  addMonolith(BRIDGE_X + BRIDGE_UX*12.2 + BRIDGE_TX*6.5, BRIDGE_Z + BRIDGE_UZ*12.2 + BRIDGE_TZ*6.5, 1.15, 0.75, 0.52);

  for (let i = 0; i < 6; i++) {
    const a = i * TAU / 6 + 0.25;
    addPillar(-27 + Math.cos(a)*7.8, -23 + Math.sin(a)*7.8, i % 2 ? 0.68 : 1.02, a, (i * 0.19) % 1);
  }
  addWall(-20, 29, 1.05, 1.0, 0.38, 0.14);
  addWall(-11, 34, 0.95, 0.86, -0.72, 0.68);
  addPillar(-25, 25, 1.12, 0.9, 0.47);
  addPillar(-15, 22, 0.64, 1.5, 0.79);
  addPillar(-7, 27, 0.96, 2.2, 0.26);
  const fordCX = riverCenterX(FORD_Z);
  addMonolith(fordCX - 8.2, FORD_Z - 4.8, 1.25, 0.3, 0.12);
  addMonolith(fordCX - 8.6, FORD_Z + 5.2, 1.05, 1.1, 0.58);
  addMonolith(fordCX + 8.5, FORD_Z - 4.4, 1.22, 2.4, 0.39);
  addMonolith(fordCX + 8.2, FORD_Z + 5.0, 1.08, 0.8, 0.83);
  addPillar(46, -6, 1.15, 0.5, 0.18);
  addPillar(50, 2, 0.74, 1.4, 0.61);
  addWall(49, -12, 0.95, 0.92, 1.2, 0.45);

  /** @type {[number, number][]} */
  const portalAnchors = [];
  for (let i = 0; i < PORTAL_CAP; i++) {
    const angle = i * TAU / PORTAL_CAP + 0.18, radius = 36 + 4.4 * Math.sin(i * 2.16);
    ensureSafeSpot(Math.sin(angle)*radius, Math.cos(angle)*radius, 3.0, safePos);
    portalAnchors.push([safePos[0], safePos[1]]);
  }

  let seed = 0x71e49a;
  const rng = () => { seed = (Math.imul(1664525, seed) + 1013904223) >>> 0; return seed / 4294967296; };

  for (let i = 0; i < 16; i++) {
    const a = i * TAU / 16 + (rng() - 0.5) * 0.25;
    const rad = 43 + rng() * 14;
    const px = Math.cos(a) * rad, pz = Math.sin(a) * rad;
    if (simulationHooks.waterDepthAt(px, pz) > 0.05 || isOnBridgeWorld(px, pz)) continue;
    let blocked = false;
    for (const [apx, apz] of portalAnchors) if (distance2(px - apx, pz - apz) < 42) blocked = true;
    if (blocked) continue;
    addMonolith(px, pz, 0.8 + rng() * 0.55, rng() * TAU, rng());
  }

  /** @type {[number, number][]} */
  const treePositions = [];
  /** @param {number} px @param {number} pz @param {number} minSpacing */
  const tryPlaceTree = (px, pz, minSpacing) => {
    const dist = Math.hypot(px, pz);
    if (dist < 22.5 || dist > 113) return false;
    if (simulationHooks.waterDepthAt(px, pz) > 0.02 || isOnBridgeWorld(px, pz)) return false;
    const bDist = Math.abs((px - BRIDGE_X) * BRIDGE_TX + (pz - BRIDGE_Z) * BRIDGE_TZ);
    const bSpan = Math.abs((px - BRIDGE_X) * BRIDGE_UX + (pz - BRIDGE_Z) * BRIDGE_UZ);
    if (bDist < 8.5 && bSpan < 20) return false;
    if (Math.abs(pz - FORD_Z) < 8.2 && Math.abs(px - riverCenterX(pz)) < 16) return false;
    for (const [apx, apz] of portalAnchors) if (distance2(px - apx, pz - apz) < 42) return false;
    for (const [rx, , rz] of ruinPoints) if (distance2(px - rx, pz - rz) < 15.5) return false;
    const ms2 = minSpacing * minSpacing;
    for (const [tx, tz] of treePositions) if (distance2(px - tx, pz - tz) < ms2) return false;
    const py = sampleBedHeightAndNormal(px, pz) - 0.12;
    const isOak = rng() < 0.36;
    const sXZ = (isOak ? 0.85 : 0.78) + rng() * (dist > 52 ? 0.58 : 0.38);
    const sY = sXZ * (0.92 + rng() * 0.42);
    const idx = allocProp(nextCentralId++, isOak ? PROP_OAK : PROP_PINE, MAT_WOOD, px, py, pz, sXZ, sY, rng() * TAU, rng(), isOak ? 95 : 80, CENTRAL_CHUNK_KEY);
    if (idx < 0) return false;
    if (propState[idx] === P_INTACT) {
      attachPropObs(idx, addObstacle(px, pz, (isOak ? 0.50 : 0.40) * sXZ, py + 7 * sY, OBS_TREE, idx));
    }
    treePositions.push([px, pz]);
    propStats.trees++;
    return true;
  };
  for (let attempt = 0; attempt < 900 && propStats.trees < 82; attempt++) {
    const a = rng() * TAU, rad = 24 + rng() * 28;
    tryPlaceTree(Math.cos(a) * rad, Math.sin(a) * rad, 5.2);
  }
  for (let attempt = 0; attempt < 2400 && propStats.trees < 355; attempt++) {
    const a = rng() * TAU, rad = 50 + Math.sqrt(rng()) * 62;
    tryPlaceTree(Math.cos(a) * rad, Math.sin(a) * rad, 4.1);
  }
  for (let attempt = 0; attempt < 900 && propStats.bushes < 180; attempt++) {
    let px, pz;
    if (propStats.bushes < 110 && treePositions.length) {
      const [tx, tz] = treePositions[Math.floor(rng() * treePositions.length)];
      const a = rng() * TAU, d = 1.6 + rng() * 3.8;
      px = tx + Math.cos(a) * d; pz = tz + Math.sin(a) * d;
    } else {
      pz = (rng() - 0.5) * 140;
      const side = rng() < 0.5 ? -1 : 1;
      px = riverCenterX(pz) + side * (riverHalfWidth(pz) + 1.2 + rng() * 3.8);
    }
    if (Math.hypot(px, pz) < 18 || simulationHooks.waterDepthAt(px, pz) > 0.02 || isOnBridgeWorld(px, pz)) continue;
    const py = sampleBedHeightAndNormal(px, pz) - 0.05;
    const sc = 0.72 + rng() * 0.85;
    const idx = allocProp(nextCentralId++, PROP_BUSH, MAT_BUSH, px, py, pz, sc, sc * (0.75 + rng() * 0.45), rng() * TAU, rng(), 30, CENTRAL_CHUNK_KEY);
    if (idx >= 0) propStats.bushes++;
  }
  return ruinPoints;
}

function restoreAllDestructibles() {
  destroyedPropIds.clear();
  stumpPropIds.clear();
  propStats.destroyedTrees = propStats.destroyedBridgeSegments = propStats.destroyedStone = 0;
  populateCentralProps();
}

/**
 * @param {number} sx
 * @param {number} sz
 */
function rebaseProps(sx, sz) {
  for (let i = 0; i < propStats.count; i++) if (propType[i] !== 255) {
    propX[i] -= sx; propZ[i] -= sz;
  }
  for (let i = 0; i < obsCount; i++) if (obsActive[i]) {
    obsX[i] -= sx; obsZ[i] -= sz;
  }
  rebuildObstacleHash();
}

export {
  ensureSafeSpot, safePos, hitStaticRuin, resolveStaticCollision, slideOut, damagePropsInRadius,
  hitStaticProp, damagePropByIdx, damageBridgeInRadius, restoreAllDestructibles,
  updateStreamChunks, rebaseProps, stepProps, PIER_POSITIONS, populateCentralProps, propStats,
  propType, propState, P_DESTROYED, propX, propY, propZ, propScaleXZ, propScaleY, PROP_OAK,
  PROP_BUSH, P_STUMP, PROP_STUMP, propYaw, propSeed, P_FALLING, propFallDirX, propFallDirZ,
  propFallAngle, propHitJiggle, PROP_TREE_LOD, bridgeMask, bridgeSegJiggle, PROP_WALL,
  PROP_PILLAR, PROP_MONOLITH, PROP_PINE, loadedChunks, P_INTACT, propId, propHp,
};
