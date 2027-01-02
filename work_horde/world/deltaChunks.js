// @ts-check
import {
  CHUNK_CELLS, DELTA_CELL, DELTA_POOL_CAP, DELTA_SCALE, DELTA_SIDE, DELTA_WIN_TILES, TILE_SIZE,
} from '../config/constants.js';
import { clamp } from '../core/math.js';
import { deltaState } from '../core/state.js';

const deltaChunkStorage = new Float32Array(DELTA_POOL_CAP * CHUNK_CELLS * CHUNK_CELLS);
/** @type {Float32Array[]} */
const deltaChunkFree = [];
for (let i = DELTA_POOL_CAP - 1; i >= 0; i--) {
  deltaChunkFree.push(deltaChunkStorage.subarray(i * CHUNK_CELLS * CHUNK_CELLS, (i + 1) * CHUNK_CELLS * CHUNK_CELLS));
}
/** @type {Map<number, Float32Array>} */
const deltaChunkMap = new Map();
/**
 * @param {number} wtx
 * @param {number} wtz
 */
const tileKey = (wtx, wtz) => (wtx + 32768) * 65536 + (wtz + 32768);
const deltaBytes = new Uint8Array(DELTA_SIDE * DELTA_SIDE * 4);
for (let i = 0; i < deltaBytes.length; i += 4) deltaBytes[i] = 128;
/** @type {WebGLTexture | null} */
let farDeltaTex = null;
let dirtyMinX = DELTA_SIDE, dirtyMinZ = DELTA_SIDE, dirtyMaxX = -1, dirtyMaxZ = -1;
let deltaWorldMinX = 1e9, deltaWorldMinZ = 1e9, deltaWorldMaxX = -1e9, deltaWorldMaxZ = -1;

/**
 * @param {number} wix
 * @param {number} wiz
 */
function deltaAtWorldCell(wix, wiz) {
  if (!deltaState.chunkCount) return 0;
  const chunk = deltaChunkMap.get(tileKey(wix >> 4, wiz >> 4));
  return chunk ? chunk[(wiz & 15) * CHUNK_CELLS + (wix & 15)] : 0;
}

/**
 * @param {number} wx
 * @param {number} wz
 */
function hasDeltaAtWorld(wx, wz) {
  return deltaState.chunkCount > 0 && wx >= deltaWorldMinX && wx <= deltaWorldMaxX &&
    wz >= deltaWorldMinZ && wz <= deltaWorldMaxZ;
}

/**
 * @param {number} wix
 * @param {number} wiz
 * @param {number} value
 */
function writeDeltaWorld(wix, wiz, value) {
  const units = Math.round(clamp(value, -4.8, .48) * DELTA_SCALE);
  if (units === Math.round(deltaAtWorldCell(wix, wiz) * DELTA_SCALE)) return;
  const wtx = wix >> 4, wtz = wiz >> 4, key = tileKey(wtx, wtz);
  let chunk = deltaChunkMap.get(key);
  if (!chunk) {
    chunk = deltaChunkFree.pop() ?? new Float32Array(CHUNK_CELLS * CHUNK_CELLS);
    chunk.fill(0);
    deltaChunkMap.set(key, chunk);
    deltaState.chunkCount++;
    deltaState.fineTilesDirty = true;
  }
  chunk[(wiz & 15) * CHUNK_CELLS + (wix & 15)] = units / DELTA_SCALE;
  const wx = wix * DELTA_CELL, wz = wiz * DELTA_CELL;
  if (wx - DELTA_CELL < deltaWorldMinX) deltaWorldMinX = wx - DELTA_CELL;
  if (wx + DELTA_CELL > deltaWorldMaxX) deltaWorldMaxX = wx + DELTA_CELL;
  if (wz - DELTA_CELL < deltaWorldMinZ) deltaWorldMinZ = wz - DELTA_CELL;
  if (wz + DELTA_CELL > deltaWorldMaxZ) deltaWorldMaxZ = wz + DELTA_CELL;
  const tx = wix - deltaState.deltaWinTX * CHUNK_CELLS, tz = wiz - deltaState.deltaWinTZ * CHUNK_CELLS;
  if (tx >= 0 && tx < DELTA_SIDE && tz >= 0 && tz < DELTA_SIDE) {
    const offset = (tz * DELTA_SIDE + tx) * 4, packed = units + 32768;
    deltaBytes[offset] = packed >> 8;
    deltaBytes[offset + 1] = packed & 255;
    dirtyMinX = Math.min(tx, dirtyMinX); dirtyMaxX = Math.max(tx, dirtyMaxX);
    dirtyMinZ = Math.min(tz, dirtyMinZ); dirtyMaxZ = Math.max(tz, dirtyMaxZ);
    deltaState.deltaMinX = Math.min(tx, deltaState.deltaMinX); deltaState.deltaMaxX = Math.max(tx, deltaState.deltaMaxX);
    deltaState.deltaMinZ = Math.min(tz, deltaState.deltaMinZ); deltaState.deltaMaxZ = Math.max(tz, deltaState.deltaMaxZ);
  }
}

