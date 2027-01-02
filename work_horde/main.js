import {
  TAU, GPU_PART_CAP, GPU_PART_STATIC, GPU_PART_BURST, VOICE_CAP, MINION, WILD, WYVERN, GOLEM, BRUTE,
  ORC, MOB_MIX, REBASE_THRESHOLD, REBASE_STEP, THROW, LEAP, OGRE, ARCHER, MAGE, GOBLIN, SKELETON, WOLF,
  BOLT_CAP, BALANCE, FRIEND, RISEN, CORPSE, STOMP, WING_BUFFET, TAIL_SWIPE, SLAM, SHOOT, CAST, SMASH,
  SWEEP, UPHEAVAL, CLOBBER, PORTAL_LABEL, PITCH_LIMIT, STEP, CROWD, GROUND_SKIN,
} from './config/constants.js';
import { clamp, wrapAngle } from './core/math.js';
import {
  simulation, worldOrigin, waterSample, camera, player, deltaState, playerMotion, initSimulationHooks,
  bridgeSegIntact,
} from './core/state.js';
import { createRenderer } from './render/renderer.js';
import { getQualityPreset, WEATHER_CYCLE_ORDER, WEATHER_ORDER, WEATHER_PRESETS } from './config/weather.js';
import {
  advanceAutoWeather, getDisplayGamma, initWeatherHooks, loadDisplayGamma, resetArenaWeather,
  setDisplayGamma as storeDisplayGamma, setWeather, stepWeather, triggerLightning, weather,
} from './core/weather.js';
import {
  resetCombatEffects, regroundArea, rebaseBlasts, stepAgents, hasQueuedSkills, resolveSkills, blastAt,
  stepBlasts, stepBodies, combatStats, collideBodies, clearBlastHitsForUnit, startSkill,
} from './sim/combat.js';
import {
  resetPlayerMotion, resetPlayerSpells, resetPlayerPose, updateCamera, aimDistance, resetGrave,
  rebasePlayer, stepPlayer, stepGrave, stepSpells, grave, updateStaffPose, resolveAriseOrigin,
  corpseInRange, spellState, selectCorpse, keys, hitPlayer, pushPlayer, shakeAt, raiseCorpse,
} from './sim/player.js';
import {
  resetPortals, portalState, rebasePortals, stepPortals, openPortal, openPortalRing, togglePortals,
  clearPortals, movePortals, setCrowdMode,
} from './sim/portals.js';
import {
  resetBolts, resetMobShots, rebaseProjectiles, stepMobShots, boltAge, shotPool, shotSlots, shotType,
  shotX, shotY, shotZ, shotTeam, FIREBALL, shotLandX, shotLandZ, shotAge, shotFlight, ROCK, ARROW,
  shotKinds, ORB, shotCaster,
} from './sim/projectiles.js';
import {
  resetUnits, unitPool, counts, allocateAgent, rebaseUnits, buildHash, active, kind, x, z, y, species,
  yaw, state, skill, wyvPhase, WYV_DIVE_TELEGRAPH, WYV_DIVING, tumble, vx, vz, aimX, aimZ, wyvTimer,
  wyvPitch, wyvBank, WYV_GROUND, bySpecies, ogreCounts, wyvernCounts, goblinCounts, bruteCounts,
  orcCounts, hp, targetId, vy, tumbleAge, knockupFlag, specialCooldown, wyvFireCd, wyvAlt,
  wyvDiveStartX, wyvDiveStartZ, WYV_AIR, WYV_TAKEOFF,
} from './sim/units.js';
import { stepWyvern, floatWyvernCorpse } from './sim/wyvern.js';
import {
  resetDebris, rebaseDebris, stepDebris, debrisLife, debrisX, debrisY, debrisZ, debrisMaterial,
  debrisStats, spawnDebrisPiece, DEBRIS_WOOD_LOG, debrisActiveList, debrisVX, debrisVZ, debrisSleep,
  debrisInWater,
} from './world/debris.js';
import {
  resetCraterTerrain, recenterDeltaWindow, deltaTexture, markDeltaTextureUploaded,
} from './world/deltaChunks.js';
import {
  restoreAllDestructibles, updateStreamChunks, ensureSafeSpot, safePos, rebaseProps, stepProps,
  populateCentralProps, propStats, propType, propState, propX, propY, propZ, PROP_OAK, PROP_BUSH,
  propFallAngle, PROP_WALL, PROP_PILLAR, PROP_MONOLITH, PROP_PINE, loadedChunks, P_INTACT, propId,
  propHp, hitStaticRuin,
} from './world/props.js';
import {
  FORD_Z, sampleBedHeightAndNormal, RIVER_WATER_Y, sampleTerrainHeightAndNormal, BRIDGE_HALF_SPAN,
  BRIDGE_CROWN_Y, BRIDGE_X, BRIDGE_UX, BRIDGE_TX, BRIDGE_Z, BRIDGE_UZ, BRIDGE_TZ, bridgeDeckHeight,
  BRIDGE_SEG_LEN,
} from './world/terrain.js';
import {
  getWaterStats, initWaterSolver, markWaterTextureUploaded, recenterWaterWindow, sampleWaterAt,
  stepWater, syncWaterTerrain, waterDepthAt, waterState, waterTexture,
} from './world/water.js';
import {
  installAudioInput, isAudioEnabled, setAudioEnabled, setAudioPaused, setAudioVolume,
} from './audio/engine.js';
import { getSfxStats, initSfx, playSfx, playThunder } from './audio/sfx.js';
import { getRainStats, initAmbience, refreshRainBed, setRainIntensity } from './audio/ambience.js';

const $ = id => document.getElementById(id);
const canvas = $('world');
/** @type {ReturnType<typeof createRenderer>} */
let renderer;
let gpuParticleCount = GPU_PART_STATIC;
let accumulator = 0;

const cameraNames = ['Orang Ketiga','Orang Pertama','Bebas'];

let paused = false, ready = false, locked = false, lockPending = false, lockWarmup = 0;
let pendingDx = 0, pendingDy = 0, dragging = false, noticeUntil = 0;

function updateAudioControls() {
  const enabled = isAudioEnabled();
  for (const button of document.querySelectorAll('[data-action="audio"]')) {
    button.textContent=enabled ? 'Audio ON' : 'Audio OFF';
    button.setAttribute('aria-pressed',String(enabled));
  }
}

function resetArena() {
  worldOrigin.originX = 0; worldOrigin.originZ = 0; worldOrigin.rebaseCount = 0; simulation.tick = 0;
  resetCraterTerrain();
  resetArenaEffects();
  renderer.resetGpuBursts();
  accumulator = 0;
  resetPlayerMotion();
  resetUnits();
  combatStats.knockupActiveCount = 0;
  resetPortals();
  resetBolts();
  resetPlayerSpells();
  resetArenaWeather();
  restoreAllDestructibles();
  initWaterSolver();
  resetPlayerPose();
  updateStreamChunks(0, 0, true);
  updateCamera();
  syncControls();
}

