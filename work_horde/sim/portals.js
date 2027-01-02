// @ts-check
import {
  PORTAL_CAP, PORTAL_LABEL, CROWD, BALANCE, MOB_MIX, TAU, WILD, WOLF, GOBLIN, ORC, MAGE, ARCHER, BOSS_MIX,
  WYVERN, GROUND_BOSSES, OGRE, GOLEM, BRUTE, isBoss,
} from '../config/constants.js';
import { distance2 } from '../core/math.js';
import { simulationHooks, player, camera } from '../core/state.js';
import { ensureSafeSpot, safePos } from '../world/props.js';
import { sampleTerrainHeightAndNormal } from '../world/terrain.js';
import { counts, unitPool, bySpecies, allocateAgent } from './units.js';

const portalX = new Float32Array(PORTAL_CAP), portalZ = new Float32Array(PORTAL_CAP), portalY = new Float32Array(PORTAL_CAP);
const portalYaw = new Float32Array(PORTAL_CAP), portalClock = new Float64Array(PORTAL_CAP), portalFlash = new Float32Array(PORTAL_CAP);
const portalSpecies = new Uint8Array(PORTAL_CAP), portalWave = new Uint32Array(PORTAL_CAP);
const portalBoss = new Uint8Array(PORTAL_CAP);

/** @type {{crowd: typeof CROWD.chaos, crowdMode: keyof typeof CROWD, count: number, paused: boolean, mode: keyof typeof PORTAL_LABEL}} */
const portalState = { crowd: CROWD.chaos, crowdMode: 'chaos', count: 0, paused: false, mode: 'mixed' };

const wyvernWildCap = () => portalState.crowdMode==='flood' ? BALANCE.wyvern.maxWildFlood : portalState.crowdMode==='chaos' ? BALANCE.wyvern.maxWildChaos : BALANCE.wyvern.maxWildCalm;

/**
 * @param {number} px
 * @param {number} pz
 * @param {number} face
 */
function addPortal(px, pz, face) {
  const index = portalState.count++;
  ensureSafeSpot(px, pz, 2.8, safePos);
  portalX[index] = safePos[0];
  portalZ[index] = safePos[1];
  portalY[index] = sampleTerrainHeightAndNormal(portalX[index],portalZ[index]);
  portalYaw[index] = face;
  portalSpecies[index] = index % MOB_MIX.length;
  portalBoss[index] = index % 3;
  portalClock[index] = portalFlash[index] = portalWave[index] = 0;
}
/**
 * @param {(limit: number) => number} aimDistance
 */
function openPortal(aimDistance) {
  if (portalState.count === PORTAL_CAP) { simulationHooks.announce('10 portal sudah terbuka · gunakan Hapus Portal'); return; }
  let px = player.x + Math.sin(camera.yaw)*13, pz = player.z - Math.cos(camera.yaw)*13;
  if (camera.mode === 2) {
    const aim = aimDistance(28);
    px = camera.x+camera.fx*aim;
    pz = camera.z+camera.fz*aim;
  }
  addPortal(px,pz,-camera.yaw);
  simulationHooks.syncControls();
  simulationHooks.announce(`Portal terbuka · ${portalState.count}/10`);
}
function openPortalRing() {
  portalState.count = 0;
  for (let i=0; i<PORTAL_CAP; i++) {
    const angle = i*TAU/PORTAL_CAP + .18, radius = 36 + 4.4*Math.sin(i*2.16);
    addPortal(Math.sin(angle)*radius,Math.cos(angle)*radius,angle+Math.PI);
  }
  simulationHooks.syncControls();
  simulationHooks.announce('10 portal mengelilingi arena');
}
/**
 * @param {number} dt
 */
