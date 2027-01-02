// @ts-check
import {
  CAPACITY, GRAVITY, BALANCE, FRIEND, TAU, CELL, WILD, WYVERN, isBoss, BODY_CENTER, BOLT_RECOVER,
  BOLT_RELEASE, ARISE_GESTURE, SHOULDER_Y, UPPER_ARM, SHOULDER_Z, FOREARM, STAFF_TIP, SHOULDER_X,
  CORPSE, RISEN, RISING, RISEN_HP, ORC, BRUTE, GROUND_SKIN, isRanged, SFX_ARISE,
} from '../config/constants.js';
import { clamp, distance2, smoothstep, mix } from '../core/math.js';
import {
  playerMotion, staff, player, camera, simulationHooks, waterSample, simulation,
} from '../core/state.js';
import { hitStaticRuin, resolveStaticCollision, slideOut } from '../world/props.js';
import { sampleTerrainHeightAndNormal, RIVER_WATER_Y } from '../world/terrain.js';
import { blastAt, GRAVE_RADIUS } from './combat.js';
import { addEffect, stepBolts, launchBolt } from './projectiles.js';
import {
  hashHeadAt, hashNext, species, kind, cellX, cellZ, x, z, y, counts, support, unitPool, active,
  setKind, team, state, hp, barHp, invulnTimer, skill, patterns, strike, specialCooldown,
  slotNoise, clearBodyMotion, wyvPhase, WYV_TAKEOFF, wyvTimer, wyvAlt, wyvFireCd, wyvOrbitSign,
  wyvBank, wyvPitch, wyvBreathFlash, launchY, animTimer, retarget, timer, strafePhase, targetId,
  impulseBody, buildHash,
} from './units.js';

const ariseOrigin = new Float32Array(4);
const arisePushed = new Uint32Array(CAPACITY);
const ariseList = new Uint16Array(CAPACITY);
let ariseSerial = 0;

/** @type {Set<string>} */
const keys = new Set();

const spellState = {
  ariseMode: 'mass', firing: false, boltRequested: false, ariseRequested: false,
  graveRequested: false, graveCooldown: 0,
};

let boltCooldown = 0, ariseCooldown = 0, boltWindup = 0;
const grave = { age: 0, x: 0, y: 0, z: 0, vx: 0, vy: 0, vz: 0 };

function resetPlayerMotion() {
  playerMotion.vx = playerMotion.vz = playerMotion.cameraShake = playerMotion.knockupImmunity = 0;
  playerMotion.grounded = true;
}

function resetPlayerSpells() {
  arisePushed.fill(0);
  ariseOrigin.fill(0);
  ariseSerial = 0;
  boltCooldown = ariseCooldown = boltWindup = staff.boltTime = staff.ariseTime = 0;
  spellState.boltRequested = spellState.ariseRequested = false;
}

function resetGrave() {
  spellState.graveCooldown = grave.age = 0;
  spellState.graveRequested = false;
}

function resetPlayerPose() {
  Object.assign(player,{x:0,z:0,y:sampleTerrainHeightAndNormal(0,0),vy:0,yaw:Math.PI,phase:0,speed:0,hp:100,hits:0,hit:0,jump:false,moveVX:0,moveVZ:0,moveSpeed:0});
  Object.assign(camera,{mode:0,yaw:0,pitch:-.18});
}

/**
 * @param {number} sx
 * @param {number} sz
 */
function rebasePlayer(sx, sz) {
  player.x -= sx; player.z -= sz;
  camera.x -= sx; camera.z -= sz;
  if (grave.age) { grave.x -= sx; grave.z -= sz; }
}

/**
 * @param {number} px
 * @param {number} pz
 * @param {number} intensity
 * @param {number} range
 */
function shakeAt(px,pz,intensity,range) {
  playerMotion.cameraShake=Math.min(.32,playerMotion.cameraShake+intensity/(1+Math.hypot(camera.x-px,camera.z-pz)/range));
}

/**
 * @param {number} nx
 * @param {number} nz
 * @param {number} horizontal
 * @param {number} lift
 * @param {number} damage
 */
function pushPlayer(nx,nz,horizontal,lift,damage) {
  hitPlayer(damage);
  playerMotion.vx+=nx*horizontal; playerMotion.vz+=nz*horizontal;
  if (lift>0) {
    player.vy=Math.max(player.vy,lift);
    playerMotion.grounded=false;
  }
}

