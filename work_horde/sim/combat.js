// @ts-check
import {
  SLAM_WINDUP, CAPACITY, BALANCE, SLAM, SMASH, DELTA_CELL, FRIEND, WILD, MINION, RISEN, CELL,
  BODY_CENTER, BODY_WIDTH, BODY_DEPTH, CORPSE, GROUND_SKIN, GRAVITY, BODY_RADIUS, WYVERN, isBoss,
  BODY_BOUNCE, BODY_FRICTION, RISING, BODY_MASS, HOSTILE, SFX_WATER_SPLASH, SFX_OGRE_UPHEAVAL,
  SFX_ORC_STOMP, FAST_SPEED, SFX_BONE, SFX_STEP, ATTACK, OGRE_CLUB_X, OGRE_CLUB_Z, SWEEP, STOMP,
  UPHEAVAL, CLOBBER, WING_BUFFET, TAIL_SWIPE, LEAP, THROW, SHOOT, CAST, IDLE, CORPSE_LIFE,
  WILD_HP, RISEN_HP, RISE_TIME, GOBLIN, OGRE, ORC, BRUTE, isRanged, GOLEM, ARCHER, SFX_DAGGER,
  SFX_BITE, WOLF, RUN, TAU, SFX_SWEEP, SFX_WYV_WING, SFX_LEAP, SFX_ROCK_BREAK, SFX_SLAM,
  SFX_GRAVE,
} from '../config/constants.js';
import { distance2, clamp, wrapAngle, mix, smoothstep } from '../core/math.js';
import {
  player, simulationHooks, waterSample, camera, playerMotion, simulation, worldOrigin, deltaState,
} from '../core/state.js';
import { emitDebris, wakeDebrisInRadius } from '../world/debris.js';
import { deltaAtWorldCell, writeDeltaWorld } from '../world/deltaChunks.js';
import {
  resolveStaticCollision, slideOut, damagePropsInRadius, damageBridgeInRadius,
} from '../world/props.js';
import {
  sampleTerrainHeightAndNormal, groundSample, resolveGroundVelocity, contactVelocity,
  RIVER_WATER_Y,
} from '../world/terrain.js';
import { regroundPortals } from './portals.js';
import { addEffect, launchMobShot } from './projectiles.js';
import {
  x, z, team, counts, wyvernCounts, bodyCenterY, hashHeadAt, hashNext, cellX, cellZ,
  isFlyingWyvern, unitPool, active, species, pitch, roll, support, kind, tumbleAge, y, vx, vy, vz,
  angVelX, angVelY, angVelZ, yaw, clearBodyMotion, tumble, bedX, bedZ, slideTimer, sleepFlag,
  state, invulnTimer, wakeBody, knockupFlag, slotNoise, damageAgent, kineticList, fastBody,
  impulseBody, skill, animTimer, strike, aimX, aimZ, specialCooldown, patterns, aimY, launchX,
  launchY, launchZ, leapCooldown, isLiveWildTarget, timer, releaseAgent, barHp, hp, retarget,
  targetId, formation, rangedOffset, strafeRate, strafePhase, phase,
} from './units.js';

const LEAP_WINDUP=.56, LEAP_FLIGHT=.83;
const SKILL_CONTACT=[0,SLAM_WINDUP,.73,LEAP_WINDUP+LEAP_FLIGHT,.96,.81,.52,.56,.45,.85,.62,.50,.48];
const SKILL_DURATION=[0,1.26,1.23,1.85,1.62,1.37,.85,.91,.88,1.58,1.18,1.05,1.02];
const SKILL_COOLDOWN=[0,1.23,1.15,1.72,1.54,1.84,1.14,1.35,.72,1.40,1.25,1.35,1.35];

const knockupTargets = new Uint16Array(CAPACITY);

const combatStats = { chainHits: 0, kineticCount: 0, knockupActiveCount: 0 };

// Resolve damage after the agent loop so hash chains and the active list stay stable.
const hitTarget = new Int16Array(CAPACITY), hitDamage = new Uint8Array(CAPACITY);
let hitCount = 0;
const skillQueue=new Uint16Array(CAPACITY);
let skillCount=0;

const GRAVE_RADIUS=BALANCE.graveBlast.radius, SHOCK_SPEED=34, SETTLE_TIME=.78, MAX_SHOCKS=20;
const blastAge=new Float32Array(MAX_SHOCKS), blastX=new Float32Array(MAX_SHOCKS), blastZ=new Float32Array(MAX_SHOCKS);
const blastRadius=new Float32Array(MAX_SHOCKS), blastPower=new Float32Array(MAX_SHOCKS);

const blastTeam=new Uint8Array(MAX_SHOCKS), blastPass=new Uint8Array(MAX_SHOCKS);
const blastSkill=new Uint8Array(MAX_SHOCKS);
/**
 * @param {number} radius
 * @param {number} action
 */
const shockReach = (radius,action) => radius*(action===SLAM ? 2.75 : action===SMASH ? 2.22 : 2.05);
const blastCaster=new Int16Array(MAX_SHOCKS), blastHit=new Uint8Array(MAX_SHOCKS*(CAPACITY+1));
const SETTLE_SIDE=Math.ceil(2*(GRAVE_RADIUS*1.24+.75)/DELTA_CELL)+2;
const settlePatch=new Float32Array(SETTLE_SIDE**2);

let nextBlast = 0;

function resetCombatEffects() {
  blastAge.fill(-1);
  nextBlast = 0;
  combatStats.kineticCount = combatStats.chainHits = 0;
}

/**
 * @param {number} sx
 * @param {number} sz
 */
function rebaseBlasts(sx, sz) {
  for (let i = 0; i < MAX_SHOCKS; i++) if (blastAge[i] >= 0) {
    blastX[i] -= sx; blastZ[i] -= sz;
  }
}

/**
 * @param {number} id
 */
function clearBlastHitsForUnit(id) {
  for (let i=0; i<MAX_SHOCKS; i++) blastHit[i*(CAPACITY+1)+id]=0;
}

function hasQueuedSkills() {
  return skillCount > 0;
}

/**
 * @param {number} id
 * @param {number} range
 * @param {number} [maxPlayerDist]
 * @param {boolean} [canHitAir]
 */
function nearestEnemy(id, range, maxPlayerDist = 0, canHitAir = true) {
  const px = x[id], pz = z[id], friend = team[id];
  if (friend===FRIEND ? !counts[WILD] : !(counts[MINION]+counts[RISEN])) return -1;
  const maxPD2 = maxPlayerDist > 0 ? maxPlayerDist * maxPlayerDist : 0;
  const use3D = canHitAir && (wyvernCounts[WILD] + wyvernCounts[RISEN]) > 0;
  const myY = use3D ? bodyCenterY(id) : 0;
  const hashCap = Math.min(range, 27);
  const firstPass = hashCap > 12 ? 0 : 1;
  for (let pass = firstPass; pass < 2; pass++) {
    const limit = pass === 0 ? 12 : hashCap;
    let best = limit*limit, result = -1;
    for (let cz=Math.floor((pz-limit)/CELL), endZ=Math.floor((pz+limit)/CELL); cz<=endZ; cz++) {
      const dz=Math.max(0,cz*CELL-pz,pz-(cz+1)*CELL);
      const width=Math.sqrt(Math.max(0,best-dz*dz));
      for (let cx=Math.floor((px-width)/CELL), endX=Math.floor((px+width)/CELL); cx<=endX; cx++) {
        for (let other=hashHeadAt(cx,cz); other!==-1; other=hashNext[other]) {
          if (cellX[other] !== cx || cellZ[other] !== cz || !team[other] || team[other] === friend) continue;
          if (!canHitAir && isFlyingWyvern(other)) continue;
          if (maxPD2 && distance2(x[other]-player.x, z[other]-player.z) > maxPD2) continue;
          let d = distance2(x[other]-px,z[other]-pz);
          if (use3D) {
            const dy = bodyCenterY(other) - myY;
            d += dy * dy;
          }
          if (d < best) { best = d; result = other; }
        }
      }
    }
    if (result >= 0) return result;
  }
  if (range > 27) {
    let best = range * range, result = -1;
    for (let i = 0; i < unitPool.activeCount; i++) {
      const other = active[i];
      if (!team[other] || team[other] === friend) continue;
      if (!canHitAir && isFlyingWyvern(other)) continue;
      if (maxPD2 && distance2(x[other]-player.x, z[other]-player.z) > maxPD2) continue;
      let d = distance2(x[other]-px, z[other]-pz);
      if (use3D) {
        const dy = bodyCenterY(other) - myY;
        d += dy * dy;
      }
      if (d < best) { best = d; result = other; }
    }
    return result;
  }
  return -1;
}

/**
 * @param {number} id
 */
