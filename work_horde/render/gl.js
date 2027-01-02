// @ts-check
import { shaderHeader } from './shaders/common.js';

/**
 * @param {WebGL2RenderingContext} gl
 * @param {string} name
 * @param {string} vertex
 * @param {string} fragment
 * @param {string[]} uniforms
 */
export function createProgram(gl, name, vertex, fragment, uniforms) {
  /**
   * @param {number} type
   * @param {string} source
   */
  function compile(type, source) {
    const shader = gl.createShader(type);
    if (!shader) throw new Error(`${name}: Gagal membuat shader WebGL2`);
    gl.shaderSource(shader,shaderHeader+source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader,gl.COMPILE_STATUS)) throw new Error(`${name}: ${gl.getShaderInfoLog(shader)}`);
    return shader;
  }
  const vs = compile(gl.VERTEX_SHADER,vertex), fs = compile(gl.FRAGMENT_SHADER,fragment);
  const program = gl.createProgram();
  if (!program) throw new Error(`${name}: Gagal membuat program WebGL2`);
  gl.attachShader(program,vs);
  gl.attachShader(program,fs);
  gl.linkProgram(program);
  gl.deleteShader(vs);
  gl.deleteShader(fs);
  if (!gl.getProgramParameter(program,gl.LINK_STATUS)) throw new Error(`${name}: ${gl.getProgramInfoLog(program)}`);
  /** @type {Record<string, WebGLUniformLocation | null>} */
  const locations = {};
  for (const key of uniforms) locations[key] = gl.getUniformLocation(program,key);
  return {program,locations};
}
