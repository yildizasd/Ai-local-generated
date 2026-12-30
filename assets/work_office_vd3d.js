(() => {
  "use strict";

  const LANES = 3;
  const ROWS = 4;
  const PITCH_X = 1.46;
  const PITCH_Z = 1.33;
  const CONTEXT_OPTIONS = { alpha: false, antialias: true, powerPreference: "low-power" };
  const POINT_LIGHTS = 4;
  const TAU = Math.PI * 2;
  const CAM_STORAGE_KEY = "celeste_office_vd_cam";
  const MAP_STORAGE_KEY = "celeste_office_vd_map";
  const DEFAULT_PRESET = "iso";
  const DEFAULT_MAP = "vault";
  const BIOME_CYCLE_SEC = 120;
  // Architectural map registry: Vault, Lava, and Ocean (Tahap 9B).
  const MAP_SPECS = Object.freeze({
    vault: Object.freeze({ id: "vault", label: "Vault", biomeId: 0, animated: false }),
    lava: Object.freeze({ id: "lava", label: "Lava", biomeId: 1, animated: true }),
    ocean: Object.freeze({ id: "ocean", label: "Ocean", biomeId: 2, animated: true }),
  });
  const normalizeMap = (id) => (Object.prototype.hasOwnProperty.call(MAP_SPECS, id) ? id : DEFAULT_MAP);
  const MIN_ZOOM = 0.78;
  const MAX_ZOOM = 1.65;
  const DEFAULT_ZOOM = 1.0;
  const ZOOM_STEP = 0.16;
  const CAM_ANIM_MS = 260;
  const CAMERA_PRESETS = Object.freeze({
    top: Object.freeze({
      label: "Top",
      target: Object.freeze([0, 0.02, 0.02]),
      back: Object.freeze([0, 7.5, 0.42]),
      fov: Math.PI / 5.8,
      boxX: Object.freeze([-2.48, 2.48]),
      boxY: Object.freeze([-0.20, 0.72]),
      boxZ: Object.freeze([-3.28, 3.36]),
      margin: 1.03,
      minDistance: 3.2,
      povMode: false,
    }),
    iso: Object.freeze({
      label: "Iso",
      target: Object.freeze([0, 0.08, 0.04]),
      back: Object.freeze([0.335, 1.05, 1.0]),
      fov: Math.PI / 5.0,
      boxX: Object.freeze([-2.48, 2.48]),
      boxY: Object.freeze([-0.22, 0.80]),
      boxZ: Object.freeze([-3.28, 3.36]),
      margin: 1.03,
      minDistance: 2.9,
      povMode: false,
    }),
    pov: Object.freeze({
      label: "POV",
      target: Object.freeze([0, 0.16, 0.18]),
      back: Object.freeze([0, 0.50, 1.0]),
      fov: Math.PI / 3.6,
      boxX: Object.freeze([-2.38, 2.38]),
      boxY: Object.freeze([-0.08, 0.82]),
      boxZ: Object.freeze([-3.15, 3.38]),
      margin: 1.04,
      minDistance: 4.5,
      povMode: true,
    }),
  });
  const clamp = (value, min = 0, max = 1) => Math.min(max, Math.max(min, value));
  const mix = (a, b, t) => a + (b - a) * t;
  const adaptiveDpr = (dpr, compact) => Math.min(dpr || 1, compact ? 1.5 : 2);
  const normalizePreset = (name) => (Object.prototype.hasOwnProperty.call(CAMERA_PRESETS, name) ? name : DEFAULT_PRESET);
  const clampZoom = (value) => {
    const num = Number(value);
    return Number.isFinite(num) ? clamp(num, MIN_ZOOM, MAX_ZOOM) : DEFAULT_ZOOM;
  };

  const vec3 = {
    add: (a, b) => a.map((value, i) => value + b[i]),
    sub: (a, b) => a.map((value, i) => value - b[i]),
    scale: (a, factor) => a.map((value) => value * factor),
    dot: (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2],
    cross: (a, b) => [
      a[1] * b[2] - a[2] * b[1],
      a[2] * b[0] - a[0] * b[2],
      a[0] * b[1] - a[1] * b[0],
    ],
    normalize(a) {
      return this.scale(a, 1 / (Math.hypot(...a) || 1));
    },
  };

  // Column-major matrices, as used by WebGL.
  const mat4 = {
    perspective(fov, aspect, near, far) {
      const f = 1 / Math.tan(fov / 2);
      return [
        f / aspect, 0, 0, 0, 0, f, 0, 0,
        0, 0, (far + near) / (near - far), -1, 0, 0, 2 * far * near / (near - far), 0,
      ];
    },
    lookAt(eye, target, up) {
      const z = vec3.normalize(vec3.sub(eye, target));
      const x = vec3.normalize(vec3.cross(up, z));
      const y = vec3.cross(z, x);
      return [
        x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0,
        -vec3.dot(x, eye), -vec3.dot(y, eye), -vec3.dot(z, eye), 1,
      ];
    },
    multiply(a, b) {
      return b.map((_, i) => {
        const row = i % 4;
        const col = i - row;
        return a[row] * b[col] + a[row + 4] * b[col + 1]
          + a[row + 8] * b[col + 2] + a[row + 12] * b[col + 3];
      });
    },
    invert(matrix) {
      const rows = Array.from({ length: 4 }, (_, row) => [
        matrix[row], matrix[row + 4], matrix[row + 8], matrix[row + 12],
        ...Array.from({ length: 4 }, (_, col) => Number(row === col)),
      ]);
      for (let col = 0; col < 4; col += 1) {
        let pivot = col;
        for (let row = col + 1; row < 4; row += 1) {
          if (Math.abs(rows[row][col]) > Math.abs(rows[pivot][col])) pivot = row;
        }
        const divisor = rows[pivot][col];
        if (Math.abs(divisor) < 1e-10) return null;
        [rows[col], rows[pivot]] = [rows[pivot], rows[col]];
        rows[col] = rows[col].map((value) => value / divisor);
        rows.forEach((values, row) => {
          if (row !== col) rows[row] = values.map((value, i) => value - values[col] * rows[col][i]);
        });
      }
      return matrix.map((_, i) => rows[i % 4][4 + Math.floor(i / 4)]);
    },
  };

  function transformPoint(matrix, [x, y, z]) {
    const w = matrix[3] * x + matrix[7] * y + matrix[11] * z + matrix[15];
    return [0, 1, 2].map((i) => (matrix[i] * x + matrix[i + 4] * y + matrix[i + 8] * z + matrix[i + 12]) / w);
  }

  function projectToScreen(viewProjection, width, height, x, y, z) {
    if (!viewProjection || !width || !height) return null;
    const w = viewProjection[3] * x + viewProjection[7] * y + viewProjection[11] * z + viewProjection[15];
    if (!(w > 1e-4)) return null;
    const [nx, ny, depth] = transformPoint(viewProjection, [x, y, z]);
    if (![nx, ny, depth].every(Number.isFinite)) return null;
    return { x: (nx + 1) * width / 2, y: (1 - ny) * height / 2, depth, w,
      visible: Math.abs(nx) <= 1 && Math.abs(ny) <= 1 && Math.abs(depth) <= 1 };
  }

  function cellCenter(lane, row) {
    return [(lane - (LANES - 1) / 2) * PITCH_X, ((ROWS - 1) / 2 - row) * PITCH_Z];
  }

  function pickCell(inverse, x, y) {
    if (!inverse) return null;
    const near = transformPoint(inverse, [x, y, -1]);
    const far = transformPoint(inverse, [x, y, 1]);
    const ray = vec3.sub(far, near);
    if (Math.abs(ray[1]) < 1e-8) return null;
    const t = -near[1] / ray[1];
    if (t < 0 || t > 1) return null;
    const [hitX, , hitZ] = vec3.add(near, vec3.scale(ray, t));
    const lane = Math.floor(hitX / PITCH_X + LANES / 2);
    const row = ROWS - 1 - Math.floor(hitZ / PITCH_Z + ROWS / 2);
    return lane >= 0 && lane < LANES && row >= 0 && row < ROWS ? { lane, row } : null;
  }

  function cameraFor(aspect, preset = DEFAULT_PRESET, zoom = DEFAULT_ZOOM) {
    const key = normalizePreset(preset);
    const z = clampZoom(zoom);
    const cfg = CAMERA_PRESETS[key];
    const target = [...cfg.target];
    const back = vec3.normalize([...cfg.back]);
    const up = [0, 1, 0];
    const right = vec3.normalize(vec3.cross(up, back));
    const vertical = vec3.cross(back, right);
    const safeAspect = Math.max(0.25, Number(aspect) || 1);
    const tanY = Math.tan(cfg.fov / 2);
    const tanX = tanY * safeAspect;
    let baseDistance = 0;
    // Fit the arena bounding box for this preset into the frustum.
    for (const x of cfg.boxX) {
      for (const y of cfg.boxY) {
        for (const zc of cfg.boxZ) {
          const corner = vec3.sub([x, y, zc], target);
          const depth = vec3.dot(corner, back);
          const extent = Math.max(Math.abs(vec3.dot(corner, right)) / tanX, Math.abs(vec3.dot(corner, vertical)) / tanY);
          baseDistance = Math.max(baseDistance, depth + extent * cfg.margin);
        }
      }
    }
    let distance;
    let fov;
    if (cfg.povMode) {
      const scale = 0.60 + 0.40 * z;
      distance = Math.max(cfg.minDistance, baseDistance / scale);
      fov = clamp(cfg.fov / scale, Math.PI / 5.8, Math.PI / 2.6);
    } else {
      distance = Math.max(cfg.minDistance, baseDistance / z);
      fov = cfg.fov;
    }
    const eye = vec3.add(target, vec3.scale(back, distance));
    const near = 0.22;
    const far = Math.max(distance + 52, 72);
    const projection = mat4.perspective(fov, safeAspect, near, far);
    return { eye, target, fov, near, far, distance, preset: key, zoom: z,
      viewProjection: mat4.multiply(projection, mat4.lookAt(eye, target, up)) };
  }

  function buildCameraFromPose(aspect, pose, preset, zoom) {
    const safeAspect = Math.max(0.25, Number(aspect) || 1);
    const eye = [...pose.eye];
    const target = [...pose.target];
    const fov = pose.fov;
    const distance = Math.hypot(eye[0] - target[0], eye[1] - target[1], eye[2] - target[2]);
    const near = 0.22;
    const far = Math.max(distance + 52, 72);
    const projection = mat4.perspective(fov, safeAspect, near, far);
    return { eye, target, fov, near, far, distance, preset: normalizePreset(preset), zoom: clampZoom(zoom),
      viewProjection: mat4.multiply(projection, mat4.lookAt(eye, target, [0, 1, 0])) };
  }

  const material = (color, metal, rough, glow = 0, theme = 0) => ({ color, style: [metal, rough, glow, theme] });
  const STEEL = material([0.53, 0.60, 0.70], 0.82, 0.37, 0, 1);
  const FRAME = material([0.28, 0.35, 0.46], 0.78, 0.41, 0, 1);
  const INSET = material([0.24, 0.31, 0.42], 0.55, 0.48, 0, 1);
  const GOLD = material([0.82, 0.63, 0.33], 0.92, 0.30, 0.05, 2);
  const RED = material([0.88, 0.25, 0.20], 0.42, 0.40, 0.66);
  const GREEN = material([0.30, 0.85, 0.64], 0.45, 0.38, 0.60);
  const AMBER = material([0.96, 0.72, 0.30], 0.48, 0.40, 0.45);
  const CYAN = material([0.29, 0.74, 0.94], 0.48, 0.40, 0.31);
  const HOVER = material([0.91, 0.79, 0.52], 0.36, 0.40, 0.29, 2);
  const BASALT = material([0.16, 0.15, 0.17], 0.18, 0.78, 0, 0);
  const OBSIDIAN = material([0.11, 0.11, 0.14], 0.36, 0.44, 0, 0);
  const FORGED_IRON = material([0.24, 0.22, 0.23], 0.84, 0.44, 0, 0);
  const MAGMA_VEIN = material([1.0, 0.38, 0.08], 0.12, 0.42, 1.35, 0);
  const VOLCANO_ROCK = material([0.14, 0.12, 0.13], 0.14, 0.84, 0, 0);
  const VOLCANO_ASH = material([0.22, 0.19, 0.19], 0.10, 0.88, 0, 0);
  const ROCK_CRUST = material([0.18, 0.15, 0.15], 0.16, 0.82, 0, 0);
  const NAVY_HULL = material([0.13, 0.18, 0.26], 0.54, 0.54, 0, 0);
  const SEA_STONE = material([0.18, 0.23, 0.29], 0.32, 0.66, 0, 0);
  const DECK_STEEL = material([0.23, 0.28, 0.35], 0.60, 0.48, 0, 0);
  const BRASS = material([0.82, 0.62, 0.31], 0.90, 0.31, 0.04, 2);
  const BRONZE_DARK = material([0.46, 0.34, 0.21], 0.80, 0.44, 0, 0);
  const DRAGON_SCALE = material([0.07, 0.33, 0.42], 0.44, 0.42, 0.04, 0);
  const DRAGON_BELLY = material([0.60, 0.79, 0.75], 0.24, 0.50, 0.06, 0);
  const DRAGON_FIN = material([0.13, 0.66, 0.68], 0.36, 0.36, 0.24, 0);
  const DRAGON_HORN = material([0.86, 0.74, 0.44], 0.74, 0.34, 0.05, 0);
  const DRAGON_EYE = material([1.0, 0.82, 0.26], 0.20, 0.24, 1.15, 0);
  const OCEAN_WATER_Y = -0.40;
  const OCEAN_WAVES = Object.freeze([
    Object.freeze({ dx: 0.8206, dz: 0.5715, k: 0.52, amp: 0.068, steep: 0.26, cycles: 28 }),
    Object.freeze({ dx: -0.6000, dz: 0.8000, k: 0.78, amp: 0.040, steep: 0.22, cycles: 36 }),
    Object.freeze({ dx: 0.3193, dz: -0.9476, k: 1.25, amp: 0.020, steep: 0.16, cycles: 52 }),
    Object.freeze({ dx: -0.9204, dz: -0.3910, k: 1.65, amp: 0.012, steep: 0.12, cycles: 64 }),
  ]);
  const smoothstepJs = (edge0, edge1, x) => {
    const t = clamp((x - edge0) / (edge1 - edge0));
    return t * t * (3 - 2 * t);
  };
  function oceanWaveMask(x, z) {
    const fortDist = Math.max(Math.abs(x) - 2.48, Math.abs(z) - 3.32);
    const hullMask = smoothstepJs(0.0, 0.90, fortDist);
    const edgeMask = smoothstepJs(32.0, 24.5, Math.abs(x))
      * smoothstepJs(-22.0, -17.0, z)
      * smoothstepJs(26.0, 20.0, z);
    return hullMask * edgeMask;
  }
  function oceanWaveHeight(x, z, cycle = 0) {
    const mask = oceanWaveMask(x, z);
    if (mask <= 0) return OCEAN_WATER_Y;
    let y = 0;
    for (let i = 0; i < OCEAN_WAVES.length; i += 1) {
      const w = OCEAN_WAVES[i];
      const phase = (x * w.dx + z * w.dz) * w.k - cycle * TAU * w.cycles;
      y += Math.sin(phase) * w.amp;
    }
    return OCEAN_WATER_Y + y * mask;
  }
  const SPAWN_Z = -2.96;
  const crystalX = (index) => (index - 4.5) * 0.315;
  const STRIDE = 18;
  const ATTRIBUTES = [["aPosition", 3], ["aNormal", 3], ["aTangent", 3], ["aUv", 2], ["aColor", 3], ["aStyle", 4]];

  class Mesh {
    constructor() {
      this.vertices = [];
      this.indices = [];
    }

    face(points, surface, uv) {
      const start = this.vertices.length / STRIDE;
      const edge = vec3.sub(points[1], points[0]);
      const tangent = vec3.normalize(edge);
      const normal = vec3.normalize(vec3.cross(edge, vec3.sub(points[2], points[0])));
      const bitangent = vec3.cross(normal, tangent);
      points.forEach((point, i) => {
        const offset = vec3.sub(point, points[0]);
        this.vertices.push(
          ...point, ...normal, ...tangent, ...(uv?.[i] || [vec3.dot(offset, tangent), vec3.dot(offset, bitangent)]),
          ...surface.color, ...surface.style
        );
      });
      for (let i = 1; i < points.length - 1; i += 1) this.indices.push(start, start + i, start + i + 1);
    }

    rings(rings, surface, closed = false, transform = (point) => point) {
      rings = rings.map((ring) => ring.map(transform));
      for (let level = 1; level < rings.length; level += 1) {
        const lower = rings[level - 1];
        const upper = rings[level];
        for (let i = 0; i < lower.length; i += 1) {
          const next = (i + 1) % lower.length;
          this.face([lower[i], upper[i], upper[next], lower[next]], surface);
        }
      }
      this.face(rings[rings.length - 1].slice().reverse(), surface);
      if (closed) this.face(rings[0], surface);
    }

    box(x, z, y, width, depth, height, surface, bevel = 0.045, transform) {
      const hw = width / 2;
      const hd = depth / 2;
      const trim = Math.min(bevel, hw * 0.36, hd * 0.36, height * 0.48);
      const ring = (atY, inset) => {
        const w = hw - inset;
        const d = hd - inset;
        const c = trim * 1.4;
        return [[-w + c, -d], [w - c, -d], [w, -d + c], [w, d - c],
          [w - c, d], [-w + c, d], [-w, d - c], [-w, -d + c]]
          .map(([dx, dz]) => [x + dx, atY, z + dz]);
      };
      this.rings([ring(y, 0), ring(y + height - trim, 0), ring(y + height, trim)], surface, true, transform);
    }

    prism(x, z, y, radius, height, sides, taper, surface) {
      const ring = (atY, r) => Array.from({ length: sides }, (_, i) => {
        const angle = (i + 0.5) * 2 * Math.PI / sides;
        return [x + Math.cos(angle) * r, atY, z + Math.sin(angle) * r];
      });
      this.rings([ring(y, radius), ring(y + height, radius * taper)], surface, true);
    }

    wedge(x, y, z, footprint, height, taper, surface) {
      const ring = (dy, scale) => footprint.map(([dx, dz]) => [x + dx * scale, y + dy, z + dz * scale]);
      this.rings([ring(0, 1), ring(height, taper)], surface, true);
    }

    tube(from, to, radius, sides, taper, surface) {
      const axis = vec3.normalize(vec3.sub(to, from));
      const ref = Math.abs(axis[1]) < 0.9 ? [0, 1, 0] : [1, 0, 0];
      const u = vec3.normalize(vec3.cross(axis, ref));
      const v = vec3.cross(u, axis);
      const ring = (origin, r) => Array.from({ length: sides }, (_, i) => {
        const angle = TAU * (i + 0.5) / sides;
        return vec3.add(origin, vec3.add(vec3.scale(u, r * Math.cos(angle)), vec3.scale(v, r * Math.sin(angle))));
      });
      this.rings([ring(from, radius), ring(to, radius * taper)], surface, true);
    }
  }

  function buildBoard() {
    const mesh = new Mesh();
    mesh.box(0, 0, -0.32, 5.04, 6.72, 0.19, FRAME, 0.09);
    mesh.box(0, 0, -0.17, 4.98, 6.65, 0.065, GOLD, 0.028);
    mesh.box(0, 0, -0.105, 4.88, 6.54, 0.052, INSET);
    for (const side of [-1, 1]) {
      const x = side * 2.34;
      mesh.box(x, 0, -0.065, 0.21, 6.05, 0.12, STEEL);
      mesh.box(x, 0, 0.055, 0.055, 5.86, 0.022, GOLD);
      for (const z of [-3.03, 3.03]) mesh.box(x, z, -0.05, 0.28, 0.44, 0.16, GOLD);
    }
    for (let lane = 0; lane < LANES; lane += 1) {
      const [x] = cellCenter(lane, 0);
      // The grooves run uninterrupted in each lane, from the gate to the door.
      for (const side of [-1, 1]) {
        const railX = x + side * 0.66;
        mesh.box(railX, 0, -0.055, 0.067, 6.05, 0.087, STEEL);
        mesh.box(railX, 0, 0.032, 0.022, 5.92, 0.01, CYAN);
      }
      for (let row = 0; row < ROWS; row += 1) {
        const [, z] = cellCenter(lane, row);
        const indicator = row === 3 ? RED : row === 0 ? GREEN : GOLD;
        const laneTint = lane === 1 ? [0.39, 0.53, 0.66] : [0.33, 0.45, 0.55];
        const tileTint = laneTint.map((channel, i) => mix(channel, indicator.color[i], row === 0 || row === 3 ? 0.19 : 0.04));
        mesh.box(x, z, -0.069, 1.25, 1.24, 0.069, material(tileTint, 0.48, 0.51, 0, 3), 0.032);
        mesh.box(x, z, -0.018, 0.73, 0.67, 0.022, INSET);
        mesh.box(x, z + 0.49, 0, 0.47, 0.052, 0.016, indicator);
        for (const dx of [-0.48, 0.48]) mesh.box(x + dx, z - 0.49, 0, 0.12, 0.048, 0.018, STEEL);
      }
      const gateZ = SPAWN_Z;
      mesh.box(x, gateZ, -0.06, 1.31, 0.58, 0.18, FRAME);
      for (const side of [-1, 1]) {
        mesh.box(x + side * 0.48, gateZ, 0.11, 0.27, 0.42, 0.65, STEEL, 0.075);
        mesh.box(x + side * 0.48, gateZ + 0.217, 0.21, 0.068, 0.043, 0.42, RED);
      }
      mesh.box(x, gateZ, 0.61, 1.19, 0.37, 0.19, FRAME);
      mesh.box(x, gateZ + 0.19, 0.665, 0.85, 0.048, 0.06, RED);
    }
    mesh.box(0, 3.04, -0.057, 4.45, 0.58, 0.29, FRAME, 0.075);
    mesh.box(0, 3.10, 0.14, 4.11, 0.45, 0.22, STEEL);
    mesh.box(0, 3.10, 0.35, 4.08, 0.38, 0.065, GOLD);
    for (const x of [-1.62, -1.06, 1.06, 1.62]) {
      mesh.box(x, 2.85, 0.11, 0.29, 0.23, 0.25, STEEL);
      mesh.box(x, 2.80, 0.352, 0.22, 0.06, 0.02, GREEN);
    }
    mesh.box(0, 2.96, 0.05, 1.64, 0.66, 0.37, GOLD);
    mesh.box(0, 2.92, 0.115, 1.47, 0.64, 0.33, INSET);
    mesh.prism(0, 2.91, 0.43, 0.25, 0.06, 8, 0.87, GOLD);
    mesh.prism(0, 2.91, 0.49, 0.175, 0.13, 6, 0.49, GREEN);
    return mesh;
  }

  function addOpenRings(mesh, rings, surface) {
    for (let level = 1; level < rings.length; level += 1) {
      const lower = rings[level - 1];
      const upper = rings[level];
      for (let i = 0; i < lower.length; i += 1) {
        const next = (i + 1) % lower.length;
        mesh.face([lower[i], upper[i], upper[next], lower[next]], surface);
      }
    }
  }

  function addFanCap(mesh, ring, center, surface, flip = false) {
    for (let i = 0; i < ring.length; i += 1) {
      const next = (i + 1) % ring.length;
      const tri = flip ? [center, ring[i], ring[next]] : [center, ring[next], ring[i]];
      mesh.face(tri, surface);
    }
  }

  function buildLavaBoard() {
    const mesh = new Mesh();
    const cliffRng = seededRandom(0x4241534c);
    // Tapered craggy basalt cliff foundation descending into the lava lake (y = -0.58..-0.10).
    const cliffLevels = [
      { y: -0.58, hw: 2.88, hd: 3.72, jag: 0.12 },
      { y: -0.40, hw: 2.74, hd: 3.58, jag: 0.09 },
      { y: -0.24, hw: 2.61, hd: 3.45, jag: 0.05 },
      { y: -0.10, hw: 2.52, hd: 3.36, jag: 0.0 },
    ];
    const cliffPerim = 28;
    const cliffRings = cliffLevels.map(({ y, hw, hd, jag }) => {
      const ring = [];
      for (let i = 0; i < cliffPerim; i += 1) {
        // Parameterize rectangle perimeter clockwise-from-above (-Z -> +X -> +Z -> -X) for outward CCW winding.
        const u = i / cliffPerim;
        let px;
        let pz;
        if (u < 0.25) {
          const t = u / 0.25;
          px = mix(-hw, hw, t);
          pz = -hd;
        } else if (u < 0.5) {
          const t = (u - 0.25) / 0.25;
          px = hw;
          pz = mix(-hd, hd, t);
        } else if (u < 0.75) {
          const t = (u - 0.5) / 0.25;
          px = mix(hw, -hw, t);
          pz = hd;
        } else {
          const t = (u - 0.75) / 0.25;
          px = -hw;
          pz = mix(hd, -hd, t);
        }
        const bump = jag > 0 ? (cliffRng() - 0.5) * 2 * jag : 0;
        const len = Math.hypot(px, pz) || 1;
        ring.push([px + (px / len) * bump, y, pz + (pz / len) * bump]);
      }
      return ring;
    });
    addOpenRings(mesh, cliffRings, BASALT);
    // Corner bastion piers anchored down into the magma moat.
    for (const sx of [-1, 1]) {
      for (const sz of [-1, 1]) {
        const bx = sx * 2.46;
        const bz = sz * 3.18;
        mesh.box(bx, bz, -0.58, 0.52, 0.54, 0.62, BASALT, 0.06);
        mesh.box(bx, bz, 0.02, 0.44, 0.46, 0.075, FORGED_IRON, 0.03);
        mesh.box(bx + sx * 0.23, bz, -0.44, 0.055, 0.14, 0.34, MAGMA_VEIN, 0.01);
        mesh.box(bx, bz + sz * 0.24, -0.44, 0.14, 0.055, 0.34, MAGMA_VEIN, 0.01);
      }
    }
    // Outer fortress bezel with subtle magma vein inlay.
    mesh.box(0, 0, -0.32, 5.04, 6.72, 0.19, OBSIDIAN, 0.09);
    mesh.box(0, 0, -0.17, 5.02, 6.70, 0.045, MAGMA_VEIN, 0.018);
    mesh.box(0, 0, -0.105, 4.88, 6.54, 0.052, BASALT);
    for (const side of [-1, 1]) {
      const x = side * 2.34;
      mesh.box(x, 0, -0.065, 0.21, 6.05, 0.12, FORGED_IRON);
      mesh.box(x, 0, 0.055, 0.045, 5.86, 0.022, MAGMA_VEIN);
      for (const z of [-3.03, 3.03]) mesh.box(x, z, -0.05, 0.28, 0.44, 0.16, FORGED_IRON);
    }
    for (let lane = 0; lane < LANES; lane += 1) {
      const [x] = cellCenter(lane, 0);
      for (const side of [-1, 1]) {
        const railX = x + side * 0.66;
        mesh.box(railX, 0, -0.055, 0.067, 6.05, 0.087, FORGED_IRON);
        mesh.box(railX, 0, 0.032, 0.020, 5.92, 0.010, GOLD);
      }
      for (let row = 0; row < ROWS; row += 1) {
        const [, z] = cellCenter(lane, row);
        const indicator = row === 3 ? RED : row === 0 ? GREEN : GOLD;
        // Cool-charcoal basalt keeps red enemies, defenders, and Strike highlights high-contrast.
        const laneTint = lane === 1 ? [0.27, 0.29, 0.34] : [0.22, 0.23, 0.28];
        const tileTint = laneTint.map((channel, i) => mix(channel, indicator.color[i], row === 0 || row === 3 ? 0.16 : 0.04));
        mesh.box(x, z, -0.069, 1.25, 1.24, 0.069, material(tileTint, 0.26, 0.68, 0, 0), 0.032);
        mesh.box(x, z, -0.018, 0.73, 0.67, 0.022, OBSIDIAN);
        mesh.box(x, z + 0.49, 0, 0.47, 0.052, 0.016, indicator);
        for (const dx of [-0.48, 0.48]) mesh.box(x + dx, z - 0.49, 0, 0.12, 0.048, 0.018, FORGED_IRON);
      }
      const gateZ = SPAWN_Z;
      mesh.box(x, gateZ, -0.06, 1.31, 0.58, 0.18, BASALT);
      for (const side of [-1, 1]) {
        mesh.box(x + side * 0.48, gateZ, 0.11, 0.27, 0.42, 0.65, FORGED_IRON, 0.075);
        mesh.box(x + side * 0.48, gateZ + 0.217, 0.21, 0.068, 0.043, 0.42, RED);
      }
      mesh.box(x, gateZ, 0.61, 1.19, 0.37, 0.19, BASALT);
      mesh.box(x, gateZ + 0.19, 0.665, 0.85, 0.048, 0.06, RED);
    }
    // Preserve exact INTI BRANKAS crystal shelf & central shrine coordinates.
    mesh.box(0, 3.04, -0.057, 4.45, 0.58, 0.29, BASALT, 0.075);
    mesh.box(0, 3.10, 0.14, 4.11, 0.45, 0.22, FORGED_IRON);
    mesh.box(0, 3.10, 0.35, 4.08, 0.38, 0.065, GOLD);
    for (const x of [-1.62, -1.06, 1.06, 1.62]) {
      mesh.box(x, 2.85, 0.11, 0.29, 0.23, 0.25, FORGED_IRON);
      mesh.box(x, 2.80, 0.352, 0.22, 0.06, 0.02, GREEN);
    }
    mesh.box(0, 2.96, 0.05, 1.64, 0.66, 0.37, GOLD);
    mesh.box(0, 2.92, 0.115, 1.47, 0.64, 0.33, OBSIDIAN);
    mesh.prism(0, 2.91, 0.43, 0.25, 0.06, 8, 0.87, GOLD);
    mesh.prism(0, 2.91, 0.49, 0.175, 0.13, 6, 0.49, GREEN);
    return mesh;
  }

  function addVolcanicPeak(mesh, cx, cz, baseY, peakY, baseR, sides, levels, seed, surface, opts = {}) {
    const { aspectX = 1, aspectZ = 1, leanX = 0, leanZ = 0, slopeExp = 0.86 } = opts;
    const rng = seededRandom(seed);
    const angularJitter = Array.from({ length: sides }, (_, i) => {
      const a = (i + 0.5) * TAU / sides;
      return 1
        + Math.sin(a * 3 + seed * 0.01) * 0.11
        + Math.cos(a * 2 - seed * 0.02) * 0.08
        + (rng() - 0.5) * 0.16;
    });
    const rings = [];
    for (let lv = 0; lv < levels; lv += 1) {
      const t = lv / (levels - 1);
      const y = mix(baseY, peakY, t ** 1.08);
      const rBase = mix(baseR, baseR * 0.18, t ** slopeExp);
      const ox = cx + leanX * t;
      const oz = cz + leanZ * t;
      rings.push(Array.from({ length: sides }, (_, i) => {
        const a = (i + 0.5) * TAU / sides;
        const ridge = 1 + (1 - t * 0.35) * (angularJitter[i] - 1) + (rng() - 0.5) * 0.06;
        const r = Math.max(0.18, rBase * ridge);
        const yOff = lv === 0 ? 0 : (rng() - 0.5) * 0.10 * t;
        return [ox + Math.cos(a) * r * aspectX, y + yOff, oz + Math.sin(a) * r * aspectZ];
      }));
    }
    addOpenRings(mesh, rings, surface);
    addFanCap(mesh, rings[rings.length - 1], [cx + leanX, peakY + 0.04, cz + leanZ], surface, false);
    addFanCap(mesh, rings[0], [cx, baseY, cz], surface, true);
  }

  const VOLCANO_CENTER = Object.freeze({ x: -0.35, z: -13.7, baseY: -0.45, rimY: 1.94, baseR: 5.50, rimR: 1.48 });

  function buildLavaVolcano() {
    const rockMesh = new Mesh();
    const lavaMesh = new Mesh();
    const rng = seededRandom(0x564f4c43);
    const { x: cx, z: cz, baseY, rimY, baseR, rimR } = VOLCANO_CENTER;
    const sides = 24;
    const streamAngles = [Math.PI * 0.33, Math.PI * 0.48, Math.PI * 0.67];
    const angleDiff = (a, b) => Math.abs(Math.atan2(Math.sin(a - b), Math.cos(a - b)));
    const ridgeFactor = Array.from({ length: sides }, (_, i) => {
      const a = (i + 0.5) * TAU / sides;
      return 1
        + Math.cos(a - 0.45) * 0.11
        + Math.sin(a * 3 + 0.7) * 0.095
        + Math.cos(a * 5 - 1.1) * 0.075
        + (rng() - 0.5) * 0.08;
    });
    const notchDepth = (a) => streamAngles.reduce(
      (maxD, sa) => Math.max(maxD, Math.exp(-((angleDiff(a, sa) / 0.19) ** 2)) * 0.24),
      0
    );
    const rimTilt = (ang) => 0.22 * Math.cos(ang + 0.65) + 0.13 * Math.sin(ang * 2 - 0.35);
    const slopeRadius = (t, ang) => {
      const idx = ((ang / TAU) * sides - 0.5 + sides) % sides;
      const i0 = Math.floor(idx) % sides;
      const i1 = (i0 + 1) % sides;
      const frac = idx - Math.floor(idx);
      const rf = mix(ridgeFactor[i0], ridgeFactor[i1], frac);
      const baseCurve = mix(baseR, rimR, t ** 0.72);
      return baseCurve * mix(rf, 1 + (rf - 1) * 0.68, t);
    };
    const slopeHeight = (t, ang) => mix(baseY, rimY, t ** 1.12) + rimTilt(ang) * (t ** 1.6) - notchDepth(ang) * (t ** 2.2);

    // Outer cone profile (6 rings: base -> lip) + inner concave caldera (2 rings descending inward).
    const profile = [
      { t: 0.00, inner: false },
      { t: 0.18, inner: false },
      { t: 0.38, inner: false },
      { t: 0.60, inner: false },
      { t: 0.82, inner: false },
      { t: 1.00, inner: false },
      { t: 0.00, inner: true, r: 1.12, y: 1.64 },
      { t: 1.00, inner: true, r: 0.84, y: 1.36 },
    ];
    const coneRings = profile.map((step) => Array.from({ length: sides }, (_, i) => {
      const a = (i + 0.5) * TAU / sides;
      if (step.inner) {
        const j = 1 + (ridgeFactor[i] - 1) * 0.55;
        return [cx + Math.cos(a) * step.r * j, step.y + rimTilt(a) * 0.25 - notchDepth(a) * 0.22, cz + Math.sin(a) * step.r * j];
      }
      const r = slopeRadius(step.t, a);
      const y = slopeHeight(step.t, a) + (step.t > 0 && step.t < 1 ? (rng() - 0.5) * 0.08 : 0);
      return [cx + Math.cos(a) * r, y, cz + Math.sin(a) * r];
    }));
    addOpenRings(rockMesh, coneRings, VOLCANO_ROCK);

    // Asymmetric flanking volcanic ridges & outcrops (strictly behind z = -7.5 and inside z > -22).
    addVolcanicPeak(rockMesh, -5.6, -14.6, -0.45, 1.66, 3.55, 14, 5, 0x52494431, VOLCANO_ASH, { aspectX: 1.22, aspectZ: 0.90, leanX: 0.55, leanZ: 0.18, slopeExp: 0.78 });
    addVolcanicPeak(rockMesh, -4.3, -10.4, -0.45, 0.78, 2.05, 12, 4, 0x464f4f31, VOLCANO_ROCK, { aspectX: 1.16, aspectZ: 0.84, leanX: -0.25, leanZ: 0.08, slopeExp: 0.84 });
    addVolcanicPeak(rockMesh, 6.9, -12.6, -0.45, 1.08, 4.55, 14, 5, 0x52494432, VOLCANO_ASH, { aspectX: 1.36, aspectZ: 0.86, leanX: -0.45, leanZ: -0.14, slopeExp: 0.96 });
    addVolcanicPeak(rockMesh, 3.6, -9.6, -0.45, 0.52, 1.75, 12, 4, 0x464f4f32, VOLCANO_ROCK, { aspectX: 1.24, aspectZ: 0.80, leanX: 0.18, leanZ: 0.05, slopeExp: 0.92 });
    addVolcanicPeak(rockMesh, 9.8, -14.2, -0.45, 0.76, 3.10, 12, 4, 0x52494433, VOLCANO_ASH, { aspectX: 1.32, aspectZ: 0.84, leanX: -0.22, leanZ: 0.0, slopeExp: 0.94 });

    // Concave glowing caldera lava pool (facing +Y).
    const poolY = 1.42;
    const poolR = 0.96;
    const poolSides = 16;
    const poolSurf = effectSurface([1.0, 0.62, 0.18], 0.92, -7);
    const poolCenter = [cx, poolY, cz];
    for (let i = 0; i < poolSides; i += 1) {
      const a0 = i * TAU / poolSides;
      const a1 = (i + 1) * TAU / poolSides;
      const p1 = [cx + Math.cos(a1) * poolR, poolY, cz + Math.sin(a1) * poolR];
      const p2 = [cx + Math.cos(a0) * poolR, poolY, cz + Math.sin(a0) * poolR];
      lavaMesh.face(
        [poolCenter, p1, p2],
        poolSurf,
        [
          [0.5, 0.5],
          [0.5 + 0.48 * Math.cos(a1), 0.5 + 0.48 * Math.sin(a1)],
          [0.5 + 0.48 * Math.cos(a0), 0.5 + 0.48 * Math.sin(a0)],
        ]
      );
    }

    // 3 downward meandering lava streams (vUv.y = 0 at rim lip -> 1 at lava lake base).
    const streamSurf = effectSurface([1.0, 0.45, 0.08], 1.0, -7);
    const streamSways = [-0.09, 0.06, 0.08];
    const streamWidths = [[0.17, 0.44], [0.21, 0.48], [0.15, 0.36]];
    const steps = 10;
    streamAngles.forEach((baseAngle, idx) => {
      const sway = streamSways[idx];
      const [hwTop, hwBot] = streamWidths[idx];
      const pts = [];
      for (let s = 0; s <= steps; s += 1) {
        const u = s / steps; // 0 = caldera lip (high y), 1 = lava lake (low y)
        const t = 1 - u;     // cone param: 1 = rim, 0 = base
        const ang = baseAngle + Math.sin(u * Math.PI * 1.35) * sway;
        const r = slopeRadius(t, ang) + 0.105 + 0.04 * (1 - Math.abs(u - 0.5) * 2);
        const y = Math.max(-0.37, slopeHeight(t, ang) + 0.07);
        const hw = mix(hwTop, hwBot, u ** 1.15);
        const right = [Math.sin(ang), 0, -Math.cos(ang)];
        const center = [cx + Math.cos(ang) * r, y, cz + Math.sin(ang) * r];
        pts.push({
          left: vec3.sub(center, vec3.scale(right, hw)),
          right: vec3.add(center, vec3.scale(right, hw)),
          u,
        });
      }
      for (let s = 0; s < steps; s += 1) {
        const top = pts[s];
        const bot = pts[s + 1];
        lavaMesh.face(
          [top.left, bot.left, bot.right, top.right],
          streamSurf,
          [[0, top.u], [0, bot.u], [1, bot.u], [1, top.u]]
        );
      }
    });

    return { rockMesh, lavaMesh };
  }

  function buildLavaRock(seed, rx = 0.62, ry = 0.55, rz = 0.58) {
    const mesh = new Mesh();
    const rng = seededRandom(seed);
    const sides = 8;
    const baseOffsets = Array.from({ length: sides }, () => 0.78 + rng() * 0.42);
    const profile = [
      { y: -0.26 * ry, s: 0.46 },
      { y: -0.04 * ry, s: 1.00 },
      { y: 0.18 * ry, s: 0.86 },
      { y: 0.34 * ry, s: 0.52 },
    ];
    const rings = profile.map((lv, li) => Array.from({ length: sides }, (_, i) => {
      const a = (i + 0.5) * TAU / sides;
      const radial = lv.s * baseOffsets[i] * (0.90 + rng() * 0.20);
      const yJit = li === 0 || li === profile.length - 1 ? (rng() - 0.5) * 0.04 * ry : (rng() - 0.5) * 0.06 * ry;
      return [Math.cos(a) * rx * radial, lv.y + yJit, Math.sin(a) * rz * radial];
    }));
    addOpenRings(mesh, rings, ROCK_CRUST);
    addFanCap(mesh, rings[rings.length - 1], [0, 0.36 * ry, 0], ROCK_CRUST, false);
    addFanCap(mesh, rings[0], [0, -0.28 * ry, 0], ROCK_CRUST, true);
    return mesh;
  }

  // 16 deterministic floating volcanic rocks outside the 3x4 click area and Vault sightline.
  const LAVA_ROCK_LAYOUT = Object.freeze([
    // 6 left flank rocks
    Object.freeze({ x: -3.55, y: -0.28, z: -3.55, scale: 0.62, variant: 0, phase: 0.2, bobCycles: 20, driftCycles: 10, yawCycles: 6, ampY: 0.045, ampDrift: 0.045, yawAmp: 0.20 }),
    Object.freeze({ x: -4.45, y: -0.25, z: -2.10, scale: 0.74, variant: 1, phase: 1.1, bobCycles: 18, driftCycles: 12, yawCycles: 8, ampY: 0.052, ampDrift: 0.055, yawAmp: 0.16 }),
    Object.freeze({ x: -3.60, y: -0.30, z: -0.55, scale: 0.44, variant: 2, phase: 2.3, bobCycles: 26, driftCycles: 14, yawCycles: 10, ampY: 0.038, ampDrift: 0.040, yawAmp: 0.26 }),
    Object.freeze({ x: -5.15, y: -0.24, z: 0.45, scale: 0.68, variant: 0, phase: 3.4, bobCycles: 22, driftCycles: 10, yawCycles: 6, ampY: 0.050, ampDrift: 0.060, yawAmp: 0.18 }),
    Object.freeze({ x: -3.75, y: -0.29, z: 1.65, scale: 0.48, variant: 1, phase: 4.5, bobCycles: 24, driftCycles: 12, yawCycles: 8, ampY: 0.042, ampDrift: 0.038, yawAmp: 0.22 }),
    Object.freeze({ x: -5.45, y: -0.27, z: -4.05, scale: 0.56, variant: 2, phase: 5.2, bobCycles: 30, driftCycles: 14, yawCycles: 6, ampY: 0.046, ampDrift: 0.052, yawAmp: 0.24 }),
    // 6 right flank rocks
    Object.freeze({ x: 3.60, y: -0.27, z: -3.40, scale: 0.64, variant: 1, phase: 0.8, bobCycles: 22, driftCycles: 12, yawCycles: 8, ampY: 0.048, ampDrift: 0.045, yawAmp: 0.18 }),
    Object.freeze({ x: 4.55, y: -0.24, z: -1.85, scale: 0.72, variant: 2, phase: 1.9, bobCycles: 18, driftCycles: 10, yawCycles: 6, ampY: 0.054, ampDrift: 0.058, yawAmp: 0.15 }),
    Object.freeze({ x: 3.55, y: -0.30, z: -0.25, scale: 0.42, variant: 0, phase: 2.9, bobCycles: 28, driftCycles: 14, yawCycles: 10, ampY: 0.036, ampDrift: 0.036, yawAmp: 0.28 }),
    Object.freeze({ x: 5.20, y: -0.25, z: 0.75, scale: 0.66, variant: 1, phase: 3.9, bobCycles: 20, driftCycles: 12, yawCycles: 6, ampY: 0.049, ampDrift: 0.055, yawAmp: 0.19 }),
    Object.freeze({ x: 3.80, y: -0.29, z: 1.80, scale: 0.46, variant: 2, phase: 4.8, bobCycles: 26, driftCycles: 10, yawCycles: 8, ampY: 0.040, ampDrift: 0.040, yawAmp: 0.24 }),
    Object.freeze({ x: 5.45, y: -0.26, z: -4.15, scale: 0.58, variant: 0, phase: 5.7, bobCycles: 24, driftCycles: 14, yawCycles: 10, ampY: 0.044, ampDrift: 0.050, yawAmp: 0.21 }),
    // 4 rear moat rocks
    Object.freeze({ x: -3.10, y: -0.25, z: -5.35, scale: 0.72, variant: 2, phase: 0.5, bobCycles: 18, driftCycles: 10, yawCycles: 6, ampY: 0.052, ampDrift: 0.048, yawAmp: 0.16 }),
    Object.freeze({ x: -1.15, y: -0.28, z: -5.85, scale: 0.52, variant: 0, phase: 2.1, bobCycles: 24, driftCycles: 12, yawCycles: 8, ampY: 0.042, ampDrift: 0.044, yawAmp: 0.22 }),
    Object.freeze({ x: 1.25, y: -0.27, z: -5.70, scale: 0.55, variant: 1, phase: 3.7, bobCycles: 22, driftCycles: 14, yawCycles: 10, ampY: 0.046, ampDrift: 0.046, yawAmp: 0.20 }),
    Object.freeze({ x: 3.20, y: -0.24, z: -5.20, scale: 0.76, variant: 0, phase: 5.0, bobCycles: 20, driftCycles: 10, yawCycles: 6, ampY: 0.055, ampDrift: 0.054, yawAmp: 0.14 }),
  ]);

  function buildOceanBoard() {
    const mesh = new Mesh();
    // Solid submerged caisson sealing tightly over the ocean water hole skirt (|x| <= 2.48, |z| <= 3.32).
    mesh.box(0, 0, -0.82, 5.20, 6.88, 0.65, NAVY_HULL, 0.06);
    for (const sx of [-1, 1]) {
      // Twin longitudinal submerged pontoon beams stabilizing the offshore platform.
      mesh.box(sx * 2.36, 0, -0.62, 0.42, 6.46, 0.28, NAVY_HULL, 0.05);
      // Mid-side stabilizer pilings with aged-bronze waterline collars.
      for (const sz of [-1.12, 1.12]) {
        mesh.prism(sx * 2.52, sz, -0.80, 0.22, 0.74, 8, 0.96, NAVY_HULL);
        mesh.prism(sx * 2.52, sz, -0.36, 0.245, 0.18, 8, 1.0, BRONZE_DARK);
        mesh.prism(sx * 2.52, sz, -0.06, 0.19, 0.05, 8, 0.88, BRASS);
      }
      // Corner octagonal pontoon pilings descending beneath the water surface.
      for (const sz of [-1, 1]) {
        const px = sx * 2.46;
        const pz = sz * 3.18;
        mesh.prism(px, pz, -0.82, 0.30, 0.86, 8, 0.96, NAVY_HULL);
        mesh.prism(px, pz, -0.36, 0.325, 0.18, 8, 1.0, BRONZE_DARK);
        mesh.prism(px, pz, 0.04, 0.24, 0.07, 8, 0.86, BRASS);
      }
    }
    // Outer bezel & brass trim matching exact buildBoard() footprint (5.04 x 6.72).
    mesh.box(0, 0, -0.32, 5.04, 6.72, 0.19, NAVY_HULL, 0.09);
    mesh.box(0, 0, -0.17, 4.98, 6.65, 0.065, BRASS, 0.028);
    mesh.box(0, 0, -0.105, 4.88, 6.54, 0.052, SEA_STONE);
    for (const side of [-1, 1]) {
      const x = side * 2.34;
      mesh.box(x, 0, -0.065, 0.21, 6.05, 0.12, DECK_STEEL);
      mesh.box(x, 0, 0.055, 0.055, 5.86, 0.022, BRASS);
      for (const z of [-3.03, 3.03]) mesh.box(x, z, -0.05, 0.28, 0.44, 0.16, BRASS);
    }
    for (let lane = 0; lane < LANES; lane += 1) {
      const [x] = cellCenter(lane, 0);
      for (const side of [-1, 1]) {
        const railX = x + side * 0.66;
        mesh.box(railX, 0, -0.055, 0.067, 6.05, 0.087, DECK_STEEL);
        mesh.box(railX, 0, 0.032, 0.022, 5.92, 0.010, BRASS);
      }
      for (let row = 0; row < ROWS; row += 1) {
        const [, z] = cellCenter(lane, row);
        const indicator = row === 3 ? RED : row === 0 ? GREEN : GOLD;
        // Dark-warm non-slip maritime deck keeps blue defenders, red enemies, Railgun beams, and badges high-contrast.
        const laneTint = lane === 1 ? [0.27, 0.30, 0.35] : [0.22, 0.25, 0.30];
        const tileTint = laneTint.map((channel, i) => mix(channel, indicator.color[i], row === 0 || row === 3 ? 0.16 : 0.04));
        mesh.box(x, z, -0.069, 1.25, 1.24, 0.069, material(tileTint, 0.34, 0.62, 0, 0), 0.032);
        mesh.box(x, z, -0.018, 0.73, 0.67, 0.022, SEA_STONE);
        mesh.box(x, z + 0.49, 0, 0.47, 0.052, 0.016, indicator);
        for (const dx of [-0.48, 0.48]) mesh.box(x + dx, z - 0.49, 0, 0.12, 0.048, 0.018, BRASS);
      }
      const gateZ = SPAWN_Z;
      mesh.box(x, gateZ, -0.06, 1.31, 0.58, 0.18, NAVY_HULL);
      for (const side of [-1, 1]) {
        mesh.box(x + side * 0.48, gateZ, 0.11, 0.27, 0.42, 0.65, DECK_STEEL, 0.075);
        mesh.box(x + side * 0.48, gateZ + 0.217, 0.21, 0.068, 0.043, 0.42, RED);
      }
      mesh.box(x, gateZ, 0.61, 1.19, 0.37, 0.19, NAVY_HULL);
      mesh.box(x, gateZ + 0.19, 0.665, 0.85, 0.048, 0.06, RED);
    }
    // Preserve exact INTI BRANKAS crystal shelf & central shrine coordinates.
    mesh.box(0, 3.04, -0.057, 4.45, 0.58, 0.29, NAVY_HULL, 0.075);
    mesh.box(0, 3.10, 0.14, 4.11, 0.45, 0.22, DECK_STEEL);
    mesh.box(0, 3.10, 0.35, 4.08, 0.38, 0.065, BRASS);
    for (const x of [-1.62, -1.06, 1.06, 1.62]) {
      mesh.box(x, 2.85, 0.11, 0.29, 0.23, 0.25, DECK_STEEL);
      mesh.box(x, 2.80, 0.352, 0.22, 0.06, 0.02, GREEN);
    }
    mesh.box(0, 2.96, 0.05, 1.64, 0.66, 0.37, BRASS);
    mesh.box(0, 2.92, 0.115, 1.47, 0.64, 0.33, SEA_STONE);
    mesh.prism(0, 2.91, 0.43, 0.25, 0.06, 8, 0.87, BRASS);
    mesh.prism(0, 2.91, 0.49, 0.175, 0.13, 6, 0.49, GREEN);
    return mesh;
  }

  function oceanGridAxis(count, minVal, maxVal, focusMin, focusMax) {
    // Non-uniform spacing: dense near arena & dragon path, stretched smoothly to sky walls.
    const vals = [];
    for (let i = 0; i <= count; i += 1) {
      const u = i / count;
      const linear = mix(minVal, maxVal, u);
      const center = (focusMin + focusMax) * 0.5;
      const s = u * 2 - 1;
      const warped = s < 0
        ? mix(center, minVal, (-s) ** 1.72)
        : mix(center, maxVal, s ** 1.72);
      vals.push(mix(linear, warped, 0.55));
    }
    return vals;
  }

  function buildOceanWater() {
    const mesh = new Mesh();
    const xs = oceanGridAxis(68, -32, 32, -8.5, 8.5);
    const zs = oceanGridAxis(64, -22, 26, -12.0, 5.5);
    const surf = effectSurface([1, 1, 1], 1, -8);
    for (let iz = 0; iz < zs.length - 1; iz += 1) {
      const z0 = zs[iz];
      const z1 = zs[iz + 1];
      const cz = (z0 + z1) * 0.5;
      for (let ix = 0; ix < xs.length - 1; ix += 1) {
        const x0 = xs[ix];
        const x1 = xs[ix + 1];
        const cx = (x0 + x1) * 0.5;
        // Cut hole strictly inside the opaque caisson hull (2.60 x 3.44 half-extents: 2.60, 3.44)
        // where waveMask is identically 0 so no gap or deck poke-through can ever occur.
        if (Math.abs(cx) < 2.02 && Math.abs(cz) < 2.82) continue;
        mesh.face(
          [[x0, OCEAN_WATER_Y, z0], [x0, OCEAN_WATER_Y, z1], [x1, OCEAN_WATER_Y, z1], [x1, OCEAN_WATER_Y, z0]],
          surf,
          [[0, 1], [0, 1], [0, 1], [0, 1]]
        );
      }
    }
    return mesh;
  }

  function buildSeaDragon() {
    // Facing local -Z; pitched & yawed smoothly along breach/dive curve via uPitch + uRotation.
    // All wedge footprints are ordered clockwise in (x, z) from +Y (-Z -> +X -> +Z -> -X) for outward CCW winding.
    const head = new Mesh();
    head.box(0, 0.04, -0.02, 0.44, 0.48, 0.30, DRAGON_SCALE, 0.08);
    head.wedge(0, -0.01, -0.26, [[-0.11, -0.34], [0.11, -0.34], [0.20, 0.24], [-0.20, 0.24]], 0.20, 0.72, DRAGON_SCALE);
    head.wedge(0, -0.11, -0.24, [[-0.09, -0.30], [0.09, -0.30], [0.17, 0.22], [-0.17, 0.22]], 0.11, 0.86, DRAGON_BELLY);
    // Dorsal crest fin & brow ridges
    head.wedge(0, 0.24, 0.02, [[-0.045, -0.18], [0.045, -0.18], [0.032, 0.26], [-0.032, 0.26]], 0.28, 0.35, DRAGON_FIN);
    for (const sx of [-1, 1]) {
      // Swept-back golden-ivory horns
      head.tube([sx * 0.16, 0.23, 0.02], [sx * 0.34, 0.48, 0.42], 0.072, 6, 0.20, DRAGON_HORN);
      // Cheek barbels
      head.tube([sx * 0.17, -0.03, -0.22], [sx * 0.36, -0.14, 0.06], 0.036, 5, 0.28, DRAGON_HORN);
      // Glowing amber-gold eyes
      head.box(sx * 0.205, -0.16, 0.13, 0.065, 0.10, 0.075, DRAGON_EYE, 0.015);
    }

    const radii = [0.29, 0.32, 0.29, 0.24, 0.19, 0.14];
    const segLen = 0.56;
    const segments = radii.map((r, idx) => {
      const mesh = new Mesh();
      const rBack = idx < radii.length - 1 ? radii[idx + 1] * 1.03 : 0.115;
      mesh.tube([0, 0, -segLen * 0.5], [0, 0, segLen * 0.5], r, 8, rBack / r, DRAGON_SCALE);
      // Seafoam belly ridge
      mesh.box(0, 0, -r * 0.88, r * 1.02, segLen * 0.86, r * 0.34, DRAGON_BELLY, 0.04);
      // Swept dorsal fin along spine
      const finH = (idx <= 2 ? 0.34 : 0.26) * (0.85 + (idx === 1 ? 0.22 : 0));
      mesh.wedge(0, r * 0.72, 0,
        [[-0.045, -segLen * 0.38], [0.045, -segLen * 0.38], [0.032, segLen * 0.42], [-0.032, segLen * 0.42]],
        finH, 0.30, DRAGON_FIN);
      if (idx === 1 || idx === 2) {
        mesh.prism(0, 0, r * 0.65, 0.08, 0.10, 6, 0.5, DRAGON_HORN);
      }
      // Pectoral & pelvic hydrodynamic side fins (clockwise from +Y)
      if (idx === 1 || idx === 3) {
        const span = idx === 1 ? 0.56 : 0.38;
        const finW = idx === 1 ? 0.22 : 0.16;
        for (const sx of [-1, 1]) {
          const pts = sx === 1
            ? [[0, -finW * 0.5], [span, finW * 0.9], [span * 0.62, finW * 1.35], [0, finW * 0.7]]
            : [[0, -finW * 0.5], [0, finW * 0.7], [-span * 0.62, finW * 1.35], [-span, finW * 0.9]];
          mesh.wedge(sx * r * 0.75, -0.04, 0, pts, 0.065, 0.72, DRAGON_FIN);
        }
      }
      return mesh;
    });

    const tail = new Mesh();
    tail.tube([0, 0, -0.26], [0, 0, 0.34], 0.125, 6, 0.32, DRAGON_SCALE);
    // Tall crescent vertical tail fluke (both upper & lower use positive upward ring order for CCW outward normals)
    tail.wedge(0, 0.02, 0.36, [[-0.042, -0.18], [0.042, -0.18], [0.030, 0.32], [-0.030, 0.32]], 0.48, 0.28, DRAGON_FIN);
    const flukeFoot = [[-0.042, -0.18], [0.042, -0.18], [0.030, 0.32], [-0.030, 0.32]];
    const flukeRing = (y, scale) => flukeFoot.map(([dx, dz]) => [dx * scale, y, 0.36 + dz * scale]);
    tail.rings([flukeRing(-0.36, 0.28), flukeRing(-0.02, 1.0)], DRAGON_FIN, true);
    tail.tube([0, 0, 0.16], [0, 0, 0.62], 0.048, 5, 0.24, DRAGON_HORN);
    return { head, segments, tail };
  }

  function buildSplashRing() {
    // 24-segment circular disk facing +Y (CCW outward) for procedural seafoam ripple shader (mode -9).
    const mesh = new Mesh();
    const sides = 24;
    const radius = 1.38;
    const surf = effectSurface([0.92, 0.98, 1.0], 1.0, -9);
    const center = [0, 0, 0];
    for (let i = 0; i < sides; i += 1) {
      const a0 = i * TAU / sides;
      const a1 = (i + 1) * TAU / sides;
      const p1 = [Math.cos(a1) * radius, 0, Math.sin(a1) * radius];
      const p0 = [Math.cos(a0) * radius, 0, Math.sin(a0) * radius];
      mesh.face([center, p1, p0], surf, [[0, 0], [Math.cos(a1), Math.sin(a1)], [Math.cos(a0), Math.sin(a0)]]);
    }
    return mesh;
  }

  const DRAGON_CYCLES = 6;
  function seaDragonState(cycle = 0) {
    const wrapped = ((Number(cycle) || 0) % 1 + 1) % 1;
    // Offset +0.41 sub-cycles so cycle=0 shows a full diagonal breach pose immediately and wraps cleanly.
    const raw = (wrapped * DRAGON_CYCLES + 0.41) % DRAGON_CYCLES;
    const idx = Math.floor(raw) % DRAGON_CYCLES;
    const localT = raw - Math.floor(raw);
    const side = idx % 2 === 0 ? -1 : 1;
    // Diagonal (~60 deg) three-quarter arc strictly outside 3x4 click grid & INTI BRANKAS, inside z=-22, unclipped on mobile 360px POV.
    const p0x = side * 5.75;
    const p0z = -8.85;
    const p1x = side * 2.95;
    const p1z = -7.25;
    const sample = (u) => {
      const x = mix(p0x, p1x, u) + Math.sin(u * TAU) * 0.14 * side;
      const z = mix(p0z, p1z, u) - Math.sin(u * TAU) * 0.22;
      const y = (u >= 0 && u <= 1) ? -1.65 + 3.15 * Math.sin(u * Math.PI) : -1.65;
      return [x, y, z];
    };
    const poseAt = (u) => {
      const pos = sample(u);
      const prev = sample(u - 0.015);
      const next = sample(u + 0.015);
      const dir = vec3.normalize(vec3.sub(next, prev));
      const pitch = Math.asin(clamp(dir[1], -0.98, 0.98));
      const yaw = Math.atan2(-dir[0], -dir[2]);
      return { x: pos[0], y: pos[1], z: pos[2], yaw, pitch, u };
    };
    const s = (localT - 0.04) / 0.52;
    const parts = [];
    for (let k = 0; k < 8; k += 1) {
      const u = s - k * 0.068;
      const p = poseAt(u);
      const visible = u > 0.02 && u < 0.98 && p.y > -1.25;
      parts.push({ ...p, index: k, scale: 1.0, visible });
    }
    const uEmerge = 0.130;
    const uDive = 0.870;
    const breachPos = sample(uEmerge);
    const divePos = sample(uDive);
    const breachIn = smoothstepJs(0.08, 0.18, s);
    const breachOut = 1 - smoothstepJs(0.56, 0.88, s);
    const breachAlpha = breachIn * breachOut;
    const diveIn = smoothstepJs(0.76, 0.88, s);
    const diveOut = 1 - smoothstepJs(1.26, 1.56, s);
    const diveAlpha = diveIn * diveOut;
    const splashes = [];
    if (breachAlpha > 0.01) {
      const prog = clamp((s - 0.08) / 0.80);
      splashes.push({
        kind: "breach",
        x: breachPos[0],
        y: oceanWaveHeight(breachPos[0], breachPos[2], wrapped) + 0.042,
        z: breachPos[2],
        scale: 0.72 + prog * 0.78,
        yaw: idx * 1.1,
        alpha: breachAlpha,
      });
    }
    if (diveAlpha > 0.01) {
      const prog = clamp((s - 0.76) / 0.80);
      splashes.push({
        kind: "dive",
        x: divePos[0],
        y: oceanWaveHeight(divePos[0], divePos[2], wrapped) + 0.042,
        z: divePos[2],
        scale: 0.78 + prog * 0.86,
        yaw: idx * 1.1 + 1.57,
        alpha: diveAlpha,
      });
    }
    return { idx, side, localT, s, parts, splashes };
  }

  // Every model faces local -Z. Enemy instances rotate by 180 degrees toward the vault.
  const ARMOR = material([0.30, 0.38, 0.49], 0.82, 0.34);
  const DARK = material([0.16, 0.21, 0.29], 0.59, 0.47);
  const TEAL = material([0.23, 0.69, 0.55], 0.68, 0.32, 0.16);
  const BLUE = material([0.22, 0.51, 0.88], 0.77, 0.31, 0.15);
  const ICE = material([0.32, 0.94, 1], 0.41, 0.29, 1.20);
  const VIOLET = material([0.69, 0.50, 1], 0.57, 0.29, 1.25);
  const CHARGE = material([0.94, 0.88, 1], 0.50, 0.27, 1.65);
  const CRIMSON = material([0.58, 0.17, 0.23], 0.68, 0.36, 0.14);
  const ORANGE = material([1, 0.39, 0.16], 0.58, 0.35, 0.56);

  function sentinel(body, turret, radar) {
    body.prism(0, 0.07, 0.015, 0.36, 0.11, 8, 0.83, ARMOR);
    body.prism(0, 0.07, 0.12, 0.22, 0.24, 8, 0.73, TEAL);
    body.prism(0, 0.07, 0.25, 0.24, 0.045, 8, 0.97, GREEN);
    turret.box(0, 0.05, 0.35, 0.48, 0.38, 0.20, TEAL);
    for (const x of [-0.16, 0.16]) {
      turret.tube([x, 0.46, 0.09], [x, 0.46, -0.36], 0.072, 8, 0.81, ARMOR);
      turret.tube([x, 0.46, -0.32], [x, 0.46, -0.43], 0.075, 8, 0.92, GREEN);
      turret.tube([x, 0.46, -0.42], [x, 0.46, -0.437], 0.042, 8, 1, DARK);
    }
    radar.prism(0, 0, 0.53, 0.052, 0.13, 6, 0.8, STEEL);
    radar.box(0, 0, 0.65, 0.29, 0.09, 0.055, TEAL);
    radar.box(0.105, -0.015, 0.70, 0.055, 0.06, 0.028, ICE);
  }

  function barrier(body) {
    body.box(0, 0, 0.016, 1.03, 0.48, 0.12, ARMOR);
    const slope = ([x, y, z]) => [x, y, z + (y - 0.13) * 0.39];
    body.box(0, 0, 0.12, 0.94, 0.21, 0.52, BLUE, 0.06, slope);
    body.box(0, -0.123, 0.21, 0.77, 0.09, 0.32, DARK, 0.035, slope);
    for (const x of [-0.24, 0, 0.24]) {
      body.box(x, -0.18, 0.25, 0.19, 0.045, 0.24, ICE, 0.024, slope);
    }
    for (const x of [-0.43, 0.43]) body.box(x, -0.07, 0.13, 0.15, 0.34, 0.39, STEEL, 0.05, slope);
  }

  function aegis(body, turret) {
    body.box(0, 0.05, 0.015, 0.77, 0.67, 0.19, ARMOR);
    body.box(0, 0.08, 0.18, 0.65, 0.47, 0.42, TEAL, 0.10);
    body.tube([0, 0.38, -0.12], [0, 0.38, -0.32], 0.36, 6, 0.95, ARMOR);
    body.tube([0, 0.38, -0.32], [0, 0.38, -0.39], 0.31, 6, 0.95, ICE);
    body.tube([0, 0.38, -0.39], [0, 0.38, -0.422], 0.24, 6, 0.85, BLUE);
    body.tube([0, 0.38, -0.422], [0, 0.38, -0.44], 0.092, 6, 0.82, ICE);
    turret.prism(0, 0.09, 0.58, 0.18, 0.15, 8, 0.84, ARMOR);
    turret.tube([0, 0.68, 0.05], [0, 0.68, -0.40], 0.076, 8, 0.80, STEEL);
    turret.tube([0, 0.68, -0.38], [0, 0.68, -0.45], 0.088, 8, 0.76, ICE);
    turret.tube([0, 0.68, -0.44], [0, 0.68, -0.458], 0.048, 8, 1, DARK);
  }

  function railgun(body, turret) {
    body.box(0, 0.065, 0.016, 0.85, 0.73, 0.16, DARK);
    body.box(0, 0.06, 0.16, 0.72, 0.56, 0.13, ARMOR);
    body.prism(0, 0.08, 0.27, 0.24, 0.17, 8, 0.79, ARMOR);
    turret.box(0, 0.22, 0.41, 0.53, 0.38, 0.25, ARMOR);
    for (const side of [-1, 1]) {
      const x = side * 0.16;
      turret.box(x, -0.10, 0.46, 0.18, 0.92, 0.17, STEEL, 0.03);
      turret.box(x - side * 0.06, -0.14, 0.59, 0.055, 0.79, 0.051, CHARGE);
      turret.box(x + side * 0.075, -0.15, 0.495, 0.043, 0.73, 0.056, VIOLET);
      turret.box(x, -0.53, 0.46, 0.18, 0.11, 0.19, ARMOR);
      turret.box(x, 0.27, 0.65, 0.12, 0.20, 0.045, VIOLET);
    }
  }

  function intruder(body) {
    body.wedge(0, 0.19, 0, [[0, -0.54], [0.30, 0.15], [0, 0.30], [-0.30, 0.15]], 0.20, 0.63, CRIMSON);
    body.wedge(0, 0.33, 0.02, [[0, -0.27], [0.13, 0.08], [0, 0.17], [-0.13, 0.08]], 0.17, 0.37, ARMOR);
    body.tube([0, 0.32, -0.14], [0, 0.30, -0.42], 0.064, 6, 0.64, RED);
    const wing = [[-0.15, -0.29], [0.24, 0.24], [-0.04, 0.26], [-0.22, 0.06]];
    for (const side of [-1, 1]) {
      const points = side === 1 ? wing : wing.map(([x, z]) => [-x, z]).reverse();
      body.wedge(side * 0.25, 0.21, 0.04, points, 0.085, 0.9, ARMOR);
      body.tube([side * 0.29, 0.24, 0.02], [side * 0.37, 0.25, 0.29], 0.052, 6, 0.72, ORANGE);
    }
  }

  function breaker(body) {
    for (const side of [-1, 1]) {
      const x = side * 0.36;
      body.box(x, 0, 0.02, 0.26, 0.86, 0.26, DARK, 0.075);
      for (const z of [-0.27, 0, 0.27]) {
        body.box(x, z, 0.22, 0.27, 0.17, 0.12, CRIMSON);
        body.tube([x, 0.13, z], [x + side * 0.143, 0.13, z], 0.062, 8, 0.87, ARMOR);
      }
    }
    body.wedge(0, 0.15, -0.02, [[-0.28, -0.42], [0.28, -0.42], [0.38, 0.27], [-0.38, 0.27]], 0.31, 0.86, CRIMSON);
    body.box(0, 0.01, 0.41, 0.51, 0.44, 0.18, ARMOR, 0.065);
    body.tube([0, 0.48, 0.02], [0, 0.44, -0.48], 0.13, 8, 0.8, CRIMSON);
    body.tube([0, 0.44, -0.44], [0, 0.435, -0.53], 0.11, 8, 0.85, ORANGE);
    body.tube([0, 0.435, -0.52], [0, 0.435, -0.537], 0.056, 8, 0.95, DARK);
  }

  function juggernaut(body) {
    for (const side of [-1, 1]) {
      const x = side * 0.24;
      body.box(x, -0.04, 0.015, 0.32, 0.61, 0.20, DARK);
      body.box(x, 0.02, 0.17, 0.26, 0.42, 0.25, CRIMSON);
      body.box(side * 0.43, 0.01, 0.44, 0.30, 0.58, 0.35, CRIMSON, 0.085);
      body.tube([side * 0.43, 0.60, -0.19], [side * 0.43, 0.59, -0.34], 0.16, 6, 0.89, GOLD);
      body.tube([side * 0.43, 0.71, -0.11], [side * 0.57, 1.02, -0.31], 0.115, 4, 0.12, ORANGE);
    }
    body.box(0, 0.03, 0.31, 0.65, 0.59, 0.45, ARMOR, 0.105);
    body.box(0, 0, 0.71, 0.30, 0.31, 0.18, CRIMSON, 0.06);
    body.box(0, -0.16, 0.77, 0.23, 0.033, 0.048, RED);
    body.tube([0, 0.53, -0.24], [0, 0.53, -0.37], 0.20, 6, 0.9, RED);
    body.tube([0, 0.53, -0.37], [0, 0.53, -0.43], 0.125, 6, 0.76, AMBER);
  }

  const UNIT_SPECS = Object.assign(Object.create(null), {
    sentinel: { build: sentinel, hp: 2, dmg: 2, height: 0.73, muzzle: [0, 0.46, -0.44], tint: [0.37, 1, 0.69] },
    barrier: { build: barrier, hp: 5, dmg: 0, height: 0.64, tint: [0.35, 0.79, 1] },
    aegis: { build: aegis, hp: 4, dmg: 1, height: 0.76, muzzle: [0, 0.68, -0.46], tint: [0.31, 0.96, 1] },
    railgun: { build: railgun, hp: 2, dmg: 2, height: 0.70, muzzle: [0, 0.55, -0.59], tint: [0.79, 0.57, 1] },
    intruder: { build: intruder, hp: 2, dmg: 1, height: 0.50, enemy: true, tint: [1, 0.36, 0.23] },
    breaker: { build: breaker, hp: 4, dmg: 2, height: 0.59, enemy: true, tint: [1, 0.43, 0.18] },
    juggernaut: { build: juggernaut, hp: 6, dmg: 2, height: 1.02, enemy: true, tint: [1, 0.55, 0.24] },
  });

  function buildUnit(kind) {
    const body = new Mesh();
    const turret = new Mesh();
    const radar = new Mesh();
    UNIT_SPECS[kind].build(body, turret, radar);
    return { body, turret, radar };
  }

  function validCell(lane, row) {
    return Number.isInteger(lane) && lane >= 0 && lane < LANES && Number.isInteger(row) && row >= 0 && row < ROWS;
  }

  function layoutUnits(exam, meta) {
    const byCell = Array.from({ length: LANES * ROWS }, () => []);
    function add(unit, enemy, queued) {
      const lane = Number(unit.lane);
      const row = Number(unit.row);
      if (!validCell(lane, row)) return;
      const declared = UNIT_SPECS[unit.kind];
      const kind = declared && Boolean(declared.enemy) === enemy ? unit.kind : (enemy ? "intruder" : "sentinel");
      const spec = UNIT_SPECS[kind];
      const hp = Number(unit.hp ?? spec.hp);
      if (!Number.isFinite(hp) || hp <= 0) return;
      const maxHp = Math.max(hp, Number(unit.maxHp) || (enemy && meta.enemyMaxHp?.(kind, exam.stage, hp)) || spec.hp);
      const units = byCell[row * LANES + lane];
      units.push({ lane, row, kind, spec, hp, maxHp, dmg: unit.dmg ?? spec.dmg, queued,
        key: `${enemy ? "e" : queued ? "q" : "d"}:${unit.id ?? `${lane}:${row}:${units.length}`}` });
    }
    (exam.active_enemies || exam.enemies || []).forEach((unit) => add(unit, true, false));
    (exam.defenders || []).forEach((unit) => add(unit, false, false));
    (meta.queue || []).filter((action) => action.type === "deploy").forEach((action) => {
      add({ lane: action.lane, row: action.row, kind: action.unit }, false, true);
    });
    return byCell.flatMap((units, cell) => {
      if (!units.length) return [];
      const [x, z] = cellCenter(cell % LANES, Math.floor(cell / LANES));
      const columns = Math.ceil(Math.sqrt(units.length));
      const rows = Math.ceil(units.length / columns);
      const step = Math.min(0.57, 1.14 / columns);
      const scale = units.length === 1 ? 1 : step / 1.16;
      return units.map((unit, i) => {
        const line = Math.floor(i / columns);
        const count = Math.min(columns, units.length - line * columns);
        return { ...unit, scale, x: x + (i % columns - (count - 1) / 2) * step,
          z: z + (line - (rows - 1) / 2) * step };
      });
    });
  }

  const effectSurface = (color, alpha, mode = -1) => material(color, 0, 0, clamp(alpha), mode);

  function glowQuad(mesh, center, across, along, color, alpha) {
    if (alpha <= 0) return;
    const points = [[-1, -1], [1, -1], [1, 1], [-1, 1]];
    mesh.face(points.map(([x, y]) => vec3.add(center, vec3.add(vec3.scale(across, x), vec3.scale(along, y)))),
      effectSurface(color, alpha, -3), points);
  }

  function buildAtmosphere() {
    const floor = new Mesh();
    floor.face(
      [[-32, -0.38, -22], [-32, -0.38, 26], [32, -0.38, 26], [32, -0.38, -22]],
      effectSurface([1, 1, 1], 1, -5),
      [[0, 0], [0, 1], [1, 1], [1, 0]]
    );
    const sky = new Mesh();
    const skySurf = effectSurface([1, 1, 1], 1, -6);
    const skyY0 = -0.42;
    const skyY1 = 24;
    sky.face([[-32, skyY0, -22], [32, skyY0, -22], [32, skyY1, -22], [-32, skyY1, -22]], skySurf, [[0, 0], [1, 0], [1, 1], [0, 1]]);
    sky.face([[32, skyY0, -22], [32, skyY0, 26], [32, skyY1, 26], [32, skyY1, -22]], skySurf, [[0, 0], [1, 0], [1, 1], [0, 1]]);
    sky.face([[-32, skyY0, 26], [-32, skyY0, -22], [-32, skyY1, -22], [-32, skyY1, 26]], skySurf, [[0, 0], [1, 0], [1, 1], [0, 1]]);
    sky.face([[32, skyY0, 26], [-32, skyY0, 26], [-32, skyY1, 26], [32, skyY1, 26]], skySurf, [[0, 0], [1, 0], [1, 1], [0, 1]]);
    return { floor, sky };
  }

  function addAmbientGlow(mesh, camera, poses, hp, ambient, isLava = false, pulse = 1) {
    const facing = vec3.normalize(vec3.sub(camera.eye, camera.target || [0, 0.10, 0]));
    const right = vec3.normalize(vec3.cross([0, 1, 0], facing));
    const up = vec3.cross(facing, right);
    const glow = (center, width, height, color, alpha) => {
      glowQuad(mesh, vec3.add(center, vec3.scale(facing, 0.025)),
        vec3.scale(right, width), vec3.scale(up, height), color, alpha);
    };
    if (isLava) {
      glow([-0.35, 2.08, -13.7], 2.75, 1.45, [1.0, 0.36, 0.08], 0.48 * pulse);
      glow([-0.35, 1.76, -13.1], 1.75, 0.90, [1.0, 0.70, 0.22], 0.32 * pulse);
    }
    for (let lane = 0; lane < LANES; lane += 1) {
      glow([cellCenter(lane, 3)[0], 0.71, SPAWN_Z + 0.22], 0.61, 0.22, RED.color, 0.32);
    }
    const crystal = hp <= 3 ? RED : hp <= 6 ? AMBER : GREEN;
    for (let i = 0; i < 10; i += 1) {
      if (i < hp) glow([crystalX(i), 0.481, 3.04], 0.18, 0.13, crystal.color, 0.30);
    }
    for (const { unit, x, y, z, recoil } of poses.values()) {
      if (unit.queued) continue;
      const s = unit.scale;
      if (unit.kind === "sentinel") {
        const angle = TAU * ambient;
        glow([x + (0.105 * Math.cos(angle) - 0.015 * Math.sin(angle)) * s, y + 0.735 * s,
          z + (recoil - 0.105 * Math.sin(angle) - 0.015 * Math.cos(angle)) * s],
        0.19 * s, 0.19 * s, ICE.color, 0.40);
      } else if (unit.kind === "aegis") {
        glow([x, y + 0.40 * s, z - 0.42 * s], 0.51 * s, 0.42 * s, ICE.color, 0.24);
      }
    }
  }

  function ghostAt(units, meta, hovered) {
    if (!hovered || hovered.row >= ROWS - 1 || meta.interactive === false) return null;
    const spec = UNIT_SPECS[meta.activeTool];
    if (!spec || spec.enemy || units.some((unit) => unit.lane === hovered.lane && unit.row === hovered.row)) return null;
    const [x, z] = cellCenter(hovered.lane, hovered.row);
    return { kind: meta.activeTool, spec, x, z, scale: 1 };
  }

  function buildMarkers(exam, meta, hovered, units) {
    const mesh = new Mesh();
    const hp = Number(exam.vault_hp ?? 10);
    const lit = hp <= 3 ? RED : hp <= 6 ? AMBER : GREEN;
    for (let i = 0; i < 10; i += 1) {
      const x = crystalX(i);
      mesh.box(x, 3.07, 0.412, 0.274, 0.20, 0.042, DARK);
      mesh.box(x, 3.04, 0.453, 0.226, 0.135, 0.022, i < hp ? lit : ARMOR);
    }
    (meta.queue || []).filter((action) => action.type === "strike").forEach(({ lane }) => {
      if (!validCell(lane, 0)) return;
      const [x] = cellCenter(lane, 0);
      mesh.box(x, -2.67, 0.114, 0.30, 0.053, 0.034, AMBER);
    });
    const strikeTargets = [];
    if (Array.isArray(meta.strikeTargets) && meta.strikeTargets.length) {
      meta.strikeTargets.forEach((t) => {
        const lane = Number(t?.lane);
        const row = Number(t?.row);
        if (validCell(lane, row)) strikeTargets.push({ lane, row });
      });
    } else {
      const seenStrikeCells = new Set();
      (meta.queue || []).filter((action) => action.type === "strike").forEach(({ lane }) => {
        if (!validCell(lane, 0)) return;
        const enemiesInLane = units.filter((u) => u.spec.enemy && u.lane === lane);
        if (!enemiesInLane.length) return;
        const nearest = enemiesInLane.reduce((best, cur) => (cur.row < best.row ? cur : best));
        const key = `${nearest.lane}:${nearest.row}`;
        if (!seenStrikeCells.has(key)) {
          seenStrikeCells.add(key);
          strikeTargets.push({ lane: nearest.lane, row: nearest.row });
        }
      });
    }
    const reticleCells = new Set();
    strikeTargets.forEach(({ lane, row }) => {
      const key = `${lane}:${row}`;
      if (reticleCells.has(key)) return;
      reticleCells.add(key);
      const [tx, tz] = cellCenter(lane, row);
      const arm = 0.25;
      const thick = 0.044;
      const h = 0.018;
      const rx = 0.545;
      const rz = 0.505;
      for (const sx of [-1, 1]) {
        for (const sz of [-1, 1]) {
          mesh.box(tx + sx * (rx - arm / 2), tz + sz * rz, 0.018, arm, thick, h, RED, 0.008);
          mesh.box(tx + sx * rx, tz + sz * (rz - arm / 2), 0.018, thick, arm, h, AMBER, 0.008);
        }
      }
    });
    if (hovered && meta.interactive !== false) {
      const [x, z] = cellCenter(hovered.lane, hovered.row);
      for (const side of [-1, 1]) {
        mesh.box(x + side * 0.584, z, 0.016, 0.037, 1.10, 0.014, HOVER);
        mesh.box(x, z + side * 0.55, 0.016, 1.20, 0.037, 0.014, HOVER);
      }
    }
    for (const unit of units) {
      if (!unit.spec.muzzle) continue;
      const targets = units.filter((e) => e.spec.enemy && e.lane === unit.lane && e.row >= unit.row);
      if (!targets.length) continue;
      const pierce = unit.kind === "railgun";
      const target = targets.reduce((best, e) => (pierce ? e.row > best.row : e.row < best.row) ? e : best);
      const start = [unit.x, 0.030, unit.z];
      const end = [target.x, 0.030, target.z];
      const delta = vec3.sub(end, start);
      const length = Math.hypot(...delta);
      if (length < 0.08) continue;
      const trim = Math.min(0.20, 0.32 * unit.scale / length);
      const tint = effectSurface(unit.spec.tint, 1);
      const count = pierce ? 1 : Math.ceil(length / 0.27);
      for (let i = 0; i < count; i += 1) {
        const step = (1 - trim) / count;
        const point = (t) => vec3.add(start, vec3.scale(delta, t));
        mesh.tube(point(trim + step * i), point(trim + step * (i + (pierce ? 1 : 0.56))),
          pierce ? 0.022 : 0.013, 4, 1, tint);
      }
    }
    return mesh;
  }

  function addShadow(mesh, unit, pose) {
    const r = (unit.kind === "juggernaut" ? 0.67 : 0.54) * unit.scale;
    const { x, z, y } = pose;
    const floating = unit.kind === "intruder";
    const surface = effectSurface([0.012, 0.019, 0.032], (floating ? 0.49 : 0.77) * (1 - clamp(y) * 0.68), -2);
    mesh.face([[x - r, 0.012, z + r], [x + r, 0.012, z + r], [x + r, 0.012, z - r], [x - r, 0.012, z - r]],
      surface, [[-1, -1], [1, -1], [1, 1], [-1, 1]]);
  }


  function seededRandom(seed) {
    let state = seed;
    return () => {
      state ^= state << 13;
      state ^= state >>> 17;
      state ^= state << 5;
      return (state >>> 0) / 4294967296;
    };
  }

  const FX_DURATION = Object.assign(Object.create(null), {
    strike: 340, deploy: 340, repair: 340, sentinel: 300, aegis: 320, railgun: 380,
    clash: 330, vault_hit: 380, juggernaut_spawn: 660, vault_stage_clear: 550,
  });
  const FX_COLORS = Object.assign(Object.create(null), {
    strike: [1, 0.27, 0.10], deploy: [0.25, 0.94, 1], repair: [0.55, 1, 0.38],
    sentinel: UNIT_SPECS.sentinel.tint, aegis: UNIT_SPECS.aegis.tint, railgun: UNIT_SPECS.railgun.tint,
    clash: [1, 0.56, 0.19], vault_hit: [1, 0.31, 0.10], juggernaut_spawn: [1, 0.45, 0.15],
    vault_stage_clear: [0.73, 1, 0.42],
  });
  const WHITE = [1, 0.97, 0.94];
  const VAULT_Z = 2.88;

  function makeFx(events, now, duration, compact) {
    if (!Array.isArray(events)) return [];
    let particlesLeft = compact ? 24 : 60;
    const effects = [];
    events.slice(0, 24).forEach((event, i) => {
      const kind = event?.kind;
      if (!FX_DURATION[kind]) return;
      const lane = Number(event.lane);
      const vault = kind === "repair" || kind === "vault_hit" || kind === "vault_stage_clear";
      if (!vault && !validCell(lane, 0)) return;
      const row = kind === "strike" ? (event.targetRow == null ? null : Number(event.targetRow))
        : kind === "sentinel" || kind === "aegis" ? Number(event.targetRow) : Number(event.row);
      const sourceRow = Number(event.fromRow);
      const targets = kind === "railgun" && Array.isArray(event.targetRows)
        ? event.targetRows.map(Number).filter((target) => validCell(lane, target) && target >= sourceRow) : [];
      const count = kind === "deploy" || kind === "repair" || kind === "vault_stage_clear"
        ? 0 : Math.min(particlesLeft, compact ? 5 : 10);
      particlesLeft -= count;
      const random = seededRandom(0x46583138 ^ (i + 1) * 16927);
      const particles = Array.from({ length: count }, () => ({
        angle: random() * TAU, speed: 0.48 + random() * 1.10, lift: 0.30 + random() * 0.66,
        size: 0.018 + random() * 0.025,
      }));
      const x = validCell(lane, 0) ? cellCenter(lane, 0)[0] : 0;
      const z = vault ? VAULT_Z : cellCenter(0, validCell(lane, row) ? row : kind === "strike" ? 1 : 3)[1];
      effects.push({ kind, event, lane, row, sourceRow, targets, x, z, particles, start: now,
        duration: Math.min(FX_DURATION[kind], Number(duration) > 0 ? Number(duration) : Infinity) });
    });
    return effects;
  }

  function ring(mesh, center, radius, width, color, alpha, sides = 16, vertical = false) {
    if (alpha <= 0) return;
    const surface = effectSurface(color, alpha);
    const point = (r, index) => {
      const angle = TAU * (index + 0.5) / sides;
      return [center[0] + r * Math.cos(angle), center[1] + (vertical ? r * Math.sin(angle) : 0),
        center[2] - (vertical ? 0 : r * Math.sin(angle))];
    };
    const inner = Math.max(0.001, radius - width);
    for (let i = 0; i < sides; i += 1) {
      mesh.face([point(inner, i), point(radius, i), point(radius, i + 1), point(inner, i + 1)], surface);
    }
  }

  function drawCombatFx(mesh, glowMesh, effect, progress, lights, compact, eye) {
    const { kind, x, z, lane, sourceRow, particles } = effect;
    const color = FX_COLORS[kind];
    const fade = 1 - progress;
    const light = (position, range, strength) => lights.push({ position, range, color, strength: strength * fade });
    const beam = (from, to, radius, tint, alpha, taper = 1, mode = -1) => {
      mesh.tube(from, to, Math.max(radius, 0.004), 8, taper, effectSurface(tint, alpha, mode));
    };
    const impact = (atX, atZ, scale = 1, y = 0.39) => {
      const bloom = (0.10 + progress * 0.33) * scale;
      mesh.prism(atX, atZ, y - bloom * 0.48, bloom, bloom * 1.18, 6, 0.25, effectSurface(color, fade * 0.86));
      ring(mesh, [atX, 0.052, atZ], (0.20 + progress * 0.46) * scale, 0.045, color, fade, 12);
    };
    let sparkZ = z;
    if (kind === "strike") {
      beam([x, 0.036, z], [x, 2.30, z], 0.15 * fade, color, fade * 0.8, 0.54);
      beam([x, 0.055, z], [x, 2.23, z], 0.062 * fade, WHITE, fade, 0.62);
      impact(x, z, 1.24);
      light([x, 0.64, z], 2.45, 8.2);
    } else if (kind === "sentinel" || kind === "aegis" || kind === "railgun") {
      if (!validCell(lane, sourceRow)) return;
      const muzzle = UNIT_SPECS[kind].muzzle;
      const startZ = cellCenter(lane, sourceRow)[1] + muzzle[2];
      const from = [x, muzzle[1], startZ];
      const isRail = kind === "railgun";
      const endZ = isRail ? -2.68 : Math.min(startZ - 0.16, z + 0.21);
      const to = [x, isRail ? muzzle[1] : 0.39, endZ];
      if (isRail) {
        const center = [x, from[1], (startZ + endZ) * 0.5];
        const along = vec3.scale(vec3.sub(to, from), 0.5);
        const sight = vec3.normalize(vec3.sub(eye, center));
        const across = vec3.normalize(vec3.cross(along, sight));
        glowQuad(glowMesh, vec3.add(center, vec3.scale(sight, 0.046)),
          vec3.scale(across, 0.14 + 0.26 * fade), along, color, fade * 0.65);
        beam(from, to, 0.062 * fade + 0.016, [2.3, 1.45, 3.0], fade, 1, -4);
        const count = compact ? 3 : 4;
        for (let i = 0; i < count; i += 1) {
          const at = clamp((i + 0.50) / count + progress * 0.10);
          ring(mesh, [x, from[1], mix(startZ, endZ, at)], 0.16 + 0.44 * progress,
            0.027, color, fade * 0.88, 14, true);
        }
        new Set(effect.targets).forEach((row) => impact(x, cellCenter(lane, row)[1], 0.72, 0.47));
        sparkZ = mix(startZ, endZ, 0.55);
        light([x, 0.54, mix(startZ, endZ, 0.72)], 3.3, 9.5);
        light([x, 0.58, mix(startZ, endZ, 0.22)], 2.8, 7.4);
      } else {
        const travel = clamp(progress * 5.5);
        const tail = Math.max(0, travel - 0.35);
        if (progress < 0.37) {
          beam([x, mix(from[1], to[1], tail), mix(startZ, endZ, tail)],
            [x, mix(from[1], to[1], travel), mix(startZ, endZ, travel) - 0.045], 0.037, color, fade);
          beam([x, from[1], startZ + 0.05], [x, from[1], startZ - 0.22], 0.13 * (1 - progress * 2), WHITE, fade, 0.18);
        }
        if (progress >= 0.12) impact(x, z);
        if (kind === "aegis") ring(mesh, [x, 0.38, cellCenter(lane, sourceRow)[1] - 0.45],
          0.33 + progress * 0.18, 0.044, color, fade, 6, true);
        light(progress < 0.18 ? from : [x, 0.47, z], 1.35, 4.3);
      }
    } else if (kind === "deploy") {
      ring(mesh, [x, 0.043, z], mix(0.66, 0.47, progress), 0.045, color, fade, 6);
      ring(mesh, [x, 0.046, z], 0.32 + progress * 0.21, 0.026, WHITE, fade * 0.72, 6);
      light([x, 0.42, z], 1.35, 3.5);
    } else if (kind === "repair" || kind === "vault_hit" || kind === "vault_stage_clear") {
      ring(mesh, [x, 0.066, z], 0.19 + progress * 1.45, 0.055, color, fade, 20);
      for (const side of [-1, 1]) {
        const edge = clamp(x + side * (0.12 + 2.7 * progress), -2.06, 2.06);
        mesh.box(edge, z - 0.24, 0.21, 0.36, 0.055, 0.05, effectSurface(color, fade));
      }
      light([x, 0.66, z - 0.32], 2.65, 7.8);
    } else if (kind === "juggernaut_spawn") {
      ring(mesh, [x, 0.052, z], 0.28 + progress * 1.17, 0.09, color, fade, 20);
      ring(mesh, [x, 0.10, z], 0.17 + Math.max(0, progress - 0.16) * 1.19, 0.053,
        [1, 0.76, 0.32], fade * clamp(progress * 7), 14);
      light([x, 0.64, z], 2.35, 7);
    } else {
      impact(x, z, 0.78);
      light([x, 0.38, z], 1.25, 4);
    }

    for (const particle of particles) {
      const t = progress * particle.speed;
      const dx = Math.cos(particle.angle) * t;
      const dz = Math.sin(particle.angle) * t;
      const py = 0.15 + Math.sin(progress * Math.PI) * particle.lift;
      const size = particle.size * (0.5 + fade * 0.5);
      mesh.prism(x + dx, sparkZ + dz, py, size, size * 2.3, 4, 0.22, effectSurface(color, fade));
    }
  }

  function createOverlay(overlay, project) {
    const badges = new Map();
    const floats = [];
    function element(className, styles) {
      const node = overlay.ownerDocument.createElement("div");
      node.className = className;
      Object.assign(node.style, { position: "absolute", top: "0", left: "0", pointerEvents: "none", ...styles });
      overlay.appendChild(node);
      return node;
    }
    function place(node, point, width, height, lift = 0, occupied, isBadge = false) {
      const hidden = !point?.visible || !(point.w > 0.65);
      node.hidden = hidden;
      if (hidden) return;
      if (isBadge) {
        node.style.opacity = point.w < 1.9 ? clamp((point.w - 0.65) / 1.25, 0.28, 1).toFixed(2) : "";
      }
      const w = node.offsetWidth;
      const h = node.offsetHeight;
      const bounds = (x, y) => ({ x: clamp(x, 0, Math.max(0, width - w)), y: clamp(y, 0, Math.max(0, height - h)), w, h });
      const anchorX = point.x - w / 2;
      const anchorY = point.y - h - lift;
      const anchor = bounds(anchorX, anchorY);
      let best = anchor;
      const collides = (box) => occupied.some((other) => box.x < other.x + other.w && other.x < box.x + w
        && box.y < other.y + other.h && other.y < box.y + h);
      if (collides(anchor)) {
        let bestCost = Infinity;
        // Keep each badge near its projected unit, including when several share a cell.
        const columns = [anchor.x, ...occupied.flatMap((box) => [box.x - w - 2, box.x + box.w + 2])];
        const rows = [anchor.y, ...occupied.flatMap((box) => [box.y - h - 2, box.y + box.h + 2])];
        for (const y of rows) {
          for (const x of columns) {
            const box = bounds(x, y);
            const distance = (box.x - anchor.x) ** 2 + (box.y - anchor.y) ** 2;
            if (distance >= bestCost) continue;
            if (collides(box)) continue;
            best = box;
            bestCost = distance;
            if (distance === 0) break;
          }
          if (bestCost === 0) break;
        }
      }
      occupied.push(best);
      node.style.transform = `translate3d(${best.x.toFixed(2)}px,${best.y.toFixed(2)}px,0)`;
    }
    function sync(units) {
      if (!overlay) return;
      const keys = new Set();
      for (const unit of units) {
        if (unit.queued) continue;
        keys.add(unit.key);
        let badge = badges.get(unit.key);
        if (!badge) {
          const root = element("vd-3d-unit-label", {
            color: "#f4f7ff", background: "#0a1221ee", border: "1px solid #a3b6cf70", borderRadius: "4px",
            padding: "2px 4px", whiteSpace: "nowrap", font: "700 10px/1.15 system-ui, sans-serif",
            fontSize: "clamp(8px, 2.5vw, 10px)",
          });
          root.hidden = true;
          const text = root.appendChild(overlay.ownerDocument.createElement("span"));
          const bar = root.appendChild(overlay.ownerDocument.createElement("div"));
          const fill = bar.appendChild(overlay.ownerDocument.createElement("div"));
          Object.assign(bar.style, { height: "2px", marginTop: "2px", background: "#41516b", borderRadius: "2px" });
          Object.assign(fill.style, { height: "100%", borderRadius: "2px" });
          badge = { root, text, fill };
          badges.set(unit.key, badge);
        }
        badge.root.dataset.unit = unit.kind;
        badge.text.textContent = `HP ${unit.hp}/${unit.maxHp} · DMG ${unit.dmg}`;
        badge.root.title = `${unit.kind} | HP ${unit.hp}/${unit.maxHp} | DMG ${unit.dmg}`;
        const fraction = clamp(unit.hp / unit.maxHp);
        badge.fill.style.width = `${fraction * 100}%`;
        badge.fill.style.background = fraction <= 0.5 ? "#ff6767" : unit.spec.enemy ? "#ffc16d" : "#6ff1b0";
      }
      badges.forEach(({ root }, key) => {
        if (keys.has(key)) return;
        root.remove();
        badges.delete(key);
      });
    }
    function addFloats(effects, phase, units) {
      if (!overlay || !effects.length) return;
      function add(text, tone, x, y, z, effect, stack = 0) {
        const node = element("vd-3d-combat-text", {
          zIndex: "1", color: tone, background: "#0a1221e8", padding: "1px 4px", borderRadius: "3px",
          whiteSpace: "nowrap", font: "800 13px/1.2 system-ui, sans-serif",
        });
        node.hidden = true;
        node.textContent = text;
        floats.push({ node, x, y, z, effect, stack });
      }
      const playback = phase?.cellFloats;
      if (playback) {
        Object.entries(playback).forEach(([cell, texts]) => {
          const [lane, row] = cell.split(":").map(Number);
          if (!validCell(lane, row)) return;
          const source = effects.find((fx) => fx.lane === lane && (fx.row === row || fx.targets.includes(row)));
          if (!source) return;
          const [x, z] = cellCenter(lane, row);
          const top = Math.max(0.55, ...units.filter((unit) => unit.lane === lane && unit.row === row)
            .map((unit) => unit.spec.height * unit.scale));
          texts.forEach(({ text, kind }, i) => add(text, kind === "warn" ? "#ffd296" : "#ffc2b2",
            x, top + 0.29, z, source, i));
        });
      }
      const vault = effects.find((fx) => fx.kind === "repair" || fx.kind === "vault_hit" || fx.kind === "vault_stage_clear");
      if (phase?.vaultFloat && vault) {
        const { text, kind } = phase.vaultFloat;
        add(text, kind === "heal" ? "#bcffaf" : "#ffc2b2", 0, 0.84, VAULT_Z, vault);
      }
      if (!playback) {
        effects.forEach((fx) => {
          const { kind, event, row, x, z, targets } = fx;
          const targetRows = kind === "railgun" ? [...new Set(targets)] : validCell(fx.lane, row) ? [row] : [];
          const damage = { strike: 3, sentinel: 2, aegis: 1, railgun: 2, clash: Number(event.dmg) || 1 }[kind];
          if (damage) targetRows.forEach((r) => add(`-${damage}`, "#ffc2b2", x, 0.95, cellCenter(0, r)[1], fx));
          if (!phase?.vaultFloat && kind === "repair") add(`+${Number(event.diff) || 3} HP`, "#bcffaf", x, 0.84, z, fx);
          if (!phase?.vaultFloat && kind === "vault_hit") add(`-${Number(event.dmg) || 1} HP`, "#ffc2b2", x, 0.84, z, fx);
        });
      }
    }
    function draw(poses, now, width, height) {
      const occupied = [];
      for (let i = floats.length - 1; i >= 0; i -= 1) {
        const { node, x, y, z, effect, stack } = floats[i];
        const p = (now - effect.start) / effect.duration;
        if (p >= 1) {
          node.remove();
          floats.splice(i, 1);
          continue;
        }
        node.style.opacity = String(clamp((1 - p) * 2.4));
        place(node, project(x, y + p * 0.27, z), width, height, 5 + stack * 15, occupied);
      }
      for (const [key, { root }] of badges) {
        const { x, y, z, unit } = poses.get(key);
        place(root, project(x, y + (unit.spec.height + 0.07) * unit.scale, z), width, height, 0, occupied, true);
      }
    }
    function clearFx() {
      floats.forEach(({ node }) => node.remove());
      floats.length = 0;
    }
    function destroy() {
      clearFx();
      badges.forEach(({ root }) => root.remove());
      badges.clear();
    }
    return { sync, addFloats, draw, clearFx, destroy };
  }


  function buildTextures(size) {
    const random = seededRandom(0x5641554c);
    const grain = Array.from({ length: size }, () => random());
    const height = new Float32Array(size * size);
    const albedo = new Uint8Array(size * size * 4);
    const properties = new Uint8Array(albedo.length);
    const normals = new Uint8Array(albedo.length);
    const index = (x, y) => ((y + size) % size) * size + (x + size) % size;
    for (let y = 0; y < size; y += 1) {
      for (let x = 0; x < size; x += 1) {
        const panelSize = size / 2;
        const edge = Math.min(x % panelSize, y % panelSize, panelSize - 1 - x % panelSize, panelSize - 1 - y % panelSize);
        const chamfer = Math.min(1, edge / 2);
        const brushed = grain[x] * 0.018 + random() * 0.006;
        const at = index(x, y);
        height[at] = chamfer * 0.08 + brushed;
        const value = 185 + chamfer * 37 + brushed * 820;
        albedo.set([value, value, value, 255], at * 4);
        // Roughness and metalness share a texture to reduce fragment reads.
        properties.set([173 + (1 - chamfer) * 67 + brushed * 500, 192 + chamfer * 42, 0, 255], at * 4);
      }
    }
    const sample = (x, y) => height[index(x, y)];
    for (let y = 0; y < size; y += 1) {
      for (let x = 0; x < size; x += 1) {
        const dx = sample(x + 1, y - 1) + 2 * sample(x + 1, y) + sample(x + 1, y + 1)
          - sample(x - 1, y - 1) - 2 * sample(x - 1, y) - sample(x - 1, y + 1);
        const dy = sample(x - 1, y + 1) + 2 * sample(x, y + 1) + sample(x + 1, y + 1)
          - sample(x - 1, y - 1) - 2 * sample(x, y - 1) - sample(x + 1, y - 1);
        const normal = vec3.normalize([-dx * 1.3, -dy * 1.3, 1]).map((value) => (value * 0.5 + 0.5) * 255);
        normals.set([...normal, 255], index(x, y) * 4);
      }
    }
    return [albedo, properties, normals];
  }

  function buildLavaTextures(size) {
    const random = seededRandom(0x4c415641);
    const cellCount = 10;
    const pts = Array.from({ length: cellCount }, () => [random(), random()]);
    const height = new Float32Array(size * size);
    const albedo = new Uint8Array(size * size * 4);
    const properties = new Uint8Array(albedo.length);
    const normals = new Uint8Array(albedo.length);
    const index = (x, y) => ((y + size) % size) * size + (x + size) % size;
    for (let y = 0; y < size; y += 1) {
      const fy = y / size;
      for (let x = 0; x < size; x += 1) {
        const fx = x / size;
        let d1 = 9;
        let d2 = 9;
        for (let i = 0; i < cellCount; i += 1) {
          let dx = Math.abs(fx - pts[i][0]);
          let dy = Math.abs(fy - pts[i][1]);
          if (dx > 0.5) dx = 1 - dx;
          if (dy > 0.5) dy = 1 - dy;
          const d = Math.hypot(dx, dy);
          if (d < d1) {
            d2 = d1;
            d1 = d;
          } else if (d < d2) {
            d2 = d;
          }
        }
        const edge = clamp((d2 - d1) * 7.5);
        const crack = 1 - edge;
        const pore = random() < 0.08 ? 0.14 + random() * 0.12 : 0;
        const grain = (random() - 0.5) * 0.06;
        const h = clamp(0.62 * edge + 0.18 - pore + grain);
        const at = index(x, y);
        height[at] = h;
        const lum = clamp(148 + edge * 62 - crack * 28 - pore * 90 + grain * 130, 108, 218);
        albedo.set([lum, lum * 0.99, lum * 0.98, 255], at * 4);
        const rough = clamp(174 + crack * 62 + pore * 120 + (random() - 0.5) * 14, 158, 248);
        const metal = clamp(160 - crack * 44 - pore * 55, 92, 178);
        properties.set([rough, metal, 0, 255], at * 4);
      }
    }
    const sample = (x, y) => height[index(x, y)];
    for (let y = 0; y < size; y += 1) {
      for (let x = 0; x < size; x += 1) {
        const dx = sample(x + 1, y - 1) + 2 * sample(x + 1, y) + sample(x + 1, y + 1)
          - sample(x - 1, y - 1) - 2 * sample(x - 1, y) - sample(x - 1, y + 1);
        const dy = sample(x - 1, y + 1) + 2 * sample(x, y + 1) + sample(x + 1, y + 1)
          - sample(x - 1, y - 1) - 2 * sample(x, y - 1) - sample(x + 1, y - 1);
        const normal = vec3.normalize([-dx * 1.45, -dy * 1.45, 1]).map((value) => (value * 0.5 + 0.5) * 255);
        normals.set([...normal, 255], index(x, y) * 4);
      }
    }
    return [albedo, properties, normals];
  }

  function buildOceanTextures(size) {
    const random = seededRandom(0x4f434541);
    const height = new Float32Array(size * size);
    const albedo = new Uint8Array(size * size * 4);
    const properties = new Uint8Array(albedo.length);
    const normals = new Uint8Array(albedo.length);
    const index = (x, y) => ((y + size) % size) * size + (x + size) % size;
    const panelSize = size / 2;
    for (let y = 0; y < size; y += 1) {
      for (let x = 0; x < size; x += 1) {
        const px = x % panelSize;
        const py = y % panelSize;
        const edge = Math.min(px, py, panelSize - 1 - px, panelSize - 1 - py);
        const seam = Math.min(1, edge / 2.2);
        // Subtle diamond anti-slip deck tread pattern.
        const diagA = Math.abs(((x + y) % 8) - 4) / 4;
        const diagB = Math.abs(((x - y + size) % 8) - 4) / 4;
        const tread = (diagA > 0.72 || diagB > 0.72) ? 0.06 : 0;
        // Corner rivets along each maritime steel plate.
        const rEdge = (px === 3 || px === panelSize - 4) && (py === 3 || py === panelSize - 4);
        const rivet = rEdge ? 0.14 : 0;
        const salt = (random() - 0.5) * 0.035;
        const at = index(x, y);
        height[at] = clamp(0.28 + seam * 0.24 + tread + rivet + salt);
        const lum = clamp(166 + seam * 38 + tread * 120 + rivet * 170 + salt * 190, 128, 224);
        albedo.set([lum * 0.97, lum, lum * 1.02, 255], at * 4);
        const rough = clamp(166 + (1 - seam) * 48 - rivet * 40 + (random() - 0.5) * 14, 134, 236);
        const metal = clamp(148 + seam * 28 + rivet * 44 - tread * 38, 102, 206);
        properties.set([rough, metal, 0, 255], at * 4);
      }
    }
    const sample = (x, y) => height[index(x, y)];
    for (let y = 0; y < size; y += 1) {
      for (let x = 0; x < size; x += 1) {
        const dx = sample(x + 1, y - 1) + 2 * sample(x + 1, y) + sample(x + 1, y + 1)
          - sample(x - 1, y - 1) - 2 * sample(x - 1, y) - sample(x - 1, y + 1);
        const dy = sample(x - 1, y + 1) + 2 * sample(x, y + 1) + sample(x + 1, y + 1)
          - sample(x - 1, y - 1) - 2 * sample(x, y - 1) - sample(x + 1, y - 1);
        const normal = vec3.normalize([-dx * 1.25, -dy * 1.25, 1]).map((value) => (value * 0.5 + 0.5) * 255);
        normals.set([...normal, 255], index(x, y) * 4);
      }
    }
    return [albedo, properties, normals];
  }

  const VERTEX_SHADER = `
    ATTRIBUTE vec3 aPosition;
    ATTRIBUTE vec3 aNormal;
    ATTRIBUTE vec3 aTangent;
    ATTRIBUTE vec2 aUv;
    ATTRIBUTE vec3 aColor;
    ATTRIBUTE vec4 aStyle;
    uniform mat4 uViewProjection;
    uniform vec4 uModel;
    uniform vec2 uRotation;
    uniform vec2 uPitch;
    uniform vec4 uBiome;
    VARYING vec3 vPosition;
    VARYING vec3 vNormal;
    VARYING vec3 vTangent;
    VARYING vec2 vUv;
    VARYING vec3 vColor;
    VARYING vec4 vStyle;
    VARYING vec4 vClip;

    vec3 orient(vec3 point) {
      vec3 pitched = vec3(point.x,
        uPitch.x * point.y - uPitch.y * point.z,
        uPitch.y * point.y + uPitch.x * point.z);
      return vec3(uRotation.x * pitched.x + uRotation.y * pitched.z, pitched.y,
        uRotation.x * pitched.z - uRotation.y * pitched.x);
    }

    void main() {
      vec3 pos = orient(aPosition) * uModel.w + uModel.xyz;
      vec3 norm = orient(aNormal);
      vec3 tang = orient(aTangent);
      vec2 uv = aUv;
      // Only mode -8 (oceanWater) executes vertex wave displacement.
      if (aStyle.w < -7.5 && aStyle.w > -8.5) {
        float fortDist = max(abs(pos.x) - 2.48, abs(pos.z) - 3.32);
        float hullMask = smoothstep(0.0, 0.90, fortDist);
        float edgeMask = smoothstep(32.0, 24.5, abs(pos.x))
          * smoothstep(-22.0, -17.0, pos.z)
          * smoothstep(26.0, 20.0, pos.z);
        float mask = hullMask * edgeMask;
        float t = uBiome.y * 6.2831853;
        float dispX = 0.0;
        float dispZ = 0.0;
        float dispY = 0.0;
        float dydx = 0.0;
        float dydz = 0.0;
        vec2 d1 = vec2(0.8206, 0.5715);
        float p1 = dot(pos.xz, d1) * 0.52 - t * 28.0;
        float s1 = sin(p1); float c1 = cos(p1);
        dispX += d1.x * c1 * (0.26 * 0.068); dispZ += d1.y * c1 * (0.26 * 0.068); dispY += s1 * 0.068;
        dydx += d1.x * 0.52 * c1 * 0.068; dydz += d1.y * 0.52 * c1 * 0.068;
        vec2 d2 = vec2(-0.6000, 0.8000);
        float p2 = dot(pos.xz, d2) * 0.78 - t * 36.0;
        float s2 = sin(p2); float c2 = cos(p2);
        dispX += d2.x * c2 * (0.22 * 0.040); dispZ += d2.y * c2 * (0.22 * 0.040); dispY += s2 * 0.040;
        dydx += d2.x * 0.78 * c2 * 0.040; dydz += d2.y * 0.78 * c2 * 0.040;
        vec2 d3 = vec2(0.3193, -0.9476);
        float p3 = dot(pos.xz, d3) * 1.25 - t * 52.0;
        float s3 = sin(p3); float c3 = cos(p3);
        dispX += d3.x * c3 * (0.16 * 0.020); dispZ += d3.y * c3 * (0.16 * 0.020); dispY += s3 * 0.020;
        dydx += d3.x * 1.25 * c3 * 0.020; dydz += d3.y * 1.25 * c3 * 0.020;
        vec2 d4 = vec2(-0.9204, -0.3910);
        float p4 = dot(pos.xz, d4) * 1.65 - t * 64.0;
        float s4 = sin(p4); float c4 = cos(p4);
        dispX += d4.x * c4 * (0.12 * 0.012); dispZ += d4.y * c4 * (0.12 * 0.012); dispY += s4 * 0.012;
        dydx += d4.x * 1.65 * c4 * 0.012; dydz += d4.y * 1.65 * c4 * 0.012;
        pos.x += dispX * mask;
        pos.z += dispZ * mask;
        pos.y += dispY * mask;
        vec3 wn = vec3(-dydx * mask, 1.0, -dydz * mask);
        norm = wn * inversesqrt(max(dot(wn, wn), 0.000001));
        uv = vec2(dispY * mask, mask);
      }
      vPosition = pos;
      vNormal = norm;
      vTangent = tang;
      vUv = uv;
      vColor = aColor;
      vStyle = aStyle;
      gl_Position = uViewProjection * vec4(vPosition, 1.0);
      vClip = gl_Position;
    }
  `;
  const FRAGMENT_SHADER = `
    uniform sampler2D uAlbedo;
    uniform sampler2D uProperties;
    uniform sampler2D uNormals;
    uniform vec3 uEye;
    uniform vec3 uGold;
    uniform vec3 uPanel;
    uniform vec3 uVaultLight;
    uniform vec4 uAppearance;
    uniform vec4 uBiome;
    uniform vec4 uLightPosition[${POINT_LIGHTS}];
    uniform vec4 uLightColor[${POINT_LIGHTS}];
    VARYING vec3 vPosition;
    VARYING vec3 vNormal;
    VARYING vec3 vTangent;
    VARYING vec2 vUv;
    VARYING vec3 vColor;
    VARYING vec4 vStyle;
    VARYING vec4 vClip;

    const float PI = 3.14159265;

    vec3 displayColor(vec3 radiance) {
      // Compress the peak channel together with the others to retain the highlight tint.
      float peak = max(radiance.r, max(radiance.g, radiance.b));
      vec3 linear = radiance / (1.0 + peak);
      return mix(linear * 12.92, 1.055 * pow(linear, vec3(1.0 / 2.4)) - 0.055,
        step(vec3(0.0031308), linear));
    }

    vec3 environment(vec3 ray, vec3 n, vec3 v, vec3 color, float metallic, float roughness, float theme) {
      vec3 floorLight = mix(vec3(0.15, 0.13, 0.12), vec3(0.26, 0.23, 0.20), theme);
      vec3 horizon = mix(vec3(0.46, 0.56, 0.72), vec3(0.64, 0.68, 0.72), theme);
      vec3 sky = mix(vec3(0.27, 0.37, 0.54), vec3(0.43, 0.52, 0.62), theme);
      vec3 reflected = mix(horizon, floorLight, smoothstep(0.0, 0.80, -ray.y));
      reflected = mix(reflected, sky, smoothstep(0.0, 0.85, ray.y));
      float gold = max(dot(ray, vec3(-0.78, 0.38, 0.50)), 0.0);
      float cyan = max(dot(ray, vec3(0.74, 0.58, -0.34)), 0.0);
      float spread = mix(11.0, 2.5, roughness);
      reflected += (uGold * uGold * pow(gold, spread) * 0.65
        + vec3(0.12, 0.57, 0.84) * pow(cyan, spread) * 0.54) * mix(1.0, 0.59, theme);
      reflected = mix(reflected, horizon * 0.76, roughness * roughness);
      vec3 f0 = mix(vec3(0.04), color, metallic);
      float grazing = pow(clamp(1.0 - dot(n, v), 0.0, 1.0), 5.0);
      vec3 fresnel = f0 + (max(vec3(1.0 - roughness), f0) - f0) * grazing;
      return reflected * fresnel * (1.0 - 0.45 * roughness);
    }

    float smithSchlick(float cosine, float k) {
      return cosine / (cosine * (1.0 - k) + k);
    }

    vec3 directLight(vec3 n, vec3 v, vec3 l, vec3 color, float metallic, float roughness) {
      vec3 halfVector = v + l;
      vec3 h = halfVector * inversesqrt(max(dot(halfVector, halfVector), 0.0001));
      float nl = max(dot(n, l), 0.0);
      float nv = max(dot(n, v), 0.001);
      float nh = max(dot(n, h), 0.0);
      float vh = max(dot(v, h), 0.0);
      float a = roughness * roughness;
      float a2 = a * a;
      float d = nh * nh * (a2 - 1.0) + 1.0;
      float distribution = a2 / max(PI * d * d, 0.0001);
      float k = (roughness + 1.0) * (roughness + 1.0) * 0.125;
      float geometry = smithSchlick(nl, k) * smithSchlick(nv, k);
      vec3 f0 = mix(vec3(0.04), color, metallic);
      vec3 fresnel = f0 + (1.0 - f0) * pow(1.0 - vh, 5.0);
      vec3 specular = distribution * geometry * fresnel / max(4.0 * nl * nv, 0.001);
      vec3 diffuse = (1.0 - fresnel) * (1.0 - metallic) * color / PI;
      return (diffuse + specular) * nl;
    }

    vec3 pointLight(vec3 position, vec3 radiance, vec3 n, vec3 v, vec3 color, float metallic, float roughness) {
      vec3 delta = position - vPosition;
      float dist2 = dot(delta, delta);
      vec3 direction = delta * inversesqrt(max(dist2, 0.0001));
      return directLight(n, v, direction, color, metallic, roughness) * radiance / (1.0 + 0.9 * dist2);
    }

    // Strictly period-1 trigonometric wave so integer shifts of uBiome.y wrap seamlessly.
    float lavaWave(vec2 p) {
      vec2 a = p * 6.2831853;
      float v = sin(a.x) * cos(a.y);
      v += 0.55 * sin(a.x * 2.0 - a.y + 1.3);
      v += 0.30 * cos(a.x + a.y * 3.0 + 2.1);
      return v * 0.54 + 0.5;
    }

    vec3 safeNorm(vec3 v) {
      return v * inversesqrt(max(dot(v, v), 0.000001));
    }

    // Shared sunny maritime Rayleigh + Mie sky radiance (linear space) for sky dome & sea reflections.
    vec3 oceanSkyRadiance(vec3 dir, float theme) {
      vec3 d = safeNorm(dir);
      float elev = clamp(d.y, 0.0, 1.0);
      vec3 zenith = mix(vec3(0.022, 0.22, 0.72), vec3(0.036, 0.27, 0.80), theme);
      vec3 horizon = mix(vec3(0.22, 0.64, 0.96), vec3(0.30, 0.70, 0.98), theme);
      vec3 col = mix(horizon, zenith, pow(max(elev, 0.0001), 0.46));
      // Analytic Rayleigh band thickening near horizon.
      float optDepth = 1.0 / (elev + 0.20);
      float rAmt = clamp((1.0 - exp(-optDepth * 0.22)) * 0.75 * (1.0 + d.y * d.y), 0.0, 1.0);
      vec3 rCol = mix(vec3(0.06, 0.36, 0.84), vec3(0.10, 0.42, 0.88), theme);
      col += rCol * rAmt * (1.0 - smoothstep(0.36, 0.86, elev)) * 0.24;
      // Off-center warm sun Mie glow (away from Row 3 HP/DMG badges).
      vec3 sunDir = safeNorm(vec3(0.56, 0.34, -0.75));
      float mu = clamp(dot(d, sunDir), -1.0, 1.0);
      float g = 0.81;
      float denom = max(1.0 + g * g - 2.0 * g * mu, 0.04);
      float mie = clamp(((1.0 - g * g) / (denom * sqrt(max(denom, 0.000001)))) * 0.036, 0.0, 0.88);
      float disc = smoothstep(0.9945, 0.9992, mu);
      col += vec3(1.32, 1.08, 0.74) * (mie * 0.44 + disc * 1.05);
      return col;
    }

    float oceanCloud(vec2 p) {
      vec2 a = p * 6.2831853;
      float v = sin(a.x) * cos(a.y * 1.0 + 0.4);
      v += 0.52 * sin(a.x * 2.0 - a.y + 1.9);
      v += 0.28 * cos(a.x * 3.0 + a.y * 2.0 + 0.7);
      return smoothstep(0.28, 0.84, v * 0.58 + 0.28);
    }

    void main() {
      if (vStyle.w < -0.5) {
        float theme = uAppearance.x;
        if (vStyle.w < -8.5) {
          // Procedural splash ring foam ripples (mode -9).
          float r = length(vUv);
          float ang = atan(vUv.y, vUv.x);
          float wave = 0.5 + 0.5 * sin(r * 18.0 - uBiome.y * 6.2831853 * 36.0 + sin(ang * 5.0) * 1.1);
          float froth = 0.78 + 0.22 * sin(ang * 11.0 + r * 9.0);
          float outer = 1.0 - smoothstep(0.55, 1.0, r);
          float ringMask = smoothstep(0.08, 0.28, r) * outer;
          float coreFoam = (1.0 - smoothstep(0.0, 0.42, r)) * 0.55;
          float foam = clamp((ringMask * (0.45 + 0.55 * wave) * froth + coreFoam) * uAppearance.y, 0.0, 1.0);
          vec3 col = displayColor(mix(vec3(0.52, 0.84, 0.95), vec3(1.18, 1.24, 1.28), smoothstep(0.28, 0.88, foam)));
          OUTPUT = vec4(col, foam * 0.92);
          return;
        }
        if (vStyle.w < -7.5) {
          // Animated opaque ocean surface (mode -8).
          vec3 v = safeNorm(uEye - vPosition);
          vec2 xz = vPosition.xz;
          float dist = length(uEye - vPosition);
          float fineAtten = exp(-dist * 0.036) * vUv.y;
          float t = uBiome.y * 6.2831853;
          float rdx = (cos(xz.x * 3.1 + xz.y * 2.2 - t * 72.0) * 0.095 + cos(xz.x * 4.8 - xz.y * 3.9 - t * 96.0) * 0.062) * fineAtten;
          float rdz = (sin(xz.y * 2.9 - xz.x * 1.8 - t * 72.0) * 0.095 + sin(xz.y * 4.5 + xz.x * 3.6 - t * 96.0) * 0.062) * fineAtten;
          vec3 n = safeNorm(vNormal + vec3(-rdx, 0.0, -rdz));
          float nv = max(dot(n, v), 0.001);
          float fortDist = max(abs(xz.x) - 2.48, abs(xz.y) - 3.32);
          // Shallow turquoise near maritime platform & deep sapphire troughs vs bright cerulean crests.
          float shallow = exp(-max(0.0, fortDist) * 0.52);
          float trough = smoothstep(-0.085, 0.025, vUv.x);
          float crest = smoothstep(0.010, 0.105, vUv.x);
          vec3 deepCol = mix(vec3(0.008, 0.075, 0.29), vec3(0.014, 0.105, 0.36), theme);
          vec3 midCol = mix(vec3(0.015, 0.26, 0.52), vec3(0.024, 0.32, 0.58), theme);
          vec3 shallowCol = mix(vec3(0.022, 0.52, 0.66), vec3(0.035, 0.58, 0.72), theme);
          vec3 waterBase = mix(deepCol, midCol, trough * 0.82);
          waterBase = mix(waterBase, shallowCol, clamp(shallow * 0.88 + crest * 0.44, 0.0, 1.0));
          // Subsurface turquoise crest scatter from sunlight.
          vec3 sunDir = safeNorm(vec3(0.56, 0.34, -0.75));
          float sss = (0.28 + 0.72 * pow(max(dot(-v, sunDir), 0.0001), 2.6)) * crest * 0.48;
          waterBase += vec3(0.03, 0.46, 0.54) * sss;
          // Fresnel sky reflection using shared linear oceanSkyRadiance.
          vec3 reflDir = reflect(-v, n);
          reflDir.y = max(reflDir.y, 0.02);
          vec3 skyRefl = oceanSkyRadiance(reflDir, theme);
          float fresnel = 0.03 + 0.97 * pow(max(1.0 - nv, 0.0001), 5.0);
          vec3 col = mix(waterBase, skyRefl, clamp(fresnel * 0.60, 0.05, 0.70));
          // Lively crisp warm sun specular glint without blowing out Iso/Top.
          vec3 h = safeNorm(v + sunDir);
          float nh = max(dot(n, h), 0.0001);
          col += vec3(1.48, 1.24, 0.86) * (pow(nh, 180.0) * 1.15 + pow(nh, 48.0) * 0.18);
          // Lapping shoreline seafoam ring around caisson foundation & pilings + steep crest whitecaps.
          float foamBand = exp(-max(0.0, fortDist) * 2.45);
          float foamWave = 0.5 + 0.5 * sin(fortDist * 9.5 - t * 48.0 + sin(xz.x * 2.3 + xz.y * 1.9) * 1.4);
          float shoreFoam = smoothstep(0.30, 0.78, foamBand * (0.65 + 0.58 * foamWave)) * (1.0 - smoothstep(1.35, 2.25, fortDist));
          float slopeSteep = clamp(1.0 - n.y, 0.0, 1.0);
          float whitecap = smoothstep(0.068, 0.118, vUv.x) * (0.45 + 0.55 * sin(xz.x * 3.8 + xz.y * 4.2 - t * 36.0)) * (0.42 + 0.58 * smoothstep(0.015, 0.09, slopeSteep)) * 0.68;
          float foam = clamp(shoreFoam * 0.92 + whitecap, 0.0, 1.0);
          col = mix(col, vec3(1.08, 1.14, 1.20), foam * 0.86);
          // Seamless linear horizon blend matching oceanSkyRadiance at elev = 0.
          float horizonFog = clamp(1.0 - exp(-max(0.0, dist - 13.8) * 0.078), 0.0, 1.0);
          vec3 horizonDir = safeNorm(vec3(-v.x, 0.02, -v.z));
          col = mix(col, oceanSkyRadiance(horizonDir, theme), horizonFog);
          col = displayColor(col * mix(1.04, 1.06, theme));
          OUTPUT = vec4(col, 1.0);
          return;
        }
        if (vStyle.w < -6.5) {
          // Volcano caldera lava pool & downward flowing streams (vUv.y increases downward).
          float isPool = step(0.12, vColor.b);
          float pulse = uBiome.z;
          float s1 = lavaWave(vec2(vUv.x * 2.0, vUv.y * 2.0 - uBiome.y * 24.0));
          float s2 = lavaWave(vec2(vUv.x + 0.22 * s1, vUv.y * 3.0 - uBiome.y * 24.0));
          float radial = clamp(length(vUv - vec2(0.5)) * 2.1, 0.0, 1.0);
          float edgeMask = mix(smoothstep(0.0, 0.24, vUv.x) * smoothstep(1.0, 0.76, vUv.x), 1.0 - smoothstep(0.55, 1.0, radial), isPool);
          float heat = clamp(mix(s2 * 0.85 + 0.22, 0.65 + 0.35 * s1, isPool) * edgeMask * pulse, 0.0, 1.0);
          vec3 crust = mix(vec3(0.24, 0.04, 0.02), vec3(0.32, 0.14, 0.10), theme);
          vec3 molten = mix(vec3(1.12, 0.28, 0.03), vec3(1.48, 0.82, 0.18), smoothstep(0.38, 0.92, heat));
          vec3 col = mix(crust, molten, smoothstep(0.08, 0.72, heat));
          float dist = length(uEye - vPosition);
          float ashFog = clamp((1.0 - exp(-max(0.0, dist - 9.0) * 0.065)) * mix(0.28, 0.32, theme), 0.0, 0.36);
          vec3 hazeCol = mix(vec3(0.26, 0.10, 0.07), vec3(0.76, 0.62, 0.54), theme);
          col = mix(displayColor(col * mix(1.08, 0.86, theme)), hazeCol, ashFog);
          OUTPUT = vec4(col, 1.0);
          return;
        }
        if (vStyle.w < -4.5) {
          vec2 ndc = vClip.xy / max(abs(vClip.w), 0.0001);
          float vig = smoothstep(0.42, 1.48, length(ndc));
          if (uBiome.x > 1.5) {
            // Sunny maritime sky with analytic Rayleigh + Mie scattering and drifting clouds (vault & lava disabled).
            vec3 viewDir = safeNorm(vPosition - uEye);
            vec3 skyCol = oceanSkyRadiance(viewDir, theme);
            float cloudMask = smoothstep(0.06, 0.24, viewDir.y) * (1.0 - smoothstep(0.76, 0.98, viewDir.y) * 0.35);
            if (cloudMask > 0.001) {
              vec2 cp = viewDir.xz / max(viewDir.y + 0.24, 0.22);
              float c1 = oceanCloud(cp * 0.28 + vec2(uBiome.y * 6.0, 0.0));
              float c2 = oceanCloud(cp * 0.52 + vec2(uBiome.y * 8.0, 0.35));
              float cloud = clamp(smoothstep(0.12, 0.88, c1 * 0.72 + c2 * 0.42) * cloudMask, 0.0, 1.0);
              float sunFace = smoothstep(-0.2, 0.85, dot(viewDir, safeNorm(vec3(0.56, 0.34, -0.75))));
              vec3 cloudShadow = mix(vec3(0.46, 0.64, 0.86), vec3(0.54, 0.70, 0.90), theme);
              vec3 cloudLit = mix(vec3(1.45, 1.48, 1.54), vec3(1.78, 1.70, 1.52), sunFace);
              vec3 cloudCol = mix(cloudShadow, cloudLit, smoothstep(0.15, 0.82, c1 * 0.75 + sunFace * 0.35));
              skyCol = mix(skyCol, cloudCol, cloud * mix(0.74, 0.68, theme));
            }
            skyCol = displayColor(skyCol * mix(1.04, 1.06, theme));
            skyCol *= mix(1.0, mix(0.94, 0.98, theme), vig);
            OUTPUT = vec4(skyCol, 1.0);
            return;
          }
          if (uBiome.x > 0.5) {
            // Lava biome sky & flowing lava lake (vault grid/beacons fully disabled).
            // Keep sky & floor fog in the SAME linear->displayColor space to avoid a horizon seam.
            vec3 lZenith = mix(vec3(0.016, 0.012, 0.036), vec3(0.32, 0.31, 0.38), theme);
            vec3 lHorizon = mix(vec3(0.18, 0.034, 0.012), vec3(0.64, 0.42, 0.30), theme);
            vec3 lView = normalize(vPosition - uEye);
            float lElev = clamp(lView.y, 0.0, 1.0);
            float lDepth = 1.0 / (lElev + 0.18);
            float lRayleigh = clamp((1.0 - exp(-lDepth * 0.22)) * 0.75 * (1.0 + lView.y * lView.y), 0.0, 1.0);
            vec3 lRayleighCol = mix(vec3(0.12, 0.025, 0.045), vec3(0.36, 0.30, 0.34) * 0.24, theme);
            vec3 calderaDir = normalize(vec3(0.0, 0.13, -1.0));
            float lMu = clamp(dot(lView, calderaDir), -1.0, 1.0);
            float lG = 0.64;
            float lDenom = max(1.0 + lG * lG - 2.0 * lG * lMu, 0.09);
            float lMie = clamp(((1.0 - lG * lG) / (lDenom * sqrt(lDenom))) * 0.042, 0.0, 0.68);
            vec3 lMieTint = mix(vec3(1.15, 0.30, 0.06), vec3(0.85, 0.48, 0.28), theme) * uBiome.z;
            if (vStyle.w < -5.5) {
              float lh = clamp((vPosition.y + 0.42) / 5.4, 0.0, 1.0);
              float backWall = smoothstep(-14.0, -21.5, vPosition.z);
              vec3 skyCol = mix(lHorizon, lZenith, smoothstep(0.0, 0.72, lh));
              skyCol += lRayleighCol * lRayleigh * (1.0 - smoothstep(0.55, 1.0, lh)) * mix(0.65, 0.26, theme);
              // Warm caldera plume haze centered behind the volcano.
              float plumeX = vPosition.x * 0.20;
              float plume = exp(-plumeX * plumeX) * exp(-max(0.0, lh - 0.14) * 2.1) * smoothstep(0.02, 0.22, lh);
              vec3 plumeCol = mix(vec3(0.34, 0.08, 0.03), vec3(0.56, 0.38, 0.30), theme);
              skyCol += plumeCol * plume * backWall * mix(0.58, 0.24, theme) * uBiome.z;
              skyCol += lMieTint * lMie * exp(-lh * 1.5) * backWall * mix(0.66, 0.24, theme);
              skyCol = displayColor(skyCol * mix(1.08, 0.90, theme));
              skyCol *= mix(1.0, mix(0.76, 0.92, theme), vig);
              OUTPUT = vec4(skyCol, 1.0);
              return;
            }
            vec2 xz = vPosition.xz;
            float dist = length(xz);
            float fog = 1.0 - exp(-max(0.0, dist - 5.2) * 0.088);
            // Smooth streamline deflection around fortress foundation.
            float fortBox = max(abs(xz.x) - 2.86, abs(xz.y) - 3.72);
            float deflect = exp(-max(0.0, fortBox) * 0.55) * exp(-xz.y * xz.y * 0.035);
            vec2 lp = vec2(xz.x + sign(xz.x + 0.001) * deflect * 0.55, xz.y) * 0.17;
            float w1 = lavaWave(vec2(lp.x, lp.y - uBiome.y * 12.0));
            float w2 = lavaWave(vec2(lp.x + 0.38 * w1, lp.y - uBiome.y * 12.0 + 0.26 * w1));
            float magma = smoothstep(0.46, 0.88, w2);
            float emberEdge = smoothstep(0.30, 0.60, w2) * (1.0 - magma);
            vec3 crustCol = mix(vec3(0.024, 0.017, 0.020), vec3(0.14, 0.11, 0.11), theme);
            vec3 edgeCol = mix(vec3(0.38, 0.045, 0.008), vec3(0.44, 0.13, 0.05), theme);
            vec3 veinHot = mix(vec3(1.18, 0.22, 0.02), vec3(1.85, 0.95, 0.18), smoothstep(0.42, 0.96, magma));
            vec3 lakeCol = crustCol + edgeCol * emberEdge * uBiome.z;
            lakeCol = mix(lakeCol, veinHot * mix(1.0, 0.72, theme) * uBiome.z, magma * mix(0.98, 0.80, theme));
            // Molten shoreline glow hugging fortress cliff base & volcano foot.
            float shore = exp(-max(0.0, fortBox) * 1.55);
            float volFoot = exp(-max(0.0, length(xz - vec2(-0.35, -13.7)) - 5.35) * 0.72);
            vec3 rimHot = mix(vec3(1.25, 0.28, 0.03), vec3(0.95, 0.38, 0.12), theme) * uBiome.z;
            lakeCol += rimHot * clamp(shore * 0.72 + volFoot * 0.60, 0.0, 1.0) * mix(0.88, 0.44, theme);
            vec3 col = mix(lakeCol, lHorizon, fog);
            col += lMieTint * lMie * smoothstep(-3.0, -13.0, xz.y) * fog * mix(0.30, 0.10, theme);
            col = displayColor(col * mix(1.08, 0.90, theme));
            col *= mix(1.0, mix(0.76, 0.92, theme), vig);
            OUTPUT = vec4(col, 1.0);
            return;
          }
          vec3 darkZenith = vec3(0.042, 0.060, 0.105);
          vec3 darkHorizon = vec3(0.088, 0.125, 0.195);
          vec3 lightZenith = vec3(0.73, 0.77, 0.82);
          vec3 lightHorizon = vec3(0.87, 0.85, 0.80);
          vec3 zenith = mix(darkZenith, lightZenith, theme);
          vec3 horizon = mix(darkHorizon, lightHorizon, theme);
          // Analytic Rayleigh scattering gradient & directional Mie glow toward Spawn horizon.
          vec3 viewRay = normalize(vPosition - uEye);
          float elev = clamp(viewRay.y, 0.0, 1.0);
          float opticalDepth = 1.0 / (elev + 0.16);
          float rayleighPhase = 0.75 * (1.0 + viewRay.y * viewRay.y);
          float rayleighAmt = clamp((1.0 - exp(-opticalDepth * 0.19)) * rayleighPhase, 0.0, 1.0);
          vec3 rayleighCol = mix(vec3(0.055, 0.115, 0.245), vec3(0.76, 0.82, 0.90) * 0.18, theme);
          vec3 spawnDir = normalize(vec3(0.0, 0.04, -1.0));
          float mu = clamp(dot(viewRay, spawnDir), -1.0, 1.0);
          float mieG = 0.66;
          float mieDenom = max(1.0 + mieG * mieG - 2.0 * mieG * mu, 0.08);
          float miePhase = (1.0 - mieG * mieG) / (mieDenom * sqrt(mieDenom));
          float mieGlow = clamp(miePhase * 0.032, 0.0, 0.55);
          vec3 mieTint = mix(vec3(0.92, 0.30, 0.20) + uGold * 0.24, vec3(0.86, 0.64, 0.54), theme);
          if (vStyle.w < -5.5) {
            float h = clamp((vPosition.y + 0.42) / 6.5, 0.0, 1.0);
            float backWall = smoothstep(-14.0, -21.5, vPosition.z);
            vec3 skyCol = mix(horizon, zenith, smoothstep(0.0, 0.68, h));
            float bloom = exp(-h * 3.0);
            vec3 glowTint = mix(uGold * 0.22 + vec3(0.06, 0.11, 0.18), vec3(0.92, 0.87, 0.76) * 0.14, theme);
            skyCol += glowTint * bloom;
            // Analytic Rayleigh elevation gradient.
            skyCol += rayleighCol * rayleighAmt * (1.0 - smoothstep(0.55, 1.0, h)) * mix(0.58, 0.20, theme);
            // Soft centered horizon band behind the Spawn wall.
            float horizonBand = exp(-vPosition.x * vPosition.x * 0.0045) * exp(-h * 2.6);
            vec3 bandTint = mix(vec3(0.24, 0.11, 0.13) + uGold * 0.18, vec3(0.86, 0.80, 0.72) * 0.16, theme);
            skyCol += bandTint * horizonBand * backWall * mix(0.62, 0.30, theme);
            // Distant procedural vault chamber silhouettes: blurred pillars, arch ribs, cornice.
            float colPhase = abs(fract(vPosition.x / 3.8 + 0.5) - 0.5) * 2.0;
            float pillar = 1.0 - smoothstep(0.0, 0.26, colPhase);
            float archH = 0.28 + 0.24 * sqrt(max(0.0, 1.0 - colPhase * colPhase));
            float archBand = exp(-abs(h - archH) * 18.0) * 0.75;
            float cornice = exp(-abs(h - 0.14) * 26.0) * 0.55;
            float archMask = clamp(pillar * 0.58 * (1.0 - smoothstep(0.45, 0.92, h)) + archBand + cornice, 0.0, 1.0);
            vec3 archTint = mix(vec3(0.025, 0.036, 0.065), vec3(0.62, 0.65, 0.70), theme);
            skyCol = mix(skyCol, archTint, archMask * backWall * mix(0.26, 0.13, theme));
            // Subtle atmospheric beacon / pillar haze aligned with the 3 Spawn gate corridors.
            float d0 = vPosition.x + 4.5;
            float d1 = vPosition.x;
            float d2 = vPosition.x - 4.5;
            float shafts = exp(-d0 * d0 * 0.22) + exp(-d1 * d1 * 0.22) + exp(-d2 * d2 * 0.22);
            float shaftFade = exp(-h * 2.1) * smoothstep(0.0, 0.10, h + 0.04);
            vec3 beaconTint = mix(vec3(0.86, 0.24, 0.18) + uGold * 0.20, vec3(0.78, 0.42, 0.34), theme);
            skyCol += beaconTint * shafts * shaftFade * backWall * mix(0.24, 0.07, theme);
            // Analytic Mie directional glow aligned with the Spawn horizon.
            skyCol += mieTint * mieGlow * exp(-h * 2.4) * backWall * mix(0.42, 0.12, theme);
            skyCol *= mix(1.0, mix(0.68, 0.90, theme), vig);
            OUTPUT = vec4(skyCol, 1.0);
            return;
          }
          vec2 xz = vPosition.xz;
          float dist = length(xz);
          float fog = 1.0 - exp(-max(0.0, dist - 3.6) * 0.105);
          vec3 floorBase = mix(vec3(0.052, 0.075, 0.122), vec3(0.76, 0.77, 0.76), theme);
          vec3 col = mix(floorBase, horizon, fog);
          vec2 cell = abs(fract(xz / vec2(1.46, 1.33) + 0.5) - 0.5) * vec2(1.46, 1.33);
          float dLine = min(cell.x, cell.y);
          float lw = 0.015 + dist * 0.0022;
          float gridLine = 1.0 - smoothstep(lw * 0.35, lw, dLine);
          float arenaMask = smoothstep(2.35, 3.35, max(abs(xz.x), abs(xz.y) * 0.76));
          vec3 gridTint = mix(mix(vec3(0.20, 0.36, 0.54), uGold * 0.72, 0.30),
            mix(vec3(0.55, 0.56, 0.58), vec3(0.72, 0.64, 0.50), 0.35), theme);
          col = mix(col, gridTint, gridLine * (1.0 - fog) * mix(0.32, 0.24, theme) * (0.25 + 0.75 * arenaMask));
          float rim = exp(-max(0.0, max(abs(xz.x) - 2.48, abs(xz.y) - 3.34)) * 0.72);
          float spawnBias = smoothstep(0.0, -3.5, xz.y);
          float vaultBias = smoothstep(0.0, 3.5, xz.y);
          vec3 rimCol = mix(vec3(0.11, 0.22, 0.35), vec3(0.84, 0.80, 0.72), theme);
          rimCol += mix(vec3(0.26, 0.05, 0.04) * spawnBias + vec3(0.05, 0.22, 0.14) * vaultBias,
            vec3(0.10, 0.04, 0.03) * spawnBias + vec3(0.03, 0.09, 0.06) * vaultBias, theme);
          col += rimCol * rim * mix(0.24, 0.11, theme);
          // Soft Spawn-side horizon glow & 3-lane atmospheric haze bridging floor to back wall.
          float farSpawn = smoothstep(-3.0, -14.0, xz.y);
          float laneGlow = exp(-(xz.x + 1.46) * (xz.x + 1.46) * 0.42)
            + exp(-xz.x * xz.x * 0.42)
            + exp(-(xz.x - 1.46) * (xz.x - 1.46) * 0.42);
          vec3 farGlow = mix(vec3(0.66, 0.20, 0.16) * (0.45 + 0.55 * laneGlow * 0.5) + uGold * 0.16,
            vec3(0.76, 0.52, 0.44), theme);
          col += farGlow * farSpawn * (0.35 + 0.65 * fog) * mix(0.22, 0.07, theme);
          // Rayleigh & Mie horizon bridge on the distant floor behind Spawn.
          col += rayleighCol * rayleighAmt * fog * mix(0.24, 0.08, theme);
          col += mieTint * mieGlow * farSpawn * fog * mix(0.28, 0.08, theme);
          col *= mix(1.0, mix(0.68, 0.90, theme), vig);
          OUTPUT = vec4(col, 1.0);
          return;
        }
        float alpha = vStyle.z;
        if (vStyle.w < -3.5) {
          OUTPUT = vec4(displayColor(vColor * mix(1.12, 0.92, theme)), alpha);
          return;
        }
        if (vStyle.w < -2.5) {
          float falloff = 1.0 - smoothstep(0.0, 1.0, dot(vUv, vUv));
          float intensity = alpha * falloff * falloff * mix(1.0, 0.48, theme);
          OUTPUT = vec4(displayColor(vColor * vColor * 1.6) * intensity, 1.0);
          return;
        }
        if (vStyle.w < -1.5) alpha *= 1.0 - smoothstep(0.0, 1.0, length(vUv));
        OUTPUT = vec4(vColor, alpha);
        return;
      }
      float theme = uAppearance.x;
      vec3 normal = normalize(vNormal);
      vec3 tangent = normalize(vTangent);
      vec3 bitangent = normalize(cross(normal, tangent));
      vec2 uv = vUv * 1.38;
      vec3 n = normalize(mat3(tangent, bitangent, normal) * (SAMPLE(uNormals, uv).rgb * 2.0 - 1.0));
      vec3 v = normalize(uEye - vPosition);
      vec3 tint = vColor;
      if (vStyle.w > 2.5) {
        tint = mix(tint, uPanel, mix(0.08, 0.22, theme));
        float edge = smoothstep(0.43, 0.60, abs(vPosition.x - clamp(floor(vPosition.x / 1.46 + 0.5), -1.0, 1.0) * 1.46));
        tint *= mix(1.0, 0.80, edge);
      } else if (vStyle.w > 1.5) tint = mix(tint, uGold, 0.40);
      else if (vStyle.w > 0.5) tint = mix(tint, uPanel, mix(0.12, 0.34, theme));
      vec3 color = tint * SAMPLE(uAlbedo, uv).rgb;
      color *= color;
      vec2 maps = SAMPLE(uProperties, uv).rg;
      float metallic = vStyle.x * maps.y;
      float roughness = clamp(vStyle.y + (maps.x - 0.72) * 0.56, 0.24, 0.92);
      float isLava = step(0.5, uBiome.x) * (1.0 - step(1.5, uBiome.x));
      float isOcean = step(1.5, uBiome.x);
      float hemi = 0.5 + 0.5 * n.y;
      vec3 sky = mix(
        mix(vec3(0.60, 0.73, 0.94), vec3(0.72, 0.77, 0.86), theme),
        mix(vec3(0.58, 0.52, 0.64), vec3(0.76, 0.72, 0.74), theme),
        isLava
      );
      sky = mix(sky, mix(vec3(0.66, 0.84, 1.02), vec3(0.70, 0.86, 1.02), theme), isOcean);
      vec3 ground = mix(
        mix(vec3(0.27, 0.23, 0.27), vec3(0.42, 0.38, 0.33), theme),
        mix(vec3(0.44, 0.18, 0.10), vec3(0.56, 0.38, 0.30), theme),
        isLava
      );
      ground = mix(ground, mix(vec3(0.16, 0.36, 0.44), vec3(0.22, 0.44, 0.52), theme), isOcean);
      vec3 lit = mix(ground, sky, hemi) * color * mix(0.80, 0.69, theme) * (1.0 - 0.42 * metallic);
      lit += environment(reflect(-v, n), n, v, color, metallic, roughness, mix(theme, 0.65, isOcean));
      vec3 keyTint = mix(vec3(1.62, 1.52, 1.36), vec3(1.52, 1.48, 1.50), isLava);
      keyTint = mix(keyTint, mix(vec3(1.88, 1.76, 1.52), vec3(1.74, 1.64, 1.46), theme), isOcean);
      vec3 keyDir = normalize(mix(vec3(-0.48, 0.93, 0.33), vec3(0.48, 0.82, -0.32), isOcean));
      lit += directLight(n, v, keyDir, color, metallic, roughness) * keyTint;
      lit += pointLight(vec3(0.0, 0.85, -2.63), mix(vec3(2.5, 0.40, 0.27), vec3(2.8, 0.48, 0.20), isLava), n, v, color, metallic, roughness);
      lit += pointLight(vec3(0.0, 0.77, 2.73), uVaultLight * 1.65, n, v, color, metallic, roughness);
      for (int i = 0; i < ${POINT_LIGHTS}; i++) {
        vec4 source = uLightPosition[i];
        vec4 tint = uLightColor[i];
        if (tint.a > 0.0) {
          vec3 delta = source.xyz - vPosition;
          float attenuation = 1.0 - smoothstep(0.0, source.w * source.w, dot(delta, delta));
          lit += pointLight(source.xyz, tint.rgb * tint.a * attenuation, n, v, color, metallic, roughness);
        }
      }
      lit += color * vStyle.z;
      // Magma under-glow on low fortress cliffs & floating rock undersides (strictly disabled on vault & ocean).
      float lowRock = smoothstep(0.03, -0.38, vPosition.y) * clamp(0.68 - 0.65 * n.y, 0.0, 1.0) * isLava;
      lit += vec3(1.05, 0.28, 0.04) * lowRock * uBiome.z * mix(0.68, 0.34, theme);
      lit += vec3(1.0, 0.15, 0.045) * uAppearance.z * (0.2 + 0.6 * vStyle.z);
      lit += vec3(0.06, 0.47, 0.67) * uAppearance.w;
      float camDist = length(uEye - vPosition);
      float distFog = 1.0 - exp(-max(0.0, camDist - 5.2) * 0.135);
      float grazing = 1.0 - smoothstep(0.38, 0.88, abs(v.y));
      float farDepth = 0.35 + 0.65 * smoothstep(0.8, -3.2, vPosition.z);
      float emissiveKeep = 1.0 - clamp(vStyle.z * 0.85, 0.0, 0.75);
      float vaultAerial = clamp(distFog * (0.28 + 0.72 * grazing) * farDepth * emissiveKeep * mix(0.32, 0.22, theme), 0.0, 0.18);
      vec3 vaultAerialCol = mix(
        vec3(0.095, 0.135, 0.210) + vec3(0.06, 0.025, 0.02) * smoothstep(-0.5, -3.2, vPosition.z),
        vec3(0.84, 0.84, 0.82),
        theme
      );
      float lavaFog = (1.0 - exp(-max(0.0, camDist - 7.8) * 0.072)) * smoothstep(-4.0, -14.5, vPosition.z);
      float lavaAerial = clamp(lavaFog * emissiveKeep * mix(0.42, 0.38, theme), 0.0, 0.38);
      vec3 lavaAerialCol = displayColor(mix(vec3(0.18, 0.034, 0.012), vec3(0.64, 0.42, 0.30), theme) * mix(1.08, 0.90, theme));
      float oceanFog = (1.0 - exp(-max(0.0, camDist - 11.0) * 0.042)) * smoothstep(-5.5, -16.5, vPosition.z);
      float oceanAerial = clamp(oceanFog * emissiveKeep * mix(0.16, 0.14, theme), 0.0, 0.16);
      vec3 oceanAerialCol = displayColor(oceanSkyRadiance(vec3(-v.x, 0.02, -v.z), theme) * mix(1.04, 1.06, theme));
      float aerial = mix(vaultAerial, lavaAerial, isLava);
      aerial = mix(aerial, oceanAerial, isOcean);
      vec3 aerialCol = mix(vaultAerialCol, lavaAerialCol, isLava);
      aerialCol = mix(aerialCol, oceanAerialCol, isOcean);
      float exposure = mix(mix(1.12, 0.92, theme), mix(1.08, 1.00, theme), isOcean);
      vec3 finalRgb = mix(displayColor(lit * exposure), aerialCol, aerial);
      OUTPUT = vec4(finalRgb, uAppearance.y);
    }
  `;

  function createProgram(gl, isWebGL2) {
    const prefix = isWebGL2 ? "#version 300 es\n" : "";
    const vertexDialect = isWebGL2
      ? "#define ATTRIBUTE in\n#define VARYING out\n"
      : "#define ATTRIBUTE attribute\n#define VARYING varying\n";
    const fragmentDialect = isWebGL2
      ? "#define VARYING in\n#define SAMPLE texture\n#define OUTPUT pixelColor\nout mediump vec4 pixelColor;\n"
      : "#define VARYING varying\n#define SAMPLE texture2D\n#define OUTPUT gl_FragColor\n";
    const precision = "precision mediump float;\n";
    const shaders = [];
    const program = gl.createProgram();
    if (!program) throw new Error("WebGL program unavailable");
    try {
      const attach = (type, source) => {
        const shader = gl.createShader(type);
        if (!shader) throw new Error("WebGL shader unavailable");
        shaders.push(shader);
        gl.shaderSource(shader, source);
        gl.compileShader(shader);
        if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
        gl.attachShader(program, shader);
      };
      attach(gl.VERTEX_SHADER, prefix + precision + vertexDialect + VERTEX_SHADER);
      attach(gl.FRAGMENT_SHADER, prefix + precision + fragmentDialect + FRAGMENT_SHADER);
      ATTRIBUTES.forEach(([name], i) => gl.bindAttribLocation(program, i, name));
      gl.linkProgram(program);
      if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
      shaders.forEach((shader) => gl.detachShader(program, shader));
      return program;
    } catch (error) {
      gl.deleteProgram(program);
      throw error;
    } finally {
      shaders.forEach((shader) => gl.deleteShader(shader));
    }
  }

  function getContext(canvas) {
    const tryContext = (kind) => {
      try {
        return canvas.getContext(kind, CONTEXT_OPTIONS);
      } catch (_) {
        return null;
      }
    };
    const webgl2 = tryContext("webgl2");
    return webgl2 ? { gl: webgl2, isWebGL2: true } : { gl: tryContext("webgl"), isWebGL2: false };
  }

  function isSupported() {
    try {
      const { gl } = getContext(document.createElement("canvas"));
      return Boolean(gl && !gl.isContextLost());
    } catch (_) {
      return false;
    }
  }

  function mount(container, options = {}) {
    const canvas = container?.matches?.(".vd-3d-canvas") ? container : container?.querySelector?.(".vd-3d-canvas");
    const doc = canvas && canvas.ownerDocument;
    const view = doc && doc.defaultView;
    const lost = (reason) => options.onContextLost?.(reason);
    if (!view) {
      lost("canvas_unavailable");
      return null;
    }

    let gl;
    let program;
    let destroyed = false;
    let frame = null;
    let camera = null;
    let inverse = null;
    let aspect = 0;
    let camPreset = DEFAULT_PRESET;
    try {
      const savedPreset = options.initialPreset ?? view.localStorage?.getItem?.(CAM_STORAGE_KEY);
      camPreset = normalizePreset(savedPreset);
    } catch (_) {
      camPreset = normalizePreset(options.initialPreset);
    }
    let activeMap = DEFAULT_MAP;
    try {
      const savedMap = options.map ?? view.localStorage?.getItem?.(MAP_STORAGE_KEY);
      activeMap = normalizeMap(savedMap);
    } catch (_) {
      activeMap = normalizeMap(options.map);
    }
    let lavaAssets = null;
    let oceanAssets = null;
    let biomeEpoch = 0;
    let camZoom = clampZoom(options.initialZoom ?? DEFAULT_ZOOM);
    let camCurrentPose = null;
    let camFromPose = null;
    let camGoalPose = null;
    let camAnimStart = 0;
    let camAnimating = false;
    let hovered = null;
    let exam = {};
    let meta = {};
    let units = [];
    let effects = [];
    let dirtyMarkers = true;
    let cssWidth = 0;
    let cssHeight = 0;
    let ambientStart = -Infinity;
    const ambientDuration = 1080;
    let theme = {};
    const buffers = [];
    const textures = [];
    const cleanup = [];
    const reducedMotion = view.matchMedia?.("(prefers-reduced-motion: reduce)");
    const compactScreen = view.matchMedia?.("(max-width: 640px)");
    const isCompact = () => compactScreen?.matches ?? cssWidth <= 640;
    const now = () => view.performance?.now() ?? Date.now();
    const project = (x, y, z) => projectToScreen(camera?.viewProjection, cssWidth, cssHeight, x, y, z);
    const overlay = createOverlay(options.overlay || canvas.parentElement?.querySelector?.(".vd-3d-overlay"), project);

    const listen = (target, event, callback) => {
      target.addEventListener(event, callback);
      cleanup.push(() => target.removeEventListener(event, callback));
    };
    const watch = (media, callback) => {
      if (!media) return;
      if (media.addEventListener) listen(media, "change", callback);
      else if (media.addListener) {
        media.addListener(callback);
        cleanup.push(() => media.removeListener(callback));
      }
    };

    function cancelFrame() {
      if (frame !== null) view.cancelAnimationFrame(frame);
      frame = null;
    }

    function destroy() {
      if (destroyed) return;
      destroyed = true;
      cancelFrame();
      cleanup.forEach((dispose) => dispose());
      overlay.destroy();
      effects = [];
      if (gl) {
        buffers.forEach((buffer) => gl.deleteBuffer(buffer));
        textures.forEach((texture) => gl.deleteTexture(texture));
        if (program) {
          gl.useProgram(null);
          gl.deleteProgram(program);
        }
      }
    }

    function fail(reason) {
      if (destroyed) return;
      destroy();
      lost(reason);
    }

    function makeBuffer() {
      const buffer = gl.createBuffer();
      if (!buffer) throw new Error("WebGL buffer unavailable");
      buffers.push(buffer);
      return buffer;
    }

    function makeBatch() {
      return { vertex: makeBuffer(), index: makeBuffer(), count: 0 };
    }

    function upload(batch, mesh, usage) {
      gl.bindBuffer(gl.ARRAY_BUFFER, batch.vertex);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(mesh.vertices), usage);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, batch.index);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint16Array(mesh.indices), usage);
      batch.count = mesh.indices.length;
    }

    function draw(batch) {
      if (!batch.count) return;
      gl.bindBuffer(gl.ARRAY_BUFFER, batch.vertex);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, batch.index);
      let offset = 0;
      ATTRIBUTES.forEach(([, size], location) => {
        gl.vertexAttribPointer(location, size, gl.FLOAT, false, STRIDE * 4, offset * 4);
        offset += size;
      });
      gl.drawElements(gl.TRIANGLES, batch.count, gl.UNSIGNED_SHORT, 0);
    }

    try {
      listen(canvas, "webglcontextlost", () => fail("context_lost"));
      const context = getContext(canvas);
      gl = context.gl;
      if (!gl || gl.isContextLost()) {
        fail("webgl_unavailable");
        return null;
      }
      program = createProgram(gl, context.isWebGL2);
      gl.useProgram(program);
      const board = makeBatch();
      const atmoFloor = makeBatch();
      const atmoSky = makeBatch();
      const markers = makeBatch();
      const shadows = makeBatch();
      const glows = makeBatch();
      const combat = makeBatch();
      upload(board, buildBoard(), gl.STATIC_DRAW);
      const atmosphere = buildAtmosphere();
      upload(atmoFloor, atmosphere.floor, gl.STATIC_DRAW);
      upload(atmoSky, atmosphere.sky, gl.STATIC_DRAW);
      const models = Object.fromEntries(Object.keys(UNIT_SPECS).map((kind) => [kind, Object.fromEntries(
        Object.entries(buildUnit(kind)).filter(([, mesh]) => mesh.indices.length).map(([part, mesh]) => {
          const batch = makeBatch();
          upload(batch, mesh, gl.STATIC_DRAW);
          return [part, batch];
        }))]));
      ATTRIBUTES.forEach((_, i) => gl.enableVertexAttribArray(i));

      const textureSize = 64;
      const uploadTextureSet = (pixelSets) => pixelSets.map((pixels) => {
        const texture = gl.createTexture();
        if (!texture) throw new Error("WebGL texture unavailable");
        textures.push(texture);
        gl.bindTexture(gl.TEXTURE_2D, texture);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, textureSize, textureSize, 0, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
        gl.generateMipmap(gl.TEXTURE_2D);
        return texture;
      });
      const bindTextureSet = (set) => {
        for (let i = 0; i < 3; i += 1) {
          gl.activeTexture(gl.TEXTURE0 + i);
          gl.bindTexture(gl.TEXTURE_2D, set[i]);
        }
      };
      const vaultTextures = uploadTextureSet(buildTextures(textureSize));
      bindTextureSet(vaultTextures);
      gl.uniform1i(gl.getUniformLocation(program, "uAlbedo"), 0);
      gl.uniform1i(gl.getUniformLocation(program, "uProperties"), 1);
      gl.uniform1i(gl.getUniformLocation(program, "uNormals"), 2);

      const uniforms = Object.fromEntries(["uViewProjection", "uModel", "uRotation", "uPitch", "uEye", "uAppearance",
        "uBiome", "uGold", "uPanel", "uVaultLight", "uLightPosition[0]", "uLightColor[0]"]
        .map((name) => [name, gl.getUniformLocation(program, name)]));

      const ensureLavaAssets = () => {
        if (lavaAssets) return lavaAssets;
        const lavaBoard = makeBatch();
        upload(lavaBoard, buildLavaBoard(), gl.STATIC_DRAW);
        const volcano = buildLavaVolcano();
        const volcanoRock = makeBatch();
        const volcanoLava = makeBatch();
        upload(volcanoRock, volcano.rockMesh, gl.STATIC_DRAW);
        upload(volcanoLava, volcano.lavaMesh, gl.STATIC_DRAW);
        const rockSeeds = [0x524f4301, 0x524f4302, 0x524f4303];
        const rocks = rockSeeds.map((seed, idx) => {
          const batch = makeBatch();
          upload(batch, buildLavaRock(seed, 0.62 + idx * 0.05, 0.54 + (idx % 2) * 0.08, 0.58), gl.STATIC_DRAW);
          return batch;
        });
        const lavaTextures = uploadTextureSet(buildLavaTextures(textureSize));
        bindTextureSet(vaultTextures);
        lavaAssets = { board: lavaBoard, volcanoRock, volcanoLava, rocks, textures: lavaTextures };
        return lavaAssets;
      };
      const ensureOceanAssets = () => {
        if (oceanAssets) return oceanAssets;
        const oceanBoard = makeBatch();
        upload(oceanBoard, buildOceanBoard(), gl.STATIC_DRAW);
        const oceanWater = makeBatch();
        upload(oceanWater, buildOceanWater(), gl.STATIC_DRAW);
        const dragonMeshes = buildSeaDragon();
        const dragonHead = makeBatch();
        upload(dragonHead, dragonMeshes.head, gl.STATIC_DRAW);
        const dragonSegs = dragonMeshes.segments.map((seg) => {
          const batch = makeBatch();
          upload(batch, seg, gl.STATIC_DRAW);
          return batch;
        });
        const dragonTail = makeBatch();
        upload(dragonTail, dragonMeshes.tail, gl.STATIC_DRAW);
        const splashRing = makeBatch();
        upload(splashRing, buildSplashRing(), gl.STATIC_DRAW);
        const oceanTextures = uploadTextureSet(buildOceanTextures(textureSize));
        bindTextureSet(vaultTextures);
        oceanAssets = {
          board: oceanBoard,
          water: oceanWater,
          dragonHead,
          dragonSegs,
          dragonTail,
          splashRing,
          textures: oceanTextures,
        };
        return oceanAssets;
      };
      const shouldAnimateBiome = () => Boolean(MAP_SPECS[activeMap]?.animated) && !doc.hidden && !reducedMotion?.matches;
      biomeEpoch = now();
      if (activeMap === "lava") ensureLavaAssets();
      else if (activeMap === "ocean") ensureOceanAssets();
      const lightPositions = new Float32Array(POINT_LIGHTS * 4);
      const lightColors = new Float32Array(POINT_LIGHTS * 4);
      gl.enable(gl.DEPTH_TEST);
      gl.enable(gl.CULL_FACE);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
      if (gl.getError() !== gl.NO_ERROR) throw new Error("WebGL initialization failed");

      const scheme = view.matchMedia?.("(prefers-color-scheme: light)");
      const setTheme = (tokens = {}) => {
        theme = tokens;
        requestDraw();
      };
      const readTheme = () => {
        const tokens = options.getThemeTokens?.();
        if (tokens) {
          setTheme(tokens);
          return;
        }
        const lightClass = [doc.documentElement, doc.body].some((el) => el?.matches?.(
          ".light, [data-ci-theme='light'], [data-theme='light'], [data-work-theme='light']"
        ));
        setTheme({ isLight: Boolean(scheme?.matches || lightClass) });
      };
      const rgb = (color, fallback) => color ? [color.r / 255, color.g / 255, color.b / 255] : fallback;

      function setModel(x = 0, y = 0, z = 0, scale = 1, yaw = 0, pitch = 0) {
        gl.uniform4f(uniforms.uModel, x, y, z, scale);
        gl.uniform2f(uniforms.uRotation, Math.cos(yaw), Math.sin(yaw));
        gl.uniform2f(uniforms.uPitch, Math.cos(pitch), Math.sin(pitch));
      }

      function setAppearance(opacity = 1, warning = 0, ghost = 0) {
        gl.uniform4f(uniforms.uAppearance, Number(Boolean(theme.isLight)), opacity, warning, ghost);
      }

      function poseFor(unit, time, ambient) {
        const moved = unit.previous && !reducedMotion?.matches ? clamp((time - unit.moveStart) / 190) : 1;
        const travel = 1 - (1 - moved) ** 3;
        const x = moved < 1 ? mix(unit.previous.x, unit.x, travel) : unit.x;
        const z = moved < 1 ? mix(unit.previous.z, unit.z, travel) : unit.z;
        const bob = unit.kind === "intruder" ? 0.038 * Math.sin(ambient * TAU * 2) * (1 - ambient) : 0;
        let y = bob;
        let recoil = 0;
        for (const fx of effects) {
          if (fx.lane !== unit.lane || unit.spec.enemy || unit.queued) continue;
          const p = clamp((time - fx.start) / fx.duration);
          if (fx.kind === "deploy" && fx.row === unit.row) y += 0.78 * (1 - p) ** 3;
          if (fx.kind === unit.kind && fx.sourceRow === unit.row) recoil = 0.19 * Math.sin(Math.PI * clamp(p * 3)) * (1 - p);
        }
        const danger = unit.hp / unit.maxHp <= 0.5 || (unit.spec.enemy && unit.row <= 1);
        const warning = danger ? 0.23 + 0.55 * Math.sin(ambient * TAU * 2) ** 2 * (1 - ambient) : 0;
        return { unit, x, y, z, recoil, warning, moved };
      }

      function drawUnit(pose, ambient, opacity = 1, ghost = 0) {
        const { unit, x, y, z, warning = 0, recoil = 0 } = pose;
        const model = models[unit.kind];
        const yaw = unit.spec.enemy ? Math.PI : 0;
        setAppearance(opacity, warning, ghost);
        setModel(x, y, z, unit.scale, yaw);
        draw(model.body);
        if (model.turret) {
          setModel(x, y, z + recoil * unit.scale, unit.scale, yaw);
          draw(model.turret);
        }
        if (model.radar) {
          setModel(x, y, z + recoil * unit.scale, unit.scale, yaw + TAU * ambient);
          draw(model.radar);
        }
      }

      const getCameraState = () => ({
        preset: camPreset,
        zoom: camZoom,
        minZoom: MIN_ZOOM,
        maxZoom: MAX_ZOOM,
        defaultZoom: DEFAULT_ZOOM,
      });

      const notifyCamera = () => {
        options.onCameraChange?.(getCameraState());
      };

      const clonePose = (cam) => ({
        eye: [...cam.eye],
        target: [...cam.target],
        fov: cam.fov,
      });

      const applyGoalCamera = (immediate = false) => {
        if (!aspect) return;
        const targetCam = cameraFor(aspect, camPreset, camZoom);
        const goalPose = clonePose(targetCam);
        if (immediate || !camCurrentPose || reducedMotion?.matches || doc.hidden) {
          camCurrentPose = goalPose;
          camFromPose = null;
          camGoalPose = goalPose;
          camAnimating = false;
          camera = targetCam;
          inverse = mat4.invert(camera.viewProjection);
        } else {
          camFromPose = clonePose(camCurrentPose);
          camGoalPose = goalPose;
          camAnimStart = now();
          camAnimating = true;
        }
        requestDraw();
      };

      const setPreset = (preset, immediate = false) => {
        const next = normalizePreset(preset);
        camPreset = next;
        try { view.localStorage?.setItem?.(CAM_STORAGE_KEY, camPreset); } catch (_) {}
        applyGoalCamera(Boolean(immediate));
        notifyCamera();
      };

      const setZoom = (value, immediate = false) => {
        const next = clampZoom(value);
        const changed = Math.abs(next - camZoom) > 1e-4;
        camZoom = next;
        if (changed || immediate) applyGoalCamera(Boolean(immediate));
        notifyCamera();
        return changed;
      };

      const zoomBy = (delta) => setZoom(camZoom + Number(delta || 0));
      const resetZoom = () => setZoom(DEFAULT_ZOOM);
      const getMap = () => activeMap;
      const setMap = (mapId) => {
        if (destroyed) return activeMap;
        const next = normalizeMap(mapId);
        activeMap = next;
        try { view.localStorage?.setItem?.(MAP_STORAGE_KEY, activeMap); } catch (_) {}
        if (activeMap === "lava") {
          ensureLavaAssets();
          biomeEpoch = now();
        } else if (activeMap === "ocean") {
          ensureOceanAssets();
          biomeEpoch = now();
        }
        options.onMapChange?.(activeMap);
        requestDraw();
        return activeMap;
      };

      function renderFrame(time) {
        frame = null;
        if (doc.hidden || !camera || !cssWidth || !cssHeight) return;
        if (gl.isContextLost()) {
          fail("context_lost");
          return;
        }
        try {
          if (camAnimating && camFromPose && camGoalPose) {
            const t = reducedMotion?.matches ? 1 : clamp((time - camAnimStart) / CAM_ANIM_MS);
            const eased = 1 - (1 - t) ** 3;
            camCurrentPose = {
              eye: [0, 1, 2].map((i) => mix(camFromPose.eye[i], camGoalPose.eye[i], eased)),
              target: [0, 1, 2].map((i) => mix(camFromPose.target[i], camGoalPose.target[i], eased)),
              fov: mix(camFromPose.fov, camGoalPose.fov, eased),
            };
            camera = buildCameraFromPose(aspect, camCurrentPose, camPreset, camZoom);
            inverse = mat4.invert(camera.viewProjection);
            if (t >= 1) {
              camCurrentPose = clonePose(camGoalPose);
              camFromPose = null;
              camAnimating = false;
            }
          }
          if (dirtyMarkers) {
            upload(markers, buildMarkers(exam, meta, hovered, units), gl.DYNAMIC_DRAW);
            dirtyMarkers = false;
          }
          effects = effects.filter((fx) => time - fx.start < fx.duration);
          const ambient = reducedMotion?.matches ? 1 : clamp((time - ambientStart) / ambientDuration);
          const poses = new Map(units.map((unit) => [unit.key, poseFor(unit, time, ambient)]));
          const shadowMesh = new Mesh();
          const fxMesh = new Mesh();
          const glowMesh = new Mesh();
          const lights = [];
          const compact = isCompact();
          const hp = Number(exam.vault_hp ?? 10);
          const isLava = activeMap === "lava";
          const isOcean = activeMap === "ocean";
          const biomeId = MAP_SPECS[activeMap]?.biomeId ?? 0;
          const animateBiome = shouldAnimateBiome();
          const cycle = (isLava || isOcean) && animateBiome ? (((time - biomeEpoch) * 0.001) % BIOME_CYCLE_SEC) / BIOME_CYCLE_SEC : 0;
          const pulse = isLava ? (0.86 + 0.14 * Math.sin(cycle * TAU * 32)) : 1;
          for (const pose of poses.values()) addShadow(shadowMesh, pose.unit, pose);
          addAmbientGlow(glowMesh, camera, poses, hp, ambient, isLava, pulse);
          for (const fx of effects) {
            drawCombatFx(fxMesh, glowMesh, fx, clamp((time - fx.start) / fx.duration), lights, compact, camera.eye);
          }
          upload(shadows, shadowMesh, gl.DYNAMIC_DRAW);
          upload(combat, fxMesh, gl.DYNAMIC_DRAW);
          upload(glows, glowMesh, gl.DYNAMIC_DRAW);
          const light = Boolean(theme.isLight);
          const clear = isOcean
            ? (light ? [0.34, 0.68, 0.94] : [0.22, 0.56, 0.88])
            : isLava
              ? (light ? [0.60, 0.59, 0.65] : [0.065, 0.050, 0.105])
              : (light ? [0.73, 0.77, 0.82] : [0.042, 0.060, 0.105]);
          gl.clearColor(...clear, 1);
          gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
          gl.uniformMatrix4fv(uniforms.uViewProjection, false, camera.viewProjection);
          gl.uniform3fv(uniforms.uEye, camera.eye);
          gl.uniform4f(uniforms.uBiome, biomeId, cycle, pulse, 0);
          gl.uniform3fv(uniforms.uGold, rgb(theme.gold, [0.87, 0.72, 0.42]));
          gl.uniform3fv(uniforms.uPanel, rgb(theme.panel, light ? [0.85, 0.89, 0.95] : [0.15, 0.21, 0.34]));
          const damaged = hp <= Number(exam.max_vault_hp || 10) * 0.3;
          gl.uniform3fv(uniforms.uVaultLight, damaged ? [1.0, 0.31, 0.17] : [0.51, 0.95, 0.54]);
          lightPositions.fill(0);
          lightColors.fill(0);
          lights.sort((a, b) => b.strength - a.strength).slice(0, POINT_LIGHTS).forEach((source, i) => {
            lightPositions.set([...source.position, source.range], i * 4);
            lightColors.set([...source.color, source.strength], i * 4);
          });
          gl.uniform4fv(uniforms["uLightPosition[0]"], lightPositions);
          gl.uniform4fv(uniforms["uLightColor[0]"], lightColors);
          setModel();
          setAppearance();
          gl.disable(gl.DEPTH_TEST);
          gl.depthMask(false);
          gl.disable(gl.CULL_FACE);
          draw(atmoSky);
          gl.enable(gl.DEPTH_TEST);
          gl.depthMask(true);
          gl.enable(gl.CULL_FACE);
          if (isOcean) {
            const assets = ensureOceanAssets();
            // Opaque oceanWater keeps depthMask(true) so submerged sea dragon segments occlude cleanly.
            setModel();
            setAppearance();
            draw(assets.water);
            bindTextureSet(assets.textures);
            setModel();
            setAppearance();
            draw(assets.board);
            const dragon = seaDragonState(cycle);
            for (const part of dragon.parts) {
              if (!part.visible) continue;
              setModel(part.x, part.y, part.z, part.scale, part.yaw, part.pitch);
              setAppearance();
              if (part.index === 0) draw(assets.dragonHead);
              else if (part.index === 7) draw(assets.dragonTail);
              else draw(assets.dragonSegs[part.index - 1]);
            }
            // Reset uPitch back to (1, 0) and restore vaultTextures before splash rings, markers, and units.
            setModel();
            setAppearance();
            bindTextureSet(vaultTextures);
            if (dragon.splashes.length) {
              gl.enable(gl.BLEND);
              gl.depthMask(false);
              gl.disable(gl.CULL_FACE);
              for (const sp of dragon.splashes) {
                setModel(sp.x, sp.y, sp.z, sp.scale, sp.yaw, 0);
                setAppearance(sp.alpha);
                draw(assets.splashRing);
              }
              gl.enable(gl.CULL_FACE);
              gl.depthMask(true);
              gl.disable(gl.BLEND);
              setModel();
              setAppearance();
            }
          } else {
            draw(atmoFloor);
            if (isLava) {
              const assets = ensureLavaAssets();
              bindTextureSet(assets.textures);
              setModel();
              setAppearance();
              draw(assets.volcanoRock);
              gl.disable(gl.CULL_FACE);
              draw(assets.volcanoLava);
              gl.enable(gl.CULL_FACE);
              for (const rock of LAVA_ROCK_LAYOUT) {
                const bob = Math.sin(cycle * TAU * rock.bobCycles + rock.phase) * rock.ampY;
                const dx = Math.cos(cycle * TAU * rock.driftCycles + rock.phase) * rock.ampDrift;
                const dz = Math.sin(cycle * TAU * rock.driftCycles + rock.phase * 1.3) * rock.ampDrift;
                const yaw = rock.phase + Math.sin(cycle * TAU * rock.yawCycles + rock.phase) * rock.yawAmp;
                setModel(rock.x + dx, rock.y + bob, rock.z + dz, rock.scale, yaw);
                draw(assets.rocks[rock.variant]);
              }
              setModel();
              setAppearance();
              draw(assets.board);
              bindTextureSet(vaultTextures);
            } else {
              bindTextureSet(vaultTextures);
              draw(board);
            }
          }
          draw(markers);
          gl.enable(gl.BLEND);
          gl.depthMask(false);
          draw(shadows);
          gl.depthMask(true);
          gl.disable(gl.BLEND);
          for (const pose of poses.values()) if (!pose.unit.queued) drawUnit(pose, ambient);
          gl.enable(gl.BLEND);
          gl.depthMask(false);
          for (const pose of poses.values()) if (pose.unit.queued) drawUnit(pose, ambient, 0.52, 0.16);
          const ghost = ghostAt(units, meta, hovered);
          if (ghost) drawUnit({ unit: ghost, x: ghost.x, y: 0, z: ghost.z }, ambient, 0.35, 0.55);
          setModel();
          setAppearance();
          gl.disable(gl.CULL_FACE);
          draw(combat);
          // Screen-add the premultiplied halo while keeping bright pixels below clipping.
          gl.blendFunc(gl.ONE_MINUS_DST_COLOR, gl.ONE);
          draw(glows);
          gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
          gl.enable(gl.CULL_FACE);
          gl.depthMask(true);
          gl.disable(gl.BLEND);
          overlay.draw(poses, time, cssWidth, cssHeight);
          if (shouldAnimateBiome() || camAnimating || effects.length || ambient < 1 || [...poses.values()].some((pose) => pose.moved < 1)) requestDraw();
        } catch (_) {
          fail("render_failed");
        }
      }

      function requestDraw() {
        if (!destroyed && !doc.hidden && camera && cssWidth && cssHeight && frame === null) {
          frame = view.requestAnimationFrame(renderFrame);
        }
      }

      function resize() {
        if (destroyed) return;
        const rect = canvas.getBoundingClientRect();
        cssWidth = rect.width;
        cssHeight = rect.height;
        if (!cssWidth || !cssHeight) {
          cancelFrame();
          return;
        }
        const dpr = adaptiveDpr(view.devicePixelRatio, isCompact());
        const width = Math.max(1, Math.round(rect.width * dpr));
        const height = Math.max(1, Math.round(rect.height * dpr));
        if (canvas.width !== width) canvas.width = width;
        if (canvas.height !== height) canvas.height = height;
        if (aspect !== width / height) {
          aspect = width / height;
          camera = cameraFor(aspect, camPreset, camZoom);
          camCurrentPose = clonePose(camera);
          camGoalPose = clonePose(camera);
          camFromPose = null;
          camAnimating = false;
          inverse = mat4.invert(camera.viewProjection);
        }
        gl.viewport(0, 0, width, height);
        requestDraw();
      }

      function cellAt(event) {
        if (meta.interactive === false) return null;
        const rect = canvas.getBoundingClientRect();
        if (!rect.width || !rect.height) return null;
        const x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
        const y = 1 - ((event.clientY - rect.top) / rect.height) * 2;
        return pickCell(inverse, x, y);
      }

      function hover(cell) {
        if (cell?.lane === hovered?.lane && cell?.row === hovered?.row) return;
        hovered = cell;
        dirtyMarkers = true;
        options.onCellHover?.(cell?.lane ?? null, cell?.row ?? null);
        requestDraw();
      }

      const updateState = (examState, uiMeta = {}) => {
        if (destroyed) return;
        const time = now();
        exam = examState || {};
        meta = uiMeta;
        if (meta.interactive === false) hover(null);
        else if (hovered) options.onCellHover?.(hovered.lane, hovered.row);
        const previous = new Map(units.map((unit) => [unit.key, unit]));
        units = layoutUnits(exam, meta);
        for (const unit of units) {
          const old = previous.get(unit.key);
          if (!old) continue;
          if (old.x !== unit.x || old.z !== unit.z) {
            const { x, z } = poseFor(old, time, 1);
            unit.previous = { x, z };
            unit.moveStart = time;
          } else if (time - old.moveStart < 190) {
            unit.previous = old.previous;
            unit.moveStart = old.moveStart;
          }
        }
        // Ambient motion settles after a state update so the viewport uses no idle frames.
        if (!doc.hidden && units.some((unit) => unit.kind === "sentinel" || unit.kind === "intruder"
          || unit.hp / unit.maxHp <= 0.5 || (unit.spec.enemy && unit.row <= 1))) ambientStart = time;
        overlay.sync(units);
        dirtyMarkers = true;
        requestDraw();
      };

      const clearFx = () => {
        if (destroyed) return;
        effects = [];
        overlay.clearFx();
        requestDraw();
      };

      const settleMotion = () => {
        ambientStart = -Infinity;
        for (const unit of units) unit.previous = null;
        if (camAnimating && camGoalPose && aspect) {
          camCurrentPose = clonePose(camGoalPose);
          camFromPose = null;
          camAnimating = false;
          camera = buildCameraFromPose(aspect, camCurrentPose, camPreset, camZoom);
          inverse = mat4.invert(camera.viewProjection);
        }
        clearFx();
      };

      const playFx = (events, phase = {}) => {
        if (destroyed || doc.hidden || reducedMotion?.matches) return;
        clearFx();
        effects = makeFx(events, now(), phase?.duration, isCompact());
        overlay.addFloats(effects, phase, units);
        requestDraw();
      };

      let pinchDist = 0;
      const touchDist = (touches) => Math.hypot(
        touches[0].clientX - touches[1].clientX,
        touches[0].clientY - touches[1].clientY
      );
      const onWheel = (event) => {
        if (isCompact() || !Number.isFinite(event.deltaY) || event.deltaY === 0) return;
        const nextZoom = clampZoom(camZoom + (event.deltaY < 0 ? 0.10 : -0.10));
        if (Math.abs(nextZoom - camZoom) > 1e-4) {
          event.preventDefault();
          setZoom(nextZoom);
        }
      };
      const onTouchStart = (event) => {
        if (event.touches?.length === 2) pinchDist = touchDist(event.touches);
      };
      const onTouchMove = (event) => {
        if (event.touches?.length !== 2 || !(pinchDist > 0)) return;
        const dist = touchDist(event.touches);
        const ratio = dist / pinchDist;
        if (Math.abs(ratio - 1) > 0.025) {
          event.preventDefault();
          pinchDist = dist;
          setZoom(camZoom * ratio);
        }
      };
      const onTouchEnd = () => {
        pinchDist = 0;
      };
      canvas.addEventListener("wheel", onWheel, { passive: false });
      cleanup.push(() => canvas.removeEventListener("wheel", onWheel));
      canvas.addEventListener("touchstart", onTouchStart, { passive: true });
      cleanup.push(() => canvas.removeEventListener("touchstart", onTouchStart));
      canvas.addEventListener("touchmove", onTouchMove, { passive: false });
      cleanup.push(() => canvas.removeEventListener("touchmove", onTouchMove));
      listen(canvas, "touchend", onTouchEnd);
      listen(canvas, "touchcancel", onTouchEnd);

      listen(canvas, "pointermove", (event) => {
        if (event.pointerType !== "touch") hover(cellAt(event));
      });
      listen(canvas, "pointerleave", () => hover(null));
      listen(canvas, "pointercancel", () => hover(null));
      listen(canvas, "click", (event) => {
        const cell = cellAt(event);
        if (cell) options.onCellClick?.(cell.lane, cell.row);
      });
      listen(doc, "visibilitychange", () => {
        if (doc.hidden) {
          hover(null);
          settleMotion();
          cancelFrame();
        } else {
          resize();
        }
      });
      listen(view, "resize", resize);
      listen(view, "orientationchange", resize);
      if (view.ResizeObserver) {
        const observer = new view.ResizeObserver(resize);
        cleanup.push(() => observer.disconnect());
        observer.observe(canvas);
      }
      watch(scheme, readTheme);
      watch(compactScreen, resize);
      watch(reducedMotion, () => {
        settleMotion();
        requestDraw();
      });
      if (view.MutationObserver) {
        const observer = new view.MutationObserver(readTheme);
        cleanup.push(() => observer.disconnect());
        const settings = { attributes: true, attributeFilter: ["class", "style", "data-ci-theme", "data-theme", "data-work-theme"] };
        [doc.documentElement, doc.body].filter(Boolean).forEach((el) => observer.observe(el, settings));
      }
      readTheme();
      resize();
      notifyCamera();
      return {
        updateState, setTheme, resize, destroy, projectToScreen: project, playFx, clearFx,
        triggerFx: (event, phase) => playFx([event], phase),
        setPreset, setZoom, zoomBy, resetZoom, getCameraState,
        setMap, getMap,
      };
    } catch (_) {
      fail("initialization_failed");
      return null;
    }
  }

  if (typeof window !== "undefined") {
    window.VaultDefense3D = {
      isSupported, mount, CAMERA_PRESETS, MIN_ZOOM, MAX_ZOOM, DEFAULT_ZOOM, ZOOM_STEP,
      MAPS: MAP_SPECS, DEFAULT_MAP, MAP_STORAGE_KEY, normalizeMap,
      buildLavaBoard, buildLavaVolcano, buildLavaRock, LAVA_ROCK_LAYOUT,
      buildOceanBoard, buildOceanWater, buildSeaDragon, buildSplashRing,
      buildOceanTextures, seaDragonState, oceanWaveHeight, oceanWaveMask,
      cameraFor, pickCell, projectToScreen, cellCenter,
    };
  }
})();
