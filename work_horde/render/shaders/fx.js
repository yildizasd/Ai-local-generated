// @ts-check
import { groundGLSL } from './common.js';

export const gpuPartVS = `
layout(location=0) in vec2 aCorner;
layout(location=1) in vec4 iOrigin;
layout(location=2) in vec4 iVel;
layout(location=3) in vec4 iParam;
uniform mat4 uVP;
uniform float uTime;
uniform vec3 uRight, uUp, uEye;
uniform vec2 uOrigin;
uniform vec4 uWind;
out vec2 vUV;
flat out vec3 vPart;
void main() {
  float type = iParam.x, seed = iParam.y, baseSize = iParam.z, isLive = iParam.w;
  if (isLive < 0.5) { gl_Position = vec4(2.,2.,2.,1.); return; }
  vec3 pos = iOrigin.xyz;
  float alpha = 1.;
  float size = baseSize;
  if (type < 0.5) {
    float t = mod(uTime * (0.28 + seed * 0.22) + seed * 17.3, 12.);
    pos += (iVel.xyz + vec3(uWind.x * uWind.z * 2.4, 0.0, uWind.y * uWind.z * 2.4)) * t;
    pos.x += sin(uTime * 0.9 + seed * 41.) * 1.65;
    pos.y += sin(uTime * 1.3 + seed * 29.) * 0.65;
    pos.z += cos(uTime * 0.75 + seed * 37.) * 1.45;
    // Wrap seamlessly around camera so spores/leaves follow player infinitely.
    pos.xz = mod(pos.xz - uEye.xz + 72., 144.) - 72. + uEye.xz;
    pos.y = max(0.35, mod(pos.y, 14.));
    alpha = sin(clamp(t / 12., 0., 1.) * 3.14159) * 0.62;
  } else if (type < 1.5) {
    float life = 7. + seed * 4.;
    float t = mod(uTime + seed * 31., life);
    float age = t / life;
    float wz = mod((pos.z + uOrigin.y) - (uEye.z + uOrigin.y) + 65., 130.) - 65. + (uEye.z + uOrigin.y);
    float cx = 23.5 + 8.5*sin(wz*0.036 + 0.45) + 3.8*sin(wz*0.081 - 0.7);
    pos.x = cx - uOrigin.x + (seed - 0.5) * 9.5 + sin(uTime * 0.7 + seed * 19.) * 0.9 + uWind.x * uWind.z * t * 0.55;
    pos.z = wz - uOrigin.y + (iVel.z + uWind.y * uWind.z * 0.55) * t;
    pos.y += sin(uTime * 0.45 + seed * 13.) * 0.14 + age * 0.55;
    size = baseSize * (0.75 + age * 0.95);
    alpha = sin(age * 3.14159) * 0.21;
  } else if (type < 2.5) {
    float life = 4.5 + seed * 3.;
    float t = mod(uTime + seed * 23., life);
    float age = t / life;
    pos.xz -= uOrigin;
    pos += vec3(sin(uTime * 1.6 + seed * 27.) * 0.65, age * 4.2, cos(uTime * 1.4 + seed * 19.) * 0.65);
    size = baseSize * (1. - age * 0.45);
    alpha = sin(age * 3.14159) * 0.68;
  } else {
    float age = uTime - iOrigin.w;
    float life = max(0.05, iVel.w);
    if (age < 0. || age > life) { gl_Position = vec4(2.,2.,2.,1.); return; }
    float f = age / life;
    float grav = type < 3.5 ? 11.5 : type < 4.5 ? 4.2 : type < 5.5 ? -0.8 : type < 6.5 ? 6.2 :
      type < 8.5 ? -2.4 : type < 9.5 ? -1.6 : 1.2;
    pos += iVel.xyz * age + vec3(0., -0.5 * grav * age * age, 0.);
    size = baseSize * (type < 3.5 ? (1. - f * 0.35) : type < 6.5 && type > 5.5 ? (1. - f * 0.2) :
      type < 8.5 ? (1.0 - f * 0.32) : type < 9.5 ? (0.85 + f * 1.45) : (0.75 + f * 1.15));
    alpha = (1. - f) * (type < 3.5 ? 0.85 : type < 4.5 ? 0.62 : type < 6.5 ? 0.78 :
      type < 8.5 ? 0.92 : type < 9.5 ? 0.56 : 0.72);
  }
  float d = length(pos - uEye);
  float distFade = 1. - smoothstep(type < 1.5 ? 70. : 58., type < 1.5 ? 118. : 104., d);
  if (distFade <= 0.01) { gl_Position = vec4(2.,2.,2.,1.); return; }
  if (type >= 3.) {
    size = min(size, max(0.06, d * 0.14));
    alpha *= smoothstep(0.45, 1.8, d);
  }
  vec3 world = pos + (uRight * aCorner.x + uUp * aCorner.y) * size;
  vUV = aCorner;
  vPart = vec3(type, alpha * distFade, seed);
  gl_Position = uVP * vec4(world, 1.);
}`;

