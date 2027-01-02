// @ts-check
import {
  BOLT_CAP, BRIDGE_SEGS, CAPACITY, CHUNK_CELLS, CLIP_SNAP, DEBRIS_CAP, EFFECT_CAP, FOREARM, PORTAL_CAP,
  STAFF_TIP, TAU, TERRAIN_CELL, TILE_SIZE, UPPER_ARM,
} from '../config/constants.js';
import { camera, deltaState, player, worldOrigin } from '../core/state.js';
import { MAX_SHOCKS } from '../sim/combat.js';
import { SHOT_CAP } from '../sim/projectiles.js';
import { hasDeltaChunk } from '../world/deltaChunks.js';
import { PIER_POSITIONS, PROP_WALL, PROP_PILLAR, PROP_MONOLITH, PROP_STUMP, PROP_PINE, PROP_OAK } from '../world/props.js';
import {
  BRIDGE_ARCH_DROP, BRIDGE_CROWN_Y, BRIDGE_HALF_SPAN, BRIDGE_HALF_WIDTH, BRIDGE_TX, BRIDGE_TZ,
  BRIDGE_UX, BRIDGE_UZ, BRIDGE_X, BRIDGE_Z, RIVER_WATER_Y,
} from '../world/terrain.js';
import { WATER_N } from '../world/water.js';

/** @typedef {ReturnType<typeof makeBatch>} InstanceBatch */
/** @typedef {ReturnType<typeof makeEnvDynamicBatch>} CustomBatch */
/** @typedef {ReturnType<typeof createTerrainMeshes>} TerrainMeshes */
/** @typedef {ReturnType<typeof createInstanceMeshes>['batches']} InstanceBatches */

// Geometry builders run once. Each part uses flat normals and the same attribute layout.
/**
 * @param {number[]} mesh
 * @param {number[]} a
 * @param {number[]} b
 * @param {number[]} c
 * @param {number} part
 * @param {number} material
 */
function triangle(mesh,a,b,c,part,material) {
  const ux=b[0]-a[0], uy=b[1]-a[1], uz=b[2]-a[2];
  const vx=c[0]-a[0], vy=c[1]-a[1], vz=c[2]-a[2];
  const nx=uy*vz-uz*vy, ny=uz*vx-ux*vz, nz=ux*vy-uy*vx;
  const inv=1/(Math.hypot(nx,ny,nz)||1);
  for (const p of [a,b,c]) mesh.push(...p,nx*inv,ny*inv,nz*inv,part,material);
}
/**
 * @param {number[]} mesh
 * @param {number[]} a
 * @param {number[]} b
 * @param {number[]} c
 * @param {number[]} d
 * @param {number} part
 * @param {number} material
 */
function quad(mesh,a,b,c,d,part,material) {
  triangle(mesh,a,b,c,part,material);
  triangle(mesh,a,c,d,part,material);
}
/**
 * @param {number[]} mesh
 * @param {number} cx
 * @param {number} y0
 * @param {number} y1
 * @param {number} cz
 * @param {number} r0x
 * @param {number} r0z
 * @param {number} r1x
 * @param {number} r1z
 * @param {number} part
 * @param {number} material
 * @param {number} [tipX]
 * @param {number} [tipZ]
 * @param {number} [sides]
 */
function prism(mesh,cx,y0,y1,cz,r0x,r0z,r1x,r1z,part,material,tipX=0,tipZ=0,sides=4) {
  const lower=[],upper=[];
  for (let i=0; i<sides; i++) {
    const angle=(i+.5)*TAU/sides, factor=sides===4 ? Math.SQRT2 : 1;
    const ax=Math.cos(angle)*factor, az=Math.sin(angle)*factor;
    lower.push([cx+ax*r0x,y0,cz+az*r0z]);
    upper.push([cx+ax*r1x+tipX,y1,cz+az*r1z+tipZ]);
  }
  for (let i=0; i<sides; i++) {
    const next=(i+1)%sides;
    quad(mesh,lower[i],upper[i],upper[next],lower[next],part,material);
  }
  for (let i=1; i<sides-1; i++) {
    triangle(mesh,upper[0],upper[i+1],upper[i],part,material);
    triangle(mesh,lower[0],lower[i],lower[i+1],part,material);
  }
}
/**
 * @param {number[]} mesh
 * @param {number} cx
 * @param {number} cy
 * @param {number} cz
 * @param {number} w
 * @param {number} h
 * @param {number} d
 * @param {number} part
 * @param {number} material
 */
function box(mesh,cx,cy,cz,w,h,d,part,material) {
  prism(mesh,cx,cy-h*.5,cy+h*.5,cz,w*.5,d*.5,w*.5,d*.5,part,material);
}
/**
 * @param {number[]} mesh
 * @param {number} cx
 * @param {number} cy
 * @param {number} cz
 * @param {number} w
 * @param {number} h
 * @param {number} d
 * @param {number} part
 * @param {number} material
 */
function jewel(mesh,cx,cy,cz,w,h,d,part,material) {
  const base=[[cx+w,cy,cz],[cx,cy,cz+d],[cx-w,cy,cz],[cx,cy,cz-d]];
  for (let i=0; i<4; i++) {
    const next=(i+1)%4;
    triangle(mesh,base[i], [cx,cy+h,cz],base[next],part,material);
    triangle(mesh,base[i],base[next],[cx,cy-h,cz],part,material);
  }
}
function makeWolf() {
  /** @type {number[]} */
  const m = [];
  prism(m,0,.43,.94,-.12,.24,.53,.34,.66,0,0,0,.025,6);
  prism(m,0,.40,1.045,.34,.185,.23,.29,.27,0,1,0,-.05,6);
  prism(m,0,.83,1.13,-.18,.32,.57,.235,.48,0,1,0,.11,6);
  prism(m,0,.67,1.30,.53,.17,.21,.25,.27,6,0,0,-.035,6);
  prism(m,0,.805,1.07,.845,.177,.23,.181,.214,6,2,0,-.044);
  box(m,0,.91,1.069,.226,.115,.09,6,3);
  box(m,0,.785,.864,.274,.073,.34,6,1);
  for (const s of [-1,1]) {
    prism(m,s*.156,1.245,1.59,.448,.102,.10,.011,.025,6,1,s*.028,-.079);
    prism(m,s*.165,1.285,1.495,.524,.064,.025,.012,.012,6,3,s*.018,-.057);
    box(m,s*.167,1.111,.718,.102,.084,.068,6,3);
    box(m,s*.174,1.115,.743,.078,.031,.032,6,4);
    for (let fore=0; fore<2; fore++) {
      const part=fore ? (s<0?1:2) : (s<0?3:4), cz=fore?.43:-.52;
      prism(m,s*.225,.285,.79,cz,.091,.095,.154,.174,part,0,0,-.053);
      prism(m,s*.225,.077,.37,cz-.037,.070,.070,.094,.092,part,1,0,.028);
      box(m,s*.225,.069,cz+.032,.17,.135,.245,part,2);
    }
  }
  prism(m,0,.32,.76,-1.005,.103,.23,.152,.29,5,0,0,.20,6);
  prism(m,0,.20,.435,-1.19,.057,.106,.109,.18,5,1,0,.069,6);
  return m;
}
function makeGoblin() {
  /** @type {number[]} */
  const m = [];
  prism(m,0,.48,1.13,-.075,.177,.123,.267,.174,0,2,0,.082,6);
  prism(m,0,.99,1.24,.06,.253,.157,.184,.145,0,2,0,.014,6);
  quad(m,[-.14,.72,.079],[-.07,.73,.096],[.157,1.128,.237],[.086,1.128,.240],0,3);
  box(m,.057,.835,.117,.139,.108,.077,0,6);
  box(m,.064,.859,.161,.103,.022,.016,0,3);
  box(m,0,.62,.065,.348,.084,.092,0,3);
  box(m,-.045,.619,.116,.088,.080,.033,0,6);
  prism(m,0,1.08,1.285,.159,.118,.112,.148,.125,0,0);
  prism(m,0,1.19,1.58,.20,.165,.144,.213,.187,0,0,0,-.042,6);
  box(m,0,1.211,.273,.25,.106,.218,0,0);
  box(m,0,1.218,.374,.143,.025,.012,0,3);
  jewel(m,0,1.348,.388,.092,.105,.112,0,1);
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2, arm=s<0 ? 4 : 3;
    prism(m,s*.185,1.316,1.526,.185,.097,.074,.011,.015,0,1,s*.219,-.068);
    prism(m,s*.225,1.355,1.491,.232,.054,.021,.008,.008,0,0,s*.143,-.039);
    box(m,s*.103,1.399,.336,.129,.069,.076,0,3);
    box(m,s*.109,1.401,.378,.078,.022,.016,0,4);
    box(m,s*.094,1.435,.339,.125,.030,.073,0,0);
    box(m,s*.087,1.241,.379,.033,.048,.021,0,6);
    prism(m,s*.126,.235,.652,-.045,.078,.089,.110,.105,leg,2,0,-.018);
    prism(m,s*.126,.08,.285,-.051,.054,.065,.072,.065,leg,0,0,-.042);
    box(m,s*.129,.063,.015,.154,.126,.223,leg,3);
    prism(m,s*.267,.824,1.141,.037,.095,.104,.124,.115,arm,2,s*.015,-.016,6);
    prism(m,s*.286,.64,.897,.089,.061,.064,.092,.088,arm,0,0,-.058);
    box(m,s*.284,.618,.127,.134,.137,.137,arm,1);
  }
  box(m,-.284,.620,.121,.048,.057,.25,4,6);
  box(m,-.284,.624,.235,.172,.056,.041,4,3);
  box(m,-.344,.643,.155,.04,.055,.101,4,0);
  const rootL=[-.340,.627,.253], rootR=[-.228,.627,.253];
  const edgeL=[-.359,.660,.401], edgeR=[-.218,.660,.401];
  const ridgeRoot=[-.284,.659,.254], ridge=[-.282,.695,.402];
  const undersideRoot=[-.284,.600,.254], underside=[-.282,.630,.402];
  const tip=[-.243,.725,.674];
  quad(m,rootL,edgeL,ridge,ridgeRoot,4,5);
  quad(m,ridgeRoot,ridge,edgeR,rootR,4,5);
  quad(m,rootL,undersideRoot,underside,edgeL,4,5);
  quad(m,undersideRoot,rootR,edgeR,underside,4,5);
  triangle(m,edgeL,tip,ridge,4,5);
  triangle(m,ridge,tip,edgeR,4,5);
  triangle(m,edgeL,underside,tip,4,5);
  triangle(m,underside,edgeR,tip,4,5);
  return m;
}
function makeSkeleton() {
  /** @type {number[]} */
  const m = [];
  prism(m,0,.71,.96,0,.21,.133,.25,.15,0,1,0,0,6);
  box(m,0,1.13,-.05,.115,.45,.16,0,0);
  prism(m,0,1.04,1.44,0,.185,.14,.29,.155,0,1,0,-.02,6);
  for(let i=0; i<3; i++) {
    const height=1.11+i*.105;
    box(m,0,height,.10,.27+i*.058,.052,.124,0,0);
  }
  prism(m,0,1.49,1.95,.013,.146,.14,.196,.179,0,0,0,-.016,6);
  box(m,0,1.555,.14,.25,.121,.101,0,0);
  box(m,0,1.57,.194,.166,.036,.014,0,3);
  box(m,0,1.73,.178,.064,.069,.033,0,3);
  for(const s of [-1,1]) {
    const leg=s<0?1:2, arm=s<0?3:4;
    box(m,s*.094,1.768,.184,.108,.08,.049,0,3);
    box(m,s*.094,1.765,.214,.047,.021,.018,0,4);
    prism(m,s*.145,.235,.876,0,.079,.088,.106,.095,leg,0);
    box(m,s*.145,.14,0,.106,.32,.12,leg,0);
    box(m,s*.145,.058,.068,.17,.117,.237,leg,1);
    prism(m,s*.31,1.32,1.51,0,.126,.133,.102,.111,arm,2);
    box(m,s*.348,1.172,.018,.111,.337,.129,arm,0);
    box(m,s*.357,.969,.041,.142,.17,.157,arm,1);
    if(s>0) {
      box(m,.36,.964,.187,.055,.054,.35,arm,3);
      box(m,.36,.964,.321,.29,.075,.076,arm,2);
      box(m,.36,.964,.611,.103,.054,.54,arm,2);
      triangle(m,[.412,.99,.878],[.311,.99,.878],[.36,.99,1.00],arm,2);
      triangle(m,[.311,.939,.878],[.412,.939,.878],[.36,.939,1.00],arm,2);
    }
  }
  return m;
}
function makeNecromancer() {
  /** @type {number[]} */
  const m = [];
  prism(m,0,.10,.91,-.035,.42,.295,.238,.161,5,0,0,.046,6);
  prism(m,0,.73,1.50,0,.225,.168,.36,.228,0,0,0,-.03,6);
  prism(m,0,.84,.970,0,.274,.206,.263,.202,0,3,0,0,6);
  jewel(m,0,.904,.217,.073,.067,.04,0,2);
  prism(m,0,1.38,1.74,-.02,.375,.262,.222,.204,0,1,0,.014,6);
  prism(m,0,1.61,2.015,.002,.251,.212,.175,.163,0,0,0,-.038,6);
  prism(m,0,2.012,2.172,-.036,.178,.168,.022,.035,0,1,0,-.083,6);
  box(m,0,1.77,.159,.266,.246,.109,0,3);
  for(const s of [-1,1]) {
    const arm=s<0?3:4, leg=s<0?1:2;
    box(m,s*.065,1.774,.217,.066,.018,.02,0,4);
    if (s>0) {
      prism(m,s*.31,.77,1.481,.014,.139,.139,.111,.145,arm,1,s*.017);
      box(m,s*.326,.807,.078,.139,.171,.172,arm,3);
    }
    box(m,s*.174,.216,.033,.169,.402,.18,leg,3);
    box(m,s*.174,.071,.098,.204,.137,.273,leg,3);
  }
  prism(m,0,.14,1.53,-.205,.449,.097,.285,.091,5,1,0,.073,6);
  prism(m,0,-UPPER_ARM-.072,.043,0,.105,.108,.141,.136,6,1,0,0,6);
  prism(m,0,-FOREARM+.025,.053,0,.093,.094,.107,.115,7,0,0,0,6);
  prism(m,0,-FOREARM+.013,-FOREARM+.069,0,.102,.102,.102,.103,7,2,0,0,6);
  box(m,.013,0,0,.172,.133,.136,8,3);
  box(m,-.036,-.008,.047,.102,.101,.083,8,5);
  box(m,.007,.047,.049,.080,.063,.085,8,5);
  prism(m,0,-.693,.763,0,.028,.028,.036,.036,8,2,0,0,6);
  prism(m,0,-.710,-.619,0,.042,.041,.047,.047,8,3,0,0,6);
  prism(m,0,.627,.790,0,.056,.055,.123,.110,8,3,0,0,6);
  prism(m,0,.661,.689,0,.069,.067,.080,.073,8,2,0,0,6);
  jewel(m,0,STAFF_TIP-.155,0,.123,.155,.106,8,4);
  return m;
}

