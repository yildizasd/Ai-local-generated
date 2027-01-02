// @ts-check
import {
  ARISE_RADIUS, BALANCE, BOLT_CAP, CAST, CLOBBER, CORPSE, EFFECT_CAP, FRIEND,
  GPU_PART_BURST, GPU_PART_CAP, GPU_PART_FLOATS, GPU_PART_STATIC, GRAVITY,
  LEAP, SHOOT, SMASH, STOMP, SWEEP, TAIL_SWIPE, TAU, THROW, UPHEAVAL, WING_BUFFET, isBoss,
} from '../config/constants.js';
import { clamp, mix, smoothstep } from '../core/math.js';
import { simulation, worldOrigin } from '../core/state.js';
import { weather } from '../core/weather.js';
import { MAX_SHOCKS, SHOCK_SPEED, SKILL_CONTACT, blastAge, blastRadius, blastSkill, blastX, blastZ, shockReach } from '../sim/combat.js';
import { ariseOrigin, corpseInRange, grave, selectCorpse, spellState } from '../sim/player.js';
import { portalClock, portalFlash, portalState, portalX, portalY, portalYaw, portalZ } from '../sim/portals.js';
import {
  ARROW, FIREBALL, ROCK, boltAge, boltVX, boltVY, boltVZ, boltX, boltY, boltZ,
  effectAge, effectType, effectX, effectY, effectYaw, effectZ, shotAge, shotFlight,
  shotLandX, shotLandZ, shotPool, shotSlots, shotTeam, shotType, shotVX, shotVY, shotVZ, shotX, shotY, shotZ,
} from '../sim/projectiles.js';
import { WYV_DIVING, active, aimX, aimZ, counts, species, unitPool, wyvPhase, wyvTimer, x, yaw, z } from '../sim/units.js';
import { RIVER_WATER_Y, riverCenterX, riverHalfWidth, riverSlopeX, sampleTerrainHeightAndNormal } from '../world/terrain.js';
import { sampleWaterAt } from '../world/water.js';
import { baseGeometry, makePlane, pushInstance } from './meshes.js';

/** @typedef {import('./meshes.js').InstanceBatches} InstanceBatches */
/** @typedef {import('./meshes.js').InstanceBatch} InstanceBatch */
/** @typedef {import('./shaders/programs.js').ScenePrograms} ScenePrograms */
/** @typedef {ReturnType<typeof import('./gl.js').createProgram>} ProgramEntry */
/** @typedef {(x: number, y: number, z: number, radius: number) => boolean} Visibility */

const waterSample = new Float32Array(4);
const RAIN_NEAR = 1200, RAIN_FAR = 72, RAIN_CAP = RAIN_NEAR + RAIN_FAR;

/**
 */
/** @param {WebGL2RenderingContext} gl */
function initRainGeometry(gl) {
  const data = new Float32Array(RAIN_CAP * 4);
  let seed = 0x2f6e2b;
  const rng = () => { seed = (Math.imul(1664525, seed) + 1013904223) >>> 0; return seed / 4294967296; };
  for (let i = 0; i < RAIN_NEAR; i++) {
    const o = i * 4;
    data[o] = (rng() - 0.5) * 34.0;
    data[o + 1] = rng() * 18.0;
    data[o + 2] = (rng() - 0.5) * 34.0;
    data[o + 3] = i / RAIN_NEAR;
  }
  for (let i = 0; i < RAIN_FAR; i++) {
    const o = (RAIN_NEAR + i) * 4;
    data[o] = (rng() - 0.5) * 88.0;
    data[o + 1] = rng() * 10.0;
    data[o + 2] = (rng() - 0.5) * 88.0;
    data[o + 3] = 1.0 + i / RAIN_FAR;
  }
  const geo = baseGeometry(gl, new Float32Array(makePlane(1)), 2, [2]);
  const rainBuf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, rainBuf);
  gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
  gl.enableVertexAttribArray(1);
  gl.vertexAttribPointer(1, 4, gl.FLOAT, false, 16, 0);
  gl.vertexAttribDivisor(1, 1);
  return geo.vao;
}
/**
 * @param {InstanceBatches} batches
 * @param {Visibility} visible
 */