function summon(amount) {
  let made = 0;
  const start = unitPool.spawnSerial;
  for (let i=0; i<amount && unitPool.freeCount; i++) {
    const angle = (start + i)*2.39996323;
    const radius = 2.7 + 1.11*Math.sqrt(i + Math.min(counts[MINION],70)*.46);
    ensureSafeSpot(player.x+Math.sin(angle)*radius, player.z+Math.cos(angle)*radius, 0.85, safePos);
    allocateAgent(MINION, safePos[0], safePos[1], Math.PI-angle);
    made++;
  }
  announce(made === amount ? `${made} prajurit tengkorak dipanggil` : `${made} prajurit dipanggil · kapasitas arena penuh`);
}

function spawnBoss(creature) {
  if (counts[WILD]>=portalState.crowd.cap || !unitPool.freeCount) { announce('Kapasitas unit liar penuh'); return; }
  const distance=camera.mode===2 ? aimDistance(creature===WYVERN ? 26 : 23) : creature===WYVERN ? 18 : creature===GOLEM ? 17 : creature===BRUTE ? 14 : 11;
  const px=camera.mode===2 ? camera.x+camera.fx*distance : player.x+Math.sin(camera.yaw)*distance;
  const pz=camera.mode===2 ? camera.z+camera.fz*distance : player.z-Math.cos(camera.yaw)*distance;
  ensureSafeSpot(px, pz, 2.2, safePos);
  const id=allocateAgent(WILD, safePos[0], safePos[1], -camera.yaw, creature);
  announce(creature===WYVERN ? 'Wyvern memasuki arena' : creature===GOLEM ? 'Golem memasuki arena' : creature===BRUTE ? 'Ogre memasuki arena' : 'Raksasa Tulang memasuki arena');
  return id;
}

function spawnOrc() {
  if (counts[WILD]>=portalState.crowd.cap || !unitPool.freeCount) { announce('Kapasitas unit liar penuh'); return; }
  const distance=camera.mode===2 ? aimDistance(20) : 9;
  const px=camera.mode===2 ? camera.x+camera.fx*distance : player.x+Math.sin(camera.yaw)*distance;
  const pz=camera.mode===2 ? camera.z+camera.fz*distance : player.z-Math.cos(camera.yaw)*distance;
  ensureSafeSpot(px, pz, 1.3, safePos);
  const id=allocateAgent(WILD, safePos[0], safePos[1], -camera.yaw, ORC);
  announce('Orc memasuki arena');
  return id;
}

function spawnCrowd() {
  let made=0;
  for (; made<40 && counts[WILD]<portalState.crowd.cap && unitPool.freeCount; made++) {
    const angle=made*TAU/40+simulation.time*.28, radius=19+made%5*3.1;
    ensureSafeSpot(player.x+Math.sin(angle)*radius, player.z+Math.cos(angle)*radius, 1.0, safePos);
    allocateAgent(WILD, safePos[0], safePos[1], angle+Math.PI, MOB_MIX[made%MOB_MIX.length]);
  }
  announce(made ? made+' musuh memasuki arena' : 'Kapasitas unit liar penuh');
}

function resetArenaEffects() {
  resetCombatEffects();
  resetMobShots();
  resetDebris();
  resetGrave();
}

function resetCraters() {
  resetCraterTerrain();
  resetArenaEffects();
  initWaterSolver();
  regroundArea(0,0,180);
  announce('Kawah arena dibersihkan');
}

function rebaseOrigin(sx, sz) {
  worldOrigin.originX += sx;
  worldOrigin.originZ += sz;
  worldOrigin.rebaseCount++;
  rebasePlayer(sx, sz);
  rebaseUnits(sx, sz);
  rebasePortals(sx, sz);
  rebaseProjectiles(sx, sz);
  rebaseBlasts(sx, sz);
  rebaseDebris(sx, sz);
  rebaseProps(sx, sz);
  renderer.rebaseGpuBursts(sx, sz);
}

function simulate(dt) {
  simulation.time += dt;
  simulation.tick++;
  stepWeather(dt);
  stepPlayer(dt);
  const focusX = camera.mode === 2 ? camera.x : player.x;
  const focusZ = camera.mode === 2 ? camera.z : player.z;
  if (Math.abs(focusX) > REBASE_THRESHOLD || Math.abs(focusZ) > REBASE_THRESHOLD) {
    const sx = Math.abs(focusX) > REBASE_THRESHOLD ? Math.sign(focusX) * REBASE_STEP * Math.floor(Math.abs(focusX) / REBASE_STEP) : 0;
    const sz = Math.abs(focusZ) > REBASE_THRESHOLD ? Math.sign(focusZ) * REBASE_STEP * Math.floor(Math.abs(focusZ) / REBASE_STEP) : 0;
    if (sx || sz) rebaseOrigin(sx, sz);
  }
  const fWX = (camera.mode === 2 ? camera.x : player.x) + worldOrigin.originX;
  const fWZ = (camera.mode === 2 ? camera.z : player.z) + worldOrigin.originZ;
  recenterDeltaWindow(fWX, fWZ);
  recenterWaterWindow(fWX, fWZ);
  updateStreamChunks(fWX, fWZ, false);
  stepPortals(dt);
  buildHash();
  stepAgents(dt, stepWyvern);
  if (hasQueuedSkills() || shotPool.count) buildHash();
  resolveSkills();
  stepMobShots(dt, blastAt);
  stepGrave(dt);
  stepBlasts(dt);
  stepProps(dt);
  stepWater(dt);
  stepBodies(dt, floatWyvernCorpse);
  if (combatStats.kineticCount) { buildHash(); collideBodies(); }
  stepSpells(dt);
  stepDebris(dt);
  playerMotion.cameraShake*=1-5.4*dt;
}

const CPU_WINDOW = 400, CPU_SAMPLES = 512;
const cpuTimes = new Float64Array(CPU_SAMPLES), cpuCosts = new Float64Array(CPU_SAMPLES);
let cpuMs = null, fps = 0;
let previousFrame = 0, lastHud = 0, hudFrames = 0, hudTime = 0;
let cpuHead = 0, cpuCount = 0, cpuTotal = 0, cpuTime = 0;
let benchmark = null;
const benchLog = [];

const FRAME_SAMPLES = 256;
const frameRing = new Float32Array(FRAME_SAMPLES), frameSort = new Float32Array(FRAME_SAMPLES);
let frameHead = 0, frameCount = 0, frameP95Ms = 0, frameMaxMs = 0;

