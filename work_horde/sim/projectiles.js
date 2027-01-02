// @ts-check
import {
  BOLT_CAP, EFFECT_CAP, FRIEND, THROW, SHOOT, HOSTILE, BALANCE, SFX_ROCK_THROW, SFX_ARROW,
  SFX_CAST, SFX_WYV_FIRE, BODY_RADIUS, GOLEM, BRUTE, WYVERN, CELL, BODY_CENTER, SFX_WATER_SPLASH,
  SFX_BONE, BOLT_SPEED, BOLT_LIFE, SFX_BOLT, CAPACITY, SFX_MAGIC, WILD, isBoss,
} from '../config/constants.js';
import { clamp, distance2, smoothstep, mix } from '../core/math.js';
import { player, simulationHooks, camera, waterSample, simulation, staff } from '../core/state.js';
import {
  damagePropsInRadius, hitStaticProp, damagePropByIdx, damageBridgeInRadius,
} from '../world/props.js';
import { sampleTerrainHeightAndNormal, RIVER_WATER_Y } from '../world/terrain.js';
import {
  targetId, team, isLiveWildTarget, yaw, x, z, y, aimX, aimY, aimZ, isFlyingWyvern, vx, vy, vz,
  hashHeadAt, hashNext, cellX, cellZ, species, bodyCenterY, tumble, support, impulseBody,
  damageAgent, unitPool, active, kind,
} from './units.js';

// Packed active indices share a fixed pool. Removal swaps the last shot into the current index.
const SHOT_CAP=1024;
const shotSlots=new Uint16Array(SHOT_CAP), shotKinds=new Uint16Array(4);
const shotX=new Float32Array(SHOT_CAP), shotY=new Float32Array(SHOT_CAP), shotZ=new Float32Array(SHOT_CAP);
const shotVX=new Float32Array(SHOT_CAP), shotVY=new Float32Array(SHOT_CAP), shotVZ=new Float32Array(SHOT_CAP);
const shotAge=new Float32Array(SHOT_CAP), shotLife=new Float32Array(SHOT_CAP);
const shotType=new Uint8Array(SHOT_CAP), shotTeam=new Uint8Array(SHOT_CAP);
const shotCaster=new Int16Array(SHOT_CAP);
const shotLandX=new Float32Array(SHOT_CAP), shotLandZ=new Float32Array(SHOT_CAP), shotFlight=new Float32Array(SHOT_CAP);
const ARROW=0, ORB=1, ROCK=2, FIREBALL=3, NO_HIT=-2, PLAYER_HIT=-1;
const SHOT_RADIUS=[.17,.31,.71,.52];
const SHOT_GRAVITY=[14,4.5,18,9.5];

const shotPool = { count: 0 };

const boltX = new Float32Array(BOLT_CAP), boltY = new Float32Array(BOLT_CAP), boltZ = new Float32Array(BOLT_CAP);
const boltVX = new Float32Array(BOLT_CAP), boltVY = new Float32Array(BOLT_CAP), boltVZ = new Float32Array(BOLT_CAP), boltAge = new Float32Array(BOLT_CAP);
const boltPierce = new Uint8Array(BOLT_CAP), boltHit1 = new Int16Array(BOLT_CAP), boltHit2 = new Int16Array(BOLT_CAP);
const effectX = new Float32Array(EFFECT_CAP), effectY = new Float32Array(EFFECT_CAP), effectZ = new Float32Array(EFFECT_CAP);
const effectAge = new Float32Array(EFFECT_CAP), effectType = new Uint8Array(EFFECT_CAP), effectYaw=new Float32Array(EFFECT_CAP);
let boltSlot = 0, effectSlot = 0;

function resetMobShots() {
  shotPool.count=0;
  shotKinds.fill(0);
  shotCaster.fill(-1);
  shotLandX.fill(0);
  shotLandZ.fill(0);
  shotFlight.fill(0);
  for (let i=0; i<SHOT_CAP; i++) shotSlots[i]=i;
  for (let i=0; i<EFFECT_CAP; i++) if (effectType[i]>=4) effectType[i]=0;
}