function makeOgre() {
  /** @type {number[]} */
  const m = [];
  prism(m,0,1.48,2.24,0,.62,.41,.74,.46,0,3,0,0,6);
  prism(m,0,2.0,3.30,-.03,.65,.43,1.02,.58,0,0,0,-.09,6);
  prism(m,0,3.08,3.85,-.145,1.03,.57,.76,.51,0,0,0,-.09,6);
  prism(m,0,3.72,4.08,-.04,.53,.41,.42,.38,0,2,0,.03,6);
  prism(m,0,4.00,4.86,.09,.375,.34,.56,.435,0,0,0,-.015,6);
  prism(m,0,4.67,5.16,.025,.54,.40,.39,.31,0,1,0,-.077,6);
  prism(m,0,4.045,4.35,.30,.32,.32,.45,.28,0,1);
  box(m,0,4.247,.599,.50,.067,.042,0,3);
  box(m,0,2.255,.486,1.31,.246,.095,0,2);
  jewel(m,0,2.265,.555,.18,.16,.095,0,1);
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2;
    const shin=s<0 ? 13 : 14;
    prism(m,s*.46,.89,1.80,-.04,.244,.31,.34,.366,leg,0,0,-.02,6);
    prism(m,s*.48,.15,.92,.001,.225,.26,.292,.307,shin,2,0,.03,6);
    box(m,s*.49,.158,.15,.54,.312,.80,shin,3);
    box(m,s*.50,.96,.296,.37,.39,.235,leg,1);
    jewel(m,s*.49,.98,.421,.11,.145,.051,leg,2);
    prism(m,s*.43,4.79,5.27,-.031,.24,.23,.15,.143,0,1,s*.24,-.21,6);
    prism(m,s*.67,5.26,5.57,-.245,.147,.14,.083,.071,0,1,s*.14,-.11,6);
    box(m,s*.232,4.556,.449,.305,.198,.152,0,3);
    box(m,s*.213,4.571,.533,.184,.064,.027,0,4);
    prism(m,s*.245,4.60,4.75,.471,.159,.091,.213,.051,0,1,s*.055,0);
    prism(m,s*.222,4.24,4.39,.565,.049,.036,.06,.044,0,1,s*.022,-.021);
    prism(m,s*.95,3.22,3.67,-.04,.445,.443,.42,.47,0,2,s*.095,-.043,6);
    prism(m,s*1.03,3.53,3.91,-.069,.44,.434,.29,.34,0,1,s*.104,-.10,6);
    jewel(m,s*1.16,3.66,.339,.17,.21,.084,0,2);
    for (let j=0; j<3; j++) {
      const height=2.64+j*.228, rib=.31+j*.081;
      prism(m,s*rib,height,height+.117,.427,.27+j*.033,.095,.233+j*.033,.076,0,1,s*.064,-.043,6);
    }
    quad(m,[s*.09,2.55,.43],[s*.13,2.56,.44],[s*.32,3.25,.534],[s*.26,3.25,.535],0,6);
  }
  prism(m,.97,2.65,3.48,0,.278,.283,.357,.346,3,0,0,-.027,6);
  prism(m,1.0,1.91,2.76,.025,.224,.26,.284,.29,12,2,0,.029,6);
  box(m,1.01,1.90,.073,.51,.49,.52,12,0);
  prism(m,0,-.91,.09,0,.245,.248,.355,.316,6,0,0,-.032,6);
  prism(m,0,-.87,.05,0,.244,.26,.287,.271,7,2,0,.028,6);
  box(m,0,-.50,.242,.49,.275,.145,7,1);
  box(m,0,0,.027,.49,.48,.57,8,0);
  for (let j=0; j<3; j++) box(m,-.12+j*.119,-.025,.312,.108,.279,.08,8,1);
  box(m,.226,.074,.124,.123,.329,.243,8,0);

  // All club parts use the hand grip as their local origin.
  prism(m,0,-1.85,.51,0,.168,.135,.108,.113,9,3,0,0,6);
  prism(m,0,.39,.64,0,.143,.133,.175,.155,9,1,0,0,6);
  for (let j=0; j<4; j++) {
    const at=.32-j*.185;
    prism(m,0,at-.044,at+.022,0,.14,.143,.141,.142,9,2,0,0,6);
  }
  prism(m,0,-2.57,-2.09,0,.43,.34,.53,.45,9,5,.035,0,6);
  prism(m,.035,-2.10,-1.47,0,.53,.45,.285,.275,9,5,-.05,-.027,6);
  prism(m,.025,-2.31,-2.15,0,.504,.432,.539,.462,9,2,0,0,6);
  prism(m,0,-1.96,-1.83,0,.495,.421,.437,.386,9,2,0,0,6);
  for (const s of [-1,1]) {
    jewel(m,s*.33,-2.20,.342,.18,.169,.145,9,1);
    jewel(m,s*.45,-2.05,-.11,.19,.14,.15,9,1);
  }
  jewel(m,.04,-2.095,.394,.13,.14,.061,9,6);
  return m;
}

/**
 * @param {number[]} [m]
 * @param {number} [scale]
 * @param {number} [part]
 */
