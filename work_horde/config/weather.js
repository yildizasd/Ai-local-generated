// @ts-check
// Linear HDR sky, sun, and fog colors. The preset vectors are normalized once.
/** @param {number[]} a */
function norm3(a) {
  const l = Math.hypot(a[0], a[1], a[2]) || 1;
  return [a[0] / l, a[1] / l, a[2] / l];
}
/** @param {number[]} a */
function norm2(a) {
  const l = Math.hypot(a[0], a[1]) || 1;
  return [a[0] / l, a[1] / l];
}

export const WEATHER_ORDER = /** @type {const} */ (['clear', 'sunrise', 'sunset', 'lightRain', 'storm']);
export const WEATHER_CYCLE_ORDER = /** @type {const} */ (['sunrise', 'clear', 'sunset', 'lightRain', 'storm']);
export const DEFAULT_WEATHER = 'sunset';

export const WEATHER_PRESETS = {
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

export const QUALITY_PRESETS = {
  High: { dpr: 1.25, fixedDpr: false, shadowSize: 2048 },
  High150: { dpr: 1.5, fixedDpr: true, shadowSize: 2048 },
  Medium: { dpr: 1, fixedDpr: false, shadowSize: 1024 },
};

/** @typedef {keyof typeof WEATHER_PRESETS} WeatherId */
/** @typedef {Omit<(typeof WEATHER_PRESETS)[WeatherId], 'id' | 'label'>} WeatherParams */
/** @typedef {(typeof QUALITY_PRESETS)[keyof typeof QUALITY_PRESETS]} QualityPreset */

const defaultQuality = { dpr: 1, fixedDpr: false, shadowSize: 2048 };

/** @param {string} id */
export function getQualityPreset(id) {
  return Object.hasOwn(QUALITY_PRESETS, id) ? QUALITY_PRESETS[/** @type {keyof typeof QUALITY_PRESETS} */ (id)] : defaultQuality;
}
