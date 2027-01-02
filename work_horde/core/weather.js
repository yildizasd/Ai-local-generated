// @ts-check
import { TAU } from '../config/constants.js';
import { DEFAULT_WEATHER, WEATHER_CYCLE_ORDER, WEATHER_PRESETS } from '../config/weather.js';
import { clamp, mix, smoothstep } from './math.js';

/** @typedef {import('../config/weather.js').WeatherId} WeatherId */
/** @typedef {import('../config/weather.js').WeatherParams} WeatherParams */
/**
 * @typedef {object} WeatherHooks
 * @property {(slot: 'A' | 'B', params: WeatherParams) => void} onBake
 * @property {() => void} onTransitionEnd
 * @property {(intensity: number) => void} onRain
 * @property {(distance: number) => void} onThunder
 * @property {() => void} onSelection
 */

const nextAutoWeatherInterval = () => 60 + Math.random() * 30;
const GAMMA_STORAGE_KEY = 'medanArwah.gamma';
let displayGamma = 1.0;

export function getDisplayGamma() {
  return displayGamma;
}

/** @param {unknown} val @param {boolean} [persist] */
export function setDisplayGamma(val, persist = true) {
  const num = Number(val);
  displayGamma = Number.isFinite(num) ? Math.round(clamp(num, 0.80, 1.60) * 20) / 20 : 1.0;
  if (persist) {
    try { localStorage.setItem(GAMMA_STORAGE_KEY, displayGamma.toFixed(2)); } catch {}
  }
  return displayGamma;
}

export function loadDisplayGamma() {
  let saved = null;
  try { saved = localStorage.getItem(GAMMA_STORAGE_KEY); } catch {}
  return setDisplayGamma(saved !== null ? Number(saved) : 1.0, false);
}

/** @param {WeatherParams} src */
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
/** @param {WeatherParams} out @param {WeatherParams} src */
function copyWeatherParams(out, src) {
  copyVector(out.sunDir, src.sunDir);
  copyVector(out.sunColor, src.sunColor);
  copyVector(out.zenith, src.zenith);
  copyVector(out.horizon, src.horizon);
  copyVector(out.horizonSun, src.horizonSun);
  copyVector(out.groundBounce, src.groundBounce);
  copyVector(out.mieColor, src.mieColor);
  copyVector(out.fogColor, src.fogColor);
  copyVector(out.fogSunColor, src.fogSunColor);
  copyVector(out.windDir, src.windDir);
  out.sunDisc = src.sunDisc;
  out.mieStrength = src.mieStrength;
  out.cloudCover = src.cloudCover;
  out.cloudDarkness = src.cloudDarkness;
  out.cloudSpeed = src.cloudSpeed;
  out.cloudScale = src.cloudScale;
  out.fogDensity = src.fogDensity;
  out.shadowStrength = src.shadowStrength;
  out.shadowSoftness = src.shadowSoftness;
  out.wetness = src.wetness;
  out.rainIntensity = src.rainIntensity;
  out.storminess = src.storminess;
  out.windStrength = src.windStrength;
  out.iblIntensity = src.iblIntensity;
  out.exposure = src.exposure;
}

/** @param {number[]} out @param {readonly number[]} src */
function copyVector(out, src) {
  for (let i = 0; i < out.length; i++) out[i] = src[i];
}

/**
 * @param {number[]} out
 * @param {number[]} a
 * @param {number[]} b
 * @param {number} t
 */
function lerpVec3(out, a, b, t) {
  out[0] = a[0] + (b[0] - a[0]) * t;
  out[1] = a[1] + (b[1] - a[1]) * t;
  out[2] = a[2] + (b[2] - a[2]) * t;
}
/**
 * @param {WeatherParams} out
 * @param {WeatherParams} a
 * @param {WeatherParams} b
 * @param {number} t
 */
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
const thunderWaits = /** @type {number[]} */ ([]);
const thunderDistances = /** @type {number[]} */ ([]);
const state = {
  currentId: /** @type {WeatherId} */ (DEFAULT_WEATHER),
  targetId: /** @type {WeatherId} */ (DEFAULT_WEATHER),
  fromSnap: cloneWeatherParams(WEATHER_PRESETS[DEFAULT_WEATHER]),
  active: cloneWeatherParams(WEATHER_PRESETS[DEFAULT_WEATHER]),
  transitionT: 1.0,
  transitionDur: 2.1,
  transitioning: false,
  iblBlend: 0.0,
  cloudPhase: 0.0,
  lightningFlash: 0.0,
  lightningDir: [0.32, 0.34, -0.88],
  lightningAge: 99,
  lightningDur: 0.48,
  lightningNext: 4.5,
  lightningCount: 0,
  thunderScheduledCount: 0,
  get thunderPending() { return thunderWaits.length; },
  autoMode: false,
  autoTimer: 0.0,
  autoInterval: 75.0
};
/** @type {WeatherHooks | undefined} */
let hooks;

/** @param {WeatherHooks} value */
export function initWeatherHooks(value) {
  hooks = value;
}

/** Live weather values for UI and rendering. Core owns the mutable state. */
export const weather = /** @type {Readonly<typeof state>} */ (state);

function resetLightning() {
  state.lightningFlash = 0;
  state.lightningAge = 99;
  thunderWaits.length = thunderDistances.length = 0;
}

export function resetArenaWeather() {
  resetLightning();
  state.lightningNext = 3.5;
}