function resetBolts() {
  effectType.fill(0);
  boltAge.fill(0);
  boltPierce.fill(0);
  boltHit1.fill(-1);
  boltHit2.fill(-1);
}

/**
 * @param {number} sx
 * @param {number} sz
 */
function rebaseProjectiles(sx, sz) {
  for (let i = 0; i < BOLT_CAP; i++) if (boltAge[i]) {
    boltX[i] -= sx; boltZ[i] -= sz;
  }
  for (let s = 0; s < shotPool.count; s++) {
    const i = shotSlots[s];
    shotX[i] -= sx; shotZ[i] -= sz;
    shotLandX[i] -= sx; shotLandZ[i] -= sz;
  }
  for (let i = 0; i < EFFECT_CAP; i++) if (effectType[i]) {
    effectX[i] -= sx; effectZ[i] -= sz;
  }
}

/**
 * @param {number} id
 * @param {number} action
 */
function launchMobShot(id, action) {
  const tgt=targetId[id];
  if (shotPool.count===SHOT_CAP || (team[id]===FRIEND && !isLiveWildTarget(tgt))) return;
  const type=action===THROW ? ROCK : action===SHOOT ? ARROW : ORB;
  const i=shotSlots[shotPool.count++], s=Math.sin(yaw[id]), c=Math.cos(yaw[id]);
  const localX=type===ARROW ? .36 : type===ORB ? -.48 : -.02;
  const front=type===ROCK ? 2.21 : type===ARROW ? .65 : .47;
  const px=shotX[i]=x[id]+s*front+c*localX, pz=shotZ[i]=z[id]+c*front-s*localX;
  const py=shotY[i]=y[id]+(type===ROCK ? 4.84 : type===ARROW ? 1.73 : 2.44);
  let tx=aimX[id], ty=aimY[id], tz=aimZ[id];
  let dist3=Math.hypot(tx-px,ty-py,tz-pz);
  let flight=type===ROCK ? clamp(.73+dist3*.033,.98,1.60) : type===ARROW ? Math.max(.18,dist3/25) : Math.max(.18,dist3/16);
  if (tgt>=0 && isFlyingWyvern(tgt)) {
    tx+=vx[tgt]*flight*.42;
    ty+=vy[tgt]*flight*.25;
    tz+=vz[tgt]*flight*.42;
    dist3=Math.hypot(tx-px,ty-py,tz-pz);
    flight=type===ROCK ? clamp(.73+dist3*.033,.98,1.60) : type===ARROW ? Math.max(.18,dist3/25) : Math.max(.18,dist3/16);
  }
  const dx=tx-px, dz=tz-pz, distance=Math.hypot(dx,dz);
  let vxShot=dx/flight, vzShot=dz/flight;
  let vyShot=(ty-py)/flight+SHOT_GRAVITY[type]*flight*.5;
  if (team[id]===HOSTILE && tgt<0 && (type===ARROW || type===ORB)) {
    const pSpeed=player.moveSpeed;
    const baseS=type===ARROW ? BALANCE.spread.arrowBase : BALANCE.spread.orbBase;
    const moveS=type===ARROW ? BALANCE.spread.arrowMove : BALANCE.spread.orbMove;
    const maxS=type===ARROW ? BALANCE.spread.arrowMax : BALANCE.spread.orbMax;
    let spread;
    if (pSpeed<=BALANCE.spread.stillSpeed) {
      spread=baseS*.25;
    } else {
      const lateral=distance>.001 ? Math.abs(player.moveVX*-dz+player.moveVZ*dx)/(pSpeed*distance) : 0;
      const effectiveSpeed=pSpeed*(.75+.45*lateral);
      spread=Math.min(maxS,baseS+Math.max(0,effectiveSpeed-BALANCE.spread.stillSpeed)*moveS);
    }
    const yawErr=(Math.random()*2-1)*spread;
    const cs=Math.cos(yawErr), sn=Math.sin(yawErr);
    const rvx=vxShot*cs-vzShot*sn, rvz=vxShot*sn+vzShot*cs;
    vxShot=rvx; vzShot=rvz;
    const hSpeed=Math.hypot(vxShot,vzShot);
    vyShot+=(Math.random()*2-1)*spread*.35*hSpeed;
  }
  if (!Number.isFinite(vxShot+vyShot+vzShot) || flight<.05) {
    vxShot=Math.sin(yaw[id])*12; vyShot=1.5; vzShot=Math.cos(yaw[id])*12; flight=.5;
  }
  shotVX[i]=vxShot; shotVZ[i]=vzShot; shotVY[i]=vyShot;
  shotLife[i]=Math.min(2.8,flight+(type===ORB ? .45 : .68));
  shotAge[i]=0; shotType[i]=type; shotTeam[i]=team[id]; shotCaster[i]=id;
  shotLandX[i]=tx; shotLandZ[i]=tz; shotFlight[i]=flight;
  shotKinds[type]++;
  simulationHooks.playSfx(type===ROCK ? SFX_ROCK_THROW : type===ARROW ? SFX_ARROW : SFX_CAST,px,pz);
}

