// @ts-check
import {
  BODY_CENTER, THROW, SLAM_WINDUP, LEAP, OGRE_CLUB_Z, OGRE_CLUB_X, SHOULDER_Y,
  SHOULDER_Z, SHOULDER_X, OGRE, ARCHER, MAGE, GOBLIN, SKELETON, WOLF, WYVERN,
  GOLEM, BRUTE, ORC, BOSS_HEIGHT,
} from '../../config/constants.js';
import { SKILL_CONTACT } from '../../sim/combat.js';

const rigGLSL = `
mat2 rot(float a) { float c=cos(a),s=sin(a); return mat2(c,s,-s,c); }
vec3 bossLean(bool golem, float skill, float age, float walk, bool risen) {
  if (skill==2.) {
    float wind=smoothstep(0.,.54,age), hit=smoothstep(.54,.76,age);
    float recovery=smoothstep(.84,1.23,age);
    float direction=risen ? -1. : 1.;
    return vec3(direction*mix(mix(0.,-.92,wind),1.07,hit)*(1.-recovery),.15*hit*(1.-recovery),.09*wind*(1.-recovery));
  }
  if (skill==3.) {
    float crouch=smoothstep(.07,.46,age)*(1.-smoothstep(.46,.64,age));
    float land=smoothstep(1.30,1.39,age)*(1.-smoothstep(1.43,1.78,age));
    float airborne=smoothstep(.54,.77,age)*(1.-smoothstep(1.10,1.40,age));
    return vec3(.12*airborne,.30*crouch+.24*airborne+.46*land,.67*crouch+.50*land);
  }
  if (skill==4.) {
    float up=smoothstep(0.,.72,age), down=smoothstep(.76,.96,age), rest=1.-smoothstep(1.04,1.61,age);
    return vec3(0.,mix(-.12*up,.62,down)*rest,.56*down*rest);
  }
  if (skill==5.) {
    float wind=smoothstep(0.,.62,age), hit=smoothstep(.66,.84,age), rest=1.-smoothstep(.92,1.34,age);
    return vec3(.23*wind*(1.-hit),mix(-.20*wind,.36,hit)*rest,.13*hit*rest);
  }
  if (skill==1.) {
    float wind=smoothstep(0.,.54,age), hit=smoothstep(.54,.70,age), rest=1.-smoothstep(.78,1.24,age);
    return vec3(-.30*wind*(1.-hit),mix(-.13*wind,.34,hit)*rest,.20*hit*rest);
  }
  if (skill==9.) {
    float wind=smoothstep(0.,.70,age), hit=smoothstep(.72,.88,age), rest=1.-smoothstep(.95,1.56,age);
    return vec3(0.,mix(-.36*wind,.58,hit)*rest,mix(-.06*wind,.62,hit)*rest);
  }
  if (skill==10.) {
    float wind=smoothstep(0.,.46,age), hit=smoothstep(.48,.64,age), rest=1.-smoothstep(.72,1.16,age);
    return vec3(mix(-.55*wind,.68,hit)*rest,mix(-.12*wind,.32,hit)*rest,.22*hit*rest);
  }
  return vec3(walk*.15,0.,-abs(walk)*(golem ? .074 : .11));
}
void leanBoss(inout vec3 p, inout vec3 n, vec3 lean, float upper) {
  p.xz=rot(lean.x*upper)*p.xz; n.xz=rot(lean.x*upper)*n.xz;
  p.yz=vec2(2.29,0.)+rot(lean.y*upper)*(p.yz-vec2(2.29,0.));
  n.yz=rot(lean.y*upper)*n.yz;
  p.y-=lean.z;
}
void placeActor(inout vec3 p, inout vec3 n, float pivot, vec4 pose, vec4 style, vec4 body) {
  if (body.z>.5) {
    p.y-=pivot;
    mat2 tilt=rot(style.y), bank=rot(style.z);
    p.yz=tilt*p.yz; n.yz=tilt*n.yz;
    p.xy=bank*p.xy; n.xy=bank*n.xy;
    p.y+=style.w;
  }
  mat2 heading=rot(-pose.w);
  p.xz=heading*p.xz; n.xz=heading*n.xz;
  if (dot(body.xy,body.xy)>.00001) {
    vec3 up=vec3(body.x,sqrt(max(0.,1.-dot(body.xy,body.xy))),body.y);
    vec3 axis=vec3(up.z,0.,-up.x);
    p+=cross(axis,p)+cross(axis,cross(axis,p))/(1.+up.y);
    n+=cross(axis,n)+cross(axis,cross(axis,n))/(1.+up.y);
  }
  p+=pose.xyz;
}
bool lowLeg(float part) { return part==13. || part==14.; }
void bendLeg(inout vec3 p, inout vec3 n, float part, float hipY, float kneeY, float walk, float crouch) {
  float swing=(part==1. || part==13.) ? -walk : walk;
  if (lowLeg(part)) {
    mat2 knee=rot(max(0.,swing)*.86+crouch*.97);
    p.yz=vec2(kneeY,0.)+knee*(p.yz-vec2(kneeY,0.)); n.yz=knee*n.yz;
  }
  mat2 hip=rot(swing*.53-crouch*.56);
  p.yz=vec2(hipY,0.)+hip*(p.yz-vec2(hipY,0.)); n.yz=hip*n.yz;
}
`;