function pushSprites(batches, visible) {
  const {sprite,wave}=batches;
  if (grave.age) {
    for (let j=0; j<8; j++) {
      const t=j*.019, scale=.49-j*.041;
      pushInstance(sprite,grave.x-grave.vx*t,grave.y-grave.vy*t-GRAVITY*t*t*.5,grave.z-grave.vz*t,
        0,scale,scale,1-j*.105,simulation.time*8+j*.4,7);
    }
  }
  for (let i=0; i<MAX_SHOCKS; i++) {
    if (blastAge[i]<0) continue;
    const age=blastAge[i], r=blastRadius[i], action=blastSkill[i], slam=action!==0;
    const limit=shockReach(r,action), end=limit/SHOCK_SPEED;
    const radius=(Math.min(limit,age*SHOCK_SPEED)+.32)/.86;
    const alpha=Math.exp(-2.5*age)*(1-smoothstep(end,end+.30,age));
    if (alpha>.015 && visible(blastX[i],0,blastZ[i],radius+2)) {
      pushInstance(batches.ring,blastX[i],.087,blastZ[i],0,radius,radius,alpha,age,slam ? 6 : 5);
    }
    if (age<.53) {
      const span=.67+age*3.9, px=blastX[i], pz=blastZ[i], py=sampleTerrainHeightAndNormal(px,pz);
      for (let j=0; j<5; j++) {
        const angle=j*2.399963+i;
        pushInstance(sprite,px+Math.cos(angle)*span,py+.47+age*(1.8+j*.27),pz+Math.sin(angle)*span,
          0,.48+age,.36+age*1.8,(1-age/.53)*.64,simulation.time*5+j,slam ? 6 : 7);
      }
    }
  }
  for (let i=0; i<BOLT_CAP; i++) {
    if (!boltAge[i]) continue;
    for (let j=0; j<4; j++) {
      const trailing=j*.010;
      pushInstance(sprite,boltX[i]-boltVX[i]*trailing,boltY[i]-boltVY[i]*trailing,boltZ[i]-boltVZ[i]*trailing,
        0,.27-j*.037,.23-j*.035,1-j*.19,0,3);
    }
  }
  for (let i=0; i<EFFECT_CAP; i++) {
    if (effectType[i] === 1) {
      const age=clamp(effectAge[i]/.92,0,1), radius=mix(.42,ARISE_RADIUS/.85,age*(1.45-.45*age));
      pushInstance(wave,effectX[i],.050,effectZ[i],0,radius,radius,1,age,2);
    } else if (effectType[i]===3) {
      const age=effectAge[i]/.24, span=.13+age*.48;
      for (let j=0; j<3; j++) {
        const angle=i*1.73+j*2.399963;
        pushInstance(sprite,effectX[i]+Math.cos(angle)*span,effectY[i]+age*(.22+j*.13),effectZ[i]+Math.sin(angle)*span,
          0,span*.9,span*.79,1-age,angle+age*3,6);
      }
    } else if (effectType[i]===6 || effectType[i]===7) {
      const age=effectAge[i]/.38, radius=mix(4.17,6.05,age), wild=effectType[i]===6;
      const face=effectYaw[i], direction=wild ? -1 : 1;
      const px=effectX[i], pz=effectZ[i];
      if (!visible(px,effectY[i],pz,7)) continue;
      pushInstance(batches.ring,px,.095,pz,face,radius,radius,1-age,age,wild ? 8 : 9);
      for (let j=0; j<6; j++) {
        const a=face+direction*(mix(-1.18,1.36,age)-j*.20);
        const dx=px+Math.sin(a)*(radius*.83-j*.14), dz=pz+Math.cos(a)*(radius*.83-j*.14);
        pushInstance(sprite,dx,sampleTerrainHeightAndNormal(dx,dz)+.63+age*.9,dz,
          0,.60+age*.85,.34+age*.49,(1-age)*(.56-j*.057),a,wild ? 6 : 10);
      }
    } else if (effectType[i]>=8 && effectType[i]<=11) {
      const et=effectType[i], big=et===9 || et===11, risen=et>=10;
      const dur=big ? .65 : .42, age=clamp(effectAge[i]/dur,0,1);
      const maxR=big ? BALANCE.ogreBoss.upheavalRadius/.78 : BALANCE.orc.stompRadius/.78;
      const px=effectX[i], pz=effectZ[i], py=effectY[i];
      if (!visible(px,py,pz,maxR+2)) continue;
      const r=mix(big ? 1.4 : .9,maxR,age*(1.35-.35*age));
      pushInstance(batches.ring,px,.075,pz,0,r,r,1-age,age,risen ? 13 : 12);
      const puffs=big ? 7 : 4;
      for (let j=0; j<puffs; j++) {
        const a=j*2.399963+i, span=r*.55;
        pushInstance(sprite,px+Math.cos(a)*span,py+.35+age*(big ? 2.4 : 1.05),pz+Math.sin(a)*span,
          0,(big ? .72 : .42)+age*.55,(big ? .92 : .46)+age*(big ? 1.8 : .6),(1-age)*(big ? .62 : .46),a,risen ? 10 : 6);
      }
    } else if (effectType[i]>=4) {
      const age=effectAge[i]/.55, scale=.45+age*1.65;
      if (visible(effectX[i],effectY[i],effectZ[i],scale)) {
        pushInstance(sprite,effectX[i],effectY[i],effectZ[i],0,scale,scale,(1-age)*.9,0,effectType[i]===4 ? 9 : 10);
      }
    } else if (effectType[i] === 2) {
      const age=effectAge[i]/.55, radius=.2+age*1.5;
      pushInstance(sprite,effectX[i],effectY[i],effectZ[i],0,radius,radius,1-age,0,4);
      for (let j=0; j<6; j++) {
        const angle=j*2.399963+i;
        pushInstance(sprite,effectX[i]+Math.cos(angle)*radius,effectY[i]+age*(.49+j*.12),
          effectZ[i]+Math.sin(angle)*radius,0,.16,.22,(1-age)*.68,0,3);
      }
    }
  }
}
/**
 * @param {InstanceBatches} batches
 * @param {Visibility} visible
 */