/**
 * @param {number} id
 * @param {number} target
 * @param {number} tx
 * @param {number} tz
 */
function launchWyvernFireball(id, target, tx, tz) {
  const side=team[id], risen=side===FRIEND;
  if (shotPool.count===SHOT_CAP || (risen && !isLiveWildTarget(target))) return;
  const i=shotSlots[shotPool.count++];
  const s=Math.sin(yaw[id]), c=Math.cos(yaw[id]);
  const px=shotX[i]=x[id]+s*2.55, py=shotY[i]=y[id]+1.95, pz=shotZ[i]=z[id]+c*2.55;
  let lx=tx, lz=tz;
  if (side===HOSTILE && target<0) {
    const dx=lx-px, dz=lz-pz, dist=Math.hypot(dx,dz);
    const pSpeed=player.moveSpeed;
    const spread=pSpeed<=BALANCE.spread.stillSpeed
      ? BALANCE.wyvern.fireballSpreadBase*.25
      : Math.min(BALANCE.wyvern.fireballSpreadMax,
          BALANCE.wyvern.fireballSpreadBase+Math.max(0,pSpeed-BALANCE.spread.stillSpeed)*BALANCE.wyvern.fireballSpreadMove);
    const ang=(Math.random()*2-1)*spread;
    const cs=Math.cos(ang), sn=Math.sin(ang);
    lx=px+(dx*cs-dz*sn);
    lz=pz+(dx*sn+dz*cs);
  }
  const ly=Math.max(sampleTerrainHeightAndNormal(lx,lz),RIVER_WATER_Y);
  const dist3=Math.hypot(lx-px,ly-py,lz-pz);
  const flight=clamp(dist3/BALANCE.wyvern.fireballSpeed,.45,1.45);
  let vxS=(lx-px)/flight, vzS=(lz-pz)/flight;
  let vyS=(ly-py)/flight+SHOT_GRAVITY[FIREBALL]*flight*.5;
  if (!Number.isFinite(vxS+vyS+vzS) || flight<.05) {
    vxS=s*12; vyS=-2; vzS=c*12;
  }
  shotVX[i]=vxS; shotVY[i]=vyS; shotVZ[i]=vzS;
  shotAge[i]=0; shotLife[i]=flight+.35;
  shotType[i]=FIREBALL; shotTeam[i]=side; shotCaster[i]=id;
  shotLandX[i]=lx; shotLandZ[i]=lz; shotFlight[i]=flight;
  shotKinds[FIREBALL]++;
  simulationHooks.emitGpuBurst(px,py,pz,7,risen ? 8 : 7,s,-.2,c,1.1);
  simulationHooks.playSfx(SFX_WYV_FIRE,px,pz);
}

/**
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {number} radius
 * @param {number} side
 * @param {number} [caster]
 */
