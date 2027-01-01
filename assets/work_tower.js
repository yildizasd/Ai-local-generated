(() => {
    const host = typeof element !== "undefined" ? element : document;
    const root = host.querySelector("[data-tower-view]");
    if (!root || root.dataset.ready) return;
    root.dataset.ready = "true";

    const api = "/work/api/tower";
    const coin = new Intl.NumberFormat("id-ID");
    const LOGICAL_W = 960;
    const LOGICAL_H = 540;
    const BIOMES = {
        forest: {label: "Hutan", ink: "#372819"},
        desert: {label: "Gurun", ink: "#633416"},
        snow: {label: "Salju", ink: "#25435d"},
    };
    const DIRECTIONS = {
        left_to_right: {spawn: "left", base: "right", label: "Kiri → Kanan", boss: "BOSS →"},
        right_to_left: {spawn: "right", base: "left", label: "Kanan → Kiri", boss: "← BOSS"},
        bottom_to_top: {spawn: "bottom", base: "top", label: "Bawah → Atas", boss: "BOSS ↑", vertical: true},
        top_to_bottom: {spawn: "top", base: "bottom", label: "Atas → Bawah", boss: "BOSS ↓", vertical: true},
    };
    const EDGES = {
        left: {x: 1, y: 0},
        right: {x: -1, y: 0},
        top: {x: 0, y: 1},
        bottom: {x: 0, y: -1},
    };
    const UNIT_ORDER = ["archer", "mage", "cannon", "army"];
    const UNIT_COLORS = {
        archer: {main: "#10b981", dark: "#065f46", accent: "#fde68a", label: "Pemanah"},
        mage: {main: "#a78bfa", dark: "#4c1d95", accent: "#67e8f9", label: "Penyihir"},
        cannon: {main: "#f59e0b", dark: "#78350f", accent: "#fed7aa", label: "Meriam"},
        army: {main: "#38bdf8", dark: "#0c4a6e", accent: "#e0f2fe", label: "Army"},
    };
    const UNIT_DESC = {
        archer: "Tembakan panah cepat jarak jauh untuk target tunggal terdepan.",
        mage: "Sihir penembus zirah (armor pierce) yang memperlambat gerak musuh.",
        cannon: "Meriam berat dengan ledakan area (splash AoE) untuk gerombolan.",
        army: "Menurunkan 4 prajurit penghadang di jalur terdekat dengan respawn otomatis.",
    };
    const UNIT_ROLE_BADGE = {
        archer: "DPS Cepat",
        mage: "Tembus Zirah + Slow",
        cannon: "Ledakan Area (AoE)",
        army: "4 Prajurit Blok",
    };
    const UNIT_TIPS = {
        archer: "Efektif melawan Pelari cepat & gelombang awal.",
        mage: "Terbaik untuk menembus musuh Berzirah, Berat & Boss.",
        cannon: "Andalan menghabisi Gerombolan (Swarm) yang rapat.",
        army: "Menahan laju musuh agar menara di sekitar bebas menembak.",
    };
    const MOB_ORDER = ["standard", "runner", "swarm", "armored", "heavy", "boss"];
    const MOB_LABELS = {
        standard: "Standar",
        runner: "Pelari",
        swarm: "Swarm",
        armored: "Berzirah",
        heavy: "Berat",
        boss: "Boss",
    };
    const MOB_ADMIN_LABELS = {
        standard: "Infantry (Standar)",
        runner: "Pelari Cepat",
        swarm: "Gerombolan (Swarm)",
        armored: "Berzirah",
        heavy: "Golem Berat",
        boss: "Panglima Besi (Boss)",
    };
    const DEFAULT_KILL_POINTS = {
        standard: 2,
        runner: 2,
        swarm: 1,
        armored: 4,
        heavy: 5,
        boss: 15,
    };
    const DEFAULT_ALLOWED_SPEEDS = [1, 1.5, 2];
    const DEFAULT_ARMY_COMMAND_RANGE = 150;
    const TRACK_LIMIT = 240;
    const TRACK_LIFE = 7;
    const MAX_PARTICLES = 180;
    const MAX_SHOCKWAVES = 24;
    const TRACK_STYLES = {
        swarm: {step: 23, length: 1.8, width: 1.3, stride: 3},
        standard: {step: 18, length: 3.2, width: 2, stride: 5},
        runner: {step: 20, length: 3.4, width: 1.6, stride: 5},
        armored: {step: 18, length: 4.8, width: 3.1, stride: 7},
        heavy: {step: 18, length: 5.5, width: 3.6, stride: 8},
        boss: {step: 20, length: 7.3, width: 4.8, stride: 11},
    };
    const FALLBACK_WAVE_COUNTS = [
        {wave_index: 1, counts: {standard: 8, runner: 6}},
        {wave_index: 2, counts: {swarm: 12, armored: 6}},
        {wave_index: 3, counts: {heavy: 6, runner: 6, boss: 1}},
    ];
    const MOB_STYLE = {
        standard: {r: 10, color: "#cbd5e1", rim: "#475569", atkDmg: 8, atkMs: 1000},
        runner: {r: 8.5, color: "#facc15", rim: "#a16207", atkDmg: 6, atkMs: 900},
        swarm: {r: 6.5, color: "#fb7185", rim: "#9f1239", atkDmg: 5, atkMs: 850},
        armored: {r: 12, color: "#94a3b8", rim: "#e2e8f0", atkDmg: 13, atkMs: 1100},
        heavy: {r: 15, color: "#b45309", rim: "#fcd34d", atkDmg: 20, atkMs: 1250},
        boss: {r: 22, color: "#dc2626", rim: "#fde047", atkDmg: 34, atkMs: 1300},
    };
    const SOLDIER_OFFSETS = [
        {x: -14, y: -11},
        {x: 14, y: -11},
        {x: -14, y: 11},
        {x: 14, y: 11},
    ];
    let csrf = "";

    function notifyPortalRefresh() {
        if (typeof trigger === "function") {
            try { trigger("click", {}); } catch (_) { /* ignore */ }
        }
    }

    async function request(path, data, {signal, timeoutMs = 15000} = {}) {
        const controller = new AbortController();
        let onAbort = null;
        if (signal) {
            if (signal.aborted) {
                controller.abort(signal.reason);
            } else {
                onAbort = () => controller.abort(signal.reason);
                signal.addEventListener("abort", onAbort, {once: true});
            }
        }
        const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
        const options = data !== undefined ? {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-Office-CSRF": csrf},
            body: JSON.stringify(data),
        } : {};
        try {
            const response = await fetch(api + path, {
                ...options,
                signal: controller.signal,
                cache: "no-store",
                credentials: "same-origin",
            });
            if (!response.ok) {
                const payload = await response.json().catch(() => ({}));
                const error = new Error(payload.error || "Layanan Menara Taktis sementara tidak tersedia.");
                error.status = response.status;
                throw error;
            }
            return await response.json();
        } catch (err) {
            if (signal?.aborted) {
                const abortErr = err instanceof Error ? err : new Error("Permintaan dibatalkan.");
                abortErr.aborted = true;
                throw abortErr;
            }
            if (err?.name === "AbortError" || controller.signal.aborted) {
                const timeoutErr = new Error("Permintaan melebihi batas waktu. Periksa koneksi Anda.");
                timeoutErr.isTimeout = true;
                throw timeoutErr;
            }
            throw err;
        } finally {
            clearTimeout(timeoutId);
            if (signal && onAbort) signal.removeEventListener("abort", onAbort);
        }
    }

    function refreshWhileVisible(refresh, dispose, shouldSkip) {
        const BASE_DELAY_MS = 5000;
        const MAX_DELAY_MS = 60000;
        let visible = false;
        let disposed = false;
        let authStopped = false;
        let inFlight = false;
        let timer = 0;
        let currentDelay = BASE_DELAY_MS;

        function cleanup() {
            if (disposed) return;
            disposed = true;
            clearTimeout(timer);
            timer = 0;
            observer.disconnect();
            document.removeEventListener("visibilitychange", onVisibility);
            dispose?.();
        }

        function schedule(ms) {
            if (disposed || authStopped || document.hidden) return;
            clearTimeout(timer);
            timer = setTimeout(runOnce, ms);
        }

        async function runOnce() {
            if (disposed || authStopped) return;
            if (!root.isConnected) {
                cleanup();
                return;
            }
            if (document.hidden) return;
            if (!visible || shouldSkip?.()) {
                schedule(BASE_DELAY_MS);
                return;
            }
            if (inFlight) return;
            inFlight = true;
            try {
                const result = await refresh();
                if (result && typeof result === "object") {
                    if (result.aborted || result.skipped) {
                        // Keep currentDelay unchanged
                    } else if (result.ok === false) {
                        if (result.status === 401 || result.status === 403) {
                            authStopped = true;
                            clearTimeout(timer);
                            timer = 0;
                        } else {
                            currentDelay = Math.min(MAX_DELAY_MS, currentDelay * 2);
                        }
                    } else {
                        currentDelay = BASE_DELAY_MS;
                    }
                } else {
                    currentDelay = BASE_DELAY_MS;
                }
            } catch (err) {
                if (err?.status === 401 || err?.status === 403) {
                    authStopped = true;
                    clearTimeout(timer);
                    timer = 0;
                } else if (!err?.aborted && err?.name !== "AbortError") {
                    currentDelay = Math.min(MAX_DELAY_MS, currentDelay * 2);
                }
            } finally {
                inFlight = false;
                if (!disposed && !authStopped && !document.hidden) {
                    schedule(currentDelay);
                }
            }
        }

        const observer = new IntersectionObserver(([entry]) => {
            visible = entry.isIntersecting;
            if (!root.isConnected) {
                cleanup();
                return;
            }
            if (visible && !document.hidden && !authStopped && !disposed) {
                clearTimeout(timer);
                timer = 0;
                if (!shouldSkip?.()) runOnce();
                else schedule(BASE_DELAY_MS);
            }
        });
        observer.observe(root);

        const onVisibility = () => {
            if (document.hidden) {
                clearTimeout(timer);
                timer = 0;
                return;
            }
            if (!root.isConnected) {
                cleanup();
                return;
            }
            if (!authStopped && visible && !shouldSkip?.()) {
                runOnce();
            } else {
                schedule(currentDelay);
            }
        };
        document.addEventListener("visibilitychange", onVisibility);
    }

    function clamp(v, min, max) {
        return Math.max(min, Math.min(max, v));
    }

    function sleep(ms) {
        return new Promise((resolve) => setTimeout(resolve, ms));
    }

    function mulberry32(seed) {
        let a = (Number(seed) || 1) >>> 0;
        return () => {
            a = (a + 0x6D2B79F5) >>> 0;
            let t = Math.imul(a ^ (a >>> 15), 1 | a);
            t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
            return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
        };
    }

    function calcRefund(purchaseCost, sellRefundPercent) {
        return Math.floor((Number(purchaseCost || 0) * Number(sellRefundPercent || 0)) / 100);
    }

    function getUnitSpec(specs, unitType, tier) {
        const u = specs?.[unitType];
        if (!u || !Array.isArray(u.tiers)) return null;
        return u.tiers[tier - 1] || null;
    }

    function buildPathHelper(pathPoints) {
        const pts = Array.isArray(pathPoints) && pathPoints.length >= 2
            ? pathPoints
            : [{x: 0, y: 270}, {x: LOGICAL_W, y: 270}];
        const segs = [];
        let total = 0;
        for (let i = 0; i < pts.length - 1; i++) {
            const ax = Number(pts[i].x);
            const ay = Number(pts[i].y);
            const bx = Number(pts[i + 1].x);
            const by = Number(pts[i + 1].y);
            const dx = bx - ax;
            const dy = by - ay;
            const len = Math.hypot(dx, dy);
            segs.push({ax, ay, bx, by, dx, dy, len, start: total, end: total + len});
            total += len;
        }
        const safeTotal = Math.max(1, total);

        function posAtDist(dist) {
            const d = clamp(dist, 0, safeTotal);
            for (let i = 0; i < segs.length; i++) {
                const s = segs[i];
                if (d <= s.end || i === segs.length - 1) {
                    const t = s.len > 0 ? clamp((d - s.start) / s.len, 0, 1) : 0;
                    return {
                        x: s.ax + s.dx * t,
                        y: s.ay + s.dy * t,
                        angle: Math.atan2(s.dy, s.dx),
                    };
                }
            }
            return {x: pts[0].x, y: pts[0].y, angle: 0};
        }

        function closestPoint(px, py) {
            let bestDist = Infinity;
            let bestSeg = 0;
            let bestX = pts[0].x;
            let bestY = pts[0].y;
            let bestAlong = 0;
            for (let i = 0; i < segs.length; i++) {
                const s = segs[i];
                const l2 = s.dx * s.dx + s.dy * s.dy;
                const t = l2 > 0 ? clamp(((px - s.ax) * s.dx + (py - s.ay) * s.dy) / l2, 0, 1) : 0;
                const qx = s.ax + s.dx * t;
                const qy = s.ay + s.dy * t;
                const dist = Math.hypot(px - qx, py - qy);
                if (dist < bestDist) {
                    bestDist = dist;
                    bestSeg = i;
                    bestX = qx;
                    bestY = qy;
                    bestAlong = s.start + s.len * t;
                }
            }
            return {dist: bestDist, x: bestX, y: bestY, segIndex: bestSeg, alongDist: bestAlong};
        }

        function distToPath(px, py) {
            return closestPoint(px, py).dist;
        }

        return {pts, segs, total: safeTotal, posAtDist, closestPoint, distToPath};
    }

    function buildRoadChevrons(mapPaths) {
        const marks = [];
        const {lanes, mergePoint} = mapPaths;
        const spacing = 104;
        function addMarks(lane, start, end) {
            const {helper} = lane;
            for (let d = start; d < end; d += spacing) {
                const {x, y} = helper.posAtDist(d);
                if (mergePoint && Math.hypot(x - mergePoint.x, y - mergePoint.y) < 44) continue;
                if (marks.some((mark) => Math.hypot(x - mark.x, y - mark.y) < 40)) continue;
                const before = helper.posAtDist(d - 6);
                const after = helper.posAtDist(d + 6);
                marks.push({x, y, angle: Math.atan2(after.y - before.y, after.x - before.x)});
            }
        }

        if (mergePoint) addMarks(lanes[0], lanes[0].mergeDist + 52, lanes[0].roadEnd - 18);
        for (const lane of lanes) {
            const end = mergePoint ? Math.min(lane.mergeDist - 36, lane.roadEnd) : lane.roadEnd;
            addMarks(lane, 76, end - 18);
        }
        return marks;
    }

    function getMapInfo(mapData) {
        const biome = Object.hasOwn(BIOMES, mapData?.biome) ? mapData.biome : "forest";
        const direction = Object.hasOwn(DIRECTIONS, mapData?.direction) ? mapData.direction : "left_to_right";
        const facing = DIRECTIONS[direction];
        return {
            biome,
            direction,
            vertical: Boolean(facing.vertical),
            spawnEdge: EDGES[mapData?.spawn_edge] || EDGES[facing.spawn],
            baseEdge: EDGES[mapData?.base_edge] || EDGES[facing.base],
            label: `${mapData?.biome_label || BIOMES[biome].label} · ${facing.label}`,
        };
    }

    function isSafeRallyPoint(x, y, vertical) {
        const xMargin = vertical ? 28 : 60;
        const yMargin = vertical ? 60 : 28;
        return x >= xMargin && x <= LOGICAL_W - xMargin &&
            y >= yMargin && y <= LOGICAL_H - yMargin;
    }

    // Sprite footprint in canvas coordinates, including its threshold and shadow.
    function placeLandmark(point, edge, inset, [left, top, right, bottom]) {
        const x = clamp(point.x + edge.x * inset, 3 - left, LOGICAL_W - 3 - right);
        const y = clamp(point.y + edge.y * inset, 3 - top, LOGICAL_H - 3 - bottom);
        return {
            x, y, edge,
            bounds: {left: x + left, top: y + top, right: x + right, bottom: y + bottom},
        };
    }

    function rectGap(a, b) {
        return Math.hypot(
            Math.max(0, a.left - b.right, b.left - a.right),
            Math.max(0, a.top - b.bottom, b.top - a.bottom),
        );
    }

    function roadSegmentWithinGap(bounds, segment, gap) {
        if (rectGap(bounds, segment.bounds) >= gap) return false;
        const {ax, ay, bx, by, dx, dy, len} = segment;
        const {left, right, top, bottom} = bounds;
        const tLeft = dx ? clamp((left - ax) / dx, 0, 1) : 0;
        const tRight = dx ? clamp((right - ax) / dx, 0, 1) : 1;
        const yLeft = ay + dy * tLeft;
        const yRight = ay + dy * tRight;
        // Check for an intersection before measuring the nearest corners and endpoints.
        if (segment.bounds.left <= right && segment.bounds.right >= left &&
            Math.min(yLeft, yRight) <= bottom && Math.max(yLeft, yRight) >= top) return true;
        if (rectGap(bounds, {left: ax, right: ax, top: ay, bottom: ay}) < gap ||
            rectGap(bounds, {left: bx, right: bx, top: by, bottom: by}) < gap) return true;
        for (const x of [left, right]) {
            for (const y of [top, bottom]) {
                const t = len ? clamp(((x - ax) * dx + (y - ay) * dy) / (len * len), 0, 1) : 0;
                if (Math.hypot(x - ax - t * dx, y - ay - t * dy) < gap) return true;
            }
        }
        return false;
    }

    function badgeBounds(x, y, width) {
        return {left: x - width / 2, top: y - 9, right: x + width / 2, bottom: y + 9};
    }

    function buildMapPaths(mapData) {
        const info = getMapInfo(mapData);
        const labels = info.vertical ? ["Jalur Kiri", "Jalur Kanan"] : ["Jalur Atas", "Jalur Bawah"];
        const lanes = [];
        const rawPaths = mapData?.paths;
        if (Array.isArray(rawPaths) && rawPaths.length > 0) {
            rawPaths.forEach((p, idx) => {
                if (!p || !Array.isArray(p.path_points) || p.path_points.length < 2) return;
                const pathId = String(p.path_id || `lane_${idx}`);
                const helper = buildPathHelper(p.path_points);
                const firstPt = helper.pts[0];
                lanes.push({
                    pathId,
                    laneIndex: idx,
                    label: String(p.label || labels[idx]),
                    helper,
                    spawnX: typeof p.spawn_x === "number" ? p.spawn_x : Number(firstPt.x),
                    spawnY: typeof p.spawn_y === "number" ? p.spawn_y : Number(firstPt.y),
                });
            });
        }
        if (lanes.length === 0) {
            const helper = buildPathHelper(mapData?.path_points);
            const firstPt = helper.pts[0];
            lanes.push({
                pathId: "lane_0",
                laneIndex: 0,
                label: "Jalur",
                helper,
                spawnX: Number(firstPt.x),
                spawnY: Number(firstPt.y),
            });
        }
        const byId = new Map(lanes.map((lane) => [lane.pathId, lane]));
        const rawMerge = mapData?.merge_point;
        const mergePoint = (rawMerge && typeof rawMerge.x === "number" && typeof rawMerge.y === "number")
            ? {x: Number(rawMerge.x), y: Number(rawMerge.y)}
            : null;
        const primary = lanes[0].helper;
        const basePoint = mapData?.base_point || primary.pts[primary.pts.length - 1];
        const fortressFootprint = [-30, -37, 30, 31];
        const base = placeLandmark(basePoint, info.baseEdge, 42, fortressFootprint);
        const slots = mapData?.slots || [];
        const slotRadius = (Number(mapData?.slot_radius) || 24) + 4;
        const roadRadius = (Number(mapData?.path_width) || 50) / 2 + 6;
        const roadSegments = lanes.flatMap((lane) => lane.helper.segs.map((segment) => {
            const {ax, ay, bx, by} = segment;
            return {...segment, bounds: {
                left: Math.min(ax, bx), right: Math.max(ax, bx), top: Math.min(ay, by), bottom: Math.max(ay, by),
            }};
        }));
        lanes.forEach((lane) => {
            const edge = info.spawnEdge;
            const footprint = info.vertical
                ? [-34, edge.y > 0 ? -16 : -22, 34, edge.y > 0 ? 22 : 16]
                : [edge.x > 0 ? -23 : -29, -33, edge.x > 0 ? 29 : 23, 31];
            lane.gate = placeLandmark({x: lane.spawnX, y: lane.spawnY}, edge, 34, footprint);
            if (mergePoint) lane.mergeDist = lane.helper.closestPoint(mergePoint.x, mergePoint.y).alongDist;
        });
        const landmarks = [base, ...lanes.map((lane) => lane.gate)];
        const occupiedBadges = [];
        function reserveBadge(mark, width, sides, offsets, gaps, maxDistance = Infinity) {
            const {left, right, top, bottom} = mark.bounds;
            for (const gap of gaps) {
                for (const side of sides) {
                    const verticalSide = side === "left" || side === "right";
                    for (const offset of offsets) {
                        const x = verticalSide
                            ? (side === "left" ? left - gap - width / 2 : right + gap + width / 2)
                            : clamp(mark.x + offset, width / 2 + 3, LOGICAL_W - width / 2 - 3);
                        const y = verticalSide ? mark.y + offset : (side === "top" ? top - gap - 9 : bottom + gap + 9);
                        const bounds = badgeBounds(x, y, width);
                        if (bounds.left < 3 || bounds.right > LOGICAL_W - 3 ||
                            bounds.top < 3 || bounds.bottom > LOGICAL_H - 3 ||
                            rectGap(bounds, mark.bounds) > maxDistance) continue;
                        if (slots.some(({x, y}) => rectGap(bounds, {left: x, right: x, top: y, bottom: y}) < slotRadius) ||
                            occupiedBadges.some((other) => rectGap(bounds, other) < 4) ||
                            landmarks.some((other) => rectGap(bounds, other.bounds) < 4) ||
                            roadSegments.some((segment) => roadSegmentWithinGap(bounds, segment, roadRadius))) continue;
                        occupiedBadges.push(bounds);
                        return {x, y, width, bounds};
                    }
                }
            }
            return null;
        }
        const beside = (x) => x < LOGICAL_W / 2 ? ["left", "right"] : ["right", "left"];
        const baseSides = info.vertical ? beside(base.x) : ["top", "bottom"];
        const offsets = [0, -8, 8, -16, 16, -24, 24, -32, 32];
        const horizontalOffsets = [...offsets, -40, 40, -48, 48, -56, 56, -64, 64];
        base.badge = reserveBadge(base, 54, baseSides, info.vertical ? offsets : horizontalOffsets, [10, 8, 6, 12], 12);
        if (!base.badge && !info.vertical) {
            // Move along the same final straight when a slot crowds the sign at the edge.
            const trunk = primary.segs[primary.segs.length - 1];
            for (const inset of [50, 58, 66, 74, 82, 90, 98]) {
                if (inset + 12 > Math.abs(trunk.bx - trunk.ax)) break;
                const candidate = placeLandmark(basePoint, info.baseEdge, inset, fortressFootprint);
                const badge = reserveBadge(candidate, 54, baseSides, horizontalOffsets, [10, 8, 6, 12], 12);
                if (!badge) continue;
                Object.assign(base, candidate, {badge});
                break;
            }
        }
        if (!base.badge) {
            base.badge = reserveBadge(base, 50, baseSides, [...horizontalOffsets, -72, 72, -80, 80, -88, 88], [12, 16, 20], 40);
        }
        const gateGaps = [8, 4, 12, 16, 20, 24, 30];
        const bossGaps = [...gateGaps, 36, 42, 48, 54, 60];
        const compactGaps = [...bossGaps, 68, 76, 84, 92, 100];
        lanes.forEach(({gate}) => {
            const sides = info.vertical ? beside(gate.x) : ["top", "bottom"];
            gate.badge = reserveBadge(gate, info.vertical ? 90 : 82, sides, info.vertical ? offsets : horizontalOffsets,
                info.vertical ? [8, 12] : gateGaps);
            if (!gate.badge && !info.vertical) {
                gate.badge = reserveBadge(gate, 72, sides, horizontalOffsets, compactGaps);
            }
        });
        lanes.forEach(({gate}) => {
            const sides = info.vertical ? beside(gate.x) : ["bottom", "top"];
            const step = 22 * gate.edge.y;
            gate.bossBadge = reserveBadge(gate, 63, sides, info.vertical ? [step, -step, 0] : horizontalOffsets,
                info.vertical ? [8, 12] : bossGaps);
            if (!gate.bossBadge && !info.vertical) {
                gate.bossBadge = reserveBadge(gate, 52, sides, horizontalOffsets, compactGaps);
            }
        });
        lanes.forEach((lane) => {
            // Keep the simulation endpoint, but stop painting the trunk beneath the fortress.
            const {segs} = lane.helper;
            const trunk = segs[segs.length - 1];
            const {x, y, edge} = base;
            const approach = ((x + edge.x * 14 - trunk.ax) * trunk.dx +
                (y + edge.y * 14 - trunk.ay) * trunk.dy) / (trunk.len || 1);
            lane.roadEnd = trunk.start + clamp(approach, 0, trunk.len);
        });

        function getLane(laneIndex, pathId) {
            if (pathId && byId.has(pathId)) return byId.get(pathId);
            if (typeof laneIndex === "number" && Number.isInteger(laneIndex) && lanes[laneIndex]) {
                return lanes[laneIndex];
            }
            return lanes[0];
        }

        function distToAnyPath(px, py) {
            let best = Infinity;
            for (let i = 0; i < lanes.length; i++) {
                const d = lanes[i].helper.distToPath(px, py);
                if (d < best) best = d;
            }
            return best;
        }

        function closestPointAny(px, py, preferredPathId = null) {
            if (preferredPathId && byId.has(preferredPathId)) {
                const lane = byId.get(preferredPathId);
                const cp = lane.helper.closestPoint(px, py);
                return {
                    pathId: lane.pathId,
                    laneIndex: lane.laneIndex,
                    label: lane.label,
                    ...cp,
                };
            }
            let best = null;
            for (let i = 0; i < lanes.length; i++) {
                const lane = lanes[i];
                const cp = lane.helper.closestPoint(px, py);
                if (!best || cp.dist < best.dist) {
                    best = {
                        pathId: lane.pathId,
                        laneIndex: lane.laneIndex,
                        label: lane.label,
                        ...cp,
                    };
                }
            }
            return best;
        }

        return {
            ...info,
            lanes,
            byId,
            base,
            mergePoint,
            isDual: lanes.length >= 2,
            getLane,
            distToAnyPath,
            closestPointAny,
        };
    }

    function createUnitIconSvg(unitType) {
        const ns = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(ns, "svg");
        svg.setAttribute("viewBox", "0 0 24 24");
        svg.setAttribute("width", "24");
        svg.setAttribute("height", "24");
        svg.setAttribute("fill", "none");
        svg.setAttribute("aria-hidden", "true");
        svg.classList.add("cw-tw-unit-svg");

        const mk = (tag, attrs) => {
            const el = document.createElementNS(ns, tag);
            Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, String(v)));
            return el;
        };

        if (unitType === "archer") {
            svg.append(
                mk("path", {d: "M7 4c6 2.5 6 13.5 0 16", stroke: "#10b981", "stroke-width": 2.2, "stroke-linecap": "round"}),
                mk("line", {x1: 7, y1: 4.5, x2: 7, y2: 19.5, stroke: "#d1fae5", "stroke-width": 1.2, opacity: 0.7}),
                mk("line", {x1: 4, y1: 12, x2: 19.5, y2: 12, stroke: "#fde68a", "stroke-width": 2.2, "stroke-linecap": "round"}),
                mk("polyline", {points: "16,8.8 20,12 16,15.2", stroke: "#fde68a", "stroke-width": 2.1, "stroke-linecap": "round", "stroke-linejoin": "round"}),
            );
        } else if (unitType === "mage") {
            svg.append(
                mk("polygon", {points: "12,2.5 19,12 12,21.5 5,12", fill: "#6d28d9", stroke: "#c4b5fd", "stroke-width": 1.8, "stroke-linejoin": "round"}),
                mk("polygon", {points: "12,5.8 15.8,12 12,18.2 8.2,12", fill: "#67e8f9", opacity: 0.9}),
                mk("line", {x1: 12, y1: 5.8, x2: 12, y2: 18.2, stroke: "#ecfeff", "stroke-width": 1, opacity: 0.85}),
            );
        } else if (unitType === "cannon") {
            svg.append(
                mk("rect", {x: 8.5, y: 3.5, width: 7, height: 11.5, rx: 2, fill: "#334155", stroke: "#fbbf24", "stroke-width": 1.6}),
                mk("line", {x1: 7.5, y1: 4.5, x2: 16.5, y2: 4.5, stroke: "#fed7aa", "stroke-width": 2, "stroke-linecap": "round"}),
                mk("circle", {cx: 12, cy: 15.5, r: 5.2, fill: "#f59e0b", stroke: "#fef3c7", "stroke-width": 1.5}),
                mk("circle", {cx: 12, cy: 15.5, r: 1.8, fill: "#78350f"}),
            );
        } else {
            svg.append(
                mk("path", {d: "M12 3L19 6.2v5.6c0 4.4-3 7.8-7 9.4-4-1.6-7-5-7-9.4V6.2L12 3z", fill: "#0284c7", stroke: "#e0f2fe", "stroke-width": 1.8, "stroke-linejoin": "round"}),
                mk("line", {x1: 12, y1: 6.5, x2: 12, y2: 17.5, stroke: "#bae6fd", "stroke-width": 1.8, "stroke-linecap": "round"}),
                mk("line", {x1: 8.2, y1: 10.8, x2: 15.8, y2: 10.8, stroke: "#bae6fd", "stroke-width": 1.8, "stroke-linecap": "round"}),
            );
        }
        return svg;
    }

    function buildEnvironment(mapData, mapPaths) {
        const rng = mulberry32(mapData.map_seed || 42);
        const slots = Array.isArray(mapData.slots) ? mapData.slots : [];
        const halfPath = (Number(mapData.path_width) || 50) / 2;
        const slotR = Number(mapData.slot_radius) || 24;
        const mergePt = mapPaths.mergePoint;
        const {biome, base} = mapPaths;
        const landmarks = [base, ...mapPaths.lanes.map((lane) => lane.gate)];
        const badges = landmarks.flatMap((mark) => [mark.badge, mark.bossBadge].filter(Boolean));

        function isClear(x, y, radius) {
            if (x < radius || x > LOGICAL_W - radius || y < radius || y > LOGICAL_H - radius) return false;
            if (mapPaths.distToAnyPath(x, y) < halfPath + 10 + radius) return false;
            if (mergePt && Math.hypot(x - mergePt.x, y - mergePt.y) < halfPath + 12 + radius) return false;
            const point = {left: x, right: x, top: y, bottom: y};
            if (landmarks.some((mark) => rectGap(point, mark.bounds) < radius + 5)) return false;
            if (badges.some((badge) => rectGap(point, badge.bounds) < radius + 3)) return false;
            return slots.every((slot) => Math.hypot(x - slot.x, y - slot.y) >= slotR + 8 + radius);
        }

        // Organic grass patches across the battlefield
        const patches = [];
        for (let i = 0; i < 18; i++) {
            patches.push({
                x: rng() * LOGICAL_W,
                y: rng() * LOGICAL_H,
                rx: 48 + rng() * 96,
                ry: 28 + rng() * 62,
                rot: (rng() - 0.5) * 1.4,
                tone: rng(),
            });
        }

        // Subtle topographic contour lines
        const contours = [];
        for (let i = 0; i < 4; i++) {
            const cx = 120 + rng() * (LOGICAL_W - 240);
            const cy = 90 + rng() * (LOGICAL_H - 180);
            contours.push({
                cx,
                cy,
                rx: 90 + rng() * 110,
                ry: 55 + rng() * 65,
                rot: (rng() - 0.5) * 1.2,
            });
        }

        // Optional pond in a quiet corner
        let pond = null;
        const corners = [
            {x: 118, y: 84},
            {x: LOGICAL_W - 122, y: 86},
            {x: 118, y: LOGICAL_H - 84},
            {x: LOGICAL_W - 122, y: LOGICAL_H - 86},
            {x: 260, y: 68},
            {x: LOGICAL_W - 260, y: LOGICAL_H - 68},
        ];
        for (const c of biome === "desert" ? [] : corners) {
            const px = c.x + (rng() - 0.5) * 44;
            const py = c.y + (rng() - 0.5) * 28;
            if (isClear(px, py, 65)) {
                pond = {
                    x: px,
                    y: py,
                    rx: 42 + rng() * 14,
                    ry: 24 + rng() * 8,
                    radius: 65,
                    rot: (rng() - 0.5) * 0.45,
                    lily1: {dx: -12 + rng() * 8, dy: -4 + rng() * 8, r: 4.5},
                    lily2: {dx: 10 + rng() * 10, dy: -2 + rng() * 9, r: 3.6},
                };
                break;
            }
        }
        if (!pond && biome === "snow") {
            for (let i = 0; i < 140 && !pond; i++) {
                const x = 40 + rng() * (LOGICAL_W - 80);
                const y = 40 + rng() * (LOGICAL_H - 80);
                if (isClear(x, y, 40)) pond = {x, y, rx: 33, ry: 19, rot: -0.32, radius: 40};
            }
        }

        // Fine grass tufts & speckles
        const tufts = [];
        for (let i = 0; i < 80; i++) {
            const x = 14 + rng() * (LOGICAL_W - 28);
            const y = 14 + rng() * (LOGICAL_H - 28);
            if (!isClear(x, y, 10)) continue;
            if (pond && Math.hypot((x - pond.x) / pond.rx, (y - pond.y) / pond.ry) < 1.15) continue;
            tufts.push({x, y, s: 2.8 + rng() * 3.2, shade: rng()});
        }

        // Deterministic props (pine trees, flowering bushes, mossy stones, crates)
        const props = [];
        function isClearForProp(x, y, radius) {
            if (!isClear(x, y, radius)) return false;
            if (pond && Math.hypot(x - pond.x, y - pond.y) < pond.radius + radius) return false;
            for (const other of props) {
                if (Math.hypot(x - other.x, y - other.y) < radius + other.r + 8) return false;
            }
            return true;
        }

        // Place the signature props before filling in the smaller details.
        const tallProps = biome === "snow" ? [["snowman", 3], ["pine", 15]]
            : biome === "desert" ? [["cactus", 16]] : [["tree", 18]];
        for (const [kind, target] of tallProps) {
            for (let i = 0, count = 0; i < 160 && count < target; i++) {
                const x = 30 + rng() * (LOGICAL_W - 60);
                const y = 30 + rng() * (LOGICAL_H - 60);
                const r = 18 + rng() * 9;
                if (!isClearForProp(x, y, r + (kind === "tree" ? 5 : 0))) continue;
                props.push({kind, x, y, r, shade: rng(), variant: Math.floor(rng() * 3)});
                count++;
            }
        }

        // Flowering bushes, mossy boulders & outpost wooden crates
        for (let i = 0; i < 95 && props.length < 48; i++) {
            const x = 24 + rng() * (LOGICAL_W - 48);
            const y = 24 + rng() * (LOGICAL_H - 48);
            const roll = rng();
            const kind = roll < 0.48 ? "bush" : roll < 0.85 || biome !== "forest" ? "stone" : "crate";
            const r = kind === "crate" ? 14 : 12 + rng() * 6;
            if (!isClearForProp(x, y, r + (biome === "forest" ? 5 : 0))) continue;
            props.push({
                kind,
                x,
                y,
                r,
                shade: rng(),
                rot: (rng() - 0.5) * 0.6,
                flowerColor: roll < 0.24 ? "#fde047" : roll < 0.36 ? "#f9a8d4" : "#fef3c7",
            });
        }

        // Deterministic road cobbles / pebbles across all lanes (without doubling shared trunk)
        const pebbles = [];
        const addPebblesForLane = (lane, stopBeforeMerge) => {
            const helper = lane.helper;
            const end = stopBeforeMerge && mergePt ? lane.mergeDist - 10 : lane.roadEnd - 12;
            for (let d = 28; d < end; d += 18 + rng() * 16) {
                const p = helper.posAtDist(d);
                const nx = -Math.sin(p.angle);
                const ny = Math.cos(p.angle);
                const off = (rng() - 0.5) * (halfPath * 1.45);
                pebbles.push({
                    x: p.x + nx * off,
                    y: p.y + ny * off,
                    rx: 2.2 + rng() * 4.2,
                    ry: 1.6 + rng() * 2.6,
                    rot: rng() * Math.PI,
                    shade: rng(),
                });
            }
        };
        mapPaths.lanes.forEach((lane, idx) => {
            addPebblesForLane(lane, idx > 0);
        });

        // Subtle atmospheric motes / fireflies
        const motes = [];
        for (let i = 0; i < 14; i++) {
            motes.push({
                x: 40 + rng() * (LOGICAL_W - 80),
                y: 40 + rng() * (LOGICAL_H - 80),
                r: 1.2 + rng() * 1.4,
                phase: rng() * Math.PI * 2,
                speed: 0.45 + rng() * 0.65,
                driftX: (rng() - 0.5) * 14,
                driftY: (rng() - 0.5) * 10,
            });
        }

        // The road clearance includes a four-pixel buffer for the eight-pixel sampling stride.
        const critterRoutes = [];
        if (biome !== "forest") {
            const radius = 24;
            const stride = 8;
            for (const vertical of [false, true]) {
                // Side-on silhouettes stay legible on narrow screens.
                if (critterRoutes.length) break;
                const extent = vertical ? LOGICAL_H : LOGICAL_W;
                const across = vertical ? LOGICAL_W : LOGICAL_H;
                for (let fixed = 32; fixed < across - 28; fixed += 24) {
                    let start = null;
                    for (let d = 32; d <= extent - 24; d += stride) {
                        const x = vertical ? fixed : d;
                        const y = vertical ? d : fixed;
                        const clear = d < extent - 28 && isClear(x, y, radius) &&
                            props.every((p) => Math.hypot(x - p.x, y - p.y) >= p.r + radius) &&
                            (!pond || Math.hypot(x - pond.x, y - pond.y) >= pond.radius + radius);
                        if (clear) {
                            start ??= d;
                        } else if (start !== null) {
                            const length = d - stride - start;
                            if (length >= 72) critterRoutes.push({vertical, fixed, start, length});
                            start = null;
                        }
                    }
                }
            }
        }

        return {patches, contours, pond, tufts, props, pebbles, motes, critterRoutes};
    }

    const SFX_MUTE_KEY = "cw_tower_sfx_muted";

    function createSfxEngine() {
        const MASTER_GAIN = 0.84;
        const ACTION_BUS_GAIN = 0.55;
        const IMPACT_BUS_GAIN = 0.95;
        const MAX_ACTION_VOICES = 6;
        const MAX_IMPACT_VOICES = 12;
        const MAX_TOTAL_VOICES = 16;
        const NOISE_OFFSETS = [0, 0.12, 0.24, 0.36];

        let muted = false;
        try {
            muted = localStorage.getItem(SFX_MUTE_KEY) === "1";
        } catch (_) { /* ignore storage restrictions */ }

        let audioCtx = null;
        let actionBus = null;
        let impactBus = null;
        let compressor = null;
        let masterGain = null;
        let noiseBuffer = null;
        let unavailable = false;
        let noiseOffsetIdx = 0;
        const lastPlayed = Object.create(null);
        const activeVoices = {action: 0, impact: 0};

        function ensureContext() {
            if (unavailable) return null;
            if (audioCtx) return audioCtx;
            try {
                const AudioCtor = window.AudioContext || window.webkitAudioContext;
                if (!AudioCtor) {
                    unavailable = true;
                    return null;
                }
                const ac = new AudioCtor();

                const aBus = ac.createGain();
                aBus.gain.value = ACTION_BUS_GAIN;

                const iBus = ac.createGain();
                iBus.gain.value = IMPACT_BUS_GAIN;

                const comp = ac.createDynamicsCompressor();
                comp.threshold.value = -4;
                comp.knee.value = 6;
                comp.ratio.value = 12;
                comp.attack.value = 0.002;
                comp.release.value = 0.06;

                const gain = ac.createGain();
                gain.gain.value = muted ? 0 : MASTER_GAIN;

                aBus.connect(comp);
                iBus.connect(comp);
                comp.connect(gain);
                gain.connect(ac.destination);

                const bufLen = Math.max(1, Math.floor(ac.sampleRate * 0.7));
                const buf = ac.createBuffer(1, bufLen, ac.sampleRate);
                const ch = buf.getChannelData(0);
                let sumSq = 0;
                for (let i = 0; i < bufLen; i++) {
                    const sample = Math.random() * 2 - 1;
                    ch[i] = sample;
                    sumSq += sample * sample;
                }
                const rms = Math.sqrt(sumSq / bufLen);
                if (rms > 0.0001) {
                    const targetRms = 0.56;
                    const norm = Math.min(1.15, targetRms / rms);
                    for (let i = 0; i < bufLen; i++) {
                        ch[i] = clamp(ch[i] * norm, -1, 1);
                    }
                }

                audioCtx = ac;
                actionBus = aBus;
                impactBus = iBus;
                compressor = comp;
                masterGain = gain;
                noiseBuffer = buf;
                return audioCtx;
            } catch (_) {
                unavailable = true;
                return null;
            }
        }

        function unlock() {
            const ac = ensureContext();
            if (!ac) return;
            try {
                if (ac.state === "suspended") {
                    const p = ac.resume();
                    if (p && typeof p.catch === "function") p.catch(() => {});
                }
            } catch (_) { /* ignore blocked resume */ }
        }

        function canPlay() {
            if (muted || document.hidden || unavailable) return false;
            return Boolean(audioCtx && actionBus && impactBus && compressor && audioCtx.state === "running");
        }

        function allow(key, minGapMs) {
            const now = performance.now();
            const prev = lastPlayed[key] || 0;
            if (now - prev < minGapMs) return false;
            lastPlayed[key] = now;
            return true;
        }

        function acquireVoice(busKey) {
            const key = busKey === "action" ? "action" : "impact";
            const total = activeVoices.action + activeVoices.impact;
            if (total >= MAX_TOTAL_VOICES) return false;
            if (key === "action" && activeVoices.action >= MAX_ACTION_VOICES) return false;
            if (key === "impact" && activeVoices.impact >= MAX_IMPACT_VOICES) return false;
            activeVoices[key] += 1;
            return true;
        }

        function releaseVoice(busKey) {
            const key = busKey === "action" ? "action" : "impact";
            activeVoices[key] = Math.max(0, activeVoices[key] - 1);
        }

        function safeDisconnect(nodes) {
            for (let i = 0; i < nodes.length; i++) {
                try { nodes[i].disconnect(); } catch (_) { /* ignore */ }
            }
        }

        function playTone({
            type = "triangle",
            freqStart = 440,
            freqEnd = null,
            freqMid = null,
            midRatio = 0.45,
            startOffset = 0,
            duration = 0.1,
            gain = 0.15,
            attack = 0.004,
            filterType = null,
            filterStart = null,
            filterEnd = null,
            filterMid = null,
            q = 1.2,
            bus = "impact",
        }) {
            if (!canPlay()) return;
            const busKey = bus === "action" ? "action" : "impact";
            const dest = busKey === "action" ? actionBus : impactBus;
            if (!dest || !acquireVoice(busKey)) return;

            let released = false;
            const nodes = [];
            const finalize = () => {
                if (released) return;
                released = true;
                safeDisconnect(nodes);
                releaseVoice(busKey);
            };

            try {
                const ac = audioCtx;
                const t0 = ac.currentTime + startOffset;
                const t1 = t0 + Math.max(0.015, duration);
                const osc = ac.createOscillator();
                const g = ac.createGain();
                nodes.push(osc, g);

                osc.type = type;
                osc.frequency.setValueAtTime(Math.max(20, freqStart), t0);
                if (freqMid !== null) {
                    const tm = t0 + duration * midRatio;
                    osc.frequency.exponentialRampToValueAtTime(Math.max(20, freqMid), tm);
                }
                if (freqEnd !== null) {
                    osc.frequency.exponentialRampToValueAtTime(Math.max(20, freqEnd), t1);
                }

                g.gain.setValueAtTime(0.0001, t0);
                g.gain.linearRampToValueAtTime(Math.max(0.0002, gain), t0 + Math.min(attack, duration * 0.4));
                g.gain.exponentialRampToValueAtTime(0.0001, t1);

                if (filterType && filterStart !== null) {
                    const flt = ac.createBiquadFilter();
                    flt.type = filterType;
                    flt.Q.value = q;
                    flt.frequency.setValueAtTime(Math.max(40, filterStart), t0);
                    if (filterMid !== null) {
                        flt.frequency.exponentialRampToValueAtTime(Math.max(40, filterMid), t0 + duration * midRatio);
                    }
                    if (filterEnd !== null) {
                        flt.frequency.exponentialRampToValueAtTime(Math.max(40, filterEnd), t1);
                    }
                    osc.connect(flt);
                    flt.connect(g);
                    nodes.push(flt);
                } else {
                    osc.connect(g);
                }
                g.connect(dest);
                osc.onended = finalize;
                osc.start(t0);
                osc.stop(t1 + 0.015);
            } catch (_) {
                finalize();
            }
        }

        function playNoise({
            startOffset = 0,
            duration = 0.14,
            gain = 0.16,
            attack = 0.004,
            filterType = "bandpass",
            filterStart = 900,
            filterEnd = 240,
            q = 1.0,
            bus = "impact",
        }) {
            if (!canPlay() || !noiseBuffer) return;
            const busKey = bus === "action" ? "action" : "impact";
            const dest = busKey === "action" ? actionBus : impactBus;
            if (!dest || !acquireVoice(busKey)) return;

            let released = false;
            const nodes = [];
            const finalize = () => {
                if (released) return;
                released = true;
                safeDisconnect(nodes);
                releaseVoice(busKey);
            };

            try {
                const ac = audioCtx;
                const t0 = ac.currentTime + startOffset;
                const dur = Math.min(noiseBuffer.duration - 0.02, Math.max(0.02, duration));
                const t1 = t0 + dur;
                const src = ac.createBufferSource();
                const flt = ac.createBiquadFilter();
                const g = ac.createGain();
                nodes.push(src, flt, g);

                src.buffer = noiseBuffer;
                flt.type = filterType;
                flt.Q.value = q;
                flt.frequency.setValueAtTime(Math.max(40, filterStart), t0);
                if (filterEnd !== null) {
                    flt.frequency.exponentialRampToValueAtTime(Math.max(40, filterEnd), t1);
                }

                g.gain.setValueAtTime(0.0001, t0);
                g.gain.linearRampToValueAtTime(Math.max(0.0002, gain), t0 + Math.min(attack, dur * 0.35));
                g.gain.exponentialRampToValueAtTime(0.0001, t1);

                src.connect(flt);
                flt.connect(g);
                g.connect(dest);
                src.onended = finalize;
                const maxOffset = Math.max(0, noiseBuffer.duration - dur - 0.015);
                const rawOffset = NOISE_OFFSETS[noiseOffsetIdx % NOISE_OFFSETS.length];
                noiseOffsetIdx = (noiseOffsetIdx + 1) % NOISE_OFFSETS.length;
                const bufOffset = Math.min(maxOffset, rawOffset);
                src.start(t0, bufOffset, dur + 0.01);
                src.stop(t1 + 0.015);
            } catch (_) {
                finalize();
            }
        }

        function jitter() {
            return 0.97 + Math.random() * 0.06;
        }

        const musicalCounters = Object.create(null);

        function musicalStep(key, ratios) {
            const idx = musicalCounters[key] || 0;
            musicalCounters[key] = (idx + 1) % ratios.length;
            const detune = 0.992 + Math.random() * 0.016;
            return ratios[idx] * detune;
        }

        const BOW_RATIOS = [1.0, 1.045, 0.96, 1.08, 0.985];
        const MAGE_RATIOS = [1.0, 1.122, 1.189, 1.335, 0.944];
        const SWORD_RATIOS = [1.0, 1.07, 0.94, 1.13, 0.97];
        const MOB_BREAK_RATIOS = [1.0, 0.93, 1.06, 0.89, 1.11];

        return {
            isMuted() { return muted; },
            setMuted(next) {
                muted = Boolean(next);
                try {
                    localStorage.setItem(SFX_MUTE_KEY, muted ? "1" : "0");
                } catch (_) { /* ignore */ }
                if (audioCtx && masterGain) {
                    try {
                        const target = muted ? 0 : MASTER_GAIN;
                        masterGain.gain.cancelScheduledValues(audioCtx.currentTime);
                        masterGain.gain.setTargetAtTime(target, audioCtx.currentTime, 0.015);
                    } catch (_) {
                        masterGain.gain.value = muted ? 0 : MASTER_GAIN;
                    }
                }
            },
            unlock,
            dispose() {
                if (!audioCtx) return;
                const ac = audioCtx;
                audioCtx = null;
                actionBus = null;
                impactBus = null;
                compressor = null;
                masterGain = null;
                noiseBuffer = null;
                activeVoices.action = 0;
                activeVoices.impact = 0;
                try {
                    const p = ac.close();
                    if (p && typeof p.catch === "function") p.catch(() => {});
                } catch (_) { /* ignore */ }
            },
            playArcherShoot() {
                if (!canPlay() || !allow("archer_shoot", 85)) return;
                const m = musicalStep("archer", BOW_RATIOS);
                // Bowstring twang (wood/gut pluck)
                playTone({
                    type: "triangle",
                    freqStart: 270 * m,
                    freqMid: 185 * m,
                    freqEnd: 130 * m,
                    midRatio: 0.35,
                    duration: 0.095,
                    gain: 0.145,
                    attack: 0.002,
                    filterType: "bandpass",
                    filterStart: 920 * m,
                    filterEnd: 380,
                    q: 1.5,
                    bus: "action",
                });
                // Feathered arrow air whoosh
                playNoise({
                    startOffset: 0.01,
                    duration: 0.055,
                    gain: 0.068,
                    attack: 0.003,
                    filterType: "bandpass",
                    filterStart: 3400 * m,
                    filterEnd: 1550,
                    q: 1.8,
                    bus: "action",
                });
            },
            playMageShoot() {
                if (!canPlay() || !allow("mage_shoot", 115)) return;
                const m = musicalStep("mage", MAGE_RATIOS);
                // Chilled crystal bell fundamental with slow downward shimmer
                playTone({
                    type: "sine",
                    freqStart: 880 * m,
                    freqEnd: 659.25 * m,
                    duration: 0.18,
                    gain: 0.11,
                    attack: 0.004,
                    filterType: "lowpass",
                    filterStart: 2600,
                    filterEnd: 920,
                    q: 1.4,
                    bus: "action",
                });
                // Frost harmonic overtone (fifth/octave shimmer)
                playTone({
                    type: "triangle",
                    startOffset: 0.012,
                    freqStart: 1318.5 * m,
                    freqEnd: 987.77 * m,
                    duration: 0.16,
                    gain: 0.058,
                    attack: 0.005,
                    filterType: "bandpass",
                    filterStart: 2800 * m,
                    filterEnd: 1100,
                    q: 2.0,
                    bus: "action",
                });
            },
            playCannonExplode() {
                if (!canPlay() || !allow("cannon_explode", 145)) return;
                const m = musicalStep("cannon", [1.0, 0.96, 1.04, 0.92]);
                // Heavy short black-powder mortar thud
                playTone({
                    type: "sine",
                    freqStart: 128 * m,
                    freqMid: 66 * m,
                    freqEnd: 38,
                    midRatio: 0.38,
                    duration: 0.24,
                    gain: 0.24,
                    attack: 0.002,
                    bus: "impact",
                });
                // Staggered gravel/debris crunch
                playNoise({
                    startOffset: 0.018,
                    duration: 0.145,
                    gain: 0.195,
                    attack: 0.002,
                    filterType: "bandpass",
                    filterStart: 1350 * m,
                    filterEnd: 360,
                    q: 1.0,
                    bus: "impact",
                });
                // Short low rubble tail
                playNoise({
                    startOffset: 0.025,
                    duration: 0.22,
                    gain: 0.145,
                    attack: 0.004,
                    filterType: "lowpass",
                    filterStart: 520,
                    filterEnd: 140,
                    q: 0.85,
                    bus: "impact",
                });
            },
            playArmySlash() {
                if (!canPlay() || !allow("army_slash", 110)) return;
                const m = musicalStep("sword", SWORD_RATIOS);
                // Metallic steel clash: two gentle inharmonic steel partials + brief edge scrape
                playTone({
                    type: "triangle",
                    freqStart: 1680 * m,
                    freqEnd: 1340 * m,
                    duration: 0.078,
                    gain: 0.085,
                    attack: 0.001,
                    filterType: "bandpass",
                    filterStart: 2400 * m,
                    filterEnd: 1500,
                    q: 2.8,
                    bus: "action",
                });
                playTone({
                    type: "sine",
                    startOffset: 0.004,
                    freqStart: 2470 * m,
                    freqEnd: 1960 * m,
                    duration: 0.072,
                    gain: 0.056,
                    attack: 0.001,
                    bus: "action",
                });
                playNoise({
                    duration: 0.032,
                    gain: 0.055,
                    attack: 0.001,
                    filterType: "highpass",
                    filterStart: 3200 * m,
                    filterEnd: 1900,
                    q: 1.2,
                    bus: "action",
                });
            },
            playMobDestroy(mobType = "standard") {
                if (!canPlay() || !allow("mob_destroy", 65)) return;
                const m = musicalStep("break", MOB_BREAK_RATIOS);
                if (mobType === "heavy" || mobType === "armored") {
                    // Heavier resonant stone/iron shatter
                    playNoise({
                        duration: 0.14,
                        gain: 0.175,
                        attack: 0.0015,
                        filterType: "bandpass",
                        filterStart: 1080 * m,
                        filterEnd: 290,
                        q: 1.15,
                        bus: "impact",
                    });
                    playTone({
                        type: "triangle",
                        freqStart: 195 * m,
                        freqEnd: 62,
                        duration: 0.18,
                        gain: 0.17,
                        attack: 0.002,
                        bus: "impact",
                    });
                    playTone({
                        type: "sine",
                        startOffset: 0.018,
                        freqStart: 540 * m,
                        freqEnd: 310 * m,
                        duration: 0.12,
                        gain: 0.085,
                        attack: 0.002,
                        bus: "impact",
                    });
                } else {
                    // Crisp wood/stone break for light mobs
                    playNoise({
                        duration: 0.068,
                        gain: 0.135,
                        attack: 0.001,
                        filterType: "bandpass",
                        filterStart: 1650 * m,
                        filterEnd: 620,
                        q: 1.25,
                        bus: "impact",
                    });
                    playTone({
                        type: "triangle",
                        freqStart: 320 * m,
                        freqEnd: 125 * m,
                        duration: 0.088,
                        gain: 0.12,
                        attack: 0.0015,
                        bus: "impact",
                    });
                }
            },
            playMobLeak() {
                if (!canPlay() || !allow("mob_leak", 130)) return;
                // Wooden gate breach thud + iron warning bell
                playTone({
                    type: "sine",
                    freqStart: 155,
                    freqEnd: 52,
                    duration: 0.2,
                    gain: 0.21,
                    attack: 0.002,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    startOffset: 0.015,
                    freqStart: 587.33,
                    freqEnd: 554.37,
                    duration: 0.22,
                    gain: 0.12,
                    attack: 0.002,
                    filterType: "bandpass",
                    filterStart: 1200,
                    filterEnd: 640,
                    q: 2.0,
                    bus: "impact",
                });
            },
            playBossAppear() {
                if (!canPlay() || !allow("boss_appear", 400)) return;
                // War drum hit
                playTone({
                    type: "sine",
                    freqStart: 112,
                    freqEnd: 40,
                    duration: 0.34,
                    gain: 0.22,
                    attack: 0.003,
                    bus: "impact",
                });
                // Breath noise swell
                playNoise({
                    startOffset: 0.04,
                    duration: 0.22,
                    gain: 0.095,
                    attack: 0.05,
                    filterType: "bandpass",
                    filterStart: 700,
                    filterEnd: 1150,
                    q: 1.4,
                    bus: "impact",
                });
                // Ominous low war horn blast (slow swell -> sharp brassy peak -> dark sustain)
                playTone({
                    type: "sawtooth",
                    startOffset: 0.03,
                    freqStart: 98,
                    freqMid: 146.83,
                    freqEnd: 130.81,
                    midRatio: 0.34,
                    duration: 0.96,
                    gain: 0.19,
                    attack: 0.14,
                    filterType: "lowpass",
                    filterStart: 340,
                    filterMid: 1450,
                    filterEnd: 580,
                    q: 1.4,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    startOffset: 0.03,
                    freqStart: 146.83,
                    freqMid: 220,
                    freqEnd: 196,
                    midRatio: 0.34,
                    duration: 0.92,
                    gain: 0.125,
                    attack: 0.15,
                    bus: "impact",
                });
            },
            playPlaceUnit(tier = 1) {
                if (!canPlay() || !allow("place_unit", 80)) return;
                const t = clamp(Number(tier) || 1, 1, 4);
                const scale = Math.pow(1.06, t - 1);
                // Solid wood-stone tactical stamp
                playTone({
                    type: "triangle",
                    freqStart: 175,
                    freqEnd: 74,
                    duration: 0.09,
                    gain: 0.18,
                    attack: 0.002,
                    bus: "impact",
                });
                playNoise({
                    duration: 0.065,
                    gain: 0.12,
                    attack: 0.001,
                    filterType: "bandpass",
                    filterStart: 620,
                    filterEnd: 240,
                    q: 1.2,
                    bus: "impact",
                });
                // Subtle confirmation bell scaled by tier
                playTone({
                    type: "sine",
                    startOffset: 0.035,
                    freqStart: 587.33 * scale,
                    duration: 0.14,
                    gain: 0.095,
                    attack: 0.003,
                    bus: "impact",
                });
            },
            playSellUnit() {
                if (!canPlay() || !allow("sell_unit", 80)) return;
                // Double metallic gold coin clink
                playTone({
                    type: "sine",
                    freqStart: 1760,
                    duration: 0.085,
                    gain: 0.125,
                    attack: 0.0015,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    freqStart: 2637,
                    duration: 0.065,
                    gain: 0.055,
                    attack: 0.001,
                    bus: "impact",
                });
                playTone({
                    type: "sine",
                    startOffset: 0.068,
                    freqStart: 2093,
                    duration: 0.15,
                    gain: 0.135,
                    attack: 0.0015,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    startOffset: 0.068,
                    freqStart: 3136,
                    duration: 0.11,
                    gain: 0.055,
                    attack: 0.001,
                    bus: "impact",
                });
            },
            playRallyCommand() {
                if (!canPlay() || !allow("rally_command", 120)) return;
                // Short two-note medieval command bugle call (D4 -> A4)
                playTone({
                    type: "sawtooth",
                    freqStart: 293.66,
                    duration: 0.11,
                    gain: 0.11,
                    attack: 0.014,
                    filterType: "lowpass",
                    filterStart: 780,
                    filterEnd: 1250,
                    q: 1.2,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    freqStart: 293.66,
                    duration: 0.11,
                    gain: 0.1,
                    attack: 0.012,
                    bus: "impact",
                });
                playTone({
                    type: "sawtooth",
                    startOffset: 0.1,
                    freqStart: 440,
                    duration: 0.21,
                    gain: 0.125,
                    attack: 0.012,
                    filterType: "lowpass",
                    filterStart: 1350,
                    filterEnd: 760,
                    q: 1.1,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    startOffset: 0.1,
                    freqStart: 440,
                    duration: 0.21,
                    gain: 0.11,
                    attack: 0.01,
                    bus: "impact",
                });
            },
            playWaveStart() {
                if (!canPlay() || !allow("wave_start", 250)) return;
                // Breathy war horn swell rising a fifth (G3 -> D4)
                playNoise({
                    duration: 0.16,
                    gain: 0.06,
                    attack: 0.04,
                    filterType: "bandpass",
                    filterStart: 620,
                    filterEnd: 980,
                    q: 1.4,
                    bus: "impact",
                });
                playTone({
                    type: "sawtooth",
                    freqStart: 196,
                    freqMid: 293.66,
                    freqEnd: 293.66,
                    midRatio: 0.42,
                    duration: 0.56,
                    gain: 0.155,
                    attack: 0.095,
                    filterType: "lowpass",
                    filterStart: 420,
                    filterMid: 1580,
                    filterEnd: 720,
                    q: 1.2,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    freqStart: 196,
                    freqMid: 293.66,
                    freqEnd: 293.66,
                    midRatio: 0.42,
                    duration: 0.58,
                    gain: 0.135,
                    attack: 0.095,
                    bus: "impact",
                });
            },
            playWaveClear() {
                if (!canPlay() || !allow("wave_clear", 200)) return;
                // Bright ascending harp/bell tactical chord (D5, F#5, A5, D6)
                const notes = [
                    {t: 0, f: 587.33, d: 0.24},
                    {t: 0.065, f: 739.99, d: 0.24},
                    {t: 0.13, f: 880.0, d: 0.26},
                    {t: 0.2, f: 1174.66, d: 0.36},
                ];
                notes.forEach((n) => {
                    playTone({type: "triangle", startOffset: n.t, freqStart: n.f, duration: n.d, gain: 0.145, attack: 0.004, bus: "impact"});
                    playTone({type: "sine", startOffset: n.t, freqStart: n.f * 2, duration: n.d * 0.72, gain: 0.048, attack: 0.003, bus: "impact"});
                });
            },
            playBossExplode() {
                if (!canPlay() || !allow("boss_explode", 300)) return;
                // 3 staggered siege mortar & crumbling stone impacts
                [0, 0.17, 0.34].forEach((offset, idx) => {
                    const scale = idx === 2 ? 1.08 : 0.88 + idx * 0.08;
                    playNoise({
                        startOffset: offset,
                        duration: idx === 2 ? 0.34 : 0.21,
                        gain: 0.185 * scale,
                        attack: 0.002,
                        filterType: "bandpass",
                        filterStart: 920 - idx * 140,
                        filterEnd: 165,
                        q: 0.95,
                        bus: "impact",
                    });
                    playTone({
                        type: "sine",
                        startOffset: offset,
                        freqStart: 155 - idx * 22,
                        freqEnd: 38,
                        duration: idx === 2 ? 0.32 : 0.19,
                        gain: 0.19 * scale,
                        attack: 0.003,
                        bus: "impact",
                    });
                });
            },
            playVictoryFanfare() {
                if (!canPlay() || !allow("victory", 500)) return;
                // Triumphant ascending medieval harp/bell arpeggio + warm triad
                const seq = [
                    {t: 0, f: 440.0, d: 0.18},
                    {t: 0.09, f: 587.33, d: 0.18},
                    {t: 0.18, f: 739.99, d: 0.18},
                    {t: 0.27, f: 880.0, d: 0.2},
                    {t: 0.37, f: 1174.66, d: 0.48},
                ];
                seq.forEach((n) => {
                    playTone({type: "triangle", startOffset: n.t, freqStart: n.f, duration: n.d, gain: 0.16, attack: 0.005, bus: "impact"});
                });
                playTone({type: "sine", startOffset: 0.37, freqStart: 587.33, duration: 0.48, gain: 0.11, attack: 0.01, bus: "impact"});
                playTone({type: "sine", startOffset: 0.37, freqStart: 739.99, duration: 0.48, gain: 0.1, attack: 0.01, bus: "impact"});
                playTone({type: "sine", startOffset: 0.37, freqStart: 880.0, duration: 0.48, gain: 0.1, attack: 0.01, bus: "impact"});
            },
            playDefeat(withRumble = true) {
                if (!canPlay() || !allow("defeat", 400)) return;
                if (withRumble) {
                    playNoise({
                        duration: 0.5,
                        gain: 0.145,
                        attack: 0.01,
                        filterType: "lowpass",
                        filterStart: 420,
                        filterEnd: 95,
                        q: 0.9,
                        bus: "impact",
                    });
                }
                // Slow descending brass war horn (C4 -> Bb3 -> G3 -> D3)
                const notes = withRumble ? [261.63, 233.08, 196.0, 146.83] : [261.63, 220.0, 174.61];
                notes.forEach((f, idx) => {
                    const dur = idx === notes.length - 1 ? 0.38 : 0.19;
                    playTone({
                        type: "sawtooth",
                        startOffset: idx * 0.16,
                        freqStart: f,
                        freqEnd: f * 0.94,
                        duration: dur,
                        gain: withRumble ? 0.125 : 0.1,
                        attack: 0.025,
                        filterType: "lowpass",
                        filterStart: 760,
                        filterEnd: 340,
                        q: 1.1,
                        bus: "impact",
                    });
                    playTone({
                        type: "triangle",
                        startOffset: idx * 0.16,
                        freqStart: f,
                        freqEnd: f * 0.94,
                        duration: dur,
                        gain: withRumble ? 0.115 : 0.09,
                        attack: 0.022,
                        bus: "impact",
                    });
                });
            },
        };
    }

    // ═══════════════════════════════════════════════════════════
    //  WORKER VIEW
    // ═══════════════════════════════════════════════════════════
    function mountWorker() {
        const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
        const sfx = createSfxEngine();
        const sfxToggleBtn = root.querySelector("[data-tw-sfx-toggle]");
        const sfxLabelEl = root.querySelector("[data-tw-sfx-label]");
        const sfxIconOn = root.querySelector("[data-tw-sfx-icon-on]");
        const sfxIconOff = root.querySelector("[data-tw-sfx-icon-off]");
        const balanceEl = root.querySelector("[data-tw-balance]");
        const noticeEl = root.querySelector("[data-tw-notice]");
        const lobbyEl = root.querySelector("[data-tw-lobby]");

        const resumeEl = root.querySelector("[data-tw-resume]");
        const resumeTitleEl = root.querySelector("[data-tw-resume-title]");
        const resumeDescEl = root.querySelector("[data-tw-resume-desc]");
        const resumeBtn = root.querySelector("[data-tw-resume-btn]");
        const resumeAbandonBtn = root.querySelector("[data-tw-resume-abandon]");
        const resumeConfirmEl = root.querySelector("[data-tw-resume-confirm]");
        const resumeConfirmYes = root.querySelector("[data-tw-resume-confirm-yes]");
        const resumeConfirmNo = root.querySelector("[data-tw-resume-confirm-no]");

        const badgeEl = root.querySelector("[data-tw-badge]");
        const entryCostEl = root.querySelector("[data-tw-entry-cost]");
        const startPtsEl = root.querySelector("[data-tw-starting-points]");
        const baseLivesEl = root.querySelector("[data-tw-base-lives]");
        const refundPctEl = root.querySelector("[data-tw-refund-percent]");
        const lobbyWaveRewardsEl = root.querySelector("[data-tw-lobby-wave-rewards]");
        const maxRewardEl = root.querySelector("[data-tw-max-reward]");
        const lobbyReasonEl = root.querySelector("[data-tw-lobby-reason]");
        const startBtn = root.querySelector("[data-tw-start-btn]");
        const unitSummaryEl = root.querySelector("[data-tw-unit-summary]");

        const arenaEl = root.querySelector("[data-tw-arena]");
        const hudWaveEl = root.querySelector("[data-tw-hud-wave]");
        const hudPhaseEl = root.querySelector("[data-tw-hud-phase]");
        const hudPointsEl = root.querySelector("[data-tw-hud-points]");
        const hudLivesChip = root.querySelector("[data-tw-hud-lives-chip]");
        const hudLivesEl = root.querySelector("[data-tw-hud-lives]");
        const hudRewardEl = root.querySelector("[data-tw-hud-reward]");
        const hudMobsEl = root.querySelector("[data-tw-hud-mobs]");
        const hudMapEl = document.createElement("div");
        hudMapEl.className = "cw-tw-hud-chip cw-tw-map-chip";
        const hudMapTitle = document.createElement("span");
        hudMapTitle.textContent = "Arena";
        const hudMapBadge = document.createElement("strong");
        hudMapBadge.className = "cw-tw-map-badge";
        hudMapEl.append(hudMapTitle, hudMapBadge);
        hudMobsEl.parentElement.after(hudMapEl);
        const resumeMapBadge = document.createElement("span");
        resumeMapBadge.className = "cw-tw-map-badge";
        resumeTitleEl.after(resumeMapBadge);
        const startWaveBtn = root.querySelector("[data-tw-start-wave-btn]");
        const quitBtn = root.querySelector("[data-tw-quit-btn]");
        const quitConfirmEl = root.querySelector("[data-tw-quit-confirm]");
        const quitConfirmYes = root.querySelector("[data-tw-quit-confirm-yes]");
        const quitConfirmNo = root.querySelector("[data-tw-quit-confirm-no]");

        const stageEl = root.querySelector("[data-tw-stage]");
        const canvas = root.querySelector("[data-tw-canvas]");
        const ctx = canvas.getContext("2d");

        const slotPanelEl = root.querySelector("[data-tw-slot-panel]");
        const slotTitleEl = root.querySelector("[data-tw-slot-title]");
        const slotMetaEl = root.querySelector("[data-tw-slot-meta]");
        const slotBodyEl = root.querySelector("[data-tw-slot-body]");

        const retryOverlay = root.querySelector("[data-tw-retry-overlay]");
        const retryMsgEl = root.querySelector("[data-tw-retry-msg]");
        const retryBtn = root.querySelector("[data-tw-retry-btn]");
        const retryCancelBtn = root.querySelector("[data-tw-retry-cancel]");

        const resultOverlay = root.querySelector("[data-tw-result-overlay]");
        const resultModal = root.querySelector("[data-tw-result-modal]");
        const resultTitleEl = root.querySelector("[data-tw-result-title]");
        const resultSubEl = root.querySelector("[data-tw-result-sub]");
        const resultWavesEl = root.querySelector("[data-tw-result-waves]");
        const resultGridEl = root.querySelector("[data-tw-result-grid]");
        const resultAgainBtn = root.querySelector("[data-tw-result-again]");
        const resultLobbyBtn = root.querySelector("[data-tw-result-lobby]");
        const announceEl = root.querySelector("[data-tw-announce]");

        // Server state
        let serverState = null;
        let balanceCoin = 0;
        let activeRun = null;
        let run = null;
        let loading = false;
        let busy = false;
        let phase = "lobby"; // lobby | prep | wave | finishing | result
        let sessionGen = 0;
        let stateAbortController = null;
        let hudDirty = false;
        let buyDirty = false;

        function bumpSessionGen() {
            sessionGen += 1;
            if (stateAbortController) {
                stateAbortController.abort();
                stateAbortController = null;
            }
            return sessionGen;
        }

        // Strict phase/round flags (always cleared by resetPhaseFlags)
        let waveStartSent = false;
        let waveClearSent = false;
        let finishSent = false;
        let placementBusy = false;
        let retryAction = null;

        // Map & selection state
        let mapPaths = null;
        let mapEnv = null;
        let selectedSlotId = null;
        let hoveredSlotId = null;
        let previewUnit = null; // {unit_type, tier} when hovering buy/tier button
        const selectedBuyTier = {mage: 1, army: 1};

        // Simulation speed & custom Army rally state
        let gameSpeed = 1;
        let bossSpawnedAtMs = null;
        let draftArmyRally = null; // {slotId, rally_x, rally_y, rally_path_id, label}
        let rallyPickMode = null; // null | "pre_place" | "reposition"
        let rallyHoverCandidate = null; // {valid, x, y, rally_x, rally_y, rally_path_id}

        // Offscreen static map cache
        let bgCacheKey = "";
        let bgCacheCanvas = null;

        // Kill-point sync state
        let pendingKills = Object.create(null);
        let waveKillsByType = Object.create(null);
        let waveLeaksByType = Object.create(null);
        let lastKillSyncAt = 0;
        let killSyncInFlight = false;
        let killSyncPromise = null;
        let killSyncErrorStreak = 0;
        let nextKillSyncDelayMs = 1300;
        let animClock = 0;
        const mobTracks = new Array(TRACK_LIMIT);
        let trackHead = 0;
        let trackCount = 0;
        const ambientCritters = [];
        let nextCritterIn = 3;

        // Dynamic Speed segmented control (1× / 1.5× / 2×) inside HUD actions
        const hudActionsEl = startWaveBtn?.parentElement;
        const speedGroupEl = document.createElement("div");
        speedGroupEl.className = "cw-tw-speed-group";
        speedGroupEl.dataset.twSpeedGroup = "true";
        speedGroupEl.setAttribute("role", "group");
        speedGroupEl.setAttribute("aria-label", "Kecepatan permainan");
        const speedButtons = [];

        function getAllowedSpeeds() {
            const raw = run?.allowed_speeds || serverState?.allowed_speeds;
            if (Array.isArray(raw) && raw.length > 0) {
                const clean = raw
                    .map((v) => Number(v))
                    .filter((v) => Number.isFinite(v) && v >= 0.5 && v <= 4);
                if (clean.length > 0) return clean;
            }
            return DEFAULT_ALLOWED_SPEEDS;
        }

        function formatSpeedLabel(val) {
            return `${String(val)}×`;
        }

        function setGameSpeed(nextVal) {
            const allowed = getAllowedSpeeds();
            const chosen = allowed.includes(Number(nextVal)) ? Number(nextVal) : allowed[0];
            gameSpeed = chosen;
            speedButtons.forEach((btn) => {
                const active = Number(btn.dataset.twSpeed) === gameSpeed;
                btn.dataset.active = String(active);
                btn.setAttribute("aria-pressed", String(active));
            });
            announce(`Kecepatan permainan ${formatSpeedLabel(gameSpeed)}.`);
        }

        function rebuildSpeedButtons() {
            const allowed = getAllowedSpeeds();
            const maxSpd = Number(run?.max_game_speed || serverState?.max_game_speed || Math.max(...allowed));
            if (gameSpeed > maxSpd || !allowed.includes(gameSpeed)) {
                gameSpeed = allowed[0];
            }
            speedButtons.length = 0;
            allowed.forEach((spd) => {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "cw-tw-speed-btn";
                btn.dataset.twSpeed = String(spd);
                const active = spd === gameSpeed;
                btn.dataset.active = String(active);
                btn.setAttribute("aria-pressed", String(active));
                btn.textContent = formatSpeedLabel(spd);
                btn.addEventListener("click", () => {
                    sfx.unlock();
                    setGameSpeed(spd);
                });
                speedButtons.push(btn);
            });
            speedGroupEl.replaceChildren(...speedButtons);
        }

        rebuildSpeedButtons();
        if (hudActionsEl && startWaveBtn) {
            hudActionsEl.insertBefore(speedGroupEl, startWaveBtn);
        }

        const lobbyGridEl = lobbyEl.querySelector(".cw-tw-lobby-grid");
        root.querySelector(".cw-tw-heading p").textContent = "Pertahankan markas dari serbuan musuh.";
        lobbyGridEl.insertAdjacentHTML("beforebegin", `
            <ul class="cw-tw-features" aria-label="Fitur arena">
                <li><strong>3 Arena</strong><span>Hutan · Gurun · Salju</span></li>
                <li><strong>2 Jalur &amp; 4 Arah Acak</strong></li>
                <li><strong>Kecepatan 1×–2×</strong></li>
                <li><strong>Boss di Gelombang 3</strong></li>
            </ul>
        `);
        const entryBox = entryCostEl.parentElement;
        entryBox.insertAdjacentHTML("beforebegin", '<div class="cw-tw-key-metrics"></div>');
        entryBox.previousElementSibling.append(entryBox, maxRewardEl.parentElement);

        const specsList = startPtsEl.parentElement;
        [startPtsEl, baseLivesEl, refundPctEl].forEach((value, index) => {
            const term = value.previousElementSibling;
            term.textContent = ["Poin Awal", "Nyawa Markas", "Refund Jual"][index];
            const item = document.createElement("div");
            item.append(term, value);
            specsList.append(item);
        });
        const unitsBoxEl = unitSummaryEl.parentElement;
        unitSummaryEl.insertAdjacentHTML("beforebegin", '<p class="cw-tw-unit-pricing">Harga tier dalam Poin Game</p>');
        unitsBoxEl.querySelector(".cw-tw-tips").remove();

        const lobbyGuide = document.createElement("section");
        lobbyGuide.className = "cw-tw-lobby-guide";
        const lobbyKillChipsEl = document.createElement("div");
        lobbyKillChipsEl.className = "cw-tw-kill-chips";
        lobbyKillChipsEl.dataset.twLobbyKillChips = "true";
        lobbyGuide.append(lobbyKillChipsEl);
        lobbyGuide.insertAdjacentHTML("beforeend", `
            <ul class="cw-tw-tips" aria-label="Tips bertahan">
                <li><span aria-hidden="true">↳</span>Pasang di tikungan</li>
                <li><span aria-hidden="true">◎</span>Geser rally Army</li>
                <li><span aria-hidden="true">⇄</span>Jual/beli saat tempur</li>
            </ul>
        `);
        lobbyGridEl.after(lobbyGuide);

        function clearRallyMode() {
            rallyPickMode = null;
            rallyHoverCandidate = null;
            if (stageEl) stageEl.dataset.rallyMode = "false";
        }

        // Slot panel close button (appended dynamically without modifying HTML template)
        const slotHeadEl = slotPanelEl.querySelector(".cw-tw-slot-head");
        const slotCloseBtn = document.createElement("button");
        slotCloseBtn.type = "button";
        slotCloseBtn.className = "cw-tw-slot-close";
        slotCloseBtn.setAttribute("aria-label", "Tutup panel slot");
        slotCloseBtn.title = "Tutup panel slot";
        slotCloseBtn.textContent = "×";
        slotCloseBtn.hidden = true;
        slotCloseBtn.addEventListener("click", () => {
            selectedSlotId = null;
            previewUnit = null;
            draftArmyRally = null;
            clearRallyMode();
            renderSlotPanel();
            drawFrame();
        });
        slotHeadEl?.append(slotCloseBtn);

        function isDarkTheme() {
            return document.documentElement.getAttribute("data-ci-theme") === "dark";
        }

        function invalidateBgCache() {
            if (bgCacheCanvas) {
                bgCacheCanvas.width = 0;
                bgCacheCanvas.height = 0;
            }
            bgCacheKey = "";
            bgCacheCanvas = null;
        }

        const themeObserver = new MutationObserver(() => {
            invalidateBgCache();
            if (phase !== "lobby" && run) drawFrame();
        });
        themeObserver.observe(document.documentElement, {
            attributes: true,
            attributeFilter: ["data-ci-theme"],
        });

        function resetWaveKillTrackers() {
            resetMobTracks();
            pendingKills = Object.create(null);
            waveKillsByType = Object.create(null);
            waveLeaksByType = Object.create(null);
            lastKillSyncAt = performance.now();
            killSyncErrorStreak = 0;
            nextKillSyncDelayMs = 1300;
        }

        function getMobSpecs() {
            const m = run?.mob_specs || serverState?.mob_specs;
            return (m && typeof m === "object") ? m : null;
        }

        function getKillPoints(mobType) {
            const runVal = run?.mob_specs?.[mobType]?.kill_points;
            if (typeof runVal === "number" && Number.isFinite(runVal)) return Math.max(0, Math.trunc(runVal));
            const cfgVal = serverState?.mob_kill_points?.[mobType];
            if (typeof cfgVal === "number" && Number.isFinite(cfgVal)) return Math.max(0, Math.trunc(cfgVal));
            const specVal = serverState?.mob_specs?.[mobType]?.kill_points;
            if (typeof specVal === "number" && Number.isFinite(specVal)) return Math.max(0, Math.trunc(specVal));
            return DEFAULT_KILL_POINTS[mobType] ?? 0;
        }

        function renderKillChipsInto(containerEl) {
            if (!containerEl) return;
            const lbl = document.createElement("span");
            lbl.className = "cw-tw-kill-label";
            lbl.textContent = "Poin Kill Musuh:";
            const nodes = [lbl];
            MOB_ORDER.forEach((m) => {
                const chip = document.createElement("span");
                chip.className = "cw-tw-kill-chip";
                chip.dataset.mob = m;
                chip.textContent = `${MOB_LABELS[m]} +${getKillPoints(m)}`;
                nodes.push(chip);
            });
            containerEl.replaceChildren(...nodes);
        }

        function getPendingPoints() {
            let sum = 0;
            for (const [m, cnt] of Object.entries(pendingKills)) {
                if (cnt > 0) sum += cnt * getKillPoints(m);
            }
            return sum;
        }

        function getDisplayedPoints() {
            return Number(run?.game_points || 0) + getPendingPoints();
        }

        function buildPendingKillsSnapshot() {
            const out = {};
            let total = 0;
            for (const [m, cnt] of Object.entries(pendingKills)) {
                if (cnt > 0) {
                    out[m] = Math.trunc(cnt);
                    total += out[m];
                }
            }
            return {payload: out, total};
        }

        function subtractConfirmedKills(sentMap, confirmedMap) {
            const ref = (confirmedMap && typeof confirmedMap === "object" && Object.keys(confirmedMap).length > 0)
                ? confirmedMap
                : sentMap;
            for (const [m, cnt] of Object.entries(ref)) {
                if (!cnt) continue;
                const next = Math.max(0, (pendingKills[m] || 0) - cnt);
                if (next === 0) delete pendingKills[m];
                else pendingKills[m] = next;
            }
        }

        function syncPendingKillsNow() {
            if (!run || phase !== "wave" || killSyncInFlight || placementBusy || waveClearSent || finishSent) {
                return killSyncPromise || Promise.resolve();
            }
            const {payload, total} = buildPendingKillsSnapshot();
            if (total === 0) return Promise.resolve();
            killSyncInFlight = true;
            lastKillSyncAt = performance.now();
            const gen = sessionGen;
            const targetRunId = run.run_id;
            const waveIndex = Number(run.current_wave || 1);

            killSyncPromise = request("/wave-kills", {
                run_id: targetRunId,
                wave_index: waveIndex,
                kills: payload,
            }).then((res) => {
                if (gen !== sessionGen || !run || run.run_id !== targetRunId || phase !== "wave") return;
                killSyncErrorStreak = 0;
                nextKillSyncDelayMs = 1300;
                subtractConfirmedKills(payload, res.claimed_delta);
                if (typeof res.game_points === "number") run.game_points = res.game_points;
                if (res.wave_kills_claimed) run.wave_kills_claimed = res.wave_kills_claimed;
                if (typeof res.wave_points_earned === "number") run.wave_points_earned = res.wave_points_earned;
                activeRun = run;
                updateHud();
                updateBuyAffordabilityInPlace();
            }).catch((err) => {
                if (gen !== sessionGen) return;
                if (err?.status === 401 || err?.status === 403) {
                    nextKillSyncDelayMs = Infinity;
                } else {
                    killSyncErrorStreak += 1;
                    nextKillSyncDelayMs = Math.min(30000, 1300 * (2 ** killSyncErrorStreak));
                }
                lastKillSyncAt = performance.now();
            }).finally(() => {
                killSyncInFlight = false;
                killSyncPromise = null;
            });
            return killSyncPromise;
        }

        // Simulation state
        let rafId = 0;
        let lastFrameAt = 0;
        let waveElapsedMs = 0;
        let spawnQueue = [];
        let totalMobs = 0;
        let mobsKilled = 0;
        let mobsLeaked = 0;
        let livesRemaining = 10;
        let mobIdSeq = 0;
        let mobs = [];
        let projectiles = [];
        let shockwaves = [];
        let particles = [];
        let floats = [];
        let unitCooldowns = new Map(); // slot_id -> remaining ms
        let soldiersBySlot = new Map(); // slot_id -> [soldier...]

        function resetPhaseFlags() {
            waveStartSent = false;
            waveClearSent = false;
            finishSent = false;
            placementBusy = false;
        }

        function setPhase(nextPhase) {
            phase = nextPhase;
            root.dataset.phase = nextPhase;
        }

        function announce(text) {
            if (announceEl) announceEl.textContent = text;
        }

        function syncSfxUi() {
            if (!sfxToggleBtn) return;
            const muted = sfx.isMuted();
            sfxToggleBtn.dataset.muted = String(muted);
            sfxToggleBtn.setAttribute("aria-pressed", String(muted));
            sfxToggleBtn.setAttribute("aria-label", muted ? "Aktifkan suara efek" : "Matikan suara efek");
            if (sfxLabelEl) sfxLabelEl.textContent = muted ? "Bisu" : "Suara On";
            if (sfxIconOn) sfxIconOn.hidden = muted;
            if (sfxIconOff) sfxIconOff.hidden = !muted;
        }

        function handleUnlock() {
            sfx.unlock();
        }

        function showNotice(text, kind = "") {
            if (!text) {
                noticeEl.dataset.state = "idle";
                delete noticeEl.dataset.kind;
                noticeEl.textContent = "Pilih slot di peta untuk menempatkan atau menjual unit kapan saja.";
                if (phase === "lobby") {
                    noticeEl.textContent = "Siap memulai ekspedisi Menara Taktis.";
                }
                return;
            }
            noticeEl.dataset.state = "active";
            noticeEl.dataset.kind = kind || "info";
            noticeEl.textContent = text;
        }

        function updateBalanceText() {
            balanceEl.textContent = `${coin.format(balanceCoin)} Coin`;
        }

        function pushShockwave(sw) {
            if (shockwaves.length < MAX_SHOCKWAVES) {
                shockwaves.push(sw);
                return;
            }
            let minIdx = 0;
            for (let i = 1; i < shockwaves.length; i++) {
                if (shockwaves[i].life < shockwaves[minIdx].life) minIdx = i;
            }
            shockwaves[minIdx] = sw;
        }

        function syncCanvasSize() {
            const rect = stageEl.getBoundingClientRect();
            if (rect.width < 1 || rect.height < 1) return false;
            const cssW = Math.max(280, Math.round(rect.width));
            const cssH = Math.max(158, Math.round(rect.height));
            const dpr = Math.min(2, window.devicePixelRatio || 1);
            const pw = Math.round(cssW * dpr);
            const ph = Math.round(cssH * dpr);
            if (canvas.width !== pw || canvas.height !== ph) {
                canvas.width = pw;
                canvas.height = ph;
            }
            ctx.setTransform(canvas.width / LOGICAL_W, 0, 0, canvas.height / LOGICAL_H, 0, 0);
            return true;
        }

        function eventToLogical(ev) {
            const rect = canvas.getBoundingClientRect();
            const x = ((ev.clientX - rect.left) / Math.max(1, rect.width)) * LOGICAL_W;
            const y = ((ev.clientY - rect.top) / Math.max(1, rect.height)) * LOGICAL_H;
            return {x: clamp(x, 0, LOGICAL_W), y: clamp(y, 0, LOGICAL_H)};
        }

        function getSlotById(slotId) {
            if (!run || !run.map_data || !Array.isArray(run.map_data.slots)) return null;
            return run.map_data.slots.find((s) => s.slot_id === slotId) || null;
        }

        function hitTestSlot(lx, ly) {
            if (!run || !run.map_data || !Array.isArray(run.map_data.slots)) return null;
            const hitR = (Number(run.map_data.slot_radius) || 24) + 12;
            let best = null;
            let bestDist = hitR;
            for (const slot of run.map_data.slots) {
                const d = Math.hypot(lx - slot.x, ly - slot.y);
                if (d <= bestDist) {
                    best = slot;
                    bestDist = d;
                }
            }
            return best;
        }

        // ─── LOBBY RENDERING ─────────────────────────────────
        function renderLobbyCards() {
            const waveRewards = serverState?.wave_rewards || [null, null, null];
            lobbyWaveRewardsEl.replaceChildren(...waveRewards.map((amt, idx) => {
                const pill = document.createElement("div");
                pill.className = "cw-tw-reward-pill";
                const lbl = document.createElement("span");
                lbl.textContent = `Gelombang ${idx + 1}`;
                const val = document.createElement("strong");
                val.textContent = amt == null ? "—" : `+${coin.format(amt)} Coin`;
                pill.append(lbl, val);
                return pill;
            }));

            const specs = serverState?.unit_specs || {};
            unitSummaryEl.replaceChildren(...UNIT_ORDER.map((ut, index) => {
                const u = specs[ut];
                const tiers = u?.tiers || Array.from({length: [1, 2, 1, 4][index]}, (_, tier) => ({tier: tier + 1}));
                const firstTier = tiers[0];
                const summaries = {
                    archer: `${firstTier?.damage ?? "—"} DMG · Jarak ${firstTier?.range ?? "—"}`,
                    mage: "Pierce + Slow",
                    cannon: firstTier?.splash_radius ? `Splash · Radius ${firstTier.splash_radius}` : "Splash · Radius —",
                    army: `${u?.soldier_count ?? 4} Prajurit · Rally Kustom`,
                };
                const card = document.createElement("article");
                card.className = "cw-tw-unit-card";
                card.dataset.unit = ut;
                const head = document.createElement("div");
                head.className = "cw-tw-unit-card-head";
                const name = document.createElement("strong");
                name.textContent = u?.name || UNIT_COLORS[ut].label;
                const role = document.createElement("span");
                role.className = "cw-tw-unit-role";
                role.textContent = {archer: "Jarak Jauh", mage: "Kontrol", cannon: "Area", army: "Penghadang"}[ut];
                head.append(createUnitIconSvg(ut), name, role);

                const stat = document.createElement("p");
                stat.textContent = summaries[ut];

                const chips = document.createElement("div");
                chips.className = "cw-tw-tier-chips";
                tiers.forEach((t) => {
                    const chip = document.createElement("span");
                    chip.className = "cw-tw-tier-chip";
                    const tier = document.createElement("span");
                    tier.textContent = `T${t.tier}`;
                    const price = document.createElement("strong");
                    price.textContent = t.cost == null ? "—" : coin.format(t.cost);
                    chip.append(tier, price);
                    chips.append(chip);
                });
                card.append(head, stat, chips);
                return card;
            }));

            renderKillChipsInto(lobbyKillChipsEl);
        }

        function renderLobby() {
            updateBalanceText();
            renderLobbyCards();
            if (!serverState) return;

            const enabled = Boolean(serverState.enabled);
            const poolReady = Boolean(serverState.pool_ready);
            const entryCost = Number(serverState.entry_cost || 0);

            entryCostEl.textContent = `${coin.format(entryCost)} Coin`;
            startPtsEl.textContent = coin.format(serverState.starting_points || 0);
            baseLivesEl.textContent = coin.format(serverState.base_lives || 0);
            refundPctEl.textContent = `${coin.format(serverState.sell_refund_percent || 0)}%`;
            maxRewardEl.textContent = `${coin.format(serverState.total_max_reward || 0)} Coin`;

            // Active run banner
            if (activeRun && (activeRun.status === "prep" || activeRun.status === "wave")) {
                const statusLabel = activeRun.status === "wave"
                    ? `Gelombang ${activeRun.current_wave}/3 sedang berlangsung`
                    : `Fase persiapan Gelombang ${activeRun.current_wave}/3`;
                resumeTitleEl.textContent = `Ronde Aktif — ${statusLabel}`;
                resumeMapBadge.textContent = getMapInfo(activeRun.map_data).label;
                resumeDescEl.textContent = `Poin Game: ${coin.format(activeRun.game_points)} · Nyawa: ${activeRun.lives_remaining}/${activeRun.base_lives} · Bonus diterima: +${coin.format(activeRun.paid_partial_reward)} Coin.`;
                resumeEl.hidden = false;
            } else {
                resumeEl.hidden = true;
                resumeConfirmEl.hidden = true;
            }

            // Friendly disable reasons (never leaking internal pool balances)
            let blockMsg = "";
            if (!enabled) {
                badgeEl.textContent = "Nonaktif";
                badgeEl.dataset.state = "off";
                blockMsg = "Menara Taktis sedang dinonaktifkan sementara waktu.";
            } else if (!poolReady) {
                badgeEl.textContent = "Belum Siap";
                badgeEl.dataset.state = "off";
                blockMsg = "Hadiah ronde belum tersedia sementara waktu. Silakan coba lagi nanti.";
            } else if (activeRun) {
                badgeEl.textContent = "Ronde Aktif";
                badgeEl.dataset.state = "off";
                blockMsg = "Lanjutkan atau batalkan ronde yang sedang aktif terlebih dahulu.";
            } else if (balanceCoin < entryCost) {
                badgeEl.textContent = "Saldo Kurang";
                badgeEl.dataset.state = "off";
                blockMsg = "Saldo Celeste Coin Anda belum mencukupi biaya masuk.";
            } else {
                badgeEl.textContent = "Siap Dimainkan";
                badgeEl.dataset.state = "ready";
            }

            startBtn.disabled = busy || Boolean(blockMsg);
            startBtn.textContent = blockMsg ? "Tidak Tersedia" : `Mulai Ronde (${coin.format(entryCost)} Coin)`;
            lobbyReasonEl.textContent = blockMsg || "Bonus dibayarkan setelah tiap gelombang lulus.";
        }

        function applyServerState(state) {
            serverState = state;
            if (state.csrf) csrf = state.csrf;
            if (typeof state.balance_coin === "number") balanceCoin = state.balance_coin;
            if ("active_run" in state) activeRun = state.active_run;
            rebuildSpeedButtons();
            if (phase === "lobby") renderLobby();
            else updateBalanceText();
        }

        async function refreshState() {
            if (loading || busy || phase !== "lobby") return {skipped: true};
            loading = true;
            const gen = sessionGen;
            if (stateAbortController) stateAbortController.abort();
            const ac = new AbortController();
            stateAbortController = ac;
            try {
                const state = await request("/state", undefined, {signal: ac.signal});
                if (gen !== sessionGen || phase !== "lobby" || busy || !root.isConnected) {
                    return {aborted: true};
                }
                applyServerState(state);
                return {ok: true};
            } catch (error) {
                if (error?.aborted || error?.name === "AbortError" || gen !== sessionGen) {
                    return {aborted: true};
                }
                showNotice(error.message, "error");
                if (error.status === 401 || error.status === 403) {
                    startBtn.disabled = true;
                }
                return {ok: false, status: error.status};
            } finally {
                if (stateAbortController === ac) stateAbortController = null;
                loading = false;
            }
        }

        // ─── SOLDIER MANAGEMENT & RALLY POINT (ARMY) ─────────
        function getArmyCommandRange() {
            const raw = run?.unit_specs?.army?.rally_command_range;
            return (typeof raw === "number" && Number.isFinite(raw) && raw > 0)
                ? raw
                : DEFAULT_ARMY_COMMAND_RANGE;
        }

        function getArmyRallyForPlacement(slot, placement) {
            if (
                placement &&
                typeof placement.rally_x === "number" &&
                typeof placement.rally_y === "number"
            ) {
                const pathId = String(placement.rally_path_id || slot.nearest_path_id || "lane_0");
                const lane = mapPaths ? mapPaths.getLane(null, pathId) : null;
                return {
                    rallyX: Number(placement.rally_x),
                    rallyY: Number(placement.rally_y),
                    rallyPathId: lane ? lane.pathId : pathId,
                    label: lane?.label || "Jalur",
                };
            }
            const defaultPathId = String(slot.nearest_path_id || mapPaths?.lanes?.[0]?.pathId || "lane_0");
            const lane = mapPaths ? mapPaths.getLane(null, defaultPathId) : null;
            return {
                rallyX: Number(slot.nearest_path_x ?? slot.x),
                rallyY: Number(slot.nearest_path_y ?? slot.y),
                rallyPathId: lane ? lane.pathId : defaultPathId,
                label: lane?.label || "Jalur",
            };
        }

        function getReachableLanesForSlot(slot) {
            if (!mapPaths || !slot) return [];
            const cmdRange = getArmyCommandRange();
            const out = [];
            mapPaths.lanes.forEach((lane) => {
                const cp = lane.helper.closestPoint(slot.x, slot.y);
                const rx = Math.round(cp.x * 10) / 10;
                const ry = Math.round(cp.y * 10) / 10;
                if (Math.hypot(rx - slot.x, ry - slot.y) <= cmdRange + 0.5 &&
                    isSafeRallyPoint(rx, ry, mapPaths.vertical)) {
                    out.push({
                        pathId: lane.pathId,
                        label: lane.label,
                        rally_x: rx,
                        rally_y: ry,
                        dist: cp.dist,
                    });
                }
            });
            return out;
        }

        function snapPointToValidRally(slot, lx, ly, preferredPathId = null) {
            if (!mapPaths || !slot || !run) {
                return {valid: false, reason: "Data peta belum tersedia."};
            }
            const snap = mapPaths.closestPointAny(lx, ly, preferredPathId);
            if (!snap) return {valid: false, reason: "Titik jalur tidak ditemukan."};
            const halfPath = (Number(run.map_data?.path_width) || 50) / 2;
            const maxTapDist = halfPath + 6;
            if (snap.dist > maxTapDist) {
                return {valid: false, reason: "Klik/tap tepat di atas jalur musuh."};
            }
            const rx = Math.round(snap.x * 10) / 10;
            const ry = Math.round(snap.y * 10) / 10;
            if (!isSafeRallyPoint(lx, ly, mapPaths.vertical) || !isSafeRallyPoint(rx, ry, mapPaths.vertical)) {
                return {valid: false, reason: "Titik kumpul harus berada di bagian jalur yang aman, jauh dari tepi arena."};
            }
            const cmdRange = getArmyCommandRange();
            if (Math.hypot(rx - slot.x, ry - slot.y) > cmdRange + 0.5) {
                return {valid: false, reason: `Titik kumpul melebihi jangkauan komando Army (${Math.round(cmdRange)}px).`};
            }
            return {
                valid: true,
                x: rx,
                y: ry,
                rally_x: rx,
                rally_y: ry,
                rally_path_id: snap.pathId,
                label: snap.label,
            };
        }

        function computeHomePos(rallyX, rallyY, index) {
            const off = SOLDIER_OFFSETS[index % SOLDIER_OFFSETS.length];
            return {
                homeX: clamp(rallyX + off.x, 18, LOGICAL_W - 18),
                homeY: clamp(rallyY + off.y, 18, LOGICAL_H - 18),
            };
        }

        function createSoldiersForSlot(slot, placement) {
            if (!run || placement.unit_type !== "army") return;
            const spec = getUnitSpec(run.unit_specs, "army", placement.tier);
            if (!spec) return;
            const count = Number(spec.soldier_count || 4);
            const rally = getArmyRallyForPlacement(slot, placement);
            const list = [];
            for (let i = 0; i < count; i++) {
                const {homeX, homeY} = computeHomePos(rally.rallyX, rally.rallyY, i);
                list.push({
                    id: `${slot.slot_id}_${i}`,
                    slotId: slot.slot_id,
                    index: i,
                    tier: placement.tier,
                    homeX,
                    homeY,
                    rallyX: rally.rallyX,
                    rallyY: rally.rallyY,
                    rallyPathId: rally.rallyPathId,
                    rallyRadius: Number(spec.rally_radius || 44),
                    x: homeX,
                    y: homeY,
                    hp: Number(spec.soldier_hp || 70),
                    maxHp: Number(spec.soldier_hp || 70),
                    damage: Number(spec.soldier_damage || 8),
                    attackIntervalMs: Number(spec.attack_interval_ms || 850),
                    attackTimerMs: 0,
                    slashTimer: 0,
                    slashAngle: 0,
                    slashDir: i % 2 === 0 ? 1 : -1,
                    respawnMs: Number(spec.respawn_ms || 9000),
                    respawnRemainingMs: 0,
                    alive: true,
                    targetMobId: null,
                });
            }
            soldiersBySlot.set(slot.slot_id, list);
        }

        function repositionSoldiersForSlot(slotId, placement) {
            const slot = getSlotById(slotId);
            if (!slot) return;
            const list = soldiersBySlot.get(slotId);
            if (!list) {
                createSoldiersForSlot(slot, placement);
                return;
            }
            const rally = getArmyRallyForPlacement(slot, placement);
            list.forEach((s, idx) => {
                const {homeX, homeY} = computeHomePos(rally.rallyX, rally.rallyY, idx);
                s.rallyX = rally.rallyX;
                s.rallyY = rally.rallyY;
                s.rallyPathId = rally.rallyPathId;
                s.homeX = homeX;
                s.homeY = homeY;
                if (s.targetMobId) {
                    const mob = mobs.find((m) => m.id === s.targetMobId && !m.dead && !m.leaked);
                    if (!mob || Math.hypot(mob.x - rally.rallyX, mob.y - rally.rallyY) > s.rallyRadius + 30) {
                        if (mob && mob.blockedBySoldierId === s.id) {
                            mob.blockedBySlotId = null;
                            mob.blockedBySoldierId = null;
                        }
                        s.targetMobId = null;
                    }
                }
            });
            pushShockwave({
                x: rally.rallyX,
                y: rally.rallyY,
                r: 8,
                maxR: 46,
                life: 0.36,
                maxLife: 0.36,
                color: "rgba(56, 189, 248,",
            });
            ensureRaf();
        }

        function updatePrepSoldiers(dtSec) {
            let moving = false;
            const speed = 150;
            soldiersBySlot.forEach((list) => {
                list.forEach((s) => {
                    if (!s.alive) return;
                    const dx = s.homeX - s.x;
                    const dy = s.homeY - s.y;
                    const d = Math.hypot(dx, dy);
                    if (d > 1.0) {
                        if (reducedMotion.matches) {
                            s.x = s.homeX;
                            s.y = s.homeY;
                        } else {
                            const step = Math.min(d, speed * dtSec);
                            s.x += (dx / d) * step;
                            s.y += (dy / d) * step;
                            moving = true;
                        }
                    }
                });
            });
            return moving;
        }

        function releaseMobsBlockedBySlot(slotId) {
            for (const mob of mobs) {
                if (mob.blockedBySlotId === slotId) {
                    mob.blockedBySlotId = null;
                    mob.blockedBySoldierId = null;
                }
            }
        }

        function removeSoldiersForSlot(slotId) {
            releaseMobsBlockedBySlot(slotId);
            soldiersBySlot.delete(slotId);
        }

        function syncSoldiersWithPlacements() {
            if (!run) return;
            const placements = run.placements || {};
            // Remove soldiers for sold/changed army slots
            for (const slotId of Array.from(soldiersBySlot.keys())) {
                const p = placements[slotId];
                if (!p || p.unit_type !== "army") {
                    removeSoldiersForSlot(slotId);
                }
            }
            // Add or update soldiers for army slots
            for (const [slotId, p] of Object.entries(placements)) {
                if (p.unit_type === "army") {
                    if (!soldiersBySlot.has(slotId)) {
                        const slot = getSlotById(slotId);
                        if (slot) createSoldiersForSlot(slot, p);
                    }
                }
            }
        }

        function resetAllSoldiersFullHp() {
            soldiersBySlot.forEach((list) => {
                list.forEach((s) => {
                    s.alive = true;
                    s.hp = s.maxHp;
                    s.x = s.homeX;
                    s.y = s.homeY;
                    s.respawnRemainingMs = 0;
                    s.attackTimerMs = 0;
                    s.slashTimer = 0;
                    s.targetMobId = null;
                });
            });
        }

        // ─── ARENA HUD & SLOT PANEL ──────────────────────────
        function updateHud() {
            if (!run) return;
            const curWave = Math.min(3, Number(run.current_wave || 1));
            const phaseLabel = phase === "prep"
                ? "Persiapan"
                : phase === "wave"
                    ? "Tempur"
                    : phase === "finishing"
                        ? "Sinkronisasi…"
                        : "Selesai";
            hudWaveEl.textContent = `Gelombang ${curWave}/3`;
            hudPhaseEl.textContent = phaseLabel;
            hudPointsEl.textContent = `${coin.format(getDisplayedPoints())} Poin`;
            hudLivesEl.textContent = `${livesRemaining}/${run.base_lives}`;
            hudLivesChip.dataset.low = String(livesRemaining <= Math.max(2, Math.ceil(run.base_lives * 0.3)));
            hudRewardEl.textContent = `+${coin.format(run.paid_partial_reward || 0)} Coin`;

            if (phase === "wave") {
                hudMobsEl.textContent = `Musuh: ${mobsKilled + mobsLeaked}/${totalMobs}`;
            } else {
                const ws = run.wave_specs?.[curWave - 1];
                hudMobsEl.textContent = ws ? `Target: ${ws.total_mobs} musuh` : "Siap";
            }

            startWaveBtn.disabled = phase !== "prep" || waveStartSent || busy;
            startWaveBtn.textContent = phase === "prep"
                ? `Mulai Gelombang ${curWave}`
                : phase === "wave"
                    ? `Gelombang ${curWave} Berjalan`
                    : phase === "result"
                        ? "Ronde Selesai"
                        : "Memproses…";
            if (quitBtn) quitBtn.disabled = phase === "finishing" || phase === "result";
        }

        function updateBuyAffordabilityInPlace() {
            if (!run || !selectedSlotId) return;
            const placed = run.placements?.[selectedSlotId];
            if (placed) return;
            const pts = getDisplayedPoints();
            slotMetaEl.textContent = `Poin tersedia: ${coin.format(pts)}`;
            const canAct = !placementBusy && (phase === "prep" || phase === "wave");
            slotBodyEl.querySelectorAll("button[data-tw-buy-action]").forEach((btn) => {
                const cost = Number(btn.dataset.cost || 0);
                const unitType = btn.dataset.unit;
                const tier = Number(btn.dataset.tier || 1);
                const uSpec = run.unit_specs?.[unitType];
                const affordable = pts >= cost;
                const deficit = Math.max(0, cost - pts);
                btn.disabled = !canAct || !affordable;
                btn.dataset.affordable = String(affordable);
                const tierLbl = (uSpec?.tiers?.length || 1) > 1 ? ` T${tier}` : "";
                btn.textContent = affordable
                    ? `Pasang${tierLbl} · ${coin.format(cost)} Poin`
                    : `Kurang ${coin.format(deficit)} Poin`;
            });
        }

        function buildStatTile(label, value) {
            const tile = document.createElement("div");
            tile.className = "cw-tw-stat-tile";
            const v = document.createElement("strong");
            v.textContent = value;
            const l = document.createElement("span");
            l.textContent = label;
            tile.append(v, l);
            return tile;
        }

        function buildMiniStat(label, value) {
            const item = document.createElement("div");
            item.className = "cw-tw-mini-stat";
            const l = document.createElement("span");
            l.textContent = label;
            const v = document.createElement("strong");
            v.textContent = value;
            item.append(l, v);
            return item;
        }

        function renderBuyCard(slot, unitType) {
            const uSpec = run.unit_specs?.[unitType];
            if (!uSpec || !Array.isArray(uSpec.tiers) || uSpec.tiers.length === 0) return null;
            const hasTiers = uSpec.tiers.length > 1;
            const activeTier = hasTiers
                ? clamp(selectedBuyTier[unitType] || 1, 1, uSpec.tiers.length)
                : 1;
            if (hasTiers) selectedBuyTier[unitType] = activeTier;

            const card = document.createElement("article");
            card.className = "cw-tw-buy-card";
            card.dataset.unit = unitType;

            const head = document.createElement("div");
            head.className = "cw-tw-buy-card-head";
            const iconWrap = document.createElement("span");
            iconWrap.className = "cw-tw-unit-icon-wrap";
            iconWrap.dataset.unit = unitType;
            iconWrap.append(createUnitIconSvg(unitType));

            const titleWrap = document.createElement("div");
            titleWrap.className = "cw-tw-buy-card-title";
            const nameEl = document.createElement("strong");
            nameEl.textContent = uSpec.name || UNIT_COLORS[unitType].label;
            const roleBadge = document.createElement("span");
            roleBadge.className = "cw-tw-role-badge";
            roleBadge.textContent = UNIT_ROLE_BADGE[unitType] || uSpec.role || "";
            titleWrap.append(nameEl, roleBadge);
            head.append(iconWrap, titleWrap);

            const statsGrid = document.createElement("div");
            statsGrid.className = "cw-tw-mini-stats";

            const buyBtn = document.createElement("button");
            buyBtn.type = "button";
            buyBtn.className = "cw-tw-buy-btn";
            buyBtn.dataset.twBuyAction = "true";
            buyBtn.dataset.unit = unitType;

            function syncTierView(tierNum) {
                const tObj = uSpec.tiers[tierNum - 1] || uSpec.tiers[0];
                const cost = Number(tObj.cost || 0);
                const pts = getDisplayedPoints();
                const affordable = pts >= cost;
                const deficit = Math.max(0, cost - pts);
                const canAct = !placementBusy && (phase === "prep" || phase === "wave");

                if (unitType === "archer") {
                    statsGrid.replaceChildren(
                        buildMiniStat("DMG", `${tObj.damage}`),
                        buildMiniStat("Jangkauan", `${tObj.range}px`),
                        buildMiniStat("Laju", `${(1000 / Math.max(1, tObj.fire_interval_ms)).toFixed(1)}/dtk`),
                    );
                } else if (unitType === "mage") {
                    statsGrid.replaceChildren(
                        buildMiniStat("DMG", `${tObj.damage}`),
                        buildMiniStat("Pierce", `${Math.round((tObj.armor_pierce || 0) * 100)}%`),
                        buildMiniStat("Slow", `${Math.round((tObj.slow_ratio || 0) * 100)}%`),
                    );
                } else if (unitType === "cannon") {
                    statsGrid.replaceChildren(
                        buildMiniStat("DMG", `${tObj.damage}`),
                        buildMiniStat("Splash", `${tObj.splash_radius}px`),
                        buildMiniStat("Jangkauan", `${tObj.range}px`),
                    );
                } else {
                    statsGrid.replaceChildren(
                        buildMiniStat("HP", `${tObj.soldier_hp}`),
                        buildMiniStat("DMG", `${tObj.soldier_damage}`),
                        buildMiniStat("Respawn", `${(tObj.respawn_ms / 1000).toFixed(1)}s`),
                    );
                }

                buyBtn.dataset.tier = String(tObj.tier);
                buyBtn.dataset.cost = String(cost);
                buyBtn.dataset.affordable = String(affordable);
                buyBtn.disabled = !canAct || !affordable;
                const tierLbl = hasTiers ? ` T${tObj.tier}` : "";
                buyBtn.textContent = affordable
                    ? `Pasang${tierLbl} · ${coin.format(cost)} Poin`
                    : `Kurang ${coin.format(deficit)} Poin`;
            }

            let tierRow = null;
            if (hasTiers) {
                tierRow = document.createElement("div");
                tierRow.className = unitType === "army" ? "cw-tw-tier-grid cw-tw-tier-grid-4" : "cw-tw-tier-grid";
                const tierButtons = [];
                uSpec.tiers.forEach((tObj) => {
                    const tb = document.createElement("button");
                    tb.type = "button";
                    tb.className = "cw-tw-tier-btn";
                    tb.dataset.tier = String(tObj.tier);
                    tb.setAttribute("aria-pressed", String(tObj.tier === activeTier));
                    tb.dataset.active = String(tObj.tier === activeTier);
                    tb.textContent = `T${tObj.tier} · ${coin.format(tObj.cost)}`;
                    tb.addEventListener("pointerenter", () => {
                        previewUnit = {unit_type: unitType, tier: tObj.tier};
                        syncTierView(tObj.tier);
                        drawFrame();
                    });
                    tb.addEventListener("focus", () => {
                        previewUnit = {unit_type: unitType, tier: tObj.tier};
                        syncTierView(tObj.tier);
                        drawFrame();
                    });
                    tb.addEventListener("pointerleave", () => {
                        previewUnit = null;
                        syncTierView(selectedBuyTier[unitType] || 1);
                        drawFrame();
                    });
                    tb.addEventListener("blur", () => {
                        previewUnit = null;
                        syncTierView(selectedBuyTier[unitType] || 1);
                        drawFrame();
                    });
                    tb.addEventListener("click", () => {
                        selectedBuyTier[unitType] = tObj.tier;
                        tierButtons.forEach((b) => {
                            const isAct = Number(b.dataset.tier) === tObj.tier;
                            b.dataset.active = String(isAct);
                            b.setAttribute("aria-pressed", String(isAct));
                        });
                        previewUnit = {unit_type: unitType, tier: tObj.tier};
                        syncTierView(tObj.tier);
                        drawFrame();
                    });
                    tierButtons.push(tb);
                    tierRow.append(tb);
                });
            }

            buyBtn.addEventListener("pointerenter", () => {
                previewUnit = {unit_type: unitType, tier: Number(buyBtn.dataset.tier || 1)};
                drawFrame();
            });
            buyBtn.addEventListener("focus", () => {
                previewUnit = {unit_type: unitType, tier: Number(buyBtn.dataset.tier || 1)};
                drawFrame();
            });
            buyBtn.addEventListener("pointerleave", () => {
                previewUnit = null;
                drawFrame();
            });
            buyBtn.addEventListener("blur", () => {
                previewUnit = null;
                drawFrame();
            });
            buyBtn.addEventListener("click", () => {
                placeUnitAction(slot.slot_id, unitType, Number(buyBtn.dataset.tier || 1));
            });

            syncTierView(activeTier);
            card.append(head, statsGrid);
            if (tierRow) card.append(tierRow);

            if (unitType === "army") {
                const reachable = getReachableLanesForSlot(slot);
                const currentDraft = (draftArmyRally && draftArmyRally.slotId === slot.slot_id)
                    ? draftArmyRally
                    : null;
                const defaultRally = getArmyRallyForPlacement(slot, null);
                const activeRally = currentDraft || {
                    rally_x: defaultRally.rallyX,
                    rally_y: defaultRally.rallyY,
                    rally_path_id: defaultRally.rallyPathId,
                    label: defaultRally.label,
                };
                const statusLine = document.createElement("div");
                statusLine.className = "cw-tw-rally-status";
                statusLine.textContent = currentDraft
                    ? `Kumpul: Kustom · ${activeRally.label}`
                    : `Kumpul: ${activeRally.label} (default)`;

                const preRallyBtn = document.createElement("button");
                preRallyBtn.type = "button";
                preRallyBtn.className = "cw-tw-rally-btn";
                preRallyBtn.dataset.twArmyRallyPre = "true";
                const pickingHere = rallyPickMode === "pre_place";
                preRallyBtn.dataset.active = String(pickingHere);
                preRallyBtn.setAttribute("aria-pressed", String(pickingHere));
                preRallyBtn.disabled = placementBusy || (phase !== "prep" && phase !== "wave");
                preRallyBtn.textContent = pickingHere
                    ? "Klik Jalur (Batal)"
                    : "Atur Posisi Army";
                preRallyBtn.addEventListener("click", () => {
                    sfx.unlock();
                    if (rallyPickMode === "pre_place") {
                        clearRallyMode();
                        showNotice("Mode atur posisi Army dibatalkan.", "info");
                    } else {
                        rallyPickMode = "pre_place";
                        previewUnit = {unit_type: "army", tier: selectedBuyTier.army || 1};
                        if (stageEl) stageEl.dataset.rallyMode = "true";
                        showNotice("Klik atau tap jalur di dalam lingkaran komando biru untuk menentukan posisi kumpul Army.", "info");
                    }
                    renderSlotPanel();
                    drawFrame();
                });

                card.append(statusLine, preRallyBtn);

                if (reachable.length >= 2) {
                    const lanesRow = document.createElement("div");
                    lanesRow.className = "cw-tw-rally-lanes";
                    reachable.forEach((laneOpt) => {
                        const lb = document.createElement("button");
                        lb.type = "button";
                        lb.className = "cw-tw-rally-lane-btn";
                        const isSel = activeRally.rally_path_id === laneOpt.pathId;
                        lb.dataset.active = String(isSel);
                        lb.setAttribute("aria-pressed", String(isSel));
                        lb.textContent = laneOpt.label;
                        lb.addEventListener("click", () => {
                            sfx.unlock();
                            draftArmyRally = {
                                slotId: slot.slot_id,
                                rally_x: laneOpt.rally_x,
                                rally_y: laneOpt.rally_y,
                                rally_path_id: laneOpt.pathId,
                                label: laneOpt.label,
                            };
                            previewUnit = {unit_type: "army", tier: selectedBuyTier.army || 1};
                            showNotice(`Titik kumpul pratinjau Army diarahkan ke ${laneOpt.label}.`, "info");
                            renderSlotPanel();
                            drawFrame();
                        });
                        lanesRow.append(lb);
                    });
                    card.append(lanesRow);
                }
            }

            card.append(buyBtn);
            return card;
        }

        function renderLegendPanel() {
            slotTitleEl.textContent = "Panduan Unit & Poin Kill";
            slotMetaEl.textContent = "Klik / tap slot di peta untuk beli atau jual unit";
            slotCloseBtn.hidden = true;

            const wrap = document.createElement("div");
            wrap.className = "cw-tw-legend-wrap";

            const grid = document.createElement("div");
            grid.className = "cw-tw-legend-grid";
            UNIT_ORDER.forEach((ut) => {
                const uSpec = run.unit_specs?.[ut];
                const tiers = Array.isArray(uSpec?.tiers) ? uSpec.tiers : [];
                const minCost = tiers.length ? Number(tiers[0].cost || 0) : 0;
                const maxCost = tiers.length ? Number(tiers[tiers.length - 1].cost || 0) : 0;
                const costText = tiers.length > 1
                    ? `${coin.format(minCost)}–${coin.format(maxCost)} Poin (T1–T${tiers.length})`
                    : `${coin.format(minCost)} Poin`;

                const card = document.createElement("article");
                card.className = "cw-tw-legend-card";
                card.dataset.unit = ut;

                const head = document.createElement("div");
                head.className = "cw-tw-legend-card-head";
                const iconWrap = document.createElement("span");
                iconWrap.className = "cw-tw-unit-icon-wrap cw-tw-unit-icon-sm";
                iconWrap.dataset.unit = ut;
                iconWrap.append(createUnitIconSvg(ut));

                const titleCol = document.createElement("div");
                const nameEl = document.createElement("strong");
                nameEl.textContent = uSpec?.name || UNIT_COLORS[ut].label;
                const priceEl = document.createElement("span");
                priceEl.className = "cw-tw-legend-price";
                priceEl.textContent = costText;
                titleCol.append(nameEl, priceEl);
                head.append(iconWrap, titleCol);

                const role = document.createElement("span");
                role.className = "cw-tw-role-badge";
                role.textContent = UNIT_ROLE_BADGE[ut] || uSpec?.role || "";

                const tip = document.createElement("p");
                tip.textContent = UNIT_TIPS[ut];

                card.append(head, role, tip);
                grid.append(card);
            });

            const killBar = document.createElement("div");
            killBar.className = "cw-tw-kill-chips";
            renderKillChipsInto(killBar);

            wrap.append(grid, killBar);
            slotBodyEl.replaceChildren(wrap);
        }

        function renderSlotPanel() {
            if (!run) {
                slotTitleEl.textContent = "Panel Unit";
                slotMetaEl.textContent = "—";
                slotCloseBtn.hidden = true;
                slotBodyEl.replaceChildren();
                return;
            }
            const slot = selectedSlotId ? getSlotById(selectedSlotId) : null;
            if (!slot) {
                renderLegendPanel();
                return;
            }

            slotCloseBtn.hidden = false;
            const placed = run.placements?.[slot.slot_id] || null;
            const slotNumber = slot.slot_id.replace("slot_", "Slot #");
            if (!placed) {
                slotTitleEl.textContent = `${slotNumber} (Kosong)`;
                slotMetaEl.textContent = `Poin tersedia: ${coin.format(getDisplayedPoints())}`;
                const grid = document.createElement("div");
                grid.className = "cw-tw-buy-cards";
                UNIT_ORDER.forEach((unitType) => {
                    const card = renderBuyCard(slot, unitType);
                    if (card) grid.append(card);
                });
                slotBodyEl.replaceChildren(grid);
                return;
            }

            // Occupied slot — rich detail card
            const uSpec = run.unit_specs?.[placed.unit_type];
            const tierSpec = getUnitSpec(run.unit_specs, placed.unit_type, placed.tier);
            const refund = calcRefund(placed.purchase_cost, run.sell_refund_percent);
            slotTitleEl.textContent = `${slotNumber} — Detail Unit`;
            slotMetaEl.textContent = `Refund ${run.sell_refund_percent}%`;

            const wrap = document.createElement("div");
            wrap.className = "cw-tw-occupied-card";
            wrap.dataset.unit = placed.unit_type;

            const mainCol = document.createElement("div");
            mainCol.className = "cw-tw-occupied-main";

            const header = document.createElement("div");
            header.className = "cw-tw-occupied-head";
            const iconWrap = document.createElement("span");
            iconWrap.className = "cw-tw-unit-icon-wrap cw-tw-unit-icon-lg";
            iconWrap.dataset.unit = placed.unit_type;
            iconWrap.append(createUnitIconSvg(placed.unit_type));

            const titleWrap = document.createElement("div");
            titleWrap.className = "cw-tw-occupied-titles";
            const heading = document.createElement("h4");
            heading.textContent = `${uSpec?.name || placed.unit_type} · Tier ${placed.tier}`;
            const tagRow = document.createElement("div");
            tagRow.className = "cw-tw-detail-tags";
            const roleBadge = document.createElement("span");
            roleBadge.className = "cw-tw-role-badge";
            roleBadge.textContent = UNIT_ROLE_BADGE[placed.unit_type] || uSpec?.role || "";
            const costTag = document.createElement("span");
            costTag.className = "cw-tw-detail-tag";
            costTag.textContent = `Harga Beli: ${coin.format(placed.purchase_cost)} Poin`;
            const refTag = document.createElement("span");
            refTag.className = "cw-tw-detail-tag";
            refTag.textContent = `Refund ${run.sell_refund_percent}%`;
            tagRow.append(roleBadge, costTag, refTag);
            if (placed.unit_type === "army") {
                const rally = getArmyRallyForPlacement(slot, placed);
                const posTag = document.createElement("span");
                posTag.className = "cw-tw-detail-tag cw-tw-detail-tag-rally";
                posTag.textContent = `Pos: ${rally.label}`;
                tagRow.append(posTag);
            }
            titleWrap.append(heading, tagRow);
            header.append(iconWrap, titleWrap);

            const statsGrid = document.createElement("div");
            statsGrid.className = "cw-tw-stat-tiles";
            if (placed.unit_type === "army" && tierSpec) {
                statsGrid.append(
                    buildStatTile("Prajurit", `${tierSpec.soldier_count} Unit`),
                    buildStatTile("HP / Prajurit", `${tierSpec.soldier_hp}`),
                    buildStatTile("DMG", `${tierSpec.soldier_damage}`),
                    buildStatTile("Respawn", `${(tierSpec.respawn_ms / 1000).toFixed(1)} dtk`),
                );
            } else if (tierSpec) {
                const rate = (1000 / Math.max(1, tierSpec.fire_interval_ms)).toFixed(2);
                const specialLabel = placed.unit_type === "mage"
                    ? "Tembus / Slow"
                    : placed.unit_type === "cannon"
                        ? "Radius Splash"
                        : "Fokus Target";
                const specialVal = placed.unit_type === "mage"
                    ? `${Math.round((tierSpec.armor_pierce || 0) * 100)}% / ${Math.round((tierSpec.slow_ratio || 0) * 100)}%`
                    : placed.unit_type === "cannon"
                        ? `${tierSpec.splash_radius}px`
                        : "Tunggal";
                statsGrid.append(
                    buildStatTile("DMG", `${tierSpec.damage}`),
                    buildStatTile("Laju Serang", `${rate}/dtk`),
                    buildStatTile("Jangkauan", `${tierSpec.range}px`),
                    buildStatTile(specialLabel, specialVal),
                );
            }

            mainCol.append(header, statsGrid);

            const actionCol = document.createElement("div");
            actionCol.className = "cw-tw-occupied-action";
            if (placed.unit_type === "army") {
                const moveBtn = document.createElement("button");
                moveBtn.type = "button";
                moveBtn.className = "cw-tw-rally-btn";
                moveBtn.dataset.twArmyRallyMove = "true";
                const movingHere = rallyPickMode === "reposition";
                moveBtn.dataset.active = String(movingHere);
                moveBtn.setAttribute("aria-pressed", String(movingHere));
                moveBtn.disabled = placementBusy || (phase !== "prep" && phase !== "wave");
                moveBtn.textContent = movingHere
                    ? "Klik Jalur Baru (Batal)"
                    : "Ubah Posisi Pasukan";
                moveBtn.addEventListener("click", () => {
                    sfx.unlock();
                    if (rallyPickMode === "reposition") {
                        clearRallyMode();
                        showNotice("Pemindahan posisi Army dibatalkan.", "info");
                    } else {
                        rallyPickMode = "reposition";
                        if (stageEl) stageEl.dataset.rallyMode = "true";
                        showNotice(`Klik atau tap titik jalur dalam lingkaran komando (${Math.round(getArmyCommandRange())}px) untuk memindahkan 4 prajurit Army.`, "info");
                    }
                    renderSlotPanel();
                    drawFrame();
                });
                actionCol.append(moveBtn);

                const reachable = getReachableLanesForSlot(slot);
                if (movingHere && reachable.length >= 2) {
                    const quickRow = document.createElement("div");
                    quickRow.className = "cw-tw-rally-lanes";
                    reachable.forEach((laneOpt) => {
                        const lb = document.createElement("button");
                        lb.type = "button";
                        lb.className = "cw-tw-rally-lane-btn";
                        lb.textContent = laneOpt.label;
                        lb.disabled = placementBusy;
                        lb.addEventListener("click", () => {
                            moveArmyRallyAction(slot.slot_id, laneOpt.rally_x, laneOpt.rally_y, laneOpt.pathId);
                        });
                        quickRow.append(lb);
                    });
                    actionCol.append(quickRow);
                }
            }
            const sellBtn = document.createElement("button");
            sellBtn.type = "button";
            sellBtn.className = "cw-tw-sell-btn";
            sellBtn.disabled = placementBusy || (phase !== "prep" && phase !== "wave");
            sellBtn.textContent = `Jual (+${coin.format(refund)} Poin Game)`;
            sellBtn.addEventListener("click", () => sellUnitAction(slot.slot_id));
            const actionHint = document.createElement("p");
            actionHint.className = "cw-tw-sell-hint";
            actionHint.textContent = "Slot akan langsung kosong dan bisa diisi ulang dengan unit lain.";
            actionCol.append(sellBtn, actionHint);

            wrap.append(mainCol, actionCol);
            slotBodyEl.replaceChildren(wrap);
        }

        // ─── SERVER ACTIONS ──────────────────────────────────
        function enterArenaFromRun(serverRun, noticeText = "") {
            bumpSessionGen();
            run = serverRun;
            activeRun = serverRun;
            hudDirty = false;
            buyDirty = false;
            livesRemaining = Number(serverRun.lives_remaining ?? serverRun.base_lives ?? 10);
            selectedSlotId = null;
            hoveredSlotId = null;
            previewUnit = null;
            draftArmyRally = null;
            bossSpawnedAtMs = null;
            clearRallyMode();
            mapPaths = buildMapPaths(serverRun.map_data || {});
            mapEnv = buildEnvironment(serverRun.map_data || {}, mapPaths);
            hudMapBadge.textContent = mapPaths.label;
            hudMapBadge.title = serverRun.map_data?.archetype_label || mapPaths.label;
            ambientCritters.length = 0;
            nextCritterIn = 3;
            invalidateBgCache();
            rebuildSpeedButtons();
            resetWaveKillTrackers();
            mobs = [];
            projectiles = [];
            shockwaves = [];
            particles = [];
            floats = [];
            unitCooldowns.clear();
            soldiersBySlot.clear();
            syncSoldiersWithPlacements();
            resetPhaseFlags();

            lobbyEl.hidden = true;
            arenaEl.hidden = false;
            quitConfirmEl.hidden = true;
            retryOverlay.hidden = true;
            resultOverlay.hidden = true;
            syncCanvasSize();

            if (serverRun.status === "wave") {
                prepareAndRunWaveSimulation(Number(serverRun.current_wave || 1));
                showNotice(noticeText || `Melanjutkan Gelombang ${serverRun.current_wave}/3.`, "info");
            } else {
                setPhase("prep");
                updateHud();
                renderSlotPanel();
                drawFrame();
                if (mapEnv.critterRoutes.length && !reducedMotion.matches) ensureRaf();
                showNotice(noticeText || `Persiapan Gelombang ${serverRun.current_wave}/3. Pasang unit lalu klik Mulai Gelombang.`, "info");
            }
        }

        async function startGame() {
            if (busy) return;
            sfx.unlock();
            const gen = bumpSessionGen();
            busy = true;
            startBtn.disabled = true;
            showNotice("Memulai ronde Menara Taktis…", "info");
            try {
                const res = await request("/start", {});
                if (gen !== sessionGen || !root.isConnected) return;
                if (typeof res.balance_coin === "number") balanceCoin = res.balance_coin;
                updateBalanceText();
                notifyPortalRefresh();
                enterArenaFromRun(res, "Ronde dimulai! Pilih slot di peta untuk memasang unit pertahanan.");
            } catch (error) {
                if (gen !== sessionGen || !root.isConnected) return;
                showNotice(error.message, "error");
                renderLobby();
            } finally {
                busy = false;
                if (phase !== "lobby" && run) updateHud();
            }
        }

        async function placeUnitAction(slotId, unitType, tier) {
            if (!run || placementBusy || (phase !== "prep" && phase !== "wave")) return;
            sfx.unlock();
            const gen = sessionGen;
            const targetRunId = run.run_id;
            placementBusy = true;
            previewUnit = null;
            renderSlotPanel();
            try {
                if (killSyncPromise) {
                    await killSyncPromise.catch(() => {});
                }
                if (gen !== sessionGen || !run || run.run_id !== targetRunId || (phase !== "prep" && phase !== "wave")) return;
                const {payload: claimPayload, total: claimTotal} = buildPendingKillsSnapshot();
                const reqBody = {
                    run_id: targetRunId,
                    slot_id: slotId,
                    unit_type: unitType,
                    tier,
                };
                if (unitType === "army" && draftArmyRally && draftArmyRally.slotId === slotId) {
                    reqBody.rally_x = draftArmyRally.rally_x;
                    reqBody.rally_y = draftArmyRally.rally_y;
                    reqBody.rally_path_id = draftArmyRally.rally_path_id;
                }
                if (phase === "wave" && claimTotal > 0) {
                    reqBody.claim_kills = claimPayload;
                }
                const res = await request("/place", reqBody);
                if (gen !== sessionGen || !run || run.run_id !== targetRunId || (phase !== "prep" && phase !== "wave")) return;
                if (reqBody.claim_kills) {
                    subtractConfirmedKills(claimPayload, claimPayload);
                }
                run = {...run, ...res};
                activeRun = run;
                if (typeof res.balance_coin === "number") balanceCoin = res.balance_coin;
                if (unitType === "army") {
                    draftArmyRally = null;
                    clearRallyMode();
                }
                syncSoldiersWithPlacements();
                sfx.playPlaceUnit(tier);
                const uName = run.unit_specs?.[unitType]?.name || unitType;
                const bonusNote = res.earned_points > 0 ? ` (+${coin.format(res.earned_points)} Poin kill disinkron)` : "";
                showNotice(`${uName} Tier ${tier} dipasang (-${coin.format(res.cost_points)} Poin Game)${bonusNote}.`, "success");
                announce(`${uName} Tier ${tier} dipasang.`);
                updateBalanceText();
                updateHud();
            } catch (error) {
                if (gen !== sessionGen || !run || run.run_id !== targetRunId) return;
                showNotice(error.message, "error");
            } finally {
                placementBusy = false;
                if (run && root.isConnected && phase !== "lobby") {
                    renderSlotPanel();
                    drawFrame();
                }
            }
        }

        async function sellUnitAction(slotId) {
            if (!run || placementBusy || (phase !== "prep" && phase !== "wave")) return;
            sfx.unlock();
            const gen = sessionGen;
            const targetRunId = run.run_id;
            placementBusy = true;
            renderSlotPanel();
            try {
                const res = await request("/sell", {
                    run_id: targetRunId,
                    slot_id: slotId,
                });
                if (gen !== sessionGen || !run || run.run_id !== targetRunId || (phase !== "prep" && phase !== "wave")) return;
                run = {...run, ...res};
                activeRun = run;
                if (typeof res.balance_coin === "number") balanceCoin = res.balance_coin;
                removeSoldiersForSlot(slotId);
                unitCooldowns.delete(slotId);
                sfx.playSellUnit();
                showNotice(`Unit dijual (+${coin.format(res.refund_points)} Poin Game).`, "warn");
                announce(`Unit dijual, menerima ${res.refund_points} Poin Game.`);
                updateBalanceText();
                updateHud();
            } catch (error) {
                if (gen !== sessionGen || !run || run.run_id !== targetRunId) return;
                showNotice(error.message, "error");
            } finally {
                placementBusy = false;
                if (run && root.isConnected && phase !== "lobby") {
                    renderSlotPanel();
                    drawFrame();
                }
            }
        }

        async function moveArmyRallyAction(slotId, rallyX, rallyY, rallyPathId) {
            if (!run || placementBusy || (phase !== "prep" && phase !== "wave")) return;
            sfx.unlock();
            const gen = sessionGen;
            const targetRunId = run.run_id;
            placementBusy = true;
            renderSlotPanel();
            try {
                const res = await request("/rally", {
                    run_id: targetRunId,
                    slot_id: slotId,
                    rally_x: rallyX,
                    rally_y: rallyY,
                    rally_path_id: rallyPathId,
                });
                if (gen !== sessionGen || !run || run.run_id !== targetRunId || (phase !== "prep" && phase !== "wave")) return;
                run = {...run, ...res};
                activeRun = run;
                if (typeof res.balance_coin === "number") balanceCoin = res.balance_coin;
                const updatedPlacement = res.updated_unit || run.placements?.[slotId];
                if (updatedPlacement) {
                    repositionSoldiersForSlot(slotId, updatedPlacement);
                }
                clearRallyMode();
                sfx.playRallyCommand();
                const lane = mapPaths ? mapPaths.getLane(null, rallyPathId) : null;
                const lbl = lane ? lane.label : rallyPathId;
                showNotice(`Posisi kumpul Army dipindahkan ke ${lbl}.`, "success");
                announce(`Posisi pasukan Army dipindahkan ke ${lbl}.`);
                updateHud();
            } catch (error) {
                if (gen !== sessionGen || !run || run.run_id !== targetRunId) return;
                showNotice(error.message, "error");
            } finally {
                placementBusy = false;
                if (run && root.isConnected && phase !== "lobby") {
                    renderSlotPanel();
                    drawFrame();
                }
            }
        }

        function prepareAndRunWaveSimulation(waveIndex) {
            const ws = run.wave_specs?.[waveIndex - 1];
            const queue = [];
            if (ws && Array.isArray(ws.groups)) {
                ws.groups.forEach((grp) => {
                    const count = Number(grp.count || 0);
                    const startMs = Number(grp.start_delay_ms || 0);
                    const intervalMs = Number(grp.spawn_interval_ms || 0);
                    const laneIdx = (typeof grp.lane_index === "number" && Number.isInteger(grp.lane_index))
                        ? grp.lane_index
                        : (grp.mob_type === "boss" && typeof ws.boss_lane_index === "number" ? ws.boss_lane_index : 0);
                    const pathId = grp.path_id || (grp.mob_type === "boss" && ws.boss_path_id ? ws.boss_path_id : `lane_${laneIdx}`);
                    for (let i = 0; i < count; i++) {
                        queue.push({
                            spawnAtMs: startMs + i * intervalMs,
                            mobType: grp.mob_type,
                            laneIndex: laneIdx,
                            pathId,
                            spec: grp,
                        });
                    }
                });
            }
            queue.sort((a, b) => a.spawnAtMs - b.spawnAtMs);
            spawnQueue = queue;
            totalMobs = Number(ws?.total_mobs || queue.length);
            mobsKilled = 0;
            mobsLeaked = 0;
            waveElapsedMs = 0;
            bossSpawnedAtMs = null;
            resetWaveKillTrackers();
            mobs = [];
            projectiles = [];
            shockwaves = [];
            particles = [];
            floats = [];
            unitCooldowns.clear();
            syncSoldiersWithPlacements();
            resetAllSoldiersFullHp();
            setPhase("wave");
            updateHud();
            renderSlotPanel();
            ensureRaf();
        }

        async function startWaveAction() {
            if (!run || phase !== "prep" || waveStartSent || busy) return;
            sfx.unlock();
            const gen = sessionGen;
            const targetRunId = run.run_id;
            waveStartSent = true;
            updateHud();
            try {
                const waveIndex = Number(run.current_wave || 1);
                const res = await request("/wave-start", {
                    run_id: targetRunId,
                    wave_index: waveIndex,
                });
                if (gen !== sessionGen || !run || run.run_id !== targetRunId || phase !== "prep") return;
                run = {...run, ...res};
                activeRun = run;
                livesRemaining = Number(run.lives_remaining ?? livesRemaining);
                prepareAndRunWaveSimulation(waveIndex);
                sfx.playWaveStart();
                showNotice(`Gelombang ${waveIndex}/3 dimulai! Anda tetap dapat membeli atau menjual unit saat bertempur.`, "info");
                announce(`Gelombang ${waveIndex} dimulai.`);
            } catch (error) {
                if (gen !== sessionGen || !run || run.run_id !== targetRunId) return;
                waveStartSent = false;
                showNotice(error.message, "error");
                updateHud();
            }
        }

        async function submitWaveClear() {
            if (!run || waveClearSent || finishSent) return;
            waveClearSent = true;
            const gen = sessionGen;
            const targetRunId = run.run_id;
            const waveIndex = Number(run.current_wave || 1);
            if (killSyncPromise) {
                await killSyncPromise.catch(() => {});
            }
            if (gen !== sessionGen || !run || run.run_id !== targetRunId || finishSent) return;
            const ws = run.wave_specs?.[waveIndex - 1];
            const killsByType = {};
            const leaksByType = {};
            if (ws && Array.isArray(ws.groups)) {
                ws.groups.forEach((grp) => {
                    const m = grp.mob_type;
                    killsByType[m] = Math.trunc(waveKillsByType[m] || 0);
                    leaksByType[m] = Math.trunc(waveLeaksByType[m] || 0);
                });
            }
            const payload = {
                run_id: targetRunId,
                wave_index: waveIndex,
                telemetry: {
                    mobs_killed: Math.trunc(mobsKilled),
                    mobs_leaked: Math.trunc(mobsLeaked),
                    kills_by_type: killsByType,
                    leaks_by_type: leaksByType,
                },
            };
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = 0;
            }
            hudDirty = false;
            buyDirty = false;
            setPhase("finishing");
            retryOverlay.hidden = true;
            updateHud();

            let attempt = 0;
            while (attempt < 3) {
                try {
                    const res = await request("/wave-clear", payload);
                    if (gen !== sessionGen || !run || run.run_id !== targetRunId) return;
                    resetWaveKillTrackers();
                    if (typeof res.balance_coin === "number") balanceCoin = res.balance_coin;
                    updateBalanceText();
                    notifyPortalRefresh();

                    if (res.next_phase === "victory" || res.status === "victory") {
                        activeRun = null;
                        showResultOverlay(res, run);
                        return;
                    }

                    // Advance to next wave prep phase
                    run = {...run, ...res};
                    activeRun = run;
                    livesRemaining = Number(run.lives_remaining ?? livesRemaining);
                    mobs = [];
                    projectiles = [];
                    shockwaves = [];
                    resetAllSoldiersFullHp();
                    resetPhaseFlags();
                    setPhase("prep");
                    updateHud();
                    renderSlotPanel();
                    drawFrame();
                    if (mapEnv?.critterRoutes?.length && !reducedMotion.matches) ensureRaf();
                    sfx.playWaveClear();
                    showNotice(
                        `Gelombang ${waveIndex} lulus! Bonus +${coin.format(res.wave_reward_coin)} Coin diamankan ke saldo. Siapkan pertahanan Gelombang ${run.current_wave}.`,
                        "success"
                    );
                    announce(`Gelombang ${waveIndex} lulus, bonus ${res.wave_reward_coin} Coin diterima.`);
                    return;
                } catch (error) {
                    if (gen !== sessionGen || !run || run.run_id !== targetRunId) return;
                    if (error.status === 400 && /terlalu cepat/i.test(error.message) && attempt < 2) {
                        attempt += 1;
                        await sleep(450);
                        continue;
                    }
                    retryAction = () => {
                        waveClearSent = false;
                        submitWaveClear();
                    };
                    retryMsgEl.textContent = error.message;
                    retryOverlay.hidden = false;
                    return;
                }
            }
        }

        async function triggerFinish(outcome) {
            const targetRun = run || activeRun;
            if (!targetRun || finishSent) return;
            finishSent = true;
            const gen = sessionGen;
            const targetRunId = targetRun.run_id;
            setPhase("finishing");
            retryOverlay.hidden = true;
            quitConfirmEl.hidden = true;
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = 0;
            }
            hudDirty = false;
            buyDirty = false;
            updateHud();
            try {
                const res = await request("/finish", {
                    run_id: targetRunId,
                    outcome,
                });
                if (gen !== sessionGen || !root.isConnected) return;
                if (typeof res.balance_coin === "number") balanceCoin = res.balance_coin;
                activeRun = null;
                updateBalanceText();
                notifyPortalRefresh();
                showResultOverlay(res, targetRun);
            } catch (error) {
                if (gen !== sessionGen || !root.isConnected) return;
                finishSent = false;
                retryAction = () => triggerFinish(outcome);
                retryMsgEl.textContent = error.message;
                retryOverlay.hidden = false;
            }
        }

        function showResultOverlay(res, targetRun) {
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = 0;
            }
            hudDirty = false;
            buyDirty = false;
            setPhase("result");
            retryOverlay.hidden = true;
            const outcome = res.outcome || res.status || "abandoned";
            resultModal.dataset.outcome = outcome;
            const titles = {
                victory: "MENANG! Semua Gelombang Berhasil Dihalau",
                defeat: "KALAH — Markas Telah Ditembus",
                abandoned: "Ronde Dibatalkan",
            };
            const subs = {
                victory: "Luar biasa! Seluruh bonus Gelombang 1–3 berhasil Anda amankan.",
                defeat: "Bonus dari gelombang yang sudah lulus tetap tersimpan di saldo Anda.",
                abandoned: "Ronde ditutup. Bonus dari gelombang yang sudah lulus tetap aman.",
            };
            resultTitleEl.textContent = titles[outcome] || "Hasil Ronde";
            resultSubEl.textContent = subs[outcome] || "";

            const payouts = Array.isArray(res.wave_payouts) ? res.wave_payouts : [];
            const payoutMap = new Map(payouts.map((p) => [Number(p.wave_index), Number(p.reward_coin || 0)]));
            resultWavesEl.replaceChildren(...[1, 2, 3].map((wi) => {
                const item = document.createElement("div");
                item.className = "cw-tw-wave-item";
                const cleared = payoutMap.has(wi);
                item.dataset.cleared = String(cleared);
                const lbl = document.createElement("span");
                lbl.textContent = `Bonus Gelombang ${wi}`;
                const val = document.createElement("strong");
                val.textContent = cleared ? `+${coin.format(payoutMap.get(wi))} Coin` : "—";
                item.append(lbl, val);
                return item;
            }));

            const totalReward = Number(res.total_reward_coin ?? res.total_reward ?? res.paid_partial_reward ?? 0);
            const entryCost = Number(res.entry_cost ?? targetRun?.entry_cost ?? 0);
            const net = Number(res.net_coin ?? (totalReward - entryCost));
            const items = [
                {label: "Total Hadiah Diterima", value: `+${coin.format(totalReward)} Coin`},
                {label: "Biaya Masuk", value: `-${coin.format(entryCost)} Coin`},
                {label: "Untung / Rugi Bersih", value: `${net >= 0 ? "+" : ""}${coin.format(net)} Coin`, net: net >= 0 ? "pos" : "neg"},
                {label: "Saldo Terbaru", value: `${coin.format(res.balance_coin ?? balanceCoin)} Coin`},
            ];
            resultGridEl.replaceChildren(...items.map((it) => {
                const box = document.createElement("div");
                box.className = "cw-tw-result-item";
                if (it.net) box.dataset.net = it.net;
                const s = document.createElement("span");
                s.textContent = it.label;
                const st = document.createElement("strong");
                st.textContent = it.value;
                box.append(s, st);
                return box;
            }));

            resultOverlay.hidden = false;
            if (run) {
                run = {...run, ...res};
                if (res.paid_partial_reward === undefined) {
                    run.paid_partial_reward = totalReward;
                }
            }
            if (outcome === "victory") sfx.playVictoryFanfare();
            else if (outcome === "defeat") sfx.playDefeat(true);
            else if (outcome === "abandoned") sfx.playDefeat(false);
            updateHud();
            renderSlotPanel();
            showNotice(
                outcome === "victory"
                    ? `Kemenangan! Total hadiah +${coin.format(totalReward)} Coin.`
                    : `Ronde selesai (${outcome}). Total hadiah +${coin.format(totalReward)} Coin.`,
                outcome === "victory" ? "success" : "warn"
            );
            announce(resultTitleEl.textContent);
        }

        function returnToLobby() {
            bumpSessionGen();
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = 0;
            }
            hudDirty = false;
            buyDirty = false;
            resetPhaseFlags();
            run = null;
            invalidateBgCache();
            resetMobTracks();
            ambientCritters.length = 0;
            selectedSlotId = null;
            hoveredSlotId = null;
            previewUnit = null;
            draftArmyRally = null;
            bossSpawnedAtMs = null;
            clearRallyMode();
            mobs = [];
            projectiles = [];
            shockwaves = [];
            particles = [];
            floats = [];
            soldiersBySlot.clear();
            unitCooldowns.clear();
            arenaEl.hidden = true;
            lobbyEl.hidden = false;
            retryOverlay.hidden = true;
            resultOverlay.hidden = true;
            quitConfirmEl.hidden = true;
            setPhase("lobby");
            showNotice("");
            refreshState();
        }

        // ─── COMBAT SIMULATION (MULTI-LANE, SUB-STEPPED) ─────
        function spawnMob(entry) {
            const spec = entry.spec;
            const style = MOB_STYLE[entry.mobType] || MOB_STYLE.standard;
            const lane = mapPaths.getLane(entry.laneIndex, entry.pathId);
            const helper = lane.helper;
            const startPos = helper.posAtDist(0);
            const id = ++mobIdSeq;
            const trackStyle = TRACK_STYLES[entry.mobType] || TRACK_STYLES.standard;
            mobs.push({
                id,
                type: entry.mobType,
                name: spec.name || entry.mobType,
                laneIndex: lane.laneIndex,
                pathId: lane.pathId,
                helper,
                hp: Number(spec.hp || 65),
                maxHp: Number(spec.hp || 65),
                speed: Number(spec.speed || 58),
                armor: Number(spec.armor || 0),
                lifeCost: Number(spec.life_cost || 1),
                radius: style.r,
                atkDmg: style.atkDmg,
                atkMs: style.atkMs,
                atkCdMs: 0,
                dist: 0,
                trackStyle,
                nextTrackDist: 66 + (id * 7) % trackStyle.step,
                trackSide: id % 2 ? 1 : -1,
                x: startPos.x,
                y: startPos.y,
                angle: startPos.angle,
                slowRatio: 0,
                slowRemainingMs: 0,
                hitFlash: 0,
                blockedBySlotId: null,
                blockedBySoldierId: null,
                dead: false,
                leaked: false,
            });
            if (entry.mobType === "boss") {
                bossSpawnedAtMs = waveElapsedMs;
                sfx.playBossAppear();
            }
        }

        function spawnParticles(x, y, color, count) {
            const room = MAX_PARTICLES - particles.length;
            if (room <= 0) return;
            const requested = reducedMotion.matches ? Math.min(2, Math.ceil(count * 0.25)) : count;
            const actual = Math.min(room, requested);
            for (let i = 0; i < actual; i++) {
                const ang = Math.random() * Math.PI * 2;
                const spd = 30 + Math.random() * 85;
                particles.push({
                    x, y,
                    vx: Math.cos(ang) * spd,
                    vy: Math.sin(ang) * spd,
                    life: 0.25 + Math.random() * 0.25,
                    maxLife: 0.5,
                    color,
                    r: 1.8 + Math.random() * 2.2,
                });
            }
        }

        function spawnFloat(x, y, text, color, kind = "dmg") {
            if (kind !== "kp" && reducedMotion.matches && floats.length > 4) return;
            floats.push({
                x,
                y,
                text,
                color,
                kind,
                life: kind === "kp" ? 1.05 : 0.72,
                maxLife: kind === "kp" ? 1.05 : 0.72,
            });
        }

        function applyDamageToMob(mob, rawDmg, armorPierce = 0, slowRatio = 0, slowDurationMs = 0) {
            if (mob.dead || mob.leaked) return;
            const effArmor = mob.armor * (1 - clamp(armorPierce, 0, 1));
            const dmg = Math.max(1, Math.round(rawDmg - effArmor));
            mob.hp -= dmg;
            mob.hitFlash = 0.11;
            if (slowRatio > 0 && slowDurationMs > 0) {
                mob.slowRatio = Math.max(mob.slowRatio, slowRatio);
                mob.slowRemainingMs = Math.max(mob.slowRemainingMs, slowDurationMs);
            }
            if (floats.length < 28) {
                spawnFloat(mob.x, mob.y - mob.radius - 4, `-${dmg}`, slowRatio > 0 ? "#67e8f9" : "#fef08a", "dmg");
            }
            if (mob.hp <= 0) {
                mob.dead = true;
                mobsKilled += 1;
                waveKillsByType[mob.type] = (waveKillsByType[mob.type] || 0) + 1;
                pendingKills[mob.type] = (pendingKills[mob.type] || 0) + 1;
                const kp = getKillPoints(mob.type);
                if (kp > 0) {
                    spawnFloat(
                        mob.x,
                        mob.y - mob.radius - 10,
                        `+${kp}`,
                        mob.type === "boss" ? "#fde047" : "#fbbf24",
                        "kp",
                    );
                }
                if (mob.blockedBySoldierId) {
                    const list = soldiersBySlot.get(mob.blockedBySlotId);
                    const sol = list?.find((s) => s.id === mob.blockedBySoldierId);
                    if (sol) sol.targetMobId = null;
                }
                spawnParticles(mob.x, mob.y, mob.type === "boss" ? "#f87171" : "#fbbf24", mob.type === "boss" ? 18 : 7);
                if (mob.type === "boss") sfx.playBossExplode();
                else sfx.playMobDestroy(mob.type);
                hudDirty = true;
                buyDirty = true;
            }
        }

        function updateSimulation(dtSec) {
            const dtMs = dtSec * 1000;
            if (phase === "wave") {
                waveElapsedMs += dtMs;

                // Spawn scheduled mobs
                while (spawnQueue.length > 0 && waveElapsedMs >= spawnQueue[0].spawnAtMs) {
                    spawnMob(spawnQueue.shift());
                }

                // Update Army soldiers & blocking (1-to-1 + multi-blocker assist, deadlock-free)
                const aliveMobById = new Map();
                for (let i = 0; i < mobs.length; i++) {
                    const m = mobs[i];
                    if (!m.dead && !m.leaked) aliveMobById.set(m.id, m);
                }

                const aliveSoldierById = new Map();
                const allSoldiers = [];
                soldiersBySlot.forEach((list) => {
                    for (let i = 0; i < list.length; i++) {
                        const s = list[i];
                        allSoldiers.push(s);
                        if (s.alive) aliveSoldierById.set(s.id, s);
                    }
                });

                // Integrity sweep 1: clear stale soldier targets out of rally zone or dead
                for (let i = 0; i < allSoldiers.length; i++) {
                    const s = allSoldiers[i];
                    if (!s.alive) {
                        s.targetMobId = null;
                        continue;
                    }
                    if (s.targetMobId !== null) {
                        const mob = aliveMobById.get(s.targetMobId);
                        if (!mob || Math.hypot(mob.x - s.rallyX, mob.y - s.rallyY) > s.rallyRadius + 36) {
                            if (mob && mob.blockedBySoldierId === s.id) {
                                mob.blockedBySlotId = null;
                                mob.blockedBySoldierId = null;
                            }
                            s.targetMobId = null;
                        }
                    }
                }

                // Count live soldiers currently targeting each mob
                const targetCounts = new Map();
                const soldiersByTarget = new Map();
                for (let i = 0; i < allSoldiers.length; i++) {
                    const s = allSoldiers[i];
                    if (!s.alive || s.targetMobId === null) continue;
                    targetCounts.set(s.targetMobId, (targetCounts.get(s.targetMobId) || 0) + 1);
                    let arr = soldiersByTarget.get(s.targetMobId);
                    if (!arr) {
                        arr = [];
                        soldiersByTarget.set(s.targetMobId, arr);
                    }
                    arr.push(s);
                }

                // Integrity sweep 2: verify mob primary blocker; promote assisting soldier if dead/released
                aliveMobById.forEach((m) => {
                    if (!m.blockedBySoldierId) return;
                    const sol = aliveSoldierById.get(m.blockedBySoldierId);
                    const validPrimary = sol &&
                        sol.targetMobId === m.id &&
                        Math.hypot(m.x - sol.rallyX, m.y - sol.rallyY) <= sol.rallyRadius + 36;
                    if (!validPrimary) {
                        const helpers = soldiersByTarget.get(m.id);
                        if (helpers && helpers.length > 0) {
                            const promoter = helpers[0];
                            m.blockedBySlotId = promoter.slotId;
                            m.blockedBySoldierId = promoter.id;
                        } else {
                            m.blockedBySlotId = null;
                            m.blockedBySoldierId = null;
                        }
                    }
                });

                // Acquire targets & execute independent movement + melee attacks
                for (let i = 0; i < allSoldiers.length; i++) {
                    const s = allSoldiers[i];
                    if (!s.alive) {
                        s.respawnRemainingMs -= dtMs;
                        if (s.respawnRemainingMs <= 0) {
                            s.alive = true;
                            s.hp = s.maxHp;
                            s.x = s.homeX;
                            s.y = s.homeY;
                            s.attackTimerMs = 0;
                            s.slashTimer = 0;
                            s.targetMobId = null;
                            spawnParticles(s.x, s.y, "#38bdf8", 5);
                        }
                        continue;
                    }

                    s.attackTimerMs = Math.max(0, s.attackTimerMs - dtMs);
                    s.slashTimer = Math.max(0, s.slashTimer - dtSec);

                    let target = s.targetMobId !== null ? aliveMobById.get(s.targetMobId) : null;
                    if (!target) {
                        const acquireR = s.rallyRadius + 24;
                        // Pass 1: primary block nearest unblocked mob
                        let bestDist = acquireR;
                        aliveMobById.forEach((m) => {
                            if (m.dead || m.leaked || m.blockedBySoldierId) return;
                            const d = Math.hypot(m.x - s.rallyX, m.y - s.rallyY);
                            if (d <= bestDist) {
                                bestDist = d;
                                target = m;
                            }
                        });
                        if (target) {
                            s.targetMobId = target.id;
                            target.blockedBySlotId = s.slotId;
                            target.blockedBySoldierId = s.id;
                            targetCounts.set(target.id, (targetCounts.get(target.id) || 0) + 1);
                            let arr = soldiersByTarget.get(target.id);
                            if (!arr) { arr = []; soldiersByTarget.set(target.id, arr); }
                            arr.push(s);
                        } else {
                            // Pass 2: multi-blocker assist on nearest blocked mob (fewest blockers first)
                            let bestScore = Infinity;
                            aliveMobById.forEach((m) => {
                                if (m.dead || m.leaked) return;
                                const d = Math.hypot(m.x - s.rallyX, m.y - s.rallyY);
                                if (d > acquireR) return;
                                const cnt = targetCounts.get(m.id) || 0;
                                const score = cnt * 100 + d;
                                if (score < bestScore) {
                                    bestScore = score;
                                    target = m;
                                }
                            });
                            if (target) {
                                s.targetMobId = target.id;
                                targetCounts.set(target.id, (targetCounts.get(target.id) || 0) + 1);
                                let arr = soldiersByTarget.get(target.id);
                                if (!arr) { arr = []; soldiersByTarget.set(target.id, arr); }
                                arr.push(s);
                            }
                        }
                    }

                    if (target && !target.dead && !target.leaked) {
                        // Compute slight radial stand-off position for multi-blockers
                        const helpers = soldiersByTarget.get(target.id) || [s];
                        const helperIdx = Math.max(0, helpers.indexOf(s));
                        const stopDist = target.radius + 8;
                        const baseAngle = helpers.length > 1
                            ? (helperIdx / helpers.length) * Math.PI * 2 + 0.4
                            : Math.atan2(s.y - target.y, s.x - target.x);
                        const standX = target.x + Math.cos(baseAngle) * stopDist;
                        const standY = target.y + Math.sin(baseAngle) * stopDist;

                        // Movement (decoupled from attack check!)
                        const dxStand = standX - s.x;
                        const dyStand = standY - s.y;
                        const dStand = Math.hypot(dxStand, dyStand);
                        if (dStand > 1.5) {
                            const move = Math.min(dStand, 150 * dtSec);
                            s.x += (dxStand / dStand) * move;
                            s.y += (dyStand / dStand) * move;
                        }

                        // Guaranteed melee hit check (strictly wider than stopDist -> ZERO deadlock)
                        const distToMob = Math.hypot(target.x - s.x, target.y - s.y);
                        const engagementRadius = target.radius + 20;
                        if (distToMob <= engagementRadius && s.attackTimerMs <= 0) {
                            s.attackTimerMs = s.attackIntervalMs;
                            s.slashTimer = 0.22;
                            s.slashAngle = Math.atan2(target.y - s.y, target.x - s.x);
                            s.slashDir = -(s.slashDir || 1);
                            applyDamageToMob(target, s.damage, 0, 0, 0);
                            spawnParticles((s.x + target.x) / 2, (s.y + target.y) / 2, "#e0f2fe", 4);
                            sfx.playArmySlash();
                            if (target.dead) {
                                s.targetMobId = null;
                                aliveMobById.delete(target.id);
                            }
                        }
                    } else {
                        // Return smoothly to rally formation
                        const dx = s.homeX - s.x;
                        const dy = s.homeY - s.y;
                        const d = Math.hypot(dx, dy);
                        if (d > 1.5) {
                            const move = Math.min(d, 115 * dtSec);
                            s.x += (dx / d) * move;
                            s.y += (dy / d) * move;
                        }
                    }
                }

                // Update mobs
                for (const m of mobs) {
                    if (m.dead || m.leaked) continue;
                    m.hitFlash = Math.max(0, m.hitFlash - dtSec);
                    if (m.slowRemainingMs > 0) {
                        m.slowRemainingMs = Math.max(0, m.slowRemainingMs - dtMs);
                        if (m.slowRemainingMs <= 0) m.slowRatio = 0;
                    }

                    if (m.blockedBySoldierId) {
                        const sol = aliveSoldierById.get(m.blockedBySoldierId);
                        if (!sol || sol.targetMobId !== m.id) {
                            m.blockedBySlotId = null;
                            m.blockedBySoldierId = null;
                        } else {
                            const distToSol = Math.hypot(m.x - sol.x, m.y - sol.y);
                            if (distToSol <= m.radius + 34) {
                                if (distToSol <= m.radius + 26) {
                                    m.atkCdMs = Math.max(0, m.atkCdMs - dtMs);
                                    if (m.atkCdMs <= 0) {
                                        m.atkCdMs = m.atkMs;
                                        sol.hp -= m.atkDmg;
                                        spawnParticles(sol.x, sol.y, "#fca5a5", 2);
                                        if (sol.hp <= 0) {
                                            sol.alive = false;
                                            sol.hp = 0;
                                            sol.respawnRemainingMs = sol.respawnMs;
                                            sol.targetMobId = null;
                                            aliveSoldierById.delete(sol.id);
                                            m.blockedBySlotId = null;
                                            m.blockedBySoldierId = null;
                                            spawnParticles(sol.x, sol.y, "#ef4444", 6);
                                        }
                                    }
                                }
                                continue;
                            }
                        }
                    }

                    const effSpeed = m.speed * (1 - m.slowRatio);
                    const helper = m.helper || mapPaths.lanes[0].helper;
                    const previousDist = m.dist;
                    m.dist += effSpeed * dtSec;
                    if (m.dist > previousDist) leaveMobTracks(m, helper);
                    if (m.dist >= helper.total) {
                        m.leaked = true;
                        mobsLeaked += 1;
                        waveLeaksByType[m.type] = (waveLeaksByType[m.type] || 0) + 1;
                        livesRemaining = Math.max(0, livesRemaining - m.lifeCost);
                        spawnFloat(mapPaths.base.x, mapPaths.base.y, `-${m.lifeCost} Nyawa`, "#f87171", "dmg");
                        sfx.playMobLeak();
                        hudDirty = true;
                        if (livesRemaining <= 0 && !finishSent) {
                            triggerFinish("defeat");
                            return;
                        }
                        continue;
                    }
                    const pos = helper.posAtDist(m.dist);
                    m.x = pos.x;
                    m.y = pos.y;
                    m.angle = pos.angle;
                }

                // Tower targeting & firing (prioritize mob closest to MARKAS across both lanes)
                const placements = run.placements || {};
                for (const [slotId, p] of Object.entries(placements)) {
                    if (p.unit_type === "army") continue;
                    const slot = getSlotById(slotId);
                    const spec = getUnitSpec(run.unit_specs, p.unit_type, p.tier);
                    if (!slot || !spec) continue;
                    let cd = (unitCooldowns.get(slotId) || 0) - dtMs;
                    if (cd <= 0) {
                        const range = Number(spec.range || 150);
                        let target = null;
                        let bestRem = Infinity;
                        for (const m of mobs) {
                            if (m.dead || m.leaked) continue;
                            if (Math.hypot(m.x - slot.x, m.y - slot.y) <= range) {
                                const rem = (m.helper ? m.helper.total : 1000) - m.dist;
                                if (!target || rem < bestRem) {
                                    target = m;
                                    bestRem = rem;
                                }
                            }
                        }
                        if (target) {
                            projectiles.push({
                                type: p.unit_type,
                                x: slot.x,
                                y: slot.y - 6,
                                targetId: target.id,
                                tx: target.x,
                                ty: target.y,
                                speed: Number(spec.projectile_speed || 380),
                                damage: Number(spec.damage || 15),
                                armorPierce: Number(spec.armor_pierce || 0),
                                slowRatio: Number(spec.slow_ratio || 0),
                                slowDurationMs: Number(spec.slow_duration_ms || 0),
                                splashRadius: Number(spec.splash_radius || 0),
                            });
                            if (p.unit_type === "archer") sfx.playArcherShoot();
                            else if (p.unit_type === "mage") sfx.playMageShoot();
                            cd = Number(spec.fire_interval_ms || 700);
                        } else {
                            cd = 0;
                        }
                    }
                    unitCooldowns.set(slotId, cd);
                }

                // Update projectiles
                const aliveProjectiles = [];
                for (const pr of projectiles) {
                    const target = mobs.find((m) => m.id === pr.targetId && !m.dead && !m.leaked);
                    if (target) {
                        pr.tx = target.x;
                        pr.ty = target.y;
                    }
                    const dx = pr.tx - pr.x;
                    const dy = pr.ty - pr.y;
                    const d = Math.hypot(dx, dy);
                    const step = pr.speed * dtSec;
                    if (d <= step + 4) {
                        if (pr.type === "cannon") {
                            pushShockwave({
                                x: pr.tx,
                                y: pr.ty,
                                r: 8,
                                maxR: pr.splashRadius || 68,
                                life: 0.28,
                                maxLife: 0.28,
                            });
                            spawnParticles(pr.tx, pr.ty, "#fb923c", 9);
                            sfx.playCannonExplode();
                            for (const m of mobs) {
                                if (m.dead || m.leaked) continue;
                                if (Math.hypot(m.x - pr.tx, m.y - pr.ty) <= (pr.splashRadius || 68)) {
                                    applyDamageToMob(m, pr.damage, 0, 0, 0);
                                }
                            }
                        } else if (target) {
                            applyDamageToMob(target, pr.damage, pr.armorPierce, pr.slowRatio, pr.slowDurationMs);
                            spawnParticles(pr.tx, pr.ty, pr.type === "mage" ? "#67e8f9" : "#fde68a", 3);
                        }
                    } else {
                        pr.x += (dx / d) * step;
                        pr.y += (dy / d) * step;
                        aliveProjectiles.push(pr);
                    }
                }
                projectiles = aliveProjectiles;

                // Clean dead/leaked mobs
                mobs = mobs.filter((m) => !m.dead && !m.leaked);

                // Periodic kill-point sync (with exponential error backoff)
                if (!killSyncInFlight && performance.now() - lastKillSyncAt >= nextKillSyncDelayMs) {
                    syncPendingKillsNow();
                }

                // Check wave clear
                if (mobsKilled + mobsLeaked >= totalMobs && spawnQueue.length === 0 && mobs.length === 0 && livesRemaining > 0 && !waveClearSent && !finishSent) {
                    submitWaveClear();
                }
            }

            animClock += dtSec;

            // Visual effects (in-place swap-remove compaction)
            for (let i = shockwaves.length - 1; i >= 0; i--) {
                const sw = shockwaves[i];
                sw.life -= dtSec;
                if (sw.life <= 0) {
                    shockwaves[i] = shockwaves[shockwaves.length - 1];
                    shockwaves.pop();
                } else {
                    const prog = 1 - clamp(sw.life / sw.maxLife, 0, 1);
                    sw.r = 8 + (sw.maxR - 8) * prog;
                }
            }

            for (let i = particles.length - 1; i >= 0; i--) {
                const pt = particles[i];
                pt.life -= dtSec;
                if (pt.life <= 0) {
                    particles[i] = particles[particles.length - 1];
                    particles.pop();
                } else {
                    pt.x += pt.vx * dtSec;
                    pt.y += pt.vy * dtSec;
                }
            }

            for (let i = floats.length - 1; i >= 0; i--) {
                const fl = floats[i];
                fl.life -= dtSec;
                if (fl.life <= 0) {
                    floats[i] = floats[floats.length - 1];
                    floats.pop();
                } else {
                    fl.y -= (fl.kind === "kp" ? 36 : 26) * dtSec;
                }
            }
        }

        // ─── 2D CANVAS RENDERING (OFFSCREEN CACHED BACKGROUND) ─
        function resetMobTracks() {
            mobTracks.fill(undefined);
            trackHead = 0;
            trackCount = 0;
        }

        function leaveMobTracks(mob, helper) {
            const style = mob.trackStyle;
            while (mob.nextTrackDist <= Math.min(mob.dist, helper.total - 66)) {
                const pos = helper.posAtDist(mob.nextTrackDist);
                const side = mob.trackSide;
                const offset = side * style.stride;
                const index = (trackHead + trackCount) % TRACK_LIMIT;
                mobTracks[index] = {
                    x: pos.x - Math.sin(pos.angle) * offset,
                    y: pos.y + Math.cos(pos.angle) * offset,
                    angle: pos.angle + side * 0.12,
                    born: animClock,
                    style,
                };
                if (trackCount < TRACK_LIMIT) trackCount++;
                else trackHead = (trackHead + 1) % TRACK_LIMIT;
                mob.nextTrackDist += style.step;
                mob.trackSide = -side;
            }
        }

        function drawMobTracks() {
            while (trackCount && animClock - mobTracks[trackHead].born >= TRACK_LIFE) {
                mobTracks[trackHead] = undefined;
                trackHead = (trackHead + 1) % TRACK_LIMIT;
                trackCount--;
            }
            const ink = BIOMES[mapPaths.biome].ink;
            for (let i = 0; i < trackCount; i++) {
                const track = mobTracks[(trackHead + i) % TRACK_LIMIT];
                const {length, width} = track.style;
                const opacity = 1 - (animClock - track.born) / TRACK_LIFE;
                ctx.save();
                ctx.translate(track.x, track.y);
                ctx.rotate(track.angle);
                ctx.globalAlpha = opacity * opacity * (length < 2 ? 0.3 : 0.58);
                fillEllipse(ctx, ink, 0, 0, length, width);
                if (length >= 3) {
                    ctx.globalAlpha *= 0.66;
                    fillEllipse(ctx, ink, length * 0.85, 0, length * 0.45, width * 0.73);
                }
                ctx.restore();
            }
        }

        function updateAmbientCritters(dt) {
            if (reducedMotion.matches || !mapEnv.critterRoutes.length) {
                ambientCritters.length = 0;
                return;
            }
            const critter = ambientCritters[0];
            if (critter) {
                critter.age += dt;
                if (critter.age * critter.speed >= critter.route.length) ambientCritters.length = 0;
            } else {
                nextCritterIn -= dt;
                if (nextCritterIn > 0) return;
                const routes = mapEnv.critterRoutes;
                const route = routes[Math.floor(Math.random() * routes.length)];
                ambientCritters.push({
                    route,
                    reverse: Math.random() < 0.5,
                    age: 0,
                    speed: mapPaths.biome === "snow" ? 23 : 29,
                });
                nextCritterIn = 7 + Math.random() * 7;
            }
        }

        function drawAmbientCritters() {
            if (reducedMotion.matches) return;
            for (const {route, reverse, age, speed} of ambientCritters) {
                const distance = age * speed;
                const position = route.start + (reverse ? route.length - distance : distance);
                const gait = age * 8;
                const g = ctx;
                g.save();
                g.translate(route.vertical ? route.fixed : position, route.vertical ? position : route.fixed);
                g.rotate(route.vertical ? Math.PI / 2 : 0);
                g.scale(reverse ? -1 : 1, route.vertical && reverse ? -1 : 1);
                g.globalAlpha = clamp(Math.min(distance, route.length - distance) / 12, 0, 1);
                if (mapPaths.biome === "snow") {
                    fillEllipse(g, "#20374760", 0, 7, 19, 6);
                    for (let i = 0; i < 4; i++) {
                        const swing = Math.sin(gait + i * Math.PI * 0.9);
                        fillEllipse(g, i < 2 ? "#879fad" : "#c6d9e5", (i % 2 ? 7 : -9) + swing * 3, 6, 3.2, 7);
                    }
                    fillEllipse(g, "#b9ccd8", -3, -2, 15, 10);
                    fillEllipse(g, "#f4f4eb", -4, -4, 14, 9);
                    fillEllipse(g, "#edeee6", 12, -5, 8, 7);
                    fillEllipse(g, "#bacbd3", 10, -11, 3, 2.7);
                    fillEllipse(g, "#d6e1e7", 17, -3, 5, 3.5);
                    fillEllipse(g, "#263b4d", 21, -4, 1.6, 1.4);
                    fillEllipse(g, "#263b4d", 15, -6, 0.9);
                } else {
                    fillEllipse(g, "#41271555", -1, 4, 17, 4);
                    g.strokeStyle = "#50512c";
                    g.lineCap = "round";
                    g.lineWidth = 2.5;
                    g.beginPath();
                    g.moveTo(-4, 0);
                    g.bezierCurveTo(-10, Math.sin(gait) * 7, -15, -Math.sin(gait + 1) * 8, -21, Math.sin(gait + 2) * 4);
                    for (const x of [-4, 5]) {
                        for (const side of [-1, 1]) {
                            g.moveTo(x, side);
                            g.lineTo(x + Math.sin(gait + x * side) * 3 - 2, side * 5);
                        }
                    }
                    g.stroke();
                    fillEllipse(g, "#59623b", 1, 0, 9, 4);
                    fillEllipse(g, "#88935c", 2, -1, 6, 2);
                    fillEllipse(g, "#687449", 10, -1, 4, 3);
                    fillEllipse(g, "#f1d78b", 11, -2, 0.9);
                }
                g.restore();
            }
        }

        function fillEllipse(g, color, x, y, rx, ry = rx) {
            g.fillStyle = color;
            g.beginPath();
            g.ellipse(x, y, rx, ry, 0, 0, Math.PI * 2);
            g.fill();
        }

        function drawMapBadge(g, badge, label, background, foreground, outline) {
            if (!badge) return;
            const {x, y, width} = badge;
            g.save();
            g.font = "800 11px system-ui, sans-serif";
            g.textAlign = "center";
            g.textBaseline = "middle";
            g.fillStyle = background;
            g.beginPath();
            g.roundRect(x - width / 2, y - 9, width, 18, 5);
            g.fill();
            if (outline) {
                g.strokeStyle = outline;
                g.lineWidth = 1.2;
                g.stroke();
            }
            g.fillStyle = foreground;
            g.fillText(label, x, y + 0.5, width - 10);
            g.restore();
        }

        function drawEntrance(g, {x, y, edge}) {
            g.save();
            g.translate(x, y);
            const vertical = edge.y !== 0;
            g.scale(edge.x || 1, edge.y || 1);
            g.strokeStyle = "#cbd5e1";
            g.lineWidth = 2;
            g.fillStyle = "#334155";
            g.beginPath();
            if (vertical) {
                // Local +Y is the arena side. Mirror only this gate for a bottom entrance.
                g.roundRect(-32, -13, 64, 32, [8, 8, 4, 4]);
            } else {
                g.roundRect(-20, -24, 40, 48, [17, 17, 6, 6]);
            }
            g.fill();
            g.stroke();

            const portal = vertical
                ? g.createLinearGradient(0, -8, 0, 19)
                : g.createLinearGradient(-12, 0, 20, 0);
            portal.addColorStop(0, "#2d060a");
            portal.addColorStop(0.58, "#991b1b");
            portal.addColorStop(1, "#fb7185");
            g.fillStyle = portal;
            g.beginPath();
            if (vertical) {
                g.roundRect(-20, -5, 40, 24, [6, 6, 1, 1]);
            } else {
                g.roundRect(-12, -15, 32, 34, [12, 6, 1, 3]);
            }
            g.fill();

            g.fillStyle = "#94a3b8";
            g.strokeStyle = "#e2e8f0";
            g.lineWidth = 1.5;
            if (vertical) {
                for (const pier of [-31, 23]) {
                    g.fillRect(pier, -10, 8, 30);
                    g.strokeRect(pier, -10, 8, 30);
                }
                g.fillRect(-23, -13, 46, 5);
                g.fillStyle = "#fda4af";
                g.fillRect(-19, 17, 38, 3);
            } else {
                g.beginPath();
                g.moveTo(-14, -18);
                g.lineTo(-22, -32);
                g.lineTo(-6, -22);
                g.closePath();
                g.moveTo(14, -18);
                g.lineTo(22, -32);
                g.lineTo(6, -22);
                g.closePath();
                g.fill();
                g.fillStyle = "#fda4af";
                g.fillRect(18, -8, 3, 22);
                g.fillStyle = "#64748b";
                g.fillRect(21, -8, 7, 22);
            }
            g.restore();
        }

        function drawBiomeProp(g, prop, biome, dark) {
            const {kind, x, y, r, shade, variant} = prop;
            g.save();
            g.translate(x, y);
            g.scale(r / 25, r / 25);
            g.lineCap = "round";
            fillEllipse(g, biome === "snow" ? "#304e694a" : "#43221055", 5, 14, 15, 5);

            if (kind === "cactus") {
                const height = 14 + shade * 7;
                for (const [color, width, shift] of [["#234431", 8, 0], [dark ? "#52895d" : "#6f9d54", 3, -1]]) {
                    g.strokeStyle = color;
                    g.lineWidth = width;
                    g.beginPath();
                    g.moveTo(shift, 14);
                    g.lineTo(shift, -height);
                    g.moveTo(shift, 3);
                    g.quadraticCurveTo(-13 + shift, 3, -13 + shift, -8);
                    if (variant !== 0) {
                        g.moveTo(shift, -3);
                        g.quadraticCurveTo(12 + shift, -3, 12 + shift, -13 - variant);
                    }
                    g.stroke();
                }
            } else if (kind === "snowman") {
                g.strokeStyle = "#61483f";
                g.lineWidth = 2;
                g.beginPath();
                g.moveTo(-15, -8);
                g.lineTo(-5, 2);
                g.moveTo(6, 2);
                g.lineTo(15, -7);
                g.stroke();
                fillEllipse(g, "#bacfdd", 0, 9, 10);
                fillEllipse(g, "#eaf5fb", -1, 8, 8);
                fillEllipse(g, "#f2f9ff", 0, -2, 7);
                g.fillStyle = variant === 0 ? "#0e7490" : "#be3753";
                g.fillRect(-6, -8, 12, 4);
                g.fillRect(3, -7, 3, 9);
                fillEllipse(g, "#fffaf0", 0, -12, 5.7);
                g.fillStyle = "#25364b";
                g.fillRect(-6, -19, 12, 2);
                g.fillRect(-4, -23, 8, 5);
                for (const [dotX, dotY] of [[-2, -13], [2, -13], [0, -1], [0, 4], [0, 9]]) {
                    fillEllipse(g, "#26374b", dotX, dotY, 0.9);
                }
                g.fillStyle = "#ea722e";
                g.beginPath();
                g.moveTo(0, -12);
                g.lineTo(7, -10);
                g.lineTo(0, -9);
                g.fill();
            } else if (kind === "pine") {
                g.fillStyle = "#65524d";
                g.fillRect(-2, 8, 4, 10);
                for (let tier = 2; tier >= 0; tier--) {
                    const top = -23 + tier * 7;
                    const width = 8 + tier * 3;
                    g.fillStyle = dark ? "#24544f" : "#286457";
                    g.beginPath();
                    g.moveTo(0, top);
                    g.lineTo(width, top + 22);
                    g.quadraticCurveTo(0, top + 26, -width, top + 22);
                    g.fill();
                    g.fillStyle = tier === 0 ? "#f1faff" : "#cfe3ef";
                    g.beginPath();
                    g.moveTo(0, top);
                    g.lineTo(width * 0.74, top + 16);
                    g.quadraticCurveTo(2, top + 12, -width * 0.74, top + 17);
                    g.fill();
                }
            } else if (kind === "stone") {
                const snow = biome === "snow";
                g.fillStyle = snow ? "#60798a" : (dark ? "#95633c" : "#af794c");
                g.beginPath();
                g.moveTo(-15, 10);
                g.lineTo(-19, 2);
                g.lineTo(-8, -11);
                g.lineTo(7, -14);
                g.lineTo(17, -4);
                g.lineTo(14, 9);
                g.fill();
                g.fillStyle = snow ? "#d8edf6" : (dark ? "#c3915f" : "#e1b380");
                g.beginPath();
                g.moveTo(-19, 2);
                g.lineTo(-8, -11);
                g.lineTo(7, -14);
                g.lineTo(17, -4);
                g.lineTo(4, -2);
                g.lineTo(-6, -5);
                g.fill();
            } else {
                g.strokeStyle = biome === "snow" ? "#50677c" : (dark ? "#b29654" : "#806332");
                g.lineWidth = 2;
                for (let i = -2; i <= 2; i++) {
                    g.beginPath();
                    g.moveTo(0, 12);
                    g.quadraticCurveTo(i * 2, -6, i * 8, -10 + Math.abs(i * 3));
                    g.stroke();
                }
                if (biome === "snow") fillEllipse(g, "#e6f3fa", 0, 13, 11, 4);
            }
            g.restore();
        }

        function renderStaticBackgroundTo(g, dark) {
            const biome = mapPaths?.biome || "forest";
            const sand = biome === "desert";
            const snow = biome === "snow";
            const ground = sand
                ? (dark ? ["#775638", "#654431", "#4a342b"] : ["#f3d7a2", "#ddba81", "#c7965e"])
                : snow
                    ? (dark ? ["#527083", "#425b70", "#324957"] : ["#eef7fc", "#d7e8f3", "#adc9df"])
                    : (dark ? ["#122b22", "#17372a", "#0f241c"] : ["#c8dfb8", "#b7d4a5", "#a5c894"]);
            const grad = g.createLinearGradient(0, 0, LOGICAL_W, LOGICAL_H);
            ground.forEach((color, i) => grad.addColorStop(i / 2, color));
            g.fillStyle = grad;
            g.fillRect(0, 0, LOGICAL_W, LOGICAL_H);

            // Layered organic grass patches
            if (mapEnv) {
                mapEnv.patches.forEach((pa) => {
                    g.save();
                    g.translate(pa.x, pa.y);
                    g.rotate(pa.rot);
                    if (sand || snow) {
                        g.fillStyle = pa.tone > 0.5
                            ? (sand ? "#ffe2a126" : "#f7fdff3b")
                            : (sand ? "#75472820" : "#294f731c");
                    } else if (dark) {
                        g.fillStyle = pa.tone > 0.5 ? "rgba(32, 86, 61, 0.24)" : "rgba(10, 32, 24, 0.26)";
                    } else {
                        g.fillStyle = pa.tone > 0.5 ? "rgba(134, 179, 107, 0.28)" : "rgba(217, 237, 192, 0.30)";
                    }
                    g.beginPath();
                    g.ellipse(0, 0, pa.rx, pa.ry * (sand || snow ? 0.52 : 1), 0, 0, Math.PI * 2);
                    g.fill();
                    g.restore();
                });

                // Subtle topographic contours
                g.strokeStyle = sand ? "#ffe1a947" : snow ? "#f2faff55"
                    : (dark ? "rgba(110, 231, 183, 0.06)" : "rgba(63, 98, 45, 0.09)");
                g.lineWidth = 1.4;
                mapEnv.contours.forEach((ct) => {
                    g.save();
                    g.translate(ct.cx, ct.cy);
                    g.rotate(ct.rot);
                    if (sand || snow) {
                        for (let i = 0; i < 3; i++) {
                            const y = i * 8;
                            g.beginPath();
                            g.moveTo(-ct.rx, y);
                            g.bezierCurveTo(-ct.rx / 2, y - ct.ry * 0.65, ct.rx / 2, y + ct.ry * 0.2, ct.rx, y - 10);
                            g.stroke();
                        }
                        g.restore();
                        return;
                    }
                    g.beginPath();
                    g.ellipse(0, 0, ct.rx, ct.ry, 0, 0, Math.PI * 2);
                    g.stroke();
                    g.beginPath();
                    g.ellipse(0, 0, ct.rx * 0.68, ct.ry * 0.68, 0, 0, Math.PI * 2);
                    g.stroke();
                    g.restore();
                });

                // Optional decorative pond
                if (mapEnv.pond) {
                    const pd = mapEnv.pond;
                    g.save();
                    g.translate(pd.x, pd.y);
                    g.rotate(pd.rot);
                    g.fillStyle = snow ? "#e1f1f996" : (dark ? "rgba(30, 58, 46, 0.65)" : "rgba(148, 132, 102, 0.45)");
                    g.beginPath();
                    g.ellipse(0, 0, pd.rx + 5, pd.ry + 4, 0, 0, Math.PI * 2);
                    g.fill();
                    const wg = g.createRadialGradient(-pd.rx * 0.25, -pd.ry * 0.25, 4, 0, 0, pd.rx);
                    if (snow) {
                        wg.addColorStop(0, "#d9f5ff");
                        wg.addColorStop(1, dark ? "#73a2c0" : "#91bedb");
                    } else if (dark) {
                        wg.addColorStop(0, "#1d6f8a");
                        wg.addColorStop(1, "#0f3d52");
                    } else {
                        wg.addColorStop(0, "#67b9cf");
                        wg.addColorStop(1, "#2f7fa0");
                    }
                    g.fillStyle = wg;
                    g.beginPath();
                    g.ellipse(0, 0, pd.rx, pd.ry, 0, 0, Math.PI * 2);
                    g.fill();
                    g.strokeStyle = dark ? "rgba(125, 211, 252, 0.25)" : "rgba(255, 255, 255, 0.45)";
                    g.lineWidth = 1.2;
                    g.beginPath();
                    g.ellipse(-6, -3, pd.rx * 0.52, pd.ry * 0.42, 0, 0.3, 2.2);
                    g.stroke();
                    if (snow) {
                        g.strokeStyle = "#41698776";
                        g.beginPath();
                        g.moveTo(-pd.rx * 0.72, 5);
                        g.lineTo(-10, -4);
                        g.lineTo(3, 3);
                        g.lineTo(13, -1);
                        g.lineTo(pd.rx * 0.75, 6);
                        g.moveTo(3, 3);
                        g.lineTo(-2, 13);
                        g.moveTo(-10, -4);
                        g.lineTo(-6, -pd.ry * 0.72);
                        g.stroke();
                    }
                    (snow ? [] : [pd.lily1, pd.lily2]).forEach((ly) => {
                        g.fillStyle = dark ? "#166534" : "#3f7d32";
                        g.beginPath();
                        g.arc(ly.dx, ly.dy, ly.r, 0.3, Math.PI * 2 - 0.3);
                        g.lineTo(ly.dx, ly.dy);
                        g.closePath();
                        g.fill();
                    });
                    g.restore();
                }

                // Fine grass tufts
                g.strokeStyle = sand ? "#60371f4a" : snow ? "#e8f6ff7a"
                    : (dark ? "rgba(74, 222, 128, 0.14)" : "rgba(54, 102, 42, 0.24)");
                g.lineWidth = 1.1;
                mapEnv.tufts.forEach((tf) => {
                    g.beginPath();
                    if (sand || snow) {
                        g.moveTo(tf.x - tf.s, tf.y + 1);
                        g.lineTo(tf.x, tf.y - 2);
                        g.lineTo(tf.x + tf.s, tf.y);
                        if (sand) g.lineTo(tf.x + tf.s * 1.4, tf.y + 3);
                        g.stroke();
                        return;
                    }
                    g.moveTo(tf.x, tf.y);
                    g.lineTo(tf.x - tf.s * 0.5, tf.y - tf.s);
                    g.moveTo(tf.x, tf.y);
                    g.lineTo(tf.x + tf.s * 0.45, tf.y - tf.s * 0.9);
                    g.stroke();
                });
            }

            // 2. Multi-pass stone/dirt road across ALL lanes (seamless junction at merge_point)
            if (mapPaths) {
                const pw = Number(run?.map_data?.path_width || 50);
                const mergePt = mapPaths.mergePoint;
                const traceLane = ({helper}, stop) => {
                    g.moveTo(helper.pts[0].x, helper.pts[0].y);
                    for (const seg of helper.segs) {
                        if (seg.end >= stop) break;
                        g.lineTo(seg.bx, seg.by);
                    }
                    const end = helper.posAtDist(stop);
                    g.lineTo(end.x, end.y);
                };
                const strokeAllLanes = (color, width, offsetY = 0) => {
                    g.save();
                    if (offsetY) g.translate(0, offsetY);
                    g.lineCap = "round";
                    g.lineJoin = "round";
                    g.strokeStyle = color;
                    g.lineWidth = width;
                    g.beginPath();
                    mapPaths.lanes.forEach((lane, i) => {
                        traceLane(lane, i > 0 && mergePt ? lane.mergeDist : lane.roadEnd);
                    });
                    g.stroke();
                    g.restore();
                };

                const road = sand
                    ? (dark ? ["#b08252", "#97613b", "#a26a45", "#db9d6655"]
                        : ["#f5d9a4", "#dbaf76", "#bc8752", "#f6c88870"])
                    : snow
                        ? (dark ? ["#b1cada", "#819eb7", "#647e96", "#b0c5d94b"]
                            : ["#f8fdff", "#d3e6f1", "#9eb8cc", "#e4f2fb89"])
                        : (dark ? ["#2a3529", "#4b463d", "#6e614e", "#ad987947"]
                            : ["#8b7b5d", "#a89879", "#c7b28f", "#f1e5cc73"]);
                const chevronColor = sand ? (dark ? "#ffdb9b9e" : "#6d371ca8")
                    : snow ? (dark ? "#eefaffad" : "#324e6d9c")
                        : (dark ? "#fef3c994" : "#5c44268c");
                strokeAllLanes(dark ? "rgba(0, 0, 0, 0.36)" : "rgba(38, 48, 28, 0.24)", pw + 12, 4);
                [pw + 12, pw + 5, pw - 2, pw * 0.52].forEach((width, i) => strokeAllLanes(road[i], width));

                // Merge point tactical stone junction medallion
                if (mapPaths.isDual && mergePt) {
                    g.save();
                    g.fillStyle = sand || snow ? road[2] : (dark ? "#5b5142" : "#b8a381");
                    g.strokeStyle = dark ? "#94a3b8" : "#6b5b43";
                    g.lineWidth = 2.4;
                    g.beginPath();
                    g.arc(mergePt.x, mergePt.y, pw * 0.46, 0, Math.PI * 2);
                    g.fill();
                    g.stroke();
                    g.strokeStyle = dark ? "rgba(254, 243, 199, 0.42)" : "rgba(92, 68, 38, 0.42)";
                    g.lineWidth = 1.6;
                    g.setLineDash([4, 4]);
                    g.beginPath();
                    g.arc(mergePt.x, mergePt.y, pw * 0.31, 0, Math.PI * 2);
                    g.stroke();
                    g.setLineDash([]);
                    const lane = mapPaths.lanes[0];
                    g.translate(mergePt.x, mergePt.y);
                    g.rotate(lane.helper.posAtDist(lane.mergeDist + 1).angle);
                    g.strokeStyle = chevronColor;
                    g.lineWidth = 2.4;
                    g.beginPath();
                    g.moveTo(-5, -6);
                    g.lineTo(6, 0);
                    g.lineTo(-5, 6);
                    g.stroke();
                    g.restore();
                }

                // Deterministic cobbles & pebbles
                if (mapEnv) {
                    mapEnv.pebbles.forEach((pb) => {
                        g.save();
                        g.translate(pb.x, pb.y);
                        g.rotate(pb.rot);
                        g.fillStyle = sand || snow ? (pb.shade > 0.5 ? road[3] : chevronColor) : dark
                            ? (pb.shade > 0.5 ? "rgba(148, 134, 114, 0.34)" : "rgba(66, 56, 44, 0.38)")
                            : (pb.shade > 0.5 ? "rgba(161, 140, 108, 0.35)" : "rgba(255, 248, 232, 0.42)");
                        g.beginPath();
                        g.ellipse(0, 0, pb.rx, pb.ry, 0, 0, Math.PI * 2);
                        g.fill();
                        g.restore();
                    });
                }

                // Draw the trunk once and leave space around the junction and adjacent bends.
                g.strokeStyle = chevronColor;
                g.lineWidth = 2.2;
                g.lineCap = "round";
                g.lineJoin = "round";
                for (const {x, y, angle} of buildRoadChevrons(mapPaths)) {
                    g.save();
                    g.translate(x, y);
                    g.rotate(angle);
                    g.beginPath();
                    g.moveTo(-6, -6);
                    g.lineTo(5, 0);
                    g.lineTo(-6, 6);
                    g.stroke();
                    g.restore();
                }
            }

            // 3. Environmental props (trees, bushes, stones, crates)
            if (mapEnv) {
                mapEnv.props.forEach((pr) => {
                    if (biome !== "forest") {
                        drawBiomeProp(g, pr, biome, dark);
                    } else if (pr.kind === "tree") {
                        // Ground shadow
                        g.fillStyle = dark ? "rgba(0, 0, 0, 0.32)" : "rgba(30, 50, 20, 0.2)";
                        g.beginPath();
                        g.ellipse(pr.x + 4, pr.y + 6, pr.r * 0.98, pr.r * 0.62, 0, 0, Math.PI * 2);
                        g.fill();
                        // Layered pine/cypress canopy
                        const baseC = pr.variant === 0
                            ? (dark ? "#134e3a" : "#2f6f3e")
                            : (dark ? "#164e36" : "#3a7a3a");
                        const midC = pr.variant === 0
                            ? (dark ? "#1e6b4f" : "#438a4b")
                            : (dark ? "#226e4a" : "#4e964b");
                        const topC = dark ? "#34d399" : "#86efac";
                        g.fillStyle = baseC;
                        g.beginPath();
                        g.arc(pr.x, pr.y, pr.r, 0, Math.PI * 2);
                        g.fill();
                        g.fillStyle = midC;
                        g.beginPath();
                        g.arc(pr.x - pr.r * 0.14, pr.y - pr.r * 0.16, pr.r * 0.72, 0, Math.PI * 2);
                        g.fill();
                        g.fillStyle = dark ? "rgba(52, 211, 153, 0.22)" : "rgba(187, 247, 208, 0.38)";
                        g.beginPath();
                        g.arc(pr.x - pr.r * 0.28, pr.y - pr.r * 0.32, pr.r * 0.36, 0, Math.PI * 2);
                        g.fill();
                        g.strokeStyle = topC;
                        g.globalAlpha = dark ? 0.18 : 0.25;
                        g.lineWidth = 1;
                        g.beginPath();
                        g.arc(pr.x, pr.y, pr.r * 0.85, Math.PI * 1.1, Math.PI * 1.85);
                        g.stroke();
                        g.globalAlpha = 1;
                    } else if (pr.kind === "bush") {
                        g.fillStyle = dark ? "rgba(0, 0, 0, 0.22)" : "rgba(30, 50, 20, 0.14)";
                        g.beginPath();
                        g.ellipse(pr.x + 2, pr.y + 3, pr.r, pr.r * 0.65, 0, 0, Math.PI * 2);
                        g.fill();
                        g.fillStyle = dark ? "#1f5e3f" : "#4b8c47";
                        g.beginPath();
                        g.arc(pr.x, pr.y, pr.r * 0.88, 0, Math.PI * 2);
                        g.fill();
                        g.fillStyle = dark ? "#2d7d54" : "#65a957";
                        g.beginPath();
                        g.arc(pr.x - pr.r * 0.25, pr.y - pr.r * 0.2, pr.r * 0.56, 0, Math.PI * 2);
                        g.fill();
                        // Tiny flowers
                        g.fillStyle = pr.flowerColor;
                        g.beginPath();
                        g.arc(pr.x + pr.r * 0.3, pr.y - pr.r * 0.1, 1.5, 0, Math.PI * 2);
                        g.arc(pr.x - pr.r * 0.2, pr.y + pr.r * 0.28, 1.3, 0, Math.PI * 2);
                        g.fill();
                    } else if (pr.kind === "stone") {
                        g.fillStyle = dark ? "rgba(0, 0, 0, 0.26)" : "rgba(30, 41, 59, 0.16)";
                        g.beginPath();
                        g.ellipse(pr.x + 2, pr.y + 3, pr.r * 0.96, pr.r * 0.68, pr.rot, 0, Math.PI * 2);
                        g.fill();
                        g.fillStyle = dark ? "#64748b" : "#94a3b8";
                        g.beginPath();
                        g.ellipse(pr.x, pr.y, pr.r * 0.9, pr.r * 0.64, pr.rot, 0, Math.PI * 2);
                        g.fill();
                        g.fillStyle = dark ? "rgba(203, 213, 225, 0.24)" : "rgba(241, 245, 249, 0.42)";
                        g.beginPath();
                        g.ellipse(pr.x - pr.r * 0.22, pr.y - pr.r * 0.16, pr.r * 0.45, pr.r * 0.26, pr.rot, 0, Math.PI * 2);
                        g.fill();
                        // Moss spot
                        g.fillStyle = dark ? "rgba(52, 211, 153, 0.32)" : "rgba(74, 150, 65, 0.45)";
                        g.beginPath();
                        g.arc(pr.x + pr.r * 0.32, pr.y + pr.r * 0.12, pr.r * 0.26, 0, Math.PI * 2);
                        g.fill();
                    } else if (pr.kind === "crate") {
                        g.save();
                        g.translate(pr.x, pr.y);
                        g.rotate(pr.rot);
                        g.fillStyle = "rgba(0, 0, 0, 0.25)";
                        g.fillRect(-7, -5, 16, 15);
                        g.fillStyle = dark ? "#7c4a24" : "#a1622a";
                        g.strokeStyle = dark ? "#45240e" : "#5c3412";
                        g.lineWidth = 1.6;
                        g.fillRect(-8, -7, 15, 14);
                        g.strokeRect(-8, -7, 15, 14);
                        g.beginPath();
                        g.moveTo(-8, -7);
                        g.lineTo(7, 7);
                        g.moveTo(7, -7);
                        g.lineTo(-8, 7);
                        g.stroke();
                        g.restore();
                    }
                });
            }

            // 4. Characterful MASUK portal gate(s) & shared MARKAS fortress
            if (mapPaths) {
                const {base, lanes} = mapPaths;
                lanes.forEach((lane) => {
                    const {gate} = lane;
                    drawEntrance(g, gate);
                    const entrance = lane.label.replace(/^Jalur\s*/i, "").toLocaleUpperCase("id-ID");
                    const label = entrance ? "MASUK " + entrance : "MASUK";
                    drawMapBadge(g, gate.badge, label, "#182132", "#ffe0c5");
                });

                // MARKAS: miniature stone fortress watchtower
                g.save();
                g.translate(base.x, base.y);
                fillEllipse(g, "rgba(0, 0, 0, 0.32)", 0, 22, 25, 8);
                // Lay the threshold on the trunk-facing side of the upright fortress.
                const {x: baseX, y: baseY} = base.edge;
                g.fillStyle = dark ? "#64748b" : "#94a3b8";
                if (baseX) {
                    g.fillRect(baseX > 0 ? 17 : -30, -9, 13, 18);
                } else {
                    g.fillRect(-13, baseY > 0 ? 19 : -36, 26, baseY > 0 ? 12 : 26);
                }
                // Fortress walls
                g.fillStyle = dark ? "#475569" : "#64748b";
                g.strokeStyle = dark ? "#cbd5e1" : "#334155";
                g.lineWidth = 2;
                g.beginPath();
                g.roundRect(-22, -14, 44, 38, 4);
                g.fill();
                g.stroke();
                // Battlements
                [-20, -8, 4, 14].forEach((bx) => {
                    g.fillStyle = dark ? "#64748b" : "#94a3b8";
                    g.fillRect(bx, -20, 8, 8);
                    g.strokeRect(bx, -20, 8, 8);
                });
                // Pitched roof turret
                g.fillStyle = "#047857";
                g.strokeStyle = "#6ee7b7";
                g.lineWidth = 1.6;
                g.beginPath();
                g.moveTo(-16, -20);
                g.lineTo(0, -35);
                g.lineTo(16, -20);
                g.closePath();
                g.fill();
                g.stroke();
                // Wooden gate
                g.fillStyle = "#451a03";
                g.strokeStyle = "#b45309";
                g.lineWidth = 1.6;
                g.beginPath();
                if (baseX) {
                    g.roundRect(baseX > 0 ? 13 : -23, -10, 10, 20, [4, 4, 1, 1]);
                } else if (baseY > 0) {
                    g.roundRect(-8, 4, 16, 20, [8, 8, 0, 0]);
                } else {
                    g.roundRect(-8, -19, 16, 17, [1, 1, 5, 5]);
                }
                g.fill();
                g.stroke();
                g.fillStyle = "#10b981";
                g.fillRect(1, -34, 13, 7);
                g.fillStyle = "#e2e8f0";
                g.fillRect(0, -34, 2, 12);
                g.restore();
                drawMapBadge(g, base.badge, "MARKAS", "#064e3b", "#c6f8e1");
            }

            // 5. Soft edge vignette for focus
            const vig = g.createRadialGradient(
                LOGICAL_W / 2, LOGICAL_H / 2, LOGICAL_W * 0.34,
                LOGICAL_W / 2, LOGICAL_H / 2, LOGICAL_W * 0.64,
            );
            vig.addColorStop(0, "rgba(0, 0, 0, 0)");
            vig.addColorStop(1, dark ? "rgba(0, 0, 0, 0.36)" : "rgba(25, 42, 18, 0.18)");
            g.fillStyle = vig;
            g.fillRect(0, 0, LOGICAL_W, LOGICAL_H);
        }

        function ensureStaticBgCache() {
            const dark = isDarkTheme();
            const dpr = Math.min(2, window.devicePixelRatio || 1);
            const key = JSON.stringify([
                run?.map_data?.map_seed ?? run?.map_seed, dark, mapPaths?.biome, mapPaths?.direction, dpr,
            ]);
            if (bgCacheCanvas && bgCacheKey === key) return bgCacheCanvas;

            invalidateBgCache();
            const off = document.createElement("canvas");
            off.width = Math.round(LOGICAL_W * dpr);
            off.height = Math.round(LOGICAL_H * dpr);
            const g = off.getContext("2d");
            g.setTransform(dpr, 0, 0, dpr, 0, 0);
            renderStaticBackgroundTo(g, dark);
            bgCacheCanvas = off;
            bgCacheKey = key;
            return off;
        }

        function drawTerrainAndPath() {
            const bg = ensureStaticBgCache();
            ctx.drawImage(bg, 0, 0, LOGICAL_W, LOGICAL_H);

            if (!mapPaths) return;
            const pulse = reducedMotion.matches ? 0.5 : (0.5 + 0.5 * Math.sin(animClock * 3.2));
            ctx.save();
            ctx.globalAlpha = 0.18 + pulse * 0.18;
            mapPaths.lanes.forEach(({gate}) => {
                fillEllipse(ctx, "#f87171", gate.x, gate.y, 13 + pulse * 3);
            });
            ctx.restore();

            const w3 = run.wave_specs?.[2];
            if (Number(run.current_wave) === 3 && w3?.has_boss && (phase === "prep" || phase === "wave")) {
                const showBossHint = phase === "prep" || bossSpawnedAtMs === null ||
                    (waveElapsedMs - bossSpawnedAtMs <= 3000 && mobs.some((m) => m.type === "boss" && !m.dead && !m.leaked));
                if (showBossHint) {
                    const lane = mapPaths.getLane(w3.boss_lane_index, w3.boss_path_id);
                    drawMapBadge(ctx, lane.gate.bossBadge, DIRECTIONS[mapPaths.direction].boss, "#7f1d1d", "#fef08a", "#facc15");
                }
            }

            // Very subtle atmospheric motes (disabled on reduced motion)
            if (!reducedMotion.matches && mapEnv) {
                const dark = isDarkTheme();
                ctx.fillStyle = dark ? "#fef08a" : "#ffffff";
                mapEnv.motes.forEach((mt) => {
                    const mx = mt.x + Math.sin(animClock * mt.speed + mt.phase) * mt.driftX;
                    const my = mt.y + Math.cos(animClock * mt.speed * 0.8 + mt.phase) * mt.driftY;
                    const a = 0.12 + 0.18 * (0.5 + 0.5 * Math.sin(animClock * 1.9 + mt.phase));
                    ctx.globalAlpha = a;
                    ctx.beginPath();
                    ctx.arc(mx, my, mt.r, 0, Math.PI * 2);
                    ctx.fill();
                });
                ctx.globalAlpha = 1;
            }
        }

        function drawRallyFlag(x, y, color = "#38bdf8", isPreview = false) {
            ctx.save();
            ctx.translate(x, y);
            ctx.globalAlpha = isPreview ? 0.85 : 1;
            ctx.strokeStyle = isPreview ? "#e0f2fe" : "#fef08a";
            ctx.lineWidth = 2;
            ctx.beginPath();
            ctx.moveTo(0, 4);
            ctx.lineTo(0, -14);
            ctx.stroke();
            ctx.fillStyle = color;
            ctx.beginPath();
            ctx.moveTo(0, -14);
            ctx.lineTo(12, -10);
            ctx.lineTo(0, -5);
            ctx.closePath();
            ctx.fill();
            ctx.fillStyle = isPreview ? "#bae6fd" : "#fde047";
            ctx.beginPath();
            ctx.arc(0, 4, 3, 0, Math.PI * 2);
            ctx.fill();
            ctx.restore();
        }

        function drawRangePreview() {
            if (!run || !selectedSlotId) return;
            const slot = getSlotById(selectedSlotId);
            if (!slot) return;
            const placed = run.placements?.[slot.slot_id];
            const targetInfo = placed || previewUnit || (rallyPickMode === "pre_place" ? {unit_type: "army", tier: selectedBuyTier.army || 1} : null);
            if (!targetInfo) return;
            const spec = getUnitSpec(run.unit_specs, targetInfo.unit_type, targetInfo.tier);
            if (!spec) return;
            const color = UNIT_COLORS[targetInfo.unit_type]?.main || "#38bdf8";

            ctx.save();
            if (targetInfo.unit_type === "army") {
                const cmdRange = getArmyCommandRange();
                const rallyR = Number(spec.rally_radius || 44);
                const rallyPt = placed
                    ? getArmyRallyForPlacement(slot, placed)
                    : (draftArmyRally && draftArmyRally.slotId === slot.slot_id
                        ? {rallyX: draftArmyRally.rally_x, rallyY: draftArmyRally.rally_y}
                        : getArmyRallyForPlacement(slot, null));

                // Highlight valid clickable road segments clipped inside command range when picking
                if (rallyPickMode && mapPaths) {
                    ctx.save();
                    ctx.beginPath();
                    ctx.arc(slot.x, slot.y, cmdRange, 0, Math.PI * 2);
                    ctx.clip();
                    ctx.lineCap = "round";
                    ctx.lineJoin = "round";
                    ctx.strokeStyle = "rgba(56, 189, 248, 0.34)";
                    ctx.lineWidth = Number(run.map_data?.path_width || 50) - 4;
                    mapPaths.lanes.forEach((lane) => {
                        const pts = lane.helper.pts;
                        ctx.beginPath();
                        ctx.moveTo(pts[0].x, pts[0].y);
                        for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i].x, pts[i].y);
                        ctx.stroke();
                    });
                    ctx.restore();
                }

                // Outer Army command range circle (150px)
                ctx.strokeStyle = rallyPickMode ? "rgba(125, 211, 252, 0.9)" : "rgba(56, 189, 248, 0.45)";
                ctx.fillStyle = rallyPickMode ? "rgba(56, 189, 248, 0.08)" : "rgba(56, 189, 248, 0.04)";
                ctx.lineWidth = rallyPickMode ? 2.2 : 1.5;
                ctx.setLineDash([8, 6]);
                ctx.beginPath();
                ctx.arc(slot.x, slot.y, cmdRange, 0, Math.PI * 2);
                ctx.fill();
                ctx.stroke();

                // Active rally zone circle + tether
                ctx.strokeStyle = color;
                ctx.fillStyle = "rgba(56, 189, 248, 0.16)";
                ctx.lineWidth = 2;
                ctx.setLineDash([6, 5]);
                ctx.beginPath();
                ctx.arc(rallyPt.rallyX, rallyPt.rallyY, rallyR, 0, Math.PI * 2);
                ctx.fill();
                ctx.stroke();
                ctx.setLineDash([4, 4]);
                ctx.beginPath();
                ctx.moveTo(slot.x, slot.y);
                ctx.lineTo(rallyPt.rallyX, rallyPt.rallyY);
                ctx.stroke();
                ctx.setLineDash([]);
                drawRallyFlag(rallyPt.rallyX, rallyPt.rallyY, "#38bdf8", !placed);

                // Hover candidate indicator in rally pick mode
                if (rallyPickMode && rallyHoverCandidate) {
                    if (rallyHoverCandidate.valid) {
                        ctx.strokeStyle = "#fde047";
                        ctx.lineWidth = 2;
                        ctx.setLineDash([4, 3]);
                        ctx.beginPath();
                        ctx.arc(rallyHoverCandidate.rally_x, rallyHoverCandidate.rally_y, rallyR * 0.85, 0, Math.PI * 2);
                        ctx.stroke();
                        ctx.setLineDash([]);
                        drawRallyFlag(rallyHoverCandidate.rally_x, rallyHoverCandidate.rally_y, "#fde047", true);
                    } else {
                        ctx.strokeStyle = "rgba(248, 113, 113, 0.85)";
                        ctx.lineWidth = 2;
                        ctx.beginPath();
                        ctx.arc(rallyHoverCandidate.x, rallyHoverCandidate.y, 10, 0, Math.PI * 2);
                        ctx.stroke();
                    }
                }
            } else {
                const r = Number(spec.range || 150);
                ctx.strokeStyle = color;
                ctx.fillStyle = targetInfo.unit_type === "mage"
                    ? "rgba(167, 139, 250, 0.14)"
                    : targetInfo.unit_type === "cannon"
                        ? "rgba(245, 158, 11, 0.14)"
                        : "rgba(16, 185, 129, 0.14)";
                ctx.lineWidth = 2;
                ctx.setLineDash([7, 6]);
                ctx.beginPath();
                ctx.arc(slot.x, slot.y, r, 0, Math.PI * 2);
                ctx.fill();
                ctx.stroke();
            }
            ctx.restore();
        }

        function drawTowerSprite(slot, placed) {
            const pal = UNIT_COLORS[placed.unit_type] || UNIT_COLORS.archer;
            const r = Number(run?.map_data?.slot_radius || 24);

            // Base pedestal
            ctx.fillStyle = pal.dark;
            ctx.strokeStyle = pal.main;
            ctx.lineWidth = 3;
            ctx.beginPath();
            ctx.arc(slot.x, slot.y, r - 2, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();

            if (placed.unit_type === "archer") {
                ctx.strokeStyle = pal.accent;
                ctx.lineWidth = 2.6;
                ctx.beginPath();
                ctx.arc(slot.x, slot.y, 9, -Math.PI * 0.65, Math.PI * 0.65);
                ctx.stroke();
                ctx.beginPath();
                ctx.moveTo(slot.x - 10, slot.y);
                ctx.lineTo(slot.x + 11, slot.y);
                ctx.stroke();
            } else if (placed.unit_type === "mage") {
                ctx.fillStyle = pal.accent;
                ctx.beginPath();
                ctx.moveTo(slot.x, slot.y - 12);
                ctx.lineTo(slot.x + 9, slot.y);
                ctx.lineTo(slot.x, slot.y + 12);
                ctx.lineTo(slot.x - 9, slot.y);
                ctx.closePath();
                ctx.fill();
            } else if (placed.unit_type === "cannon") {
                ctx.fillStyle = "#1e293b";
                ctx.fillRect(slot.x - 5, slot.y - 13, 10, 16);
                ctx.fillStyle = pal.main;
                ctx.beginPath();
                ctx.arc(slot.x, slot.y + 3, 9, 0, Math.PI * 2);
                ctx.fill();
            } else if (placed.unit_type === "army") {
                // Shield / barracks emblem + dashed line to rally point
                ctx.fillStyle = pal.accent;
                ctx.beginPath();
                ctx.moveTo(slot.x, slot.y - 10);
                ctx.lineTo(slot.x + 9, slot.y - 5);
                ctx.lineTo(slot.x + 7, slot.y + 7);
                ctx.lineTo(slot.x, slot.y + 12);
                ctx.lineTo(slot.x - 7, slot.y + 7);
                ctx.lineTo(slot.x - 9, slot.y - 5);
                ctx.closePath();
                ctx.fill();
            }

            // Tier pips
            const tier = Number(placed.tier || 1);
            if (tier > 1) {
                const startX = slot.x - ((tier - 1) * 7) / 2;
                for (let i = 0; i < tier; i++) {
                    ctx.fillStyle = "#fde047";
                    ctx.beginPath();
                    ctx.arc(startX + i * 7, slot.y + r - 3, 2.8, 0, Math.PI * 2);
                    ctx.fill();
                }
            }
        }

        function drawSlots() {
            if (!run || !run.map_data || !Array.isArray(run.map_data.slots)) return;
            const r = Number(run.map_data.slot_radius || 24);
            const placements = run.placements || {};
            run.map_data.slots.forEach((slot) => {
                const placed = placements[slot.slot_id];
                const isSelected = slot.slot_id === selectedSlotId;
                const isHovered = slot.slot_id === hoveredSlotId;

                if (placed?.unit_type === "army") {
                    const rally = getArmyRallyForPlacement(slot, placed);
                    ctx.save();
                    ctx.strokeStyle = "rgba(56, 189, 248, 0.48)";
                    ctx.lineWidth = 1.6;
                    ctx.setLineDash([4, 4]);
                    ctx.beginPath();
                    ctx.moveTo(slot.x, slot.y);
                    ctx.lineTo(rally.rallyX, rally.rallyY);
                    ctx.stroke();
                    ctx.restore();
                    drawRallyFlag(rally.rallyX, rally.rallyY, "#38bdf8", false);
                }

                if (isSelected) {
                    ctx.strokeStyle = "#fde047";
                    ctx.lineWidth = 3.5;
                    ctx.beginPath();
                    ctx.arc(slot.x, slot.y, r + 5, 0, Math.PI * 2);
                    ctx.stroke();
                } else if (isHovered) {
                    ctx.strokeStyle = "rgba(255, 255, 255, 0.5)";
                    ctx.lineWidth = 2;
                    ctx.beginPath();
                    ctx.arc(slot.x, slot.y, r + 3, 0, Math.PI * 2);
                    ctx.stroke();
                }

                if (placed) {
                    drawTowerSprite(slot, placed);
                } else {
                    const dark = isDarkTheme();
                    // Stone/wood tactical pad foundation
                    ctx.fillStyle = "rgba(0, 0, 0, 0.28)";
                    ctx.beginPath();
                    ctx.ellipse(slot.x + 1, slot.y + 4, r + 1, r - 2, 0, 0, Math.PI * 2);
                    ctx.fill();

                    ctx.fillStyle = isSelected
                        ? (dark ? "rgba(15, 118, 110, 0.72)" : "rgba(13, 148, 136, 0.6)")
                        : (dark ? "#334155" : "#8b7b65");
                    ctx.strokeStyle = isSelected ? "#fde047" : (dark ? "#94a3b8" : "#473b2c");
                    ctx.lineWidth = isSelected ? 3 : 2.2;
                    ctx.beginPath();
                    ctx.arc(slot.x, slot.y, r, 0, Math.PI * 2);
                    ctx.fill();
                    ctx.stroke();

                    // Recessed inner ring
                    ctx.strokeStyle = isSelected ? "rgba(253, 224, 71, 0.65)" : "rgba(255, 255, 255, 0.24)";
                    ctx.lineWidth = 1.4;
                    ctx.setLineDash([4, 4]);
                    ctx.beginPath();
                    ctx.arc(slot.x, slot.y, r - 5, 0, Math.PI * 2);
                    ctx.stroke();
                    ctx.setLineDash([]);

                    ctx.strokeStyle = isSelected ? "#fef08a" : "#f8fafc";
                    ctx.lineWidth = 2.8;
                    ctx.lineCap = "round";
                    ctx.beginPath();
                    ctx.moveTo(slot.x - 7, slot.y);
                    ctx.lineTo(slot.x + 7, slot.y);
                    ctx.moveTo(slot.x, slot.y - 7);
                    ctx.lineTo(slot.x, slot.y + 7);
                    ctx.stroke();
                }
            });
        }

        function drawSoldiers() {
            soldiersBySlot.forEach((list) => {
                list.forEach((s) => {
                    if (!s.alive) {
                        // Respawn ring indicator
                        const prog = 1 - clamp(s.respawnRemainingMs / Math.max(1, s.respawnMs), 0, 1);
                        ctx.strokeStyle = "rgba(56, 189, 248, 0.45)";
                        ctx.lineWidth = 2;
                        ctx.beginPath();
                        ctx.arc(s.homeX, s.homeY, 6, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * prog);
                        ctx.stroke();
                        return;
                    }
                    ctx.fillStyle = "#0284c7";
                    ctx.strokeStyle = "#e0f2fe";
                    ctx.lineWidth = 2;
                    ctx.beginPath();
                    ctx.arc(s.x, s.y, 7, 0, Math.PI * 2);
                    ctx.fill();
                    ctx.stroke();

                    // Sword slash swing animation when attacking
                    if (s.slashTimer > 0) {
                        const prog = 1 - clamp(s.slashTimer / 0.22, 0, 1);
                        const dir = s.slashDir || 1;
                        const arcStart = s.slashAngle - 0.85 * dir;
                        const arcEnd = arcStart + 1.7 * dir * (0.25 + 0.75 * prog);
                        ctx.save();
                        ctx.globalAlpha = 1 - prog * 0.75;
                        ctx.strokeStyle = "#f0f9ff";
                        ctx.lineWidth = 3.2;
                        ctx.lineCap = "round";
                        ctx.beginPath();
                        ctx.arc(s.x, s.y, 15, Math.min(arcStart, arcEnd), Math.max(arcStart, arcEnd));
                        ctx.stroke();
                        ctx.strokeStyle = "#38bdf8";
                        ctx.lineWidth = 1.6;
                        ctx.beginPath();
                        ctx.arc(s.x, s.y, 12.5, Math.min(arcStart, arcEnd), Math.max(arcStart, arcEnd));
                        ctx.stroke();
                        ctx.restore();
                    }

                    // Mini HP bar per soldier
                    const bw = 16;
                    const pct = clamp(s.hp / Math.max(1, s.maxHp), 0, 1);
                    ctx.fillStyle = "rgba(15, 23, 42, 0.8)";
                    ctx.fillRect(s.x - bw / 2, s.y - 13, bw, 3.2);
                    ctx.fillStyle = pct > 0.45 ? "#38bdf8" : "#f87171";
                    ctx.fillRect(s.x - bw / 2, s.y - 13, bw * pct, 3.2);
                });
            });
        }

        function drawMobs() {
            let bossMob = null;
            for (const m of mobs) {
                if (m.type === "boss") bossMob = m;
                const style = MOB_STYLE[m.type] || MOB_STYLE.standard;
                ctx.save();
                ctx.translate(m.x, m.y);
                ctx.fillStyle = m.hitFlash > 0 ? "#ffffff" : style.color;
                ctx.strokeStyle = m.slowRemainingMs > 0 ? "#38bdf8" : style.rim;
                ctx.lineWidth = m.armor > 0 ? 3.2 : 2;

                if (m.type === "runner") {
                    ctx.rotate(m.angle);
                    ctx.beginPath();
                    ctx.moveTo(m.radius + 3, 0);
                    ctx.lineTo(-m.radius, -m.radius * 0.8);
                    ctx.lineTo(-m.radius * 0.5, 0);
                    ctx.lineTo(-m.radius, m.radius * 0.8);
                    ctx.closePath();
                    ctx.fill();
                    ctx.stroke();
                } else if (m.type === "heavy" || m.type === "armored") {
                    ctx.beginPath();
                    ctx.roundRect(-m.radius, -m.radius, m.radius * 2, m.radius * 2, 4);
                    ctx.fill();
                    ctx.stroke();
                } else {
                    ctx.beginPath();
                    ctx.arc(0, 0, m.radius, 0, Math.PI * 2);
                    ctx.fill();
                    ctx.stroke();
                }
                if (m.type === "boss") {
                    ctx.fillStyle = "#fde047";
                    ctx.beginPath();
                    ctx.moveTo(-10, -m.radius + 2);
                    ctx.lineTo(-6, -m.radius - 9);
                    ctx.lineTo(0, -m.radius - 2);
                    ctx.lineTo(6, -m.radius - 9);
                    ctx.lineTo(10, -m.radius + 2);
                    ctx.closePath();
                    ctx.fill();
                }
                ctx.restore();

                // Slow halo
                if (m.slowRemainingMs > 0) {
                    ctx.strokeStyle = "rgba(103, 232, 249, 0.72)";
                    ctx.lineWidth = 1.6;
                    ctx.beginPath();
                    ctx.arc(m.x, m.y, m.radius + 4, 0, Math.PI * 2);
                    ctx.stroke();
                }

                // HP bar (always for boss, or when damaged)
                if (m.hp < m.maxHp || m.type === "boss") {
                    const bw = m.type === "boss" ? 54 : Math.max(20, m.radius * 2.1);
                    const pct = clamp(m.hp / Math.max(1, m.maxHp), 0, 1);
                    ctx.fillStyle = "rgba(15, 23, 42, 0.85)";
                    ctx.fillRect(m.x - bw / 2, m.y - m.radius - 10, bw, 4.5);
                    ctx.fillStyle = m.type === "boss" ? "#f87171" : pct > 0.5 ? "#34d399" : "#fbbf24";
                    ctx.fillRect(m.x - bw / 2, m.y - m.radius - 10, bw * pct, 4.5);
                }
            }

            // Boss banner bar at top center of canvas
            if (bossMob) {
                const barW = 280;
                const barX = (LOGICAL_W - barW) / 2;
                const barY = 14;
                const pct = clamp(bossMob.hp / Math.max(1, bossMob.maxHp), 0, 1);
                ctx.fillStyle = "rgba(15, 23, 42, 0.86)";
                ctx.strokeStyle = "#f87171";
                ctx.lineWidth = 1.8;
                ctx.beginPath();
                ctx.roundRect(barX - 8, barY - 4, barW + 16, 28, 8);
                ctx.fill();
                ctx.stroke();
                ctx.fillStyle = "#334155";
                ctx.fillRect(barX, barY + 12, barW, 8);
                ctx.fillStyle = "#ef4444";
                ctx.fillRect(barX, barY + 12, barW * pct, 8);
                ctx.fillStyle = "#fecaca";
                ctx.font = "800 11px system-ui, sans-serif";
                ctx.textAlign = "center";
                ctx.fillText(`BOSS ${bossMob.name} · ${Math.max(0, Math.round(bossMob.hp))}/${bossMob.maxHp} HP (Zirah ${bossMob.armor})`, LOGICAL_W / 2, barY + 9);
            }
        }

        function drawEffects() {
            // Shockwaves (cannon AoE & rally ping)
            shockwaves.forEach((sw) => {
                const a = clamp(sw.life / sw.maxLife, 0, 1);
                const baseCol = sw.color || "rgba(251, 146, 60,";
                ctx.save();
                ctx.strokeStyle = `${baseCol} ${a.toFixed(2)})`;
                ctx.fillStyle = `${baseCol} ${(a * 0.22).toFixed(2)})`;
                ctx.lineWidth = 3;
                ctx.beginPath();
                ctx.arc(sw.x, sw.y, sw.r, 0, Math.PI * 2);
                ctx.fill();
                ctx.stroke();
                ctx.restore();
            });

            // Projectiles
            projectiles.forEach((pr) => {
                if (pr.type === "archer") {
                    const ang = Math.atan2(pr.ty - pr.y, pr.tx - pr.x);
                    ctx.save();
                    ctx.translate(pr.x, pr.y);
                    ctx.rotate(ang);
                    ctx.strokeStyle = "#fde68a";
                    ctx.lineWidth = 2.4;
                    ctx.beginPath();
                    ctx.moveTo(-7, 0);
                    ctx.lineTo(7, 0);
                    ctx.stroke();
                    ctx.restore();
                } else if (pr.type === "mage") {
                    ctx.fillStyle = "#67e8f9";
                    ctx.strokeStyle = "#a78bfa";
                    ctx.lineWidth = 2;
                    ctx.beginPath();
                    ctx.arc(pr.x, pr.y, 4.8, 0, Math.PI * 2);
                    ctx.fill();
                    ctx.stroke();
                } else {
                    ctx.fillStyle = "#0f172a";
                    ctx.strokeStyle = "#f59e0b";
                    ctx.lineWidth = 2;
                    ctx.beginPath();
                    ctx.arc(pr.x, pr.y, 5.5, 0, Math.PI * 2);
                    ctx.fill();
                    ctx.stroke();
                }
            });

            // Particles
            particles.forEach((pt) => {
                ctx.globalAlpha = clamp(pt.life / pt.maxLife, 0, 1);
                ctx.fillStyle = pt.color;
                ctx.beginPath();
                ctx.arc(pt.x, pt.y, pt.r, 0, Math.PI * 2);
                ctx.fill();
            });
            ctx.globalAlpha = 1;

            // Floating damage/status & gold kill-point texts
            ctx.textAlign = "center";
            floats.forEach((fl) => {
                ctx.globalAlpha = clamp(fl.life / fl.maxLife, 0, 1);
                if (fl.kind === "kp") {
                    ctx.font = "900 13px system-ui, sans-serif";
                    ctx.lineWidth = 3;
                    ctx.strokeStyle = "rgba(15, 23, 42, 0.92)";
                    ctx.strokeText(fl.text, fl.x, fl.y);
                    ctx.fillStyle = fl.color;
                    ctx.fillText(fl.text, fl.x, fl.y);
                } else {
                    ctx.font = "800 11px system-ui, sans-serif";
                    ctx.fillStyle = "#0f172a";
                    ctx.fillText(fl.text, fl.x + 1, fl.y + 1);
                    ctx.fillStyle = fl.color;
                    ctx.fillText(fl.text, fl.x, fl.y);
                }
            });
            ctx.globalAlpha = 1;
        }

        function drawFrame() {
            if (!run) return;
            if (canvas.width < 1 || canvas.height < 1) {
                if (!syncCanvasSize()) return;
            }
            drawTerrainAndPath();
            drawMobTracks();
            drawAmbientCritters();
            drawRangePreview();
            drawSlots();
            drawSoldiers();
            drawMobs();
            drawEffects();
        }

        function tick(now) {
            if (!root.isConnected || document.hidden) {
                rafId = 0;
                return;
            }
            const rawDt = clamp((now - lastFrameAt) / 1000, 0, 0.05);
            lastFrameAt = now;
            if (phase === "wave") {
                updateAmbientCritters(rawDt);
                let remaining = rawDt * gameSpeed;
                const MAX_SUBSTEP = 0.025;
                while (remaining > 1e-6 && phase === "wave") {
                    const step = Math.min(remaining, MAX_SUBSTEP);
                    updateSimulation(step);
                    remaining -= step;
                }
                if (hudDirty) {
                    hudDirty = false;
                    updateHud();
                }
                if (buyDirty) {
                    buyDirty = false;
                    updateBuyAffordabilityInPlace();
                }
                drawFrame();
                if (phase === "wave" && !document.hidden) {
                    rafId = requestAnimationFrame(tick);
                } else {
                    rafId = 0;
                }
            } else if (phase === "prep") {
                updateAmbientCritters(rawDt);
                const simDt = rawDt * gameSpeed;
                const stillMoving = updatePrepSoldiers(simDt);
                animClock += simDt;
                for (let i = shockwaves.length - 1; i >= 0; i--) {
                    const sw = shockwaves[i];
                    sw.life -= simDt;
                    if (sw.life <= 0) {
                        shockwaves[i] = shockwaves[shockwaves.length - 1];
                        shockwaves.pop();
                    } else {
                        const prog = 1 - clamp(sw.life / sw.maxLife, 0, 1);
                        sw.r = 8 + (sw.maxR - 8) * prog;
                    }
                }
                drawFrame();
                if (!document.hidden && (stillMoving || shockwaves.length > 0 || (!reducedMotion.matches && mapEnv.critterRoutes.length))) {
                    rafId = requestAnimationFrame(tick);
                } else {
                    rafId = 0;
                }
            } else {
                rafId = 0;
            }
        }

        function ensureRaf() {
            if (!rafId && !document.hidden && root.isConnected && (phase === "wave" || phase === "prep")) {
                lastFrameAt = performance.now();
                rafId = requestAnimationFrame(tick);
            }
        }

        const handleReducedMotion = () => {
            if (!root.isConnected || !run || (phase !== "prep" && phase !== "wave")) return;
            if (reducedMotion.matches) ambientCritters.length = 0;
            ensureRaf();
        };
        reducedMotion.addEventListener("change", handleReducedMotion);

        const handleVisibilityChange = () => {
            if (document.hidden) {
                if (rafId) {
                    cancelAnimationFrame(rafId);
                    rafId = 0;
                }
                lastFrameAt = 0;
                return;
            }
            lastFrameAt = performance.now();
            if (!root.isConnected || !run) return;
            if (phase === "wave") {
                ensureRaf();
            } else if (phase === "prep") {
                if (shockwaves.length > 0 || (!reducedMotion.matches && mapEnv?.critterRoutes?.length)) {
                    ensureRaf();
                } else {
                    drawFrame();
                }
            } else if (phase !== "lobby") {
                drawFrame();
            }
        };
        document.addEventListener("visibilitychange", handleVisibilityChange);

        // Canvas pointer interactions (desktop click & mobile tap)
        canvas.addEventListener("pointerdown", (ev) => {
            if (!run || (phase !== "prep" && phase !== "wave")) return;
            const {x, y} = eventToLogical(ev);
            if (rallyPickMode && selectedSlotId) {
                const slot = getSlotById(selectedSlotId);
                if (slot) {
                    const snap = snapPointToValidRally(slot, x, y);
                    if (snap.valid) {
                        if (rallyPickMode === "pre_place") {
                            draftArmyRally = {
                                slotId: slot.slot_id,
                                rally_x: snap.rally_x,
                                rally_y: snap.rally_y,
                                rally_path_id: snap.rally_path_id,
                                label: snap.label,
                            };
                            clearRallyMode();
                            previewUnit = {unit_type: "army", tier: selectedBuyTier.army || 1};
                            showNotice(`Posisi kumpul Army dipilih di ${snap.label}. Klik Pasang untuk menempatkan unit.`, "success");
                            renderSlotPanel();
                            drawFrame();
                        } else if (rallyPickMode === "reposition") {
                            moveArmyRallyAction(slot.slot_id, snap.rally_x, snap.rally_y, snap.rally_path_id);
                        }
                        return;
                    }
                    showNotice(snap.reason || "Pilih titik di atas jalur dalam lingkaran komando Army.", "warn");
                    return;
                }
            }
            const hit = hitTestSlot(x, y);
            const nextId = hit ? hit.slot_id : null;
            if (nextId !== selectedSlotId) {
                draftArmyRally = null;
                clearRallyMode();
            }
            selectedSlotId = nextId;
            previewUnit = null;
            renderSlotPanel();
            drawFrame();
        });
        canvas.addEventListener("pointermove", (ev) => {
            if (!run || (phase !== "prep" && phase !== "wave")) return;
            const {x, y} = eventToLogical(ev);
            if (rallyPickMode && selectedSlotId) {
                const slot = getSlotById(selectedSlotId);
                if (slot) {
                    const snap = snapPointToValidRally(slot, x, y);
                    rallyHoverCandidate = {valid: snap.valid, x, y, ...snap};
                    if (phase !== "wave") drawFrame();
                    return;
                }
            }
            const hit = hitTestSlot(x, y);
            const nextHover = hit ? hit.slot_id : null;
            if (nextHover !== hoveredSlotId) {
                hoveredSlotId = nextHover;
                if (phase !== "wave") drawFrame();
            }
        });
        const handleEscapeKey = (ev) => {
            if (ev.key === "Escape" && rallyPickMode) {
                clearRallyMode();
                showNotice("Mode atur posisi Army dibatalkan.", "info");
                renderSlotPanel();
                drawFrame();
            }
        };
        document.addEventListener("keydown", handleEscapeKey);

        // Wire Lobby & Arena buttons
        syncSfxUi();
        sfxToggleBtn?.addEventListener("click", () => {
            const nextMuted = !sfx.isMuted();
            sfx.setMuted(nextMuted);
            if (!nextMuted) sfx.unlock();
            syncSfxUi();
            announce(nextMuted ? "Suara efek dimatikan." : "Suara efek diaktifkan.");
        });
        root.addEventListener("pointerdown", handleUnlock, {passive: true});
        document.addEventListener("keydown", handleUnlock, {passive: true});

        startBtn.addEventListener("click", startGame);
        resumeBtn.addEventListener("click", () => {
            if (activeRun) {
                sfx.unlock();
                enterArenaFromRun(activeRun);
            }
        });
        resumeAbandonBtn.addEventListener("click", () => { resumeConfirmEl.hidden = false; });
        resumeConfirmNo.addEventListener("click", () => { resumeConfirmEl.hidden = true; });
        resumeConfirmYes.addEventListener("click", async () => {
            if (!activeRun || busy) return;
            busy = true;
            resumeConfirmEl.hidden = true;
            run = {...activeRun};
            lobbyEl.hidden = true;
            arenaEl.hidden = false;
            syncCanvasSize();
            await triggerFinish("abandoned");
            busy = false;
        });

        startWaveBtn.addEventListener("click", startWaveAction);
        quitBtn.addEventListener("click", () => { quitConfirmEl.hidden = !quitConfirmEl.hidden; });
        quitConfirmNo.addEventListener("click", () => { quitConfirmEl.hidden = true; });
        quitConfirmYes.addEventListener("click", () => triggerFinish("abandoned"));

        retryBtn.addEventListener("click", () => {
            if (typeof retryAction === "function") {
                const fn = retryAction;
                retryAction = null;
                fn();
            }
        });
        retryCancelBtn.addEventListener("click", returnToLobby);
        resultLobbyBtn.addEventListener("click", returnToLobby);
        resultAgainBtn.addEventListener("click", async () => {
            resultOverlay.hidden = true;
            returnToLobby();
            await sleep(80);
            if (serverState?.enabled && serverState?.pool_ready && balanceCoin >= Number(serverState.entry_cost || 0) && !activeRun) {
                startGame();
            }
        });

        const resizeObserver = new ResizeObserver(() => {
            if (phase !== "lobby" && run && syncCanvasSize()) drawFrame();
        });
        resizeObserver.observe(stageEl);

        refreshWhileVisible(
            refreshState,
            () => {
                bumpSessionGen();
                if (rafId) {
                    cancelAnimationFrame(rafId);
                    rafId = 0;
                }
                invalidateBgCache();
                resizeObserver.disconnect();
                themeObserver.disconnect();
                reducedMotion.removeEventListener("change", handleReducedMotion);
                document.removeEventListener("visibilitychange", handleVisibilityChange);
                root.removeEventListener("pointerdown", handleUnlock);
                document.removeEventListener("keydown", handleUnlock);
                document.removeEventListener("keydown", handleEscapeKey);
                sfx.dispose();
            },
            () => phase !== "lobby" || busy
        );
        setPhase("lobby");
        renderLobbyCards();
        showNotice("");
        refreshState();
    }

    // ═══════════════════════════════════════════════════════════
    //  ADMIN VIEW
    // ═══════════════════════════════════════════════════════════
    function mountAdmin() {
        const poolBalanceEl = root.querySelector("[data-tw-pool-balance]");
        const reservedEl = root.querySelector("[data-tw-reserved-pool]");
        const activeRunsEl = root.querySelector("[data-tw-active-runs-count]");
        const availableEl = root.querySelector("[data-tw-available-pool]");
        const mainPoolEl = root.querySelector("[data-tw-main-pool-balance]");
        const gameStatsEl = root.querySelector("[data-tw-game-stats]");
        const roundStatsEl = root.querySelector("[data-tw-round-stats]");
        const transferStatsEl = root.querySelector("[data-tw-transfer-stats]");
        const poolWarningEl = root.querySelector("[data-tw-pool-warning]");
        const poolStatusEl = root.querySelector("[data-tw-pool-status]");
        const poolForms = Array.from(root.querySelectorAll("[data-tw-pool-form]"));

        const configForm = root.querySelector("[data-tw-admin-form]");
        const fieldset = configForm.querySelector("fieldset");
        const reloadBtn = configForm.querySelector("[data-tw-reload]");
        const statusEl = configForm.querySelector("[data-tw-admin-status]");
        const revEl = configForm.querySelector("[data-tw-revision]");
        const maxRewardPreviewEl = configForm.querySelector("[data-tw-admin-max-preview]");

        // Dynamically inject "Poin Kill Musuh" card into .cw-tw-admin-groups
        const adminGroupsEl = configForm.querySelector(".cw-tw-admin-groups");
        const killCardEl = document.createElement("article");
        killCardEl.className = "cw-tw-admin-card cw-tw-admin-card-full";
        killCardEl.dataset.twAdminKillCard = "true";
        const killCardHead = document.createElement("div");
        killCardHead.className = "cw-tw-admin-card-head";
        const killCardTitle = document.createElement("h3");
        killCardTitle.textContent = "Poin Kill Musuh (Poin Game per Musuh)";
        killCardHead.append(killCardTitle);

        const killGridEl = document.createElement("div");
        killGridEl.className = "cw-tw-fields-grid-6";
        MOB_ORDER.forEach((mobType) => {
            const lbl = document.createElement("label");
            lbl.className = "cw-tw-field";
            lbl.textContent = MOB_ADMIN_LABELS[mobType] || MOB_LABELS[mobType] || mobType;
            const inp = document.createElement("input");
            inp.type = "number";
            inp.dataset.field = `mob_kill_points_${mobType}`;
            inp.min = "0";
            inp.max = "100000";
            inp.step = "1";
            inp.inputMode = "numeric";
            inp.required = true;
            lbl.append(inp);
            killGridEl.append(lbl);
        });

        const killPreviewBar = document.createElement("div");
        killPreviewBar.className = "cw-tw-kill-preview";
        const killPreviewInfo = document.createElement("div");
        const killPreviewTitle = document.createElement("span");
        killPreviewTitle.textContent = "Estimasi Total Poin Kill per Ronde";
        const killBreakdownEl = document.createElement("small");
        killBreakdownEl.dataset.twAdminKillBreakdown = "true";
        killBreakdownEl.textContent = "Gel. 1: — · Gel. 2: — · Gel. 3: —";
        killPreviewInfo.append(killPreviewTitle, killBreakdownEl);
        const killTotalPreviewEl = document.createElement("strong");
        killTotalPreviewEl.dataset.twAdminKillPreview = "true";
        killTotalPreviewEl.textContent = "—";
        killPreviewBar.append(killPreviewInfo, killTotalPreviewEl);

        killCardEl.append(killCardHead, killGridEl, killPreviewBar);
        if (adminGroupsEl) {
            adminGroupsEl.append(killCardEl);
        }

        let committed = null;
        let dirty = false;
        let loading = false;
        let saving = false;
        let poolBusy = false;
        let adminGen = 0;
        let adminAbortController = null;

        function bumpAdminGen() {
            adminGen += 1;
            if (adminAbortController) {
                adminAbortController.abort();
                adminAbortController = null;
            }
            return adminGen;
        }

        function setPoolStatus(msg, kind = "") {
            poolStatusEl.textContent = msg;
            if (kind) poolStatusEl.dataset.kind = kind;
            else delete poolStatusEl.dataset.kind;
        }

        function setConfigStatus(msg, kind = "") {
            statusEl.textContent = msg;
            if (kind) statusEl.dataset.kind = kind;
            else delete statusEl.dataset.kind;
        }

        function setPoolFormsDisabled(disabled) {
            poolForms.forEach((pf) => {
                Array.from(pf.elements).forEach((el) => { el.disabled = disabled; });
            });
        }

        function updateKillPointsPreview() {
            const kp = {};
            let allValid = true;
            for (let i = 0; i < MOB_ORDER.length; i++) {
                const m = MOB_ORDER[i];
                const inp = configForm.querySelector(`[data-field="mob_kill_points_${m}"]`);
                const val = inp ? inp.valueAsNumber : NaN;
                if (!Number.isInteger(val) || val < 0) {
                    allValid = false;
                    kp[m] = 0;
                } else {
                    kp[m] = val;
                }
            }
            if (!allValid) {
                killBreakdownEl.textContent = "Isi semua 6 input dengan bilangan bulat >= 0.";
                killTotalPreviewEl.textContent = "—";
                return;
            }
            const waveSpecs = committed?.wave_specs;
            const perWave = [];
            let grandTotal = 0;
            if (Array.isArray(waveSpecs) && waveSpecs.length > 0) {
                waveSpecs.forEach((ws, idx) => {
                    let sum = 0;
                    (ws.groups || []).forEach((grp) => {
                        sum += Number(grp.count || 0) * (kp[grp.mob_type] || 0);
                    });
                    grandTotal += sum;
                    perWave.push(`Gel. ${ws.wave_index || idx + 1}: +${coin.format(sum)}`);
                });
            } else {
                FALLBACK_WAVE_COUNTS.forEach((fw) => {
                    let sum = 0;
                    Object.entries(fw.counts).forEach(([m, cnt]) => {
                        sum += cnt * (kp[m] || 0);
                    });
                    grandTotal += sum;
                    perWave.push(`Gel. ${fw.wave_index}: +${coin.format(sum)}`);
                });
            }
            killBreakdownEl.textContent = perWave.join(" · ");
            killTotalPreviewEl.textContent = `+${coin.format(grandTotal)} Poin / Ronde`;
        }

        function updateMaxPreview() {
            const vals = [0, 1, 2].map((i) => Number(configForm.querySelector(`[data-field="wave_rewards_${i}"]`)?.value));
            if (vals.every((v) => Number.isInteger(v) && v >= 0)) {
                maxRewardPreviewEl.textContent = `${coin.format(vals[0] + vals[1] + vals[2])} Coin`;
            } else {
                maxRewardPreviewEl.textContent = "—";
            }
            updateKillPointsPreview();
        }

        function renderPool(state) {
            poolBalanceEl.textContent = `${coin.format(state.tower_pool_balance)} Coin`;
            reservedEl.textContent = `${coin.format(state.reserved_pool)} Coin`;
            activeRunsEl.textContent = `${coin.format(state.active_runs_count || 0)} ronde aktif`;
            availableEl.textContent = `${coin.format(state.available_pool)} Coin`;
            mainPoolEl.textContent = typeof state.main_pool_balance === "number"
                ? `${coin.format(state.main_pool_balance)} Coin`
                : "Tidak tersedia";

            const st = state.pool_stats || {};
            const net = Number(st.net || 0);
            const netStr = `${net >= 0 ? "+" : ""}${coin.format(net)}`;
            gameStatsEl.textContent = `Masuk ${coin.format(st.total_in || 0)} · Keluar ${coin.format(st.total_out || 0)} · Bersih ${netStr} Coin`;
            roundStatsEl.textContent = `Mulai ${coin.format(st.rounds_started || 0)} · Menang ${coin.format(st.rounds_victory || 0)} · Kalah ${coin.format(st.rounds_defeat || 0)} · Batal ${coin.format(st.rounds_abandoned || 0)} · Kedaluwarsa ${coin.format(st.rounds_expired || 0)}`;
            transferStatsEl.textContent = `Total Top-Up ${coin.format(st.total_topup || 0)} Coin · Total Tarik ${coin.format(st.total_withdraw || 0)} Coin`;

            const low = Boolean(state.pool_low);
            poolWarningEl.dataset.low = String(low);
            poolWarningEl.setAttribute("role", low ? "alert" : "status");
            poolWarningEl.textContent = low
                ? `Perhatian: kas tersedia (${coin.format(state.available_pool)} Coin) lebih kecil dari hadiah maksimal (${coin.format(state.max_active_payout)} Coin). Segera lakukan Top-Up kas.`
                : `Status kas sehat: kas tersedia (${coin.format(state.available_pool)} Coin) mencukupi hadiah maksimal (${coin.format(state.max_active_payout)} Coin).`;
        }

        function applyConfig(state) {
            renderPool(state);
            if (dirty) {
                if (committed && state.revision !== committed.revision) {
                    setConfigStatus(`Konfigurasi aktif berubah (rev ${committed.revision} → rev ${state.revision}). Klik Muat Ulang sebelum menyimpan.`, "error");
                }
                return;
            }
            committed = state;
            revEl.textContent = `Revisi ${state.revision}`;
            configForm.querySelector('[data-field="enabled"]').checked = Boolean(state.enabled);

            const intFields = ["entry_cost", "starting_points", "base_lives", "sell_refund_percent", "archer_cost", "cannon_cost"];
            intFields.forEach((f) => {
                const inp = configForm.querySelector(`[data-field="${f}"]`);
                if (inp) inp.value = String(state[f]);
            });
            (state.wave_rewards || []).forEach((v, i) => {
                const inp = configForm.querySelector(`[data-field="wave_rewards_${i}"]`);
                if (inp) inp.value = String(v);
            });
            (state.mage_tier_costs || []).forEach((v, i) => {
                const inp = configForm.querySelector(`[data-field="mage_tier_costs_${i}"]`);
                if (inp) inp.value = String(v);
            });
            (state.army_tier_costs || []).forEach((v, i) => {
                const inp = configForm.querySelector(`[data-field="army_tier_costs_${i}"]`);
                if (inp) inp.value = String(v);
            });
            MOB_ORDER.forEach((m) => {
                const inp = configForm.querySelector(`[data-field="mob_kill_points_${m}"]`);
                const val = state.mob_kill_points?.[m] ?? state.mob_specs?.[m]?.kill_points ?? DEFAULT_KILL_POINTS[m] ?? 0;
                if (inp) inp.value = String(val);
            });
            updateMaxPreview();
        }

        async function refresh(reset = false) {
            if (saving || poolBusy) return {skipped: true};
            if (!reset && loading) return {skipped: true};
            if (reset) bumpAdminGen();
            loading = true;
            const reqGen = adminGen;
            if (adminAbortController) adminAbortController.abort();
            const ac = new AbortController();
            adminAbortController = ac;
            try {
                const state = await request("/admin/config", undefined, {signal: ac.signal});
                if (saving || poolBusy || reqGen !== adminGen) return {aborted: true};
                if (
                    !reset &&
                    committed &&
                    typeof state.revision === "number" &&
                    typeof committed.revision === "number" &&
                    state.revision < committed.revision
                ) {
                    return {aborted: true};
                }
                csrf = state.csrf;
                if (reset) {
                    dirty = false;
                    committed = null;
                    setConfigStatus("Konfigurasi terbaru dimuat ulang.", "success");
                }
                applyConfig(state);
                fieldset.disabled = false;
                return {ok: true};
            } catch (error) {
                if (error?.aborted || error?.name === "AbortError" || reqGen !== adminGen) {
                    return {aborted: true};
                }
                setConfigStatus(error.message, "error");
                return {ok: false, status: error.status};
            } finally {
                if (adminAbortController === ac) adminAbortController = null;
                loading = false;
            }
        }

        configForm.addEventListener("input", () => {
            dirty = true;
            updateMaxPreview();
        });
        configForm.addEventListener("change", () => {
            dirty = true;
            updateMaxPreview();
        });
        reloadBtn.addEventListener("click", () => refresh(true));

        poolForms.forEach((pf) => {
            pf.addEventListener("submit", async (ev) => {
                ev.preventDefault();
                if (poolBusy || !csrf) return;
                const action = pf.dataset.twPoolForm;
                const input = pf.elements.amount;
                const value = input.valueAsNumber;
                if (!Number.isInteger(value) || value < 1) {
                    setPoolStatus("Masukkan nominal bilangan bulat positif.", "error");
                    return;
                }
                const endpoint = action === "topup" ? "/admin/pool/topup" : "/admin/pool/withdraw";
                const verb = action === "topup" ? "Top-Up" : "Penarikan";
                bumpAdminGen();
                poolBusy = true;
                setPoolFormsDisabled(true);
                try {
                    const result = await request(endpoint, {amount: value});
                    renderPool(result);
                    input.value = "";
                    setPoolStatus(`${verb} ${coin.format(value)} Coin berhasil. Kas tersedia: ${coin.format(result.available_pool)} Coin.`, "success");
                } catch (error) {
                    setPoolStatus(error.message, "error");
                } finally {
                    setPoolFormsDisabled(false);
                    poolBusy = false;
                }
            });
        });

        function readStrictInt(fieldName, label) {
            const inp = configForm.querySelector(`[data-field="${fieldName}"]`);
            const val = inp ? inp.valueAsNumber : NaN;
            if (!Number.isInteger(val) || !inp.checkValidity()) {
                setConfigStatus(`Nilai ${label} harus berupa bilangan bulat valid sesuai batas.`, "error");
                inp?.focus();
                return null;
            }
            return val;
        }

        configForm.addEventListener("submit", async (ev) => {
            ev.preventDefault();
            if (saving || !committed) return;

            const entry_cost = readStrictInt("entry_cost", "Biaya Masuk");
            const starting_points = readStrictInt("starting_points", "Poin Game Awal");
            const base_lives = readStrictInt("base_lives", "Nyawa Markas");
            const sell_refund_percent = readStrictInt("sell_refund_percent", "Refund Jual (%)");
            const archer_cost = readStrictInt("archer_cost", "Harga Pemanah");
            const cannon_cost = readStrictInt("cannon_cost", "Harga Meriam");
            if ([entry_cost, starting_points, base_lives, sell_refund_percent, archer_cost, cannon_cost].some((v) => v === null)) return;

            const wave_rewards = [];
            for (let i = 0; i < 3; i++) {
                const v = readStrictInt(`wave_rewards_${i}`, `Bonus Gelombang ${i + 1}`);
                if (v === null) return;
                wave_rewards.push(v);
            }
            const mage_tier_costs = [];
            for (let i = 0; i < 2; i++) {
                const v = readStrictInt(`mage_tier_costs_${i}`, `Harga Penyihir T${i + 1}`);
                if (v === null) return;
                mage_tier_costs.push(v);
            }
            if (mage_tier_costs[0] > mage_tier_costs[1]) {
                setConfigStatus("Harga Penyihir Tier 1 tidak boleh melebihi Tier 2.", "error");
                configForm.querySelector('[data-field="mage_tier_costs_1"]')?.focus();
                return;
            }
            const army_tier_costs = [];
            for (let i = 0; i < 4; i++) {
                const v = readStrictInt(`army_tier_costs_${i}`, `Harga Army T${i + 1}`);
                if (v === null) return;
                army_tier_costs.push(v);
            }
            for (let i = 0; i < 3; i++) {
                if (army_tier_costs[i] > army_tier_costs[i + 1]) {
                    setConfigStatus(`Harga Army Tier ${i + 1} tidak boleh melebihi Tier ${i + 2}.`, "error");
                    configForm.querySelector(`[data-field="army_tier_costs_${i + 1}"]`)?.focus();
                    return;
                }
            }
            const mob_kill_points = {};
            for (let i = 0; i < MOB_ORDER.length; i++) {
                const m = MOB_ORDER[i];
                const v = readStrictInt(`mob_kill_points_${m}`, `Poin Kill ${MOB_ADMIN_LABELS[m] || m}`);
                if (v === null) return;
                mob_kill_points[m] = v;
            }

            bumpAdminGen();
            saving = true;
            fieldset.disabled = true;
            try {
                const result = await request("/admin/config", {
                    revision: committed.revision,
                    enabled: Boolean(configForm.querySelector('[data-field="enabled"]').checked),
                    entry_cost,
                    starting_points,
                    base_lives,
                    sell_refund_percent,
                    wave_rewards,
                    archer_cost,
                    mage_tier_costs,
                    cannon_cost,
                    army_tier_costs,
                    mob_kill_points,
                });
                dirty = false;
                committed = result;
                applyConfig(result);
                setConfigStatus(`Konfigurasi Menara Taktis tersimpan (revisi ${result.revision}).`, "success");
            } catch (error) {
                if (error.status === 409) {
                    setConfigStatus("Konflik revisi (409): konfigurasi telah diubah di sesi lain. Klik Muat Ulang sebelum menyimpan kembali.", "error");
                } else {
                    setConfigStatus(error.message, "error");
                }
            } finally {
                fieldset.disabled = false;
                saving = false;
            }
        });

        refreshWhileVisible(
            refresh,
            () => {
                bumpAdminGen();
            },
            () => saving || poolBusy
        );
    }

    if (root.dataset.towerView === "worker") mountWorker();
    else mountAdmin();
})();
