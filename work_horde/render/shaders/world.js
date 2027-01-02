// @ts-check
import { glf, groundGLSL } from './common.js';
import { RIVER_WATER_Y } from '../../world/terrain.js';
import { WATER_N, WATER_SPAN } from '../../world/water.js';

export const iblBakeVS = `
out vec2 vUV;
void main() {
  vUV = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
  gl_Position = vec4(vUV * 2.0 - 1.0, 0.0, 1.0);
}`;
/** @param {boolean} useRgbM @param {string} atmosphereGLSL */
export const buildIblSkyBakeFS = (useRgbM, atmosphereGLSL) => `
in vec2 vUV;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  float phi = (vUV.x - 0.5) * 6.2831853;
  float theta = vUV.y * 3.14159265;
  float st = sin(theta);
  vec3 dir = vec3(st * cos(phi), cos(theta), st * sin(phi));
  vec3 hdr = proceduralSkyHDR(dir, false);
  ${useRgbM ? 'outColor = encodeRGBM(hdr);' : 'outColor = vec4(clamp(hdr, vec3(0.0), vec3(24.0)), 1.0);'}
}`;
/** @param {boolean} useRgbM */
export const buildIblPrefilterFS = useRgbM => `
in vec2 vUV;
out vec4 outColor;
uniform sampler2D uSrcTex;
uniform float uSrcLevel;
uniform float uSpread;
const float PI_V = 3.14159265;
const float TAU_V = 6.2831853;
vec3 fetchDir(vec3 d) {
  vec3 n = normalize(d);
  float u = atan(n.z, n.x) / TAU_V + 0.5;
  float v = acos(clamp(n.y, -1.0, 1.0)) / PI_V;
  ${useRgbM ? `
  int lvl = int(uSrcLevel + 0.5);
  ivec2 sz = textureSize(uSrcTex, lvl);
  vec2 p = vec2(fract(u) * float(sz.x), clamp(v, 0.0, 1.0) * float(sz.y - 1)) - vec2(0.5, 0.0);
  int x0 = ((int(floor(p.x)) % sz.x) + sz.x) % sz.x;
  int x1 = (x0 + 1) % sz.x;
  int y0 = clamp(int(floor(p.y)), 0, sz.y - 1);
  int y1 = min(y0 + 1, sz.y - 1);
  float fx = fract(p.x), fy = clamp(p.y - float(y0), 0.0, 1.0);
  vec4 t00 = texelFetch(uSrcTex, ivec2(x0, y0), lvl);
  vec4 t10 = texelFetch(uSrcTex, ivec2(x1, y0), lvl);
  vec4 t01 = texelFetch(uSrcTex, ivec2(x0, y1), lvl);
  vec4 t11 = texelFetch(uSrcTex, ivec2(x1, y1), lvl);
  vec3 c00 = t00.rgb * (t00.a * 24.0);
  vec3 c10 = t10.rgb * (t10.a * 24.0);
  vec3 c01 = t01.rgb * (t01.a * 24.0);
  vec3 c11 = t11.rgb * (t11.a * 24.0);
  return mix(mix(c00, c10, fx), mix(c01, c11, fx), fy);
  ` : `return textureLod(uSrcTex, vec2(u, v), uSrcLevel).rgb;`}
}
void main() {
  float phi = (vUV.x - 0.5) * TAU_V;
  float theta = vUV.y * PI_V;
  float st = sin(theta);
  vec3 N = vec3(st * cos(phi), cos(theta), st * sin(phi));
  vec3 up = abs(N.y) < 0.98 ? vec3(0.0, 1.0, 0.0) : vec3(1.0, 0.0, 0.0);
  vec3 T = normalize(cross(up, N));
  vec3 B = cross(N, T);
  vec3 sum = fetchDir(N) * 0.22;
  float wSum = 0.22;
  for (int i = 0; i < 6; i++) {
    float a = float(i) * (TAU_V / 6.0);
    vec3 off1 = (T * cos(a) + B * sin(a)) * (uSpread * 0.52);
    sum += fetchDir(N + off1) * 0.08;
    float a2 = a + (TAU_V / 12.0);
    vec3 off2 = (T * cos(a2) + B * sin(a2)) * uSpread;
    sum += fetchDir(N + off2) * 0.05;
    wSum += 0.13;
  }
  vec3 hdr = sum / wSum;
  ${useRgbM ? `
  vec3 c = clamp(hdr, vec3(0.0), vec3(22.0)) / 24.0;
  float m = clamp(max(max(c.r, c.g), max(c.b, 1e-6)), 0.0, 1.0);
  m = ceil(m * 255.0) / 255.0;
  outColor = vec4(clamp(c / m, 0.0, 1.0), m);
  ` : `outColor = vec4(clamp(hdr, vec3(0.0), vec3(24.0)), 1.0);`}
}`;