function shotTarget(px,py,pz,radius,side,caster=-1) {
  const scan=radius+Math.max(BODY_RADIUS[GOLEM],BODY_RADIUS[BRUTE],BODY_RADIUS[WYVERN]*1.18);
  for (let cz=Math.floor((pz-scan)/CELL); cz<=Math.floor((pz+scan)/CELL); cz++) {
    for (let cx=Math.floor((px-scan)/CELL); cx<=Math.floor((px+scan)/CELL); cx++) {
      for (let id=hashHeadAt(cx,cz); id!==-1; id=hashNext[id]) {
        if (id===caster || cellX[id]!==cx || cellZ[id]!==cz || !team[id] || team[id]===side) continue;
        const body=species[id];
        const r=radius+(body===WYVERN ? BODY_RADIUS[WYVERN]*1.18 : BODY_RADIUS[body]);
        const height=bodyCenterY(id);
        const span=tumble[id] ? .58+support[id]*.42 : BODY_CENTER[body]*(body===WYVERN ? 1.05 : .96);
        const dy=Math.max(0,Math.abs(py-height)-span);
        if (distance2(x[id]-px,z[id]-pz)+dy*dy<=r*r) return id;
      }
    }
  }
  if (side===HOSTILE && py>=player.y-radius && py<=player.y+1.81+radius &&
      distance2(player.x-px,player.z-pz)<(.47+radius)**2) return PLAYER_HIT;
  return NO_HIT;
}

/**
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {number} side
 */
function detonateFireball(px,py,pz,side) {
  const risen=side===FRIEND, reach=BALANCE.wyvern.fireballRadius;
  const dmg=risen ? BALANCE.wyvern.fireballDamageRisen : BALANCE.wyvern.fireballDamageWild;
  // Intentionally NO cutCrater() call — airborne fireballs must not carve deep craters.
  for (let cz=Math.floor((pz-reach)/CELL); cz<=Math.floor((pz+reach)/CELL); cz++) {
    for (let cx=Math.floor((px-reach)/CELL); cx<=Math.floor((px+reach)/CELL); cx++) {
      for (let id=hashHeadAt(cx,cz); id!==-1; id=hashNext[id]) {
        if (cellX[id]!==cx || cellZ[id]!==cz || !team[id] || team[id]===side) continue;
        const dx=x[id]-px, dz=z[id]-pz, d=Math.hypot(dx,dz);
        if (d>reach || Math.abs(bodyCenterY(id)-py)>3.4) continue;
        const nx=d>.03 ? dx/d : 1, nz=d>.03 ? dz/d : 0;
        const allyHit=side===HOSTILE && team[id]===FRIEND;
        const fade=1-smoothstep(reach*.25,reach,d)*.55;
        const force=BALANCE.wyvern.fireballForce*fade*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
        impulseBody(id,nx*force,force*.48,nz*force,nx,nz);
        damageAgent(id,dmg*fade*(allyHit ? BALANCE.allyAoe.damageMult : 1));
      }
    }
  }
  if (side===HOSTILE && camera.mode!==2) {
    const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
    if (d<reach && Math.abs(player.y+1-py)<3.4) {
      simulationHooks.pushPlayer(d>.03 ? dx/d : 1,d>.03 ? dz/d : 0,4.2*(1-d/reach*.45),1.5,Math.round(dmg*.52));
    }
  }
  damagePropsInRadius(px,pz,reach*1.04,BALANCE.wyvern.fireballPropDamage,260);
  simulationHooks.sampleWaterAt(px,pz,waterSample);
  if (waterSample[0]>.04) {
    simulationHooks.emitGpuBurst(px,waterSample[1]+.08,pz,14,3,0,.4,0,1.25);
    simulationHooks.playSfx(SFX_WATER_SPLASH,px,pz);
  }
  addEffect(risen ? 5 : 4,px,Math.max(sampleTerrainHeightAndNormal(px,pz)+.12,py),pz);
  simulationHooks.emitGpuBurst(px,py+.22,pz,16,risen ? 8 : 7,0,.35,0,1.3);
  simulationHooks.emitGpuBurst(px,py+.32,pz,8,9,0,.35,0,1.1);
  simulationHooks.shakeAt(px,pz,.11,9);
  simulationHooks.playSfx(SFX_WYV_FIRE,px,pz);
}

/**
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {number} side
 * @param {number} direct
 */
