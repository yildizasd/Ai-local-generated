// @ts-check
import { mix } from '../core/math.js';

/** @typedef {{gpu: number, gpuFrames: number}} GpuSample */
const GPU_QUERY_COUNT = 8;

/** @param {WebGL2RenderingContext} gl */
export function createGpuTimer(gl) {
  /** @type {number | null} */
  let gpuMs = null;
  const gpuTimer = setupGpuTimer();

  function setupGpuTimer() {
    const ext=gl.getExtension('EXT_disjoint_timer_query_webgl2');
    if (!ext) return null;
    /** @type {{query: WebGLQuery | null, sample: GpuSample | null}[]} */
    const slots=[];
    for (let i=0; i<GPU_QUERY_COUNT; i++) slots.push({query:gl.createQuery(),sample:null});
    return {ext,slots,head:0,count:0};
  }
  function pollGpuTimer() {
    if (!gpuTimer || !gpuTimer.count) return;
    const {ext,slots}=gpuTimer;
    if (gl.getParameter(ext.GPU_DISJOINT_EXT)) {
      for (const slot of slots) {
        gl.deleteQuery(slot.query);
        slot.query=gl.createQuery();
        slot.sample=null;
      }
      gpuTimer.head=gpuTimer.count=0;
      gpuMs=null;
      return;
    }
    while (gpuTimer.count) {
      const slot=slots[gpuTimer.head];
      if (!slot.query || !gl.getQueryParameter(slot.query,gl.QUERY_RESULT_AVAILABLE)) break;
      const ms=gl.getQueryParameter(slot.query,gl.QUERY_RESULT)/1e6;
      if (Number.isFinite(ms) && ms>=0) {
        gpuMs=gpuMs===null ? ms : mix(gpuMs,ms,.12);
        if (slot.sample) { slot.sample.gpu += ms; slot.sample.gpuFrames++; }
      }
      slot.sample=null;
      gpuTimer.head=(gpuTimer.head+1)%GPU_QUERY_COUNT;
      gpuTimer.count--;
    }
  }
  /** @param {GpuSample | null} sample */
  function beginGpuTimer(sample) {
    if (!gpuTimer || gpuTimer.count===GPU_QUERY_COUNT) return false;
    const slot=gpuTimer.slots[(gpuTimer.head+gpuTimer.count)%GPU_QUERY_COUNT];
    if (!slot.query) return false;
    slot.sample = sample;
    gl.beginQuery(gpuTimer.ext.TIME_ELAPSED_EXT,slot.query);
    return true;
  }
  /** @param {boolean} started */
  function endGpuTimer(started) {
    if (!started || !gpuTimer) return;
    gl.endQuery(gpuTimer.ext.TIME_ELAPSED_EXT);
    gpuTimer.count++;
  }

  /** @param {GpuSample} sample */
  function hasPendingSample(sample) {
    if (!gpuTimer) return false;
    for (const slot of gpuTimer.slots) if (slot.sample === sample) return true;
    return false;
  }

  return {
    pollGpuTimer, beginGpuTimer, endGpuTimer, hasPendingSample,
    get gpuMs() { return gpuMs; },
    available: gpuTimer !== null,
  };
}
