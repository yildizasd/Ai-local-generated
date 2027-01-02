// @ts-check

/** @typedef {import('../core/state.js').AudioGraph} AudioGraph */

/** @type {AudioGraph | undefined} */
let graph;
/** @type {GainNode | undefined} */
let masterGain;
/** @type {((graph: AudioGraph) => void) | undefined} */
let onGraphReady;
/** @type {(() => void) | undefined} */
let onMixChange;
let enabled = true, paused = false, resumePending = false, volume = .56;

export function isAudioEnabled() {
  return enabled;
}

function isAudible() {
  return enabled && !paused && !document.hidden;
}

function updateMix() {
  if (!graph || !masterGain) return;
  const now = graph.context.currentTime;
  graph.sfxBus.gain.setTargetAtTime(volume * .51, now, .022);
  masterGain.gain.setTargetAtTime(Number(isAudible()), now, .022);
  onMixChange?.();
}

function unlockAudio() {
  if (!enabled || resumePending) return;
  try {
    if (!graph) {
      const Context = window.AudioContext ||
        /** @type {Window & {webkitAudioContext?: typeof AudioContext}} */ (window).webkitAudioContext;
      if (!Context) return;
      const context = new Context();
      const sfxBus = context.createGain();
      sfxBus.gain.value = volume * .51;
      const compressor = context.createDynamicsCompressor();
      compressor.threshold.value = -16;
      compressor.knee.value = 10;
      compressor.ratio.value = 8;
      compressor.attack.value = .004;
      compressor.release.value = .16;
      masterGain = context.createGain();
      masterGain.gain.value = Number(isAudible());
      sfxBus.connect(compressor).connect(masterGain).connect(context.destination);
      const noise = context.createBuffer(1, context.sampleRate, context.sampleRate);
      const samples = noise.getChannelData(0);
      for (let i = 0; i < samples.length; i++) samples[i] = Math.random() * 2 - 1;
      graph = Object.freeze({
        context, sfxBus, compressor, noise,
        get audible() { return isAudible(); },
        get volume() { return volume; },
      });
      onGraphReady?.(graph);
    }
    const state = String(graph.context.state);
    if (state === 'suspended' || state === 'interrupted') {
      const resume = graph.context.resume();
      resumePending = true;
      resume.then(updateMix).catch(() => {}).finally(() => { resumePending = false; });
    } else {
      onMixChange?.();
    }
  } catch {
    resumePending = false;
  }
}

/**
 * @param {(graph: AudioGraph) => void} initializeSources
 * @param {() => void} refreshAmbience
 */
export function installAudioInput(initializeSources, refreshAmbience) {
  onGraphReady = initializeSources;
  onMixChange = refreshAmbience;
  window.addEventListener('pointerdown', unlockAudio, { passive: true });
  window.addEventListener('keydown', unlockAudio);
  document.addEventListener('visibilitychange', updateMix);
}

/** @param {boolean} value */
export function setAudioEnabled(value) {
  enabled = value;
  updateMix();
  if (value && graph?.context.state !== 'running') unlockAudio();
}

/** @param {boolean} value */
export function setAudioPaused(value) {
  paused = value;
  updateMix();
}

/** @param {number} value */
export function setAudioVolume(value) {
  volume = value;
  updateMix();
}