function pushMobShots(batches, visible) {
  const {arrow,rock,sprite,ground}=batches;
  for (let index=0; index<shotPool.count; index++) {
    const i=shotSlots[index], type=shotType[i], px=shotX[i], py=shotY[i], pz=shotZ[i];
    const dx=shotVX[i], dy=shotVY[i], dz=shotVZ[i], dark=shotTeam[i]===FRIEND;
    if (type===FIREBALL) {
      const lx=shotLandX[i], lz=shotLandZ[i];
      if (visible(lx,sampleTerrainHeightAndNormal(lx,lz),lz,BALANCE.wyvern.fireballRadius+1.5)) {
        sampleWaterAt(lx,lz,waterSample);
        const minWaterY=waterSample[0]>.02 ? waterSample[1]+.04 : RIVER_WATER_Y-100;
        const prog=clamp(shotAge[i]/Math.max(.1,shotFlight[i]),0,1);
        pushInstance(ground,lx,.085,lz,0,BALANCE.wyvern.fireballRadius,BALANCE.wyvern.fireballRadius,.88,prog,dark ? 15 : 14,minWaterY);
      }
      if (visible(px,py,pz,3.5)) {
        for (let j=0; j<4; j++) {
          const t=j*.028, size=.74-j*.12;
          pushInstance(sprite,px-dx*t,py-dy*t,pz-dz*t,0,size,size,.98-j*.20,0,dark ? 10 : 9);
        }
      }
      continue;
    }
    if (!visible(px,py,pz,3)) continue;
    const heading=Math.atan2(dx,dz);
    if (type===ROCK) {
      pushInstance(rock,px,py,pz,heading+shotAge[i]*2.1,shotAge[i]*7.6,1,shotAge[i]*2.5,0,dark ? 27 : 26);
    } else if (type===ARROW) {
      pushInstance(arrow,px,py,pz,heading,-Math.atan2(dy,Math.hypot(dx,dz)),.84,0,0,dark ? 25 : 24);
      if (dark) for (let j=1; j<=2; j++) {
        const t=j*.017;
        pushInstance(sprite,px-dx*t,py-dy*t,pz-dz*t,0,.29-j*.065,.25-j*.053,.89-j*.19,0,11);
      }
    } else {
      for (let j=0; j<3; j++) {
        const t=j*.036, size=.48-j*.095;
        pushInstance(sprite,px-dx*t,py-dy*t,pz-dz*t,0,size,size,.98-j*.26,0,dark ? 10 : 9);
      }
    }
  }
}