function sampleCpu(elapsed, cost) {
  // Advance the sampling window only on live frames, including frames between physics steps.
  cpuTime+=elapsed;
  while (cpuCount && (cpuTimes[cpuHead] < cpuTime-CPU_WINDOW || cpuCount === CPU_SAMPLES)) {
    cpuTotal -= cpuCosts[cpuHead];
    cpuHead = (cpuHead+1)%CPU_SAMPLES;
    cpuCount--;
  }
  const tail = (cpuHead+cpuCount)%CPU_SAMPLES;
  cpuTimes[tail] = cpuTime;
  cpuCosts[tail] = cost;
  cpuTotal += cost;
  cpuMs = cpuTotal/++cpuCount;
  if (elapsed > 0 && elapsed < 250) {
    frameRing[frameHead] = elapsed;
    frameHead = (frameHead + 1) % FRAME_SAMPLES;
    if (frameCount < FRAME_SAMPLES) frameCount++;
  }
}
function computeFrameStats() {
  if (!frameCount) { frameP95Ms = 0; frameMaxMs = 0; return; }
  for (let i = 0; i < frameCount; i++) frameSort[i] = frameRing[i];
  frameSort.subarray(0, frameCount).sort();
  frameP95Ms = frameSort[Math.min(frameCount - 1, Math.floor(frameCount * 0.95))];
  frameMaxMs = frameSort[frameCount - 1];
}

