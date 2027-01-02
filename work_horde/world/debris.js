// @ts-check
import { DEBRIS_CAP, TAU, SFX_WATER_SPLASH, GRAVITY } from '../config/constants.js';
import { simulationHooks, waterSample, simulation } from '../core/state.js';
import {
  sampleTerrainHeightAndNormal, groundSample, resolveGroundVelocity, contactVelocity,
} from './terrain.js';

const DEBRIS_STONE_BLOCK=0, DEBRIS_STONE_SLAB=1, DEBRIS_WOOD_LOG=2, DEBRIS_TWIG=3, DEBRIS_SOIL=4;
const debrisAge=new Float32Array(DEBRIS_CAP), debrisLife=new Float32Array(DEBRIS_CAP);
const debrisX=new Float32Array(DEBRIS_CAP), debrisY=new Float32Array(DEBRIS_CAP), debrisZ=new Float32Array(DEBRIS_CAP);
const debrisVX=new Float32Array(DEBRIS_CAP), debrisVY=new Float32Array(DEBRIS_CAP), debrisVZ=new Float32Array(DEBRIS_CAP);
const debrisPitch=new Float32Array(DEBRIS_CAP), debrisYaw=new Float32Array(DEBRIS_CAP), debrisRoll=new Float32Array(DEBRIS_CAP);
const debrisAngVX=new Float32Array(DEBRIS_CAP), debrisAngVY=new Float32Array(DEBRIS_CAP), debrisAngVZ=new Float32Array(DEBRIS_CAP);
const debrisSX=new Float32Array(DEBRIS_CAP), debrisSY=new Float32Array(DEBRIS_CAP), debrisSZ=new Float32Array(DEBRIS_CAP);
const debrisMaterial=new Uint8Array(DEBRIS_CAP), debrisSleep=new Uint8Array(DEBRIS_CAP), debrisInWater=new Uint8Array(DEBRIS_CAP);
const debrisActiveList=new Uint16Array(DEBRIS_CAP);

let debrisCursor = 0;
const debrisStats = { total: 0, active: 0, sleeping: 0, bounces: 0 };

function resetDebris() {
  debrisLife.fill(0);
  debrisSleep.fill(0);
  debrisInWater.fill(0);
  debrisCursor = debrisStats.total = debrisStats.active = debrisStats.sleeping = debrisStats.bounces = 0;
}

function allocDebrisSlot() {
  // Prefer overwriting an expired/oldest sleeping slot before ringing over live debris.
  for (let tries=0; tries<16; tries++) {
    const cand=(debrisCursor+tries)%DEBRIS_CAP;
    if (!debrisLife[cand] || debrisSleep[cand]) {
      debrisCursor=(cand+1)%DEBRIS_CAP;
      return cand;
    }
  }
  const i=debrisCursor%DEBRIS_CAP;
  debrisCursor=(debrisCursor+1)%DEBRIS_CAP;
  return i;
}
/**
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {number} vx0
 * @param {number} vy0
 * @param {number} vz0
 * @param {number} mat
 * @param {number} scale
 * @param {number} [life]
 */
function spawnDebrisPiece(px, py, pz, vx0, vy0, vz0, mat, scale, life=7.5) {
  const i=allocDebrisSlot();
  const wasLive=debrisLife[i]>0;
  const wasSleep=debrisSleep[i]>0;
  if (!wasLive) {
    debrisStats.total++;
    debrisActiveList[debrisStats.active++]=i;
  } else if (wasSleep) {
    debrisStats.sleeping=Math.max(0,debrisStats.sleeping-1);
  }
  debrisSleep[i]=0;
  debrisInWater[i]=0;
  debrisX[i]=px; debrisY[i]=py; debrisZ[i]=pz;
  debrisVX[i]=vx0; debrisVY[i]=vy0; debrisVZ[i]=vz0;
  debrisPitch[i]=Math.random()*TAU;
  debrisYaw[i]=Math.random()*TAU;
  debrisRoll[i]=Math.random()*TAU;
  const spin=mat===DEBRIS_STONE_SLAB ? 4.2 : mat===DEBRIS_WOOD_LOG ? 5.6 : 7.5;
  debrisAngVX[i]=(Math.random()*2-1)*spin;
  debrisAngVY[i]=(Math.random()*2-1)*spin;
  debrisAngVZ[i]=(Math.random()*2-1)*spin;
  debrisAge[i]=0; debrisLife[i]=life; debrisMaterial[i]=mat;
  if (mat===DEBRIS_STONE_SLAB) {
    debrisSX[i]=scale*1.55; debrisSY[i]=scale*0.42; debrisSZ[i]=scale*1.25;
  } else if (mat===DEBRIS_WOOD_LOG) {
    debrisSX[i]=scale*0.42; debrisSY[i]=scale*2.25; debrisSZ[i]=scale*0.42;
  } else if (mat===DEBRIS_TWIG) {
    debrisSX[i]=scale*0.24; debrisSY[i]=scale*1.15; debrisSZ[i]=scale*0.62;
  } else if (mat===DEBRIS_SOIL) {
    debrisSX[i]=scale*0.85; debrisSY[i]=scale*0.72; debrisSZ[i]=scale*0.85;
  } else {
    debrisSX[i]=scale*1.0; debrisSY[i]=scale*0.86; debrisSZ[i]=scale*0.92;
  }
  if (wasLive && wasSleep) {
    // Ensure it is present in debrisActiveList when woken from sleep
    let found=false;
    for (let k=0; k<debrisStats.active; k++) if (debrisActiveList[k]===i) { found=true; break; }
    if (!found) debrisActiveList[debrisStats.active++]=i;
  }
}
/**
 * @param {number} px
 * @param {number} pz
 * @param {number} radius
 */
