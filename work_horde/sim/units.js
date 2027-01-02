// @ts-check
import {
  CAPACITY, WYVERN, CORPSE, EMPTY, TAU, GOBLIN, OGRE, ORC, BRUTE, WOLF, MINION, SKELETON, BALANCE,
  GROUND_SKIN, WILD, HOSTILE, FRIEND, isRanged, RISEN, RISEN_HP, WILD_HP, IDLE, CORPSE_CAP, DEAD,
  isBoss, SFX_STEP, CELL, ATTACK, RISING, BODY_MASS, BODY_RADIUS, BODY_CENTER,
} from '../config/constants.js';
import { mix } from '../core/math.js';
import { simulationHooks } from '../core/state.js';
import { emitDebris } from '../world/debris.js';
import { sampleTerrainHeightAndNormal, RIVER_WATER_Y } from '../world/terrain.js';

// All per-slot fields, including Wyvern flight data, share the unit freelist.

const x = new Float32Array(CAPACITY), z = new Float32Array(CAPACITY);
const vx = new Float32Array(CAPACITY), vz = new Float32Array(CAPACITY), yaw = new Float32Array(CAPACITY);
const y = new Float32Array(CAPACITY), vy = new Float32Array(CAPACITY);
const pitch = new Float32Array(CAPACITY), roll = new Float32Array(CAPACITY);
const angVelX = new Float32Array(CAPACITY), angVelY = new Float32Array(CAPACITY), angVelZ = new Float32Array(CAPACITY);
const slideTimer = new Float32Array(CAPACITY), sleepFlag = new Float32Array(CAPACITY);
const tumbleAge = new Float32Array(CAPACITY);
const tumble = new Uint8Array(CAPACITY), fastBody = new Uint8Array(CAPACITY);
const bedX = new Float32Array(CAPACITY), bedZ = new Float32Array(CAPACITY), support = new Float32Array(CAPACITY);

const WYV_AIR=0, WYV_DIVE_TELEGRAPH=1, WYV_DIVING=2, WYV_GROUND=3, WYV_TAKEOFF=4;
const wyvPhase = new Uint8Array(CAPACITY);
const wyvTimer = new Float32Array(CAPACITY);
const wyvFireCd = new Float32Array(CAPACITY);
const wyvAlt = new Float32Array(CAPACITY);
const wyvOrbitSign = new Int8Array(CAPACITY);
const wyvWingPhase = new Float32Array(CAPACITY);
const wyvBank = new Float32Array(CAPACITY);
const wyvPitch = new Float32Array(CAPACITY);
const wyvDiveStartX = new Float32Array(CAPACITY);
const wyvDiveStartY = new Float32Array(CAPACITY);
const wyvDiveStartZ = new Float32Array(CAPACITY);
const wyvDiveDur = new Float32Array(CAPACITY);
const wyvBreathFlash = new Float32Array(CAPACITY);
/**
 * @param {number} id
 */
const isFlyingWyvern = id => species[id]===WYVERN && kind[id]!==CORPSE && kind[id]!==EMPTY && wyvPhase[id]!==WYV_GROUND;

const skill = new Uint8Array(CAPACITY), patterns = new Uint8Array(CAPACITY);
const leapCooldown = new Float32Array(CAPACITY);
const specialCooldown = new Float32Array(CAPACITY);
const knockupFlag = new Uint8Array(CAPACITY);

const aimX = new Float32Array(CAPACITY), aimZ = new Float32Array(CAPACITY), aimY = new Float32Array(CAPACITY);
const launchX = new Float32Array(CAPACITY), launchY = new Float32Array(CAPACITY), launchZ = new Float32Array(CAPACITY);
const barHp = new Float32Array(CAPACITY);
const invulnTimer = new Float32Array(CAPACITY);

const hp = new Float32Array(CAPACITY), phase = new Float32Array(CAPACITY), timer = new Float32Array(CAPACITY);
const animTimer = new Float32Array(CAPACITY), targetId = new Float32Array(CAPACITY);
const kind = new Uint8Array(CAPACITY), species = new Uint8Array(CAPACITY);
const team = new Uint8Array(CAPACITY), state = new Uint8Array(CAPACITY);
const strike = new Uint8Array(CAPACITY), retarget = new Float32Array(CAPACITY), formation = new Float32Array(CAPACITY);
const rangedOffset = new Float32Array(CAPACITY), strafePhase = new Float32Array(CAPACITY), strafeRate = new Float32Array(CAPACITY);
/**
 * @param {number} seed
 */