function updateSupport(id) {
  const type=species[id], p=pitch[id], r=roll[id];
  support[id]=Math.abs(Math.cos(r)*Math.cos(p))*BODY_CENTER[type]
    +Math.abs(Math.sin(r))*BODY_WIDTH[type]+Math.abs(Math.cos(r)*Math.sin(p))*BODY_DEPTH[type];
}

/**
 * @param {number} id
 * @param {number} dt
 * @param {(height: number, surface: number, velocity: number, dt: number) => number} floatWyvernCorpse
 */
function stepBody(id, dt, floatWyvernCorpse) {
  const type=species[id], corpse=kind[id]===CORPSE;
  tumbleAge[id]+=dt;
  if (!Number.isFinite(x[id]) || !Number.isFinite(y[id]) || !Number.isFinite(z[id]) ||
      !Number.isFinite(vx[id]+vy[id]+vz[id]+pitch[id]+roll[id]+angVelX[id]+angVelY[id]+angVelZ[id]+yaw[id])) {
    x[id]=Number.isFinite(x[id]) ? x[id] : player.x;
    z[id]=Number.isFinite(z[id]) ? z[id] : player.z;
    y[id]=sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN;
    yaw[id]=0;
    clearBodyMotion(id);
    tumble[id]=Number(corpse);
  }
  const air=1-.31*dt;
  let dx=clamp(vx[id]*air,-26,26), dz=clamp(vz[id]*air,-26,26);
  let dy=clamp(vy[id]-GRAVITY*dt,-29,19);
  x[id]+=dx*dt;
  z[id]+=dz*dt;
  const floor=sampleTerrainHeightAndNormal(x[id],z[id],groundSample);
  y[id]+=dy*dt;
  const bodyHit=resolveStaticCollision(x[id],z[id],BODY_RADIUS[type]*.72,dx,dz,0,0,slideOut);
  if (bodyHit[0]!==x[id] || bodyHit[1]!==z[id]) {
    x[id]=bodyHit[0]; z[id]=bodyHit[1];
    dx=bodyHit[2]*.65; dz=bodyHit[3]*.65;
  }
  // Shallow-water drift & drag on floating/wading corpses and tumbling units.
  simulationHooks.sampleWaterAt(x[id], z[id], waterSample);
  const wD = waterSample[0], wSurf = waterSample[1], wFx = waterSample[2], wFz = waterSample[3];
  const inFlow = wD > 0.14 && y[id] < wSurf + 0.15;
  const wyvernFloat = corpse && type === WYVERN && wD > 0.30;
  if (inFlow) {
    const flowK = corpse ? (type === WYVERN ? 0.32 : isBoss(type) ? 0.25 : 0.62) : 0.18;
    dx += (wFx * flowK - dx) * Math.min(1, 2.2 * dt);
    dz += (wFz * flowK - dz) * Math.min(1, 2.2 * dt);
    if (corpse && !isBoss(type) && wD > 0.35 && y[id] < wSurf - 0.18) {
      dy += (wSurf - 0.18 - y[id]) * 9.5 * dt;
    } else if (wyvernFloat) {
      dy = floatWyvernCorpse(y[id], wSurf, dy, dt);
    }
  }
  const contact=y[id]<=floor+.001;
  if (contact) {
    y[id]=floor+GROUND_SKIN;
    resolveGroundVelocity(dx,dy,dz,BODY_BOUNCE[type],BODY_FRICTION[type],1.65);
    dx=contactVelocity[0]; dy=contactVelocity[1]; dz=contactVelocity[2];
    if (!corpse) {
      const groundDamp = Math.max(0, 1 - 2.6 * dt);
      dx *= groundDamp;
      dz *= groundDamp;
    }
  }
  vx[id]=dx; vy[id]=dy; vz[id]=dz;
  const angularDrag=1-(contact ? 5.6 : .73)*dt;
  angVelX[id]=clamp(angVelX[id],-15,15)*angularDrag;
  angVelY[id]=clamp(angVelY[id],-15,15)*angularDrag;
  angVelZ[id]=clamp(angVelZ[id],-15,15)*angularDrag;
  pitch[id]=wrapAngle(pitch[id]+angVelX[id]*dt);
  yaw[id]=wrapAngle(yaw[id]+angVelY[id]*dt);
  roll[id]=wrapAngle(roll[id]+angVelZ[id]*dt);
  const speed=Math.hypot(dx,dy,dz);
  const slope=Math.hypot(groundSample[1],groundSample[3]);
  const flowSpd = inFlow ? Math.hypot(wFx, wFz) : 0;
  const spin=Math.abs(angVelX[id])+Math.abs(angVelY[id])+Math.abs(angVelZ[id]);
  if (!corpse) {
    if (contact && speed<3.2) {
      pitch[id]+=wrapAngle(-pitch[id])*dt*11;
      roll[id]+=wrapAngle(-roll[id])*dt*11;
      const blend=dt*9;
      bedX[id]=mix(bedX[id],.35*groundSample[1],blend);
      bedZ[id]=mix(bedZ[id],.35*groundSample[3],blend);
      slideTimer[id]=speed<1.35 && spin<2.2 ? slideTimer[id]+dt : 0;
    } else {
      slideTimer[id]=0;
      bedX[id]*=.83; bedZ[id]*=.83;
    }
    if ((contact && slideTimer[id]>0.22) || (contact && tumbleAge[id]>0.85) || tumbleAge[id]>2.4) {
      y[id]=Math.max(y[id],floor+GROUND_SKIN);
      clearBodyMotion(id);
      return;
    }
    updateSupport(id);
    return;
  }
  if (wyvernFloat && Math.abs(y[id] - (wSurf - 0.24)) < 0.38 && speed < 1.9) {
    const lie=(id%2 ? 1 : -1)*Math.PI*.5;
    pitch[id]+=wrapAngle(-pitch[id])*dt*6;
    roll[id]+=wrapAngle(lie-roll[id])*dt*6;
    y[id]=mix(y[id], wSurf - 0.24, Math.min(1, dt * 6));
    vy[id]*=0.82;
    angVelX[id]*=0.82; angVelY[id]*=0.82; angVelZ[id]*=0.82;
    slideTimer[id]=speed<0.95 && spin<1.1 ? slideTimer[id]+dt : 0;
    if (slideTimer[id]>.42) {
      bedX[id]=0; bedZ[id]=0;
      support[id]=BODY_WIDTH[type];
    }
    updateSupport(id);
    return;
  }
  if (contact && speed<1.7) {
    const lie=(id%2 ? 1 : -1)*Math.PI*.5;
    pitch[id]+=wrapAngle(-pitch[id])*dt*7;
    roll[id]+=wrapAngle(lie-roll[id])*dt*7;
    const blend=dt*9;
    bedX[id]=mix(bedX[id],groundSample[1],blend);
    bedZ[id]=mix(bedZ[id],groundSample[3],blend);
    slideTimer[id]=speed<.52 && spin<.72 && slope<.41 && flowSpd<.12 ? slideTimer[id]+dt : 0;
    if (slideTimer[id]>.29) {
      clearBodyMotion(id);
      sleepFlag[id]=1;
      roll[id]=lie; bedX[id]=groundSample[1]; bedZ[id]=groundSample[3];
      support[id]=BODY_WIDTH[type];
      return;
    }
  } else {
    slideTimer[id]=0;
    bedX[id]*=.83; bedZ[id]*=.83;
  }
  updateSupport(id);
}

/**
 * @param {number} id
 * @param {number} ox
 * @param {number} oz
 * @param {number} radius
 * @param {number} dmg
 * @param {number} upVel
 * @param {number} radialVel
 * @param {boolean} isBossSource
 * @param {number} side
 */
function applyKnockup(id, ox, oz, radius, dmg, upVel, radialVel, isBossSource, side) {
  if (!kind[id] || (state[id]===RISING && invulnTimer[id]>0)) return;
  const dx=x[id]-ox, dz=z[id]-oz, d=Math.hypot(dx,dz);
  if (d>radius) return;
  const nx=d>.02 ? dx/d : Math.cos(id*2.4), nz=d>.02 ? dz/d : Math.sin(id*2.4);
  const fade=1-smoothstep(radius*.25,radius,d)*.45;
  const t=species[id];
  const massScale=isBoss(t) ? (isBossSource ? .42 : .16) : clamp(Math.sqrt(55/BODY_MASS[t]),.62,1.12);
  const allyHit=side===HOSTILE && team[id]===FRIEND;
  const impMult=fade*massScale*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
  wakeBody(id);
  tumbleAge[id]=0;
  knockupFlag[id]=1;
  vx[id]+=nx*radialVel*impMult;
  vz[id]+=nz*radialVel*impMult;
  vy[id]=Math.min(18.5,Math.max(vy[id]*.35,0)+upVel*impMult);
  const spinScale=impMult*(isBossSource ? 2.5 : 1.6);
  angVelX[id]+=((id&1) ? 1 : -1)*spinScale;
  angVelY[id]+=(slotNoise(id+7)-.5)*spinScale;
  angVelZ[id]+=(id%3===0 ? 1 : -1)*spinScale*.8;
  if (team[id] && team[id]!==side) {
    damageAgent(id,dmg*fade*(allyHit ? BALANCE.allyAoe.damageMult : 1));
  }
}

