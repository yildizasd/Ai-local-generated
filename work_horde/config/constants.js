// @ts-check
const TAU = 2 * Math.PI, PITCH_LIMIT = 1.48, STEP = 1 / 60;
const CAPACITY = 2048, CORPSE_CAP = 250, PORTAL_CAP = 10;
const EMPTY = 0, WILD = 1, CORPSE = 2, RISEN = 3, MINION = 4;
const WOLF = 0, GOBLIN = 1, OGRE = 2, SKELETON = 3, GOLEM = 4, ARCHER = 5, MAGE = 6, ORC = 7, BRUTE = 8, WYVERN = 9;
/**
 * @param {number} creature
 */
const isBoss = creature => creature===OGRE || creature===GOLEM || creature===BRUTE || creature===WYVERN;
/**
 * @param {number} creature
 */
const isRanged = creature => creature===ARCHER || creature===MAGE;
const WILD_HP = new Float32Array([36,24,310,76,620,30,38,105,430,520]);
const RISEN_HP = new Float32Array([60,43,435,76,760,55,64,145,590,690]);
const BOSS_HEIGHT = new Float32Array([0,0,5.57,0,5.28,0,0,0,5.08,3.85]);
const MOB_MIX = new Uint8Array([WOLF,ORC,ARCHER,GOBLIN,ORC,MAGE]);
const BOSS_MIX = new Uint8Array([OGRE,GOLEM,BRUTE,WYVERN]);
const GROUND_BOSSES = new Uint8Array([OGRE,GOLEM,BRUTE]);
const BODY_MASS = new Float32Array([65,35,450,48,600,46,50,115,720,540]);
const BODY_BOUNCE = new Float32Array([.26,.43,.12,.32,.09,.31,.29,.24,.08,.14]);
const BODY_FRICTION = new Float32Array([.72,.64,.91,.68,.95,.69,.71,.78,.96,.88]);
const BODY_RADIUS = new Float32Array([.61,.52,1.19,.55,1.43,.49,.53,.72,1.52,1.78]);
const BODY_CENTER = new Float32Array([.79,.80,2.48,.99,2.52,.93,1.01,1.18,2.38,1.82]);
const BODY_WIDTH = new Float32Array([.37,.43,1.53,.49,1.83,.41,.51,.68,1.92,1.95]);
const BODY_DEPTH = new Float32Array([.99,.46,1.03,.65,1.12,.43,.48,.62,1.38,2.55]);
const GRAVITY = 18, GROUND_SKIN = .000002, FAST_SPEED = 6.4, SLAM_WINDUP = .70;
const OGRE_CLUB_X = -.96, OGRE_CLUB_Z = 2.65;
const IDLE = 0, RUN = 1, ATTACK = 2, DEAD = 3, RISING = 4;
const FRIEND = 1, HOSTILE = 2;
const ARENA = 95, CELL = 3, TERRAIN_CELL = 1.5, TERRAIN_RADIUS = 123;
const CROWD = {
  calm:{label:'Tenang', period:5, low:1, cap:400},
  chaos:{label:'Rusuh', period:3.75, low:2, cap:660},
  flood:{label:'Banjir', period:3, low:4, cap:880}
};
const PORTAL_LABEL = {wolf:'Serigala',goblin:'Goblin',orc:'Orc',mixed:'Campur',boss:'Campur + Boss',ranged:'Jarak Jauh'};
const BALANCE = {
  aggro: {
    allyBias: 0.72,       // Effective distance multiplier favoring frontline allies (1.6: 0.48)
    allyBonusRange: 10,   // Extra ally search margin beyond base targetRange (before: 0)
    playerThreatMin: 5.5  // Close-quarters distance where player regains direct priority (1.6: 3.2)
  },
  spread: {
    arrowBase: 0.014,     // Base radians spread for hostile arrows vs moving player (before: 0)
    arrowMove: 0.010,     // Additional radians per m/s of effective player speed (1.6: 0.019)
    arrowMax: 0.17,       // Max radians cap for arrow spread (before: 0)
    orbBase: 0.018,       // Base radians spread for hostile mage orbs vs moving player (before: 0)
    orbMove: 0.013,       // Additional radians per m/s of effective player speed (1.6: 0.022)
    orbMax: 0.21,         // Max radians cap for orb spread (before: 0)
    stillSpeed: 0.65      // Horizontal speed threshold (m/s) below which player counts as stationary
  },
  arise: {
    radius: 16,           // Midpoint Arise radius in meters (1.6: 22)
    castRange: 28,        // Max crosshair ground/corpse target distance from player (1.6: 36)
    riseInvuln: 0.35,     // Brief invulnerability during rise animation in seconds (1.6: 0.65)
    knockRadius: 5.5,     // Radial knockback radius around each rising corpse (before: 0)
    knockForce: 190,      // Radial knockback impulse on nearby wild enemies (1.6: 290)
    knockLift: 0.42       // Upward impulse ratio for rise knockback (before: 0)
  },
  allyAoe: {
    damageMult: 0.75,     // 25% lighter hostile AOE/splash damage on minions & risen units (1.6: 0.55)
    impulseMult: 0.80     // 20% softer hostile AOE knockback impulse on allies (1.6: 0.65)
  },
  graveBlast: {
    cooldown: 1.05,       // Midpoint Grave Blast cooldown in seconds (1.6: 0.60)
    radius: 5.35,         // Preserved
    damage: 63            // Preserved
  },
  soulBolt: {
    splashRadius: 2.00,   // Midpoint splash radius in meters (1.6: 2.35)
    splashDamage: 42,     // Splash damage on wild non-bosses (1.6: 48)
    bossDamage: 60,       // Impact/splash damage on wild bosses (before: 54)
    pierceDamage: 30,     // Direct damage when piercing a light/medium wild enemy (1.6: 42)
    maxPierce: 1          // Up to 1 light/medium wild enemy pierced before detonation (1.6: 2)
  },
  knockup: {
    playerImmunity: 1.6,
    playerSmallUpVel: 4.2,
    playerBossUpVel: 6.4,
    playerSmallRadVel: 1.8,
    playerBossRadVel: 2.8,
    firstPersonScale: 0.85
  },
  orc: {
    wildHp: 105,
    risenHp: 145,
    meleeDamageWild: 19,
    meleeDamageRisen: 27,
    meleeCleaveRadius: 1.95,
    stompCooldownMin: 5.0,
    stompCooldownMax: 6.5,
    stompTriggerRange: 3.6,
    stompWindup: 0.45,
    stompRadius: 3.4,
    stompDamageWild: 22,
    stompDamageRisen: 30,
    stompUpVel: 6.2,
    stompRadialVel: 2.1
  },
  ogreBoss: {
    wildHp: 430,
    risenHp: 590,
    clubDamageWild: 38,
    clubDamageRisen: 52,
    clubRadius: 3.1,
    clubForce: 410,
    upheavalCooldownMin: 6.5,
    upheavalCooldownMax: 8.5,
    upheavalWindup: 0.85,
    upheavalRadius: 5.4,
    upheavalCraterRadius: 3.6,
    upheavalCraterDepth: 0.92,
    upheavalDamageWild: 52,
    upheavalDamageRisen: 68,
    upheavalUpVel: 14.5,
    upheavalRadialVel: 3.2,
    upheavalPropDamage: 140
  },
  wyvern: {
    wildHp: 520,
    risenHp: 690,
    maxWild: 3,
    maxWildCalm: 1,
    maxWildChaos: 2,
    maxWildFlood: 3,
    calmMinWave: 5,
    airDurationMin: 5.0,
    airDurationMax: 7.0,
    airAltMin: 8.5,
    airAltMax: 13.5,
    airSpeed: 10.8,
    orbitRadius: 15.5,
    fireballCooldownMin: 1.8,
    fireballCooldownMax: 2.6,
    fireballRadius: 3.5,
    fireballDamageWild: 34,
    fireballDamageRisen: 46,
    fireballForce: 290,
    fireballPropDamage: 72,
    fireballSpeed: 21.5,
    fireballSpreadBase: 0.020,
    fireballSpreadMove: 0.012,
    fireballSpreadMax: 0.20,
    diveTelegraphTime: 0.95,
    diveSpeed: 28.0,
    diveRadius: 5.8,
    diveCraterRadius: 3.1,
    diveCraterDepth: 0.78,
    diveDamageWild: 50,
    diveDamageRisen: 66,
    diveUpVel: 8.8,
    diveRadialVel: 3.4,
    divePropDamage: 145,
    groundDurationMin: 4.5,
    groundDurationMax: 6.0,
    groundSpeed: 3.2,
    wingBuffetArcCos: 0.34,
    wingBuffetRadius: 6.0,
    wingBuffetDamageWild: 28,
    wingBuffetDamageRisen: 38,
    wingBuffetForce: 490,
    tailSwipeArcCos: 0.22,
    tailSwipeRadius: 5.5,
    tailSwipeDamageWild: 32,
    tailSwipeDamageRisen: 44,
    tailSwipeForce: 340,
    groundAttackCooldown: 1.35,
    takeoffDuration: 1.0
  }
};
const CORPSE_LIFE = 25, RISE_TIME = .6, ARISE_RADIUS = BALANCE.arise.radius;
const BOLT_LIFE = 1.18, BOLT_SPEED = 33, BOLT_CAP = 24, EFFECT_CAP = 64;
const BOLT_RELEASE = .083, BOLT_RECOVER = .34, ARISE_GESTURE = .47;
const SHOULDER_X = -.365, SHOULDER_Y = 1.43, SHOULDER_Z = -.025;
const UPPER_ARM = .325, FOREARM = .315, STAFF_TIP = .963;

