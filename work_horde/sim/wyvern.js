// @ts-check
import {
  FRIEND, BALANCE, SFX_WYV_SLAM, WILD, RISEN, ATTACK, TAU, WYVERN, CAPACITY, IDLE, SFX_WYV_WING,
  GROUND_SKIN, BODY_RADIUS, WING_BUFFET, TAIL_SWIPE, RUN,
} from '../config/constants.js';
import { distance2, clamp, wrapAngle, mix, smoothstep } from '../core/math.js';
import { simulationHooks, player, simulation, waterSample } from '../core/state.js';
import { emitDebris } from '../world/debris.js';
import {
  damagePropsInRadius, damageBridgeInRadius, resolveStaticCollision, slideOut,
} from '../world/props.js';
import { sampleTerrainHeightAndNormal, RIVER_WATER_Y } from '../world/terrain.js';
import { knockupAt, cutCrater, settleCrater, nearestEnemy, advanceSkill, startSkill } from './combat.js';
import { launchWyvernFireball } from './projectiles.js';
import {
  x, z, team, kind, y, wyvBreathFlash, retarget, targetId, wyvPhase, WYV_DIVE_TELEGRAPH,
  WYV_DIVING, state, vx, vz, formation, WYV_AIR, wyvWingPhase, wyvFireCd, wyvTimer, wyvOrbitSign,
  wyvAlt, wyvernCounts, unitPool, active, species, isFlyingWyvern, vy, yaw, wyvBank, wyvPitch,
  slotNoise, patterns, aimX, aimZ, aimY, skill, wyvDiveStartX, wyvDiveStartY, wyvDiveStartZ,
  wyvDiveDur, WYV_GROUND, timer, bodyCenterY, WYV_TAKEOFF, launchY, phase,
} from './units.js';

/**
 * @param {number} id
 */
function wyvernDiveImpact(id) {
  const ix=x[id], iz=z[id], side=team[id], risen=side===FRIEND;
  const dmg=risen ? BALANCE.wyvern.diveDamageRisen : BALANCE.wyvern.diveDamageWild;
  knockupAt(ix,iz,BALANCE.wyvern.diveRadius,dmg,BALANCE.wyvern.diveUpVel,BALANCE.wyvern.diveRadialVel,side,id,true);
  cutCrater(ix,iz,BALANCE.wyvern.diveCraterRadius,BALANCE.wyvern.diveCraterDepth);
  settleCrater(ix,iz,BALANCE.wyvern.diveCraterRadius);
  damagePropsInRadius(ix,iz,BALANCE.wyvern.diveRadius*1.08,BALANCE.wyvern.divePropDamage,640);
  damageBridgeInRadius(ix,iz,BALANCE.wyvern.diveRadius,BALANCE.wyvern.divePropDamage);
  emitDebris(ix,iz,3.6,26,7.5);
  const fy=Math.max(sampleTerrainHeightAndNormal(ix,iz),RIVER_WATER_Y);
  simulationHooks.emitGpuBurst(ix,fy+.42,iz,24,risen ? 8 : 7,0,0.4,0,1.45);
  simulationHooks.emitGpuBurst(ix,fy+.35,iz,12,9,0,0.3,0,1.2);
  simulationHooks.shakeAt(ix,iz,.28,12);
  simulationHooks.playSfx(SFX_WYV_SLAM,ix,iz);
}

/**
 * @param {number} id
 * @param {number} dt
 */
