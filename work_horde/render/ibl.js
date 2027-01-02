// @ts-check
import { bindTextureUnit, textureUnits } from './textures.js';
import { uploadWeatherUniforms } from './weatherUniforms.js';

/** @typedef {import('../config/weather.js').WeatherParams} WeatherParams */
/** @typedef {ReturnType<typeof import('./gl.js').createProgram>} ProgramEntry */

const IBL_W = 256, IBL_H = 128, IBL_MIPS = 5;
const IBL_SPREADS = [0.0, 0.14, 0.28, 0.52, 0.95];

/** @param {WebGL2RenderingContext} gl */
export function probeIblFormat(gl) {
  const maxTextureUnits = gl.getParameter(gl.MAX_TEXTURE_IMAGE_UNITS);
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
  return { useRgbM: !ok, format: ok ? 'RGBA16F' : 'RGBA8 RGBM', maxTextureUnits };
}

/**
 * @param {WebGL2RenderingContext} gl
 * @param {HTMLCanvasElement} canvas
 * @param {boolean} iblUseRgbM
 * @param {ProgramEntry} skyP
 * @param {ProgramEntry} preP
 */
export function createIbl(gl, canvas, iblUseRgbM, skyP, preP) {
  const iblQuadVao = gl.createVertexArray();
  const iblFBO = gl.createFramebuffer();
  if (!iblFBO || !iblQuadVao) throw new Error('Gagal membuat framebuffer IBL');
  gl.activeTexture(gl.TEXTURE0 + textureUnits.uSrcTex);
  let iblTexA = createIblTexture();
  let iblTexB = createIblTexture();
  gl.bindTexture(gl.TEXTURE_2D, null);
  gl.activeTexture(gl.TEXTURE0);
  let bakes = 0;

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
  /**
   * @param {'A' | 'B'} slot
   * @param {WeatherParams} params
   */
  function bakeIblSlot(slot, params) {
    const targetTex = slot === 'A' ? iblTexA : iblTexB;
    // Unbind IBL slots to prevent WebGL feedback loops while baking.
    bindTextureUnit(gl, textureUnits.uIblA, null);
    bindTextureUnit(gl, textureUnits.uIblB, null);
    bindTextureUnit(gl, textureUnits.uSrcTex, null);
    gl.disable(gl.DEPTH_TEST);
    gl.disable(gl.BLEND);
    gl.disable(gl.CULL_FACE);
    gl.depthMask(false);
    gl.bindFramebuffer(gl.FRAMEBUFFER, iblFBO);
    gl.bindVertexArray(iblQuadVao);

    // Mip 0: procedural equirectangular HDR sky + ground bounce
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, targetTex, 0);
    gl.viewport(0, 0, IBL_W, IBL_H);
    gl.useProgram(skyP.program);
    uploadWeatherUniforms(gl, skyP.locations, params);
    gl.drawArrays(gl.TRIANGLES, 0, 3);

    // Mips 1..4: spherical tangent-frame prefilter (13-tap) from previous mip
    gl.useProgram(preP.program);
    gl.uniform1i(preP.locations.uSrcTex, textureUnits.uSrcTex);
    bindTextureUnit(gl, textureUnits.uSrcTex, targetTex);
    for (let lvl = 1; lvl < IBL_MIPS; lvl++) {
      const w = IBL_W >> lvl, h = IBL_H >> lvl;
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_BASE_LEVEL, lvl - 1);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAX_LEVEL, lvl - 1);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, targetTex, lvl);
      gl.viewport(0, 0, w, h);
      gl.uniform1f(preP.locations.uSrcLevel, lvl - 1);
      gl.uniform1f(preP.locations.uSpread, IBL_SPREADS[lvl]);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_BASE_LEVEL, 0);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAX_LEVEL, IBL_MIPS - 1);
    gl.bindTexture(gl.TEXTURE_2D, null);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, canvas.width || 1, canvas.height || 1);
    bindTextureUnit(gl, textureUnits.uIblA, iblTexA);
    bindTextureUnit(gl, textureUnits.uIblB, iblTexB);
    gl.activeTexture(gl.TEXTURE0);
    gl.depthMask(true);
    gl.enable(gl.DEPTH_TEST);
    bakes++;
  }

  function finishIblTransition() {
    const tmp = iblTexA;
    iblTexA = iblTexB;
    iblTexB = tmp;
    bindTextureUnit(gl, textureUnits.uIblA, iblTexA);
    bindTextureUnit(gl, textureUnits.uIblB, iblTexB);
    gl.activeTexture(gl.TEXTURE0);
  }

  return { bakeIblSlot, finishIblTransition, get bakes() { return bakes; } };
}