export const gpuPartFS = `
in vec2 vUV;
flat in vec3 vPart;
out vec4 outColor;
void main() {
  mediump float type = vPart.x, alpha = vPart.y, seed = vPart.z;
  mediump float r = length(vUV);
  if (r > 1.) discard;
  mediump float soft = (1. - smoothstep(0.15, 1., r));
  mediump vec3 col;
  mediump float a = soft * alpha;
  if (type < 0.5) {
    col = mix(vec3(0.68, 0.78, 0.44), vec3(0.88, 0.63, 0.34), step(0.55, seed));
    if (seed >= 0.55) {
      float oval = length(vec2(vUV.x * 1.6, vUV.y));
      if (oval > 0.92) discard;
      a = (1. - smoothstep(0.4, 0.92, oval)) * alpha;
    }
  } else if (type < 1.5) {
    col = vec3(0.76, 0.82, 0.86);
    a = soft * soft * alpha;
  } else if (type < 2.5) {
    col = mix(vec3(0.52, 0.34, 0.95), vec3(0.42, 0.90, 0.96), step(0.5, seed));
    a = pow(soft, 1.4) * alpha;
  } else if (type < 3.5) {
    col = vec3(0.86, 0.93, 0.97);
    a = soft * alpha;
  } else if (type < 4.5) {
    col = vec3(0.56, 0.50, 0.43);
    a = soft * soft * alpha;
  } else if (type < 5.5) {
    col = mix(vec3(0.36, 0.22, 0.74), vec3(0.38, 0.85, 0.95), 0.5);
    a = soft * alpha;
  } else if (type < 6.5) {
    // Leaf / bark burst from destroyed trees & bushes
    col = mix(vec3(0.18, 0.34, 0.14), vec3(0.42, 0.30, 0.16), step(0.62, seed));
    a = (1. - smoothstep(0.4, 0.96, r)) * alpha;
  } else if (type < 7.5) {
    // Wild Wyvern fire / ember burst
    col = mix(vec3(0.92, 0.24, 0.06), vec3(1.0, 0.78, 0.26), smoothstep(0.15, 0.85, soft));
    a = soft * alpha;
  } else if (type < 8.5) {
    // Risen Wyvern soul fire (cyan-violet)
    col = mix(vec3(0.45, 0.22, 0.95), vec3(0.38, 0.95, 1.0), smoothstep(0.15, 0.85, soft));
    a = soft * alpha;
  } else if (type < 9.5) {
    // Fire smoke plume
    col = mix(vec3(0.14, 0.12, 0.13), vec3(0.34, 0.29, 0.27), seed);
    a = soft * soft * alpha;
  } else {
    // Wing Buffet wind gust streak
    col = mix(vec3(0.62, 0.58, 0.52), vec3(0.88, 0.86, 0.82), soft);
    a = soft * alpha;
  }
  if (a < 0.008) discard;
  outColor = vec4(col, a);
}`;
export const groundVS = `
layout(location=0) in vec2 aCorner;
layout(location=3) in vec4 iPose;
layout(location=4) in vec4 iAnim;
layout(location=5) in vec4 iStyle;
uniform mat4 uVP;
out vec2 vUV;
out vec3 vPos;
flat out vec4 vFx;
${groundGLSL}
void main() {
  float c=cos(iPose.w),s=sin(iPose.w);
  vec2 offset=iAnim.xy*aCorner;
  vec2 p=iPose.xz+mat2(c,-s,s,c)*offset;
  float surfY=max(groundAt(p),bridgeDeckAt(p));
  if (iStyle.x>=14.) surfY=max(surfY,iStyle.y);
  vPos=vec3(p.x,surfY+iPose.y,p.y);
  vUV=aCorner; vFx=vec4(iAnim.zw,iStyle.x,iAnim.x);
  gl_Position=uVP*vec4(vPos,1);
}`;
/** @param {string} atmosphereGLSL */
export const buildGroundFS = atmosphereGLSL => `
in vec2 vUV;
in vec3 vPos;
flat in vec4 vFx;
uniform float uTime;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  float d=length(vUV), t=vFx.z, age=vFx.y;
  float angular=atan(vUV.y,vUV.x);
  vec3 color=vec3(.085,.061,.071);
  float a=(1.-smoothstep(.1,.98,d))*vFx.x;
  if(t==1.) {
    float wisps=sin(angular*7.-uTime*4.+d*13.)*.5+.5;
    a=max(a,.68*(1.-smoothstep(.09+.08*wisps,.87+.09*wisps,d)));
    float edge=(1.-smoothstep(.045,.19,abs(d-.70-.075*wisps)))*(.12+.16*wisps);
    color=mix(vec3(.056,.046,.080),vec3(.34,.204,.56),edge*2.1);
  } else if(t==2.) {
    float ripple=sin(angular*18.+d*13.-uTime*6.)*.5+.5;
    float edge=d-(.82+ripple*.045);
    float tone=1.-smoothstep(.016,.07,abs(edge));
    float front=1.-smoothstep(.002,.018,abs(edge-.019));
    color=mix(vec3(.095,.064,.159),vec3(.64,.43,.94),front*.9);
    a=(tone*.83+front*.22)*(1.-smoothstep(.60,1.,age));
    a+=.24*(1.-smoothstep(.34,.82,d))*ripple*(1.-age);
  } else if(t==3.) {
    color=mix(vec3(.103,.062,.107),vec3(.53,.17,.33),vFx.y);
  } else if(t==4.) {
    float edge=abs(d-.80);
    a=.94*(1.-smoothstep(.012,.044,edge))+.19*(1.-smoothstep(.04,.14,edge));
    color=mix(vec3(.47,.28,.85),vec3(.69,1.,.97),1.-smoothstep(.008,.043,edge));
  }
  if(t==5. || t==6.) {
    float ripple=sin(angular*17.+uTime*7.)*.021;
    float dust=1.-smoothstep(.009,.13,abs(d-.83-ripple));
    float crest=1.-smoothstep(.004,.037,abs(d-.86));
    color=mix(t==5. ? vec3(.42,.31,.29) : vec3(.51,.36,.26),
      t==5. ? vec3(.83,.69,1.) : vec3(1.,.69,.38),crest*.77);
    a=(dust*.48+crest*.45)*vFx.x*(.68+.32*sin(angular*27.+d*11.+uTime*8.));
  } else if(t==7.) {
    float edge=abs(d-.83);
    float core=1.-smoothstep(.009,.042,edge);
    color=mix(vec3(.56,.065,.026),vec3(1.,.49,.21),core);
    a=(core*.96+(1.-smoothstep(.03,.13,edge))*.26)*vFx.x;
  }
  if(t==8. || t==9.) {
    float angle=atan(vUV.x,vUV.y);
    float direction=t==8. ? -1. : 1.;
    float sweep=mix(-1.49,1.49,clamp(age*1.4+.24,0.,1.));
    float arc=1.-smoothstep(.37,1.52,abs(sweep-angle*direction));
    float edge=abs(d-.83-.018*sin(angle*19.+age*8.));
    float core=1.-smoothstep(.006,.08,edge);
    color=mix(t==8. ? vec3(.57,.32,.19) : vec3(.29,.23,.57),
      t==8. ? vec3(1.,.80,.51) : vec3(.54,.90,1.),core);
    a=arc*max(0.,1.-step(1.53,abs(angle)))*vFx.x*(.76*core+.24*(1.-smoothstep(.03,.16,edge)));
  } else if(t==10.) {
    float edge=abs(d-.83);
    float core=1.-smoothstep(.008,.047,edge);
    color=mix(vec3(.35,.17,.71),vec3(.48,1.,1.),core);
    a=(core*.96+(1.-smoothstep(.03,.13,edge))*.26)*vFx.x;
  } else if(t==11.) {
    float pulse=.76+.24*sin(angular*20.-uTime*2.4);
    float edgeWorld=abs(d-.86)*vFx.w;
    float aa=clamp(fwidth(edgeWorld),.015,.085);
    float line=1.-smoothstep(.045,.045+aa+.045,edgeWorld);
    float halo=1.-smoothstep(.07,.34,edgeWorld);
    color=mix(vec3(.38,.22,.82),vec3(.48,.96,.98),line);
    a=(line*.90*pulse+halo*.16)*vFx.x;
  } else if(t==12. || t==13.) {
    float ripple=sin(angular*14.+d*9.-uTime*6.)*.03;
    float edge=abs(d-.78-ripple);
    float core=1.-smoothstep(.012,.06,edge);
    float haze=1.-smoothstep(.04,.20,edge);
    color=t==12. ? mix(vec3(.49,.36,.24),vec3(.96,.72,.38),core) :
      mix(vec3(.32,.20,.68),vec3(.44,.94,1.),core);
    a=(core*.78+haze*.36)*vFx.x*(1.-smoothstep(.65,1.,age));
  } else if(t==14. || t==15.) {
    bool risen=t==15.;
    float prog=clamp(age,0.,1.);
    float outer=1.-smoothstep(.018,.065,abs(d-.91));
    float lockR=mix(.91,.16,prog);
    float innerRing=1.-smoothstep(.012,.048,abs(d-lockR));
    float fill=(1.-smoothstep(max(.08,prog*.91)-.04,max(.10,prog*.91),d))*(.16+.24*prog);
    float pulse=.84+.16*sin(uTime*12.+angular*8.);
    vec3 rimCol=risen ? vec3(.34,.92,1.) : vec3(1.,.52,.14);
    vec3 fillCol=risen ? vec3(.38,.18,.82) : vec3(.78,.20,.06);
    color=mix(fillCol,rimCol,clamp(outer+innerRing,0.,1.));
    a=(outer*.96+innerRing*.78+fill)*vFx.x*pulse*(1.-smoothstep(.91,1.,d));
  }
  if(a<.005) discard;
  outColor=vec4(color,a*(1.-fogAmount(vPos)*.89));
}`;

