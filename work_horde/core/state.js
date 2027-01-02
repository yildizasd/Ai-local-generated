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

/** Fixed-step clock shared by simulation and rendering. */
export const simulation = { time: 0, tick: 0 };

export const player = {x:0,y:0,z:0,vy:0,yaw:Math.PI,phase:0,speed:0,hp:100,hits:0,hit:0,jump:false,moveVX:0,moveVZ:0,moveSpeed:0};
export const staff = {upper:0,fore:0,angle:0,elbowY:0,elbowZ:0,gripY:0,gripZ:0,x:0,y:0,z:0,bob:0,boltTime:0,ariseTime:0};
export const camera = {mode:0,yaw:0,pitch:-.18,x:0,y:0,z:0, fx:0,fy:0,fz:-1, rx:1,rz:0, ux:0,uy:1,uz:0};

export const playerMotion = { vx: 0, vz: 0, grounded: true, cameraShake: 0, knockupImmunity: 0 };

export const waterSample = new Float32Array(4); // [depth, surfaceY, flowVx, flowVz]

/**
 * Shared, read-only handles to the graph owned by the audio engine.
 * @typedef {Readonly<{
 *   context: AudioContext,
 *   sfxBus: GainNode,
 *   compressor: DynamicsCompressorNode,
 *   noise: AudioBuffer,
 *   audible: boolean,
 *   volume: number
 * }>} AudioGraph
 */

/**
 * Services bound by main before the first arena update. Water samples write to a reused buffer.
 * @typedef {object} SimulationHooks
 * @property {(x: number, y: number, z: number, count: number, type: number, dx?: number, dy?: number, dz?: number, speed?: number) => void} emitGpuBurst
 * @property {(type: number, x: number, z: number) => void} playSfx
 * @property {(x: number, z: number, out: Float32Array) => Float32Array} sampleWaterAt
 * @property {(x: number, z: number) => number} waterDepthAt
 * @property {(x: number, z: number, radius: number) => void} syncWaterTerrain
 * @property {(message: string) => void} announce
 * @property {() => void} syncControls
 * @property {() => boolean} isSandbox
 * @property {(damage: number) => void} hitPlayer
 * @property {(nx: number, nz: number, horizontal: number, lift: number, damage: number) => void} pushPlayer
 * @property {(x: number, z: number, intensity: number, range: number) => void} shakeAt
 * @property {() => void} updateCamera
 * @property {(id: number) => void} clearBlastHitsForUnit
 */

/** @returns {never} */
function missingSimulationHook() {
  throw new Error('Simulation hooks must be initialized before updating the arena.');
}

/** @type {SimulationHooks} */
export const simulationHooks = {
  emitGpuBurst: missingSimulationHook,
  playSfx: missingSimulationHook,
  sampleWaterAt: missingSimulationHook,
  waterDepthAt: missingSimulationHook,
  syncWaterTerrain: missingSimulationHook,
  announce: missingSimulationHook,
  syncControls: missingSimulationHook,
  hitPlayer: missingSimulationHook,
  pushPlayer: missingSimulationHook,
  shakeAt: missingSimulationHook,
  updateCamera: missingSimulationHook,
  isSandbox: missingSimulationHook,
  clearBlastHitsForUnit: missingSimulationHook,
};

/**
 * @param {SimulationHooks} hooks
 */
export function initSimulationHooks(hooks) {
  Object.assign(simulationHooks, hooks);
}