function rockMesh(m=[], scale=.84, part=0) {
  prism(m,0,-.77*scale,.26*scale,0,.54*scale,.57*scale,.91*scale,.74*scale,part,1,.09*scale,-.14*scale,5);
  prism(m,.09*scale,.26*scale,.79*scale,-.14*scale,.91*scale,.74*scale,.44*scale,.39*scale,
    part,0,-.19*scale,.20*scale,5);
  return m;
}

function makeGolem() {
  /** @type {number[]} */
  const m = [];
  prism(m,0,1.46,2.54,0,.77,.48,.88,.58,0,2,0,.02,6);
  prism(m,0,2.24,3.55,0,.82,.52,1.29,.77,0,0,0,0,6);
  prism(m,0,3.55,4.29,0,1.29,.77,.96,.57,0,1,0,-.09,6);
  prism(m,0,4.02,4.69,.03,.60,.51,.63,.47,0,2,0,.13,5);
  prism(m,0,4.62,5.18,.16,.63,.46,.40,.32,0,1,-.10,-.09,5);
  jewel(m,0,3.40,.69,.47,.62,.41,0,4);
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2, shin=s<0 ? 13 : 14, arm=s<0 ? 6 : 10;
    prism(m,s*.58,.99,1.96,0,.41,.45,.48,.46,leg,0,-s*.035,.04,5);
    prism(m,s*.58,.23,1.17,.02,.38,.47,.48,.46,shin,2,0,0,5);
    prism(m,s*.60,.03,.42,.19,.46,.60,.39,.49,shin,1,-s*.055,.04,5);
    prism(m,s*1.23,3.31,4.48,-.09,.64,.58,.67,.63,0,0,s*.16,-.14,5);
    prism(m,s*1.50,4.44,4.97,-.26,.56,.51,.21,.32,0,1,s*.12,-.13,5);
    prism(m,s*.48,4.30,4.94,-.25,.37,.35,.19,.28,0,0,s*.26,-.21,5);
    prism(m,0,-1.27,.20,0,.38,.41,.56,.52,arm,2,s*.14,-.08,5);
    prism(m,0,-1.05,.04,0,.47,.47,.38,.38,arm+1,1,s*.18,-.06,5);
    prism(m,s*.035,-.49,.20,0,.41,.42,.42,.46,arm+2,0,s*.04,.08,5);
    jewel(m,s*.235,4.71,.555,.26,.095,.086,0,4);
    quad(m,[s*.17,3.32,.765],[s*.25,3.36,.765],[s*.67,2.99,.664],[s*.57,2.98,.664],0,4);
    quad(m,[s*.21,3.50,.780],[s*.12,3.52,.782],[s*.43,3.85,.720],[s*.53,3.87,.720],0,5);
    quad(m,[s*.63,3.02,.671],[s*.67,2.96,.662],[s*.42,2.72,.592],[s*.36,2.74,.592],0,5);
  }
  rockMesh(m,.84,15);
  return m;
}

function makeArcher() {
  /** @type {number[]} */
  const m = [];
  prism(m,0,.71,1.06,-.05,.40,.25,.32,.24,0,1,0,0,5);
  prism(m,0,.97,1.48,0,.25,.20,.32,.228,0,0,0,-.03,5);
  prism(m,0,1.42,1.94,.01,.26,.22,.21,.21,0,1,0,-.09,6);
  prism(m,0,1.78,2.10,-.08,.235,.23,.045,.071,0,0,0,-.18,6);
  prism(m,0,1.53,1.79,.143,.134,.111,.168,.131,0,2,0,.015,5);
  box(m,0,1.715,.263,.18,.023,.022,0,4);
  prism(m,-.26,1.02,1.61,-.24,.086,.089,.087,.084,0,3,-.13,-.04,5);
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2, arm=s<0 ? 4 : 3;
    prism(m,s*.164,.18,.98,0,.10,.11,.13,.14,leg,0,0,-.04,5);
    box(m,s*.167,.145,.053,.23,.28,.36,leg,3);
    prism(m,s*.323,1.06,1.49,-.01,.102,.10,.14,.126,arm,0,0,.02,5);
    box(m,s*.34,1.053,.15,.19,.18,.38,arm,1);
    box(m,s*.36,1.07,.338,.146,.165,.155,arm,2);
  }
  const bx=.36, low=.46, center=1.10, high=1.74;
  prism(m,bx,low,low+.19,.355,.026,.026,.044,.036,5,3,0,.153,4);
  prism(m,bx,low+.19,center,.508,.044,.036,.052,.043,5,3,0,.08,4);
  prism(m,bx,center,high-.19,.588,.052,.043,.044,.036,5,3,0,-.08,4);
  prism(m,bx,high-.19,high,.508,.044,.036,.022,.026,5,3,0,-.153,4);
  // The three string joints let the vertex shader draw the nock while keeping the tips fixed.
  prism(m,bx,low,center,.355,.012,.012,.014,.014,6,2,0,0,4);
  prism(m,bx,center,high,.355,.014,.014,.012,.012,6,2,0,0,4);
  return m;
}

function makeOrc() {
  /** @type {number[]} */
  const m = [];
  // Broad muscular torso, leather chest strap, armored belt & fierce head with tusks.
  prism(m,0,.84,1.22,0,.36,.24,.44,.29,0,2,0,0,6);
  prism(m,0,1.18,1.72,-.02,.42,.27,.58,.36,0,0,0,.04,6);
  box(m,0,.92,.02,.80,.16,.56,0,3);
  box(m,0,.92,.29,.22,.19,.08,0,5);
  quad(m,[-.34,1.12,.27],[-.22,1.10,.28],[.40,1.62,.31],[.28,1.64,.31],0,2);
  // Head & lower jaw
  prism(m,0,1.68,2.08,.07,.24,.23,.27,.24,0,0,0,-.02,6);
  box(m,0,1.76,.26,.34,.15,.18,0,1);
  box(m,0,1.80,.35,.22,.035,.02,0,3);
  box(m,0,1.64,.30,.28,.08,.12,0,1);
  prism(m,0,1.98,2.17,.04,.27,.24,.18,.17,0,3,0,-.05,6);
  // Shoulder pauldrons (iron-rimmed leather) + eyes + tusks + ears
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2, arm=s<0 ? 3 : 4;
    box(m,s*.11,1.92,.28,.12,.06,.06,0,3);
    box(m,s*.11,1.92,.32,.075,.028,.02,0,4);
    prism(m,s*.13,1.71,1.86,.35,.038,.034,.009,.009,0,1,s*.03,-.01);
    prism(m,s*.28,1.84,1.96,.04,.07,.05,.012,.015,0,0,s*.13,-.05);
    prism(m,s*.61,1.44,1.78,-.01,.24,.26,.19,.21,0,3,s*.08,0,6);
    jewel(m,s*.72,1.66,.02,.08,.11,.08,0,5);
    // Thick legs + armored boots
    prism(m,s*.22,.34,.92,0,.15,.16,.19,.18,leg,0,0,0,6);
    prism(m,s*.22,.09,.40,.01,.14,.16,.16,.16,leg,2,0,0,6);
    box(m,s*.22,.09,.09,.28,.18,.40,leg,3);
    // Muscular arms
    prism(m,s*.58,1.08,1.56,.02,.15,.15,.20,.19,arm,0,s*.03,.02,6);
    prism(m,s*.62,.82,1.16,.10,.12,.12,.15,.15,arm,2,0,.04,6);
    box(m,s*.62,.79,.19,.22,.22,.22,arm,1);
  }
  // Heavy war axe in right hand (part 4)
  prism(m,.62,.42,1.68,.24,.045,.045,.052,.052,4,6,0,.02,5);
  box(m,.62,1.48,.28,.09,.36,.18,4,3);
  prism(m,.62,1.24,1.72,.44,.042,.20,.026,.28,4,5,0,.08,4);
  prism(m,.62,1.28,1.68,.12,.038,.12,.018,.14,4,5,0,-.04,4);
  return m;
}

function makeBrute() {
  /** @type {number[]} */
  const m = [];
  // Heavy wide pot-bellied Ogre silhouette (distinct from tall lean Raksasa Tulang).
  prism(m,0,1.22,1.98,0,.86,.72,1.08,.86,0,2,0,.04,7);
  // Massive protruding belly
  prism(m,0,1.72,3.16,.18,1.06,.92,1.22,.96,0,1,0,-.06,7);
  prism(m,0,2.78,3.88,-.06,1.24,.94,1.16,.76,0,0,0,-.10,7);
  // Iron belly belt + loin buckle
  prism(m,0,1.58,1.98,.16,1.12,.96,1.14,.98,0,3,0,0,7);
  box(m,0,1.78,1.14,.46,.38,.14,0,3);
  // Drooping thick shoulders & bull neck
  prism(m,0,3.62,4.16,-.06,.78,.60,.62,.48,0,0,0,.06,6);
  // Wide heavy head + tusks
  prism(m,0,3.96,4.76,.14,.48,.44,.52,.44,0,0,0,-.02,6);
  box(m,0,4.10,.52,.66,.26,.32,0,1);
  box(m,0,4.18,.68,.44,.065,.04,0,3);
  prism(m,0,4.58,4.90,.10,.50,.42,.34,.30,0,2,0,-.06,6);
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2, shin=s<0 ? 13 : 14;
    // Pillar-thick stubby legs
    prism(m,s*.64,.76,1.64,-.02,.42,.44,.50,.50,leg,0,0,0,6);
    prism(m,s*.66,.12,.88,.02,.38,.42,.46,.46,shin,2,0,.04,6);
    box(m,s*.66,.14,.20,.72,.28,.96,shin,3);
    // Broad drooping shoulders
    prism(m,s*1.22,3.18,3.92,-.04,.54,.54,.44,.48,0,0,s*.14,-.04,6);
    prism(m,s*1.26,3.46,3.98,-.08,.56,.52,.36,.40,0,2,s*.10,-.08,6);
    // Glowing amber-red / cyan eyes, brows & lower tusks
    box(m,s*.21,4.42,.54,.24,.12,.10,0,3);
    box(m,s*.21,4.42,.60,.15,.055,.04,0,4);
    prism(m,s*.24,4.02,4.34,.68,.075,.068,.018,.018,0,1,s*.05,-.02);
  }
  // Thick left arm (single side)
  prism(m,1.26,2.42,3.42,0,.38,.40,.46,.46,3,0,0,-.02,6);
  prism(m,1.30,1.56,2.52,.04,.34,.36,.42,.42,12,0,0,.04,6);
  box(m,1.32,1.52,.10,.64,.62,.66,12,1);
  // Right arm (part 6 upper, 7 forearm, 8 hand) at local x=-1.26 offset
  prism(m,0,-.96,.08,0,.36,.38,.46,.44,6,0,0,-.02,6);
  prism(m,0,-.90,.06,0,.34,.36,.40,.40,7,0,0,.03,6);
  box(m,0,0,.06,.64,.60,.66,8,1);
  // Giant stone-bound wood maul (part 9, local origin at grip)
  prism(m,0,-2.05,.52,0,.18,.18,.15,.15,9,6,0,0,6);
  prism(m,0,-2.65,-1.68,0,.58,.52,.66,.58,9,5,0,0,7);
  prism(m,0,-2.72,-2.48,0,.64,.56,.58,.52,9,3,0,0,7);
  prism(m,0,-1.86,-1.64,0,.66,.58,.62,.54,9,3,0,0,7);
  for (const s of [-1,1]) {
    jewel(m,s*.58,-2.16,.14,.18,.22,.18,9,5);
    jewel(m,s*.52,-2.24,-.28,.16,.18,.16,9,6);
  }
  return m;
}

