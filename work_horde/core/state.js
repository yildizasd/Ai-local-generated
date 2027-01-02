// @ts-check
import { BRIDGE_SEGS, DELTA_SIDE } from '../config/constants.js';

/** World offset of local simulation coordinates, shared by simulation and terrain sampling. */
export const worldOrigin = { originX: 0, originZ: 0, rebaseCount: 0 };

/** Bridge deck collision flags, updated when the arena is damaged or reset. */
export const bridgeSegIntact = new Uint8Array(BRIDGE_SEGS).fill(1);

/** Sliding delta texture window and terrain mesh invalidation, shared with the renderer. */
export const deltaState = {
  deltaWinTX: -16,
  deltaWinTZ: -16,
  chunkCount: 0,
  craterCount: 0,
  fineTilesDirty: true,
  deltaMinX: DELTA_SIDE,
  deltaMinZ: DELTA_SIDE,
  deltaMaxX: -1,
  deltaMaxZ: -1,
};