/**
 * @param {InstanceBatches} batches
 * @param {Visibility} visible
 * @param {number} id
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {boolean} risen
 */
export function pushWyvernTelegraph(batches, visible, id, px, py, pz, risen) {
  const { sprite } = batches;
  const tx=aimX[id], tz=aimZ[id], maxR=BALANCE.wyvern.diveRadius;
  if (visible(tx,sampleTerrainHeightAndNormal(tx,tz),tz,maxR+2)) {
    sampleWaterAt(tx,tz,waterSample);
    const minWaterY=waterSample[0]>.02 ? waterSample[1]+.04 :
      (Math.abs(tx+worldOrigin.originX-riverCenterX(tz+worldOrigin.originZ))<riverHalfWidth(tz+worldOrigin.originZ)+maxR ? RIVER_WATER_Y+.04 : -1e5);
    const prog=wyvPhase[id]===WYV_DIVING ? 1 : clamp(1-wyvTimer[id]/BALANCE.wyvern.diveTelegraphTime,0,1);
    pushInstance(batches.wave,tx,.09,tz,0,maxR,maxR,.92,prog,risen ? 15 : 14,minWaterY);
    for (let k=1; k<=2; k++) {
      const f=k/3;
      pushInstance(sprite,mix(tx,px,f),mix(Math.max(sampleTerrainHeightAndNormal(tx,tz),RIVER_WATER_Y),py+1.2,f),mix(tz,pz,f),0,.55,.55,.32+.25*prog,0,risen ? 10 : 9);
    }
  }
}

/**
 * @param {InstanceBatch} ring
 * @param {Visibility} visible
 * @param {number} id
 * @param {number} px
 * @param {number} pz
 * @param {number} heading
 * @param {number} animation
 * @param {boolean} risen
 * @param {number} action
 * @param {number} contact
 */
export function pushSkillTelegraph(ring, visible, id, px, pz, heading, animation, risen, action, contact) {
  if (action!==THROW && action!==SHOOT && action!==CAST && animation<(action===LEAP ? SKILL_CONTACT[LEAP] : contact)) {
    const tx=aimX[id], tz=aimZ[id];
    const charge=clamp(animation/contact,0,1);
    const max=action===SMASH ? 5.99 : action===SWEEP ? 6.3 : action===LEAP ? 4.48 :
      action===WING_BUFFET ? BALANCE.wyvern.wingBuffetRadius/.86 : action===TAIL_SWIPE ? BALANCE.wyvern.tailSwipeRadius/.86 :
      action===UPHEAVAL ? BALANCE.ogreBoss.upheavalRadius/.86 : action===STOMP ? BALANCE.orc.stompRadius/.86 :
      action===CLOBBER ? BALANCE.ogreBoss.clubRadius/.86 : 3.80;
    if (visible(tx,sampleTerrainHeightAndNormal(tx,tz),tz,max+1)) {
      const radius=mix(max*.51,max,charge);
      pushInstance(ring,action===SWEEP || action===STOMP || action===WING_BUFFET || action===TAIL_SWIPE ? px : tx,.083,
        action===SWEEP || action===STOMP || action===WING_BUFFET || action===TAIL_SWIPE ? pz : tz,heading,
        radius,radius,mix(.48,.98,charge),action===SWEEP || action===WING_BUFFET ? charge*.47 : charge,
        action===SWEEP || action===WING_BUFFET ? (risen ? 9 : 8) : (action===STOMP || action===UPHEAVAL || action===TAIL_SWIPE) ? (risen ? 13 : 12) : risen ? 10 : 7);
    }
  }
}

/**
 * @param {InstanceBatches} batches
 * @param {Visibility} visible
 * @param {boolean} paused
 */