function wakeDebrisInRadius(px, pz, radius) {
  const r2=radius*radius;
  for (let i=0; i<DEBRIS_CAP; i++) {
    if (!debrisLife[i] || !debrisSleep[i]) continue;
    const dx=debrisX[i]-px, dz=debrisZ[i]-pz;
    if (dx*dx+dz*dz>r2) continue;
    debrisSleep[i]=0;
    debrisStats.sleeping=Math.max(0,debrisStats.sleeping-1);
    debrisVY[i]=Math.max(debrisVY[i], 0.35);
    debrisActiveList[debrisStats.active++]=i;
  }
}

/**
 * @param {number} px
 * @param {number} pz
 * @param {number} radius
 * @param {number} count
 * @param {number} power
 */
function emitDebris(px,pz,radius,count,power) {
  for (let j=0; j<count; j++) {
    const angle=(j+Math.random())*TAU/count, nx=Math.cos(angle), nz=Math.sin(angle);
    const span=radius*(.26+Math.random()*.57), speed=1+Math.random()*power*.67;
    const size=.14+Math.random()*.28;
    const x0=px+nx*span, z0=pz+nz*span;
    const y0=sampleTerrainHeightAndNormal(x0,z0)+size+.18;
    const mat = j%7===0 ? DEBRIS_SOIL : j%3===0 ? DEBRIS_STONE_SLAB : DEBRIS_STONE_BLOCK;
    spawnDebrisPiece(x0,y0,z0,nx*speed,2.4+Math.random()*power*.82,nz*speed,mat,size,4.2+Math.random()*3.0);
  }
}

/**
 * @param {number} dt
 */
