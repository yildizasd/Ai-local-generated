// @ts-check
import { getDisplayGamma, weather } from '../core/weather.js';

/** @typedef {import('../config/weather.js').WeatherParams} WeatherParams */
/** @typedef {ReturnType<typeof import('./gl.js').createProgram>} ProgramEntry */
/** @typedef {{active: boolean, matrix: Float32Array, size: number}} ShadowUniforms */

/**
 * @param {WebGL2RenderingContext} gl
 * @param {ProgramEntry["locations"]} u
 * @param {WeatherParams} p
 * @param {ShadowUniforms} [shadow]
 */
export function uploadWeatherUniforms(gl, u, p, shadow) {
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
  if (u.uGamma) gl.uniform1f(u.uGamma, getDisplayGamma());
  if (u.uWind) gl.uniform4f(u.uWind, p.windDir[0], p.windDir[1], p.windStrength, weather.cloudPhase);
  if (u.uLightning) gl.uniform4f(u.uLightning, weather.lightningDir[0], weather.lightningDir[1], weather.lightningDir[2], weather.lightningFlash);
  if (u.uIblParams) gl.uniform4f(u.uIblParams, p.iblIntensity, weather.iblBlend, shadow?.active ? p.shadowStrength : 0.0, p.shadowSoftness);
  if (shadow && u.uShadowVP) gl.uniformMatrix4fv(u.uShadowVP, false, shadow.matrix);
  if (shadow && u.uShadowTexel) gl.uniform2f(u.uShadowTexel, 1.0 / shadow.size, 1.0 / shadow.size);
}