export const actorVS = `
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aPart;
layout(location=3) in vec4 iPose;
layout(location=4) in vec4 iAnim;
layout(location=5) in vec4 iStyle;
layout(location=6) in vec4 iBody;
uniform mat4 uVP;
uniform vec3 uHeroArm;
uniform vec4 uHeroJoints;
uniform bool uFirstPerson;
out vec3 vPos,vNormal;
flat out vec3 vStyle;
${rigGLSL}
void main() {
  vec3 p=aPos,n=aNormal;
  float part=aPart.x, type=iStyle.x, wave=iAnim.x, gait=iAnim.y, action=iAnim.z, age=iAnim.w;
  float skill=action==2. ? iBody.w : 0.;
  bool golem=type>=15. && type<=17., ogre=type>=9. && type<=11.;
  bool archer=type>=18. && type<=20., mage=type>=21. && type<=23.;
  bool orc=type>=28. && type<=30., brute=type>=31. && type<=33.;
  bool wyvern=type>=34. && type<=36.;
  if (type>=24. && type<=27. || (type>=12. && type<=14.)) {
    p*=iAnim.y;
    p.yz=rot(iAnim.x)*p.yz; n.yz=rot(iAnim.x)*n.yz;
    p.xy=rot(iAnim.z)*p.xy; n.xy=rot(iAnim.z)*n.xy;
  } else if (wyvern) {
    bool wyvDead=type==35.;
    float wyvSt=floor(iBody.w+0.1);
    bool wyvGround=action!=2. && wyvSt==3.;
    bool wyvTele=action!=2. && wyvSt==1.;
    bool wyvDive=action!=2. && wyvSt==2.;
    float flapAmp=wyvDead ? 0. : wyvDive ? 0.14 : wyvGround ? 0.11 : wyvTele ? 0.72 : 0.62;
    float flapBias=wyvDead ? -0.35 : wyvDive ? 0.42 : wyvGround ? -0.68 : 0.12;
    float wInner=sin(wave)*flapAmp+flapBias;
    float wOuter=sin(wave-0.72)*flapAmp*0.85;
    float buffetWind=skill==11. ? smoothstep(0.,.42,age)*(1.-smoothstep(.45,.66,age)) : 0.;
    float buffetSlam=skill==11. ? smoothstep(.42,.60,age)*(1.-smoothstep(.68,1.04,age)) : 0.;
    float tailWhip=skill==12. ? sin(clamp(age/1.0,0.,1.)*6.283185)*smoothstep(0.,.18,age)*(1.-smoothstep(.76,1.02,age)) : 0.;
    if (part==3. || part==4. || part==7. || part==8.) {
      float side=(part==3. || part==7.) ? -1. : 1.;
      float innerA=wInner+buffetWind*0.72-buffetSlam*0.95;
      float outerA=wOuter+buffetWind*0.25-buffetSlam*0.42;
      if (part==7. || part==8.) {
        vec2 tipPiv=vec2(side*2.75,2.45);
        mat2 oRot=rot(side*outerA);
        p.xy=tipPiv+oRot*(p.xy-tipPiv); n.xy=oRot*n.xy;
      }
      vec2 shPiv=vec2(side*0.78,2.30);
      mat2 iRot=rot(side*innerA);
      p.xy=shPiv+iRot*(p.xy-shPiv); n.xy=iRot*n.xy;
      if (buffetSlam>0.01) {
        mat2 fwd=rot(side*buffetSlam*0.48);
        p.xz=vec2(side*0.78,0.45)+fwd*(p.xz-vec2(side*0.78,0.45)); n.xz=fwd*n.xz;
      } else if (wyvDive) {
        mat2 sweep=rot(-side*0.38);
        p.xz=vec2(side*0.78,0.45)+sweep*(p.xz-vec2(side*0.78,0.45)); n.xz=sweep*n.xz;
      }
    } else if (part==5. || part==9.) {
      float tWave=sin(wave*0.85)*0.16;
      if (part==9.) {
        vec2 tipJ=vec2(0.,-2.65);
        mat2 tR2=rot(tWave*1.6+tailWhip*0.95);
        p.xz=tipJ+tR2*(p.xz-tipJ); n.xz=tR2*n.xz;
      }
      vec2 baseJ=vec2(0.,-1.15);
      mat2 tR1=rot(tWave+tailWhip*0.88);
      p.xz=baseJ+tR1*(p.xz-baseJ); n.xz=tR1*n.xz;
    } else if (part==1. || part==2.) {
      float side=part==1. ? -1. : 1.;
      float legA=(wyvGround && !wyvDead) ? sin(wave*1.1)*gait*side*0.52 : (wyvDead ? 0. : -0.92);
      mat2 lR=rot(legA);
      p.yz=vec2(1.42,-0.32)+lR*(p.yz-vec2(1.42,-0.32)); n.yz=lR*n.yz;
    } else if (part==6.) {
      float hNod=sin(wave*0.5)*0.08+(wyvTele ? -0.22 : 0.)+(buffetSlam*0.18);
      mat2 hR=rot(hNod);
      p.yz=vec2(2.38,1.25)+hR*(p.yz-vec2(2.38,1.25)); n.yz=hR*n.yz;
    }
    if (iBody.z<.5 && !wyvGround) {
      vec3 cp=vec3(0.,${BODY_CENTER[WYVERN]},0.);
      p-=cp;
      mat2 fp=rot(iStyle.y), fb=rot(iStyle.z);
      p.yz=fp*p.yz; n.yz=fp*n.yz;
      p.xy=fb*p.xy; n.xy=fb*n.xy;
      p+=cp;
    }
    p.y+=wyvGround ? abs(sin(wave))*gait*0.08 : sin(wave)*0.12;
  } else if (golem || ogre || brute) {
    bool risen=type==11. || type==17. || type==33.;
    float walk=action==2. ? 0. : sin(wave)*gait;
    vec3 lean=bossLean(golem || brute,skill,age,walk,risen);
    if (part==1. || part==2. || lowLeg(part)) {
      float tuck=skill==3. ? smoothstep(.55,.79,age)*(1.-smoothstep(1.10,1.38,age)) : 0.;
      float hipY=golem ? 1.92 : brute ? 1.58 : 1.73;
      float kneeY=golem ? 1.01 : brute ? .82 : .91;
      bendLeg(p,n,part,hipY,kneeY,walk+tuck*.46,max(0.,lean.z)+tuck*.65);
    } else if (brute && (part==3. || part==12.)) {
      float up=skill==9. ? smoothstep(0.,.68,age) : 0.;
      float down=skill==9. ? smoothstep(.72,.88,age) : 0.;
      float rest=skill==9. ? smoothstep(.96,1.56,age) : 0.;
      float shoulder=mix(mix(-walk*.34-.18,-2.85,up),-.65,down);
      shoulder=mix(shoulder,-.18,rest);
      float elbow=mix(mix(shoulder-.26-abs(walk)*.16,-2.72,up),-.52,down);
      elbow=mix(elbow,shoulder-.26,rest);
      if (part==12.) {
        mat2 bend=rot(elbow-shoulder);
        p.yz=vec2(2.42,0.)+bend*(p.yz-vec2(2.42,0.)); n.yz=bend*n.yz;
      }
      mat2 arm=rot(shoulder);
      p.yz=vec2(3.38,0.)+arm*(p.yz-vec2(3.38,0.)); n.yz=arm*n.yz;
      mat2 sYaw=rot(lean.x*.22+walk*.11);
      p.xz=vec2(1.26,0.)+sYaw*(p.xz-vec2(1.26,0.)); n.xz=sYaw*n.xz;
    } else if (brute && part>=6.) {
      float wind=0., hit=0., rest=0.;
      if (skill==9.) {
        wind=smoothstep(0.,.68,age); hit=smoothstep(.72,.88,age); rest=smoothstep(.96,1.56,age);
      } else if (skill==10.) {
        wind=smoothstep(0.,.46,age); hit=smoothstep(.48,.64,age); rest=smoothstep(.72,1.16,age);
      }
      float clob=skill==10. ? 1. : 0.;
      float upper=mix(mix(-.20-walk*.28,mix(-2.92,-1.35,clob),wind),mix(-.58,-1.18,clob),hit);
      float fore=mix(mix(-.62-walk*.15,mix(-2.78,-1.55,clob),wind),mix(-1.12,-1.48,clob),hit);
      upper=mix(upper,-.20,rest); fore=mix(fore,-.62,rest);
      vec2 shoulder=vec2(3.38,0.), elbow=shoulder+rot(upper)*vec2(-.96,0.);
      vec2 grip=elbow+rot(fore)*vec2(-.88,0.);
      float maulAngle=mix(mix(-1.05-walk*.12,mix(-3.55,-1.45,clob),wind),mix(-1.55,-1.32,clob),hit);
      maulAngle=mix(maulAngle,-1.05,rest);
      float limb=part==6. ? upper : part==7. || part==8. ? fore : maulAngle;
      vec2 joint=part==6. ? shoulder : part==7. ? elbow : grip;
      p.x+=-1.26;
      p.yz=joint+rot(limb)*p.yz; n.yz=rot(limb)*n.yz;
      if (skill==10.) {
        float swing=mix(mix(0.,-.58,wind),.62,hit)*(1.-rest);
        p.xz=vec2(-1.26,0.)+rot(swing)*(p.xz-vec2(-1.26,0.)); n.xz=rot(swing)*n.xz;
      }
    } else if (golem && part>=6.) {
      bool throwing=skill==5.;
      float up=skill==4. ? smoothstep(0.,.72,age) : throwing ? smoothstep(0.,.67,age) : 0.;
      float down=skill==4. ? smoothstep(.76,.96,age) : throwing ? smoothstep(.77,.98,age) : 0.;
      float recovery=skill==4. ? smoothstep(1.04,1.61,age) : throwing ? smoothstep(.97,1.36,age) : 0.;
      if (part==15.) {
        if (!throwing || age>=${SKILL_CONTACT[THROW]}) { gl_Position=vec4(2.,2.,2.,1.); return; }
        p+=vec3(0.,mix(2.35,5.53,up),mix(1.35,1.28,up));
      } else {
        float side=part>=10. ? 1. : -1.;
        float limbPart=part>=10. ? part-4. : part;
        float upper=mix(mix(-.18+walk*.31*side,throwing ? -2.43 : -2.97,up),
          throwing ? -1.63 : -.76,down);
        float fore=mix(mix(-.34+walk*.19*side,throwing ? -2.61 : -2.82,up),
          throwing ? -1.91 : -.55,down);
        upper=mix(upper,-.18,recovery); fore=mix(fore,-.34,recovery);
        vec2 shoulder=vec2(3.74,0.), elbow=shoulder+rot(upper)*vec2(-1.15,0.);
        vec2 grip=elbow+rot(fore)*vec2(-1.04,0.);
        float gather=throwing ? .55*(1.-down)*(1.-recovery) : 0.;
        p.x+=side*(1.28-gather*(limbPart==6. ? .21 : limbPart==7. ? .58 : 1.));
        p.yz=(limbPart==6. ? shoulder : limbPart==7. ? elbow : grip)+rot(limbPart==6. ? upper : fore)*p.yz;
        n.yz=rot(limbPart==6. ? upper : fore)*n.yz;
      }
    } else if (ogre && (part==3. || part==12.)) {
      float shoulder=-walk*.39-.20+lean.x*.48-lean.y*.55-(skill==3. ? .41*sin(clamp((age-.54)/.85,0.,1.)*3.14159) : 0.);
      float elbow=shoulder-.28-abs(walk)*.19;
      if (part==12.) {
        mat2 bend=rot(elbow-shoulder);
        p.yz=vec2(2.66,0.)+bend*(p.yz-vec2(2.66,0.)); n.yz=bend*n.yz;
      }
      mat2 arm=rot(shoulder);
      p.yz=vec2(3.44,0.)+arm*(p.yz-vec2(3.44,0.)); n.yz=arm*n.yz;
      mat2 shoulderYaw=rot(lean.x*.26+walk*.13);
      p.xz=vec2(.96,0.)+shoulderYaw*(p.xz-vec2(.96,0.)); n.xz=shoulderYaw*n.xz;
    } else if (ogre && part>=6.) {
      float wind=0., hit=0., rest=0.;
      if (skill==1.) {
        wind=smoothstep(0.,.53,age); hit=smoothstep(.53,${SLAM_WINDUP},age); rest=smoothstep(.79,1.25,age);
      } else if (skill==2.) {
        wind=smoothstep(0.,.53,age); hit=smoothstep(.54,.76,age); rest=smoothstep(.84,1.23,age);
      } else if (skill==3.) {
        wind=smoothstep(.26,.70,age); hit=smoothstep(1.23,${SKILL_CONTACT[LEAP]},age); rest=smoothstep(1.46,1.84,age);
      }
      float sweeping=skill==2. ? 1. : 0.;
      float upper=mix(mix(-.21-walk*.32,mix(-2.49,-1.20,sweeping),wind),mix(-.63,-1.50,sweeping),hit);
      float fore=mix(mix(-.78-walk*.18,mix(-2.37,-1.65,sweeping),wind),mix(-1.34,-1.53,sweeping),hit);
      upper=mix(upper,-.21,rest); fore=mix(fore,-.78,rest);
      vec2 shoulder=vec2(3.44,0.), elbow=shoulder+rot(upper)*vec2(-.84,0.);
      vec2 grip=elbow+rot(fore)*vec2(-.80,0.);
      vec2 aim=vec2(lean.z+gait-(skill==3. ? .35 : 0.),${OGRE_CLUB_Z})-grip;
      float target=skill==2. ? -1.57 : atan(-aim.y,-aim.x);
      float clubAngle=mix(mix(-1.19-walk*.14,mix(-3.66,-1.50,sweeping),wind),target,hit);
      clubAngle=mix(clubAngle,-1.19,rest);
      float limb=part==6. ? upper : part==7. || part==8. ? fore : clubAngle;
      vec2 joint=part==6. ? shoulder : part==7. ? elbow : grip;
      if (part==9. && skill==1.) p.y*=mix(1.,clamp(length(aim)/2.57,.7,1.38),hit*(1.-rest));
      p.x+=${OGRE_CLUB_X};
      p.yz=joint+rot(limb)*p.yz; n.yz=rot(limb)*n.yz;
      if (skill==2.) {
        float direction=risen ? -1. : 1.;
        float swing=direction*mix(mix(0.,-.64,wind),.67,hit)*(1.-rest);
        p.xz=vec2(${OGRE_CLUB_X},0.)+rot(swing)*(p.xz-vec2(${OGRE_CLUB_X},0.)); n.xz=rot(swing)*n.xz;
      }
    }
    float upper=smoothstep(1.65,2.57,p.y);
    if (part>=3. && !lowLeg(part)) upper=1.;
    leanBoss(p,n,lean,upper);
  } else if (orc) {
    float stompLift=skill==8. ? smoothstep(0.,.34,age)*(1.-smoothstep(.36,.48,age)) : 0.;
    float stompDrop=skill==8. ? smoothstep(.36,.48,age)*(1.-smoothstep(.54,.84,age)) : 0.;
    float chop=(action==2. && skill==0.) ? smoothstep(0.,.22,age)*(1.-smoothstep(.26,.54,age)) : 0.;
    float chopBack=(action==2. && skill==0.) ? sin(clamp(age/.24,0.,1.)*3.14159) : 0.;
    if (part==1. || part==2.) {
      float side=part==1. ? 1. : -1.;
      float bend=sin(wave)*gait*side*.58;
      if (part==2. && skill==8.) bend-=stompLift*1.15-stompDrop*.35;
      mat2 leg=rot(bend);
      p.yz=vec2(.92,0.)+leg*(p.yz-vec2(.92,0.)); n.yz=leg*n.yz;
    } else if (part==3. || part==4.) {
      float side=part==3. ? -1. : 1.;
      float bend=sin(wave)*gait*side*.42;
      if (part==4.) bend+=.92*chopBack-1.55*chop;
      if (skill==8.) bend-=.45*stompLift;
      mat2 arm=rot(bend);
      p.yz=vec2(1.55,0.)+arm*(p.yz-vec2(1.55,0.)); n.yz=arm*n.yz;
    }
    p.y+=abs(sin(wave))*gait*.055-stompDrop*.24;
    p.z+=chop*.16;
  } else if (archer || mage) {
    float aim=skill>0. ? smoothstep(.02,.39,age)*(1.-smoothstep(mage ? .58 : .54,.86,age)) : 0.;
    float gaitWave=sin(wave)*gait;
    if (part==1. || part==2.) {
      mat2 step=rot(gaitWave*(part==1. ? -.66 : .66));
      p.yz=vec2(.93,0.)+step*(p.yz-vec2(.93,0.)); n.yz=step*n.yz;
    } else if (archer && part>=3. && part<=7.) {
      if (part==4.) {
        mat2 step=rot(gaitWave*.21*(1.-aim));
        p.yz=vec2(1.45,0.)+step*(p.yz-vec2(1.45,0.)); n.yz=step*n.yz;
        p+=vec3(.70,.135,-.08)*aim*(1.-smoothstep(1.15,1.49,aPos.y));
      } else {
        if (part==6.) p.z-=aim*.42*(1.-smoothstep(.0,.54,abs(p.y-1.10)));
        mat2 bow=rot(-gaitWave*.21-aim*.95);
        p.yz=vec2(1.46,0.)+bow*(p.yz-vec2(1.46,0.)); n.yz=bow*n.yz;
      }
    } else if (mage && part>=3.) {
      if (part==4. || part==7.) {
        mat2 staffLift=rot(gaitWave*.17-aim*.45);
        p.yz=vec2(1.43,0.)+staffLift*(p.yz-vec2(1.43,0.)); n.yz=staffLift*n.yz;
        p.yz+=vec2(.10,.35)*aim*smoothstep(.46,.57,age);
      } else if (part==3.) {
        mat2 arm=rot(-gaitWave*.20-aim*.60);
        p.yz=vec2(1.43,0.)+arm*(p.yz-vec2(1.43,0.)); n.yz=arm*n.yz;
      }
    }
    p.y+=abs(gaitWave)*.058;
  } else if (type<3.5) {
    float lunge=action==2. ? pow(sin(clamp(age/.48,0.,1.)*3.14159),2.) : 0.;
    if (part>=1. && part<=4.) {
      float pair=part==1. || part==4. ? 1. : -1.;
      vec2 pivot=vec2(part<3. ? .72 : .73,part<3. ? .44 : -.53);
      mat2 leg=rot(sin(wave)*gait*.66*pair+lunge*(part<3. ? .7 : -.34));
      p.yz=pivot+leg*(p.yz-pivot); n.yz=leg*n.yz;
    } else if (part==5.) {
      mat2 tail=rot(sin(wave*.64+.8)*(.17+gait*.23));
      p.xz=vec2(0,-.68)+tail*(p.xz-vec2(0,-.68)); n.xz=tail*n.xz;
    } else if (part==6.) {
      mat2 head=rot(-lunge*.31+sin(wave)*gait*.05);
      p.yz=vec2(.94,.43)+head*(p.yz-vec2(.94,.43)); n.yz=head*n.yz;
    }
    p.y+=abs(sin(wave))*gait*.071+lunge*.12;
    p.z+=lunge*.24;
  } else if (type>=6.) {
    float stab=action==2. ? smoothstep(0.,.14,age)*(1.-smoothstep(.15,.32,age)) : 0.;
    float pull=action==2. ? sin(clamp(age/.14,0.,1.)*3.14159) : 0.;
    if (part>=1. && part<=4.) {
      float side=part==1. || part==4. ? 1. : -1.;
      vec2 pivot=part<3. ? vec2(.64,-.05) : vec2(1.04,.042);
      float bend=sin(wave*1.19)*gait*side*(part<3. ? .69 : .47);
      if (part==4.) bend+=.74*pull-1.28*stab;
      mat2 limb=rot(bend);
      p.yz=pivot+limb*(p.yz-pivot); n.yz=limb*n.yz;
    }
    float torso=part>=3. ? 1. : part>=1. ? 0. : smoothstep(.49,1.03,aPos.y);
    mat2 hunch=rot((.12+.17*gait+.23*stab)*torso);
    vec2 waist=vec2(.58,0.);
    p.yz=waist+hunch*(p.yz-waist); n.yz=hunch*n.yz;
    p.y+=abs(sin(wave*1.19))*gait*.052;
    p.z+=stab*.13;
  } else if (type==5. && part>=6.) {
    vec2 joint=part==6. ? vec2(${SHOULDER_Y},${SHOULDER_Z}) : part==7. ? uHeroJoints.xy : uHeroJoints.zw;
    float angle=part==6. ? uHeroArm.x : part==7. ? uHeroArm.y : uHeroArm.z;
    mat2 limb=rot(angle);
    p.x+=${SHOULDER_X}; p.yz=joint+limb*p.yz; n.yz=limb*n.yz;
    p.y+=abs(sin(wave))*gait*.052;
  } else {
    if (type==5. && uFirstPerson) {
      gl_Position=vec4(2.,2.,2.,1.);
      return;
    }
    float swing=action==2. ? sin(clamp(age/.48,0.,1.)*3.14159) : 0.;
    if (part>=1. && part<=4.) {
      float side=part==1. || part==4. ? 1. : -1.;
      vec2 pivot=vec2(part<3. ? .84 : 1.47,0);
      float bend=sin(wave)*gait*side*(part<3. ? .62 : .39);
      if (part==4.) bend-=swing*1.72;
      mat2 limb=rot(bend);
      p.yz=pivot+limb*(p.yz-pivot); n.yz=limb*n.yz;
    }
    if (type==5. && part==5.) {
      p.z-=max(0.,1.27-p.y)*(.08+.20*gait+.07*sin(wave));
    }
    p.y+=abs(sin(wave))*gait*.052;
  }
  float pivot=wyvern ? ${BODY_CENTER[WYVERN]} : golem ? ${BODY_CENTER[GOLEM]} : brute ? ${BODY_CENTER[BRUTE]} : ogre ? ${BODY_CENTER[OGRE]} :
    orc ? ${BODY_CENTER[ORC]} : archer ? ${BODY_CENTER[ARCHER]} : mage ? ${BODY_CENTER[MAGE]} :
    type>=6. ? ${BODY_CENTER[GOBLIN]} : type==4. ? ${BODY_CENTER[SKELETON]} : ${BODY_CENTER[WOLF]};
  placeActor(p,n,pivot,iPose,iStyle,iBody);
  vPos=p; vNormal=n;
  vStyle=vec3(type,aPart.y,action==4. ? 1.-clamp(age/.6,0.,1.) : 0.);
  gl_Position=uVP*vec4(vPos,1);
}`;