/**
 * @param {number} px
 * @param {number} pz
 * @param {number} radius
 * @param {number} dmg
 * @param {number} upVel
 * @param {number} radialVel
 * @param {number} side
 * @param {number} caster
 * @param {boolean} isBossSource
 */
function knockupAt(px, pz, radius, dmg, upVel, radialVel, side, caster, isBossSource) {
  const r2=radius*radius;
  const py=sampleTerrainHeightAndNormal(px,pz);
  let count=0;
  for (let cz=Math.floor((pz-radius)/CELL), endZ=Math.floor((pz+radius)/CELL); cz<=endZ; cz++) {
    for (let cx=Math.floor((px-radius)/CELL), endX=Math.floor((px+radius)/CELL); cx<=endX; cx++) {
      for (let other=hashHeadAt(cx,cz); other!==-1; other=hashNext[other]) {
        if (other===caster || cellX[other]!==cx || cellZ[other]!==cz || !team[other] || team[other]===side) continue;
        if (distance2(x[other]-px,z[other]-pz)>r2 || Math.abs(y[other]-py)>3.2) continue;
        knockupTargets[count++]=other;
      }
    }
  }
  for (let i=0; i<count; i++) {
    applyKnockup(knockupTargets[i],px,pz,radius,dmg,upVel,radialVel,isBossSource,side);
  }
  if (side===HOSTILE && camera.mode!==2) {
    const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
    if (d<=radius && Math.abs(player.y-py)<3.2) {
      simulationHooks.hitPlayer(Math.ceil(dmg*(isBossSource ? .62 : .55)*(1-.45*clamp(d/radius,0,1))));
      if (playerMotion.knockupImmunity<=0) {
        const fpScale=camera.mode===1 ? BALANCE.knockup.firstPersonScale : 1;
        const pUp=(isBossSource ? BALANCE.knockup.playerBossUpVel : BALANCE.knockup.playerSmallUpVel)*fpScale;
        const pRad=(isBossSource ? BALANCE.knockup.playerBossRadVel : BALANCE.knockup.playerSmallRadVel)*fpScale;
        const nx=d>.02 ? dx/d : Math.sin(camera.yaw), nz=d>.02 ? dz/d : -Math.cos(camera.yaw);
        playerMotion.vx+=nx*pRad;
        playerMotion.vz+=nz*pRad;
        player.vy=Math.max(player.vy,pUp);
        playerMotion.grounded=false;
        playerMotion.knockupImmunity=BALANCE.knockup.playerImmunity;
      }
    }
  }
  addEffect(isBossSource ? (side===FRIEND ? 11 : 9) : (side===FRIEND ? 10 : 8),px,py+.06,pz);
  if (simulationHooks.waterDepthAt(px,pz)>.05) {
    simulationHooks.emitGpuBurst(px,RIVER_WATER_Y+.08,pz,isBossSource ? 16 : 8,3);
    simulationHooks.playSfx(SFX_WATER_SPLASH,px,pz);
  } else {
    simulationHooks.emitGpuBurst(px,py+.22,pz,isBossSource ? 16 : 8,4);
  }
  simulationHooks.shakeAt(px,pz,isBossSource ? .25 : .085,isBossSource ? 9 : 6);
  simulationHooks.playSfx(isBossSource ? SFX_OGRE_UPHEAVAL : SFX_ORC_STOMP,px,pz);
}

/**
 * @param {number} dt
 * @param {(height: number, surface: number, velocity: number, dt: number) => number} floatWyvernCorpse
 */
function stepBodies(dt, floatWyvernCorpse) {
  combatStats.kineticCount=0;
  combatStats.knockupActiveCount=0;
  for (let i=unitPool.kineticActiveCount-1; i>=0; i--) {
    const id=kineticList[i];
    if (!kind[id] || !tumble[id] || sleepFlag[id]) {
      kineticList[i]=kineticList[--unitPool.kineticActiveCount];
      continue;
    }
    stepBody(id,dt,floatWyvernCorpse);
    if (tumble[id] && !sleepFlag[id]) {
      combatStats.kineticCount++;
      if (knockupFlag[id]) combatStats.knockupActiveCount++;
    } else kineticList[i]=kineticList[--unitPool.kineticActiveCount];
  }
}

function collideBodies() {
  if (!combatStats.kineticCount) return;
  for (let i=0; i<unitPool.activeCount; i++) {
    const id=active[i];
    fastBody[id]=tumble[id] && vx[id]**2+vy[id]**2+vz[id]**2>FAST_SPEED**2 ? 1 : 0;
  }
  for (let i=0; i<unitPool.activeCount; i++) {
    const a=active[i], fast=fastBody[a], corpse=kind[a]===CORPSE;
    if (!fast && !(corpse && tumble[a])) continue;
    const cx=cellX[a], cz=cellZ[a], ra=BODY_RADIUS[species[a]];
    for (let gz=cz-1; gz<=cz+1; gz++) for (let gx=cx-1; gx<=cx+1; gx++) {
      for (let b=hashHeadAt(gx,gz); b!==-1; b=hashNext[b]) {
        if (a===b || cellX[b]!==gx || cellZ[b]!==gz) continue;
        const rb=BODY_RADIUS[species[b]], reach=ra+rb;
        const dx=x[b]-x[a], dz=z[b]-z[a], flat=dx*dx+dz*dz;
        if (flat>=reach*reach) continue;
        // Apply one small split when a grounded corpse settles beside another body.
        if (corpse && kind[b]===CORPSE && (!tumble[b] || a<b) &&
            flat<(reach*.72)**2 && Math.abs(y[a]-y[b])<.48 && Math.abs(vy[a])<.85) {
          const d=Math.sqrt(flat), nx=d>.005 ? dx/d : a<b ? 1 : -1, nz=d>.005 ? dz/d : .15;
          const push=Math.min(.47,(reach*.72-d)*1.35);
          vx[a]-=nx*push; vz[a]-=nz*push;
          if (!sleepFlag[b]) { vx[b]+=nx*push; vz[b]+=nz*push; }
        }
        if (!fast || fastBody[b] && a>b) continue;
        const dy=bodyCenterY(b)-bodyCenterY(a), square=flat+dy*dy;
        if (square>=reach*reach) continue;
        const d=Math.sqrt(square), nx=d>.001 ? dx/d : 1, ny=d>.001 ? dy/d : 0, nz=d>.001 ? dz/d : 0;
        const approach=(vx[b]-vx[a])*nx+(vy[b]-vy[a])*ny+(vz[b]-vz[a])*nz;
        if (approach>=-2.3) continue;
        const restitution=Math.min(BODY_BOUNCE[species[a]],BODY_BOUNCE[species[b]])*.85;
        const impulse=-(1+restitution)*approach/(1/BODY_MASS[species[a]]+1/BODY_MASS[species[b]]);
        impulseBody(a,-impulse*nx,-impulse*ny,-impulse*nz,-nx,-nz);
        impulseBody(b,impulse*nx,impulse*ny,impulse*nz,nx,nz);
        const px=mix(x[a],x[b],.5), pz=mix(z[a],z[b],.5);
        combatStats.chainHits++;
        addEffect(3,px,mix(bodyCenterY(a),bodyCenterY(b),.5),pz);
        simulationHooks.playSfx(SFX_BONE,px,pz);
      }
    }
  }
}

/**
 * @param {number} id
 */
function ogreFootfall(id) {
  const px=x[id], pz=z[id], cx=cellX[id], cz=cellZ[id];
  simulationHooks.shakeAt(px,pz,.069,5);
  simulationHooks.playSfx(SFX_STEP,px,pz);
  for (let gz=cz-1; gz<=cz+1; gz++) for (let gx=cx-1; gx<=cx+1; gx++) {
    for (let other=hashHeadAt(gx,gz); other!==-1; other=hashNext[other]) {
      if (other===id || isBoss(species[other]) || cellX[other]!==gx || cellZ[other]!==gz) continue;
      const dx=x[other]-px, dz=z[other]-pz, d=Math.hypot(dx,dz);
      if (d<.02 || d>1.95 || Math.abs(y[other]-y[id])>.8) continue;
      const nx=dx/d, nz=dz/d, force=135*(1-d/2.15);
      if (force>30) impulseBody(other,force*nx,force*.23,force*nz,nx,nz);
    }
  }
}