function stepWyvern(id, dt) {
  const type=kind[id], enemy=type===WILD, risen=type===RISEN;
  const px=x[id], pz=z[id], py=y[id];
  wyvBreathFlash[id]=Math.max(0,wyvBreathFlash[id]-dt);
  retarget[id]-=dt;
  const targetRange=36, maxAggro=targetRange+BALANCE.aggro.allyBonusRange;
  const allyEngRange=58, allyLeash=72;
  const playerDistance=Math.hypot(px-player.x,pz-player.z);
  const aggroRange=enemy
    ? (playerDistance<BALANCE.aggro.playerThreatMin ? playerDistance : Math.min(maxAggro,playerDistance/BALANCE.aggro.allyBias))
    : (playerDistance<=allyLeash ? allyEngRange : 18);
  let target=targetId[id];
  const keepRange=enemy ? aggroRange+6 : allyEngRange+8;
  const outOfLeash=!enemy && target>=0 && (playerDistance>allyLeash+6 || distance2(x[target]-player.x,z[target]-player.z)>(allyLeash+4)**2);
  if (target>=0 && (outOfLeash || !team[target] || team[target]===team[id] || distance2(x[target]-px,z[target]-pz)>keepRange*keepRange)) {
    target=-1;
  }
  if (wyvPhase[id]!==WYV_DIVE_TELEGRAPH && wyvPhase[id]!==WYV_DIVING && state[id]!==ATTACK && retarget[id]<=0) {
    target=nearestEnemy(id,aggroRange,enemy ? 0 : allyLeash,true);
    retarget[id]=target<0 ? .28+id%13*.018 : .42+id%11*.02;
  }
  targetId[id]=target;
  let tx=player.x, tz=player.z;
  const fighting=target>=0 || enemy;
  if (target>=0) {
    tx=x[target]+vx[target]*.12;
    tz=z[target]+vz[target]*.12;
  } else if (!enemy) {
    const slot=formation[id], orbit=slot*2.39996323+simulation.time*.25;
    tx+=Math.sin(orbit)*10.5;
    tz+=Math.cos(orbit)*10.5;
  }
  const dx=tx-px, dz=tz-pz, dist=Math.hypot(dx,dz);
  const ph=wyvPhase[id];
  if (ph===WYV_AIR) {
    wyvWingPhase[id]=(wyvWingPhase[id]+dt*5.2)%TAU;
    wyvFireCd[id]=Math.max(0,wyvFireCd[id]-dt);
    wyvTimer[id]-=dt;
    // Orbit comfortably around target at airAlt above local terrain/water.
    const orbitR=BALANCE.wyvern.orbitRadius;
    const radial=Math.max(.1,dist), dirX=dx/radial, dirZ=dz/radial;
    const sign=wyvOrbitSign[id] || 1;
    const tangX=-dirZ*sign, tangZ=dirX*sign;
    const rErr=clamp((radial-orbitR)*.22,-.85,.95);
    let steerX=(tangX+dirX*rErr)*BALANCE.wyvern.airSpeed;
    let steerZ=(tangZ+dirZ*rErr)*BALANCE.wyvern.airSpeed;
    const floor=Math.max(sampleTerrainHeightAndNormal(px,pz),RIVER_WATER_Y);
    let desiredY=floor+wyvAlt[id]+Math.sin(simulation.time*1.35+id)*.45;
    // 3D separation between flying Wyverns so ~10.8 m wingspans never clip through each other.
    if ((wyvernCounts[WILD]+wyvernCounts[RISEN])>1) {
      let sepX=0, sepY=0, sepZ=0;
      for (let k=0; k<unitPool.activeCount; k++) {
        const o=active[k];
        if (o===id || species[o]!==WYVERN || !isFlyingWyvern(o)) continue;
        const sx=px-x[o], sy=py-y[o], sz=pz-z[o];
        const d3=Math.hypot(sx,sy,sz);
        if (d3<11.5) {
          const push=(11.5-d3)*.85/Math.max(.2,d3);
          sepX+=sx*push; sepY+=sy*push*.55; sepZ+=sz*push;
        }
      }
      steerX+=sepX*2.4; steerZ+=sepZ*2.4; desiredY+=clamp(sepY,-2.5,2.5);
    }
    const blend=Math.min(1,dt*3.2);
    vx[id]+=(steerX-vx[id])*blend;
    vz[id]+=(steerZ-vz[id])*blend;
    vy[id]+=(clamp((desiredY-py)*3.2,-6.5,6.5)-vy[id])*Math.min(1,dt*4.5);
    x[id]+=vx[id]*dt; z[id]+=vz[id]*dt;
    y[id]=Math.max(sampleTerrainHeightAndNormal(x[id],z[id])+2.5,py+vy[id]*dt);
    const spd=Math.hypot(vx[id],vz[id]);
    if (spd>.4) yaw[id]+=wrapAngle(Math.atan2(vx[id],vz[id])-yaw[id])*Math.min(1,dt*4.6);
    wyvBank[id]=mix(wyvBank[id],clamp(sign*.34,-.5,.5),Math.min(1,dt*3.6));
    wyvPitch[id]=mix(wyvPitch[id],clamp(-vy[id]*.04,-.25,.25),Math.min(1,dt*4));
    // Breath fireball during air phase.
    if (fighting && wyvFireCd[id]<=0 && dist<=34) {
      launchWyvernFireball(id,target,tx,tz);
      wyvFireCd[id]=mix(BALANCE.wyvern.fireballCooldownMin,BALANCE.wyvern.fireballCooldownMax,slotNoise(id+1+(11+patterns[id]++)*CAPACITY));
      wyvBreathFlash[id]=.45;
    }
    // Transition to Dive Slam telegraph when air timer expires.
    if (wyvTimer[id]<=0 && fighting && dist<=36) {
      const safeDive=resolveStaticCollision(tx,tz,1.8,0,0,0,0,slideOut);
      aimX[id]=safeDive[0]; aimZ[id]=safeDive[1];
      aimY[id]=sampleTerrainHeightAndNormal(aimX[id],aimZ[id]);
      wyvPhase[id]=WYV_DIVE_TELEGRAPH;
      wyvTimer[id]=BALANCE.wyvern.diveTelegraphTime;
      state[id]=IDLE; skill[id]=0;
      vx[id]*=.25; vz[id]*=.25; vy[id]=0;
      simulationHooks.playSfx(SFX_WYV_SLAM,px,pz);
    }
    return;
  }
  if (ph===WYV_DIVE_TELEGRAPH) {
    wyvWingPhase[id]=(wyvWingPhase[id]+dt*7.8)%TAU;
    wyvTimer[id]-=dt;
    yaw[id]+=wrapAngle(Math.atan2(aimX[id]-px,aimZ[id]-pz)-yaw[id])*Math.min(1,dt*8);
    wyvBank[id]=mix(wyvBank[id],0,Math.min(1,dt*6));
    wyvPitch[id]=mix(wyvPitch[id],-.28,Math.min(1,dt*6));
    vx[id]*=Math.max(0,1-4*dt); vz[id]*=Math.max(0,1-4*dt);
    x[id]+=vx[id]*dt; z[id]+=vz[id]*dt;
    if (wyvTimer[id]<=0) {
      wyvDiveStartX[id]=x[id]; wyvDiveStartY[id]=y[id]; wyvDiveStartZ[id]=z[id];
      aimY[id]=sampleTerrainHeightAndNormal(aimX[id],aimZ[id]);
      const diveDist=Math.hypot(aimX[id]-x[id],aimY[id]-y[id],aimZ[id]-z[id]);
      wyvDiveDur[id]=clamp(diveDist/BALANCE.wyvern.diveSpeed,.32,.85);
      wyvPhase[id]=WYV_DIVING;
      wyvTimer[id]=0;
      simulationHooks.playSfx(SFX_WYV_WING,x[id],z[id]);
    }
    return;
  }
  if (ph===WYV_DIVING) {
    wyvTimer[id]+=dt;
    const t=clamp(wyvTimer[id]/Math.max(.05,wyvDiveDur[id]),0,1);
    const e=Math.pow(t,1.35);
    // Live elevation refresh so collapsing bridges or carved craters update the landing spot.
    aimY[id]=sampleTerrainHeightAndNormal(aimX[id],aimZ[id]);
    const nx=mix(wyvDiveStartX[id],aimX[id],t);
    const nz=mix(wyvDiveStartZ[id],aimZ[id],t);
    const ny=mix(wyvDiveStartY[id],aimY[id]+GROUND_SKIN,e);
    vx[id]=(nx-px)/Math.max(.008,dt); vz[id]=(nz-pz)/Math.max(.008,dt); vy[id]=(ny-py)/Math.max(.008,dt);
    x[id]=nx; z[id]=nz; y[id]=Math.max(aimY[id]+GROUND_SKIN,ny);
    yaw[id]=Math.atan2(aimX[id]-wyvDiveStartX[id],aimZ[id]-wyvDiveStartZ[id]);
    wyvPitch[id]=mix(wyvPitch[id],.62,Math.min(1,dt*10));
    wyvBank[id]=0;
    wyvWingPhase[id]=(wyvWingPhase[id]+dt*3.2)%TAU;
    if ((simulation.tick&1)===0) simulationHooks.emitGpuBurst(x[id],y[id]+1.2,z[id],2,risen ? 8 : 7,0,0.2,0,0.7);
    if (t>=1 || y[id]<=aimY[id]+.12) {
      const landed=resolveStaticCollision(aimX[id],aimZ[id],BODY_RADIUS[WYVERN]*.85,0,0,0,0,slideOut);
      x[id]=landed[0]; z[id]=landed[1];
      y[id]=sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN;
      vx[id]=vy[id]=vz[id]=0;
      wyvPitch[id]=wyvBank[id]=0;
      wyvernDiveImpact(id);
      wyvPhase[id]=WYV_GROUND;
      wyvTimer[id]=mix(BALANCE.wyvern.groundDurationMin,BALANCE.wyvern.groundDurationMax,slotNoise(id+1+(17+patterns[id]++)*CAPACITY));
      timer[id]=.55;
      state[id]=IDLE; skill[id]=0;
    }
    return;
  }
  if (ph===WYV_GROUND) {
    wyvTimer[id]-=dt;
    wyvPitch[id]=mix(wyvPitch[id],0,Math.min(1,dt*8));
    wyvBank[id]=mix(wyvBank[id],0,Math.min(1,dt*8));
    if (state[id]===ATTACK) {
      advanceSkill(id,target,tx,tz,dt);
      const fl=sampleTerrainHeightAndNormal(x[id],z[id]);
      y[id]=fl+GROUND_SKIN;
      return;
    }
    if (dist>.05) yaw[id]+=wrapAngle(Math.atan2(dx,dz)-yaw[id])*Math.min(1,dt*6.2);
    if (fighting && timer[id]<=0 && dist<=6.2) {
      const action=(patterns[id]++&1)===0 ? WING_BUFFET : TAIL_SWIPE;
      startSkill(id,action,tx,tz,target<0 ? player.y+1.05 : bodyCenterY(target));
      return;
    }
    if (wyvTimer[id]<=0) {
      wyvPhase[id]=WYV_TAKEOFF;
      wyvTimer[id]=0;
      launchY[id]=y[id];
      state[id]=IDLE; skill[id]=0;
      const fx=Math.sin(yaw[id]), fz=Math.cos(yaw[id]);
      simulationHooks.emitGpuBurst(px,py+.6,pz,12,10,fx,.35,fz,1.6);
      simulationHooks.playSfx(SFX_WYV_WING,px,pz);
      return;
    }
    let speed=dist>4.4 ? BALANCE.wyvern.groundSpeed : 0;
    simulationHooks.sampleWaterAt(px,pz,waterSample);
    if (waterSample[0]>.45) speed*=.88;
    const len=Math.max(.1,dist);
    const gx=dx/len*speed, gz=dz/len*speed;
    vx[id]+=(gx-vx[id])*Math.min(1,dt*6);
    vz[id]+=(gz-vz[id])*Math.min(1,dt*6);
    const hit=resolveStaticCollision(px+vx[id]*dt,pz+vz[id]*dt,BODY_RADIUS[WYVERN]*.88,vx[id],vz[id],gx,gz,slideOut);
    x[id]=hit[0]; z[id]=hit[1]; vx[id]=hit[2]; vz[id]=hit[3];
    y[id]=sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN;
    const spdNow=Math.hypot(vx[id],vz[id]);
    state[id]=spdNow>.25 ? RUN : IDLE;
    phase[id]=(phase[id]+dt*spdNow*1.75)%TAU;
    wyvWingPhase[id]=(wyvWingPhase[id]+dt*2.4)%TAU;
    return;
  }
  // WYV_TAKEOFF
  wyvTimer[id]+=dt;
  const t=clamp(wyvTimer[id]/BALANCE.wyvern.takeoffDuration,0,1);
  const ease=smoothstep(0,1,t);
  const targetAlt=Math.max(sampleTerrainHeightAndNormal(px,pz),RIVER_WATER_Y)+wyvAlt[id];
  const ny=mix(launchY[id],targetAlt,ease);
  const fx=Math.sin(yaw[id]), fz=Math.cos(yaw[id]);
  vx[id]=fx*BALANCE.wyvern.airSpeed*.45*ease;
  vz[id]=fz*BALANCE.wyvern.airSpeed*.45*ease;
  vy[id]=(ny-py)/Math.max(.008,dt);
  x[id]+=vx[id]*dt; z[id]+=vz[id]*dt; y[id]=Math.max(sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN,ny);
  wyvWingPhase[id]=(wyvWingPhase[id]+dt*8.5)%TAU;
  wyvPitch[id]=-.25*(1-t);
  wyvBank[id]=0;
  if (t>=1) {
    wyvPhase[id]=WYV_AIR;
    wyvTimer[id]=mix(BALANCE.wyvern.airDurationMin,BALANCE.wyvern.airDurationMax,slotNoise(id+1+(23+patterns[id]++)*CAPACITY));
    wyvFireCd[id]=1.1+slotNoise(id+1+(31+patterns[id]++)*CAPACITY)*.8;
  }
}

/**
 * @param {number} height
 * @param {number} surface
 * @param {number} velocity
 * @param {number} dt
 */
function floatWyvernCorpse(height, surface, velocity, dt) {
  const floatY = surface - 0.24;
  const targetDy = clamp((floatY - height) * 5.2, -2.5, 4.5);
  return velocity + (targetDy - velocity) * Math.min(1, 8.0 * dt);
}

export { stepWyvern, floatWyvernCorpse };