export function prepareFx(batches, visible, paused) {
  const { ground, portal, ring } = batches;
  for (let i=0; i<portalState.count; i++) {
    const px=portalX[i], py=portalY[i], pz=portalZ[i];
    if (!visible(px,py+2.1,pz,4.6)) continue;
    pushInstance(portal,px,py+2.08,pz,portalYaw[i],2.03,2.63,portalClock[i]/portalState.crowd.period,Math.min(1,portalFlash[i]*1.7),20,i*.84);
    pushInstance(ground,px,.034,pz,portalYaw[i],2.1,1.56,.49,clamp(.51+portalFlash[i],0,1),3);
  }
  if (counts[CORPSE] && !paused) {
    const ox=ariseOrigin[0], oz=ariseOrigin[2];
    let hasCorpse=false;
    for (let i=0; i<unitPool.activeCount; i++) {
      if (corpseInRange(active[i],ox,oz)) { hasCorpse=true; break; }
    }
    if (hasCorpse) {
      pushInstance(ring,ox,.068,oz,0,BALANCE.arise.radius/.86,BALANCE.arise.radius/.86,spellState.ariseMode==='mass' ? .52 : .34,0,11);
    }
    if (spellState.ariseMode==='mass' && ariseOrigin[3]>.5) {
      pushInstance(ring,ox,.072,oz,0,1.05,1.05,.65,0,11);
    }
    if (spellState.ariseMode==='single') {
      const id=selectCorpse(ox,oz);
      if (id>=0) {
        const ogreTarget=isBoss(species[id]);
        pushInstance(ground,x[id],.076,z[id],yaw[id],ogreTarget ? 3.01 : 1.16,ogreTarget ? 2.33 : 1.16,1,0,4);
      }
    }
  }
  pushMobShots(batches, visible);
  pushSprites(batches, visible);
}