function launchGrave() {
  updateStaffPose();
  const ray=aimDistance(26);
  grave.x=camera.mode===2 ? camera.x+camera.fx*.8 : staff.x;
  grave.y=camera.mode===2 ? camera.y-.17 : staff.y;
  grave.z=camera.mode===2 ? camera.z+camera.fz*.8 : staff.z;
  const tx=camera.x+camera.fx*ray, tz=camera.z+camera.fz*ray;
  const ground=sampleTerrainHeightAndNormal(tx,tz);
  const duration=clamp(Math.hypot(tx-grave.x,tz-grave.z)*.046,.56,1.16);
  grave.vx=(tx-grave.x)/duration; grave.vz=(tz-grave.z)/duration;
  grave.vy=(ground-grave.y)/duration+GRAVITY*duration*.5;
  grave.age=.001;
  spellState.graveCooldown=BALANCE.graveBlast.cooldown;
}

/**
 * @param {number} dt
 */
function stepGrave(dt) {
  spellState.graveCooldown=Math.max(0,spellState.graveCooldown-dt);
  if (spellState.graveRequested && spellState.graveCooldown<=0 && !grave.age) launchGrave();
  spellState.graveRequested=false;
  if (!grave.age) return;
  grave.age+=dt;
  for (let sub=0; sub<2; sub++) {
    const slice=dt*.5;
    grave.x+=grave.vx*slice; grave.z+=grave.vz*slice;
    grave.y+=(grave.vy-GRAVITY*slice*.5)*slice;
    grave.vy-=GRAVITY*slice;
    if (grave.y<=sampleTerrainHeightAndNormal(grave.x,grave.z)+.12 || hitStaticRuin(grave.x,grave.y,grave.z,.35) || grave.age>2.4) {
      blastAt(grave.x,grave.z,GRAVE_RADIUS,2.35,610,FRIEND);
      grave.age=0;
      break;
    }
  }
}

/**
 * @param {number} damage
 */
function hitPlayer(damage) {
  player.hits++;
  player.hit = 1;
  if (simulationHooks.isSandbox()) return;
  player.hp = Math.max(0,player.hp-damage);
  if (player.hp > 0) return;
  player.x=player.z=player.vy=playerMotion.vx=playerMotion.vz=0;
  playerMotion.grounded=true;
  player.y = sampleTerrainHeightAndNormal(0,0);
  player.hp = 100;
  simulationHooks.announce('Necromancer kembali ke tengah arena');
}

function updateCameraAxes() {
  const sinYaw = Math.sin(camera.yaw), cosYaw = Math.cos(camera.yaw);
  const sinPitch = Math.sin(camera.pitch), cosPitch = Math.cos(camera.pitch);
  camera.fx = sinYaw*cosPitch;
  camera.fy = sinPitch;
  camera.fz = -cosYaw*cosPitch;
  camera.rx = cosYaw;
  camera.rz = sinYaw;
  camera.ux = -sinYaw*sinPitch;
  camera.uy = cosPitch;
  camera.uz = cosYaw*sinPitch;
}
function updateCamera() {
  updateCameraAxes();
  if (camera.mode === 2) return;
  const distance = camera.mode === 0 ? 5.65 : 0;
  const shoulder = camera.mode === 0 ? .73 : 0;
  const eye = player.y + 1.68;
  // Shorten the boom when a nearby uphill facet blocks the shoulder view.
  let safe = distance;
  for (let t=.65; t<=distance; t+=.55) {
    const bx = player.x-camera.fx*t+camera.rx*shoulder, bz = player.z-camera.fz*t+camera.rz*shoulder;
    if (eye-camera.fy*t < sampleTerrainHeightAndNormal(bx,bz)+.33) { safe = Math.max(.2,t-.55); break; }
  }
  camera.x = player.x-camera.fx*safe+camera.rx*shoulder;
  camera.z = player.z-camera.fz*safe+camera.rz*shoulder;
  camera.y = Math.max(eye-camera.fy*safe,sampleTerrainHeightAndNormal(camera.x,camera.z)+.29);
}
/**
 * @param {number} dt
 */