export const skyVS = `
out vec2 vScreen;
void main() {
  vScreen=vec2(float((gl_VertexID<<1)&2),float(gl_VertexID&2))*2.-1.;
  gl_Position=vec4(vScreen,1,1);
}`;
/** @param {string} atmosphereGLSL */
export const buildSkyFS = atmosphereGLSL => `
in vec2 vScreen;
out vec4 outColor;
uniform vec3 uForward,uRight,uUp;
uniform vec2 uSpread;
${atmosphereGLSL}
void main() {
  vec3 dir=normalize(uForward+vScreen.x*uSpread.x*uRight+vScreen.y*uSpread.y*uUp);
  outColor=vec4(toSRGB(acesToneMap(proceduralSkyHDR(dir, true))),1.);
}`;

export const terrainVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec2 aSeam;
layout(location=3) in vec2 iTile;
uniform mat4 uVP;
uniform int uMode; // 0 = clipmap ring0/outer, 1 = fine crater tile
uniform vec2 uClipCenter;
out vec3 vPos;
out vec2 vWorldXZ;
out float vDelta;
flat out float vFine;
${groundGLSL}
void main() {
  vFine = uMode == 1 ? 1. : 0.;
  vec2 lp;
  float h, dlt = 0.;
  if (uMode == 1) {
    lp = aPos.xz + iTile;
    dlt = farDeltaAt(lp);
    h = baseGround(lp) + dlt;
  } else {
    lp = aPos.xz + uClipCenter;
    float st = aSeam.y;
    if (aSeam.x > 0.5 && aSeam.x < 1.5) {
      float h0 = groundAt(lp - vec2(st, 0.));
      float h1 = groundAt(lp + vec2(st, 0.));
      h = 0.5 * (h0 + h1);
      dlt = farDeltaAt(lp);
    } else if (aSeam.x >= 1.5) {
      float h0 = groundAt(lp - vec2(0., st));
      float h1 = groundAt(lp + vec2(0., st));
      h = 0.5 * (h0 + h1);
      dlt = farDeltaAt(lp);
    } else {
      dlt = farDeltaAt(lp);
      h = baseGround(lp) + dlt;
    }
  }
  vPos = vec3(lp.x, h, lp.y);
  vWorldXZ = lp + uOrigin;
  vDelta = dlt;
  gl_Position = uVP * vec4(vPos, 1.);
}`;
/** @param {string} atmosphereGLSL */
export const buildTerrainFS = atmosphereGLSL => `
in vec3 vPos;
in vec2 vWorldXZ;
in float vDelta;
flat in float vFine;
uniform sampler2D uGroundGrass, uGroundRock, uGroundNormal;
uniform highp sampler2D uWaterFlow;
uniform vec2 uWaterOrigin;
out vec4 outColor;
${atmosphereGLSL}
float sampleWaterDepthLocal(vec2 lp) {
  vec2 uv = (lp - uWaterOrigin) / ${glf(WATER_SPAN)};
  if (uv.x < 0.0 || uv.y < 0.0 || uv.x > 1.0 || uv.y > 1.0) return 0.0;
  ivec2 c = clamp(ivec2(floor(uv * float(${WATER_N - 1}) + 0.5)), ivec2(0), ivec2(${WATER_N - 1}));
  return texelFetch(uWaterFlow, c, 0).r * 4.0;
}
void main() {
  vec3 face = normalize(cross(dFdx(vPos), dFdy(vPos)));
  mediump vec3 n = face * sign(face.y + 0.0001);
  vec2 p = vWorldXZ;
  mediump vec3 V = normalize(uEye - vPos);
  vec2 uv1 = p * 0.14;
  vec2 uv2 = p * 0.27;
  mediump vec4 grassS = texture(uGroundGrass, uv1);
  mediump vec4 grassD = texture(uGroundGrass, uv2 * 1.37 + vec2(0.31, 0.57));
  mediump vec4 rockS = texture(uGroundRock, uv1 * 1.18);
  mediump vec4 normS = texture(uGroundNormal, uv2);
  mediump vec3 grassAlb = mix(grassS.rgb, grassD.rgb, 0.35);
  mediump float grassAO = mix(grassS.a, grassD.a, 0.4);
  mediump vec3 tN = normS.rgb * 2. - 1.;
  mediump vec3 N = normalize(vec3(n.x + tN.x*0.32, n.y, n.z + tN.y*0.32));
  mediump float broad = noise(p*0.095)*0.7 + noise(p*0.31)*0.3;
  float riverH = vPos.y - ${glf(RIVER_WATER_Y)};
  mediump float shoreWet = 1. - smoothstep(-0.08, 0.72, riverH);
  mediump float gravelMask = (1. - smoothstep(0.18, 1.35, riverH)) * smoothstep(0.28, 0.78, broad + 0.25);
  mediump float cliffMask = smoothstep(0.91, 0.72, n.y);
  mediump vec3 albedoSrgb = mix(grassAlb, mix(vec3(0.24, 0.20, 0.16), vec3(0.34, 0.36, 0.24), smoothstep(0.25, 0.7, broad)), 0.25);
  albedoSrgb = mix(albedoSrgb, rockS.rgb * vec3(0.95, 0.91, 0.86), max(cliffMask, gravelMask*0.85));
  mediump float soil = smoothstep(0.04, 0.48, abs(vDelta));
  mediump vec3 earth = mix(vec3(0.14, 0.095, 0.075), vec3(0.26, 0.175, 0.12), noise(p*1.9));
  earth += vec3(0.075, 0.048, 0.03) * smoothstep(0.025, 0.16, vDelta);
  albedoSrgb = mix(albedoSrgb, earth, soil * 0.88);
  vec3 albedo = toLinear(albedoSrgb);
  float wet = uWeatherParams.x;
  float rain = uWeatherParams.y;
  float wetSurf = clamp(max(shoreWet * 0.85, wet * (0.65 + 0.35 * n.y)), 0.0, 1.0);
  albedo *= mix(1.0, 0.56, wetSurf * 0.82);
  float rough = mix(mix(0.88, rockS.a, max(cliffMask, gravelMask)), 0.92, soil);
  rough = mix(rough, 0.18, wetSurf * 0.82);
  // Subtle localized dry-land puddles ONLY on flat foreground basins where waterDepth == 0.
  float distEye = length(uEye - vPos);
  if (wet > 0.20 && n.y > 0.965 && riverH > 0.14 && distEye < 42.0) {
    float wDepthHere = sampleWaterDepthLocal(vPos.xz);
    float pNoise = noise(p * 0.23) * 0.65 + noise(p * 0.61) * 0.35;
    float puddle = smoothstep(0.966, 0.994, n.y)
      * (1.0 - smoothstep(0.004, 0.030, wDepthHere))
      * smoothstep(0.16, 0.45, riverH)
      * smoothstep(0.60, 0.76, pNoise)
      * smoothstep(0.22, 0.92, wet)
      * (1.0 - smoothstep(26.0, 40.0, distEye));
    if (puddle > 0.01) {
      vec2 rp = (rain > 0.05 && distEye < 28.0) ? rainRippleFast(p * 0.85, uWind.w) * (rain * 0.26) : vec2(0.0);
      N = normalize(mix(N, normalize(vec3(rp.x, 1.0, rp.y)), puddle * 0.92));
      albedo *= mix(1.0, 0.72, puddle);
      rough = mix(rough, 0.045, puddle);
    }
  }
  mediump float ao = mix(grassAO, 0.86, max(cliffMask, gravelMask));
  vec3 col = pbrLight(albedo, N, V, rough, 0.0, ao, vPos);
  outColor = vec4(finalizeColor(col, vPos), 1.);
}`;

export const envVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aUV;
layout(location=3) in float aPart;
layout(location=4) in vec4 iPosScale;
layout(location=5) in vec4 iRotVar;
layout(location=6) in vec4 iTilt; // dirX, dirZ, fallAngle, jiggle
uniform mat4 uVP;
uniform float uTime;
uniform vec3 uEye;
uniform vec2 uOrigin;
uniform vec4 uWind;
uniform int uIsBridge;
uniform float uBridgeMask[8];
uniform float uBridgeJiggle[8];
out vec3 vPos, vNormal;
out vec2 vUV;
flat out vec3 vMeta;
void main() {
  vec3 p = aPos;
  vec3 n = aNormal;
  if (uIsBridge == 1) {
    int seg = int(clamp(floor(iRotVar.w + 0.5), 0., 7.));
    if (uBridgeMask[seg] < 0.5) { gl_Position = vec4(2.,2.,2.,1.); return; }
    float jig = uBridgeJiggle[seg];
    if (jig > 0.001) {
      p.x += sin(uTime * 54.) * 0.11 * jig;
      p.y += cos(uTime * 61.) * 0.07 * jig;
    }
    p -= vec3(uOrigin.x, 0., uOrigin.y);
    vPos = p; vNormal = normalize(n); vUV = aUV;
    vMeta = vec3(3., 0.5, 0.);
    gl_Position = uVP * vec4(p, 1.);
    return;
  }
  float dist = length(iPosScale.xz - uEye.xz);
  float lod = 1.;
  if (aPart < 2.5) {
    lod = 1. - smoothstep(115., 155., dist);
    if (lod <= 0.01) { gl_Position = vec4(2.,2.,2.,1.); return; }
  }
  p.xz *= iPosScale.w * lod;
  p.y *= iRotVar.y * lod;
  if (aPart >= 0.85 && aPart < 2.5) {
    float wStr = 0.45 + uWind.z * 0.85;
    float wSpd = 1.05 + uWind.z * 0.95;
    float sway = max(0., aPos.y - 0.5) * 0.032 * wStr;
    float ph = uTime * wSpd + iRotVar.z * 6.283185;
    float gust = (sin(ph) + 0.38*sin(ph*2.17 + p.z)) * sway;
    float lean = max(0., aPos.y - 0.8) * 0.022 * uWind.z;
    p.x += gust + uWind.x * lean;
    p.z += cos(ph*0.87 + p.x*0.5) * sway * 0.72 + uWind.y * lean;
  }
  float c = cos(iRotVar.x), s = sin(iRotVar.x);
  p.xz = vec2(c*p.x + s*p.z, -s*p.x + c*p.z);
  n.xz = vec2(c*n.x + s*n.z, -s*n.x + c*n.z);
  // Hit jiggle or tree fall tilt (Rodrigues rotation pivoted at trunk base y=0.55).
  float fallA = iTilt.z;
  float jig = iTilt.w;
  if (jig > 0.001) {
    p.x += sin(uTime * 58. + iRotVar.z * 11.) * 0.14 * jig * clamp(aPos.y * 0.35, 0.15, 1.5);
  }
  if (fallA > 0.001) {
    vec3 pivot = vec3(0., 0.55, 0.);
    vec3 q = p - pivot;
    vec3 axis = normalize(vec3(-iTilt.y, 0., iTilt.x));
    float cf = cos(fallA), sf = sin(fallA);
    p = q * cf + cross(axis, q) * sf + axis * dot(axis, q) * (1. - cf) + pivot;
    n = n * cf + cross(axis, n) * sf + axis * dot(axis, n) * (1. - cf);
  }
  p += iPosScale.xyz;
  vPos = p;
  vNormal = normalize(n);
  vUV = aUV;
  vMeta = vec3(aPart, iRotVar.z, iRotVar.w);
  gl_Position = uVP * vec4(p, 1.);
}`;