/**
 * @param {number} id
 * @param {number} action
 * @param {number} tx
 * @param {number} tz
 * @param {number} ty
 */
function startSkill(id, action, tx, tz, ty) {
  skill[id]=action;
  state[id]=ATTACK;
  animTimer[id]=strike[id]=0;
  const face=yaw[id]=Math.atan2(tx-x[id],tz-z[id]);
  vx[id]=vz[id]=0;
  if (action===SLAM) {
    const s=Math.sin(face), c=Math.cos(face);
    aimX[id]=x[id]+c*OGRE_CLUB_X+s*OGRE_CLUB_Z;
    aimZ[id]=z[id]-s*OGRE_CLUB_X+c*OGRE_CLUB_Z;
  } else if (action===SMASH || action===SWEEP) {
    const reach=action===SMASH ? 1.08 : 1.5;
    aimX[id]=x[id]+Math.sin(face)*reach;
    aimZ[id]=z[id]+Math.cos(face)*reach;
  } else if (action===STOMP) {
    aimX[id]=x[id];
    aimZ[id]=z[id];
    specialCooldown[id]=mix(BALANCE.orc.stompCooldownMin,BALANCE.orc.stompCooldownMax,slotNoise(id+1+(5+patterns[id]++)*CAPACITY));
  } else if (action===UPHEAVAL) {
    aimX[id]=x[id]+Math.sin(face)*1.95;
    aimZ[id]=z[id]+Math.cos(face)*1.95;
    specialCooldown[id]=mix(BALANCE.ogreBoss.upheavalCooldownMin,BALANCE.ogreBoss.upheavalCooldownMax,slotNoise(id+1+(7+patterns[id]++)*CAPACITY));
  } else if (action===CLOBBER) {
    aimX[id]=x[id]+Math.sin(face)*2.45;
    aimZ[id]=z[id]+Math.cos(face)*2.45;
  } else if (action===WING_BUFFET || action===TAIL_SWIPE) {
    aimX[id]=x[id];
    aimZ[id]=z[id];
  } else {
    aimX[id]=tx;
    aimZ[id]=tz;
  }
  aimY[id]=ty;
  if (action===LEAP) {
    launchX[id]=x[id]; launchY[id]=y[id]; launchZ[id]=z[id];
    leapCooldown[id]=7.2;
  }
}

/**
 * @param {number} id
 * @param {number} target
 * @param {number} tx
 * @param {number} tz
 * @param {number} dt
 */
function advanceSkill(id, target, tx, tz, dt) {
  const action=skill[id], age=animTimer[id]+=dt, contact=SKILL_CONTACT[action];
  if (action===LEAP && age>=LEAP_WINDUP && !strike[id]) {
    const t=clamp((age-LEAP_WINDUP)/LEAP_FLIGHT,0,1);
    const floor=sampleTerrainHeightAndNormal(aimX[id],aimZ[id]);
    const px=mix(launchX[id],aimX[id],t), pz=mix(launchZ[id],aimZ[id],t);
    x[id]=px; z[id]=pz;
    vx[id]=t<1 ? (aimX[id]-launchX[id])/LEAP_FLIGHT : 0;
    vz[id]=t<1 ? (aimZ[id]-launchZ[id])/LEAP_FLIGHT : 0;
    vy[id]=t<1 ? (floor-launchY[id]+13.6*(1-2*t))/LEAP_FLIGHT : 0;
    const arc=mix(launchY[id],floor,t)+13.6*t*(1-t);
    y[id]=Math.max(sampleTerrainHeightAndNormal(px,pz)+GROUND_SKIN,arc);
  }
  if ((action===THROW || action===SHOOT || action===CAST) && !strike[id]) {
    if (team[id]===FRIEND && !isLiveWildTarget(target)) {
      state[id]=IDLE;
      skill[id]=0;
      return;
    }
    const targetY=target<0 ? player.y+1.05 : bodyCenterY(target);
    const tracking=dt*8;
    aimX[id]=mix(aimX[id],tx,tracking);
    aimZ[id]=mix(aimZ[id],tz,tracking);
    aimY[id]=mix(aimY[id],targetY,tracking);
    yaw[id]+=wrapAngle(Math.atan2(aimX[id]-x[id],aimZ[id]-z[id])-yaw[id])*dt*9;
  }
  if (!strike[id] && age>=contact) {
    strike[id]=1;
    skillQueue[skillCount++]=id;
  }
  if (age>=SKILL_DURATION[action]) {
    state[id]=IDLE;
    timer[id]=(action===SHOOT || action===CAST)
      ? SKILL_COOLDOWN[action]*(.8+.4*slotNoise(id+1+(3+patterns[id]++)*CAPACITY))
      : SKILL_COOLDOWN[action]+id%11*.043;
  }
}

/**
 * @param {number} dt
 * @param {(id: number, dt: number) => void} stepWyvern
 */
