// @ts-check

/** @type {import('../core/state.js').AudioGraph | undefined} */
let audio;
/** @type {GainNode | undefined} */
let rainGain;
/** @type {BiquadFilterNode | undefined} */
let rainLowpass;
let rainIntensity = 0;

/** @param {import('../core/state.js').AudioGraph} graph */
export function initAmbience(graph) {
  const { context, noise, compressor } = graph;
  const rainSource = context.createBufferSource();
  rainSource.buffer = noise;
  rainSource.loop = true;
  const rainHP = context.createBiquadFilter();
  rainHP.type = 'highpass';
  rainHP.frequency.value = 450;
  rainLowpass = context.createBiquadFilter();
  rainLowpass.type = 'lowpass';
  rainLowpass.frequency.value = 2400;
  rainGain = context.createGain();
  rainGain.gain.value = 0;
  // The continuous source joins the mix downstream of the combat bus.
  rainSource.connect(rainHP).connect(rainLowpass).connect(rainGain).connect(compressor);
  rainSource.start();
  audio = graph;
}

export function refreshRainBed() {
  if (!audio || !rainGain || !rainLowpass) return;
  const targetGain = audio.audible ? audio.volume * rainIntensity * .26 : 0;
  const now = audio.context.currentTime;
  rainGain.gain.setTargetAtTime(targetGain, now, .025);
  rainLowpass.frequency.setTargetAtTime(1600 + rainIntensity * 1800, now, .05);
}

/** @param {number} intensity */
export function setRainIntensity(intensity) {
  rainIntensity = intensity;
  refreshRainBed();
}

export function getRainStats() {
  return { hasRainNode: !!rainGain, rainGainValue: rainGain?.gain.value ?? 0 };
}