function stepPlayer(dt) {
  if (playerMotion.knockupImmunity > 0) playerMotion.knockupImmunity = Math.max(0, playerMotion.knockupImmunity - dt);
  const forward = Number(keys.has('KeyW'))-Number(keys.has('KeyS'));
  const side = Number(keys.has('KeyD'))-Number(keys.has('KeyA'));
  const sprint = keys.has('ShiftLeft') || keys.has('ShiftRight');
  const speed = (camera.mode === 2 ? (sprint ? 21 : 9) : (sprint ? 8.2 : 4.7)) / Math.max(1,Math.hypot(forward,side));
  if (camera.mode === 2) {
    camera.x += dt*speed*(camera.fx*forward+camera.rx*side);
    camera.z += dt*speed*(camera.fz*forward+camera.rz*side);
    const lift = Number(keys.has('Space'))-Number(keys.has('KeyC'));
    camera.y = clamp(camera.y+dt*speed*(camera.fy*forward+lift),sampleTerrainHeightAndNormal(camera.x,camera.z)+.35,140);
    player.moveVX = player.moveVZ = player.moveSpeed = 0;
  } else {
    const prevX = player.x, prevZ = player.z;
    simulationHooks.sampleWaterAt(player.x, player.z, waterSample);
    const pWater = waterSample[0], pFlowX = waterSample[2], pFlowZ = waterSample[3];
    const wMult = pWater > 0.45 ? 0.88 : 1;
    const pDrift = pWater > 0.35 ? 0.18 : 0;
    const px = Math.sin(camera.yaw)*forward+camera.rx*side, pz = -Math.cos(camera.yaw)*forward+camera.rz*side;
    const pNextX = player.x+(px*speed*wMult+playerMotion.vx+pFlowX*pDrift)*dt;
    const pNextZ = player.z+(pz*speed*wMult+playerMotion.vz+pFlowZ*pDrift)*dt;
    const pHit = resolveStaticCollision(pNextX, pNextZ, 0.52, playerMotion.vx, playerMotion.vz, px, pz, slideOut);
    player.x = pHit[0];
    player.z = pHit[1];
    playerMotion.vx = pHit[2];
    playerMotion.vz = pHit[3];
    player.moveVX = (player.x - prevX) / dt;
    player.moveVZ = (player.z - prevZ) / dt;
    player.moveSpeed = Math.hypot(player.moveVX, player.moveVZ);
    if (pWater > 0.12 && player.moveSpeed > 1.5 && Math.floor(simulation.time*6)!==Math.floor((simulation.time-dt)*6)) {
      simulationHooks.emitGpuBurst(player.x, waterSample[1] > -1e5 ? waterSample[1] + 0.04 : RIVER_WATER_Y + 0.04, player.z, 4, 3);
    }
    const drag=Math.max(0,1-dt*(playerMotion.grounded ? 7 : 1.6));
    playerMotion.vx*=drag; playerMotion.vz*=drag;
    const ground = sampleTerrainHeightAndNormal(player.x,player.z);
    if (playerMotion.grounded) {
      if (player.y > ground + 0.28) {
        playerMotion.grounded = false;
        player.vy = Math.min(player.vy, -0.5);
      } else {
        player.y = ground;
        player.vy = player.jump ? 6.5 : 0;
        if (player.jump) playerMotion.grounded=false;
      }
    }
    if (!playerMotion.grounded) {
      player.vy-=GRAVITY*dt;
      player.y += player.vy*dt;
      if (player.y <= ground) { player.y=ground; player.vy=0; playerMotion.grounded=true; }
    }
    player.yaw = Math.PI-camera.yaw;
    player.speed = Math.min(1,Math.hypot(px,pz));
    player.phase = (player.phase+player.speed*speed*dt*2.45)%TAU;
  }
  player.jump = false;
  player.hit = Math.max(0,player.hit-dt*2.5);
  updateCamera();
}

/**
 * @param {number} limit
 * @param {boolean} [checkEnemies]
 */