function stepPortals(dt) {
  for (let i=0; i<portalState.count; i++) {
    portalFlash[i]=Math.max(0,portalFlash[i]-dt);
    if (portalState.paused) continue;
    portalClock[i]+=dt;
    if (portalClock[i]+1e-8<portalState.crowd.period) continue;
    portalClock[i]=Math.max(0,portalClock[i]-portalState.crowd.period);
    const wave=++portalWave[i], angle=portalYaw[i];
    const amount=portalState.crowd.low+(portalState.crowd.low>1 ? (wave+i)%2 : 0);
    const bossWave=portalState.mode==='boss' && (wave+i*3)%7===0;
    let spawned=0;
    for (let j=0; j<amount && counts[WILD]<portalState.crowd.cap && unitPool.freeCount; j++) {
      let creature=portalState.mode==='wolf' ? WOLF : portalState.mode==='goblin' ? GOBLIN :
        portalState.mode==='orc' ? ORC :
        portalState.mode==='ranged' ? ((portalSpecies[i]++&1) ? MAGE : ARCHER) : MOB_MIX[portalSpecies[i]%MOB_MIX.length];
      if (bossWave && j===0) {
        let boss=BOSS_MIX[portalBoss[i]++%BOSS_MIX.length];
        if (boss===WYVERN && (bySpecies[WYVERN][WILD]>=wyvernWildCap() || (portalState.crowdMode==='calm' && wave<BALANCE.wyvern.calmMinWave))) {
          boss=GROUND_BOSSES[(portalBoss[i]+i)%GROUND_BOSSES.length];
        }
        const totalWildBoss=bySpecies[OGRE][WILD]+bySpecies[GOLEM][WILD]+bySpecies[BRUTE][WILD]+bySpecies[WYVERN][WILD];
        const bossRoom=boss===WYVERN ? bySpecies[WYVERN][WILD]<wyvernWildCap() : bySpecies[boss][WILD]<6;
        if (bossRoom && totalWildBoss<16) creature=boss;
      }
      if (!isBoss(creature) && (portalState.mode==='mixed' || portalState.mode==='boss')) portalSpecies[i]++;
      const spread=(j-(amount-1)*.5)*.87;
      const px=portalX[i]+Math.sin(angle)*1.25+Math.cos(angle)*spread;
      const pz=portalZ[i]+Math.cos(angle)*1.25-Math.sin(angle)*spread;
      allocateAgent(WILD,px,pz,angle,creature);
      spawned++;
    }
    portalFlash[i]=spawned ? .83 : .19;
  }
}

function togglePortals() {
  portalState.paused = !portalState.paused;
  simulationHooks.syncControls();
  simulationHooks.announce(portalState.paused ? 'Portal dijeda' : 'Portal aktif kembali');
}

function clearPortals() {
  portalState.count = 0;
  simulationHooks.syncControls();
  simulationHooks.announce('Semua portal ditutup');
}

function movePortals() {
  for (let i = 0; i < portalState.count; i++) {
    const a = i * TAU / Math.max(1, portalState.count) + 0.18, r = 28 + 3.5 * Math.sin(i * 2.16);
    ensureSafeSpot(player.x + Math.sin(a) * r, player.z + Math.cos(a) * r, 3.0, safePos);
    portalX[i] = safePos[0]; portalZ[i] = safePos[1];
    portalY[i] = sampleTerrainHeightAndNormal(portalX[i], portalZ[i]);
    portalYaw[i] = a + Math.PI;
  }
  simulationHooks.announce(portalState.count ? 'Portal dipindahkan ke sekitar pemain' : 'Tidak ada portal aktif');
}

/**
 * @param {keyof typeof CROWD} mode
 */
function setCrowdMode(mode) {
  const previousPeriod=portalState.crowd.period;
  portalState.crowdMode=mode;
  portalState.crowd=CROWD[portalState.crowdMode];
  for (let i=0; i<portalState.count; i++) portalClock[i]*=portalState.crowd.period/previousPeriod;
}

function resetPortals() {
  portalState.count = 0;
  portalState.paused = false;
}

/**
 * @param {number} sx
 * @param {number} sz
 */
function rebasePortals(sx, sz) {
  for (let i = 0; i < portalState.count; i++) {
    portalX[i] -= sx; portalZ[i] -= sz;
  }
}

/**
 * @param {number} px
 * @param {number} pz
 * @param {number} square
 */
function regroundPortals(px, pz, square) {
  for (let i=0; i<portalState.count; i++) if (distance2(portalX[i]-px,portalZ[i]-pz)<square) {
    portalY[i]=sampleTerrainHeightAndNormal(portalX[i],portalZ[i]);
  }
}

export {
  regroundPortals, resetPortals, portalState, rebasePortals, stepPortals, portalX, portalY,
  portalZ, portalYaw, portalClock, portalFlash, openPortal, openPortalRing, togglePortals,
  clearPortals, movePortals, setCrowdMode,
};