function rebuildDeltaWindowBytes() {
  deltaBytes.fill(0);
  for (let i = 0; i < deltaBytes.length; i += 4) deltaBytes[i] = 128;
  deltaState.deltaMinX = deltaState.deltaMinZ = DELTA_SIDE;
  deltaState.deltaMaxX = deltaState.deltaMaxZ = -1;
  const baseIX = deltaState.deltaWinTX * CHUNK_CELLS, baseIZ = deltaState.deltaWinTZ * CHUNK_CELLS;
  for (let tz = 0; tz < DELTA_WIN_TILES; tz++) for (let tx = 0; tx < DELTA_WIN_TILES; tx++) {
    const chunk = deltaChunkMap.get(tileKey(deltaState.deltaWinTX + tx, deltaState.deltaWinTZ + tz));
    if (!chunk) continue;
    for (let cz = 0; cz < CHUNK_CELLS; cz++) {
      const row = (tz * CHUNK_CELLS + cz) * DELTA_SIDE;
      for (let cx = 0; cx < CHUNK_CELLS; cx++) {
        const val = chunk[cz * CHUNK_CELLS + cx];
        if (!val) continue;
        const ix = tx * CHUNK_CELLS + cx, iz = tz * CHUNK_CELLS + cz;
        const packed = Math.round(clamp(val, -4.8, .48) * DELTA_SCALE) + 32768;
        const o = (row + ix) * 4;
        deltaBytes[o] = packed >> 8;
        deltaBytes[o + 1] = packed & 255;
        if (ix < deltaState.deltaMinX) deltaState.deltaMinX = ix; if (ix > deltaState.deltaMaxX) deltaState.deltaMaxX = ix;
        if (iz < deltaState.deltaMinZ) deltaState.deltaMinZ = iz; if (iz > deltaState.deltaMaxZ) deltaState.deltaMaxZ = iz;
      }
    }
  }
  // Right & bottom border texels for bilinear clamp continuity
  for (let iz = 0; iz < DELTA_SIDE - 1; iz++) {
    const val = deltaAtWorldCell(baseIX + DELTA_SIDE - 1, baseIZ + iz);
    if (val) {
      const packed = Math.round(clamp(val, -4.8, .48) * DELTA_SCALE) + 32768;
      const o = (iz * DELTA_SIDE + DELTA_SIDE - 1) * 4;
      deltaBytes[o] = packed >> 8; deltaBytes[o + 1] = packed & 255;
      deltaState.deltaMaxX = DELTA_SIDE - 1; if (iz < deltaState.deltaMinZ) deltaState.deltaMinZ = iz; if (iz > deltaState.deltaMaxZ) deltaState.deltaMaxZ = iz;
    }
  }
  for (let ix = 0; ix < DELTA_SIDE; ix++) {
    const val = deltaAtWorldCell(baseIX + ix, baseIZ + DELTA_SIDE - 1);
    if (val) {
      const packed = Math.round(clamp(val, -4.8, .48) * DELTA_SCALE) + 32768;
      const o = ((DELTA_SIDE - 1) * DELTA_SIDE + ix) * 4;
      deltaBytes[o] = packed >> 8; deltaBytes[o + 1] = packed & 255;
      deltaState.deltaMaxZ = DELTA_SIDE - 1; if (ix < deltaState.deltaMinX) deltaState.deltaMinX = ix; if (ix > deltaState.deltaMaxX) deltaState.deltaMaxX = ix;
    }
  }
  dirtyMinX = dirtyMinZ = 0;
  dirtyMaxX = dirtyMaxZ = DELTA_SIDE - 1;
  deltaState.fineTilesDirty = true;
}