/**
 * @param {number[]} m
 * @param {number[]} a
 * @param {number[]} b
 * @param {number[]} c
 * @param {number} part
 * @param {number} mat
 */
function twoSidedWingTri(m,a,b,c,part,mat) {
  triangle(m,a,b,c,part,mat);
  const ux=b[0]-a[0], uy=b[1]-a[1], uz=b[2]-a[2];
  const vx=c[0]-a[0], vy=c[1]-a[1], vz=c[2]-a[2];
  const nx=uy*vz-uz*vy, ny=uz*vx-ux*vz, nz=ux*vy-uy*vx;
  const inv=.04/(Math.hypot(nx,ny,nz)||1);
  const ox=-nx*inv, oy=-ny*inv, oz=-nz*inv;
  // Reversed winding gives exact inverted -N normal for underside PBR lighting.
  triangle(m,[a[0]+ox,a[1]+oy,a[2]+oz],[c[0]+ox,c[1]+oy,c[2]+oz],[b[0]+ox,b[1]+oy,b[2]+oz],part,mat);
}
/**
 * @param {number[]} m
 * @param {number[]} a
 * @param {number[]} b
 * @param {number[]} c
 * @param {number[]} d
 * @param {number} part
 * @param {number} mat
 */
function twoSidedWingQuad(m,a,b,c,d,part,mat) {
  twoSidedWingTri(m,a,b,c,part,mat);
  twoSidedWingTri(m,a,c,d,part,mat);
}
function makeWyvern() {
  /** @type {number[]} */
  const m = [];
  // Sleek muscular dragon torso + belly plates + dorsal ridge spikes + glowing chest core (part 0).
  prism(m,0,1.48,2.24,-.55,.52,.92,.72,.98,0,0,0,.22,6);
  prism(m,0,1.70,2.60,.36,.68,.84,.82,.82,0,0,0,.35,6);
  prism(m,0,1.42,1.88,.16,.44,.82,.56,.88,0,2,0,.25,6);
  jewel(m,0,1.98,1.22,.34,.34,.26,0,4);
  for (let i=0; i<4; i++) {
    const cz=-.95+i*.58, cy=2.24+i*.12;
    prism(m,0,cy,cy+.54,cz,.11,.18,.02,.04,0,1,0,-.14,4);
  }
  // Curved neck + horned angular skull + glowing lower jaw/eyes (part 6).
  prism(m,0,2.22,2.92,1.10,.40,.44,.30,.34,6,0,0,.58,6);
  prism(m,0,2.76,3.26,1.74,.30,.38,.27,.34,6,0,0,.54,6);
  prism(m,0,2.72,3.16,2.40,.32,.44,.24,.40,6,0,0,.46,6);
  box(m,0,2.66,2.94,.32,.15,.78,6,1);
  box(m,0,2.77,2.90,.24,.09,.56,6,4);
  for (const s of [-1,1]) {
    box(m,s*.22,3.02,2.46,.13,.09,.18,6,3);
    box(m,s*.23,3.02,2.56,.085,.045,.07,6,4);
    prism(m,s*.22,3.08,3.66,2.08,.10,.11,.02,.03,6,3,s*.30,-.72,4);
    prism(m,s*.13,3.06,3.46,1.94,.065,.08,.02,.02,6,3,s*.14,-.44,4);
  }
  // Two sleek digitigrade hind legs with clawed talons (parts 1 & 2).
  for (const s of [-1,1]) {
    const leg=s<0 ? 1 : 2;
    prism(m,s*.56,.90,1.68,-.34,.22,.28,.31,.33,leg,0,0,-.20,6);
    prism(m,s*.58,.26,.96,-.54,.14,.17,.19,.20,leg,0,0,.24,6);
    box(m,s*.58,.17,-.12,.30,.18,.54,leg,0);
    for (let c=-1; c<=1; c++) {
      prism(m,s*.58+c*.11,.08,.18,.20,.045,.05,.012,.02,leg,3,c*.035,.22,4);
    }
  }
  // Wide cambered double-sided dragon wings (inner: 3/4, outer: 7/8, wingspan ~11.0 m, deep chord).
  for (const s of [-1,1]) {
    const inner=s<0 ? 3 : 4, outer=s<0 ? 7 : 8;
    // Inner wing bony leading spar & shoulder spur
    prism(m,s*.72,2.24,2.52,.48,.20,.22,.16,.18,inner,0,s*2.02,.20,5);
    jewel(m,s*2.74,2.58,.82,.15,.30,.16,inner,3);
    // Outer wing bony finger spars (swept back & arched)
    prism(m,s*2.75,2.46,2.62,.62,.14,.15,.06,.06,outer,0,s*2.75,-.44,4);
    prism(m,s*2.75,2.46,2.58,.56,.10,.11,.04,.04,outer,1,s*2.08,-2.25,4);
    prism(m,s*2.75,2.44,2.54,.48,.09,.10,.035,.035,outer,1,s*.52,-2.68,4);
    // Arched double-sided inner wing membrane (exact -N underside normals)
    const iA=[s*.68,2.26,.50], iB=[s*2.72,2.52,.60];
    const iC=[s*2.62,2.04,-2.15], iD=[s*.64,1.88,-1.68];
    const iMid=[s*1.68,2.42,-.65];
    twoSidedWingTri(m,iA,iB,iMid,inner,5);
    twoSidedWingTri(m,iB,iC,iMid,inner,5);
    twoSidedWingTri(m,iC,iD,iMid,inner,5);
    twoSidedWingTri(m,iD,iA,iMid,inner,5);
    // Scalloped double-sided outer wing membrane panels (deep chord for strong silhouette)
    const oApex=[s*2.72,2.52,.60];
    const oTip=[s*5.50,2.60,.16];
    const oMid1=[s*4.82,2.06,-1.68];
    const oMid2=[s*3.26,1.98,-2.35];
    const oRoot=[s*2.62,2.04,-2.15];
    twoSidedWingTri(m,oApex,oTip,oMid1,outer,5);
    twoSidedWingTri(m,oApex,oMid1,oMid2,outer,5);
    twoSidedWingTri(m,oApex,oMid2,oRoot,outer,5);
  }
  // Ekor panjang berduri dua-ruas (base: 5, barbed tip: 9).
  prism(m,0,1.52,2.06,-1.45,.38,.44,.30,.34,5,0,0,-.95,6);
  prism(m,0,1.58,1.90,-2.28,.25,.31,.20,.26,5,1,0,-.52,5);
  prism(m,0,1.62,1.88,-3.18,.19,.22,.13,.15,9,0,0,-.92,5);
  prism(m,0,1.64,1.84,-4.08,.12,.15,.06,.08,9,3,0,-.62,4);
  jewel(m,0,1.76,-4.65,.26,.16,.40,9,4);
  for (let i=0; i<3; i++) {
    const tz=-1.45-i*.72;
    prism(m,0,1.96,2.28,tz,.09,.12,.02,.03,5,3,0,-.10,4);
  }
  return m;
}

function makeMage() {
  /** @type {number[]} */
  const m = [];
  prism(m,0,.096,1.04,-.04,.46,.36,.272,.21,0,1,0,.06,6);
  prism(m,0,.93,1.48,.01,.26,.21,.36,.254,0,0,0,-.03,6);
  prism(m,0,.89,1.02,0,.29,.214,.285,.225,0,3,0,0,6);
  prism(m,0,1.49,1.83,.10,.148,.17,.183,.178,0,2,0,-.06,5);
  prism(m,0,1.81,1.93,.015,.379,.303,.329,.284,0,1,0,0,7);
  prism(m,0,1.90,2.18,.00,.243,.213,.143,.136,0,0,.008,-.04,6);
  prism(m,.008,2.18,2.48,-.04,.143,.136,.011,.013,0,0,.11,-.15,6);
  jewel(m,0,1.41,.250,.17,.20,.11,0,4);
  for (const s of [-1,1]) {
    const arm=s<0 ? 4 : 3, leg=s<0 ? 1 : 2;
    box(m,s*.17,.111,.081,.22,.21,.37,leg,3);
    prism(m,s*.40,.99,1.51,0,.161,.162,.17,.17,arm,0,-s*.032,0,5);
    prism(m,s*.43,1.00,1.19,.193,.135,.22,.121,.20,arm,1,0,.008,5);
    box(m,s*.45,1.10,.388,.157,.145,.186,arm,2);
  }
  prism(m,-.50,.13,2.07,.48,.042,.041,.049,.049,7,3,.024,-.047,5);
  prism(m,-.477,1.98,2.19,.431,.103,.10,.16,.12,7,3,0,0,5);
  jewel(m,-.477,2.27,.43,.236,.32,.21,7,4);
  return m;
}