/** @param {WebGL2RenderingContext} gl @param {ReadonlyArray<readonly [number, number, number]>} ruinPoints */
export function createFx(gl, ruinPoints) {
  const rainVao = initRainGeometry(gl);
  let seed = 0x71e49a;
  const rng = () => { seed = (Math.imul(1664525, seed) + 1013904223) >>> 0; return seed / 4294967296; };
  // Static ambience and transient bursts share one instance buffer.
  const gpuPartData = new Float32Array(GPU_PART_CAP * GPU_PART_FLOATS);
  let slot = 0;
  for (let i = 0; i < 720; i++, slot++) {
    const o = slot * GPU_PART_FLOATS;
    const px = (rng() - 0.5) * 136, pz = (rng() - 0.5) * 136;
    const py = 0.8 + rng() * 11.5;
    gpuPartData[o] = px; gpuPartData[o+1] = py; gpuPartData[o+2] = pz; gpuPartData[o+3] = 0;
    gpuPartData[o+4] = 0.65 + (rng() - 0.5) * 0.55; gpuPartData[o+5] = -0.18 - rng() * 0.22; gpuPartData[o+6] = 0.35 + (rng() - 0.5) * 0.45; gpuPartData[o+7] = 12;
    gpuPartData[o+8] = 0; gpuPartData[o+9] = rng(); gpuPartData[o+10] = 0.08 + rng() * 0.11; gpuPartData[o+11] = 1;
  }
  for (let i = 0; i < 160; i++, slot++) {
    const o = slot * GPU_PART_FLOATS;
    const pz = (rng() - 0.5) * 130;
    const sl = riverSlopeX(pz), len = Math.hypot(sl, 1);
    const px = riverCenterX(pz) + (rng() - 0.5) * riverHalfWidth(pz) * 1.45;
    gpuPartData[o] = px; gpuPartData[o+1] = RIVER_WATER_Y + 0.16 + rng() * 0.28; gpuPartData[o+2] = pz; gpuPartData[o+3] = 0;
    gpuPartData[o+4] = (sl / len) * 1.15; gpuPartData[o+5] = 0; gpuPartData[o+6] = (1 / len) * 1.15; gpuPartData[o+7] = 9;
    gpuPartData[o+8] = 1; gpuPartData[o+9] = rng(); gpuPartData[o+10] = 1.15 + rng() * 1.05; gpuPartData[o+11] = 1;
  }
  for (let i = 0; i < 120; i++, slot++) {
    const o = slot * GPU_PART_FLOATS;
    const rp = ruinPoints[i % ruinPoints.length];
    gpuPartData[o] = rp[0] + (rng() - 0.5) * 2.2;
    gpuPartData[o+1] = rp[1] + 0.3 + rng() * 1.4;
    gpuPartData[o+2] = rp[2] + (rng() - 0.5) * 2.2;
    gpuPartData[o+3] = 0;
    gpuPartData[o+4] = 0; gpuPartData[o+5] = 0.65; gpuPartData[o+6] = 0; gpuPartData[o+7] = 6;
    gpuPartData[o+8] = 2; gpuPartData[o+9] = rng(); gpuPartData[o+10] = 0.09 + rng() * 0.09; gpuPartData[o+11] = 1;
  }
  const gpGeo = baseGeometry(gl, new Float32Array(makePlane(1)), 2, [2]);
  const gpuPartVao = gpGeo.vao;
  const gpuPartBuf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, gpuPartBuf);
  gl.bufferData(gl.ARRAY_BUFFER, gpuPartData, gl.DYNAMIC_DRAW);
  for (let i = 0; i < 3; i++) {
    gl.enableVertexAttribArray(1 + i);
    gl.vertexAttribPointer(1 + i, 4, gl.FLOAT, false, GPU_PART_FLOATS * 4, i * 16);
    gl.vertexAttribDivisor(1 + i, 1);
  }
  let gpuBurstCursor = 0, gpuBurstDirtyLo = GPU_PART_CAP, gpuBurstDirtyHi = -1;
  /**
   * @param {number} px
   * @param {number} py
   * @param {number} pz
   * @param {number} count
   * @param {number} type
   * @param {number} [dirX]
   * @param {number} [dirY]
   * @param {number} [dirZ]
   * @param {number} [speedScale]
   */
  function emitGpuBurst(px, py, pz, count, type, dirX = 0, dirY = 0, dirZ = 0, speedScale = 1) {
    const tNow = simulation.time || 0.01;
    const hasDir = (dirX * dirX + dirY * dirY + dirZ * dirZ) > 0.0001;
    for (let i = 0; i < count; i++) {
      const slot = GPU_PART_STATIC + (gpuBurstCursor++ % GPU_PART_BURST);
      const o = slot * GPU_PART_FLOATS;
      const ang = (slot * 2.399963 + tNow * 13.7 + i * 1.91) % TAU;
      const seed = (slot * 0.6180339) % 1;
      let vxB, vyB, vzB, life, size;
      if (type === 7 || type === 8) {
        const spd = (1.6 + ((slot * 67) % 100) * 0.042) * speedScale;
        vxB = Math.cos(ang) * spd + (hasDir ? dirX * speedScale : 0);
        vyB = (1.8 + ((slot * 43) % 100) * 0.036) * speedScale + (hasDir ? dirY * speedScale : 0);
        vzB = Math.sin(ang) * spd + (hasDir ? dirZ * speedScale : 0);
        life = 0.55 + seed * 0.30;
        size = 0.24 + seed * 0.18;
      } else if (type === 9) {
        const spd = (0.7 + ((slot * 59) % 100) * 0.018) * speedScale;
        vxB = Math.cos(ang) * spd;
        vyB = (1.1 + ((slot * 31) % 100) * 0.018) * speedScale;
        vzB = Math.sin(ang) * spd;
        life = 0.95 + seed * 0.35;
        size = 0.34 + seed * 0.24;
      } else if (type === 10) {
        const spread = (seed - 0.5) * 1.35;
        const spd = (2.6 + ((slot * 47) % 100) * 0.032) * speedScale;
        if (hasDir) {
          const len = Math.hypot(dirX, dirZ) || 1;
          const tx = -dirZ / len, tz = dirX / len;
          vxB = dirX * spd + tx * spread * 2.8;
          vyB = 0.65 + seed * 1.2 + dirY * spd;
          vzB = dirZ * spd + tz * spread * 2.8;
        } else {
          vxB = Math.cos(ang) * spd;
          vyB = 0.8 + seed * 1.3;
          vzB = Math.sin(ang) * spd;
        }
        life = 0.45 + seed * 0.25;
        size = 0.32 + seed * 0.18;
      } else {
        const spd = (type === 3 ? (1.3 + ((slot * 71) % 100) * 0.018) : (1.1 + ((slot * 53) % 100) * 0.022)) * speedScale;
        vxB = Math.cos(ang) * spd;
        vyB = (type === 3 ? (2.2 + ((slot * 37) % 100) * 0.020) : (1.4 + ((slot * 41) % 100) * 0.022)) * speedScale;
        vzB = Math.sin(ang) * spd;
        life = type === 3 ? 0.55 : type === 4 ? 0.65 : 1.05;
        size = type === 3 ? 0.14 : type === 4 ? 0.28 : 0.22;
      }
      gpuPartData[o] = px; gpuPartData[o + 1] = py; gpuPartData[o + 2] = pz; gpuPartData[o + 3] = tNow;
      gpuPartData[o + 4] = vxB; gpuPartData[o + 5] = vyB; gpuPartData[o + 6] = vzB; gpuPartData[o + 7] = life;
      gpuPartData[o + 8] = type; gpuPartData[o + 9] = seed;
      gpuPartData[o + 10] = size;
      gpuPartData[o + 11] = 1.0;
      if (slot < gpuBurstDirtyLo) gpuBurstDirtyLo = slot;
      if (slot > gpuBurstDirtyHi) gpuBurstDirtyHi = slot;
    }
  }

  function resetGpuBursts() {
    gpuBurstCursor = 0;
    gpuBurstDirtyLo = GPU_PART_STATIC;
    gpuBurstDirtyHi = GPU_PART_CAP - 1;
    gpuPartData.fill(0, GPU_PART_STATIC * GPU_PART_FLOATS);
  }

  /** @param {number} sx @param {number} sz */
  function rebaseGpuBursts(sx, sz) {
    for (let i = GPU_PART_STATIC; i < GPU_PART_CAP; i++) {
      const o = i * GPU_PART_FLOATS;
      if (gpuPartData[o + 11] > 0.5) {
        gpuPartData[o] -= sx;
        gpuPartData[o + 2] -= sz;
        if (i < gpuBurstDirtyLo) gpuBurstDirtyLo = i;
        if (i > gpuBurstDirtyHi) gpuBurstDirtyHi = i;
      }
    }
  }

  function countGpuParticles() {
    let liveBursts = 0;
    for (let i = GPU_PART_STATIC; i < GPU_PART_CAP; i++) {
      const o = i * GPU_PART_FLOATS;
      if (gpuPartData[o + 11] > 0.5 && simulation.time - gpuPartData[o + 3] <= gpuPartData[o + 7]) liveBursts++;
    }
    return GPU_PART_STATIC + liveBursts;
  }

  /**
   * @param {ScenePrograms} programs
   * @param {InstanceBatches} batches
   * @param {(entry: ProgramEntry) => void} useProgram
   * @param {(batch: InstanceBatch) => void} drawBatch
   */
  function drawFx(programs, batches, useProgram, drawBatch) {
    let draws = 0;
    useProgram(programs.ground);
    drawBatch(batches.ground);
    drawBatch(batches.wave);
    drawBatch(batches.ring);
    if (batches.portal.count) { useProgram(programs.portal); drawBatch(batches.portal); }
    if (batches.sprite.count) { useProgram(programs.sprite); drawBatch(batches.sprite); }
    if (gpuPartVao) {
      if (gpuBurstDirtyHi >= gpuBurstDirtyLo) {
        gl.bindBuffer(gl.ARRAY_BUFFER, gpuPartBuf);
        const start = gpuBurstDirtyLo * GPU_PART_FLOATS;
        const length = (gpuBurstDirtyHi - gpuBurstDirtyLo + 1) * GPU_PART_FLOATS;
        gl.bufferSubData(gl.ARRAY_BUFFER, start * 4, gpuPartData, start, length);
        gpuBurstDirtyLo = GPU_PART_CAP;
        gpuBurstDirtyHi = -1;
      }
      useProgram(programs.gpuPart);
      gl.bindVertexArray(gpuPartVao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, GPU_PART_CAP);
      draws++;
    }
    if (rainVao && weather.active.rainIntensity >= 0.01) {
      useProgram(programs.rain);
      gl.bindVertexArray(rainVao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, RAIN_CAP);
      draws++;
    }
    return draws;
  }

  return { emitGpuBurst, resetGpuBursts, rebaseGpuBursts, countGpuParticles, drawFx };
}
