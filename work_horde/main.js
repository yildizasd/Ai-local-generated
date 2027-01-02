import {
  TAU, PITCH_LIMIT, STEP, CAPACITY, CORPSE_CAP, PORTAL_CAP, EMPTY, WILD, CORPSE, RISEN, MINION,
  WOLF, GOBLIN, OGRE, SKELETON, GOLEM, ARCHER, MAGE, ORC, BRUTE, WYVERN, isBoss, isRanged,
  WILD_HP, RISEN_HP, BOSS_HEIGHT, MOB_MIX, BOSS_MIX, GROUND_BOSSES, BODY_MASS, BODY_BOUNCE,
  BODY_FRICTION, BODY_RADIUS, BODY_CENTER, BODY_WIDTH, BODY_DEPTH, GRAVITY, GROUND_SKIN,
  FAST_SPEED, SLAM_WINDUP, OGRE_CLUB_X, OGRE_CLUB_Z, IDLE, RUN, ATTACK, DEAD, RISING, FRIEND,
  HOSTILE, CELL, TERRAIN_CELL, CROWD, PORTAL_LABEL, BALANCE, CORPSE_LIFE, RISE_TIME,
  ARISE_RADIUS, BOLT_LIFE, BOLT_SPEED, BOLT_CAP, EFFECT_CAP, BOLT_RELEASE, BOLT_RECOVER,
  ARISE_GESTURE, SHOULDER_X, SHOULDER_Y, SHOULDER_Z, UPPER_ARM, FOREARM, STAFF_TIP, CLIP_SNAP,
  STREAM_CHUNK, REBASE_THRESHOLD, REBASE_STEP, GPU_PART_STATIC, GPU_PART_BURST, GPU_PART_CAP,
  GPU_PART_FLOATS, VOICE_CAP, DEBRIS_CAP, BRIDGE_SEGS, DELTA_CELL, CHUNK_CELLS, TILE_SIZE,
} from './config/constants.js';
import {
  clamp, mix, smoothstep, wrapAngle, distance2, norm3, norm2,
} from './core/math.js';
import { bridgeSegIntact, deltaState, worldOrigin } from './core/state.js';
import {
  RIVER_WATER_Y, FORD_Z, FORD_WIDTH, BRIDGE_Z, riverCenterX, riverSlopeX, riverHalfWidth,
  BRIDGE_X, BRIDGE_TX, BRIDGE_TZ, BRIDGE_UX, BRIDGE_UZ, BRIDGE_HALF_SPAN, BRIDGE_HALF_WIDTH,
  BRIDGE_CROWN_Y, BRIDGE_ARCH_DROP, BRIDGE_YAW, BRIDGE_SEG_LEN, BRIDGE_SEG_MAX_HP,
  BRIDGE_LINTEL_MAX_HP, bridgeDeckHeight, isOnBridge, isOnBridgeWorld, moorHeight,
  sampleBedHeightAndNormal, sampleTerrainHeightAndNormal,
} from './world/terrain.js';
import {
  deltaAtWorldCell, hasDeltaChunk, writeDeltaWorld, recenterDeltaWindow, resetCraterTerrain,
  initDeltaTexture, uploadDirtyDeltaTexture,
} from './world/deltaChunks.js';
import { createProgram } from './render/gl.js';
import { glf, groundGLSL, buildAtmosphereGLSL } from './render/shaders/common.js';

const $ = id => document.getElementById(id);
const canvas = $('world');
const gl = canvas.getContext('webgl2', {alpha:false, antialias:false, depth:true, powerPreference:'high-performance'});
const makeProgram = createProgram.bind(null, gl);

// =========================================================================
// Dynamic Weather Presets (1 config source, linear HDR sky/sun/fog values)
// =========================================================================
const WEATHER_ORDER = ['clear', 'sunrise', 'sunset', 'lightRain', 'storm'];
const WEATHER_CYCLE_ORDER = ['sunrise', 'clear', 'sunset', 'lightRain', 'storm'];
const nextAutoWeatherInterval = () => 60 + Math.random() * 30;
const GAMMA_STORAGE_KEY = 'medanArwah.gamma';
let displayGamma = 1.0;
function setDisplayGamma(val, persist = true) {
  const num = Number(val);
  const clamped = Number.isFinite(num) ? Math.round(clamp(num, 0.80, 1.60) * 20) / 20 : 1.0;
  displayGamma = clamped;
  const slider = $('gamma');
  if (slider) slider.value = displayGamma.toFixed(2);
  const out = $('gammaValue');
  if (out) out.value = format.format(displayGamma);
  if (persist) {
    try { localStorage.setItem(GAMMA_STORAGE_KEY, displayGamma.toFixed(2)); } catch {}
  }
  return displayGamma;
}
function loadDisplayGamma() {
  let saved = null;
  try { saved = localStorage.getItem(GAMMA_STORAGE_KEY); } catch {}
  return setDisplayGamma(saved !== null ? Number(saved) : 1.0, false);
}
const WEATHER_PRESETS = {
  clear: {
    id: 'clear', label: 'Cerah',
    sunDir: norm3([-0.42, 0.81, -0.41]),
    sunColor: [3.20, 2.84, 2.22],
    sunDisc: 18.0,
    zenith: [0.035, 0.145, 0.48],
    horizon: [0.28, 0.48, 0.76],
    horizonSun: [0.95, 0.72, 0.45],
    groundBounce: [0.055, 0.062, 0.042],
    mieStrength: 0.09,
    mieColor: [1.05, 0.86, 0.58],
    cloudCover: 0.24,
    cloudDarkness: 0.08,
    cloudSpeed: 0.45,
    cloudScale: 1.9,
    fogDensity: 0.0036,
    fogColor: [0.28, 0.44, 0.64],
    fogSunColor: [0.76, 0.64, 0.46],
    shadowStrength: 1.0,
    shadowSoftness: 0.85,
    wetness: 0.0,
    rainIntensity: 0.0,
    storminess: 0.0,
    windDir: norm2([0.78, 0.62]),
    windStrength: 0.35,
    iblIntensity: 1.05,
    exposure: 1.10
  },
  sunrise: {
    id: 'sunrise', label: 'Fajar',
    sunDir: norm3([0.92, 0.182, -0.34]),
    sunColor: [2.85, 1.35, 0.58],
    sunDisc: 15.0,
    zenith: [0.032, 0.058, 0.185],
    horizon: [0.30, 0.22, 0.28],
    horizonSun: [1.38, 0.48, 0.16],
    groundBounce: [0.052, 0.036, 0.030],
    mieStrength: 0.19,
    mieColor: [1.45, 0.56, 0.20],
    cloudCover: 0.38,
    cloudDarkness: 0.16,
    cloudSpeed: 0.62,
    cloudScale: 2.1,
    fogDensity: 0.0074,
    fogColor: [0.22, 0.21, 0.30],
    fogSunColor: [0.95, 0.44, 0.20],
    shadowStrength: 0.94,
    shadowSoftness: 1.05,
    wetness: 0.08,
    rainIntensity: 0.0,
    storminess: 0.0,
    windDir: norm2([0.64, -0.77]),
    windStrength: 0.42,
    iblIntensity: 1.12,
    exposure: 1.24
  },
  sunset: {
    id: 'sunset', label: 'Senja',
    sunDir: norm3([-0.63, 0.165, -0.76]),
    sunColor: [2.75, 1.12, 0.42],
    sunDisc: 14.5,
    zenith: [0.032, 0.062, 0.165],
    horizon: [0.20, 0.20, 0.26],
    horizonSun: [1.32, 0.38, 0.11],
    groundBounce: [0.044, 0.030, 0.026],
    mieStrength: 0.18,
    mieColor: [1.38, 0.44, 0.14],
    cloudCover: 0.42,
    cloudDarkness: 0.22,
    cloudSpeed: 0.60,
    cloudScale: 2.2,
    fogDensity: 0.0078,
    fogColor: [0.17, 0.19, 0.26],
    fogSunColor: [0.84, 0.36, 0.15],
    shadowStrength: 0.92,
    shadowSoftness: 1.05,
    wetness: 0.0,
    rainIntensity: 0.0,
    storminess: 0.0,
    windDir: norm2([-0.55, 0.83]),
    windStrength: 0.45,
    iblIntensity: 1.10,
    exposure: 1.26
  },
  lightRain: {
    id: 'lightRain', label: 'Hujan Ringan',
    sunDir: norm3([-0.46, 0.56, -0.69]),
    sunColor: [0.46, 0.54, 0.65],
    sunDisc: 1.2,
    zenith: [0.075, 0.105, 0.145],
    horizon: [0.20, 0.24, 0.29],
    horizonSun: [0.29, 0.33, 0.38],
    groundBounce: [0.032, 0.038, 0.042],
    mieStrength: 0.05,
    mieColor: [0.32, 0.36, 0.42],
    cloudCover: 0.86,
    cloudDarkness: 0.42,
    cloudSpeed: 1.10,
    cloudScale: 2.5,
    fogDensity: 0.0110,
    fogColor: [0.18, 0.22, 0.27],
    fogSunColor: [0.25, 0.29, 0.34],
    shadowStrength: 0.26,
    shadowSoftness: 2.3,
    wetness: 0.62,
    rainIntensity: 0.42,
    storminess: 0.0,
    windDir: norm2([0.82, 0.57]),
    windStrength: 0.95,
    iblIntensity: 1.25,
    exposure: 1.26
  },
  storm: {
    id: 'storm', label: 'Hujan Badai',
    sunDir: norm3([-0.50, 0.44, -0.74]),
    sunColor: [0.17, 0.23, 0.34],
    sunDisc: 0.3,
    zenith: [0.012, 0.019, 0.036],
    horizon: [0.039, 0.053, 0.077],
    horizonSun: [0.060, 0.079, 0.110],
    groundBounce: [0.015, 0.019, 0.025],
    mieStrength: 0.03,
    mieColor: [0.08, 0.11, 0.16],
    cloudCover: 0.97,
    cloudDarkness: 0.86,
    cloudSpeed: 2.45,
    cloudScale: 2.7,
    fogDensity: 0.0150,
    fogColor: [0.036, 0.050, 0.072],
    fogSunColor: [0.058, 0.077, 0.106],
    shadowStrength: 0.0,
    shadowSoftness: 2.4,
    wetness: 1.0,
    rainIntensity: 1.0,
    storminess: 1.0,
    windDir: norm2([0.90, 0.44]),
    windStrength: 2.25,
    iblIntensity: 1.44,
    exposure: 1.42
  }
};
function cloneWeatherParams(src) {
  return {
    sunDir: src.sunDir.slice(),
    sunColor: src.sunColor.slice(),
    sunDisc: src.sunDisc,
    zenith: src.zenith.slice(),
    horizon: src.horizon.slice(),
    horizonSun: src.horizonSun.slice(),
    groundBounce: src.groundBounce.slice(),
    mieStrength: src.mieStrength,
    mieColor: src.mieColor.slice(),
    cloudCover: src.cloudCover,
    cloudDarkness: src.cloudDarkness,
    cloudSpeed: src.cloudSpeed,
    cloudScale: src.cloudScale,
    fogDensity: src.fogDensity,
    fogColor: src.fogColor.slice(),
    fogSunColor: src.fogSunColor.slice(),
    shadowStrength: src.shadowStrength,
    shadowSoftness: src.shadowSoftness,
    wetness: src.wetness,
    rainIntensity: src.rainIntensity,
    storminess: src.storminess,
    windDir: src.windDir.slice(),
    windStrength: src.windStrength,
    iblIntensity: src.iblIntensity,
    exposure: src.exposure
  };
}
function lerpVec3(out, a, b, t) {
  out[0] = a[0] + (b[0] - a[0]) * t;
  out[1] = a[1] + (b[1] - a[1]) * t;
  out[2] = a[2] + (b[2] - a[2]) * t;
}
function lerpWeatherParams(out, a, b, t) {
  lerpVec3(out.sunDir, a.sunDir, b.sunDir, t);
  out.sunDir[1] = Math.max(0.10, out.sunDir[1]);
  const sl = Math.hypot(out.sunDir[0], out.sunDir[1], out.sunDir[2]) || 1;
  out.sunDir[0] /= sl; out.sunDir[1] /= sl; out.sunDir[2] /= sl;
  lerpVec3(out.sunColor, a.sunColor, b.sunColor, t);
  out.sunDisc = mix(a.sunDisc, b.sunDisc, t);
  lerpVec3(out.zenith, a.zenith, b.zenith, t);
  lerpVec3(out.horizon, a.horizon, b.horizon, t);
  lerpVec3(out.horizonSun, a.horizonSun, b.horizonSun, t);
  lerpVec3(out.groundBounce, a.groundBounce, b.groundBounce, t);
  out.mieStrength = mix(a.mieStrength, b.mieStrength, t);
  lerpVec3(out.mieColor, a.mieColor, b.mieColor, t);
  out.cloudCover = mix(a.cloudCover, b.cloudCover, t);
  out.cloudDarkness = mix(a.cloudDarkness, b.cloudDarkness, t);
  out.cloudSpeed = mix(a.cloudSpeed, b.cloudSpeed, t);
  out.cloudScale = mix(a.cloudScale, b.cloudScale, t);
  out.fogDensity = mix(a.fogDensity, b.fogDensity, t);
  lerpVec3(out.fogColor, a.fogColor, b.fogColor, t);
  lerpVec3(out.fogSunColor, a.fogSunColor, b.fogSunColor, t);
  out.shadowStrength = mix(a.shadowStrength, b.shadowStrength, t);
  out.shadowSoftness = mix(a.shadowSoftness, b.shadowSoftness, t);
  out.wetness = mix(a.wetness, b.wetness, t);
  out.rainIntensity = mix(a.rainIntensity, b.rainIntensity, t);
  out.storminess = mix(a.storminess, b.storminess, t);
  const wx = mix(a.windDir[0], b.windDir[0], t), wz = mix(a.windDir[1], b.windDir[1], t);
  const wl = Math.hypot(wx, wz);
  if (wl > 0.001) { out.windDir[0] = wx / wl; out.windDir[1] = wz / wl; }
  else { out.windDir[0] = b.windDir[0]; out.windDir[1] = b.windDir[1]; }
  out.windStrength = mix(a.windStrength, b.windStrength, t);
  out.iblIntensity = mix(a.iblIntensity, b.iblIntensity, t);
  out.exposure = mix(a.exposure, b.exposure, t);
}
const DEFAULT_WEATHER = 'sunset';
const weather = {
  currentId: DEFAULT_WEATHER,
  targetId: DEFAULT_WEATHER,
  fromSnap: cloneWeatherParams(WEATHER_PRESETS[DEFAULT_WEATHER]),
  active: cloneWeatherParams(WEATHER_PRESETS[DEFAULT_WEATHER]),
  transitionT: 1.0,
  transitionDur: 2.1,
  transitioning: false,
  iblBlend: 0.0,
  iblBakes: 0,
  cloudPhase: 0.0,
  lightningFlash: 0.0,
  lightningDir: [0.32, 0.34, -0.88],
  lightningAge: 99,
  lightningDur: 0.48,
  lightningNext: 4.5,
  lightningCount: 0,
  thunderScheduledCount: 0,
  thunderQueue: [],
  autoMode: false,
  autoTimer: 0.0,
  autoInterval: 75.0
};
function advanceAutoWeather() {
  const idx = WEATHER_CYCLE_ORDER.indexOf(weather.targetId);
  const nextId = WEATHER_CYCLE_ORDER[(idx >= 0 ? idx + 1 : 0) % WEATHER_CYCLE_ORDER.length];
  weather.autoTimer = 0.0;
  weather.autoInterval = nextAutoWeatherInterval();
  return setWeather(nextId, false, true);
}
function triggerLightning() {
  const az = Math.random() * TAU;
  const elev = 0.22 + Math.random() * 0.33;
  const ce = Math.cos(elev);
  weather.lightningDir[0] = Math.cos(az) * ce;
  weather.lightningDir[1] = Math.sin(elev);
  weather.lightningDir[2] = Math.sin(az) * ce;
  weather.lightningAge = 0;
  weather.lightningDur = 0.48;
  weather.lightningFlash = 1.25;
  weather.lightningCount++;
  const delay = 0.6 + Math.random() * 1.9;
  weather.thunderQueue.push({ wait: delay, distFactor: clamp((delay - 0.6) / 1.9, 0, 1) });
  weather.thunderScheduledCount++;
  weather.lightningNext = 4.5 + Math.random() * 7.0;
}
function setWeather(id, instant = false, keepAuto = false) {
  if (id === 'auto') {
    weather.autoMode = true;
    weather.autoTimer = 0.0;
    weather.autoInterval = nextAutoWeatherInterval();
    if (ready) syncControls();
    return true;
  }
  const preset = WEATHER_PRESETS[id];
  if (!preset) return false;
  if (!keepAuto) {
    weather.autoMode = false;
    weather.autoTimer = 0.0;
  }
  if (instant) {
    weather.currentId = id;
    weather.targetId = id;
    weather.fromSnap = cloneWeatherParams(preset);
    weather.active = cloneWeatherParams(preset);
    weather.transitionT = 1.0;
    weather.transitioning = false;
    weather.iblBlend = 0.0;
    if (iblReady) bakeIblSlot('A', weather.active);
    if (preset.storminess < 0.35) {
      weather.lightningFlash = 0;
      weather.lightningAge = 99;
      weather.thunderQueue.length = 0;
    } else {
      weather.lightningNext = Math.min(weather.lightningNext, 4.5);
    }
    updateAmbientRainAudio();
    if (ready) syncControls();
    return true;
  }
  if (!weather.transitioning && weather.currentId === id) return true;
  // Consecutive mid-transition switch safeguard: bake current blended state into slot A first (0 pop).
  if (weather.transitioning && weather.iblBlend > 0.005 && iblReady) {
    bakeIblSlot('A', weather.active);
  }
  weather.fromSnap = cloneWeatherParams(weather.active);
  weather.targetId = id;
  weather.transitionT = 0.0;
  weather.transitioning = true;
  weather.iblBlend = 0.0;
  if (iblReady) bakeIblSlot('B', preset);
  if (preset.storminess > 0.35 && weather.lightningNext > 5.0) weather.lightningNext = 4.2;
  if (ready) syncControls();
  return true;
}
function stepWeather(dt) {
  if (weather.transitioning) {
    weather.transitionT = Math.min(1.0, weather.transitionT + dt / weather.transitionDur);
    const s = smoothstep(0, 1, weather.transitionT);
    lerpWeatherParams(weather.active, weather.fromSnap, WEATHER_PRESETS[weather.targetId], s);
    weather.iblBlend = s;
    if (weather.transitionT >= 1.0) {
      if (iblReady) {
        const tmp = iblTexA;
        iblTexA = iblTexB;
        iblTexB = tmp;
        gl.activeTexture(gl.TEXTURE11);
        gl.bindTexture(gl.TEXTURE_2D, iblTexA);
        gl.activeTexture(gl.TEXTURE12);
        gl.bindTexture(gl.TEXTURE_2D, iblTexB);
        gl.activeTexture(gl.TEXTURE0);
      }
      weather.currentId = weather.targetId;
      weather.transitioning = false;
      weather.iblBlend = 0.0;
    }
    updateAmbientRainAudio();
  } else if (weather.autoMode) {
    weather.autoTimer += dt;
    if (weather.autoTimer >= weather.autoInterval) advanceAutoWeather();
  }
  weather.cloudPhase += dt * (0.35 + weather.active.cloudSpeed * 0.65);
  if (weather.active.storminess > 0.35) {
    weather.lightningNext -= dt;
    if (weather.lightningNext <= 0) triggerLightning();
  } else if (weather.lightningAge >= weather.lightningDur) {
    weather.lightningFlash = 0;
  }
  if (weather.lightningAge < weather.lightningDur) {
    weather.lightningAge += dt;
    const t = weather.lightningAge;
    const p1 = Math.exp(-t * 14.0);
    const p2 = t > 0.11 ? Math.exp(-(t - 0.11) * 16.0) * 0.78 : 0;
    const p3 = t > 0.24 ? Math.exp(-(t - 0.24) * 22.0) * 0.36 : 0;
    weather.lightningFlash = clamp(Math.max(p1, p2, p3) * 1.25, 0, 1.35);
    if (t >= weather.lightningDur) weather.lightningFlash = 0;
  }
  for (let i = weather.thunderQueue.length - 1; i >= 0; i--) {
    weather.thunderQueue[i].wait -= dt;
    if (weather.thunderQueue[i].wait <= 0) {
      const item = weather.thunderQueue.splice(i, 1)[0];
      playThunder(item.distFactor);
    }
  }
}

let simTick = 0, culledCount = 0;

const bridgeSegHp = new Float32Array(BRIDGE_SEGS);
bridgeSegHp.fill(BRIDGE_SEG_MAX_HP);
const bridgeSegJiggle = new Float32Array(8);
const bridgeSegObsStart = new Int16Array(BRIDGE_SEGS);
const bridgeSegObsCount = new Uint8Array(BRIDGE_SEGS);
const bridgeMask = new Float32Array(8);
bridgeMask.fill(1);
let bridgeLintelIntact = 1, bridgeLintelHp = BRIDGE_LINTEL_MAX_HP;
let destroyedTreeCount = 0, destroyedBridgeCount = 0, destroyedStoneCount = 0;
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
let obsStampNow = 1, obsCount = 0, obsFreeCount = 0, obsNeedsRebuild = false, treeCount = 0, ruinCount = 0, bushCount = 0;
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
function obsHeadAt(gx, gz) {
  const b = obsHash(gx, gz);
  return obsStamp[b] === obsStampNow ? obsHeads[b] : -1;
}
const safePos = new Float32Array(2);
const slideOut = new Float32Array(4);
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
function ensureSafeSpot(px, pz, clearance = 2.6, out = safePos) {
  let sx = px, sz = pz;
  for (let iter = 0; iter < 5; iter++) {
    const wz = sz + worldOrigin.originZ;
    if (waterDepthAt(sx, sz) > 0.35) {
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
      if (!pushed && waterDepthAt(sx, sz) <= 0.35) break;
    } else if (waterDepthAt(sx, sz) <= 0.35) break;
  }
  out[0] = sx; out[1] = sz;
  return out;
}

// GPU instanced particle ring buffer (no CPU per-particle update loop).
const gpuPartData = new Float32Array(GPU_PART_CAP * GPU_PART_FLOATS);
let gpuPartBuf = null, gpuBurstCursor = 0, gpuBurstDirtyLo = GPU_PART_CAP, gpuBurstDirtyHi = -1;
let gpuParticleCount = GPU_PART_STATIC;
function emitGpuBurst(px, py, pz, count, type, dirX = 0, dirY = 0, dirZ = 0, speedScale = 1) {
  const tNow = simTime || 0.01;
  const hasDir = (dirX * dirX + dirY * dirY + dirZ * dirZ) > 0.0001;
  for (let i = 0; i < count; i++) {
    const slot = GPU_PART_STATIC + (gpuBurstCursor++ % GPU_PART_BURST);
    const o = slot * GPU_PART_FLOATS;
    const ang = (slot * 2.399963 + tNow * 13.7 + i * 1.91) % TAU;
    const seed = (slot * 0.6180339) % 1;
    let vxB, vyB, vzB, life, size;
    if (type === 7 || type === 8) {
      const spd = (1.6 + ((slot * 67) % 100) * 0.042) * speedScale;
      vxB = Math.cos(ang) * spd + (hasDir ? dirX * speedScale : 0);
      vyB = (1.8 + ((slot * 43) % 100) * 0.036) * speedScale + (hasDir ? dirY * speedScale : 0);
      vzB = Math.sin(ang) * spd + (hasDir ? dirZ * speedScale : 0);
      life = 0.55 + seed * 0.30;
      size = 0.24 + seed * 0.18;
    } else if (type === 9) {
      const spd = (0.7 + ((slot * 59) % 100) * 0.018) * speedScale;
      vxB = Math.cos(ang) * spd;
      vyB = (1.1 + ((slot * 31) % 100) * 0.018) * speedScale;
      vzB = Math.sin(ang) * spd;
      life = 0.95 + seed * 0.35;
      size = 0.34 + seed * 0.24;
    } else if (type === 10) {
      const spread = (seed - 0.5) * 1.35;
      const spd = (2.6 + ((slot * 47) % 100) * 0.032) * speedScale;
      if (hasDir) {
        const len = Math.hypot(dirX, dirZ) || 1;
        const tx = -dirZ / len, tz = dirX / len;
        vxB = dirX * spd + tx * spread * 2.8;
        vyB = 0.65 + seed * 1.2 + dirY * spd;
        vzB = dirZ * spd + tz * spread * 2.8;
      } else {
        vxB = Math.cos(ang) * spd;
        vyB = 0.8 + seed * 1.3;
        vzB = Math.sin(ang) * spd;
      }
      life = 0.45 + seed * 0.25;
      size = 0.32 + seed * 0.18;
    } else {
      const spd = (type === 3 ? (1.3 + ((slot * 71) % 100) * 0.018) : (1.1 + ((slot * 53) % 100) * 0.022)) * speedScale;
      vxB = Math.cos(ang) * spd;
      vyB = (type === 3 ? (2.2 + ((slot * 37) % 100) * 0.020) : (1.4 + ((slot * 41) % 100) * 0.022)) * speedScale;
      vzB = Math.sin(ang) * spd;
      life = type === 3 ? 0.55 : type === 4 ? 0.65 : 1.05;
      size = type === 3 ? 0.14 : type === 4 ? 0.28 : 0.22;
    }
    gpuPartData[o] = px; gpuPartData[o + 1] = py; gpuPartData[o + 2] = pz; gpuPartData[o + 3] = tNow;
    gpuPartData[o + 4] = vxB; gpuPartData[o + 5] = vyB; gpuPartData[o + 6] = vzB; gpuPartData[o + 7] = life;
    gpuPartData[o + 8] = type; gpuPartData[o + 9] = seed;
    gpuPartData[o + 10] = size;
    gpuPartData[o + 11] = 1.0;
    if (slot < gpuBurstDirtyLo) gpuBurstDirtyLo = slot;
    if (slot > gpuBurstDirtyHi) gpuBurstDirtyHi = slot;
  }
}

const groundSample = new Float32Array(4);


// =========================================================================
// Dynamic Virtual-Pipe Shallow-Water Solver (96x96 @ 1.875 m = 180x180 m)
// Zero float-texture extension needed: packs RGBA8 with manual bilinear decode.
// =========================================================================
const WATER_N = 96, WATER_CELLS = WATER_N * WATER_N, WATER_CELL = 1.875;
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
const wChanMask = new Float32Array(WATER_CELLS);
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
let wDirtyFull = true, waterFlowTex = null;
let waterSleeping = true, waterWakeTimer = 0, waterActiveCells = 0, waterCpuMs = 0;
let waterStepAccum = 0, waterSplashTick = 0;
const waterSample = new Float32Array(4); // [depth, surfaceY, flowVx, flowVz]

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
function precomputeWaterChannelCell(idx, wx, wz) {
  const rcx = riverCenterX(wz), sl = riverSlopeX(wz);
  const rLen = Math.hypot(sl, 1), hw = riverHalfWidth(wz);
  const rDist = Math.abs(wx - rcx) / rLen;
  if (rDist < hw + 2.6) {
    const chMask = 1 - smoothstep(hw * 0.58, hw + 1.8, rDist);
    const ford = Math.exp(-(((wz - FORD_Z) / FORD_WIDTH) ** 2));
    const baseSpd = mix(1.38, 1.92, ford) * chMask;
    wChanMask[idx] = chMask;
    wBaseVx[idx] = (sl / rLen) * baseSpd;
    wBaseVz[idx] = (1 / rLen) * baseSpd;
    wInChannel[idx] = rDist < hw * 0.72 ? 2 : 1;
  } else {
    wChanMask[idx] = 0;
    wBaseVx[idx] = 0;
    wBaseVz[idx] = 0;
    wInChannel[idx] = 0;
  }
}
const _bf = new Float32Array(2);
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
  wDirtyFull = true;
  wDirtyMinX = 0; wDirtyMinZ = 0; wDirtyMaxX = WATER_N - 1; wDirtyMaxZ = WATER_N - 1;
  waterSleeping = true;
  waterWakeTimer = 0;
  waterActiveCells = 0;
  waterCpuMs = 0;
  waterStepAccum = 0;
}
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
  wDirtyFull = true;
  wDirtyMinX = 0; wDirtyMinZ = 0; wDirtyMaxX = WATER_N - 1; wDirtyMaxZ = WATER_N - 1;
  waterWakeTimer = Math.max(waterWakeTimer, 1.5);
  waterSleeping = false;
}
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
        emitGpuBurst(wx - worldOrigin.originX, wTerrain[i] + dNew + 0.06, wz - worldOrigin.originZ, 2, 3);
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
function waterDepthAt(px, pz) {
  return sampleWaterAt(px, pz, waterSample)[0];
}

const x = new Float32Array(CAPACITY), z = new Float32Array(CAPACITY);
const vx = new Float32Array(CAPACITY), vz = new Float32Array(CAPACITY), yaw = new Float32Array(CAPACITY);
const y = new Float32Array(CAPACITY), vy = new Float32Array(CAPACITY);
const pitch = new Float32Array(CAPACITY), roll = new Float32Array(CAPACITY);
const angVelX = new Float32Array(CAPACITY), angVelY = new Float32Array(CAPACITY), angVelZ = new Float32Array(CAPACITY);
const slideTimer = new Float32Array(CAPACITY), sleepFlag = new Float32Array(CAPACITY);
const tumbleAge = new Float32Array(CAPACITY);
const tumble = new Uint8Array(CAPACITY), fastBody = new Uint8Array(CAPACITY);
const bedX = new Float32Array(CAPACITY), bedZ = new Float32Array(CAPACITY), support = new Float32Array(CAPACITY);
const SLAM=1, SWEEP=2, LEAP=3, SMASH=4, THROW=5, SHOOT=6, CAST=7, STOMP=8, UPHEAVAL=9, CLOBBER=10, WING_BUFFET=11, TAIL_SWIPE=12;
const LEAP_WINDUP=.56, LEAP_FLIGHT=.83;
const SKILL_CONTACT=[0,SLAM_WINDUP,.73,LEAP_WINDUP+LEAP_FLIGHT,.96,.81,.52,.56,.45,.85,.62,.50,.48];
const SKILL_DURATION=[0,1.26,1.23,1.85,1.62,1.37,.85,.91,.88,1.58,1.18,1.05,1.02];
const SKILL_COOLDOWN=[0,1.23,1.15,1.72,1.54,1.84,1.14,1.35,.72,1.40,1.25,1.35,1.35];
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
const isFlyingWyvern = id => species[id]===WYVERN && kind[id]!==CORPSE && kind[id]!==EMPTY && wyvPhase[id]!==WYV_GROUND;
const wyvernWildCap = () => crowdMode==='flood' ? BALANCE.wyvern.maxWildFlood : crowdMode==='chaos' ? BALANCE.wyvern.maxWildChaos : BALANCE.wyvern.maxWildCalm;
const skill = new Uint8Array(CAPACITY), patterns = new Uint8Array(CAPACITY);
const leapCooldown = new Float32Array(CAPACITY);
const specialCooldown = new Float32Array(CAPACITY);
const knockupFlag = new Uint8Array(CAPACITY);
const knockupTargets = new Uint16Array(CAPACITY);
let knockupActiveCount = 0, playerKnockupImmunity = 0;
const aimX = new Float32Array(CAPACITY), aimZ = new Float32Array(CAPACITY), aimY = new Float32Array(CAPACITY);
const launchX = new Float32Array(CAPACITY), launchY = new Float32Array(CAPACITY), launchZ = new Float32Array(CAPACITY);
const barHp = new Float32Array(CAPACITY);
const invulnTimer = new Float32Array(CAPACITY);
const ariseOrigin = new Float32Array(4);
const arisePushed = new Uint32Array(CAPACITY);
const ariseList = new Uint16Array(CAPACITY);
let ariseSerial = 0;
const hp = new Float32Array(CAPACITY), phase = new Float32Array(CAPACITY), timer = new Float32Array(CAPACITY);
const animTimer = new Float32Array(CAPACITY), targetId = new Float32Array(CAPACITY);
const kind = new Uint8Array(CAPACITY), species = new Uint8Array(CAPACITY);
const team = new Uint8Array(CAPACITY), state = new Uint8Array(CAPACITY);
const strike = new Uint8Array(CAPACITY), retarget = new Float32Array(CAPACITY), formation = new Float32Array(CAPACITY);
const rangedOffset = new Float32Array(CAPACITY), strafePhase = new Float32Array(CAPACITY), strafeRate = new Float32Array(CAPACITY);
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
let freeCount = 0, activeCount = 0, spawnSerial = 0, simTime = 0, accumulator = 0;

const HASH_SIZE = 4096, hashHeads = new Int16Array(HASH_SIZE), hashStamp = new Uint32Array(HASH_SIZE), hashNext = new Int16Array(CAPACITY);
const cellX = new Int16Array(CAPACITY), cellZ = new Int16Array(CAPACITY);
let currentHashStamp = 1;
const hash = (cx, cz) => (Math.imul(cx,73856093) ^ Math.imul(cz,19349663)) & (HASH_SIZE-1);
const hashHeadAt = (cx, cz) => { const b = hash(cx, cz); return hashStamp[b] === currentHashStamp ? hashHeads[b] : -1; };
const kineticList = new Uint16Array(CAPACITY);
let kineticActiveCount = 0;

const portalX = new Float32Array(PORTAL_CAP), portalZ = new Float32Array(PORTAL_CAP), portalY = new Float32Array(PORTAL_CAP);
const portalYaw = new Float32Array(PORTAL_CAP), portalClock = new Float64Array(PORTAL_CAP), portalFlash = new Float32Array(PORTAL_CAP);
const portalSpecies = new Uint8Array(PORTAL_CAP), portalWave = new Uint32Array(PORTAL_CAP);
const portalBoss = new Uint8Array(PORTAL_CAP);
let crowdMode='chaos', crowd=CROWD.chaos;
let portalCount = 0, portalsPaused = false, portalMode = 'mixed', ariseMode = 'mass';

const boltX = new Float32Array(BOLT_CAP), boltY = new Float32Array(BOLT_CAP), boltZ = new Float32Array(BOLT_CAP);
const boltVX = new Float32Array(BOLT_CAP), boltVY = new Float32Array(BOLT_CAP), boltVZ = new Float32Array(BOLT_CAP), boltAge = new Float32Array(BOLT_CAP);
const boltPierce = new Uint8Array(BOLT_CAP), boltHit1 = new Int16Array(BOLT_CAP), boltHit2 = new Int16Array(BOLT_CAP);
const effectX = new Float32Array(EFFECT_CAP), effectY = new Float32Array(EFFECT_CAP), effectZ = new Float32Array(EFFECT_CAP);
const effectAge = new Float32Array(EFFECT_CAP), effectType = new Uint8Array(EFFECT_CAP), effectYaw=new Float32Array(EFFECT_CAP);
let boltSlot = 0, effectSlot = 0, boltCooldown = 0, ariseCooldown = 0;
let boltRequested = false, ariseRequested = false, boltWindup = 0;

const player = {x:0,y:0,z:0,vy:0,yaw:Math.PI,phase:0,speed:0,hp:100,hits:0,hit:0,jump:false,moveVX:0,moveVZ:0,moveSpeed:0};
const staff = {upper:0,fore:0,angle:0,elbowY:0,elbowZ:0,gripY:0,gripZ:0,x:0,y:0,z:0,bob:0,boltTime:0,ariseTime:0};
const camera = {mode:0,yaw:0,pitch:-.18,x:0,y:0,z:0, fx:0,fy:0,fz:-1, rx:1,rz:0, ux:0,uy:1,uz:0};
let playerVX=0, playerVZ=0, playerGrounded=true, cameraShake=0;
let renderEyeX=0, renderEyeY=0, renderEyeZ=0;
const cameraNames = ['Orang Ketiga','Orang Pertama','Bebas'];
const keys = new Set();
let paused = false, ready = false, locked = false, lockPending = false, lockWarmup = 0;
let pendingDx = 0, pendingDy = 0, dragging = false, firing = false, noticeUntil = 0;
let viewWidth = 0, viewHeight = 0, dpr = 1;

// Short synthesized effects share a limiter and a bounded number of envelopes.
const SFX_BOLT=0, SFX_MAGIC=1, SFX_DAGGER=2, SFX_BITE=3, SFX_BONE=4;
const SFX_STEP=5, SFX_SLAM=6, SFX_GRAVE=7, SFX_ARISE=8;
const SFX_ARROW=9, SFX_CAST=10, SFX_ROCK_THROW=11, SFX_ROCK_BREAK=12, SFX_SWEEP=13, SFX_LEAP=14;
const SFX_WOOD_CRACK=15, SFX_STONE_BREAK=16, SFX_WATER_SPLASH=17;
const SFX_ORC_STOMP=18, SFX_OGRE_UPHEAVAL=19;
const SFX_WYV_FIRE=20, SFX_WYV_WING=21, SFX_WYV_SLAM=22;
// Duration, initial and final pitch, filter cutoff, oscillator/noise balance, cooldown.
const sfxProfiles=[
  [.15,470,135,1550,.14,.11], [.23,189,73,1030,.39,.095],
  [.12,910,310,3600,.78,.095], [.16,117,68,690,.77,.11],
  [.13,244,96,1820,.53,.085], [.29,71,34,280,.36,.22],
  [.72,73,28,395,.59,.26], [.86,94,30,555,.64,.24],
  [.78,76,275,670,.19,.26],
  [.18,1120,290,4100,.69,.075], [.35,430,101,2200,.39,.10],
  [.35,129,42,715,.67,.15], [.66,94,32,1040,.84,.16],
  [.31,233,63,1470,.86,.19], [.80,65,24,465,.74,.27],
  [.44,165,48,1420,.88,.11], [.58,82,28,960,.91,.10],
  [.49,210,72,2100,.93,.12],
  [.36,98,38,420,.66,.20], [.82,62,22,340,.72,.28],
  [.48,220,68,2400,.86,.16], [.38,115,42,620,.84,.18],
  [.86,138,28,760,.74,.28]
];
const sfxNext = new Float64Array(sfxProfiles.length);
let audioOn=true, audioVolume=.56, audioContext, sfxBus, sfxNoise, sfxCompressor, audioPending=false;
let rainGain=null, rainLowpass=null, rainSource=null, activeThunderVoices=0;
let activeVoices=0, peakVoices=0;

function updateAmbientRainAudio() {
  if (!rainGain || !audioContext) return;
  const audible = audioOn && !paused && !document.hidden;
  const ri = weather.active.rainIntensity;
  const targetGain = audible ? audioVolume * ri * 0.26 : 0;
  const tNow = audioContext.currentTime;
  rainGain.gain.setTargetAtTime(targetGain, tNow, 0.025);
  if (rainLowpass) {
    rainLowpass.frequency.setTargetAtTime(1600 + ri * 1800, tNow, 0.05);
  }
}
function playThunder(distFactor = 0.5) {
  if (!audioOn || paused || document.hidden || audioContext?.state !== 'running' || !sfxNoise || !sfxCompressor || activeThunderVoices >= 2) return;
  try {
    const start = audioContext.currentTime;
    const dur = 2.3 + distFactor * 1.25;
    const end = start + dur;
    const src = audioContext.createBufferSource();
    src.buffer = sfxNoise;
    src.loop = true;
    const lp = audioContext.createBiquadFilter();
    lp.type = 'lowpass';
    lp.frequency.setValueAtTime(155 - distFactor * 45, start);
    lp.frequency.exponentialRampToValueAtTime(55, end);
    lp.Q.value = 0.85;
    const gain = audioContext.createGain();
    const peak = audioVolume * (0.48 - distFactor * 0.16);
    gain.gain.setValueAtTime(0.001, start);
    gain.gain.exponentialRampToValueAtTime(Math.max(0.01, peak), start + 0.09);
    gain.gain.exponentialRampToValueAtTime(Math.max(0.01, peak * 0.42), start + 0.55);
    gain.gain.exponentialRampToValueAtTime(Math.max(0.01, peak * 0.68), start + 0.88);
    gain.gain.exponentialRampToValueAtTime(0.001, end);
    src.connect(lp).connect(gain).connect(sfxCompressor);
    activeThunderVoices++;
    src.onended = () => {
      src.disconnect();
      lp.disconnect();
      gain.disconnect();
      activeThunderVoices = Math.max(0, activeThunderVoices - 1);
    };
    src.start(start, Math.random() * 0.7);
    src.stop(end);
  } catch { /* Ignore optional audio playback errors */ }
}

function unlockAudio() {
  if (!audioOn || audioPending) return;
  try {
    if (!audioContext) {
      const Context=window.AudioContext || window.webkitAudioContext;
      if (!Context) return;
      audioContext=new Context();
      sfxBus=audioContext.createGain();
      sfxBus.gain.value=audioVolume*.51;
      const compressor=sfxCompressor=audioContext.createDynamicsCompressor();
      compressor.threshold.value=-16;
      compressor.knee.value=10;
      compressor.ratio.value=8;
      compressor.attack.value=.004;
      compressor.release.value=.16;
      sfxBus.connect(compressor).connect(audioContext.destination);
      sfxNoise=audioContext.createBuffer(1,audioContext.sampleRate,audioContext.sampleRate);
      const samples=sfxNoise.getChannelData(0);
      for (let i=0; i<samples.length; i++) samples[i]=Math.random()*2-1;
      // Continuous ambient rain bed isolated from combat sfxBus & VOICE_CAP = 12.
      rainSource = audioContext.createBufferSource();
      rainSource.buffer = sfxNoise;
      rainSource.loop = true;
      const rainHP = audioContext.createBiquadFilter();
      rainHP.type = 'highpass';
      rainHP.frequency.value = 450;
      rainLowpass = audioContext.createBiquadFilter();
      rainLowpass.type = 'lowpass';
      rainLowpass.frequency.value = 2400;
      rainGain = audioContext.createGain();
      rainGain.gain.value = 0;
      rainSource.connect(rainHP).connect(rainLowpass).connect(rainGain).connect(compressor);
      rainSource.start();
    }
    if (audioContext.state==='suspended' || audioContext.state==='interrupted') {
      audioPending=true;
      audioContext.resume().then(()=>updateAmbientRainAudio()).catch(()=>{}).finally(()=>{ audioPending=false; });
    } else {
      updateAmbientRainAudio();
    }
  } catch {
    audioPending=false;
  }
}

function updateAudioControls() {
  for (const button of document.querySelectorAll('[data-action="audio"]')) {
    button.textContent=audioOn ? 'Audio ON' : 'Audio OFF';
    button.setAttribute('aria-pressed',String(audioOn));
  }
  if (sfxBus) sfxBus.gain.setTargetAtTime(audioOn ? audioVolume*.51 : 0,audioContext.currentTime,.022);
  updateAmbientRainAudio();
}

function playSfx(type, px, pz) {
  if (!audioOn || audioContext?.state!=='running' || activeVoices>=VOICE_CAP) return;
  const start=audioContext.currentTime, distance=Math.hypot(camera.x-px,camera.z-pz);
  if (start<sfxNext[type] || distance>58) return;
  if (activeVoices>=VOICE_CAP-2 && distance>26) return;
  const [duration,initial,final,cutoff,noise,cooldown]=sfxProfiles[type];
  sfxNext[type]=start+cooldown;
  const end=start+duration, variation=.91+Math.random()*.18;
  const volume=(type===SFX_SLAM || type===SFX_GRAVE || type===SFX_OGRE_UPHEAVAL || type===SFX_WYV_SLAM ? .72 : type===SFX_WYV_FIRE ? .56 : .46)/(1+distance*.078);
  const envelope=audioContext.createGain();
  envelope.gain.setValueAtTime(.001,start);
  envelope.gain.exponentialRampToValueAtTime(volume,start+(type===SFX_ARISE ? .19 : type===SFX_WYV_WING ? .06 : .019));
  envelope.gain.exponentialRampToValueAtTime(.001,end);
  envelope.connect(sfxBus);
  const tone=audioContext.createOscillator(), oscillatorGain=audioContext.createGain();
  tone.type=type===SFX_DAGGER || type===SFX_ARISE ? 'triangle' : type===SFX_WYV_SLAM ? 'sawtooth' : 'sine';
  tone.frequency.setValueAtTime(initial*variation,start);
  tone.frequency.exponentialRampToValueAtTime(final*variation,end);
  oscillatorGain.gain.value=1-noise*.73;
  tone.connect(oscillatorGain).connect(envelope);
  const source=audioContext.createBufferSource(), filter=audioContext.createBiquadFilter(), grit=audioContext.createGain();
  source.buffer=sfxNoise;
  source.loop=true;
  filter.type=type===SFX_DAGGER || type===SFX_WYV_FIRE ? 'bandpass' : 'lowpass';
  filter.frequency.setValueAtTime(cutoff*(.89+Math.random()*.24),start);
  filter.frequency.exponentialRampToValueAtTime(cutoff*(type===SFX_ARISE ? 1.65 : type===SFX_WYV_FIRE ? .38 : .29),end);
  filter.Q.value=type===SFX_DAGGER ? 1.3 : type===SFX_WYV_FIRE ? .92 : .52;
  grit.gain.setValueAtTime(noise,start);
  if (type===SFX_GRAVE || type===SFX_SLAM || type===SFX_ROCK_BREAK || type===SFX_LEAP || type===SFX_STONE_BREAK || type===SFX_WOOD_CRACK || type===SFX_OGRE_UPHEAVAL || type===SFX_WYV_SLAM || type===SFX_WYV_FIRE) {
    grit.gain.exponentialRampToValueAtTime(noise*.22,start+(type===SFX_WYV_FIRE ? .11 : .19));
    for (let i=0; i<(type===SFX_WYV_FIRE ? 5 : 4); i++) {
      const tick=start+(type===SFX_WYV_FIRE ? .08 : .21)+i*(type===SFX_WYV_FIRE ? .062 : .081)+Math.random()*.027;
      grit.gain.setValueAtTime(noise*(.32+Math.random()*.31),tick);
      grit.gain.exponentialRampToValueAtTime(noise*.12,tick+.048);
    }
  }
  grit.gain.linearRampToValueAtTime(noise*.29,end);
  source.connect(filter).connect(grit).connect(envelope);
  activeVoices++;
  peakVoices=Math.max(peakVoices,activeVoices);
  source.onended=()=>{
    source.disconnect();
    tone.disconnect();
    filter.disconnect();
    oscillatorGain.disconnect();
    grit.disconnect();
    envelope.disconnect();
    activeVoices--;
  };
  tone.start(start); source.start(start,Math.random()*.72);
  tone.stop(end); source.stop(end);
}

function resetArena() {
  worldOrigin.originX = 0; worldOrigin.originZ = 0; worldOrigin.rebaseCount = 0; simTick = 0;
  resetCraterTerrain();
  resetCombatEffects();
  if (gpuPartBuf) {
    gpuBurstCursor=0;
    gpuBurstDirtyLo=GPU_PART_STATIC;
    gpuBurstDirtyHi=GPU_PART_CAP-1;
    for (let i=GPU_PART_STATIC*GPU_PART_FLOATS; i<gpuPartData.length; i++) gpuPartData[i]=0;
  }
  accumulator=0;
  playerVX=playerVZ=cameraShake=0;
  playerGrounded=true;
  kind.fill(EMPTY);
  counts.fill(0);
  for (const population of bySpecies) population.fill(0);
  for (let i=0; i<CAPACITY; i++) freeSlots[i] = CAPACITY-1-i;
  freeCount = CAPACITY;
  activeCount = portalCount = spawnSerial = 0;
  kineticActiveCount = 0;
  knockupActiveCount = 0;
  playerKnockupImmunity = 0;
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
  portalsPaused = false;
  effectType.fill(0);
  boltAge.fill(0);
  boltPierce.fill(0);
  boltHit1.fill(-1);
  boltHit2.fill(-1);
  invulnTimer.fill(0);
  arisePushed.fill(0);
  ariseOrigin.fill(0);
  ariseSerial = 0;
  boltCooldown = ariseCooldown = boltWindup = staff.boltTime = staff.ariseTime = 0;
  boltRequested = ariseRequested = false;
  if (++currentHashStamp === 0) { hashStamp.fill(0); currentHashStamp = 1; }
  weather.lightningFlash = 0;
  weather.lightningAge = 99;
  weather.thunderQueue.length = 0;
  weather.lightningNext = 3.5;
  restoreAllDestructibles();
  initWaterSolver();
  Object.assign(player,{x:0,z:0,y:sampleTerrainHeightAndNormal(0,0),vy:0,yaw:Math.PI,phase:0,speed:0,hp:100,hits:0,hit:0,jump:false,moveVX:0,moveVZ:0,moveSpeed:0});
  Object.assign(camera,{mode:0,yaw:0,pitch:-.18});
  if (typeof updateStreamChunks === 'function') updateStreamChunks(0, 0, true);
  updateCamera();
  syncControls();
}

function setKind(id, type) {
  const previous = kind[id], population=bySpecies[species[id]];
  if (previous!==EMPTY) { counts[previous]--; population[previous]--; }
  if (type!==EMPTY) { counts[type]++; population[type]++; }
  kind[id] = type;
}
function allocateAgent(type, px, pz, heading, creature = WOLF) {
  if (!freeCount) return -1;
  const id = freeSlots[--freeCount];
  activeIndex[id] = activeCount;
  active[activeCount++] = id;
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
    wyvWingPhase[id] = (spawnSerial * 2.39996323) % TAU;
    wyvBank[id] = wyvPitch[id] = wyvBreathFlash[id] = 0;
    wyvDiveStartX[id] = px; wyvDiveStartY[id] = y[id]; wyvDiveStartZ[id] = pz; wyvDiveDur[id] = 0.5;
  } else {
    wyvPhase[id] = WYV_GROUND; wyvAlt[id] = 0; wyvTimer[id] = 0; wyvFireCd[id] = 0; wyvBreathFlash[id] = 0;
  }
  // A new occupant can be hit independently of a previous occupant of this slot.
  for (let i=0; i<MAX_SHOCKS; i++) blastHit[i*(CAPACITY+1)+id]=0;
  state[id] = IDLE;
  strike[id] = 0;
  phase[id] = (spawnSerial * 2.39996323) % TAU;
  formation[id] = spawnSerial++ % 251;
  targetId[id] = -1;
  retarget[id] = id%17*.007;
  return id;
}
function releaseAgent(id) {
  setKind(id,EMPTY);
  const index = activeIndex[id], tail = active[--activeCount];
  active[index] = tail;
  activeIndex[tail] = index;
  team[id] = 0;
  freeSlots[freeCount++] = id;
}
function killWild(id) {
  if (kind[id] !== WILD) return;
  if (counts[CORPSE] === CORPSE_CAP) {
    let oldest = -1, age = -1;
    for (let i=0; i<activeCount; i++) {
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
    kineticList[kineticActiveCount++]=id;
  }
  if (wasAirWyvern) {
    vy[id]=Math.min(vy[id],1.2);
    angVelX[id]+=1.35;
  }
  angVelZ[id]+=(id%2 ? 1 : -1)*(isBoss(species[id]) ? 2.8 : 4.6);
  if (isBoss(species[id])) {
    emitDebris(x[id],z[id],1.7,18,8);
    shakeAt(x[id],z[id],.12,9);
    playSfx(SFX_STEP,x[id],z[id]);
  }
}
function damageAgent(id, amount) {
  if (invulnTimer[id] > 0) return;
  hp[id] -= amount;
  if (hp[id] > 0) return;
  if (kind[id] === WILD) killWild(id);
  else releaseAgent(id);
}
function summon(amount) {
  let made = 0;
  const start = spawnSerial;
  for (let i=0; i<amount && freeCount; i++) {
    const angle = (start + i)*2.39996323;
    const radius = 2.7 + 1.11*Math.sqrt(i + Math.min(counts[MINION],70)*.46);
    ensureSafeSpot(player.x+Math.sin(angle)*radius, player.z+Math.cos(angle)*radius, 0.85, safePos);
    allocateAgent(MINION, safePos[0], safePos[1], Math.PI-angle);
    made++;
  }
  announce(made === amount ? `${made} prajurit tengkorak dipanggil` : `${made} prajurit dipanggil · kapasitas arena penuh`);
}
function addPortal(px, pz, face) {
  const index = portalCount++;
  ensureSafeSpot(px, pz, 2.8, safePos);
  portalX[index] = safePos[0];
  portalZ[index] = safePos[1];
  portalY[index] = sampleTerrainHeightAndNormal(portalX[index],portalZ[index]);
  portalYaw[index] = face;
  portalSpecies[index] = index % MOB_MIX.length;
  portalBoss[index] = index % 3;
  portalClock[index] = portalFlash[index] = portalWave[index] = 0;
}
function openPortal() {
  if (portalCount === PORTAL_CAP) { announce('10 portal sudah terbuka · gunakan Hapus Portal'); return; }
  let px = player.x + Math.sin(camera.yaw)*13, pz = player.z - Math.cos(camera.yaw)*13;
  if (camera.mode === 2) {
    const aim = aimDistance(28);
    px = camera.x+camera.fx*aim;
    pz = camera.z+camera.fz*aim;
  }
  addPortal(px,pz,-camera.yaw);
  syncControls();
  announce(`Portal terbuka · ${portalCount}/10`);
}
function openPortalRing() {
  portalCount = 0;
  for (let i=0; i<PORTAL_CAP; i++) {
    const angle = i*TAU/PORTAL_CAP + .18, radius = 36 + 4.4*Math.sin(i*2.16);
    addPortal(Math.sin(angle)*radius,Math.cos(angle)*radius,angle+Math.PI);
  }
  syncControls();
  announce('10 portal mengelilingi arena');
}
function stepPortals(dt) {
  for (let i=0; i<portalCount; i++) {
    portalFlash[i]=Math.max(0,portalFlash[i]-dt);
    if (portalsPaused) continue;
    portalClock[i]+=dt;
    if (portalClock[i]+1e-8<crowd.period) continue;
    portalClock[i]=Math.max(0,portalClock[i]-crowd.period);
    const wave=++portalWave[i], angle=portalYaw[i];
    const amount=crowd.low+(crowd.low>1 ? (wave+i)%2 : 0);
    const bossWave=portalMode==='boss' && (wave+i*3)%7===0;
    let spawned=0;
    for (let j=0; j<amount && counts[WILD]<crowd.cap && freeCount; j++) {
      let creature=portalMode==='wolf' ? WOLF : portalMode==='goblin' ? GOBLIN :
        portalMode==='orc' ? ORC :
        portalMode==='ranged' ? ((portalSpecies[i]++&1) ? MAGE : ARCHER) : MOB_MIX[portalSpecies[i]%MOB_MIX.length];
      if (bossWave && j===0) {
        let boss=BOSS_MIX[portalBoss[i]++%BOSS_MIX.length];
        if (boss===WYVERN && (bySpecies[WYVERN][WILD]>=wyvernWildCap() || (crowdMode==='calm' && wave<BALANCE.wyvern.calmMinWave))) {
          boss=GROUND_BOSSES[(portalBoss[i]+i)%GROUND_BOSSES.length];
        }
        const totalWildBoss=bySpecies[OGRE][WILD]+bySpecies[GOLEM][WILD]+bySpecies[BRUTE][WILD]+bySpecies[WYVERN][WILD];
        const bossRoom=boss===WYVERN ? bySpecies[WYVERN][WILD]<wyvernWildCap() : bySpecies[boss][WILD]<6;
        if (bossRoom && totalWildBoss<16) creature=boss;
      }
      if (!isBoss(creature) && (portalMode==='mixed' || portalMode==='boss')) portalSpecies[i]++;
      const spread=(j-(amount-1)*.5)*.87;
      const px=portalX[i]+Math.sin(angle)*1.25+Math.cos(angle)*spread;
      const pz=portalZ[i]+Math.cos(angle)*1.25-Math.sin(angle)*spread;
      allocateAgent(WILD,px,pz,angle,creature);
      spawned++;
    }
    portalFlash[i]=spawned ? .83 : .19;
  }
}

function spawnBoss(creature) {
  if (counts[WILD]>=crowd.cap || !freeCount) { announce('Kapasitas unit liar penuh'); return; }
  const distance=camera.mode===2 ? aimDistance(creature===WYVERN ? 26 : 23) : creature===WYVERN ? 18 : creature===GOLEM ? 17 : creature===BRUTE ? 14 : 11;
  const px=camera.mode===2 ? camera.x+camera.fx*distance : player.x+Math.sin(camera.yaw)*distance;
  const pz=camera.mode===2 ? camera.z+camera.fz*distance : player.z-Math.cos(camera.yaw)*distance;
  ensureSafeSpot(px, pz, 2.2, safePos);
  const id=allocateAgent(WILD, safePos[0], safePos[1], -camera.yaw, creature);
  announce(creature===WYVERN ? 'Wyvern memasuki arena' : creature===GOLEM ? 'Golem memasuki arena' : creature===BRUTE ? 'Ogre memasuki arena' : 'Raksasa Tulang memasuki arena');
  return id;
}

function spawnOrc() {
  if (counts[WILD]>=crowd.cap || !freeCount) { announce('Kapasitas unit liar penuh'); return; }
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
  for (; made<40 && counts[WILD]<crowd.cap && freeCount; made++) {
    const angle=made*TAU/40+simTime*.28, radius=19+made%5*3.1;
    ensureSafeSpot(player.x+Math.sin(angle)*radius, player.z+Math.cos(angle)*radius, 1.0, safePos);
    allocateAgent(WILD, safePos[0], safePos[1], angle+Math.PI, MOB_MIX[made%MOB_MIX.length]);
  }
  announce(made ? made+' musuh memasuki arena' : 'Kapasitas unit liar penuh');
}

function buildHash() {
  if (++currentHashStamp === 0) { hashStamp.fill(0); currentHashStamp = 1; }
  for (let i=0; i<activeCount; i++) {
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
function isLiveWildTarget(target) {
  return target>=0 && kind[target]===WILD && hp[target]>0;
}

function nearestEnemy(id, range, maxPlayerDist = 0, canHitAir = true) {
  const px = x[id], pz = z[id], friend = team[id];
  if (friend===FRIEND ? !counts[WILD] : !(counts[MINION]+counts[RISEN])) return -1;
  const maxPD2 = maxPlayerDist > 0 ? maxPlayerDist * maxPlayerDist : 0;
  const use3D = canHitAir && (wyvernCounts[WILD] + wyvernCounts[RISEN]) > 0;
  const myY = use3D ? bodyCenterY(id) : 0;
  const hashCap = Math.min(range, 27);
  const firstPass = hashCap > 12 ? 0 : 1;
  for (let pass = firstPass; pass < 2; pass++) {
    const limit = pass === 0 ? 12 : hashCap;
    let best = limit*limit, result = -1;
    for (let cz=Math.floor((pz-limit)/CELL), endZ=Math.floor((pz+limit)/CELL); cz<=endZ; cz++) {
      const dz=Math.max(0,cz*CELL-pz,pz-(cz+1)*CELL);
      const width=Math.sqrt(Math.max(0,best-dz*dz));
      for (let cx=Math.floor((px-width)/CELL), endX=Math.floor((px+width)/CELL); cx<=endX; cx++) {
        for (let other=hashHeadAt(cx,cz); other!==-1; other=hashNext[other]) {
          if (cellX[other] !== cx || cellZ[other] !== cz || !team[other] || team[other] === friend) continue;
          if (!canHitAir && isFlyingWyvern(other)) continue;
          if (maxPD2 && distance2(x[other]-player.x, z[other]-player.z) > maxPD2) continue;
          let d = distance2(x[other]-px,z[other]-pz);
          if (use3D) {
            const dy = bodyCenterY(other) - myY;
            d += dy * dy;
          }
          if (d < best) { best = d; result = other; }
        }
      }
    }
    if (result >= 0) return result;
  }
  if (range > 27) {
    let best = range * range, result = -1;
    for (let i = 0; i < activeCount; i++) {
      const other = active[i];
      if (!team[other] || team[other] === friend) continue;
      if (!canHitAir && isFlyingWyvern(other)) continue;
      if (maxPD2 && distance2(x[other]-player.x, z[other]-player.z) > maxPD2) continue;
      let d = distance2(x[other]-px, z[other]-pz);
      if (use3D) {
        const dy = bodyCenterY(other) - myY;
        d += dy * dy;
      }
      if (d < best) { best = d; result = other; }
    }
    return result;
  }
  return -1;
}

const contactVelocity = new Float32Array(3);
let chainHits=0, debrisBounces=0, kineticCount=0;

function clearBodyMotion(id) {
  vx[id]=vy[id]=vz[id]=pitch[id]=roll[id]=angVelX[id]=angVelY[id]=angVelZ[id]=0;
  slideTimer[id]=sleepFlag[id]=support[id]=bedX[id]=bedZ[id]=0;
  tumble[id]=0;
  tumbleAge[id]=0;
  knockupFlag[id]=0;
}

function wakeBody(id, preserveSlope = false) {
  sleepFlag[id]=0;
  slideTimer[id]=0;
  if (!tumble[id]) {
    tumble[id]=1;
    tumbleAge[id]=0;
    kineticList[kineticActiveCount++]=id;
  }
  if (!preserveSlope) bedX[id]=bedZ[id]=0;
  if (state[id]===ATTACK) { state[id]=IDLE; timer[id]=Math.max(.45,timer[id]); }
}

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

function updateSupport(id) {
  const type=species[id], p=pitch[id], r=roll[id];
  support[id]=Math.abs(Math.cos(r)*Math.cos(p))*BODY_CENTER[type]
    +Math.abs(Math.sin(r))*BODY_WIDTH[type]+Math.abs(Math.cos(r)*Math.sin(p))*BODY_DEPTH[type];
}

function stepBody(id, dt) {
  const type=species[id], corpse=kind[id]===CORPSE;
  tumbleAge[id]+=dt;
  if (!Number.isFinite(x[id]) || !Number.isFinite(y[id]) || !Number.isFinite(z[id]) ||
      !Number.isFinite(vx[id]+vy[id]+vz[id]+pitch[id]+roll[id]+angVelX[id]+angVelY[id]+angVelZ[id]+yaw[id])) {
    x[id]=Number.isFinite(x[id]) ? x[id] : player.x;
    z[id]=Number.isFinite(z[id]) ? z[id] : player.z;
    y[id]=sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN;
    yaw[id]=0;
    clearBodyMotion(id);
    tumble[id]=Number(corpse);
  }
  const air=1-.31*dt;
  let dx=clamp(vx[id]*air,-26,26), dz=clamp(vz[id]*air,-26,26);
  let dy=clamp(vy[id]-GRAVITY*dt,-29,19);
  x[id]+=dx*dt;
  z[id]+=dz*dt;
  const floor=sampleTerrainHeightAndNormal(x[id],z[id],groundSample);
  y[id]+=dy*dt;
  const bodyHit=resolveStaticCollision(x[id],z[id],BODY_RADIUS[type]*.72,dx,dz,0,0,slideOut);
  if (bodyHit[0]!==x[id] || bodyHit[1]!==z[id]) {
    x[id]=bodyHit[0]; z[id]=bodyHit[1];
    dx=bodyHit[2]*.65; dz=bodyHit[3]*.65;
  }
  // Shallow-water drift & drag on floating/wading corpses and tumbling units.
  sampleWaterAt(x[id], z[id], waterSample);
  const wD = waterSample[0], wSurf = waterSample[1], wFx = waterSample[2], wFz = waterSample[3];
  const inFlow = wD > 0.14 && y[id] < wSurf + 0.15;
  const wyvernFloat = corpse && type === WYVERN && wD > 0.30;
  if (inFlow) {
    const flowK = corpse ? (type === WYVERN ? 0.32 : isBoss(type) ? 0.25 : 0.62) : 0.18;
    dx += (wFx * flowK - dx) * Math.min(1, 2.2 * dt);
    dz += (wFz * flowK - dz) * Math.min(1, 2.2 * dt);
    if (corpse && !isBoss(type) && wD > 0.35 && y[id] < wSurf - 0.18) {
      dy += (wSurf - 0.18 - y[id]) * 9.5 * dt;
    } else if (wyvernFloat) {
      const floatY = wSurf - 0.24;
      const targetDy = clamp((floatY - y[id]) * 5.2, -2.5, 4.5);
      dy += (targetDy - dy) * Math.min(1, 8.0 * dt);
    }
  }
  const contact=y[id]<=floor+.001;
  if (contact) {
    y[id]=floor+GROUND_SKIN;
    resolveGroundVelocity(dx,dy,dz,BODY_BOUNCE[type],BODY_FRICTION[type],1.65);
    dx=contactVelocity[0]; dy=contactVelocity[1]; dz=contactVelocity[2];
    if (!corpse) {
      const groundDamp = Math.max(0, 1 - 2.6 * dt);
      dx *= groundDamp;
      dz *= groundDamp;
    }
  }
  vx[id]=dx; vy[id]=dy; vz[id]=dz;
  const angularDrag=1-(contact ? 5.6 : .73)*dt;
  angVelX[id]=clamp(angVelX[id],-15,15)*angularDrag;
  angVelY[id]=clamp(angVelY[id],-15,15)*angularDrag;
  angVelZ[id]=clamp(angVelZ[id],-15,15)*angularDrag;
  pitch[id]=wrapAngle(pitch[id]+angVelX[id]*dt);
  yaw[id]=wrapAngle(yaw[id]+angVelY[id]*dt);
  roll[id]=wrapAngle(roll[id]+angVelZ[id]*dt);
  const speed=Math.hypot(dx,dy,dz);
  const slope=Math.hypot(groundSample[1],groundSample[3]);
  const flowSpd = inFlow ? Math.hypot(wFx, wFz) : 0;
  const spin=Math.abs(angVelX[id])+Math.abs(angVelY[id])+Math.abs(angVelZ[id]);
  if (!corpse) {
    if (contact && speed<3.2) {
      pitch[id]+=wrapAngle(-pitch[id])*dt*11;
      roll[id]+=wrapAngle(-roll[id])*dt*11;
      const blend=dt*9;
      bedX[id]=mix(bedX[id],.35*groundSample[1],blend);
      bedZ[id]=mix(bedZ[id],.35*groundSample[3],blend);
      slideTimer[id]=speed<1.35 && spin<2.2 ? slideTimer[id]+dt : 0;
    } else {
      slideTimer[id]=0;
      bedX[id]*=.83; bedZ[id]*=.83;
    }
    if ((contact && slideTimer[id]>0.22) || (contact && tumbleAge[id]>0.85) || tumbleAge[id]>2.4) {
      y[id]=Math.max(y[id],floor+GROUND_SKIN);
      clearBodyMotion(id);
      return;
    }
    updateSupport(id);
    return;
  }
  if (wyvernFloat && Math.abs(y[id] - (wSurf - 0.24)) < 0.38 && speed < 1.9) {
    const lie=(id%2 ? 1 : -1)*Math.PI*.5;
    pitch[id]+=wrapAngle(-pitch[id])*dt*6;
    roll[id]+=wrapAngle(lie-roll[id])*dt*6;
    y[id]=mix(y[id], wSurf - 0.24, Math.min(1, dt * 6));
    vy[id]*=0.82;
    angVelX[id]*=0.82; angVelY[id]*=0.82; angVelZ[id]*=0.82;
    slideTimer[id]=speed<0.95 && spin<1.1 ? slideTimer[id]+dt : 0;
    if (slideTimer[id]>.42) {
      bedX[id]=0; bedZ[id]=0;
      support[id]=BODY_WIDTH[type];
    }
    updateSupport(id);
    return;
  }
  if (contact && speed<1.7) {
    const lie=(id%2 ? 1 : -1)*Math.PI*.5;
    pitch[id]+=wrapAngle(-pitch[id])*dt*7;
    roll[id]+=wrapAngle(lie-roll[id])*dt*7;
    const blend=dt*9;
    bedX[id]=mix(bedX[id],groundSample[1],blend);
    bedZ[id]=mix(bedZ[id],groundSample[3],blend);
    slideTimer[id]=speed<.52 && spin<.72 && slope<.41 && flowSpd<.12 ? slideTimer[id]+dt : 0;
    if (slideTimer[id]>.29) {
      clearBodyMotion(id);
      sleepFlag[id]=1;
      roll[id]=lie; bedX[id]=groundSample[1]; bedZ[id]=groundSample[3];
      support[id]=BODY_WIDTH[type];
      return;
    }
  } else {
    slideTimer[id]=0;
    bedX[id]*=.83; bedZ[id]*=.83;
  }
  updateSupport(id);
}

function applyKnockup(id, ox, oz, radius, dmg, upVel, radialVel, isBossSource, side) {
  if (!kind[id] || (state[id]===RISING && invulnTimer[id]>0)) return;
  const dx=x[id]-ox, dz=z[id]-oz, d=Math.hypot(dx,dz);
  if (d>radius) return;
  const nx=d>.02 ? dx/d : Math.cos(id*2.4), nz=d>.02 ? dz/d : Math.sin(id*2.4);
  const fade=1-smoothstep(radius*.25,radius,d)*.45;
  const t=species[id];
  const massScale=isBoss(t) ? (isBossSource ? .42 : .16) : clamp(Math.sqrt(55/BODY_MASS[t]),.62,1.12);
  const allyHit=side===HOSTILE && team[id]===FRIEND;
  const impMult=fade*massScale*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
  wakeBody(id);
  tumbleAge[id]=0;
  knockupFlag[id]=1;
  vx[id]+=nx*radialVel*impMult;
  vz[id]+=nz*radialVel*impMult;
  vy[id]=Math.min(18.5,Math.max(vy[id]*.35,0)+upVel*impMult);
  const spinScale=impMult*(isBossSource ? 2.5 : 1.6);
  angVelX[id]+=((id&1) ? 1 : -1)*spinScale;
  angVelY[id]+=(slotNoise(id+7)-.5)*spinScale;
  angVelZ[id]+=(id%3===0 ? 1 : -1)*spinScale*.8;
  if (team[id] && team[id]!==side) {
    damageAgent(id,dmg*fade*(allyHit ? BALANCE.allyAoe.damageMult : 1));
  }
}

function knockupAt(px, pz, radius, dmg, upVel, radialVel, side, caster, isBossSource) {
  const r2=radius*radius;
  const py=sampleTerrainHeightAndNormal(px,pz);
  let count=0;
  for (let cz=Math.floor((pz-radius)/CELL), endZ=Math.floor((pz+radius)/CELL); cz<=endZ; cz++) {
    for (let cx=Math.floor((px-radius)/CELL), endX=Math.floor((px+radius)/CELL); cx<=endX; cx++) {
      for (let other=hashHeadAt(cx,cz); other!==-1; other=hashNext[other]) {
        if (other===caster || cellX[other]!==cx || cellZ[other]!==cz || !team[other] || team[other]===side) continue;
        if (distance2(x[other]-px,z[other]-pz)>r2 || Math.abs(y[other]-py)>3.2) continue;
        knockupTargets[count++]=other;
      }
    }
  }
  for (let i=0; i<count; i++) {
    applyKnockup(knockupTargets[i],px,pz,radius,dmg,upVel,radialVel,isBossSource,side);
  }
  if (side===HOSTILE && camera.mode!==2) {
    const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
    if (d<=radius && Math.abs(player.y-py)<3.2) {
      hitPlayer(Math.ceil(dmg*(isBossSource ? .62 : .55)*(1-.45*clamp(d/radius,0,1))));
      if (playerKnockupImmunity<=0) {
        const fpScale=camera.mode===1 ? BALANCE.knockup.firstPersonScale : 1;
        const pUp=(isBossSource ? BALANCE.knockup.playerBossUpVel : BALANCE.knockup.playerSmallUpVel)*fpScale;
        const pRad=(isBossSource ? BALANCE.knockup.playerBossRadVel : BALANCE.knockup.playerSmallRadVel)*fpScale;
        const nx=d>.02 ? dx/d : Math.sin(camera.yaw), nz=d>.02 ? dz/d : -Math.cos(camera.yaw);
        playerVX+=nx*pRad;
        playerVZ+=nz*pRad;
        player.vy=Math.max(player.vy,pUp);
        playerGrounded=false;
        playerKnockupImmunity=BALANCE.knockup.playerImmunity;
      }
    }
  }
  addEffect(isBossSource ? (side===FRIEND ? 11 : 9) : (side===FRIEND ? 10 : 8),px,py+.06,pz);
  if (waterDepthAt(px,pz)>.05) {
    emitGpuBurst(px,RIVER_WATER_Y+.08,pz,isBossSource ? 16 : 8,3);
    playSfx(SFX_WATER_SPLASH,px,pz);
  } else {
    emitGpuBurst(px,py+.22,pz,isBossSource ? 16 : 8,4);
  }
  shakeAt(px,pz,isBossSource ? .25 : .085,isBossSource ? 9 : 6);
  playSfx(isBossSource ? SFX_OGRE_UPHEAVAL : SFX_ORC_STOMP,px,pz);
}

function stepBodies(dt) {
  kineticCount=0;
  knockupActiveCount=0;
  for (let i=kineticActiveCount-1; i>=0; i--) {
    const id=kineticList[i];
    if (!kind[id] || !tumble[id] || sleepFlag[id]) {
      kineticList[i]=kineticList[--kineticActiveCount];
      continue;
    }
    stepBody(id,dt);
    if (tumble[id] && !sleepFlag[id]) {
      kineticCount++;
      if (knockupFlag[id]) knockupActiveCount++;
    } else kineticList[i]=kineticList[--kineticActiveCount];
  }
}

function bodyCenterY(id) {
  return y[id]+(tumble[id] || kind[id]===CORPSE ? support[id] : BODY_CENTER[species[id]]);
}

function collideBodies() {
  if (!kineticCount) return;
  for (let i=0; i<activeCount; i++) {
    const id=active[i];
    fastBody[id]=tumble[id] && vx[id]**2+vy[id]**2+vz[id]**2>FAST_SPEED**2 ? 1 : 0;
  }
  for (let i=0; i<activeCount; i++) {
    const a=active[i], fast=fastBody[a], corpse=kind[a]===CORPSE;
    if (!fast && !(corpse && tumble[a])) continue;
    const cx=cellX[a], cz=cellZ[a], ra=BODY_RADIUS[species[a]];
    for (let gz=cz-1; gz<=cz+1; gz++) for (let gx=cx-1; gx<=cx+1; gx++) {
      for (let b=hashHeadAt(gx,gz); b!==-1; b=hashNext[b]) {
        if (a===b || cellX[b]!==gx || cellZ[b]!==gz) continue;
        const rb=BODY_RADIUS[species[b]], reach=ra+rb;
        const dx=x[b]-x[a], dz=z[b]-z[a], flat=dx*dx+dz*dz;
        if (flat>=reach*reach) continue;
        // Apply one small split when a grounded corpse settles beside another body.
        if (corpse && kind[b]===CORPSE && (!tumble[b] || a<b) &&
            flat<(reach*.72)**2 && Math.abs(y[a]-y[b])<.48 && Math.abs(vy[a])<.85) {
          const d=Math.sqrt(flat), nx=d>.005 ? dx/d : a<b ? 1 : -1, nz=d>.005 ? dz/d : .15;
          const push=Math.min(.47,(reach*.72-d)*1.35);
          vx[a]-=nx*push; vz[a]-=nz*push;
          if (!sleepFlag[b]) { vx[b]+=nx*push; vz[b]+=nz*push; }
        }
        if (!fast || fastBody[b] && a>b) continue;
        const dy=bodyCenterY(b)-bodyCenterY(a), square=flat+dy*dy;
        if (square>=reach*reach) continue;
        const d=Math.sqrt(square), nx=d>.001 ? dx/d : 1, ny=d>.001 ? dy/d : 0, nz=d>.001 ? dz/d : 0;
        const approach=(vx[b]-vx[a])*nx+(vy[b]-vy[a])*ny+(vz[b]-vz[a])*nz;
        if (approach>=-2.3) continue;
        const restitution=Math.min(BODY_BOUNCE[species[a]],BODY_BOUNCE[species[b]])*.85;
        const impulse=-(1+restitution)*approach/(1/BODY_MASS[species[a]]+1/BODY_MASS[species[b]]);
        impulseBody(a,-impulse*nx,-impulse*ny,-impulse*nz,-nx,-nz);
        impulseBody(b,impulse*nx,impulse*ny,impulse*nz,nx,nz);
        const px=mix(x[a],x[b],.5), pz=mix(z[a],z[b],.5);
        chainHits++;
        addEffect(3,px,mix(bodyCenterY(a),bodyCenterY(b),.5),pz);
        playSfx(SFX_BONE,px,pz);
      }
    }
  }
}

function ogreFootfall(id) {
  const px=x[id], pz=z[id], cx=cellX[id], cz=cellZ[id];
  shakeAt(px,pz,.069,5);
  playSfx(SFX_STEP,px,pz);
  for (let gz=cz-1; gz<=cz+1; gz++) for (let gx=cx-1; gx<=cx+1; gx++) {
    for (let other=hashHeadAt(gx,gz); other!==-1; other=hashNext[other]) {
      if (other===id || isBoss(species[other]) || cellX[other]!==gx || cellZ[other]!==gz) continue;
      const dx=x[other]-px, dz=z[other]-pz, d=Math.hypot(dx,dz);
      if (d<.02 || d>1.95 || Math.abs(y[other]-y[id])>.8) continue;
      const nx=dx/d, nz=dz/d, force=135*(1-d/2.15);
      if (force>30) impulseBody(other,force*nx,force*.23,force*nz,nx,nz);
    }
  }
}

// Resolve damage after the agent loop so hash chains and the active list stay stable.
const hitTarget = new Int16Array(CAPACITY), hitDamage = new Uint8Array(CAPACITY);
let hitCount = 0;
const skillQueue=new Uint16Array(CAPACITY);
let skillCount=0;

function startSkill(id, action, tx, tz, ty) {
  skill[id]=action;
  state[id]=ATTACK;
  animTimer[id]=strike[id]=0;
  const face=yaw[id]=Math.atan2(tx-x[id],tz-z[id]);
  vx[id]=vz[id]=0;
  if (action===SLAM) {
    const s=Math.sin(face), c=Math.cos(face);
    aimX[id]=x[id]+c*OGRE_CLUB_X+s*OGRE_CLUB_Z;
    aimZ[id]=z[id]-s*OGRE_CLUB_X+c*OGRE_CLUB_Z;
  } else if (action===SMASH || action===SWEEP) {
    const reach=action===SMASH ? 1.08 : 1.5;
    aimX[id]=x[id]+Math.sin(face)*reach;
    aimZ[id]=z[id]+Math.cos(face)*reach;
  } else if (action===STOMP) {
    aimX[id]=x[id];
    aimZ[id]=z[id];
    specialCooldown[id]=mix(BALANCE.orc.stompCooldownMin,BALANCE.orc.stompCooldownMax,slotNoise(id+1+(5+patterns[id]++)*CAPACITY));
  } else if (action===UPHEAVAL) {
    aimX[id]=x[id]+Math.sin(face)*1.95;
    aimZ[id]=z[id]+Math.cos(face)*1.95;
    specialCooldown[id]=mix(BALANCE.ogreBoss.upheavalCooldownMin,BALANCE.ogreBoss.upheavalCooldownMax,slotNoise(id+1+(7+patterns[id]++)*CAPACITY));
  } else if (action===CLOBBER) {
    aimX[id]=x[id]+Math.sin(face)*2.45;
    aimZ[id]=z[id]+Math.cos(face)*2.45;
  } else if (action===WING_BUFFET || action===TAIL_SWIPE) {
    aimX[id]=x[id];
    aimZ[id]=z[id];
  } else {
    aimX[id]=tx;
    aimZ[id]=tz;
  }
  aimY[id]=ty;
  if (action===LEAP) {
    launchX[id]=x[id]; launchY[id]=y[id]; launchZ[id]=z[id];
    leapCooldown[id]=7.2;
  }
}

function advanceSkill(id, target, tx, tz, dt) {
  const action=skill[id], age=animTimer[id]+=dt, contact=SKILL_CONTACT[action];
  if (action===LEAP && age>=LEAP_WINDUP && !strike[id]) {
    const t=clamp((age-LEAP_WINDUP)/LEAP_FLIGHT,0,1);
    const floor=sampleTerrainHeightAndNormal(aimX[id],aimZ[id]);
    const px=mix(launchX[id],aimX[id],t), pz=mix(launchZ[id],aimZ[id],t);
    x[id]=px; z[id]=pz;
    vx[id]=t<1 ? (aimX[id]-launchX[id])/LEAP_FLIGHT : 0;
    vz[id]=t<1 ? (aimZ[id]-launchZ[id])/LEAP_FLIGHT : 0;
    vy[id]=t<1 ? (floor-launchY[id]+13.6*(1-2*t))/LEAP_FLIGHT : 0;
    const arc=mix(launchY[id],floor,t)+13.6*t*(1-t);
    y[id]=Math.max(sampleTerrainHeightAndNormal(px,pz)+GROUND_SKIN,arc);
  }
  if ((action===THROW || action===SHOOT || action===CAST) && !strike[id]) {
    if (team[id]===FRIEND && !isLiveWildTarget(target)) {
      state[id]=IDLE;
      skill[id]=0;
      return;
    }
    const targetY=target<0 ? player.y+1.05 : bodyCenterY(target);
    const tracking=dt*8;
    aimX[id]=mix(aimX[id],tx,tracking);
    aimZ[id]=mix(aimZ[id],tz,tracking);
    aimY[id]=mix(aimY[id],targetY,tracking);
    yaw[id]+=wrapAngle(Math.atan2(aimX[id]-x[id],aimZ[id]-z[id])-yaw[id])*dt*9;
  }
  if (!strike[id] && age>=contact) {
    strike[id]=1;
    skillQueue[skillCount++]=id;
  }
  if (age>=SKILL_DURATION[action]) {
    state[id]=IDLE;
    timer[id]=(action===SHOOT || action===CAST)
      ? SKILL_COOLDOWN[action]*(.8+.4*slotNoise(id+1+(3+patterns[id]++)*CAPACITY))
      : SKILL_COOLDOWN[action]+id%11*.043;
  }
}

function wyvernDiveImpact(id) {
  const ix=x[id], iz=z[id], side=team[id], risen=side===FRIEND;
  const dmg=risen ? BALANCE.wyvern.diveDamageRisen : BALANCE.wyvern.diveDamageWild;
  knockupAt(ix,iz,BALANCE.wyvern.diveRadius,dmg,BALANCE.wyvern.diveUpVel,BALANCE.wyvern.diveRadialVel,side,id,true);
  cutCrater(ix,iz,BALANCE.wyvern.diveCraterRadius,BALANCE.wyvern.diveCraterDepth);
  settleCrater(ix,iz,BALANCE.wyvern.diveCraterRadius);
  damagePropsInRadius(ix,iz,BALANCE.wyvern.diveRadius*1.08,BALANCE.wyvern.divePropDamage,640);
  damageBridgeInRadius(ix,iz,BALANCE.wyvern.diveRadius,BALANCE.wyvern.divePropDamage);
  emitDebris(ix,iz,3.6,26,7.5);
  const fy=Math.max(sampleTerrainHeightAndNormal(ix,iz),RIVER_WATER_Y);
  emitGpuBurst(ix,fy+.42,iz,24,risen ? 8 : 7,0,0.4,0,1.45);
  emitGpuBurst(ix,fy+.35,iz,12,9,0,0.3,0,1.2);
  shakeAt(ix,iz,.28,12);
  playSfx(SFX_WYV_SLAM,ix,iz);
}

function stepWyvern(id, dt) {
  const type=kind[id], enemy=type===WILD, risen=type===RISEN;
  const px=x[id], pz=z[id], py=y[id];
  wyvBreathFlash[id]=Math.max(0,wyvBreathFlash[id]-dt);
  retarget[id]-=dt;
  const targetRange=36, maxAggro=targetRange+BALANCE.aggro.allyBonusRange;
  const allyEngRange=58, allyLeash=72;
  const playerDistance=Math.hypot(px-player.x,pz-player.z);
  const aggroRange=enemy
    ? (playerDistance<BALANCE.aggro.playerThreatMin ? playerDistance : Math.min(maxAggro,playerDistance/BALANCE.aggro.allyBias))
    : (playerDistance<=allyLeash ? allyEngRange : 18);
  let target=targetId[id];
  const keepRange=enemy ? aggroRange+6 : allyEngRange+8;
  const outOfLeash=!enemy && target>=0 && (playerDistance>allyLeash+6 || distance2(x[target]-player.x,z[target]-player.z)>(allyLeash+4)**2);
  if (target>=0 && (outOfLeash || !team[target] || team[target]===team[id] || distance2(x[target]-px,z[target]-pz)>keepRange*keepRange)) {
    target=-1;
  }
  if (wyvPhase[id]!==WYV_DIVE_TELEGRAPH && wyvPhase[id]!==WYV_DIVING && state[id]!==ATTACK && retarget[id]<=0) {
    target=nearestEnemy(id,aggroRange,enemy ? 0 : allyLeash,true);
    retarget[id]=target<0 ? .28+id%13*.018 : .42+id%11*.02;
  }
  targetId[id]=target;
  let tx=player.x, tz=player.z;
  const fighting=target>=0 || enemy;
  if (target>=0) {
    tx=x[target]+vx[target]*.12;
    tz=z[target]+vz[target]*.12;
  } else if (!enemy) {
    const slot=formation[id], orbit=slot*2.39996323+simTime*.25;
    tx+=Math.sin(orbit)*10.5;
    tz+=Math.cos(orbit)*10.5;
  }
  const dx=tx-px, dz=tz-pz, dist=Math.hypot(dx,dz);
  const ph=wyvPhase[id];
  if (ph===WYV_AIR) {
    wyvWingPhase[id]=(wyvWingPhase[id]+dt*5.2)%TAU;
    wyvFireCd[id]=Math.max(0,wyvFireCd[id]-dt);
    wyvTimer[id]-=dt;
    // Orbit comfortably around target at airAlt above local terrain/water.
    const orbitR=BALANCE.wyvern.orbitRadius;
    const radial=Math.max(.1,dist), dirX=dx/radial, dirZ=dz/radial;
    const sign=wyvOrbitSign[id] || 1;
    const tangX=-dirZ*sign, tangZ=dirX*sign;
    const rErr=clamp((radial-orbitR)*.22,-.85,.95);
    let steerX=(tangX+dirX*rErr)*BALANCE.wyvern.airSpeed;
    let steerZ=(tangZ+dirZ*rErr)*BALANCE.wyvern.airSpeed;
    const floor=Math.max(sampleTerrainHeightAndNormal(px,pz),RIVER_WATER_Y);
    let desiredY=floor+wyvAlt[id]+Math.sin(simTime*1.35+id)*.45;
    // 3D separation between flying Wyverns so ~10.8 m wingspans never clip through each other.
    if ((wyvernCounts[WILD]+wyvernCounts[RISEN])>1) {
      let sepX=0, sepY=0, sepZ=0;
      for (let k=0; k<activeCount; k++) {
        const o=active[k];
        if (o===id || species[o]!==WYVERN || !isFlyingWyvern(o)) continue;
        const sx=px-x[o], sy=py-y[o], sz=pz-z[o];
        const d3=Math.hypot(sx,sy,sz);
        if (d3<11.5) {
          const push=(11.5-d3)*.85/Math.max(.2,d3);
          sepX+=sx*push; sepY+=sy*push*.55; sepZ+=sz*push;
        }
      }
      steerX+=sepX*2.4; steerZ+=sepZ*2.4; desiredY+=clamp(sepY,-2.5,2.5);
    }
    const blend=Math.min(1,dt*3.2);
    vx[id]+=(steerX-vx[id])*blend;
    vz[id]+=(steerZ-vz[id])*blend;
    vy[id]+=(clamp((desiredY-py)*3.2,-6.5,6.5)-vy[id])*Math.min(1,dt*4.5);
    x[id]+=vx[id]*dt; z[id]+=vz[id]*dt;
    y[id]=Math.max(sampleTerrainHeightAndNormal(x[id],z[id])+2.5,py+vy[id]*dt);
    const spd=Math.hypot(vx[id],vz[id]);
    if (spd>.4) yaw[id]+=wrapAngle(Math.atan2(vx[id],vz[id])-yaw[id])*Math.min(1,dt*4.6);
    wyvBank[id]=mix(wyvBank[id],clamp(sign*.34,-.5,.5),Math.min(1,dt*3.6));
    wyvPitch[id]=mix(wyvPitch[id],clamp(-vy[id]*.04,-.25,.25),Math.min(1,dt*4));
    // Breath fireball during air phase.
    if (fighting && wyvFireCd[id]<=0 && dist<=34) {
      launchWyvernFireball(id,target,tx,tz);
      wyvFireCd[id]=mix(BALANCE.wyvern.fireballCooldownMin,BALANCE.wyvern.fireballCooldownMax,slotNoise(id+1+(11+patterns[id]++)*CAPACITY));
      wyvBreathFlash[id]=.45;
    }
    // Transition to Dive Slam telegraph when air timer expires.
    if (wyvTimer[id]<=0 && fighting && dist<=36) {
      const safeDive=resolveStaticCollision(tx,tz,1.8,0,0,0,0,slideOut);
      aimX[id]=safeDive[0]; aimZ[id]=safeDive[1];
      aimY[id]=sampleTerrainHeightAndNormal(aimX[id],aimZ[id]);
      wyvPhase[id]=WYV_DIVE_TELEGRAPH;
      wyvTimer[id]=BALANCE.wyvern.diveTelegraphTime;
      state[id]=IDLE; skill[id]=0;
      vx[id]*=.25; vz[id]*=.25; vy[id]=0;
      playSfx(SFX_WYV_SLAM,px,pz);
    }
    return;
  }
  if (ph===WYV_DIVE_TELEGRAPH) {
    wyvWingPhase[id]=(wyvWingPhase[id]+dt*7.8)%TAU;
    wyvTimer[id]-=dt;
    yaw[id]+=wrapAngle(Math.atan2(aimX[id]-px,aimZ[id]-pz)-yaw[id])*Math.min(1,dt*8);
    wyvBank[id]=mix(wyvBank[id],0,Math.min(1,dt*6));
    wyvPitch[id]=mix(wyvPitch[id],-.28,Math.min(1,dt*6));
    vx[id]*=Math.max(0,1-4*dt); vz[id]*=Math.max(0,1-4*dt);
    x[id]+=vx[id]*dt; z[id]+=vz[id]*dt;
    if (wyvTimer[id]<=0) {
      wyvDiveStartX[id]=x[id]; wyvDiveStartY[id]=y[id]; wyvDiveStartZ[id]=z[id];
      aimY[id]=sampleTerrainHeightAndNormal(aimX[id],aimZ[id]);
      const diveDist=Math.hypot(aimX[id]-x[id],aimY[id]-y[id],aimZ[id]-z[id]);
      wyvDiveDur[id]=clamp(diveDist/BALANCE.wyvern.diveSpeed,.32,.85);
      wyvPhase[id]=WYV_DIVING;
      wyvTimer[id]=0;
      playSfx(SFX_WYV_WING,x[id],z[id]);
    }
    return;
  }
  if (ph===WYV_DIVING) {
    wyvTimer[id]+=dt;
    const t=clamp(wyvTimer[id]/Math.max(.05,wyvDiveDur[id]),0,1);
    const e=Math.pow(t,1.35);
    // Live elevation refresh so collapsing bridges or carved craters update the landing spot.
    aimY[id]=sampleTerrainHeightAndNormal(aimX[id],aimZ[id]);
    const nx=mix(wyvDiveStartX[id],aimX[id],t);
    const nz=mix(wyvDiveStartZ[id],aimZ[id],t);
    const ny=mix(wyvDiveStartY[id],aimY[id]+GROUND_SKIN,e);
    vx[id]=(nx-px)/Math.max(.008,dt); vz[id]=(nz-pz)/Math.max(.008,dt); vy[id]=(ny-py)/Math.max(.008,dt);
    x[id]=nx; z[id]=nz; y[id]=Math.max(aimY[id]+GROUND_SKIN,ny);
    yaw[id]=Math.atan2(aimX[id]-wyvDiveStartX[id],aimZ[id]-wyvDiveStartZ[id]);
    wyvPitch[id]=mix(wyvPitch[id],.62,Math.min(1,dt*10));
    wyvBank[id]=0;
    wyvWingPhase[id]=(wyvWingPhase[id]+dt*3.2)%TAU;
    if ((simTick&1)===0) emitGpuBurst(x[id],y[id]+1.2,z[id],2,risen ? 8 : 7,0,0.2,0,0.7);
    if (t>=1 || y[id]<=aimY[id]+.12) {
      const landed=resolveStaticCollision(aimX[id],aimZ[id],BODY_RADIUS[WYVERN]*.85,0,0,0,0,slideOut);
      x[id]=landed[0]; z[id]=landed[1];
      y[id]=sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN;
      vx[id]=vy[id]=vz[id]=0;
      wyvPitch[id]=wyvBank[id]=0;
      wyvernDiveImpact(id);
      wyvPhase[id]=WYV_GROUND;
      wyvTimer[id]=mix(BALANCE.wyvern.groundDurationMin,BALANCE.wyvern.groundDurationMax,slotNoise(id+1+(17+patterns[id]++)*CAPACITY));
      timer[id]=.55;
      state[id]=IDLE; skill[id]=0;
    }
    return;
  }
  if (ph===WYV_GROUND) {
    wyvTimer[id]-=dt;
    wyvPitch[id]=mix(wyvPitch[id],0,Math.min(1,dt*8));
    wyvBank[id]=mix(wyvBank[id],0,Math.min(1,dt*8));
    if (state[id]===ATTACK) {
      advanceSkill(id,target,tx,tz,dt);
      const fl=sampleTerrainHeightAndNormal(x[id],z[id]);
      y[id]=fl+GROUND_SKIN;
      return;
    }
    if (dist>.05) yaw[id]+=wrapAngle(Math.atan2(dx,dz)-yaw[id])*Math.min(1,dt*6.2);
    if (fighting && timer[id]<=0 && dist<=6.2) {
      const action=(patterns[id]++&1)===0 ? WING_BUFFET : TAIL_SWIPE;
      startSkill(id,action,tx,tz,target<0 ? player.y+1.05 : bodyCenterY(target));
      return;
    }
    if (wyvTimer[id]<=0) {
      wyvPhase[id]=WYV_TAKEOFF;
      wyvTimer[id]=0;
      launchY[id]=y[id];
      state[id]=IDLE; skill[id]=0;
      const fx=Math.sin(yaw[id]), fz=Math.cos(yaw[id]);
      emitGpuBurst(px,py+.6,pz,12,10,fx,.35,fz,1.6);
      playSfx(SFX_WYV_WING,px,pz);
      return;
    }
    let speed=dist>4.4 ? BALANCE.wyvern.groundSpeed : 0;
    sampleWaterAt(px,pz,waterSample);
    if (waterSample[0]>.45) speed*=.88;
    const len=Math.max(.1,dist);
    const gx=dx/len*speed, gz=dz/len*speed;
    vx[id]+=(gx-vx[id])*Math.min(1,dt*6);
    vz[id]+=(gz-vz[id])*Math.min(1,dt*6);
    const hit=resolveStaticCollision(px+vx[id]*dt,pz+vz[id]*dt,BODY_RADIUS[WYVERN]*.88,vx[id],vz[id],gx,gz,slideOut);
    x[id]=hit[0]; z[id]=hit[1]; vx[id]=hit[2]; vz[id]=hit[3];
    y[id]=sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN;
    const spdNow=Math.hypot(vx[id],vz[id]);
    state[id]=spdNow>.25 ? RUN : IDLE;
    phase[id]=(phase[id]+dt*spdNow*1.75)%TAU;
    wyvWingPhase[id]=(wyvWingPhase[id]+dt*2.4)%TAU;
    return;
  }
  // WYV_TAKEOFF
  wyvTimer[id]+=dt;
  const t=clamp(wyvTimer[id]/BALANCE.wyvern.takeoffDuration,0,1);
  const ease=smoothstep(0,1,t);
  const targetAlt=Math.max(sampleTerrainHeightAndNormal(px,pz),RIVER_WATER_Y)+wyvAlt[id];
  const ny=mix(launchY[id],targetAlt,ease);
  const fx=Math.sin(yaw[id]), fz=Math.cos(yaw[id]);
  vx[id]=fx*BALANCE.wyvern.airSpeed*.45*ease;
  vz[id]=fz*BALANCE.wyvern.airSpeed*.45*ease;
  vy[id]=(ny-py)/Math.max(.008,dt);
  x[id]+=vx[id]*dt; z[id]+=vz[id]*dt; y[id]=Math.max(sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN,ny);
  wyvWingPhase[id]=(wyvWingPhase[id]+dt*8.5)%TAU;
  wyvPitch[id]=-.25*(1-t);
  wyvBank[id]=0;
  if (t>=1) {
    wyvPhase[id]=WYV_AIR;
    wyvTimer[id]=mix(BALANCE.wyvern.airDurationMin,BALANCE.wyvern.airDurationMax,slotNoise(id+1+(23+patterns[id]++)*CAPACITY));
    wyvFireCd[id]=1.1+slotNoise(id+1+(31+patterns[id]++)*CAPACITY)*.8;
  }
}

function stepAgents(dt) {
  hitCount = skillCount = 0;
  for (let i=0; i<activeCount; i++) {
    const id = active[i], type = kind[id];
    if (type === CORPSE) {
      timer[id] += dt;
      if (timer[id] >= CORPSE_LIFE) { releaseAgent(id); i--; }
      continue;
    }
    const creature=species[id], boss=isBoss(creature);
    if (boss) {
      barHp[id]=mix(barHp[id],clamp(hp[id]/(type===WILD ? WILD_HP[creature] : RISEN_HP[creature]),0,1),dt*10);
      leapCooldown[id]=Math.max(0,leapCooldown[id]-dt);
    }
    if (specialCooldown[id] > 0) specialCooldown[id] = Math.max(0, specialCooldown[id] - dt);
    if (invulnTimer[id] > 0) invulnTimer[id] = Math.max(0, invulnTimer[id] - dt);
    if (state[id] === RISING) {
      animTimer[id] += dt;
      if (animTimer[id] < RISE_TIME) continue;
      state[id] = IDLE;
    }
    timer[id] = Math.max(0,timer[id]-dt);
    if (creature === WYVERN) {
      if (tumble[id]) continue;
      stepWyvern(id, dt);
      continue;
    }
    if (tumble[id]) continue;
    retarget[id] -= dt;
    const px=x[id], pz=z[id], enemy=type===WILD;
    const goblin=creature===GOBLIN, ogre=creature===OGRE, orc=creature===ORC, brute=creature===BRUTE, ranged=isRanged(creature);
    const canHitAir = ranged || creature === GOLEM;
    const targetRange=creature===GOLEM ? 30 : ranged ? 27 : (ogre || brute) ? 21 : orc ? 17 : 15;
    const playerDist = distance2(px-player.x,pz-player.z);
    const playerDistance = Math.sqrt(playerDist);
    const maxAggro = targetRange + BALANCE.aggro.allyBonusRange;
    const allyEngRange = creature===GOLEM ? 56 : brute ? 54 : ranged ? 52 : ogre ? 50 : 46;
    const allyLeash = 72;
    const aggroRange = enemy
      ? (playerDistance < BALANCE.aggro.playerThreatMin
          ? playerDistance
          : Math.min(maxAggro, playerDistance / BALANCE.aggro.allyBias))
      : (playerDistance <= allyLeash ? allyEngRange : 18);
    let target = targetId[id];
    const keepRange = enemy ? aggroRange + 2 : allyEngRange + 6;
    const outOfLeash = !enemy && target >= 0 && (playerDistance > allyLeash + 6 || distance2(x[target]-player.x, z[target]-player.z) > (allyLeash + 4)*(allyLeash + 4));
    if (target >= 0 && (outOfLeash || !team[target] || team[target] === team[id] || (!canHitAir && isFlyingWyvern(target)) || distance2(x[target]-px,z[target]-pz) > keepRange*keepRange)) {
      target = -1;
    }
    const farUnit = playerDistance > 105;
    const midUnit = playerDistance > 45;
    const doSteer = farUnit ? (((simTick + id) & 3) === 0) : midUnit ? (((simTick + id) & 1) === 0) : true;
    if (state[id] !== ATTACK && retarget[id] <= 0 && (!farUnit || doSteer)) {
      target = nearestEnemy(id, aggroRange, enemy ? 0 : allyLeash, canHitAir);
      retarget[id] = target < 0 ? .23 + id%17*.015 : .37 + id%13*.019;
    }
    targetId[id] = target;
    let tx = player.x, tz = player.z;
    const fighting = target >= 0 || enemy;
    if (target >= 0) {
      tx = x[target] + vx[target]*.09;
      tz = z[target] + vz[target]*.09;
    } else if (!enemy) {
      const slot = formation[id], orbit = slot*2.39996323 + simTime*(type === RISEN ? .29 : .19);
      const radius = (type === RISEN ? 2.6 : 3.2) + .75*Math.sqrt(slot%100);
      tx += Math.sin(orbit)*radius;
      tz += Math.cos(orbit)*radius;
    }
    let dx = tx-px, dz = tz-pz;
    const dist=Math.hypot(dx,dz);
    const rangedCombat=ranged && fighting, archer=creature===ARCHER;
    const rangeError=rangedCombat ? dist-((archer ? 17.5 : 15.5)+rangedOffset[id]*(archer ? 3.5 : 2.8)) : 0;
    const reach=ogre ? 4.65 : brute ? 5.0 : creature===GOLEM ? 6 : orc ? BALANCE.orc.meleeCleaveRadius : goblin ? 1.13 : type===MINION ? 1.55 : 1.48;
    if (dist>.025 && !((boss || ranged) && state[id]===ATTACK)) {
      yaw[id]+=wrapAngle(Math.atan2(dx,dz)-yaw[id])*Math.min(1,dt*(boss ? 7 : 12));
    }
    if (fighting && timer[id]<=0 && state[id]!==ATTACK) {
      let action=0;
      if (ogre) {
        if (dist<=reach) action=patterns[id]++%2 ? SWEEP : SLAM;
        else if (enemy && dist>=7 && dist<=16 && !leapCooldown[id]) action=LEAP;
      } else if (brute) {
        if (dist<=5.6 && specialCooldown[id]<=0) action=UPHEAVAL;
        else if (dist<=reach) action=CLOBBER;
      } else if (creature===GOLEM) {
        if (dist<=reach) action=SMASH;
        else if (dist>=10 && dist<=26) action=THROW;
      } else if (orc) {
        if (dist<=BALANCE.orc.stompTriggerRange && specialCooldown[id]<=0) action=STOMP;
        else if (dist<=reach) {
          state[id]=ATTACK; skill[id]=0;
          animTimer[id]=strike[id]=0;
        }
      } else if (ranged) {
        const min = archer ? 3.5 : 3.2, max = archer ? 28.0 : 25.5;
        if (dist >= min && dist <= max) action = archer ? SHOOT : CAST;
      } else if (dist<=reach) {
        state[id]=ATTACK; skill[id]=0;
        animTimer[id]=strike[id]=0;
      }
      if (action) startSkill(id,action,tx,tz,target<0 ? player.y+1.05 : bodyCenterY(target));
    }
    if ((boss || ranged || (orc && skill[id]===STOMP)) && state[id]===ATTACK) {
      advanceSkill(id,target,tx,tz,dt);
      continue;
    }
    let speed = brute ? (enemy ? 1.56 : 1.78) : ogre ? (enemy ? 1.95 : 2.25) : boss ? 1.67 : ranged ? 4.3 :
      orc ? (enemy ? 4.35 : 4.65) : goblin ? (enemy ? 5.85 : 6.1) : type === MINION ? 3.25 : enemy ? 4.65 : 5.15;
    sampleWaterAt(px, pz, waterSample);
    const wDepth = waterSample[0], wFlowX = waterSample[2], wFlowZ = waterSample[3];
    if (wDepth > 0.45) speed *= boss ? 0.94 : 0.88;
    let strafe=0;
    if (!fighting) speed*=clamp((dist-.3)*.66,0,1);
    else if (rangedCombat) {
      speed*=clamp(rangeError*.52,-.78,1);
      const error=Math.abs(rangeError);
      if (dist >= 4.0 && dist <= (archer ? 27 : 24.5)) {
        strafe = 1.65 * (1 - smoothstep(2.5, 9.0, error) * 0.65) * Math.sin(simTime * strafeRate[id] + strafePhase[id]);
      }
    } else if (dist<reach*.82) speed=0;
    if (state[id]===ATTACK) {
      animTimer[id]+=dt;
      const contact=orc ? .24 : goblin ? .14 : .22;
      speed=type===MINION ? .34 : animTimer[id]<contact ? (goblin ? 3.55 : orc ? 2.45 : 3.05) : .42;
      if (!strike[id] && animTimer[id]>=contact) {
        strike[id]=1;
        if (dist<=reach+.32 && (target>=0 ? Math.abs(y[target]-y[id])<2.1 : enemy && playerGrounded)) {
          const cx=mix(px,tx,.67), cz=mix(pz,tz,.67);
          addEffect(3,cx,sampleTerrainHeightAndNormal(cx,cz)+.65,cz);
          playSfx(goblin || orc ? SFX_DAGGER : type===MINION ? SFX_BONE : SFX_BITE,cx,cz);
          if (creature===WOLF && target>=0) {
            const nx=Math.sin(yaw[id]), nz=Math.cos(yaw[id]);
            impulseBody(target,nx*99,37,nz*99,nx,nz);
          }
          const primaryDmg = orc ? (enemy ? BALANCE.orc.meleeDamageWild : BALANCE.orc.meleeDamageRisen) :
            goblin ? (enemy ? 9 : 17) : type===MINION ? 24 : enemy ? 12 : 21;
          hitTarget[hitCount]=target;
          hitDamage[hitCount++]=primaryDmg;
          if (orc) {
            const fx=Math.sin(yaw[id]), fz=Math.cos(yaw[id]), cleaveR=BALANCE.orc.meleeCleaveRadius;
            let extra=0;
            for (let gz=cellZ[id]-1; gz<=cellZ[id]+1 && extra<2; gz++) {
              for (let gx=cellX[id]-1; gx<=cellX[id]+1 && extra<2; gx++) {
                for (let other=hashHeadAt(gx,gz); other!==-1 && extra<2; other=hashNext[other]) {
                  if (other===target || cellX[other]!==gx || cellZ[other]!==gz || !team[other] || team[other]===team[id]) continue;
                  const odx=x[other]-px, odz=z[other]-pz, od=Math.hypot(odx,odz);
                  if (od>cleaveR+.25 || odx*fx+odz*fz<od*.25 || Math.abs(y[other]-y[id])>2.1) continue;
                  hitTarget[hitCount]=other;
                  hitDamage[hitCount++]=Math.round(primaryDmg*.7);
                  extra++;
                }
              }
            }
          }
        }
      }
      if (creature===WOLF && animTimer[id]>=contact) {
        wakeBody(id);
        vx[id]=Math.sin(yaw[id])*7.5; vy[id]=1.3; vz[id]=Math.cos(yaw[id])*7.5;
        timer[id]=.55;
      }
      if (animTimer[id]>=(orc ? .56 : goblin ? .32 : .48)) {
        state[id]=RUN;
        timer[id]=orc ? (enemy ? .68 : .50) : goblin ? (enemy ? .44 : .31) : enemy ? .65 : .42;
      }
    } else state[id]=Math.abs(speed)+Math.abs(strafe)>.18 ? RUN : IDLE;
    if (tumble[id]) continue;
    const length=Math.max(.1,dist), tangentX=rangedCombat ? dz/length : 0, tangentZ=rangedCombat ? -dx/length : 0;
    const inv=speed/length;
    dx=dx*inv+tangentX*strafe;
    dz=dz*inv+tangentZ*strafe;
    if (doSteer) {
      const cx = cellX[id], cz = cellZ[id];
      let sx = 0, sz = 0;
      for (let gz=cz-1; gz<=cz+1; gz++) for (let gx=cx-1; gx<=cx+1; gx++) {
        for (let other=hashHeadAt(gx,gz); other!==-1; other=hashNext[other]) {
          if (other===id || !team[other] || cellX[other]!==gx || cellZ[other]!==gz || Math.abs(y[other]-y[id])>1.65) continue;
          const ax = px-x[other], az = pz-z[other], d = ax*ax+az*az;
          const sameTeam=team[other]===team[id], rangedPair=ranged && sameTeam && isRanged(species[other]);
          const radius=boss || isBoss(species[other]) ? 2.05 : rangedPair ? 1.68 : sameTeam ? 1.23 : .81;
          if (d >= radius*radius) continue;
          if (d < .00001) { sx += id > other ? 1.8 : -1.8; continue; }
          const push = (radius/Math.sqrt(d)-1)*5.2;
          sx += ax*push;
          sz += az*push;
          if (rangedPair && rangedCombat) {
            const lateral=(ax*tangentX+az*tangentZ)*push*.45;
            sx+=tangentX*lateral;
            sz+=tangentZ*lateral;
          }
        }
      }
      if (playerDist < 1.21 && playerDist > .00001) {
        const push = (1.1/Math.sqrt(playerDist)-1)*4;
        sx += (px-player.x)*push;
        sz += (pz-player.z)*push;
      }
      const steer = Math.min(1,dt*(farUnit ? 22 : midUnit ? 16 : 10));
      const maxSep = Math.max(1.4, Math.abs(speed) * 0.72 + (rangedCombat ? 1.2 : 0.4));
      const separationLimit = Math.max(1, Math.hypot(sx, sz) / maxSep);
      let sepX = sx / separationLimit, sepZ = sz / separationLimit;
      if (fighting && !rangedCombat && Math.abs(speed) > 0.5) {
        const gLen2 = dx * dx + dz * dz;
        if (gLen2 > 0.04) {
          const opp = (sepX * dx + sepZ * dz) / gLen2;
          if (opp < 0) {
            const flankSign = (id & 1) ? 1 : -1;
            sepX -= dx * opp * 0.65;
            sepZ -= dz * opp * 0.65;
            sepX += -dz * flankSign * Math.min(1.4, -opp * 0.55);
            sepZ += dx * flankSign * Math.min(1.4, -opp * 0.55);
          }
        }
      }
      vx[id] += (dx + sepX - vx[id]) * steer;
      vz[id] += (dz + sepZ - vz[id]) * steer;
    }
    const flowDrift = wDepth > 0.30 ? (boss ? 0.08 : 0.16) : 0;
    let driftX = wFlowX * flowDrift, driftZ = wFlowZ * flowDrift;
    const driftCap = 0.35 * Math.max(1.5, Math.abs(speed));
    const driftSpd = Math.hypot(driftX, driftZ);
    if (driftSpd > driftCap) { const k = driftCap / driftSpd; driftX *= k; driftZ *= k; }
    let nextX = px + (vx[id] + driftX) * dt;
    let nextZ = pz + (vz[id] + driftZ) * dt;
    const hit=resolveStaticCollision(nextX,nextZ,boss ? BODY_RADIUS[creature]*.88 : BODY_RADIUS[creature]*.75,vx[id],vz[id],dx,dz,slideOut);
    x[id]=hit[0];
    z[id]=hit[1];
    vx[id]=hit[2];
    vz[id]=hit[3];
    const floorNow=sampleTerrainHeightAndNormal(x[id],z[id]);
    if (y[id] > floorNow + 0.55) {
      wakeBody(id);
      vy[id] = Math.min(vy[id], -0.5);
    } else {
      y[id]=floorNow+GROUND_SKIN;
    }
    const speedNow=Math.hypot(vx[id],vz[id]), oldPhase=phase[id];
    phase[id]=(oldPhase+dt*(boss ? speedNow*2.05 : 2.1+speedNow*2.85))%TAU;
    if (!farUnit && wDepth > 0.12 && speedNow > 1.25 && Math.floor(simTime*5+id)!==Math.floor((simTime-dt)*5+id)) {
      emitGpuBurst(x[id], waterSample[1] > -1e5 ? waterSample[1] + 0.04 : RIVER_WATER_Y + 0.04, z[id], 3, 3);
    }
    if (boss && speedNow>.75 && (oldPhase<Math.PI)!==(phase[id]<Math.PI)) ogreFootfall(id);
  }
  // Apply all hits before releasing any slots, including simultaneous strikes.
  for (let i=0; i<hitCount; i++) {
    const target = hitTarget[i];
    if (target < 0) hitPlayer(hitDamage[i]);
    else if (team[target] && invulnTimer[target] <= 0) hp[target] -= hitDamage[i];
  }
  for (let i=0; i<hitCount; i++) {
    const id = hitTarget[i];
    if (id >= 0 && team[id] && hp[id] <= 0) damageAgent(id,0);
  }
}

function clobberAt(caster) {
  const side=team[caster], cx=aimX[caster], cz=aimZ[caster], py=y[caster];
  const r=BALANCE.ogreBoss.clubRadius, r2=r*r;
  const baseDmg=side===HOSTILE ? BALANCE.ogreBoss.clubDamageWild : BALANCE.ogreBoss.clubDamageRisen;
  let count=0;
  for (let gz=Math.floor((cz-r)/CELL); gz<=Math.floor((cz+r)/CELL); gz++) {
    for (let gx=Math.floor((cx-r)/CELL); gx<=Math.floor((cx+r)/CELL); gx++) {
      for (let other=hashHeadAt(gx,gz); other!==-1; other=hashNext[other]) {
        if (other===caster || cellX[other]!==gx || cellZ[other]!==gz || !team[other] || team[other]===side) continue;
        if (distance2(x[other]-cx,z[other]-cz)>r2 || Math.abs(y[other]-py)>2.6) continue;
        knockupTargets[count++]=other;
      }
    }
  }
  const fx=Math.sin(yaw[caster]), fz=Math.cos(yaw[caster]);
  for (let i=0; i<count; i++) {
    const other=knockupTargets[i];
    const dx=x[other]-cx, dz=z[other]-cz, d=Math.hypot(dx,dz);
    const nx=d>.02 ? dx/d : fx, nz=d>.02 ? dz/d : fz;
    const allyHit=side===HOSTILE && team[other]===FRIEND;
    const fade=1-smoothstep(r*.25,r,d)*.55;
    const force=BALANCE.ogreBoss.clubForce*fade*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
    impulseBody(other,nx*force+fx*force*.28,force*.36,nz*force+fz*force*.28,nx,nz);
    damageAgent(other,baseDmg*fade*(allyHit ? BALANCE.allyAoe.damageMult : 1));
  }
  if (side===HOSTILE && camera.mode!==2) {
    const dx=player.x-cx, dz=player.z-cz, d=Math.hypot(dx,dz);
    if (d<=r && Math.abs(player.y-py)<2.6) {
      pushPlayer(d>.02 ? dx/d : fx,d>.02 ? dz/d : fz,6.5*(1-d/r*.55),2.2,Math.round(baseDmg*.55));
    }
  }
  damagePropsInRadius(cx,cz,3.0,65,360);
  damageBridgeInRadius(cx,cz,3.0,65);
  emitGpuBurst(cx,sampleTerrainHeightAndNormal(cx,cz)+.35,cz,8,4);
  playSfx(SFX_SWEEP,cx,cz);
  shakeAt(cx,cz,.12,7);
}

function wingBuffetAt(caster) {
  const side=team[caster], risen=side===FRIEND, px=x[caster], pz=z[caster], py=y[caster];
  const fx=Math.sin(yaw[caster]), fz=Math.cos(yaw[caster]);
  const r=BALANCE.wyvern.wingBuffetRadius, r2=r*r;
  const dmg=risen ? BALANCE.wyvern.wingBuffetDamageRisen : BALANCE.wyvern.wingBuffetDamageWild;
  let count=0;
  for (let gz=Math.floor((pz-r)/CELL); gz<=Math.floor((pz+r)/CELL); gz++) {
    for (let gx=Math.floor((px-r)/CELL); gx<=Math.floor((px+r)/CELL); gx++) {
      for (let other=hashHeadAt(gx,gz); other!==-1; other=hashNext[other]) {
        if (other===caster || cellX[other]!==gx || cellZ[other]!==gz || !team[other] || team[other]===side) continue;
        const dx=x[other]-px, dz=z[other]-pz, d2=dx*dx+dz*dz;
        if (d2>r2 || Math.abs(y[other]-py)>2.8) continue;
        const d=Math.sqrt(d2);
        if (d>.2 && (dx*fx+dz*fz)/d<BALANCE.wyvern.wingBuffetArcCos) continue;
        knockupTargets[count++]=other;
      }
    }
  }
  for (let i=0; i<count; i++) {
    const other=knockupTargets[i];
    const dx=x[other]-px, dz=z[other]-pz, d=Math.hypot(dx,dz);
    const nx=d>.05 ? dx/d : fx, nz=d>.05 ? dz/d : fz;
    const allyHit=side===HOSTILE && team[other]===FRIEND;
    const fade=1-smoothstep(r*.25,r,d)*.48;
    const force=BALANCE.wyvern.wingBuffetForce*fade*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
    impulseBody(other,nx*force+fx*force*.35,force*.34,nz*force+fz*force*.35,nx,nz);
    damageAgent(other,dmg*fade*(allyHit ? BALANCE.allyAoe.damageMult : 1));
  }
  if (side===HOSTILE && camera.mode!==2) {
    const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
    if (d<=r && Math.abs(player.y-py)<2.8 && (d<.3 || (dx*fx+dz*fz)/d>=BALANCE.wyvern.wingBuffetArcCos)) {
      pushPlayer(d>.05 ? dx/d : fx,d>.05 ? dz/d : fz,8.5*(1-d/r*.45),2.4,Math.round(dmg*.55));
    }
  }
  addEffect(risen ? 7 : 6,px,py+.05,pz,yaw[caster]);
  emitGpuBurst(px+fx*2.0,py+1.35,pz+fz*2.0,18,10,fx,.25,fz,2.2);
  shakeAt(px,pz,.14,9);
  playSfx(SFX_WYV_WING,px,pz);
}

function tailSwipeAt(caster) {
  const side=team[caster], risen=side===FRIEND, px=x[caster], pz=z[caster], py=y[caster];
  const fx=Math.sin(yaw[caster]), fz=Math.cos(yaw[caster]);
  const r=BALANCE.wyvern.tailSwipeRadius, r2=r*r;
  const dmg=risen ? BALANCE.wyvern.tailSwipeDamageRisen : BALANCE.wyvern.tailSwipeDamageWild;
  let count=0;
  for (let gz=Math.floor((pz-r)/CELL); gz<=Math.floor((pz+r)/CELL); gz++) {
    for (let gx=Math.floor((px-r)/CELL); gx<=Math.floor((px+r)/CELL); gx++) {
      for (let other=hashHeadAt(gx,gz); other!==-1; other=hashNext[other]) {
        if (other===caster || cellX[other]!==gx || cellZ[other]!==gz || !team[other] || team[other]===side) continue;
        const dx=x[other]-px, dz=z[other]-pz, d2=dx*dx+dz*dz;
        if (d2>r2 || Math.abs(y[other]-py)>2.6) continue;
        const d=Math.sqrt(d2);
        if (d>=2.4 && (dx*fx+dz*fz)/d>BALANCE.wyvern.tailSwipeArcCos) continue;
        knockupTargets[count++]=other;
      }
    }
  }
  for (let i=0; i<count; i++) {
    const other=knockupTargets[i];
    const dx=x[other]-px, dz=z[other]-pz, d=Math.hypot(dx,dz);
    const nx=d>.05 ? dx/d : -fz, nz=d>.05 ? dz/d : fx;
    const tx=-nz, tz=nx;
    const allyHit=side===HOSTILE && team[other]===FRIEND;
    const fade=1-smoothstep(r*.25,r,d)*.45;
    const force=BALANCE.wyvern.tailSwipeForce*fade*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
    impulseBody(other,nx*force*.78+tx*force*.48,force*.30,nz*force*.78+tz*force*.48,nx,nz);
    damageAgent(other,dmg*fade*(allyHit ? BALANCE.allyAoe.damageMult : 1));
  }
  if (side===HOSTILE && camera.mode!==2) {
    const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
    if (d<=r && Math.abs(player.y-py)<2.6 && (d<2.4 || (dx*fx+dz*fz)/d<=BALANCE.wyvern.tailSwipeArcCos)) {
      pushPlayer(d>.05 ? dx/d : -fz,d>.05 ? dz/d : fx,6.8*(1-d/r*.45),2.1,Math.round(dmg*.55));
    }
  }
  addEffect(risen ? 10 : 8,px-fx*1.4,py+.08,pz-fz*1.4);
  emitGpuBurst(px-fx*2.2,py+1.0,pz-fz*2.2,12,4,0,.25,0,1.4);
  shakeAt(px,pz,.12,8);
  playSfx(SFX_SWEEP,px,pz);
}

function resolveSkills() {
  for (let i=0; i<skillCount; i++) {
    const id=skillQueue[i], action=skill[id], side=team[id];
    if (!side) continue;
    if (action===SWEEP) sweepAt(id);
    else if (action===SLAM) blastAt(aimX[id],aimZ[id],3.15,.65,535,side,id,SLAM);
    else if (action===LEAP) blastAt(x[id],z[id],3.65,.58,610,side,id,LEAP);
    else if (action===SMASH) blastAt(aimX[id],aimZ[id],4.85,1.63,890,side,id,SMASH);
    else if (action===STOMP) {
      knockupAt(x[id],z[id],BALANCE.orc.stompRadius,
        side===HOSTILE ? BALANCE.orc.stompDamageWild : BALANCE.orc.stompDamageRisen,
        BALANCE.orc.stompUpVel,BALANCE.orc.stompRadialVel,side,id,false);
    } else if (action===UPHEAVAL) {
      const ox=aimX[id], oz=aimZ[id];
      knockupAt(ox,oz,BALANCE.ogreBoss.upheavalRadius,
        side===HOSTILE ? BALANCE.ogreBoss.upheavalDamageWild : BALANCE.ogreBoss.upheavalDamageRisen,
        BALANCE.ogreBoss.upheavalUpVel,BALANCE.ogreBoss.upheavalRadialVel,side,id,true);
      cutCrater(ox,oz,BALANCE.ogreBoss.upheavalCraterRadius,BALANCE.ogreBoss.upheavalCraterDepth);
      settleCrater(ox,oz,BALANCE.ogreBoss.upheavalCraterRadius);
      emitDebris(ox,oz,3.8,28,7.2);
      damagePropsInRadius(ox,oz,5.6,BALANCE.ogreBoss.upheavalPropDamage,620);
      damageBridgeInRadius(ox,oz,5.4,BALANCE.ogreBoss.upheavalPropDamage);
    } else if (action===CLOBBER) clobberAt(id);
    else if (action===WING_BUFFET) wingBuffetAt(id);
    else if (action===TAIL_SWIPE) tailSwipeAt(id);
    else launchMobShot(id,action);
  }
}

const GRAVE_RADIUS=BALANCE.graveBlast.radius, SHOCK_SPEED=34, SETTLE_TIME=.78, MAX_SHOCKS=20;
const blastAge=new Float32Array(MAX_SHOCKS), blastX=new Float32Array(MAX_SHOCKS), blastZ=new Float32Array(MAX_SHOCKS);
const blastRadius=new Float32Array(MAX_SHOCKS), blastPower=new Float32Array(MAX_SHOCKS);
const blastTeam=new Uint8Array(MAX_SHOCKS), blastPass=new Uint8Array(MAX_SHOCKS);
const blastSkill=new Uint8Array(MAX_SHOCKS);
const shockReach = (radius,action) => radius*(action===SLAM ? 2.75 : action===SMASH ? 2.22 : 2.05);
const blastCaster=new Int16Array(MAX_SHOCKS), blastHit=new Uint8Array(MAX_SHOCKS*(CAPACITY+1));
const SETTLE_SIDE=Math.ceil(2*(GRAVE_RADIUS*1.24+.75)/DELTA_CELL)+2;
const settlePatch=new Float32Array(SETTLE_SIDE**2);
let nextBlast=0, graveRequested=false, graveCooldown=0, graveAge=0;
let graveX=0, graveY=0, graveZ=0, graveVX=0, graveVY=0, graveVZ=0;

const DEBRIS_STONE_BLOCK=0, DEBRIS_STONE_SLAB=1, DEBRIS_WOOD_LOG=2, DEBRIS_TWIG=3, DEBRIS_SOIL=4;
const debrisAge=new Float32Array(DEBRIS_CAP), debrisLife=new Float32Array(DEBRIS_CAP);
const debrisX=new Float32Array(DEBRIS_CAP), debrisY=new Float32Array(DEBRIS_CAP), debrisZ=new Float32Array(DEBRIS_CAP);
const debrisVX=new Float32Array(DEBRIS_CAP), debrisVY=new Float32Array(DEBRIS_CAP), debrisVZ=new Float32Array(DEBRIS_CAP);
const debrisPitch=new Float32Array(DEBRIS_CAP), debrisYaw=new Float32Array(DEBRIS_CAP), debrisRoll=new Float32Array(DEBRIS_CAP);
const debrisAngVX=new Float32Array(DEBRIS_CAP), debrisAngVY=new Float32Array(DEBRIS_CAP), debrisAngVZ=new Float32Array(DEBRIS_CAP);
const debrisSX=new Float32Array(DEBRIS_CAP), debrisSY=new Float32Array(DEBRIS_CAP), debrisSZ=new Float32Array(DEBRIS_CAP);
const debrisMaterial=new Uint8Array(DEBRIS_CAP), debrisSleep=new Uint8Array(DEBRIS_CAP), debrisInWater=new Uint8Array(DEBRIS_CAP);
const debrisActiveList=new Uint16Array(DEBRIS_CAP);
let debrisCursor=0, debrisActive=0, debrisActiveCount=0, debrisSleepCount=0;

function resetCombatEffects() {
  blastAge.fill(-1);
  shotCount=0;
  shotKinds.fill(0);
  shotCaster.fill(-1);
  shotLandX.fill(0);
  shotLandZ.fill(0);
  shotFlight.fill(0);
  for (let i=0; i<SHOT_CAP; i++) shotSlots[i]=i;
  for (let i=0; i<EFFECT_CAP; i++) if (effectType[i]>=4) effectType[i]=0;
  debrisLife.fill(0);
  debrisSleep.fill(0);
  debrisInWater.fill(0);
  nextBlast=debrisCursor=debrisActive=debrisActiveCount=debrisSleepCount=kineticCount=chainHits=debrisBounces=0;
  graveCooldown=graveAge=0;
  graveRequested=false;
}

function allocDebrisSlot() {
  // Prefer overwriting an expired/oldest sleeping slot before ringing over live debris.
  for (let tries=0; tries<16; tries++) {
    const cand=(debrisCursor+tries)%DEBRIS_CAP;
    if (!debrisLife[cand] || debrisSleep[cand]) {
      debrisCursor=(cand+1)%DEBRIS_CAP;
      return cand;
    }
  }
  const i=debrisCursor%DEBRIS_CAP;
  debrisCursor=(debrisCursor+1)%DEBRIS_CAP;
  return i;
}
function spawnDebrisPiece(px, py, pz, vx0, vy0, vz0, mat, scale, life=7.5) {
  const i=allocDebrisSlot();
  const wasLive=debrisLife[i]>0;
  const wasSleep=debrisSleep[i]>0;
  if (!wasLive) {
    debrisActive++;
    debrisActiveList[debrisActiveCount++]=i;
  } else if (wasSleep) {
    debrisSleepCount=Math.max(0,debrisSleepCount-1);
  }
  debrisSleep[i]=0;
  debrisInWater[i]=0;
  debrisX[i]=px; debrisY[i]=py; debrisZ[i]=pz;
  debrisVX[i]=vx0; debrisVY[i]=vy0; debrisVZ[i]=vz0;
  debrisPitch[i]=Math.random()*TAU;
  debrisYaw[i]=Math.random()*TAU;
  debrisRoll[i]=Math.random()*TAU;
  const spin=mat===DEBRIS_STONE_SLAB ? 4.2 : mat===DEBRIS_WOOD_LOG ? 5.6 : 7.5;
  debrisAngVX[i]=(Math.random()*2-1)*spin;
  debrisAngVY[i]=(Math.random()*2-1)*spin;
  debrisAngVZ[i]=(Math.random()*2-1)*spin;
  debrisAge[i]=0; debrisLife[i]=life; debrisMaterial[i]=mat;
  if (mat===DEBRIS_STONE_SLAB) {
    debrisSX[i]=scale*1.55; debrisSY[i]=scale*0.42; debrisSZ[i]=scale*1.25;
  } else if (mat===DEBRIS_WOOD_LOG) {
    debrisSX[i]=scale*0.42; debrisSY[i]=scale*2.25; debrisSZ[i]=scale*0.42;
  } else if (mat===DEBRIS_TWIG) {
    debrisSX[i]=scale*0.24; debrisSY[i]=scale*1.15; debrisSZ[i]=scale*0.62;
  } else if (mat===DEBRIS_SOIL) {
    debrisSX[i]=scale*0.85; debrisSY[i]=scale*0.72; debrisSZ[i]=scale*0.85;
  } else {
    debrisSX[i]=scale*1.0; debrisSY[i]=scale*0.86; debrisSZ[i]=scale*0.92;
  }
  if (wasLive && wasSleep) {
    // Ensure it is present in debrisActiveList when woken from sleep
    let found=false;
    for (let k=0; k<debrisActiveCount; k++) if (debrisActiveList[k]===i) { found=true; break; }
    if (!found) debrisActiveList[debrisActiveCount++]=i;
  }
}
function wakeDebrisInRadius(px, pz, radius) {
  const r2=radius*radius;
  for (let i=0; i<DEBRIS_CAP; i++) {
    if (!debrisLife[i] || !debrisSleep[i]) continue;
    const dx=debrisX[i]-px, dz=debrisZ[i]-pz;
    if (dx*dx+dz*dz>r2) continue;
    debrisSleep[i]=0;
    debrisSleepCount=Math.max(0,debrisSleepCount-1);
    debrisVY[i]=Math.max(debrisVY[i], 0.35);
    debrisActiveList[debrisActiveCount++]=i;
  }
}

function shakeAt(px,pz,intensity,range) {
  cameraShake=Math.min(.32,cameraShake+intensity/(1+Math.hypot(camera.x-px,camera.z-pz)/range));
}

function regroundArea(px,pz,radius) {
  const square=radius*radius;
  for (let i=0; i<portalCount; i++) if (distance2(portalX[i]-px,portalZ[i]-pz)<square) {
    portalY[i]=sampleTerrainHeightAndNormal(portalX[i],portalZ[i]);
  }
  for (let i=0; i<activeCount; i++) {
    const id=active[i];
    if (distance2(x[id]-px,z[id]-pz)>=square) continue;
    const floor=sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN;
    if (kind[id]===CORPSE) {
      const wasSleeping=sleepFlag[id];
      wakeBody(id,true);
      if (wasSleeping) updateSupport(id);
      y[id]=Math.max(y[id],floor);
    } else if (tumble[id] || isFlyingWyvern(id) || state[id]===ATTACK && skill[id]===LEAP && !strike[id] && animTimer[id]>=LEAP_WINDUP) {
      y[id]=Math.max(y[id],floor);
    } else y[id]=floor;
  }
  if (distance2(player.x-px,player.z-pz)<square) {
    const floor=sampleTerrainHeightAndNormal(player.x,player.z);
    player.y=playerGrounded ? floor : Math.max(player.y,floor);
    updateCamera();
  }
}

function resetCraters() {
  resetCraterTerrain();
  resetCombatEffects();
  initWaterSolver();
  regroundArea(0,0,180);
  announce('Kawah arena dibersihkan');
}

function cutCrater(px,pz,radius,depth) {
  const ox = worldOrigin.originX, oz = worldOrigin.originZ;
  const reach=radius*1.24;
  const loX=Math.floor((px+ox-reach)/DELTA_CELL), loZ=Math.floor((pz+oz-reach)/DELTA_CELL);
  const hiX=Math.ceil((px+ox+reach)/DELTA_CELL), hiZ=Math.ceil((pz+oz+reach)/DELTA_CELL);
  for (let iz=loZ; iz<=hiZ; iz++) for (let ix=loX; ix<=hiX; ix++) {
    const d=Math.hypot(ix*DELTA_CELL-(px+ox),iz*DELTA_CELL-(pz+oz))/radius;
    if (d>=1.24) continue;
    const bowl=1-smoothstep(.05,.99,d);
    const e=clamp((d-.68)/.56,0,1), rim=(4*e*(1-e))**2;
    const old=deltaAtWorldCell(ix,iz);
    writeDeltaWorld(ix,iz,old-depth*bowl+Math.min(.29,depth*.15)*rim);
  }
  deltaState.craterCount++;
  syncWaterTerrain(px,pz,reach);
  wakeDebrisInRadius(px,pz,reach+2.5);
  regroundArea(px,pz,reach+.6);
}

function settleCrater(px,pz,radius) {
  const ox=worldOrigin.originX, oz=worldOrigin.originZ;
  const reach=radius*1.24+.75, gx=(px+ox)/DELTA_CELL, gz=(pz+oz)/DELTA_CELL;
  const loX=Math.floor(gx-reach/DELTA_CELL), loZ=Math.floor(gz-reach/DELTA_CELL);
  const hiX=Math.ceil(gx+reach/DELTA_CELL), hiZ=Math.ceil(gz+reach/DELTA_CELL);
  const width=hiX-loX+1;
  if (width* (hiZ-loZ+1) > settlePatch.length) return;
  for (let iz=loZ; iz<=hiZ; iz++) for (let ix=loX; ix<=hiX; ix++) {
    const east=deltaAtWorldCell(ix+1,iz), west=deltaAtWorldCell(ix-1,iz);
    const north=deltaAtWorldCell(ix,iz+1), south=deltaAtWorldCell(ix,iz-1);
    const old=deltaAtWorldCell(ix,iz), average=(east+west+north+south)*.25;
    const smooth=mix(old,average,.35);
    const weight=1-smoothstep(reach-.7,reach,Math.hypot((ix-gx)*DELTA_CELL,(iz-gz)*DELTA_CELL));
    const floor=Math.min(east,west,north,south)-.19, cap=Math.max(east,west,north,south)+.12;
    settlePatch[(iz-loZ)*width+ix-loX]=mix(old,clamp(smooth,floor,cap),weight);
  }
  for (let iz=loZ; iz<=hiZ; iz++) for (let ix=loX; ix<=hiX; ix++) {
    writeDeltaWorld(ix,iz,settlePatch[(iz-loZ)*width+ix-loX]);
  }
  syncWaterTerrain(px,pz,reach);
  regroundArea(px,pz,reach+.4);
}

function emitDebris(px,pz,radius,count,power) {
  for (let j=0; j<count; j++) {
    const angle=(j+Math.random())*TAU/count, nx=Math.cos(angle), nz=Math.sin(angle);
    const span=radius*(.26+Math.random()*.57), speed=1+Math.random()*power*.67;
    const size=.14+Math.random()*.28;
    const x0=px+nx*span, z0=pz+nz*span;
    const y0=sampleTerrainHeightAndNormal(x0,z0)+size+.18;
    const mat = j%7===0 ? DEBRIS_SOIL : j%3===0 ? DEBRIS_STONE_SLAB : DEBRIS_STONE_BLOCK;
    spawnDebrisPiece(x0,y0,z0,nx*speed,2.4+Math.random()*power*.82,nz*speed,mat,size,4.2+Math.random()*3.0);
  }
}

function stepDebris(dt) {
  if (!debrisActiveCount) return;
  for (let k=debrisActiveCount-1; k>=0; k--) {
    const i=debrisActiveList[k];
    if (!debrisLife[i]) {
      debrisActiveList[k]=debrisActiveList[--debrisActiveCount];
      continue;
    }
    if ((debrisAge[i]+=dt)>=debrisLife[i]) {
      debrisLife[i]=0;
      debrisSleep[i]=0;
      debrisActive--;
      debrisActiveList[k]=debrisActiveList[--debrisActiveCount];
      continue;
    }
    const mat=debrisMaterial[i];
    const isWood=mat===DEBRIS_WOOD_LOG || mat===DEBRIS_TWIG;
    const halfH=debrisSY[i]*0.42;
    let dx=debrisVX[i], dy=debrisVY[i], dz=debrisVZ[i];
    const px=debrisX[i], py=debrisY[i], pz=debrisZ[i];
    sampleWaterAt(px,pz,waterSample);
    const wD=waterSample[0], wSurf=waterSample[1], wFx=waterSample[2], wFz=waterSample[3];
    const submerged=wD>0.08 && py-halfH<wSurf;
    if (submerged) {
      if (!debrisInWater[i]) {
        debrisInWater[i]=1;
        if (dy < -1.8) {
          emitGpuBurst(px,wSurf+0.05,pz,isWood ? 6 : 8,3);
          playSfx(SFX_WATER_SPLASH,px,pz);
        }
      }
      if (isWood) {
        // Wood & twigs float and drift faithfully with actual river/crater flow (flowVx, flowVz).
        const floatTarget=wSurf - halfH*0.25 + 0.04*Math.sin(simTime*3.4+i);
        const buoy=(floatTarget - py)*18.0 - dy*4.6;
        dy+=buoy*dt;
        const wDrag=Math.min(1, 3.2*dt);
        dx+=(wFx - dx)*wDrag;
        dz+=(wFz - dz)*wDrag;
        debrisAngVX[i]*=Math.max(0,1-4.0*dt);
        debrisAngVZ[i]*=Math.max(0,1-4.0*dt);
        debrisAngVY[i]*=Math.max(0,1-1.5*dt);
      } else {
        // Stone & soil sink through water with hydrodynamic drag.
        dy-=GRAVITY*0.52*dt;
        const wDrag=Math.max(0,1-2.8*dt);
        dx*=wDrag; dy*=Math.max(0,1-2.4*dt); dz*=wDrag;
        dx+=wFx*0.18*dt; dz+=wFz*0.18*dt;
        debrisAngVX[i]*=Math.max(0,1-3.2*dt);
        debrisAngVY[i]*=Math.max(0,1-3.2*dt);
        debrisAngVZ[i]*=Math.max(0,1-3.2*dt);
      }
    } else {
      debrisInWater[i]=0;
      const air=1-(isWood ? .48 : .34)*dt;
      dx*=air; dz*=air; dy-=GRAVITY*dt;
    }
    const nx=px+dx*dt, nz=pz+dz*dt, ny=py+dy*dt;
    const floor=sampleTerrainHeightAndNormal(nx,nz,groundSample)+Math.max(0.06,Math.min(debrisSX[i],debrisSY[i],debrisSZ[i])*0.45);
    let hitGround=false;
    if (ny<=floor) {
      debrisY[i]=floor;
      hitGround=true;
      const rest=isWood ? 0.42 : mat===DEBRIS_SOIL ? 0.16 : 0.28;
      const fric=isWood ? 0.56 : 0.72;
      const approach=resolveGroundVelocity(dx,dy,dz,rest,fric,0.65);
      dx=contactVelocity[0]; dy=contactVelocity[1]; dz=contactVelocity[2];
      if (approach<-0.75) {
        debrisBounces++;
        const k=Math.min(1,0.4+Math.hypot(dx,dz)*0.2);
        debrisAngVX[i]*=k; debrisAngVZ[i]*=k;
      } else {
        debrisAngVX[i]*=Math.max(0,1-7.0*dt);
        debrisAngVY[i]*=Math.max(0,1-7.0*dt);
        debrisAngVZ[i]*=Math.max(0,1-7.0*dt);
      }
    } else {
      debrisY[i]=ny;
    }
    debrisX[i]=nx; debrisZ[i]=nz;
    debrisVX[i]=dx; debrisVY[i]=dy; debrisVZ[i]=dz;
    debrisPitch[i]+=debrisAngVX[i]*dt;
    debrisYaw[i]+=debrisAngVY[i]*dt;
    debrisRoll[i]+=debrisAngVZ[i]*dt;
    const spd2=dx*dx+dy*dy+dz*dz;
    const slope=Math.hypot(groundSample[1],groundSample[3]);
    const flowSpd=submerged ? Math.hypot(wFx,wFz) : 0;
    const canSleep=hitGround && spd2<0.045 && slope<0.32 && (!isWood || !submerged || flowSpd<0.06);
    if (canSleep && debrisAge[i]>0.6) {
      debrisVX[i]=debrisVY[i]=debrisVZ[i]=0;
      debrisAngVX[i]=debrisAngVY[i]=debrisAngVZ[i]=0;
      debrisSleep[i]=1;
      debrisSleepCount++;
      debrisActiveList[k]=debrisActiveList[--debrisActiveCount];
    }
  }
}

function blastAt(px,pz,radius,depth,power,side,caster=-1,action=0) {
  const i=nextBlast++%MAX_SHOCKS;
  blastAge[i]=blastPass[i]=0;
  blastX[i]=px; blastZ[i]=pz;
  blastRadius[i]=radius; blastPower[i]=power; blastTeam[i]=side; blastCaster[i]=caster; blastSkill[i]=action;
  blastHit.fill(0,i*(CAPACITY+1),(i+1)*(CAPACITY+1));
  cutCrater(px,pz,radius,depth);
  emitDebris(px,pz,radius,action===SMASH ? 40 : action===THROW ? 16 : action ? 24 : 34,power/84);
  const blastDmg = action===SMASH ? 145 : action===LEAP ? 120 : action===SLAM ? 110 : action===THROW ? 75 : 155;
  damagePropsInRadius(px,pz,radius*1.32,blastDmg,power);
  damageBridgeInRadius(px,pz,radius*1.25,blastDmg);
  if (waterDepthAt(px,pz)>0.05) {
    emitGpuBurst(px,RIVER_WATER_Y+0.08,pz,16,3);
    playSfx(SFX_WATER_SPLASH,px,pz);
  } else {
    emitGpuBurst(px,sampleTerrainHeightAndNormal(px,pz)+0.3,pz,action===SMASH ? 14 : 8,4);
  }
  shakeAt(px,pz,action===THROW ? .11 : .24,radius*1.4);
  playSfx(action===LEAP ? SFX_LEAP : action===SMASH || action===THROW ? SFX_ROCK_BREAK :
    action===SLAM ? SFX_SLAM : SFX_GRAVE,px,pz);
}

function stepBlasts(dt) {
  for (let i=0; i<MAX_SHOCKS; i++) {
    if (blastAge[i]<0) continue;
    const age=blastAge[i]+=dt, radius=blastRadius[i], px=blastX[i], pz=blastZ[i];
    if (age>SETTLE_TIME+.08) { blastAge[i]=-1; continue; }
    if (blastPass[i]<6 && age>=SETTLE_TIME*(blastPass[i]+1)/6) {
      blastPass[i]++;
      settleCrater(px,pz,radius);
    }
    const action=blastSkill[i], limit=shockReach(radius,action), front=Math.min(limit,SHOCK_SPEED*age);
    if (SHOCK_SPEED*(age-dt)>limit) continue;
    const offset=i*(CAPACITY+1), caster=blastCaster[i], side=blastTeam[i];
    const centerHeight=sampleTerrainHeightAndNormal(px,pz);
    for (let j=activeCount-1; j>=0; j--) {
      const id=active[j];
      if (blastHit[offset+id] || id===caster || action && team[id]===side) continue;
      const dx=x[id]-px, dz=z[id]-pz, d2=dx*dx+dz*dz;
      if (d2>front*front) continue;
      blastHit[offset+id]=1;
      const d=Math.sqrt(d2), nx=d>.02 ? dx/d : Math.cos(id*2.4), nz=d>.02 ? dz/d : Math.sin(id*2.4);
      const fade=1-smoothstep(radius*.25,limit+.45,d);
      const floor=sampleTerrainHeightAndNormal(x[id],z[id]);
      if (isFlyingWyvern(id) && (y[id]-floor)>3.2) continue;
      const allyHit = side===HOSTILE && team[id]===FRIEND;
      const force=blastPower[i]*fade/(1+Math.max(0,y[id]-floor)*.31)*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
      const lift=clamp(.64+(floor-centerHeight)*.11,.45,.87);
      impulseBody(id,nx*force,lift*force,nz*force,nx,nz);
      if (team[id] && team[id]!==side) {
        const dmg = fade*(action===SMASH ? 65 : action===THROW ? 38 : action ? 42 : BALANCE.graveBlast.damage);
        damageAgent(id, allyHit ? dmg * BALANCE.allyAoe.damageMult : dmg);
      }
    }
    const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
    if (side===HOSTILE && !blastHit[offset+CAPACITY] && d<=front) {
      const push=8*(1-smoothstep(.7,limit+.3,d));
      blastHit[offset+CAPACITY]=1;
      hitPlayer(Math.ceil(push*3.7));
      playerVX+=push*(d>.02 ? dx/d : Math.sin(camera.yaw));
      playerVZ+=push*(d>.02 ? dz/d : -Math.cos(camera.yaw));
      player.vy=Math.max(player.vy,push*.57);
      playerGrounded=false;
    }
  }
}

function pushPlayer(nx,nz,horizontal,lift,damage) {
  hitPlayer(damage);
  playerVX+=nx*horizontal; playerVZ+=nz*horizontal;
  if (lift>0) {
    player.vy=Math.max(player.vy,lift);
    playerGrounded=false;
  }
}

function sweepAt(caster) {
  const side=team[caster], px=x[caster], pz=z[caster], py=y[caster];
  const fx=Math.sin(yaw[caster]), fz=Math.cos(yaw[caster]);
  const direction=side===HOSTILE ? 1 : -1, nx=-fz*direction, nz=fx*direction;
  const reach=5.4;
  addEffect(side===HOSTILE ? 6 : 7,px,py,pz,yaw[caster]);
  playSfx(SFX_SWEEP,px,pz);
  shakeAt(px,pz,.10,7);
  for (let cz=Math.floor((pz-reach)/CELL); cz<=Math.floor((pz+reach)/CELL); cz++) {
    for (let cx=Math.floor((px-reach)/CELL); cx<=Math.floor((px+reach)/CELL); cx++) {
      for (let other=hashHeadAt(cx,cz); other!==-1; other=hashNext[other]) {
        if (cellX[other]!==cx || cellZ[other]!==cz || !team[other] || team[other]===side) continue;
        const dx=x[other]-px, dz=z[other]-pz, d=Math.hypot(dx,dz);
        if (d>reach || dx*fx+dz*fz<d*.13 || Math.abs(y[other]-py)>2.1) continue;
        const allyHit=side===HOSTILE && team[other]===FRIEND;
        const force=690*(1-smoothstep(2.3,reach+.4,d)*.68)*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
        impulseBody(other,nx*force+fx*force*.18,force*.31,nz*force+fz*force*.18,nx,nz);
        damageAgent(other, allyHit ? 37*BALANCE.allyAoe.damageMult : 37);
      }
    }
  }
  const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
  if (side===HOSTILE && d<reach && dx*fx+dz*fz>=d*.13 && Math.abs(player.y-py)<2.1) {
    pushPlayer(nx,nz,12*(1-d/reach*.66),2.7,27);
  }
}

// Packed active indices share a fixed pool. Removal swaps the last shot into the current index.
const SHOT_CAP=1024;
const shotSlots=new Uint16Array(SHOT_CAP), shotKinds=new Uint16Array(4);
const shotX=new Float32Array(SHOT_CAP), shotY=new Float32Array(SHOT_CAP), shotZ=new Float32Array(SHOT_CAP);
const shotVX=new Float32Array(SHOT_CAP), shotVY=new Float32Array(SHOT_CAP), shotVZ=new Float32Array(SHOT_CAP);
const shotAge=new Float32Array(SHOT_CAP), shotLife=new Float32Array(SHOT_CAP);
const shotType=new Uint8Array(SHOT_CAP), shotTeam=new Uint8Array(SHOT_CAP);
const shotCaster=new Int16Array(SHOT_CAP);
const shotLandX=new Float32Array(SHOT_CAP), shotLandZ=new Float32Array(SHOT_CAP), shotFlight=new Float32Array(SHOT_CAP);
const ARROW=0, ORB=1, ROCK=2, FIREBALL=3, NO_HIT=-2, PLAYER_HIT=-1;
const SHOT_RADIUS=[.17,.31,.71,.52];
const SHOT_GRAVITY=[14,4.5,18,9.5];
let shotCount=0;

function launchMobShot(id, action) {
  const tgt=targetId[id];
  if (shotCount===SHOT_CAP || (team[id]===FRIEND && !isLiveWildTarget(tgt))) return;
  const type=action===THROW ? ROCK : action===SHOOT ? ARROW : ORB;
  const i=shotSlots[shotCount++], s=Math.sin(yaw[id]), c=Math.cos(yaw[id]);
  const localX=type===ARROW ? .36 : type===ORB ? -.48 : -.02;
  const front=type===ROCK ? 2.21 : type===ARROW ? .65 : .47;
  const px=shotX[i]=x[id]+s*front+c*localX, pz=shotZ[i]=z[id]+c*front-s*localX;
  const py=shotY[i]=y[id]+(type===ROCK ? 4.84 : type===ARROW ? 1.73 : 2.44);
  let tx=aimX[id], ty=aimY[id], tz=aimZ[id];
  let dist3=Math.hypot(tx-px,ty-py,tz-pz);
  let flight=type===ROCK ? clamp(.73+dist3*.033,.98,1.60) : type===ARROW ? Math.max(.18,dist3/25) : Math.max(.18,dist3/16);
  if (tgt>=0 && isFlyingWyvern(tgt)) {
    tx+=vx[tgt]*flight*.42;
    ty+=vy[tgt]*flight*.25;
    tz+=vz[tgt]*flight*.42;
    dist3=Math.hypot(tx-px,ty-py,tz-pz);
    flight=type===ROCK ? clamp(.73+dist3*.033,.98,1.60) : type===ARROW ? Math.max(.18,dist3/25) : Math.max(.18,dist3/16);
  }
  const dx=tx-px, dz=tz-pz, distance=Math.hypot(dx,dz);
  let vxShot=dx/flight, vzShot=dz/flight;
  let vyShot=(ty-py)/flight+SHOT_GRAVITY[type]*flight*.5;
  if (team[id]===HOSTILE && tgt<0 && (type===ARROW || type===ORB)) {
    const pSpeed=player.moveSpeed;
    const baseS=type===ARROW ? BALANCE.spread.arrowBase : BALANCE.spread.orbBase;
    const moveS=type===ARROW ? BALANCE.spread.arrowMove : BALANCE.spread.orbMove;
    const maxS=type===ARROW ? BALANCE.spread.arrowMax : BALANCE.spread.orbMax;
    let spread;
    if (pSpeed<=BALANCE.spread.stillSpeed) {
      spread=baseS*.25;
    } else {
      const lateral=distance>.001 ? Math.abs(player.moveVX*-dz+player.moveVZ*dx)/(pSpeed*distance) : 0;
      const effectiveSpeed=pSpeed*(.75+.45*lateral);
      spread=Math.min(maxS,baseS+Math.max(0,effectiveSpeed-BALANCE.spread.stillSpeed)*moveS);
    }
    const yawErr=(Math.random()*2-1)*spread;
    const cs=Math.cos(yawErr), sn=Math.sin(yawErr);
    const rvx=vxShot*cs-vzShot*sn, rvz=vxShot*sn+vzShot*cs;
    vxShot=rvx; vzShot=rvz;
    const hSpeed=Math.hypot(vxShot,vzShot);
    vyShot+=(Math.random()*2-1)*spread*.35*hSpeed;
  }
  if (!Number.isFinite(vxShot+vyShot+vzShot) || flight<.05) {
    vxShot=Math.sin(yaw[id])*12; vyShot=1.5; vzShot=Math.cos(yaw[id])*12; flight=.5;
  }
  shotVX[i]=vxShot; shotVZ[i]=vzShot; shotVY[i]=vyShot;
  shotLife[i]=Math.min(2.8,flight+(type===ORB ? .45 : .68));
  shotAge[i]=0; shotType[i]=type; shotTeam[i]=team[id]; shotCaster[i]=id;
  shotLandX[i]=tx; shotLandZ[i]=tz; shotFlight[i]=flight;
  shotKinds[type]++;
  playSfx(type===ROCK ? SFX_ROCK_THROW : type===ARROW ? SFX_ARROW : SFX_CAST,px,pz);
}

function launchWyvernFireball(id, target, tx, tz) {
  const side=team[id], risen=side===FRIEND;
  if (shotCount===SHOT_CAP || (risen && !isLiveWildTarget(target))) return;
  const i=shotSlots[shotCount++];
  const s=Math.sin(yaw[id]), c=Math.cos(yaw[id]);
  const px=shotX[i]=x[id]+s*2.55, py=shotY[i]=y[id]+1.95, pz=shotZ[i]=z[id]+c*2.55;
  let lx=tx, lz=tz;
  if (side===HOSTILE && target<0) {
    const dx=lx-px, dz=lz-pz, dist=Math.hypot(dx,dz);
    const pSpeed=player.moveSpeed;
    const spread=pSpeed<=BALANCE.spread.stillSpeed
      ? BALANCE.wyvern.fireballSpreadBase*.25
      : Math.min(BALANCE.wyvern.fireballSpreadMax,
          BALANCE.wyvern.fireballSpreadBase+Math.max(0,pSpeed-BALANCE.spread.stillSpeed)*BALANCE.wyvern.fireballSpreadMove);
    const ang=(Math.random()*2-1)*spread;
    const cs=Math.cos(ang), sn=Math.sin(ang);
    lx=px+(dx*cs-dz*sn);
    lz=pz+(dx*sn+dz*cs);
  }
  const ly=Math.max(sampleTerrainHeightAndNormal(lx,lz),RIVER_WATER_Y);
  const dist3=Math.hypot(lx-px,ly-py,lz-pz);
  const flight=clamp(dist3/BALANCE.wyvern.fireballSpeed,.45,1.45);
  let vxS=(lx-px)/flight, vzS=(lz-pz)/flight;
  let vyS=(ly-py)/flight+SHOT_GRAVITY[FIREBALL]*flight*.5;
  if (!Number.isFinite(vxS+vyS+vzS) || flight<.05) {
    vxS=s*12; vyS=-2; vzS=c*12;
  }
  shotVX[i]=vxS; shotVY[i]=vyS; shotVZ[i]=vzS;
  shotAge[i]=0; shotLife[i]=flight+.35;
  shotType[i]=FIREBALL; shotTeam[i]=side; shotCaster[i]=id;
  shotLandX[i]=lx; shotLandZ[i]=lz; shotFlight[i]=flight;
  shotKinds[FIREBALL]++;
  emitGpuBurst(px,py,pz,7,risen ? 8 : 7,s,-.2,c,1.1);
  playSfx(SFX_WYV_FIRE,px,pz);
}

function shotTarget(px,py,pz,radius,side,caster=-1) {
  const scan=radius+Math.max(BODY_RADIUS[GOLEM],BODY_RADIUS[BRUTE],BODY_RADIUS[WYVERN]*1.18);
  for (let cz=Math.floor((pz-scan)/CELL); cz<=Math.floor((pz+scan)/CELL); cz++) {
    for (let cx=Math.floor((px-scan)/CELL); cx<=Math.floor((px+scan)/CELL); cx++) {
      for (let id=hashHeadAt(cx,cz); id!==-1; id=hashNext[id]) {
        if (id===caster || cellX[id]!==cx || cellZ[id]!==cz || !team[id] || team[id]===side) continue;
        const body=species[id];
        const r=radius+(body===WYVERN ? BODY_RADIUS[WYVERN]*1.18 : BODY_RADIUS[body]);
        const height=bodyCenterY(id);
        const span=tumble[id] ? .58+support[id]*.42 : BODY_CENTER[body]*(body===WYVERN ? 1.05 : .96);
        const dy=Math.max(0,Math.abs(py-height)-span);
        if (distance2(x[id]-px,z[id]-pz)+dy*dy<=r*r) return id;
      }
    }
  }
  if (side===HOSTILE && py>=player.y-radius && py<=player.y+1.81+radius &&
      distance2(player.x-px,player.z-pz)<(.47+radius)**2) return PLAYER_HIT;
  return NO_HIT;
}

function detonateFireball(px,py,pz,side) {
  const risen=side===FRIEND, reach=BALANCE.wyvern.fireballRadius;
  const dmg=risen ? BALANCE.wyvern.fireballDamageRisen : BALANCE.wyvern.fireballDamageWild;
  // Intentionally NO cutCrater() call — airborne fireballs must not carve deep craters.
  for (let cz=Math.floor((pz-reach)/CELL); cz<=Math.floor((pz+reach)/CELL); cz++) {
    for (let cx=Math.floor((px-reach)/CELL); cx<=Math.floor((px+reach)/CELL); cx++) {
      for (let id=hashHeadAt(cx,cz); id!==-1; id=hashNext[id]) {
        if (cellX[id]!==cx || cellZ[id]!==cz || !team[id] || team[id]===side) continue;
        const dx=x[id]-px, dz=z[id]-pz, d=Math.hypot(dx,dz);
        if (d>reach || Math.abs(bodyCenterY(id)-py)>3.4) continue;
        const nx=d>.03 ? dx/d : 1, nz=d>.03 ? dz/d : 0;
        const allyHit=side===HOSTILE && team[id]===FRIEND;
        const fade=1-smoothstep(reach*.25,reach,d)*.55;
        const force=BALANCE.wyvern.fireballForce*fade*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
        impulseBody(id,nx*force,force*.48,nz*force,nx,nz);
        damageAgent(id,dmg*fade*(allyHit ? BALANCE.allyAoe.damageMult : 1));
      }
    }
  }
  if (side===HOSTILE && camera.mode!==2) {
    const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
    if (d<reach && Math.abs(player.y+1-py)<3.4) {
      pushPlayer(d>.03 ? dx/d : 1,d>.03 ? dz/d : 0,4.2*(1-d/reach*.45),1.5,Math.round(dmg*.52));
    }
  }
  damagePropsInRadius(px,pz,reach*1.04,BALANCE.wyvern.fireballPropDamage,260);
  sampleWaterAt(px,pz,waterSample);
  if (waterSample[0]>.04) {
    emitGpuBurst(px,waterSample[1]+.08,pz,14,3,0,.4,0,1.25);
    playSfx(SFX_WATER_SPLASH,px,pz);
  }
  addEffect(risen ? 5 : 4,px,Math.max(sampleTerrainHeightAndNormal(px,pz)+.12,py),pz);
  emitGpuBurst(px,py+.22,pz,16,risen ? 8 : 7,0,.35,0,1.3);
  emitGpuBurst(px,py+.32,pz,8,9,0,.35,0,1.1);
  shakeAt(px,pz,.11,9);
  playSfx(SFX_WYV_FIRE,px,pz);
}

function splashOrb(px,py,pz,side,direct) {
  const reach=2.3;
  addEffect(side===FRIEND ? 5 : 4,px,py,pz);
  playSfx(SFX_CAST,px,pz);
  for (let cz=Math.floor((pz-reach)/CELL); cz<=Math.floor((pz+reach)/CELL); cz++) {
    for (let cx=Math.floor((px-reach)/CELL); cx<=Math.floor((px+reach)/CELL); cx++) {
      for (let id=hashHeadAt(cx,cz); id!==-1; id=hashNext[id]) {
        if (cellX[id]!==cx || cellZ[id]!==cz || !team[id] || team[id]===side) continue;
        const dx=x[id]-px, dz=z[id]-pz, d=Math.hypot(dx,dz);
        if (id!==direct && (d>=reach || Math.abs(bodyCenterY(id)-py)>2.25)) continue;
        const nx=d>.03 ? dx/d : 1, nz=d>.03 ? dz/d : 0;
        const allyHit=side===HOSTILE && team[id]===FRIEND;
        const force=mix(135,43,clamp(d/reach,0,1))*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
        impulseBody(id,nx*force,force*.42,nz*force,nx,nz);
        const dmg=id===direct ? 24 : mix(20,6,d/reach);
        damageAgent(id, allyHit ? dmg*BALANCE.allyAoe.damageMult : dmg);
      }
    }
  }
  const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
  if (side===HOSTILE && (direct===PLAYER_HIT || d<reach && Math.abs(player.y+1-py)<2.25)) {
    pushPlayer(d>.03 ? dx/d : 1,d>.03 ? dz/d : 0,2.1,.7,direct===PLAYER_HIT ? 18 : 10);
  }
}

function stepMobShots(dt) {
  const slice=dt*.5;
  const maxD2 = 165*165;
  for (let activeShot=shotCount-1; activeShot>=0; activeShot--) {
    const i=shotSlots[activeShot], type=shotType[i], side=shotTeam[i];
    const radius=SHOT_RADIUS[type], gravity=SHOT_GRAVITY[type];
    let target=NO_HIT, contact=false, hitProp=-1;
    for (let sub=0; sub<2 && !contact; sub++) {
      const px=shotX[i]+=shotVX[i]*slice, pz=shotZ[i]+=shotVZ[i]*slice;
      const py=shotY[i]+=(shotVY[i]-gravity*slice*.5)*slice;
      shotVY[i]-=gravity*slice;
      if (distance2(px-player.x, pz-player.z)>maxD2) break;
      hitProp=hitStaticProp(px,py,pz,radius);
      if (hitProp>=0) { contact=true; break; }
      target=shotTarget(px,py,pz,radius,side,shotCaster[i]);
      const groundFloor=type===FIREBALL ? Math.max(sampleTerrainHeightAndNormal(px,pz),RIVER_WATER_Y) : sampleTerrainHeightAndNormal(px,pz);
      contact=target!==NO_HIT || py<=groundFloor+radius;
    }
    shotAge[i]+=dt;
    if (type===FIREBALL && !contact && ((simTick+i)&1)===0) {
      emitGpuBurst(shotX[i],shotY[i],shotZ[i],1,side===FRIEND ? 8 : 7,0,.15,0,.65);
    }
    if (!contact && shotAge[i]<shotLife[i] && distance2(shotX[i]-player.x, shotZ[i]-player.z)<=maxD2) continue;
    const px=shotX[i], py=shotY[i], pz=shotZ[i];
    if (contact || type===FIREBALL) {
      if (type===FIREBALL) {
        detonateFireball(px,py,pz,side);
      } else if (hitProp>=0) {
        if (type===ROCK) blastAt(px,pz,1.72,.49,440,side,-1,THROW);
        else if (type===ORB) {
          if (hitProp<99999) damagePropByIdx(hitProp, 42, px, pz, 180);
          damagePropsInRadius(px,pz,2.2,32,140);
          damageBridgeInRadius(px,pz,2.0,28);
          splashOrb(px,py,pz,side,NO_HIT);
        } else {
          if (hitProp<99999) damagePropByIdx(hitProp, 12, px, pz, 40);
          emitGpuBurst(px,py,pz,5,4);
          addEffect(3,px,py,pz);
          playSfx(SFX_BONE,px,pz);
        }
      } else if (type===ROCK) {
        if (target>=0) damageAgent(target, side===HOSTILE && team[target]===FRIEND ? 27*BALANCE.allyAoe.damageMult : 27);
        blastAt(px,pz,1.72,.49,440,side,-1,THROW);
      } else if (type===ORB) {
        damagePropsInRadius(px,pz,2.2,32,140);
        damageBridgeInRadius(px,pz,2.0,28);
        splashOrb(px,py,pz,side,target);
      } else {
        if (target===PLAYER_HIT) hitPlayer(10);
        else if (target>=0) damageAgent(target,side===FRIEND ? 21 : 14);
        if (target!==NO_HIT) addEffect(side===FRIEND ? 5 : 3,px,py,pz);
      }
    }
    shotKinds[type]--;
    shotSlots[activeShot]=shotSlots[--shotCount];
    shotSlots[shotCount]=i;
  }
}

function launchGrave() {
  updateStaffPose();
  const ray=aimDistance(26);
  graveX=camera.mode===2 ? camera.x+camera.fx*.8 : staff.x;
  graveY=camera.mode===2 ? camera.y-.17 : staff.y;
  graveZ=camera.mode===2 ? camera.z+camera.fz*.8 : staff.z;
  const tx=camera.x+camera.fx*ray, tz=camera.z+camera.fz*ray;
  const ground=sampleTerrainHeightAndNormal(tx,tz);
  const duration=clamp(Math.hypot(tx-graveX,tz-graveZ)*.046,.56,1.16);
  graveVX=(tx-graveX)/duration; graveVZ=(tz-graveZ)/duration;
  graveVY=(ground-graveY)/duration+GRAVITY*duration*.5;
  graveAge=.001;
  graveCooldown=BALANCE.graveBlast.cooldown;
}

function stepGrave(dt) {
  graveCooldown=Math.max(0,graveCooldown-dt);
  if (graveRequested && graveCooldown<=0 && !graveAge) launchGrave();
  graveRequested=false;
  if (!graveAge) return;
  graveAge+=dt;
  for (let sub=0; sub<2; sub++) {
    const slice=dt*.5;
    graveX+=graveVX*slice; graveZ+=graveVZ*slice;
    graveY+=(graveVY-GRAVITY*slice*.5)*slice;
    graveVY-=GRAVITY*slice;
    if (graveY<=sampleTerrainHeightAndNormal(graveX,graveZ)+.12 || hitStaticRuin(graveX,graveY,graveZ,.35) || graveAge>2.4) {
      blastAt(graveX,graveZ,GRAVE_RADIUS,2.35,610,FRIEND);
      graveAge=0;
      break;
    }
  }
}

function hitPlayer(damage) {
  player.hits++;
  player.hit = 1;
  if ($('sandbox').checked) return;
  player.hp = Math.max(0,player.hp-damage);
  if (player.hp > 0) return;
  player.x=player.z=player.vy=playerVX=playerVZ=0;
  playerGrounded=true;
  player.y = sampleTerrainHeightAndNormal(0,0);
  player.hp = 100;
  announce('Necromancer kembali ke tengah arena');
}

function updateCameraAxes() {
  const sinYaw = Math.sin(camera.yaw), cosYaw = Math.cos(camera.yaw);
  const sinPitch = Math.sin(camera.pitch), cosPitch = Math.cos(camera.pitch);
  camera.fx = sinYaw*cosPitch;
  camera.fy = sinPitch;
  camera.fz = -cosYaw*cosPitch;
  camera.rx = cosYaw;
  camera.rz = sinYaw;
  camera.ux = -sinYaw*sinPitch;
  camera.uy = cosPitch;
  camera.uz = cosYaw*sinPitch;
}
function updateCamera() {
  updateCameraAxes();
  if (camera.mode === 2) return;
  const distance = camera.mode === 0 ? 5.65 : 0;
  const shoulder = camera.mode === 0 ? .73 : 0;
  const eye = player.y + 1.68;
  // Shorten the boom when a nearby uphill facet blocks the shoulder view.
  let safe = distance;
  for (let t=.65; t<=distance; t+=.55) {
    const bx = player.x-camera.fx*t+camera.rx*shoulder, bz = player.z-camera.fz*t+camera.rz*shoulder;
    if (eye-camera.fy*t < sampleTerrainHeightAndNormal(bx,bz)+.33) { safe = Math.max(.2,t-.55); break; }
  }
  camera.x = player.x-camera.fx*safe+camera.rx*shoulder;
  camera.z = player.z-camera.fz*safe+camera.rz*shoulder;
  camera.y = Math.max(eye-camera.fy*safe,sampleTerrainHeightAndNormal(camera.x,camera.z)+.29);
}
function stepPlayer(dt) {
  if (playerKnockupImmunity > 0) playerKnockupImmunity = Math.max(0, playerKnockupImmunity - dt);
  const forward = Number(keys.has('KeyW'))-Number(keys.has('KeyS'));
  const side = Number(keys.has('KeyD'))-Number(keys.has('KeyA'));
  const sprint = keys.has('ShiftLeft') || keys.has('ShiftRight');
  const speed = (camera.mode === 2 ? (sprint ? 21 : 9) : (sprint ? 8.2 : 4.7)) / Math.max(1,Math.hypot(forward,side));
  if (camera.mode === 2) {
    camera.x += dt*speed*(camera.fx*forward+camera.rx*side);
    camera.z += dt*speed*(camera.fz*forward+camera.rz*side);
    const lift = Number(keys.has('Space'))-Number(keys.has('KeyC'));
    camera.y = clamp(camera.y+dt*speed*(camera.fy*forward+lift),sampleTerrainHeightAndNormal(camera.x,camera.z)+.35,140);
    player.moveVX = player.moveVZ = player.moveSpeed = 0;
  } else {
    const prevX = player.x, prevZ = player.z;
    sampleWaterAt(player.x, player.z, waterSample);
    const pWater = waterSample[0], pFlowX = waterSample[2], pFlowZ = waterSample[3];
    const wMult = pWater > 0.45 ? 0.88 : 1;
    const pDrift = pWater > 0.35 ? 0.18 : 0;
    const px = Math.sin(camera.yaw)*forward+camera.rx*side, pz = -Math.cos(camera.yaw)*forward+camera.rz*side;
    const pNextX = player.x+(px*speed*wMult+playerVX+pFlowX*pDrift)*dt;
    const pNextZ = player.z+(pz*speed*wMult+playerVZ+pFlowZ*pDrift)*dt;
    const pHit = resolveStaticCollision(pNextX, pNextZ, 0.52, playerVX, playerVZ, px, pz, slideOut);
    player.x = pHit[0];
    player.z = pHit[1];
    playerVX = pHit[2];
    playerVZ = pHit[3];
    player.moveVX = (player.x - prevX) / dt;
    player.moveVZ = (player.z - prevZ) / dt;
    player.moveSpeed = Math.hypot(player.moveVX, player.moveVZ);
    if (pWater > 0.12 && player.moveSpeed > 1.5 && Math.floor(simTime*6)!==Math.floor((simTime-dt)*6)) {
      emitGpuBurst(player.x, waterSample[1] > -1e5 ? waterSample[1] + 0.04 : RIVER_WATER_Y + 0.04, player.z, 4, 3);
    }
    const drag=Math.max(0,1-dt*(playerGrounded ? 7 : 1.6));
    playerVX*=drag; playerVZ*=drag;
    const ground = sampleTerrainHeightAndNormal(player.x,player.z);
    if (playerGrounded) {
      if (player.y > ground + 0.28) {
        playerGrounded = false;
        player.vy = Math.min(player.vy, -0.5);
      } else {
        player.y = ground;
        player.vy = player.jump ? 6.5 : 0;
        if (player.jump) playerGrounded=false;
      }
    }
    if (!playerGrounded) {
      player.vy-=GRAVITY*dt;
      player.y += player.vy*dt;
      if (player.y <= ground) { player.y=ground; player.vy=0; playerGrounded=true; }
    }
    player.yaw = Math.PI-camera.yaw;
    player.speed = Math.min(1,Math.hypot(px,pz));
    player.phase = (player.phase+player.speed*speed*dt*2.45)%TAU;
  }
  player.jump = false;
  player.hit = Math.max(0,player.hit-dt*2.5);
  updateCamera();
}

function aimDistance(limit, checkEnemies = false) {
  for (let t=.6; t<=limit; t+=.48) {
    const px = camera.x+camera.fx*t, pz = camera.z+camera.fz*t, py = camera.y+camera.fy*t;
    if (py <= sampleTerrainHeightAndNormal(px,pz)+.12) return t;
    if (!checkEnemies) continue;
    const cx = Math.floor(px/CELL), cz = Math.floor(pz/CELL);
    for (let gz=cz-1; gz<=cz+1; gz++) for (let gx=cx-1; gx<=cx+1; gx++) {
      for (let id=hashHeadAt(gx,gz); id!==-1; id=hashNext[id]) {
        const sp=species[id];
        if (kind[id] === WILD && cellX[id] === gx && cellZ[id] === gz
          && distance2(x[id]-px,z[id]-pz)<(sp===WYVERN ? 5.2 : isBoss(sp) ? 2.4 : .78)
          && py>=y[id]-(sp===WYVERN ? .5 : .12) && py<=y[id]+BODY_CENTER[sp]*(sp===WYVERN ? 2.3 : 2.1)) return t;
      }
    }
  }
  return limit;
}
function addEffect(type, px, py, pz, heading=0) {
  const i = effectSlot++%EFFECT_CAP;
  effectType[i] = type;
  effectX[i] = px;
  effectY[i] = py;
  effectZ[i] = pz;
  effectAge[i] = 0;
  effectYaw[i] = heading;
}
function updateStaffPose() {
  const gait = Math.sin(player.phase)*player.speed;
  const boltAge = BOLT_RECOVER-staff.boltTime;
  const windup = staff.boltTime ? Math.sin(Math.PI*clamp(boltAge/BOLT_RELEASE,0,1)) : 0;
  const thrust = staff.boltTime ? (boltAge < BOLT_RELEASE ? Math.pow(boltAge/BOLT_RELEASE,3)
    : 1-smoothstep(.147,BOLT_RECOVER,boltAge)) : 0;
  const ariseAge = ARISE_GESTURE-staff.ariseTime;
  const lift = staff.ariseTime ? smoothstep(0,.10,ariseAge)*(1-smoothstep(.10,.22,ariseAge)) : 0;
  const stomp = staff.ariseTime ? smoothstep(.13,.22,ariseAge)*(1-smoothstep(.22,.42,ariseAge)) : 0;
  const gesture = 1-thrust;
  const closeView = camera.mode === 1;
  const upperRest = closeView ? -.43 : -.21;
  const foreRest = closeView ? -1.15 : -.94;
  const staffRest = closeView ? .34 : .10;
  staff.upper = mix(upperRest+gait*.24+.29*windup-.78*lift+.22*stomp,-1.31,thrust);
  staff.fore = mix(foreRest+gait*.18+.28*windup-.73*lift+.23*stomp,-1.65,thrust);
  staff.angle = mix(staffRest+gait*.10,Math.PI/2-clamp(camera.pitch,-.58,.78),thrust)
    + gesture*(-.28*windup-.25*lift+.19*stomp);
  staff.bob = Math.abs(gait)*.052;
  staff.elbowY = SHOULDER_Y-Math.cos(staff.upper)*UPPER_ARM;
  staff.elbowZ = SHOULDER_Z-Math.sin(staff.upper)*UPPER_ARM;
  staff.gripY = staff.elbowY-Math.cos(staff.fore)*FOREARM;
  staff.gripZ = staff.elbowZ-Math.sin(staff.fore)*FOREARM;
  const tipZ = staff.gripZ+Math.sin(staff.angle)*STAFF_TIP;
  const sin = Math.sin(player.yaw), cos = Math.cos(player.yaw);
  staff.x = player.x+cos*SHOULDER_X+sin*tipZ;
  staff.y = player.y+staff.bob+staff.gripY+Math.cos(staff.angle)*STAFF_TIP;
  staff.z = player.z-sin*SHOULDER_X+cos*tipZ;
}

function launchBolt() {
  const aim = aimDistance(48,true), i = boltSlot++%BOLT_CAP;
  boltX[i] = staff.x;
  boltY[i] = staff.y;
  boltZ[i] = staff.z;
  const dx = camera.x+camera.fx*aim-boltX[i], dy = camera.y+camera.fy*aim-boltY[i], dz = camera.z+camera.fz*aim-boltZ[i];
  const speed = BOLT_SPEED/Math.max(.001,Math.hypot(dx,dy,dz));
  boltVX[i] = dx*speed;
  boltVY[i] = dy*speed;
  boltVZ[i] = dz*speed;
  boltAge[i] = BOLT_LIFE;
  boltPierce[i] = BALANCE.soulBolt.maxPierce;
  boltHit1[i] = -1;
  boltHit2[i] = -1;
  playSfx(SFX_BOLT,staff.x,staff.z);
}
const splashTargets = new Uint16Array(CAPACITY);
function impact(px, py, pz, skip1 = -1, skip2 = -1) {
  addEffect(2,px,Math.max(sampleTerrainHeightAndNormal(px,pz)+.07,py),pz);
  playSfx(SFX_MAGIC,px,pz);
  const splashR2 = BALANCE.soulBolt.splashRadius * BALANCE.soulBolt.splashRadius;
  let hits = 0;
  for (let i=0; i<activeCount; i++) {
    const id = active[i];
    if (kind[id] !== WILD || id === skip1 || id === skip2) continue;
    const sp = species[id];
    const dy=py-clamp(py,y[id]+(sp===WYVERN ? -.2 : .26),y[id]+BODY_CENTER[sp]*(sp===WYVERN ? 2.2 : 1.89));
    const rLimit = sp===WYVERN ? (BALANCE.soulBolt.splashRadius + 1.0)**2 : splashR2;
    if (distance2(x[id]-px,z[id]-pz)+dy*dy<rLimit) splashTargets[hits++]=id;
  }
  for (let i=0; i<hits; i++) {
    const id=splashTargets[i], dx=x[id]-px, dz=z[id]-pz, d=Math.hypot(dx,dz);
    const nx=d>.03 ? dx/d : Math.sin(camera.yaw), nz=d>.03 ? dz/d : -Math.cos(camera.yaw);
    if (!isBoss(species[id])) impulseBody(id,nx*112,52,nz*112,nx,nz);
    damageAgent(id,isBoss(species[id]) ? BALANCE.soulBolt.bossDamage : BALANCE.soulBolt.splashDamage);
  }
}
function stepBolts(dt) {
  for (let i=0; i<BOLT_CAP; i++) {
    if (!boltAge[i]) continue;
    let hit = false;
    // Two samples per fixed tick keep the collision volume continuous at full speed.
    for (let sub=0; sub<2 && !hit; sub++) {
      const px = boltX[i] += boltVX[i]*dt*.5, py = boltY[i] += boltVY[i]*dt*.5, pz = boltZ[i] += boltVZ[i]*dt*.5;
      const hitProp = hitStaticProp(px,py,pz,.22);
      if (hitProp >= 0) {
        if (hitProp < 99999) damagePropByIdx(hitProp, 52, px, pz, 220);
        emitGpuBurst(px,py,pz,8,4);
        hit=true; break;
      }
      hit = py < sampleTerrainHeightAndNormal(px,pz)+.10;
      const cx = Math.floor(px/CELL), cz = Math.floor(pz/CELL);
      for (let gz=cz-1; gz<=cz+1 && !hit; gz++) for (let gx=cx-1; gx<=cx+1 && !hit; gx++) {
        for (let id=hashHeadAt(gx,gz); id!==-1; id=hashNext[id]) {
          if (kind[id]!==WILD || cellX[id]!==gx || cellZ[id]!==gz) continue;
          if (id===boltHit1[i] || id===boltHit2[i]) continue;
          const t=species[id];
          if (t===WYVERN) {
            const rad=BODY_RADIUS[WYVERN]*1.30;
            const dy=Math.max(0,Math.abs(py-bodyCenterY(id))-BODY_CENTER[WYVERN]*.95);
            if (distance2(x[id]-px,z[id]-pz)+dy*dy>rad*rad) continue;
            hit=true; break;
          }
          const radius=isBoss(t) ? BODY_RADIUS[t] : .81;
          if (distance2(x[id]-px,z[id]-pz)>radius*radius) continue;
          if (py<y[id]-.11 || py>y[id]+BODY_CENTER[t]*2.08) continue;
          if (!isBoss(t) && boltPierce[i]>0) {
            if (boltHit1[i]<0) boltHit1[i]=id;
            else boltHit2[i]=id;
            boltPierce[i]--;
            const hLen=Math.hypot(boltVX[i],boltVZ[i])||1, nx=boltVX[i]/hLen, nz=boltVZ[i]/hLen;
            impulseBody(id,nx*95,42,nz*95,nx,nz);
            addEffect(3,px,py,pz);
            playSfx(SFX_MAGIC,px,pz);
            damageAgent(id,BALANCE.soulBolt.pierceDamage);
            continue;
          }
          hit=true; break;
        }
      }
    }
    boltAge[i] = Math.max(0,boltAge[i]-dt);
    if (hit || !boltAge[i]) {
      impact(boltX[i],boltY[i],boltZ[i],boltHit1[i],boltHit2[i]);
      boltAge[i] = 0;
    }
  }
  for (let i=0; i<EFFECT_CAP; i++) if (effectType[i]) {
    effectAge[i] += dt;
    const et = effectType[i];
    const life = et===1 ? .92 : et===3 ? .24 : (et===6 || et===7) ? .38 : (et===8 || et===10) ? .42 : (et===9 || et===11) ? .65 : .55;
    if (effectAge[i]>life) effectType[i]=0;
  }
}
function resolveAriseOrigin() {
  const maxRay = BALANCE.arise.castRange + 8;
  const maxRange2 = BALANCE.arise.castRange * BALANCE.arise.castRange;
  let prevT = 0.6, prevClear = camera.y + camera.fy * prevT - (sampleTerrainHeightAndNormal(camera.x + camera.fx * prevT, camera.z + camera.fz * prevT) + .14);
  for (let t = .6; t <= maxRay; t += .45) {
    const px = camera.x + camera.fx * t, pz = camera.z + camera.fz * t, py = camera.y + camera.fy * t;
    if (counts[CORPSE]) {
      const cx = Math.floor(px / CELL), cz = Math.floor(pz / CELL);
      for (let gz = cz - 1; gz <= cz + 1; gz++) for (let gx = cx - 1; gx <= cx + 1; gx++) {
        for (let id = hashHeadAt(gx, gz); id !== -1; id = hashNext[id]) {
          if (kind[id] !== CORPSE || cellX[id] !== gx || cellZ[id] !== gz) continue;
          const hitR = isBoss(species[id]) ? 1.85 : .95;
          if (distance2(x[id] - px, z[id] - pz) > hitR * hitR) continue;
          if (py < y[id] - .15 || py > y[id] + support[id] * 2.2 + .35) continue;
          if (distance2(x[id] - player.x, z[id] - player.z) <= maxRange2) {
            ariseOrigin[0] = x[id]; ariseOrigin[1] = y[id]; ariseOrigin[2] = z[id]; ariseOrigin[3] = 1;
            return;
          }
        }
      }
    }
    const gh = sampleTerrainHeightAndNormal(px, pz);
    const clear = py - (gh + .14);
    if (clear <= 0) {
      const frac = prevClear > 0 && t > prevT ? prevClear / (prevClear - clear) : 1;
      const hitT = mix(prevT, t, clamp(frac, 0, 1));
      const hx = camera.x + camera.fx * hitT;
      const hz = camera.z + camera.fz * hitT;
      if (distance2(hx - player.x, hz - player.z) <= maxRange2) {
        ariseOrigin[0] = hx; ariseOrigin[1] = sampleTerrainHeightAndNormal(hx, hz); ariseOrigin[2] = hz; ariseOrigin[3] = 1;
        return;
      }
      break;
    }
    prevT = t; prevClear = clear;
  }
  ariseOrigin[0] = player.x; ariseOrigin[1] = player.y; ariseOrigin[2] = player.z; ariseOrigin[3] = 0;
}
function corpseInRange(id, ox = ariseOrigin[0], oz = ariseOrigin[2]) {
  return kind[id] === CORPSE && distance2(ox-x[id],oz-z[id]) <= BALANCE.arise.radius**2;
}
function selectCorpse(ox = ariseOrigin[0], oz = ariseOrigin[2]) {
  let aimed = -1, nearest = -1, bestRay = 1, bestOrigin = Infinity, bestDepth = Infinity;
  for (let i=0; i<activeCount; i++) {
    const id = active[i];
    if (!corpseInRange(id, ox, oz)) continue;
    const px = x[id], pz = z[id], originDist = distance2(px-ox,pz-oz);
    if (originDist < bestOrigin) { bestOrigin = originDist; nearest = id; }
    if (camera.mode === 2) continue;
    const boss=isBoss(species[id]);
    const dx=px-camera.x, dy=y[id]+support[id]-camera.y, dz=pz-camera.z;
    const depth = dx*camera.fx+dy*camera.fy+dz*camera.fz;
    if (depth <= 0) continue;
    const rayDist=(dx*dx+dy*dy+dz*dz-depth*depth)/(boss ? 2.24 : .95)**2;
    if (rayDist < bestRay || (rayDist === bestRay && depth < bestDepth)) {
      bestRay = rayDist; bestDepth = depth; aimed = id;
    }
  }
  return aimed >= 0 ? aimed : nearest;
}
function raiseCorpse(id) {
  setKind(id,RISEN);
  team[id] = FRIEND;
  state[id] = RISING;
  hp[id]=RISEN_HP[species[id]];
  barHp[id]=1;
  invulnTimer[id]=BALANCE.arise.riseInvuln;
  skill[id]=patterns[id]=strike[id]=0;
  specialCooldown[id]=species[id]===ORC ? 1.0+slotNoise(id+11)*1.4 : species[id]===BRUTE ? 1.5+slotNoise(id+17)*1.8 : 0;
  clearBodyMotion(id);
  y[id]=sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN;
  if (species[id]===WYVERN) {
    wyvPhase[id]=WYV_TAKEOFF;
    wyvTimer[id]=0;
    wyvAlt[id]=mix(BALANCE.wyvern.airAltMin,BALANCE.wyvern.airAltMax,slotNoise(id+23));
    wyvFireCd[id]=1.0+slotNoise(id+31)*.8;
    wyvOrbitSign[id]=(id&1) ? 1 : -1;
    wyvBank[id]=wyvPitch[id]=wyvBreathFlash[id]=0;
    launchY[id]=y[id];
  }
  animTimer[id] = retarget[id] = 0;
  timer[id] = isRanged(species[id]) ? .18+strafePhase[id]*.12 : 0;
  targetId[id] = -1;
  emitGpuBurst(x[id],y[id]+0.35,z[id],isBoss(species[id]) ? 10 : 4,5);
}
function ariseKnockback(px, pz) {
  const r = BALANCE.arise.knockRadius, r2 = r * r;
  for (let cz = Math.floor((pz - r) / CELL), endZ = Math.floor((pz + r) / CELL); cz <= endZ; cz++) {
    for (let cx = Math.floor((px - r) / CELL), endX = Math.floor((px + r) / CELL); cx <= endX; cx++) {
      for (let other = hashHeadAt(cx, cz); other !== -1; other = hashNext[other]) {
        if (kind[other] !== WILD || cellX[other] !== cx || cellZ[other] !== cz) continue;
        if (arisePushed[other] === ariseSerial) continue;
        const dx = x[other] - px, dz = z[other] - pz, d2 = dx * dx + dz * dz;
        if (d2 > r2) continue;
        arisePushed[other] = ariseSerial;
        const d = Math.sqrt(d2);
        const nx = d > .02 ? dx / d : Math.cos(other * 2.4), nz = d > .02 ? dz / d : Math.sin(other * 2.4);
        const force = BALANCE.arise.knockForce * (1 - .55 * (d / r));
        impulseBody(other, nx * force, force * BALANCE.arise.knockLift, nz * force, nx, nz);
      }
    }
  }
}
function arise() {
  ariseCooldown = .70;
  staff.ariseTime = ARISE_GESTURE;
  buildHash();
  resolveAriseOrigin();
  const ox = ariseOrigin[0], oy = ariseOrigin[1], oz = ariseOrigin[2];
  addEffect(1, ox, oy, oz);
  let raised = 0;
  if (ariseMode === 'single') {
    const id = selectCorpse(ox, oz);
    if (id >= 0) {
      ariseList[raised++] = id;
      raiseCorpse(id);
    }
  } else {
    for (let i=0; i<activeCount; i++) {
      const id = active[i];
      if (corpseInRange(id, ox, oz)) {
        ariseList[raised++] = id;
        raiseCorpse(id);
      }
    }
  }
  if (raised) {
    ariseSerial++;
    for (let i = 0; i < raised; i++) {
      const id = ariseList[i];
      ariseKnockback(x[id], z[id]);
    }
    playSfx(SFX_ARISE, ox, oz);
  }
  announce(raised ? `Arise · ${raised} jasad bangkit` : `Arise · tidak ada jasad dalam ${BALANCE.arise.radius} m`);
}

function stepSpells(dt) {
  stepBolts(dt);
  boltCooldown = Math.max(0,boltCooldown-dt);
  ariseCooldown = Math.max(0,ariseCooldown-dt);
  staff.boltTime = Math.max(0,staff.boltTime-dt);
  staff.ariseTime = Math.max(0,staff.ariseTime-dt);
  if (ariseRequested && ariseCooldown <= 0) arise();
  ariseRequested = false;
  if ((firing || boltRequested) && boltCooldown <= 0) {
    if (camera.mode === 2) player.yaw = Math.PI-camera.yaw;
    boltCooldown = .36;
    staff.boltTime = BOLT_RECOVER;
    boltWindup = 1;
    boltRequested = false;
  }
  if (boltWindup && BOLT_RECOVER-staff.boltTime >= BOLT_RELEASE) {
    boltWindup = 0;
    updateStaffPose();
    launchBolt();
  }
}

function rebaseOrigin(sx, sz) {
  worldOrigin.originX += sx;
  worldOrigin.originZ += sz;
  worldOrigin.rebaseCount++;
  player.x -= sx; player.z -= sz;
  camera.x -= sx; camera.z -= sz;
  for (let i = 0; i < activeCount; i++) {
    const id = active[i];
    x[id] -= sx; z[id] -= sz;
    aimX[id] -= sx; aimZ[id] -= sz;
    launchX[id] -= sx; launchZ[id] -= sz;
    wyvDiveStartX[id] -= sx; wyvDiveStartZ[id] -= sz;
  }
  for (let i = 0; i < portalCount; i++) {
    portalX[i] -= sx; portalZ[i] -= sz;
  }
  for (let i = 0; i < BOLT_CAP; i++) if (boltAge[i]) {
    boltX[i] -= sx; boltZ[i] -= sz;
  }
  for (let s = 0; s < shotCount; s++) {
    const i = shotSlots[s];
    shotX[i] -= sx; shotZ[i] -= sz;
    shotLandX[i] -= sx; shotLandZ[i] -= sz;
  }
  if (graveAge) { graveX -= sx; graveZ -= sz; }
  for (let i = 0; i < MAX_SHOCKS; i++) if (blastAge[i] >= 0) {
    blastX[i] -= sx; blastZ[i] -= sz;
  }
  for (let i = 0; i < EFFECT_CAP; i++) if (effectType[i]) {
    effectX[i] -= sx; effectZ[i] -= sz;
  }
  for (let i = 0; i < DEBRIS_CAP; i++) if (debrisLife[i]) {
    debrisX[i] -= sx; debrisZ[i] -= sz;
  }
  for (let i = 0; i < propCount; i++) if (propType[i] !== 255) {
    propX[i] -= sx; propZ[i] -= sz;
  }
  for (let i = 0; i < obsCount; i++) if (obsActive[i]) {
    obsX[i] -= sx; obsZ[i] -= sz;
  }
  rebuildObstacleHash();
  for (let i = GPU_PART_STATIC; i < GPU_PART_CAP; i++) {
    const o = i * GPU_PART_FLOATS;
    if (gpuPartData[o + 11] > 0.5) {
      gpuPartData[o] -= sx;
      gpuPartData[o + 2] -= sz;
      if (i < gpuBurstDirtyLo) gpuBurstDirtyLo = i;
      if (i > gpuBurstDirtyHi) gpuBurstDirtyHi = i;
    }
  }
  deltaState.fineTilesDirty = true;
}

function simulate(dt) {
  simTime += dt;
  simTick++;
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
  stepAgents(dt);
  if (skillCount || shotCount) buildHash();
  resolveSkills();
  stepMobShots(dt);
  stepGrave(dt);
  stepBlasts(dt);
  stepProps(dt);
  stepWater(dt);
  stepBodies(dt);
  if (kineticCount) { buildHash(); collideBodies(); }
  stepSpells(dt);
  stepDebris(dt);
  cameraShake*=1-5.4*dt;
}


let atmosphereGLSL = '';

const iblBakeVS = `
out vec2 vUV;
void main() {
  vUV = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
  gl_Position = vec4(vUV * 2.0 - 1.0, 0.0, 1.0);
}`;
const buildIblSkyBakeFS = useRgbM => `
in vec2 vUV;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  float phi = (vUV.x - 0.5) * 6.2831853;
  float theta = vUV.y * 3.14159265;
  float st = sin(theta);
  vec3 dir = vec3(st * cos(phi), cos(theta), st * sin(phi));
  vec3 hdr = proceduralSkyHDR(dir, false);
  ${useRgbM ? 'outColor = encodeRGBM(hdr);' : 'outColor = vec4(clamp(hdr, vec3(0.0), vec3(24.0)), 1.0);'}
}`;
const buildIblPrefilterFS = useRgbM => `
in vec2 vUV;
out vec4 outColor;
uniform sampler2D uSrcTex;
uniform float uSrcLevel;
uniform float uSpread;
const float PI_V = 3.14159265;
const float TAU_V = 6.2831853;
vec3 fetchDir(vec3 d) {
  vec3 n = normalize(d);
  float u = atan(n.z, n.x) / TAU_V + 0.5;
  float v = acos(clamp(n.y, -1.0, 1.0)) / PI_V;
  ${useRgbM ? `
  int lvl = int(uSrcLevel + 0.5);
  ivec2 sz = textureSize(uSrcTex, lvl);
  vec2 p = vec2(fract(u) * float(sz.x), clamp(v, 0.0, 1.0) * float(sz.y - 1)) - vec2(0.5, 0.0);
  int x0 = ((int(floor(p.x)) % sz.x) + sz.x) % sz.x;
  int x1 = (x0 + 1) % sz.x;
  int y0 = clamp(int(floor(p.y)), 0, sz.y - 1);
  int y1 = min(y0 + 1, sz.y - 1);
  float fx = fract(p.x), fy = clamp(p.y - float(y0), 0.0, 1.0);
  vec4 t00 = texelFetch(uSrcTex, ivec2(x0, y0), lvl);
  vec4 t10 = texelFetch(uSrcTex, ivec2(x1, y0), lvl);
  vec4 t01 = texelFetch(uSrcTex, ivec2(x0, y1), lvl);
  vec4 t11 = texelFetch(uSrcTex, ivec2(x1, y1), lvl);
  vec3 c00 = t00.rgb * (t00.a * 24.0);
  vec3 c10 = t10.rgb * (t10.a * 24.0);
  vec3 c01 = t01.rgb * (t01.a * 24.0);
  vec3 c11 = t11.rgb * (t11.a * 24.0);
  return mix(mix(c00, c10, fx), mix(c01, c11, fx), fy);
  ` : `return textureLod(uSrcTex, vec2(u, v), uSrcLevel).rgb;`}
}
void main() {
  float phi = (vUV.x - 0.5) * TAU_V;
  float theta = vUV.y * PI_V;
  float st = sin(theta);
  vec3 N = vec3(st * cos(phi), cos(theta), st * sin(phi));
  vec3 up = abs(N.y) < 0.98 ? vec3(0.0, 1.0, 0.0) : vec3(1.0, 0.0, 0.0);
  vec3 T = normalize(cross(up, N));
  vec3 B = cross(N, T);
  vec3 sum = fetchDir(N) * 0.22;
  float wSum = 0.22;
  for (int i = 0; i < 6; i++) {
    float a = float(i) * (TAU_V / 6.0);
    vec3 off1 = (T * cos(a) + B * sin(a)) * (uSpread * 0.52);
    sum += fetchDir(N + off1) * 0.08;
    float a2 = a + (TAU_V / 12.0);
    vec3 off2 = (T * cos(a2) + B * sin(a2)) * uSpread;
    sum += fetchDir(N + off2) * 0.05;
    wSum += 0.13;
  }
  vec3 hdr = sum / wSum;
  ${useRgbM ? `
  vec3 c = clamp(hdr, vec3(0.0), vec3(22.0)) / 24.0;
  float m = clamp(max(max(c.r, c.g), max(c.b, 1e-6)), 0.0, 1.0);
  m = ceil(m * 255.0) / 255.0;
  outColor = vec4(clamp(c / m, 0.0, 1.0), m);
  ` : `outColor = vec4(clamp(hdr, vec3(0.0), vec3(24.0)), 1.0);`}
}`;

const skyVS = `
out vec2 vScreen;
void main() {
  vScreen=vec2(float((gl_VertexID<<1)&2),float(gl_VertexID&2))*2.-1.;
  gl_Position=vec4(vScreen,1,1);
}`;
const buildSkyFS = () => `
in vec2 vScreen;
out vec4 outColor;
uniform vec3 uForward,uRight,uUp;
uniform vec2 uSpread;
${atmosphereGLSL}
void main() {
  vec3 dir=normalize(uForward+vScreen.x*uSpread.x*uRight+vScreen.y*uSpread.y*uUp);
  outColor=vec4(toSRGB(acesToneMap(proceduralSkyHDR(dir, true))),1.);
}`;

const terrainVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec2 aSeam;
layout(location=3) in vec2 iTile;
uniform mat4 uVP;
uniform int uMode; // 0 = clipmap ring0/outer, 1 = fine crater tile
uniform vec2 uClipCenter;
out vec3 vPos;
out vec2 vWorldXZ;
out float vDelta;
flat out float vFine;
${groundGLSL}
void main() {
  vFine = uMode == 1 ? 1. : 0.;
  vec2 lp;
  float h, dlt = 0.;
  if (uMode == 1) {
    lp = aPos.xz + iTile;
    dlt = farDeltaAt(lp);
    h = baseGround(lp) + dlt;
  } else {
    lp = aPos.xz + uClipCenter;
    float st = aSeam.y;
    if (aSeam.x > 0.5 && aSeam.x < 1.5) {
      float h0 = groundAt(lp - vec2(st, 0.));
      float h1 = groundAt(lp + vec2(st, 0.));
      h = 0.5 * (h0 + h1);
      dlt = farDeltaAt(lp);
    } else if (aSeam.x >= 1.5) {
      float h0 = groundAt(lp - vec2(0., st));
      float h1 = groundAt(lp + vec2(0., st));
      h = 0.5 * (h0 + h1);
      dlt = farDeltaAt(lp);
    } else {
      dlt = farDeltaAt(lp);
      h = baseGround(lp) + dlt;
    }
  }
  vPos = vec3(lp.x, h, lp.y);
  vWorldXZ = lp + uOrigin;
  vDelta = dlt;
  gl_Position = uVP * vec4(vPos, 1.);
}`;
const buildTerrainFS = () => `
in vec3 vPos;
in vec2 vWorldXZ;
in float vDelta;
flat in float vFine;
uniform sampler2D uGroundGrass, uGroundRock, uGroundNormal;
uniform highp sampler2D uWaterFlow;
uniform vec2 uWaterOrigin;
out vec4 outColor;
${atmosphereGLSL}
float sampleWaterDepthLocal(vec2 lp) {
  vec2 uv = (lp - uWaterOrigin) / ${glf(WATER_SPAN)};
  if (uv.x < 0.0 || uv.y < 0.0 || uv.x > 1.0 || uv.y > 1.0) return 0.0;
  ivec2 c = clamp(ivec2(floor(uv * float(${WATER_N - 1}) + 0.5)), ivec2(0), ivec2(${WATER_N - 1}));
  return texelFetch(uWaterFlow, c, 0).r * 4.0;
}
void main() {
  vec3 face = normalize(cross(dFdx(vPos), dFdy(vPos)));
  mediump vec3 n = face * sign(face.y + 0.0001);
  vec2 p = vWorldXZ;
  mediump vec3 V = normalize(uEye - vPos);
  vec2 uv1 = p * 0.14;
  vec2 uv2 = p * 0.27;
  mediump vec4 grassS = texture(uGroundGrass, uv1);
  mediump vec4 grassD = texture(uGroundGrass, uv2 * 1.37 + vec2(0.31, 0.57));
  mediump vec4 rockS = texture(uGroundRock, uv1 * 1.18);
  mediump vec4 normS = texture(uGroundNormal, uv2);
  mediump vec3 grassAlb = mix(grassS.rgb, grassD.rgb, 0.35);
  mediump float grassAO = mix(grassS.a, grassD.a, 0.4);
  mediump vec3 tN = normS.rgb * 2. - 1.;
  mediump vec3 N = normalize(vec3(n.x + tN.x*0.32, n.y, n.z + tN.y*0.32));
  mediump float broad = noise(p*0.095)*0.7 + noise(p*0.31)*0.3;
  float riverH = vPos.y - ${glf(RIVER_WATER_Y)};
  mediump float shoreWet = 1. - smoothstep(-0.08, 0.72, riverH);
  mediump float gravelMask = (1. - smoothstep(0.18, 1.35, riverH)) * smoothstep(0.28, 0.78, broad + 0.25);
  mediump float cliffMask = smoothstep(0.91, 0.72, n.y);
  mediump vec3 albedoSrgb = mix(grassAlb, mix(vec3(0.24, 0.20, 0.16), vec3(0.34, 0.36, 0.24), smoothstep(0.25, 0.7, broad)), 0.25);
  albedoSrgb = mix(albedoSrgb, rockS.rgb * vec3(0.95, 0.91, 0.86), max(cliffMask, gravelMask*0.85));
  mediump float soil = smoothstep(0.04, 0.48, abs(vDelta));
  mediump vec3 earth = mix(vec3(0.14, 0.095, 0.075), vec3(0.26, 0.175, 0.12), noise(p*1.9));
  earth += vec3(0.075, 0.048, 0.03) * smoothstep(0.025, 0.16, vDelta);
  albedoSrgb = mix(albedoSrgb, earth, soil * 0.88);
  vec3 albedo = toLinear(albedoSrgb);
  float wet = uWeatherParams.x;
  float rain = uWeatherParams.y;
  float wetSurf = clamp(max(shoreWet * 0.85, wet * (0.65 + 0.35 * n.y)), 0.0, 1.0);
  albedo *= mix(1.0, 0.56, wetSurf * 0.82);
  float rough = mix(mix(0.88, rockS.a, max(cliffMask, gravelMask)), 0.92, soil);
  rough = mix(rough, 0.18, wetSurf * 0.82);
  // Subtle localized dry-land puddles ONLY on flat foreground basins where waterDepth == 0.
  float distEye = length(uEye - vPos);
  if (wet > 0.20 && n.y > 0.965 && riverH > 0.14 && distEye < 42.0) {
    float wDepthHere = sampleWaterDepthLocal(vPos.xz);
    float pNoise = noise(p * 0.23) * 0.65 + noise(p * 0.61) * 0.35;
    float puddle = smoothstep(0.966, 0.994, n.y)
      * (1.0 - smoothstep(0.004, 0.030, wDepthHere))
      * smoothstep(0.16, 0.45, riverH)
      * smoothstep(0.60, 0.76, pNoise)
      * smoothstep(0.22, 0.92, wet)
      * (1.0 - smoothstep(26.0, 40.0, distEye));
    if (puddle > 0.01) {
      vec2 rp = (rain > 0.05 && distEye < 28.0) ? rainRippleFast(p * 0.85, uWind.w) * (rain * 0.26) : vec2(0.0);
      N = normalize(mix(N, normalize(vec3(rp.x, 1.0, rp.y)), puddle * 0.92));
      albedo *= mix(1.0, 0.72, puddle);
      rough = mix(rough, 0.045, puddle);
    }
  }
  mediump float ao = mix(grassAO, 0.86, max(cliffMask, gravelMask));
  vec3 col = pbrLight(albedo, N, V, rough, 0.0, ao, vPos);
  outColor = vec4(finalizeColor(col, vPos), 1.);
}`;

const envVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aUV;
layout(location=3) in float aPart;
layout(location=4) in vec4 iPosScale;
layout(location=5) in vec4 iRotVar;
layout(location=6) in vec4 iTilt; // dirX, dirZ, fallAngle, jiggle
uniform mat4 uVP;
uniform float uTime;
uniform vec3 uEye;
uniform vec2 uOrigin;
uniform vec4 uWind;
uniform int uIsBridge;
uniform float uBridgeMask[8];
uniform float uBridgeJiggle[8];
out vec3 vPos, vNormal;
out vec2 vUV;
flat out vec3 vMeta;
void main() {
  vec3 p = aPos;
  vec3 n = aNormal;
  if (uIsBridge == 1) {
    int seg = int(clamp(floor(iRotVar.w + 0.5), 0., 7.));
    if (uBridgeMask[seg] < 0.5) { gl_Position = vec4(2.,2.,2.,1.); return; }
    float jig = uBridgeJiggle[seg];
    if (jig > 0.001) {
      p.x += sin(uTime * 54.) * 0.11 * jig;
      p.y += cos(uTime * 61.) * 0.07 * jig;
    }
    p -= vec3(uOrigin.x, 0., uOrigin.y);
    vPos = p; vNormal = normalize(n); vUV = aUV;
    vMeta = vec3(3., 0.5, 0.);
    gl_Position = uVP * vec4(p, 1.);
    return;
  }
  float dist = length(iPosScale.xz - uEye.xz);
  float lod = 1.;
  if (aPart < 2.5) {
    lod = 1. - smoothstep(115., 155., dist);
    if (lod <= 0.01) { gl_Position = vec4(2.,2.,2.,1.); return; }
  }
  p.xz *= iPosScale.w * lod;
  p.y *= iRotVar.y * lod;
  if (aPart >= 0.85 && aPart < 2.5) {
    float wStr = 0.45 + uWind.z * 0.85;
    float wSpd = 1.05 + uWind.z * 0.95;
    float sway = max(0., aPos.y - 0.5) * 0.032 * wStr;
    float ph = uTime * wSpd + iRotVar.z * 6.283185;
    float gust = (sin(ph) + 0.38*sin(ph*2.17 + p.z)) * sway;
    float lean = max(0., aPos.y - 0.8) * 0.022 * uWind.z;
    p.x += gust + uWind.x * lean;
    p.z += cos(ph*0.87 + p.x*0.5) * sway * 0.72 + uWind.y * lean;
  }
  float c = cos(iRotVar.x), s = sin(iRotVar.x);
  p.xz = vec2(c*p.x + s*p.z, -s*p.x + c*p.z);
  n.xz = vec2(c*n.x + s*n.z, -s*n.x + c*n.z);
  // Hit jiggle or tree fall tilt (Rodrigues rotation pivoted at trunk base y=0.55).
  float fallA = iTilt.z;
  float jig = iTilt.w;
  if (jig > 0.001) {
    p.x += sin(uTime * 58. + iRotVar.z * 11.) * 0.14 * jig * clamp(aPos.y * 0.35, 0.15, 1.5);
  }
  if (fallA > 0.001) {
    vec3 pivot = vec3(0., 0.55, 0.);
    vec3 q = p - pivot;
    vec3 axis = normalize(vec3(-iTilt.y, 0., iTilt.x));
    float cf = cos(fallA), sf = sin(fallA);
    p = q * cf + cross(axis, q) * sf + axis * dot(axis, q) * (1. - cf) + pivot;
    n = n * cf + cross(axis, n) * sf + axis * dot(axis, n) * (1. - cf);
  }
  p += iPosScale.xyz;
  vPos = p;
  vNormal = normalize(n);
  vUV = aUV;
  vMeta = vec3(aPart, iRotVar.z, iRotVar.w);
  gl_Position = uVP * vec4(p, 1.);
}`;

const buildEnvOpaqueFS = () => `
in vec3 vPos, vNormal;
in vec2 vUV;
flat in vec3 vMeta;
uniform sampler2D uStoneAlbedo, uStoneNormal, uBarkAlbedo, uBarkNormal, uLeafAlbedo;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  mediump float part = vMeta.x;
  mediump float seed = vMeta.y;
  mediump vec3 n = normalize(vNormal);
  mediump vec3 V = normalize(uEye - vPos);
  mediump vec3 albedoSrgb;
  mediump float rough = 0.84;
  mediump float ao = 0.92;
  if (part >= 3.5) {
    albedoSrgb = vec3(0.46, 0.34, 0.22) * mix(0.85, 1.08, seed);
    rough = 0.86; ao = 0.92;
  } else if (part >= 2.5) {
    mediump vec4 sA = texture(uStoneAlbedo, vUV);
    mediump vec4 sN = texture(uStoneNormal, vUV);
    albedoSrgb = sA.rgb * mix(0.84, 1.08, seed);
    ao = sA.a;
    rough = mix(0.76, 0.94, sN.b);
    mediump vec3 tN = sN.rgb * 2. - 1.;
    n = normalize(n + vec3(tN.x, 0., tN.y) * 0.28);
    mediump float topMoss = smoothstep(0.45, 0.88, n.y) * smoothstep(0.32, 0.75, noise(vPos.xz*0.72 + vPos.y*0.4));
    albedoSrgb = mix(albedoSrgb, vec3(0.20, 0.27, 0.14), topMoss * 0.65);
    rough = mix(rough, 0.91, topMoss * 0.5);
  } else if (part >= 0.5) {
    mediump vec4 lA = texture(uLeafAlbedo, vUV * 1.4);
    mediump vec3 basePine = mix(vec3(0.10, 0.19, 0.12), vec3(0.19, 0.28, 0.15), seed);
    mediump vec3 baseOak = mix(vec3(0.18, 0.29, 0.13), vec3(0.31, 0.32, 0.14), seed);
    mediump vec3 baseF = vMeta.z > 0.5 ? baseOak : basePine;
    albedoSrgb = mix(baseF, lA.rgb * mix(0.72, 1.05, seed), 0.45);
    rough = 0.78;
    ao = 0.62 + 0.38 * clamp(n.y * 0.5 + 0.5, 0., 1.);
  } else {
    mediump vec4 bA = texture(uBarkAlbedo, vUV);
    mediump vec4 bN = texture(uBarkNormal, vUV);
    albedoSrgb = bA.rgb * mix(0.78, 1.06, seed);
    ao = bA.a;
    rough = mix(0.86, 0.96, bN.b);
    mediump vec3 tN = bN.rgb * 2. - 1.;
    n = normalize(n + vec3(tN.x, 0., tN.y) * 0.35);
  }
  vec3 albedo = toLinear(albedoSrgb);
  float wetExp = uWeatherParams.x * (0.45 + 0.55 * clamp(n.y * 0.6 + 0.4, 0.0, 1.0));
  albedo *= mix(1.0, 0.62, wetExp * 0.78);
  rough = mix(rough, 0.18, wetExp * 0.80);
  vec3 col = pbrLight(albedo, n, V, rough, 0.0, ao, vPos);
  outColor = vec4(finalizeColor(col, vPos), 1.);
}`;

const buildEnvCutoutFS = () => `
in vec3 vPos, vNormal;
in vec2 vUV;
flat in vec3 vMeta;
uniform sampler2D uLeafAlbedo;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  mediump vec4 lA = texture(uLeafAlbedo, vUV);
  if (lA.a < 0.45) discard;
  mediump float seed = vMeta.y;
  mediump vec3 n = normalize(vNormal);
  mediump vec3 V = normalize(uEye - vPos);
  mediump vec3 tint = mix(vec3(0.80, 0.96, 0.78), vec3(1.12, 0.92, 0.68), seed);
  vec3 albedo = toLinear(lA.rgb * tint);
  float wetExp = uWeatherParams.x * 0.65;
  albedo *= mix(1.0, 0.70, wetExp);
  float rough = mix(0.72, 0.24, wetExp);
  vec3 col = pbrLight(albedo, n, V, rough, 0.0, 0.68 + 0.32 * clamp(vUV.y, 0., 1.), vPos);
  outColor = vec4(finalizeColor(col, vPos), 1.);
}`;

const bridgeVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aUV;
layout(location=3) in float aPart;
layout(location=4) in float aSegId;
uniform mat4 uVP;
uniform float uTime;
uniform vec2 uOrigin;
uniform float uBridgeMask[8];
uniform float uBridgeJiggle[8];
out vec3 vPos, vNormal;
out vec2 vUV;
flat out vec3 vMeta;
void main() {
  int seg = int(clamp(floor(aSegId + 0.5), 0., 7.));
  if (uBridgeMask[seg] < 0.5) { gl_Position = vec4(2.,2.,2.,1.); return; }
  vec3 p = aPos;
  float jig = uBridgeJiggle[seg];
  if (jig > 0.001) {
    p.x += sin(uTime * 54. + float(seg)) * 0.12 * jig;
    p.y += cos(uTime * 61.) * 0.08 * jig;
  }
  p.xz -= uOrigin;
  vPos = p; vNormal = normalize(aNormal); vUV = aUV;
  vMeta = vec3(3., 0.52 + float(seg) * 0.04, 0.);
  gl_Position = uVP * vec4(p, 1.);
}`;

const debrisVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aUV;
layout(location=3) in vec4 iPosMat;   // xyz, mat
layout(location=4) in vec4 iScaleAge; // sx, sy, sz, fade
layout(location=5) in vec4 iRot;      // pitch, yaw, roll, 0
uniform mat4 uVP;
out vec3 vPos, vNormal;
out vec2 vUV;
flat out float vMat;
mat2 rot2(float a) { float c=cos(a),s=sin(a); return mat2(c,s,-s,c); }
void main() {
  vec3 p = aPos * (iScaleAge.xyz * iScaleAge.w);
  vec3 n = normalize(aNormal / max(vec3(0.05), iScaleAge.xyz));
  p.xy = rot2(iRot.z) * p.xy; n.xy = rot2(iRot.z) * n.xy;
  p.yz = rot2(iRot.x) * p.yz; n.yz = rot2(iRot.x) * n.yz;
  p.xz = rot2(iRot.y) * p.xz; n.xz = rot2(iRot.y) * n.xz;
  p += iPosMat.xyz;
  vPos = p; vNormal = normalize(n); vUV = aUV; vMat = iPosMat.w;
  gl_Position = uVP * vec4(p, 1.);
}`;
const buildDebrisFS = () => `
in vec3 vPos, vNormal;
in vec2 vUV;
flat in float vMat;
uniform sampler2D uStoneAlbedo, uStoneNormal, uBarkAlbedo, uBarkNormal;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  mediump vec3 n = normalize(vNormal);
  mediump vec3 V = normalize(uEye - vPos);
  mediump vec3 albedoSrgb;
  mediump float rough = 0.85;
  mediump float ao = 0.9;
  if (vMat < 1.5) {
    mediump vec4 sA = texture(uStoneAlbedo, vUV);
    mediump vec4 sN = texture(uStoneNormal, vUV);
    albedoSrgb = sA.rgb * (vMat < 0.5 ? 1.0 : 0.92);
    ao = sA.a; rough = mix(0.75, 0.94, sN.b);
  } else if (vMat < 2.5) {
    mediump vec4 bA = texture(uBarkAlbedo, vUV);
    albedoSrgb = mix(bA.rgb, vec3(0.38, 0.27, 0.17), smoothstep(0.55, 0.92, abs(vNormal.y)) * 0.55);
    ao = bA.a; rough = 0.88;
  } else if (vMat < 3.5) {
    albedoSrgb = vec3(0.24, 0.31, 0.14);
    rough = 0.78;
  } else {
    albedoSrgb = vec3(0.22, 0.15, 0.11);
    rough = 0.94;
  }
  vec3 albedo = toLinear(albedoSrgb);
  float wetExp = uWeatherParams.x * (0.45 + 0.55 * clamp(n.y * 0.6 + 0.4, 0.0, 1.0));
  albedo *= mix(1.0, 0.64, wetExp * 0.76);
  rough = mix(rough, 0.20, wetExp * 0.78);
  vec3 col = pbrLight(albedo, n, V, rough, 0.0, ao, vPos);
  outColor = vec4(finalizeColor(col, vPos), 1.);
}`;

const waterVS = `
layout(location=0) in vec2 aGrid;
uniform mat4 uVP;
uniform float uTime;
uniform vec2 uWaterOrigin; // local coords of solver window min corner
uniform highp sampler2D uWaterFlow;
out vec3 vPos;
out vec2 vGridUV;
out float vEdgeMask;
${groundGLSL}
vec4 fetchWater(ivec2 cell) {
  ivec2 c = clamp(cell, ivec2(0), ivec2(${WATER_N - 1}));
  return texelFetch(uWaterFlow, c, 0);
}
void main() {
  vec2 lp = uWaterOrigin + aGrid * ${glf(WATER_SPAN)};
  vec2 g = aGrid * float(${WATER_N - 1});
  vec4 w = fetchWater(ivec2(floor(g + 0.5)));
  float depth = w.r * 4.0;
  float bedY = groundAt(lp);
  float surfY = bedY + depth;
  if (depth < 0.015) {
    // Push dry vertices below terrain so hardware Early-Z kills dry-land fill!
    surfY = bedY - 0.55;
  } else {
    float waveAmp = clamp(depth * 0.22, 0., 0.05);
    surfY += (sin(lp.y*1.65 - uTime*2.3 + lp.x*2.4)*0.6 + cos(lp.y*3.1 - uTime*3.2 - lp.x*4.1)*0.4) * waveAmp;
  }
  vPos = vec3(lp.x, surfY, lp.y);
  vGridUV = aGrid;
  float e = min(min(aGrid.x, 1. - aGrid.x), min(aGrid.y, 1. - aGrid.y));
  vEdgeMask = smoothstep(0., 0.035, e);
  gl_Position = uVP * vec4(vPos, 1.);
}`;

const buildWaterFS = () => `
in vec3 vPos;
in vec2 vGridUV;
in float vEdgeMask;
uniform float uTime;
uniform sampler2D uWaterNormal;
uniform highp sampler2D uWaterFlow;
uniform vec2 uPiers[4];
out vec4 outColor;
${groundGLSL}
${atmosphereGLSL}
vec4 unpackWaterTex(ivec2 cell) {
  ivec2 c = clamp(cell, ivec2(0), ivec2(${WATER_N - 1}));
  vec4 s = texelFetch(uWaterFlow, c, 0);
  return vec4(s.r * 4.0, (s.g - 0.5) * 12.0, (s.b - 0.5) * 12.0, s.a);
}
void main() {
  vec2 fg = vGridUV * float(${WATER_N - 1}) - 0.5;
  ivec2 a = ivec2(floor(fg));
  vec2 f = fract(fg);
  vec4 w00 = unpackWaterTex(a);
  vec4 w10 = unpackWaterTex(a + ivec2(1, 0));
  vec4 w01 = unpackWaterTex(a + ivec2(0, 1));
  vec4 w11 = unpackWaterTex(a + ivec2(1, 1));
  vec4 wSample = mix(mix(w00, w10, f.x), mix(w01, w11, f.x), f.y);
  float depth = wSample.r;
  if (depth < 0.025) discard;
  vec2 flow = wSample.gb;
  float fSpd = length(flow);
  vec2 fDir = fSpd > 0.02 ? flow / fSpd : vec2(0., 1.);
  float cycle = 2.6;
  float ph0 = fract(uTime / cycle);
  float ph1 = fract(uTime / cycle + 0.5);
  float blend = abs(2. * ph0 - 1.);
  vec2 wp = vPos.xz + uOrigin;
  vec2 uvBase = wp * 0.16;
  vec2 adv = fDir * clamp(fSpd * 0.42, 0.08, 1.35) + uWind.xy * (uWind.z * 0.06);
  vec4 r0 = texture(uWaterNormal, uvBase - adv * ph0);
  vec4 r1 = texture(uWaterNormal, uvBase - adv * ph1 + vec2(0.37, 0.53));
  vec4 wA = mix(r0, r1, blend);
  vec4 wB = texture(uWaterNormal, uvBase * 1.9 - adv * (uTime * 0.12));
  float stormRip = 1.0 + uWeatherParams.z * 0.72 + uWind.z * 0.12;
  mediump vec2 rip = ((wA.rg * 2. - 1.) * 0.62 + (wB.rg * 2. - 1.) * 0.38) * stormRip;
  float rain = uWeatherParams.y;
  float distEyeW = length(uEye - vPos);
  if (rain > 0.01 && distEyeW < 48.0) {
    float rFade = 1.0 - smoothstep(30.0, 48.0, distEyeW);
    vec2 rp = rainRippleFast(wp * 0.75, uWind.w) + rainRippleFast(wp * 1.25 + vec2(7.3, 3.1), uWind.w * 1.13) * 0.55;
    rip += rp * (rain * 0.55 * rFade);
  }
  mediump vec3 N = normalize(vec3(rip.x * 0.28, 1., rip.y * 0.28));
  mediump vec3 V = normalize(uEye - vPos);
  mediump float NdotV = max(0.001, dot(N, V));
  mediump float F = 0.035 + (1. - 0.035) * pow(1. - NdotV, 4.5);
  mediump vec3 R = reflect(-V, N);
  R.y = max(0.03, R.y);
  vec3 refl = sampleIBL(R, 0.05) * uIblParams.x;
  float sh = shadowFactor(vPos, N);
  mediump vec3 H = normalize(uSunDir + V);
  float spec = (pow(max(0., dot(N, H)), 140.) * 1.45 + pow(max(0., dot(N, H)), 28.) * 0.14) * sh;
  vec3 shallowLin = toLinear(vec3(0.24, 0.31, 0.29));
  vec3 deepLin = toLinear(vec3(0.04, 0.15, 0.18));
  vec3 skyAmb = iblDiffuseIrradiance(vec3(0.0, 1.0, 0.0)) * uIblParams.x;
  vec3 waterBody = mix(shallowLin, deepLin, smoothstep(0.08, 1.35, depth)) * (skyAmb * 0.85 + uSunColor * (0.28 * sh));
  vec3 col = mix(waterBody, refl, clamp(F * 1.15, 0., 0.90)) + uSunColor * spec;
  float pierDist = 99.;
  for (int i = 0; i < 4; i++) pierDist = min(pierDist, length(wp - uPiers[i]));
  float pierFoam = (1. - smoothstep(0.55, 1.45, pierDist)) * smoothstep(0.32, 0.72, wA.b * 0.55 + wB.a * 0.45);
  float shoreBand = 1. - smoothstep(0.02, 0.32, depth);
  float foamNoise = wA.a * 0.55 + wB.a * 0.45;
  float shoreFoam = shoreBand * smoothstep(0.32, 0.78, foamNoise + shoreBand * 0.28) * (0.58 + uWeatherParams.z * 0.22);
  float rushFoam = clamp((wSample.a * 1.25 + uWeatherParams.z * 0.16) * (0.45 + 0.55 * foamNoise), 0., 0.94);
  float foam = clamp(max(max(shoreFoam, pierFoam * 0.92), rushFoam), 0., 0.95);
  vec3 foamLit = toLinear(vec3(0.85, 0.90, 0.92)) * (skyAmb * 0.78 + uSunColor * (0.32 * sh));
  col = mix(col, foamLit, foam);
  float edgeFeather = smoothstep(0.025, 0.12, depth) * vEdgeMask;
  float alpha = clamp(mix(0.46, 0.92, smoothstep(0.04, 1.15, depth)) + foam * 0.32, 0., 0.96) * edgeFeather;
  outColor = vec4(finalizeColor(col, vPos), alpha);
}`;

const gpuPartVS = `
layout(location=0) in vec2 aCorner;
layout(location=1) in vec4 iOrigin;
layout(location=2) in vec4 iVel;
layout(location=3) in vec4 iParam;
uniform mat4 uVP;
uniform float uTime;
uniform vec3 uRight, uUp, uEye;
uniform vec2 uOrigin;
uniform vec4 uWind;
out vec2 vUV;
flat out vec3 vPart;
void main() {
  float type = iParam.x, seed = iParam.y, baseSize = iParam.z, isLive = iParam.w;
  if (isLive < 0.5) { gl_Position = vec4(2.,2.,2.,1.); return; }
  vec3 pos = iOrigin.xyz;
  float alpha = 1.;
  float size = baseSize;
  if (type < 0.5) {
    float t = mod(uTime * (0.28 + seed * 0.22) + seed * 17.3, 12.);
    pos += (iVel.xyz + vec3(uWind.x * uWind.z * 2.4, 0.0, uWind.y * uWind.z * 2.4)) * t;
    pos.x += sin(uTime * 0.9 + seed * 41.) * 1.65;
    pos.y += sin(uTime * 1.3 + seed * 29.) * 0.65;
    pos.z += cos(uTime * 0.75 + seed * 37.) * 1.45;
    // Wrap seamlessly around camera so spores/leaves follow player infinitely.
    pos.xz = mod(pos.xz - uEye.xz + 72., 144.) - 72. + uEye.xz;
    pos.y = max(0.35, mod(pos.y, 14.));
    alpha = sin(clamp(t / 12., 0., 1.) * 3.14159) * 0.62;
  } else if (type < 1.5) {
    float life = 7. + seed * 4.;
    float t = mod(uTime + seed * 31., life);
    float age = t / life;
    float wz = mod((pos.z + uOrigin.y) - (uEye.z + uOrigin.y) + 65., 130.) - 65. + (uEye.z + uOrigin.y);
    float cx = 23.5 + 8.5*sin(wz*0.036 + 0.45) + 3.8*sin(wz*0.081 - 0.7);
    pos.x = cx - uOrigin.x + (seed - 0.5) * 9.5 + sin(uTime * 0.7 + seed * 19.) * 0.9 + uWind.x * uWind.z * t * 0.55;
    pos.z = wz - uOrigin.y + (iVel.z + uWind.y * uWind.z * 0.55) * t;
    pos.y += sin(uTime * 0.45 + seed * 13.) * 0.14 + age * 0.55;
    size = baseSize * (0.75 + age * 0.95);
    alpha = sin(age * 3.14159) * 0.21;
  } else if (type < 2.5) {
    float life = 4.5 + seed * 3.;
    float t = mod(uTime + seed * 23., life);
    float age = t / life;
    pos.xz -= uOrigin;
    pos += vec3(sin(uTime * 1.6 + seed * 27.) * 0.65, age * 4.2, cos(uTime * 1.4 + seed * 19.) * 0.65);
    size = baseSize * (1. - age * 0.45);
    alpha = sin(age * 3.14159) * 0.68;
  } else {
    float age = uTime - iOrigin.w;
    float life = max(0.05, iVel.w);
    if (age < 0. || age > life) { gl_Position = vec4(2.,2.,2.,1.); return; }
    float f = age / life;
    float grav = type < 3.5 ? 11.5 : type < 4.5 ? 4.2 : type < 5.5 ? -0.8 : type < 6.5 ? 6.2 :
      type < 8.5 ? -2.4 : type < 9.5 ? -1.6 : 1.2;
    pos += iVel.xyz * age + vec3(0., -0.5 * grav * age * age, 0.);
    size = baseSize * (type < 3.5 ? (1. - f * 0.35) : type < 6.5 && type > 5.5 ? (1. - f * 0.2) :
      type < 8.5 ? (1.0 - f * 0.32) : type < 9.5 ? (0.85 + f * 1.45) : (0.75 + f * 1.15));
    alpha = (1. - f) * (type < 3.5 ? 0.85 : type < 4.5 ? 0.62 : type < 6.5 ? 0.78 :
      type < 8.5 ? 0.92 : type < 9.5 ? 0.56 : 0.72);
  }
  float d = length(pos - uEye);
  float distFade = 1. - smoothstep(type < 1.5 ? 70. : 58., type < 1.5 ? 118. : 104., d);
  if (distFade <= 0.01) { gl_Position = vec4(2.,2.,2.,1.); return; }
  if (type >= 3.) {
    size = min(size, max(0.06, d * 0.14));
    alpha *= smoothstep(0.45, 1.8, d);
  }
  vec3 world = pos + (uRight * aCorner.x + uUp * aCorner.y) * size;
  vUV = aCorner;
  vPart = vec3(type, alpha * distFade, seed);
  gl_Position = uVP * vec4(world, 1.);
}`;

const gpuPartFS = `
in vec2 vUV;
flat in vec3 vPart;
out vec4 outColor;
void main() {
  mediump float type = vPart.x, alpha = vPart.y, seed = vPart.z;
  mediump float r = length(vUV);
  if (r > 1.) discard;
  mediump float soft = (1. - smoothstep(0.15, 1., r));
  mediump vec3 col;
  mediump float a = soft * alpha;
  if (type < 0.5) {
    col = mix(vec3(0.68, 0.78, 0.44), vec3(0.88, 0.63, 0.34), step(0.55, seed));
    if (seed >= 0.55) {
      float oval = length(vec2(vUV.x * 1.6, vUV.y));
      if (oval > 0.92) discard;
      a = (1. - smoothstep(0.4, 0.92, oval)) * alpha;
    }
  } else if (type < 1.5) {
    col = vec3(0.76, 0.82, 0.86);
    a = soft * soft * alpha;
  } else if (type < 2.5) {
    col = mix(vec3(0.52, 0.34, 0.95), vec3(0.42, 0.90, 0.96), step(0.5, seed));
    a = pow(soft, 1.4) * alpha;
  } else if (type < 3.5) {
    col = vec3(0.86, 0.93, 0.97);
    a = soft * alpha;
  } else if (type < 4.5) {
    col = vec3(0.56, 0.50, 0.43);
    a = soft * soft * alpha;
  } else if (type < 5.5) {
    col = mix(vec3(0.36, 0.22, 0.74), vec3(0.38, 0.85, 0.95), 0.5);
    a = soft * alpha;
  } else if (type < 6.5) {
    // Leaf / bark burst from destroyed trees & bushes
    col = mix(vec3(0.18, 0.34, 0.14), vec3(0.42, 0.30, 0.16), step(0.62, seed));
    a = (1. - smoothstep(0.4, 0.96, r)) * alpha;
  } else if (type < 7.5) {
    // Wild Wyvern fire / ember burst
    col = mix(vec3(0.92, 0.24, 0.06), vec3(1.0, 0.78, 0.26), smoothstep(0.15, 0.85, soft));
    a = soft * alpha;
  } else if (type < 8.5) {
    // Risen Wyvern soul fire (cyan-violet)
    col = mix(vec3(0.45, 0.22, 0.95), vec3(0.38, 0.95, 1.0), smoothstep(0.15, 0.85, soft));
    a = soft * alpha;
  } else if (type < 9.5) {
    // Fire smoke plume
    col = mix(vec3(0.14, 0.12, 0.13), vec3(0.34, 0.29, 0.27), seed);
    a = soft * soft * alpha;
  } else {
    // Wing Buffet wind gust streak
    col = mix(vec3(0.62, 0.58, 0.52), vec3(0.88, 0.86, 0.82), soft);
    a = soft * alpha;
  }
  if (a < 0.008) discard;
  outColor = vec4(col, a);
}`;

const rigGLSL = `
mat2 rot(float a) { float c=cos(a),s=sin(a); return mat2(c,s,-s,c); }
vec3 bossLean(bool golem, float skill, float age, float walk, bool risen) {
  if (skill==2.) {
    float wind=smoothstep(0.,.54,age), hit=smoothstep(.54,.76,age);
    float recovery=smoothstep(.84,1.23,age);
    float direction=risen ? -1. : 1.;
    return vec3(direction*mix(mix(0.,-.92,wind),1.07,hit)*(1.-recovery),.15*hit*(1.-recovery),.09*wind*(1.-recovery));
  }
  if (skill==3.) {
    float crouch=smoothstep(.07,.46,age)*(1.-smoothstep(.46,.64,age));
    float land=smoothstep(1.30,1.39,age)*(1.-smoothstep(1.43,1.78,age));
    float airborne=smoothstep(.54,.77,age)*(1.-smoothstep(1.10,1.40,age));
    return vec3(.12*airborne,.30*crouch+.24*airborne+.46*land,.67*crouch+.50*land);
  }
  if (skill==4.) {
    float up=smoothstep(0.,.72,age), down=smoothstep(.76,.96,age), rest=1.-smoothstep(1.04,1.61,age);
    return vec3(0.,mix(-.12*up,.62,down)*rest,.56*down*rest);
  }
  if (skill==5.) {
    float wind=smoothstep(0.,.62,age), hit=smoothstep(.66,.84,age), rest=1.-smoothstep(.92,1.34,age);
    return vec3(.23*wind*(1.-hit),mix(-.20*wind,.36,hit)*rest,.13*hit*rest);
  }
  if (skill==1.) {
    float wind=smoothstep(0.,.54,age), hit=smoothstep(.54,.70,age), rest=1.-smoothstep(.78,1.24,age);
    return vec3(-.30*wind*(1.-hit),mix(-.13*wind,.34,hit)*rest,.20*hit*rest);
  }
  if (skill==9.) {
    float wind=smoothstep(0.,.70,age), hit=smoothstep(.72,.88,age), rest=1.-smoothstep(.95,1.56,age);
    return vec3(0.,mix(-.36*wind,.58,hit)*rest,mix(-.06*wind,.62,hit)*rest);
  }
  if (skill==10.) {
    float wind=smoothstep(0.,.46,age), hit=smoothstep(.48,.64,age), rest=1.-smoothstep(.72,1.16,age);
    return vec3(mix(-.55*wind,.68,hit)*rest,mix(-.12*wind,.32,hit)*rest,.22*hit*rest);
  }
  return vec3(walk*.15,0.,-abs(walk)*(golem ? .074 : .11));
}
void leanBoss(inout vec3 p, inout vec3 n, vec3 lean, float upper) {
  p.xz=rot(lean.x*upper)*p.xz; n.xz=rot(lean.x*upper)*n.xz;
  p.yz=vec2(2.29,0.)+rot(lean.y*upper)*(p.yz-vec2(2.29,0.));
  n.yz=rot(lean.y*upper)*n.yz;
  p.y-=lean.z;
}
void placeActor(inout vec3 p, inout vec3 n, float pivot, vec4 pose, vec4 style, vec4 body) {
  if (body.z>.5) {
    p.y-=pivot;
    mat2 tilt=rot(style.y), bank=rot(style.z);
    p.yz=tilt*p.yz; n.yz=tilt*n.yz;
    p.xy=bank*p.xy; n.xy=bank*n.xy;
    p.y+=style.w;
  }
  mat2 heading=rot(-pose.w);
  p.xz=heading*p.xz; n.xz=heading*n.xz;
  if (dot(body.xy,body.xy)>.00001) {
    vec3 up=vec3(body.x,sqrt(max(0.,1.-dot(body.xy,body.xy))),body.y);
    vec3 axis=vec3(up.z,0.,-up.x);
    p+=cross(axis,p)+cross(axis,cross(axis,p))/(1.+up.y);
    n+=cross(axis,n)+cross(axis,cross(axis,n))/(1.+up.y);
  }
  p+=pose.xyz;
}
bool lowLeg(float part) { return part==13. || part==14.; }
void bendLeg(inout vec3 p, inout vec3 n, float part, float hipY, float kneeY, float walk, float crouch) {
  float swing=(part==1. || part==13.) ? -walk : walk;
  if (lowLeg(part)) {
    mat2 knee=rot(max(0.,swing)*.86+crouch*.97);
    p.yz=vec2(kneeY,0.)+knee*(p.yz-vec2(kneeY,0.)); n.yz=knee*n.yz;
  }
  mat2 hip=rot(swing*.53-crouch*.56);
  p.yz=vec2(hipY,0.)+hip*(p.yz-vec2(hipY,0.)); n.yz=hip*n.yz;
}
`;

const actorVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aPart;
layout(location=3) in vec4 iPose;
layout(location=4) in vec4 iAnim;
layout(location=5) in vec4 iStyle;
layout(location=6) in vec4 iBody;
uniform mat4 uVP;
uniform vec3 uHeroArm;
uniform vec4 uHeroJoints;
uniform bool uFirstPerson;
out vec3 vPos,vNormal;
flat out vec3 vStyle;
${rigGLSL}
void main() {
  vec3 p=aPos,n=aNormal;
  float part=aPart.x, type=iStyle.x, wave=iAnim.x, gait=iAnim.y, action=iAnim.z, age=iAnim.w;
  float skill=action==2. ? iBody.w : 0.;
  bool golem=type>=15. && type<=17., ogre=type>=9. && type<=11.;
  bool archer=type>=18. && type<=20., mage=type>=21. && type<=23.;
  bool orc=type>=28. && type<=30., brute=type>=31. && type<=33.;
  bool wyvern=type>=34. && type<=36.;
  if (type>=24. && type<=27. || (type>=12. && type<=14.)) {
    p*=iAnim.y;
    p.yz=rot(iAnim.x)*p.yz; n.yz=rot(iAnim.x)*n.yz;
    p.xy=rot(iAnim.z)*p.xy; n.xy=rot(iAnim.z)*n.xy;
  } else if (wyvern) {
    bool wyvDead=type==35.;
    float wyvSt=floor(iBody.w+0.1);
    bool wyvGround=action!=2. && wyvSt==3.;
    bool wyvTele=action!=2. && wyvSt==1.;
    bool wyvDive=action!=2. && wyvSt==2.;
    float flapAmp=wyvDead ? 0. : wyvDive ? 0.14 : wyvGround ? 0.11 : wyvTele ? 0.72 : 0.62;
    float flapBias=wyvDead ? -0.35 : wyvDive ? 0.42 : wyvGround ? -0.68 : 0.12;
    float wInner=sin(wave)*flapAmp+flapBias;
    float wOuter=sin(wave-0.72)*flapAmp*0.85;
    float buffetWind=skill==11. ? smoothstep(0.,.42,age)*(1.-smoothstep(.45,.66,age)) : 0.;
    float buffetSlam=skill==11. ? smoothstep(.42,.60,age)*(1.-smoothstep(.68,1.04,age)) : 0.;
    float tailWhip=skill==12. ? sin(clamp(age/1.0,0.,1.)*6.283185)*smoothstep(0.,.18,age)*(1.-smoothstep(.76,1.02,age)) : 0.;
    if (part==3. || part==4. || part==7. || part==8.) {
      float side=(part==3. || part==7.) ? -1. : 1.;
      float innerA=wInner+buffetWind*0.72-buffetSlam*0.95;
      float outerA=wOuter+buffetWind*0.25-buffetSlam*0.42;
      if (part==7. || part==8.) {
        vec2 tipPiv=vec2(side*2.75,2.45);
        mat2 oRot=rot(side*outerA);
        p.xy=tipPiv+oRot*(p.xy-tipPiv); n.xy=oRot*n.xy;
      }
      vec2 shPiv=vec2(side*0.78,2.30);
      mat2 iRot=rot(side*innerA);
      p.xy=shPiv+iRot*(p.xy-shPiv); n.xy=iRot*n.xy;
      if (buffetSlam>0.01) {
        mat2 fwd=rot(side*buffetSlam*0.48);
        p.xz=vec2(side*0.78,0.45)+fwd*(p.xz-vec2(side*0.78,0.45)); n.xz=fwd*n.xz;
      } else if (wyvDive) {
        mat2 sweep=rot(-side*0.38);
        p.xz=vec2(side*0.78,0.45)+sweep*(p.xz-vec2(side*0.78,0.45)); n.xz=sweep*n.xz;
      }
    } else if (part==5. || part==9.) {
      float tWave=sin(wave*0.85)*0.16;
      if (part==9.) {
        vec2 tipJ=vec2(0.,-2.65);
        mat2 tR2=rot(tWave*1.6+tailWhip*0.95);
        p.xz=tipJ+tR2*(p.xz-tipJ); n.xz=tR2*n.xz;
      }
      vec2 baseJ=vec2(0.,-1.15);
      mat2 tR1=rot(tWave+tailWhip*0.88);
      p.xz=baseJ+tR1*(p.xz-baseJ); n.xz=tR1*n.xz;
    } else if (part==1. || part==2.) {
      float side=part==1. ? -1. : 1.;
      float legA=(wyvGround && !wyvDead) ? sin(wave*1.1)*gait*side*0.52 : (wyvDead ? 0. : -0.92);
      mat2 lR=rot(legA);
      p.yz=vec2(1.42,-0.32)+lR*(p.yz-vec2(1.42,-0.32)); n.yz=lR*n.yz;
    } else if (part==6.) {
      float hNod=sin(wave*0.5)*0.08+(wyvTele ? -0.22 : 0.)+(buffetSlam*0.18);
      mat2 hR=rot(hNod);
      p.yz=vec2(2.38,1.25)+hR*(p.yz-vec2(2.38,1.25)); n.yz=hR*n.yz;
    }
    if (iBody.z<.5 && !wyvGround) {
      vec3 cp=vec3(0.,${BODY_CENTER[WYVERN]},0.);
      p-=cp;
      mat2 fp=rot(iStyle.y), fb=rot(iStyle.z);
      p.yz=fp*p.yz; n.yz=fp*n.yz;
      p.xy=fb*p.xy; n.xy=fb*n.xy;
      p+=cp;
    }
    p.y+=wyvGround ? abs(sin(wave))*gait*0.08 : sin(wave)*0.12;
  } else if (golem || ogre || brute) {
    bool risen=type==11. || type==17. || type==33.;
    float walk=action==2. ? 0. : sin(wave)*gait;
    vec3 lean=bossLean(golem || brute,skill,age,walk,risen);
    if (part==1. || part==2. || lowLeg(part)) {
      float tuck=skill==3. ? smoothstep(.55,.79,age)*(1.-smoothstep(1.10,1.38,age)) : 0.;
      float hipY=golem ? 1.92 : brute ? 1.58 : 1.73;
      float kneeY=golem ? 1.01 : brute ? .82 : .91;
      bendLeg(p,n,part,hipY,kneeY,walk+tuck*.46,max(0.,lean.z)+tuck*.65);
    } else if (brute && (part==3. || part==12.)) {
      float up=skill==9. ? smoothstep(0.,.68,age) : 0.;
      float down=skill==9. ? smoothstep(.72,.88,age) : 0.;
      float rest=skill==9. ? smoothstep(.96,1.56,age) : 0.;
      float shoulder=mix(mix(-walk*.34-.18,-2.85,up),-.65,down);
      shoulder=mix(shoulder,-.18,rest);
      float elbow=mix(mix(shoulder-.26-abs(walk)*.16,-2.72,up),-.52,down);
      elbow=mix(elbow,shoulder-.26,rest);
      if (part==12.) {
        mat2 bend=rot(elbow-shoulder);
        p.yz=vec2(2.42,0.)+bend*(p.yz-vec2(2.42,0.)); n.yz=bend*n.yz;
      }
      mat2 arm=rot(shoulder);
      p.yz=vec2(3.38,0.)+arm*(p.yz-vec2(3.38,0.)); n.yz=arm*n.yz;
      mat2 sYaw=rot(lean.x*.22+walk*.11);
      p.xz=vec2(1.26,0.)+sYaw*(p.xz-vec2(1.26,0.)); n.xz=sYaw*n.xz;
    } else if (brute && part>=6.) {
      float wind=0., hit=0., rest=0.;
      if (skill==9.) {
        wind=smoothstep(0.,.68,age); hit=smoothstep(.72,.88,age); rest=smoothstep(.96,1.56,age);
      } else if (skill==10.) {
        wind=smoothstep(0.,.46,age); hit=smoothstep(.48,.64,age); rest=smoothstep(.72,1.16,age);
      }
      float clob=skill==10. ? 1. : 0.;
      float upper=mix(mix(-.20-walk*.28,mix(-2.92,-1.35,clob),wind),mix(-.58,-1.18,clob),hit);
      float fore=mix(mix(-.62-walk*.15,mix(-2.78,-1.55,clob),wind),mix(-1.12,-1.48,clob),hit);
      upper=mix(upper,-.20,rest); fore=mix(fore,-.62,rest);
      vec2 shoulder=vec2(3.38,0.), elbow=shoulder+rot(upper)*vec2(-.96,0.);
      vec2 grip=elbow+rot(fore)*vec2(-.88,0.);
      float maulAngle=mix(mix(-1.05-walk*.12,mix(-3.55,-1.45,clob),wind),mix(-1.55,-1.32,clob),hit);
      maulAngle=mix(maulAngle,-1.05,rest);
      float limb=part==6. ? upper : part==7. || part==8. ? fore : maulAngle;
      vec2 joint=part==6. ? shoulder : part==7. ? elbow : grip;
      p.x+=-1.26;
      p.yz=joint+rot(limb)*p.yz; n.yz=rot(limb)*n.yz;
      if (skill==10.) {
        float swing=mix(mix(0.,-.58,wind),.62,hit)*(1.-rest);
        p.xz=vec2(-1.26,0.)+rot(swing)*(p.xz-vec2(-1.26,0.)); n.xz=rot(swing)*n.xz;
      }
    } else if (golem && part>=6.) {
      bool throwing=skill==5.;
      float up=skill==4. ? smoothstep(0.,.72,age) : throwing ? smoothstep(0.,.67,age) : 0.;
      float down=skill==4. ? smoothstep(.76,.96,age) : throwing ? smoothstep(.77,.98,age) : 0.;
      float recovery=skill==4. ? smoothstep(1.04,1.61,age) : throwing ? smoothstep(.97,1.36,age) : 0.;
      if (part==15.) {
        if (!throwing || age>=${SKILL_CONTACT[THROW]}) { gl_Position=vec4(2.,2.,2.,1.); return; }
        p+=vec3(0.,mix(2.35,5.53,up),mix(1.35,1.28,up));
      } else {
        float side=part>=10. ? 1. : -1.;
        float limbPart=part>=10. ? part-4. : part;
        float upper=mix(mix(-.18+walk*.31*side,throwing ? -2.43 : -2.97,up),
          throwing ? -1.63 : -.76,down);
        float fore=mix(mix(-.34+walk*.19*side,throwing ? -2.61 : -2.82,up),
          throwing ? -1.91 : -.55,down);
        upper=mix(upper,-.18,recovery); fore=mix(fore,-.34,recovery);
        vec2 shoulder=vec2(3.74,0.), elbow=shoulder+rot(upper)*vec2(-1.15,0.);
        vec2 grip=elbow+rot(fore)*vec2(-1.04,0.);
        float gather=throwing ? .55*(1.-down)*(1.-recovery) : 0.;
        p.x+=side*(1.28-gather*(limbPart==6. ? .21 : limbPart==7. ? .58 : 1.));
        p.yz=(limbPart==6. ? shoulder : limbPart==7. ? elbow : grip)+rot(limbPart==6. ? upper : fore)*p.yz;
        n.yz=rot(limbPart==6. ? upper : fore)*n.yz;
      }
    } else if (ogre && (part==3. || part==12.)) {
      float shoulder=-walk*.39-.20+lean.x*.48-lean.y*.55-(skill==3. ? .41*sin(clamp((age-.54)/.85,0.,1.)*3.14159) : 0.);
      float elbow=shoulder-.28-abs(walk)*.19;
      if (part==12.) {
        mat2 bend=rot(elbow-shoulder);
        p.yz=vec2(2.66,0.)+bend*(p.yz-vec2(2.66,0.)); n.yz=bend*n.yz;
      }
      mat2 arm=rot(shoulder);
      p.yz=vec2(3.44,0.)+arm*(p.yz-vec2(3.44,0.)); n.yz=arm*n.yz;
      mat2 shoulderYaw=rot(lean.x*.26+walk*.13);
      p.xz=vec2(.96,0.)+shoulderYaw*(p.xz-vec2(.96,0.)); n.xz=shoulderYaw*n.xz;
    } else if (ogre && part>=6.) {
      float wind=0., hit=0., rest=0.;
      if (skill==1.) {
        wind=smoothstep(0.,.53,age); hit=smoothstep(.53,${SLAM_WINDUP},age); rest=smoothstep(.79,1.25,age);
      } else if (skill==2.) {
        wind=smoothstep(0.,.53,age); hit=smoothstep(.54,.76,age); rest=smoothstep(.84,1.23,age);
      } else if (skill==3.) {
        wind=smoothstep(.26,.70,age); hit=smoothstep(1.23,${SKILL_CONTACT[LEAP]},age); rest=smoothstep(1.46,1.84,age);
      }
      float sweeping=skill==2. ? 1. : 0.;
      float upper=mix(mix(-.21-walk*.32,mix(-2.49,-1.20,sweeping),wind),mix(-.63,-1.50,sweeping),hit);
      float fore=mix(mix(-.78-walk*.18,mix(-2.37,-1.65,sweeping),wind),mix(-1.34,-1.53,sweeping),hit);
      upper=mix(upper,-.21,rest); fore=mix(fore,-.78,rest);
      vec2 shoulder=vec2(3.44,0.), elbow=shoulder+rot(upper)*vec2(-.84,0.);
      vec2 grip=elbow+rot(fore)*vec2(-.80,0.);
      vec2 aim=vec2(lean.z+gait-(skill==3. ? .35 : 0.),${OGRE_CLUB_Z})-grip;
      float target=skill==2. ? -1.57 : atan(-aim.y,-aim.x);
      float clubAngle=mix(mix(-1.19-walk*.14,mix(-3.66,-1.50,sweeping),wind),target,hit);
      clubAngle=mix(clubAngle,-1.19,rest);
      float limb=part==6. ? upper : part==7. || part==8. ? fore : clubAngle;
      vec2 joint=part==6. ? shoulder : part==7. ? elbow : grip;
      if (part==9. && skill==1.) p.y*=mix(1.,clamp(length(aim)/2.57,.7,1.38),hit*(1.-rest));
      p.x+=${OGRE_CLUB_X};
      p.yz=joint+rot(limb)*p.yz; n.yz=rot(limb)*n.yz;
      if (skill==2.) {
        float direction=risen ? -1. : 1.;
        float swing=direction*mix(mix(0.,-.64,wind),.67,hit)*(1.-rest);
        p.xz=vec2(${OGRE_CLUB_X},0.)+rot(swing)*(p.xz-vec2(${OGRE_CLUB_X},0.)); n.xz=rot(swing)*n.xz;
      }
    }
    float upper=smoothstep(1.65,2.57,p.y);
    if (part>=3. && !lowLeg(part)) upper=1.;
    leanBoss(p,n,lean,upper);
  } else if (orc) {
    float stompLift=skill==8. ? smoothstep(0.,.34,age)*(1.-smoothstep(.36,.48,age)) : 0.;
    float stompDrop=skill==8. ? smoothstep(.36,.48,age)*(1.-smoothstep(.54,.84,age)) : 0.;
    float chop=(action==2. && skill==0.) ? smoothstep(0.,.22,age)*(1.-smoothstep(.26,.54,age)) : 0.;
    float chopBack=(action==2. && skill==0.) ? sin(clamp(age/.24,0.,1.)*3.14159) : 0.;
    if (part==1. || part==2.) {
      float side=part==1. ? 1. : -1.;
      float bend=sin(wave)*gait*side*.58;
      if (part==2. && skill==8.) bend-=stompLift*1.15-stompDrop*.35;
      mat2 leg=rot(bend);
      p.yz=vec2(.92,0.)+leg*(p.yz-vec2(.92,0.)); n.yz=leg*n.yz;
    } else if (part==3. || part==4.) {
      float side=part==3. ? -1. : 1.;
      float bend=sin(wave)*gait*side*.42;
      if (part==4.) bend+=.92*chopBack-1.55*chop;
      if (skill==8.) bend-=.45*stompLift;
      mat2 arm=rot(bend);
      p.yz=vec2(1.55,0.)+arm*(p.yz-vec2(1.55,0.)); n.yz=arm*n.yz;
    }
    p.y+=abs(sin(wave))*gait*.055-stompDrop*.24;
    p.z+=chop*.16;
  } else if (archer || mage) {
    float aim=skill>0. ? smoothstep(.02,.39,age)*(1.-smoothstep(mage ? .58 : .54,.86,age)) : 0.;
    float gaitWave=sin(wave)*gait;
    if (part==1. || part==2.) {
      mat2 step=rot(gaitWave*(part==1. ? -.66 : .66));
      p.yz=vec2(.93,0.)+step*(p.yz-vec2(.93,0.)); n.yz=step*n.yz;
    } else if (archer && part>=3. && part<=7.) {
      if (part==4.) {
        mat2 step=rot(gaitWave*.21*(1.-aim));
        p.yz=vec2(1.45,0.)+step*(p.yz-vec2(1.45,0.)); n.yz=step*n.yz;
        p+=vec3(.70,.135,-.08)*aim*(1.-smoothstep(1.15,1.49,aPos.y));
      } else {
        if (part==6.) p.z-=aim*.42*(1.-smoothstep(.0,.54,abs(p.y-1.10)));
        mat2 bow=rot(-gaitWave*.21-aim*.95);
        p.yz=vec2(1.46,0.)+bow*(p.yz-vec2(1.46,0.)); n.yz=bow*n.yz;
      }
    } else if (mage && part>=3.) {
      if (part==4. || part==7.) {
        mat2 staffLift=rot(gaitWave*.17-aim*.45);
        p.yz=vec2(1.43,0.)+staffLift*(p.yz-vec2(1.43,0.)); n.yz=staffLift*n.yz;
        p.yz+=vec2(.10,.35)*aim*smoothstep(.46,.57,age);
      } else if (part==3.) {
        mat2 arm=rot(-gaitWave*.20-aim*.60);
        p.yz=vec2(1.43,0.)+arm*(p.yz-vec2(1.43,0.)); n.yz=arm*n.yz;
      }
    }
    p.y+=abs(gaitWave)*.058;
  } else if (type<3.5) {
    float lunge=action==2. ? pow(sin(clamp(age/.48,0.,1.)*3.14159),2.) : 0.;
    if (part>=1. && part<=4.) {
      float pair=part==1. || part==4. ? 1. : -1.;
      vec2 pivot=vec2(part<3. ? .72 : .73,part<3. ? .44 : -.53);
      mat2 leg=rot(sin(wave)*gait*.66*pair+lunge*(part<3. ? .7 : -.34));
      p.yz=pivot+leg*(p.yz-pivot); n.yz=leg*n.yz;
    } else if (part==5.) {
      mat2 tail=rot(sin(wave*.64+.8)*(.17+gait*.23));
      p.xz=vec2(0,-.68)+tail*(p.xz-vec2(0,-.68)); n.xz=tail*n.xz;
    } else if (part==6.) {
      mat2 head=rot(-lunge*.31+sin(wave)*gait*.05);
      p.yz=vec2(.94,.43)+head*(p.yz-vec2(.94,.43)); n.yz=head*n.yz;
    }
    p.y+=abs(sin(wave))*gait*.071+lunge*.12;
    p.z+=lunge*.24;
  } else if (type>=6.) {
    float stab=action==2. ? smoothstep(0.,.14,age)*(1.-smoothstep(.15,.32,age)) : 0.;
    float pull=action==2. ? sin(clamp(age/.14,0.,1.)*3.14159) : 0.;
    if (part>=1. && part<=4.) {
      float side=part==1. || part==4. ? 1. : -1.;
      vec2 pivot=part<3. ? vec2(.64,-.05) : vec2(1.04,.042);
      float bend=sin(wave*1.19)*gait*side*(part<3. ? .69 : .47);
      if (part==4.) bend+=.74*pull-1.28*stab;
      mat2 limb=rot(bend);
      p.yz=pivot+limb*(p.yz-pivot); n.yz=limb*n.yz;
    }
    float torso=part>=3. ? 1. : part>=1. ? 0. : smoothstep(.49,1.03,aPos.y);
    mat2 hunch=rot((.12+.17*gait+.23*stab)*torso);
    vec2 waist=vec2(.58,0.);
    p.yz=waist+hunch*(p.yz-waist); n.yz=hunch*n.yz;
    p.y+=abs(sin(wave*1.19))*gait*.052;
    p.z+=stab*.13;
  } else if (type==5. && part>=6.) {
    vec2 joint=part==6. ? vec2(${SHOULDER_Y},${SHOULDER_Z}) : part==7. ? uHeroJoints.xy : uHeroJoints.zw;
    float angle=part==6. ? uHeroArm.x : part==7. ? uHeroArm.y : uHeroArm.z;
    mat2 limb=rot(angle);
    p.x+=${SHOULDER_X}; p.yz=joint+limb*p.yz; n.yz=limb*n.yz;
    p.y+=abs(sin(wave))*gait*.052;
  } else {
    if (type==5. && uFirstPerson) {
      gl_Position=vec4(2.,2.,2.,1.);
      return;
    }
    float swing=action==2. ? sin(clamp(age/.48,0.,1.)*3.14159) : 0.;
    if (part>=1. && part<=4.) {
      float side=part==1. || part==4. ? 1. : -1.;
      vec2 pivot=vec2(part<3. ? .84 : 1.47,0);
      float bend=sin(wave)*gait*side*(part<3. ? .62 : .39);
      if (part==4.) bend-=swing*1.72;
      mat2 limb=rot(bend);
      p.yz=pivot+limb*(p.yz-pivot); n.yz=limb*n.yz;
    }
    if (type==5. && part==5.) {
      p.z-=max(0.,1.27-p.y)*(.08+.20*gait+.07*sin(wave));
    }
    p.y+=abs(sin(wave))*gait*.052;
  }
  float pivot=wyvern ? ${BODY_CENTER[WYVERN]} : golem ? ${BODY_CENTER[GOLEM]} : brute ? ${BODY_CENTER[BRUTE]} : ogre ? ${BODY_CENTER[OGRE]} :
    orc ? ${BODY_CENTER[ORC]} : archer ? ${BODY_CENTER[ARCHER]} : mage ? ${BODY_CENTER[MAGE]} :
    type>=6. ? ${BODY_CENTER[GOBLIN]} : type==4. ? ${BODY_CENTER[SKELETON]} : ${BODY_CENTER[WOLF]};
  placeActor(p,n,pivot,iPose,iStyle,iBody);
  vPos=p; vNormal=n;
  vStyle=vec3(type,aPart.y,action==4. ? 1.-clamp(age/.6,0.,1.) : 0.);
  gl_Position=uVP*vec4(vPos,1);
}`;

const buildActorFS = () => `
in vec3 vPos,vNormal;
flat in vec3 vStyle;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  float type=vStyle.x, m=vStyle.y;
  vec3 n=normalize(vNormal), eye=normalize(uEye-vPos);
  float rim=pow(1.-max(0.,dot(n,eye)),2.6);
  vec3 base=vec3(0.35);
  vec3 emissive=vec3(0.0);
  float metallic=0.0;
  float rough=0.72;
  bool risen=false;
  if(type>=34. && type<=36.) {
    risen=type==36.; bool dead=type==35.;
    vec3 edge=mix(vec3(.50,.22,1.),vec3(.18,.86,.98),smoothstep(-.60,.65,n.x+.4*n.z));
    vec3 raw=m<.5 ? vec3(.22,.19,.20) : m<1.5 ? vec3(.42,.15,.14) :
      m<2.5 ? vec3(.34,.25,.20) : m<3.5 ? vec3(.14,.11,.12) :
      m<4.5 ? vec3(1.,.48,.12) : vec3(.38,.14,.11);
    rough = m>=4.5 ? 0.76 : 0.48;
    if (risen) {
      base=mix(vec3(.095,.075,.165),raw,.22);
      emissive=toLinear(edge)*(0.09+rim*(1.15+0.42*vStyle.z));
      if (m>=4. && m<4.5) { base=vec3(.08); emissive=toLinear(vec3(.34,.92,1.))*1.8+toLinear(edge)*.5; }
      if (m>=4.5) emissive+=toLinear(edge)*(.28+.55*rim);
    } else {
      base=raw*(dead ? .64 : 1.);
      emissive=toLinear(vec3(.18,.06,.02))*rim*0.6;
      if (m>=4. && m<4.5) emissive=dead ? vec3(0.0) : toLinear(vec3(1.,.56,.16))*1.9;
    }
  } else if(type>=24. && type<=27.) {
    risen=type==25. || type==27.;
    vec3 energy=risen ? vec3(.30,.78,1.) : vec3(1.,.55,.23);
    base=type>=26. ? mix(vec3(.25,.197,.167),vec3(.49,.36,.27),m*.72) : vec3(.34,.19,.11);
    if (m>=1. && type<26.) emissive=toLinear(energy)*1.6;
    if (risen) { base=mix(base,vec3(.08,.07,.15),.65); emissive+=toLinear(energy)*(.25+rim*.95); }
  } else if(type>=28. && type<=30.) {
    risen=type==30.; bool dead=type==29.;
    vec3 edge=mix(vec3(.48,.29,.98),vec3(.18,.76,.88),smoothstep(-.60,.65,n.x+.4*n.z));
    vec3 raw=m<.5 ? vec3(.24,.34,.18) : m<1.5 ? vec3(.32,.40,.22) :
      m<2.5 ? vec3(.28,.19,.13) : m<3.5 ? vec3(.19,.17,.16) :
      m<4.5 ? vec3(.95,.54,.19) : m<5.5 ? vec3(.58,.62,.64) : vec3(.34,.22,.13);
    if (m>=5. && m<5.5) { metallic=0.68; rough=0.34; }
    if (risen) {
      base=mix(vec3(.095,.082,.15),raw,.22);
      emissive=toLinear(edge)*(0.08+rim*(0.98+0.36*vStyle.z));
      if (m>=4. && m<4.5) emissive=toLinear(vec3(.34,.85,1.))*1.6+toLinear(edge)*.35;
      if (m>=5. && m<5.5) emissive+=toLinear(edge)*(.22+.55*rim);
    } else {
      base=raw*(dead ? .69 : 1.);
      if (m>=4. && m<4.5 && !dead) emissive=toLinear(vec3(.98,.54,.18))*1.2;
    }
  } else if(type>=31. && type<=33.) {
    risen=type==33.; bool dead=type==32.;
    vec3 edge=mix(vec3(.50,.26,1.),vec3(.16,.76,.90),smoothstep(-.60,.68,n.x+.35*n.z));
    vec3 raw=m<.5 ? vec3(.38,.24,.20) : m<1.5 ? vec3(.49,.34,.26) :
      m<2.5 ? vec3(.24,.15,.11) : m<3.5 ? vec3(.18,.16,.15) :
      m<4.5 ? vec3(1.,.44,.16) : m<5.5 ? vec3(.36,.33,.30) : vec3(.31,.21,.13);
    rough=0.62;
    if (risen) {
      base=mix(vec3(.09,.078,.148),raw,.19);
      emissive=toLinear(edge)*(0.08+rim*(1.05+0.42*vStyle.z));
      if (m>=4. && m<4.5) emissive=toLinear(vec3(.34,.86,1.))*1.7+toLinear(edge)*.4;
      if (m>=6.) emissive=toLinear(vec3(.18,.38,.58))*1.1+toLinear(edge)*.5;
    } else {
      base=raw*(dead ? .66 : 1.);
      if (m>=4. && m<4.5 && !dead) emissive=toLinear(vec3(1.,.44,.16))*1.5;
    }
  } else if(type>=15. && type<=23.) {
    bool golem=type<=17., archer=type>=18. && type<=20.;
    risen=type==17. || type==20. || type==23.; bool dead=type==16. || type==19. || type==22.;
    vec3 edge=mix(vec3(.49,.28,.98),vec3(.16,.75,.88),smoothstep(-.60,.65,n.x+.4*n.z));
    vec3 glow=risen ? vec3(.35,.82,1.)+edge*.2 :
      golem ? vec3(1.0,.48,.09) : archer ? vec3(.83,.67,.34) : vec3(.98,.24,.075);
    vec3 stone=m<.5 ? vec3(.29,.251,.224) : m<1.5 ? vec3(.46,.393,.312) : vec3(.19,.186,.175);
    vec3 cloth=archer ? vec3(.22,.32,.213) : vec3(.33,.139,.231);
    vec3 raw=golem ? stone : m<.5 ? cloth : m<1.5 ? cloth*.62 :
      m<2.5 ? vec3(.49,.34,.234) : vec3(.43,.276,.144);
    rough=golem ? 0.56 : 0.76;
    if (risen) {
      base=mix(vec3(.092,.08,.145),raw,.18);
      emissive=toLinear(edge)*(0.075+rim*(1.02+0.40*vStyle.z));
    } else base=raw*(dead ? .64 : 1.);
    if(m>=4. && !dead) emissive=toLinear(glow)*(m>4.5 ? 1.15 : 1.75);
  } else if(type>=12.) {
    base=(type==12. ? vec3(.24,.156,.117) : type==13. ? vec3(.36,.314,.278) : vec3(.68,.58,.41))*(.77+.23*m);
  } else if(type>=9.) {
    vec3 edge=mix(vec3(.50,.26,1.),vec3(.13,.70,.84),smoothstep(-.65,.70,n.x+.35*n.z));
    if (type==11.) {
      risen=true;
      base=m<1. ? vec3(.095,.08,.14) : m<2. ? vec3(.21,.18,.28) :
        m<3. ? vec3(.12,.12,.19) : m<4. ? vec3(.09,.07,.13) : vec3(.12,.11,.17);
      emissive=toLinear(edge)*(rim*(1.05+0.40*vStyle.z)+0.06);
      if (m==4.) emissive=toLinear(vec3(.33,.83,1.))*1.8+toLinear(edge)*.35;
      if (m==6.) emissive=toLinear(vec3(.18,.34,.57))*1.0+toLinear(edge)*.55;
    } else {
      base=(m<1. ? vec3(.33,.254,.217) : m<2. ? vec3(.61,.49,.358) :
        m<3. ? vec3(.34,.218,.155) : m<4. ? vec3(.246,.166,.123) : vec3(.34,.289,.242))*(type==10. ? .74 : 1.);
      if (m==4. && type==9.) emissive=toLinear(vec3(.94,.40,.18))*1.5;
      if (m==6.) base=type==9. ? vec3(.58,.20,.098) : vec3(.27,.14,.099);
    }
  } else if(type<3.5) {
    if(type==3.) {
      risen=true;
      base=mix(vec3(.105,.118,.175),vec3(.165,.178,.245),m<.5 ? .74 : m<1.5 ? .13 : .92);
      if(m>2.5 && m<3.5) base=vec3(.085,.092,.135);
      vec3 edge=mix(vec3(.49,.32,1.),vec3(.22,.70,.78),smoothstep(-.5,.65,n.x+.4*n.z));
      emissive=toLinear(edge)*(rim*(0.88+0.36*vStyle.z)+0.075);
      if(m>3.5) emissive=toLinear(vec3(.34,.78,.86))*1.6+toLinear(edge)*.35;
    } else {
      base=(m<.5 ? vec3(.405,.331,.265) : m<1.5 ? vec3(.324,.270,.232) : m<2.5 ? vec3(.57,.48,.358) : vec3(.158,.115,.105))*((type==2.) ? .71 : 1.);
      if(m>3.5 && type==1.) emissive=toLinear(vec3(1.,.65,.184))*1.5;
    }
  } else if(type==4.) {
    base=m<.5 ? vec3(.73,.69,.57) : m<1.5 ? vec3(.26,.31,.29) : m<2.5 ? vec3(.32,.43,.43) : m<3.5 ? vec3(.14,.16,.16) : vec3(.52,.83,.75);
    if (m>=1.5 && m<2.5) { metallic=0.58; rough=0.35; }
    emissive=toLinear(vec3(.14,.25,.21))*rim*0.45;
    if (m>=3.5) emissive=toLinear(vec3(.52,.88,.80))*1.2;
  } else if(type>=6.) {
    vec3 edge=mix(vec3(.49,.32,1.),vec3(.22,.70,.78),smoothstep(-.5,.65,n.x+.4*n.z));
    if(type==8.) {
      risen=true;
      base=m<1.5 ? vec3(.17,.19,.18) : m<2.5 ? vec3(.13,.125,.165) : vec3(.095,.09,.135);
      emissive=toLinear(edge)*(rim*(0.92+0.38*vStyle.z)+0.07);
      if(m==4.) emissive=toLinear(vec3(.43,.84,.92))*1.6;
      if(m==5.) { metallic=0.65; rough=0.34; emissive+=toLinear(edge)*(.22+.65*rim); }
    } else {
      base=(m<.5 ? vec3(.349,.431,.231) : m<1.5 ? vec3(.435,.514,.29)
        : m<2.5 ? vec3(.304,.204,.146) : m<3.5 ? vec3(.17,.131,.11)
        : m<4.5 ? vec3(.87,.65,.25) : m<5.5 ? vec3(.63,.66,.67) : vec3(.41,.31,.21))*(type==7. ? .79 : 1.);
      if (m>=4.5 && m<5.5) { metallic=0.65; rough=0.36; }
      if (m>=3.5 && m<4.5 && type==6.) emissive=toLinear(vec3(.92,.68,.24))*1.1;
    }
  } else {
    base=m<.5 ? vec3(.18,.11,.16) : m<1.5 ? vec3(.28,.17,.22) : m<2.5 ? vec3(.57,.39,.26) : m<3.5 ? vec3(.12,.085,.13) : m<4.5 ? vec3(.55,.48,.94) : vec3(.59,.42,.37);
    emissive=toLinear(vec3(.38,.24,.50))*rim*0.55;
    if (m>=3.5 && m<4.5) emissive=toLinear(vec3(.58,.48,1.))*1.5;
  }
  vec3 albedoLin = toLinear(base);
  float wetExp = uWeatherParams.x * (0.45 + 0.55 * clamp(n.y * 0.6 + 0.4, 0.0, 1.0));
  albedoLin *= mix(1.0, 0.68, wetExp * 0.65);
  rough = mix(rough, 0.16, wetExp * 0.78);
  vec3 lit = pbrLight(albedoLin, n, eye, rough, metallic, 0.92, vPos);
  if (risen) lit += vec3(0.015, 0.013, 0.032);
  outColor = vec4(finalizeColor(lit + emissive, vPos), 1);
}`;

const groundVS = `
layout(location=0) in vec2 aCorner;
layout(location=3) in vec4 iPose;
layout(location=4) in vec4 iAnim;
layout(location=5) in vec4 iStyle;
uniform mat4 uVP;
out vec2 vUV;
out vec3 vPos;
flat out vec4 vFx;
${groundGLSL}
void main() {
  float c=cos(iPose.w),s=sin(iPose.w);
  vec2 offset=iAnim.xy*aCorner;
  vec2 p=iPose.xz+mat2(c,-s,s,c)*offset;
  float surfY=max(groundAt(p),bridgeDeckAt(p));
  if (iStyle.x>=14.) surfY=max(surfY,iStyle.y);
  vPos=vec3(p.x,surfY+iPose.y,p.y);
  vUV=aCorner; vFx=vec4(iAnim.zw,iStyle.x,iAnim.x);
  gl_Position=uVP*vec4(vPos,1);
}`;
const buildGroundFS = () => `
in vec2 vUV;
in vec3 vPos;
flat in vec4 vFx;
uniform float uTime;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  float d=length(vUV), t=vFx.z, age=vFx.y;
  float angular=atan(vUV.y,vUV.x);
  vec3 color=vec3(.085,.061,.071);
  float a=(1.-smoothstep(.1,.98,d))*vFx.x;
  if(t==1.) {
    float wisps=sin(angular*7.-uTime*4.+d*13.)*.5+.5;
    a=max(a,.68*(1.-smoothstep(.09+.08*wisps,.87+.09*wisps,d)));
    float edge=(1.-smoothstep(.045,.19,abs(d-.70-.075*wisps)))*(.12+.16*wisps);
    color=mix(vec3(.056,.046,.080),vec3(.34,.204,.56),edge*2.1);
  } else if(t==2.) {
    float ripple=sin(angular*18.+d*13.-uTime*6.)*.5+.5;
    float edge=d-(.82+ripple*.045);
    float tone=1.-smoothstep(.016,.07,abs(edge));
    float front=1.-smoothstep(.002,.018,abs(edge-.019));
    color=mix(vec3(.095,.064,.159),vec3(.64,.43,.94),front*.9);
    a=(tone*.83+front*.22)*(1.-smoothstep(.60,1.,age));
    a+=.24*(1.-smoothstep(.34,.82,d))*ripple*(1.-age);
  } else if(t==3.) {
    color=mix(vec3(.103,.062,.107),vec3(.53,.17,.33),vFx.y);
  } else if(t==4.) {
    float edge=abs(d-.80);
    a=.94*(1.-smoothstep(.012,.044,edge))+.19*(1.-smoothstep(.04,.14,edge));
    color=mix(vec3(.47,.28,.85),vec3(.69,1.,.97),1.-smoothstep(.008,.043,edge));
  }
  if(t==5. || t==6.) {
    float ripple=sin(angular*17.+uTime*7.)*.021;
    float dust=1.-smoothstep(.009,.13,abs(d-.83-ripple));
    float crest=1.-smoothstep(.004,.037,abs(d-.86));
    color=mix(t==5. ? vec3(.42,.31,.29) : vec3(.51,.36,.26),
      t==5. ? vec3(.83,.69,1.) : vec3(1.,.69,.38),crest*.77);
    a=(dust*.48+crest*.45)*vFx.x*(.68+.32*sin(angular*27.+d*11.+uTime*8.));
  } else if(t==7.) {
    float edge=abs(d-.83);
    float core=1.-smoothstep(.009,.042,edge);
    color=mix(vec3(.56,.065,.026),vec3(1.,.49,.21),core);
    a=(core*.96+(1.-smoothstep(.03,.13,edge))*.26)*vFx.x;
  }
  if(t==8. || t==9.) {
    float angle=atan(vUV.x,vUV.y);
    float direction=t==8. ? -1. : 1.;
    float sweep=mix(-1.49,1.49,clamp(age*1.4+.24,0.,1.));
    float arc=1.-smoothstep(.37,1.52,abs(sweep-angle*direction));
    float edge=abs(d-.83-.018*sin(angle*19.+age*8.));
    float core=1.-smoothstep(.006,.08,edge);
    color=mix(t==8. ? vec3(.57,.32,.19) : vec3(.29,.23,.57),
      t==8. ? vec3(1.,.80,.51) : vec3(.54,.90,1.),core);
    a=arc*max(0.,1.-step(1.53,abs(angle)))*vFx.x*(.76*core+.24*(1.-smoothstep(.03,.16,edge)));
  } else if(t==10.) {
    float edge=abs(d-.83);
    float core=1.-smoothstep(.008,.047,edge);
    color=mix(vec3(.35,.17,.71),vec3(.48,1.,1.),core);
    a=(core*.96+(1.-smoothstep(.03,.13,edge))*.26)*vFx.x;
  } else if(t==11.) {
    float pulse=.76+.24*sin(angular*20.-uTime*2.4);
    float edgeWorld=abs(d-.86)*vFx.w;
    float aa=clamp(fwidth(edgeWorld),.015,.085);
    float line=1.-smoothstep(.045,.045+aa+.045,edgeWorld);
    float halo=1.-smoothstep(.07,.34,edgeWorld);
    color=mix(vec3(.38,.22,.82),vec3(.48,.96,.98),line);
    a=(line*.90*pulse+halo*.16)*vFx.x;
  } else if(t==12. || t==13.) {
    float ripple=sin(angular*14.+d*9.-uTime*6.)*.03;
    float edge=abs(d-.78-ripple);
    float core=1.-smoothstep(.012,.06,edge);
    float haze=1.-smoothstep(.04,.20,edge);
    color=t==12. ? mix(vec3(.49,.36,.24),vec3(.96,.72,.38),core) :
      mix(vec3(.32,.20,.68),vec3(.44,.94,1.),core);
    a=(core*.78+haze*.36)*vFx.x*(1.-smoothstep(.65,1.,age));
  } else if(t==14. || t==15.) {
    bool risen=t==15.;
    float prog=clamp(age,0.,1.);
    float outer=1.-smoothstep(.018,.065,abs(d-.91));
    float lockR=mix(.91,.16,prog);
    float innerRing=1.-smoothstep(.012,.048,abs(d-lockR));
    float fill=(1.-smoothstep(max(.08,prog*.91)-.04,max(.10,prog*.91),d))*(.16+.24*prog);
    float pulse=.84+.16*sin(uTime*12.+angular*8.);
    vec3 rimCol=risen ? vec3(.34,.92,1.) : vec3(1.,.52,.14);
    vec3 fillCol=risen ? vec3(.38,.18,.82) : vec3(.78,.20,.06);
    color=mix(fillCol,rimCol,clamp(outer+innerRing,0.,1.));
    a=(outer*.96+innerRing*.78+fill)*vFx.x*pulse*(1.-smoothstep(.91,1.,d));
  }
  if(a<.005) discard;
  outColor=vec4(color,a*(1.-fogAmount(vPos)*.89));
}`;

const billboardVS = `
layout(location=0) in vec2 aCorner;
layout(location=3) in vec4 iPose;
layout(location=4) in vec4 iAnim;
layout(location=5) in vec4 iStyle;
uniform mat4 uVP;
uniform vec3 uRight,uUp;
out vec2 vUV;
out vec3 vPos;
flat out vec4 vFx;
void main() {
  vUV=aCorner;
  bool upright=iStyle.x>=20.;
  vec3 right=upright ? vec3(cos(iPose.w),0,-sin(iPose.w)) : uRight;
  vec3 up=upright ? vec3(0,1,0) : uUp;
  vPos=iPose.xyz+right*(aCorner.x*iAnim.x)+up*(aCorner.y*iAnim.y);
  vFx=vec4(iAnim.zw,iStyle.xy);
  gl_Position=uVP*vec4(vPos,1);
}`;
const buildPortalFS = () => `
in vec2 vUV;
in vec3 vPos;
flat in vec4 vFx;
uniform float uTime;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  vec2 p=vUV;
  float r=length(p), th=atan(p.x,p.y), spin=uTime*.73+vFx.w;
  float angle=fract(th/6.2831853+1.);
  float distort=.018*sin(th*8.-spin*3.)+.025*sin(th*3.+spin*3.);
  float rim=r-(.715+distort);
  float fine=exp(-abs(rim)*94.);
  float glow=exp(-abs(rim)*18.);
  float corona=exp(-abs(rim)*10.);
  float filament=pow(.5+.5*sin(th*13.+spin*6.+r*11.),2.);
  float haze=noise(p*16.+vec2(spin*.9,-spin*1.2));
  float membrane=(1.-smoothstep(.63,.73,r))*(.46+.24*haze);
  float coil=pow(.5+.5*sin(th*5.+r*21.-spin*5.+haze*4.),5.)*membrane;
  float scale=exp(-abs(r-.866)*104.);
  float progress=1.-smoothstep(vFx.x,vFx.x+.008,angle);
  float marks=step(.78,fract(angle*20.))*exp(-abs(r-.912)*76.);
  float sparks=pow(.5+.5*sin(th*24.-spin*4.),22.)*exp(-abs(r-.79-haze*.11)*80.);
  vec3 color=vec3(.098,.047,.137)*membrane + vec3(.20,.085,.29)*coil;
  color+=vec3(.37,.09,.20)*corona*(.31+filament*.46)+vec3(.63,.21,.46)*glow;
  color+=mix(vec3(.99,.48,.52),vec3(.81,.43,.98),filament)*fine;
  color+=vec3(.91,.53,.57)*(scale*(.18+.83*progress)+marks*.25+sparks*.49);
  color+=vFx.y*(glow+membrane)*vec3(.63,.33,.51);
  float a=clamp(membrane+corona*.42+glow*.34+scale*.8+marks*.26+sparks*.5,0.,.97);
  if(a<.008) discard;
  float fog=fogAmount(vPos);
  vec3 mistSrgb=toSRGB(acesToneMap(mistColor(normalize(vPos-uEye))));
  outColor=vec4(mix(color,mistSrgb,fog*.40),a*(1.-fog*.24));
}`;
const buildSpriteFS = () => `
in vec2 vUV;
in vec3 vPos;
flat in vec4 vFx;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  float r=length(vUV), t=vFx.z;
  float halo=1.-smoothstep(.0,1.,r);
  float core=1.-smoothstep(.04,.36,r);
  vec3 color=mix(vec3(.32,.17,.74),vec3(.66,.83,.98),core);
  float a=(halo*.65+core*.38)*vFx.x;
  if(t==2.) {
    color=mix(vec3(.095,.070,.158),vec3(.51,.34,.67),halo*.58);
    a=halo*halo*vFx.x;
  } else if(t==3.) {
    a=(halo*.45+core*.65)*vFx.x;
    color=mix(vec3(.46,.28,.94),vec3(.89,.93,1.),core);
  } else if(t==4.) {
    float edge=1.-smoothstep(.028,.18,abs(r-.66));
    a=(edge*.67+halo*.25)*vFx.x;
  } else if(t==5.) {
    float edge=1.-smoothstep(.024,.13,abs(r-.68));
    float cross=pow(max(0.,cos(atan(vUV.y,vUV.x)*4.)),10.)*halo;
    a=(edge*.85+cross*.78+core*.95)*vFx.x;
    color=mix(vec3(.51,.27,.97),vec3(.73,1.,1.),max(core,cross));
  }
  if(t==6.) {
    float angle=atan(vUV.y,vUV.x);
    float spikes=pow(.5+.5*cos(angle*7.+vFx.y),9.)*halo;
    color=mix(vec3(.68,.35,.19),vec3(1.,.91,.62),core);
    a=(spikes*.9+core*.82)*vFx.x;
  } else if(t==7.) {
    float angle=atan(vUV.y,vUV.x);
    float ribs=smoothstep(.62,.98,.5+.5*cos(angle*5.+r*8.+vFx.y));
    color=mix(vec3(.21,.09,.43),vec3(.81,.94,1.),core+ribs*.18);
    a=(halo*.67+core*.47+ribs*halo*.42)*vFx.x;
  } else if(t==8.) {
    color=mix(vec3(.08,.037,.13),vec3(.25,.14,.43),halo*.39);
    a=halo*halo*vFx.x;
  }
  if(t==9. || t==10. || t==11.) {
    vec3 tint=t==9. ? vec3(.89,.14,.048) : t==10. ? vec3(.25,.075,.59) : vec3(.06,.24,.34);
    vec3 light=t==9. ? vec3(1.,.82,.43) : vec3(.54,.95,1.);
    float flare=1.-smoothstep(.05,.54,r);
    color=mix(tint,light,core);
    a=(halo*halo*.71+flare*.41+core*.38)*vFx.x;
  }
  if(a<.006) discard;
  outColor=vec4(color,a*(1.-fogAmount(vPos)*.75));
}`;

// Minimal depth-only shadow pass shaders (zero color/discard overhead).
const shadowEmptyFS = `void main() {}`;
const terrainShadowVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec2 aSeam;
layout(location=3) in vec2 iTile;
uniform mat4 uShadowVP;
uniform int uMode;
uniform vec2 uClipCenter;
${groundGLSL}
void main() {
  vec2 lp = uMode == 1 ? (aPos.xz + iTile) : (aPos.xz + uClipCenter);
  float h = baseGround(lp) + farDeltaAt(lp);
  gl_Position = uShadowVP * vec4(lp.x, h, lp.y, 1.0);
}`;
const envShadowVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aUV;
layout(location=3) in float aPart;
layout(location=4) in vec4 iPosScale;
layout(location=5) in vec4 iRotVar;
layout(location=6) in vec4 iTilt;
uniform mat4 uShadowVP;
uniform float uTime;
uniform vec4 uWind;
void main() {
  vec3 p = aPos;
  p.xz *= iPosScale.w;
  p.y *= iRotVar.y;
  if (aPart >= 0.85 && aPart < 2.5) {
    float wStr = 0.45 + uWind.z * 0.85;
    float wSpd = 1.05 + uWind.z * 0.95;
    float sway = max(0., aPos.y - 0.5) * 0.032 * wStr;
    float ph = uTime * wSpd + iRotVar.z * 6.283185;
    float gust = (sin(ph) + 0.38*sin(ph*2.17 + p.z)) * sway;
    float lean = max(0., aPos.y - 0.8) * 0.022 * uWind.z;
    p.x += gust + uWind.x * lean;
    p.z += cos(ph*0.87 + p.x*0.5) * sway * 0.72 + uWind.y * lean;
  }
  float c = cos(iRotVar.x), s = sin(iRotVar.x);
  p.xz = vec2(c*p.x + s*p.z, -s*p.x + c*p.z);
  float fallA = iTilt.z;
  if (fallA > 0.001) {
    vec3 pivot = vec3(0., 0.55, 0.);
    vec3 q = p - pivot;
    vec3 axis = normalize(vec3(-iTilt.y, 0., iTilt.x));
    float cf = cos(fallA), sf = sin(fallA);
    p = q * cf + cross(axis, q) * sf + axis * dot(axis, q) * (1. - cf) + pivot;
  }
  p += iPosScale.xyz;
  gl_Position = uShadowVP * vec4(p, 1.0);
}`;
const bridgeShadowVS = `
layout(location=0) in vec3 aPos;
layout(location=4) in float aSegId;
uniform mat4 uShadowVP;
uniform vec2 uOrigin;
uniform float uBridgeMask[8];
void main() {
  int seg = int(clamp(floor(aSegId + 0.5), 0., 7.));
  if (uBridgeMask[seg] < 0.5) { gl_Position = vec4(2.,2.,2.,1.); return; }
  vec3 p = aPos;
  p.xz -= uOrigin;
  gl_Position = uShadowVP * vec4(p, 1.0);
}`;
const debrisShadowVS = `
layout(location=0) in vec3 aPos;
layout(location=3) in vec4 iPosMat;
layout(location=4) in vec4 iScaleAge;
layout(location=5) in vec4 iRot;
uniform mat4 uShadowVP;
mat2 rot2(float a) { float c=cos(a),s=sin(a); return mat2(c,s,-s,c); }
void main() {
  vec3 p = aPos * (iScaleAge.xyz * iScaleAge.w);
  p.xy = rot2(iRot.z) * p.xy;
  p.yz = rot2(iRot.x) * p.yz;
  p.xz = rot2(iRot.y) * p.xz;
  p += iPosMat.xyz;
  gl_Position = uShadowVP * vec4(p, 1.0);
}`;
const actorShadowVS = actorVS.replace(/uniform mat4 uVP;/, 'uniform mat4 uShadowVP;').replace(/uVP\*vec4\(vPos,1\)/, 'uShadowVP*vec4(vPos,1)');

// Single-draw-call GPU Rain (near diagonal streaks + compact far mist curtains).
const RAIN_NEAR = 1200, RAIN_FAR = 72, RAIN_CAP = RAIN_NEAR + RAIN_FAR;
const rainVS = `
layout(location=0) in vec2 aCorner;
layout(location=1) in vec4 iDrop; // rx, ry, rz, kind (0..1 near, >1 far)
uniform mat4 uVP;
uniform vec3 uEye, uRight;
uniform vec4 uWind;          // dirX, dirZ, strength, time
uniform vec4 uWeatherParams; // wetness, rainIntensity, storminess, exposure
uniform float uTime;
out vec2 vUV;
out float vAlpha;
flat out float vIsFar;
${groundGLSL}
void main() {
  float rain = uWeatherParams.y;
  bool isFar = iDrop.w >= 1.0;
  float fracIdx = isFar ? (iDrop.w - 1.0) : iDrop.w;
  if (rain < 0.01 || fracIdx > rain) { gl_Position = vec4(2.,2.,2.,1.); return; }
  float windSpd = uWind.z;
  vec3 pos;
  float width, height, alpha;
  if (!isFar) {
    float spanXZ = 34.0, spanY = 18.0;
    float fallSpd = 21.0 + windSpd * 3.5;
    float tOff = uTime * fallSpd;
    vec2 drift = uWind.xy * (uTime * windSpd * 4.2);
    pos.x = mod(iDrop.x + drift.x - uEye.x + spanXZ * 0.5, spanXZ) - spanXZ * 0.5 + uEye.x;
    pos.z = mod(iDrop.z + drift.y - uEye.z + spanXZ * 0.5, spanXZ) - spanXZ * 0.5 + uEye.z;
    pos.y = mod(iDrop.y - tOff - (uEye.y - 5.0), spanY) + (uEye.y - 5.0);
    float d = length(pos - uEye);
    if (d < 1.4 || d > 18.0) { gl_Position = vec4(2.,2.,2.,1.); return; }
    float floorY = max(groundAt(pos.xz), RIVER_WATER_Y);
    if (pos.y < floorY - 0.1) { gl_Position = vec4(2.,2.,2.,1.); return; }
    width = 0.007 + rain * 0.004;
    height = 0.42 + windSpd * 0.18 + rain * 0.16;
    alpha = smoothstep(1.4, 3.6, d) * (1.0 - smoothstep(12.5, 18.0, d)) * (0.18 + 0.18 * rain);
  } else {
    float spanXZ = 88.0;
    float driftX = uWind.x * uTime * (1.8 + windSpd * 2.2);
    float driftZ = uWind.y * uTime * (1.8 + windSpd * 2.2);
    pos.x = mod(iDrop.x + driftX - uEye.x + spanXZ * 0.5, spanXZ) - spanXZ * 0.5 + uEye.x;
    pos.z = mod(iDrop.z + driftZ - uEye.z + spanXZ * 0.5, spanXZ) - spanXZ * 0.5 + uEye.z;
    float floorY = max(uEye.y - 2.0, RIVER_WATER_Y);
    pos.y = floorY + 2.0 + iDrop.y * 0.20;
    float d = length(pos.xz - uEye.xz);
    if (d < 22.0 || d > 48.0) { gl_Position = vec4(2.,2.,2.,1.); return; }
    width = 2.0;
    height = 3.4;
    alpha = smoothstep(22.0, 29.0, d) * (1.0 - smoothstep(37.0, 48.0, d)) * (0.042 + 0.050 * rain);
  }
  vec3 fallDir = normalize(vec3(uWind.x * windSpd * 0.24, -1.0, uWind.y * windSpd * 0.24));
  vec3 side = isFar ? uRight : normalize(cross(uEye - pos, fallDir));
  vec3 world = pos + side * (aCorner.x * width) + fallDir * (aCorner.y * height);
  vUV = aCorner;
  vAlpha = alpha;
  vIsFar = isFar ? 1.0 : 0.0;
  gl_Position = uVP * vec4(world, 1.0);
}`;
const rainFS = `
in vec2 vUV;
in float vAlpha;
flat in float vIsFar;
uniform vec4 uLightning;
uniform vec3 uFogColor;
uniform vec4 uWeatherParams;
out vec4 outColor;
void main() {
  float a;
  if (vIsFar > 0.5) {
    float edge = (1.0 - abs(vUV.x)) * (1.0 - abs(vUV.y));
    float streak = 0.65 + 0.35 * sin(vUV.x * 19.0 + vUV.y * 4.0);
    a = smoothstep(0.0, 0.75, edge) * streak * vAlpha;
  } else {
    float core = 1.0 - smoothstep(0.0, 0.92, abs(vUV.x));
    float taper = 1.0 - smoothstep(0.2, 1.0, abs(vUV.y));
    a = core * taper * vAlpha;
  }
  if (a < 0.004) discard;
  vec3 col = sqrt(clamp(uFogColor * 1.8 + vec3(0.16, 0.20, 0.26), 0.0, 1.0));
  col += vec3(0.45, 0.55, 0.82) * (uLightning.w * 0.55);
  outColor = vec4(col, a);
}`;

const bossBarVS = `
layout(location=0) in vec2 aCorner;
layout(location=3) in vec4 iPose;
layout(location=4) in vec4 iAnim;
layout(location=5) in vec4 iStyle;
layout(location=6) in vec4 iBody;
uniform mat4 uVP;
uniform vec3 uRight,uUp;
out vec2 vUV;
flat out vec2 vVitals;
${rigGLSL}
void main() {
  bool golem=iStyle.x>=15. && iStyle.x<=17.;
  bool brute=iStyle.x>=31. && iStyle.x<=33.;
  bool wyvern=iStyle.x>=34. && iStyle.x<=36.;
  bool risen=iStyle.x==11. || iStyle.x==17. || iStyle.x==33. || iStyle.x==36.;
  float skill=iAnim.z==2. ? floor(iBody.w) : 0.;
  float walk=iAnim.z==2. ? 0. : sin(iAnim.x)*iAnim.y;
  vec3 p=wyvern ? vec3(0.,${BOSS_HEIGHT[WYVERN]},.25) : golem ? vec3(-.07,${BOSS_HEIGHT[GOLEM]},.19) : brute ? vec3(0.,${BOSS_HEIGHT[BRUTE]},.08) : vec3(0.,${BOSS_HEIGHT[OGRE]},-.12);
  vec3 n=vec3(0.,1.,0.);
  if (!wyvern) leanBoss(p,n,bossLean(golem || brute,skill,iAnim.w,walk,risen),1.);
  placeActor(p,n,wyvern ? ${BODY_CENTER[WYVERN]} : golem ? ${BODY_CENTER[GOLEM]} : brute ? ${BODY_CENTER[BRUTE]} : ${BODY_CENTER[OGRE]},iPose,iStyle,iBody);
  p.y+=.52;
  vec4 clip=uVP*vec4(p,1.);
  float scale=clamp(clip.w*.038,1.,1.54);
  p+=scale*(aCorner.x*1.28*uRight+aCorner.y*.135*uUp);
  vUV=aCorner*.5+.5;
  vVitals=vec2(fract(iBody.w)*2.,risen ? 1. : 0.);
  gl_Position=uVP*vec4(p,1.);
}`;
const bossBarFS = `
in vec2 vUV;
flat in vec2 vVitals;
out vec4 outColor;
void main() {
  vec2 p=vUV;
  if (min(p.x,1.-p.x)<.012 && min(p.y,1.-p.y)<.17) discard;
  bool inside=p.x>.024 && p.x<.976 && p.y>.19 && p.y<.81;
  vec3 color=vec3(.086,.053,.069);
  if (inside) {
    color=vec3(.22,.14,.157);
    float fill=1.-smoothstep(vVitals.x-.004,vVitals.x+.004,(p.x-.024)/.952);
    vec3 left=vVitals.y>.5 ? vec3(.43,.25,.91) : vec3(.81,.20,.12);
    vec3 right=vVitals.y>.5 ? vec3(.23,.87,.95) : vec3(1.,.64,.23);
    color=mix(color,mix(left,right,p.x)*(p.y<.42 ? .80 : 1.),fill);
  }
  outColor=vec4(color,.94);
}`;


// Geometry builders run once. Each part uses flat normals and the same attribute layout.
function triangle(mesh,a,b,c,part,material) {
  const ux=b[0]-a[0], uy=b[1]-a[1], uz=b[2]-a[2];
  const vx=c[0]-a[0], vy=c[1]-a[1], vz=c[2]-a[2];
  const nx=uy*vz-uz*vy, ny=uz*vx-ux*vz, nz=ux*vy-uy*vx;
  const inv=1/(Math.hypot(nx,ny,nz)||1);
  for (const p of [a,b,c]) mesh.push(...p,nx*inv,ny*inv,nz*inv,part,material);
}
function quad(mesh,a,b,c,d,part,material) {
  triangle(mesh,a,b,c,part,material);
  triangle(mesh,a,c,d,part,material);
}
function prism(mesh,cx,y0,y1,cz,r0x,r0z,r1x,r1z,part,material,tipX=0,tipZ=0,sides=4) {
  const lower=[],upper=[];
  for (let i=0; i<sides; i++) {
    const angle=(i+.5)*TAU/sides, factor=sides===4 ? Math.SQRT2 : 1;
    const ax=Math.cos(angle)*factor, az=Math.sin(angle)*factor;
    lower.push([cx+ax*r0x,y0,cz+az*r0z]);
    upper.push([cx+ax*r1x+tipX,y1,cz+az*r1z+tipZ]);
  }
  for (let i=0; i<sides; i++) {
    const next=(i+1)%sides;
    quad(mesh,lower[i],upper[i],upper[next],lower[next],part,material);
  }
  for (let i=1; i<sides-1; i++) {
    triangle(mesh,upper[0],upper[i+1],upper[i],part,material);
    triangle(mesh,lower[0],lower[i],lower[i+1],part,material);
  }
}
function box(mesh,cx,cy,cz,w,h,d,part,material) {
  prism(mesh,cx,cy-h*.5,cy+h*.5,cz,w*.5,d*.5,w*.5,d*.5,part,material);
}
function jewel(mesh,cx,cy,cz,w,h,d,part,material) {
  const base=[[cx+w,cy,cz],[cx,cy,cz+d],[cx-w,cy,cz],[cx,cy,cz-d]];
  for (let i=0; i<4; i++) {
    const next=(i+1)%4;
    triangle(mesh,base[i], [cx,cy+h,cz],base[next],part,material);
    triangle(mesh,base[i],base[next],[cx,cy-h,cz],part,material);
  }
}
function makeWolf() {
  const m=[];
  prism(m,0,.43,.94,-.12,.24,.53,.34,.66,0,0,0,.025,6);
  prism(m,0,.40,1.045,.34,.185,.23,.29,.27,0,1,0,-.05,6);
  prism(m,0,.83,1.13,-.18,.32,.57,.235,.48,0,1,0,.11,6);
  prism(m,0,.67,1.30,.53,.17,.21,.25,.27,6,0,0,-.035,6);
  prism(m,0,.805,1.07,.845,.177,.23,.181,.214,6,2,0,-.044);
  box(m,0,.91,1.069,.226,.115,.09,6,3);
  box(m,0,.785,.864,.274,.073,.34,6,1);
  for (const s of [-1,1]) {
    prism(m,s*.156,1.245,1.59,.448,.102,.10,.011,.025,6,1,s*.028,-.079);
    prism(m,s*.165,1.285,1.495,.524,.064,.025,.012,.012,6,3,s*.018,-.057);
    box(m,s*.167,1.111,.718,.102,.084,.068,6,3);
    box(m,s*.174,1.115,.743,.078,.031,.032,6,4);
    for (let fore=0; fore<2; fore++) {
      const part=fore ? (s<0?1:2) : (s<0?3:4), cz=fore?.43:-.52;
      prism(m,s*.225,.285,.79,cz,.091,.095,.154,.174,part,0,0,-.053);
      prism(m,s*.225,.077,.37,cz-.037,.070,.070,.094,.092,part,1,0,.028);
      box(m,s*.225,.069,cz+.032,.17,.135,.245,part,2);
    }
  }
  prism(m,0,.32,.76,-1.005,.103,.23,.152,.29,5,0,0,.20,6);
  prism(m,0,.20,.435,-1.19,.057,.106,.109,.18,5,1,0,.069,6);
  return m;
}
function makeGoblin() {
  const m=[];
  prism(m,0,.48,1.13,-.075,.177,.123,.267,.174,0,2,0,.082,6);
  prism(m,0,.99,1.24,.06,.253,.157,.184,.145,0,2,0,.014,6);
  quad(m,[-.14,.72,.079],[-.07,.73,.096],[.157,1.128,.237],[.086,1.128,.240],0,3);
  box(m,.057,.835,.117,.139,.108,.077,0,6);
  box(m,.064,.859,.161,.103,.022,.016,0,3);
  box(m,0,.62,.065,.348,.084,.092,0,3);
  box(m,-.045,.619,.116,.088,.080,.033,0,6);
  prism(m,0,1.08,1.285,.159,.118,.112,.148,.125,0,0);
  prism(m,0,1.19,1.58,.20,.165,.144,.213,.187,0,0,0,-.042,6);
  box(m,0,1.211,.273,.25,.106,.218,0,0);
  box(m,0,1.218,.374,.143,.025,.012,0,3);
  jewel(m,0,1.348,.388,.092,.105,.112,0,1);
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2, arm=s<0 ? 4 : 3;
    prism(m,s*.185,1.316,1.526,.185,.097,.074,.011,.015,0,1,s*.219,-.068);
    prism(m,s*.225,1.355,1.491,.232,.054,.021,.008,.008,0,0,s*.143,-.039);
    box(m,s*.103,1.399,.336,.129,.069,.076,0,3);
    box(m,s*.109,1.401,.378,.078,.022,.016,0,4);
    box(m,s*.094,1.435,.339,.125,.030,.073,0,0);
    box(m,s*.087,1.241,.379,.033,.048,.021,0,6);
    prism(m,s*.126,.235,.652,-.045,.078,.089,.110,.105,leg,2,0,-.018);
    prism(m,s*.126,.08,.285,-.051,.054,.065,.072,.065,leg,0,0,-.042);
    box(m,s*.129,.063,.015,.154,.126,.223,leg,3);
    prism(m,s*.267,.824,1.141,.037,.095,.104,.124,.115,arm,2,s*.015,-.016,6);
    prism(m,s*.286,.64,.897,.089,.061,.064,.092,.088,arm,0,0,-.058);
    box(m,s*.284,.618,.127,.134,.137,.137,arm,1);
  }
  box(m,-.284,.620,.121,.048,.057,.25,4,6);
  box(m,-.284,.624,.235,.172,.056,.041,4,3);
  box(m,-.344,.643,.155,.04,.055,.101,4,0);
  const rootL=[-.340,.627,.253], rootR=[-.228,.627,.253];
  const edgeL=[-.359,.660,.401], edgeR=[-.218,.660,.401];
  const ridgeRoot=[-.284,.659,.254], ridge=[-.282,.695,.402];
  const undersideRoot=[-.284,.600,.254], underside=[-.282,.630,.402];
  const tip=[-.243,.725,.674];
  quad(m,rootL,edgeL,ridge,ridgeRoot,4,5);
  quad(m,ridgeRoot,ridge,edgeR,rootR,4,5);
  quad(m,rootL,undersideRoot,underside,edgeL,4,5);
  quad(m,undersideRoot,rootR,edgeR,underside,4,5);
  triangle(m,edgeL,tip,ridge,4,5);
  triangle(m,ridge,tip,edgeR,4,5);
  triangle(m,edgeL,underside,tip,4,5);
  triangle(m,underside,edgeR,tip,4,5);
  return m;
}
function makeSkeleton() {
  const m=[];
  prism(m,0,.71,.96,0,.21,.133,.25,.15,0,1,0,0,6);
  box(m,0,1.13,-.05,.115,.45,.16,0,0);
  prism(m,0,1.04,1.44,0,.185,.14,.29,.155,0,1,0,-.02,6);
  for(let i=0; i<3; i++) {
    const height=1.11+i*.105;
    box(m,0,height,.10,.27+i*.058,.052,.124,0,0);
  }
  prism(m,0,1.49,1.95,.013,.146,.14,.196,.179,0,0,0,-.016,6);
  box(m,0,1.555,.14,.25,.121,.101,0,0);
  box(m,0,1.57,.194,.166,.036,.014,0,3);
  box(m,0,1.73,.178,.064,.069,.033,0,3);
  for(const s of [-1,1]) {
    const leg=s<0?1:2, arm=s<0?3:4;
    box(m,s*.094,1.768,.184,.108,.08,.049,0,3);
    box(m,s*.094,1.765,.214,.047,.021,.018,0,4);
    prism(m,s*.145,.235,.876,0,.079,.088,.106,.095,leg,0);
    box(m,s*.145,.14,0,.106,.32,.12,leg,0);
    box(m,s*.145,.058,.068,.17,.117,.237,leg,1);
    prism(m,s*.31,1.32,1.51,0,.126,.133,.102,.111,arm,2);
    box(m,s*.348,1.172,.018,.111,.337,.129,arm,0);
    box(m,s*.357,.969,.041,.142,.17,.157,arm,1);
    if(s>0) {
      box(m,.36,.964,.187,.055,.054,.35,arm,3);
      box(m,.36,.964,.321,.29,.075,.076,arm,2);
      box(m,.36,.964,.611,.103,.054,.54,arm,2);
      triangle(m,[.412,.99,.878],[.311,.99,.878],[.36,.99,1.00],arm,2);
      triangle(m,[.311,.939,.878],[.412,.939,.878],[.36,.939,1.00],arm,2);
    }
  }
  return m;
}
function makeNecromancer() {
  const m=[];
  prism(m,0,.10,.91,-.035,.42,.295,.238,.161,5,0,0,.046,6);
  prism(m,0,.73,1.50,0,.225,.168,.36,.228,0,0,0,-.03,6);
  prism(m,0,.84,.970,0,.274,.206,.263,.202,0,3,0,0,6);
  jewel(m,0,.904,.217,.073,.067,.04,0,2);
  prism(m,0,1.38,1.74,-.02,.375,.262,.222,.204,0,1,0,.014,6);
  prism(m,0,1.61,2.015,.002,.251,.212,.175,.163,0,0,0,-.038,6);
  prism(m,0,2.012,2.172,-.036,.178,.168,.022,.035,0,1,0,-.083,6);
  box(m,0,1.77,.159,.266,.246,.109,0,3);
  for(const s of [-1,1]) {
    const arm=s<0?3:4, leg=s<0?1:2;
    box(m,s*.065,1.774,.217,.066,.018,.02,0,4);
    if (s>0) {
      prism(m,s*.31,.77,1.481,.014,.139,.139,.111,.145,arm,1,s*.017);
      box(m,s*.326,.807,.078,.139,.171,.172,arm,3);
    }
    box(m,s*.174,.216,.033,.169,.402,.18,leg,3);
    box(m,s*.174,.071,.098,.204,.137,.273,leg,3);
  }
  prism(m,0,.14,1.53,-.205,.449,.097,.285,.091,5,1,0,.073,6);
  prism(m,0,-UPPER_ARM-.072,.043,0,.105,.108,.141,.136,6,1,0,0,6);
  prism(m,0,-FOREARM+.025,.053,0,.093,.094,.107,.115,7,0,0,0,6);
  prism(m,0,-FOREARM+.013,-FOREARM+.069,0,.102,.102,.102,.103,7,2,0,0,6);
  box(m,.013,0,0,.172,.133,.136,8,3);
  box(m,-.036,-.008,.047,.102,.101,.083,8,5);
  box(m,.007,.047,.049,.080,.063,.085,8,5);
  prism(m,0,-.693,.763,0,.028,.028,.036,.036,8,2,0,0,6);
  prism(m,0,-.710,-.619,0,.042,.041,.047,.047,8,3,0,0,6);
  prism(m,0,.627,.790,0,.056,.055,.123,.110,8,3,0,0,6);
  prism(m,0,.661,.689,0,.069,.067,.080,.073,8,2,0,0,6);
  jewel(m,0,STAFF_TIP-.155,0,.123,.155,.106,8,4);
  return m;
}

function makeOgre() {
  const m=[];
  prism(m,0,1.48,2.24,0,.62,.41,.74,.46,0,3,0,0,6);
  prism(m,0,2.0,3.30,-.03,.65,.43,1.02,.58,0,0,0,-.09,6);
  prism(m,0,3.08,3.85,-.145,1.03,.57,.76,.51,0,0,0,-.09,6);
  prism(m,0,3.72,4.08,-.04,.53,.41,.42,.38,0,2,0,.03,6);
  prism(m,0,4.00,4.86,.09,.375,.34,.56,.435,0,0,0,-.015,6);
  prism(m,0,4.67,5.16,.025,.54,.40,.39,.31,0,1,0,-.077,6);
  prism(m,0,4.045,4.35,.30,.32,.32,.45,.28,0,1);
  box(m,0,4.247,.599,.50,.067,.042,0,3);
  box(m,0,2.255,.486,1.31,.246,.095,0,2);
  jewel(m,0,2.265,.555,.18,.16,.095,0,1);
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2;
    const shin=s<0 ? 13 : 14;
    prism(m,s*.46,.89,1.80,-.04,.244,.31,.34,.366,leg,0,0,-.02,6);
    prism(m,s*.48,.15,.92,.001,.225,.26,.292,.307,shin,2,0,.03,6);
    box(m,s*.49,.158,.15,.54,.312,.80,shin,3);
    box(m,s*.50,.96,.296,.37,.39,.235,leg,1);
    jewel(m,s*.49,.98,.421,.11,.145,.051,leg,2);
    prism(m,s*.43,4.79,5.27,-.031,.24,.23,.15,.143,0,1,s*.24,-.21,6);
    prism(m,s*.67,5.26,5.57,-.245,.147,.14,.083,.071,0,1,s*.14,-.11,6);
    box(m,s*.232,4.556,.449,.305,.198,.152,0,3);
    box(m,s*.213,4.571,.533,.184,.064,.027,0,4);
    prism(m,s*.245,4.60,4.75,.471,.159,.091,.213,.051,0,1,s*.055,0);
    prism(m,s*.222,4.24,4.39,.565,.049,.036,.06,.044,0,1,s*.022,-.021);
    prism(m,s*.95,3.22,3.67,-.04,.445,.443,.42,.47,0,2,s*.095,-.043,6);
    prism(m,s*1.03,3.53,3.91,-.069,.44,.434,.29,.34,0,1,s*.104,-.10,6);
    jewel(m,s*1.16,3.66,.339,.17,.21,.084,0,2);
    for (let j=0; j<3; j++) {
      const height=2.64+j*.228, rib=.31+j*.081;
      prism(m,s*rib,height,height+.117,.427,.27+j*.033,.095,.233+j*.033,.076,0,1,s*.064,-.043,6);
    }
    quad(m,[s*.09,2.55,.43],[s*.13,2.56,.44],[s*.32,3.25,.534],[s*.26,3.25,.535],0,6);
  }
  prism(m,.97,2.65,3.48,0,.278,.283,.357,.346,3,0,0,-.027,6);
  prism(m,1.0,1.91,2.76,.025,.224,.26,.284,.29,12,2,0,.029,6);
  box(m,1.01,1.90,.073,.51,.49,.52,12,0);
  prism(m,0,-.91,.09,0,.245,.248,.355,.316,6,0,0,-.032,6);
  prism(m,0,-.87,.05,0,.244,.26,.287,.271,7,2,0,.028,6);
  box(m,0,-.50,.242,.49,.275,.145,7,1);
  box(m,0,0,.027,.49,.48,.57,8,0);
  for (let j=0; j<3; j++) box(m,-.12+j*.119,-.025,.312,.108,.279,.08,8,1);
  box(m,.226,.074,.124,.123,.329,.243,8,0);

  // All club parts use the hand grip as their local origin.
  prism(m,0,-1.85,.51,0,.168,.135,.108,.113,9,3,0,0,6);
  prism(m,0,.39,.64,0,.143,.133,.175,.155,9,1,0,0,6);
  for (let j=0; j<4; j++) {
    const at=.32-j*.185;
    prism(m,0,at-.044,at+.022,0,.14,.143,.141,.142,9,2,0,0,6);
  }
  prism(m,0,-2.57,-2.09,0,.43,.34,.53,.45,9,5,.035,0,6);
  prism(m,.035,-2.10,-1.47,0,.53,.45,.285,.275,9,5,-.05,-.027,6);
  prism(m,.025,-2.31,-2.15,0,.504,.432,.539,.462,9,2,0,0,6);
  prism(m,0,-1.96,-1.83,0,.495,.421,.437,.386,9,2,0,0,6);
  for (const s of [-1,1]) {
    jewel(m,s*.33,-2.20,.342,.18,.169,.145,9,1);
    jewel(m,s*.45,-2.05,-.11,.19,.14,.15,9,1);
  }
  jewel(m,.04,-2.095,.394,.13,.14,.061,9,6);
  return m;
}

function rockMesh(m=[], scale=.84, part=0) {
  prism(m,0,-.77*scale,.26*scale,0,.54*scale,.57*scale,.91*scale,.74*scale,part,1,.09*scale,-.14*scale,5);
  prism(m,.09*scale,.26*scale,.79*scale,-.14*scale,.91*scale,.74*scale,.44*scale,.39*scale,
    part,0,-.19*scale,.20*scale,5);
  return m;
}

function makeGolem() {
  const m=[];
  prism(m,0,1.46,2.54,0,.77,.48,.88,.58,0,2,0,.02,6);
  prism(m,0,2.24,3.55,0,.82,.52,1.29,.77,0,0,0,0,6);
  prism(m,0,3.55,4.29,0,1.29,.77,.96,.57,0,1,0,-.09,6);
  prism(m,0,4.02,4.69,.03,.60,.51,.63,.47,0,2,0,.13,5);
  prism(m,0,4.62,5.18,.16,.63,.46,.40,.32,0,1,-.10,-.09,5);
  jewel(m,0,3.40,.69,.47,.62,.41,0,4);
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2, shin=s<0 ? 13 : 14, arm=s<0 ? 6 : 10;
    prism(m,s*.58,.99,1.96,0,.41,.45,.48,.46,leg,0,-s*.035,.04,5);
    prism(m,s*.58,.23,1.17,.02,.38,.47,.48,.46,shin,2,0,0,5);
    prism(m,s*.60,.03,.42,.19,.46,.60,.39,.49,shin,1,-s*.055,.04,5);
    prism(m,s*1.23,3.31,4.48,-.09,.64,.58,.67,.63,0,0,s*.16,-.14,5);
    prism(m,s*1.50,4.44,4.97,-.26,.56,.51,.21,.32,0,1,s*.12,-.13,5);
    prism(m,s*.48,4.30,4.94,-.25,.37,.35,.19,.28,0,0,s*.26,-.21,5);
    prism(m,0,-1.27,.20,0,.38,.41,.56,.52,arm,2,s*.14,-.08,5);
    prism(m,0,-1.05,.04,0,.47,.47,.38,.38,arm+1,1,s*.18,-.06,5);
    prism(m,s*.035,-.49,.20,0,.41,.42,.42,.46,arm+2,0,s*.04,.08,5);
    jewel(m,s*.235,4.71,.555,.26,.095,.086,0,4);
    quad(m,[s*.17,3.32,.765],[s*.25,3.36,.765],[s*.67,2.99,.664],[s*.57,2.98,.664],0,4);
    quad(m,[s*.21,3.50,.780],[s*.12,3.52,.782],[s*.43,3.85,.720],[s*.53,3.87,.720],0,5);
    quad(m,[s*.63,3.02,.671],[s*.67,2.96,.662],[s*.42,2.72,.592],[s*.36,2.74,.592],0,5);
  }
  rockMesh(m,.84,15);
  return m;
}

function makeArcher() {
  const m=[];
  prism(m,0,.71,1.06,-.05,.40,.25,.32,.24,0,1,0,0,5);
  prism(m,0,.97,1.48,0,.25,.20,.32,.228,0,0,0,-.03,5);
  prism(m,0,1.42,1.94,.01,.26,.22,.21,.21,0,1,0,-.09,6);
  prism(m,0,1.78,2.10,-.08,.235,.23,.045,.071,0,0,0,-.18,6);
  prism(m,0,1.53,1.79,.143,.134,.111,.168,.131,0,2,0,.015,5);
  box(m,0,1.715,.263,.18,.023,.022,0,4);
  prism(m,-.26,1.02,1.61,-.24,.086,.089,.087,.084,0,3,-.13,-.04,5);
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2, arm=s<0 ? 4 : 3;
    prism(m,s*.164,.18,.98,0,.10,.11,.13,.14,leg,0,0,-.04,5);
    box(m,s*.167,.145,.053,.23,.28,.36,leg,3);
    prism(m,s*.323,1.06,1.49,-.01,.102,.10,.14,.126,arm,0,0,.02,5);
    box(m,s*.34,1.053,.15,.19,.18,.38,arm,1);
    box(m,s*.36,1.07,.338,.146,.165,.155,arm,2);
  }
  const bx=.36, low=.46, center=1.10, high=1.74;
  prism(m,bx,low,low+.19,.355,.026,.026,.044,.036,5,3,0,.153,4);
  prism(m,bx,low+.19,center,.508,.044,.036,.052,.043,5,3,0,.08,4);
  prism(m,bx,center,high-.19,.588,.052,.043,.044,.036,5,3,0,-.08,4);
  prism(m,bx,high-.19,high,.508,.044,.036,.022,.026,5,3,0,-.153,4);
  // The three string joints let the vertex shader draw the nock while keeping the tips fixed.
  prism(m,bx,low,center,.355,.012,.012,.014,.014,6,2,0,0,4);
  prism(m,bx,center,high,.355,.014,.014,.012,.012,6,2,0,0,4);
  return m;
}

function makeOrc() {
  const m=[];
  // Broad muscular torso, leather chest strap, armored belt & fierce head with tusks.
  prism(m,0,.84,1.22,0,.36,.24,.44,.29,0,2,0,0,6);
  prism(m,0,1.18,1.72,-.02,.42,.27,.58,.36,0,0,0,.04,6);
  box(m,0,.92,.02,.80,.16,.56,0,3);
  box(m,0,.92,.29,.22,.19,.08,0,5);
  quad(m,[-.34,1.12,.27],[-.22,1.10,.28],[.40,1.62,.31],[.28,1.64,.31],0,2);
  // Head & lower jaw
  prism(m,0,1.68,2.08,.07,.24,.23,.27,.24,0,0,0,-.02,6);
  box(m,0,1.76,.26,.34,.15,.18,0,1);
  box(m,0,1.80,.35,.22,.035,.02,0,3);
  box(m,0,1.64,.30,.28,.08,.12,0,1);
  prism(m,0,1.98,2.17,.04,.27,.24,.18,.17,0,3,0,-.05,6);
  // Shoulder pauldrons (iron-rimmed leather) + eyes + tusks + ears
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2, arm=s<0 ? 3 : 4;
    box(m,s*.11,1.92,.28,.12,.06,.06,0,3);
    box(m,s*.11,1.92,.32,.075,.028,.02,0,4);
    prism(m,s*.13,1.71,1.86,.35,.038,.034,.009,.009,0,1,s*.03,-.01);
    prism(m,s*.28,1.84,1.96,.04,.07,.05,.012,.015,0,0,s*.13,-.05);
    prism(m,s*.61,1.44,1.78,-.01,.24,.26,.19,.21,0,3,s*.08,0,6);
    jewel(m,s*.72,1.66,.02,.08,.11,.08,0,5);
    // Thick legs + armored boots
    prism(m,s*.22,.34,.92,0,.15,.16,.19,.18,leg,0,0,0,6);
    prism(m,s*.22,.09,.40,.01,.14,.16,.16,.16,leg,2,0,0,6);
    box(m,s*.22,.09,.09,.28,.18,.40,leg,3);
    // Muscular arms
    prism(m,s*.58,1.08,1.56,.02,.15,.15,.20,.19,arm,0,s*.03,.02,6);
    prism(m,s*.62,.82,1.16,.10,.12,.12,.15,.15,arm,2,0,.04,6);
    box(m,s*.62,.79,.19,.22,.22,.22,arm,1);
  }
  // Heavy war axe in right hand (part 4)
  prism(m,.62,.42,1.68,.24,.045,.045,.052,.052,4,6,0,.02,5);
  box(m,.62,1.48,.28,.09,.36,.18,4,3);
  prism(m,.62,1.24,1.72,.44,.042,.20,.026,.28,4,5,0,.08,4);
  prism(m,.62,1.28,1.68,.12,.038,.12,.018,.14,4,5,0,-.04,4);
  return m;
}

function makeBrute() {
  const m=[];
  // Heavy wide pot-bellied Ogre silhouette (distinct from tall lean Raksasa Tulang).
  prism(m,0,1.22,1.98,0,.86,.72,1.08,.86,0,2,0,.04,7);
  // Massive protruding belly
  prism(m,0,1.72,3.16,.18,1.06,.92,1.22,.96,0,1,0,-.06,7);
  prism(m,0,2.78,3.88,-.06,1.24,.94,1.16,.76,0,0,0,-.10,7);
  // Iron belly belt + loin buckle
  prism(m,0,1.58,1.98,.16,1.12,.96,1.14,.98,0,3,0,0,7);
  box(m,0,1.78,1.14,.46,.38,.14,0,3);
  // Drooping thick shoulders & bull neck
  prism(m,0,3.62,4.16,-.06,.78,.60,.62,.48,0,0,0,.06,6);
  // Wide heavy head + tusks
  prism(m,0,3.96,4.76,.14,.48,.44,.52,.44,0,0,0,-.02,6);
  box(m,0,4.10,.52,.66,.26,.32,0,1);
  box(m,0,4.18,.68,.44,.065,.04,0,3);
  prism(m,0,4.58,4.90,.10,.50,.42,.34,.30,0,2,0,-.06,6);
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2, shin=s<0 ? 13 : 14;
    // Pillar-thick stubby legs
    prism(m,s*.64,.76,1.64,-.02,.42,.44,.50,.50,leg,0,0,0,6);
    prism(m,s*.66,.12,.88,.02,.38,.42,.46,.46,shin,2,0,.04,6);
    box(m,s*.66,.14,.20,.72,.28,.96,shin,3);
    // Broad drooping shoulders
    prism(m,s*1.22,3.18,3.92,-.04,.54,.54,.44,.48,0,0,s*.14,-.04,6);
    prism(m,s*1.26,3.46,3.98,-.08,.56,.52,.36,.40,0,2,s*.10,-.08,6);
    // Glowing amber-red / cyan eyes, brows & lower tusks
    box(m,s*.21,4.42,.54,.24,.12,.10,0,3);
    box(m,s*.21,4.42,.60,.15,.055,.04,0,4);
    prism(m,s*.24,4.02,4.34,.68,.075,.068,.018,.018,0,1,s*.05,-.02);
  }
  // Thick left arm (single side)
  prism(m,1.26,2.42,3.42,0,.38,.40,.46,.46,3,0,0,-.02,6);
  prism(m,1.30,1.56,2.52,.04,.34,.36,.42,.42,12,0,0,.04,6);
  box(m,1.32,1.52,.10,.64,.62,.66,12,1);
  // Right arm (part 6 upper, 7 forearm, 8 hand) at local x=-1.26 offset
  prism(m,0,-.96,.08,0,.36,.38,.46,.44,6,0,0,-.02,6);
  prism(m,0,-.90,.06,0,.34,.36,.40,.40,7,0,0,.03,6);
  box(m,0,0,.06,.64,.60,.66,8,1);
  // Giant stone-bound wood maul (part 9, local origin at grip)
  prism(m,0,-2.05,.52,0,.18,.18,.15,.15,9,6,0,0,6);
  prism(m,0,-2.65,-1.68,0,.58,.52,.66,.58,9,5,0,0,7);
  prism(m,0,-2.72,-2.48,0,.64,.56,.58,.52,9,3,0,0,7);
  prism(m,0,-1.86,-1.64,0,.66,.58,.62,.54,9,3,0,0,7);
  for (const s of [-1,1]) {
    jewel(m,s*.58,-2.16,.14,.18,.22,.18,9,5);
    jewel(m,s*.52,-2.24,-.28,.16,.18,.16,9,6);
  }
  return m;
}

function twoSidedWingTri(m,a,b,c,part,mat) {
  triangle(m,a,b,c,part,mat);
  const ux=b[0]-a[0], uy=b[1]-a[1], uz=b[2]-a[2];
  const vx=c[0]-a[0], vy=c[1]-a[1], vz=c[2]-a[2];
  const nx=uy*vz-uz*vy, ny=uz*vx-ux*vz, nz=ux*vy-uy*vx;
  const inv=.04/(Math.hypot(nx,ny,nz)||1);
  const ox=-nx*inv, oy=-ny*inv, oz=-nz*inv;
  // Reversed winding gives exact inverted -N normal for underside PBR lighting.
  triangle(m,[a[0]+ox,a[1]+oy,a[2]+oz],[c[0]+ox,c[1]+oy,c[2]+oz],[b[0]+ox,b[1]+oy,b[2]+oz],part,mat);
}
function twoSidedWingQuad(m,a,b,c,d,part,mat) {
  twoSidedWingTri(m,a,b,c,part,mat);
  twoSidedWingTri(m,a,c,d,part,mat);
}
function makeWyvern() {
  const m=[];
  // Sleek muscular dragon torso + belly plates + dorsal ridge spikes + glowing chest core (part 0).
  prism(m,0,1.48,2.24,-.55,.52,.92,.72,.98,0,0,0,.22,6);
  prism(m,0,1.70,2.60,.36,.68,.84,.82,.82,0,0,0,.35,6);
  prism(m,0,1.42,1.88,.16,.44,.82,.56,.88,0,2,0,.25,6);
  jewel(m,0,1.98,1.22,.34,.34,.26,0,4);
  for (let i=0; i<4; i++) {
    const cz=-.95+i*.58, cy=2.24+i*.12;
    prism(m,0,cy,cy+.54,cz,.11,.18,.02,.04,0,1,0,-.14,4);
  }
  // Curved neck + horned angular skull + glowing lower jaw/eyes (part 6).
  prism(m,0,2.22,2.92,1.10,.40,.44,.30,.34,6,0,0,.58,6);
  prism(m,0,2.76,3.26,1.74,.30,.38,.27,.34,6,0,0,.54,6);
  prism(m,0,2.72,3.16,2.40,.32,.44,.24,.40,6,0,0,.46,6);
  box(m,0,2.66,2.94,.32,.15,.78,6,1);
  box(m,0,2.77,2.90,.24,.09,.56,6,4);
  for (const s of [-1,1]) {
    box(m,s*.22,3.02,2.46,.13,.09,.18,6,3);
    box(m,s*.23,3.02,2.56,.085,.045,.07,6,4);
    prism(m,s*.22,3.08,3.66,2.08,.10,.11,.02,.03,6,3,s*.30,-.72,4);
    prism(m,s*.13,3.06,3.46,1.94,.065,.08,.02,.02,6,3,s*.14,-.44,4);
  }
  // Two sleek digitigrade hind legs with clawed talons (parts 1 & 2).
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2;
    prism(m,s*.56,.90,1.68,-.34,.22,.28,.31,.33,leg,0,0,-.20,6);
    prism(m,s*.58,.26,.96,-.54,.14,.17,.19,.20,leg,0,0,.24,6);
    box(m,s*.58,.17,-.12,.30,.18,.54,leg,0);
    for (let c=-1; c<=1; c++) {
      prism(m,s*.58+c*.11,.08,.18,.20,.045,.05,.012,.02,leg,3,c*.035,.22,4);
    }
  }
  // Wide cambered double-sided dragon wings (inner: 3/4, outer: 7/8, wingspan ~11.0 m, deep chord).
  for (const s of [-1,1]) {
    const inner=s<0 ? 3 : 4, outer=s<0 ? 7 : 8;
    // Inner wing bony leading spar & shoulder spur
    prism(m,s*.72,2.24,2.52,.48,.20,.22,.16,.18,inner,0,s*2.02,.20,5);
    jewel(m,s*2.74,2.58,.82,.15,.30,.16,inner,3);
    // Outer wing bony finger spars (swept back & arched)
    prism(m,s*2.75,2.46,2.62,.62,.14,.15,.06,.06,outer,0,s*2.75,-.44,4);
    prism(m,s*2.75,2.46,2.58,.56,.10,.11,.04,.04,outer,1,s*2.08,-2.25,4);
    prism(m,s*2.75,2.44,2.54,.48,.09,.10,.035,.035,outer,1,s*.52,-2.68,4);
    // Arched double-sided inner wing membrane (exact -N underside normals)
    const iA=[s*.68,2.26,.50], iB=[s*2.72,2.52,.60];
    const iC=[s*2.62,2.04,-2.15], iD=[s*.64,1.88,-1.68];
    const iMid=[s*1.68,2.42,-.65];
    twoSidedWingTri(m,iA,iB,iMid,inner,5);
    twoSidedWingTri(m,iB,iC,iMid,inner,5);
    twoSidedWingTri(m,iC,iD,iMid,inner,5);
    twoSidedWingTri(m,iD,iA,iMid,inner,5);
    // Scalloped double-sided outer wing membrane panels (deep chord for strong silhouette)
    const oApex=[s*2.72,2.52,.60];
    const oTip=[s*5.50,2.60,.16];
    const oMid1=[s*4.82,2.06,-1.68];
    const oMid2=[s*3.26,1.98,-2.35];
    const oRoot=[s*2.62,2.04,-2.15];
    twoSidedWingTri(m,oApex,oTip,oMid1,outer,5);
    twoSidedWingTri(m,oApex,oMid1,oMid2,outer,5);
    twoSidedWingTri(m,oApex,oMid2,oRoot,outer,5);
  }
  // Ekor panjang berduri dua-ruas (base: 5, barbed tip: 9).
  prism(m,0,1.52,2.06,-1.45,.38,.44,.30,.34,5,0,0,-.95,6);
  prism(m,0,1.58,1.90,-2.28,.25,.31,.20,.26,5,1,0,-.52,5);
  prism(m,0,1.62,1.88,-3.18,.19,.22,.13,.15,9,0,0,-.92,5);
  prism(m,0,1.64,1.84,-4.08,.12,.15,.06,.08,9,3,0,-.62,4);
  jewel(m,0,1.76,-4.65,.26,.16,.40,9,4);
  for (let i=0; i<3; i++) {
    const tz=-1.45-i*.72;
    prism(m,0,1.96,2.28,tz,.09,.12,.02,.03,5,3,0,-.10,4);
  }
  return m;
}

function makeMage() {
  const m=[];
  prism(m,0,.096,1.04,-.04,.46,.36,.272,.21,0,1,0,.06,6);
  prism(m,0,.93,1.48,.01,.26,.21,.36,.254,0,0,0,-.03,6);
  prism(m,0,.89,1.02,0,.29,.214,.285,.225,0,3,0,0,6);
  prism(m,0,1.49,1.83,.10,.148,.17,.183,.178,0,2,0,-.06,5);
  prism(m,0,1.81,1.93,.015,.379,.303,.329,.284,0,1,0,0,7);
  prism(m,0,1.90,2.18,.00,.243,.213,.143,.136,0,0,.008,-.04,6);
  prism(m,.008,2.18,2.48,-.04,.143,.136,.011,.013,0,0,.11,-.15,6);
  jewel(m,0,1.41,.250,.17,.20,.11,0,4);
  for (const s of [-1,1]) {
    const arm=s<0 ? 4 : 3, leg=s<0 ? 1 : 2;
    box(m,s*.17,.111,.081,.22,.21,.37,leg,3);
    prism(m,s*.40,.99,1.51,0,.161,.162,.17,.17,arm,0,-s*.032,0,5);
    prism(m,s*.43,1.00,1.19,.193,.135,.22,.121,.20,arm,1,0,.008,5);
    box(m,s*.45,1.10,.388,.157,.145,.186,arm,2);
  }
  prism(m,-.50,.13,2.07,.48,.042,.041,.049,.049,7,3,.024,-.047,5);
  prism(m,-.477,1.98,2.19,.431,.103,.10,.16,.12,7,3,0,0,5);
  jewel(m,-.477,2.27,.43,.236,.32,.21,7,4);
  return m;
}

function makeArrow() {
  const m=[];
  prism(m,0,-.60,.45,0,.022,.022,.024,.024,0,0,0,0,4);
  prism(m,0,.41,.71,0,.073,.063,.006,.006,0,1,0,0,4);
  box(m,0,-.48,0,.20,.23,.034,0,1);
  box(m,0,-.48,0,.037,.23,.16,0,1);
  for (let i=0; i<m.length; i+=8) {
    const y=m[i+1], ny=m[i+4];
    m[i+1]=-m[i+2]; m[i+2]=y;
    m[i+4]=-m[i+5]; m[i+5]=ny;
  }
  return m;
}

function makeDebris() {
  const m=[];
  prism(m,0,-.73,.36,0,.63,.52,.85,.65,0,1,.12,.15,5);
  prism(m,.12,.36,.89,.15,.85,.65,.18,.23,0,0,-.26,-.25,5);
  return m;
}

// Snapped Concentric Clipmap Terrain (Ring 0 @ 1.5 m with crater tile cutouts + Outer Rings 1-3 @ 3/6/12 m).
const RING0_TILES = 18; // 18 x 18 tiles of 6.0 m = 108 x 108 m ([-54, +54])
const RING0_HALF = (RING0_TILES * TILE_SIZE) * 0.5; // 54.0 m
const RING0_CELL = TERRAIN_CELL; // 1.5 m
const RING0_SIDE = (RING0_HALF * 2) / RING0_CELL + 1; // 73
const RING0_TILE_CELLS = TILE_SIZE / RING0_CELL; // 4
let lastClipWX = 1e9, lastClipWZ = 1e9, clipCenterX = 0, clipCenterZ = 0;

function makeRing0Geometry() {
  const verts = [];
  const side = RING0_SIDE;
  for (let iz = 0; iz < side; iz++) for (let ix = 0; ix < side; ix++) {
    const px = ix * RING0_CELL - RING0_HALF;
    const pz = iz * RING0_CELL - RING0_HALF;
    let seamType = 0;
    if ((iz === 0 || iz === side - 1) && (ix & 1)) seamType = 1;
    else if ((ix === 0 || ix === side - 1) && (iz & 1)) seamType = 2;
    verts.push(px, 0, pz, seamType, RING0_CELL);
  }
  const tileInds = new Uint32Array(RING0_TILES * RING0_TILES * RING0_TILE_CELLS * RING0_TILE_CELLS * 6);
  let p = 0;
  for (let tz = 0; tz < RING0_TILES; tz++) for (let tx = 0; tx < RING0_TILES; tx++) {
    for (let cz = 0; cz < RING0_TILE_CELLS; cz++) for (let cx = 0; cx < RING0_TILE_CELLS; cx++) {
      const a = (tz * RING0_TILE_CELLS + cz) * side + tx * RING0_TILE_CELLS + cx;
      const b = a + 1, c = a + side;
      tileInds[p++] = a; tileInds[p++] = c; tileInds[p++] = b;
      tileInds[p++] = b; tileInds[p++] = c; tileInds[p++] = c + 1;
    }
  }
  const drawIndices = new Uint32Array(tileInds.length);
  drawIndices.set(tileInds);
  const mesh = baseGeometry(new Float32Array(verts), 5, [3, 2], drawIndices);
  mesh.tileInds = tileInds;
  mesh.drawIndices = drawIndices;
  return mesh;
}

function makeOuterRingsGeometry() {
  const verts = [], indices = [];
  const rings = [
    { inner: 54, outer: 108, step: 3.0 },
    { inner: 108, outer: 216, step: 6.0 },
    { inner: 216, outer: 432, step: 12.0 }
  ];
  for (let ri = 0; ri < rings.length; ri++) {
    const { inner, outer, step } = rings[ri];
    const hasOuterSeam = ri < rings.length - 1;
    const n = Math.round((outer * 2) / step);
    const side = n + 1;
    const base = verts.length / 5;
    for (let iz = 0; iz < side; iz++) for (let ix = 0; ix < side; ix++) {
      const px = ix * step - outer;
      const pz = iz * step - outer;
      let seamType = 0;
      if (hasOuterSeam) {
        if ((iz === 0 || iz === n) && (ix & 1)) seamType = 1;
        else if ((ix === 0 || ix === n) && (iz & 1)) seamType = 2;
      }
      verts.push(px, 0, pz, seamType, step);
    }
    for (let iz = 0; iz < n; iz++) for (let ix = 0; ix < n; ix++) {
      const cx = (ix + 0.5) * step - outer;
      const cz = (iz + 0.5) * step - outer;
      if (Math.abs(cx) < inner && Math.abs(cz) < inner) continue;
      const a = base + iz * side + ix, b = a + 1, c = a + side;
      indices.push(a, c, b, b, c, c + 1);
    }
  }
  return baseGeometry(new Float32Array(verts), 5, [3, 2], new Uint32Array(indices));
}

function detailedTerrainGeometry() {
  const divisions = CHUNK_CELLS * 2, side = divisions + 1;
  const vertices = new Float32Array(side * side * 5), indices = new Uint32Array(divisions ** 2 * 6);
  let offset = 0;
  for (let iz = 0; iz < side; iz++) for (let ix = 0; ix < side; ix++) {
    const a = iz * side + ix;
    vertices[a * 5] = ix * TILE_SIZE / divisions;
    vertices[a * 5 + 2] = iz * TILE_SIZE / divisions;
    if (ix === divisions || iz === divisions) continue;
    indices[offset++] = a; indices[offset++] = a + side; indices[offset++] = a + 1;
    indices[offset++] = a + 1; indices[offset++] = a + side; indices[offset++] = a + side + 1;
  }
  const mesh = baseGeometry(vertices, 5, [3, 2], indices);
  mesh.offsets = new Float32Array(RING0_TILES * RING0_TILES * 2);
  mesh.instances = gl.createBuffer();
  mesh.count = 0;
  gl.bindBuffer(gl.ARRAY_BUFFER, mesh.instances);
  gl.bufferData(gl.ARRAY_BUFFER, mesh.offsets.byteLength, gl.DYNAMIC_DRAW);
  gl.enableVertexAttribArray(3);
  gl.vertexAttribPointer(3, 2, gl.FLOAT, false, 8, 0);
  gl.vertexAttribDivisor(3, 1);
  return mesh;
}

function refreshTerrainGraphics() {
  // Update snapped clipmap center (world-space multiple of CLIP_SNAP = 12 m).
  const fx = (camera.mode === 2 ? camera.x : player.x) + worldOrigin.originX;
  const fz = (camera.mode === 2 ? camera.z : player.z) + worldOrigin.originZ;
  const clipWX = Math.round(fx / CLIP_SNAP) * CLIP_SNAP;
  const clipWZ = Math.round(fz / CLIP_SNAP) * CLIP_SNAP;
  clipCenterX = clipWX - worldOrigin.originX;
  clipCenterZ = clipWZ - worldOrigin.originZ;
  if (clipWX !== lastClipWX || clipWZ !== lastClipWZ) {
    lastClipWX = clipWX; lastClipWZ = clipWZ;
    deltaState.fineTilesDirty = true;
  }

  uploadDirtyDeltaTexture(gl);

  // Dirty sub-rect upload for waterFlowTex (TEXTURE10).
  if (waterFlowTex && (wDirtyFull || wDirtyMaxX >= 0)) {
    gl.activeTexture(gl.TEXTURE10);
    gl.bindTexture(gl.TEXTURE_2D, waterFlowTex);
    if (wDirtyFull) {
      gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, WATER_N, WATER_N, gl.RGBA, gl.UNSIGNED_BYTE, wTexBytes);
      wDirtyFull = false;
    } else {
      gl.pixelStorei(gl.UNPACK_ROW_LENGTH, WATER_N);
      gl.pixelStorei(gl.UNPACK_SKIP_PIXELS, wDirtyMinX);
      gl.pixelStorei(gl.UNPACK_SKIP_ROWS, wDirtyMinZ);
      gl.texSubImage2D(gl.TEXTURE_2D, 0, wDirtyMinX, wDirtyMinZ, wDirtyMaxX - wDirtyMinX + 1, wDirtyMaxZ - wDirtyMinZ + 1,
        gl.RGBA, gl.UNSIGNED_BYTE, wTexBytes);
      gl.pixelStorei(gl.UNPACK_ROW_LENGTH, 0);
      gl.pixelStorei(gl.UNPACK_SKIP_PIXELS, 0);
      gl.pixelStorei(gl.UNPACK_SKIP_ROWS, 0);
    }
    wDirtyMinX = wDirtyMinZ = WATER_N;
    wDirtyMaxX = wDirtyMaxZ = -1;
    gl.activeTexture(gl.TEXTURE0);
  }

  if (!deltaState.fineTilesDirty) return;
  deltaState.fineTilesDirty = false;
  const { terrain, detail } = geometry;
  const tileIndices = RING0_TILE_CELLS * RING0_TILE_CELLS * 6;
  const baseTX = Math.round((clipWX - RING0_HALF) / TILE_SIZE);
  const baseTZ = Math.round((clipWZ - RING0_HALF) / TILE_SIZE);
  let length = 0, count = 0;
  for (let tz = 0; tz < RING0_TILES; tz++) for (let tx = 0; tx < RING0_TILES; tx++) {
    const wtx = baseTX + tx, wtz = baseTZ + tz;
    // A tile needs high-res crater mesh if it or any of its right/bottom border neighbors has a delta chunk.
    const isFine = deltaState.chunkCount > 0 && (
      hasDeltaChunk(wtx, wtz) ||
      hasDeltaChunk(wtx + 1, wtz) ||
      hasDeltaChunk(wtx, wtz + 1) ||
      hasDeltaChunk(wtx + 1, wtz + 1)
    );
    if (isFine) {
      detail.offsets[count * 2] = wtx * TILE_SIZE - worldOrigin.originX;
      detail.offsets[count * 2 + 1] = wtz * TILE_SIZE - worldOrigin.originZ;
      count++;
    } else {
      const start = (tz * RING0_TILES + tx) * tileIndices;
      const end = start + tileIndices;
      for (let i = start; i < end; i++) terrain.drawIndices[length++] = terrain.tileInds[i];
    }
  }
  terrain.length = length;
  detail.count = count;
  gl.bindVertexArray(terrain.vao);
  gl.bufferSubData(gl.ELEMENT_ARRAY_BUFFER, 0, terrain.drawIndices, 0, length);
  if (count) {
    gl.bindBuffer(gl.ARRAY_BUFFER, detail.instances);
    gl.bufferSubData(gl.ARRAY_BUFFER, 0, detail.offsets, 0, count * 2);
  }
}

function makeRing() {
  const vertices=[], segments=96, bands=5;
  for (let band=0; band<bands; band++) {
    const r0=.65+band*.07, r1=r0+.07;
    for (let i=0; i<segments; i++) {
      const a=i*TAU/segments, b=(i+1)*TAU/segments;
      const ax=Math.cos(a), az=Math.sin(a), bx=Math.cos(b), bz=Math.sin(b);
      vertices.push(ax*r0,az*r0,bx*r0,bz*r0,ax*r1,az*r1,
        ax*r1,az*r1,bx*r0,bz*r0,bx*r1,bz*r1);
    }
  }
  return vertices;
}

const INSTANCE_FLOATS = 16;
function baseGeometry(vertices, size, attributes, indices) {
  const vao = gl.createVertexArray(), buffer = gl.createBuffer();
  gl.bindVertexArray(vao);
  gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
  gl.bufferData(gl.ARRAY_BUFFER,vertices,gl.STATIC_DRAW);
  let offset = 0;
  for (let location=0; location<attributes.length; location++) {
    gl.enableVertexAttribArray(location);
    gl.vertexAttribPointer(location,attributes[location],gl.FLOAT,false,size*4,offset*4);
    offset += attributes[location];
  }
  if (indices) {
    const ibo = gl.createBuffer();
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,ibo);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,indices,gl.STATIC_DRAW);
  }
  return {vao,length:indices ? indices.length : vertices.length/size,indexed:!!indices};
}
function makeBatch(vertices, size, attributes, capacity) {
  const geometry = baseGeometry(new Float32Array(vertices),size,attributes);
  const data = new Float32Array(capacity*INSTANCE_FLOATS), buffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
  gl.bufferData(gl.ARRAY_BUFFER,data.byteLength,gl.DYNAMIC_DRAW);
  for (let i=0; i<4; i++) {
    gl.enableVertexAttribArray(3+i);
    gl.vertexAttribPointer(3+i,4,gl.FLOAT,false,INSTANCE_FLOATS*4,i*16);
    gl.vertexAttribDivisor(3+i,1);
  }
  return {...geometry,data,buffer,count:0};
}
function pushInstance(batch,px,py,pz,heading,a0,a1,a2,a3,s0,s1=0,s2=0,s3=0,bx=0,bz=0,physical=0,action=0) {
  const i=batch.count++*INSTANCE_FLOATS, d=batch.data;
  d[i]=px; d[i+1]=py; d[i+2]=pz; d[i+3]=heading;
  d[i+4]=a0; d[i+5]=a1; d[i+6]=a2; d[i+7]=a3;
  d[i+8]=s0; d[i+9]=s1; d[i+10]=s2; d[i+11]=s3;
  d[i+12]=bx; d[i+13]=bz; d[i+14]=physical; d[i+15]=action;
}
function makePlane(divisions) {
  const vertices=[];
  for (let iz=0; iz<divisions; iz++) for (let ix=0; ix<divisions; ix++) {
    const a=ix*2/divisions-1,b=iz*2/divisions-1,c=a+2/divisions,d=b+2/divisions;
    vertices.push(a,b,c,b,a,d,a,d,c,b,c,d);
  }
  return vertices;
}

const vp = new Float32Array(16);
const verticalSpread = Math.tan(58*Math.PI/360);
let horizontalSpread = verticalSpread;
let programs, geometry, batches, dynamicBatches, drawCalls = 0, shadowDrawCalls = 0, gpuTimer = null;
let pbrTex = {}, envMeshes = [], bridgeMesh = null, riverMesh = null, gpuPartVao = null;
// IBL & Shadow Map resources (WebGL2 texture units 11=iblA, 12=iblB, 13=shadow, 14=bake scratch).
const IBL_W = 256, IBL_H = 128, IBL_MIPS = 5;
const SHADOW_EXTENT = 42.0, SHADOW_DEPTH = 140.0;
let maxTextureUnits = 0, iblUseRgbM = false, iblFormat = '—', iblReady = false;
let iblTexA = null, iblTexB = null, iblFBO = null, iblQuadVao = null;
let shadowSize = 2048, shadowFBO = null, shadowMapTex = null, shadowFormat = '—', shadowActive = false;
let rainVao = null, rainBuf = null;
const shadowVP = new Float32Array(16);
const shadowSnappedCenter = [0, 0, 0];
let shadowHasNaN = false;
const shadowLightDir = [0, 1, 0];

function probeIblFormat() {
  maxTextureUnits = gl.getParameter(gl.MAX_TEXTURE_IMAGE_UNITS);
  const extF = gl.getExtension('EXT_color_buffer_float');
  const extH = gl.getExtension('EXT_color_buffer_half_float');
  let ok = false;
  if (extF || extH) {
    const tex = gl.createTexture();
    const fbo = gl.createFramebuffer();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA16F, 16, 8);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
    const status = gl.checkFramebufferStatus(gl.FRAMEBUFFER);
    const err = gl.getError();
    ok = status === gl.FRAMEBUFFER_COMPLETE && err === gl.NO_ERROR;
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.bindTexture(gl.TEXTURE_2D, null);
    gl.deleteFramebuffer(fbo);
    gl.deleteTexture(tex);
  }
  iblUseRgbM = !ok;
  iblFormat = ok ? 'RGBA16F' : 'RGBA8 RGBM';
}
function createIblTexture() {
  const tex = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texStorage2D(gl.TEXTURE_2D, IBL_MIPS, iblUseRgbM ? gl.RGBA8 : gl.RGBA16F, IBL_W, IBL_H);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.REPEAT);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  if (iblUseRgbM) {
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST_MIPMAP_NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  } else {
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  }
  return tex;
}
function bakeIblSlot(slot, params) {
  if (!iblReady || !iblFBO) return;
  const targetTex = slot === 'A' ? iblTexA : iblTexB;
  // Unbind IBL slots to prevent WebGL feedback loops while baking.
  gl.activeTexture(gl.TEXTURE11); gl.bindTexture(gl.TEXTURE_2D, null);
  gl.activeTexture(gl.TEXTURE12); gl.bindTexture(gl.TEXTURE_2D, null);
  gl.activeTexture(gl.TEXTURE14); gl.bindTexture(gl.TEXTURE_2D, null);
  gl.disable(gl.DEPTH_TEST);
  gl.disable(gl.BLEND);
  gl.disable(gl.CULL_FACE);
  gl.depthMask(false);
  gl.bindFramebuffer(gl.FRAMEBUFFER, iblFBO);
  gl.bindVertexArray(iblQuadVao);

  // Mip 0: procedural equirectangular HDR sky + ground bounce
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, targetTex, 0);
  gl.viewport(0, 0, IBL_W, IBL_H);
  const skyP = programs.iblSkyBake;
  gl.useProgram(skyP.program);
  uploadWeatherUniforms(skyP.locations, params);
  gl.drawArrays(gl.TRIANGLES, 0, 3);

  // Mips 1..4: spherical tangent-frame prefilter (13-tap) from previous mip
  const spreads = [0.0, 0.14, 0.28, 0.52, 0.95];
  const preP = programs.iblPrefilter;
  gl.useProgram(preP.program);
  gl.uniform1i(preP.locations.uSrcTex, 14);
  gl.activeTexture(gl.TEXTURE14);
  gl.bindTexture(gl.TEXTURE_2D, targetTex);
  for (let lvl = 1; lvl < IBL_MIPS; lvl++) {
    const w = IBL_W >> lvl, h = IBL_H >> lvl;
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_BASE_LEVEL, lvl - 1);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAX_LEVEL, lvl - 1);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, targetTex, lvl);
    gl.viewport(0, 0, w, h);
    gl.uniform1f(preP.locations.uSrcLevel, lvl - 1);
    gl.uniform1f(preP.locations.uSpread, spreads[lvl]);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_BASE_LEVEL, 0);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAX_LEVEL, IBL_MIPS - 1);
  gl.bindTexture(gl.TEXTURE_2D, null);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  gl.viewport(0, 0, canvas.width || 1, canvas.height || 1);
  gl.activeTexture(gl.TEXTURE11); gl.bindTexture(gl.TEXTURE_2D, iblTexA);
  gl.activeTexture(gl.TEXTURE12); gl.bindTexture(gl.TEXTURE_2D, iblTexB);
  gl.activeTexture(gl.TEXTURE0);
  gl.depthMask(true);
  gl.enable(gl.DEPTH_TEST);
  weather.iblBakes++;
}
function setupShadowResources(size) {
  if (shadowFBO && shadowSize === size && shadowMapTex) return;
  if (shadowFBO) gl.deleteFramebuffer(shadowFBO);
  if (shadowMapTex) gl.deleteTexture(shadowMapTex);
  shadowSize = size;
  shadowFBO = gl.createFramebuffer();
  const tryFormat = (internalFmt, label) => {
    const tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texStorage2D(gl.TEXTURE_2D, 1, internalFmt, size, size);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_COMPARE_FUNC, gl.LEQUAL);
    gl.bindFramebuffer(gl.FRAMEBUFFER, shadowFBO);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, tex, 0);
    gl.drawBuffers([gl.NONE]);
    gl.readBuffer(gl.NONE);
    const ok = gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE;
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    if (!ok) { gl.deleteTexture(tex); return null; }
    shadowFormat = label;
    return tex;
  };
  shadowMapTex = tryFormat(gl.DEPTH_COMPONENT24, 'DEPTH24') || tryFormat(gl.DEPTH_COMPONENT16, 'DEPTH16');
  gl.activeTexture(gl.TEXTURE13);
  gl.bindTexture(gl.TEXTURE_2D, shadowMapTex);
  gl.activeTexture(gl.TEXTURE0);
}
function updateShadowMatrix() {
  // Clamp shadow elevation >= 0.24 so flying Wyvern shadows (8.5-13.5 m) stay inside ±42 m at sunrise/sunset.
  const sd = weather.active.sunDir;
  let lx = sd[0], ly = Math.max(0.24, sd[1]), lz = sd[2];
  const lLen = Math.hypot(lx, ly, lz) || 1;
  lx /= lLen; ly /= lLen; lz /= lLen;
  shadowLightDir[0] = lx; shadowLightDir[1] = ly; shadowLightDir[2] = lz;
  // Build light ortho basis in JS double precision (R = right, U = up, F = toward light = sL).
  let rx = -lz, ry = 0, rz = lx;
  const rLen = Math.hypot(rx, rz);
  if (rLen < 1e-4) { rx = 1; rz = 0; }
  else { rx /= rLen; rz /= rLen; }
  const ux = ly * rz - lz * ry;
  const uy = lz * rx - lx * rz;
  const uz = lx * ry - ly * rx;
  // Focus 15 m ahead of camera horizontally in world-space double precision.
  let hfx = camera.fx, hfz = camera.fz;
  const hfLen = Math.hypot(hfx, hfz) || 1;
  hfx /= hfLen; hfz /= hfLen;
  const focusLX = (camera.mode === 2 ? camera.x : player.x) + hfx * 15.0;
  const focusLZ = (camera.mode === 2 ? camera.z : player.z) + hfz * 15.0;
  const focusWX = focusLX + worldOrigin.originX;
  const focusWZ = focusLZ + worldOrigin.originZ;
  const focusWY = sampleTerrainHeightAndNormal(camera.mode === 2 ? camera.x : player.x, camera.mode === 2 ? camera.z : player.z);
  const texelWorld = (2.0 * SHADOW_EXTENT) / shadowSize;
  const lsX = Math.round((focusWX * rx + focusWY * ry + focusWZ * rz) / texelWorld) * texelWorld;
  const lsY = Math.round((focusWX * ux + focusWY * uy + focusWZ * uz) / texelWorld) * texelWorld;
  const lsZ = focusWX * lx + focusWY * ly + focusWZ * lz;
  const cWX = lsX * rx + lsY * ux + lsZ * lx;
  const cWY = lsX * ry + lsY * uy + lsZ * ly;
  const cWZ = lsX * rz + lsY * uz + lsZ * lz;
  const cLX = cWX - worldOrigin.originX;
  const cLY = cWY;
  const cLZ = cWZ - worldOrigin.originZ;
  shadowSnappedCenter[0] = cWX; shadowSnappedCenter[1] = cWY; shadowSnappedCenter[2] = cWZ;
  const invE = 1.0 / SHADOW_EXTENT;
  const invZ = -1.0 / SHADOW_DEPTH;
  const tx = -(cLX * rx + cLY * ry + cLZ * rz) * invE;
  const ty = -(cLX * ux + cLY * uy + cLZ * uz) * invE;
  const tz = -(cLX * lx + cLY * ly + cLZ * lz) * invZ;
  shadowVP[0] = rx * invE; shadowVP[1] = ux * invE; shadowVP[2] = lx * invZ; shadowVP[3] = 0;
  shadowVP[4] = ry * invE; shadowVP[5] = uy * invE; shadowVP[6] = ly * invZ; shadowVP[7] = 0;
  shadowVP[8] = rz * invE; shadowVP[9] = uz * invE; shadowVP[10] = lz * invZ; shadowVP[11] = 0;
  shadowVP[12] = tx;       shadowVP[13] = ty;       shadowVP[14] = tz;       shadowVP[15] = 1;
  shadowHasNaN = false;
  for (let i = 0; i < 16; i++) if (!Number.isFinite(shadowVP[i])) { shadowHasNaN = true; break; }
}
function initRainGeometry() {
  const data = new Float32Array(RAIN_CAP * 4);
  let seed = 0x2f6e2b;
  const rng = () => { seed = (Math.imul(1664525, seed) + 1013904223) >>> 0; return seed / 4294967296; };
  for (let i = 0; i < RAIN_NEAR; i++) {
    const o = i * 4;
    data[o] = (rng() - 0.5) * 34.0;
    data[o + 1] = rng() * 18.0;
    data[o + 2] = (rng() - 0.5) * 34.0;
    data[o + 3] = i / RAIN_NEAR;
  }
  for (let i = 0; i < RAIN_FAR; i++) {
    const o = (RAIN_NEAR + i) * 4;
    data[o] = (rng() - 0.5) * 88.0;
    data[o + 1] = rng() * 10.0;
    data[o + 2] = (rng() - 0.5) * 88.0;
    data[o + 3] = 1.0 + i / RAIN_FAR;
  }
  const geo = baseGeometry(new Float32Array(makePlane(1)), 2, [2]);
  rainVao = geo.vao;
  rainBuf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, rainBuf);
  gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
  gl.enableVertexAttribArray(1);
  gl.vertexAttribPointer(1, 4, gl.FLOAT, false, 16, 0);
  gl.vertexAttribDivisor(1, 1);
}
function uploadWeatherUniforms(u, p = weather.active) {
  if (u.uSunDir) gl.uniform3f(u.uSunDir, p.sunDir[0], p.sunDir[1], p.sunDir[2]);
  if (u.uSunColor) gl.uniform3f(u.uSunColor, p.sunColor[0], p.sunColor[1], p.sunColor[2]);
  if (u.uSkyZenith) gl.uniform3f(u.uSkyZenith, p.zenith[0], p.zenith[1], p.zenith[2]);
  if (u.uSkyHorizon) gl.uniform3f(u.uSkyHorizon, p.horizon[0], p.horizon[1], p.horizon[2]);
  if (u.uSkyHorizonSun) gl.uniform3f(u.uSkyHorizonSun, p.horizonSun[0], p.horizonSun[1], p.horizonSun[2]);
  if (u.uSkyMie) gl.uniform3f(u.uSkyMie, p.mieColor[0] * p.mieStrength, p.mieColor[1] * p.mieStrength, p.mieColor[2] * p.mieStrength);
  if (u.uSkyGround) gl.uniform3f(u.uSkyGround, p.groundBounce[0], p.groundBounce[1], p.groundBounce[2]);
  if (u.uSkyCloud) gl.uniform4f(u.uSkyCloud, p.cloudCover, p.cloudDarkness, p.cloudScale, p.sunDisc);
  if (u.uFogColor) gl.uniform3f(u.uFogColor, p.fogColor[0], p.fogColor[1], p.fogColor[2]);
  if (u.uFogSunColor) gl.uniform3f(u.uFogSunColor, p.fogSunColor[0], p.fogSunColor[1], p.fogSunColor[2]);
  if (u.uFogDensity) gl.uniform1f(u.uFogDensity, p.fogDensity);
  if (u.uWeatherParams) gl.uniform4f(u.uWeatherParams, p.wetness, p.rainIntensity, p.storminess, p.exposure);
  if (u.uGamma) gl.uniform1f(u.uGamma, displayGamma);
  if (u.uWind) gl.uniform4f(u.uWind, p.windDir[0], p.windDir[1], p.windStrength, weather.cloudPhase);
  if (u.uLightning) gl.uniform4f(u.uLightning, weather.lightningDir[0], weather.lightningDir[1], weather.lightningDir[2], weather.lightningFlash);
  if (u.uIblParams) gl.uniform4f(u.uIblParams, p.iblIntensity, weather.iblBlend, shadowActive ? p.shadowStrength : 0.0, p.shadowSoftness);
  if (u.uShadowVP) gl.uniformMatrix4fv(u.uShadowVP, false, shadowVP);
  if (u.uShadowTexel) gl.uniform2f(u.uShadowTexel, 1.0 / shadowSize, 1.0 / shadowSize);
}

// --- Offline procedural PBR textures (256x256 Uint8Array, tileable, mipmapped) ---
function pbrHash2(ix, iy, period, seed) {
  const x = ((ix % period) + period) % period;
  const y = ((iy % period) + period) % period;
  let h = Math.imul(x, 374761393) + Math.imul(y, 668265263) + Math.imul(seed, 1442695041);
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}
function pbrNoise2(u, v, freq, seed) {
  const x = u * freq, y = v * freq;
  const ix = Math.floor(x), iy = Math.floor(y);
  const fx = x - ix, fy = y - iy;
  const sx = fx * fx * (3 - 2 * fx), sy = fy * fy * (3 - 2 * fy);
  const a = pbrHash2(ix, iy, freq, seed), b = pbrHash2(ix + 1, iy, freq, seed);
  const c = pbrHash2(ix, iy + 1, freq, seed), d = pbrHash2(ix + 1, iy + 1, freq, seed);
  return mix(mix(a, b, sx), mix(c, d, sx), sy);
}
function pbrFbm(u, v, baseFreq, seed, octaves = 4) {
  let sum = 0, amp = 0.5, norm = 0, f = baseFreq;
  for (let i = 0; i < octaves; i++) {
    sum += pbrNoise2(u, v, f, seed + i * 17) * amp;
    norm += amp; amp *= 0.5; f *= 2;
  }
  return sum / norm;
}
function uploadTexRGBA(size, data, maxAniso) {
  const tex = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, size, size, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
  gl.generateMipmap(gl.TEXTURE_2D);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.REPEAT);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.REPEAT);
  if (maxAniso) {
    const ext = gl.getExtension('EXT_texture_filter_anisotropic');
    if (ext) gl.texParameterf(gl.TEXTURE_2D, ext.TEXTURE_MAX_ANISOTROPY_EXT, Math.min(4, maxAniso));
  }
  return tex;
}
function heightToNormalRGBA(size, hField, strength, roughFn) {
  const out = new Uint8Array(size * size * 4);
  const idx = (x, y) => ((y + size) % size) * size + ((x + size) % size);
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    const hl = hField[idx(x - 1, y)], hr = hField[idx(x + 1, y)];
    const hu = hField[idx(x, y - 1)], hd = hField[idx(x, y + 1)];
    let nx = (hl - hr) * strength, ny = (hu - hd) * strength, nz = 1;
    const inv = 1 / Math.hypot(nx, ny, nz);
    nx *= inv; ny *= inv; nz *= inv;
    const i = (y * size + x), o = i * 4;
    out[o] = clamp(Math.round((nx * 0.5 + 0.5) * 255), 0, 255);
    out[o + 1] = clamp(Math.round((ny * 0.5 + 0.5) * 255), 0, 255);
    out[o + 2] = roughFn ? clamp(Math.round(roughFn(i, hField[i]) * 255), 0, 255) : clamp(Math.round((nz * 0.5 + 0.5) * 255), 0, 255);
    out[o + 3] = clamp(Math.round((0.55 + hField[i] * 0.45) * 255), 0, 255);
  }
  return out;
}
function createPbrTextures() {
  const S = 256;
  const anisoExt = gl.getExtension('EXT_texture_filter_anisotropic');
  const maxAniso = anisoExt ? gl.getParameter(anisoExt.MAX_TEXTURE_MAX_ANISOTROPY_EXT) : 0;

  // Ground moss/grass + normal
  const gAlb = new Uint8Array(S * S * 4), gH = new Float32Array(S * S);
  for (let y = 0; y < S; y++) for (let x = 0; x < S; x++) {
    const u = x / S, v = y / S;
    const n1 = pbrFbm(u, v, 8, 11, 4);
    const n2 = pbrFbm(u, v, 24, 37, 3);
    const moss = smoothstep(0.32, 0.72, n1);
    const blade = smoothstep(0.45, 0.85, n2);
    const r = mix(0.24, 0.19, moss) + (blade - 0.5) * 0.08 + (n1 - 0.5) * 0.07;
    const g = mix(0.21, 0.27, moss) + (blade - 0.5) * 0.10 + (n1 - 0.5) * 0.07;
    const b = mix(0.14, 0.14, moss) + (n2 - 0.5) * 0.04;
    const o = (y * S + x) * 4;
    gAlb[o] = clamp(Math.round(r * 255), 0, 255);
    gAlb[o + 1] = clamp(Math.round(g * 255), 0, 255);
    gAlb[o + 2] = clamp(Math.round(b * 255), 0, 255);
    gAlb[o + 3] = clamp(Math.round((0.72 + n2 * 0.28) * 255), 0, 255);
    gH[y * S + x] = n1 * 0.55 + n2 * 0.45;
  }
  const gNorm = heightToNormalRGBA(S, gH, 3.2, (_, h) => 0.78 + (1 - h) * 0.2);

  // Riverbank pebbles & cliff rock albedo (alpha = roughness)
  const rAlb = new Uint8Array(S * S * 4);
  for (let y = 0; y < S; y++) for (let x = 0; x < S; x++) {
    const u = x / S, v = y / S;
    const n1 = pbrFbm(u, v, 10, 53, 4);
    const n2 = pbrFbm(u, v, 28, 71, 3);
    const peb = Math.sin(u * TAU * 12 + n1 * 5) * Math.sin(v * TAU * 12 + n2 * 5) * 0.5 + 0.5;
    const tone = mix(0.25, 0.44, n1 * 0.65 + peb * 0.35);
    const o = (y * S + x) * 4;
    rAlb[o] = clamp(Math.round((tone * 1.04) * 255), 0, 255);
    rAlb[o + 1] = clamp(Math.round((tone * 0.98) * 255), 0, 255);
    rAlb[o + 2] = clamp(Math.round((tone * 0.91) * 255), 0, 255);
    rAlb[o + 3] = clamp(Math.round((0.68 + (1 - peb) * 0.28) * 255), 0, 255);
  }

  // Carved ashlar stone albedo + normal
  const sAlb = new Uint8Array(S * S * 4), sH = new Float32Array(S * S);
  const rows = 4, cols = 2;
  for (let y = 0; y < S; y++) for (let x = 0; x < S; x++) {
    const u = x / S, v = y / S;
    const row = Math.floor(v * rows), shift = (row & 1) * 0.5;
    const bu = (u * cols + shift) % 1, bv = (v * rows) % 1;
    const edgeU = Math.min(bu, 1 - bu), edgeV = Math.min(bv, 1 - bv);
    const mortar = smoothstep(0.0, 0.045, Math.min(edgeU, edgeV));
    const grain = pbrFbm(u, v, 12, 91, 4);
    const crack = smoothstep(0.47, 0.50, Math.abs(pbrFbm(u, v, 6, 131, 3) - 0.5)) ? 1 : 0.6;
    const blkVar = pbrHash2(Math.floor(u * cols + shift), row, 8, 211) * 0.14 - 0.07;
    const shade = (0.38 + blkVar + (grain - 0.5) * 0.12) * (0.48 + 0.52 * mortar) * (0.72 + 0.28 * crack);
    const o = (y * S + x) * 4;
    sAlb[o] = clamp(Math.round((shade * 1.03) * 255), 0, 255);
    sAlb[o + 1] = clamp(Math.round((shade * 0.99) * 255), 0, 255);
    sAlb[o + 2] = clamp(Math.round((shade * 0.93) * 255), 0, 255);
    sAlb[o + 3] = clamp(Math.round((0.55 + mortar * 0.45) * 255), 0, 255);
    sH[y * S + x] = (grain * 0.32 + 0.68) * mortar * crack;
  }
  const sNorm = heightToNormalRGBA(S, sH, 4.5, (_, h) => 0.72 + (1 - h) * 0.24);

  // Furrowed dark bark albedo + normal
  const bAlb = new Uint8Array(S * S * 4), bH = new Float32Array(S * S);
  for (let y = 0; y < S; y++) for (let x = 0; x < S; x++) {
    const u = x / S, v = y / S;
    const ridge = pbrFbm(u * 2.5, v * 0.5, 8, 173, 4);
    const furrow = Math.sin(u * TAU * 10 + ridge * 4.5) * 0.5 + 0.5;
    const h = ridge * 0.45 + furrow * 0.55;
    const o = (y * S + x) * 4;
    bAlb[o] = clamp(Math.round((0.16 + h * 0.17) * 255), 0, 255);
    bAlb[o + 1] = clamp(Math.round((0.11 + h * 0.12) * 255), 0, 255);
    bAlb[o + 2] = clamp(Math.round((0.08 + h * 0.08) * 255), 0, 255);
    bAlb[o + 3] = clamp(Math.round((0.55 + h * 0.45) * 255), 0, 255);
    bH[y * S + x] = h;
  }
  const bNorm = heightToNormalRGBA(S, bH, 4.8, (_, h) => 0.80 + (1 - h) * 0.18);

  // Foliage / fern alpha-cutout leaf cluster texture
  const lAlb = new Uint8Array(S * S * 4);
  for (let y = 0; y < S; y++) for (let x = 0; x < S; x++) {
    const u = x / S, v = y / S;
    const dx = (u - 0.5) * 2, dy = (v - 0.5) * 2;
    const r = Math.hypot(dx, dy);
    const ang = Math.atan2(dy, dx);
    const n = pbrFbm(u, v, 10, 257, 3);
    const lobes = Math.sin(ang * 7 + n * 1.4) * 0.22 + Math.cos(ang * 3 - v * 4) * 0.14;
    const leafShape = 1 - smoothstep(0.55 + lobes, 0.78 + lobes, r);
    const subLeaf = pbrFbm(u, v, 20, 307, 2);
    const alpha = leafShape * smoothstep(0.24, 0.52, subLeaf + leafShape * 0.42);
    const shade = 0.62 + n * 0.55 + clamp(v * 0.25, 0, 0.25);
    const o = (y * S + x) * 4;
    lAlb[o] = clamp(Math.round(0.18 * shade * 255), 0, 255);
    lAlb[o + 1] = clamp(Math.round(0.32 * shade * 255), 0, 255);
    lAlb[o + 2] = clamp(Math.round(0.14 * shade * 255), 0, 255);
    lAlb[o + 3] = alpha > 0.35 ? 255 : 0;
  }

  // Tileable water ripple normal + foam noise
  const wH = new Float32Array(S * S), wFoam = new Float32Array(S * S);
  for (let y = 0; y < S; y++) for (let x = 0; x < S; x++) {
    const u = x / S, v = y / S;
    const n1 = pbrFbm(u, v, 6, 401, 4);
    const n2 = pbrFbm(u, v, 14, 449, 3);
    const w = Math.sin((u * 4 + v * 2) * TAU + n1 * 3.1) * 0.35
            + Math.cos((u * 2 - v * 6) * TAU + n2 * 2.6) * 0.30
            + (n2 - 0.5) * 0.75;
    wH[y * S + x] = w * 0.5 + 0.5;
    wFoam[y * S + x] = pbrFbm(u, v, 12, 509, 3);
  }
  const wNorm = heightToNormalRGBA(S, wH, 5.2, i => wFoam[i]);

  pbrTex = {
    groundGrass: uploadTexRGBA(S, gAlb, maxAniso),
    groundRock: uploadTexRGBA(S, rAlb, maxAniso),
    groundNormal: uploadTexRGBA(S, gNorm, maxAniso),
    stoneAlbedo: uploadTexRGBA(S, sAlb, maxAniso),
    stoneNormal: uploadTexRGBA(S, sNorm, maxAniso),
    barkAlbedo: uploadTexRGBA(S, bAlb, maxAniso),
    barkNormal: uploadTexRGBA(S, bNorm, maxAniso),
    leafAlbedo: uploadTexRGBA(S, lAlb, maxAniso),
    waterNormal: uploadTexRGBA(S, wNorm, maxAniso)
  };
}

// --- Procedural Environment Meshes (pos3, norm3, uv2, part1 = 9 floats/vertex) ---
function envTri(mesh, a, b, c, ua, ub, uc, part) {
  const ux = b[0]-a[0], uy = b[1]-a[1], uz = b[2]-a[2];
  const vx = c[0]-a[0], vy = c[1]-a[1], vz = c[2]-a[2];
  const nx = uy*vz - uz*vy, ny = uz*vx - ux*vz, nz = ux*vy - uy*vx;
  const inv = 1 / (Math.hypot(nx, ny, nz) || 1);
  mesh.push(a[0],a[1],a[2], nx*inv,ny*inv,nz*inv, ua[0],ua[1], part);
  mesh.push(b[0],b[1],b[2], nx*inv,ny*inv,nz*inv, ub[0],ub[1], part);
  mesh.push(c[0],c[1],c[2], nx*inv,ny*inv,nz*inv, uc[0],uc[1], part);
}
function envQuad(mesh, a, b, c, d, ua, ub, uc, ud, part) {
  envTri(mesh, a, b, c, ua, ub, uc, part);
  envTri(mesh, a, c, d, ua, uc, ud, part);
}
function envPrism(mesh, cx, y0, y1, cz, r0x, r0z, r1x, r1z, sides, part, uvScale = 1, twist = 0) {
  const lo = [], hi = [];
  for (let i = 0; i < sides; i++) {
    const a0 = i * TAU / sides, a1 = a0 + twist;
    lo.push([cx + Math.cos(a0)*r0x, y0, cz + Math.sin(a0)*r0z]);
    hi.push([cx + Math.cos(a1)*r1x, y1, cz + Math.sin(a1)*r1z]);
  }
  for (let i = 0; i < sides; i++) {
    const n = (i + 1) % sides;
    const u0 = (i / sides) * uvScale, u1 = ((i + 1) / sides) * uvScale;
    const v0 = y0 * uvScale * 0.45, v1 = y1 * uvScale * 0.45;
    envQuad(mesh, lo[i], hi[i], hi[n], lo[n], [u0,v0],[u0,v1],[u1,v1],[u1,v0], part);
  }
  for (let i = 1; i < sides - 1; i++) {
    envTri(mesh, hi[0], hi[i+1], hi[i], [0,0],[1,0],[1,1], part);
    envTri(mesh, lo[0], lo[i], lo[i+1], [0,0],[1,1],[1,0], part);
  }
}
function makePineMesh() {
  const m = [];
  // Tapered flared trunk (part 0 = bark)
  envPrism(m, 0, -0.35, 1.8, 0, 0.48, 0.48, 0.30, 0.30, 6, 0, 1.6);
  envPrism(m, 0, 1.8, 9.2, 0, 0.30, 0.30, 0.08, 0.08, 6, 0, 1.2);
  // 5 layered star-profile drooping pine bough tiers (part 1 = opaque pine foliage)
  const tiers = [
    [2.5, 5.2, 2.75, 0.65], [4.1, 6.9, 2.35, 0.50],
    [5.7, 8.4, 1.88, 0.36], [7.2, 9.9, 1.38, 0.22],
    [8.6, 11.4, 0.88, 0.04]
  ];
  const segs = 10;
  for (let t = 0; t < tiers.length; t++) {
    const [y0, y1, rad, topR] = tiers[t];
    const phaseOff = t * 0.35;
    for (let i = 0; i < segs; i++) {
      const a0 = i * TAU / segs + phaseOff, a1 = (i + 1) * TAU / segs + phaseOff;
      const r0 = rad * (i % 2 ? 0.64 : 1.0), r1 = rad * ((i + 1) % 2 ? 0.64 : 1.0);
      const drop0 = i % 2 ? 0.22 : -0.18, drop1 = (i + 1) % 2 ? 0.22 : -0.18;
      const p0 = [Math.cos(a0)*r0, y0 + drop0, Math.sin(a0)*r0];
      const p1 = [Math.cos(a1)*r1, y0 + drop1, Math.sin(a1)*r1];
      const pt0 = [Math.cos(a0)*topR, y1, Math.sin(a0)*topR];
      const pt1 = [Math.cos(a1)*topR, y1, Math.sin(a1)*topR];
      envQuad(m, p0, pt0, pt1, p1, [0,0],[0.3,1],[0.7,1],[1,0], 1);
      // Underside cap for thick layered silhouette
      envTri(m, [0, y0 + 0.15, 0], p0, p1, [0.5,0.5],[0,0],[1,0], 1);
    }
  }
  return m;
}
function makeOakMesh() {
  const m = [];
  envPrism(m, 0, -0.35, 2.2, 0, 0.62, 0.56, 0.38, 0.36, 6, 0, 1.8);
  envPrism(m, 0, 2.2, 4.6, 0, 0.38, 0.36, 0.20, 0.22, 6, 0, 1.2, 0.25);
  // 3 gnarled branches
  for (let i = 0; i < 3; i++) {
    const a = i * TAU / 3 + 0.4;
    const bx = Math.cos(a) * 1.45, bz = Math.sin(a) * 1.45;
    const pA = [Math.cos(a)*0.2, 3.2, Math.sin(a)*0.2];
    const pB = [bx, 5.2, bz];
    envTri(m, pA, [pA[0]-0.18,pA[1]+0.3,pA[2]+0.18], pB, [0,0],[0.5,0],[0.5,1], 0);
    envTri(m, pA, pB, [pA[0]+0.18,pA[1]+0.25,pA[2]-0.18], [0,0],[0.5,1],[1,0], 0);
  }
  // Clustered faceted foliage crowns (part 1) + crossed cutout cards (part 2)
  const blobs = [
    [0, 6.2, 0, 2.35, 1.85],
    [1.65, 5.3, 0.75, 1.65, 1.35],
    [-1.55, 5.5, 0.85, 1.70, 1.40],
    [0.25, 5.1, -1.65, 1.68, 1.35],
    [-0.95, 6.8, -0.55, 1.45, 1.15],
    [0.95, 6.5, 0.95, 1.35, 1.10]
  ];
  for (const [cx, cy, cz, rx, ry] of blobs) {
    envPrism(m, cx, cy - ry*0.65, cy + ry*0.2, cz, rx*0.72, rx*0.72, rx, rx*0.95, 6, 1, 1.0, 0.2);
    envPrism(m, cx, cy + ry*0.2, cy + ry*0.85, cz, rx, rx*0.95, rx*0.42, rx*0.42, 6, 1, 1.0, 0.4);
  }
  // Pure opaque oak crown (no alpha-cutout discard in envOpaque -> Hardware Early-Z friendly!).
  return m;
}
function makeStumpMesh() {
  const m = [];
  envPrism(m, 0, -0.35, 0.56, 0, 0.56, 0.56, 0.39, 0.39, 7, 0, 1.4);
  const sides = 7, topY = 0.57;
  for (let i = 1; i < sides - 1; i++) {
    const a0 = 0, a1 = i * TAU / sides, a2 = (i + 1) * TAU / sides;
    envTri(m,
      [Math.cos(a0)*0.39, topY, Math.sin(a0)*0.39],
      [Math.cos(a2)*0.39, topY, Math.sin(a2)*0.39],
      [Math.cos(a1)*0.39, topY, Math.sin(a1)*0.39],
      [0.5,0.5],[1,0],[0,1], 4);
  }
  return m;
}
function makeTreeLodMesh() {
  const m = [];
  for (let i = 0; i < 2; i++) {
    const a = i * Math.PI * 0.5;
    const dx = Math.cos(a) * 1.9, dz = Math.sin(a) * 1.9;
    envQuad(m, [-dx, -0.2, -dz], [-dx, 9.6, -dz], [dx, 9.6, dz], [dx, -0.2, dz],
      [0,0],[0,1],[1,1],[1,0], 2);
  }
  return m;
}
function makeEnvDebrisMesh() {
  const m = [];
  envPrism(m, 0, -0.5, 0.5, 0, 0.56, 0.52, 0.46, 0.48, 5, 0, 1.0, 0.12);
  const out = [];
  for (let i = 0; i < m.length; i += 9) {
    out.push(m[i], m[i+1], m[i+2], m[i+3], m[i+4], m[i+5], m[i+6], m[i+7]);
  }
  return out;
}
function makeBushMesh() {
  const m = [];
  for (let i = 0; i < 4; i++) {
    const a = i * Math.PI * 0.25;
    const dx = Math.cos(a) * 1.05, dz = Math.sin(a) * 1.05;
    envQuad(m, [-dx, -0.15, -dz], [-dx*1.12, 1.35, -dz*1.12], [dx*1.12, 1.35, dz*1.12], [dx, -0.15, dz],
      [0,0],[0,1],[1,1],[1,0], 2);
  }
  return m;
}
function makeRuinPillarMesh() {
  const m = [];
  envPrism(m, 0, -0.5, 0.48, 0, 1.02, 1.02, 0.94, 0.94, 4, 3, 1.2);
  envPrism(m, 0, 0.48, 3.85, 0, 0.72, 0.72, 0.64, 0.64, 8, 3, 1.8);
  envPrism(m, 0, 3.85, 4.35, 0, 0.66, 0.66, 0.92, 0.92, 4, 3, 1.0);
  // Subtle jagged top stones
  envPrism(m, 0.14, 4.35, 4.78, -0.1, 0.56, 0.48, 0.28, 0.34, 5, 3, 0.8);
  return m;
}
function makeRuinWallMesh() {
  const m = [];
  // Low broken carved wall block (length ~6.2 m along local X)
  envPrism(m, -1.65, -0.55, 2.75, 0, 1.65, 0.78, 1.55, 0.72, 4, 3, 2.2);
  envPrism(m, 1.55, -0.55, 1.65, 0.04, 1.60, 0.76, 1.38, 0.68, 4, 3, 1.8);
  envPrism(m, -2.55, 2.75, 3.65, -0.02, 0.68, 0.66, 0.48, 0.55, 4, 3, 1.2);
  return m;
}
function makeRuinMonolithMesh() {
  const m = [];
  envPrism(m, 0, -0.55, 1.45, 0, 0.68, 0.42, 0.58, 0.36, 4, 3, 1.1);
  envPrism(m, 0.03, 1.45, 2.95, 0, 0.56, 0.35, 0.18, 0.15, 4, 3, 1.1, 0.18);
  return m;
}
function envTriSeg(mesh, a, b, c, ua, ub, uc, part, segId) {
  const ux = b[0]-a[0], uy = b[1]-a[1], uz = b[2]-a[2];
  const vx = c[0]-a[0], vy = c[1]-a[1], vz = c[2]-a[2];
  const nx = uy*vz - uz*vy, ny = uz*vx - ux*vz, nz = ux*vy - uy*vx;
  const inv = 1 / (Math.hypot(nx, ny, nz) || 1);
  mesh.push(a[0],a[1],a[2], nx*inv,ny*inv,nz*inv, ua[0],ua[1], part, segId);
  mesh.push(b[0],b[1],b[2], nx*inv,ny*inv,nz*inv, ub[0],ub[1], part, segId);
  mesh.push(c[0],c[1],c[2], nx*inv,ny*inv,nz*inv, uc[0],uc[1], part, segId);
}
function envQuadSeg(mesh, a, b, c, d, ua, ub, uc, ud, part, segId) {
  envTriSeg(mesh, a, b, c, ua, ub, uc, part, segId);
  envTriSeg(mesh, a, c, d, ua, uc, ud, part, segId);
}
function envPrismSeg(mesh, cx, y0, y1, cz, r0x, r0z, r1x, r1z, sides, part, segId, uvScale = 1) {
  const lo = [], hi = [];
  for (let i = 0; i < sides; i++) {
    const a0 = i * TAU / sides;
    lo.push([cx + Math.cos(a0)*r0x, y0, cz + Math.sin(a0)*r0z]);
    hi.push([cx + Math.cos(a0)*r1x, y1, cz + Math.sin(a0)*r1z]);
  }
  for (let i = 0; i < sides; i++) {
    const n = (i + 1) % sides;
    const u0 = (i / sides) * uvScale, u1 = ((i + 1) / sides) * uvScale;
    const v0 = y0 * uvScale * 0.45, v1 = y1 * uvScale * 0.45;
    envQuadSeg(mesh, lo[i], hi[i], hi[n], lo[n], [u0,v0],[u0,v1],[u1,v1],[u1,v0], part, segId);
  }
  for (let i = 1; i < sides - 1; i++) {
    envTriSeg(mesh, hi[0], hi[i+1], hi[i], [0,0],[1,0],[1,1], part, segId);
    envTriSeg(mesh, lo[0], lo[i], lo[i+1], [0,0],[1,1],[1,0], part, segId);
  }
}
function makeBridgeMesh() {
  const m = [];
  const subPerSeg = 2;
  const totalSlices = BRIDGE_SEGS * subPerSeg;
  for (let i = 0; i < totalSlices; i++) {
    const segId = Math.floor(i / subPerSeg);
    const u0 = -BRIDGE_HALF_SPAN + (2 * BRIDGE_HALF_SPAN * i) / totalSlices;
    const u1 = -BRIDGE_HALF_SPAN + (2 * BRIDGE_HALF_SPAN * (i + 1)) / totalSlices;
    const t0 = u0 / BRIDGE_HALF_SPAN, t1 = u1 / BRIDGE_HALF_SPAN;
    const y0 = BRIDGE_CROWN_Y - BRIDGE_ARCH_DROP * t0 * t0;
    const y1 = BRIDGE_CROWN_Y - BRIDGE_ARCH_DROP * t1 * t1;
    const thick = 0.58;
    const pt = (u, v, y) => [
      BRIDGE_X + BRIDGE_UX * u + BRIDGE_TX * v,
      y,
      BRIDGE_Z + BRIDGE_UZ * u + BRIDGE_TZ * v
    ];
    const hw = BRIDGE_HALF_WIDTH;
    envQuadSeg(m, pt(u0,-hw,y0), pt(u1,-hw,y1), pt(u1,hw,y1), pt(u0,hw,y0),
      [i*0.5,0],[(i+1)*0.5,0],[(i+1)*0.5,2],[i*0.5,2], 3, segId);
    envQuadSeg(m, pt(u0,hw,y0-thick), pt(u1,hw,y1-thick), pt(u1,-hw,y1-thick), pt(u0,-hw,y0-thick),
      [i*0.5,0],[(i+1)*0.5,0],[(i+1)*0.5,2],[i*0.5,2], 3, segId);
    envQuadSeg(m, pt(u0,-hw,y0-thick), pt(u0,-hw,y0), pt(u1,-hw,y1), pt(u1,-hw,y1-thick),
      [i*0.5,0],[i*0.5,0.4],[(i+1)*0.5,0.4],[(i+1)*0.5,0], 3, segId);
    envQuadSeg(m, pt(u1,hw,y1-thick), pt(u1,hw,y1), pt(u0,hw,y0), pt(u0,hw,y0-thick),
      [(i+1)*0.5,0],[(i+1)*0.5,0.4],[i*0.5,0.4],[i*0.5,0], 3, segId);
    if (i % subPerSeg === 0) {
      envQuadSeg(m, pt(u0,-hw,y0-thick), pt(u0,hw,y0-thick), pt(u0,hw,y0), pt(u0,-hw,y0),
        [0,0],[2,0],[2,0.4],[0,0.4], 3, segId);
    }
    if (i % subPerSeg === subPerSeg - 1) {
      envQuadSeg(m, pt(u1,hw,y1-thick), pt(u1,-hw,y1-thick), pt(u1,-hw,y1), pt(u1,hw,y1),
        [0,0],[2,0],[2,0.4],[0,0.4], 3, segId);
    }
    for (const side of [-1, 1]) {
      const vOut = side * (hw + 0.05), vIn = side * (hw - 0.34);
      const curbH = (i % 3 === 1 && side < 0) ? 0.28 : 0.62;
      envQuadSeg(m, pt(u0,vIn,y0), pt(u0,vIn,y0+curbH), pt(u1,vIn,y1+curbH), pt(u1,vIn,y1),
        [i*0.4,0],[i*0.4,0.4],[(i+1)*0.4,0.4],[(i+1)*0.4,0], 3, segId);
      envQuadSeg(m, pt(u1,vOut,y1), pt(u1,vOut,y1+curbH), pt(u0,vOut,y0+curbH), pt(u0,vOut,y0),
        [(i+1)*0.4,0],[(i+1)*0.4,0.4],[i*0.4,0.4],[i*0.4,0], 3, segId);
      envQuadSeg(m, pt(u0,vIn,y0+curbH), pt(u0,vOut,y0+curbH), pt(u1,vOut,y1+curbH), pt(u1,vIn,y1+curbH),
        [i*0.4,0],[i*0.4,0.3],[(i+1)*0.4,0.3],[(i+1)*0.4,0], 3, segId);
    }
  }
  for (const [px, pz] of PIER_POSITIONS) {
    envPrismSeg(m, px, RIVER_WATER_Y - 2.3, BRIDGE_CROWN_Y - 0.22, pz, 0.72, 0.72, 0.64, 0.64, 6, 3, 7, 1.4);
  }
  const gateU = -10.5;
  const lY0 = BRIDGE_CROWN_Y - 0.4 + 4.35, lY1 = lY0 + 0.72, w = 0.62;
  const p = (side, yOff, uOff) => [
    BRIDGE_X + BRIDGE_UX*(gateU+uOff) + BRIDGE_TX*side, yOff, BRIDGE_Z + BRIDGE_UZ*(gateU+uOff) + BRIDGE_TZ*side
  ];
  envQuadSeg(m, p(-4.1,lY0,-w), p(-4.1,lY1,-w), p(4.1,lY1,-w), p(4.1,lY0,-w), [0,0],[0,0.5],[3,0.5],[3,0], 3, 6);
  envQuadSeg(m, p(4.1,lY0,w), p(4.1,lY1,w), p(-4.1,lY1,w), p(-4.1,lY0,w), [3,0],[3,0.5],[0,0.5],[0,0], 3, 6);
  envQuadSeg(m, p(-4.1,lY1,-w), p(-4.1,lY1,w), p(4.1,lY1,w), p(4.1,lY1,-w), [0,0],[0,0.5],[3,0.5],[3,0], 3, 6);
  envQuadSeg(m, p(-4.1,lY0,w), p(-4.1,lY0,-w), p(4.1,lY0,-w), p(4.1,lY0,w), [0,0],[0,0.5],[3,0.5],[3,0], 3, 6);
  return baseGeometry(new Float32Array(m), 10, [3,3,2,1,1]);
}
function makeEnvDynamicBatch(vertices, capacity) {
  const geo = baseGeometry(new Float32Array(vertices), 9, [3,3,2,1]);
  const stride = 12;
  const data = new Float32Array(capacity * stride);
  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, data.byteLength, gl.DYNAMIC_DRAW);
  for (let k = 0; k < 3; k++) {
    gl.enableVertexAttribArray(4 + k);
    gl.vertexAttribPointer(4 + k, 4, gl.FLOAT, false, stride * 4, k * 16);
    gl.vertexAttribDivisor(4 + k, 1);
  }
  return { vao: geo.vao, length: geo.length, data, buffer: buf, count: 0, stride };
}
function pushEnvInstance(batch, px, py, pz, sXZ, yawAng, sY, seed, flag, dirX, dirZ, fallA, jig) {
  const i = batch.count * batch.stride;
  if (i + batch.stride > batch.data.length) return;
  batch.count++;
  const d = batch.data;
  d[i] = px; d[i+1] = py; d[i+2] = pz; d[i+3] = sXZ;
  d[i+4] = yawAng; d[i+5] = sY; d[i+6] = seed; d[i+7] = flag;
  d[i+8] = dirX; d[i+9] = dirZ; d[i+10] = fallA; d[i+11] = jig;
}
function makeDebrisBatch(vertices, capacity) {
  const geo = baseGeometry(new Float32Array(vertices), 8, [3,3,2]);
  const stride = 12;
  const data = new Float32Array(capacity * stride);
  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, data.byteLength, gl.DYNAMIC_DRAW);
  for (let k = 0; k < 3; k++) {
    gl.enableVertexAttribArray(3 + k);
    gl.vertexAttribPointer(3 + k, 4, gl.FLOAT, false, stride * 4, k * 16);
    gl.vertexAttribDivisor(3 + k, 1);
  }
  return { vao: geo.vao, length: geo.length, data, buffer: buf, count: 0, stride };
}
function makeWaterGridMesh() {
  const N = WATER_N;
  const verts = new Float32Array(N * N * 2);
  const indices = new Uint32Array((N - 1) * (N - 1) * 6);
  let p = 0;
  for (let iz = 0; iz < N; iz++) for (let ix = 0; ix < N; ix++) {
    verts[p++] = ix / (N - 1);
    verts[p++] = iz / (N - 1);
  }
  let q = 0;
  for (let iz = 0; iz < N - 1; iz++) for (let ix = 0; ix < N - 1; ix++) {
    const a = iz * N + ix, b = a + 1, c = a + N;
    indices[q++] = a; indices[q++] = c; indices[q++] = b;
    indices[q++] = b; indices[q++] = c; indices[q++] = c + 1;
  }
  return baseGeometry(verts, 2, [2], indices);
}

// =========================================================================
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
let propCount = 0, propFreeCount = 0;
const fallingProps = new Uint16Array(128);
let fallingCount = 0;
const destroyedPropIds = new Set();
const stumpPropIds = new Set();
const loadedChunks = new Map();
let lastStreamCX = 999999, lastStreamCZ = 999999;
let centralGatePillarIdx = [-1, -1];
let envBatches = [], debrisBatch = null;

function propHashKey(cx, cz) {
  return (cx + 16384) * 32768 + (cz + 16384);
}
function allocProp(id, type, mat, px, py, pz, sXZ, sY, yawAng, seed, maxHp, chunkKey) {
  let idx;
  if (propFreeCount > 0) idx = propFree[--propFreeCount];
  else if (propCount < PROP_CAP) idx = propCount++;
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
function attachPropObs(idx, oid) {
  if (oid < 0 || propObsCount[idx] >= 6) return;
  propObsList[idx * 6 + propObsCount[idx]++] = oid;
}
function clearPropObs(idx) {
  const n = propObsCount[idx];
  for (let k = 0; k < n; k++) deactivateObstacle(propObsList[idx * 6 + k]);
  propObsCount[idx] = 0;
}
function freeProp(idx) {
  clearPropObs(idx);
  propType[idx] = 255;
  propFree[propFreeCount++] = idx;
}

function shatterRuinProp(idx, hitX, hitZ, power) {
  const px = propX[idx], py = propY[idx], pz = propZ[idx];
  const type = propType[idx], sXZ = propScaleXZ[idx], sY = propScaleY[idx];
  propState[idx] = P_DESTROYED;
  destroyedPropIds.add(propId[idx]);
  clearPropObs(idx);
  destroyedStoneCount++;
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
  emitGpuBurst(px, py + 1.5 * sY, pz, 16, 4);
  shakeAt(px, pz, 0.14, 14);
  playSfx(SFX_STONE_BREAK, px, pz);
  if (bridgeLintelIntact && (idx === centralGatePillarIdx[0] || idx === centralGatePillarIdx[1])) {
    bridgeLintelIntact = 0;
    bridgeMask[6] = 0;
    destroyedStoneCount++;
    const gX = (BRIDGE_X + BRIDGE_UX * -10.5) - worldOrigin.originX;
    const gZ = (BRIDGE_Z + BRIDGE_UZ * -10.5) - worldOrigin.originZ;
    emitGpuBurst(gX, BRIDGE_CROWN_Y + 4.3, gZ, 16, 4);
    for (let j = 0; j < 14; j++) {
      spawnDebrisPiece(gX + (Math.random()-0.5)*6, BRIDGE_CROWN_Y + 4.2, gZ + (Math.random()-0.5)*2,
        (Math.random()-0.5)*4, 1+Math.random()*3, (Math.random()-0.5)*4,
        j%2 ? DEBRIS_STONE_SLAB : DEBRIS_STONE_BLOCK, 0.38+Math.random()*0.28, 9.0);
    }
  }
}

function shatterBushProp(idx, hitX, hitZ, power) {
  const px = propX[idx], py = propY[idx], pz = propZ[idx];
  propState[idx] = P_DESTROYED;
  destroyedPropIds.add(propId[idx]);
  destroyedTreeCount++;
  for (let j = 0; j < 6; j++) {
    const a = Math.random() * TAU, spd = 1.5 + Math.random() * 3.2;
    spawnDebrisPiece(px, py + 0.55, pz, Math.cos(a)*spd, 2.0+Math.random()*2.5, Math.sin(a)*spd, DEBRIS_TWIG, 0.25+Math.random()*0.2, 5.5);
  }
  emitGpuBurst(px, py + 0.7, pz, 12, 6);
}

function damagePropByIdx(idx, amount, hitX, hitZ, power = 320) {
  if (idx < 0 || idx >= propCount || propType[idx] === 255 || propState[idx] !== P_INTACT) return;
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
    fallingProps[fallingCount++] = idx;
    playSfx(SFX_WOOD_CRACK, propX[idx], propZ[idx]);
    emitGpuBurst(propX[idx], propY[idx] + 1.1, propZ[idx], 8, 6);
  }
}

function damagePropsInRadius(px, pz, radius, baseDmg, power) {
  const r2 = radius * radius;
  for (let i = 0; i < propCount; i++) {
    if (propType[i] === 255 || propState[i] !== P_INTACT) continue;
    const dx = propX[i] - px, dz = propZ[i] - pz;
    const d2 = dx * dx + dz * dz;
    if (d2 > r2) continue;
    const d = Math.sqrt(d2);
    const falloff = 1 - smoothstep(radius * 0.2, radius, d) * 0.72;
    damagePropByIdx(i, baseDmg * falloff, px, pz, power);
  }
}

function damageBridgeSegment(seg, amount, hitX, hitZ) {
  if (seg < 0 || seg >= BRIDGE_SEGS || !bridgeSegIntact[seg]) return;
  bridgeSegHp[seg] -= amount;
  bridgeSegJiggle[seg] = 1.0;
  if (bridgeSegHp[seg] > 0) return;
  bridgeSegIntact[seg] = 0;
  bridgeMask[seg] = 0;
  destroyedBridgeCount++;
  const uCenter = -BRIDGE_HALF_SPAN + (seg + 0.5) * BRIDGE_SEG_LEN;
  const cx = BRIDGE_X + BRIDGE_UX * uCenter - worldOrigin.originX;
  const cz = BRIDGE_Z + BRIDGE_UZ * uCenter - worldOrigin.originZ;
  const deckY = BRIDGE_CROWN_Y - BRIDGE_ARCH_DROP * (uCenter / BRIDGE_HALF_SPAN) ** 2;
  const os = bridgeSegObsStart[seg], on = bridgeSegObsCount[seg];
  for (let k = 0; k < on; k++) deactivateObstacle(os + k);
  if (Math.hypot(player.x - cx, player.z - cz) < 4.5 && player.y > sampleBedHeightAndNormal(player.x, player.z) + 0.3) {
    playerGrounded = false;
    player.vy = Math.min(player.vy, -0.8);
  }
  for (let i = 0; i < activeCount; i++) {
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
  syncWaterTerrain(cx, cz, 4.8);
  emitGpuBurst(cx, RIVER_WATER_Y + 0.12, cz, 22, 3);
  emitGpuBurst(cx, deckY + 0.25, cz, 12, 4);
  shakeAt(cx, cz, 0.22, 18);
  playSfx(SFX_STONE_BREAK, cx, cz);
  playSfx(SFX_WATER_SPLASH, cx, cz);
  announce(`Segmen jembatan ${seg + 1} runtuh!`);
}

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

function stepProps(dt) {
  for (let i = 0; i < 8; i++) if (bridgeSegJiggle[i] > 0) bridgeSegJiggle[i] = Math.max(0, bridgeSegJiggle[i] - dt * 3.8);
  for (let i = 0; i < propCount; i++) {
    if (propHitJiggle[i] > 0) propHitJiggle[i] = Math.max(0, propHitJiggle[i] - dt * 4.2);
  }
  for (let k = fallingCount - 1; k >= 0; k--) {
    const idx = fallingProps[k];
    if (propType[idx] === 255 || propState[idx] !== P_FALLING) {
      fallingProps[k] = fallingProps[--fallingCount];
      continue;
    }
    propFallAngVel[idx] += Math.sin(Math.max(0.24, propFallAngle[idx])) * 7.6 * dt;
    propFallAngle[idx] += propFallAngVel[idx] * dt;
    if (propFallAngle[idx] >= 1.48) {
      propState[idx] = P_STUMP;
      destroyedTreeCount++;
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
        if (!splashed && waterDepthAt(lx, lz) > 0.08) {
          splashed = true;
          emitGpuBurst(lx, RIVER_WATER_Y + 0.14, lz, 22, 3);
          playSfx(SFX_WATER_SPLASH, lx, lz);
        }
      }
      emitGpuBurst(px + dx * 4.5 * sY, py + 0.8, pz + dz * 4.5 * sY, 16, 6);
      emitGpuBurst(px + dx * 4.0 * sY, py + 0.5, pz + dz * 4.0 * sY, 8, 4);
      shakeAt(px + dx * 4.0, pz + dz * 4.0, 0.10, 12);
      playSfx(SFX_WOOD_CRACK, px + dx * 3.0, pz + dz * 3.0);
      fallingProps[k] = fallingProps[--fallingCount];
    }
  }
}

function chunkRng(seed) {
  let s = seed >>> 0;
  return () => { s = (Math.imul(1664525, s) + 1013904223) >>> 0; return s / 4294967296; };
}
function spawnStreamChunk(cx, cz) {
  const key = propHashKey(cx, cz);
  if (loadedChunks.has(key)) return;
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
    if (waterDepthAt(lx, lz) > 0.04) continue;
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
    if (waterDepthAt(lx, lz) > 0.04) continue;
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
      if (waterDepthAt(lx, lz) <= 0.04) {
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
  propCount = propFreeCount = fallingCount = 0;
  loadedChunks.clear();
  lastStreamCX = lastStreamCZ = 999999;
  treeCount = ruinCount = bushCount = 0;
  bridgeSegIntact.fill(1);
  bridgeSegHp.fill(BRIDGE_SEG_MAX_HP);
  bridgeSegJiggle.fill(0);
  bridgeMask.fill(1);
  bridgeLintelIntact = 1; bridgeLintelHp = BRIDGE_LINTEL_MAX_HP;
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
  ruinCount++;

  const addPillar = (px, pz, scale, yawAng, seed) => {
    const py = sampleBedHeightAndNormal(px, pz);
    const idx = allocProp(nextCentralId++, PROP_PILLAR, MAT_STONE, px, py, pz, scale, scale, yawAng, seed, 120, CENTRAL_CHUNK_KEY);
    if (idx >= 0 && propState[idx] === P_INTACT) {
      attachPropObs(idx, addObstacle(px, pz, 0.85 * scale, py + 4.4 * scale, OBS_RUIN, idx));
    }
    ruinPoints.push([px, py, pz]);
    ruinCount++;
    return idx;
  };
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
    ruinCount++;
    return idx;
  };
  const addMonolith = (px, pz, scale, yawAng, seed) => {
    const py = sampleBedHeightAndNormal(px, pz);
    const idx = allocProp(nextCentralId++, PROP_MONOLITH, MAT_STONE, px, py, pz, scale, scale, yawAng, seed, 90, CENTRAL_CHUNK_KEY);
    if (idx >= 0 && propState[idx] === P_INTACT) {
      attachPropObs(idx, addObstacle(px, pz, 0.65 * scale, py + 2.9 * scale, OBS_RUIN, idx));
    }
    ruinPoints.push([px, py, pz]);
    ruinCount++;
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
    if (waterDepthAt(px, pz) > 0.05 || isOnBridgeWorld(px, pz)) continue;
    let blocked = false;
    for (const [apx, apz] of portalAnchors) if (distance2(px - apx, pz - apz) < 42) blocked = true;
    if (blocked) continue;
    addMonolith(px, pz, 0.8 + rng() * 0.55, rng() * TAU, rng());
  }

  const treePositions = [];
  const tryPlaceTree = (px, pz, minSpacing) => {
    const dist = Math.hypot(px, pz);
    if (dist < 22.5 || dist > 113) return false;
    if (waterDepthAt(px, pz) > 0.02 || isOnBridgeWorld(px, pz)) return false;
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
    treeCount++;
    return true;
  };
  for (let attempt = 0; attempt < 900 && treeCount < 82; attempt++) {
    const a = rng() * TAU, rad = 24 + rng() * 28;
    tryPlaceTree(Math.cos(a) * rad, Math.sin(a) * rad, 5.2);
  }
  for (let attempt = 0; attempt < 2400 && treeCount < 355; attempt++) {
    const a = rng() * TAU, rad = 50 + Math.sqrt(rng()) * 62;
    tryPlaceTree(Math.cos(a) * rad, Math.sin(a) * rad, 4.1);
  }
  for (let attempt = 0; attempt < 900 && bushCount < 180; attempt++) {
    let px, pz;
    if (bushCount < 110 && treePositions.length) {
      const [tx, tz] = treePositions[Math.floor(rng() * treePositions.length)];
      const a = rng() * TAU, d = 1.6 + rng() * 3.8;
      px = tx + Math.cos(a) * d; pz = tz + Math.sin(a) * d;
    } else {
      pz = (rng() - 0.5) * 140;
      const side = rng() < 0.5 ? -1 : 1;
      px = riverCenterX(pz) + side * (riverHalfWidth(pz) + 1.2 + rng() * 3.8);
    }
    if (Math.hypot(px, pz) < 18 || waterDepthAt(px, pz) > 0.02 || isOnBridgeWorld(px, pz)) continue;
    const py = sampleBedHeightAndNormal(px, pz) - 0.05;
    const sc = 0.72 + rng() * 0.85;
    const idx = allocProp(nextCentralId++, PROP_BUSH, MAT_BUSH, px, py, pz, sc, sc * (0.75 + rng() * 0.45), rng() * TAU, rng(), 30, CENTRAL_CHUNK_KEY);
    if (idx >= 0) bushCount++;
  }
  return ruinPoints;
}

function restoreAllDestructibles() {
  destroyedPropIds.clear();
  stumpPropIds.clear();
  destroyedTreeCount = destroyedBridgeCount = destroyedStoneCount = 0;
  populateCentralProps();
}

function initEnvironment() {
  const ruinPoints = populateCentralProps();
  envBatches = [
    makeEnvDynamicBatch(makePineMesh(), 640),
    makeEnvDynamicBatch(makeOakMesh(), 420),
    makeEnvDynamicBatch(makeBushMesh(), 420),
    makeEnvDynamicBatch(makeRuinPillarMesh(), 120),
    makeEnvDynamicBatch(makeRuinWallMesh(), 40),
    makeEnvDynamicBatch(makeRuinMonolithMesh(), 160),
    makeEnvDynamicBatch(makeStumpMesh(), 260),
    makeEnvDynamicBatch(makeTreeLodMesh(), 640)
  ];
  bridgeMesh = makeBridgeMesh();
  riverMesh = makeWaterGridMesh();
  initWaterSolver();

  let seed = 0x71e49a;
  const rng = () => { seed = (Math.imul(1664525, seed) + 1013904223) >>> 0; return seed / 4294967296; };
  let slot = 0;
  for (let i = 0; i < 720; i++, slot++) {
    const o = slot * GPU_PART_FLOATS;
    const px = (rng() - 0.5) * 136, pz = (rng() - 0.5) * 136;
    const py = 0.8 + rng() * 11.5;
    gpuPartData[o] = px; gpuPartData[o+1] = py; gpuPartData[o+2] = pz; gpuPartData[o+3] = 0;
    gpuPartData[o+4] = 0.65 + (rng() - 0.5) * 0.55; gpuPartData[o+5] = -0.18 - rng() * 0.22; gpuPartData[o+6] = 0.35 + (rng() - 0.5) * 0.45; gpuPartData[o+7] = 12;
    gpuPartData[o+8] = 0; gpuPartData[o+9] = rng(); gpuPartData[o+10] = 0.08 + rng() * 0.11; gpuPartData[o+11] = 1;
  }
  for (let i = 0; i < 160; i++, slot++) {
    const o = slot * GPU_PART_FLOATS;
    const pz = (rng() - 0.5) * 130;
    const sl = riverSlopeX(pz), len = Math.hypot(sl, 1);
    const px = riverCenterX(pz) + (rng() - 0.5) * riverHalfWidth(pz) * 1.45;
    gpuPartData[o] = px; gpuPartData[o+1] = RIVER_WATER_Y + 0.16 + rng() * 0.28; gpuPartData[o+2] = pz; gpuPartData[o+3] = 0;
    gpuPartData[o+4] = (sl / len) * 1.15; gpuPartData[o+5] = 0; gpuPartData[o+6] = (1 / len) * 1.15; gpuPartData[o+7] = 9;
    gpuPartData[o+8] = 1; gpuPartData[o+9] = rng(); gpuPartData[o+10] = 1.15 + rng() * 1.05; gpuPartData[o+11] = 1;
  }
  for (let i = 0; i < 120; i++, slot++) {
    const o = slot * GPU_PART_FLOATS;
    const rp = ruinPoints[i % ruinPoints.length];
    gpuPartData[o] = rp[0] + (rng() - 0.5) * 2.2;
    gpuPartData[o+1] = rp[1] + 0.3 + rng() * 1.4;
    gpuPartData[o+2] = rp[2] + (rng() - 0.5) * 2.2;
    gpuPartData[o+3] = 0;
    gpuPartData[o+4] = 0; gpuPartData[o+5] = 0.65; gpuPartData[o+6] = 0; gpuPartData[o+7] = 6;
    gpuPartData[o+8] = 2; gpuPartData[o+9] = rng(); gpuPartData[o+10] = 0.09 + rng() * 0.09; gpuPartData[o+11] = 1;
  }
  const gpGeo = baseGeometry(new Float32Array(makePlane(1)), 2, [2]);
  gpuPartVao = gpGeo.vao;
  gpuPartBuf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, gpuPartBuf);
  gl.bufferData(gl.ARRAY_BUFFER, gpuPartData, gl.DYNAMIC_DRAW);
  for (let i = 0; i < 3; i++) {
    gl.enableVertexAttribArray(1 + i);
    gl.vertexAttribPointer(1 + i, 4, gl.FLOAT, false, GPU_PART_FLOATS * 4, i * 16);
    gl.vertexAttribDivisor(1 + i, 1);
  }
}

function initGraphics() {
  probeIblFormat();
  atmosphereGLSL = buildAtmosphereGLSL(iblUseRgbM);
  const weatherUniforms = ['uSunDir','uSunColor','uSkyZenith','uSkyHorizon','uSkyHorizonSun','uSkyMie','uSkyGround','uSkyCloud','uFogColor','uFogSunColor','uFogDensity','uWeatherParams','uGamma','uWind','uLightning','uIblParams','uIblA','uIblB','uShadowMap','uShadowVP','uShadowTexel'];
  createPbrTextures();
  programs = {
    iblSkyBake:makeProgram('IBL Sky Bake',iblBakeVS,buildIblSkyBakeFS(iblUseRgbM),weatherUniforms),
    iblPrefilter:makeProgram('IBL Prefilter',iblBakeVS,buildIblPrefilterFS(iblUseRgbM),['uSrcTex','uSrcLevel','uSpread']),
    sky:makeProgram('Langit',skyVS,buildSkyFS(),['uForward','uRight','uUp','uSpread',...weatherUniforms]),
    terrain:makeProgram('Medan',terrainVS,buildTerrainFS(),['uVP','uEye','uOrigin','uClipCenter','uMode','uFarDelta','uDeltaBounds','uDeltaOrigin','uBridgeMask','uGroundGrass','uGroundRock','uGroundNormal','uWaterFlow','uWaterOrigin',...weatherUniforms]),
    envOpaque:makeProgram('Hutan & Reruntuhan Opaque',envVS,buildEnvOpaqueFS(),['uVP','uEye','uTime','uOrigin','uIsBridge','uBridgeMask','uBridgeJiggle','uStoneAlbedo','uStoneNormal','uBarkAlbedo','uBarkNormal','uLeafAlbedo',...weatherUniforms]),
    envCutout:makeProgram('Semak Cutout',envVS,buildEnvCutoutFS(),['uVP','uEye','uTime','uOrigin','uIsBridge','uBridgeMask','uBridgeJiggle','uLeafAlbedo',...weatherUniforms]),
    bridge:makeProgram('Jembatan Modular',bridgeVS,buildEnvOpaqueFS(),['uVP','uEye','uTime','uOrigin','uBridgeMask','uBridgeJiggle','uStoneAlbedo','uStoneNormal','uBarkAlbedo','uBarkNormal','uLeafAlbedo',...weatherUniforms]),
    debris:makeProgram('Puing 3D',debrisVS,buildDebrisFS(),['uVP','uEye','uStoneAlbedo','uStoneNormal','uBarkAlbedo','uBarkNormal',...weatherUniforms]),
    water:makeProgram('Sungai Dinamis',waterVS,buildWaterFS(),['uVP','uEye','uTime','uOrigin','uWaterOrigin','uFarDelta','uDeltaBounds','uDeltaOrigin','uBridgeMask','uWaterFlow','uWaterNormal','uPiers',...weatherUniforms]),
    gpuPart:makeProgram('GPU Particles',gpuPartVS,gpuPartFS,['uVP','uEye','uTime','uOrigin','uRight','uUp','uWind']),
    actor:makeProgram('Karakter',actorVS,buildActorFS(),['uVP','uEye','uHeroArm','uHeroJoints','uFirstPerson',...weatherUniforms]),
    ground:makeProgram('Efek permukaan',groundVS,buildGroundFS(),['uVP','uEye','uTime','uOrigin','uFarDelta','uDeltaBounds','uDeltaOrigin','uBridgeMask',...weatherUniforms]),
    portal:makeProgram('Portal',billboardVS,buildPortalFS(),['uVP','uEye','uTime',...weatherUniforms]),
    sprite:makeProgram('Partikel',billboardVS,buildSpriteFS(),['uVP','uEye','uRight','uUp',...weatherUniforms]),
    health:makeProgram('HP Bos',bossBarVS,bossBarFS,['uVP','uRight','uUp']),
    terrainShadow:makeProgram('Shadow Medan',terrainShadowVS,shadowEmptyFS,['uShadowVP','uOrigin','uClipCenter','uMode','uFarDelta','uDeltaBounds','uDeltaOrigin','uBridgeMask']),
    envShadow:makeProgram('Shadow Env',envShadowVS,shadowEmptyFS,['uShadowVP','uTime','uWind']),
    bridgeShadow:makeProgram('Shadow Jembatan',bridgeShadowVS,shadowEmptyFS,['uShadowVP','uOrigin','uBridgeMask']),
    debrisShadow:makeProgram('Shadow Puing',debrisShadowVS,shadowEmptyFS,['uShadowVP']),
    actorShadow:makeProgram('Shadow Karakter',actorShadowVS,shadowEmptyFS,['uShadowVP','uHeroArm','uHeroJoints','uFirstPerson']),
    rain:makeProgram('Hujan GPU',rainVS,rainFS,['uVP','uEye','uRight','uWind','uWeatherParams','uTime','uOrigin','uFarDelta','uDeltaBounds','uDeltaOrigin','uBridgeMask','uLightning','uFogColor'])
  };
  const plane = makePlane(1);
  geometry = {
    sky: gl.createVertexArray(),
    terrain: makeRing0Geometry(),
    outerRings: makeOuterRingsGeometry(),
    detail: detailedTerrainGeometry()
  };
  initDeltaTexture(gl);
  waterFlowTex = gl.createTexture();
  gl.activeTexture(gl.TEXTURE10);
  gl.bindTexture(gl.TEXTURE_2D, waterFlowTex);
  gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, WATER_N, WATER_N);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  // Allocate offscreen IBL textures (units 11/12) & bake initial weather preset (Senja).
  iblQuadVao = gl.createVertexArray();
  iblFBO = gl.createFramebuffer();
  iblTexA = createIblTexture();
  iblTexB = createIblTexture();
  iblReady = true;
  const initQ = $('quality').value;
  setupShadowResources(initQ === 'Medium' ? 1024 : 2048);
  initRainGeometry();
  // Bind static PBR textures to fixed units 1..9 once
  const texUnits = [
    pbrTex.groundGrass, pbrTex.groundRock, pbrTex.groundNormal,
    pbrTex.stoneAlbedo, pbrTex.stoneNormal, pbrTex.barkAlbedo,
    pbrTex.barkNormal, pbrTex.leafAlbedo, pbrTex.waterNormal
  ];
  for (let i = 0; i < texUnits.length; i++) {
    gl.activeTexture(gl.TEXTURE1 + i);
    gl.bindTexture(gl.TEXTURE_2D, texUnits[i]);
  }
  gl.activeTexture(gl.TEXTURE0);
  // Bind shared IBL & Shadow sampler units once per program.
  for (const key of Object.keys(programs)) {
    const entry = programs[key], u = entry.locations;
    if (!u.uIblA && !u.uIblB && !u.uShadowMap) continue;
    gl.useProgram(entry.program);
    if (u.uIblA) gl.uniform1i(u.uIblA, 11);
    if (u.uIblB) gl.uniform1i(u.uIblB, 12);
    if (u.uShadowMap) gl.uniform1i(u.uShadowMap, 13);
  }
  gl.useProgram(programs.terrain.program);
  gl.uniform1i(programs.terrain.locations.uGroundGrass, 1);
  gl.uniform1i(programs.terrain.locations.uGroundRock, 2);
  gl.uniform1i(programs.terrain.locations.uGroundNormal, 3);
  gl.uniform1i(programs.terrain.locations.uWaterFlow, 10);
  gl.useProgram(programs.envOpaque.program);
  gl.uniform1i(programs.envOpaque.locations.uStoneAlbedo, 4);
  gl.uniform1i(programs.envOpaque.locations.uStoneNormal, 5);
  gl.uniform1i(programs.envOpaque.locations.uBarkAlbedo, 6);
  gl.uniform1i(programs.envOpaque.locations.uBarkNormal, 7);
  gl.uniform1i(programs.envOpaque.locations.uLeafAlbedo, 8);
  gl.uniform1i(programs.envOpaque.locations.uIsBridge, 0);
  gl.useProgram(programs.envCutout.program);
  gl.uniform1i(programs.envCutout.locations.uLeafAlbedo, 8);
  gl.uniform1i(programs.envCutout.locations.uIsBridge, 0);
  gl.useProgram(programs.bridge.program);
  gl.uniform1i(programs.bridge.locations.uStoneAlbedo, 4);
  gl.uniform1i(programs.bridge.locations.uStoneNormal, 5);
  gl.uniform1i(programs.bridge.locations.uBarkAlbedo, 6);
  gl.uniform1i(programs.bridge.locations.uBarkNormal, 7);
  gl.uniform1i(programs.bridge.locations.uLeafAlbedo, 8);
  gl.useProgram(programs.debris.program);
  gl.uniform1i(programs.debris.locations.uStoneAlbedo, 4);
  gl.uniform1i(programs.debris.locations.uStoneNormal, 5);
  gl.uniform1i(programs.debris.locations.uBarkAlbedo, 6);
  gl.uniform1i(programs.debris.locations.uBarkNormal, 7);
  gl.useProgram(programs.water.program);
  gl.uniform1i(programs.water.locations.uWaterNormal, 9);
  gl.uniform1i(programs.water.locations.uWaterFlow, 10);
  gl.uniform2fv(programs.water.locations.uPiers, new Float32Array(PIER_POSITIONS.flat()));
  bakeIblSlot('A', weather.active);
  initEnvironment();
  debrisBatch = makeDebrisBatch(makeEnvDebrisMesh(), DEBRIS_CAP);
  batches = {
    wolf:makeBatch(makeWolf(),8,[3,3,2],CAPACITY),
    goblin:makeBatch(makeGoblin(),8,[3,3,2],CAPACITY),
    skeleton:makeBatch(makeSkeleton(),8,[3,3,2],CAPACITY),
    ogre:makeBatch(makeOgre(),8,[3,3,2],CAPACITY),
    golem:makeBatch(makeGolem(),8,[3,3,2],CAPACITY),
    orc:makeBatch(makeOrc(),8,[3,3,2],CAPACITY),
    brute:makeBatch(makeBrute(),8,[3,3,2],CAPACITY),
    wyvern:makeBatch(makeWyvern(),8,[3,3,2],CAPACITY),
    archer:makeBatch(makeArcher(),8,[3,3,2],CAPACITY),
    mage:makeBatch(makeMage(),8,[3,3,2],CAPACITY),
    arrow:makeBatch(makeArrow(),8,[3,3,2],SHOT_CAP),
    rock:makeBatch(rockMesh(),8,[3,3,2],SHOT_CAP),
    health:makeBatch(plane,2,[2],CAPACITY),
    player:makeBatch(makeNecromancer(),8,[3,3,2],1),
    ground:makeBatch(makePlane(2),2,[2],CAPACITY+PORTAL_CAP+2),
    wave:makeBatch(makePlane(28),2,[2],EFFECT_CAP),
    ring:makeBatch(makeRing(),2,[2],CAPACITY+MAX_SHOCKS+EFFECT_CAP+4),
    portal:makeBatch(plane,2,[2],PORTAL_CAP),
    sprite:makeBatch(plane,2,[2],CAPACITY*4+SHOT_CAP*3+BOLT_CAP*4+EFFECT_CAP*7+MAX_SHOCKS*5+12)
  };
  dynamicBatches = Object.values(batches);
  gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);
  gl.clearDepth(1);
  gpuTimer = setupGpuTimer();
}

function resizeGraphics() {
  const width=canvas.clientWidth, height=canvas.clientHeight;
  const nativeDpr=window.devicePixelRatio||1;
  const q=$('quality').value;
  const nextDpr=q==='High150' ? 1.5 : q==='High' ? Math.min(1.25,nativeDpr) : Math.min(1,nativeDpr);
  const nextShadow=q==='Medium' ? 1024 : 2048;
  if (shadowFBO && shadowSize!==nextShadow) setupShadowResources(nextShadow);
  if (width===viewWidth && height===viewHeight && dpr===nextDpr) return;
  viewWidth=width;
  viewHeight=height;
  dpr=nextDpr;
  canvas.width=Math.max(1,Math.round(width*dpr));
  canvas.height=Math.max(1,Math.round(height*dpr));
  horizontalSpread=verticalSpread*canvas.width/canvas.height;
  gl.viewport(0,0,canvas.width,canvas.height);
  updateMetricsMaxHeight();
}
const frustumPlanes = new Float32Array(24);
function extractFrustum(m) {
  const setP = (i, a, b, c, d) => {
    const inv = 1 / (Math.hypot(a, b, c) || 1);
    const o = i * 4;
    frustumPlanes[o] = a * inv; frustumPlanes[o+1] = b * inv;
    frustumPlanes[o+2] = c * inv; frustumPlanes[o+3] = d * inv;
  };
  setP(0, m[3]+m[0], m[7]+m[4], m[11]+m[8],  m[15]+m[12]); // left
  setP(1, m[3]-m[0], m[7]-m[4], m[11]-m[8],  m[15]-m[12]); // right
  setP(2, m[3]+m[1], m[7]+m[5], m[11]+m[9],  m[15]+m[13]); // bottom
  setP(3, m[3]-m[1], m[7]-m[5], m[11]-m[9],  m[15]-m[13]); // top
  setP(4, m[3]+m[2], m[7]+m[6], m[11]+m[10], m[15]+m[14]); // near
  setP(5, m[3]-m[2], m[7]-m[6], m[11]-m[10], m[15]-m[14]); // far
}
function updateViewProjection() {
  const near=.085, far=460, depth=(far+near)/(far-near);
  const sx=1/horizontalSpread, sy=1/verticalSpread;
  const rx=camera.rx, rz=camera.rz, ux=camera.ux, uy=camera.uy, uz=camera.uz;
  const fx=camera.fx, fy=camera.fy, fz=camera.fz;
  const px=renderEyeX=camera.x+rx*cameraShake*Math.sin(simTime*61)*.37;
  const py=renderEyeY=camera.y+cameraShake*Math.sin(simTime*73)*.46;
  const pz=renderEyeZ=camera.z+rz*cameraShake*Math.sin(simTime*61)*.37;
  const forwardEye=fx*px+fy*py+fz*pz;
  vp[0]=rx*sx; vp[1]=ux*sy; vp[2]=fx*depth; vp[3]=fx;
  vp[4]=0;     vp[5]=uy*sy; vp[6]=fy*depth; vp[7]=fy;
  vp[8]=rz*sx; vp[9]=uz*sy; vp[10]=fz*depth; vp[11]=fz;
  vp[12]=-(rx*px+rz*pz)*sx; vp[13]=-(ux*px+uy*py+uz*pz)*sy;
  vp[14]=-forwardEye*depth-2*far*near/(far-near); vp[15]=-forwardEye;
  extractFrustum(vp);
}
function visible(px,py,pz,radius) {
  for (let i=0; i<6; i++) {
    const o=i*4;
    if (frustumPlanes[o]*px + frustumPlanes[o+1]*py + frustumPlanes[o+2]*pz + frustumPlanes[o+3] < -radius) {
      culledCount++;
      return false;
    }
  }
  return true;
}
function pushSprites() {
  const {sprite,wave}=batches;
  if (graveAge) {
    for (let j=0; j<8; j++) {
      const t=j*.019, scale=.49-j*.041;
      pushInstance(sprite,graveX-graveVX*t,graveY-graveVY*t-GRAVITY*t*t*.5,graveZ-graveVZ*t,
        0,scale,scale,1-j*.105,simTime*8+j*.4,7);
    }
  }
  for (let i=0; i<MAX_SHOCKS; i++) {
    if (blastAge[i]<0) continue;
    const age=blastAge[i], r=blastRadius[i], action=blastSkill[i], slam=action!==0;
    const limit=shockReach(r,action), end=limit/SHOCK_SPEED;
    const radius=(Math.min(limit,age*SHOCK_SPEED)+.32)/.86;
    const alpha=Math.exp(-2.5*age)*(1-smoothstep(end,end+.30,age));
    if (alpha>.015 && visible(blastX[i],0,blastZ[i],radius+2)) {
      pushInstance(batches.ring,blastX[i],.087,blastZ[i],0,radius,radius,alpha,age,slam ? 6 : 5);
    }
    if (age<.53) {
      const span=.67+age*3.9, px=blastX[i], pz=blastZ[i], py=sampleTerrainHeightAndNormal(px,pz);
      for (let j=0; j<5; j++) {
        const angle=j*2.399963+i;
        pushInstance(sprite,px+Math.cos(angle)*span,py+.47+age*(1.8+j*.27),pz+Math.sin(angle)*span,
          0,.48+age,.36+age*1.8,(1-age/.53)*.64,simTime*5+j,slam ? 6 : 7);
      }
    }
  }
  for (let i=0; i<BOLT_CAP; i++) {
    if (!boltAge[i]) continue;
    for (let j=0; j<4; j++) {
      const trailing=j*.010;
      pushInstance(sprite,boltX[i]-boltVX[i]*trailing,boltY[i]-boltVY[i]*trailing,boltZ[i]-boltVZ[i]*trailing,
        0,.27-j*.037,.23-j*.035,1-j*.19,0,3);
    }
  }
  for (let i=0; i<EFFECT_CAP; i++) {
    if (effectType[i] === 1) {
      const age=clamp(effectAge[i]/.92,0,1), radius=mix(.42,ARISE_RADIUS/.85,age*(1.45-.45*age));
      pushInstance(wave,effectX[i],.050,effectZ[i],0,radius,radius,1,age,2);
    } else if (effectType[i]===3) {
      const age=effectAge[i]/.24, span=.13+age*.48;
      for (let j=0; j<3; j++) {
        const angle=i*1.73+j*2.399963;
        pushInstance(sprite,effectX[i]+Math.cos(angle)*span,effectY[i]+age*(.22+j*.13),effectZ[i]+Math.sin(angle)*span,
          0,span*.9,span*.79,1-age,angle+age*3,6);
      }
    } else if (effectType[i]===6 || effectType[i]===7) {
      const age=effectAge[i]/.38, radius=mix(4.17,6.05,age), wild=effectType[i]===6;
      const face=effectYaw[i], direction=wild ? -1 : 1;
      const px=effectX[i], pz=effectZ[i];
      if (!visible(px,effectY[i],pz,7)) continue;
      pushInstance(batches.ring,px,.095,pz,face,radius,radius,1-age,age,wild ? 8 : 9);
      for (let j=0; j<6; j++) {
        const a=face+direction*(mix(-1.18,1.36,age)-j*.20);
        const dx=px+Math.sin(a)*(radius*.83-j*.14), dz=pz+Math.cos(a)*(radius*.83-j*.14);
        pushInstance(sprite,dx,sampleTerrainHeightAndNormal(dx,dz)+.63+age*.9,dz,
          0,.60+age*.85,.34+age*.49,(1-age)*(.56-j*.057),a,wild ? 6 : 10);
      }
    } else if (effectType[i]>=8 && effectType[i]<=11) {
      const et=effectType[i], big=et===9 || et===11, risen=et>=10;
      const dur=big ? .65 : .42, age=clamp(effectAge[i]/dur,0,1);
      const maxR=big ? BALANCE.ogreBoss.upheavalRadius/.78 : BALANCE.orc.stompRadius/.78;
      const px=effectX[i], pz=effectZ[i], py=effectY[i];
      if (!visible(px,py,pz,maxR+2)) continue;
      const r=mix(big ? 1.4 : .9,maxR,age*(1.35-.35*age));
      pushInstance(batches.ring,px,.075,pz,0,r,r,1-age,age,risen ? 13 : 12);
      const puffs=big ? 7 : 4;
      for (let j=0; j<puffs; j++) {
        const a=j*2.399963+i, span=r*.55;
        pushInstance(sprite,px+Math.cos(a)*span,py+.35+age*(big ? 2.4 : 1.05),pz+Math.sin(a)*span,
          0,(big ? .72 : .42)+age*.55,(big ? .92 : .46)+age*(big ? 1.8 : .6),(1-age)*(big ? .62 : .46),a,risen ? 10 : 6);
      }
    } else if (effectType[i]>=4) {
      const age=effectAge[i]/.55, scale=.45+age*1.65;
      if (visible(effectX[i],effectY[i],effectZ[i],scale)) {
        pushInstance(sprite,effectX[i],effectY[i],effectZ[i],0,scale,scale,(1-age)*.9,0,effectType[i]===4 ? 9 : 10);
      }
    } else if (effectType[i] === 2) {
      const age=effectAge[i]/.55, radius=.2+age*1.5;
      pushInstance(sprite,effectX[i],effectY[i],effectZ[i],0,radius,radius,1-age,0,4);
      for (let j=0; j<6; j++) {
        const angle=j*2.399963+i;
        pushInstance(sprite,effectX[i]+Math.cos(angle)*radius,effectY[i]+age*(.49+j*.12),
          effectZ[i]+Math.sin(angle)*radius,0,.16,.22,(1-age)*.68,0,3);
      }
    }
  }
}
function pushMobShots() {
  const {arrow,rock,sprite,ground}=batches;
  for (let index=0; index<shotCount; index++) {
    const i=shotSlots[index], type=shotType[i], px=shotX[i], py=shotY[i], pz=shotZ[i];
    const dx=shotVX[i], dy=shotVY[i], dz=shotVZ[i], dark=shotTeam[i]===FRIEND;
    if (type===FIREBALL) {
      const lx=shotLandX[i], lz=shotLandZ[i];
      if (visible(lx,sampleTerrainHeightAndNormal(lx,lz),lz,BALANCE.wyvern.fireballRadius+1.5)) {
        sampleWaterAt(lx,lz,waterSample);
        const minWaterY=waterSample[0]>.02 ? waterSample[1]+.04 : RIVER_WATER_Y-100;
        const prog=clamp(shotAge[i]/Math.max(.1,shotFlight[i]),0,1);
        pushInstance(ground,lx,.085,lz,0,BALANCE.wyvern.fireballRadius,BALANCE.wyvern.fireballRadius,.88,prog,dark ? 15 : 14,minWaterY);
      }
      if (visible(px,py,pz,3.5)) {
        for (let j=0; j<4; j++) {
          const t=j*.028, size=.74-j*.12;
          pushInstance(sprite,px-dx*t,py-dy*t,pz-dz*t,0,size,size,.98-j*.20,0,dark ? 10 : 9);
        }
      }
      continue;
    }
    if (!visible(px,py,pz,3)) continue;
    const heading=Math.atan2(dx,dz);
    if (type===ROCK) {
      pushInstance(rock,px,py,pz,heading+shotAge[i]*2.1,shotAge[i]*7.6,1,shotAge[i]*2.5,0,dark ? 27 : 26);
    } else if (type===ARROW) {
      pushInstance(arrow,px,py,pz,heading,-Math.atan2(dy,Math.hypot(dx,dz)),.84,0,0,dark ? 25 : 24);
      if (dark) for (let j=1; j<=2; j++) {
        const t=j*.017;
        pushInstance(sprite,px-dx*t,py-dy*t,pz-dz*t,0,.29-j*.065,.25-j*.053,.89-j*.19,0,11);
      }
    } else {
      for (let j=0; j<3; j++) {
        const t=j*.036, size=.48-j*.095;
        pushInstance(sprite,px-dx*t,py-dy*t,pz-dz*t,0,size,size,.98-j*.26,0,dark ? 10 : 9);
      }
    }
  }
}

function prepareInstances() {
  const {player:hero,wolf,goblin,skeleton,ogre,golem,orc,brute,wyvern,archer,mage,ground,portal,sprite,ring,health}=batches;
  for (const batch of dynamicBatches) batch.count=0;
  for (const eb of envBatches) eb.count=0;
  debrisBatch.count=0;
  culledCount=0;
  updateStaffPose();
  // Frustum-culled destructible & streamed environment props into dynamic instanced batches.
  const wantShadow = weather.active.shadowStrength >= 0.06;
  const shCX = shadowSnappedCenter[0] - worldOrigin.originX, shCZ = shadowSnappedCenter[2] - worldOrigin.originZ;
  const shHalf = SHADOW_EXTENT + 4.0;
  const blobDamp = wantShadow ? (1.0 - weather.active.shadowStrength * 0.72) : 1.0;
  for (let i=0; i<propCount; i++) {
    const t=propType[i];
    if (t===255) continue;
    const st=propState[i];
    if (st===P_DESTROYED) continue;
    const px=propX[i], py=propY[i], pz=propZ[i], sXZ=propScaleXZ[i], sY=propScaleY[i];
    const dist2=distance2(px-camera.x, pz-camera.z);
    if (dist2>170*170) { culledCount++; continue; }
    const inCam=visible(px, py + (t<=PROP_OAK ? 5*sY : 2*sY), pz, t<=PROP_OAK ? 6.5*sXZ : 3.5*sXZ);
    const inShBox=wantShadow && t!==PROP_BUSH && Math.abs(px-shCX)<shHalf && Math.abs(pz-shCZ)<shHalf;
    if (!inCam && !inShBox) continue;
    if (st===P_STUMP) {
      pushEnvInstance(envBatches[PROP_STUMP], px, py, pz, sXZ, propYaw[i], sXZ, propSeed[i], 0, 1, 0, 0, 0);
    } else if (st===P_FALLING) {
      pushEnvInstance(envBatches[PROP_STUMP], px, py, pz, sXZ, propYaw[i], sXZ, propSeed[i], 0, 1, 0, 0, 0);
      pushEnvInstance(envBatches[t], px, py, pz, sXZ, propYaw[i], sY, propSeed[i], t===PROP_OAK ? 1 : 0,
        propFallDirX[i], propFallDirZ[i], propFallAngle[i], propHitJiggle[i]);
    } else if (t<=PROP_OAK && dist2>82*82) {
      pushEnvInstance(envBatches[PROP_TREE_LOD], px, py, pz, sXZ, propYaw[i], sY, propSeed[i], t===PROP_OAK ? 1 : 0,
        1, 0, 0, 0);
    } else {
      pushEnvInstance(envBatches[t], px, py, pz, sXZ, propYaw[i], sY, propSeed[i], t===PROP_OAK ? 1 : 0,
        1, 0, 0, propHitJiggle[i]);
    }
  }
  pushInstance(hero,player.x,player.y,player.z,player.yaw,player.phase,player.speed,IDLE,0,5);
  const spellAge=BOLT_RECOVER-staff.boltTime-BOLT_RELEASE;
  const flash=staff.boltTime && spellAge>=0 ? 1-smoothstep(0,.115,spellAge) : 0;
  const ariseAge=ARISE_GESTURE-staff.ariseTime;
  const pulse=staff.ariseTime ? smoothstep(0,.10,ariseAge)*(1-smoothstep(.20,.45,ariseAge)) : 0;
  pushInstance(sprite,staff.x,staff.y,staff.z,0,.205+pulse*.12,.22+pulse*.13,.52+pulse*.42,0,3);
  if (flash>0 || pulse>0) {
    const glow=Math.max(flash,pulse*.77), radius=.34+(1-glow)*.29;
    pushInstance(sprite,staff.x,staff.y,staff.z,0,radius,radius,glow,0,5);
  }
  if (camera.mode !== 1) {
    const air=player.y-sampleTerrainHeightAndNormal(player.x,player.z);
    pushInstance(ground,player.x,.024,player.z,player.yaw,.69+air*.1,.56+air*.08,(.36/(1+air*.7))*blobDamp,0,0);
  }
  for (let i=0; i<activeCount; i++) {
    const id=active[i], type=kind[id], px=x[id], pz=z[id], py=y[id], creature=species[id], heading=yaw[id];
    const ogreUnit=creature===OGRE, goblinUnit=creature===GOBLIN, skeletonUnit=creature===SKELETON;
    const orcUnit=creature===ORC, bruteUnit=creature===BRUTE, wyvernUnit=creature===WYVERN, rangedUnit=isRanged(creature);
    const boss=isBoss(creature), golemUnit=creature===GOLEM;
    const thrown=state[id]===ATTACK && skill[id]===LEAP && animTimer[id]>=LEAP_WINDUP && !strike[id];
    const inView=visible(px,py+(wyvernUnit ? 2.1 : boss ? 2.45 : orcUnit ? 1.2 : 1.0),pz,wyvernUnit ? 9.5 : boss ? 6.7 : orcUnit ? 3.1 : 2.5);
    const inShadowCast=wantShadow && (wyvernUnit || boss) && Math.abs(px-shCX)<shHalf && Math.abs(pz-shCZ)<shHalf;
    if (!inView && !inShadowCast && !(boss && (state[id]===ATTACK || (wyvernUnit && (wyvPhase[id]===WYV_DIVE_TELEGRAPH || wyvPhase[id]===WYV_DIVING))))) continue;
    const stateValue=state[id], rising=stateValue===RISING, risen=type===RISEN;
    const physical=Boolean(tumble[id] || type===CORPSE || rising);
    const animation=type===CORPSE ? timer[id] : animTimer[id];
    let gait=physical ? 0 : clamp(Math.hypot(vx[id],vz[id])*(boss ? .51 : .25),0,1);
    let bodyRoll=roll[id], bodyLift=support[id];
    if (rising) {
      bodyRoll=(id%2 ? 1 : -1)*Math.PI*.5*(1-smoothstep(0,RISE_TIME,animation));
      bodyLift=Math.cos(bodyRoll)*BODY_CENTER[creature]+Math.abs(Math.sin(bodyRoll))*BODY_WIDTH[creature];
    }
    if (wyvernUnit && type!==CORPSE && (wyvPhase[id]===WYV_DIVE_TELEGRAPH || wyvPhase[id]===WYV_DIVING)) {
      const tx=aimX[id], tz=aimZ[id], maxR=BALANCE.wyvern.diveRadius;
      if (visible(tx,sampleTerrainHeightAndNormal(tx,tz),tz,maxR+2)) {
        sampleWaterAt(tx,tz,waterSample);
        const minWaterY=waterSample[0]>.02 ? waterSample[1]+.04 :
          (Math.abs(tx+worldOrigin.originX-riverCenterX(tz+worldOrigin.originZ))<riverHalfWidth(tz+worldOrigin.originZ)+maxR ? RIVER_WATER_Y+.04 : -1e5);
        const prog=wyvPhase[id]===WYV_DIVING ? 1 : clamp(1-wyvTimer[id]/BALANCE.wyvern.diveTelegraphTime,0,1);
        pushInstance(batches.wave,tx,.09,tz,0,maxR,maxR,.92,prog,risen ? 15 : 14,minWaterY);
        for (let k=1; k<=2; k++) {
          const f=k/3;
          pushInstance(sprite,mix(tx,px,f),mix(Math.max(sampleTerrainHeightAndNormal(tx,tz),RIVER_WATER_Y),py+1.2,f),mix(tz,pz,f),0,.55,.55,.32+.25*prog,0,risen ? 10 : 9);
        }
      }
    }
    if ((boss || (orcUnit && skill[id]===STOMP)) && stateValue===ATTACK && (!wyvernUnit || skill[id]===WING_BUFFET || skill[id]===TAIL_SWIPE)) {
      const action=skill[id], contact=action===LEAP ? LEAP_WINDUP : SKILL_CONTACT[action];
      gait=action===SLAM ? sampleTerrainHeightAndNormal(aimX[id],aimZ[id])-py : 0;
      if (action!==THROW && action!==SHOOT && action!==CAST && animation<(action===LEAP ? SKILL_CONTACT[LEAP] : contact)) {
        const tx=aimX[id], tz=aimZ[id];
        const charge=clamp(animation/contact,0,1);
        const max=action===SMASH ? 5.99 : action===SWEEP ? 6.3 : action===LEAP ? 4.48 :
          action===WING_BUFFET ? BALANCE.wyvern.wingBuffetRadius/.86 : action===TAIL_SWIPE ? BALANCE.wyvern.tailSwipeRadius/.86 :
          action===UPHEAVAL ? BALANCE.ogreBoss.upheavalRadius/.86 : action===STOMP ? BALANCE.orc.stompRadius/.86 :
          action===CLOBBER ? BALANCE.ogreBoss.clubRadius/.86 : 3.80;
        if (visible(tx,sampleTerrainHeightAndNormal(tx,tz),tz,max+1)) {
          const radius=mix(max*.51,max,charge);
          pushInstance(ring,action===SWEEP || action===STOMP || action===WING_BUFFET || action===TAIL_SWIPE ? px : tx,.083,
            action===SWEEP || action===STOMP || action===WING_BUFFET || action===TAIL_SWIPE ? pz : tz,heading,
            radius,radius,mix(.48,.98,charge),action===SWEEP || action===WING_BUFFET ? charge*.47 : charge,
            action===SWEEP || action===WING_BUFFET ? (risen ? 9 : 8) : (action===STOMP || action===UPHEAVAL || action===TAIL_SWIPE) ? (risen ? 13 : 12) : risen ? 10 : 7);
        }
      }
    }
    if (!inView && !inShadowCast) continue;
    const batch=wyvernUnit ? wyvern : golemUnit ? golem : bruteUnit ? brute : ogreUnit ? ogre : orcUnit ? orc :
      creature===ARCHER ? archer : creature===MAGE ? mage :
      skeletonUnit ? skeleton : goblinUnit ? goblin : wolf;
    const style=type+(wyvernUnit ? 33 : golemUnit ? 14 : bruteUnit ? 30 : orcUnit ? 27 :
      creature===ARCHER ? 17 : creature===MAGE ? 20 : ogreUnit ? 8 : goblinUnit ? 5 : 0);
    const drawState=physical && !rising ? (type===CORPSE ? DEAD : IDLE) : stateValue;
    const drawAnim0=wyvernUnit ? wyvWingPhase[id] : phase[id];
    const drawS1=wyvernUnit && !physical ? wyvPitch[id] : pitch[id];
    const drawS2=wyvernUnit && !physical ? wyvBank[id] : bodyRoll;
    const drawAction=wyvernUnit ? (stateValue===ATTACK ? skill[id] : wyvPhase[id]) : skill[id];
    pushInstance(batch,px,py,pz,heading,drawAnim0,gait,drawState,animation,style,
      drawS1,drawS2,bodyLift,bedX[id],bedZ[id],Number(physical),drawAction);
    if (boss && type!==CORPSE) {
      pushInstance(health,px,py,pz,heading,drawAnim0,gait,drawState,animation,style,
        drawS1,drawS2,bodyLift,bedX[id],bedZ[id],Number(physical),(wyvernUnit ? 0 : skill[id])+Math.min(.998,barHp[id])*.5);
    }
    const shadowWidth=boss ? (wyvernUnit ? 3.9 : bruteUnit ? 2.72 : golemUnit ? 2.58 : risen ? 2.47 : 1.86) :
      orcUnit ? (risen ? 1.38 : .92) : skeletonUnit ? .61 : goblinUnit || rangedUnit ? (risen ? 1.20 : .65) : risen ? 1.53 : .75;
    const shadowDepth=boss ? (wyvernUnit ? 3.4 : bruteUnit ? 2.68 : risen ? 2.59 : 1.65) : orcUnit ? (risen ? 1.38 : .92) : skeletonUnit ? .56 :
      goblinUnit || rangedUnit ? (risen ? 1.33 : .69) : risen ? 1.72 : 1.16;
    const air=physical || thrown || (wyvernUnit && wyvPhase[id]!==WYV_GROUND) ? Math.max(0,py-sampleTerrainHeightAndNormal(px,pz)) : 0;
    pushInstance(ground,px,risen ? .043 : .034,pz,heading,shadowWidth/(1+air*.04),shadowDepth/(1+air*.04),(risen ? .56 : .38*blobDamp)/(1+air*(wyvernUnit ? .10 : .64)),0,risen ? 1 : 0);
    if (type===CORPSE && timer[id]>.20) {
      const pulse=Math.sin(simTime*4.5+id)*.5+.5, size=boss ? 1.5 : 1;
      pushInstance(sprite,px+.12*Math.sin(id),py+bodyLift+.27+pulse*.20,pz+.12*Math.cos(id),
        0,(.16+pulse*.07)*size,(.23+pulse*.06)*size,(.76+pulse*.22)*Math.min(1,(CORPSE_LIFE-timer[id])*.8),0,1);
    } else if (risen) {
      if (distance2(px-camera.x, pz-camera.z) < 85*85) {
        for (let j=0; j<(boss ? 4 : 2); j++) {
          const life=(simTime*.67+id*.662+j*.51)%1, orbit=simTime*2.5+id*.77+j*2.9;
          const radius=(.64+life*.48)*(boss ? 1.85 : 1), size=(.17+life*.14)*(boss ? 3.2 : 1);
          pushInstance(sprite,px+Math.cos(orbit)*radius,py-air+.13+life*(boss ? .80 : 1.12),pz+Math.sin(orbit)*radius,
            0,size,size*(boss ? 1.08 : 1.8),Math.sin(life*Math.PI)*(boss ? .95 : .75),0,boss ? 8 : 2);
        }
      }
    }
  }
  for (let i=0; i<DEBRIS_CAP; i++) {
    if (!debrisLife[i]) continue;
    const px=debrisX[i], py=debrisY[i], pz=debrisZ[i];
    if (!visible(px, py, pz, 1.5)) continue;
    const fade=smoothstep(0, 0.75, debrisLife[i]-debrisAge[i]);
    const idx=debrisBatch.count*debrisBatch.stride;
    if (idx+debrisBatch.stride>debrisBatch.data.length) break;
    debrisBatch.count++;
    const d=debrisBatch.data;
    d[idx]=px; d[idx+1]=py; d[idx+2]=pz; d[idx+3]=debrisMaterial[i];
    d[idx+4]=debrisSX[i]; d[idx+5]=debrisSY[i]; d[idx+6]=debrisSZ[i]; d[idx+7]=fade;
    d[idx+8]=debrisPitch[i]; d[idx+9]=debrisYaw[i]; d[idx+10]=debrisRoll[i]; d[idx+11]=0;
  }
  for (let i=0; i<portalCount; i++) {
    const px=portalX[i], py=portalY[i], pz=portalZ[i];
    if (!visible(px,py+2.1,pz,4.6)) continue;
    pushInstance(portal,px,py+2.08,pz,portalYaw[i],2.03,2.63,portalClock[i]/crowd.period,Math.min(1,portalFlash[i]*1.7),20,i*.84);
    pushInstance(ground,px,.034,pz,portalYaw[i],2.1,1.56,.49,clamp(.51+portalFlash[i],0,1),3);
  }
  if (counts[CORPSE] && !paused) {
    resolveAriseOrigin();
    const ox=ariseOrigin[0], oz=ariseOrigin[2];
    let hasCorpse=false;
    for (let i=0; i<activeCount; i++) {
      if (corpseInRange(active[i],ox,oz)) { hasCorpse=true; break; }
    }
    if (hasCorpse) {
      pushInstance(ring,ox,.068,oz,0,BALANCE.arise.radius/.86,BALANCE.arise.radius/.86,ariseMode==='mass' ? .52 : .34,0,11);
    }
    if (ariseMode==='mass' && ariseOrigin[3]>.5) {
      pushInstance(ring,ox,.072,oz,0,1.05,1.05,.65,0,11);
    }
    if (ariseMode==='single') {
      const id=selectCorpse(ox,oz);
      if (id>=0) {
        const ogreTarget=isBoss(species[id]);
        pushInstance(ground,x[id],.076,z[id],yaw[id],ogreTarget ? 3.01 : 1.16,ogreTarget ? 2.33 : 1.16,1,0,4);
      }
    }
  }
  pushMobShots();
  pushSprites();
}

function useProgram(entry) {
  const u=entry.locations;
  gl.useProgram(entry.program);
  if (u.uVP) gl.uniformMatrix4fv(u.uVP,false,vp);
  if (u.uEye) gl.uniform3f(u.uEye,renderEyeX,renderEyeY,renderEyeZ);
  if (u.uOrigin) gl.uniform2f(u.uOrigin,worldOrigin.originX,worldOrigin.originZ);
  if (u.uClipCenter) gl.uniform2f(u.uClipCenter,clipCenterX,clipCenterZ);
  if (u.uWaterOrigin) gl.uniform2f(u.uWaterOrigin,wWinX-worldOrigin.originX,wWinZ-worldOrigin.originZ);
  if (u.uBridgeMask) gl.uniform1fv(u.uBridgeMask,bridgeMask);
  if (u.uBridgeJiggle) gl.uniform1fv(u.uBridgeJiggle,bridgeSegJiggle);
  if (u.uFarDelta) {
    gl.uniform1i(u.uFarDelta,0);
    const dOX = deltaState.deltaWinTX * TILE_SIZE - worldOrigin.originX;
    const dOZ = deltaState.deltaWinTZ * TILE_SIZE - worldOrigin.originZ;
    if (u.uDeltaOrigin) gl.uniform2f(u.uDeltaOrigin, dOX, dOZ);
    if (deltaState.deltaMaxX >= 0) {
      gl.uniform4f(u.uDeltaBounds, dOX + (deltaState.deltaMinX-1)*DELTA_CELL, dOZ + (deltaState.deltaMinZ-1)*DELTA_CELL,
        dOX + (deltaState.deltaMaxX+1)*DELTA_CELL, dOZ + (deltaState.deltaMaxZ+1)*DELTA_CELL);
    } else {
      gl.uniform4f(u.uDeltaBounds, 1e9, 1e9, -1e9, -1e9);
    }
  }
  if (u.uTime) gl.uniform1f(u.uTime,simTime);
  if (u.uForward) gl.uniform3f(u.uForward,camera.fx,camera.fy,camera.fz);
  if (u.uRight) gl.uniform3f(u.uRight,camera.rx,0,camera.rz);
  if (u.uUp) gl.uniform3f(u.uUp,camera.ux,camera.uy,camera.uz);
  if (u.uSpread) gl.uniform2f(u.uSpread,horizontalSpread,verticalSpread);
  uploadWeatherUniforms(u);
}
function uploadBatch(batch) {
  if (!batch.count) return;
  gl.bindBuffer(gl.ARRAY_BUFFER,batch.buffer);
  gl.bufferSubData(gl.ARRAY_BUFFER,0,batch.data,0,batch.count*INSTANCE_FLOATS);
}
function uploadCustomBatch(batch) {
  if (!batch.count) return;
  gl.bindBuffer(gl.ARRAY_BUFFER,batch.buffer);
  gl.bufferSubData(gl.ARRAY_BUFFER,0,batch.data,0,batch.count*batch.stride);
}
function drawBatch(batch) {
  if (!batch.count) return;
  gl.bindVertexArray(batch.vao);
  gl.drawArraysInstanced(gl.TRIANGLES,0,batch.length,batch.count);
  drawCalls++;
}
function render() {
  pollGpuTimer();
  const query=beginGpuTimer();
  drawCalls=0;
  shadowDrawCalls=0;
  // Upload instanced env & debris buffers once so shadow and main passes share them without double upload.
  for (const idx of [PROP_WALL, PROP_PILLAR, PROP_MONOLITH, PROP_STUMP, PROP_PINE, PROP_OAK, PROP_BUSH, PROP_TREE_LOD]) {
    const em = envBatches[idx];
    if (em && em.count) uploadCustomBatch(em);
  }
  if (debrisBatch && debrisBatch.count) uploadCustomBatch(debrisBatch);

  // 0. Texel-snapped directional shadow depth pass (100% skipped in storm when shadowStrength < 0.06).
  shadowActive = weather.active.shadowStrength >= 0.06 && !!shadowFBO && !!shadowMapTex;
  if (shadowActive) {
    gl.activeTexture(gl.TEXTURE13);
    gl.bindTexture(gl.TEXTURE_2D, null);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindFramebuffer(gl.FRAMEBUFFER, shadowFBO);
    gl.viewport(0, 0, shadowSize, shadowSize);
    gl.colorMask(false, false, false, false);
    gl.depthMask(true);
    gl.enable(gl.DEPTH_TEST);
    gl.depthFunc(gl.LESS);
    gl.clear(gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.POLYGON_OFFSET_FILL);
    gl.polygonOffset(1.8, 3.5);
    gl.disable(gl.CULL_FACE);
    useProgram(programs.terrainShadow);
    if (geometry.detail.count) {
      gl.uniform1i(programs.terrainShadow.locations.uMode, 1);
      gl.bindVertexArray(geometry.detail.vao);
      gl.drawElementsInstanced(gl.TRIANGLES, geometry.detail.length, gl.UNSIGNED_INT, 0, geometry.detail.count);
      shadowDrawCalls++;
    }
    gl.uniform1i(programs.terrainShadow.locations.uMode, 0);
    gl.bindVertexArray(geometry.terrain.vao);
    gl.drawElements(gl.TRIANGLES, geometry.terrain.length, gl.UNSIGNED_INT, 0);
    shadowDrawCalls++;
    useProgram(programs.envShadow);
    for (const idx of [PROP_WALL, PROP_PILLAR, PROP_MONOLITH, PROP_STUMP, PROP_PINE, PROP_OAK]) {
      const em = envBatches[idx];
      if (!em || !em.count) continue;
      gl.bindVertexArray(em.vao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, em.length, em.count);
      shadowDrawCalls++;
    }
    if (bridgeMesh) {
      useProgram(programs.bridgeShadow);
      gl.bindVertexArray(bridgeMesh.vao);
      gl.drawArrays(gl.TRIANGLES, 0, bridgeMesh.length);
      shadowDrawCalls++;
    }
    if (debrisBatch && debrisBatch.count) {
      useProgram(programs.debrisShadow);
      gl.bindVertexArray(debrisBatch.vao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, debrisBatch.length, debrisBatch.count);
      shadowDrawCalls++;
    }
    gl.enable(gl.CULL_FACE);
    useProgram(programs.actorShadow);
    const aSh = programs.actorShadow.locations;
    gl.uniform3f(aSh.uHeroArm, staff.upper, staff.fore, staff.angle);
    gl.uniform4f(aSh.uHeroJoints, staff.elbowY, staff.elbowZ, staff.gripY, staff.gripZ);
    gl.uniform1i(aSh.uFirstPerson, 0);
    for (const b of [batches.wolf, batches.goblin, batches.skeleton, batches.player, batches.ogre, batches.golem, batches.orc, batches.brute, batches.wyvern, batches.archer, batches.mage, batches.rock]) {
      if (!b.count) continue;
      gl.bindVertexArray(b.vao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, b.length, b.count);
      shadowDrawCalls++;
    }
    drawCalls += shadowDrawCalls;
    gl.disable(gl.POLYGON_OFFSET_FILL);
    gl.colorMask(true, true, true, true);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.activeTexture(gl.TEXTURE13);
    gl.bindTexture(gl.TEXTURE_2D, shadowMapTex);
    gl.activeTexture(gl.TEXTURE0);
  }

  // Front-to-back opaque pass maximizes Early-Z rejection on Intel Iris Xe!
  gl.depthMask(true);
  gl.enable(gl.DEPTH_TEST);
  gl.depthFunc(gl.LESS);
  gl.clear(gl.DEPTH_BUFFER_BIT);
  // 1. Opaque near terrain (fine crater tiles + Ring 0 + outer clipmap rings)
  useProgram(programs.terrain);
  if (geometry.detail.count) {
    gl.uniform1i(programs.terrain.locations.uMode, 1);
    gl.bindVertexArray(geometry.detail.vao);
    gl.drawElementsInstanced(gl.TRIANGLES, geometry.detail.length, gl.UNSIGNED_INT, 0, geometry.detail.count);
    drawCalls++;
  }
  gl.uniform1i(programs.terrain.locations.uMode, 0);
  gl.bindVertexArray(geometry.terrain.vao);
  gl.drawElements(gl.TRIANGLES, geometry.terrain.length, gl.UNSIGNED_INT, 0);
  drawCalls++;
  gl.bindVertexArray(geometry.outerRings.vao);
  gl.drawElements(gl.TRIANGLES, geometry.outerRings.length, gl.UNSIGNED_INT, 0);
  drawCalls++;
  // 2. Opaque ruins, stumps, pines, oaks (ZERO discard!), modular bridge, and 3D debris
  gl.disable(gl.CULL_FACE);
  useProgram(programs.envOpaque);
  for (const idx of [PROP_WALL, PROP_PILLAR, PROP_MONOLITH, PROP_STUMP, PROP_PINE, PROP_OAK]) {
    const em = envBatches[idx];
    if (!em || !em.count) continue;
    gl.bindVertexArray(em.vao);
    gl.drawArraysInstanced(gl.TRIANGLES, 0, em.length, em.count);
    drawCalls++;
  }
  if (bridgeMesh) {
    useProgram(programs.bridge);
    gl.bindVertexArray(bridgeMesh.vao);
    gl.drawArrays(gl.TRIANGLES, 0, bridgeMesh.length);
    drawCalls++;
  }
  if (debrisBatch && debrisBatch.count) {
    useProgram(programs.debris);
    gl.bindVertexArray(debrisBatch.vao);
    gl.drawArraysInstanced(gl.TRIANGLES, 0, debrisBatch.length, debrisBatch.count);
    drawCalls++;
  }
  // 3. Opaque characters & projectiles
  gl.enable(gl.CULL_FACE);
  useProgram(programs.actor);
  const actor=programs.actor.locations;
  gl.uniform3f(actor.uHeroArm,staff.upper,staff.fore,staff.angle);
  gl.uniform4f(actor.uHeroJoints,staff.elbowY,staff.elbowZ,staff.gripY,staff.gripZ);
  gl.uniform1i(actor.uFirstPerson,camera.mode===1);
  drawBatch(batches.wolf);
  drawBatch(batches.goblin);
  drawBatch(batches.skeleton);
  drawBatch(batches.player);
  drawBatch(batches.ogre);
  drawBatch(batches.golem);
  drawBatch(batches.orc);
  drawBatch(batches.brute);
  drawBatch(batches.wyvern);
  drawBatch(batches.archer);
  drawBatch(batches.mage);
  drawBatch(batches.arrow);
  drawBatch(batches.rock);
  // 4. Sky dome drawn AFTER opaque with LEQUAL (Early-Z skips every occluded sky pixel!)
  gl.disable(gl.CULL_FACE);
  gl.depthFunc(gl.LEQUAL);
  gl.depthMask(false);
  useProgram(programs.sky);
  gl.bindVertexArray(geometry.sky);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
  drawCalls++;
  gl.depthFunc(gl.LESS);
  gl.depthMask(true);
  // 5. Alpha-cutout undergrowth bushes & distant tree LOD cross-billboards (isolated from opaque pass!)
  const bushEm = envBatches[PROP_BUSH];
  const lodEm = envBatches[PROP_TREE_LOD];
  if ((bushEm && bushEm.count) || (lodEm && lodEm.count)) {
    useProgram(programs.envCutout);
    if (bushEm && bushEm.count) {
      gl.bindVertexArray(bushEm.vao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, bushEm.length, bushEm.count);
      drawCalls++;
    }
    if (lodEm && lodEm.count) {
      gl.bindVertexArray(lodEm.vao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, lodEm.length, lodEm.count);
      drawCalls++;
    }
  }
  // 6. Transparent water, decals, portals, sprites, GPU particles, rain & boss bars
  gl.enable(gl.BLEND);
  gl.depthMask(false);
  if (riverMesh) {
    useProgram(programs.water);
    gl.bindVertexArray(riverMesh.vao);
    gl.drawElements(gl.TRIANGLES, riverMesh.length, gl.UNSIGNED_INT, 0);
    drawCalls++;
  }
  useProgram(programs.ground);
  drawBatch(batches.ground);
  drawBatch(batches.wave);
  drawBatch(batches.ring);
  if (batches.portal.count) { useProgram(programs.portal); drawBatch(batches.portal); }
  if (batches.sprite.count) { useProgram(programs.sprite); drawBatch(batches.sprite); }
  if (gpuPartVao) {
    if (gpuBurstDirtyHi >= gpuBurstDirtyLo) {
      gl.bindBuffer(gl.ARRAY_BUFFER, gpuPartBuf);
      const start = gpuBurstDirtyLo * GPU_PART_FLOATS;
      const end = (gpuBurstDirtyHi + 1) * GPU_PART_FLOATS;
      gl.bufferSubData(gl.ARRAY_BUFFER, start * 4, gpuPartData.subarray(start, end));
      gpuBurstDirtyLo = GPU_PART_CAP;
      gpuBurstDirtyHi = -1;
    }
    useProgram(programs.gpuPart);
    gl.bindVertexArray(gpuPartVao);
    gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, GPU_PART_CAP);
    drawCalls++;
  }
  if (rainVao && weather.active.rainIntensity >= 0.01) {
    useProgram(programs.rain);
    gl.bindVertexArray(rainVao);
    gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, RAIN_CAP);
    drawCalls++;
  }
  if (batches.health.count) { useProgram(programs.health); drawBatch(batches.health); }
  gl.disable(gl.BLEND);
  gl.depthMask(true);
  endGpuTimer(query);
}

const GPU_QUERY_COUNT = 8;
const CPU_WINDOW = 400, CPU_SAMPLES = 512;
const cpuTimes = new Float64Array(CPU_SAMPLES), cpuCosts = new Float64Array(CPU_SAMPLES);
let gpuMs = null, cpuMs = null, fps = 0;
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

function setupGpuTimer() {
  const ext=gl.getExtension('EXT_disjoint_timer_query_webgl2');
  if (!ext) return null;
  const slots=[];
  for (let i=0; i<GPU_QUERY_COUNT; i++) slots.push({query:gl.createQuery(),sample:null});
  return {ext,slots,head:0,count:0};
}
function pollGpuTimer() {
  if (!gpuTimer || !gpuTimer.count) return;
  const {ext,slots}=gpuTimer;
  if (gl.getParameter(ext.GPU_DISJOINT_EXT)) {
    for (const slot of slots) {
      gl.deleteQuery(slot.query);
      slot.query=gl.createQuery();
      slot.sample=null;
    }
    gpuTimer.head=gpuTimer.count=0;
    gpuMs=null;
    return;
  }
  while (gpuTimer.count) {
    const slot=slots[gpuTimer.head];
    if (!gl.getQueryParameter(slot.query,gl.QUERY_RESULT_AVAILABLE)) break;
    const ms=gl.getQueryParameter(slot.query,gl.QUERY_RESULT)/1e6;
    if (Number.isFinite(ms) && ms>=0) {
      gpuMs=gpuMs===null ? ms : mix(gpuMs,ms,.12);
      if (slot.sample) { slot.sample.gpu += ms; slot.sample.gpuFrames++; }
    }
    slot.sample=null;
    gpuTimer.head=(gpuTimer.head+1)%GPU_QUERY_COUNT;
    gpuTimer.count--;
  }
}
function beginGpuTimer() {
  if (!gpuTimer || gpuTimer.count===GPU_QUERY_COUNT) return false;
  const slot=gpuTimer.slots[(gpuTimer.head+gpuTimer.count)%GPU_QUERY_COUNT];
  slot.sample=benchmark?.recording ? benchmark : null;
  gl.beginQuery(gpuTimer.ext.TIME_ELAPSED_EXT,slot.query);
  return true;
}
function endGpuTimer(started) {
  if (!started) return;
  gl.endQuery(gpuTimer.ext.TIME_ELAPSED_EXT);
  gpuTimer.count++;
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
    control.textContent=portalsPaused ? 'Resume Portal' : 'Pause Portal';
    control.setAttribute('aria-pressed',String(portalsPaused));
  }
  for (const control of document.querySelectorAll('[data-mode]')) {
    control.value=control.dataset.mode==='arise' ? ariseMode : control.dataset.mode==='portal' ? portalMode : control.dataset.mode==='weather' ? (weather.autoMode ? 'auto' : weather.targetId) : crowdMode;
  }
}
let lastGraveLabel='';
function updateHud(now) {
  if (noticeUntil && now>=noticeUntil) { $('notice').hidden=true; noticeUntil=0; }
  $('hit').style.opacity=player.hit;
  const graveLabel=graveCooldown>0 ? `Grave Blast · ${graveCooldown.toFixed(1)} dtk` : 'Grave Blast · Q';
  if (graveLabel!==lastGraveLabel) {
    lastGraveLabel=graveLabel;
    $('graveButton').textContent=graveLabel;
  }
  if (now-lastHud<230) return;
  lastHud=now;
  fps=hudTime ? 1000*hudFrames/hudTime : 0;
  hudFrames=hudTime=0;
  $('fps').textContent=fps.toFixed(0);
  $('gpu').textContent=msText(gpuMs);
  $('gpu').parentElement.title=gpuTimer ? 'Waktu render dari query GPU asinkron' : 'Timer GPU tidak tersedia di browser ini';
  computeFrameStats();
  $('cpu').textContent=msText(cpuMs);
  $('frameStats').textContent=`${msText(frameP95Ms)} / ${msText(frameMaxMs)}`;
  $('draws').textContent=drawCalls;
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
    for (let i=0; i<activeCount; i++) {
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
  $('intensity').textContent=crowd.label;
  $('craters').textContent=`${deltaState.craterCount} / ${deltaState.chunkCount}`;
  $('destroyedProps').textContent=`${destroyedTreeCount} / ${destroyedBridgeCount} / ${destroyedStoneCount}`;
  $('debris').textContent=`${debrisActiveCount} / ${debrisSleepCount}`;
  $('waterStats').textContent=`${waterActiveCells} / ${msText(waterCpuMs)}`;
  $('kinetic').textContent=kineticCount;
  $('knockupStats').textContent=knockupActiveCount;
  const distOrigin = Math.round(Math.hypot(player.x + worldOrigin.originX, player.z + worldOrigin.originZ));
  $('originStats').textContent=`${distOrigin} m / ${worldOrigin.rebaseCount}`;
  $('culledStats').textContent=culledCount;
  $('wildGoblin').textContent=goblinCounts[WILD];
  $('corpses').textContent=speciesCounts(CORPSE);
  $('risen').textContent=speciesCounts(RISEN);
  $('portals').textContent=portalsPaused ? `0/10 · ${portalCount} dijeda` : `${portalCount}/10`;
  $('total').textContent=activeCount;
  $('envProps').textContent=`${treeCount} / ${ruinCount}`;
  let liveBursts=0;
  for (let i=GPU_PART_STATIC; i<GPU_PART_CAP; i++) {
    const o=i*GPU_PART_FLOATS;
    if (gpuPartData[o+11]>0.5 && simTime-gpuPartData[o+3]<=gpuPartData[o+7]) liveBursts++;
  }
  gpuParticleCount=GPU_PART_STATIC+liveBursts;
  $('gpuParticles').textContent=gpuParticleCount;
  const shLabel=shadowActive ? `${shadowSize}²` : 'skip';
  const iblShort=iblUseRgbM ? 'RGBM' : 'RGBA16F';
  $('weatherStats').textContent=`${weather.autoMode ? 'Otomatis · ' : ''}${WEATHER_PRESETS[weather.targetId].label} · ${shLabel} · ${iblShort}`;
  $('renderDpr').textContent=`${format.format(dpr)}×`;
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
  let spells=Number(graveAge>0);
  for (let i=0; i<BOLT_CAP; i++) spells+=Number(boltAge[i]>0);
  return shotKinds[ARROW]+' / '+shotKinds[ORB]+' / '+shotKinds[ROCK]+' / '+shotKinds[FIREBALL]+' / '+spells;
}
function populationLog() {
  let wyvAir=0, wyvGnd=0;
  if (wyvernCounts[WILD]+wyvernCounts[RISEN]>0) {
    for (let i=0; i<activeCount; i++) {
      const id=active[i];
      if (species[id]===WYVERN && kind[id]!==CORPSE) {
        if (wyvPhase[id]===WYV_GROUND) wyvGnd++; else wyvAir++;
      }
    }
  }
  return 'Intensitas '+crowd.label+' · Liar / Jasad / Bangkit · Serigala '+speciesBreakdown(WOLF)+
    ' · Goblin '+speciesBreakdown(GOBLIN)+' · Orc '+speciesBreakdown(ORC)+
    ' · Raksasa '+speciesBreakdown(OGRE)+' · Golem '+speciesBreakdown(GOLEM)+' · Ogre '+speciesBreakdown(BRUTE)+
    ' · Wyvern '+speciesBreakdown(WYVERN)+' ('+wyvAir+'U/'+wyvGnd+'D)'+
    ' · Pemanah '+speciesBreakdown(ARCHER)+' · Penyihir '+speciesBreakdown(MAGE)+
    ' · Proyektil (panah / sihir / batu / api / mantra) '+projectileBreakdown()+
    ' · Total unit aktif '+activeCount+' · Pohon / Reruntuhan '+treeCount+' / '+ruinCount+
    ' · GPU Particles '+gpuParticleCount+
    ' · Kawah / Chunk aktif '+deltaState.craterCount+' / '+deltaState.chunkCount+
    ' · Objek hancur (phn/jmb/batu) '+destroyedTreeCount+' / '+destroyedBridgeCount+' / '+destroyedStoneCount+
    ' · Puing aktif / tidur '+debrisActiveCount+' / '+debrisSleepCount+
    ' · Air aktif / CPU air ms '+waterActiveCells+' / '+msText(waterCpuMs)+
    ' · Jarak origin / rebase '+Math.round(Math.hypot(player.x+worldOrigin.originX,player.z+worldOrigin.originZ))+' m / '+worldOrigin.rebaseCount+
    ' · Culled '+culledCount+
    ' · Cuaca '+(weather.autoMode ? 'Otomatis · ' : '')+WEATHER_PRESETS[weather.targetId].label+' · Shadow '+(shadowActive ? shadowSize+'² ('+shadowDrawCalls+' calls)' : 'skip')+' · IBL '+iblFormat+
    ' · Frame p95 / max ms '+msText(frameP95Ms)+' / '+msText(frameMaxMs)+
    ' · Airborne / Tumbling '+kineticCount+' · Knockup aktif '+knockupActiveCount+' · Transfer momentum '+chainHits;
}
function scenario() {
  const ogres=ogreCounts[WILD]+ogreCounts[RISEN];
  const golems=bySpecies[GOLEM][WILD]+bySpecies[GOLEM][RISEN];
  const brutes=bruteCounts[WILD]+bruteCounts[RISEN];
  const wyverns=wyvernCounts[WILD]+wyvernCounts[RISEN];
  const orcs=orcCounts[WILD]+orcCounts[RISEN];
  if (!portalCount && !activeCount) return 'Dunia Kosong';
  return counts[MINION]+' minion + '+portalCount+' portal '+crowd.label+' '+PORTAL_LABEL[portalMode]+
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
    if (now<benchmark.drainUntil && gpuTimer?.slots.some(slot=>slot.sample===benchmark)) return;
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
  b.draws+=drawCalls;
  b.shDraws+=shadowDrawCalls;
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
    `${canvas.width}×${canvas.height} · DPR ${format.format(dpr)} · Gamma ${format.format(displayGamma)} · ${$('quality').value} · ${cameraNames[camera.mode]}`,
    `${scenario()} · ${populationLog()}`,
    `${msText(fps)} FPS · GPU ${msText(gpuMs)} ms · CPU AI/physics ${msText(cpuMs)} ms · p95 ${msText(frameP95Ms)} / max ${msText(frameMaxMs)} ms · ${drawCalls} draw calls (shadow ${shadowDrawCalls})`,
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
  firing=dragging=player.jump=false;
  boltRequested=ariseRequested=graveRequested=false;
  keys.clear();
  if (value) {
    cancelBenchmark();
    if (document.pointerLockElement===canvas) document.exitPointerLock();
    $('resume').focus({preventScroll:true});
  } else canvas.focus({preventScroll:true});
  updateAmbientRainAudio();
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
function installControls() {
  $('graveButton').title=`Grave Blast · cooldown ${format.format(BALANCE.graveBlast.cooldown)} dtk`;
  $('openMenu').onclick=()=>setPause(true);
  $('resume').onclick=()=>{ setPause(false); requestLock(); };
  $('cameraMode').onclick=()=>{ cycleCamera(); focusCanvas(); };
  $('arenaTab').onclick=()=>selectTab(false);
  $('settingsTab').onclick=()=>selectTab(true);
  $('sensitivity').oninput=()=>{ $('sensitivityValue').value=`${format.format(Number($('sensitivity').value))}×`; };
  loadDisplayGamma();
  $('gamma').oninput=()=>setDisplayGamma($('gamma').value,true);
  $('gammaReset').onclick=()=>{ setDisplayGamma(1.0,true); announce('Gamma · 1,00'); };
  $('metricsToggle').onclick=toggleMetrics;
  $('measure').onclick=startBenchmark;
  $('sfxVolume').oninput=()=>{
    audioVolume=Number($('sfxVolume').value)*.01;
    updateAudioControls();
  };
  window.addEventListener('pointerdown',unlockAudio,{passive:true});
  window.addEventListener('keydown',unlockAudio);
  const actions={one:openPortal,ring:openPortalRing,portalPause:()=>{
    portalsPaused=!portalsPaused; syncControls(); announce(portalsPaused ? 'Portal dijeda' : 'Portal aktif kembali');
  },clear:()=>{ portalCount=0; syncControls(); announce('Semua portal ditutup'); },
  returnCenter:()=>{
    if (worldOrigin.originX || worldOrigin.originZ) rebaseOrigin(-worldOrigin.originX, -worldOrigin.originZ);
    player.x = 0; player.z = 0; player.y = sampleTerrainHeightAndNormal(0, 0); player.vy = 0;
    playerVX = playerVZ = 0; playerGrounded = true;
    recenterDeltaWindow(0, 0); recenterWaterWindow(0, 0); updateStreamChunks(0, 0, true);
    updateCamera(); announce('Kembali ke tengah medan');
  },
  movePortals:()=>{
    for (let i = 0; i < portalCount; i++) {
      const a = i * TAU / Math.max(1, portalCount) + 0.18, r = 28 + 3.5 * Math.sin(i * 2.16);
      ensureSafeSpot(player.x + Math.sin(a) * r, player.z + Math.cos(a) * r, 3.0, safePos);
      portalX[i] = safePos[0]; portalZ[i] = safePos[1];
      portalY[i] = sampleTerrainHeightAndNormal(portalX[i], portalZ[i]);
      portalYaw[i] = a + Math.PI;
    }
    announce(portalCount ? 'Portal dipindahkan ke sekitar pemain' : 'Tidak ada portal aktif');
  },
  reset:()=>{
    resetArena(); announce('Arena dikosongkan');
  },craters:resetCraters,orc:()=>{ applyLook(); spawnOrc(); },ogre:()=>{ applyLook(); spawnBoss(OGRE); },
  golem:()=>{ applyLook(); spawnBoss(GOLEM); },brute:()=>{ applyLook(); spawnBoss(BRUTE); },wyvern:()=>{ applyLook(); spawnBoss(WYVERN); },crowd:spawnCrowd,grave:()=>{
    if (!paused) graveRequested=true;
  },audio:()=>{
    audioOn=!audioOn;
    if (audioOn) unlockAudio();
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
    if (control.dataset.mode==='arise') ariseMode=control.value;
    else if (control.dataset.mode==='portal') portalMode=control.value;
    else if (control.dataset.mode==='weather') {
      setWeather(control.value, false);
      announce(control.value === 'auto' ? `Cuaca · Otomatis (${WEATHER_PRESETS[weather.targetId].label})` : `Cuaca · ${WEATHER_PRESETS[control.value].label}`);
    } else {
      const previousPeriod=crowd.period;
      crowdMode=control.value;
      crowd=CROWD[crowdMode];
      for (let i=0; i<portalCount; i++) portalClock[i]*=crowd.period/previousPeriod;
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
    if (event.button===2) { ariseRequested=true; return; }
    if (event.button!==0) return;
    boltRequested=firing=true;
    requestLock();
  });
  window.addEventListener('mouseup',event=>{
    if (event.button===0) firing=false;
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
  window.addEventListener('blur',()=>{ setPause(true); updateAmbientRainAudio(); });
  document.addEventListener('visibilitychange',()=>{ if (document.hidden) setPause(true); updateAmbientRainAudio(); });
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
    if (code==='KeyP') { applyLook(); openPortal(); }
    if (code==='KeyE') ariseRequested=true;
    if (code==='KeyQ') graveRequested=true;
  });
  window.addEventListener('keyup',event=>keys.delete(event.code));
}

function frame(now) {
  if (!ready) return;
  const elapsed=previousFrame ? now-previousFrame : 0;
  previousFrame=now;
  const before=paused ? 0 : performance.now();
  resizeGraphics();
  if (!paused) {
    applyLook();
    accumulator+=clamp(elapsed*.001,0,.05);
    while (accumulator>=STEP) { simulate(STEP); accumulator-=STEP; }
  }
  refreshTerrainGraphics();
  updateViewProjection();
  if (weather.active.shadowStrength >= 0.06 && shadowFBO && shadowMapTex) updateShadowMatrix();
  prepareInstances();
  for (const batch of dynamicBatches) uploadBatch(batch);
  const cpu=paused ? 0 : performance.now()-before;
  if (!paused) sampleCpu(elapsed,cpu);
  render();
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
try {
  if (!gl) throw new Error('WebGL2 tidak tersedia di browser ini.');
  initGraphics();
  resetArena();
  installControls();
  ready=true;
  window.__hordeDebug = {
    getState: () => ({
      originX: worldOrigin.originX, originZ: worldOrigin.originZ, rebaseCount: worldOrigin.rebaseCount, simTime, simTick, paused,
      player: { x: player.x, y: player.y, z: player.z, wx: player.x + worldOrigin.originX, wz: player.z + worldOrigin.originZ, vy: player.vy, grounded: playerGrounded, hp: player.hp, hits: player.hits, knockupImmunity: playerKnockupImmunity },
      camera: { mode: camera.mode, x: camera.x, y: camera.y, z: camera.z, yaw: camera.yaw, pitch: camera.pitch },
      counts: { minions: counts[MINION], wild: counts[WILD], corpses: counts[CORPSE], risen: counts[RISEN], total: activeCount, portals: portalCount },
      bySpecies: {
        wolf: Array.from(bySpecies[WOLF]), goblin: Array.from(bySpecies[GOBLIN]), ogre: Array.from(bySpecies[OGRE]),
        skeleton: Array.from(bySpecies[SKELETON]), golem: Array.from(bySpecies[GOLEM]),
        archer: Array.from(bySpecies[ARCHER]), mage: Array.from(bySpecies[MAGE]),
        orc: Array.from(bySpecies[ORC]), brute: Array.from(bySpecies[BRUTE]), wyvern: Array.from(bySpecies[WYVERN])
      },
      knockupActiveCount, kineticCount,
      shotKinds: Array.from(shotKinds),
      gpuPartCap: GPU_PART_CAP, gpuPartBurstCap: GPU_PART_BURST, gpuParticleCount,
      craterCount: deltaState.craterCount, chunkCount: deltaState.chunkCount,
      destroyed: { tree: destroyedTreeCount, bridge: destroyedBridgeCount, stone: destroyedStoneCount },
      debris: { active: debrisActiveCount, sleeping: debrisSleepCount, total: debrisActive },
      water: { sleeping: waterSleeping, activeCells: waterActiveCells, cpuMs: waterCpuMs, winX: wWinX, winZ: wWinZ },
      culledCount, drawCalls, shadowDrawCalls, cpuMs, gpuMs, fps, frameP95Ms, frameMaxMs,
      bridgeSegIntact: Array.from(bridgeSegIntact),
      balance: BALANCE, crowdCalm: CROWD.calm, voiceCap: VOICE_CAP,
      propCount, loadedChunkCount: loadedChunks.size,
      fallingCount,
      gamma: displayGamma,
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
        sunDir: weather.active.sunDir.slice(), shadowLightDir: shadowLightDir.slice(),
        lightningFlash: weather.lightningFlash, lightningCount: weather.lightningCount,
        thunderScheduledCount: weather.thunderScheduledCount, thunderQueueLen: weather.thunderQueue.length
      },
      shadow: {
        size: shadowSize, active: shadowActive, drawCalls: shadowDrawCalls,
        format: shadowFormat, snappedCenter: shadowSnappedCenter.slice(), hasNaN: shadowHasNaN,
        extent: SHADOW_EXTENT
      },
      ibl: {
        format: iblFormat, useRgbM: iblUseRgbM, maxTextureUnits,
        bakes: weather.iblBakes, blend: weather.iblBlend, ready: iblReady
      },
      audio: {
        on: audioOn, activeVoices, peakVoices, voiceCap: VOICE_CAP,
        hasRainNode: !!rainGain, rainGainValue: rainGain ? rainGain.gain.value : 0,
        activeThunderVoices
      }
    }),
    setWeather: (id, instant = false) => setWeather(id, instant),
    setGamma: (v, persist = true) => setDisplayGamma(v, persist),
    advanceAutoWeather: () => advanceAutoWeather(),
    triggerLightning: () => { triggerLightning(); return { flash: weather.lightningFlash, dir: weather.lightningDir.slice(), thunderQueueLen: weather.thunderQueue.length }; },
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
      player.vy = 0; playerVX = playerVZ = 0; playerGrounded = true;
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
      for (let i = 0; i < propCount && out.length < limit; i++) {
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
      for (let s = 0; s < shotCount; s++) {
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
    emitGpuBurstAtWorld: (wx, wy, wz, count, type) => emitGpuBurst(wx - worldOrigin.originX, wy, wz - worldOrigin.originZ, count, type),
    triggerSkill: (id, action, wx, wz) => {
      if (id < 0 || !kind[id]) return false;
      const lx = wx !== undefined ? wx - worldOrigin.originX : x[id] + Math.sin(yaw[id]) * 2.0;
      const lz = wz !== undefined ? wz - worldOrigin.originZ : z[id] + Math.cos(yaw[id]) * 2.0;
      startSkill(id, action, lx, lz, sampleTerrainHeightAndNormal(lx, lz) + 1.0);
      return true;
    },
    ariseAt: (wx, wz, mode = 'mass') => {
      const prevMode = ariseMode;
      ariseMode = mode;
      const lx = wx - worldOrigin.originX, lz = wz - worldOrigin.originZ;
      buildHash();
      let raised = 0;
      if (mode === 'single') {
        const id = selectCorpse(lx, lz);
        if (id >= 0) { raiseCorpse(id); raised = 1; }
      } else {
        for (let i = 0; i < activeCount; i++) {
          const id = active[i];
          if (corpseInRange(id, lx, lz)) { raiseCorpse(id); raised++; }
        }
      }
      ariseMode = prevMode;
      return raised;
    },
    getRendererInfo: () => {
      const ext = gl.getExtension('WEBGL_debug_renderer_info');
      return {
        renderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
        vendor: ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
        version: gl.getParameter(gl.VERSION)
      };
    },
    getCountsBySpecies: () => ({
      wolf: Array.from(bySpecies[WOLF]), goblin: Array.from(bySpecies[GOBLIN]), ogre: Array.from(bySpecies[OGRE]),
      skeleton: Array.from(bySpecies[SKELETON]), golem: Array.from(bySpecies[GOLEM]),
      archer: Array.from(bySpecies[ARCHER]), mage: Array.from(bySpecies[MAGE]),
      orc: Array.from(bySpecies[ORC]), brute: Array.from(bySpecies[BRUTE]), wyvern: Array.from(bySpecies[WYVERN])
    }),
    spawnWoodAtWorld: (wx, wz, wy) => {
      spawnDebrisPiece(wx - worldOrigin.originX, wy !== undefined ? wy : RIVER_WATER_Y + 0.1, wz - worldOrigin.originZ, 0, 0, 0, DEBRIS_WOOD_LOG, 0.45, 30);
      return debrisActiveList[debrisActiveCount - 1];
    },
    getDebrisPos: i => ({ wx: debrisX[i] + worldOrigin.originX, wy: debrisY[i], wz: debrisZ[i] + worldOrigin.originZ, vx: debrisVX[i], vz: debrisVZ[i], mat: debrisMaterial[i], sleep: debrisSleep[i], inWater: debrisInWater[i], life: debrisLife[i] }),
    getWaterStats: () => {
      let maxD = 0, bad = 0;
      for (let i = 0; i < WATER_CELLS; i++) {
        if (!Number.isFinite(wDepth[i])) bad++;
        else if (wDepth[i] > maxD) maxD = wDepth[i];
      }
      return { maxDepth: maxD, nanCount: bad, activeCells: waterActiveCells, sleeping: waterSleeping, cpuMs: waterCpuMs };
    },
    stepN: (n) => { for (let i = 0; i < n; i++) simulate(STEP); },
    constants: { RIVER_WATER_Y, BRIDGE_X, BRIDGE_Z, BRIDGE_UX, BRIDGE_UZ, BRIDGE_TX, BRIDGE_TZ, BRIDGE_HALF_SPAN, BRIDGE_CROWN_Y, BRIDGE_SEG_LEN, FORD_Z, PROP_PINE, PROP_OAK, PROP_PILLAR, PROP_WALL, PROP_MONOLITH, PROP_BUSH, WOLF, GOBLIN, OGRE, SKELETON, GOLEM, ARCHER, MAGE, ORC, BRUTE, WYVERN, WILD, CORPSE, RISEN, MINION, SLAM, SWEEP, LEAP, SMASH, THROW, SHOOT, CAST, STOMP, UPHEAVAL, CLOBBER, WING_BUFFET, TAIL_SWIPE, WYV_AIR, WYV_DIVE_TELEGRAPH, WYV_DIVING, WYV_GROUND, WYV_TAKEOFF, FIREBALL }
  };
  requestAnimationFrame(frame);
} catch (error) {
  console.error(error);
  showFatal(error.message);
}