function makeArrow() {
  /** @type {number[]} */
  const m = [];
  prism(m,0,-.60,.45,0,.022,.022,.024,.024,0,0,0,0,4);
  prism(m,0,.41,.71,0,.073,.063,.006,.006,0,1,0,0,4);
  box(m,0,-.48,0,.20,.23,.034,0,1);
  box(m,0,-.48,0,.037,.23,.16,0,1);
  for (let i=0; i<m.length; i+=8) {
    const y=m[i+1], ny=m[i+4];
    m[i+1]=-m[i+2]; m[i+2]=y;
    m[i+4]=-m[i+5]; m[i+5]=ny;
  }
  return m;
}

const RING0_TILES = 18; // 18 x 18 tiles of 6.0 m = 108 x 108 m ([-54, +54])
const RING0_HALF = (RING0_TILES * TILE_SIZE) * 0.5; // 54.0 m
const RING0_CELL = TERRAIN_CELL; // 1.5 m
const RING0_SIDE = (RING0_HALF * 2) / RING0_CELL + 1; // 73
const RING0_TILE_CELLS = TILE_SIZE / RING0_CELL; // 4

/** @param {WebGL2RenderingContext} gl */
function makeRing0Geometry(gl) {
  const verts = [];
  const side = RING0_SIDE;
  for (let iz = 0; iz < side; iz++) for (let ix = 0; ix < side; ix++) {
    const px = ix * RING0_CELL - RING0_HALF;
    const pz = iz * RING0_CELL - RING0_HALF;
    let seamType = 0;
    if ((iz === 0 || iz === side - 1) && (ix & 1)) seamType = 1;
    else if ((ix === 0 || ix === side - 1) && (iz & 1)) seamType = 2;
    verts.push(px, 0, pz, seamType, RING0_CELL);
  }
  const tileInds = new Uint32Array(RING0_TILES * RING0_TILES * RING0_TILE_CELLS * RING0_TILE_CELLS * 6);
  let p = 0;
  for (let tz = 0; tz < RING0_TILES; tz++) for (let tx = 0; tx < RING0_TILES; tx++) {
    for (let cz = 0; cz < RING0_TILE_CELLS; cz++) for (let cx = 0; cx < RING0_TILE_CELLS; cx++) {
      const a = (tz * RING0_TILE_CELLS + cz) * side + tx * RING0_TILE_CELLS + cx;
      const b = a + 1, c = a + side;
      tileInds[p++] = a; tileInds[p++] = c; tileInds[p++] = b;
      tileInds[p++] = b; tileInds[p++] = c; tileInds[p++] = c + 1;
    }
  }
  const drawIndices = new Uint32Array(tileInds.length);
  drawIndices.set(tileInds);
  return { ...baseGeometry(gl, new Float32Array(verts), 5, [3, 2], drawIndices), tileInds, drawIndices };
}

/** @param {WebGL2RenderingContext} gl */
function makeOuterRingsGeometry(gl) {
  const verts = [], indices = [];
  const rings = [
    { inner: 54, outer: 108, step: 3.0 },
    { inner: 108, outer: 216, step: 6.0 },
    { inner: 216, outer: 432, step: 12.0 }
  ];
  for (let ri = 0; ri < rings.length; ri++) {
    const { inner, outer, step } = rings[ri];
    const hasOuterSeam = ri < rings.length - 1;
    const n = Math.round((outer * 2) / step);
    const side = n + 1;
    const base = verts.length / 5;
    for (let iz = 0; iz < side; iz++) for (let ix = 0; ix < side; ix++) {
      const px = ix * step - outer;
      const pz = iz * step - outer;
      let seamType = 0;
      if (hasOuterSeam) {
        if ((iz === 0 || iz === n) && (ix & 1)) seamType = 1;
        else if ((ix === 0 || ix === n) && (iz & 1)) seamType = 2;
      }
      verts.push(px, 0, pz, seamType, step);
    }
    for (let iz = 0; iz < n; iz++) for (let ix = 0; ix < n; ix++) {
      const cx = (ix + 0.5) * step - outer;
      const cz = (iz + 0.5) * step - outer;
      if (Math.abs(cx) < inner && Math.abs(cz) < inner) continue;
      const a = base + iz * side + ix, b = a + 1, c = a + side;
      indices.push(a, c, b, b, c, c + 1);
    }
  }
  return baseGeometry(gl, new Float32Array(verts), 5, [3, 2], new Uint32Array(indices));
}

/** @param {WebGL2RenderingContext} gl */
function detailedTerrainGeometry(gl) {
  const divisions = CHUNK_CELLS * 2, side = divisions + 1;
  const vertices = new Float32Array(side * side * 5), indices = new Uint32Array(divisions ** 2 * 6);
  let offset = 0;
  for (let iz = 0; iz < side; iz++) for (let ix = 0; ix < side; ix++) {
    const a = iz * side + ix;
    vertices[a * 5] = ix * TILE_SIZE / divisions;
    vertices[a * 5 + 2] = iz * TILE_SIZE / divisions;
    if (ix === divisions || iz === divisions) continue;
    indices[offset++] = a; indices[offset++] = a + side; indices[offset++] = a + 1;
    indices[offset++] = a + 1; indices[offset++] = a + side; indices[offset++] = a + side + 1;
  }
  const offsets = new Float32Array(RING0_TILES * RING0_TILES * 2);
  const mesh = { ...baseGeometry(gl, vertices, 5, [3, 2], indices), offsets, instances: gl.createBuffer(), count: 0 };
  gl.bindBuffer(gl.ARRAY_BUFFER, mesh.instances);
  gl.bufferData(gl.ARRAY_BUFFER, mesh.offsets.byteLength, gl.DYNAMIC_DRAW);
  gl.enableVertexAttribArray(3);
  gl.vertexAttribPointer(3, 2, gl.FLOAT, false, 8, 0);
  gl.vertexAttribDivisor(3, 1);
  return mesh;
}
function makeRing() {
  const vertices=[], segments=96, bands=5;
  for (let band=0; band<bands; band++) {
    const r0=.65+band*.07, r1=r0+.07;
    for (let i=0; i<segments; i++) {
      const a=i*TAU/segments, b=(i+1)*TAU/segments;
      const ax=Math.cos(a), az=Math.sin(a), bx=Math.cos(b), bz=Math.sin(b);
      vertices.push(ax*r0,az*r0,bx*r0,bz*r0,ax*r1,az*r1,
        ax*r1,az*r1,bx*r0,bz*r0,bx*r1,bz*r1);
    }
  }
  return vertices;
}

export const INSTANCE_FLOATS = 16;
/**
 * @param {WebGL2RenderingContext} gl
 * @param {Float32Array} vertices
 * @param {number} size
 * @param {number[]} attributes
 * @param {Uint32Array} [indices]
 */
export function baseGeometry(gl, vertices, size, attributes, indices) {
  const vao = gl.createVertexArray(), buffer = gl.createBuffer();
  gl.bindVertexArray(vao);
  gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
  gl.bufferData(gl.ARRAY_BUFFER,vertices,gl.STATIC_DRAW);
  let offset = 0;
  for (let location=0; location<attributes.length; location++) {
    gl.enableVertexAttribArray(location);
    gl.vertexAttribPointer(location,attributes[location],gl.FLOAT,false,size*4,offset*4);
    offset += attributes[location];
  }
  if (indices) {
    const ibo = gl.createBuffer();
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,ibo);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,indices,gl.STATIC_DRAW);
  }
  return {vao,length:indices ? indices.length : vertices.length/size,indexed:!!indices};
}
/**
 * @param {WebGL2RenderingContext} gl
 * @param {number[]} vertices
 * @param {number} size
 * @param {number[]} attributes
 * @param {number} capacity
 */
function makeBatch(gl, vertices, size, attributes, capacity) {
  const geometry = baseGeometry(gl, new Float32Array(vertices),size,attributes);
  const data = new Float32Array(capacity*INSTANCE_FLOATS), buffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
  gl.bufferData(gl.ARRAY_BUFFER,data.byteLength,gl.DYNAMIC_DRAW);
  for (let i=0; i<4; i++) {
    gl.enableVertexAttribArray(3+i);
    gl.vertexAttribPointer(3+i,4,gl.FLOAT,false,INSTANCE_FLOATS*4,i*16);
    gl.vertexAttribDivisor(3+i,1);
  }
  return {...geometry,data,buffer,count:0};
}
/**
 * @param {InstanceBatch} batch
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {number} heading
 * @param {number} a0
 * @param {number} a1
 * @param {number} a2
 * @param {number} a3
 * @param {number} s0
 * @param {number} [s1]
 * @param {number} [s2]
 * @param {number} [s3]
 * @param {number} [bx]
 * @param {number} [bz]
 * @param {number} [physical]
 * @param {number} [action]
 */
export function pushInstance(batch,px,py,pz,heading,a0,a1,a2,a3,s0,s1=0,s2=0,s3=0,bx=0,bz=0,physical=0,action=0) {
  const i=batch.count++*INSTANCE_FLOATS, d=batch.data;
  d[i]=px; d[i+1]=py; d[i+2]=pz; d[i+3]=heading;
  d[i+4]=a0; d[i+5]=a1; d[i+6]=a2; d[i+7]=a3;
  d[i+8]=s0; d[i+9]=s1; d[i+10]=s2; d[i+11]=s3;
  d[i+12]=bx; d[i+13]=bz; d[i+14]=physical; d[i+15]=action;
}
/** @param {number} divisions */
export function makePlane(divisions) {
  const vertices=[];
  for (let iz=0; iz<divisions; iz++) for (let ix=0; ix<divisions; ix++) {
    const a=ix*2/divisions-1,b=iz*2/divisions-1,c=a+2/divisions,d=b+2/divisions;
    vertices.push(a,b,c,b,a,d,a,d,c,b,c,d);
  }
  return vertices;
}
// --- Procedural Environment Meshes (pos3, norm3, uv2, part1 = 9 floats/vertex) ---
/**
 * @param {number[]} mesh
 * @param {number[]} a
 * @param {number[]} b
 * @param {number[]} c
 * @param {number[]} ua
 * @param {number[]} ub
 * @param {number[]} uc
 * @param {number} part
 */
