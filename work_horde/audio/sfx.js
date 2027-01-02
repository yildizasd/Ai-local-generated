// @ts-check
import {
  SFX_ARISE, SFX_DAGGER, SFX_GRAVE, SFX_LEAP, SFX_OGRE_UPHEAVAL, SFX_ROCK_BREAK, SFX_SLAM,
  SFX_STONE_BREAK, SFX_WOOD_CRACK, SFX_WYV_FIRE, SFX_WYV_SLAM, SFX_WYV_WING, VOICE_CAP,
} from '../config/constants.js';
import { camera } from '../core/state.js';

// Short synthesized effects share a limiter and a bounded number of envelopes.

// Duration, initial and final pitch, filter cutoff, oscillator/noise balance, cooldown.
/** @type {ReadonlyArray<readonly [number, number, number, number, number, number]>} */
const sfxProfiles=[
  [.15,470,135,1550,.14,.11], [.23,189,73,1030,.39,.095],
  [.12,910,310,3600,.78,.095], [.16,117,68,690,.77,.11],
  [.13,244,96,1820,.53,.085], [.29,71,34,280,.36,.22],
  [.72,73,28,395,.59,.26], [.86,94,30,555,.64,.24],
  [.78,76,275,670,.19,.26],
  [.18,1120,290,4100,.69,.075], [.35,430,101,2200,.39,.10],
  [.35,129,42,715,.67,.15], [.66,94,32,1040,.84,.16],
  [.31,233,63,1470,.86,.19], [.80,65,24,465,.74,.27],
  [.44,165,48,1420,.88,.11], [.58,82,28,960,.91,.10],
  [.49,210,72,2100,.93,.12],
  [.36,98,38,420,.66,.20], [.82,62,22,340,.72,.28],
  [.48,220,68,2400,.86,.16], [.38,115,42,620,.84,.18],
  [.86,138,28,760,.74,.28]
];
const sfxNext = new Float64Array(sfxProfiles.length);
/** @type {import('../core/state.js').AudioGraph | undefined} */
let audio;
let activeVoices = 0, peakVoices = 0, activeThunderVoices = 0;

/** @param {import('../core/state.js').AudioGraph} graph */
export function initSfx(graph) {
  audio = graph;
}

export function getSfxStats() {
  return { activeVoices, peakVoices, voiceCap: VOICE_CAP, activeThunderVoices };
}

/**
 * @param {number} type
 * @param {number} px
 * @param {number} pz
 */
