// @ts-check
import { DELTA_SIDE, TAU } from '../config/constants.js';
import { clamp, mix, smoothstep } from '../core/math.js';
import { WATER_N } from '../world/water.js';

/** Fixed WebGL2 texture slots. Slot 14 is scratch space during the IBL bake. */
export const textureUnits = Object.freeze({
  uFarDelta: 0,
  uGroundGrass: 1,
  uGroundRock: 2,
  uGroundNormal: 3,
  uStoneAlbedo: 4,
  uStoneNormal: 5,
  uBarkAlbedo: 6,
  uBarkNormal: 7,
  uLeafAlbedo: 8,
  uWaterNormal: 9,
  uWaterFlow: 10,
  uIblA: 11,
  uIblB: 12,
  uShadowMap: 13,
  uSrcTex: 14,
});

/** @param {WebGL2RenderingContext} gl @param {number} unit @param {WebGLTexture | null} texture */
export function bindTextureUnit(gl, unit, texture) {
  gl.activeTexture(gl.TEXTURE0 + unit);
  gl.bindTexture(gl.TEXTURE_2D, texture);
}

/**
 * @param {WebGL2RenderingContext} gl
 * @param {import('./shaders/programs.js').ScenePrograms} programs
 */
export function bindSceneSamplers(gl, programs) {
  const samplers = Object.entries(textureUnits);
  for (const {program, locations} of Object.values(programs)) {
    gl.useProgram(program);
    for (const [name, unit] of samplers) {
      if (locations[name]) gl.uniform1i(locations[name], unit);
    }
    if (locations.uIsBridge) gl.uniform1i(locations.uIsBridge, 0);
  }
}

// --- Offline procedural PBR textures (256x256 Uint8Array, tileable, mipmapped) ---
/**
 * @param {number} ix
 * @param {number} iy
 * @param {number} period
 * @param {number} seed
 */
function pbrHash2(ix, iy, period, seed) {
  const x = ((ix % period) + period) % period;
  const y = ((iy % period) + period) % period;
  let h = Math.imul(x, 374761393) + Math.imul(y, 668265263) + Math.imul(seed, 1442695041);
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}
/**
 * @param {number} u
 * @param {number} v
 * @param {number} freq
 * @param {number} seed
 */
function pbrNoise2(u, v, freq, seed) {
  const x = u * freq, y = v * freq;
  const ix = Math.floor(x), iy = Math.floor(y);
  const fx = x - ix, fy = y - iy;
  const sx = fx * fx * (3 - 2 * fx), sy = fy * fy * (3 - 2 * fy);
  const a = pbrHash2(ix, iy, freq, seed), b = pbrHash2(ix + 1, iy, freq, seed);
  const c = pbrHash2(ix, iy + 1, freq, seed), d = pbrHash2(ix + 1, iy + 1, freq, seed);
  return mix(mix(a, b, sx), mix(c, d, sx), sy);
}
/**
 * @param {number} u
 * @param {number} v
 * @param {number} baseFreq
 * @param {number} seed
 * @param {number} [octaves]
 */
function pbrFbm(u, v, baseFreq, seed, octaves = 4) {
  let sum = 0, amp = 0.5, norm = 0, f = baseFreq;
  for (let i = 0; i < octaves; i++) {
    sum += pbrNoise2(u, v, f, seed + i * 17) * amp;
    norm += amp; amp *= 0.5; f *= 2;
  }
  return sum / norm;
}
/**
 * @param {WebGL2RenderingContext} gl
 * @param {number} size
 * @param {Uint8Array} data
 * @param {number} maxAniso
 */