function envTri(mesh, a, b, c, ua, ub, uc, part) {
  const ux = b[0]-a[0], uy = b[1]-a[1], uz = b[2]-a[2];
  const vx = c[0]-a[0], vy = c[1]-a[1], vz = c[2]-a[2];
  const nx = uy*vz - uz*vy, ny = uz*vx - ux*vz, nz = ux*vy - uy*vx;
  const inv = 1 / (Math.hypot(nx, ny, nz) || 1);
  mesh.push(a[0],a[1],a[2], nx*inv,ny*inv,nz*inv, ua[0],ua[1], part);
  mesh.push(b[0],b[1],b[2], nx*inv,ny*inv,nz*inv, ub[0],ub[1], part);
  mesh.push(c[0],c[1],c[2], nx*inv,ny*inv,nz*inv, uc[0],uc[1], part);
}
/**
 * @param {number[]} mesh
 * @param {number[]} a
 * @param {number[]} b
 * @param {number[]} c
 * @param {number[]} d
 * @param {number[]} ua
 * @param {number[]} ub
 * @param {number[]} uc
 * @param {number[]} ud
 * @param {number} part
 */
function envQuad(mesh, a, b, c, d, ua, ub, uc, ud, part) {
  envTri(mesh, a, b, c, ua, ub, uc, part);
  envTri(mesh, a, c, d, ua, uc, ud, part);
}
/**
 * @param {number[]} mesh
 * @param {number} cx
 * @param {number} y0
 * @param {number} y1
 * @param {number} cz
 * @param {number} r0x
 * @param {number} r0z
 * @param {number} r1x
 * @param {number} r1z
 * @param {number} sides
 * @param {number} part
 * @param {number} [uvScale]
 * @param {number} [twist]
 */
function envPrism(mesh, cx, y0, y1, cz, r0x, r0z, r1x, r1z, sides, part, uvScale = 1, twist = 0) {
  const lo = [], hi = [];
  for (let i = 0; i < sides; i++) {
    const a0 = i * TAU / sides, a1 = a0 + twist;
    lo.push([cx + Math.cos(a0)*r0x, y0, cz + Math.sin(a0)*r0z]);
    hi.push([cx + Math.cos(a1)*r1x, y1, cz + Math.sin(a1)*r1z]);
  }
  for (let i = 0; i < sides; i++) {
    const n = (i + 1) % sides;
    const u0 = (i / sides) * uvScale, u1 = ((i + 1) / sides) * uvScale;
    const v0 = y0 * uvScale * 0.45, v1 = y1 * uvScale * 0.45;
    envQuad(mesh, lo[i], hi[i], hi[n], lo[n], [u0,v0],[u0,v1],[u1,v1],[u1,v0], part);
  }
  for (let i = 1; i < sides - 1; i++) {
    envTri(mesh, hi[0], hi[i+1], hi[i], [0,0],[1,0],[1,1], part);
    envTri(mesh, lo[0], lo[i], lo[i+1], [0,0],[1,1],[1,0], part);
  }
}
function makePineMesh() {
  /** @type {number[]} */
  const m = [];
  // Tapered flared trunk (part 0 = bark)
  envPrism(m, 0, -0.35, 1.8, 0, 0.48, 0.48, 0.30, 0.30, 6, 0, 1.6);
  envPrism(m, 0, 1.8, 9.2, 0, 0.30, 0.30, 0.08, 0.08, 6, 0, 1.2);
  // 5 layered star-profile drooping pine bough tiers (part 1 = opaque pine foliage)
  const tiers = [
    [2.5, 5.2, 2.75, 0.65], [4.1, 6.9, 2.35, 0.50],
    [5.7, 8.4, 1.88, 0.36], [7.2, 9.9, 1.38, 0.22],
    [8.6, 11.4, 0.88, 0.04]
  ];
  const segs = 10;
  for (let t = 0; t < tiers.length; t++) {
    const [y0, y1, rad, topR] = tiers[t];
    const phaseOff = t * 0.35;
    for (let i = 0; i < segs; i++) {
      const a0 = i * TAU / segs + phaseOff, a1 = (i + 1) * TAU / segs + phaseOff;
      const r0 = rad * (i % 2 ? 0.64 : 1.0), r1 = rad * ((i + 1) % 2 ? 0.64 : 1.0);
      const drop0 = i % 2 ? 0.22 : -0.18, drop1 = (i + 1) % 2 ? 0.22 : -0.18;
      const p0 = [Math.cos(a0)*r0, y0 + drop0, Math.sin(a0)*r0];
      const p1 = [Math.cos(a1)*r1, y0 + drop1, Math.sin(a1)*r1];
      const pt0 = [Math.cos(a0)*topR, y1, Math.sin(a0)*topR];
      const pt1 = [Math.cos(a1)*topR, y1, Math.sin(a1)*topR];
      envQuad(m, p0, pt0, pt1, p1, [0,0],[0.3,1],[0.7,1],[1,0], 1);
      // Underside cap for thick layered silhouette
      envTri(m, [0, y0 + 0.15, 0], p0, p1, [0.5,0.5],[0,0],[1,0], 1);
    }
  }
  return m;
}
function makeOakMesh() {
  /** @type {number[]} */
  const m = [];
  envPrism(m, 0, -0.35, 2.2, 0, 0.62, 0.56, 0.38, 0.36, 6, 0, 1.8);
  envPrism(m, 0, 2.2, 4.6, 0, 0.38, 0.36, 0.20, 0.22, 6, 0, 1.2, 0.25);
  // 3 gnarled branches
  for (let i = 0; i < 3; i++) {
    const a = i * TAU / 3 + 0.4;
    const bx = Math.cos(a) * 1.45, bz = Math.sin(a) * 1.45;
    const pA = [Math.cos(a)*0.2, 3.2, Math.sin(a)*0.2];
    const pB = [bx, 5.2, bz];
    envTri(m, pA, [pA[0]-0.18,pA[1]+0.3,pA[2]+0.18], pB, [0,0],[0.5,0],[0.5,1], 0);
    envTri(m, pA, pB, [pA[0]+0.18,pA[1]+0.25,pA[2]-0.18], [0,0],[0.5,1],[1,0], 0);
  }
  // Clustered faceted foliage crowns (part 1) + crossed cutout cards (part 2)
  const blobs = [
    [0, 6.2, 0, 2.35, 1.85],
    [1.65, 5.3, 0.75, 1.65, 1.35],
    [-1.55, 5.5, 0.85, 1.70, 1.40],
    [0.25, 5.1, -1.65, 1.68, 1.35],
    [-0.95, 6.8, -0.55, 1.45, 1.15],
    [0.95, 6.5, 0.95, 1.35, 1.10]
  ];
  for (const [cx, cy, cz, rx, ry] of blobs) {
    envPrism(m, cx, cy - ry*0.65, cy + ry*0.2, cz, rx*0.72, rx*0.72, rx, rx*0.95, 6, 1, 1.0, 0.2);
    envPrism(m, cx, cy + ry*0.2, cy + ry*0.85, cz, rx, rx*0.95, rx*0.42, rx*0.42, 6, 1, 1.0, 0.4);
  }
  // Pure opaque oak crown (no alpha-cutout discard in envOpaque -> Hardware Early-Z friendly!).
  return m;
}
function makeStumpMesh() {
  /** @type {number[]} */
  const m = [];
  envPrism(m, 0, -0.35, 0.56, 0, 0.56, 0.56, 0.39, 0.39, 7, 0, 1.4);
  const sides = 7, topY = 0.57;
  for (let i = 1; i < sides - 1; i++) {
    const a0 = 0, a1 = i * TAU / sides, a2 = (i + 1) * TAU / sides;
    envTri(m,
      [Math.cos(a0)*0.39, topY, Math.sin(a0)*0.39],
      [Math.cos(a2)*0.39, topY, Math.sin(a2)*0.39],
      [Math.cos(a1)*0.39, topY, Math.sin(a1)*0.39],
      [0.5,0.5],[1,0],[0,1], 4);
  }
  return m;
}
function makeTreeLodMesh() {
  /** @type {number[]} */
  const m = [];
  for (let i = 0; i < 2; i++) {
    const a = i * Math.PI * 0.5;
    const dx = Math.cos(a) * 1.9, dz = Math.sin(a) * 1.9;
    envQuad(m, [-dx, -0.2, -dz], [-dx, 9.6, -dz], [dx, 9.6, dz], [dx, -0.2, dz],
      [0,0],[0,1],[1,1],[1,0], 2);
  }
  return m;
}
function makeEnvDebrisMesh() {
  /** @type {number[]} */
  const m = [];
  envPrism(m, 0, -0.5, 0.5, 0, 0.56, 0.52, 0.46, 0.48, 5, 0, 1.0, 0.12);
  const out = [];
  for (let i = 0; i < m.length; i += 9) {
    out.push(m[i], m[i+1], m[i+2], m[i+3], m[i+4], m[i+5], m[i+6], m[i+7]);
  }
  return out;
}
function makeBushMesh() {
  /** @type {number[]} */
  const m = [];
  for (let i = 0; i < 4; i++) {
    const a = i * Math.PI * 0.25;
    const dx = Math.cos(a) * 1.05, dz = Math.sin(a) * 1.05;
    envQuad(m, [-dx, -0.15, -dz], [-dx*1.12, 1.35, -dz*1.12], [dx*1.12, 1.35, dz*1.12], [dx, -0.15, dz],
      [0,0],[0,1],[1,1],[1,0], 2);
  }
  return m;
}
function makeRuinPillarMesh() {
  /** @type {number[]} */
  const m = [];
  envPrism(m, 0, -0.5, 0.48, 0, 1.02, 1.02, 0.94, 0.94, 4, 3, 1.2);
  envPrism(m, 0, 0.48, 3.85, 0, 0.72, 0.72, 0.64, 0.64, 8, 3, 1.8);
  envPrism(m, 0, 3.85, 4.35, 0, 0.66, 0.66, 0.92, 0.92, 4, 3, 1.0);
  // Subtle jagged top stones
  envPrism(m, 0.14, 4.35, 4.78, -0.1, 0.56, 0.48, 0.28, 0.34, 5, 3, 0.8);
  return m;
}
function makeRuinWallMesh() {
  /** @type {number[]} */
  const m = [];
  // Low broken carved wall block (length ~6.2 m along local X)
  envPrism(m, -1.65, -0.55, 2.75, 0, 1.65, 0.78, 1.55, 0.72, 4, 3, 2.2);
  envPrism(m, 1.55, -0.55, 1.65, 0.04, 1.60, 0.76, 1.38, 0.68, 4, 3, 1.8);
  envPrism(m, -2.55, 2.75, 3.65, -0.02, 0.68, 0.66, 0.48, 0.55, 4, 3, 1.2);
  return m;
}
function makeRuinMonolithMesh() {
  /** @type {number[]} */
  const m = [];
  envPrism(m, 0, -0.55, 1.45, 0, 0.68, 0.42, 0.58, 0.36, 4, 3, 1.1);
  envPrism(m, 0.03, 1.45, 2.95, 0, 0.56, 0.35, 0.18, 0.15, 4, 3, 1.1, 0.18);
  return m;
}
/**
 * @param {number[]} mesh
 * @param {number[]} a
 * @param {number[]} b
 * @param {number[]} c
 * @param {number[]} ua
 * @param {number[]} ub
 * @param {number[]} uc
 * @param {number} part
 * @param {number} segId
 */