const format = new Intl.NumberFormat('id-ID',{maximumFractionDigits:2,minimumFractionDigits:2});
const msText = ms => ms===null ? '—' : format.format(ms);
function announce(message) {
  $('notice').textContent=message;
  $('notice').hidden=false;
  noticeUntil=performance.now()+2350;
}
function syncControls() {
  $('cameraMode').textContent=`${cameraNames[camera.mode]} · V`;
  $('cross').hidden=camera.mode===2 || paused;
  for (const control of document.querySelectorAll('[data-action="portalPause"]')) {
    control.textContent=portalState.paused ? 'Resume Portal' : 'Pause Portal';
    control.setAttribute('aria-pressed',String(portalState.paused));
  }
  for (const control of document.querySelectorAll('[data-mode]')) {
    control.value=control.dataset.mode==='arise' ? spellState.ariseMode : control.dataset.mode==='portal' ? portalState.mode : control.dataset.mode==='weather' ? (weather.autoMode ? 'auto' : weather.targetId) : portalState.crowdMode;
  }
}
let lastGraveLabel='';
function updateHud(now) {
  if (noticeUntil && now>=noticeUntil) { $('notice').hidden=true; noticeUntil=0; }
  $('hit').style.opacity=player.hit;
  const graveLabel=spellState.graveCooldown>0 ? `Grave Blast · ${spellState.graveCooldown.toFixed(1)} dtk` : 'Grave Blast · Q';
  if (graveLabel!==lastGraveLabel) {
    lastGraveLabel=graveLabel;
    $('graveButton').textContent=graveLabel;
  }
  if (now-lastHud<230) return;
  lastHud=now;
  fps=hudTime ? 1000*hudFrames/hudTime : 0;
  hudFrames=hudTime=0;
  $('fps').textContent=fps.toFixed(0);
  $('gpu').textContent=msText(renderer.gpuMs);
  $('gpu').parentElement.title=renderer.hasGpuTimer ? 'Waktu render dari query GPU asinkron' : 'Timer GPU tidak tersedia di browser ini';
  computeFrameStats();
  $('cpu').textContent=msText(cpuMs);
  $('frameStats').textContent=`${msText(frameP95Ms)} / ${msText(frameMaxMs)}`;
  $('draws').textContent=renderer.drawCalls;
  $('minions').textContent=counts[MINION];
  $('wild').textContent=bySpecies[WOLF][WILD];
  $('wildOgre').textContent=ogreCounts[WILD];
  $('corpseOgre').textContent=ogreCounts[CORPSE];
  $('risenOgre').textContent=ogreCounts[RISEN];
  $('golemCounts').textContent=speciesBreakdown(GOLEM);
  $('orcCounts').textContent=speciesBreakdown(ORC);
  $('bruteCounts').textContent=speciesBreakdown(BRUTE);
  let wyvAir=0, wyvGnd=0;
  if (wyvernCounts[WILD]+wyvernCounts[RISEN]>0) {
    for (let i=0; i<unitPool.activeCount; i++) {
      const id=active[i];
      if (species[id]===WYVERN && kind[id]!==CORPSE) {
        if (wyvPhase[id]===WYV_GROUND) wyvGnd++; else wyvAir++;
      }
    }
  }
  $('wyvernCounts').textContent=speciesBreakdown(WYVERN)+((wyvAir+wyvGnd)>0 ? ` (${wyvAir}↑/${wyvGnd}↓)` : '');
  $('archerCounts').textContent=speciesBreakdown(ARCHER);
  $('mageCounts').textContent=speciesBreakdown(MAGE);
  $('projectiles').textContent=projectileBreakdown();
  $('intensity').textContent=portalState.crowd.label;
  $('craters').textContent=`${deltaState.craterCount} / ${deltaState.chunkCount}`;
  $('destroyedProps').textContent=`${propStats.destroyedTrees} / ${propStats.destroyedBridgeSegments} / ${propStats.destroyedStone}`;
  $('debris').textContent=`${debrisStats.active} / ${debrisStats.sleeping}`;
  $('waterStats').textContent=`${waterState.activeCells} / ${msText(waterState.cpuMs)}`;
  $('kinetic').textContent=combatStats.kineticCount;
  $('knockupStats').textContent=combatStats.knockupActiveCount;
  const distOrigin = Math.round(Math.hypot(player.x + worldOrigin.originX, player.z + worldOrigin.originZ));
  $('originStats').textContent=`${distOrigin} m / ${worldOrigin.rebaseCount}`;
  $('culledStats').textContent=renderer.culledCount;
  $('wildGoblin').textContent=goblinCounts[WILD];
  $('corpses').textContent=speciesCounts(CORPSE);
  $('risen').textContent=speciesCounts(RISEN);
  $('portals').textContent=portalState.paused ? `0/10 · ${portalState.count} dijeda` : `${portalState.count}/10`;
  $('total').textContent=unitPool.activeCount;
  $('envProps').textContent=`${propStats.trees} / ${propStats.ruins}`;
  gpuParticleCount = renderer.countGpuParticles();
  $('gpuParticles').textContent=gpuParticleCount;
  const shLabel=renderer.shadow.active ? `${renderer.shadow.size}²` : 'skip';
  const iblShort=renderer.ibl.useRgbM ? 'RGBM' : 'RGBA16F';
  $('weatherStats').textContent=`${weather.autoMode ? 'Otomatis · ' : ''}${WEATHER_PRESETS[weather.targetId].label} · ${shLabel} · ${iblShort}`;
  $('renderDpr').textContent=`${format.format(renderer.dpr)}×`;
  $('health').textContent=`${player.hp} HP`;
  $('hits').textContent=`· ${player.hits} serangan`;
  $('hpFill').style.transform=`scaleX(${player.hp/100})`;
}
function speciesCounts(type) {
  return bySpecies[WOLF][type]+' / '+goblinCounts[type];
}
function speciesBreakdown(creature) {
  const count=bySpecies[creature];
  return count[WILD]+' / '+count[CORPSE]+' / '+count[RISEN];
}
function projectileBreakdown() {
  let spells=Number(grave.age>0);
  for (let i=0; i<BOLT_CAP; i++) spells+=Number(boltAge[i]>0);
  return shotKinds[ARROW]+' / '+shotKinds[ORB]+' / '+shotKinds[ROCK]+' / '+shotKinds[FIREBALL]+' / '+spells;
}
function populationLog() {
  let wyvAir=0, wyvGnd=0;
  if (wyvernCounts[WILD]+wyvernCounts[RISEN]>0) {
    for (let i=0; i<unitPool.activeCount; i++) {
      const id=active[i];
      if (species[id]===WYVERN && kind[id]!==CORPSE) {
        if (wyvPhase[id]===WYV_GROUND) wyvGnd++; else wyvAir++;
      }
    }
  }
  return 'Intensitas '+portalState.crowd.label+' · Liar / Jasad / Bangkit · Serigala '+speciesBreakdown(WOLF)+
    ' · Goblin '+speciesBreakdown(GOBLIN)+' · Orc '+speciesBreakdown(ORC)+
    ' · Raksasa '+speciesBreakdown(OGRE)+' · Golem '+speciesBreakdown(GOLEM)+' · Ogre '+speciesBreakdown(BRUTE)+
    ' · Wyvern '+speciesBreakdown(WYVERN)+' ('+wyvAir+'U/'+wyvGnd+'D)'+
    ' · Pemanah '+speciesBreakdown(ARCHER)+' · Penyihir '+speciesBreakdown(MAGE)+
    ' · Proyektil (panah / sihir / batu / api / mantra) '+projectileBreakdown()+
    ' · Total unit aktif '+unitPool.activeCount+' · Pohon / Reruntuhan '+propStats.trees+' / '+propStats.ruins+
    ' · GPU Particles '+gpuParticleCount+
    ' · Kawah / Chunk aktif '+deltaState.craterCount+' / '+deltaState.chunkCount+
    ' · Objek hancur (phn/jmb/batu) '+propStats.destroyedTrees+' / '+propStats.destroyedBridgeSegments+' / '+propStats.destroyedStone+
    ' · Puing aktif / tidur '+debrisStats.active+' / '+debrisStats.sleeping+
    ' · Air aktif / CPU air ms '+waterState.activeCells+' / '+msText(waterState.cpuMs)+
    ' · Jarak origin / rebase '+Math.round(Math.hypot(player.x+worldOrigin.originX,player.z+worldOrigin.originZ))+' m / '+worldOrigin.rebaseCount+
    ' · Culled '+renderer.culledCount+
    ' · Cuaca '+(weather.autoMode ? 'Otomatis · ' : '')+WEATHER_PRESETS[weather.targetId].label+' · Shadow '+(renderer.shadow.active ? renderer.shadow.size+'² ('+renderer.shadowDrawCalls+' calls)' : 'skip')+' · IBL '+renderer.ibl.format+
    ' · Frame p95 / max ms '+msText(frameP95Ms)+' / '+msText(frameMaxMs)+
    ' · Airborne / Tumbling '+combatStats.kineticCount+' · Knockup aktif '+combatStats.knockupActiveCount+' · Transfer momentum '+combatStats.chainHits;
}
function scenario() {
  const ogres=ogreCounts[WILD]+ogreCounts[RISEN];
  const golems=bySpecies[GOLEM][WILD]+bySpecies[GOLEM][RISEN];
  const brutes=bruteCounts[WILD]+bruteCounts[RISEN];
  const wyverns=wyvernCounts[WILD]+wyvernCounts[RISEN];
  const orcs=orcCounts[WILD]+orcCounts[RISEN];
  if (!portalState.count && !unitPool.activeCount) return 'Dunia Kosong';
  return counts[MINION]+' minion + '+portalState.count+' portal '+portalState.crowd.label+' '+PORTAL_LABEL[portalState.mode]+
    (orcs ? ' + '+orcs+' Orc' : '')+(ogres ? ' + '+ogres+' Raksasa' : '')+
    (golems ? ' + '+golems+' Golem' : '')+(brutes ? ' + '+brutes+' Ogre' : '')+
    (wyverns ? ' + '+wyverns+' Wyvern' : '');
}
function startBenchmark() {
  if (benchmark) return;
  benchmark={name:scenario(),warmUntil:performance.now()+1000,frames:0,elapsed:0,cpu:0,draws:0,shDraws:0,gpu:0,gpuFrames:0,
    recording:false,drainUntil:0};
  $('measure').disabled=true;
  $('measureStatus').textContent='Pemanasan 1 dtk…';
}
function sampleBenchmark(now, elapsed, cpu) {
  if (!benchmark || now<benchmark.warmUntil) return;
  if (benchmark.drainUntil) {
    if (now<benchmark.drainUntil && renderer.hasPendingSample(benchmark)) return;
    const b=benchmark;
    benchLog.push(`${b.name} · ${(b.elapsed/1000).toFixed(1)} dtk · ${msText(1000*b.frames/b.elapsed)} FPS · GPU ${msText(b.gpuFrames ? b.gpu/b.gpuFrames : null)} ms (${b.gpuFrames} sampel) · CPU AI/physics ${msText(b.cpu/b.frames)} ms · ${msText(b.draws/b.frames)} draw calls (shadow ${msText(b.shDraws/b.frames)}) · ${populationLog()}`);
    if (benchLog.length>8) benchLog.shift();
    $('measureStatus').textContent=`${b.name} · pengukuran selesai`;
    $('measure').disabled=false;
    benchmark=null;
    return;
  }
  const b=benchmark;
  if (!b.recording) {
    b.recording=true;
    $('measureStatus').textContent='Mengukur selama 10 dtk…';
    return;
  }
  b.frames++;
  b.elapsed+=elapsed;
  b.cpu+=cpu;
  b.draws+=renderer.drawCalls;
  b.shDraws+=renderer.shadowDrawCalls;
  if (b.elapsed>=10000) { b.recording=false; b.drainUntil=now+1200; }
}
function cancelBenchmark() {
  if (!benchmark) return;
  benchmark=null;
  $('measure').disabled=false;
  $('measureStatus').textContent='Pengukuran terhenti';
}
async function copyLog() {
  const log=[
    'Medan Arwah | Tahap 1.9.1',
    `${canvas.width}×${canvas.height} · DPR ${format.format(renderer.dpr)} · Gamma ${format.format(getDisplayGamma())} · ${$('quality').value} · ${cameraNames[camera.mode]}`,
    `${scenario()} · ${populationLog()}`,
    `${msText(fps)} FPS · GPU ${msText(renderer.gpuMs)} ms · CPU AI/physics ${msText(cpuMs)} ms · p95 ${msText(frameP95Ms)} / max ${msText(frameMaxMs)} ms · ${renderer.drawCalls} draw calls (shadow ${renderer.shadowDrawCalls})`,
    ...benchLog
  ].join('\n');
  try {
    await navigator.clipboard.writeText(log);
    announce('Log metrik disalin');
  } catch {
    const field=document.createElement('textarea');
    const parent=paused ? $('pause').firstElementChild : document.body;
    field.value=log;
    field.style.cssText='position:fixed;left:-9999px;top:0';
    parent.append(field);
    field.select();
    const copied=document.execCommand('copy');
    field.remove();
    announce(copied ? 'Log metrik disalin' : 'Clipboard tidak tersedia');
  }
}