function slotNoise(seed) {
  let bits=Math.imul(seed^(seed>>>16),0x45d9f3b);
  bits=Math.imul(bits^(bits>>>16),0x45d9f3b);
  return ((bits^(bits>>>16))>>>0)/4294967296;
}
for (let id=0; id<CAPACITY; id++) {
  rangedOffset[id]=2*slotNoise(id+1)-1;
  strafePhase[id]=TAU*slotNoise(id+1+CAPACITY);
  strafeRate[id]=Math.PI/(2.5+2.5*slotNoise(id+1+2*CAPACITY));
}
const freeSlots = new Uint16Array(CAPACITY), active = new Uint16Array(CAPACITY), activeIndex = new Uint16Array(CAPACITY);
const counts = new Uint16Array(5);
const bySpecies = Array.from({length:WYVERN+1},()=>new Uint16Array(5));
const goblinCounts=bySpecies[GOBLIN], ogreCounts=bySpecies[OGRE], orcCounts=bySpecies[ORC], bruteCounts=bySpecies[BRUTE], wyvernCounts=bySpecies[WYVERN];

const unitPool = { freeCount: 0, activeCount: 0, spawnSerial: 0, kineticActiveCount: 0 };

const HASH_SIZE = 4096, hashHeads = new Int16Array(HASH_SIZE), hashStamp = new Uint32Array(HASH_SIZE), hashNext = new Int16Array(CAPACITY);
const cellX = new Int16Array(CAPACITY), cellZ = new Int16Array(CAPACITY);
let currentHashStamp = 1;
/**
 * @param {number} cx
 * @param {number} cz
 */
const hash = (cx, cz) => (Math.imul(cx,73856093) ^ Math.imul(cz,19349663)) & (HASH_SIZE-1);
/**
 * @param {number} cx
 * @param {number} cz
 */
const hashHeadAt = (cx, cz) => { const b = hash(cx, cz); return hashStamp[b] === currentHashStamp ? hashHeads[b] : -1; };
const kineticList = new Uint16Array(CAPACITY);

function resetUnits() {
  kind.fill(EMPTY);
  counts.fill(0);
  for (const population of bySpecies) population.fill(0);
  for (let i=0; i<CAPACITY; i++) freeSlots[i] = CAPACITY-1-i;
  unitPool.freeCount = CAPACITY;
  unitPool.activeCount = unitPool.spawnSerial = unitPool.kineticActiveCount = 0;
  specialCooldown.fill(0);
  knockupFlag.fill(0);
  wyvPhase.fill(0);
  wyvTimer.fill(0);
  wyvFireCd.fill(0);
  wyvAlt.fill(0);
  wyvOrbitSign.fill(1);
  wyvWingPhase.fill(0);
  wyvBank.fill(0);
  wyvPitch.fill(0);
  wyvDiveStartX.fill(0);
  wyvDiveStartY.fill(0);
  wyvDiveStartZ.fill(0);
  wyvDiveDur.fill(0);
  wyvBreathFlash.fill(0);
  invulnTimer.fill(0);
  if (++currentHashStamp === 0) { hashStamp.fill(0); currentHashStamp = 1; }
}

/**
 * @param {number} id
 * @param {number} type
 */
function setKind(id, type) {
  const previous = kind[id], population=bySpecies[species[id]];
  if (previous!==EMPTY) { counts[previous]--; population[previous]--; }
  if (type!==EMPTY) { counts[type]++; population[type]++; }
  kind[id] = type;
}
/**
 * @param {number} type
 * @param {number} px
 * @param {number} pz
 * @param {number} heading
 * @param {number} [creature]
 */