export const billboardVS = `
layout(location=0) in vec2 aCorner;
layout(location=3) in vec4 iPose;
layout(location=4) in vec4 iAnim;
layout(location=5) in vec4 iStyle;
uniform mat4 uVP;
uniform vec3 uRight,uUp;
out vec2 vUV;
out vec3 vPos;
flat out vec4 vFx;
void main() {
  vUV=aCorner;
  bool upright=iStyle.x>=20.;
  vec3 right=upright ? vec3(cos(iPose.w),0,-sin(iPose.w)) : uRight;
  vec3 up=upright ? vec3(0,1,0) : uUp;
  vPos=iPose.xyz+right*(aCorner.x*iAnim.x)+up*(aCorner.y*iAnim.y);
  vFx=vec4(iAnim.zw,iStyle.xy);
  gl_Position=uVP*vec4(vPos,1);
}`;
/** @param {string} atmosphereGLSL */
export const buildPortalFS = atmosphereGLSL => `
in vec2 vUV;
in vec3 vPos;
flat in vec4 vFx;
uniform float uTime;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  vec2 p=vUV;
  float r=length(p), th=atan(p.x,p.y), spin=uTime*.73+vFx.w;
  float angle=fract(th/6.2831853+1.);
  float distort=.018*sin(th*8.-spin*3.)+.025*sin(th*3.+spin*3.);
  float rim=r-(.715+distort);
  float fine=exp(-abs(rim)*94.);
  float glow=exp(-abs(rim)*18.);
  float corona=exp(-abs(rim)*10.);
  float filament=pow(.5+.5*sin(th*13.+spin*6.+r*11.),2.);
  float haze=noise(p*16.+vec2(spin*.9,-spin*1.2));
  float membrane=(1.-smoothstep(.63,.73,r))*(.46+.24*haze);
  float coil=pow(.5+.5*sin(th*5.+r*21.-spin*5.+haze*4.),5.)*membrane;
  float scale=exp(-abs(r-.866)*104.);
  float progress=1.-smoothstep(vFx.x,vFx.x+.008,angle);
  float marks=step(.78,fract(angle*20.))*exp(-abs(r-.912)*76.);
  float sparks=pow(.5+.5*sin(th*24.-spin*4.),22.)*exp(-abs(r-.79-haze*.11)*80.);
  vec3 color=vec3(.098,.047,.137)*membrane + vec3(.20,.085,.29)*coil;
  color+=vec3(.37,.09,.20)*corona*(.31+filament*.46)+vec3(.63,.21,.46)*glow;
  color+=mix(vec3(.99,.48,.52),vec3(.81,.43,.98),filament)*fine;
  color+=vec3(.91,.53,.57)*(scale*(.18+.83*progress)+marks*.25+sparks*.49);
  color+=vFx.y*(glow+membrane)*vec3(.63,.33,.51);
  float a=clamp(membrane+corona*.42+glow*.34+scale*.8+marks*.26+sparks*.5,0.,.97);
  if(a<.008) discard;
  float fog=fogAmount(vPos);
  vec3 mistSrgb=toSRGB(acesToneMap(mistColor(normalize(vPos-uEye))));
  outColor=vec4(mix(color,mistSrgb,fog*.40),a*(1.-fog*.24));
}`;
/** @param {string} atmosphereGLSL */
export const buildSpriteFS = atmosphereGLSL => `
in vec2 vUV;
in vec3 vPos;
flat in vec4 vFx;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  float r=length(vUV), t=vFx.z;
  float halo=1.-smoothstep(.0,1.,r);
  float core=1.-smoothstep(.04,.36,r);
  vec3 color=mix(vec3(.32,.17,.74),vec3(.66,.83,.98),core);
  float a=(halo*.65+core*.38)*vFx.x;
  if(t==2.) {
    color=mix(vec3(.095,.070,.158),vec3(.51,.34,.67),halo*.58);
    a=halo*halo*vFx.x;
  } else if(t==3.) {
    a=(halo*.45+core*.65)*vFx.x;
    color=mix(vec3(.46,.28,.94),vec3(.89,.93,1.),core);
  } else if(t==4.) {
    float edge=1.-smoothstep(.028,.18,abs(r-.66));
    a=(edge*.67+halo*.25)*vFx.x;
  } else if(t==5.) {
    float edge=1.-smoothstep(.024,.13,abs(r-.68));
    float cross=pow(max(0.,cos(atan(vUV.y,vUV.x)*4.)),10.)*halo;
    a=(edge*.85+cross*.78+core*.95)*vFx.x;
    color=mix(vec3(.51,.27,.97),vec3(.73,1.,1.),max(core,cross));
  }
  if(t==6.) {
    float angle=atan(vUV.y,vUV.x);
    float spikes=pow(.5+.5*cos(angle*7.+vFx.y),9.)*halo;
    color=mix(vec3(.68,.35,.19),vec3(1.,.91,.62),core);
    a=(spikes*.9+core*.82)*vFx.x;
  } else if(t==7.) {
    float angle=atan(vUV.y,vUV.x);
    float ribs=smoothstep(.62,.98,.5+.5*cos(angle*5.+r*8.+vFx.y));
    color=mix(vec3(.21,.09,.43),vec3(.81,.94,1.),core+ribs*.18);
    a=(halo*.67+core*.47+ribs*halo*.42)*vFx.x;
  } else if(t==8.) {
    color=mix(vec3(.08,.037,.13),vec3(.25,.14,.43),halo*.39);
    a=halo*halo*vFx.x;
  }
  if(t==9. || t==10. || t==11.) {
    vec3 tint=t==9. ? vec3(.89,.14,.048) : t==10. ? vec3(.25,.075,.59) : vec3(.06,.24,.34);
    vec3 light=t==9. ? vec3(1.,.82,.43) : vec3(.54,.95,1.);
    float flare=1.-smoothstep(.05,.54,r);
    color=mix(tint,light,core);
    a=(halo*halo*.71+flare*.41+core*.38)*vFx.x;
  }
  if(a<.006) discard;
  outColor=vec4(color,a*(1.-fogAmount(vPos)*.75));
}`;