/** @param {string} atmosphereGLSL */
export const buildActorFS = atmosphereGLSL => `
in vec3 vPos,vNormal;
flat in vec3 vStyle;
out vec4 outColor;
${atmosphereGLSL}
void main() {
  float type=vStyle.x, m=vStyle.y;
  vec3 n=normalize(vNormal), eye=normalize(uEye-vPos);
  float rim=pow(1.-max(0.,dot(n,eye)),2.6);
  vec3 base=vec3(0.35);
  vec3 emissive=vec3(0.0);
  float metallic=0.0;
  float rough=0.72;
  bool risen=false;
  if(type>=34. && type<=36.) {
    risen=type==36.; bool dead=type==35.;
    vec3 edge=mix(vec3(.50,.22,1.),vec3(.18,.86,.98),smoothstep(-.60,.65,n.x+.4*n.z));
    vec3 raw=m<.5 ? vec3(.22,.19,.20) : m<1.5 ? vec3(.42,.15,.14) :
      m<2.5 ? vec3(.34,.25,.20) : m<3.5 ? vec3(.14,.11,.12) :
      m<4.5 ? vec3(1.,.48,.12) : vec3(.38,.14,.11);
    rough = m>=4.5 ? 0.76 : 0.48;
    if (risen) {
      base=mix(vec3(.095,.075,.165),raw,.22);
      emissive=toLinear(edge)*(0.09+rim*(1.15+0.42*vStyle.z));
      if (m>=4. && m<4.5) { base=vec3(.08); emissive=toLinear(vec3(.34,.92,1.))*1.8+toLinear(edge)*.5; }
      if (m>=4.5) emissive+=toLinear(edge)*(.28+.55*rim);
    } else {
      base=raw*(dead ? .64 : 1.);
      emissive=toLinear(vec3(.18,.06,.02))*rim*0.6;
      if (m>=4. && m<4.5) emissive=dead ? vec3(0.0) : toLinear(vec3(1.,.56,.16))*1.9;
    }
  } else if(type>=24. && type<=27.) {
    risen=type==25. || type==27.;
    vec3 energy=risen ? vec3(.30,.78,1.) : vec3(1.,.55,.23);
    base=type>=26. ? mix(vec3(.25,.197,.167),vec3(.49,.36,.27),m*.72) : vec3(.34,.19,.11);
    if (m>=1. && type<26.) emissive=toLinear(energy)*1.6;
    if (risen) { base=mix(base,vec3(.08,.07,.15),.65); emissive+=toLinear(energy)*(.25+rim*.95); }
  } else if(type>=28. && type<=30.) {
    risen=type==30.; bool dead=type==29.;
    vec3 edge=mix(vec3(.48,.29,.98),vec3(.18,.76,.88),smoothstep(-.60,.65,n.x+.4*n.z));
    vec3 raw=m<.5 ? vec3(.24,.34,.18) : m<1.5 ? vec3(.32,.40,.22) :
      m<2.5 ? vec3(.28,.19,.13) : m<3.5 ? vec3(.19,.17,.16) :
      m<4.5 ? vec3(.95,.54,.19) : m<5.5 ? vec3(.58,.62,.64) : vec3(.34,.22,.13);
    if (m>=5. && m<5.5) { metallic=0.68; rough=0.34; }
    if (risen) {
      base=mix(vec3(.095,.082,.15),raw,.22);
      emissive=toLinear(edge)*(0.08+rim*(0.98+0.36*vStyle.z));
      if (m>=4. && m<4.5) emissive=toLinear(vec3(.34,.85,1.))*1.6+toLinear(edge)*.35;
      if (m>=5. && m<5.5) emissive+=toLinear(edge)*(.22+.55*rim);
    } else {
      base=raw*(dead ? .69 : 1.);
      if (m>=4. && m<4.5 && !dead) emissive=toLinear(vec3(.98,.54,.18))*1.2;
    }
  } else if(type>=31. && type<=33.) {
    risen=type==33.; bool dead=type==32.;
    vec3 edge=mix(vec3(.50,.26,1.),vec3(.16,.76,.90),smoothstep(-.60,.68,n.x+.35*n.z));
    vec3 raw=m<.5 ? vec3(.38,.24,.20) : m<1.5 ? vec3(.49,.34,.26) :
      m<2.5 ? vec3(.24,.15,.11) : m<3.5 ? vec3(.18,.16,.15) :
      m<4.5 ? vec3(1.,.44,.16) : m<5.5 ? vec3(.36,.33,.30) : vec3(.31,.21,.13);
    rough=0.62;
    if (risen) {
      base=mix(vec3(.09,.078,.148),raw,.19);
      emissive=toLinear(edge)*(0.08+rim*(1.05+0.42*vStyle.z));
      if (m>=4. && m<4.5) emissive=toLinear(vec3(.34,.86,1.))*1.7+toLinear(edge)*.4;
      if (m>=6.) emissive=toLinear(vec3(.18,.38,.58))*1.1+toLinear(edge)*.5;
    } else {
      base=raw*(dead ? .66 : 1.);
      if (m>=4. && m<4.5 && !dead) emissive=toLinear(vec3(1.,.44,.16))*1.5;
    }
  } else if(type>=15. && type<=23.) {
    bool golem=type<=17., archer=type>=18. && type<=20.;
    risen=type==17. || type==20. || type==23.; bool dead=type==16. || type==19. || type==22.;
    vec3 edge=mix(vec3(.49,.28,.98),vec3(.16,.75,.88),smoothstep(-.60,.65,n.x+.4*n.z));
    vec3 glow=risen ? vec3(.35,.82,1.)+edge*.2 :
      golem ? vec3(1.0,.48,.09) : archer ? vec3(.83,.67,.34) : vec3(.98,.24,.075);
    vec3 stone=m<.5 ? vec3(.29,.251,.224) : m<1.5 ? vec3(.46,.393,.312) : vec3(.19,.186,.175);
    vec3 cloth=archer ? vec3(.22,.32,.213) : vec3(.33,.139,.231);
    vec3 raw=golem ? stone : m<.5 ? cloth : m<1.5 ? cloth*.62 :
      m<2.5 ? vec3(.49,.34,.234) : vec3(.43,.276,.144);
    rough=golem ? 0.56 : 0.76;
    if (risen) {
      base=mix(vec3(.092,.08,.145),raw,.18);
      emissive=toLinear(edge)*(0.075+rim*(1.02+0.40*vStyle.z));
    } else base=raw*(dead ? .64 : 1.);
    if(m>=4. && !dead) emissive=toLinear(glow)*(m>4.5 ? 1.15 : 1.75);
  } else if(type>=12.) {
    base=(type==12. ? vec3(.24,.156,.117) : type==13. ? vec3(.36,.314,.278) : vec3(.68,.58,.41))*(.77+.23*m);
  } else if(type>=9.) {
    vec3 edge=mix(vec3(.50,.26,1.),vec3(.13,.70,.84),smoothstep(-.65,.70,n.x+.35*n.z));
    if (type==11.) {
      risen=true;
      base=m<1. ? vec3(.095,.08,.14) : m<2. ? vec3(.21,.18,.28) :
        m<3. ? vec3(.12,.12,.19) : m<4. ? vec3(.09,.07,.13) : vec3(.12,.11,.17);
      emissive=toLinear(edge)*(rim*(1.05+0.40*vStyle.z)+0.06);
      if (m==4.) emissive=toLinear(vec3(.33,.83,1.))*1.8+toLinear(edge)*.35;
      if (m==6.) emissive=toLinear(vec3(.18,.34,.57))*1.0+toLinear(edge)*.55;
    } else {
      base=(m<1. ? vec3(.33,.254,.217) : m<2. ? vec3(.61,.49,.358) :
        m<3. ? vec3(.34,.218,.155) : m<4. ? vec3(.246,.166,.123) : vec3(.34,.289,.242))*(type==10. ? .74 : 1.);
      if (m==4. && type==9.) emissive=toLinear(vec3(.94,.40,.18))*1.5;
      if (m==6.) base=type==9. ? vec3(.58,.20,.098) : vec3(.27,.14,.099);
    }
  } else if(type<3.5) {
    if(type==3.) {
      risen=true;
      base=mix(vec3(.105,.118,.175),vec3(.165,.178,.245),m<.5 ? .74 : m<1.5 ? .13 : .92);
      if(m>2.5 && m<3.5) base=vec3(.085,.092,.135);
      vec3 edge=mix(vec3(.49,.32,1.),vec3(.22,.70,.78),smoothstep(-.5,.65,n.x+.4*n.z));
      emissive=toLinear(edge)*(rim*(0.88+0.36*vStyle.z)+0.075);
      if(m>3.5) emissive=toLinear(vec3(.34,.78,.86))*1.6+toLinear(edge)*.35;
    } else {
      base=(m<.5 ? vec3(.405,.331,.265) : m<1.5 ? vec3(.324,.270,.232) : m<2.5 ? vec3(.57,.48,.358) : vec3(.158,.115,.105))*((type==2.) ? .71 : 1.);
      if(m>3.5 && type==1.) emissive=toLinear(vec3(1.,.65,.184))*1.5;
    }
  } else if(type==4.) {
    base=m<.5 ? vec3(.73,.69,.57) : m<1.5 ? vec3(.26,.31,.29) : m<2.5 ? vec3(.32,.43,.43) : m<3.5 ? vec3(.14,.16,.16) : vec3(.52,.83,.75);
    if (m>=1.5 && m<2.5) { metallic=0.58; rough=0.35; }
    emissive=toLinear(vec3(.14,.25,.21))*rim*0.45;
    if (m>=3.5) emissive=toLinear(vec3(.52,.88,.80))*1.2;
  } else if(type>=6.) {
    vec3 edge=mix(vec3(.49,.32,1.),vec3(.22,.70,.78),smoothstep(-.5,.65,n.x+.4*n.z));
    if(type==8.) {
      risen=true;
      base=m<1.5 ? vec3(.17,.19,.18) : m<2.5 ? vec3(.13,.125,.165) : vec3(.095,.09,.135);
      emissive=toLinear(edge)*(rim*(0.92+0.38*vStyle.z)+0.07);
      if(m==4.) emissive=toLinear(vec3(.43,.84,.92))*1.6;
      if(m==5.) { metallic=0.65; rough=0.34; emissive+=toLinear(edge)*(.22+.65*rim); }
    } else {
      base=(m<.5 ? vec3(.349,.431,.231) : m<1.5 ? vec3(.435,.514,.29)
        : m<2.5 ? vec3(.304,.204,.146) : m<3.5 ? vec3(.17,.131,.11)
        : m<4.5 ? vec3(.87,.65,.25) : m<5.5 ? vec3(.63,.66,.67) : vec3(.41,.31,.21))*(type==7. ? .79 : 1.);
      if (m>=4.5 && m<5.5) { metallic=0.65; rough=0.36; }
      if (m>=3.5 && m<4.5 && type==6.) emissive=toLinear(vec3(.92,.68,.24))*1.1;
    }
  } else {
    base=m<.5 ? vec3(.18,.11,.16) : m<1.5 ? vec3(.28,.17,.22) : m<2.5 ? vec3(.57,.39,.26) : m<3.5 ? vec3(.12,.085,.13) : m<4.5 ? vec3(.55,.48,.94) : vec3(.59,.42,.37);
    emissive=toLinear(vec3(.38,.24,.50))*rim*0.55;
    if (m>=3.5 && m<4.5) emissive=toLinear(vec3(.58,.48,1.))*1.5;
  }
  vec3 albedoLin = toLinear(base);
  float wetExp = uWeatherParams.x * (0.45 + 0.55 * clamp(n.y * 0.6 + 0.4, 0.0, 1.0));
  albedoLin *= mix(1.0, 0.68, wetExp * 0.65);
  rough = mix(rough, 0.16, wetExp * 0.78);
  vec3 lit = pbrLight(albedoLin, n, eye, rough, metallic, 0.92, vPos);
  if (risen) lit += vec3(0.015, 0.013, 0.032);
  outColor = vec4(finalizeColor(lit + emissive, vPos), 1);
}`;
export const actorShadowVS = actorVS.replace(/uniform mat4 uVP;/, 'uniform mat4 uShadowVP;').replace(/uVP\*vec4\(vPos,1\)/, 'uShadowVP*vec4(vPos,1)');
export const bossBarVS = `
layout(location=0) in vec2 aCorner;
layout(location=3) in vec4 iPose;
layout(location=4) in vec4 iAnim;
layout(location=5) in vec4 iStyle;
layout(location=6) in vec4 iBody;
uniform mat4 uVP;
uniform vec3 uRight,uUp;
out vec2 vUV;
flat out vec2 vVitals;
${rigGLSL}
void main() {
  bool golem=iStyle.x>=15. && iStyle.x<=17.;
  bool brute=iStyle.x>=31. && iStyle.x<=33.;
  bool wyvern=iStyle.x>=34. && iStyle.x<=36.;
  bool risen=iStyle.x==11. || iStyle.x==17. || iStyle.x==33. || iStyle.x==36.;
  float skill=iAnim.z==2. ? floor(iBody.w) : 0.;
  float walk=iAnim.z==2. ? 0. : sin(iAnim.x)*iAnim.y;
  vec3 p=wyvern ? vec3(0.,${BOSS_HEIGHT[WYVERN]},.25) : golem ? vec3(-.07,${BOSS_HEIGHT[GOLEM]},.19) : brute ? vec3(0.,${BOSS_HEIGHT[BRUTE]},.08) : vec3(0.,${BOSS_HEIGHT[OGRE]},-.12);
  vec3 n=vec3(0.,1.,0.);
  if (!wyvern) leanBoss(p,n,bossLean(golem || brute,skill,iAnim.w,walk,risen),1.);
  placeActor(p,n,wyvern ? ${BODY_CENTER[WYVERN]} : golem ? ${BODY_CENTER[GOLEM]} : brute ? ${BODY_CENTER[BRUTE]} : ${BODY_CENTER[OGRE]},iPose,iStyle,iBody);
  p.y+=.52;
  vec4 clip=uVP*vec4(p,1.);
  float scale=clamp(clip.w*.038,1.,1.54);
  p+=scale*(aCorner.x*1.28*uRight+aCorner.y*.135*uUp);
  vUV=aCorner*.5+.5;
  vVitals=vec2(fract(iBody.w)*2.,risen ? 1. : 0.);
  gl_Position=uVP*vec4(p,1.);
}`;
export const bossBarFS = `
in vec2 vUV;
flat in vec2 vVitals;
out vec4 outColor;
void main() {
  vec2 p=vUV;
  if (min(p.x,1.-p.x)<.012 && min(p.y,1.-p.y)<.17) discard;
  bool inside=p.x>.024 && p.x<.976 && p.y>.19 && p.y<.81;
  vec3 color=vec3(.086,.053,.069);
  if (inside) {
    color=vec3(.22,.14,.157);
    float fill=1.-smoothstep(vVitals.x-.004,vVitals.x+.004,(p.x-.024)/.952);
    vec3 left=vVitals.y>.5 ? vec3(.43,.25,.91) : vec3(.81,.20,.12);
    vec3 right=vVitals.y>.5 ? vec3(.23,.87,.95) : vec3(1.,.64,.23);
    color=mix(color,mix(left,right,p.x)*(p.y<.42 ? .80 : 1.),fill);
  }
  outColor=vec4(color,.94);
}`;


// Geometry builders run once. Each part uses flat normals and the same attribute layout.