function allocateAgent(type, px, pz, heading, creature = WOLF) {
  if (!unitPool.freeCount) return -1;
  const id = freeSlots[--unitPool.freeCount];
  activeIndex[id] = unitPool.activeCount;
  active[unitPool.activeCount++] = id;
  species[id] = type===MINION ? SKELETON : creature;
  clearBodyMotion(id);
  const wyvernUnit = species[id] === WYVERN;
  y[id] = wyvernUnit ? Math.max(sampleTerrainHeightAndNormal(px,pz), RIVER_WATER_Y) + mix(BALANCE.wyvern.airAltMin, BALANCE.wyvern.airAltMax, slotNoise(id + 23)) : sampleTerrainHeightAndNormal(px,pz)+GROUND_SKIN;
  setKind(id,type);
  team[id] = type === WILD ? HOSTILE : FRIEND;
  x[id] = px;
  z[id] = pz;
  yaw[id] = heading;
  vx[id] = vz[id] = animTimer[id] = 0;
  timer[id] = isRanged(species[id]) ? .18+strafePhase[id]*.12 : 0;
  hp[id] = (type===RISEN ? RISEN_HP : WILD_HP)[species[id]];
  barHp[id]=1;
  invulnTimer[id]=0;
  skill[id]=patterns[id]=0;
  leapCooldown[id]=0;
  specialCooldown[id] = species[id]===ORC ? 1.0+slotNoise(id+11)*1.4 : species[id]===BRUTE ? 1.5+slotNoise(id+17)*1.8 : 0;
  if (wyvernUnit) {
    wyvPhase[id] = WYV_AIR;
    wyvAlt[id] = mix(BALANCE.wyvern.airAltMin, BALANCE.wyvern.airAltMax, slotNoise(id + 23));
    wyvTimer[id] = mix(BALANCE.wyvern.airDurationMin, BALANCE.wyvern.airDurationMax, slotNoise(id + 29));
    wyvFireCd[id] = 1.0 + slotNoise(id + 31) * 0.9;
    wyvOrbitSign[id] = (id & 1) ? 1 : -1;
    wyvWingPhase[id] = (unitPool.spawnSerial * 2.39996323) % TAU;
    wyvBank[id] = wyvPitch[id] = wyvBreathFlash[id] = 0;
    wyvDiveStartX[id] = px; wyvDiveStartY[id] = y[id]; wyvDiveStartZ[id] = pz; wyvDiveDur[id] = 0.5;
  } else {
    wyvPhase[id] = WYV_GROUND; wyvAlt[id] = 0; wyvTimer[id] = 0; wyvFireCd[id] = 0; wyvBreathFlash[id] = 0;
  }
  // A new occupant can be hit independently of a previous occupant of this slot.
  simulationHooks.clearBlastHitsForUnit(id);
  state[id] = IDLE;
  strike[id] = 0;
  phase[id] = (unitPool.spawnSerial * 2.39996323) % TAU;
  formation[id] = unitPool.spawnSerial++ % 251;
  targetId[id] = -1;
  retarget[id] = id%17*.007;
  return id;
}
/**
 * @param {number} id
 */
function releaseAgent(id) {
  setKind(id,EMPTY);
  const index = activeIndex[id], tail = active[--unitPool.activeCount];
  active[index] = tail;
  activeIndex[tail] = index;
  team[id] = 0;
  freeSlots[unitPool.freeCount++] = id;
}
/**
 * @param {number} id
 */
function killWild(id) {
  if (kind[id] !== WILD) return;
  if (counts[CORPSE] === CORPSE_CAP) {
    let oldest = -1, age = -1;
    for (let i=0; i<unitPool.activeCount; i++) {
      const other = active[i];
      if (kind[other] === CORPSE && timer[other] > age) { oldest = other; age = timer[other]; }
    }
    releaseAgent(oldest);
  }
  const wasAirWyvern = species[id]===WYVERN && wyvPhase[id]!==WYV_GROUND;
  if (species[id]===WYVERN) {
    wyvPhase[id]=WYV_GROUND;
    wyvTimer[id]=0;
    wyvBank[id]=0;
    wyvPitch[id]=0;
    wyvBreathFlash[id]=0;
  }
  setKind(id,CORPSE);
  state[id] = DEAD;
  team[id] = 0;
  timer[id] = animTimer[id] = 0;
  targetId[id] = -1;
  sleepFlag[id]=0;
  slideTimer[id]=0;
  if (!tumble[id]) {
    tumble[id]=1;
    tumbleAge[id]=0;
    kineticList[unitPool.kineticActiveCount++]=id;
  }
  if (wasAirWyvern) {
    vy[id]=Math.min(vy[id],1.2);
    angVelX[id]+=1.35;
  }
  angVelZ[id]+=(id%2 ? 1 : -1)*(isBoss(species[id]) ? 2.8 : 4.6);
  if (isBoss(species[id])) {
    emitDebris(x[id],z[id],1.7,18,8);
    simulationHooks.shakeAt(x[id],z[id],.12,9);
    simulationHooks.playSfx(SFX_STEP,x[id],z[id]);
  }
}
/**
 * @param {number} id
 * @param {number} amount
 */
function damageAgent(id, amount) {
  if (invulnTimer[id] > 0) return;
  hp[id] -= amount;
  if (hp[id] > 0) return;
  if (kind[id] === WILD) killWild(id);
  else releaseAgent(id);
}

function buildHash() {
  if (++currentHashStamp === 0) { hashStamp.fill(0); currentHashStamp = 1; }
  for (let i=0; i<unitPool.activeCount; i++) {
    const id = active[i];
    const cx = Math.floor(x[id]/CELL), cz = Math.floor(z[id]/CELL);
    cellX[id] = cx;
    cellZ[id] = cz;
    const bucket = hash(cx,cz);
    hashNext[id] = hashStamp[bucket] === currentHashStamp ? hashHeads[bucket] : -1;
    hashHeads[bucket] = id;
    hashStamp[bucket] = currentHashStamp;
  }
}
/**
 * @param {number} target
 */
