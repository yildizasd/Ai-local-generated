// @ts-check
import { createProgram } from '../gl.js';
import { buildAtmosphereGLSL } from './common.js';
import {
  iblBakeVS, buildIblSkyBakeFS, buildIblPrefilterFS, skyVS, buildSkyFS,
  terrainVS, buildTerrainFS, envVS, buildEnvOpaqueFS, buildEnvCutoutFS,
  bridgeVS, debrisVS, buildDebrisFS, waterVS, buildWaterFS,
  shadowEmptyFS, terrainShadowVS, envShadowVS, bridgeShadowVS, debrisShadowVS,
} from './world.js';
import {
  actorVS, buildActorFS, actorShadowVS, bossBarVS, bossBarFS,
} from './actors.js';
import {
  gpuPartVS, gpuPartFS, groundVS, buildGroundFS, billboardVS,
  buildPortalFS, buildSpriteFS, rainVS, rainFS,
} from './fx.js';

/** @param {WebGL2RenderingContext} gl @param {boolean} iblUseRgbM */
export function createPrograms(gl, iblUseRgbM) {
  const makeProgram = createProgram.bind(null, gl);
  const atmosphereGLSL = buildAtmosphereGLSL(iblUseRgbM);
  const weatherUniforms = ['uSunDir','uSunColor','uSkyZenith','uSkyHorizon','uSkyHorizonSun','uSkyMie','uSkyGround','uSkyCloud','uFogColor','uFogSunColor','uFogDensity','uWeatherParams','uGamma','uWind','uLightning','uIblParams','uIblA','uIblB','uShadowMap','uShadowVP','uShadowTexel'];
  return {
    iblSkyBake:makeProgram('IBL Sky Bake',iblBakeVS,buildIblSkyBakeFS(iblUseRgbM, atmosphereGLSL),weatherUniforms),
    iblPrefilter:makeProgram('IBL Prefilter',iblBakeVS,buildIblPrefilterFS(iblUseRgbM),['uSrcTex','uSrcLevel','uSpread']),
    sky:makeProgram('Langit',skyVS,buildSkyFS(atmosphereGLSL),['uForward','uRight','uUp','uSpread',...weatherUniforms]),
    terrain:makeProgram('Medan',terrainVS,buildTerrainFS(atmosphereGLSL),['uVP','uEye','uOrigin','uClipCenter','uMode','uFarDelta','uDeltaBounds','uDeltaOrigin','uBridgeMask','uGroundGrass','uGroundRock','uGroundNormal','uWaterFlow','uWaterOrigin',...weatherUniforms]),
    envOpaque:makeProgram('Hutan & Reruntuhan Opaque',envVS,buildEnvOpaqueFS(atmosphereGLSL),['uVP','uEye','uTime','uOrigin','uIsBridge','uBridgeMask','uBridgeJiggle','uStoneAlbedo','uStoneNormal','uBarkAlbedo','uBarkNormal','uLeafAlbedo',...weatherUniforms]),
    envCutout:makeProgram('Semak Cutout',envVS,buildEnvCutoutFS(atmosphereGLSL),['uVP','uEye','uTime','uOrigin','uIsBridge','uBridgeMask','uBridgeJiggle','uLeafAlbedo',...weatherUniforms]),
    bridge:makeProgram('Jembatan Modular',bridgeVS,buildEnvOpaqueFS(atmosphereGLSL),['uVP','uEye','uTime','uOrigin','uBridgeMask','uBridgeJiggle','uStoneAlbedo','uStoneNormal','uBarkAlbedo','uBarkNormal','uLeafAlbedo',...weatherUniforms]),
    debris:makeProgram('Puing 3D',debrisVS,buildDebrisFS(atmosphereGLSL),['uVP','uEye','uStoneAlbedo','uStoneNormal','uBarkAlbedo','uBarkNormal',...weatherUniforms]),
    water:makeProgram('Sungai Dinamis',waterVS,buildWaterFS(atmosphereGLSL),['uVP','uEye','uTime','uOrigin','uWaterOrigin','uFarDelta','uDeltaBounds','uDeltaOrigin','uBridgeMask','uWaterFlow','uWaterNormal','uPiers',...weatherUniforms]),
    gpuPart:makeProgram('GPU Particles',gpuPartVS,gpuPartFS,['uVP','uEye','uTime','uOrigin','uRight','uUp','uWind']),
    actor:makeProgram('Karakter',actorVS,buildActorFS(atmosphereGLSL),['uVP','uEye','uHeroArm','uHeroJoints','uFirstPerson',...weatherUniforms]),
    ground:makeProgram('Efek permukaan',groundVS,buildGroundFS(atmosphereGLSL),['uVP','uEye','uTime','uOrigin','uFarDelta','uDeltaBounds','uDeltaOrigin','uBridgeMask',...weatherUniforms]),
    portal:makeProgram('Portal',billboardVS,buildPortalFS(atmosphereGLSL),['uVP','uEye','uTime',...weatherUniforms]),
    sprite:makeProgram('Partikel',billboardVS,buildSpriteFS(atmosphereGLSL),['uVP','uEye','uRight','uUp',...weatherUniforms]),
    health:makeProgram('HP Bos',bossBarVS,bossBarFS,['uVP','uRight','uUp']),
    terrainShadow:makeProgram('Shadow Medan',terrainShadowVS,shadowEmptyFS,['uShadowVP','uOrigin','uClipCenter','uMode','uFarDelta','uDeltaBounds','uDeltaOrigin','uBridgeMask']),
    envShadow:makeProgram('Shadow Env',envShadowVS,shadowEmptyFS,['uShadowVP','uTime','uWind']),
    bridgeShadow:makeProgram('Shadow Jembatan',bridgeShadowVS,shadowEmptyFS,['uShadowVP','uOrigin','uBridgeMask']),
    debrisShadow:makeProgram('Shadow Puing',debrisShadowVS,shadowEmptyFS,['uShadowVP']),
    actorShadow:makeProgram('Shadow Karakter',actorShadowVS,shadowEmptyFS,['uShadowVP','uHeroArm','uHeroJoints','uFirstPerson']),
    rain:makeProgram('Hujan GPU',rainVS,rainFS,['uVP','uEye','uRight','uWind','uWeatherParams','uTime','uOrigin','uFarDelta','uDeltaBounds','uDeltaOrigin','uBridgeMask','uLightning','uFogColor'])
  };
}

/** @typedef {ReturnType<typeof createPrograms>} ScenePrograms */