function stepAgents(dt, stepWyvern) {
  hitCount = skillCount = 0;
  for (let i=0; i<unitPool.activeCount; i++) {
    const id = active[i], type = kind[id];
    if (type === CORPSE) {
      timer[id] += dt;
      if (timer[id] >= CORPSE_LIFE) { releaseAgent(id); i--; }
      continue;
    }
    const creature=species[id], boss=isBoss(creature);
    if (boss) {
      barHp[id]=mix(barHp[id],clamp(hp[id]/(type===WILD ? WILD_HP[creature] : RISEN_HP[creature]),0,1),dt*10);
      leapCooldown[id]=Math.max(0,leapCooldown[id]-dt);
    }
    if (specialCooldown[id] > 0) specialCooldown[id] = Math.max(0, specialCooldown[id] - dt);
    if (invulnTimer[id] > 0) invulnTimer[id] = Math.max(0, invulnTimer[id] - dt);
    if (state[id] === RISING) {
      animTimer[id] += dt;
      if (animTimer[id] < RISE_TIME) continue;
      state[id] = IDLE;
    }
    timer[id] = Math.max(0,timer[id]-dt);
    if (creature === WYVERN) {
      if (tumble[id]) continue;
      stepWyvern(id, dt);
      continue;
    }
    if (tumble[id]) continue;
    retarget[id] -= dt;
    const px=x[id], pz=z[id], enemy=type===WILD;
    const goblin=creature===GOBLIN, ogre=creature===OGRE, orc=creature===ORC, brute=creature===BRUTE, ranged=isRanged(creature);
    const canHitAir = ranged || creature === GOLEM;
    const targetRange=creature===GOLEM ? 30 : ranged ? 27 : (ogre || brute) ? 21 : orc ? 17 : 15;
    const playerDist = distance2(px-player.x,pz-player.z);
    const playerDistance = Math.sqrt(playerDist);
    const maxAggro = targetRange + BALANCE.aggro.allyBonusRange;
    const allyEngRange = creature===GOLEM ? 56 : brute ? 54 : ranged ? 52 : ogre ? 50 : 46;
    const allyLeash = 72;
    const aggroRange = enemy
      ? (playerDistance < BALANCE.aggro.playerThreatMin
          ? playerDistance
          : Math.min(maxAggro, playerDistance / BALANCE.aggro.allyBias))
      : (playerDistance <= allyLeash ? allyEngRange : 18);
    let target = targetId[id];
    const keepRange = enemy ? aggroRange + 2 : allyEngRange + 6;
    const outOfLeash = !enemy && target >= 0 && (playerDistance > allyLeash + 6 || distance2(x[target]-player.x, z[target]-player.z) > (allyLeash + 4)*(allyLeash + 4));
    if (target >= 0 && (outOfLeash || !team[target] || team[target] === team[id] || (!canHitAir && isFlyingWyvern(target)) || distance2(x[target]-px,z[target]-pz) > keepRange*keepRange)) {
      target = -1;
    }
    const farUnit = playerDistance > 105;
    const midUnit = playerDistance > 45;
    const doSteer = farUnit ? (((simulation.tick + id) & 3) === 0) : midUnit ? (((simulation.tick + id) & 1) === 0) : true;
    if (state[id] !== ATTACK && retarget[id] <= 0 && (!farUnit || doSteer)) {
      target = nearestEnemy(id, aggroRange, enemy ? 0 : allyLeash, canHitAir);
      retarget[id] = target < 0 ? .23 + id%17*.015 : .37 + id%13*.019;
    }
    targetId[id] = target;
    let tx = player.x, tz = player.z;
    const fighting = target >= 0 || enemy;
    if (target >= 0) {
      tx = x[target] + vx[target]*.09;
      tz = z[target] + vz[target]*.09;
    } else if (!enemy) {
      const slot = formation[id], orbit = slot*2.39996323 + simulation.time*(type === RISEN ? .29 : .19);
      const radius = (type === RISEN ? 2.6 : 3.2) + .75*Math.sqrt(slot%100);
      tx += Math.sin(orbit)*radius;
      tz += Math.cos(orbit)*radius;
    }
    let dx = tx-px, dz = tz-pz;
    const dist=Math.hypot(dx,dz);
    const rangedCombat=ranged && fighting, archer=creature===ARCHER;
    const rangeError=rangedCombat ? dist-((archer ? 17.5 : 15.5)+rangedOffset[id]*(archer ? 3.5 : 2.8)) : 0;
    const reach=ogre ? 4.65 : brute ? 5.0 : creature===GOLEM ? 6 : orc ? BALANCE.orc.meleeCleaveRadius : goblin ? 1.13 : type===MINION ? 1.55 : 1.48;
    if (dist>.025 && !((boss || ranged) && state[id]===ATTACK)) {
      yaw[id]+=wrapAngle(Math.atan2(dx,dz)-yaw[id])*Math.min(1,dt*(boss ? 7 : 12));
    }
    if (fighting && timer[id]<=0 && state[id]!==ATTACK) {
      let action=0;
      if (ogre) {
        if (dist<=reach) action=patterns[id]++%2 ? SWEEP : SLAM;
        else if (enemy && dist>=7 && dist<=16 && !leapCooldown[id]) action=LEAP;
      } else if (brute) {
        if (dist<=5.6 && specialCooldown[id]<=0) action=UPHEAVAL;
        else if (dist<=reach) action=CLOBBER;
      } else if (creature===GOLEM) {
        if (dist<=reach) action=SMASH;
        else if (dist>=10 && dist<=26) action=THROW;
      } else if (orc) {
        if (dist<=BALANCE.orc.stompTriggerRange && specialCooldown[id]<=0) action=STOMP;
        else if (dist<=reach) {
          state[id]=ATTACK; skill[id]=0;
          animTimer[id]=strike[id]=0;
        }
      } else if (ranged) {
        const min = archer ? 3.5 : 3.2, max = archer ? 28.0 : 25.5;
        if (dist >= min && dist <= max) action = archer ? SHOOT : CAST;
      } else if (dist<=reach) {
        state[id]=ATTACK; skill[id]=0;
        animTimer[id]=strike[id]=0;
      }
      if (action) startSkill(id,action,tx,tz,target<0 ? player.y+1.05 : bodyCenterY(target));
    }
    if ((boss || ranged || (orc && skill[id]===STOMP)) && state[id]===ATTACK) {
      advanceSkill(id,target,tx,tz,dt);
      continue;
    }
    let speed = brute ? (enemy ? 1.56 : 1.78) : ogre ? (enemy ? 1.95 : 2.25) : boss ? 1.67 : ranged ? 4.3 :
      orc ? (enemy ? 4.35 : 4.65) : goblin ? (enemy ? 5.85 : 6.1) : type === MINION ? 3.25 : enemy ? 4.65 : 5.15;
    simulationHooks.sampleWaterAt(px, pz, waterSample);
    const wDepth = waterSample[0], wFlowX = waterSample[2], wFlowZ = waterSample[3];
    if (wDepth > 0.45) speed *= boss ? 0.94 : 0.88;
    let strafe=0;
    if (!fighting) speed*=clamp((dist-.3)*.66,0,1);
    else if (rangedCombat) {
      speed*=clamp(rangeError*.52,-.78,1);
      const error=Math.abs(rangeError);
      if (dist >= 4.0 && dist <= (archer ? 27 : 24.5)) {
        strafe = 1.65 * (1 - smoothstep(2.5, 9.0, error) * 0.65) * Math.sin(simulation.time * strafeRate[id] + strafePhase[id]);
      }
    } else if (dist<reach*.82) speed=0;
    if (state[id]===ATTACK) {
      animTimer[id]+=dt;
      const contact=orc ? .24 : goblin ? .14 : .22;
      speed=type===MINION ? .34 : animTimer[id]<contact ? (goblin ? 3.55 : orc ? 2.45 : 3.05) : .42;
      if (!strike[id] && animTimer[id]>=contact) {
        strike[id]=1;
        if (dist<=reach+.32 && (target>=0 ? Math.abs(y[target]-y[id])<2.1 : enemy && playerMotion.grounded)) {
          const cx=mix(px,tx,.67), cz=mix(pz,tz,.67);
          addEffect(3,cx,sampleTerrainHeightAndNormal(cx,cz)+.65,cz);
          simulationHooks.playSfx(goblin || orc ? SFX_DAGGER : type===MINION ? SFX_BONE : SFX_BITE,cx,cz);
          if (creature===WOLF && target>=0) {
            const nx=Math.sin(yaw[id]), nz=Math.cos(yaw[id]);
            impulseBody(target,nx*99,37,nz*99,nx,nz);
          }
          const primaryDmg = orc ? (enemy ? BALANCE.orc.meleeDamageWild : BALANCE.orc.meleeDamageRisen) :
            goblin ? (enemy ? 9 : 17) : type===MINION ? 24 : enemy ? 12 : 21;
          hitTarget[hitCount]=target;
          hitDamage[hitCount++]=primaryDmg;
          if (orc) {
            const fx=Math.sin(yaw[id]), fz=Math.cos(yaw[id]), cleaveR=BALANCE.orc.meleeCleaveRadius;
            let extra=0;
            for (let gz=cellZ[id]-1; gz<=cellZ[id]+1 && extra<2; gz++) {
              for (let gx=cellX[id]-1; gx<=cellX[id]+1 && extra<2; gx++) {
                for (let other=hashHeadAt(gx,gz); other!==-1 && extra<2; other=hashNext[other]) {
                  if (other===target || cellX[other]!==gx || cellZ[other]!==gz || !team[other] || team[other]===team[id]) continue;
                  const odx=x[other]-px, odz=z[other]-pz, od=Math.hypot(odx,odz);
                  if (od>cleaveR+.25 || odx*fx+odz*fz<od*.25 || Math.abs(y[other]-y[id])>2.1) continue;
                  hitTarget[hitCount]=other;
                  hitDamage[hitCount++]=Math.round(primaryDmg*.7);
                  extra++;
                }
              }
            }
          }
        }
      }
      if (creature===WOLF && animTimer[id]>=contact) {
        wakeBody(id);
        vx[id]=Math.sin(yaw[id])*7.5; vy[id]=1.3; vz[id]=Math.cos(yaw[id])*7.5;
        timer[id]=.55;
      }
      if (animTimer[id]>=(orc ? .56 : goblin ? .32 : .48)) {
        state[id]=RUN;
        timer[id]=orc ? (enemy ? .68 : .50) : goblin ? (enemy ? .44 : .31) : enemy ? .65 : .42;
      }
    } else state[id]=Math.abs(speed)+Math.abs(strafe)>.18 ? RUN : IDLE;
    if (tumble[id]) continue;
    const length=Math.max(.1,dist), tangentX=rangedCombat ? dz/length : 0, tangentZ=rangedCombat ? -dx/length : 0;
    const inv=speed/length;
    dx=dx*inv+tangentX*strafe;
    dz=dz*inv+tangentZ*strafe;
    if (doSteer) {
      const cx = cellX[id], cz = cellZ[id];
      let sx = 0, sz = 0;
      for (let gz=cz-1; gz<=cz+1; gz++) for (let gx=cx-1; gx<=cx+1; gx++) {
        for (let other=hashHeadAt(gx,gz); other!==-1; other=hashNext[other]) {
          if (other===id || !team[other] || cellX[other]!==gx || cellZ[other]!==gz || Math.abs(y[other]-y[id])>1.65) continue;
          const ax = px-x[other], az = pz-z[other], d = ax*ax+az*az;
          const sameTeam=team[other]===team[id], rangedPair=ranged && sameTeam && isRanged(species[other]);
          const radius=boss || isBoss(species[other]) ? 2.05 : rangedPair ? 1.68 : sameTeam ? 1.23 : .81;
          if (d >= radius*radius) continue;
          if (d < .00001) { sx += id > other ? 1.8 : -1.8; continue; }
          const push = (radius/Math.sqrt(d)-1)*5.2;
          sx += ax*push;
          sz += az*push;
          if (rangedPair && rangedCombat) {
            const lateral=(ax*tangentX+az*tangentZ)*push*.45;
            sx+=tangentX*lateral;
            sz+=tangentZ*lateral;
          }
        }
      }
      if (playerDist < 1.21 && playerDist > .00001) {
        const push = (1.1/Math.sqrt(playerDist)-1)*4;
        sx += (px-player.x)*push;
        sz += (pz-player.z)*push;
      }
      const steer = Math.min(1,dt*(farUnit ? 22 : midUnit ? 16 : 10));
      const maxSep = Math.max(1.4, Math.abs(speed) * 0.72 + (rangedCombat ? 1.2 : 0.4));
      const separationLimit = Math.max(1, Math.hypot(sx, sz) / maxSep);
      let sepX = sx / separationLimit, sepZ = sz / separationLimit;
      if (fighting && !rangedCombat && Math.abs(speed) > 0.5) {
        const gLen2 = dx * dx + dz * dz;
        if (gLen2 > 0.04) {
          const opp = (sepX * dx + sepZ * dz) / gLen2;
          if (opp < 0) {
            const flankSign = (id & 1) ? 1 : -1;
            sepX -= dx * opp * 0.65;
            sepZ -= dz * opp * 0.65;
            sepX += -dz * flankSign * Math.min(1.4, -opp * 0.55);
            sepZ += dx * flankSign * Math.min(1.4, -opp * 0.55);
          }
        }
      }
      vx[id] += (dx + sepX - vx[id]) * steer;
      vz[id] += (dz + sepZ - vz[id]) * steer;
    }
    const flowDrift = wDepth > 0.30 ? (boss ? 0.08 : 0.16) : 0;
    let driftX = wFlowX * flowDrift, driftZ = wFlowZ * flowDrift;
    const driftCap = 0.35 * Math.max(1.5, Math.abs(speed));
    const driftSpd = Math.hypot(driftX, driftZ);
    if (driftSpd > driftCap) { const k = driftCap / driftSpd; driftX *= k; driftZ *= k; }
    let nextX = px + (vx[id] + driftX) * dt;
    let nextZ = pz + (vz[id] + driftZ) * dt;
    const hit=resolveStaticCollision(nextX,nextZ,boss ? BODY_RADIUS[creature]*.88 : BODY_RADIUS[creature]*.75,vx[id],vz[id],dx,dz,slideOut);
    x[id]=hit[0];
    z[id]=hit[1];
    vx[id]=hit[2];
    vz[id]=hit[3];
    const floorNow=sampleTerrainHeightAndNormal(x[id],z[id]);
    if (y[id] > floorNow + 0.55) {
      wakeBody(id);
      vy[id] = Math.min(vy[id], -0.5);
    } else {
      y[id]=floorNow+GROUND_SKIN;
    }
    const speedNow=Math.hypot(vx[id],vz[id]), oldPhase=phase[id];
    phase[id]=(oldPhase+dt*(boss ? speedNow*2.05 : 2.1+speedNow*2.85))%TAU;
    if (!farUnit && wDepth > 0.12 && speedNow > 1.25 && Math.floor(simulation.time*5+id)!==Math.floor((simulation.time-dt)*5+id)) {
      simulationHooks.emitGpuBurst(x[id], waterSample[1] > -1e5 ? waterSample[1] + 0.04 : RIVER_WATER_Y + 0.04, z[id], 3, 3);
    }
    if (boss && speedNow>.75 && (oldPhase<Math.PI)!==(phase[id]<Math.PI)) ogreFootfall(id);
  }
  // Apply all hits before releasing any slots, including simultaneous strikes.
  for (let i=0; i<hitCount; i++) {
    const target = hitTarget[i];
    if (target < 0) simulationHooks.hitPlayer(hitDamage[i]);
    else if (team[target] && invulnTimer[target] <= 0) hp[target] -= hitDamage[i];
  }
  for (let i=0; i<hitCount; i++) {
    const id = hitTarget[i];
    if (id >= 0 && team[id] && hp[id] <= 0) damageAgent(id,0);
  }
}