export function playSfx(type, px, pz) {
  if (!audio?.audible || audio.context.state!=='running' || activeVoices>=VOICE_CAP) return;
  const { context: audioContext, noise: sfxNoise, sfxBus } = audio;
  const start=audioContext.currentTime, distance=Math.hypot(camera.x-px,camera.z-pz);
  if (start<sfxNext[type] || distance>58) return;
  if (activeVoices>=VOICE_CAP-2 && distance>26) return;
  const [duration,initial,final,cutoff,noise,cooldown]=sfxProfiles[type];
  sfxNext[type]=start+cooldown;
  const end=start+duration, variation=.91+Math.random()*.18;
  const volume=(type===SFX_SLAM || type===SFX_GRAVE || type===SFX_OGRE_UPHEAVAL || type===SFX_WYV_SLAM ? .72 : type===SFX_WYV_FIRE ? .56 : .46)/(1+distance*.078);
  const envelope=audioContext.createGain();
  envelope.gain.setValueAtTime(.001,start);
  envelope.gain.exponentialRampToValueAtTime(volume,start+(type===SFX_ARISE ? .19 : type===SFX_WYV_WING ? .06 : .019));
  envelope.gain.exponentialRampToValueAtTime(.001,end);
  envelope.connect(sfxBus);
  const tone=audioContext.createOscillator(), oscillatorGain=audioContext.createGain();
  tone.type=type===SFX_DAGGER || type===SFX_ARISE ? 'triangle' : type===SFX_WYV_SLAM ? 'sawtooth' : 'sine';
  tone.frequency.setValueAtTime(initial*variation,start);
  tone.frequency.exponentialRampToValueAtTime(final*variation,end);
  oscillatorGain.gain.value=1-noise*.73;
  tone.connect(oscillatorGain).connect(envelope);
  const source=audioContext.createBufferSource(), filter=audioContext.createBiquadFilter(), grit=audioContext.createGain();
  source.buffer=sfxNoise;
  source.loop=true;
  filter.type=type===SFX_DAGGER || type===SFX_WYV_FIRE ? 'bandpass' : 'lowpass';
  filter.frequency.setValueAtTime(cutoff*(.89+Math.random()*.24),start);
  filter.frequency.exponentialRampToValueAtTime(cutoff*(type===SFX_ARISE ? 1.65 : type===SFX_WYV_FIRE ? .38 : .29),end);
  filter.Q.value=type===SFX_DAGGER ? 1.3 : type===SFX_WYV_FIRE ? .92 : .52;
  grit.gain.setValueAtTime(noise,start);
  if (type===SFX_GRAVE || type===SFX_SLAM || type===SFX_ROCK_BREAK || type===SFX_LEAP || type===SFX_STONE_BREAK || type===SFX_WOOD_CRACK || type===SFX_OGRE_UPHEAVAL || type===SFX_WYV_SLAM || type===SFX_WYV_FIRE) {
    grit.gain.exponentialRampToValueAtTime(noise*.22,start+(type===SFX_WYV_FIRE ? .11 : .19));
    for (let i=0; i<(type===SFX_WYV_FIRE ? 5 : 4); i++) {
      const tick=start+(type===SFX_WYV_FIRE ? .08 : .21)+i*(type===SFX_WYV_FIRE ? .062 : .081)+Math.random()*.027;
      grit.gain.setValueAtTime(noise*(.32+Math.random()*.31),tick);
      grit.gain.exponentialRampToValueAtTime(noise*.12,tick+.048);
    }
  }
  grit.gain.linearRampToValueAtTime(noise*.29,end);
  source.connect(filter).connect(grit).connect(envelope);
  activeVoices++;
  peakVoices=Math.max(peakVoices,activeVoices);
  source.onended=()=>{
    source.disconnect();
    tone.disconnect();
    filter.disconnect();
    oscillatorGain.disconnect();
    grit.disconnect();
    envelope.disconnect();
    activeVoices--;
  };
  tone.start(start); source.start(start,Math.random()*.72);
  tone.stop(end); source.stop(end);
}

/** Weather thunder keeps its own two-voice limit. */
export function playThunder(distFactor = 0.5) {
  if (!audio?.audible || audio.context.state !== 'running' || activeThunderVoices >= 2) return;
  const { context: audioContext, noise: sfxNoise, compressor, volume } = audio;
  try {
    const start = audioContext.currentTime;
    const dur = 2.3 + distFactor * 1.25;
    const end = start + dur;
    const src = audioContext.createBufferSource();
    src.buffer = sfxNoise;
    src.loop = true;
    const lp = audioContext.createBiquadFilter();
    lp.type = 'lowpass';
    lp.frequency.setValueAtTime(155 - distFactor * 45, start);
    lp.frequency.exponentialRampToValueAtTime(55, end);
    lp.Q.value = 0.85;
    const gain = audioContext.createGain();
    const peak = volume * (0.48 - distFactor * 0.16);
    gain.gain.setValueAtTime(0.001, start);
    gain.gain.exponentialRampToValueAtTime(Math.max(0.01, peak), start + 0.09);
    gain.gain.exponentialRampToValueAtTime(Math.max(0.01, peak * 0.42), start + 0.55);
    gain.gain.exponentialRampToValueAtTime(Math.max(0.01, peak * 0.68), start + 0.88);
    gain.gain.exponentialRampToValueAtTime(0.001, end);
    src.connect(lp).connect(gain).connect(compressor);
    activeThunderVoices++;
    src.onended = () => {
      src.disconnect();
      lp.disconnect();
      gain.disconnect();
      activeThunderVoices = Math.max(0, activeThunderVoices - 1);
    };
    src.start(start, Math.random() * 0.7);
    src.stop(end);
  } catch { /* Ignore optional audio playback errors */ }
}