/**
 * @param {number} focusWX
 * @param {number} focusWZ
 */
function recenterDeltaWindow(focusWX, focusWZ) {
  const cWX = (deltaState.deltaWinTX + DELTA_WIN_TILES * 0.5) * TILE_SIZE;
  const cWZ = (deltaState.deltaWinTZ + DELTA_WIN_TILES * 0.5) * TILE_SIZE;
  if (Math.abs(focusWX - cWX) <= 48 && Math.abs(focusWZ - cWZ) <= 48) return;
  deltaState.deltaWinTX = Math.floor(focusWX / TILE_SIZE / 4) * 4 - (DELTA_WIN_TILES >> 1);
  deltaState.deltaWinTZ = Math.floor(focusWZ / TILE_SIZE / 4) * 4 - (DELTA_WIN_TILES >> 1);
  rebuildDeltaWindowBytes();
}

function resetCraterTerrain() {
  for (const chunk of deltaChunkMap.values()) {
    chunk.fill(0);
    if (deltaChunkFree.length < DELTA_POOL_CAP) deltaChunkFree.push(chunk);
  }
  deltaChunkMap.clear();
  deltaState.chunkCount = deltaState.craterCount = 0;
  deltaWorldMinX = deltaWorldMinZ = 1e9;
  deltaWorldMaxX = deltaWorldMaxZ = -1e9;
  deltaState.deltaWinTX = -16; deltaState.deltaWinTZ = -16;
  deltaState.fineTilesDirty = true;
  deltaBytes.fill(0);
  for (let i = 0; i < deltaBytes.length; i += 4) deltaBytes[i] = 128;
  dirtyMinX = dirtyMinZ = 0;
  dirtyMaxX = dirtyMaxZ = DELTA_SIDE - 1;
  deltaState.deltaMinX = deltaState.deltaMinZ = DELTA_SIDE;
  deltaState.deltaMaxX = deltaState.deltaMaxZ = -1;
}

/**
 * @param {WebGL2RenderingContext} gl
 */
function initDeltaTexture(gl) {
  farDeltaTex = gl.createTexture();
  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, farDeltaTex);
  gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, DELTA_SIDE, DELTA_SIDE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
}

/**
 * @param {WebGL2RenderingContext} gl
 */
function uploadDirtyDeltaTexture(gl) {
  // Dirty sub-rect upload for farDeltaTex.
  if (dirtyMaxX >= 0) {
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, farDeltaTex);
    gl.pixelStorei(gl.UNPACK_ROW_LENGTH, DELTA_SIDE);
    gl.pixelStorei(gl.UNPACK_SKIP_PIXELS, dirtyMinX);
    gl.pixelStorei(gl.UNPACK_SKIP_ROWS, dirtyMinZ);
    gl.texSubImage2D(gl.TEXTURE_2D, 0, dirtyMinX, dirtyMinZ, dirtyMaxX - dirtyMinX + 1, dirtyMaxZ - dirtyMinZ + 1,
      gl.RGBA, gl.UNSIGNED_BYTE, deltaBytes);
    gl.pixelStorei(gl.UNPACK_ROW_LENGTH, 0);
    gl.pixelStorei(gl.UNPACK_SKIP_PIXELS, 0);
    gl.pixelStorei(gl.UNPACK_SKIP_ROWS, 0);
    dirtyMinX = dirtyMinZ = DELTA_SIDE;
    dirtyMaxX = dirtyMaxZ = -1;
  }
}

/**
 * @param {number} wtx
 * @param {number} wtz
 */
function hasDeltaChunk(wtx, wtz) {
  return deltaChunkMap.has(tileKey(wtx, wtz));
}

export {
  deltaAtWorldCell, hasDeltaChunk, writeDeltaWorld, recenterDeltaWindow, resetCraterTerrain,
  initDeltaTexture, uploadDirtyDeltaTexture, hasDeltaAtWorld,
};