/**
 * @param {number} caster
 */
function clobberAt(caster) {
  const side=team[caster], cx=aimX[caster], cz=aimZ[caster], py=y[caster];
  const r=BALANCE.ogreBoss.clubRadius, r2=r*r;
  const baseDmg=side===HOSTILE ? BALANCE.ogreBoss.clubDamageWild : BALANCE.ogreBoss.clubDamageRisen;
  let count=0;
  for (let gz=Math.floor((cz-r)/CELL); gz<=Math.floor((cz+r)/CELL); gz++) {
    for (let gx=Math.floor((cx-r)/CELL); gx<=Math.floor((cx+r)/CELL); gx++) {
      for (let other=hashHeadAt(gx,gz); other!==-1; other=hashNext[other]) {
        if (other===caster || cellX[other]!==gx || cellZ[other]!==gz || !team[other] || team[other]===side) continue;
        if (distance2(x[other]-cx,z[other]-cz)>r2 || Math.abs(y[other]-py)>2.6) continue;
        knockupTargets[count++]=other;
      }
    }
  }
  const fx=Math.sin(yaw[caster]), fz=Math.cos(yaw[caster]);
  for (let i=0; i<count; i++) {
    const other=knockupTargets[i];
    const dx=x[other]-cx, dz=z[other]-cz, d=Math.hypot(dx,dz);
    const nx=d>.02 ? dx/d : fx, nz=d>.02 ? dz/d : fz;
    const allyHit=side===HOSTILE && team[other]===FRIEND;
    const fade=1-smoothstep(r*.25,r,d)*.55;
    const force=BALANCE.ogreBoss.clubForce*fade*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
    impulseBody(other,nx*force+fx*force*.28,force*.36,nz*force+fz*force*.28,nx,nz);
    damageAgent(other,baseDmg*fade*(allyHit ? BALANCE.allyAoe.damageMult : 1));
  }
  if (side===HOSTILE && camera.mode!==2) {
    const dx=player.x-cx, dz=player.z-cz, d=Math.hypot(dx,dz);
    if (d<=r && Math.abs(player.y-py)<2.6) {
      simulationHooks.pushPlayer(d>.02 ? dx/d : fx,d>.02 ? dz/d : fz,6.5*(1-d/r*.55),2.2,Math.round(baseDmg*.55));
    }
  }
  damagePropsInRadius(cx,cz,3.0,65,360);
  damageBridgeInRadius(cx,cz,3.0,65);
  simulationHooks.emitGpuBurst(cx,sampleTerrainHeightAndNormal(cx,cz)+.35,cz,8,4);
  simulationHooks.playSfx(SFX_SWEEP,cx,cz);
  simulationHooks.shakeAt(cx,cz,.12,7);
}

/**
 * @param {number} caster
 */
function wingBuffetAt(caster) {
  const side=team[caster], risen=side===FRIEND, px=x[caster], pz=z[caster], py=y[caster];
  const fx=Math.sin(yaw[caster]), fz=Math.cos(yaw[caster]);
  const r=BALANCE.wyvern.wingBuffetRadius, r2=r*r;
  const dmg=risen ? BALANCE.wyvern.wingBuffetDamageRisen : BALANCE.wyvern.wingBuffetDamageWild;
  let count=0;
  for (let gz=Math.floor((pz-r)/CELL); gz<=Math.floor((pz+r)/CELL); gz++) {
    for (let gx=Math.floor((px-r)/CELL); gx<=Math.floor((px+r)/CELL); gx++) {
      for (let other=hashHeadAt(gx,gz); other!==-1; other=hashNext[other]) {
        if (other===caster || cellX[other]!==gx || cellZ[other]!==gz || !team[other] || team[other]===side) continue;
        const dx=x[other]-px, dz=z[other]-pz, d2=dx*dx+dz*dz;
        if (d2>r2 || Math.abs(y[other]-py)>2.8) continue;
        const d=Math.sqrt(d2);
        if (d>.2 && (dx*fx+dz*fz)/d<BALANCE.wyvern.wingBuffetArcCos) continue;
        knockupTargets[count++]=other;
      }
    }
  }
  for (let i=0; i<count; i++) {
    const other=knockupTargets[i];
    const dx=x[other]-px, dz=z[other]-pz, d=Math.hypot(dx,dz);
    const nx=d>.05 ? dx/d : fx, nz=d>.05 ? dz/d : fz;
    const allyHit=side===HOSTILE && team[other]===FRIEND;
    const fade=1-smoothstep(r*.25,r,d)*.48;
    const force=BALANCE.wyvern.wingBuffetForce*fade*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
    impulseBody(other,nx*force+fx*force*.35,force*.34,nz*force+fz*force*.35,nx,nz);
    damageAgent(other,dmg*fade*(allyHit ? BALANCE.allyAoe.damageMult : 1));
  }
  if (side===HOSTILE && camera.mode!==2) {
    const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
    if (d<=r && Math.abs(player.y-py)<2.8 && (d<.3 || (dx*fx+dz*fz)/d>=BALANCE.wyvern.wingBuffetArcCos)) {
      simulationHooks.pushPlayer(d>.05 ? dx/d : fx,d>.05 ? dz/d : fz,8.5*(1-d/r*.45),2.4,Math.round(dmg*.55));
    }
  }
  addEffect(risen ? 7 : 6,px,py+.05,pz,yaw[caster]);
  simulationHooks.emitGpuBurst(px+fx*2.0,py+1.35,pz+fz*2.0,18,10,fx,.25,fz,2.2);
  simulationHooks.shakeAt(px,pz,.14,9);
  simulationHooks.playSfx(SFX_WYV_WING,px,pz);
}