function envTriSeg(mesh, a, b, c, ua, ub, uc, part, segId) {
  const ux = b[0]-a[0], uy = b[1]-a[1], uz = b[2]-a[2];
  const vx = c[0]-a[0], vy = c[1]-a[1], vz = c[2]-a[2];
  const nx = uy*vz - uz*vy, ny = uz*vx - ux*vz, nz = ux*vy - uy*vx;
  const inv = 1 / (Math.hypot(nx, ny, nz) || 1);
  mesh.push(a[0],a[1],a[2], nx*inv,ny*inv,nz*inv, ua[0],ua[1], part, segId);
  mesh.push(b[0],b[1],b[2], nx*inv,ny*inv,nz*inv, ub[0],ub[1], part, segId);
  mesh.push(c[0],c[1],c[2], nx*inv,ny*inv,nz*inv, uc[0],uc[1], part, segId);
}
/**
 * @param {number[]} mesh
 * @param {number[]} a
 * @param {number[]} b
 * @param {number[]} c
 * @param {number[]} d
 * @param {number[]} ua
 * @param {number[]} ub
 * @param {number[]} uc
 * @param {number[]} ud
 * @param {number} part
 * @param {number} segId
 */
function envQuadSeg(mesh, a, b, c, d, ua, ub, uc, ud, part, segId) {
  envTriSeg(mesh, a, b, c, ua, ub, uc, part, segId);
  envTriSeg(mesh, a, c, d, ua, uc, ud, part, segId);
}
/**
 * @param {number[]} mesh
 * @param {number} cx
 * @param {number} y0
 * @param {number} y1
 * @param {number} cz
 * @param {number} r0x
 * @param {number} r0z
 * @param {number} r1x
 * @param {number} r1z
 * @param {number} sides
 * @param {number} part
 * @param {number} segId
 * @param {number} [uvScale]
 */
function envPrismSeg(mesh, cx, y0, y1, cz, r0x, r0z, r1x, r1z, sides, part, segId, uvScale = 1) {
  const lo = [], hi = [];
  for (let i = 0; i < sides; i++) {
    const a0 = i * TAU / sides;
    lo.push([cx + Math.cos(a0)*r0x, y0, cz + Math.sin(a0)*r0z]);
    hi.push([cx + Math.cos(a0)*r1x, y1, cz + Math.sin(a0)*r1z]);
  }
  for (let i = 0; i < sides; i++) {
    const n = (i + 1) % sides;
    const u0 = (i / sides) * uvScale, u1 = ((i + 1) / sides) * uvScale;
    const v0 = y0 * uvScale * 0.45, v1 = y1 * uvScale * 0.45;
    envQuadSeg(mesh, lo[i], hi[i], hi[n], lo[n], [u0,v0],[u0,v1],[u1,v1],[u1,v0], part, segId);
  }
  for (let i = 1; i < sides - 1; i++) {
    envTriSeg(mesh, hi[0], hi[i+1], hi[i], [0,0],[1,0],[1,1], part, segId);
    envTriSeg(mesh, lo[0], lo[i], lo[i+1], [0,0],[1,1],[1,0], part, segId);
  }
}
/** @param {WebGL2RenderingContext} gl */
function makeBridgeMesh(gl) {
  /** @type {number[]} */
  const m = [];
  const subPerSeg = 2;
  const totalSlices = BRIDGE_SEGS * subPerSeg;
  for (let i = 0; i < totalSlices; i++) {
    const segId = Math.floor(i / subPerSeg);
    const u0 = -BRIDGE_HALF_SPAN + (2 * BRIDGE_HALF_SPAN * i) / totalSlices;
    const u1 = -BRIDGE_HALF_SPAN + (2 * BRIDGE_HALF_SPAN * (i + 1)) / totalSlices;
    const t0 = u0 / BRIDGE_HALF_SPAN, t1 = u1 / BRIDGE_HALF_SPAN;
    const y0 = BRIDGE_CROWN_Y - BRIDGE_ARCH_DROP * t0 * t0;
    const y1 = BRIDGE_CROWN_Y - BRIDGE_ARCH_DROP * t1 * t1;
    const thick = 0.58;
    /** @param {number} u @param {number} v @param {number} y */
    const pt = (u, v, y) => [
      BRIDGE_X + BRIDGE_UX * u + BRIDGE_TX * v,
      y,
      BRIDGE_Z + BRIDGE_UZ * u + BRIDGE_TZ * v
    ];
    const hw = BRIDGE_HALF_WIDTH;
    envQuadSeg(m, pt(u0,-hw,y0), pt(u1,-hw,y1), pt(u1,hw,y1), pt(u0,hw,y0),
      [i*0.5,0],[(i+1)*0.5,0],[(i+1)*0.5,2],[i*0.5,2], 3, segId);
    envQuadSeg(m, pt(u0,hw,y0-thick), pt(u1,hw,y1-thick), pt(u1,-hw,y1-thick), pt(u0,-hw,y0-thick),
      [i*0.5,0],[(i+1)*0.5,0],[(i+1)*0.5,2],[i*0.5,2], 3, segId);
    envQuadSeg(m, pt(u0,-hw,y0-thick), pt(u0,-hw,y0), pt(u1,-hw,y1), pt(u1,-hw,y1-thick),
      [i*0.5,0],[i*0.5,0.4],[(i+1)*0.5,0.4],[(i+1)*0.5,0], 3, segId);
    envQuadSeg(m, pt(u1,hw,y1-thick), pt(u1,hw,y1), pt(u0,hw,y0), pt(u0,hw,y0-thick),
      [(i+1)*0.5,0],[(i+1)*0.5,0.4],[i*0.5,0.4],[i*0.5,0], 3, segId);
    if (i % subPerSeg === 0) {
      envQuadSeg(m, pt(u0,-hw,y0-thick), pt(u0,hw,y0-thick), pt(u0,hw,y0), pt(u0,-hw,y0),
        [0,0],[2,0],[2,0.4],[0,0.4], 3, segId);
    }
    if (i % subPerSeg === subPerSeg - 1) {
      envQuadSeg(m, pt(u1,hw,y1-thick), pt(u1,-hw,y1-thick), pt(u1,-hw,y1), pt(u1,hw,y1),
        [0,0],[2,0],[2,0.4],[0,0.4], 3, segId);
    }
    for (const side of [-1, 1]) {
      const vOut = side * (hw + 0.05), vIn = side * (hw - 0.34);
      const curbH = (i % 3 === 1 && side < 0) ? 0.28 : 0.62;
      envQuadSeg(m, pt(u0,vIn,y0), pt(u0,vIn,y0+curbH), pt(u1,vIn,y1+curbH), pt(u1,vIn,y1),
        [i*0.4,0],[i*0.4,0.4],[(i+1)*0.4,0.4],[(i+1)*0.4,0], 3, segId);
      envQuadSeg(m, pt(u1,vOut,y1), pt(u1,vOut,y1+curbH), pt(u0,vOut,y0+curbH), pt(u0,vOut,y0),
        [(i+1)*0.4,0],[(i+1)*0.4,0.4],[i*0.4,0.4],[i*0.4,0], 3, segId);
      envQuadSeg(m, pt(u0,vIn,y0+curbH), pt(u0,vOut,y0+curbH), pt(u1,vOut,y1+curbH), pt(u1,vIn,y1+curbH),
        [i*0.4,0],[i*0.4,0.3],[(i+1)*0.4,0.3],[(i+1)*0.4,0], 3, segId);
    }
  }
  for (const [px, pz] of PIER_POSITIONS) {
    envPrismSeg(m, px, RIVER_WATER_Y - 2.3, BRIDGE_CROWN_Y - 0.22, pz, 0.72, 0.72, 0.64, 0.64, 6, 3, 7, 1.4);
  }
  const gateU = -10.5;
  const lY0 = BRIDGE_CROWN_Y - 0.4 + 4.35, lY1 = lY0 + 0.72, w = 0.62;
  /** @param {number} side @param {number} yOff @param {number} uOff */
  const p = (side, yOff, uOff) => [
    BRIDGE_X + BRIDGE_UX*(gateU+uOff) + BRIDGE_TX*side, yOff, BRIDGE_Z + BRIDGE_UZ*(gateU+uOff) + BRIDGE_TZ*side
  ];
  envQuadSeg(m, p(-4.1,lY0,-w), p(-4.1,lY1,-w), p(4.1,lY1,-w), p(4.1,lY0,-w), [0,0],[0,0.5],[3,0.5],[3,0], 3, 6);
  envQuadSeg(m, p(4.1,lY0,w), p(4.1,lY1,w), p(-4.1,lY1,w), p(-4.1,lY0,w), [3,0],[3,0.5],[0,0.5],[0,0], 3, 6);
  envQuadSeg(m, p(-4.1,lY1,-w), p(-4.1,lY1,w), p(4.1,lY1,w), p(4.1,lY1,-w), [0,0],[0,0.5],[3,0.5],[3,0], 3, 6);
  envQuadSeg(m, p(-4.1,lY0,w), p(-4.1,lY0,-w), p(4.1,lY0,-w), p(4.1,lY0,w), [0,0],[0,0.5],[3,0.5],[3,0], 3, 6);
  return baseGeometry(gl, new Float32Array(m), 10, [3,3,2,1,1]);
}
/**
 * @param {WebGL2RenderingContext} gl
 * @param {number[]} vertices
 * @param {number} capacity
 */