/** @param {string} atmosphereGLSL */
export const buildEnvOpaqueFS = atmosphereGLSL => `
in vec3 vPos, vNormal;
in vec2 vUV;
flat in vec3 vMeta;
uniform sampler2D uStoneAlbedo, uStoneNormal, uBarkAlbedo, uBarkNormal, uLeafAlbedo;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  mediump float part = vMeta.x;
  mediump float seed = vMeta.y;
  mediump vec3 n = normalize(vNormal);
  mediump vec3 V = normalize(uEye - vPos);
  mediump vec3 albedoSrgb;
  mediump float rough = 0.84;
  mediump float ao = 0.92;
  if (part >= 3.5) {
    albedoSrgb = vec3(0.46, 0.34, 0.22) * mix(0.85, 1.08, seed);
    rough = 0.86; ao = 0.92;
  } else if (part >= 2.5) {
    mediump vec4 sA = texture(uStoneAlbedo, vUV);
    mediump vec4 sN = texture(uStoneNormal, vUV);
    albedoSrgb = sA.rgb * mix(0.84, 1.08, seed);
    ao = sA.a;
    rough = mix(0.76, 0.94, sN.b);
    mediump vec3 tN = sN.rgb * 2. - 1.;
    n = normalize(n + vec3(tN.x, 0., tN.y) * 0.28);
    mediump float topMoss = smoothstep(0.45, 0.88, n.y) * smoothstep(0.32, 0.75, noise(vPos.xz*0.72 + vPos.y*0.4));
    albedoSrgb = mix(albedoSrgb, vec3(0.20, 0.27, 0.14), topMoss * 0.65);
    rough = mix(rough, 0.91, topMoss * 0.5);
  } else if (part >= 0.5) {
    mediump vec4 lA = texture(uLeafAlbedo, vUV * 1.4);
    mediump vec3 basePine = mix(vec3(0.10, 0.19, 0.12), vec3(0.19, 0.28, 0.15), seed);
    mediump vec3 baseOak = mix(vec3(0.18, 0.29, 0.13), vec3(0.31, 0.32, 0.14), seed);
    mediump vec3 baseF = vMeta.z > 0.5 ? baseOak : basePine;
    albedoSrgb = mix(baseF, lA.rgb * mix(0.72, 1.05, seed), 0.45);
    rough = 0.78;
    ao = 0.62 + 0.38 * clamp(n.y * 0.5 + 0.5, 0., 1.);
  } else {
    mediump vec4 bA = texture(uBarkAlbedo, vUV);
    mediump vec4 bN = texture(uBarkNormal, vUV);
    albedoSrgb = bA.rgb * mix(0.78, 1.06, seed);
    ao = bA.a;
    rough = mix(0.86, 0.96, bN.b);
    mediump vec3 tN = bN.rgb * 2. - 1.;
    n = normalize(n + vec3(tN.x, 0., tN.y) * 0.35);
  }
  vec3 albedo = toLinear(albedoSrgb);
  float wetExp = uWeatherParams.x * (0.45 + 0.55 * clamp(n.y * 0.6 + 0.4, 0.0, 1.0));
  albedo *= mix(1.0, 0.62, wetExp * 0.78);
  rough = mix(rough, 0.18, wetExp * 0.80);
  vec3 col = pbrLight(albedo, n, V, rough, 0.0, ao, vPos);
  outColor = vec4(finalizeColor(col, vPos), 1.);
}`;