/**
 * @param {number} caster
 */
function tailSwipeAt(caster) {
  const side=team[caster], risen=side===FRIEND, px=x[caster], pz=z[caster], py=y[caster];
  const fx=Math.sin(yaw[caster]), fz=Math.cos(yaw[caster]);
  const r=BALANCE.wyvern.tailSwipeRadius, r2=r*r;
  const dmg=risen ? BALANCE.wyvern.tailSwipeDamageRisen : BALANCE.wyvern.tailSwipeDamageWild;
  let count=0;
  for (let gz=Math.floor((pz-r)/CELL); gz<=Math.floor((pz+r)/CELL); gz++) {
    for (let gx=Math.floor((px-r)/CELL); gx<=Math.floor((px+r)/CELL); gx++) {
      for (let other=hashHeadAt(gx,gz); other!==-1; other=hashNext[other]) {
        if (other===caster || cellX[other]!==gx || cellZ[other]!==gz || !team[other] || team[other]===side) continue;
        const dx=x[other]-px, dz=z[other]-pz, d2=dx*dx+dz*dz;
        if (d2>r2 || Math.abs(y[other]-py)>2.6) continue;
        const d=Math.sqrt(d2);
        if (d>=2.4 && (dx*fx+dz*fz)/d>BALANCE.wyvern.tailSwipeArcCos) continue;
        knockupTargets[count++]=other;
      }
    }
  }
  for (let i=0; i<count; i++) {
    const other=knockupTargets[i];
    const dx=x[other]-px, dz=z[other]-pz, d=Math.hypot(dx,dz);
    const nx=d>.05 ? dx/d : -fz, nz=d>.05 ? dz/d : fx;
    const tx=-nz, tz=nx;
    const allyHit=side===HOSTILE && team[other]===FRIEND;
    const fade=1-smoothstep(r*.25,r,d)*.45;
    const force=BALANCE.wyvern.tailSwipeForce*fade*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
    impulseBody(other,nx*force*.78+tx*force*.48,force*.30,nz*force*.78+tz*force*.48,nx,nz);
    damageAgent(other,dmg*fade*(allyHit ? BALANCE.allyAoe.damageMult : 1));
  }
  if (side===HOSTILE && camera.mode!==2) {
    const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
    if (d<=r && Math.abs(player.y-py)<2.6 && (d<2.4 || (dx*fx+dz*fz)/d<=BALANCE.wyvern.tailSwipeArcCos)) {
      simulationHooks.pushPlayer(d>.05 ? dx/d : -fz,d>.05 ? dz/d : fx,6.8*(1-d/r*.45),2.1,Math.round(dmg*.55));
    }
  }
  addEffect(risen ? 10 : 8,px-fx*1.4,py+.08,pz-fz*1.4);
  simulationHooks.emitGpuBurst(px-fx*2.2,py+1.0,pz-fz*2.2,12,4,0,.25,0,1.4);
  simulationHooks.shakeAt(px,pz,.12,8);
  simulationHooks.playSfx(SFX_SWEEP,px,pz);
}

function resolveSkills() {
  for (let i=0; i<skillCount; i++) {
    const id=skillQueue[i], action=skill[id], side=team[id];
    if (!side) continue;
    if (action===SWEEP) sweepAt(id);
    else if (action===SLAM) blastAt(aimX[id],aimZ[id],3.15,.65,535,side,id,SLAM);
    else if (action===LEAP) blastAt(x[id],z[id],3.65,.58,610,side,id,LEAP);
    else if (action===SMASH) blastAt(aimX[id],aimZ[id],4.85,1.63,890,side,id,SMASH);
    else if (action===STOMP) {
      knockupAt(x[id],z[id],BALANCE.orc.stompRadius,
        side===HOSTILE ? BALANCE.orc.stompDamageWild : BALANCE.orc.stompDamageRisen,
        BALANCE.orc.stompUpVel,BALANCE.orc.stompRadialVel,side,id,false);
    } else if (action===UPHEAVAL) {
      const ox=aimX[id], oz=aimZ[id];
      knockupAt(ox,oz,BALANCE.ogreBoss.upheavalRadius,
        side===HOSTILE ? BALANCE.ogreBoss.upheavalDamageWild : BALANCE.ogreBoss.upheavalDamageRisen,
        BALANCE.ogreBoss.upheavalUpVel,BALANCE.ogreBoss.upheavalRadialVel,side,id,true);
      cutCrater(ox,oz,BALANCE.ogreBoss.upheavalCraterRadius,BALANCE.ogreBoss.upheavalCraterDepth);
      settleCrater(ox,oz,BALANCE.ogreBoss.upheavalCraterRadius);
      emitDebris(ox,oz,3.8,28,7.2);
      damagePropsInRadius(ox,oz,5.6,BALANCE.ogreBoss.upheavalPropDamage,620);
      damageBridgeInRadius(ox,oz,5.4,BALANCE.ogreBoss.upheavalPropDamage);
    } else if (action===CLOBBER) clobberAt(id);
    else if (action===WING_BUFFET) wingBuffetAt(id);
    else if (action===TAIL_SWIPE) tailSwipeAt(id);
    else launchMobShot(id,action);
  }
}

/**
 * @param {number} px
 * @param {number} pz
 * @param {number} radius
 */
function regroundArea(px,pz,radius) {
  const square=radius*radius;
  regroundPortals(px, pz, square);
  for (let i=0; i<unitPool.activeCount; i++) {
    const id=active[i];
    if (distance2(x[id]-px,z[id]-pz)>=square) continue;
    const floor=sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN;
    if (kind[id]===CORPSE) {
      const wasSleeping=sleepFlag[id];
      wakeBody(id,true);
      if (wasSleeping) updateSupport(id);
      y[id]=Math.max(y[id],floor);
    } else if (tumble[id] || isFlyingWyvern(id) || state[id]===ATTACK && skill[id]===LEAP && !strike[id] && animTimer[id]>=LEAP_WINDUP) {
      y[id]=Math.max(y[id],floor);
    } else y[id]=floor;
  }
  if (distance2(player.x-px,player.z-pz)<square) {
    const floor=sampleTerrainHeightAndNormal(player.x,player.z);
    player.y=playerMotion.grounded ? floor : Math.max(player.y,floor);
    simulationHooks.updateCamera();
  }
}

/**
 * @param {number} px
 * @param {number} pz
 * @param {number} radius
 * @param {number} depth
 */
function cutCrater(px,pz,radius,depth) {
  const ox = worldOrigin.originX, oz = worldOrigin.originZ;
  const reach=radius*1.24;
  const loX=Math.floor((px+ox-reach)/DELTA_CELL), loZ=Math.floor((pz+oz-reach)/DELTA_CELL);
  const hiX=Math.ceil((px+ox+reach)/DELTA_CELL), hiZ=Math.ceil((pz+oz+reach)/DELTA_CELL);
  for (let iz=loZ; iz<=hiZ; iz++) for (let ix=loX; ix<=hiX; ix++) {
    const d=Math.hypot(ix*DELTA_CELL-(px+ox),iz*DELTA_CELL-(pz+oz))/radius;
    if (d>=1.24) continue;
    const bowl=1-smoothstep(.05,.99,d);
    const e=clamp((d-.68)/.56,0,1), rim=(4*e*(1-e))**2;
    const old=deltaAtWorldCell(ix,iz);
    writeDeltaWorld(ix,iz,old-depth*bowl+Math.min(.29,depth*.15)*rim);
  }
  deltaState.craterCount++;
  simulationHooks.syncWaterTerrain(px,pz,reach);
  wakeDebrisInRadius(px,pz,reach+2.5);
  regroundArea(px,pz,reach+.6);
}

/**
 * @param {number} px
 * @param {number} pz
 * @param {number} radius
 */
