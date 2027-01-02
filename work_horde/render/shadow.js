// @ts-check
import { camera, player, staff, worldOrigin } from '../core/state.js';
import { weather } from '../core/weather.js';
import { sampleTerrainHeightAndNormal } from '../world/terrain.js';
import { OPAQUE_PROP_ORDER } from './meshes.js';
import { bindTextureUnit, textureUnits } from './textures.js';

/** @typedef {ReturnType<typeof import('./gl.js').createProgram>} ProgramEntry */
/** @typedef {import('./meshes.js').TerrainMeshes} TerrainMeshes */
/** @typedef {import('./shaders/programs.js').ScenePrograms} ScenePrograms */
/** @typedef {ReturnType<typeof import('./meshes.js').createInstanceMeshes>} InstanceMeshes */
/** @typedef {import('./meshes.js').InstanceBatch} InstanceBatch */

export const SHADOW_EXTENT = 42.0;
const SHADOW_DEPTH = 140.0;

/** @param {WebGL2RenderingContext} gl @param {HTMLCanvasElement} canvas @param {number} size */
export function createShadow(gl, canvas, size) {
  let shadowSize = size, shadowFormat = '—', shadowActive = false;
  /** @type {WebGLFramebuffer | null} */
  let shadowFBO = null;
  /** @type {WebGLTexture | null} */
  let shadowMapTex = null;
  let shadowHasNaN = false;
  const shadowVP = new Float32Array(16);
  const shadowSnappedCenter = [0, 0, 0];
  const shadowLightDir = [0, 1, 0];

  /** @param {number} size */
  function setupShadowResources(size) {
    if (shadowFBO && shadowSize === size && shadowMapTex) return;
    if (shadowFBO) gl.deleteFramebuffer(shadowFBO);
    if (shadowMapTex) gl.deleteTexture(shadowMapTex);
    shadowSize = size;
    shadowFBO = gl.createFramebuffer();
    gl.activeTexture(gl.TEXTURE0 + textureUnits.uShadowMap);
    /** @param {number} internalFmt @param {string} label */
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
    bindTextureUnit(gl, textureUnits.uShadowMap, shadowMapTex);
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

  function prepareShadow() {
    if (weather.active.shadowStrength >= 0.06 && shadowFBO && shadowMapTex) updateShadowMatrix();
  }

  /**
   * @param {ScenePrograms} programs
   * @param {TerrainMeshes} geometry
   * @param {InstanceMeshes} meshes
   * @param {InstanceBatch[]} actorBatches
   * @param {(entry: ProgramEntry) => void} useProgram
   */
  function drawShadowPass(programs, geometry, meshes, actorBatches, useProgram) {
    const { envBatches, bridgeMesh, debrisBatch } = meshes;
    // 0. Texel-snapped directional shadow depth pass (100% skipped in storm when shadowStrength < 0.06).
    shadowActive = weather.active.shadowStrength >= 0.06 && !!shadowFBO && !!shadowMapTex;
    if (!shadowActive) return 0;
    let shadowDrawCalls = 0;
    bindTextureUnit(gl, textureUnits.uShadowMap, null);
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
    for (const idx of OPAQUE_PROP_ORDER) {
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
    for (const b of actorBatches) {
      if (!b.count) continue;
      gl.bindVertexArray(b.vao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, b.length, b.count);
      shadowDrawCalls++;
    }
    gl.disable(gl.POLYGON_OFFSET_FILL);
    gl.colorMask(true, true, true, true);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, canvas.width, canvas.height);
    bindTextureUnit(gl, textureUnits.uShadowMap, shadowMapTex);
    gl.activeTexture(gl.TEXTURE0);
    return shadowDrawCalls;
  }

  setupShadowResources(size);
  return {
    setupShadowResources, prepareShadow, drawShadowPass,
    matrix: shadowVP,
    snappedCenter: Object.freeze({ get x() { return shadowSnappedCenter[0]; }, get z() { return shadowSnappedCenter[2]; } }),
    get size() { return shadowSize; },
    get active() { return shadowActive; },
    get format() { return shadowFormat; },
    get hasNaN() { return shadowHasNaN; },
    getSnappedCenter: () => shadowSnappedCenter.slice(),
    getLightDir: () => shadowLightDir.slice(),
  };
}