function queueLook(dx,dy) {
  if (!Number.isFinite(dx) || !Number.isFinite(dy) || Math.abs(dx)>250 || Math.abs(dy)>250) return;
  pendingDx+=clamp(dx,-120,120);
  pendingDy+=clamp(dy,-120,120);
}
function applyLook() {
  if (!pendingDx && !pendingDy) return;
  const sensitivity=Number($('sensitivity').value)*.0025;
  camera.yaw=wrapAngle(camera.yaw+clamp(pendingDx,-120,120)*sensitivity);
  const dy=clamp(pendingDy,-120,120)*($('invert').checked ? 1 : -1);
  camera.pitch=clamp(camera.pitch+dy*sensitivity,-PITCH_LIMIT,PITCH_LIMIT);
  pendingDx=pendingDy=0;
  updateCamera();
}
function cycleCamera() {
  if (paused) return;
  applyLook();
  camera.mode=(camera.mode+1)%3;
  if (camera.mode===2) { camera.y+=.25; player.speed=0; }
  updateCamera();
  syncControls();
}
async function requestLock() {
  const canLock=()=>ready && !paused && !document.hidden && document.pointerLockElement!==canvas;
  if (!canLock() || lockPending || !canvas.requestPointerLock) return;
  lockPending=true;
  const fallback=()=>{ if (canLock()) return canvas.requestPointerLock(); };
  try {
    let result;
    try { result=canvas.requestPointerLock({unadjustedMovement:true}); }
    catch { await fallback(); return; }
    await result?.catch(fallback);
  } catch { /* Middle-button drag still works without Pointer Lock. */ }
  finally { lockPending=false; }
}
function setPause(value) {
  if (paused===value || !ready) return;
  paused=value;
  $('pause').hidden=!value;
  $('hud').inert=value;
  accumulator=pendingDx=pendingDy=0;
  spellState.firing=dragging=player.jump=false;
  spellState.boltRequested=spellState.ariseRequested=spellState.graveRequested=false;
  keys.clear();
  if (value) {
    cancelBenchmark();
    if (document.pointerLockElement===canvas) document.exitPointerLock();
    $('resume').focus({preventScroll:true});
  } else canvas.focus({preventScroll:true});
  setAudioPaused(value);
  syncControls();
}
function selectTab(settings) {
  $('arenaTab').setAttribute('aria-selected',String(!settings));
  $('settingsTab').setAttribute('aria-selected',String(settings));
  $('arenaTab').tabIndex=settings ? -1 : 0;
  $('settingsTab').tabIndex=settings ? 0 : -1;
  $('settingsPane').hidden=!settings;
  $('arenaPane').hidden=settings;
}
function updateMetricsMaxHeight() {
  const panel=$('metrics');
  if (panel.hidden) return;
  const top=panel.getBoundingClientRect().top;
  const bottomTop=$('bottomHud').getBoundingClientRect().top;
  if (bottomTop>top) {
    panel.style.maxHeight=Math.max(140,Math.floor(bottomTop-top-12))+'px';
  }
}
function toggleMetrics() {
  $('metrics').hidden=!$('metrics').hidden;
  $('metricsToggle').setAttribute('aria-expanded',String(!$('metrics').hidden));
  updateMetricsMaxHeight();
  lastHud=0;
}
const focusCanvas = () => canvas.focus({preventScroll:true});
function syncDisplayGamma(gamma) {
  const slider = $('gamma');
  const output = $('gammaValue');
  if (slider) slider.value = gamma.toFixed(2);
  if (output) output.value = format.format(gamma);
  return gamma;
}

function setDisplayGamma(value, persist = true) {
  return syncDisplayGamma(storeDisplayGamma(value, persist));
}