/** @param {string} atmosphereGLSL */
export const buildEnvCutoutFS = atmosphereGLSL => `
in vec3 vPos, vNormal;
in vec2 vUV;
flat in vec3 vMeta;
uniform sampler2D uLeafAlbedo;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  mediump vec4 lA = texture(uLeafAlbedo, vUV);
  if (lA.a < 0.45) discard;
  mediump float seed = vMeta.y;
  mediump vec3 n = normalize(vNormal);
  mediump vec3 V = normalize(uEye - vPos);
  mediump vec3 tint = mix(vec3(0.80, 0.96, 0.78), vec3(1.12, 0.92, 0.68), seed);
  vec3 albedo = toLinear(lA.rgb * tint);
  float wetExp = uWeatherParams.x * 0.65;
  albedo *= mix(1.0, 0.70, wetExp);
  float rough = mix(0.72, 0.24, wetExp);
  vec3 col = pbrLight(albedo, n, V, rough, 0.0, 0.68 + 0.32 * clamp(vUV.y, 0., 1.), vPos);
  outColor = vec4(finalizeColor(col, vPos), 1.);
}`;

export const bridgeVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aUV;
layout(location=3) in float aPart;
layout(location=4) in float aSegId;
uniform mat4 uVP;
uniform float uTime;
uniform vec2 uOrigin;
uniform float uBridgeMask[8];
uniform float uBridgeJiggle[8];
out vec3 vPos, vNormal;
out vec2 vUV;
flat out vec3 vMeta;
void main() {
  int seg = int(clamp(floor(aSegId + 0.5), 0., 7.));
  if (uBridgeMask[seg] < 0.5) { gl_Position = vec4(2.,2.,2.,1.); return; }
  vec3 p = aPos;
  float jig = uBridgeJiggle[seg];
  if (jig > 0.001) {
    p.x += sin(uTime * 54. + float(seg)) * 0.12 * jig;
    p.y += cos(uTime * 61.) * 0.08 * jig;
  }
  p.xz -= uOrigin;
  vPos = p; vNormal = normalize(aNormal); vUV = aUV;
  vMeta = vec3(3., 0.52 + float(seg) * 0.04, 0.);
  gl_Position = uVP * vec4(p, 1.);
}`;

export const debrisVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aUV;
layout(location=3) in vec4 iPosMat;   // xyz, mat
layout(location=4) in vec4 iScaleAge; // sx, sy, sz, fade
layout(location=5) in vec4 iRot;      // pitch, yaw, roll, 0
uniform mat4 uVP;
out vec3 vPos, vNormal;
out vec2 vUV;
flat out float vMat;
mat2 rot2(float a) { float c=cos(a),s=sin(a); return mat2(c,s,-s,c); }
void main() {
  vec3 p = aPos * (iScaleAge.xyz * iScaleAge.w);
  vec3 n = normalize(aNormal / max(vec3(0.05), iScaleAge.xyz));
  p.xy = rot2(iRot.z) * p.xy; n.xy = rot2(iRot.z) * n.xy;
  p.yz = rot2(iRot.x) * p.yz; n.yz = rot2(iRot.x) * n.yz;
  p.xz = rot2(iRot.y) * p.xz; n.xz = rot2(iRot.y) * n.xz;
  p += iPosMat.xyz;
  vPos = p; vNormal = normalize(n); vUV = aUV; vMat = iPosMat.w;
  gl_Position = uVP * vec4(p, 1.);
}`;
/** @param {string} atmosphereGLSL */
export const buildDebrisFS = atmosphereGLSL => `
in vec3 vPos, vNormal;
in vec2 vUV;
flat in float vMat;
uniform sampler2D uStoneAlbedo, uStoneNormal, uBarkAlbedo, uBarkNormal;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  mediump vec3 n = normalize(vNormal);
  mediump vec3 V = normalize(uEye - vPos);
  mediump vec3 albedoSrgb;
  mediump float rough = 0.85;
  mediump float ao = 0.9;
  if (vMat < 1.5) {
    mediump vec4 sA = texture(uStoneAlbedo, vUV);
    mediump vec4 sN = texture(uStoneNormal, vUV);
    albedoSrgb = sA.rgb * (vMat < 0.5 ? 1.0 : 0.92);
    ao = sA.a; rough = mix(0.75, 0.94, sN.b);
  } else if (vMat < 2.5) {
    mediump vec4 bA = texture(uBarkAlbedo, vUV);
    albedoSrgb = mix(bA.rgb, vec3(0.38, 0.27, 0.17), smoothstep(0.55, 0.92, abs(vNormal.y)) * 0.55);
    ao = bA.a; rough = 0.88;
  } else if (vMat < 3.5) {
    albedoSrgb = vec3(0.24, 0.31, 0.14);
    rough = 0.78;
  } else {
    albedoSrgb = vec3(0.22, 0.15, 0.11);
    rough = 0.94;
  }
  vec3 albedo = toLinear(albedoSrgb);
  float wetExp = uWeatherParams.x * (0.45 + 0.55 * clamp(n.y * 0.6 + 0.4, 0.0, 1.0));
  albedo *= mix(1.0, 0.64, wetExp * 0.76);
  rough = mix(rough, 0.20, wetExp * 0.78);
  vec3 col = pbrLight(albedo, n, V, rough, 0.0, ao, vPos);
  outColor = vec4(finalizeColor(col, vPos), 1.);
}`;

