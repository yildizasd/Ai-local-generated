// @ts-check
import {
  ARCHER, ARISE_GESTURE, ATTACK, BODY_CENTER, BODY_WIDTH, BOLT_RECOVER, BOLT_RELEASE, BRUTE, CORPSE,
  CORPSE_LIFE, DEAD, DEBRIS_CAP, DELTA_CELL, GOBLIN, GOLEM, IDLE, LEAP, MAGE, OGRE, ORC, RISE_TIME,
  RISEN, RISING, SKELETON, SLAM, STOMP, TAIL_SWIPE, TILE_SIZE, WING_BUFFET, WYVERN, isBoss, isRanged,
} from '../config/constants.js';
import { clamp, distance2, smoothstep } from '../core/math.js';
import { camera, deltaState, player, playerMotion, simulation, staff, worldOrigin } from '../core/state.js';
import { weather } from '../core/weather.js';
import { LEAP_WINDUP, SKILL_CONTACT } from '../sim/combat.js';
import {
  WYV_DIVE_TELEGRAPH, WYV_DIVING, WYV_GROUND, active, aimX, aimZ, animTimer, barHp,
  bedX, bedZ, kind, phase, pitch, roll, skill, species, state, strike, support, timer as agentTimer,
  tumble, unitPool, vx, vz, wyvBank, wyvPhase, wyvPitch, wyvWingPhase, x, y, yaw, z,
} from '../sim/units.js';
import {
  debrisAge, debrisLife, debrisMaterial, debrisPitch, debrisRoll, debrisSX, debrisSY, debrisSZ,
  debrisX, debrisY, debrisYaw, debrisZ,
} from '../world/debris.js';
import {
  PIER_POSITIONS, PROP_BUSH, PROP_OAK, PROP_STUMP, PROP_TREE_LOD, P_DESTROYED, P_FALLING, P_STUMP,
  bridgeMask, bridgeSegJiggle, propFallAngle, propFallDirX, propFallDirZ, propHitJiggle, propScaleXZ,
  propScaleY, propSeed, propState, propStats, propType, propX, propY, propYaw, propZ,
} from '../world/props.js';
import { sampleTerrainHeightAndNormal } from '../world/terrain.js';
import { waterState } from '../world/water.js';
import { createFx, prepareFx, pushSkillTelegraph, pushWyvernTelegraph } from './fx.js';
import { createGpuTimer } from './gpuTimer.js';
import { createIbl, probeIblFormat } from './ibl.js';
import {
  INSTANCE_FLOATS, OPAQUE_PROP_ORDER, createInstanceMeshes, createTerrainMeshes, pushEnvInstance, pushInstance,
} from './meshes.js';
import { createPrograms } from './shaders/programs.js';
import { SHADOW_EXTENT, createShadow } from './shadow.js';
import { bindSceneSamplers, createTerrainTextures, initPbrTextures } from './textures.js';
import { uploadWeatherUniforms } from './weatherUniforms.js';

/** @typedef {import('../config/weather.js').QualityPreset} QualityPreset */
/** @typedef {import('./gpuTimer.js').GpuSample} GpuSample */
/** @typedef {import('./meshes.js').InstanceBatch} InstanceBatch */
/** @typedef {import('./meshes.js').CustomBatch} CustomBatch */
/** @typedef {ReturnType<typeof import('./gl.js').createProgram>} ProgramEntry */

const envUploadOrder = [...OPAQUE_PROP_ORDER, PROP_BUSH, PROP_TREE_LOD];
const verticalSpread = Math.tan(58 * Math.PI / 360);

/**
 * @param {HTMLCanvasElement} canvas
 * @param {QualityPreset} quality
 * @param {ReadonlyArray<readonly [number, number, number]>} ruinPoints
 */