function installControls() {
  $('graveButton').title=`Grave Blast · cooldown ${format.format(BALANCE.graveBlast.cooldown)} dtk`;
  $('openMenu').onclick=()=>setPause(true);
  $('resume').onclick=()=>{ setPause(false); requestLock(); };
  $('cameraMode').onclick=()=>{ cycleCamera(); focusCanvas(); };
  $('arenaTab').onclick=()=>selectTab(false);
  $('settingsTab').onclick=()=>selectTab(true);
  $('sensitivity').oninput=()=>{ $('sensitivityValue').value=`${format.format(Number($('sensitivity').value))}×`; };
  syncDisplayGamma(loadDisplayGamma());
  $('gamma').oninput=()=>setDisplayGamma($('gamma').value,true);
  $('gammaReset').onclick=()=>{ setDisplayGamma(1.0,true); announce('Gamma · 1,00'); };
  $('metricsToggle').onclick=toggleMetrics;
  $('measure').onclick=startBenchmark;
  $('sfxVolume').oninput=()=>setAudioVolume(Number($('sfxVolume').value)*.01);
  setRainIntensity(weather.active.rainIntensity);
  installAudioInput(graph => {
    initSfx(graph);
    initAmbience(graph);
  }, refreshRainBed);
  const actions={one:()=>openPortal(aimDistance),ring:openPortalRing,portalPause:togglePortals,clear:clearPortals,
  returnCenter:()=>{
    if (worldOrigin.originX || worldOrigin.originZ) rebaseOrigin(-worldOrigin.originX, -worldOrigin.originZ);
    player.x = 0; player.z = 0; player.y = sampleTerrainHeightAndNormal(0, 0); player.vy = 0;
    playerMotion.vx = playerMotion.vz = 0; playerMotion.grounded = true;
    recenterDeltaWindow(0, 0); recenterWaterWindow(0, 0); updateStreamChunks(0, 0, true);
    updateCamera(); announce('Kembali ke tengah medan');
  },
  movePortals,
  reset:()=>{
    resetArena(); announce('Arena dikosongkan');
  },craters:resetCraters,orc:()=>{ applyLook(); spawnOrc(); },ogre:()=>{ applyLook(); spawnBoss(OGRE); },
  golem:()=>{ applyLook(); spawnBoss(GOLEM); },brute:()=>{ applyLook(); spawnBoss(BRUTE); },wyvern:()=>{ applyLook(); spawnBoss(WYVERN); },crowd:spawnCrowd,grave:()=>{
    if (!paused) spellState.graveRequested=true;
  },audio:()=>{
    setAudioEnabled(!isAudioEnabled());
    updateAudioControls();
  },copy:copyLog};
  for (const button of document.querySelectorAll('[data-action]')) button.onclick=()=>{
    actions[button.dataset.action]();
    if (!paused && button.dataset.action!=='copy') focusCanvas();
  };
  for (const button of document.querySelectorAll('[data-add]')) button.onclick=()=>{
    summon(Number(button.dataset.add));
    if (!paused) focusCanvas();
  };
  for (const control of document.querySelectorAll('[data-mode]')) control.onchange=()=>{
    if (control.dataset.mode==='arise') spellState.ariseMode=control.value;
    else if (control.dataset.mode==='portal') portalState.mode=control.value;
    else if (control.dataset.mode==='weather') {
      setWeather(control.value, false);
      announce(control.value === 'auto' ? `Cuaca · Otomatis (${WEATHER_PRESETS[weather.targetId].label})` : `Cuaca · ${WEATHER_PRESETS[control.value].label}`);
    } else {
      setCrowdMode(control.value);
    }
    syncControls();
    if (!paused) focusCanvas();
  };
  canvas.addEventListener('contextmenu',event=>event.preventDefault());
  canvas.addEventListener('mousedown',event=>{
    if (paused || !ready) return;
    event.preventDefault();
    focusCanvas();
    if (event.button===1) { dragging=true; return; }
    if (event.button===2) { spellState.ariseRequested=true; return; }
    if (event.button!==0) return;
    spellState.boltRequested=spellState.firing=true;
    requestLock();
  });
  window.addEventListener('mouseup',event=>{
    if (event.button===0) spellState.firing=false;
    if (event.button===1) dragging=false;
  });
  document.addEventListener('mousemove',event=>{
    if (paused || (!locked && !dragging)) return;
    if (locked && lockWarmup>0) { lockWarmup--; return; }
    queueLook(event.movementX,event.movementY);
  });
  document.addEventListener('pointerlockchange',()=>{
    const wasLocked=locked;
    locked=document.pointerLockElement===canvas;
    pendingDx=pendingDy=0;
    lockWarmup=locked ? 2 : 0;
    if (locked && paused) document.exitPointerLock();
    if (wasLocked && !locked) setPause(true);
  });
  window.addEventListener('blur',()=>setPause(true));
  document.addEventListener('visibilitychange',()=>{ if (document.hidden) setPause(true); });
  window.addEventListener('keydown',event=>{
    if (!ready || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.code==='Escape') {
      event.preventDefault();
      if (!event.repeat) setPause(!paused);
      return;
    }
    if (paused) {
      if ((event.code==='ArrowLeft' || event.code==='ArrowRight') && event.target.getAttribute('role')==='tab') {
        event.preventDefault();
        const settings=event.target===$('arenaTab');
        selectTab(settings);
        $(settings ? 'settingsTab' : 'arenaTab').focus();
      }
      if (event.code==='Tab') {
        const visibleControls=Array.from($('pause').querySelectorAll('button,input,select')).filter(control=>control.tabIndex>=0 && control.offsetWidth);
        const first=visibleControls[0], last=visibleControls.at(-1);
        if (event.shiftKey && document.activeElement===first) { event.preventDefault(); last.focus(); }
        if (!event.shiftKey && document.activeElement===last) { event.preventDefault(); first.focus(); }
      }
      return;
    }
    if (event.target.closest?.('input,select,textarea,[contenteditable]') || event.code==='Space' && event.target.closest?.('button')) return;
    const code=event.code;
    if (code==='Space') { event.preventDefault(); if (!event.repeat) player.jump=true; }
    keys.add(code);
    if (event.repeat) return;
    if (code==='KeyV') cycleCamera();
    if (code==='KeyP') { applyLook(); openPortal(aimDistance); }
    if (code==='KeyE') spellState.ariseRequested=true;
    if (code==='KeyQ') spellState.graveRequested=true;
  });
  window.addEventListener('keyup',event=>keys.delete(event.code));
}

function frame(now) {
  if (!ready) return;
  const elapsed=previousFrame ? now-previousFrame : 0;
  previousFrame=now;
  const before=paused ? 0 : performance.now();
  if (renderer.resize(getQualityPreset($('quality').value))) updateMetricsMaxHeight();
  if (!paused) {
    applyLook();
    accumulator+=clamp(elapsed*.001,0,.05);
    while (accumulator>=STEP) { simulate(STEP); accumulator-=STEP; }
  }
  if (renderer.uploadDeltaTexture(deltaTexture)) markDeltaTextureUploaded();
  if (renderer.uploadWaterTexture(waterTexture)) markWaterTextureUploaded();
  updateStaffPose();
  if (counts[CORPSE] && !paused) resolveAriseOrigin();
  renderer.prepareFrame(paused);
  const cpu=paused ? 0 : performance.now()-before;
  if (!paused) sampleCpu(elapsed,cpu);
  renderer.render(benchmark?.recording ? benchmark : null);
  if (elapsed>0) { hudFrames++; hudTime+=elapsed; }
  sampleBenchmark(now,elapsed,cpu);
  updateHud(now);
  requestAnimationFrame(frame);
}

function showFatal(message) {
  ready=false;
  $('fatal').textContent=message;
  $('fatal').hidden=false;
}
canvas.addEventListener('webglcontextlost',event=>{
  event.preventDefault();
  showFatal('Konteks WebGL2 terputus. Muat ulang halaman untuk memulai arena.');
});

initSimulationHooks({
  emitGpuBurst: (x, y, z, count, type, dx, dy, dz, speed) => renderer.emitGpuBurst(x, y, z, count, type, dx, dy, dz, speed),
  playSfx, sampleWaterAt, waterDepthAt, syncWaterTerrain, announce, syncControls,
  isSandbox: () => $('sandbox').checked,
  hitPlayer, pushPlayer, shakeAt, updateCamera, clearBlastHitsForUnit,
});