function uploadTexRGBA(gl, size, data, maxAniso) {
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
/**
 * @param {number} size
 * @param {Float32Array} hField
 * @param {number} strength
 * @param {(index: number, height: number) => number} roughFn
 */
function heightToNormalRGBA(size, hField, strength, roughFn) {
  const out = new Uint8Array(size * size * 4);
  /** @param {number} x @param {number} y */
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
/** @param {WebGL2RenderingContext} gl */
function createPbrTextures(gl) {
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

  return {
    groundGrass: uploadTexRGBA(gl, S, gAlb, maxAniso),
    groundRock: uploadTexRGBA(gl, S, rAlb, maxAniso),
    groundNormal: uploadTexRGBA(gl, S, gNorm, maxAniso),
    stoneAlbedo: uploadTexRGBA(gl, S, sAlb, maxAniso),
    stoneNormal: uploadTexRGBA(gl, S, sNorm, maxAniso),
    barkAlbedo: uploadTexRGBA(gl, S, bAlb, maxAniso),
    barkNormal: uploadTexRGBA(gl, S, bNorm, maxAniso),
    leafAlbedo: uploadTexRGBA(gl, S, lAlb, maxAniso),
    waterNormal: uploadTexRGBA(gl, S, wNorm, maxAniso)
  };
}


/** @param {WebGL2RenderingContext} gl */
export function initPbrTextures(gl) {
  const material = createPbrTextures(gl);
  const textures = [
    material.groundGrass, material.groundRock, material.groundNormal,
    material.stoneAlbedo, material.stoneNormal, material.barkAlbedo,
    material.barkNormal, material.leafAlbedo, material.waterNormal
  ];
  for (let i = 0; i < textures.length; i++) bindTextureUnit(gl, textureUnits.uGroundGrass + i, textures[i]);
  gl.activeTexture(gl.TEXTURE0);
}

/** @param {WebGL2RenderingContext} gl @param {number} unit @param {number} side */
function createPackedTexture(gl, unit, side) {
  const texture = gl.createTexture();
  if (!texture) throw new Error('Gagal membuat tekstur RGBA8');
  bindTextureUnit(gl, unit, texture);
  gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, side, side);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  return texture;
}

/**
 * @param {WebGL2RenderingContext} gl
 * @param {number} side
 * @param {typeof import('../world/deltaChunks.js').deltaTexture} source
 */
function uploadDirtyRect(gl, side, source) {
  const { bytes, minX, minZ, maxX, maxZ } = source;
  gl.pixelStorei(gl.UNPACK_ROW_LENGTH, side);
  gl.pixelStorei(gl.UNPACK_SKIP_PIXELS, minX);
  gl.pixelStorei(gl.UNPACK_SKIP_ROWS, minZ);
  gl.texSubImage2D(gl.TEXTURE_2D, 0, minX, minZ, maxX - minX + 1, maxZ - minZ + 1,
    gl.RGBA, gl.UNSIGNED_BYTE, bytes);
  gl.pixelStorei(gl.UNPACK_ROW_LENGTH, 0);
  gl.pixelStorei(gl.UNPACK_SKIP_PIXELS, 0);
  gl.pixelStorei(gl.UNPACK_SKIP_ROWS, 0);
}

/** @param {WebGL2RenderingContext} gl */
export function createTerrainTextures(gl) {
  const farDeltaTex = createPackedTexture(gl, textureUnits.uFarDelta, DELTA_SIDE);
  const waterFlowTex = createPackedTexture(gl, textureUnits.uWaterFlow, WATER_N);
  gl.activeTexture(gl.TEXTURE0);

  /** @param {typeof import('../world/deltaChunks.js').deltaTexture} source */
  function uploadDeltaTexture(source) {
    if (!source.dirty) return false;
    bindTextureUnit(gl, textureUnits.uFarDelta, farDeltaTex);
    uploadDirtyRect(gl, DELTA_SIDE, source);
    return true;
  }

  /** @param {typeof import('../world/water.js').waterTexture} source */
  function uploadWaterTexture(source) {
    if (!source.dirty) return false;
    bindTextureUnit(gl, textureUnits.uWaterFlow, waterFlowTex);
    if (source.full) {
      gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, WATER_N, WATER_N, gl.RGBA, gl.UNSIGNED_BYTE, source.bytes);
    } else {
      uploadDirtyRect(gl, WATER_N, source);
    }
    gl.activeTexture(gl.TEXTURE0);
    return true;
  }

  return { uploadDeltaTexture, uploadWaterTexture };
}
