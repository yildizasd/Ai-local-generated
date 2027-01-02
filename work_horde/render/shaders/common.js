// @ts-check
import { DELTA_CELL, DELTA_SCALE, DELTA_SIDE } from '../../config/constants.js';
import {
  RIVER_WATER_Y, FORD_Z, FORD_WIDTH, BRIDGE_X, BRIDGE_Z, BRIDGE_UX, BRIDGE_UZ, BRIDGE_TX,
  BRIDGE_TZ, BRIDGE_HALF_SPAN, BRIDGE_HALF_WIDTH, BRIDGE_CROWN_Y, BRIDGE_ARCH_DROP,
  BRIDGE_SEG_LEN,
} from '../../world/terrain.js';

const shaderHeader = '#version 300 es\nprecision highp float;\n';
/**
 * @param {number} v
 */
const glf = v => v.toFixed(6);
const groundGLSL = `
const float RIVER_WATER_Y = ${glf(RIVER_WATER_Y)};
const float FORD_Z = ${glf(FORD_Z)};
const float FORD_WIDTH = ${glf(FORD_WIDTH)};
const float BRIDGE_X = ${glf(BRIDGE_X)};
const float BRIDGE_Z = ${glf(BRIDGE_Z)};
const float BRIDGE_UX = ${glf(BRIDGE_UX)};
const float BRIDGE_UZ = ${glf(BRIDGE_UZ)};
const float BRIDGE_TX = ${glf(BRIDGE_TX)};
const float BRIDGE_TZ = ${glf(BRIDGE_TZ)};
const float BRIDGE_HALF_SPAN = ${glf(BRIDGE_HALF_SPAN)};
const float BRIDGE_HALF_WIDTH = ${glf(BRIDGE_HALF_WIDTH)};
const float BRIDGE_CROWN_Y = ${glf(BRIDGE_CROWN_Y)};
const float BRIDGE_ARCH_DROP = ${glf(BRIDGE_ARCH_DROP)};
uniform vec2 uOrigin;
uniform float uBridgeMask[8];
float riverCenterX(float z) {
  return 23.5 + 8.5*sin(z*0.036 + 0.45) + 3.8*sin(z*0.081 - 0.7);
}
float riverSlopeX(float z) {
  return 8.5*0.036*cos(z*0.036 + 0.45) + 3.8*0.081*cos(z*0.081 - 0.7);
}
float riverHalfWidth(float z) {
  return 5.4 + 1.15*sin(z*0.055 + 1.1);
}
float bridgeDeckAt(vec2 lp) {
  vec2 wp = lp + uOrigin;
  vec2 d = wp - vec2(BRIDGE_X, BRIDGE_Z);
  float u = dot(d, vec2(BRIDGE_UX, BRIDGE_UZ));
  float v = dot(d, vec2(BRIDGE_TX, BRIDGE_TZ));
  if (abs(u) > BRIDGE_HALF_SPAN || abs(v) > BRIDGE_HALF_WIDTH) return -1e5;
  int seg = int(clamp(floor((u + BRIDGE_HALF_SPAN) / ${glf(BRIDGE_SEG_LEN)}), 0., 5.));
  if (uBridgeMask[seg] < 0.5) return -1e5;
  float t = u / BRIDGE_HALF_SPAN;
  return BRIDGE_CROWN_Y - BRIDGE_ARCH_DROP * t * t;
}
float field(vec2 wp) {
  float edgeRaw = max(0., length(wp*vec2(.9,1.))-50.);
  float edge = 48.*tanh(edgeRaw/48.);
  float hBase = 1.18*sin(dot(wp,vec2(.059,.038))) + .89*sin(dot(wp,vec2(-.048,.101)))
    + .44*sin(dot(wp,vec2(.17,.106))) + .21*cos(dot(wp,vec2(-.18,.21)))
    + edge*.039*(1.+.62*sin(dot(wp,vec2(.085,-.063))));
  float cx = riverCenterX(wp.y);
  float sl = riverSlopeX(wp.y);
  float rDist = abs(wp.x - cx) / length(vec2(sl, 1.));
  float hw = riverHalfWidth(wp.y);
  float shelfW = 1. - smoothstep(hw + 2.2, hw + 12.5, rDist);
  float bankT = RIVER_WATER_Y + 0.98 + 0.28*sin(wp.y*0.07 + wp.x*0.05);
  float withBank = mix(hBase, max(bankT, hBase*0.35 + bankT*0.65), shelfW);
  float keepDry = (1. - smoothstep(hw + 9.0, hw + 16.5, rDist)) * smoothstep(hw*0.86, hw*1.12, rDist);
  float safeBank = mix(withBank, max(withBank, RIVER_WATER_Y + 0.40), keepDry);
  float chanW = 1. - smoothstep(hw*0.42, hw*1.12, rDist);
  float fArg = (wp.y - FORD_Z) / FORD_WIDTH;
  float ford = exp(-(fArg*fArg));
  float bedDepth = mix(1.52, 0.24, ford);
  float bedY = RIVER_WATER_Y - bedDepth + 0.09*sin(wp.x*0.45 + wp.y*0.32);
  return mix(safeBank, bedY, chanW);
}
uniform highp sampler2D uFarDelta;
uniform vec4 uDeltaBounds;
uniform vec2 uDeltaOrigin;
float unpackDelta(ivec2 cell) {
  ivec2 c = clamp(cell, ivec2(0), ivec2(${DELTA_SIDE - 1}));
  vec2 bytes = floor(texelFetch(uFarDelta, c, 0).rg*255.+.5);
  return (dot(bytes, vec2(256.,1.))-32768.)/${DELTA_SCALE}.;
}
float farDeltaAt(vec2 lp) {
  if (any(lessThan(lp, uDeltaBounds.xy)) || any(greaterThan(lp, uDeltaBounds.zw))) return 0.;
  vec2 grid = (lp - uDeltaOrigin) / ${DELTA_CELL};
  ivec2 a = ivec2(floor(grid)), b = a + 1;
  vec2 f = fract(grid);
  return mix(mix(unpackDelta(a), unpackDelta(ivec2(b.x,a.y)), f.x),
    mix(unpackDelta(ivec2(a.x,b.y)), unpackDelta(b), f.x), f.y);
}
float baseGround(vec2 lp) {
  vec2 wp = lp + uOrigin;
  vec2 b = floor(wp/1.5)*1.5, f = (wp-b)/1.5;
  float e = field(b+vec2(1.5,0)), n = field(b+vec2(0,1.5));
  if (f.x+f.y<=1.) return e*f.x+n*f.y+field(b)*(1.-f.x-f.y);
  return e*(1.-f.y)+n*(1.-f.x)+field(b+1.5)*(f.x+f.y-1.);
}
float groundAt(vec2 lp) { return baseGround(lp)+farDeltaAt(lp); }
`;
/**
 * @param {boolean} useRgbM
 */