function aimDistance(limit, checkEnemies = false) {
  for (let t=.6; t<=limit; t+=.48) {
    const px = camera.x+camera.fx*t, pz = camera.z+camera.fz*t, py = camera.y+camera.fy*t;
    if (py <= sampleTerrainHeightAndNormal(px,pz)+.12) return t;
    if (!checkEnemies) continue;
    const cx = Math.floor(px/CELL), cz = Math.floor(pz/CELL);
    for (let gz=cz-1; gz<=cz+1; gz++) for (let gx=cx-1; gx<=cx+1; gx++) {
      for (let id=hashHeadAt(gx,gz); id!==-1; id=hashNext[id]) {
        const sp=species[id];
        if (kind[id] === WILD && cellX[id] === gx && cellZ[id] === gz
          && distance2(x[id]-px,z[id]-pz)<(sp===WYVERN ? 5.2 : isBoss(sp) ? 2.4 : .78)
          && py>=y[id]-(sp===WYVERN ? .5 : .12) && py<=y[id]+BODY_CENTER[sp]*(sp===WYVERN ? 2.3 : 2.1)) return t;
      }
    }
  }
  return limit;
}

function updateStaffPose() {
  const gait = Math.sin(player.phase)*player.speed;
  const boltAge = BOLT_RECOVER-staff.boltTime;
  const windup = staff.boltTime ? Math.sin(Math.PI*clamp(boltAge/BOLT_RELEASE,0,1)) : 0;
  const thrust = staff.boltTime ? (boltAge < BOLT_RELEASE ? Math.pow(boltAge/BOLT_RELEASE,3)
    : 1-smoothstep(.147,BOLT_RECOVER,boltAge)) : 0;
  const ariseAge = ARISE_GESTURE-staff.ariseTime;
  const lift = staff.ariseTime ? smoothstep(0,.10,ariseAge)*(1-smoothstep(.10,.22,ariseAge)) : 0;
  const stomp = staff.ariseTime ? smoothstep(.13,.22,ariseAge)*(1-smoothstep(.22,.42,ariseAge)) : 0;
  const gesture = 1-thrust;
  const closeView = camera.mode === 1;
  const upperRest = closeView ? -.43 : -.21;
  const foreRest = closeView ? -1.15 : -.94;
  const staffRest = closeView ? .34 : .10;
  staff.upper = mix(upperRest+gait*.24+.29*windup-.78*lift+.22*stomp,-1.31,thrust);
  staff.fore = mix(foreRest+gait*.18+.28*windup-.73*lift+.23*stomp,-1.65,thrust);
  staff.angle = mix(staffRest+gait*.10,Math.PI/2-clamp(camera.pitch,-.58,.78),thrust)
    + gesture*(-.28*windup-.25*lift+.19*stomp);
  staff.bob = Math.abs(gait)*.052;
  staff.elbowY = SHOULDER_Y-Math.cos(staff.upper)*UPPER_ARM;
  staff.elbowZ = SHOULDER_Z-Math.sin(staff.upper)*UPPER_ARM;
  staff.gripY = staff.elbowY-Math.cos(staff.fore)*FOREARM;
  staff.gripZ = staff.elbowZ-Math.sin(staff.fore)*FOREARM;
  const tipZ = staff.gripZ+Math.sin(staff.angle)*STAFF_TIP;
  const sin = Math.sin(player.yaw), cos = Math.cos(player.yaw);
  staff.x = player.x+cos*SHOULDER_X+sin*tipZ;
  staff.y = player.y+staff.bob+staff.gripY+Math.cos(staff.angle)*STAFF_TIP;
  staff.z = player.z-sin*SHOULDER_X+cos*tipZ;
}