function splashOrb(px,py,pz,side,direct) {
  const reach=2.3;
  addEffect(side===FRIEND ? 5 : 4,px,py,pz);
  simulationHooks.playSfx(SFX_CAST,px,pz);
  for (let cz=Math.floor((pz-reach)/CELL); cz<=Math.floor((pz+reach)/CELL); cz++) {
    for (let cx=Math.floor((px-reach)/CELL); cx<=Math.floor((px+reach)/CELL); cx++) {
      for (let id=hashHeadAt(cx,cz); id!==-1; id=hashNext[id]) {
        if (cellX[id]!==cx || cellZ[id]!==cz || !team[id] || team[id]===side) continue;
        const dx=x[id]-px, dz=z[id]-pz, d=Math.hypot(dx,dz);
        if (id!==direct && (d>=reach || Math.abs(bodyCenterY(id)-py)>2.25)) continue;
        const nx=d>.03 ? dx/d : 1, nz=d>.03 ? dz/d : 0;
        const allyHit=side===HOSTILE && team[id]===FRIEND;
        const force=mix(135,43,clamp(d/reach,0,1))*(allyHit ? BALANCE.allyAoe.impulseMult : 1);
        impulseBody(id,nx*force,force*.42,nz*force,nx,nz);
        const dmg=id===direct ? 24 : mix(20,6,d/reach);
        damageAgent(id, allyHit ? dmg*BALANCE.allyAoe.damageMult : dmg);
      }
    }
  }
  const dx=player.x-px, dz=player.z-pz, d=Math.hypot(dx,dz);
  if (side===HOSTILE && (direct===PLAYER_HIT || d<reach && Math.abs(player.y+1-py)<2.25)) {
    simulationHooks.pushPlayer(d>.03 ? dx/d : 1,d>.03 ? dz/d : 0,2.1,.7,direct===PLAYER_HIT ? 18 : 10);
  }
}

/**
 * @param {number} dt
 * @param {(px: number, pz: number, radius: number, depth: number, power: number, side: number, caster: number, action: number) => void} blastAt
 */
function stepMobShots(dt, blastAt) {
  const slice=dt*.5;
  const maxD2 = 165*165;
  for (let activeShot=shotPool.count-1; activeShot>=0; activeShot--) {
    const i=shotSlots[activeShot], type=shotType[i], side=shotTeam[i];
    const radius=SHOT_RADIUS[type], gravity=SHOT_GRAVITY[type];
    let target=NO_HIT, contact=false, hitProp=-1;
    for (let sub=0; sub<2 && !contact; sub++) {
      const px=shotX[i]+=shotVX[i]*slice, pz=shotZ[i]+=shotVZ[i]*slice;
      const py=shotY[i]+=(shotVY[i]-gravity*slice*.5)*slice;
      shotVY[i]-=gravity*slice;
      if (distance2(px-player.x, pz-player.z)>maxD2) break;
      hitProp=hitStaticProp(px,py,pz,radius);
      if (hitProp>=0) { contact=true; break; }
      target=shotTarget(px,py,pz,radius,side,shotCaster[i]);
      const groundFloor=type===FIREBALL ? Math.max(sampleTerrainHeightAndNormal(px,pz),RIVER_WATER_Y) : sampleTerrainHeightAndNormal(px,pz);
      contact=target!==NO_HIT || py<=groundFloor+radius;
    }
    shotAge[i]+=dt;
    if (type===FIREBALL && !contact && ((simulation.tick+i)&1)===0) {
      simulationHooks.emitGpuBurst(shotX[i],shotY[i],shotZ[i],1,side===FRIEND ? 8 : 7,0,.15,0,.65);
    }
    if (!contact && shotAge[i]<shotLife[i] && distance2(shotX[i]-player.x, shotZ[i]-player.z)<=maxD2) continue;
    const px=shotX[i], py=shotY[i], pz=shotZ[i];
    if (contact || type===FIREBALL) {
      if (type===FIREBALL) {
        detonateFireball(px,py,pz,side);
      } else if (hitProp>=0) {
        if (type===ROCK) blastAt(px,pz,1.72,.49,440,side,-1,THROW);
        else if (type===ORB) {
          if (hitProp<99999) damagePropByIdx(hitProp, 42, px, pz, 180);
          damagePropsInRadius(px,pz,2.2,32,140);
          damageBridgeInRadius(px,pz,2.0,28);
          splashOrb(px,py,pz,side,NO_HIT);
        } else {
          if (hitProp<99999) damagePropByIdx(hitProp, 12, px, pz, 40);
          simulationHooks.emitGpuBurst(px,py,pz,5,4);
          addEffect(3,px,py,pz);
          simulationHooks.playSfx(SFX_BONE,px,pz);
        }
      } else if (type===ROCK) {
        if (target>=0) damageAgent(target, side===HOSTILE && team[target]===FRIEND ? 27*BALANCE.allyAoe.damageMult : 27);
        blastAt(px,pz,1.72,.49,440,side,-1,THROW);
      } else if (type===ORB) {
        damagePropsInRadius(px,pz,2.2,32,140);
        damageBridgeInRadius(px,pz,2.0,28);
        splashOrb(px,py,pz,side,target);
      } else {
        if (target===PLAYER_HIT) simulationHooks.hitPlayer(10);
        else if (target>=0) damageAgent(target,side===FRIEND ? 21 : 14);
        if (target!==NO_HIT) addEffect(side===FRIEND ? 5 : 3,px,py,pz);
      }
    }
    shotKinds[type]--;
    shotSlots[activeShot]=shotSlots[--shotPool.count];
    shotSlots[shotPool.count]=i;
  }
}