export const waterVS = `
layout(location=0) in vec2 aGrid;
uniform mat4 uVP;
uniform float uTime;
uniform vec2 uWaterOrigin; // local coords of solver window min corner
uniform highp sampler2D uWaterFlow;
out vec3 vPos;
out vec2 vGridUV;
out float vEdgeMask;
${groundGLSL}
vec4 fetchWater(ivec2 cell) {
  ivec2 c = clamp(cell, ivec2(0), ivec2(${WATER_N - 1}));
  return texelFetch(uWaterFlow, c, 0);
}
void main() {
  vec2 lp = uWaterOrigin + aGrid * ${glf(WATER_SPAN)};
  vec2 g = aGrid * float(${WATER_N - 1});
  vec4 w = fetchWater(ivec2(floor(g + 0.5)));
  float depth = w.r * 4.0;
  float bedY = groundAt(lp);
  float surfY = bedY + depth;
  if (depth < 0.015) {
    // Push dry vertices below terrain so hardware Early-Z kills dry-land fill!
    surfY = bedY - 0.55;
  } else {
    float waveAmp = clamp(depth * 0.22, 0., 0.05);
    surfY += (sin(lp.y*1.65 - uTime*2.3 + lp.x*2.4)*0.6 + cos(lp.y*3.1 - uTime*3.2 - lp.x*4.1)*0.4) * waveAmp;
  }
  vPos = vec3(lp.x, surfY, lp.y);
  vGridUV = aGrid;
  float e = min(min(aGrid.x, 1. - aGrid.x), min(aGrid.y, 1. - aGrid.y));
  vEdgeMask = smoothstep(0., 0.035, e);
  gl_Position = uVP * vec4(vPos, 1.);
}`;