function resolveAriseOrigin() {
  const maxRay = BALANCE.arise.castRange + 8;
  const maxRange2 = BALANCE.arise.castRange * BALANCE.arise.castRange;
  let prevT = 0.6, prevClear = camera.y + camera.fy * prevT - (sampleTerrainHeightAndNormal(camera.x + camera.fx * prevT, camera.z + camera.fz * prevT) + .14);
  for (let t = .6; t <= maxRay; t += .45) {
    const px = camera.x + camera.fx * t, pz = camera.z + camera.fz * t, py = camera.y + camera.fy * t;
    if (counts[CORPSE]) {
      const cx = Math.floor(px / CELL), cz = Math.floor(pz / CELL);
      for (let gz = cz - 1; gz <= cz + 1; gz++) for (let gx = cx - 1; gx <= cx + 1; gx++) {
        for (let id = hashHeadAt(gx, gz); id !== -1; id = hashNext[id]) {
          if (kind[id] !== CORPSE || cellX[id] !== gx || cellZ[id] !== gz) continue;
          const hitR = isBoss(species[id]) ? 1.85 : .95;
          if (distance2(x[id] - px, z[id] - pz) > hitR * hitR) continue;
          if (py < y[id] - .15 || py > y[id] + support[id] * 2.2 + .35) continue;
          if (distance2(x[id] - player.x, z[id] - player.z) <= maxRange2) {
            ariseOrigin[0] = x[id]; ariseOrigin[1] = y[id]; ariseOrigin[2] = z[id]; ariseOrigin[3] = 1;
            return;
          }
        }
      }
    }
    const gh = sampleTerrainHeightAndNormal(px, pz);
    const clear = py - (gh + .14);
    if (clear <= 0) {
      const frac = prevClear > 0 && t > prevT ? prevClear / (prevClear - clear) : 1;
      const hitT = mix(prevT, t, clamp(frac, 0, 1));
      const hx = camera.x + camera.fx * hitT;
      const hz = camera.z + camera.fz * hitT;
      if (distance2(hx - player.x, hz - player.z) <= maxRange2) {
        ariseOrigin[0] = hx; ariseOrigin[1] = sampleTerrainHeightAndNormal(hx, hz); ariseOrigin[2] = hz; ariseOrigin[3] = 1;
        return;
      }
      break;
    }
    prevT = t; prevClear = clear;
  }
  ariseOrigin[0] = player.x; ariseOrigin[1] = player.y; ariseOrigin[2] = player.z; ariseOrigin[3] = 0;
}
/**
 * @param {number} id
 * @param {number} [ox]
 * @param {number} [oz]
 */
function corpseInRange(id, ox = ariseOrigin[0], oz = ariseOrigin[2]) {
  return kind[id] === CORPSE && distance2(ox-x[id],oz-z[id]) <= BALANCE.arise.radius**2;
}
/**
 * @param {number} [ox]
 * @param {number} [oz]
 */
function selectCorpse(ox = ariseOrigin[0], oz = ariseOrigin[2]) {
  let aimed = -1, nearest = -1, bestRay = 1, bestOrigin = Infinity, bestDepth = Infinity;
  for (let i=0; i<unitPool.activeCount; i++) {
    const id = active[i];
    if (!corpseInRange(id, ox, oz)) continue;
    const px = x[id], pz = z[id], originDist = distance2(px-ox,pz-oz);
    if (originDist < bestOrigin) { bestOrigin = originDist; nearest = id; }
    if (camera.mode === 2) continue;
    const boss=isBoss(species[id]);
    const dx=px-camera.x, dy=y[id]+support[id]-camera.y, dz=pz-camera.z;
    const depth = dx*camera.fx+dy*camera.fy+dz*camera.fz;
    if (depth <= 0) continue;
    const rayDist=(dx*dx+dy*dy+dz*dz-depth*depth)/(boss ? 2.24 : .95)**2;
    if (rayDist < bestRay || (rayDist === bestRay && depth < bestDepth)) {
      bestRay = rayDist; bestDepth = depth; aimed = id;
    }
  }
  return aimed >= 0 ? aimed : nearest;
}
/**
 * @param {number} id
 */
function raiseCorpse(id) {
  setKind(id,RISEN);
  team[id] = FRIEND;
  state[id] = RISING;
  hp[id]=RISEN_HP[species[id]];
  barHp[id]=1;
  invulnTimer[id]=BALANCE.arise.riseInvuln;
  skill[id]=patterns[id]=strike[id]=0;
  specialCooldown[id]=species[id]===ORC ? 1.0+slotNoise(id+11)*1.4 : species[id]===BRUTE ? 1.5+slotNoise(id+17)*1.8 : 0;
  clearBodyMotion(id);
  y[id]=sampleTerrainHeightAndNormal(x[id],z[id])+GROUND_SKIN;
  if (species[id]===WYVERN) {
    wyvPhase[id]=WYV_TAKEOFF;
    wyvTimer[id]=0;
    wyvAlt[id]=mix(BALANCE.wyvern.airAltMin,BALANCE.wyvern.airAltMax,slotNoise(id+23));
    wyvFireCd[id]=1.0+slotNoise(id+31)*.8;
    wyvOrbitSign[id]=(id&1) ? 1 : -1;
    wyvBank[id]=wyvPitch[id]=wyvBreathFlash[id]=0;
    launchY[id]=y[id];
  }
  animTimer[id] = retarget[id] = 0;
  timer[id] = isRanged(species[id]) ? .18+strafePhase[id]*.12 : 0;
  targetId[id] = -1;
  simulationHooks.emitGpuBurst(x[id],y[id]+0.35,z[id],isBoss(species[id]) ? 10 : 4,5);
}
/**
 * @param {number} px
 * @param {number} pz
 */