// Open-world floating-origin state (all constants are exact multiples of REBASE_STEP = 480 m).
const CLIP_SNAP = 12.0, STREAM_CHUNK = 48.0;
const REBASE_THRESHOLD = 1024, REBASE_STEP = 480;

const GPU_PART_STATIC = 1000, GPU_PART_BURST = 1000, GPU_PART_CAP = GPU_PART_STATIC + GPU_PART_BURST;
const GPU_PART_FLOATS = 12;
const VOICE_CAP = 12;
const DEBRIS_CAP=512;
const BRIDGE_SEGS = 6;

// Open-World Sparse Delta Chunks. CPU owns persistent world-space chunks; RGBA8 is a sliding GPU mirror.
const DELTA_CELL = .375, DELTA_SCALE = 4096, CHUNK_CELLS = 16;
const TILE_SIZE = DELTA_CELL * CHUNK_CELLS; // 6.0 m
const DELTA_WIN_TILES = 32; // 192 x 192 m sliding GPU window
const DELTA_SIDE = DELTA_WIN_TILES * CHUNK_CELLS + 1; // 513 x 513 texels
const DELTA_POOL_CAP = 1024;

// Simulation action identifiers shared by projectile logic and rendering.
const SLAM=1, SWEEP=2, LEAP=3, SMASH=4, THROW=5, SHOOT=6, CAST=7, STOMP=8, UPHEAVAL=9, CLOBBER=10, WING_BUFFET=11, TAIL_SWIPE=12;

