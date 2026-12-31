(() => {
    const host = typeof element !== "undefined" ? element : document;
    const root = host.querySelector("[data-tower-view]");
    if (!root || root.dataset.ready) return;
    root.dataset.ready = "true";

    const api = "/work/api/tower";
    const coin = new Intl.NumberFormat("id-ID");
    const LOGICAL_W = 960;
    const LOGICAL_H = 540;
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

    async function request(path, data) {
        const options = data !== undefined ? {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-Office-CSRF": csrf},
            body: JSON.stringify(data),
        } : {};
        const response = await fetch(api + path, {
            ...options,
            cache: "no-store",
            credentials: "same-origin",
        });
        if (!response.ok) {
            const payload = await response.json().catch(() => ({}));
            const error = new Error(payload.error || "Layanan Menara Taktis sementara tidak tersedia.");
            error.status = response.status;
            throw error;
        }
        return response.json();
    }

    function refreshWhileVisible(refresh, dispose, shouldSkip) {
        let visible = false;
        const observer = new IntersectionObserver(([entry]) => {
            visible = entry.isIntersecting;
            if (visible && !shouldSkip?.()) refresh();
        });
        observer.observe(root);
        const timer = setInterval(() => {
            if (!root.isConnected) {
                clearInterval(timer);
                observer.disconnect();
                dispose?.();
            } else if (visible && !document.hidden && !shouldSkip?.()) {
                refresh();
            }
        }, 5000);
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

        function distToPath(px, py) {
            let best = Infinity;
            for (let i = 0; i < segs.length; i++) {
                const s = segs[i];
                const l2 = s.dx * s.dx + s.dy * s.dy;
                const t = l2 > 0 ? clamp(((px - s.ax) * s.dx + (py - s.ay) * s.dy) / l2, 0, 1) : 0;
                const qx = s.ax + s.dx * t;
                const qy = s.ay + s.dy * t;
                const dist = Math.hypot(px - qx, py - qy);
                if (dist < best) best = dist;
            }
            return best;
        }

        return {pts, segs, total: safeTotal, posAtDist, distToPath};
    }

    function buildProps(mapData, pathHelper) {
        const rng = mulberry32(mapData.map_seed || 42);
        const slots = Array.isArray(mapData.slots) ? mapData.slots : [];
        const halfPath = (Number(mapData.path_width) || 56) / 2;
        const slotR = Number(mapData.slot_radius) || 24;
        const props = [];
        for (let i = 0; i < 42; i++) {
            const x = 22 + rng() * (LOGICAL_W - 44);
            const y = 22 + rng() * (LOGICAL_H - 44);
            if (pathHelper.distToPath(x, y) < halfPath + 18) continue;
            let tooClose = false;
            for (let j = 0; j < slots.length; j++) {
                if (Math.hypot(x - slots[j].x, y - slots[j].y) < slotR + 22) {
                    tooClose = true;
                    break;
                }
            }
            if (tooClose) continue;
            props.push({
                x,
                y,
                r: 5 + rng() * 10,
                kind: rng() < 0.65 ? "bush" : "stone",
                shade: rng(),
            });
        }
        return props;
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
                const j = jitter();
                playTone({
                    type: "triangle",
                    freqStart: 1080 * j,
                    freqEnd: 340 * j,
                    duration: 0.055,
                    gain: 0.12,
                    attack: 0.0015,
                    bus: "action",
                });
                playNoise({
                    duration: 0.025,
                    gain: 0.05,
                    attack: 0.001,
                    filterType: "highpass",
                    filterStart: 2800 * j,
                    filterEnd: 1400,
                    q: 1.0,
                    bus: "action",
                });
            },
            playMageShoot() {
                if (!canPlay() || !allow("mage_shoot", 110)) return;
                const j = jitter();
                playTone({
                    type: "sine",
                    freqStart: 1320 * j,
                    freqEnd: 880 * j,
                    duration: 0.075,
                    gain: 0.095,
                    attack: 0.002,
                    bus: "action",
                });
                playTone({
                    type: "triangle",
                    freqStart: 1980 * j,
                    freqEnd: 1480 * j,
                    duration: 0.065,
                    gain: 0.055,
                    attack: 0.002,
                    bus: "action",
                });
            },
            playCannonExplode() {
                if (!canPlay() || !allow("cannon_explode", 140)) return;
                const j = jitter();
                playTone({
                    type: "triangle",
                    freqStart: 145 * j,
                    freqEnd: 44,
                    duration: 0.21,
                    gain: 0.22,
                    attack: 0.002,
                    bus: "impact",
                });
                playNoise({
                    duration: 0.13,
                    gain: 0.2,
                    attack: 0.0015,
                    filterType: "bandpass",
                    filterStart: 1800 * j,
                    filterEnd: 420,
                    q: 1.1,
                    bus: "impact",
                });
                playNoise({
                    duration: 0.2,
                    gain: 0.16,
                    attack: 0.002,
                    filterType: "lowpass",
                    filterStart: 900,
                    filterEnd: 160,
                    q: 0.9,
                    bus: "impact",
                });
            },
            playArmySlash() {
                if (!canPlay() || !allow("army_slash", 120)) return;
                const j = jitter();
                playNoise({
                    duration: 0.04,
                    gain: 0.075,
                    attack: 0.001,
                    filterType: "bandpass",
                    filterStart: 2400 * j,
                    filterEnd: 1200,
                    q: 1.4,
                    bus: "action",
                });
                playTone({
                    type: "triangle",
                    freqStart: 980 * j,
                    freqEnd: 520 * j,
                    duration: 0.038,
                    gain: 0.065,
                    attack: 0.0015,
                    bus: "action",
                });
            },
            playMobDestroy(mobType = "standard") {
                if (!canPlay() || !allow("mob_destroy", 60)) return;
                const j = jitter();
                if (mobType === "heavy" || mobType === "armored") {
                    playNoise({
                        duration: 0.11,
                        gain: 0.17,
                        attack: 0.0015,
                        filterType: "bandpass",
                        filterStart: 1700 * j,
                        filterEnd: 480,
                        q: 1.0,
                        bus: "impact",
                    });
                    playTone({
                        type: "sawtooth",
                        freqStart: 280 * j,
                        freqEnd: 62,
                        duration: 0.15,
                        gain: 0.16,
                        attack: 0.002,
                        filterType: "lowpass",
                        filterStart: 1400,
                        filterEnd: 220,
                        q: 1.1,
                        bus: "impact",
                    });
                    playTone({
                        type: "triangle",
                        freqStart: 135 * j,
                        freqEnd: 48,
                        duration: 0.14,
                        gain: 0.14,
                        attack: 0.002,
                        bus: "impact",
                    });
                } else {
                    playNoise({
                        duration: 0.055,
                        gain: 0.14,
                        attack: 0.001,
                        filterType: "highpass",
                        filterStart: 2000 * j,
                        filterEnd: 750,
                        q: 0.9,
                        bus: "impact",
                    });
                    playTone({
                        type: "sawtooth",
                        freqStart: 460 * j,
                        freqEnd: 120,
                        duration: 0.085,
                        gain: 0.12,
                        attack: 0.0015,
                        filterType: "lowpass",
                        filterStart: 2000,
                        filterEnd: 320,
                        q: 1.1,
                        bus: "impact",
                    });
                }
            },
            playMobLeak() {
                if (!canPlay() || !allow("mob_leak", 130)) return;
                playTone({
                    type: "triangle",
                    freqStart: 190,
                    freqEnd: 62,
                    duration: 0.18,
                    gain: 0.21,
                    attack: 0.002,
                    bus: "impact",
                });
                playTone({
                    type: "square",
                    freqStart: 820,
                    freqEnd: 340,
                    duration: 0.06,
                    gain: 0.12,
                    attack: 0.001,
                    filterType: "bandpass",
                    filterStart: 1900,
                    filterEnd: 780,
                    q: 1.6,
                    bus: "impact",
                });
            },
            playBossAppear() {
                if (!canPlay() || !allow("boss_appear", 400)) return;
                playNoise({
                    duration: 0.13,
                    gain: 0.11,
                    attack: 0.003,
                    filterType: "bandpass",
                    filterStart: 1900,
                    filterEnd: 700,
                    q: 1.3,
                    bus: "impact",
                });
                playTone({
                    type: "sawtooth",
                    freqStart: 125,
                    freqMid: 220,
                    freqEnd: 145,
                    midRatio: 0.44,
                    duration: 0.84,
                    gain: 0.19,
                    attack: 0.018,
                    filterType: "bandpass",
                    filterStart: 560,
                    filterMid: 1900,
                    filterEnd: 680,
                    q: 1.5,
                    bus: "impact",
                });
                playTone({
                    type: "square",
                    freqStart: 185,
                    freqMid: 330,
                    freqEnd: 215,
                    midRatio: 0.44,
                    duration: 0.78,
                    gain: 0.11,
                    attack: 0.02,
                    filterType: "lowpass",
                    filterStart: 950,
                    filterMid: 2400,
                    filterEnd: 780,
                    q: 1.4,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    freqStart: 98,
                    freqMid: 115,
                    freqEnd: 68,
                    midRatio: 0.44,
                    duration: 0.84,
                    gain: 0.14,
                    attack: 0.02,
                    bus: "impact",
                });
            },
            playPlaceUnit(tier = 1) {
                if (!canPlay() || !allow("place_unit", 80)) return;
                const t = clamp(Number(tier) || 1, 1, 4);
                const semitoneScale = Math.pow(1.06, t - 1);
                playTone({
                    type: "triangle",
                    freqStart: 220,
                    freqEnd: 140,
                    duration: 0.06,
                    gain: 0.15,
                    attack: 0.002,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    startOffset: 0.03,
                    freqStart: 392 * semitoneScale,
                    freqEnd: 523.25 * semitoneScale,
                    duration: 0.095,
                    gain: 0.14,
                    attack: 0.003,
                    bus: "impact",
                });
                if (t >= 2) {
                    playTone({
                        type: "sine",
                        startOffset: 0.065,
                        freqStart: 783.99 * semitoneScale,
                        duration: 0.12,
                        gain: 0.095,
                        attack: 0.004,
                        bus: "impact",
                    });
                }
            },
            playSellUnit() {
                if (!canPlay() || !allow("sell_unit", 80)) return;
                playTone({
                    type: "triangle",
                    freqStart: 1046.5,
                    duration: 0.07,
                    gain: 0.15,
                    attack: 0.002,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    startOffset: 0.055,
                    freqStart: 1396.91,
                    duration: 0.13,
                    gain: 0.15,
                    attack: 0.002,
                    bus: "impact",
                });
            },
            playWaveStart() {
                if (!canPlay() || !allow("wave_start", 250)) return;
                playTone({
                    type: "sawtooth",
                    freqStart: 392,
                    duration: 0.1,
                    gain: 0.14,
                    attack: 0.006,
                    filterType: "lowpass",
                    filterStart: 1500,
                    filterEnd: 900,
                    q: 1.0,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    freqStart: 392,
                    duration: 0.1,
                    gain: 0.16,
                    attack: 0.006,
                    bus: "impact",
                });
                playTone({
                    type: "sawtooth",
                    startOffset: 0.09,
                    freqStart: 523.25,
                    duration: 0.22,
                    gain: 0.15,
                    attack: 0.008,
                    filterType: "lowpass",
                    filterStart: 1700,
                    filterEnd: 850,
                    q: 1.0,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    startOffset: 0.09,
                    freqStart: 523.25,
                    duration: 0.22,
                    gain: 0.16,
                    attack: 0.008,
                    bus: "impact",
                });
            },
            playWaveClear() {
                if (!canPlay() || !allow("wave_clear", 200)) return;
                const notes = [
                    {t: 0, f: 783.99, d: 0.12},
                    {t: 0.075, f: 987.77, d: 0.13},
                    {t: 0.155, f: 1318.51, d: 0.25},
                ];
                notes.forEach((n) => {
                    playTone({type: "triangle", startOffset: n.t, freqStart: n.f, duration: n.d, gain: 0.17, attack: 0.004, bus: "impact"});
                    playTone({type: "sine", startOffset: n.t, freqStart: n.f, duration: n.d + 0.02, gain: 0.11, attack: 0.004, bus: "impact"});
                });
            },
            playBossExplode() {
                if (!canPlay() || !allow("boss_explode", 300)) return;
                [0, 0.16, 0.32].forEach((offset, idx) => {
                    const scale = idx === 2 ? 1.08 : 0.88 + idx * 0.08;
                    playNoise({
                        startOffset: offset,
                        duration: idx === 2 ? 0.34 : 0.2,
                        gain: 0.19 * scale,
                        attack: 0.0015,
                        filterType: "lowpass",
                        filterStart: 1050 - idx * 120,
                        filterEnd: 130,
                        q: 0.9,
                        bus: "impact",
                    });
                    playTone({
                        type: "triangle",
                        startOffset: offset,
                        freqStart: 195 - idx * 25,
                        freqEnd: 42,
                        duration: idx === 2 ? 0.32 : 0.18,
                        gain: 0.19 * scale,
                        attack: 0.003,
                        bus: "impact",
                    });
                });
            },
            playVictoryFanfare() {
                if (!canPlay() || !allow("victory", 500)) return;
                const seq = [
                    {t: 0, f: 523.25, d: 0.14},
                    {t: 0.11, f: 659.25, d: 0.14},
                    {t: 0.22, f: 783.99, d: 0.14},
                    {t: 0.34, f: 1046.5, d: 0.34},
                ];
                seq.forEach((n) => {
                    playTone({type: "triangle", startOffset: n.t, freqStart: n.f, duration: n.d, gain: 0.18, attack: 0.006, bus: "impact"});
                });
                playTone({type: "sine", startOffset: 0.34, freqStart: 523.25, duration: 0.34, gain: 0.12, attack: 0.01, bus: "impact"});
                playTone({type: "sine", startOffset: 0.34, freqStart: 659.25, duration: 0.34, gain: 0.11, attack: 0.01, bus: "impact"});
                playTone({type: "sine", startOffset: 0.34, freqStart: 783.99, duration: 0.34, gain: 0.11, attack: 0.01, bus: "impact"});
            },
            playDefeat(withRumble = true) {
                if (!canPlay() || !allow("defeat", 400)) return;
                if (withRumble) {
                    playNoise({
                        duration: 0.52,
                        gain: 0.16,
                        attack: 0.008,
                        filterType: "lowpass",
                        filterStart: 480,
                        filterEnd: 100,
                        q: 0.9,
                        bus: "impact",
                    });
                }
                const notes = withRumble ? [329.63, 246.94, 185.0, 130.81] : [293.66, 220.0, 174.61];
                notes.forEach((f, idx) => {
                    playTone({
                        type: "triangle",
                        startOffset: idx * 0.11,
                        freqStart: f,
                        freqEnd: f * 0.9,
                        duration: idx === notes.length - 1 ? 0.26 : 0.15,
                        gain: withRumble ? 0.17 : 0.13,
                        attack: 0.006,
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

        // Strict phase/round flags (always cleared by resetPhaseFlags)
        let waveStartSent = false;
        let waveClearSent = false;
        let finishSent = false;
        let placementBusy = false;
        let retryAction = null;

        // Map & selection state
        let pathHelper = null;
        let mapProps = [];
        let selectedSlotId = null;
        let hoveredSlotId = null;
        let previewUnit = null; // {unit_type, tier} when hovering buy button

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

        function syncCanvasSize() {
            const rect = stageEl.getBoundingClientRect();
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
        function renderLobby() {
            updateBalanceText();
            if (!serverState) return;

            const enabled = Boolean(serverState.enabled);
            const poolReady = Boolean(serverState.pool_ready);
            const entryCost = Number(serverState.entry_cost || 0);
            const waveRewards = Array.isArray(serverState.wave_rewards) ? serverState.wave_rewards : [0, 0, 0];

            entryCostEl.textContent = `${coin.format(entryCost)} Coin`;
            startPtsEl.textContent = `${coin.format(serverState.starting_points || 0)} Poin`;
            baseLivesEl.textContent = `${coin.format(serverState.base_lives || 0)} Nyawa`;
            refundPctEl.textContent = `${coin.format(serverState.sell_refund_percent || 0)}%`;
            maxRewardEl.textContent = `${coin.format(serverState.total_max_reward || 0)} Coin`;

            lobbyWaveRewardsEl.replaceChildren(...waveRewards.map((amt, idx) => {
                const pill = document.createElement("div");
                pill.className = "cw-tw-reward-pill";
                const lbl = document.createElement("span");
                lbl.textContent = `Gelombang ${idx + 1}`;
                const val = document.createElement("strong");
                val.textContent = `+${coin.format(amt)} Coin`;
                pill.append(lbl, val);
                return pill;
            }));

            // Unit summary cards (from unit_specs)
            const specs = serverState.unit_specs || {};
            unitSummaryEl.replaceChildren(...UNIT_ORDER.map((ut) => {
                const u = specs[ut];
                const card = document.createElement("article");
                card.className = "cw-tw-unit-card";
                card.dataset.unit = ut;
                const head = document.createElement("div");
                head.className = "cw-tw-unit-card-head";
                const name = document.createElement("strong");
                name.textContent = u?.name || UNIT_COLORS[ut].label;
                const role = document.createElement("span");
                role.className = "cw-tw-unit-role";
                role.textContent = u?.role || "";
                head.append(name, role);

                const desc = document.createElement("p");
                desc.textContent = UNIT_DESC[ut];

                const chips = document.createElement("div");
                chips.className = "cw-tw-tier-chips";
                const tiers = Array.isArray(u?.tiers) ? u.tiers : [];
                tiers.forEach((t) => {
                    const chip = document.createElement("span");
                    chip.className = "cw-tw-tier-chip";
                    chip.textContent = tiers.length > 1
                        ? `T${t.tier}: ${coin.format(t.cost)} Poin`
                        : `${coin.format(t.cost)} Poin`;
                    chips.append(chip);
                });
                card.append(head, desc, chips);
                return card;
            }));

            // Active run banner
            if (activeRun && (activeRun.status === "prep" || activeRun.status === "wave")) {
                const statusLabel = activeRun.status === "wave"
                    ? `Gelombang ${activeRun.current_wave}/3 sedang berlangsung`
                    : `Fase persiapan Gelombang ${activeRun.current_wave}/3`;
                resumeTitleEl.textContent = `Ronde Aktif — ${statusLabel}`;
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
            lobbyReasonEl.textContent = blockMsg || "Pertahankan markas melalui 3 gelombang musuh dan amankan bonus di tiap gelombang.";
        }

        function applyServerState(state) {
            serverState = state;
            if (state.csrf) csrf = state.csrf;
            if (typeof state.balance_coin === "number") balanceCoin = state.balance_coin;
            if ("active_run" in state) activeRun = state.active_run;
            if (phase === "lobby") renderLobby();
            else updateBalanceText();
        }

        async function refreshState() {
            if (loading || busy || phase !== "lobby") return;
            loading = true;
            try {
                const state = await request("/state");
                applyServerState(state);
            } catch (error) {
                showNotice(error.message, "error");
                if (error.status === 401 || error.status === 403) {
                    startBtn.disabled = true;
                }
            } finally {
                loading = false;
            }
        }

        // ─── SOLDIER MANAGEMENT (ARMY) ───────────────────────
        function createSoldiersForSlot(slot, placement) {
            if (!run || placement.unit_type !== "army") return;
            const spec = getUnitSpec(run.unit_specs, "army", placement.tier);
            if (!spec) return;
            const count = Number(spec.soldier_count || 4);
            const list = [];
            for (let i = 0; i < count; i++) {
                const off = SOLDIER_OFFSETS[i % SOLDIER_OFFSETS.length];
                const homeX = clamp(slot.nearest_path_x + off.x, 18, LOGICAL_W - 18);
                const homeY = clamp(slot.nearest_path_y + off.y, 18, LOGICAL_H - 18);
                list.push({
                    id: `${slot.slot_id}_${i}`,
                    slotId: slot.slot_id,
                    tier: placement.tier,
                    homeX,
                    homeY,
                    rallyX: slot.nearest_path_x,
                    rallyY: slot.nearest_path_y,
                    rallyRadius: Number(spec.rally_radius || 44),
                    x: homeX,
                    y: homeY,
                    hp: Number(spec.soldier_hp || 70),
                    maxHp: Number(spec.soldier_hp || 70),
                    damage: Number(spec.soldier_damage || 8),
                    attackIntervalMs: Number(spec.attack_interval_ms || 850),
                    attackCdMs: 0,
                    respawnMs: Number(spec.respawn_ms || 9000),
                    respawnRemainingMs: 0,
                    alive: true,
                    targetMobId: null,
                });
            }
            soldiersBySlot.set(slot.slot_id, list);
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
            // Add soldiers for new army slots
            for (const [slotId, p] of Object.entries(placements)) {
                if (p.unit_type === "army" && !soldiersBySlot.has(slotId)) {
                    const slot = getSlotById(slotId);
                    if (slot) createSoldiersForSlot(slot, p);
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
                    s.attackCdMs = 0;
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
            hudPointsEl.textContent = `${coin.format(run.game_points || 0)} Poin`;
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
        }

        function renderSlotPanel() {
            if (!run) {
                slotTitleEl.textContent = "Panel Unit";
                slotMetaEl.textContent = "—";
                slotBodyEl.replaceChildren();
                return;
            }
            const slot = selectedSlotId ? getSlotById(selectedSlotId) : null;
            if (!slot) {
                slotTitleEl.textContent = "Pilih Slot Strategis di Peta";
                slotMetaEl.textContent = `Poin Game: ${coin.format(run.game_points || 0)} · Refund Jual: ${run.sell_refund_percent}%`;
                const msg = document.createElement("p");
                msg.className = "cw-tw-slot-empty-msg";
                msg.textContent = "Klik atau tap lingkaran slot kosong (+) di arena untuk membeli unit (Pemanah, Penyihir T1–T2, Meriam, Army T1–T4). Klik slot terisi untuk melihat detail dan menjual unit.";
                slotBodyEl.replaceChildren(msg);
                return;
            }

            const placed = run.placements?.[slot.slot_id] || null;
            const slotNumber = slot.slot_id.replace("slot_", "Slot #");
            if (!placed) {
                slotTitleEl.textContent = `${slotNumber} (Kosong)`;
                slotMetaEl.textContent = `Pilih unit · Poin tersedia: ${coin.format(run.game_points || 0)}`;
                const grid = document.createElement("div");
                grid.className = "cw-tw-buy-grid";

                UNIT_ORDER.forEach((unitType) => {
                    const uSpec = run.unit_specs?.[unitType];
                    if (!uSpec || !Array.isArray(uSpec.tiers)) return;
                    uSpec.tiers.forEach((tierObj) => {
                        const cost = Number(tierObj.cost || 0);
                        const affordable = run.game_points >= cost;
                        const btn = document.createElement("button");
                        btn.type = "button";
                        btn.className = "cw-tw-buy-btn";
                        btn.dataset.unit = unitType;
                        btn.dataset.tier = String(tierObj.tier);
                        btn.disabled = placementBusy || !affordable || (phase !== "prep" && phase !== "wave");

                        const title = document.createElement("span");
                        title.className = "cw-tw-buy-title";
                        title.textContent = uSpec.tiers.length > 1
                            ? `${uSpec.name} T${tierObj.tier}`
                            : uSpec.name;

                        const meta = document.createElement("span");
                        meta.className = "cw-tw-buy-meta";
                        const costSpan = document.createElement("span");
                        costSpan.textContent = `${coin.format(cost)} Poin`;
                        const tagSpan = document.createElement("span");
                        tagSpan.textContent = affordable ? "Pasang" : "Kurang";
                        meta.append(costSpan, tagSpan);

                        btn.append(title, meta);

                        btn.addEventListener("pointerenter", () => {
                            previewUnit = {unit_type: unitType, tier: tierObj.tier};
                            drawFrame();
                        });
                        btn.addEventListener("focus", () => {
                            previewUnit = {unit_type: unitType, tier: tierObj.tier};
                            drawFrame();
                        });
                        btn.addEventListener("pointerleave", () => {
                            previewUnit = null;
                            drawFrame();
                        });
                        btn.addEventListener("blur", () => {
                            previewUnit = null;
                            drawFrame();
                        });
                        btn.addEventListener("click", () => placeUnitAction(slot.slot_id, unitType, tierObj.tier));
                        grid.append(btn);
                    });
                });
                slotBodyEl.replaceChildren(grid);
                return;
            }

            // Occupied slot
            const uSpec = run.unit_specs?.[placed.unit_type];
            const tierSpec = getUnitSpec(run.unit_specs, placed.unit_type, placed.tier);
            const refund = calcRefund(placed.purchase_cost, run.sell_refund_percent);
            slotTitleEl.textContent = `${slotNumber} — ${uSpec?.name || placed.unit_type} Tier ${placed.tier}`;
            slotMetaEl.textContent = `Harga beli: ${coin.format(placed.purchase_cost)} Poin · Refund ${run.sell_refund_percent}%`;

            const wrap = document.createElement("div");
            wrap.className = "cw-tw-occupied-wrap";
            const info = document.createElement("div");
            info.className = "cw-tw-occupied-info";
            const heading = document.createElement("h4");
            heading.textContent = `${uSpec?.name || placed.unit_type} (${uSpec?.role || ""})`;
            const statsLine = document.createElement("p");
            if (placed.unit_type === "army" && tierSpec) {
                statsLine.textContent = `${tierSpec.soldier_count} prajurit · HP ${tierSpec.soldier_hp} · DMG ${tierSpec.soldier_damage} · Respawn ${(tierSpec.respawn_ms / 1000).toFixed(1)} dtk · Radius ${tierSpec.rally_radius}px`;
            } else if (placed.unit_type === "mage" && tierSpec) {
                statsLine.textContent = `DMG ${tierSpec.damage} · Jangkauan ${tierSpec.range}px · Pierce ${Math.round((tierSpec.armor_pierce || 0) * 100)}% · Slow ${Math.round((tierSpec.slow_ratio || 0) * 100)}% (${(tierSpec.slow_duration_ms / 1000).toFixed(1)} dtk)`;
            } else if (placed.unit_type === "cannon" && tierSpec) {
                statsLine.textContent = `DMG ${tierSpec.damage} · Jangkauan ${tierSpec.range}px · Ledakan AoE ${tierSpec.splash_radius}px · Interval ${(tierSpec.fire_interval_ms / 1000).toFixed(2)} dtk`;
            } else if (tierSpec) {
                statsLine.textContent = `DMG ${tierSpec.damage} · Jangkauan ${tierSpec.range}px · Interval ${(tierSpec.fire_interval_ms / 1000).toFixed(2)} dtk`;
            }
            info.append(heading, statsLine);

            const sellBtn = document.createElement("button");
            sellBtn.type = "button";
            sellBtn.className = "cw-tw-sell-btn";
            sellBtn.disabled = placementBusy || (phase !== "prep" && phase !== "wave");
            sellBtn.textContent = `Jual (+${coin.format(refund)} Poin Game)`;
            sellBtn.addEventListener("click", () => sellUnitAction(slot.slot_id));

            wrap.append(info, sellBtn);
            slotBodyEl.replaceChildren(wrap);
        }

        // ─── SERVER ACTIONS ──────────────────────────────────
        function enterArenaFromRun(serverRun, noticeText = "") {
            run = serverRun;
            activeRun = serverRun;
            livesRemaining = Number(serverRun.lives_remaining ?? serverRun.base_lives ?? 10);
            selectedSlotId = null;
            hoveredSlotId = null;
            previewUnit = null;
            pathHelper = buildPathHelper(serverRun.map_data?.path_points);
            mapProps = buildProps(serverRun.map_data || {}, pathHelper);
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
                showNotice(noticeText || `Persiapan Gelombang ${serverRun.current_wave}/3. Pasang unit lalu klik Mulai Gelombang.`, "info");
            }
        }

        async function startGame() {
            if (busy) return;
            sfx.unlock();
            busy = true;
            startBtn.disabled = true;
            showNotice("Memulai ronde Menara Taktis…", "info");
            try {
                const res = await request("/start", {});
                if (typeof res.balance_coin === "number") balanceCoin = res.balance_coin;
                updateBalanceText();
                notifyPortalRefresh();
                enterArenaFromRun(res, "Ronde dimulai! Pilih slot di peta untuk memasang unit pertahanan.");
            } catch (error) {
                showNotice(error.message, "error");
                renderLobby();
            } finally {
                busy = false;
            }
        }

        async function placeUnitAction(slotId, unitType, tier) {
            if (!run || placementBusy || (phase !== "prep" && phase !== "wave")) return;
            sfx.unlock();
            placementBusy = true;
            previewUnit = null;
            renderSlotPanel();
            try {
                const res = await request("/place", {
                    run_id: run.run_id,
                    slot_id: slotId,
                    unit_type: unitType,
                    tier,
                });
                run = {...run, ...res};
                activeRun = run;
                if (typeof res.balance_coin === "number") balanceCoin = res.balance_coin;
                syncSoldiersWithPlacements();
                sfx.playPlaceUnit(tier);
                const uName = run.unit_specs?.[unitType]?.name || unitType;
                showNotice(`${uName} Tier ${tier} dipasang (-${coin.format(res.cost_points)} Poin Game).`, "success");
                announce(`${uName} Tier ${tier} dipasang.`);
                updateBalanceText();
                updateHud();
            } catch (error) {
                showNotice(error.message, "error");
            } finally {
                placementBusy = false;
                renderSlotPanel();
                drawFrame();
            }
        }

        async function sellUnitAction(slotId) {
            if (!run || placementBusy || (phase !== "prep" && phase !== "wave")) return;
            sfx.unlock();
            placementBusy = true;
            renderSlotPanel();
            try {
                const res = await request("/sell", {
                    run_id: run.run_id,
                    slot_id: slotId,
                });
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
                showNotice(error.message, "error");
            } finally {
                placementBusy = false;
                renderSlotPanel();
                drawFrame();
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
                    for (let i = 0; i < count; i++) {
                        queue.push({
                            spawnAtMs: startMs + i * intervalMs,
                            mobType: grp.mob_type,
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
            waveStartSent = true;
            updateHud();
            try {
                const waveIndex = Number(run.current_wave || 1);
                const res = await request("/wave-start", {
                    run_id: run.run_id,
                    wave_index: waveIndex,
                });
                run = {...run, ...res};
                activeRun = run;
                livesRemaining = Number(run.lives_remaining ?? livesRemaining);
                prepareAndRunWaveSimulation(waveIndex);
                sfx.playWaveStart();
                showNotice(`Gelombang ${waveIndex}/3 dimulai! Anda tetap dapat membeli atau menjual unit saat bertempur.`, "info");
                announce(`Gelombang ${waveIndex} dimulai.`);
            } catch (error) {
                waveStartSent = false;
                showNotice(error.message, "error");
                updateHud();
            }
        }

        async function submitWaveClear() {
            if (!run || waveClearSent || finishSent) return;
            waveClearSent = true;
            const waveIndex = Number(run.current_wave || 1);
            const payload = {
                run_id: run.run_id,
                wave_index: waveIndex,
                telemetry: {
                    mobs_killed: Math.trunc(mobsKilled),
                    mobs_leaked: Math.trunc(mobsLeaked),
                },
            };
            setPhase("finishing");
            retryOverlay.hidden = true;
            updateHud();

            let attempt = 0;
            while (attempt < 3) {
                try {
                    const res = await request("/wave-clear", payload);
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
                    sfx.playWaveClear();
                    showNotice(
                        `Gelombang ${waveIndex} lulus! Bonus +${coin.format(res.wave_reward_coin)} Coin diamankan ke saldo. Siapkan pertahanan Gelombang ${run.current_wave}.`,
                        "success"
                    );
                    announce(`Gelombang ${waveIndex} lulus, bonus ${res.wave_reward_coin} Coin diterima.`);
                    return;
                } catch (error) {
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
            setPhase("finishing");
            retryOverlay.hidden = true;
            quitConfirmEl.hidden = true;
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = 0;
            }
            updateHud();
            try {
                const res = await request("/finish", {
                    run_id: targetRun.run_id,
                    outcome,
                });
                if (typeof res.balance_coin === "number") balanceCoin = res.balance_coin;
                activeRun = null;
                updateBalanceText();
                notifyPortalRefresh();
                showResultOverlay(res, targetRun);
            } catch (error) {
                finishSent = false;
                retryAction = () => triggerFinish(outcome);
                retryMsgEl.textContent = error.message;
                retryOverlay.hidden = false;
            }
        }

        function showResultOverlay(res, targetRun) {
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
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = 0;
            }
            resetPhaseFlags();
            run = null;
            selectedSlotId = null;
            hoveredSlotId = null;
            previewUnit = null;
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

        // ─── COMBAT SIMULATION (1x SPEED) ────────────────────
        function spawnMob(entry) {
            const spec = entry.spec;
            const style = MOB_STYLE[entry.mobType] || MOB_STYLE.standard;
            const startPos = pathHelper.posAtDist(0);
            mobs.push({
                id: ++mobIdSeq,
                type: entry.mobType,
                name: spec.name || entry.mobType,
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
                sfx.playBossAppear();
            }
        }

        function spawnParticles(x, y, color, count) {
            const actual = reducedMotion.matches ? Math.min(2, Math.ceil(count * 0.25)) : count;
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

        function spawnFloat(x, y, text, color) {
            if (reducedMotion.matches && floats.length > 4) return;
            floats.push({x, y, text, color, life: 0.72, maxLife: 0.72});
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
                spawnFloat(mob.x, mob.y - mob.radius - 4, `-${dmg}`, slowRatio > 0 ? "#67e8f9" : "#fef08a");
            }
            if (mob.hp <= 0) {
                mob.dead = true;
                mobsKilled += 1;
                if (mob.blockedBySoldierId) {
                    const list = soldiersBySlot.get(mob.blockedBySlotId);
                    const sol = list?.find((s) => s.id === mob.blockedBySoldierId);
                    if (sol) sol.targetMobId = null;
                }
                spawnParticles(mob.x, mob.y, mob.type === "boss" ? "#f87171" : "#fbbf24", mob.type === "boss" ? 18 : 7);
                if (mob.type === "boss") sfx.playBossExplode();
                else sfx.playMobDestroy(mob.type);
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

                // Update Army soldiers & blocking
                soldiersBySlot.forEach((list) => {
                    list.forEach((s) => {
                        if (!s.alive) {
                            s.respawnRemainingMs -= dtMs;
                            if (s.respawnRemainingMs <= 0) {
                                s.alive = true;
                                s.hp = s.maxHp;
                                s.x = s.homeX;
                                s.y = s.homeY;
                                s.targetMobId = null;
                                spawnParticles(s.x, s.y, "#38bdf8", 5);
                            }
                            return;
                        }
                        s.attackCdMs = Math.max(0, s.attackCdMs - dtMs);
                        let target = s.targetMobId
                            ? mobs.find((m) => m.id === s.targetMobId && !m.dead && !m.leaked)
                            : null;
                        if (!target || Math.hypot(target.x - s.rallyX, target.y - s.rallyY) > s.rallyRadius + 30) {
                            if (target && target.blockedBySoldierId === s.id) {
                                target.blockedBySlotId = null;
                                target.blockedBySoldierId = null;
                            }
                            s.targetMobId = null;
                            target = null;
                        }
                        if (!target) {
                            let bestDist = s.rallyRadius + 20;
                            for (const m of mobs) {
                                if (m.dead || m.leaked || m.blockedBySoldierId) continue;
                                const d = Math.hypot(m.x - s.rallyX, m.y - s.rallyY);
                                if (d <= bestDist) {
                                    bestDist = d;
                                    target = m;
                                }
                            }
                            if (target) {
                                s.targetMobId = target.id;
                                target.blockedBySlotId = s.slotId;
                                target.blockedBySoldierId = s.id;
                            }
                        }

                        if (target) {
                            // Move to intercept mob
                            const dx = target.x - s.x;
                            const dy = target.y - s.y;
                            const d = Math.hypot(dx, dy);
                            const engageDist = target.radius + 9;
                            if (d > engageDist) {
                                const move = Math.min(d - engageDist, 105 * dtSec);
                                s.x += (dx / d) * move;
                                s.y += (dy / d) * move;
                            } else if (s.attackCdMs <= 0) {
                                s.attackCdMs = s.attackIntervalMs;
                                applyDamageToMob(target, s.damage, 0, 0, 0);
                                spawnParticles((s.x + target.x) / 2, (s.y + target.y) / 2, "#e0f2fe", 2);
                                sfx.playArmySlash();
                                if (target.dead) s.targetMobId = null;
                            }
                        } else {
                            // Return smoothly to home formation
                            const dx = s.homeX - s.x;
                            const dy = s.homeY - s.y;
                            const d = Math.hypot(dx, dy);
                            if (d > 1.5) {
                                const move = Math.min(d, 85 * dtSec);
                                s.x += (dx / d) * move;
                                s.y += (dy / d) * move;
                            }
                        }
                    });
                });

                // Update mobs
                for (const m of mobs) {
                    if (m.dead || m.leaked) continue;
                    m.hitFlash = Math.max(0, m.hitFlash - dtSec);
                    if (m.slowRemainingMs > 0) {
                        m.slowRemainingMs = Math.max(0, m.slowRemainingMs - dtMs);
                        if (m.slowRemainingMs <= 0) m.slowRatio = 0;
                    }

                    if (m.blockedBySoldierId) {
                        const list = soldiersBySlot.get(m.blockedBySlotId);
                        const sol = list?.find((s) => s.id === m.blockedBySoldierId && s.alive);
                        if (!sol) {
                            m.blockedBySlotId = null;
                            m.blockedBySoldierId = null;
                        } else {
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
                                    m.blockedBySlotId = null;
                                    m.blockedBySoldierId = null;
                                    spawnParticles(sol.x, sol.y, "#ef4444", 6);
                                }
                            }
                            continue;
                        }
                    }

                    const effSpeed = m.speed * (1 - m.slowRatio);
                    m.dist += effSpeed * dtSec;
                    if (m.dist >= pathHelper.total) {
                        m.leaked = true;
                        mobsLeaked += 1;
                        livesRemaining = Math.max(0, livesRemaining - m.lifeCost);
                        spawnFloat(LOGICAL_W - 42, m.y, `-${m.lifeCost} Nyawa`, "#f87171");
                        sfx.playMobLeak();
                        updateHud();
                        if (livesRemaining <= 0 && !finishSent) {
                            triggerFinish("defeat");
                            return;
                        }
                        continue;
                    }
                    const pos = pathHelper.posAtDist(m.dist);
                    m.x = pos.x;
                    m.y = pos.y;
                    m.angle = pos.angle;
                }

                // Tower targeting & firing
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
                        for (const m of mobs) {
                            if (m.dead || m.leaked) continue;
                            if (Math.hypot(m.x - slot.x, m.y - slot.y) <= range) {
                                if (!target || m.dist > target.dist) target = m;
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
                            shockwaves.push({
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

                // Update HUD periodically
                updateHud();

                // Check wave clear
                if (mobsKilled + mobsLeaked >= totalMobs && spawnQueue.length === 0 && mobs.length === 0 && livesRemaining > 0 && !waveClearSent && !finishSent) {
                    submitWaveClear();
                }
            }

            // Visual effects
            shockwaves.forEach((sw) => {
                sw.life -= dtSec;
                const prog = 1 - clamp(sw.life / sw.maxLife, 0, 1);
                sw.r = 8 + (sw.maxR - 8) * prog;
            });
            shockwaves = shockwaves.filter((sw) => sw.life > 0);

            particles.forEach((pt) => {
                pt.life -= dtSec;
                pt.x += pt.vx * dtSec;
                pt.y += pt.vy * dtSec;
            });
            particles = particles.filter((pt) => pt.life > 0);

            floats.forEach((fl) => {
                fl.life -= dtSec;
                fl.y -= 26 * dtSec;
            });
            floats = floats.filter((fl) => fl.life > 0);
        }

        // ─── 2D CANVAS RENDERING ─────────────────────────────
        function drawTerrain() {
            const grad = ctx.createLinearGradient(0, 0, LOGICAL_W, LOGICAL_H);
            grad.addColorStop(0, "#142921");
            grad.addColorStop(0.5, "#193328");
            grad.addColorStop(1, "#12241d");
            ctx.fillStyle = grad;
            ctx.fillRect(0, 0, LOGICAL_W, LOGICAL_H);

            // Subtle tactical grid
            ctx.strokeStyle = "rgba(148, 163, 184, 0.07)";
            ctx.lineWidth = 1;
            ctx.beginPath();
            for (let x = 60; x < LOGICAL_W; x += 60) {
                ctx.moveTo(x, 0);
                ctx.lineTo(x, LOGICAL_H);
            }
            for (let y = 60; y < LOGICAL_H; y += 60) {
                ctx.moveTo(0, y);
                ctx.lineTo(LOGICAL_W, y);
            }
            ctx.stroke();

            // Procedural decorative stones & shrubs
            mapProps.forEach((pr) => {
                if (pr.kind === "bush") {
                    ctx.fillStyle = pr.shade > 0.5 ? "rgba(34, 84, 61, 0.72)" : "rgba(22, 101, 52, 0.55)";
                    ctx.beginPath();
                    ctx.arc(pr.x, pr.y, pr.r, 0, Math.PI * 2);
                    ctx.fill();
                    ctx.fillStyle = "rgba(74, 222, 128, 0.14)";
                    ctx.beginPath();
                    ctx.arc(pr.x - pr.r * 0.28, pr.y - pr.r * 0.28, pr.r * 0.48, 0, Math.PI * 2);
                    ctx.fill();
                } else {
                    ctx.fillStyle = "rgba(100, 116, 139, 0.35)";
                    ctx.beginPath();
                    ctx.ellipse(pr.x, pr.y, pr.r * 0.9, pr.r * 0.65, 0.2, 0, Math.PI * 2);
                    ctx.fill();
                }
            });
        }

        function drawPath() {
            if (!pathHelper) return;
            const pts = pathHelper.pts;
            const pw = Number(run?.map_data?.path_width || 56);

            ctx.lineCap = "round";
            ctx.lineJoin = "round";

            // Outer shoulder border
            ctx.strokeStyle = "#3f382e";
            ctx.lineWidth = pw + 8;
            ctx.beginPath();
            ctx.moveTo(pts[0].x, pts[0].y);
            for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i].x, pts[i].y);
            ctx.stroke();

            // Main compacted road
            ctx.strokeStyle = "#6c5f4b";
            ctx.lineWidth = pw;
            ctx.beginPath();
            ctx.moveTo(pts[0].x, pts[0].y);
            for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i].x, pts[i].y);
            ctx.stroke();

            // Inner track highlight
            ctx.strokeStyle = "rgba(214, 198, 170, 0.22)";
            ctx.lineWidth = 2;
            ctx.setLineDash([12, 14]);
            ctx.beginPath();
            ctx.moveTo(pts[0].x, pts[0].y);
            for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i].x, pts[i].y);
            ctx.stroke();
            ctx.setLineDash([]);

            // Directional chevrons along path
            ctx.strokeStyle = "rgba(254, 243, 199, 0.42)";
            ctx.lineWidth = 2.2;
            const step = 135;
            for (let d = 70; d < pathHelper.total - 60; d += step) {
                const pos = pathHelper.posAtDist(d);
                ctx.save();
                ctx.translate(pos.x, pos.y);
                ctx.rotate(pos.angle);
                ctx.beginPath();
                ctx.moveTo(-6, -6);
                ctx.lineTo(5, 0);
                ctx.lineTo(-6, 6);
                ctx.stroke();
                ctx.restore();
            }

            // Enemy Portal marker (start)
            const sp = pts[0];
            ctx.fillStyle = "#7f1d1d";
            ctx.strokeStyle = "#f87171";
            ctx.lineWidth = 3;
            ctx.beginPath();
            ctx.arc(sp.x + 16, sp.y, 18, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
            ctx.fillStyle = "#fecaca";
            ctx.font = "800 9px system-ui, sans-serif";
            ctx.textAlign = "center";
            ctx.fillText("MASUK", sp.x + 28, sp.y - 25);

            // Fortress Base marker (end)
            const ep = pts[pts.length - 1];
            ctx.fillStyle = "#064e3b";
            ctx.strokeStyle = "#34d399";
            ctx.lineWidth = 3;
            ctx.beginPath();
            ctx.roundRect(ep.x - 36, ep.y - 20, 30, 40, 6);
            ctx.fill();
            ctx.stroke();
            ctx.fillStyle = "#a7f3d0";
            ctx.font = "800 9px system-ui, sans-serif";
            ctx.textAlign = "center";
            ctx.fillText("MARKAS", ep.x - 28, ep.y - 27);
        }

        function drawRangePreview() {
            if (!run || !selectedSlotId) return;
            const slot = getSlotById(selectedSlotId);
            if (!slot) return;
            const placed = run.placements?.[slot.slot_id];
            const targetInfo = placed || previewUnit;
            if (!targetInfo) return;
            const spec = getUnitSpec(run.unit_specs, targetInfo.unit_type, targetInfo.tier);
            if (!spec) return;
            const color = UNIT_COLORS[targetInfo.unit_type]?.main || "#38bdf8";

            ctx.save();
            if (targetInfo.unit_type === "army") {
                const r = Number(spec.rally_radius || 44);
                ctx.strokeStyle = color;
                ctx.fillStyle = "rgba(56, 189, 248, 0.16)";
                ctx.lineWidth = 2;
                ctx.setLineDash([6, 5]);
                ctx.beginPath();
                ctx.arc(slot.nearest_path_x, slot.nearest_path_y, r, 0, Math.PI * 2);
                ctx.fill();
                ctx.stroke();
                ctx.setLineDash([4, 4]);
                ctx.beginPath();
                ctx.moveTo(slot.x, slot.y);
                ctx.lineTo(slot.nearest_path_x, slot.nearest_path_y);
                ctx.stroke();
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
                    ctx.save();
                    ctx.strokeStyle = "rgba(56, 189, 248, 0.35)";
                    ctx.lineWidth = 1.5;
                    ctx.setLineDash([4, 4]);
                    ctx.beginPath();
                    ctx.moveTo(slot.x, slot.y);
                    ctx.lineTo(slot.nearest_path_x, slot.nearest_path_y);
                    ctx.stroke();
                    ctx.restore();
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
                    ctx.fillStyle = isSelected ? "rgba(15, 118, 110, 0.42)" : "rgba(15, 23, 42, 0.58)";
                    ctx.strokeStyle = isSelected ? "#fde047" : "rgba(148, 163, 184, 0.72)";
                    ctx.lineWidth = 2;
                    ctx.setLineDash([5, 4]);
                    ctx.beginPath();
                    ctx.arc(slot.x, slot.y, r, 0, Math.PI * 2);
                    ctx.fill();
                    ctx.stroke();
                    ctx.setLineDash([]);

                    ctx.strokeStyle = isSelected ? "#fde047" : "#cbd5e1";
                    ctx.lineWidth = 2.4;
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
            // Shockwaves (cannon AoE)
            shockwaves.forEach((sw) => {
                const a = clamp(sw.life / sw.maxLife, 0, 1);
                ctx.save();
                ctx.strokeStyle = `rgba(251, 146, 60, ${a.toFixed(2)})`;
                ctx.fillStyle = `rgba(251, 146, 60, ${(a * 0.22).toFixed(2)})`;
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

            // Floating damage/status texts
            ctx.font = "800 11px system-ui, sans-serif";
            ctx.textAlign = "center";
            floats.forEach((fl) => {
                ctx.globalAlpha = clamp(fl.life / fl.maxLife, 0, 1);
                ctx.fillStyle = "#0f172a";
                ctx.fillText(fl.text, fl.x + 1, fl.y + 1);
                ctx.fillStyle = fl.color;
                ctx.fillText(fl.text, fl.x, fl.y);
            });
            ctx.globalAlpha = 1;
        }

        function drawFrame() {
            if (!run) return;
            syncCanvasSize();
            drawTerrain();
            drawPath();
            drawRangePreview();
            drawSlots();
            drawSoldiers();
            drawMobs();
            drawEffects();
        }

        function tick(now) {
            if (!root.isConnected) {
                rafId = 0;
                return;
            }
            const dtSec = clamp((now - lastFrameAt) / 1000, 0, 0.05);
            lastFrameAt = now;
            if (phase === "wave" || phase === "finishing") {
                updateSimulation(dtSec);
                drawFrame();
            }
            if (phase === "wave" || phase === "finishing") {
                rafId = requestAnimationFrame(tick);
            } else {
                rafId = 0;
            }
        }

        function ensureRaf() {
            if (!rafId) {
                lastFrameAt = performance.now();
                rafId = requestAnimationFrame(tick);
            }
        }

        // Canvas pointer interactions (desktop click & mobile tap)
        canvas.addEventListener("pointerdown", (ev) => {
            if (!run || (phase !== "prep" && phase !== "wave")) return;
            const {x, y} = eventToLogical(ev);
            const hit = hitTestSlot(x, y);
            selectedSlotId = hit ? hit.slot_id : null;
            previewUnit = null;
            renderSlotPanel();
            drawFrame();
        });
        canvas.addEventListener("pointermove", (ev) => {
            if (!run || (phase !== "prep" && phase !== "wave")) return;
            const {x, y} = eventToLogical(ev);
            const hit = hitTestSlot(x, y);
            const nextHover = hit ? hit.slot_id : null;
            if (nextHover !== hoveredSlotId) {
                hoveredSlotId = nextHover;
                if (phase !== "wave") drawFrame();
            }
        });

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
            if (phase !== "lobby" && run) drawFrame();
        });
        resizeObserver.observe(stageEl);

        refreshWhileVisible(
            refreshState,
            () => {
                if (rafId) cancelAnimationFrame(rafId);
                resizeObserver.disconnect();
                root.removeEventListener("pointerdown", handleUnlock);
                document.removeEventListener("keydown", handleUnlock);
                sfx.dispose();
            },
            () => phase !== "lobby" || busy
        );
        setPhase("lobby");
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

        let committed = null;
        let dirty = false;
        let loading = false;
        let saving = false;
        let poolBusy = false;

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

        function updateMaxPreview() {
            const vals = [0, 1, 2].map((i) => Number(configForm.querySelector(`[data-field="wave_rewards_${i}"]`)?.value));
            if (vals.every((v) => Number.isInteger(v) && v >= 0)) {
                maxRewardPreviewEl.textContent = `${coin.format(vals[0] + vals[1] + vals[2])} Coin`;
            } else {
                maxRewardPreviewEl.textContent = "—";
            }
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
            updateMaxPreview();
        }

        async function refresh(reset = false) {
            if (loading || saving) return;
            loading = true;
            try {
                const state = await request("/admin/config");
                if (saving) return;
                csrf = state.csrf;
                if (reset) {
                    dirty = false;
                    committed = null;
                    setConfigStatus("Konfigurasi terbaru dimuat ulang.", "success");
                }
                applyConfig(state);
                fieldset.disabled = false;
            } catch (error) {
                setConfigStatus(error.message, "error");
            } finally {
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

        refreshWhileVisible(refresh, null, () => saving);
    }

    if (root.dataset.towerView === "worker") mountWorker();
    else mountAdmin();
})();