function ariseKnockback(px, pz) {
  const r = BALANCE.arise.knockRadius, r2 = r * r;
  for (let cz = Math.floor((pz - r) / CELL), endZ = Math.floor((pz + r) / CELL); cz <= endZ; cz++) {
    for (let cx = Math.floor((px - r) / CELL), endX = Math.floor((px + r) / CELL); cx <= endX; cx++) {
      for (let other = hashHeadAt(cx, cz); other !== -1; other = hashNext[other]) {
        if (kind[other] !== WILD || cellX[other] !== cx || cellZ[other] !== cz) continue;
        if (arisePushed[other] === ariseSerial) continue;
        const dx = x[other] - px, dz = z[other] - pz, d2 = dx * dx + dz * dz;
        if (d2 > r2) continue;
        arisePushed[other] = ariseSerial;
        const d = Math.sqrt(d2);
        const nx = d > .02 ? dx / d : Math.cos(other * 2.4), nz = d > .02 ? dz / d : Math.sin(other * 2.4);
        const force = BALANCE.arise.knockForce * (1 - .55 * (d / r));
        impulseBody(other, nx * force, force * BALANCE.arise.knockLift, nz * force, nx, nz);
      }
    }
  }
}
function arise() {
  ariseCooldown = .70;
  staff.ariseTime = ARISE_GESTURE;
  buildHash();
  resolveAriseOrigin();
  const ox = ariseOrigin[0], oy = ariseOrigin[1], oz = ariseOrigin[2];
  addEffect(1, ox, oy, oz);
  let raised = 0;
  if (spellState.ariseMode === 'single') {
    const id = selectCorpse(ox, oz);
    if (id >= 0) {
      ariseList[raised++] = id;
      raiseCorpse(id);
    }
  } else {
    for (let i=0; i<unitPool.activeCount; i++) {
      const id = active[i];
      if (corpseInRange(id, ox, oz)) {
        ariseList[raised++] = id;
        raiseCorpse(id);
      }
    }
  }
  if (raised) {
    ariseSerial++;
    for (let i = 0; i < raised; i++) {
      const id = ariseList[i];
      ariseKnockback(x[id], z[id]);
    }
    simulationHooks.playSfx(SFX_ARISE, ox, oz);
  }
  simulationHooks.announce(raised ? `Arise · ${raised} jasad bangkit` : `Arise · tidak ada jasad dalam ${BALANCE.arise.radius} m`);
}

/**
 * @param {number} dt
 */
function stepSpells(dt) {
  stepBolts(dt);
  boltCooldown = Math.max(0,boltCooldown-dt);
  ariseCooldown = Math.max(0,ariseCooldown-dt);
  staff.boltTime = Math.max(0,staff.boltTime-dt);
  staff.ariseTime = Math.max(0,staff.ariseTime-dt);
  if (spellState.ariseRequested && ariseCooldown <= 0) arise();
  spellState.ariseRequested = false;
  if ((spellState.firing || spellState.boltRequested) && boltCooldown <= 0) {
    if (camera.mode === 2) player.yaw = Math.PI-camera.yaw;
    boltCooldown = .36;
    staff.boltTime = BOLT_RECOVER;
    boltWindup = 1;
    spellState.boltRequested = false;
  }
  if (boltWindup && BOLT_RECOVER-staff.boltTime >= BOLT_RELEASE) {
    boltWindup = 0;
    updateStaffPose();
    launchBolt(aimDistance(48,true));
  }
}

export {
  resetPlayerMotion, resetPlayerSpells, resetPlayerPose, updateCamera, aimDistance, resetGrave,
  rebasePlayer, stepPlayer, stepGrave, stepSpells, grave, updateStaffPose, resolveAriseOrigin,
  ariseOrigin, corpseInRange, spellState,
  selectCorpse, keys, hitPlayer, pushPlayer, shakeAt, raiseCorpse,
};