function makeEnvDynamicBatch(gl, vertices, capacity) {
  const geo = baseGeometry(gl, new Float32Array(vertices), 9, [3,3,2,1]);
  const stride = 12;
  const data = new Float32Array(capacity * stride);
  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, data.byteLength, gl.DYNAMIC_DRAW);
  for (let k = 0; k < 3; k++) {
    gl.enableVertexAttribArray(4 + k);
    gl.vertexAttribPointer(4 + k, 4, gl.FLOAT, false, stride * 4, k * 16);
    gl.vertexAttribDivisor(4 + k, 1);
  }
  return { vao: geo.vao, length: geo.length, data, buffer: buf, count: 0, stride };
}
/**
 * @param {CustomBatch} batch
 * @param {number} px
 * @param {number} py
 * @param {number} pz
 * @param {number} sXZ
 * @param {number} yawAng
 * @param {number} sY
 * @param {number} seed
 * @param {number} flag
 * @param {number} dirX
 * @param {number} dirZ
 * @param {number} fallA
 * @param {number} jig
 */
export function pushEnvInstance(batch, px, py, pz, sXZ, yawAng, sY, seed, flag, dirX, dirZ, fallA, jig) {
  const i = batch.count * batch.stride;
  if (i + batch.stride > batch.data.length) return;
  batch.count++;
  const d = batch.data;
  d[i] = px; d[i+1] = py; d[i+2] = pz; d[i+3] = sXZ;
  d[i+4] = yawAng; d[i+5] = sY; d[i+6] = seed; d[i+7] = flag;
  d[i+8] = dirX; d[i+9] = dirZ; d[i+10] = fallA; d[i+11] = jig;
}
/**
 * @param {WebGL2RenderingContext} gl
 * @param {number[]} vertices
 * @param {number} capacity
 */
function makeDebrisBatch(gl, vertices, capacity) {
  const geo = baseGeometry(gl, new Float32Array(vertices), 8, [3,3,2]);
  const stride = 12;
  const data = new Float32Array(capacity * stride);
  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, data.byteLength, gl.DYNAMIC_DRAW);
  for (let k = 0; k < 3; k++) {
    gl.enableVertexAttribArray(3 + k);
    gl.vertexAttribPointer(3 + k, 4, gl.FLOAT, false, stride * 4, k * 16);
    gl.vertexAttribDivisor(3 + k, 1);
  }
  return { vao: geo.vao, length: geo.length, data, buffer: buf, count: 0, stride };
}
/** @param {WebGL2RenderingContext} gl */
function makeWaterGridMesh(gl) {
  const N = WATER_N;
  const verts = new Float32Array(N * N * 2);
  const indices = new Uint32Array((N - 1) * (N - 1) * 6);
  let p = 0;
  for (let iz = 0; iz < N; iz++) for (let ix = 0; ix < N; ix++) {
    verts[p++] = ix / (N - 1);
    verts[p++] = iz / (N - 1);
  }
  let q = 0;
  for (let iz = 0; iz < N - 1; iz++) for (let ix = 0; ix < N - 1; ix++) {
    const a = iz * N + ix, b = a + 1, c = a + N;
    indices[q++] = a; indices[q++] = c; indices[q++] = b;
    indices[q++] = b; indices[q++] = c; indices[q++] = c + 1;
  }
  return baseGeometry(gl, verts, 2, [2], indices);
}

/** @param {WebGL2RenderingContext} gl */
export function createTerrainMeshes(gl) {
  const geometry = {
    sky: gl.createVertexArray(),
    terrain: makeRing0Geometry(gl),
    outerRings: makeOuterRingsGeometry(gl),
    detail: detailedTerrainGeometry(gl),
  };
  let lastClipWX = Infinity, lastClipWZ = Infinity, lastOriginX = Infinity, lastOriginZ = Infinity;
  let lastRevision = -1;
  let clipCenterX = 0, clipCenterZ = 0;

  function refreshTerrainGraphics() {
    // Update snapped clipmap center (world-space multiple of CLIP_SNAP = 12 m).
    const { originX, originZ } = worldOrigin;
    const revision = deltaState.meshRevision;
    const fx = (camera.mode === 2 ? camera.x : player.x) + worldOrigin.originX;
    const fz = (camera.mode === 2 ? camera.z : player.z) + worldOrigin.originZ;
    const clipWX = Math.round(fx / CLIP_SNAP) * CLIP_SNAP;
    const clipWZ = Math.round(fz / CLIP_SNAP) * CLIP_SNAP;
    clipCenterX = clipWX - originX;
    clipCenterZ = clipWZ - originZ;
    if (clipWX === lastClipWX && clipWZ === lastClipWZ &&
        originX === lastOriginX && originZ === lastOriginZ && revision === lastRevision) return;
    lastClipWX = clipWX; lastClipWZ = clipWZ;
    lastOriginX = originX; lastOriginZ = originZ;
    lastRevision = revision;
    const { terrain, detail } = geometry;
    const tileIndices = RING0_TILE_CELLS * RING0_TILE_CELLS * 6;
    const baseTX = Math.round((clipWX - RING0_HALF) / TILE_SIZE);
    const baseTZ = Math.round((clipWZ - RING0_HALF) / TILE_SIZE);
    let length = 0, count = 0;
    for (let tz = 0; tz < RING0_TILES; tz++) for (let tx = 0; tx < RING0_TILES; tx++) {
      const wtx = baseTX + tx, wtz = baseTZ + tz;
      // A tile needs high-res crater mesh if it or any of its right/bottom border neighbors has a delta chunk.
      const isFine = deltaState.chunkCount > 0 && (
        hasDeltaChunk(wtx, wtz) ||
        hasDeltaChunk(wtx + 1, wtz) ||
        hasDeltaChunk(wtx, wtz + 1) ||
        hasDeltaChunk(wtx + 1, wtz + 1)
      );
      if (isFine) {
        detail.offsets[count * 2] = wtx * TILE_SIZE - worldOrigin.originX;
        detail.offsets[count * 2 + 1] = wtz * TILE_SIZE - worldOrigin.originZ;
        count++;
      } else {
        const start = (tz * RING0_TILES + tx) * tileIndices;
        const end = start + tileIndices;
        for (let i = start; i < end; i++) terrain.drawIndices[length++] = terrain.tileInds[i];
      }
    }
    terrain.length = length;
    detail.count = count;
    gl.bindVertexArray(terrain.vao);
    gl.bufferSubData(gl.ELEMENT_ARRAY_BUFFER, 0, terrain.drawIndices, 0, length);
    if (count) {
      gl.bindBuffer(gl.ARRAY_BUFFER, detail.instances);
      gl.bufferSubData(gl.ARRAY_BUFFER, 0, detail.offsets, 0, count * 2);
    }
  }

  return {
    ...geometry,
    refreshTerrainGraphics,
    get clipCenterX() { return clipCenterX; },
    get clipCenterZ() { return clipCenterZ; },
  };
}

/** @param {WebGL2RenderingContext} gl */
export function createInstanceMeshes(gl) {
  const plane = makePlane(1);
  const envBatches = [
    makeEnvDynamicBatch(gl, makePineMesh(), 640),
    makeEnvDynamicBatch(gl, makeOakMesh(), 420),
    makeEnvDynamicBatch(gl, makeBushMesh(), 420),
    makeEnvDynamicBatch(gl, makeRuinPillarMesh(), 120),
    makeEnvDynamicBatch(gl, makeRuinWallMesh(), 40),
    makeEnvDynamicBatch(gl, makeRuinMonolithMesh(), 160),
    makeEnvDynamicBatch(gl, makeStumpMesh(), 260),
    makeEnvDynamicBatch(gl, makeTreeLodMesh(), 640)
  ];
  const bridgeMesh = makeBridgeMesh(gl);
  const riverMesh = makeWaterGridMesh(gl);
  const debrisBatch = makeDebrisBatch(gl, makeEnvDebrisMesh(), DEBRIS_CAP);
  const batches = {
    wolf:makeBatch(gl, makeWolf(),8,[3,3,2],CAPACITY),
    goblin:makeBatch(gl, makeGoblin(),8,[3,3,2],CAPACITY),
    skeleton:makeBatch(gl, makeSkeleton(),8,[3,3,2],CAPACITY),
    ogre:makeBatch(gl, makeOgre(),8,[3,3,2],CAPACITY),
    golem:makeBatch(gl, makeGolem(),8,[3,3,2],CAPACITY),
    orc:makeBatch(gl, makeOrc(),8,[3,3,2],CAPACITY),
    brute:makeBatch(gl, makeBrute(),8,[3,3,2],CAPACITY),
    wyvern:makeBatch(gl, makeWyvern(),8,[3,3,2],CAPACITY),
    archer:makeBatch(gl, makeArcher(),8,[3,3,2],CAPACITY),
    mage:makeBatch(gl, makeMage(),8,[3,3,2],CAPACITY),
    arrow:makeBatch(gl, makeArrow(),8,[3,3,2],SHOT_CAP),
    rock:makeBatch(gl, rockMesh(),8,[3,3,2],SHOT_CAP),
    health:makeBatch(gl, plane,2,[2],CAPACITY),
    player:makeBatch(gl, makeNecromancer(),8,[3,3,2],1),
    ground:makeBatch(gl, makePlane(2),2,[2],CAPACITY+PORTAL_CAP+2),
    wave:makeBatch(gl, makePlane(28),2,[2],EFFECT_CAP),
    ring:makeBatch(gl, makeRing(),2,[2],CAPACITY+MAX_SHOCKS+EFFECT_CAP+4),
    portal:makeBatch(gl, plane,2,[2],PORTAL_CAP),
    sprite:makeBatch(gl, plane,2,[2],CAPACITY*4+SHOT_CAP*3+BOLT_CAP*4+EFFECT_CAP*7+MAX_SHOCKS*5+12)
  };
  return { envBatches, bridgeMesh, riverMesh, debrisBatch, batches };
}

export const OPAQUE_PROP_ORDER = Object.freeze([PROP_WALL, PROP_PILLAR, PROP_MONOLITH, PROP_STUMP, PROP_PINE, PROP_OAK]);