/** @param {string} atmosphereGLSL */
export const buildWaterFS = atmosphereGLSL => `
in vec3 vPos;
in vec2 vGridUV;
in float vEdgeMask;
uniform float uTime;
uniform sampler2D uWaterNormal;
uniform highp sampler2D uWaterFlow;
uniform vec2 uPiers[4];
out vec4 outColor;
${groundGLSL}
${atmosphereGLSL}
vec4 unpackWaterTex(ivec2 cell) {
  ivec2 c = clamp(cell, ivec2(0), ivec2(${WATER_N - 1}));
  vec4 s = texelFetch(uWaterFlow, c, 0);
  return vec4(s.r * 4.0, (s.g - 0.5) * 12.0, (s.b - 0.5) * 12.0, s.a);
}
void main() {
  vec2 fg = vGridUV * float(${WATER_N - 1}) - 0.5;
  ivec2 a = ivec2(floor(fg));
  vec2 f = fract(fg);
  vec4 w00 = unpackWaterTex(a);
  vec4 w10 = unpackWaterTex(a + ivec2(1, 0));
  vec4 w01 = unpackWaterTex(a + ivec2(0, 1));
  vec4 w11 = unpackWaterTex(a + ivec2(1, 1));
  vec4 wSample = mix(mix(w00, w10, f.x), mix(w01, w11, f.x), f.y);
  float depth = wSample.r;
  if (depth < 0.025) discard;
  vec2 flow = wSample.gb;
  float fSpd = length(flow);
  vec2 fDir = fSpd > 0.02 ? flow / fSpd : vec2(0., 1.);
  float cycle = 2.6;
  float ph0 = fract(uTime / cycle);
  float ph1 = fract(uTime / cycle + 0.5);
  float blend = abs(2. * ph0 - 1.);
  vec2 wp = vPos.xz + uOrigin;
  vec2 uvBase = wp * 0.16;
  vec2 adv = fDir * clamp(fSpd * 0.42, 0.08, 1.35) + uWind.xy * (uWind.z * 0.06);
  vec4 r0 = texture(uWaterNormal, uvBase - adv * ph0);
  vec4 r1 = texture(uWaterNormal, uvBase - adv * ph1 + vec2(0.37, 0.53));
  vec4 wA = mix(r0, r1, blend);
  vec4 wB = texture(uWaterNormal, uvBase * 1.9 - adv * (uTime * 0.12));
  float stormRip = 1.0 + uWeatherParams.z * 0.72 + uWind.z * 0.12;
  mediump vec2 rip = ((wA.rg * 2. - 1.) * 0.62 + (wB.rg * 2. - 1.) * 0.38) * stormRip;
  float rain = uWeatherParams.y;
  float distEyeW = length(uEye - vPos);
  if (rain > 0.01 && distEyeW < 48.0) {
    float rFade = 1.0 - smoothstep(30.0, 48.0, distEyeW);
    vec2 rp = rainRippleFast(wp * 0.75, uWind.w) + rainRippleFast(wp * 1.25 + vec2(7.3, 3.1), uWind.w * 1.13) * 0.55;
    rip += rp * (rain * 0.55 * rFade);
  }
  mediump vec3 N = normalize(vec3(rip.x * 0.28, 1., rip.y * 0.28));
  mediump vec3 V = normalize(uEye - vPos);
  mediump float NdotV = max(0.001, dot(N, V));
  mediump float F = 0.035 + (1. - 0.035) * pow(1. - NdotV, 4.5);
  mediump vec3 R = reflect(-V, N);
  R.y = max(0.03, R.y);
  vec3 refl = sampleIBL(R, 0.05) * uIblParams.x;
  float sh = shadowFactor(vPos, N);
  mediump vec3 H = normalize(uSunDir + V);
  float spec = (pow(max(0., dot(N, H)), 140.) * 1.45 + pow(max(0., dot(N, H)), 28.) * 0.14) * sh;
  vec3 shallowLin = toLinear(vec3(0.24, 0.31, 0.29));
  vec3 deepLin = toLinear(vec3(0.04, 0.15, 0.18));
  vec3 skyAmb = iblDiffuseIrradiance(vec3(0.0, 1.0, 0.0)) * uIblParams.x;
  vec3 waterBody = mix(shallowLin, deepLin, smoothstep(0.08, 1.35, depth)) * (skyAmb * 0.85 + uSunColor * (0.28 * sh));
  vec3 col = mix(waterBody, refl, clamp(F * 1.15, 0., 0.90)) + uSunColor * spec;
  float pierDist = 99.;
  for (int i = 0; i < 4; i++) pierDist = min(pierDist, length(wp - uPiers[i]));
  float pierFoam = (1. - smoothstep(0.55, 1.45, pierDist)) * smoothstep(0.32, 0.72, wA.b * 0.55 + wB.a * 0.45);
  float shoreBand = 1. - smoothstep(0.02, 0.32, depth);
  float foamNoise = wA.a * 0.55 + wB.a * 0.45;
  float shoreFoam = shoreBand * smoothstep(0.32, 0.78, foamNoise + shoreBand * 0.28) * (0.58 + uWeatherParams.z * 0.22);
  float rushFoam = clamp((wSample.a * 1.25 + uWeatherParams.z * 0.16) * (0.45 + 0.55 * foamNoise), 0., 0.94);
  float foam = clamp(max(max(shoreFoam, pierFoam * 0.92), rushFoam), 0., 0.95);
  vec3 foamLit = toLinear(vec3(0.85, 0.90, 0.92)) * (skyAmb * 0.78 + uSunColor * (0.32 * sh));
  col = mix(col, foamLit, foam);
  float edgeFeather = smoothstep(0.025, 0.12, depth) * vEdgeMask;
  float alpha = clamp(mix(0.46, 0.92, smoothstep(0.04, 1.15, depth)) + foam * 0.32, 0., 0.96) * edgeFeather;
  outColor = vec4(finalizeColor(col, vPos), alpha);
}`;
export const shadowEmptyFS = `void main() {}`;
export const terrainShadowVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec2 aSeam;
layout(location=3) in vec2 iTile;
uniform mat4 uShadowVP;
uniform int uMode;
uniform vec2 uClipCenter;
${groundGLSL}
void main() {
  vec2 lp = uMode == 1 ? (aPos.xz + iTile) : (aPos.xz + uClipCenter);
  float h = baseGround(lp) + farDeltaAt(lp);
  gl_Position = uShadowVP * vec4(lp.x, h, lp.y, 1.0);
}`;
export const envShadowVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aUV;
layout(location=3) in float aPart;
layout(location=4) in vec4 iPosScale;
layout(location=5) in vec4 iRotVar;
layout(location=6) in vec4 iTilt;
uniform mat4 uShadowVP;
uniform float uTime;
uniform vec4 uWind;
void main() {
  vec3 p = aPos;
  p.xz *= iPosScale.w;
  p.y *= iRotVar.y;
  if (aPart >= 0.85 && aPart < 2.5) {
    float wStr = 0.45 + uWind.z * 0.85;
    float wSpd = 1.05 + uWind.z * 0.95;
    float sway = max(0., aPos.y - 0.5) * 0.032 * wStr;
    float ph = uTime * wSpd + iRotVar.z * 6.283185;
    float gust = (sin(ph) + 0.38*sin(ph*2.17 + p.z)) * sway;
    float lean = max(0., aPos.y - 0.8) * 0.022 * uWind.z;
    p.x += gust + uWind.x * lean;
    p.z += cos(ph*0.87 + p.x*0.5) * sway * 0.72 + uWind.y * lean;
  }
  float c = cos(iRotVar.x), s = sin(iRotVar.x);
  p.xz = vec2(c*p.x + s*p.z, -s*p.x + c*p.z);
  float fallA = iTilt.z;
  if (fallA > 0.001) {
    vec3 pivot = vec3(0., 0.55, 0.);
    vec3 q = p - pivot;
    vec3 axis = normalize(vec3(-iTilt.y, 0., iTilt.x));
    float cf = cos(fallA), sf = sin(fallA);
    p = q * cf + cross(axis, q) * sf + axis * dot(axis, q) * (1. - cf) + pivot;
  }
  p += iPosScale.xyz;
  gl_Position = uShadowVP * vec4(p, 1.0);
}`;
export const bridgeShadowVS = `
layout(location=0) in vec3 aPos;
layout(location=4) in float aSegId;
uniform mat4 uShadowVP;
uniform vec2 uOrigin;
uniform float uBridgeMask[8];
void main() {
  int seg = int(clamp(floor(aSegId + 0.5), 0., 7.));
  if (uBridgeMask[seg] < 0.5) { gl_Position = vec4(2.,2.,2.,1.); return; }
  vec3 p = aPos;
  p.xz -= uOrigin;
  gl_Position = uShadowVP * vec4(p, 1.0);
}`;
export const debrisShadowVS = `
layout(location=0) in vec3 aPos;
layout(location=3) in vec4 iPosMat;
layout(location=4) in vec4 iScaleAge;
layout(location=5) in vec4 iRot;
uniform mat4 uShadowVP;
mat2 rot2(float a) { float c=cos(a),s=sin(a); return mat2(c,s,-s,c); }
void main() {
  vec3 p = aPos * (iScaleAge.xyz * iScaleAge.w);
  p.xy = rot2(iRot.z) * p.xy;
  p.yz = rot2(iRot.x) * p.yz;
  p.xz = rot2(iRot.y) * p.xz;
  p += iPosMat.xyz;
  gl_Position = uShadowVP * vec4(p, 1.0);
}`;