try {
  const ruinPoints = populateCentralProps();
  // Reset repopulates props against water depths from the initial solver window.
  initWaterSolver();
  renderer = createRenderer(canvas, getQualityPreset($('quality').value), ruinPoints);
  initWeatherHooks({
    onBake: renderer.bakeIblSlot,
    onTransitionEnd: renderer.finishIblTransition,
    onRain: setRainIntensity,
    onThunder: playThunder,
    onSelection: () => { if (ready) syncControls(); },
  });
  resetArena();
  installControls();
  ready=true;
  window.__hordeDebug = {
    getState: () => ({
      originX: worldOrigin.originX, originZ: worldOrigin.originZ, rebaseCount: worldOrigin.rebaseCount, simTime: simulation.time, simTick: simulation.tick, paused,
      player: { x: player.x, y: player.y, z: player.z, wx: player.x + worldOrigin.originX, wz: player.z + worldOrigin.originZ, vy: player.vy, grounded: playerMotion.grounded, hp: player.hp, hits: player.hits, knockupImmunity: playerMotion.knockupImmunity },
      camera: { mode: camera.mode, x: camera.x, y: camera.y, z: camera.z, yaw: camera.yaw, pitch: camera.pitch },
      counts: { minions: counts[MINION], wild: counts[WILD], corpses: counts[CORPSE], risen: counts[RISEN], total: unitPool.activeCount, portals: portalState.count },
      bySpecies: {
        wolf: Array.from(bySpecies[WOLF]), goblin: Array.from(bySpecies[GOBLIN]), ogre: Array.from(bySpecies[OGRE]),
        skeleton: Array.from(bySpecies[SKELETON]), golem: Array.from(bySpecies[GOLEM]),
        archer: Array.from(bySpecies[ARCHER]), mage: Array.from(bySpecies[MAGE]),
        orc: Array.from(bySpecies[ORC]), brute: Array.from(bySpecies[BRUTE]), wyvern: Array.from(bySpecies[WYVERN])
      },
      knockupActiveCount: combatStats.knockupActiveCount, kineticCount: combatStats.kineticCount,
      shotKinds: Array.from(shotKinds),
      gpuPartCap: GPU_PART_CAP, gpuPartBurstCap: GPU_PART_BURST, gpuParticleCount,
      craterCount: deltaState.craterCount, chunkCount: deltaState.chunkCount,
      destroyed: { tree: propStats.destroyedTrees, bridge: propStats.destroyedBridgeSegments, stone: propStats.destroyedStone },
      debris: { active: debrisStats.active, sleeping: debrisStats.sleeping, total: debrisStats.total },
      water: { ...waterState },
      culledCount: renderer.culledCount, drawCalls: renderer.drawCalls, shadowDrawCalls: renderer.shadowDrawCalls, cpuMs, gpuMs: renderer.gpuMs, fps, frameP95Ms, frameMaxMs,
      bridgeSegIntact: Array.from(bridgeSegIntact),
      balance: BALANCE, crowdCalm: CROWD.calm, voiceCap: VOICE_CAP,
      propCount: propStats.count, loadedChunkCount: loadedChunks.size,
      fallingCount: propStats.falling,
      gamma: getDisplayGamma(),
      weather: {
        currentId: weather.currentId, targetId: weather.targetId,
        label: WEATHER_PRESETS[weather.targetId].label,
        autoMode: weather.autoMode, autoTimer: weather.autoTimer,
        autoInterval: weather.autoInterval, cycleOrder: WEATHER_CYCLE_ORDER.slice(),
        transitioning: weather.transitioning, transitionT: weather.transitionT,
        wetness: weather.active.wetness, rainIntensity: weather.active.rainIntensity,
        storminess: weather.active.storminess, shadowStrength: weather.active.shadowStrength,
        exposure: weather.active.exposure, iblIntensity: weather.active.iblIntensity,
        windDir: weather.active.windDir.slice(), windStrength: weather.active.windStrength,
        sunDir: weather.active.sunDir.slice(), shadowLightDir: renderer.shadow.getLightDir(),
        lightningFlash: weather.lightningFlash, lightningCount: weather.lightningCount,
        thunderScheduledCount: weather.thunderScheduledCount, thunderQueueLen: weather.thunderPending
      },
      shadow: {
        size: renderer.shadow.size, active: renderer.shadow.active, drawCalls: renderer.shadowDrawCalls,
        format: renderer.shadow.format, snappedCenter: renderer.shadow.getSnappedCenter(), hasNaN: renderer.shadow.hasNaN,
        extent: renderer.shadow.extent
      },
      ibl: {
        format: renderer.ibl.format, useRgbM: renderer.ibl.useRgbM, maxTextureUnits: renderer.ibl.maxTextureUnits,
        bakes: renderer.ibl.bakes, blend: weather.iblBlend, ready: renderer.ibl.ready
      },
      audio: { on: isAudioEnabled(), ...getSfxStats(), ...getRainStats() }
    }),
    setWeather: (id, instant = false) => setWeather(id, instant),
    setGamma: (v, persist = true) => setDisplayGamma(v, persist),
    advanceAutoWeather: () => advanceAutoWeather(),
    triggerLightning: () => { triggerLightning(); return { flash: weather.lightningFlash, dir: weather.lightningDir.slice(), thunderQueueLen: weather.thunderPending }; },
    getWeatherPresets: () => WEATHER_ORDER.slice(),
    getHudOverlap: () => {
      const ids = ['identity', 'meters', 'metrics', 'vitals', 'toolbar'];
      const rects = [];
      for (const id of ids) {
        const el = $(id);
        if (!el || el.hidden) continue;
        const r = el.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        rects.push({ id, left: r.left, top: r.top, right: r.right, bottom: r.bottom });
      }
      const overlaps = [];
      let maxPx = 0;
      for (let i = 0; i < rects.length; i++) {
        for (let j = i + 1; j < rects.length; j++) {
          const a = rects[i], b = rects[j];
          const ox = Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left));
          const oy = Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
          if (ox > 0.5 && oy > 0.5) {
            const area = Math.round(ox * oy);
            maxPx = Math.max(maxPx, Math.round(Math.min(ox, oy)));
            overlaps.push({ a: a.id, b: b.id, ox: Math.round(ox), oy: Math.round(oy), area });
          }
        }
      }
      return { maxPx, overlaps, rects };
    },
    setPose: (wx, wz, yawAng, pitchAng, mode = 0) => {
      camera.mode = mode;
      const lx = wx - worldOrigin.originX, lz = wz - worldOrigin.originZ;
      player.x = lx; player.z = lz; player.y = sampleTerrainHeightAndNormal(lx, lz);
      player.vy = 0; playerMotion.vx = playerMotion.vz = 0; playerMotion.grounded = true;
      camera.yaw = yawAng; camera.pitch = pitchAng;
      if (mode === 2) { camera.x = lx; camera.z = lz; camera.y = player.y + 8; }
      updateCamera(); syncControls();
    },
    blastWorld: (wx, wz, radius = BALANCE.graveBlast.radius, depth = 2.35, power = 610) => {
      blastAt(wx - worldOrigin.originX, wz - worldOrigin.originZ, radius, depth, power, FRIEND);
    },
    sampleWaterWorld: (wx, wz) => {
      sampleWaterAt(wx - worldOrigin.originX, wz - worldOrigin.originZ, waterSample);
      return { depth: waterSample[0], surfaceY: waterSample[1], vx: waterSample[2], vz: waterSample[3] };
    },
    bridgeDeckWorld: (wx, wz) => bridgeDeckHeight(wx - worldOrigin.originX, wz - worldOrigin.originZ),
    bedHeightWorld: (wx, wz) => sampleBedHeightAndNormal(wx - worldOrigin.originX, wz - worldOrigin.originZ),
    findProps: (type, limit = 10) => {
      const out = [];
      for (let i = 0; i < propStats.count && out.length < limit; i++) {
        if (propType[i] !== type || propState[i] !== P_INTACT) continue;
        out.push({ idx: i, id: propId[i], wx: propX[i] + worldOrigin.originX, wy: propY[i], wz: propZ[i] + worldOrigin.originZ, hp: propHp[i], state: propState[i] });
      }
      return out;
    },
    getPropState: idx => ({ type: propType[idx], state: propState[idx], hp: propHp[idx], fallAngle: propFallAngle[idx], wx: propX[idx] + worldOrigin.originX, wz: propZ[idx] + worldOrigin.originZ }),
    hitStaticRuinWorld: (wx, wy, wz, r = 0.5) => hitStaticRuin(wx - worldOrigin.originX, wy, wz - worldOrigin.originZ, r),
    spawnUnitWorld: (wx, wz, type = MINION, speciesType = SKELETON) => {
      const id = allocateAgent(type, wx - worldOrigin.originX, wz - worldOrigin.originZ, 0, speciesType);
      return id;
    },
    getAgent: id => id < 0 ? null : ({ kind: kind[id], species: species[id], hp: hp[id], state: state[id], skill: skill[id], targetId: targetId[id], x: x[id], y: y[id], z: z[id], wx: x[id]+worldOrigin.originX, wz: z[id]+worldOrigin.originZ, aimWX: aimX[id]+worldOrigin.originX, aimWZ: aimZ[id]+worldOrigin.originZ, vx: vx[id], vy: vy[id], vz: vz[id], tumble: tumble[id], tumbleAge: tumbleAge[id], knockup: knockupFlag[id], specialCooldown: specialCooldown[id], wyvPhase: wyvPhase[id], wyvTimer: wyvTimer[id], wyvFireCd: wyvFireCd[id], wyvAlt: wyvAlt[id], wyvBank: wyvBank[id], wyvDiveStartWX: wyvDiveStartX[id]+worldOrigin.originX, wyvDiveStartWZ: wyvDiveStartZ[id]+worldOrigin.originZ }),
    getFireballs: () => {
      const out = [];
      for (let s = 0; s < shotPool.count; s++) {
        const i = shotSlots[s];
        if (shotType[i] !== FIREBALL) continue;
        out.push({ slot: i, wx: shotX[i]+worldOrigin.originX, wy: shotY[i], wz: shotZ[i]+worldOrigin.originZ, landWX: shotLandX[i]+worldOrigin.originX, landWZ: shotLandZ[i]+worldOrigin.originZ, age: shotAge[i], flight: shotFlight[i], side: shotTeam[i], caster: shotCaster[i] });
      }
      return out;
    },
    setWyvPhase: (id, ph, t = 0) => {
      if (id < 0 || species[id] !== WYVERN) return false;
      wyvPhase[id] = ph; wyvTimer[id] = t;
      if (ph === WYV_GROUND) { y[id] = sampleTerrainHeightAndNormal(x[id], z[id]) + GROUND_SKIN; wyvPitch[id] = wyvBank[id] = 0; }
      return true;
    },
    emitGpuBurstAtWorld: (wx, wy, wz, count, type) => renderer.emitGpuBurst(wx - worldOrigin.originX, wy, wz - worldOrigin.originZ, count, type),
    triggerSkill: (id, action, wx, wz) => {
      if (id < 0 || !kind[id]) return false;
      const lx = wx !== undefined ? wx - worldOrigin.originX : x[id] + Math.sin(yaw[id]) * 2.0;
      const lz = wz !== undefined ? wz - worldOrigin.originZ : z[id] + Math.cos(yaw[id]) * 2.0;
      startSkill(id, action, lx, lz, sampleTerrainHeightAndNormal(lx, lz) + 1.0);
      return true;
    },
    ariseAt: (wx, wz, mode = 'mass') => {
      const prevMode = spellState.ariseMode;
      spellState.ariseMode = mode;
      const lx = wx - worldOrigin.originX, lz = wz - worldOrigin.originZ;
      buildHash();
      let raised = 0;
      if (mode === 'single') {
        const id = selectCorpse(lx, lz);
        if (id >= 0) { raiseCorpse(id); raised = 1; }
      } else {
        for (let i = 0; i < unitPool.activeCount; i++) {
          const id = active[i];
          if (corpseInRange(id, lx, lz)) { raiseCorpse(id); raised++; }
        }
      }
      spellState.ariseMode = prevMode;
      return raised;
    },
    getRendererInfo: renderer.getRendererInfo,
    getCountsBySpecies: () => ({
      wolf: Array.from(bySpecies[WOLF]), goblin: Array.from(bySpecies[GOBLIN]), ogre: Array.from(bySpecies[OGRE]),
      skeleton: Array.from(bySpecies[SKELETON]), golem: Array.from(bySpecies[GOLEM]),
      archer: Array.from(bySpecies[ARCHER]), mage: Array.from(bySpecies[MAGE]),
      orc: Array.from(bySpecies[ORC]), brute: Array.from(bySpecies[BRUTE]), wyvern: Array.from(bySpecies[WYVERN])
    }),
    spawnWoodAtWorld: (wx, wz, wy) => {
      spawnDebrisPiece(wx - worldOrigin.originX, wy !== undefined ? wy : RIVER_WATER_Y + 0.1, wz - worldOrigin.originZ, 0, 0, 0, DEBRIS_WOOD_LOG, 0.45, 30);
      return debrisActiveList[debrisStats.active - 1];
    },
    getDebrisPos: i => ({ wx: debrisX[i] + worldOrigin.originX, wy: debrisY[i], wz: debrisZ[i] + worldOrigin.originZ, vx: debrisVX[i], vz: debrisVZ[i], mat: debrisMaterial[i], sleep: debrisSleep[i], inWater: debrisInWater[i], life: debrisLife[i] }),
    getWaterStats,
    stepN: (n) => { for (let i = 0; i < n; i++) simulate(STEP); },
    constants: { RIVER_WATER_Y, BRIDGE_X, BRIDGE_Z, BRIDGE_UX, BRIDGE_UZ, BRIDGE_TX, BRIDGE_TZ, BRIDGE_HALF_SPAN, BRIDGE_CROWN_Y, BRIDGE_SEG_LEN, FORD_Z, PROP_PINE, PROP_OAK, PROP_PILLAR, PROP_WALL, PROP_MONOLITH, PROP_BUSH, WOLF, GOBLIN, OGRE, SKELETON, GOLEM, ARCHER, MAGE, ORC, BRUTE, WYVERN, WILD, CORPSE, RISEN, MINION, SLAM, SWEEP, LEAP, SMASH, THROW, SHOOT, CAST, STOMP, UPHEAVAL, CLOBBER, WING_BUFFET, TAIL_SWIPE, WYV_AIR, WYV_DIVE_TELEGRAPH, WYV_DIVING, WYV_GROUND, WYV_TAKEOFF, FIREBALL }
  };
  requestAnimationFrame(frame);
} catch (error) {
  console.error(error);
  showFatal(error.message);
}