/**
 * @param {number} type
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {number} [heading]
 */
function addEffect(type, px, py, pz, heading=0) {
  const i = effectSlot++%EFFECT_CAP;
  effectType[i] = type;
  effectX[i] = px;
  effectY[i] = py;
  effectZ[i] = pz;
  effectAge[i] = 0;
  effectYaw[i] = heading;
}

/**
 * @param {number} aim
 */
function launchBolt(aim) {
  const i = boltSlot++%BOLT_CAP;
  boltX[i] = staff.x;
  boltY[i] = staff.y;
  boltZ[i] = staff.z;
  const dx = camera.x+camera.fx*aim-boltX[i], dy = camera.y+camera.fy*aim-boltY[i], dz = camera.z+camera.fz*aim-boltZ[i];
  const speed = BOLT_SPEED/Math.max(.001,Math.hypot(dx,dy,dz));
  boltVX[i] = dx*speed;
  boltVY[i] = dy*speed;
  boltVZ[i] = dz*speed;
  boltAge[i] = BOLT_LIFE;
  boltPierce[i] = BALANCE.soulBolt.maxPierce;
  boltHit1[i] = -1;
  boltHit2[i] = -1;
  simulationHooks.playSfx(SFX_BOLT,staff.x,staff.z);
}
const splashTargets = new Uint16Array(CAPACITY);
/**
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {number} [skip1]
 * @param {number} [skip2]
 */
function impact(px, py, pz, skip1 = -1, skip2 = -1) {
  addEffect(2,px,Math.max(sampleTerrainHeightAndNormal(px,pz)+.07,py),pz);
  simulationHooks.playSfx(SFX_MAGIC,px,pz);
  const splashR2 = BALANCE.soulBolt.splashRadius * BALANCE.soulBolt.splashRadius;
  let hits = 0;
  for (let i=0; i<unitPool.activeCount; i++) {
    const id = active[i];
    if (kind[id] !== WILD || id === skip1 || id === skip2) continue;
    const sp = species[id];
    const dy=py-clamp(py,y[id]+(sp===WYVERN ? -.2 : .26),y[id]+BODY_CENTER[sp]*(sp===WYVERN ? 2.2 : 1.89));
    const rLimit = sp===WYVERN ? (BALANCE.soulBolt.splashRadius + 1.0)**2 : splashR2;
    if (distance2(x[id]-px,z[id]-pz)+dy*dy<rLimit) splashTargets[hits++]=id;
  }
  for (let i=0; i<hits; i++) {
    const id=splashTargets[i], dx=x[id]-px, dz=z[id]-pz, d=Math.hypot(dx,dz);
    const nx=d>.03 ? dx/d : Math.sin(camera.yaw), nz=d>.03 ? dz/d : -Math.cos(camera.yaw);
    if (!isBoss(species[id])) impulseBody(id,nx*112,52,nz*112,nx,nz);
    damageAgent(id,isBoss(species[id]) ? BALANCE.soulBolt.bossDamage : BALANCE.soulBolt.splashDamage);
  }
}
/**
 * @param {number} dt
 */