// Minimal depth-only shadow pass shaders (zero color/discard overhead).
export const rainVS = `
layout(location=0) in vec2 aCorner;
layout(location=1) in vec4 iDrop; // rx, ry, rz, kind (0..1 near, >1 far)
uniform mat4 uVP;
uniform vec3 uEye, uRight;
uniform vec4 uWind;          // dirX, dirZ, strength, time
uniform vec4 uWeatherParams; // wetness, rainIntensity, storminess, exposure
uniform float uTime;
out vec2 vUV;
out float vAlpha;
flat out float vIsFar;
${groundGLSL}
void main() {
  float rain = uWeatherParams.y;
  bool isFar = iDrop.w >= 1.0;
  float fracIdx = isFar ? (iDrop.w - 1.0) : iDrop.w;
  if (rain < 0.01 || fracIdx > rain) { gl_Position = vec4(2.,2.,2.,1.); return; }
  float windSpd = uWind.z;
  vec3 pos;
  float width, height, alpha;
  if (!isFar) {
    float spanXZ = 34.0, spanY = 18.0;
    float fallSpd = 21.0 + windSpd * 3.5;
    float tOff = uTime * fallSpd;
    vec2 drift = uWind.xy * (uTime * windSpd * 4.2);
    pos.x = mod(iDrop.x + drift.x - uEye.x + spanXZ * 0.5, spanXZ) - spanXZ * 0.5 + uEye.x;
    pos.z = mod(iDrop.z + drift.y - uEye.z + spanXZ * 0.5, spanXZ) - spanXZ * 0.5 + uEye.z;
    pos.y = mod(iDrop.y - tOff - (uEye.y - 5.0), spanY) + (uEye.y - 5.0);
    float d = length(pos - uEye);
    if (d < 1.4 || d > 18.0) { gl_Position = vec4(2.,2.,2.,1.); return; }
    float floorY = max(groundAt(pos.xz), RIVER_WATER_Y);
    if (pos.y < floorY - 0.1) { gl_Position = vec4(2.,2.,2.,1.); return; }
    width = 0.007 + rain * 0.004;
    height = 0.42 + windSpd * 0.18 + rain * 0.16;
    alpha = smoothstep(1.4, 3.6, d) * (1.0 - smoothstep(12.5, 18.0, d)) * (0.18 + 0.18 * rain);
  } else {
    float spanXZ = 88.0;
    float driftX = uWind.x * uTime * (1.8 + windSpd * 2.2);
    float driftZ = uWind.y * uTime * (1.8 + windSpd * 2.2);
    pos.x = mod(iDrop.x + driftX - uEye.x + spanXZ * 0.5, spanXZ) - spanXZ * 0.5 + uEye.x;
    pos.z = mod(iDrop.z + driftZ - uEye.z + spanXZ * 0.5, spanXZ) - spanXZ * 0.5 + uEye.z;
    float floorY = max(uEye.y - 2.0, RIVER_WATER_Y);
    pos.y = floorY + 2.0 + iDrop.y * 0.20;
    float d = length(pos.xz - uEye.xz);
    if (d < 22.0 || d > 48.0) { gl_Position = vec4(2.,2.,2.,1.); return; }
    width = 2.0;
    height = 3.4;
    alpha = smoothstep(22.0, 29.0, d) * (1.0 - smoothstep(37.0, 48.0, d)) * (0.042 + 0.050 * rain);
  }
  vec3 fallDir = normalize(vec3(uWind.x * windSpd * 0.24, -1.0, uWind.y * windSpd * 0.24));
  vec3 side = isFar ? uRight : normalize(cross(uEye - pos, fallDir));
  vec3 world = pos + side * (aCorner.x * width) + fallDir * (aCorner.y * height);
  vUV = aCorner;
  vAlpha = alpha;
  vIsFar = isFar ? 1.0 : 0.0;
  gl_Position = uVP * vec4(world, 1.0);
}`;
export const rainFS = `
in vec2 vUV;
in float vAlpha;
flat in float vIsFar;
uniform vec4 uLightning;
uniform vec3 uFogColor;
uniform vec4 uWeatherParams;
out vec4 outColor;
void main() {
  float a;
  if (vIsFar > 0.5) {
    float edge = (1.0 - abs(vUV.x)) * (1.0 - abs(vUV.y));
    float streak = 0.65 + 0.35 * sin(vUV.x * 19.0 + vUV.y * 4.0);
    a = smoothstep(0.0, 0.75, edge) * streak * vAlpha;
  } else {
    float core = 1.0 - smoothstep(0.0, 0.92, abs(vUV.x));
    float taper = 1.0 - smoothstep(0.2, 1.0, abs(vUV.y));
    a = core * taper * vAlpha;
  }
  if (a < 0.004) discard;
  vec3 col = sqrt(clamp(uFogColor * 1.8 + vec3(0.16, 0.20, 0.26), 0.0, 1.0));
  col += vec3(0.45, 0.55, 0.82) * (uLightning.w * 0.55);
  outColor = vec4(col, a);
}`;