function settleCrater(px,pz,radius) {
  const ox=worldOrigin.originX, oz=worldOrigin.originZ;
  const reach=radius*1.24+.75, gx=(px+ox)/DELTA_CELL, gz=(pz+oz)/DELTA_CELL;
  const loX=Math.floor(gx-reach/DELTA_CELL), loZ=Math.floor(gz-reach/DELTA_CELL);
  const hiX=Math.ceil(gx+reach/DELTA_CELL), hiZ=Math.ceil(gz+reach/DELTA_CELL);
  const width=hiX-loX+1;
  if (width* (hiZ-loZ+1) > settlePatch.length) return;
  for (let iz=loZ; iz<=hiZ; iz++) for (let ix=loX; ix<=hiX; ix++) {
    const east=deltaAtWorldCell(ix+1,iz), west=deltaAtWorldCell(ix-1,iz);
    const north=deltaAtWorldCell(ix,iz+1), south=deltaAtWorldCell(ix,iz-1);
    const old=deltaAtWorldCell(ix,iz), average=(east+west+north+south)*.25;
    const smooth=mix(old,average,.35);
    const weight=1-smoothstep(reach-.7,reach,Math.hypot((ix-gx)*DELTA_CELL,(iz-gz)*DELTA_CELL));
    const floor=Math.min(east,west,north,south)-.19, cap=Math.max(east,west,north,south)+.12;
    settlePatch[(iz-loZ)*width+ix-loX]=mix(old,clamp(smooth,floor,cap),weight);
  }
  for (let iz=loZ; iz<=hiZ; iz++) for (let ix=loX; ix<=hiX; ix++) {
    writeDeltaWorld(ix,iz,settlePatch[(iz-loZ)*width+ix-loX]);
  }
  simulationHooks.syncWaterTerrain(px,pz,reach);
  regroundArea(px,pz,reach+.4);
}

/**
 * @param {number} px
 * @param {number} pz
 * @param {number} radius
 * @param {number} depth
 * @param {number} power
 * @param {number} side
 * @param {number} [caster]
 * @param {number} [action]
 */
function blastAt(px,pz,radius,depth,power,side,caster=-1,action=0) {
  const i=nextBlast++%MAX_SHOCKS;
  blastAge[i]=blastPass[i]=0;
  blastX[i]=px; blastZ[i]=pz;
  blastRadius[i]=radius; blastPower[i]=power; blastTeam[i]=side; blastCaster[i]=caster; blastSkill[i]=action;
  blastHit.fill(0,i*(CAPACITY+1),(i+1)*(CAPACITY+1));
  cutCrater(px,pz,radius,depth);
  emitDebris(px,pz,radius,action===SMASH ? 40 : action===THROW ? 16 : action ? 24 : 34,power/84);
  const blastDmg = action===SMASH ? 145 : action===LEAP ? 120 : action===SLAM ? 110 : action===THROW ? 75 : 155;
  damagePropsInRadius(px,pz,radius*1.32,blastDmg,power);
  damageBridgeInRadius(px,pz,radius*1.25,blastDmg);
  if (simulationHooks.waterDepthAt(px,pz)>0.05) {
    simulationHooks.emitGpuBurst(px,RIVER_WATER_Y+0.08,pz,16,3);
    simulationHooks.playSfx(SFX_WATER_SPLASH,px,pz);
  } else {
    simulationHooks.emitGpuBurst(px,sampleTerrainHeightAndNormal(px,pz)+0.3,pz,action===SMASH ? 14 : 8,4);
  }
  simulationHooks.shakeAt(px,pz,action===THROW ? .11 : .24,radius*1.4);
  simulationHooks.playSfx(action===LEAP ? SFX_LEAP : action===SMASH || action===THROW ? SFX_ROCK_BREAK :
    action===SLAM ? SFX_SLAM : SFX_GRAVE,px,pz);
}

/**
 * @param {number} dt
 */
function stepBlasts(dt) {
  for (let i=0; i<MAX_SHOCKS; i++) {
    if (blastAge[i]<0) continue;
    const age=blastAge[i]+=dt, radius=blastRadius[i], px=blastX[i], pz=blastZ[i];
    if (age>SETTLE_TIME+.08) { blastAge[i]=-1; continue; }
    if (blastPass[i]<6 && age>=SETTLE_TIME*(blastPass[i]+1)/6) {
      blastPass[i]++;
      settleCrater(px,pz,radius);
    }
    const action=blastSkill[i], limit=shockReach(radius,action), front=Math.min(limit,SHOCK_SPEED*age);
    if (SHOCK_SPEED*(age-dt)>limit) continue;
    const offset=i*(CAPACITY+1), caster=blastCaster[i], side=blastTeam[i];
    const centerHeight=sampleTerrainHeightAndNormal(px,pz);
    for (let j=unitPool.activeCount-1; j>=0; j--) {
      const id=active[j];
      if (blastHit[offset+id] || id===caster || action && team[id]===side) continue;
      const dx=x[id]-px, dz=z[id]-pz, d2=dx*dx+dz*dz;
      if (d2>front*front) continue;
      blastHit[offset+id]=1;
      const d=Math.sqrt(d2), nx=d>.02 ? dx/d : Math.cos(id*2.4), nz=d>.02 ? dz/d : Math.sin(id*2.4);
      const fade=1-smoothstep(radius*.25,limit+.45,d);
      const floor=sampleTerrainHeightAndNormal(x[id],z[id]);
      if (isFlyingWyvern(id) && (y[id]-floor)>3.2) continue;
      const allyHit = side===HOSTILE && team[id]===FRIEND;
      const force=blastPower[i]*fade/(1+Math.max(0,y[id]-floor)*.31)*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
      const lift=clamp(.64+(floor-centerHeight)*.11,.45,.87);
      impulseBody(id,nx*force,lift*force,nz*force,nx,nz);
      if (team[id] && team[id]!==side) {
        const dmg = fade*(action===SMASH ? 65 : action===THROW ? 38 : action ? 42 : BALANCE.graveBlast.damage);
        damageAgent(id, allyHit ? dmg * BALANCE.allyAoe.damageMult : dmg);
      }
    }
    const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
    if (side===HOSTILE && !blastHit[offset+CAPACITY] && d<=front) {
      const push=8*(1-smoothstep(.7,limit+.3,d));
      blastHit[offset+CAPACITY]=1;
      simulationHooks.hitPlayer(Math.ceil(push*3.7));
      playerMotion.vx+=push*(d>.02 ? dx/d : Math.sin(camera.yaw));
      playerMotion.vz+=push*(d>.02 ? dz/d : -Math.cos(camera.yaw));
      player.vy=Math.max(player.vy,push*.57);
      playerMotion.grounded=false;
    }
  }
}

/**
 * @param {number} caster
 */
function sweepAt(caster) {
  const side=team[caster], px=x[caster], pz=z[caster], py=y[caster];
  const fx=Math.sin(yaw[caster]), fz=Math.cos(yaw[caster]);
  const direction=side===HOSTILE ? 1 : -1, nx=-fz*direction, nz=fx*direction;
  const reach=5.4;
  addEffect(side===HOSTILE ? 6 : 7,px,py,pz,yaw[caster]);
  simulationHooks.playSfx(SFX_SWEEP,px,pz);
  simulationHooks.shakeAt(px,pz,.10,7);
  for (let cz=Math.floor((pz-reach)/CELL); cz<=Math.floor((pz+reach)/CELL); cz++) {
    for (let cx=Math.floor((px-reach)/CELL); cx<=Math.floor((px+reach)/CELL); cx++) {
      for (let other=hashHeadAt(cx,cz); other!==-1; other=hashNext[other]) {
        if (cellX[other]!==cx || cellZ[other]!==cz || !team[other] || team[other]===side) continue;
        const dx=x[other]-px, dz=z[other]-pz, d=Math.hypot(dx,dz);
        if (d>reach || dx*fx+dz*fz<d*.13 || Math.abs(y[other]-py)>2.1) continue;
        const allyHit=side===HOSTILE && team[other]===FRIEND;
        const force=690*(1-smoothstep(2.3,reach+.4,d)*.68)*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
        impulseBody(other,nx*force+fx*force*.18,force*.31,nz*force+fz*force*.18,nx,nz);
        damageAgent(other, allyHit ? 37*BALANCE.allyAoe.damageMult : 37);
      }
    }
  }
  const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
  if (side===HOSTILE && d<reach && dx*fx+dz*fz>=d*.13 && Math.abs(player.y-py)<2.1) {
    simulationHooks.pushPlayer(nx,nz,12*(1-d/reach*.66),2.7,27);
  }
}

export {
  blastAt, GRAVE_RADIUS, knockupAt, cutCrater, settleCrater, nearestEnemy, advanceSkill,
  startSkill, resetCombatEffects, regroundArea, rebaseBlasts, stepAgents, hasQueuedSkills,
  resolveSkills, stepBlasts, stepBodies, combatStats, collideBodies, SKILL_CONTACT, MAX_SHOCKS,
  blastAge, blastRadius, blastSkill, shockReach, SHOCK_SPEED, blastX, blastZ, LEAP_WINDUP,
  clearBlastHitsForUnit,
};