function isLiveWildTarget(target) {
  return target>=0 && kind[target]===WILD && hp[target]>0;
}

/**
 * @param {number} id
 */
function clearBodyMotion(id) {
  vx[id]=vy[id]=vz[id]=pitch[id]=roll[id]=angVelX[id]=angVelY[id]=angVelZ[id]=0;
  slideTimer[id]=sleepFlag[id]=support[id]=bedX[id]=bedZ[id]=0;
  tumble[id]=0;
  tumbleAge[id]=0;
  knockupFlag[id]=0;
}

/**
 * @param {number} id
 * @param {boolean} [preserveSlope]
 */
function wakeBody(id, preserveSlope = false) {
  sleepFlag[id]=0;
  slideTimer[id]=0;
  if (!tumble[id]) {
    tumble[id]=1;
    tumbleAge[id]=0;
    kineticList[unitPool.kineticActiveCount++]=id;
  }
  if (!preserveSlope) bedX[id]=bedZ[id]=0;
  if (state[id]===ATTACK) { state[id]=IDLE; timer[id]=Math.max(.45,timer[id]); }
}

/**
 * @param {number} id
 * @param {number} ix
 * @param {number} iy
 * @param {number} iz
 * @param {number} nx
 * @param {number} nz
 */
function impulseBody(id, ix, iy, iz, nx, nz) {
  if (state[id] === RISING && invulnTimer[id] > 0) return;
  const t=species[id], inverse=1/BODY_MASS[t], size=BODY_RADIUS[t];
  const dx=ix*inverse, dy=iy*inverse, dz=iz*inverse;
  if (isFlyingWyvern(id)) {
    vx[id]+=dx*.22; vy[id]+=dy*.14; vz[id]+=dz*.22;
    return;
  }
  wakeBody(id);
  tumbleAge[id]=0;
  vx[id]+=dx; vy[id]+=dy; vz[id]+=dz;
  const side=(id%2 ? 1 : -1)*size*.24;
  const rx=-nx*size*.46+side*nz, ry=-size*.23, rz=-nz*size*.46-side*nx;
  const inertia=1.65/(size*size);
  // Pitch is rotation about local +X, with the YZ convention shared by the vertex shader.
  const wx=(ry*dz-rz*dy)*inertia, wz=(rx*dy-ry*dx)*inertia;
  const c=Math.cos(yaw[id]), s=Math.sin(yaw[id]);
  angVelX[id]+=c*wx-s*wz;
  angVelY[id]+=(rz*dx-rx*dz)*inertia;
  angVelZ[id]+=s*wx+c*wz;
}

/**
 * @param {number} id
 */
function bodyCenterY(id) {
  return y[id]+(tumble[id] || kind[id]===CORPSE ? support[id] : BODY_CENTER[species[id]]);
}

/**
 * @param {number} sx
 * @param {number} sz
 */
function rebaseUnits(sx, sz) {
  for (let i = 0; i < unitPool.activeCount; i++) {
    const id = active[i];
    x[id] -= sx; z[id] -= sz;
    aimX[id] -= sx; aimZ[id] -= sz;
    launchX[id] -= sx; launchZ[id] -= sz;
    wyvDiveStartX[id] -= sx; wyvDiveStartZ[id] -= sz;
  }
}

export {
  unitPool, active, x, z, wakeBody, vy, counts, bySpecies, allocateAgent, hashHeadAt, hashNext,
  species, kind, cellX, cellZ, y, support, setKind, team, state, hp, barHp, invulnTimer, skill,
  patterns, strike, specialCooldown, slotNoise, clearBodyMotion, wyvPhase, WYV_TAKEOFF, wyvTimer,
  wyvAlt, wyvFireCd, wyvOrbitSign, wyvBank, wyvPitch, wyvBreathFlash, launchY, animTimer,
  retarget, timer, strafePhase, targetId, impulseBody, buildHash, isLiveWildTarget, yaw, aimX,
  aimY, aimZ, isFlyingWyvern, vx, vz, bodyCenterY, tumble, damageAgent, wyvernCounts, pitch, roll,
  tumbleAge, angVelX, angVelY, angVelZ, bedX, bedZ, slideTimer, sleepFlag, knockupFlag,
  kineticList, fastBody, launchX, launchZ, leapCooldown, releaseAgent, formation, rangedOffset,
  strafeRate, phase, WYV_DIVE_TELEGRAPH, WYV_DIVING, WYV_AIR, wyvWingPhase, wyvDiveStartX,
  wyvDiveStartY, wyvDiveStartZ, wyvDiveDur, WYV_GROUND, resetUnits, rebaseUnits, ogreCounts,
  goblinCounts, bruteCounts, orcCounts,
};
