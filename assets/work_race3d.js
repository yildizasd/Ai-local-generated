(() => {
    "use strict";
    if (window.WorkRace3D) return;

    const START = -12.45;
    const LINE = 11.75;
    const RADIUS = 0.43;
    const RUN = LINE - RADIUS - START;
    const LANE_WIDTH = 1.58;
    const LANE_Z = Array.from({length: 6}, (_, i) => (i - 2.5) * LANE_WIDTH);
    const WHITE = [1, 1, 1];
    const GOLD = [1, 0.76, 0.29];
    const UP = [0, 1, 0];
    const PALETTES = {
        classic: {sky: [0.20, 0.43, 0.70], haze: [0.87, 0.66, 0.46], sun: [0.53, 0.31, -0.79], mist: 0.010},
        grass: {sky: [0.17, 0.53, 0.81], haze: [0.71, 0.80, 0.64], sun: [0.58, 0.34, -0.74], mist: 0.013},
        pool: {sky: [0.08, 0.47, 0.83], haze: [0.59, 0.84, 0.88], sun: [0.48, 0.35, -0.80], mist: 0.009},
    };

    function rgb(hex) {
        const value = Number.parseInt(hex.slice(1), 16);
        return [value >> 16, value >> 8 & 255, value & 255].map((channel) => channel / 255);
    }

    function random(seed) {
        return () => {
            seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
            return seed / 4294967296;
        };
    }

    const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    const normalize = (v) => {
        const length = Math.hypot(...v);
        return v.map((axis) => axis / length);
    };

    function cameraFor(aspect, {camera: preset, arena, elapsed, lanes, reduced}) {
        const compact = aspect < 1.45;
        const follow = lanes.reduce((total, lane) => total + lane.position, 0) / lanes.length;
        const center = preset === "chase" && !reduced ? (follow - 0.38) * 3.8 : 0.3;
        const transition = Math.min(1, elapsed / 850);
        const idle = arena === "classic" ? 1 - transition ** 2 * (3 - 2 * transition) : 0;
        const target = [center, (compact ? -1.45 : 0.76) + idle * 2.1, compact ? 1.15 : -0.55];
        const offset = {
            iso: [7.5, compact ? 27 : 18, 24],
            side: [0, compact ? 22 : 15, 26],
            chase: [-12, compact ? 24 : 16, 21],
        }[preset] || [7.5, 18, 24];
        offset[1] *= 1 - idle * 0.24;
        offset[2] += idle * 3.5;
        const eye = target.map((axis, i) => axis + offset[i]);
        const back = normalize(offset);
        const right = normalize(cross(UP, back));
        const up = cross(back, right);
        const halfWidth = Math.max(preset === "chase" ? 18.3 : 18.0, aspect * 8.2) + idle * 0.65;
        const halfHeight = halfWidth / aspect;
        const viewProjection = new Float32Array([
            right[0] / halfWidth, up[0] / halfHeight, -back[0] / 70, 0,
            right[1] / halfWidth, up[1] / halfHeight, -back[1] / 70, 0,
            right[2] / halfWidth, up[2] / halfHeight, -back[2] / 70, 0,
            -dot(right, target) / halfWidth, -dot(up, target) / halfHeight,
            dot(back, eye) / 70, 1,
        ]);
        const screen = (point) => [
            (1 + (dot(right, point) - dot(right, target)) / halfWidth) * 50,
            (1 - (dot(up, point) - dot(up, target)) / halfHeight) * 50,
        ];
        return {eye, viewProjection, screen};
    }

    class Mesh {
        constructor() {
            this.vertices = [];
            this.indices = [];
        }

        vertex(position, normal, uv, color) {
            const index = this.vertices.length / 11;
            this.vertices.push(...position, ...normal, ...uv, ...color);
            return index;
        }

        quad(points, normal, color, uv = [[0, 0], [1, 0], [1, 1], [0, 1]]) {
            const base = this.vertex(points[0], normal, uv[0], color);
            for (let i = 1; i < 4; i++) this.vertex(points[i], normal, uv[i], color);
            this.indices.push(base, base + 1, base + 2, base, base + 2, base + 3);
        }

        box(x, y, z, w, h, d, color = WHITE) {
            const a = x - w / 2, b = x + w / 2;
            const c = y - h / 2, e = y + h / 2;
            const f = z - d / 2, g = z + d / 2;
            this.quad([[a, e, f], [b, e, f], [b, e, g], [a, e, g]], UP, color);
            this.quad([[a, c, g], [b, c, g], [b, c, f], [a, c, f]], [0, -1, 0], color);
            this.quad([[a, c, g], [b, c, g], [b, e, g], [a, e, g]], [0, 0, 1], color);
            this.quad([[b, c, f], [a, c, f], [a, e, f], [b, e, f]], [0, 0, -1], color);
            this.quad([[b, c, g], [b, c, f], [b, e, f], [b, e, g]], [1, 0, 0], color);
            this.quad([[a, c, f], [a, c, g], [a, e, g], [a, e, f]], [-1, 0, 0], color);
        }

        ground(x0, x1, z0, z1, nx, nz, height, color = WHITE) {
            const base = this.vertices.length / 11;
            const tint = typeof color === "function" ? color : () => color;
            for (let j = 0; j <= nz; j++) {
                const z = z0 + (z1 - z0) * j / nz;
                for (let i = 0; i <= nx; i++) {
                    const x = x0 + (x1 - x0) * i / nx;
                    const y = height(x, z);
                    const normal = normalize([y - height(x + 0.06, z), 0.06, y - height(x, z + 0.06)]);
                    this.vertex([x, y, z], normal, [x, z], tint(x, z));
                    if (i < nx && j < nz) {
                        const a = base + j * (nx + 1) + i;
                        const b = a + nx + 1;
                        this.indices.push(a, a + 1, b, b, a + 1, b + 1);
                    }
                }
            }
        }

        sphere(x, y, z, rx, ry, rz, color = WHITE, slices = 24, rows = 15) {
            const base = this.vertices.length / 11;
            for (let j = 0; j <= rows; j++) {
                const latitude = j * Math.PI / rows;
                const ring = Math.sin(latitude);
                for (let i = 0; i <= slices; i++) {
                    const angle = i * Math.PI * 2 / slices;
                    const normal = [Math.cos(angle) * ring, Math.cos(latitude), Math.sin(angle) * ring];
                    const [dx, dy, dz] = normal;
                    this.vertex([x + dx * rx, y + dy * ry, z + dz * rz],
                        normalize([dx / rx, dy / ry, dz / rz]), [i / slices, j / rows], color);
                    if (i < slices && j < rows) {
                        const a = base + j * (slices + 1) + i;
                        const b = a + slices + 1;
                        this.indices.push(a, b, a + 1, a + 1, b, b + 1);
                    }
                }
            }
        }
    }

    function mark(mesh, x, z, y, dx, dz, width, color) {
        const length = Math.hypot(dx, dz);
        const a = dz * width / length / 2;
        const b = -dx * width / length / 2;
        mesh.quad([[x + a, y, z + b], [x + dx + a, y, z + dz + b],
            [x + dx - a, y, z + dz - b], [x - a, y, z - b]], UP, color);
    }

    function digit(mesh, number, x, y, z, color) {
        const segments = [[-0.19, -0.27, 0.38, 0], [0.19, -0.27, 0, 0.27], [0.19, 0, 0, 0.27],
            [-0.19, 0.27, 0.38, 0], [-0.19, 0, 0, 0.27], [-0.19, -0.27, 0, 0.27], [-0.19, 0, 0.38, 0]];
        const lit = ["", "12", "01346", "01236", "1256", "02356", "023456"];
        for (const index of lit[number]) {
            const [sx, sz, dx, dz] = segments[index];
            mark(mesh, x + sx, z + sz, y, dx, dz, 0.09, color);
        }
    }

    function buildArena(name, lanes) {
        const meshes = new Map();
        const mesh = (material) => {
            if (!meshes.has(material)) meshes.set(material, new Mesh());
            return meshes.get(material);
        };
        const randomValue = random(641);
        const grass = name === "grass";
        const pool = name === "pool";
        const solid = mesh("solid");
        const field = mesh(pool ? "deck" : grass ? "lawn" : "track");
        const edge = pool ? rgb("#f1eee0") : grass ? rgb("#987148") : rgb("#424952");
        const ivory = rgb(pool ? "#fff3cb" : "#f9e8c8");

        const groundColor = pool ? rgb("#99aba1") : grass ? rgb("#55723f") : rgb("#3d5750");
        const groundTint = (x, z) => {
            const patch = Math.sin(x * 0.44 + z * 0.32) * Math.cos(z * 0.47 - x * 0.12)
                + 0.35 * Math.sin(x * 0.82 - z * 0.62);
            return groundColor.map((channel, i) => channel * (1 + patch * (i === 0 ? 0.15 : 0.10)));
        };
        mesh("surround").ground(-43, 43, grass ? -12.7 : -10.8, 42, 44, 29, (x, z) => {
            const rise = Math.max(0, Math.min(1, (-z - 8) / 6));
            return -0.72 + rise * (Math.sin(x * 0.25) * 0.38 + Math.sin(z * 0.7 + x * 0.16) * 0.29);
        }, grass || pool ? groundTint : groundColor);
        solid.box(0.5, -0.54, 0, 32, 0.56, 11.9, pool ? rgb("#366c72") : rgb("#333c35"));

        if (pool) {
            for (const z of [-5.58, 5.58]) {
                field.box(0.5, -0.03, z, 32, 0.48, 1.22);
                solid.box(0.5, 0.21, z * 0.894, 32, 0.16, 0.28, edge);
            }
            for (const x of [-14.72, 15.74]) {
                field.box(x, -0.03, 0, 1.80, 0.48, 10.2);
                solid.box(x < 0 ? -13.83 : 14.87, 0.21, 0, 0.24, 0.16, 10.2, edge);
            }
            const tile = mesh("tile");
            tile.ground(-13.78, 14.82, -4.98, 4.98, 22, 8, () => -0.56);
            for (const z of [4.98, -4.98]) tile.box(0.52, -0.22, z, 28.6, 0.70, 0.12);
            for (const x of [-13.84, 14.88]) tile.box(x, -0.22, 0, 0.12, 0.70, 10.0);
            mesh("water").ground(-13.72, 14.78, -4.92, 4.92, 145, 57, () => 0.02);
        } else {
            field.ground(-15.5, 16.5, -5.60, 5.60, grass ? 72 : 12, grass ? 24 : 8, () => 0);
            for (const z of [-5.62, 5.62]) {
                mesh(grass ? "wood" : "deck").box(0.5, 0.05, z, 32, 0.22, 0.48, grass ? WHITE : rgb("#747c80"));
                solid.box(0.5, 0.20, z, 32, 0.07, 0.12, edge);
            }
        }

        for (let boundary = 0; boundary <= 6; boundary++) {
            const z = (boundary - 3) * LANE_WIDTH;
            if (!pool) {
                solid.box(0.55, 0.017, z, 29.6, 0.027, grass ? 0.031 : 0.042, grass ? rgb("#c6cc91") : ivory);
            } else if (boundary > 0 && boundary < 6) {
                solid.box(0.52, 0.08, z, 28.4, 0.026, 0.034, rgb("#e5f9ee"));
                for (let i = 0; i < 50; i++) {
                    const tone = i < 6 || i >= 44 ? rgb("#f58653") : i % 5 < 2 ? ivory : rgb("#3f8cac");
                    solid.sphere(-13.4 + i * 0.566, 0.088, z, 0.24, 0.082, 0.091, tone, 7, 4);
                }
            }
        }

        LANE_Z.forEach((z, index) => {
            const accent = rgb(lanes[index].color);
            solid.box(START - 0.91, pool ? 0.18 : 0.13, z, 1.33, pool ? 0.62 : 0.25, 1.24, pool ? rgb("#e5ede4") : rgb("#3b4c54"));
            solid.box(START - 0.99, pool ? 0.48 : 0.27, z, 1.34, 0.11, 1.15, pool ? rgb("#284f75") : rgb("#202f35"));
            solid.box(START - 1.55, pool ? 0.48 : 0.27, z, 0.18, 0.14, 1.15, accent);
            solid.box(START - 0.16, pool ? 0.06 : 0.07, z, 0.40, 0.10, 1.16, accent);
            digit(solid, index + 1, START - 0.99, pool ? 0.545 : 0.332, z, ivory);
            if (!pool) {
                for (const x of [START + 0.39, START + 0.82]) {
                    mark(solid, x, z - 0.21, 0.022, 0.21, 0.21, 0.067, ivory);
                    mark(solid, x + 0.21, z, 0.022, -0.21, 0.21, 0.067, ivory);
                }
            }
        });

        if (!pool) solid.box(START + 0.28, 0.014, 0, 0.082, 0.024, 9.49, ivory);
        for (const z of [-5.13, 5.13]) {
            solid.box(LINE, 0.79, z, 0.38, 1.59, 0.38, rgb("#253c45"));
            solid.box(LINE, 0.18, z, 0.65, 0.35, 0.58, edge);
            solid.box(LINE, 1.51, z, 0.46, 0.27, 0.44, rgb("#e2bd67"));
        }
        solid.box(LINE, 1.62, 0, 0.35, 0.24, 10.60, rgb("#263b41"));
        for (let i = 0; i < 34; i++) {
            const z = -4.7 + i * 0.284;
            const a = i % 2 ? ivory : rgb("#263c42");
            const b = i % 2 ? rgb("#263c42") : ivory;
            solid.box(LINE + 0.08, 1.757, z, 0.16, 0.042, 0.287, a);
            solid.box(LINE - 0.08, 1.757, z, 0.16, 0.042, 0.287, b);
            if (!pool) {
                solid.box(LINE + 0.09, 0.023, z, 0.18, 0.034, 0.287, a);
                solid.box(LINE - 0.09, 0.023, z, 0.18, 0.034, 0.287, b);
            }
        }

        if (grass) {
            const fence = mesh("wood");
            for (const z of [-6, 5.93]) {
                for (let i = -7; i <= 7; i++) fence.box(i * 2.16, 0.23, z, 0.15, 0.71, 0.18);
                for (const y of [0.19, 0.47]) fence.box(0, y, z, 31, 0.10, 0.12);
            }
            for (let i = 0; i < 23; i++) {
                const x = -28 + i * 2.55;
                const z = -8.1 - randomValue() * 4.2;
                const h = 0.9 + randomValue() * 1.6;
                const tone = rgb(["#467457", "#628850", "#4d8045", "#788f4b"][i % 4]);
                solid.sphere(x, 0.08, z, 1.1 + randomValue(), h, 1.22, tone, 12, 8);
                solid.sphere(x + 0.59, -0.11, z + 0.44, 0.89, h * 0.57, 0.87, tone, 10, 6);
            }
        } else if (pool) {
            for (const x of [-14.1, -6.6, 1.3, 9.8, 16.0]) {
                solid.box(x, 0.56, -6.52, 0.16, 2.63, 0.16, rgb("#668d81"));
                const canopyColor = rgb(x < 0 ? "#2684bb" : "#e36c58");
                const canvasWhite = rgb("#fff5df");
                const canopyPoint = (angle, radius, height) => [
                    x + Math.cos(angle) * radius, height, -6.52 + Math.sin(angle) * radius * 0.86,
                ];
                for (let panel = 0; panel < 12; panel++) {
                    const a = panel * Math.PI / 6;
                    const b = (panel + 1) * Math.PI / 6;
                    const middle = (a + b) / 2;
                    const tone = panel % 2 ? canopyColor : canvasWhite;
                    const normal = normalize([Math.cos(middle) * 0.34, 1, Math.sin(middle) * 0.38]);
                    solid.quad([[x, 2.60, -6.52], canopyPoint(a, 0.86, 2.37),
                        canopyPoint(b, 0.86, 2.37), [x, 2.60, -6.52]], normal, tone);
                    solid.quad([canopyPoint(a, 0.86, 2.37), canopyPoint(a, 1.65, 1.99),
                        canopyPoint(b, 1.65, 1.99), canopyPoint(b, 0.86, 2.37)], normal, tone);
                    solid.quad([canopyPoint(a, 1.65, 1.99), canopyPoint(a, 1.62, 1.84),
                        canopyPoint(b, 1.62, 1.84), canopyPoint(b, 1.65, 1.99)],
                    [Math.cos(middle), 0, Math.sin(middle)], tone);
                }
                solid.box(x - 0.36, 0.04, -6.58, 1.55, 0.28, 0.57, rgb("#6d9ca4"));
            }
            for (const x of [-10, 5, 18]) {
                solid.box(x, 1.11, -9.55, 0.20, 3.65, 0.25, rgb("#978e59"));
                for (let i = 0; i < 7; i++) {
                    const a = i * 2.39996;
                    solid.sphere(x + Math.cos(a) * 1.17, 2.67, -9.55 + Math.sin(a) * 0.98, 1.08, 0.25, 0.80,
                        rgb(i % 2 ? "#639450" : "#4f8151"), 11, 6);
                }
            }
        } else {
            for (let row = 0; row < 4; row++) {
                const y = row * 0.38 - 0.32;
                solid.box(0, y, -7.1 - row * 0.75, 31.8, 0.57, 0.89, rgb("#666b6f"));
                for (let i = 0; i < 30; i++) {
                    const x = -15 + i * 1.04;
                    if (i % 10 !== 0) solid.box(x, y + 0.34, -7.12 - row * 0.75, 0.92, 0.18, 0.52,
                        rgb((i + row) % 4 === 0 ? "#d49a64" : (i + row) % 3 === 0 ? "#bb7955" : "#50757d"));
                }
            }
            solid.box(0, 0.33, -6.05, 32, 0.06, 0.15, rgb("#c8c9aa"));
            for (const x of [-15.3, 15.3]) {
                solid.box(x, 1.67, -8.85, 0.16, 4.07, 0.16, rgb("#47595a"));
                solid.box(x, 3.53, -8.85, 1.18, 0.27, 0.36, rgb("#e7dac2"));
                for (let i = -1; i <= 1; i++) solid.box(x + i * 0.32, 3.53, -8.63, 0.22, 0.13, 0.12, rgb("#f8e1a4"));
            }
        }
        return meshes;
    }

    const MATERIALS = {
        track: {color: [158, 82, 58], bump: 0.88, rough: 0.91, scale: 1.7},
        lawn: {color: [83, 126, 49], bump: 0.9, rough: 0.89, scale: 2.4},
        tile: {color: [96, 172, 176], bump: 0.40, rough: 0.24, scale: 1.35},
        deck: {color: [204, 190, 162], bump: 0.29, rough: 0.70, scale: 0.95},
        wood: {color: [156, 109, 68], bump: 0.48, rough: 0.71, scale: 0.84},
        surround: {color: [245, 245, 228], bump: 0.41, rough: 0.94, scale: 1.45},
    };

    function materialPixels(name, spec) {
        const size = 128;
        const rand = random(801);
        const grain = Float32Array.from({length: size * size}, () => rand() - 0.5);
        const height = new Float32Array(grain.length);
        const albedo = new Uint8Array(grain.length * 4);
        const normal = new Uint8Array(albedo.length);
        const detail = new Uint8Array(albedo.length);
        const ceramic = name === "tile" || name === "deck";

        for (let y = 0; y < size; y++) {
            for (let x = 0; x < size; x++) {
                const i = y * size + x;
                const edge = Math.min(x % 32, y % 32, 31 - x % 32, 31 - y % 32);
                const grout = ceramic && edge < 2;
                const blade = Math.sin((x * 37 + y * 7) * Math.PI / 64) * 0.11;
                const wood = Math.sin(y * Math.PI / 4 + Math.sin(x * Math.PI / 32)) * 0.26;
                height[i] = (grain[i] + (name === "wood" ? wood : name === "lawn" ? blade : 0)) * spec.bump;
                if (ceramic) height[i] = (grout ? -0.38 : 0.19 + grain[i] * 0.16) * spec.bump;
                const speckle = ceramic ? grain[i] * 13 : (height[i] + blade) * 52;
                const chip = ceramic ? Math.sin((Math.floor(x / 32) * 13 + Math.floor(y / 32)) * 2.1) * 8 : 0;
                const channel = (value) => Math.min(255, Math.max(0, value + speckle + chip));
                albedo.set(grout ? [54, 102, 105, 255] : [...spec.color.map(channel), 255], i * 4);
                detail.set([255 * (grout ? 0.92 : spec.rough), grout ? 169 : 222 + grain[i] * 46,
                    132 + grain[i] * 105, 255], i * 4);
            }
        }

        const at = (x, y) => height[((y + size) % size) * size + (x + size) % size];
        for (let y = 0; y < size; y++) {
            for (let x = 0; x < size; x++) {
                const n = normalize([at(x - 1, y) - at(x + 1, y), 1, at(x, y - 1) - at(x, y + 1)]);
                normal.set([128 + n[0] * 127, 128 + n[2] * 127, 128 + n[1] * 127, 255], (y * size + x) * 4);
            }
        }
        return {size, albedo, normal, detail};
    }

    // These routines are shared by the sky, the surface shader and its Fresnel reflections.
    const ATMOSPHERE = /* glsl */ `
        uniform vec3 uSun;
        uniform vec3 uSky;
        uniform vec3 uHaze;
        vec3 atmosphere(vec3 ray) {
            float y = max(0.0, ray.y);
            float mu = dot(ray, uSun);
            float airmass = 1.0 / (y + 0.19);
            float rayleigh = (1.0 + mu * mu) * 0.75 * (1.0 - exp(-airmass * 0.27));
            float d = max(0.025, 1.64 - 1.60 * mu);
            float mie = min(0.60, 0.0045 / (d * sqrt(d)));
            float disc = smoothstep(0.99905, 0.99945, mu);
            vec3 sky = mix(uHaze, uSky, pow(y, 0.43));
            return sky + uSky * rayleigh * 0.27 + vec3(1.0, 0.77, 0.47) * (mie * 0.34 + disc * 0.86);
        }
        vec3 displayColor(vec3 linearColor) {
            return pow(clamp(linearColor, 0.0, 1.0), vec3(0.4545));
        }
    `;

    const SKY_VERTEX = /* glsl */ `
        ATTRIBUTE vec2 aPosition;
        VARYING vec2 vScreen;
        void main() {
            vScreen = aPosition;
            gl_Position = vec4(aPosition, 0.999, 1.0);
        }
    `;

    const SKY_FRAGMENT = /* glsl */ ATMOSPHERE + `
        VARYING vec2 vScreen;
        void main() {
            vec3 ray = normalize(vec3(vScreen.x * 1.05, vScreen.y * 0.44 + 0.075, -1.0));
            vec3 sky = atmosphere(ray);
            vec2 p = vScreen * vec2(3.5, 9.5);
            float bands = sin(p.x + p.y * 1.48) * cos(p.y * 2.21 - p.x * 0.47)
                + 0.33 * sin(p.x * 3.4 + p.y * 0.86);
            float cloud = smoothstep(0.41, 1.14, bands) * smoothstep(0.14, 0.38, ray.y);
            sky = mix(sky, vec3(0.91, 0.89, 0.86), cloud * 0.29);
            OUTPUT = vec4(displayColor(sky * 0.83), 1.0);
        }
    `;

    const SURFACE_VERTEX = /* glsl */ `
        ATTRIBUTE vec3 aPosition;
        ATTRIBUTE vec3 aNormal;
        ATTRIBUTE vec2 aUv;
        ATTRIBUTE vec3 aColor;
        uniform mat4 uViewProjection;
        uniform vec3 uOffset;
        uniform vec3 uScale;
        uniform float uTime;
        uniform float uMode;
        uniform float uMotion;
        uniform vec4 uRunners[6];
        VARYING vec3 vWorld;
        VARYING vec3 vNormal;
        VARYING vec2 vUv;
        VARYING vec3 vColor;
        VARYING vec2 vWater;
        void main() {
            vec3 p = aPosition * uScale + uOffset;
            vec3 N = normalize(aNormal / uScale);
            vec2 water = vec2(0.0);
            if (uMode > 2.5 && uMode < 3.5) {
                float w = p.x * 2.1 + p.z * 1.63 - uTime * 3.3;
                float c = p.x * 0.9 - p.z * 3.3 + uTime * 2.1;
                float h = 0.027 * sin(w) + 0.018 * sin(c);
                vec2 slope = 0.027 * cos(w) * vec2(2.1, 1.63) + 0.018 * cos(c) * vec2(0.9, -3.3);
                for (int i = 0; i < 6; i++) {
                    vec4 runner = uRunners[i];
                    float dx = runner.x - p.x;
                    float dz = p.z - runner.y;
                    float az = abs(dz);
                    float speed = clamp(runner.z * 0.19, 0.0, 1.0);
                    float aft = max(0.0, dx);
                    float laneFade = 1.0 - smoothstep(0.56, 0.78, az);
                    float wedge = az - min(aft * 0.23, 0.55);
                    float envelope = exp(-abs(wedge) * 5.6 - aft * 0.24)
                        * smoothstep(0.0, 0.30, dx) * (1.0 - smoothstep(3.6, 5.5, aft)) * speed * laneFade;
                    float phase = dx * 6.5 + az * 12.5 - uTime * 8.2;
                    float wake = 0.20 * envelope * sin(phase);
                    h += wake;
                    slope += 0.20 * envelope * cos(phase) * vec2(-6.5, sign(dz) * 12.5);
                    water.x += envelope * (0.45 + 1.65 * smoothstep(-0.55, 0.58, sin(phase)));
                    water.x += exp(-az * 8.6 - aft * 0.39)
                        * smoothstep(0.03, 0.25, dx) * (1.0 - smoothstep(3.6, 5.5, aft)) * speed * 1.06;
                    vec2 bow = vec2(-dx + 0.19, dz);
                    float bowRadius = length(bow);
                    float bowPhase = bowRadius * 13.3 - uTime * 8.1;
                    float bowRing = exp(-abs(bowRadius - 0.63) * 5.6) * speed;
                    h += 0.077 * bowRing * cos(bowPhase);
                    slope -= bow * (1.02 * bowRing * sin(bowPhase) / max(bowRadius, 0.1));
                    float ripples = exp(-abs(bowRadius - 0.72) * 7.0)
                        + 0.64 * exp(-abs(bowRadius - 1.13) * 8.0);
                    water.y += 0.70 * ripples * speed * laneFade
                        * (0.50 + 0.50 * smoothstep(-0.25, 0.75, cos(bowPhase)))
                        * smoothstep(-0.60, -0.12, dx);
                    float age = runner.w >= 0.0 ? runner.w : uTime;
                    float origin = runner.w >= 0.0 ? 11.30 : -12.45;
                    vec2 relative = vec2(p.x - origin, dz);
                    float range = length(relative);
                    float pulse = range - age * 2.55;
                    float ring = exp(-abs(pulse) * 5.0 - age * 2.1)
                        * smoothstep(0.0, 0.06, age) * (1.0 - smoothstep(0.70, 1.45, age));
                    h += 0.15 * ring * cos(pulse * 12.0);
                    slope -= 1.8 * ring * sin(pulse * 12.0) * relative / max(range, 0.12);
                    water.y += ring;
                }
                float bank = smoothstep(0.0, 0.37, 4.93 - abs(p.z))
                    * smoothstep(0.0, 0.33, 14.81 - p.x) * smoothstep(0.0, 0.33, p.x + 13.75);
                p.y += h * bank * uMotion;
                N = normalize(vec3(-slope.x * bank * uMotion, 1.0, -slope.y * bank * uMotion));
                water *= bank * uMotion;
            }
            vWorld = p; vNormal = N; vUv = aUv; vColor = aColor; vWater = water;
            gl_Position = uViewProjection * vec4(p, 1.0);
        }
    `;

    const SURFACE_FRAGMENT = /* glsl */ ATMOSPHERE + `
        uniform sampler2D uAlbedo;
        uniform sampler2D uNormal;
        uniform sampler2D uDetail;
        uniform sampler2D uTrail;
        uniform vec3 uEye;
        uniform vec4 uTint;
        uniform vec4 uMaterial;
        uniform float uTime;
        uniform float uMode;
        uniform float uMist;
        VARYING vec3 vWorld;
        VARYING vec3 vNormal;
        VARYING vec2 vUv;
        VARYING vec3 vColor;
        VARYING vec2 vWater;
        vec3 fresnel(vec3 base, float cosine) {
            return base + (1.0 - base) * pow(1.0 - clamp(cosine, 0.0, 1.0), 5.0);
        }
        float smith(float cosine, float k) { return cosine / (cosine * (1.0 - k) + k); }
        vec3 lightSurface(vec3 base, vec3 N, vec3 V, float rough, float metal, float ao) {
            vec3 H = normalize(V + uSun);
            float nl = max(dot(N, uSun), 0.0);
            float nv = max(dot(N, V), 0.001);
            float nh = max(dot(N, H), 0.0);
            float a = rough * rough;
            float a2 = a * a;
            float d = nh * nh * (a2 - 1.0) + 1.0;
            float ggx = a2 / max(0.0001, 3.14159 * d * d);
            float k = (rough + 1.0) * (rough + 1.0) * 0.125;
            vec3 f0 = mix(vec3(0.045), base, metal);
            vec3 F = fresnel(f0, dot(V, H));
            vec3 specular = F * ggx * smith(nl, k) * smith(nv, k) / max(0.025, 4.0 * nl * nv);
            vec3 direct = ((1.0 - F) * (1.0 - metal) * base * 0.8 + min(specular, vec3(1.6)))
                * nl * vec3(1.18, 1.06, 0.86);
            vec3 ray = reflect(-V, N);
            vec3 sky = atmosphere(normalize(vec3(ray.x, max(0.06, ray.y + rough * 0.33), ray.z)));
            vec3 reflected = sky * fresnel(f0, nv) * (0.76 - rough * 0.53);
            vec3 ambient = base * (0.57 + 0.26 * N.y) * mix(vec3(0.8), uHaze, 0.34);
            return direct + (ambient + reflected) * ao;
        }
        void main() {
            if (uMode > 3.5 && uMode < 4.5) {
                float alpha = 1.0 - smoothstep(0.12, 0.50, length(vUv - 0.5));
                OUTPUT = vec4(uTint.rgb, alpha * uTint.a);
                return;
            }
            if (uMode > 4.5) { OUTPUT = uTint; return; }
            vec3 N = normalize(vNormal);
            vec3 V = normalize(uEye - vWorld);
            vec2 uv = vUv * uMaterial.x;
            vec3 tint = vColor * uTint.rgb;
            vec3 base = tint;
            float rough = uMaterial.y;
            float ao = 1.0;
            vec3 radiance;
            if (uMode > 2.5) {
                vec2 p = vWorld.xz;
                vec2 bend = N.xz * 0.31;
                vec2 floorUV = (p + bend) * 0.95;
                vec3 tile = SAMPLE(uAlbedo, floorUV).rgb;
                vec2 cell = abs(fract(vec2(p.x * 0.051, p.y / 1.58 + 0.5) + bend * 0.1) - 0.5);
                float line = 1.0 - smoothstep(0.027, 0.072, cell.y);
                tile = mix(tile, vec3(0.085, 0.46, 0.58), line * 0.38);
                float finish = 1.0 - smoothstep(0.16, 0.22, abs(p.x + bend.x - 11.75));
                float checker = mod(floor((p.x + bend.x - 11.75) * 6.0) + floor((p.y + bend.y + 4.72) * 4.0), 2.0);
                tile = mix(tile, mix(vec3(0.11, 0.34, 0.39), vec3(0.89, 0.91, 0.84), checker), finish * 0.82);
                float a = sin(p.x * 4.0 + sin(p.y * 3.72 - uTime * 1.14) * 1.31 + uTime);
                float b = sin(p.y * 4.83 + cos(p.x * 3.08 + uTime * 0.79) * 1.45 - uTime * 0.87);
                float caustic = pow(clamp(1.1 - abs(a + b), 0.0, 1.0), 8.0);
                vec3 floorColor = tile * tile * vec3(0.45, 1.29, 1.34) + vec3(0.024, 0.13, 0.14);
                floorColor += vec3(0.15, 0.35, 0.32) * caustic * 0.31;
                float nv = max(0.0, dot(V, N));
                vec3 ray = reflect(-V, N);
                vec3 reflection = atmosphere(normalize(vec3(ray.x, max(0.055, ray.y), ray.z)));
                float reflectionAmount = 0.14 + 0.58 * pow(1.0 - nv, 4.0);
                float sun = pow(max(0.0, dot(ray, uSun)), 76.0);
                radiance = mix(floorColor, reflection, reflectionAmount) + sun * vec3(0.32, 0.26, 0.17);
                float flecks = 0.83 + 0.17 * sin(p.x * 76.0 + p.y * 49.0 + uTime * 9.0);
                float foam = clamp((vWater.x * flecks + vWater.y) * 1.48, 0.0, 0.96);
                radiance *= 1.0 - 0.26 * smoothstep(0.02, 0.22, vWater.x);
                radiance = mix(radiance, vec3(0.98, 1.0, 0.96), foam);
            } else {
                if (uMode > 0.5) {
                    vec3 map = SAMPLE(uAlbedo, uv).rgb;
                    vec3 props = SAMPLE(uDetail, uv).rgb;
                    vec3 bump = SAMPLE(uNormal, uv).xyz * 2.0 - 1.0;
                    vec3 ref = abs(N.y) > 0.6 ? vec3(1.0, 0.0, 0.0) : vec3(0.0, 1.0, 0.0);
                    vec3 tangent = normalize(ref - dot(ref, N) * N);
                    vec3 bitangent = cross(tangent, N);
                    float bumped = 0.61;
                    if (uMode > 1.5) {
                        float stripe = smoothstep(-0.72, 0.72, cos((vWorld.x + vWorld.z * 0.24) * 1.43));
                        map *= mix(vec3(0.79, 0.88, 0.74), vec3(1.14, 1.11, 1.03), stripe);
                        vec2 trailUV = vec2((vWorld.x + 15.5) / 32.0, (vWorld.z + 5.60) / 11.2);
                        vec3 rut = SAMPLE(uTrail, clamp(trailUV, 0.0, 1.0)).rgb;
                        float pressure = rut.r;
                        vec3 clay = vec3(0.44, 0.29, 0.15) * (0.72 + props.b * 0.37);
                        map = mix(map, clay, pressure * 0.96);
                        props.r = mix(props.r, 0.58, pressure);
                        props.g *= 1.0 - pressure * 0.26;
                        bumped = mix(bumped, 0.19, pressure);
                        bump.y += rut.g * 0.27;
                    }
                    N = normalize(N + tangent * bump.x * bumped + bitangent * bump.y * bumped);
                    base *= map * (0.92 + props.b * 0.14);
                    rough = props.r; ao = props.g;
                }
                radiance = lightSurface(base * base, N, V, max(0.16, rough), uMaterial.z, ao);
            }
            float dist = length(uEye - vWorld);
            float fog = 1.0 - exp(-max(0.0, dist - 20.0) * uMist);
            radiance = mix(radiance, uHaze * 0.72, min(0.67, fog) * 0.55);
            OUTPUT = vec4(displayColor(radiance), uTint.a);
        }
    `;


    function createProgram(gl, modern, vertexSource, fragmentSource, attributes) {
        const program = gl.createProgram();
        if (!program) throw new Error("Program WebGL gagal dibuat.");
        const shaders = [];
        const precision = gl.getShaderPrecisionFormat(gl.FRAGMENT_SHADER, gl.HIGH_FLOAT)?.precision ? "highp" : "mediump";
        const prefix = (modern ? "#version 300 es\n" : "") + "precision " + precision + " float;\n";
        const vertexDialect = modern ? "#define ATTRIBUTE in\n#define VARYING out\n"
            : "#define ATTRIBUTE attribute\n#define VARYING varying\n";
        const fragmentDialect = modern ? "#define VARYING in\n#define SAMPLE texture\n#define OUTPUT workPixel\nout vec4 workPixel;\n"
            : "#define VARYING varying\n#define SAMPLE texture2D\n#define OUTPUT gl_FragColor\n";
        try {
            for (const [type, code] of [[gl.VERTEX_SHADER, vertexDialect + vertexSource],
                [gl.FRAGMENT_SHADER, fragmentDialect + fragmentSource]]) {
                const shader = gl.createShader(type);
                if (!shader) throw new Error("Shader WebGL gagal dibuat.");
                shaders.push(shader);
                gl.shaderSource(shader, prefix + code);
                gl.compileShader(shader);
                if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
                gl.attachShader(program, shader);
            }
            attributes.forEach((name, i) => gl.bindAttribLocation(program, i, name));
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

    function makeTrail() {
        const surface = document.createElement("canvas");
        surface.width = 1024;
        surface.height = 256;
        const paint = surface.getContext("2d", {alpha: false});
        let round = null;
        const ends = Array(6).fill(0);
        const px = (x) => (x + 15.5) / 32 * surface.width;
        const py = (z) => (z + 5.6) / 11.2 * surface.height;
        return {
            surface,
            update(state) {
                let dirty = false;
                if (round !== state.round) {
                    round = state.round;
                    ends.fill(0);
                    paint.fillStyle = "#000";
                    paint.fillRect(0, 0, surface.width, surface.height);
                    dirty = true;
                }
                state.lanes.forEach((lane, i) => {
                    const distance = Math.min(lane.position, 1.139) * RUN;
                    if (distance - ends[i] < 0.011) return;
                    const center = py(LANE_Z[i]);
                    const begin = px(START + ends[i]);
                    const end = px(START + distance);
                    const pressure = 12 + Math.min(4, lane.speed * 15);
                    const from = Math.floor(begin);
                    const to = Math.ceil(end);
                    for (let x = from; x <= to; x++) {
                        const wobble = Math.sin(x * 0.057 + i * 0.73) * 1.4;
                        const edge = Math.sin(x * 1.71 + i * 3.6) * 1.25 + Math.sin(x * 0.33);
                        paint.fillStyle = "rgb(116,77,0)";
                        paint.fillRect(x, center - pressure * 0.50 + wobble - edge, 1, pressure + edge * 2);
                        paint.fillStyle = "rgb(223,30,0)";
                        paint.fillRect(x, center - pressure * 0.34 + wobble, 1, pressure * 0.68);
                        paint.fillStyle = x % 5 === 0 ? "rgb(163,39,0)" : "rgb(246,11,0)";
                        paint.fillRect(x, center - 1 + wobble, 1, pressure * 0.21);
                    }
                    ends[i] = distance;
                    dirty = true;
                });
                return dirty;
            },
        };
    }

    function tuftParticles(mesh, state) {
        const time = state.elapsed * 0.001;
        for (let i = 0; i < 6; i++) {
            const lane = state.lanes[i];
            const speed = lane.speed * RUN;
            if (speed < 1.5 || lane.position < 0.02) continue;
            const x = START + lane.position * RUN;
            const z = LANE_Z[i];
            for (let chip = 0; chip < 8; chip++) {
                const age = (time * (2.1 + chip * 0.12) + chip * 0.23 + i * 0.18) % 1;
                const tx = x - 0.40 - age * 1.28;
                const tz = z + Math.sin(chip * 3.2) * age * 0.57;
                const ty = 0.09 + Math.sin(age * Math.PI) * (chip % 3 + 1) * 0.095;
                mesh.box(tx, ty, tz, 0.038, 0.085, 0.042, chip % 3 ? [0.62, 0.72, 0.25] : [0.64, 0.43, 0.22]);
            }
        }
    }

    function mount(canvas, {onFailure} = {}) {
        const buffers = [];
        const textures = [];
        const programs = [];
        const arenas = new Map();
        let gl;
        let disposed = false;

        function destroy() {
            if (disposed) return;
            disposed = true;
            canvas.removeEventListener("webglcontextlost", lost);
            arenas.forEach((arenaAssets) => {
                if (arenaAssets?.trail?.surface) {
                    arenaAssets.trail.surface.width = 0;
                    arenaAssets.trail.surface.height = 0;
                    arenaAssets.trail.surface = null;
                }
            });
            if (!gl) {
                arenas.clear();
                return;
            }
            buffers.forEach((buffer) => gl.deleteBuffer(buffer));
            textures.forEach((texture) => gl.deleteTexture(texture));
            gl.useProgram(null);
            programs.forEach((program) => gl.deleteProgram(program));
            arenas.clear();
            try {
                if (!gl.isContextLost()) {
                    gl.getExtension("WEBGL_lose_context")?.loseContext();
                }
            } catch (_) { /* ignore */ }
            gl = null;
        }

        function fail(reason) {
            destroy();
            onFailure?.(reason);
        }

        function lost(event) {
            event.preventDefault();
            fail("context_lost");
        }

        try {
            const options = {alpha: false, antialias: true, depth: true, powerPreference: "low-power"};
            const context = (kind) => {
                try { return canvas.getContext(kind, options); } catch (_) { return null; }
            };
            gl = context("webgl2");
            const modern = Boolean(gl);
            gl ||= context("webgl");
            if (!gl) return null;
            canvas.addEventListener("webglcontextlost", lost);

            const sky = createProgram(gl, modern, SKY_VERTEX, SKY_FRAGMENT, ["aPosition"]);
            programs.push(sky);
            const surface = createProgram(gl, modern, SURFACE_VERTEX, SURFACE_FRAGMENT, ["aPosition", "aNormal", "aUv", "aColor"]);
            programs.push(surface);
            const locations = (program, names) => Object.fromEntries(names.map((name) => [name, gl.getUniformLocation(program, "u" + name)]));
            const skyUniform = locations(sky, ["Sun", "Sky", "Haze"]);
            const u = locations(surface, ["ViewProjection", "Offset", "Scale", "Time", "Motion", "Mode", "Runners[0]",
                "Sun", "Sky", "Haze", "Eye", "Mist", "Tint", "Material", "Albedo", "Normal", "Detail", "Trail"]);

            function buffer() {
                const handle = gl.createBuffer();
                if (!handle) throw new Error("Buffer WebGL gagal dibuat.");
                buffers.push(handle);
                return handle;
            }

            function upload(mesh, target = {vertex: buffer(), index: buffer()}, usage = gl.STATIC_DRAW) {
                gl.bindBuffer(gl.ARRAY_BUFFER, target.vertex);
                gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(mesh.vertices), usage);
                gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, target.index);
                gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint16Array(mesh.indices), usage);
                target.count = mesh.indices.length;
                return target;
            }

            function texture(data, size, mipmapped = true) {
                const handle = gl.createTexture();
                if (!handle) throw new Error("Tekstur WebGL gagal dibuat.");
                textures.push(handle);
                gl.bindTexture(gl.TEXTURE_2D, handle);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, size, size, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, mipmapped ? gl.LINEAR_MIPMAP_LINEAR : gl.LINEAR);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, mipmapped ? gl.REPEAT : gl.CLAMP_TO_EDGE);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, mipmapped ? gl.REPEAT : gl.CLAMP_TO_EDGE);
                if (mipmapped) gl.generateMipmap(gl.TEXTURE_2D);
                return handle;
            }

            const neutral = [
                texture(new Uint8Array([255, 255, 255, 255]), 1),
                texture(new Uint8Array([128, 128, 255, 255]), 1),
                texture(new Uint8Array([219, 255, 128, 255]), 1),
                texture(new Uint8Array([0, 0, 0, 255]), 1, false),
            ];
            const materialCache = new Map();
            function material(name) {
                if (!materialCache.has(name)) {
                    const spec = MATERIALS[name];
                    const {size, albedo, normal, detail} = materialPixels(name, spec);
                    materialCache.set(name, {maps: [texture(albedo, size), texture(normal, size), texture(detail, size)], scale: spec.scale});
                }
                return materialCache.get(name);
            }

            const screen = buffer();
            gl.bindBuffer(gl.ARRAY_BUFFER, screen);
            gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
            const sphere = new Mesh();
            sphere.sphere(0, 0, 0, 1, 1, 1, WHITE, 28, 18);
            const ball = upload(sphere);
            const block = new Mesh();
            block.box(0, 0, 0, 1, 1, 1);
            const cube = upload(block);
            const flat = new Mesh();
            flat.quad([[-0.5, 0, -0.5], [0.5, 0, -0.5], [0.5, 0, 0.5], [-0.5, 0, 0.5]], UP, WHITE);
            const plane = upload(flat);
            function makeRing(inner) {
                const halo = new Mesh();
                for (let i = 0; i < 44; i++) {
                    const a = i * Math.PI / 22;
                    const b = (i + 1) * Math.PI / 22;
                    halo.quad([[Math.cos(a), 0, Math.sin(a)], [Math.cos(b), 0, Math.sin(b)],
                        [Math.cos(b) * inner, 0, Math.sin(b) * inner],
                        [Math.cos(a) * inner, 0, Math.sin(a) * inner]], UP, WHITE);
                }
                return upload(halo);
            }
            const ring = makeRing(0.89);
            const championRing = makeRing(0.72);
            const chips = {vertex: buffer(), index: buffer()};
            const crownMesh = new Mesh();
            for (let i = 0; i < 8; i++) {
                const a = i * Math.PI / 4;
                const b = (i + 1) * Math.PI / 4;
                const c = (a + b) / 2;
                const points = [[Math.cos(a) * 0.22, 0, Math.sin(a) * 0.22], [Math.cos(b) * 0.22, 0, Math.sin(b) * 0.22],
                    [Math.cos(b) * 0.29, 0.10, Math.sin(b) * 0.29], [Math.cos(a) * 0.29, 0.10, Math.sin(a) * 0.29]];
                crownMesh.quad(points, [Math.cos(c), 0.3, Math.sin(c)], WHITE);
                const tip = crownMesh.vertex([Math.cos(c) * 0.34, 0.28, Math.sin(c) * 0.34], UP, [0, 0], WHITE);
                crownMesh.indices.push(tip - 2, tip - 1, tip);
            }
            const crown = upload(crownMesh);
            const whiteTint = [1, 1, 1, 1];
            const lastMaps = [null, null, null, null];

            function bindMaps(maps = neutral, trail = neutral[3]) {
                for (let i = 0; i < 4; i++) {
                    const map = i < 3 ? maps[i] : trail;
                    if (lastMaps[i] === map) continue;
                    lastMaps[i] = map;
                    gl.activeTexture(gl.TEXTURE0 + i);
                    gl.bindTexture(gl.TEXTURE_2D, map);
                }
            }

            function draw(batch, {
                position = [0, 0, 0], scale = [1, 1, 1], tint = whiteTint, mode = 0,
                roughness = 0.61, metalness = 0.04, uvScale = 1, maps = neutral, trail,
            } = {}) {
                bindMaps(maps, trail);
                gl.uniform3fv(u.Offset, position);
                gl.uniform3fv(u.Scale, scale);
                gl.uniform4fv(u.Tint, tint);
                gl.uniform4f(u.Material, uvScale, roughness, metalness, 0);
                gl.uniform1f(u.Mode, mode);
                gl.bindBuffer(gl.ARRAY_BUFFER, batch.vertex);
                gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, batch.index);
                const strides = [[3, 0], [3, 12], [2, 24], [3, 32]];
                for (let i = 0; i < strides.length; i++) {
                    gl.enableVertexAttribArray(i);
                    gl.vertexAttribPointer(i, strides[i][0], gl.FLOAT, false, 44, strides[i][1]);
                }
                gl.drawElements(gl.TRIANGLES, batch.count, gl.UNSIGNED_SHORT, 0);
            }

            function assetsFor(state) {
                if (!arenas.has(state.arena)) {
                    const batches = [];
                    for (const [name, geometry] of buildArena(state.arena, state.lanes)) {
                        const batch = upload(geometry);
                        const spec = name === "solid" ? null : material(name === "water" ? "tile" : name);
                        const mode = {water: 3, lawn: 2, solid: 0}[name] ?? 1;
                        batches.push({batch, options: {mode, maps: spec?.maps, uvScale: spec?.scale}});
                    }
                    const trail = state.arena === "grass" ? makeTrail() : null;
                    const handle = trail ? texture(new Uint8Array([0, 0, 0, 255]), 1, false) : null;
                    arenas.set(state.arena, {batches, trail, handle, colors: state.lanes.map((lane) => rgb(lane.color))});
                    lastMaps.fill(null);
                }
                return arenas.get(state.arena);
            }

            function atmosphereUniforms(locations, palette) {
                gl.uniform3fv(locations.Sun, normalize(palette.sun));
                gl.uniform3fv(locations.Sky, palette.sky);
                gl.uniform3fv(locations.Haze, palette.haze);
            }

            function drawRibbon(photo, reduced) {
                const color = [1, 0.85, 0.48, 1];
                if (!photo) {
                    draw(cube, {position: [LINE, 0.66, 0], scale: [0.028, 0.065, 10.18], tint: color, mode: 5});
                } else if (photo.age < 0.48 && !reduced) {
                    const breakAt = LANE_Z[photo.index];
                    for (const sign of [-1, 1]) {
                        const edge = 5.08 * sign;
                        const loose = breakAt + sign * (0.28 + photo.age * 1.46);
                        const width = Math.abs(edge - loose);
                        draw(cube, {position: [LINE + photo.age * 1.17, 0.65 - photo.age * 0.45, (edge + loose) / 2],
                            scale: [0.036, 0.075, width], tint: color, mode: 5});
                    }
                }
            }

            function render(state) {
                if (disposed || gl.isContextLost()) return null;
                const width = canvas.clientWidth;
                const height = canvas.clientHeight;
                if (!width || !height) return null;
                try {
                    const dpr = Math.min(width < 460 ? 1.45 : 1.65, devicePixelRatio || 1);
                    const pixelWidth = Math.round(width * dpr);
                    const pixelHeight = Math.round(height * dpr);
                    if (pixelWidth !== canvas.width || pixelHeight !== canvas.height) {
                        canvas.width = pixelWidth;
                        canvas.height = pixelHeight;
                    }
                    const assets = assetsFor(state);
                    if (assets.trail?.update(state)) {
                        gl.activeTexture(gl.TEXTURE3);
                        gl.bindTexture(gl.TEXTURE_2D, assets.handle);
                        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, assets.trail.surface);
                        lastMaps[3] = assets.handle;
                    }
                    const palette = PALETTES[state.arena];
                    const camera = cameraFor(width / height, state);
                    const champion = state.photo?.index ?? state.winnerIndex;
                    const time = Math.max(0, state.elapsed * 0.001);
                    const pool = state.arena === "pool";
                    const xPositions = state.lanes.map((lane) => START + lane.position * RUN);
                    const waves = state.lanes.flatMap((lane, i) => [xPositions[i], LANE_Z[i], lane.speed * RUN, lane.finishAge]);
                    gl.viewport(0, 0, pixelWidth, pixelHeight);

                    gl.disable(gl.DEPTH_TEST);
                    gl.depthMask(true);
                    gl.clear(gl.DEPTH_BUFFER_BIT);
                    gl.useProgram(sky);
                    atmosphereUniforms(skyUniform, palette);
                    for (let i = 1; i <= 3; i++) gl.disableVertexAttribArray(i);
                    gl.enableVertexAttribArray(0);
                    gl.bindBuffer(gl.ARRAY_BUFFER, screen);
                    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
                    gl.drawArrays(gl.TRIANGLES, 0, 3);

                    gl.enable(gl.DEPTH_TEST);
                    gl.useProgram(surface);
                    gl.uniform1i(u.Albedo, 0);
                    gl.uniform1i(u.Normal, 1);
                    gl.uniform1i(u.Detail, 2);
                    gl.uniform1i(u.Trail, 3);
                    gl.uniformMatrix4fv(u.ViewProjection, false, camera.viewProjection);
                    gl.uniform3fv(u.Eye, camera.eye);
                    gl.uniform1f(u.Time, time);
                    gl.uniform1f(u.Motion, state.reduced ? 0.28 : 1);
                    gl.uniform1f(u.Mist, palette.mist);
                    gl.uniform4fv(u["Runners[0]"], waves);
                    atmosphereUniforms(u, palette);
                    for (const {batch, options: materialOptions} of assets.batches) {
                        if (materialOptions.mode === 2) draw(batch, {...materialOptions, trail: assets.handle});
                        else draw(batch, materialOptions);
                    }

                    const light = state.ready ? [1, 0.67, 0.16, 1] : time > 0 ? [0.43, 1, 0.63, 1] : [0.37, 0.49, 0.47, 1];
                    for (const z of LANE_Z) {
                        draw(cube, {position: [START - 0.63, pool ? 0.566 : 0.349, z - 0.40],
                            scale: [0.19, 0.047, 0.13], tint: light, mode: 5});
                    }
                    drawRibbon(state.photo, state.reduced);

                    gl.enable(gl.BLEND);
                    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
                    gl.depthMask(false);
                    if (state.winnerIndex >= 0) {
                        draw(plane, {position: [1.2, pool ? 0.16 : 0.034, LANE_Z[state.winnerIndex]],
                            scale: [28.1, 1, 1.51], tint: [1, 0.81, 0.31, 0.28], mode: 4});
                    }
                    LANE_Z.forEach((z, i) => {
                        draw(plane, {position: [xPositions[i] + 0.07, pool ? 0.072 : 0.055, z + 0.09],
                            scale: [1.58, 1, 1.33], tint: [0.035, 0.05, 0.06, pool ? 0.37 : 0.77], mode: 4});
                    });
                    gl.depthMask(true);
                    gl.disable(gl.BLEND);

                    LANE_Z.forEach((z, i) => {
                        const y = pool ? 0.29 + Math.sin(time * 6.8 + i) * (state.reduced ? 0.012 : 0.035) : RADIUS;
                        const position = [xPositions[i], y, z];
                        const tint = [...assets.colors[i], 1];
                        draw(ball, {position, scale: [RADIUS, RADIUS, RADIUS], tint, roughness: 0.29, metalness: 0.23});
                        const ringY = pool ? 0.162 : 0.067;
                        if (i === champion) {
                            draw(championRing, {position: [position[0], ringY, z], scale: [0.87, 1, 0.87],
                                tint: [0.24, 0.15, 0.07, 1], mode: 5});
                            draw(championRing, {position: [position[0], ringY + 0.012, z], scale: [0.79, 1, 0.79],
                                tint: [1, 0.86, 0.36, 1], mode: 5});
                            draw(crown, {position: [position[0], y + RADIUS + 0.18, z],
                                tint: [...GOLD, 1], roughness: 0.29, metalness: 0.37});
                        } else if (state.lanes[i].id === state.selected) {
                            draw(ring, {position: [position[0], ringY, z], scale: [0.63, 1, 0.63],
                                tint: [0.98, 1, 1, 1], mode: 5});
                        }
                    });

                    if (state.arena === "grass" && !state.reduced && state.elapsed > 0 && state.winnerIndex < 0) {
                        const particles = new Mesh();
                        tuftParticles(particles, state);
                        if (particles.indices.length) draw(upload(particles, chips, gl.DYNAMIC_DRAW));
                    }
                    const start = camera.screen([START - 0.98, 0.88, -5.13]);
                    const finish = camera.screen([LINE, 1.94, -5.13]);
                    return {start, finish};
                } catch (error) {
                    fail(error.message || "render_failed");
                    return null;
                }
            }

            return {render, destroy};
        } catch (error) {
            fail(error.message || "initialization_failed");
            return null;
        }
    }

    window.WorkRace3D = {mount};
})();