export function createRenderer(canvas, quality, ruinPoints) {
  const context = canvas.getContext('webgl2', { alpha: false, antialias: false, depth: true, powerPreference: 'high-performance' });
  if (!context) throw new Error('WebGL2 tidak tersedia di browser ini.');
  const gl = context;

  const iblFormat = probeIblFormat(gl);
  initPbrTextures(gl);
  const programs = createPrograms(gl, iblFormat.useRgbM);
  const geometry = createTerrainMeshes(gl);
  const terrainTextures = createTerrainTextures(gl);
  const ibl = createIbl(gl, canvas, iblFormat.useRgbM, programs.iblSkyBake, programs.iblPrefilter);
  const shadow = createShadow(gl, canvas, quality.shadowSize);
  bindSceneSamplers(gl, programs);
  gl.useProgram(programs.water.program);
  gl.uniform2fv(programs.water.locations.uPiers, new Float32Array(PIER_POSITIONS.flat()));
  ibl.bakeIblSlot('A', weather.active);

  const meshes = createInstanceMeshes(gl);
  const { batches, envBatches, debrisBatch, bridgeMesh, riverMesh } = meshes;
  const dynamicBatches = Object.values(batches);
  const commonActors = [
    batches.wolf, batches.goblin, batches.skeleton, batches.player, batches.ogre,
    batches.golem, batches.orc, batches.brute, batches.wyvern, batches.archer, batches.mage,
  ];
  const opaqueActors = [...commonActors, batches.arrow, batches.rock];
  const shadowActors = [...commonActors, batches.rock];
  const fx = createFx(gl, ruinPoints);
  const timer = createGpuTimer(gl);
  gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
  gl.clearDepth(1);

  const vp = new Float32Array(16), frustumPlanes = new Float32Array(24);
  let renderEyeX = 0, renderEyeY = 0, renderEyeZ = 0;
  let viewWidth = 0, viewHeight = 0, dpr = 1, horizontalSpread = verticalSpread;
  let culledCount = 0, drawCalls = 0, shadowDrawCalls = 0;

  /** @param {QualityPreset} quality */
  function resize(quality) {
    const width = canvas.clientWidth, height = canvas.clientHeight;
    const nativeDpr = window.devicePixelRatio || 1;
    const nextDpr = quality.fixedDpr ? quality.dpr : Math.min(quality.dpr, nativeDpr);
    if (shadow.size !== quality.shadowSize) shadow.setupShadowResources(quality.shadowSize);
    if (width === viewWidth && height === viewHeight && dpr === nextDpr) return false;
    viewWidth = width;
    viewHeight = height;
    dpr = nextDpr;
    canvas.width = Math.max(1, Math.round(width * dpr));
    canvas.height = Math.max(1, Math.round(height * dpr));
    horizontalSpread = verticalSpread * canvas.width / canvas.height;
    gl.viewport(0, 0, canvas.width, canvas.height);
    return true;
  }

  /**
   * @param {number} i
   * @param {number} a
   * @param {number} b
   * @param {number} c
   * @param {number} d
   */
  function setFrustumPlane(i, a, b, c, d) {
    const inv = 1 / (Math.hypot(a, b, c) || 1);
    const o = i * 4;
    frustumPlanes[o] = a * inv; frustumPlanes[o+1] = b * inv;
    frustumPlanes[o+2] = c * inv; frustumPlanes[o+3] = d * inv;
  }
  /** @param {Float32Array} m */
  function extractFrustum(m) {
    setFrustumPlane(0, m[3]+m[0], m[7]+m[4], m[11]+m[8],  m[15]+m[12]); // left
    setFrustumPlane(1, m[3]-m[0], m[7]-m[4], m[11]-m[8],  m[15]-m[12]); // right
    setFrustumPlane(2, m[3]+m[1], m[7]+m[5], m[11]+m[9],  m[15]+m[13]); // bottom
    setFrustumPlane(3, m[3]-m[1], m[7]-m[5], m[11]-m[9],  m[15]-m[13]); // top
    setFrustumPlane(4, m[3]+m[2], m[7]+m[6], m[11]+m[10], m[15]+m[14]); // near
    setFrustumPlane(5, m[3]-m[2], m[7]-m[6], m[11]-m[10], m[15]-m[14]); // far
  }
  function updateViewProjection() {
    const near=.085, far=460, depth=(far+near)/(far-near);
    const sx=1/horizontalSpread, sy=1/verticalSpread;
    const rx=camera.rx, rz=camera.rz, ux=camera.ux, uy=camera.uy, uz=camera.uz;
    const fx=camera.fx, fy=camera.fy, fz=camera.fz;
    const px=renderEyeX=camera.x+rx*playerMotion.cameraShake*Math.sin(simulation.time*61)*.37;
    const py=renderEyeY=camera.y+playerMotion.cameraShake*Math.sin(simulation.time*73)*.46;
    const pz=renderEyeZ=camera.z+rz*playerMotion.cameraShake*Math.sin(simulation.time*61)*.37;
    const forwardEye=fx*px+fy*py+fz*pz;
    vp[0]=rx*sx; vp[1]=ux*sy; vp[2]=fx*depth; vp[3]=fx;
    vp[4]=0;     vp[5]=uy*sy; vp[6]=fy*depth; vp[7]=fy;
    vp[8]=rz*sx; vp[9]=uz*sy; vp[10]=fz*depth; vp[11]=fz;
    vp[12]=-(rx*px+rz*pz)*sx; vp[13]=-(ux*px+uy*py+uz*pz)*sy;
    vp[14]=-forwardEye*depth-2*far*near/(far-near); vp[15]=-forwardEye;
    extractFrustum(vp);
  }
  /**
   * @param {number} px
   * @param {number} py
   * @param {number} pz
   * @param {number} radius
   */
  function visible(px,py,pz,radius) {
    for (let i=0; i<6; i++) {
      const o=i*4;
      if (frustumPlanes[o]*px + frustumPlanes[o+1]*py + frustumPlanes[o+2]*pz + frustumPlanes[o+3] < -radius) {
        culledCount++;
        return false;
      }
    }
    return true;
  }

  /** @param {boolean} paused */
  function prepareInstances(paused) {
    const {player:hero,wolf,goblin,skeleton,ogre,golem,orc,brute,wyvern,archer,mage,ground,sprite,ring,health}=batches;
    for (const batch of dynamicBatches) batch.count=0;
    for (const eb of envBatches) eb.count=0;
    debrisBatch.count=0;
    culledCount=0;
    // Frustum-culled destructible & streamed environment props into dynamic instanced batches.
    const wantShadow = weather.active.shadowStrength >= 0.06;
    const shCX = shadow.snappedCenter.x - worldOrigin.originX, shCZ = shadow.snappedCenter.z - worldOrigin.originZ;
    const shHalf = SHADOW_EXTENT + 4.0;
    const blobDamp = wantShadow ? (1.0 - weather.active.shadowStrength * 0.72) : 1.0;
    for (let i=0; i<propStats.count; i++) {
      const t=propType[i];
      if (t===255) continue;
      const st=propState[i];
      if (st===P_DESTROYED) continue;
      const px=propX[i], py=propY[i], pz=propZ[i], sXZ=propScaleXZ[i], sY=propScaleY[i];
      const dist2=distance2(px-camera.x, pz-camera.z);
      if (dist2>170*170) { culledCount++; continue; }
      const inCam=visible(px, py + (t<=PROP_OAK ? 5*sY : 2*sY), pz, t<=PROP_OAK ? 6.5*sXZ : 3.5*sXZ);
      const inShBox=wantShadow && t!==PROP_BUSH && Math.abs(px-shCX)<shHalf && Math.abs(pz-shCZ)<shHalf;
      if (!inCam && !inShBox) continue;
      if (st===P_STUMP) {
        pushEnvInstance(envBatches[PROP_STUMP], px, py, pz, sXZ, propYaw[i], sXZ, propSeed[i], 0, 1, 0, 0, 0);
      } else if (st===P_FALLING) {
        pushEnvInstance(envBatches[PROP_STUMP], px, py, pz, sXZ, propYaw[i], sXZ, propSeed[i], 0, 1, 0, 0, 0);
        pushEnvInstance(envBatches[t], px, py, pz, sXZ, propYaw[i], sY, propSeed[i], t===PROP_OAK ? 1 : 0,
          propFallDirX[i], propFallDirZ[i], propFallAngle[i], propHitJiggle[i]);
      } else if (t<=PROP_OAK && dist2>82*82) {
        pushEnvInstance(envBatches[PROP_TREE_LOD], px, py, pz, sXZ, propYaw[i], sY, propSeed[i], t===PROP_OAK ? 1 : 0,
          1, 0, 0, 0);
      } else {
        pushEnvInstance(envBatches[t], px, py, pz, sXZ, propYaw[i], sY, propSeed[i], t===PROP_OAK ? 1 : 0,
          1, 0, 0, propHitJiggle[i]);
      }
    }
    pushInstance(hero,player.x,player.y,player.z,player.yaw,player.phase,player.speed,IDLE,0,5);
    const spellAge=BOLT_RECOVER-staff.boltTime-BOLT_RELEASE;
    const flash=staff.boltTime && spellAge>=0 ? 1-smoothstep(0,.115,spellAge) : 0;
    const ariseAge=ARISE_GESTURE-staff.ariseTime;
    const pulse=staff.ariseTime ? smoothstep(0,.10,ariseAge)*(1-smoothstep(.20,.45,ariseAge)) : 0;
    pushInstance(sprite,staff.x,staff.y,staff.z,0,.205+pulse*.12,.22+pulse*.13,.52+pulse*.42,0,3);
    if (flash>0 || pulse>0) {
      const glow=Math.max(flash,pulse*.77), radius=.34+(1-glow)*.29;
      pushInstance(sprite,staff.x,staff.y,staff.z,0,radius,radius,glow,0,5);
    }
    if (camera.mode !== 1) {
      const air=player.y-sampleTerrainHeightAndNormal(player.x,player.z);
      pushInstance(ground,player.x,.024,player.z,player.yaw,.69+air*.1,.56+air*.08,(.36/(1+air*.7))*blobDamp,0,0);
    }
    for (let i=0; i<unitPool.activeCount; i++) {
      const id=active[i], type=kind[id], px=x[id], pz=z[id], py=y[id], creature=species[id], heading=yaw[id];
      const ogreUnit=creature===OGRE, goblinUnit=creature===GOBLIN, skeletonUnit=creature===SKELETON;
      const orcUnit=creature===ORC, bruteUnit=creature===BRUTE, wyvernUnit=creature===WYVERN, rangedUnit=isRanged(creature);
      const boss=isBoss(creature), golemUnit=creature===GOLEM;
      const thrown=state[id]===ATTACK && skill[id]===LEAP && animTimer[id]>=LEAP_WINDUP && !strike[id];
      const inView=visible(px,py+(wyvernUnit ? 2.1 : boss ? 2.45 : orcUnit ? 1.2 : 1.0),pz,wyvernUnit ? 9.5 : boss ? 6.7 : orcUnit ? 3.1 : 2.5);
      const inShadowCast=wantShadow && (wyvernUnit || boss) && Math.abs(px-shCX)<shHalf && Math.abs(pz-shCZ)<shHalf;
      if (!inView && !inShadowCast && !(boss && (state[id]===ATTACK || (wyvernUnit && (wyvPhase[id]===WYV_DIVE_TELEGRAPH || wyvPhase[id]===WYV_DIVING))))) continue;
      const stateValue=state[id], rising=stateValue===RISING, risen=type===RISEN;
      const physical=Boolean(tumble[id] || type===CORPSE || rising);
      const animation=type===CORPSE ? agentTimer[id] : animTimer[id];
      let gait=physical ? 0 : clamp(Math.hypot(vx[id],vz[id])*(boss ? .51 : .25),0,1);
      let bodyRoll=roll[id], bodyLift=support[id];
      if (rising) {
        bodyRoll=(id%2 ? 1 : -1)*Math.PI*.5*(1-smoothstep(0,RISE_TIME,animation));
        bodyLift=Math.cos(bodyRoll)*BODY_CENTER[creature]+Math.abs(Math.sin(bodyRoll))*BODY_WIDTH[creature];
      }
      if (wyvernUnit && type!==CORPSE && (wyvPhase[id]===WYV_DIVE_TELEGRAPH || wyvPhase[id]===WYV_DIVING)) {
        pushWyvernTelegraph(batches, visible, id, px, py, pz, risen);
      }
      if ((boss || (orcUnit && skill[id]===STOMP)) && stateValue===ATTACK && (!wyvernUnit || skill[id]===WING_BUFFET || skill[id]===TAIL_SWIPE)) {
        const action=skill[id], contact=action===LEAP ? LEAP_WINDUP : SKILL_CONTACT[action];
        gait=action===SLAM ? sampleTerrainHeightAndNormal(aimX[id],aimZ[id])-py : 0;
        pushSkillTelegraph(ring, visible, id, px, pz, heading, animation, risen, action, contact);
      }
      if (!inView && !inShadowCast) continue;
      const batch=wyvernUnit ? wyvern : golemUnit ? golem : bruteUnit ? brute : ogreUnit ? ogre : orcUnit ? orc :
        creature===ARCHER ? archer : creature===MAGE ? mage :
        skeletonUnit ? skeleton : goblinUnit ? goblin : wolf;
      const style=type+(wyvernUnit ? 33 : golemUnit ? 14 : bruteUnit ? 30 : orcUnit ? 27 :
        creature===ARCHER ? 17 : creature===MAGE ? 20 : ogreUnit ? 8 : goblinUnit ? 5 : 0);
      const drawState=physical && !rising ? (type===CORPSE ? DEAD : IDLE) : stateValue;
      const drawAnim0=wyvernUnit ? wyvWingPhase[id] : phase[id];
      const drawS1=wyvernUnit && !physical ? wyvPitch[id] : pitch[id];
      const drawS2=wyvernUnit && !physical ? wyvBank[id] : bodyRoll;
      const drawAction=wyvernUnit ? (stateValue===ATTACK ? skill[id] : wyvPhase[id]) : skill[id];
      pushInstance(batch,px,py,pz,heading,drawAnim0,gait,drawState,animation,style,
        drawS1,drawS2,bodyLift,bedX[id],bedZ[id],Number(physical),drawAction);
      if (boss && type!==CORPSE) {
        pushInstance(health,px,py,pz,heading,drawAnim0,gait,drawState,animation,style,
          drawS1,drawS2,bodyLift,bedX[id],bedZ[id],Number(physical),(wyvernUnit ? 0 : skill[id])+Math.min(.998,barHp[id])*.5);
      }
      const shadowWidth=boss ? (wyvernUnit ? 3.9 : bruteUnit ? 2.72 : golemUnit ? 2.58 : risen ? 2.47 : 1.86) :
        orcUnit ? (risen ? 1.38 : .92) : skeletonUnit ? .61 : goblinUnit || rangedUnit ? (risen ? 1.20 : .65) : risen ? 1.53 : .75;
      const shadowDepth=boss ? (wyvernUnit ? 3.4 : bruteUnit ? 2.68 : risen ? 2.59 : 1.65) : orcUnit ? (risen ? 1.38 : .92) : skeletonUnit ? .56 :
        goblinUnit || rangedUnit ? (risen ? 1.33 : .69) : risen ? 1.72 : 1.16;
      const air=physical || thrown || (wyvernUnit && wyvPhase[id]!==WYV_GROUND) ? Math.max(0,py-sampleTerrainHeightAndNormal(px,pz)) : 0;
      pushInstance(ground,px,risen ? .043 : .034,pz,heading,shadowWidth/(1+air*.04),shadowDepth/(1+air*.04),(risen ? .56 : .38*blobDamp)/(1+air*(wyvernUnit ? .10 : .64)),0,risen ? 1 : 0);
      if (type===CORPSE && agentTimer[id]>.20) {
        const pulse=Math.sin(simulation.time*4.5+id)*.5+.5, size=boss ? 1.5 : 1;
        pushInstance(sprite,px+.12*Math.sin(id),py+bodyLift+.27+pulse*.20,pz+.12*Math.cos(id),
          0,(.16+pulse*.07)*size,(.23+pulse*.06)*size,(.76+pulse*.22)*Math.min(1,(CORPSE_LIFE-agentTimer[id])*.8),0,1);
      } else if (risen) {
        if (distance2(px-camera.x, pz-camera.z) < 85*85) {
          for (let j=0; j<(boss ? 4 : 2); j++) {
            const life=(simulation.time*.67+id*.662+j*.51)%1, orbit=simulation.time*2.5+id*.77+j*2.9;
            const radius=(.64+life*.48)*(boss ? 1.85 : 1), size=(.17+life*.14)*(boss ? 3.2 : 1);
            pushInstance(sprite,px+Math.cos(orbit)*radius,py-air+.13+life*(boss ? .80 : 1.12),pz+Math.sin(orbit)*radius,
              0,size,size*(boss ? 1.08 : 1.8),Math.sin(life*Math.PI)*(boss ? .95 : .75),0,boss ? 8 : 2);
          }
        }
      }
    }
    for (let i=0; i<DEBRIS_CAP; i++) {
      if (!debrisLife[i]) continue;
      const px=debrisX[i], py=debrisY[i], pz=debrisZ[i];
      if (!visible(px, py, pz, 1.5)) continue;
      const fade=smoothstep(0, 0.75, debrisLife[i]-debrisAge[i]);
      const idx=debrisBatch.count*debrisBatch.stride;
      if (idx+debrisBatch.stride>debrisBatch.data.length) break;
      debrisBatch.count++;
      const d=debrisBatch.data;
      d[idx]=px; d[idx+1]=py; d[idx+2]=pz; d[idx+3]=debrisMaterial[i];
      d[idx+4]=debrisSX[i]; d[idx+5]=debrisSY[i]; d[idx+6]=debrisSZ[i]; d[idx+7]=fade;
      d[idx+8]=debrisPitch[i]; d[idx+9]=debrisYaw[i]; d[idx+10]=debrisRoll[i]; d[idx+11]=0;
    }
    prepareFx(batches, visible, paused);
  }

  /** @param {ProgramEntry} entry */
  function useProgram(entry) {
    const u=entry.locations;
    gl.useProgram(entry.program);
    if (u.uVP) gl.uniformMatrix4fv(u.uVP,false,vp);
    if (u.uEye) gl.uniform3f(u.uEye,renderEyeX,renderEyeY,renderEyeZ);
    if (u.uOrigin) gl.uniform2f(u.uOrigin,worldOrigin.originX,worldOrigin.originZ);
    if (u.uClipCenter) gl.uniform2f(u.uClipCenter,geometry.clipCenterX,geometry.clipCenterZ);
    if (u.uWaterOrigin) gl.uniform2f(u.uWaterOrigin,waterState.winX-worldOrigin.originX,waterState.winZ-worldOrigin.originZ);
    if (u.uBridgeMask) gl.uniform1fv(u.uBridgeMask,bridgeMask);
    if (u.uBridgeJiggle) gl.uniform1fv(u.uBridgeJiggle,bridgeSegJiggle);
    if (u.uFarDelta) {
      const dOX = deltaState.deltaWinTX * TILE_SIZE - worldOrigin.originX;
      const dOZ = deltaState.deltaWinTZ * TILE_SIZE - worldOrigin.originZ;
      if (u.uDeltaOrigin) gl.uniform2f(u.uDeltaOrigin, dOX, dOZ);
      if (deltaState.deltaMaxX >= 0) {
        gl.uniform4f(u.uDeltaBounds, dOX + (deltaState.deltaMinX-1)*DELTA_CELL, dOZ + (deltaState.deltaMinZ-1)*DELTA_CELL,
          dOX + (deltaState.deltaMaxX+1)*DELTA_CELL, dOZ + (deltaState.deltaMaxZ+1)*DELTA_CELL);
      } else {
        gl.uniform4f(u.uDeltaBounds, 1e9, 1e9, -1e9, -1e9);
      }
    }
    if (u.uTime) gl.uniform1f(u.uTime,simulation.time);
    if (u.uForward) gl.uniform3f(u.uForward,camera.fx,camera.fy,camera.fz);
    if (u.uRight) gl.uniform3f(u.uRight,camera.rx,0,camera.rz);
    if (u.uUp) gl.uniform3f(u.uUp,camera.ux,camera.uy,camera.uz);
    if (u.uSpread) gl.uniform2f(u.uSpread,horizontalSpread,verticalSpread);
    uploadWeatherUniforms(gl, u, weather.active, shadow);
  }
  /** @param {InstanceBatch} batch */
  function uploadBatch(batch) {
    if (!batch.count) return;
    gl.bindBuffer(gl.ARRAY_BUFFER,batch.buffer);
    gl.bufferSubData(gl.ARRAY_BUFFER,0,batch.data,0,batch.count*INSTANCE_FLOATS);
  }
  /** @param {CustomBatch} batch */
  function uploadCustomBatch(batch) {
    if (!batch.count) return;
    gl.bindBuffer(gl.ARRAY_BUFFER,batch.buffer);
    gl.bufferSubData(gl.ARRAY_BUFFER,0,batch.data,0,batch.count*batch.stride);
  }
  /** @param {InstanceBatch} batch */
  function drawBatch(batch) {
    if (!batch.count) return;
    gl.bindVertexArray(batch.vao);
    gl.drawArraysInstanced(gl.TRIANGLES,0,batch.length,batch.count);
    drawCalls++;
  }

  /** @param {GpuSample | null} sample */
  function render(sample) {
    timer.pollGpuTimer();
    const query = timer.beginGpuTimer(sample);
    // Upload instanced env & debris buffers once so shadow and main passes share them without double upload.
    for (const idx of envUploadOrder) {
      const em = envBatches[idx];
      if (em && em.count) uploadCustomBatch(em);
    }
    if (debrisBatch && debrisBatch.count) uploadCustomBatch(debrisBatch);

    shadowDrawCalls = shadow.drawShadowPass(programs, geometry, meshes, shadowActors, useProgram);
    drawCalls = shadowDrawCalls;

    // Front-to-back opaque pass maximizes Early-Z rejection on Intel Iris Xe!
    gl.depthMask(true);
    gl.enable(gl.DEPTH_TEST);
    gl.depthFunc(gl.LESS);
    gl.clear(gl.DEPTH_BUFFER_BIT);
    // 1. Opaque near terrain (fine crater tiles + Ring 0 + outer clipmap rings)
    useProgram(programs.terrain);
    if (geometry.detail.count) {
      gl.uniform1i(programs.terrain.locations.uMode, 1);
      gl.bindVertexArray(geometry.detail.vao);
      gl.drawElementsInstanced(gl.TRIANGLES, geometry.detail.length, gl.UNSIGNED_INT, 0, geometry.detail.count);
      drawCalls++;
    }
    gl.uniform1i(programs.terrain.locations.uMode, 0);
    gl.bindVertexArray(geometry.terrain.vao);
    gl.drawElements(gl.TRIANGLES, geometry.terrain.length, gl.UNSIGNED_INT, 0);
    drawCalls++;
    gl.bindVertexArray(geometry.outerRings.vao);
    gl.drawElements(gl.TRIANGLES, geometry.outerRings.length, gl.UNSIGNED_INT, 0);
    drawCalls++;
    // 2. Opaque ruins, stumps, pines, oaks (ZERO discard!), modular bridge, and 3D debris
    gl.disable(gl.CULL_FACE);
    useProgram(programs.envOpaque);
    for (const idx of OPAQUE_PROP_ORDER) {
      const em = envBatches[idx];
      if (!em || !em.count) continue;
      gl.bindVertexArray(em.vao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, em.length, em.count);
      drawCalls++;
    }
    if (bridgeMesh) {
      useProgram(programs.bridge);
      gl.bindVertexArray(bridgeMesh.vao);
      gl.drawArrays(gl.TRIANGLES, 0, bridgeMesh.length);
      drawCalls++;
    }
    if (debrisBatch && debrisBatch.count) {
      useProgram(programs.debris);
      gl.bindVertexArray(debrisBatch.vao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, debrisBatch.length, debrisBatch.count);
      drawCalls++;
    }
    // 3. Opaque characters & projectiles
    gl.enable(gl.CULL_FACE);
    useProgram(programs.actor);
    const actor=programs.actor.locations;
    gl.uniform3f(actor.uHeroArm,staff.upper,staff.fore,staff.angle);
    gl.uniform4f(actor.uHeroJoints,staff.elbowY,staff.elbowZ,staff.gripY,staff.gripZ);
    gl.uniform1i(actor.uFirstPerson,Number(camera.mode===1));
    for (const batch of opaqueActors) drawBatch(batch);
    // 4. Sky dome drawn AFTER opaque with LEQUAL (Early-Z skips every occluded sky pixel!)
    gl.disable(gl.CULL_FACE);
    gl.depthFunc(gl.LEQUAL);
    gl.depthMask(false);
    useProgram(programs.sky);
    gl.bindVertexArray(geometry.sky);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    drawCalls++;
    gl.depthFunc(gl.LESS);
    gl.depthMask(true);
    // 5. Alpha-cutout undergrowth bushes & distant tree LOD cross-billboards (isolated from opaque pass!)
    const bushEm = envBatches[PROP_BUSH];
    const lodEm = envBatches[PROP_TREE_LOD];
    if ((bushEm && bushEm.count) || (lodEm && lodEm.count)) {
      useProgram(programs.envCutout);
      if (bushEm && bushEm.count) {
        gl.bindVertexArray(bushEm.vao);
        gl.drawArraysInstanced(gl.TRIANGLES, 0, bushEm.length, bushEm.count);
        drawCalls++;
      }
      if (lodEm && lodEm.count) {
        gl.bindVertexArray(lodEm.vao);
        gl.drawArraysInstanced(gl.TRIANGLES, 0, lodEm.length, lodEm.count);
        drawCalls++;
      }
    }
    // 6. Transparent water, decals, portals, sprites, GPU particles, rain & boss bars
    gl.enable(gl.BLEND);
    gl.depthMask(false);
    if (riverMesh) {
      useProgram(programs.water);
      gl.bindVertexArray(riverMesh.vao);
      gl.drawElements(gl.TRIANGLES, riverMesh.length, gl.UNSIGNED_INT, 0);
      drawCalls++;
    }
    const gpuFxDraws = fx.drawFx(programs, batches, useProgram, drawBatch);
    drawCalls += gpuFxDraws;
    if (batches.health.count) { useProgram(programs.health); drawBatch(batches.health); }
    gl.disable(gl.BLEND);
    gl.depthMask(true);
    timer.endGpuTimer(query);
  }

  /** @param {boolean} paused */
  function prepareFrame(paused) {
    geometry.refreshTerrainGraphics();
    updateViewProjection();
    shadow.prepareShadow();
    prepareInstances(paused);
    for (const batch of dynamicBatches) uploadBatch(batch);
  }

  function getRendererInfo() {
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    return {
      renderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
      vendor: ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
      version: gl.getParameter(gl.VERSION),
    };
  }

  return {
    ...terrainTextures, resize, prepareFrame, render, getRendererInfo,
    emitGpuBurst: fx.emitGpuBurst, resetGpuBursts: fx.resetGpuBursts,
    rebaseGpuBursts: fx.rebaseGpuBursts, countGpuParticles: fx.countGpuParticles,
    bakeIblSlot: ibl.bakeIblSlot, finishIblTransition: ibl.finishIblTransition,
    hasPendingSample: timer.hasPendingSample, hasGpuTimer: timer.available,
    get gpuMs() { return timer.gpuMs; },
    get culledCount() { return culledCount; },
    get drawCalls() { return drawCalls; },
    get shadowDrawCalls() { return shadowDrawCalls; },
    get dpr() { return dpr; },
    shadow: {
      get size() { return shadow.size; },
      get active() { return shadow.active; },
      get format() { return shadow.format; },
      get hasNaN() { return shadow.hasNaN; },
      extent: SHADOW_EXTENT,
      getSnappedCenter: shadow.getSnappedCenter,
      getLightDir: shadow.getLightDir,
    },
    ibl: { ...iblFormat, ready: true, get bakes() { return ibl.bakes; } },
  };
}
