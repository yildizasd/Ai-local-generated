// @ts-check
import { TAU } from '../config/constants.js';

/**
 * @param {number} v
 * @param {number} lo
 * @param {number} hi
 */
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
/**
 * @param {number} a
 * @param {number} b
 * @param {number} t
 */
const mix = (a, b, t) => a + (b - a) * t;
/**
 * @param {number} lo
 * @param {number} hi
 * @param {number} value
 */
function smoothstep(lo, hi, value) {
  const t = clamp((value-lo)/(hi-lo),0,1);
  return t*t*(3-2*t);
}
/**
 * @param {number} v
 */
const wrapAngle = v => ((v + Math.PI) % TAU + TAU) % TAU - Math.PI;
/**
 * @param {number} x
 * @param {number} z
 */
const distance2 = (x, z) => x*x + z*z;

/**
 * @param {ArrayLike<number>} a
 */
function norm3(a) {
  const l = Math.hypot(a[0], a[1], a[2]) || 1;
  return [a[0] / l, a[1] / l, a[2] / l];
}
/**
 * @param {ArrayLike<number>} a
 */
function norm2(a) {
  const l = Math.hypot(a[0], a[1]) || 1;
  return [a[0] / l, a[1] / l];
}

export { clamp, mix, smoothstep, wrapAngle, distance2, norm3, norm2 };