function stepDebris(dt) {
  if (!debrisStats.active) return;
  for (let k=debrisStats.active-1; k>=0; k--) {
    const i=debrisActiveList[k];
    if (!debrisLife[i]) {
      debrisActiveList[k]=debrisActiveList[--debrisStats.active];
      continue;
    }
    if ((debrisAge[i]+=dt)>=debrisLife[i]) {
      debrisLife[i]=0;
      debrisSleep[i]=0;
      debrisStats.total--;
      debrisActiveList[k]=debrisActiveList[--debrisStats.active];
      continue;
    }
    const mat=debrisMaterial[i];
    const isWood=mat===DEBRIS_WOOD_LOG || mat===DEBRIS_TWIG;
    const halfH=debrisSY[i]*0.42;
    let dx=debrisVX[i], dy=debrisVY[i], dz=debrisVZ[i];
    const px=debrisX[i], py=debrisY[i], pz=debrisZ[i];
    simulationHooks.sampleWaterAt(px,pz,waterSample);
    const wD=waterSample[0], wSurf=waterSample[1], wFx=waterSample[2], wFz=waterSample[3];
    const submerged=wD>0.08 && py-halfH<wSurf;
    if (submerged) {
      if (!debrisInWater[i]) {
        debrisInWater[i]=1;
        if (dy < -1.8) {
          simulationHooks.emitGpuBurst(px,wSurf+0.05,pz,isWood ? 6 : 8,3);
          simulationHooks.playSfx(SFX_WATER_SPLASH,px,pz);
        }
      }
      if (isWood) {
        // Wood & twigs float and drift faithfully with actual river/crater flow (flowVx, flowVz).
        const floatTarget=wSurf - halfH*0.25 + 0.04*Math.sin(simulation.time*3.4+i);
        const buoy=(floatTarget - py)*18.0 - dy*4.6;
        dy+=buoy*dt;
        const wDrag=Math.min(1, 3.2*dt);
        dx+=(wFx - dx)*wDrag;
        dz+=(wFz - dz)*wDrag;
        debrisAngVX[i]*=Math.max(0,1-4.0*dt);
        debrisAngVZ[i]*=Math.max(0,1-4.0*dt);
        debrisAngVY[i]*=Math.max(0,1-1.5*dt);
      } else {
        // Stone & soil sink through water with hydrodynamic drag.
        dy-=GRAVITY*0.52*dt;
        const wDrag=Math.max(0,1-2.8*dt);
        dx*=wDrag; dy*=Math.max(0,1-2.4*dt); dz*=wDrag;
        dx+=wFx*0.18*dt; dz+=wFz*0.18*dt;
        debrisAngVX[i]*=Math.max(0,1-3.2*dt);
        debrisAngVY[i]*=Math.max(0,1-3.2*dt);
        debrisAngVZ[i]*=Math.max(0,1-3.2*dt);
      }
    } else {
      debrisInWater[i]=0;
      const air=1-(isWood ? .48 : .34)*dt;
      dx*=air; dz*=air; dy-=GRAVITY*dt;
    }
    const nx=px+dx*dt, nz=pz+dz*dt, ny=py+dy*dt;
    const floor=sampleTerrainHeightAndNormal(nx,nz,groundSample)+Math.max(0.06,Math.min(debrisSX[i],debrisSY[i],debrisSZ[i])*0.45);
    let hitGround=false;
    if (ny<=floor) {
      debrisY[i]=floor;
      hitGround=true;
      const rest=isWood ? 0.42 : mat===DEBRIS_SOIL ? 0.16 : 0.28;
      const fric=isWood ? 0.56 : 0.72;
      const approach=resolveGroundVelocity(dx,dy,dz,rest,fric,0.65);
      dx=contactVelocity[0]; dy=contactVelocity[1]; dz=contactVelocity[2];
      if (approach<-0.75) {
        debrisStats.bounces++;
        const k=Math.min(1,0.4+Math.hypot(dx,dz)*0.2);
        debrisAngVX[i]*=k; debrisAngVZ[i]*=k;
      } else {
        debrisAngVX[i]*=Math.max(0,1-7.0*dt);
        debrisAngVY[i]*=Math.max(0,1-7.0*dt);
        debrisAngVZ[i]*=Math.max(0,1-7.0*dt);
      }
    } else {
      debrisY[i]=ny;
    }
    debrisX[i]=nx; debrisZ[i]=nz;
    debrisVX[i]=dx; debrisVY[i]=dy; debrisVZ[i]=dz;
    debrisPitch[i]+=debrisAngVX[i]*dt;
    debrisYaw[i]+=debrisAngVY[i]*dt;
    debrisRoll[i]+=debrisAngVZ[i]*dt;
    const spd2=dx*dx+dy*dy+dz*dz;
    const slope=Math.hypot(groundSample[1],groundSample[3]);
    const flowSpd=submerged ? Math.hypot(wFx,wFz) : 0;
    const canSleep=hitGround && spd2<0.045 && slope<0.32 && (!isWood || !submerged || flowSpd<0.06);
    if (canSleep && debrisAge[i]>0.6) {
      debrisVX[i]=debrisVY[i]=debrisVZ[i]=0;
      debrisAngVX[i]=debrisAngVY[i]=debrisAngVZ[i]=0;
      debrisSleep[i]=1;
      debrisStats.sleeping++;
      debrisActiveList[k]=debrisActiveList[--debrisStats.active];
    }
  }
}

/**
 * @param {number} sx
 * @param {number} sz
 */
function rebaseDebris(sx, sz) {
  for (let i = 0; i < DEBRIS_CAP; i++) if (debrisLife[i]) {
    debrisX[i] -= sx; debrisZ[i] -= sz;
  }
}

export {
  DEBRIS_STONE_SLAB, DEBRIS_STONE_BLOCK, spawnDebrisPiece, DEBRIS_TWIG, DEBRIS_WOOD_LOG,
  emitDebris, wakeDebrisInRadius, resetDebris, rebaseDebris, stepDebris, debrisLife, debrisX,
  debrisY, debrisZ, debrisAge, debrisMaterial, debrisSX, debrisSY, debrisSZ, debrisPitch,
  debrisYaw, debrisRoll, debrisStats, debrisActiveList, debrisVX, debrisVZ, debrisSleep,
  debrisInWater,
};