function buildAtmosphereGLSL(useRgbM) {
  return `
#define IBL_RGBM ${useRgbM ? 1 : 0}
uniform vec3 uEye;
uniform vec3 uSunDir;
uniform vec3 uSunColor;
uniform vec3 uSkyZenith;
uniform vec3 uSkyHorizon;
uniform vec3 uSkyHorizonSun;
uniform vec3 uSkyMie;
uniform vec3 uSkyGround;
uniform vec4 uSkyCloud;   // cover, darkness, scale, sunDisc
uniform vec3 uFogColor;
uniform vec3 uFogSunColor;
uniform float uFogDensity;
uniform vec4 uWeatherParams; // wetness, rainIntensity, storminess, exposure
uniform float uGamma;
uniform vec4 uWind;          // dirX, dirZ, strength, cloudPhase
uniform vec4 uLightning;     // dirX, dirY, dirZ, flash
uniform vec4 uIblParams;     // iblIntensity, iblBlend, shadowStrength, shadowSoftness
uniform sampler2D uIblA;
uniform sampler2D uIblB;
uniform highp sampler2DShadow uShadowMap;
uniform mat4 uShadowVP;
uniform vec2 uShadowTexel;

const float INV_PI = 0.318309886;
const float PI_VAL = 3.14159265;
const float RGBM_MAX = 24.0;

vec3 toLinear(vec3 c) { vec3 v = max(c, vec3(0.0)); return v * v; }
vec3 toSRGB(vec3 c) { return pow(max(c, vec3(0.0)), vec3(0.5 / max(uGamma, 0.05))); }
float fastAcos01(float y) { return clamp(0.5 - y * (0.31831 + 0.095 * y * y), 0.0, 1.0); }
vec3 acesToneMap(vec3 x) {
  vec3 v = max(x * uWeatherParams.w, vec3(0.0));
  return clamp((v * (2.51 * v + 0.03)) / (v * (2.43 * v + 0.59) + 0.14), 0.0, 1.0);
}
vec4 encodeRGBM(vec3 col) {
  vec3 c = clamp(col, vec3(0.0), vec3(22.0)) / RGBM_MAX;
  float m = clamp(max(max(c.r, c.g), max(c.b, 1e-6)), 0.0, 1.0);
  m = ceil(m * 255.0) / 255.0;
  return vec4(clamp(c / m, 0.0, 1.0), m);
}
vec3 decodeRGBM(vec4 rgbm) { return rgbm.rgb * (rgbm.a * RGBM_MAX); }

float rand(vec2 p) { return fract(sin(dot(p,vec2(127.1,311.7)))*43758.5453); }
float noise(vec2 p) {
  vec2 i=floor(p), f=fract(p);
  f=f*f*(3.-2.*f);
  return mix(mix(rand(i),rand(i+vec2(1,0)),f.x),mix(rand(i+vec2(0,1)),rand(i+1.),f.x),f.y);
}
float fbm3(vec2 p) {
  float s = 0.0, a = 0.52;
  mat2 m = mat2(0.80, -0.60, 0.60, 0.80);
  for (int i = 0; i < 3; i++) {
    s += a * noise(p);
    p = m * p * 2.03 + vec2(17.1, 31.7);
    a *= 0.5;
  }
  return s;
}
float fbm4(vec2 p) {
  float s = 0.0, a = 0.5;
  mat2 m = mat2(0.80, -0.60, 0.60, 0.80);
  for (int i = 0; i < 4; i++) {
    s += a * noise(p);
    p = m * p * 2.02 + vec2(13.7, 29.3);
    a *= 0.5;
  }
  return s;
}
vec2 rainRippleFast(vec2 p, float t) {
  vec2 i = floor(p);
  vec2 f = fract(p) - 0.5;
  float h = rand(i);
  float phase = fract(t * (0.85 + h * 0.42) + h * 7.3);
  vec2 delta = f - (vec2(rand(i + 3.1), rand(i + 7.7)) - 0.5) * 0.42;
  float dist = length(delta) + 1e-4;
  float dR = dist - phase * 0.44;
  float env = exp(-abs(dR) * 34.0) * (1.0 - phase) * smoothstep(0.0, 0.08, phase);
  float grad = env * cos(dR * 30.0) * 1.1;
  return (delta / dist) * grad;
}

vec3 proceduralSkyHDR(vec3 dir, bool withLightning) {
  vec3 d = normalize(dir);
  float elev = d.y;
  float mu = max(0.0, dot(d, uSunDir));
  float g = 0.76;
  float mie = (1.0 - g * g) / pow(max(0.08, 1.0 + g * g - 2.0 * g * mu), 1.5) * 0.12;
  float rayleigh = 0.76 + 0.24 * mu * mu;
  float band = exp(-max(0.0, elev) * 4.4);
  vec3 horizonMix = mix(uSkyHorizon, uSkyHorizonSun, pow(mu, 2.0) * 0.88);
  vec3 col = mix(uSkyZenith, horizonMix, band) * rayleigh;
  col += uSkyMie * mie * (0.28 + 0.72 * band);
  float sunVis = smoothstep(0.0, 0.12, elev + 0.04) * (1.0 - clamp(uSkyCloud.x * 0.85, 0.0, 0.96));
  float sunDisc = smoothstep(0.9988, 0.9997, mu) * uSkyCloud.w;
  col += uSunColor * (sunDisc * (0.28 + 0.72 * (1.0 - uSkyCloud.x * 0.7)) * max(0.15, sunVis));
  // Layered procedural FBM clouds drifting along uWind.
  if (elev > 0.008) {
    vec2 drift = uWind.xy * (uWind.w * 0.14);
    vec2 uv = d.xz / (elev + 0.22) * uSkyCloud.z;
    float c1 = fbm3(uv * 0.82 - drift);
    float c2 = noise(uv * 2.15 - drift * 1.45 + vec2(3.1, 7.4));
    float density = mix(c1, c2, 0.36);
    float thresh = mix(0.68, 0.16, clamp(uSkyCloud.x, 0.0, 1.0));
    float mask = smoothstep(thresh, thresh + mix(0.32, 0.42, uSkyCloud.x), density);
    mask *= smoothstep(0.01, 0.18, elev) * mix(1.0, 0.72, smoothstep(0.7, 1.0, uSkyCloud.x) * (1.0 - clamp(uSkyCloud.y, 0.0, 1.0)));
    float shadeBase = smoothstep(0.25, 0.85, c2) * 0.5 + 0.5;
    vec3 cloudLit = mix(horizonMix * 1.25, uSunColor * 0.65 + horizonMix * 0.7, pow(mu, 3.0) * 0.75 + 0.15);
    vec3 cloudDark = mix(uSkyZenith * 0.75, vec3(0.025, 0.032, 0.048), uSkyCloud.y);
    vec3 cloudCol = mix(cloudLit * (0.65 + 0.35 * shadeBase), cloudDark, uSkyCloud.y * (0.45 + 0.55 * (1.0 - shadeBase)));
    float silver = pow(mu, 7.0) * (1.0 - mask * 0.55) * (1.0 - uSkyCloud.y * 0.65);
    cloudCol += uSunColor * silver * 0.48;
    if (withLightning && uLightning.w > 0.02) {
      float lDot = max(0.0, dot(d, normalize(uLightning.xyz)));
      float lGlow = pow(lDot, 4.0) * (0.4 + 0.6 * density);
      cloudCol += vec3(0.85, 0.92, 1.35) * uLightning.w * (0.28 + lGlow * 2.2);
    }
    col = mix(col, cloudCol, mask * clamp(0.45 + uSkyCloud.x * 0.55, 0.0, 0.98));
  }
  if (withLightning && uLightning.w > 0.25 && elev > 0.02) {
    vec3 lDir = normalize(uLightning.xyz);
    vec3 side = normalize(cross(vec3(0.0, 1.0, 0.0), lDir));
    float dx = dot(d - lDir, side);
    float dy = d.y - lDir.y;
    if (dy < 0.24 && dy > -0.34 && abs(dx) < 0.09) {
      float zig = (noise(vec2(dy * 22.0, uWind.w * 0.3)) - 0.5) * 0.028
                + (noise(vec2(dy * 55.0, 3.7)) - 0.5) * 0.011;
      float bolt = exp(-abs(dx - zig) * 280.0);
      col += vec3(2.8, 3.2, 4.6) * bolt * smoothstep(0.25, 0.95, uLightning.w);
    }
  }
  // Valley ground bounce below horizon for coherent lower-hemisphere IBL reflections.
  if (elev < 0.0) {
    float gMix = smoothstep(0.0, -0.32, elev);
    col = mix(mix(uSkyHorizon, uSkyHorizonSun, pow(mu, 2.0) * 0.35) * 0.72, uSkyGround, gMix);
  }
  return max(col, vec3(0.0));
}

#if IBL_RGBM
vec3 sampleRgbMLod(sampler2D tex, vec2 uv, int level) {
  ivec2 sz = textureSize(tex, level);
  vec2 p = vec2(fract(uv.x) * float(sz.x), clamp(uv.y, 0.0, 1.0) * float(sz.y - 1)) - vec2(0.5, 0.0);
  int x0 = int(floor(p.x));
  int y0 = clamp(int(floor(p.y)), 0, sz.y - 1);
  int x1 = x0 + 1;
  int y1 = min(y0 + 1, sz.y - 1);
  float fx = fract(p.x);
  float fy = clamp(p.y - float(y0), 0.0, 1.0);
  x0 = ((x0 % sz.x) + sz.x) % sz.x;
  x1 = ((x1 % sz.x) + sz.x) % sz.x;
  vec3 c00 = decodeRGBM(texelFetch(tex, ivec2(x0, y0), level));
  vec3 c10 = decodeRGBM(texelFetch(tex, ivec2(x1, y0), level));
  vec3 c01 = decodeRGBM(texelFetch(tex, ivec2(x0, y1), level));
  vec3 c11 = decodeRGBM(texelFetch(tex, ivec2(x1, y1), level));
  return mix(mix(c00, c10, fx), mix(c01, c11, fx), fy);
}
vec3 sampleTexIBL(sampler2D tex, vec2 uv, float lod) {
  int l0 = clamp(int(floor(lod)), 0, 4);
  int l1 = min(l0 + 1, 4);
  float f = fract(lod);
  vec3 a = sampleRgbMLod(tex, uv, l0);
  if (l0 == l1 || f < 0.01) return a;
  return mix(a, sampleRgbMLod(tex, uv, l1), f);
}
#else
vec3 sampleTexIBL(sampler2D tex, vec2 uv, float lod) {
  return textureLod(tex, uv, lod).rgb;
}
#endif

vec3 sampleIBL(vec3 dir, float roughness) {
  vec3 d = normalize(dir);
  float u = atan(d.z, d.x) * (0.5 * INV_PI) + 0.5;
  float v = fastAcos01(clamp(d.y, -1.0, 1.0));
  float lod = clamp(roughness, 0.0, 1.0) * 4.0;
  vec3 col = sampleTexIBL(uIblA, vec2(u, v), lod);
  if (uIblParams.y > 0.001) {
    col = mix(col, sampleTexIBL(uIblB, vec2(u, v), lod), uIblParams.y);
  }
  if (uLightning.w > 0.01) {
    float lBoost = 0.28 + 0.72 * max(0.0, dot(d, normalize(uLightning.xyz)));
    col += vec3(0.75, 0.88, 1.32) * (uLightning.w * lBoost * 0.92);
  }
  return max(col, vec3(0.0));
}

float shadowFactor(vec3 worldPos, vec3 N) {
  if (uIblParams.z < 0.01) return 1.0;
  float NdotL = max(0.0, dot(N, uSunDir));
  vec3 sp = worldPos + N * (0.045 + 0.085 * (1.0 - NdotL));
  vec4 sc = uShadowVP * vec4(sp, 1.0);
  vec3 proj = sc.xyz * 0.5 + 0.5;
  float edge = max(abs(proj.x - 0.5), abs(proj.y - 0.5));
  if (edge >= 0.5 || proj.z <= 0.0 || proj.z >= 1.0) return 1.0;
  float bias = 0.00055 + 0.00125 * (1.0 - NdotL);
  float refZ = proj.z - bias;
  vec2 stepUV = uShadowTexel * uIblParams.w;
  float vis = 0.5 * (
    texture(uShadowMap, vec3(proj.xy + vec2(-0.48, -0.32) * stepUV, refZ)) +
    texture(uShadowMap, vec3(proj.xy + vec2( 0.48,  0.32) * stepUV, refZ))
  );
  float fade = 1.0 - smoothstep(0.42, 0.50, edge);
  return mix(1.0, vis, fade * uIblParams.z);
}

vec3 iblDiffuseIrradiance(vec3 N) {
  float up = N.y * 0.5 + 0.5;
  float cloudDim = mix(1.0, 1.0 - uSkyCloud.y * 0.52, clamp(uSkyCloud.x, 0.0, 1.0));
  vec3 skyCol = mix(uSkyHorizon, uSkyZenith, smoothstep(0.35, 1.0, up)) * cloudDim;
  float sunSide = max(0.0, dot(N, uSunDir));
  skyCol = mix(skyCol, uSkyHorizonSun * (0.55 + 0.45 * cloudDim), sunSide * 0.35);
  vec3 irr = mix(uSkyGround * 1.35, skyCol * 1.45, smoothstep(0.05, 0.85, up));
  if (uLightning.w > 0.01) {
    float lBoost = 0.28 + 0.72 * max(0.0, dot(N, normalize(uLightning.xyz)));
    irr += vec3(0.75, 0.88, 1.32) * (uLightning.w * lBoost * 0.75);
  }
  return max(irr, vec3(0.0));
}

vec3 pbrLight(vec3 albedo, vec3 N, vec3 V, float rough, float metallic, float ao, vec3 worldPos) {
  float r = clamp(rough, 0.05, 0.99);
  float a = r * r;
  float a2 = a * a;
  float NdotV = max(0.001, dot(N, V));
  vec3 F0 = mix(vec3(0.04), albedo, metallic);
  // Direct sun (Cook-Torrance GGX) modulated by directional shadow map
  vec3 H = normalize(uSunDir + V);
  float NdotL = max(0.0, dot(N, uSunDir));
  float NdotH = max(0.0, dot(N, H));
  float VdotH = max(0.0, dot(V, H));
  float denom = NdotH * NdotH * (a2 - 1.0) + 1.0;
  float D = a2 / (PI_VAL * denom * denom + 0.0001);
  float k = (r + 1.0) * (r + 1.0) * 0.125;
  float G = (NdotL / (NdotL * (1.0 - k) + k + 0.0001)) * (NdotV / (NdotV * (1.0 - k) + k + 0.0001));
  vec3 F = F0 + (1.0 - F0) * pow(1.0 - VdotH, 5.0);
  vec3 spec = (D * G * F) / (4.0 * NdotL * NdotV + 0.001);
  vec3 kD = (1.0 - F) * (1.0 - metallic);
  float sh = shadowFactor(worldPos, N);
  vec3 direct = (kD * albedo * INV_PI + spec) * uSunColor * NdotL * sh;
  // Lightning transient directional boost (no shadow pass needed in storm).
  if (uLightning.w > 0.01) {
    vec3 lDir = normalize(uLightning.xyz);
    vec3 lH = normalize(lDir + V);
    float lNL = max(0.0, dot(N, lDir));
    float lNH = max(0.0, dot(N, lH));
    float lDen = lNH * lNH * (a2 - 1.0) + 1.0;
    float lD = a2 / (PI_VAL * lDen * lDen + 0.0001);
    vec3 lSpec = lD * F0 * (0.28 + 0.72 * (1.0 - r));
    direct += (albedo * INV_PI * (1.0 - metallic) + min(lSpec, vec3(2.2))) * vec3(1.15, 1.32, 1.95) * (uLightning.w * lNL);
  }
  // Unified HDRI-coherent diffuse irradiance + pre-filtered specular IBL lookup.
  vec3 R = reflect(-V, N);
  vec3 Frough = F0 + (max(vec3(1.0 - r), F0) - F0) * pow(1.0 - NdotV, 5.0);
  vec3 kD_ibl = (1.0 - Frough) * (1.0 - metallic);
  vec3 irr = iblDiffuseIrradiance(N);
  vec3 pref = (r >= 0.75 && metallic <= 0.05) ? irr : sampleIBL(R, r);
  vec3 env = (kD_ibl * albedo * irr * 0.72 + Frough * pref * mix(0.95, 0.22, r * r)) * ao * uIblParams.x;
  return direct + env;
}

float fogAmount(vec3 p) {
  vec3 ray = p - uEye;
  float low = max(0.0, min(p.y, uEye.y) - 0.2);
  float layer = exp(-low * 0.085) / (1.0 + abs(ray.y) * 0.075);
  return clamp(1.0 - exp(-pow(length(ray) * uFogDensity, 1.24) * (0.24 + 0.78 * layer)), 0.0, 0.94);
}
vec3 mistColor(vec3 dir) {
  vec3 d = normalize(dir);
  float mu = max(0.0, dot(d, uSunDir));
  vec3 col = mix(uFogColor, uFogSunColor, pow(mu, 2.4) * 0.72);
  if (uLightning.w > 0.01) col += vec3(0.18, 0.22, 0.34) * uLightning.w;
  return col;
}
vec3 fogged(vec3 colorLinear, vec3 pos) {
  return mix(colorLinear, mistColor(normalize(pos - uEye)), fogAmount(pos));
}
vec3 finalizeColor(vec3 colorLinear, vec3 pos) {
  return toSRGB(acesToneMap(fogged(colorLinear, pos)));
}
`;
}
export { shaderHeader, glf, groundGLSL, buildAtmosphereGLSL };