export function advanceAutoWeather() {
  const idx = WEATHER_CYCLE_ORDER.indexOf(state.targetId);
  const nextId = WEATHER_CYCLE_ORDER[(idx >= 0 ? idx + 1 : 0) % WEATHER_CYCLE_ORDER.length];
  state.autoTimer = 0.0;
  state.autoInterval = nextAutoWeatherInterval();
  return setWeather(nextId, false, true);
}
export function triggerLightning() {
  const az = Math.random() * TAU;
  const elev = 0.22 + Math.random() * 0.33;
  const ce = Math.cos(elev);
  state.lightningDir[0] = Math.cos(az) * ce;
  state.lightningDir[1] = Math.sin(elev);
  state.lightningDir[2] = Math.sin(az) * ce;
  state.lightningAge = 0;
  state.lightningDur = 0.48;
  state.lightningFlash = 1.25;
  state.lightningCount++;
  const delay = 0.6 + Math.random() * 1.9;
  thunderWaits.push(delay);
  thunderDistances.push(clamp((delay - 0.6) / 1.9, 0, 1));
  state.thunderScheduledCount++;
  state.lightningNext = 4.5 + Math.random() * 7.0;
}
/**
 * @param {string} id
 * @param {boolean} [instant]
 * @param {boolean} [keepAuto]
 */
export function setWeather(id, instant = false, keepAuto = false) {
  if (id === 'auto') {
    state.autoMode = true;
    state.autoTimer = 0.0;
    state.autoInterval = nextAutoWeatherInterval();
    hooks?.onSelection();
    return true;
  }
  if (!Object.hasOwn(WEATHER_PRESETS, id)) return false;
  const presetId = /** @type {WeatherId} */ (id);
  const preset = WEATHER_PRESETS[presetId];
  if (!keepAuto) {
    state.autoMode = false;
    state.autoTimer = 0.0;
  }
  if (instant) {
    state.currentId = presetId;
    state.targetId = presetId;
    copyWeatherParams(state.fromSnap, preset);
    copyWeatherParams(state.active, preset);
    state.transitionT = 1.0;
    state.transitioning = false;
    state.iblBlend = 0.0;
    hooks?.onBake('A', state.active);
    if (preset.storminess < 0.35) {
      resetLightning();
    } else {
      state.lightningNext = Math.min(state.lightningNext, 4.5);
    }
    hooks?.onRain(state.active.rainIntensity);
    hooks?.onSelection();
    return true;
  }
  if (!state.transitioning && state.currentId === id) return true;
  // Consecutive mid-transition switch safeguard: bake current blended state into slot A first (0 pop).
  if (state.transitioning && state.iblBlend > 0.005) {
    hooks?.onBake('A', state.active);
  }
  copyWeatherParams(state.fromSnap, state.active);
  state.targetId = presetId;
  state.transitionT = 0.0;
  state.transitioning = true;
  state.iblBlend = 0.0;
  hooks?.onBake('B', preset);
  if (preset.storminess > 0.35 && state.lightningNext > 5.0) state.lightningNext = 4.2;
  hooks?.onSelection();
  return true;
}
/** @param {number} dt */
export function stepWeather(dt) {
  if (state.transitioning) {
    state.transitionT = Math.min(1.0, state.transitionT + dt / state.transitionDur);
    const s = smoothstep(0, 1, state.transitionT);
    lerpWeatherParams(state.active, state.fromSnap, WEATHER_PRESETS[state.targetId], s);
    state.iblBlend = s;
    if (state.transitionT >= 1.0) {
      hooks?.onTransitionEnd();
      state.currentId = state.targetId;
      state.transitioning = false;
      state.iblBlend = 0.0;
    }
    hooks?.onRain(state.active.rainIntensity);
  } else if (state.autoMode) {
    state.autoTimer += dt;
    if (state.autoTimer >= state.autoInterval) advanceAutoWeather();
  }
  state.cloudPhase += dt * (0.35 + state.active.cloudSpeed * 0.65);
  if (state.active.storminess > 0.35) {
    state.lightningNext -= dt;
    if (state.lightningNext <= 0) triggerLightning();
  } else if (state.lightningAge >= state.lightningDur) {
    state.lightningFlash = 0;
  }
  if (state.lightningAge < state.lightningDur) {
    state.lightningAge += dt;
    const t = state.lightningAge;
    const p1 = Math.exp(-t * 14.0);
    const p2 = t > 0.11 ? Math.exp(-(t - 0.11) * 16.0) * 0.78 : 0;
    const p3 = t > 0.24 ? Math.exp(-(t - 0.24) * 22.0) * 0.36 : 0;
    state.lightningFlash = clamp(Math.max(p1, p2, p3) * 1.25, 0, 1.35);
    if (t >= state.lightningDur) state.lightningFlash = 0;
  }
  for (let i = thunderWaits.length - 1; i >= 0; i--) {
    thunderWaits[i] -= dt;
    if (thunderWaits[i] <= 0) {
      const distance = thunderDistances[i];
      const last = thunderWaits.length - 1;
      for (let j = i; j < last; j++) {
        thunderWaits[j] = thunderWaits[j + 1];
        thunderDistances[j] = thunderDistances[j + 1];
      }
      thunderWaits.length = thunderDistances.length = last;
      hooks?.onThunder(distance);
    }
  }
}