function stepBolts(dt) {
  for (let i=0; i<BOLT_CAP; i++) {
    if (!boltAge[i]) continue;
    let hit = false;
    // Two samples per fixed tick keep the collision volume continuous at full speed.
    for (let sub=0; sub<2 && !hit; sub++) {
      const px = boltX[i] += boltVX[i]*dt*.5, py = boltY[i] += boltVY[i]*dt*.5, pz = boltZ[i] += boltVZ[i]*dt*.5;
      const hitProp = hitStaticProp(px,py,pz,.22);
      if (hitProp >= 0) {
        if (hitProp < 99999) damagePropByIdx(hitProp, 52, px, pz, 220);
        simulationHooks.emitGpuBurst(px,py,pz,8,4);
        hit=true; break;
      }
      hit = py < sampleTerrainHeightAndNormal(px,pz)+.10;
      const cx = Math.floor(px/CELL), cz = Math.floor(pz/CELL);
      for (let gz=cz-1; gz<=cz+1 && !hit; gz++) for (let gx=cx-1; gx<=cx+1 && !hit; gx++) {
        for (let id=hashHeadAt(gx,gz); id!==-1; id=hashNext[id]) {
          if (kind[id]!==WILD || cellX[id]!==gx || cellZ[id]!==gz) continue;
          if (id===boltHit1[i] || id===boltHit2[i]) continue;
          const t=species[id];
          if (t===WYVERN) {
            const rad=BODY_RADIUS[WYVERN]*1.30;
            const dy=Math.max(0,Math.abs(py-bodyCenterY(id))-BODY_CENTER[WYVERN]*.95);
            if (distance2(x[id]-px,z[id]-pz)+dy*dy>rad*rad) continue;
            hit=true; break;
          }
          const radius=isBoss(t) ? BODY_RADIUS[t] : .81;
          if (distance2(x[id]-px,z[id]-pz)>radius*radius) continue;
          if (py<y[id]-.11 || py>y[id]+BODY_CENTER[t]*2.08) continue;
          if (!isBoss(t) && boltPierce[i]>0) {
            if (boltHit1[i]<0) boltHit1[i]=id;
            else boltHit2[i]=id;
            boltPierce[i]--;
            const hLen=Math.hypot(boltVX[i],boltVZ[i])||1, nx=boltVX[i]/hLen, nz=boltVZ[i]/hLen;
            impulseBody(id,nx*95,42,nz*95,nx,nz);
            addEffect(3,px,py,pz);
            simulationHooks.playSfx(SFX_MAGIC,px,pz);
            damageAgent(id,BALANCE.soulBolt.pierceDamage);
            continue;
          }
          hit=true; break;
        }
      }
    }
    boltAge[i] = Math.max(0,boltAge[i]-dt);
    if (hit || !boltAge[i]) {
      impact(boltX[i],boltY[i],boltZ[i],boltHit1[i],boltHit2[i]);
      boltAge[i] = 0;
    }
  }
  for (let i=0; i<EFFECT_CAP; i++) if (effectType[i]) {
    effectAge[i] += dt;
    const et = effectType[i];
    const life = et===1 ? .92 : et===3 ? .24 : (et===6 || et===7) ? .38 : (et===8 || et===10) ? .42 : (et===9 || et===11) ? .65 : .55;
    if (effectAge[i]>life) effectType[i]=0;
  }
}

export {
  addEffect, stepBolts, launchBolt, shotPool, launchMobShot, launchWyvernFireball, resetBolts,
  resetMobShots, rebaseProjectiles, stepMobShots, SHOT_CAP, boltAge, boltX, boltVX, boltY, boltVY,
  boltZ, boltVZ, effectType, effectAge, effectX, effectZ, effectY, effectYaw, shotSlots, shotType,
  shotX, shotY, shotZ, shotVX, shotVY, shotVZ, shotTeam, FIREBALL, shotLandX, shotLandZ, shotAge,
  shotFlight, ROCK, ARROW, shotKinds, ORB, shotCaster,
};