// Sound cues shared by simulation and the host audio system.
const SFX_BOLT=0, SFX_MAGIC=1, SFX_DAGGER=2, SFX_BITE=3, SFX_BONE=4;
const SFX_STEP=5, SFX_SLAM=6, SFX_GRAVE=7, SFX_ARISE=8;
const SFX_ARROW=9, SFX_CAST=10, SFX_ROCK_THROW=11, SFX_ROCK_BREAK=12, SFX_SWEEP=13, SFX_LEAP=14;
const SFX_WOOD_CRACK=15, SFX_STONE_BREAK=16, SFX_WATER_SPLASH=17;
const SFX_ORC_STOMP=18, SFX_OGRE_UPHEAVAL=19;
const SFX_WYV_FIRE=20, SFX_WYV_WING=21, SFX_WYV_SLAM=22;

export {
  TAU, PITCH_LIMIT, STEP, CAPACITY, CORPSE_CAP, PORTAL_CAP, EMPTY, WILD, CORPSE, RISEN, MINION,
  WOLF, GOBLIN, OGRE, SKELETON, GOLEM, ARCHER, MAGE, ORC, BRUTE, WYVERN, isBoss, isRanged,
  WILD_HP, RISEN_HP, BOSS_HEIGHT, MOB_MIX, BOSS_MIX, GROUND_BOSSES, BODY_MASS, BODY_BOUNCE,
  BODY_FRICTION, BODY_RADIUS, BODY_CENTER, BODY_WIDTH, BODY_DEPTH, GRAVITY, GROUND_SKIN,
  FAST_SPEED, SLAM_WINDUP, OGRE_CLUB_X, OGRE_CLUB_Z, IDLE, RUN, ATTACK, DEAD, RISING, FRIEND,
  HOSTILE, ARENA, CELL, TERRAIN_CELL, TERRAIN_RADIUS, CROWD, PORTAL_LABEL, BALANCE, CORPSE_LIFE,
  RISE_TIME, ARISE_RADIUS, BOLT_LIFE, BOLT_SPEED, BOLT_CAP, EFFECT_CAP, BOLT_RELEASE,
  BOLT_RECOVER, ARISE_GESTURE, SHOULDER_X, SHOULDER_Y, SHOULDER_Z, UPPER_ARM, FOREARM, STAFF_TIP,
  CLIP_SNAP, STREAM_CHUNK, REBASE_THRESHOLD, REBASE_STEP, GPU_PART_STATIC, GPU_PART_BURST,
  GPU_PART_CAP, GPU_PART_FLOATS, VOICE_CAP, DEBRIS_CAP, BRIDGE_SEGS, DELTA_CELL, DELTA_SCALE,
  CHUNK_CELLS, TILE_SIZE, DELTA_WIN_TILES, DELTA_SIDE, DELTA_POOL_CAP,
  SLAM, SWEEP, LEAP, SMASH, THROW, SHOOT, CAST, STOMP, UPHEAVAL, CLOBBER, WING_BUFFET, TAIL_SWIPE,
  SFX_BOLT, SFX_MAGIC, SFX_DAGGER, SFX_BITE, SFX_BONE, SFX_STEP, SFX_SLAM, SFX_GRAVE, SFX_ARISE,
  SFX_ARROW, SFX_CAST, SFX_ROCK_THROW, SFX_ROCK_BREAK, SFX_SWEEP, SFX_LEAP, SFX_WOOD_CRACK,
  SFX_STONE_BREAK, SFX_WATER_SPLASH, SFX_ORC_STOMP, SFX_OGRE_UPHEAVAL, SFX_WYV_FIRE,
  SFX_WYV_WING, SFX_WYV_SLAM,
};
