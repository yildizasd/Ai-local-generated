(() => {
    const host = typeof element !== "undefined" ? element : document;
    const root = host.querySelector("[data-shooter-view]");
    if (!root || root.dataset.ready) return;
    root.dataset.ready = "true";

    const api = "/work/api/shooter";
    const coin = new Intl.NumberFormat("id-ID");
    const DIFF_KEYS = ["easy", "normal", "hard"];
    const DIFF_LABELS = {easy: "Mudah", normal: "Normal", hard: "Sulit"};
    const CONFIG_FIELDS = [
        "entry_cost",
        "stage_count",
        "stage_seconds",
        "stage_reward",
        "boss_reward",
        "mobs_per_stage",
        "boss_mobs_count",
        "barrier_hp",
        "barrier_repair_amount",
        "boss_hp",
    ];
    const MAX_PARTICLES = 180;
    const MAX_FLOATS = 24;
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
                const error = new Error(payload.error || "Layanan Pertahanan Benteng sementara tidak tersedia.");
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

    function clamp(value, min, max) {
        return Math.max(min, Math.min(max, value));
    }

    function sleep(ms) {
        return new Promise((resolve) => setTimeout(resolve, ms));
    }

    const SFX_MUTE_KEY = "cw_shooter_sfx_muted";

    function createSfxEngine() {
        const MASTER_GAIN = 0.84;
        const PLAYER_BUS_GAIN = 0.56;
        const IMPACT_BUS_GAIN = 0.95;
        const MAX_PLAYER_VOICES = 6;
        const MAX_IMPACT_VOICES = 12;
        const MAX_TOTAL_VOICES = 16;
        const NOISE_OFFSETS = [0, 0.12, 0.24, 0.36];

        let muted = false;
        try {
            muted = localStorage.getItem(SFX_MUTE_KEY) === "1";
        } catch (_) { /* ignore storage restrictions */ }

        let audioCtx = null;
        let playerBus = null;
        let impactBus = null;
        let compressor = null;
        let masterGain = null;
        let noiseBuffer = null;
        let unavailable = false;
        let noiseOffsetIdx = 0;
        const lastPlayed = Object.create(null);
        const activeVoices = {player: 0, impact: 0};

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

                const pBus = ac.createGain();
                pBus.gain.value = PLAYER_BUS_GAIN;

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

                pBus.connect(comp);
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
                playerBus = pBus;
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
            return Boolean(audioCtx && playerBus && impactBus && compressor && audioCtx.state === "running");
        }

        function allow(key, minGapMs) {
            const now = performance.now();
            const prev = lastPlayed[key] || 0;
            if (now - prev < minGapMs) return false;
            lastPlayed[key] = now;
            return true;
        }

        function acquireVoice(busKey) {
            const key = busKey === "player" ? "player" : "impact";
            const total = activeVoices.player + activeVoices.impact;
            if (total >= MAX_TOTAL_VOICES) return false;
            if (key === "player" && activeVoices.player >= MAX_PLAYER_VOICES) return false;
            if (key === "impact" && activeVoices.impact >= MAX_IMPACT_VOICES) return false;
            activeVoices[key] += 1;
            return true;
        }

        function releaseVoice(busKey) {
            const key = busKey === "player" ? "player" : "impact";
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
            const busKey = bus === "player" ? "player" : "impact";
            const dest = busKey === "player" ? playerBus : impactBus;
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
            const busKey = bus === "player" ? "player" : "impact";
            const dest = busKey === "player" ? playerBus : impactBus;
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
                playerBus = null;
                impactBus = null;
                compressor = null;
                masterGain = null;
                noiseBuffer = null;
                activeVoices.player = 0;
                activeVoices.impact = 0;
                try {
                    const p = ac.close();
                    if (p && typeof p.catch === "function") p.catch(() => {});
                } catch (_) { /* ignore */ }
            },
            playShoot(level = 0) {
                if (!canPlay() || !allow("shoot", 85)) return;
                const jitter = 0.97 + Math.random() * 0.06;
                const base = (910 + Math.min(3, Math.max(0, level)) * 22) * jitter;
                playTone({
                    type: "triangle",
                    freqStart: base,
                    freqEnd: 220 * jitter,
                    duration: 0.06,
                    gain: 0.13,
                    attack: 0.0015,
                    bus: "player",
                });
                if (level >= 2) {
                    playTone({
                        type: "sine",
                        freqStart: base * 0.5,
                        freqEnd: 155,
                        duration: 0.05,
                        gain: 0.045,
                        attack: 0.0015,
                        bus: "player",
                    });
                }
            },
            playHit() {
                if (!canPlay() || !allow("hit", 95)) return;
                const jitter = 0.97 + Math.random() * 0.06;
                playTone({
                    type: "triangle",
                    freqStart: 1280 * jitter,
                    freqEnd: 790,
                    duration: 0.026,
                    gain: 0.06,
                    attack: 0.0015,
                    bus: "player",
                });
            },
            playMobExplode(kind = "drone") {
                if (!canPlay() || !allow("mob_explode", 55)) return;
                const jitter = 0.97 + Math.random() * 0.06;
                if (kind === "brute") {
                    playNoise({
                        duration: 0.075,
                        gain: 0.18,
                        attack: 0.001,
                        filterType: "bandpass",
                        filterStart: 2100,
                        filterEnd: 650,
                        q: 1.0,
                        bus: "impact",
                    });
                    playNoise({
                        duration: 0.21,
                        gain: 0.2,
                        attack: 0.002,
                        filterType: "lowpass",
                        filterStart: 1150,
                        filterEnd: 180,
                        q: 0.9,
                        bus: "impact",
                    });
                    playTone({
                        type: "sawtooth",
                        freqStart: 260,
                        freqEnd: 52,
                        duration: 0.19,
                        gain: 0.19,
                        attack: 0.002,
                        filterType: "lowpass",
                        filterStart: 1500,
                        filterEnd: 220,
                        q: 1.2,
                        bus: "impact",
                    });
                    playTone({
                        type: "triangle",
                        freqStart: 140,
                        freqEnd: 46,
                        duration: 0.17,
                        gain: 0.14,
                        attack: 0.002,
                        bus: "impact",
                    });
                } else {
                    playNoise({
                        duration: 0.045,
                        gain: 0.16,
                        attack: 0.001,
                        filterType: "highpass",
                        filterStart: 2200,
                        filterEnd: 1100,
                        q: 0.9,
                        bus: "impact",
                    });
                    playNoise({
                        duration: 0.11,
                        gain: 0.15,
                        attack: 0.0015,
                        filterType: "bandpass",
                        filterStart: 1350 * jitter,
                        filterEnd: 380,
                        q: 1.2,
                        bus: "impact",
                    });
                    playTone({
                        type: "sawtooth",
                        freqStart: 420 * jitter,
                        freqEnd: 95,
                        duration: 0.1,
                        gain: 0.14,
                        attack: 0.0015,
                        filterType: "lowpass",
                        filterStart: 2200,
                        filterEnd: 340,
                        q: 1.1,
                        bus: "impact",
                    });
                }
            },
            playBarrierHit() {
                if (!canPlay() || !allow("barrier_hit", 110)) return;
                playTone({
                    type: "triangle",
                    freqStart: 155,
                    freqEnd: 48,
                    duration: 0.16,
                    gain: 0.22,
                    attack: 0.0015,
                    bus: "impact",
                });
                playNoise({
                    duration: 0.055,
                    gain: 0.17,
                    attack: 0.001,
                    filterType: "highpass",
                    filterStart: 2400,
                    filterEnd: 1400,
                    q: 0.9,
                    bus: "impact",
                });
                playTone({
                    type: "square",
                    freqStart: 780,
                    freqEnd: 310,
                    duration: 0.068,
                    gain: 0.13,
                    attack: 0.001,
                    filterType: "bandpass",
                    filterStart: 2100,
                    filterEnd: 850,
                    q: 1.8,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    freqStart: 1320,
                    freqEnd: 620,
                    duration: 0.052,
                    gain: 0.1,
                    attack: 0.001,
                    bus: "impact",
                });
            },
            playBossAppear() {
                if (!canPlay() || !allow("boss_appear", 400)) return;
                playNoise({
                    duration: 0.14,
                    gain: 0.13,
                    attack: 0.003,
                    filterType: "bandpass",
                    filterStart: 1900,
                    filterEnd: 700,
                    q: 1.3,
                    bus: "impact",
                });
                playTone({
                    type: "sawtooth",
                    freqStart: 115,
                    freqMid: 210,
                    freqEnd: 138,
                    midRatio: 0.44,
                    duration: 0.88,
                    gain: 0.19,
                    attack: 0.018,
                    filterType: "bandpass",
                    filterStart: 520,
                    filterMid: 1850,
                    filterEnd: 620,
                    q: 1.6,
                    bus: "impact",
                });
                playTone({
                    type: "square",
                    freqStart: 172,
                    freqMid: 315,
                    freqEnd: 207,
                    midRatio: 0.44,
                    duration: 0.82,
                    gain: 0.11,
                    attack: 0.022,
                    filterType: "lowpass",
                    filterStart: 900,
                    filterMid: 2400,
                    filterEnd: 750,
                    q: 1.4,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    freqStart: 92,
                    freqMid: 110,
                    freqEnd: 64,
                    midRatio: 0.44,
                    duration: 0.88,
                    gain: 0.15,
                    attack: 0.02,
                    bus: "impact",
                });
            },
            playBossCharge() {
                if (!canPlay() || !allow("boss_charge", 500)) return;
                playTone({
                    type: "triangle",
                    freqStart: 120,
                    freqEnd: 210,
                    duration: 0.22,
                    gain: 0.085,
                    attack: 0.03,
                    bus: "impact",
                });
            },
            playBossShot() {
                if (!canPlay() || !allow("boss_shot", 240)) return;
                playNoise({
                    duration: 0.045,
                    gain: 0.18,
                    attack: 0.001,
                    filterType: "bandpass",
                    filterStart: 2800,
                    filterEnd: 1100,
                    q: 1.3,
                    bus: "impact",
                });
                playTone({
                    type: "square",
                    freqStart: 920,
                    freqEnd: 280,
                    duration: 0.048,
                    gain: 0.12,
                    attack: 0.001,
                    filterType: "bandpass",
                    filterStart: 1800,
                    filterEnd: 600,
                    q: 1.2,
                    bus: "impact",
                });
                playTone({
                    type: "sawtooth",
                    startOffset: 0.008,
                    freqStart: 310,
                    freqEnd: 74,
                    duration: 0.24,
                    gain: 0.2,
                    attack: 0.002,
                    filterType: "lowpass",
                    filterStart: 1650,
                    filterEnd: 260,
                    q: 1.5,
                    bus: "impact",
                });
                playTone({
                    type: "triangle",
                    startOffset: 0.008,
                    freqStart: 175,
                    freqEnd: 56,
                    duration: 0.21,
                    gain: 0.16,
                    attack: 0.002,
                    bus: "impact",
                });
            },
            playStageClear() {
                if (!canPlay() || !allow("stage_clear", 200)) return;
                playTone({type: "triangle", freqStart: 987.77, duration: 0.14, gain: 0.18, attack: 0.004, bus: "impact"});
                playTone({type: "sine", freqStart: 987.77, duration: 0.16, gain: 0.12, attack: 0.004, bus: "impact"});
                playTone({type: "triangle", startOffset: 0.085, freqStart: 1318.51, duration: 0.26, gain: 0.2, attack: 0.004, bus: "impact"});
                playTone({type: "sine", startOffset: 0.085, freqStart: 1318.51, duration: 0.28, gain: 0.13, attack: 0.004, bus: "impact"});
            },
            playUpgrade(choice) {
                if (!canPlay() || !allow("upgrade", 150)) return;
                if (choice === "double_shot") {
                    const notes = [523.25, 659.25, 783.99, 1046.5];
                    notes.forEach((f, idx) => {
                        playTone({
                            type: "triangle",
                            startOffset: idx * 0.06,
                            freqStart: f,
                            duration: idx === notes.length - 1 ? 0.22 : 0.12,
                            gain: 0.17,
                            attack: 0.004,
                            bus: "impact",
                        });
                    });
                } else {
                    playTone({type: "sine", freqStart: 280, freqEnd: 420, duration: 0.09, gain: 0.16, attack: 0.005, bus: "impact"});
                    playTone({type: "triangle", startOffset: 0.075, freqStart: 440, duration: 0.18, gain: 0.16, attack: 0.006, bus: "impact"});
                    playTone({type: "sine", startOffset: 0.12, freqStart: 659.25, duration: 0.2, gain: 0.14, attack: 0.006, bus: "impact"});
                }
            },
            playBossExplode() {
                if (!canPlay() || !allow("boss_explode", 300)) return;
                [0, 0.18, 0.36].forEach((offset, idx) => {
                    const scale = idx === 2 ? 1.1 : 0.88 + idx * 0.08;
                    playNoise({
                        startOffset: offset,
                        duration: idx === 2 ? 0.36 : 0.21,
                        gain: 0.2 * scale,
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
                        duration: idx === 2 ? 0.34 : 0.19,
                        gain: 0.2 * scale,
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
            playDefeat() {
                if (!canPlay() || !allow("defeat", 400)) return;
                playNoise({
                    duration: 0.56,
                    gain: 0.18,
                    attack: 0.008,
                    filterType: "lowpass",
                    filterStart: 480,
                    filterEnd: 100,
                    q: 0.9,
                    bus: "impact",
                });
                [329.63, 246.94, 185.0, 130.81].forEach((f, idx) => {
                    playTone({
                        type: "triangle",
                        startOffset: idx * 0.11,
                        freqStart: f,
                        freqEnd: f * 0.9,
                        duration: idx === 3 ? 0.28 : 0.16,
                        gain: 0.17,
                        attack: 0.006,
                        bus: "impact",
                    });
                });
            },
        };
    }

    function mountWorker() {
        const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
        const sfx = createSfxEngine();
        const sfxToggleBtn = root.querySelector("[data-sh-sfx-toggle]");
        const sfxLabelEl = root.querySelector("[data-sh-sfx-label]");
        const sfxIconOn = root.querySelector("[data-sh-sfx-icon-on]");
        const sfxIconOff = root.querySelector("[data-sh-sfx-icon-off]");
        const balanceEl = root.querySelector("[data-sh-balance]");
        const noticeEl = root.querySelector("[data-sh-notice]");
        const lobbyEl = root.querySelector("[data-sh-lobby]");
        const resumeEl = root.querySelector("[data-sh-resume]");
        const resumeTitleEl = root.querySelector("[data-sh-resume-title]");
        const resumeDescEl = root.querySelector("[data-sh-resume-desc]");
        const resumeBtn = root.querySelector("[data-sh-resume-btn]");
        const resumeAbandonBtn = root.querySelector("[data-sh-resume-abandon]");
        const resumeConfirmEl = root.querySelector("[data-sh-resume-confirm]");
        const resumeConfirmYes = root.querySelector("[data-sh-resume-confirm-yes]");
        const resumeConfirmNo = root.querySelector("[data-sh-resume-confirm-no]");

        const arenaWrap = root.querySelector("[data-sh-arena]");
        const hudDiffEl = root.querySelector("[data-sh-hud-diff]");
        const hudWeaponEl = root.querySelector("[data-sh-hud-weapon]");
        const hudEarnedEl = root.querySelector("[data-sh-hud-earned]");
        const segWrap = root.querySelector("[data-sh-segments-wrap]");
        const segLabelEl = root.querySelector("[data-sh-stage-label]");
        const segTimerEl = root.querySelector("[data-sh-stage-timer]");
        const segGrid = root.querySelector("[data-sh-segments]");
        const bossWrap = root.querySelector("[data-sh-bossbar-wrap]");
        const bossTextEl = root.querySelector("[data-sh-boss-hp-text]");
        const bossFill = root.querySelector("[data-sh-boss-fill]");
        const hpBox = root.querySelector("[data-sh-hp-box]");
        const hpValueEl = root.querySelector("[data-sh-hp-value]");
        const quitBtn = root.querySelector("[data-sh-quit-btn]");
        const quitConfirmEl = root.querySelector("[data-sh-quit-confirm]");
        const quitConfirmYes = root.querySelector("[data-sh-quit-confirm-yes]");
        const quitConfirmNo = root.querySelector("[data-sh-quit-confirm-no]");

        const stageEl = root.querySelector("[data-sh-stage]");
        const canvas = root.querySelector("[data-sh-canvas]");
        const ctx = canvas.getContext("2d");
        const upgradeOverlay = root.querySelector("[data-sh-upgrade-overlay]");
        const upgradeRewardEl = root.querySelector("[data-sh-upgrade-reward]");
        const upgradeTitleEl = root.querySelector("[data-sh-upgrade-title]");
        const upgradeDoubleBtn = root.querySelector("[data-sh-upgrade-double]");
        const upgradeDoubleMeta = root.querySelector("[data-sh-upgrade-double-meta]");
        const upgradeDoubleSub = root.querySelector("[data-sh-upgrade-double-sub]");
        const upgradeRepairBtn = root.querySelector("[data-sh-upgrade-repair]");
        const upgradeRepairMeta = root.querySelector("[data-sh-upgrade-repair-meta]");
        const upgradeRepairSub = root.querySelector("[data-sh-upgrade-repair-sub]");
        const upgradeErrorEl = root.querySelector("[data-sh-upgrade-error]");

        const retryOverlay = root.querySelector("[data-sh-retry-overlay]");
        const retryMsgEl = root.querySelector("[data-sh-retry-msg]");
        const retryBtn = root.querySelector("[data-sh-retry-btn]");
        const retryCancelBtn = root.querySelector("[data-sh-retry-cancel]");

        const resultOverlay = root.querySelector("[data-sh-result-overlay]");
        const resultModal = root.querySelector("[data-sh-result-modal]");
        const resultTitleEl = root.querySelector("[data-sh-result-title]");
        const resultSubEl = root.querySelector("[data-sh-result-sub]");
        const resultGridEl = root.querySelector("[data-sh-result-grid]");
        const resultLobbyBtn = root.querySelector("[data-sh-result-lobby]");
        const announceEl = root.querySelector("[data-sh-announce]");

        const cardEls = new Map(
            Array.from(root.querySelectorAll("[data-sh-card]"), (el) => [el.dataset.shCard, el])
        );

        let phase = "lobby"; // lobby | playing | awaiting_upgrade | boss | boss_dying | finishing | result
        let loading = false;
        let busy = false;
        let stateVersion = 0;
        let stateAbortController = null;
        let finishInFlight = false;

        function bumpStateVersion() {
            stateVersion += 1;
            if (stateAbortController) {
                stateAbortController.abort();
                stateAbortController = null;
            }
            return stateVersion;
        }
        let balanceCoin = 0;
        let difficulties = {};
        let poolReady = {};
        let weaponSpec = null;
        let activeRun = null;
        let run = null;
        let retryAction = null;

        // Arena logical metrics & entities
        let W = 640;
        let H = 360;
        let rafId = 0;
        let lastFrameAt = 0;
        let aimX = 480;
        let aimY = 180;
        let turretAngle = 0;
        let recoil = 0;
        let muzzleFlash = 0;
        let fireAccMs = 0;
        let barrierHp = 120;
        let barrierFlash = 0;
        let barrierHitY = 180;
        let healFlash = 0;
        let shakeTime = 0;
        let shakePower = 0;

        let stageElapsedMs = 0;
        let stageShotsFired = 0;
        let stageMobHits = 0;
        let stageMobsKilled = 0;
        let stageSpawned = 0;
        let lastMobSpawnMs = -9999;
        let stageClearSent = false;

        let boss = null;
        let bossElapsedMs = 0;
        let bossShotsFired = 0;
        let damageDealtBoss = 0;
        let bossMobsSpawned = 0;
        let bossCollapseTimer = 0;
        let bossFinishSent = false;
        let defeatSent = false;
        let pendingBossVictory = null;

        let bullets = [];
        let mobs = [];
        let enemyShots = [];
        let particles = [];
        let floats = [];
        let stars = [];
        let segFills = [];
        let turretIdCounter = 0;

        function setPhase(nextPhase) {
            phase = nextPhase;
            root.dataset.phase = nextPhase;
            if (quitBtn) quitBtn.disabled = nextPhase === "finishing" || nextPhase === "result" || finishInFlight;
        }

        function showNotice(text, kind = "info") {
            if (!text) {
                noticeEl.hidden = true;
                noticeEl.textContent = "";
                delete noticeEl.dataset.kind;
                return;
            }
            noticeEl.hidden = false;
            noticeEl.textContent = text;
            noticeEl.dataset.kind = kind;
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

        function runStorageKey(runId) {
            return "cw_shooter_run_" + runId;
        }

        function saveBarrierSnapshot() {
            if (!run) return;
            if (barrierHp <= 0) {
                clearBarrierSnapshot(run.run_id);
                return;
            }
            try {
                sessionStorage.setItem(runStorageKey(run.run_id), JSON.stringify({
                    barrierHp: clamp(Math.round(barrierHp), 1, run.barrier_hp),
                }));
            } catch (_) { /* ignore storage restrictions */ }
        }

        function loadBarrierSnapshot(targetRun) {
            try {
                const raw = sessionStorage.getItem(runStorageKey(targetRun.run_id));
                if (raw) {
                    const parsed = JSON.parse(raw);
                    if (Number.isFinite(parsed?.barrierHp)) {
                        return clamp(Math.round(parsed.barrierHp), 1, targetRun.barrier_hp);
                    }
                }
            } catch (_) { /* ignore */ }
            return clamp(targetRun.barrier_hp, 1, targetRun.barrier_hp);
        }

        function clearBarrierSnapshot(runId) {
            if (!runId) return;
            try { sessionStorage.removeItem(runStorageKey(runId)); } catch (_) { /* ignore */ }
        }

        function initStars() {
            stars = [];
            for (let i = 0; i < 42; i++) {
                stars.push({
                    x: Math.random(),
                    y: Math.random() * 0.85,
                    r: 0.7 + Math.random() * 1.4,
                    a: 0.18 + Math.random() * 0.45,
                    p: Math.random() * Math.PI * 2,
                });
            }
        }

        function syncCanvasSize() {
            const rect = stageEl.getBoundingClientRect();
            const nw = Math.max(280, Math.round(rect.width));
            const nh = Math.max(220, Math.round(rect.height));
            const dpr = Math.min(2, window.devicePixelRatio || 1);
            const pw = Math.round(nw * dpr);
            const ph = Math.round(nh * dpr);
            if (canvas.width !== pw || canvas.height !== ph || W !== nw || H !== nh) {
                const sx = W > 0 ? nw / W : 1;
                const sy = H > 0 ? nh / H : 1;
                if (run && (W !== nw || H !== nh)) {
                    aimX = clamp(aimX * sx, nw * 0.14, nw);
                    aimY = clamp(aimY * sy, 10, nh - 10);
                    const minMobX = Math.round(nw * 0.175) + 10;
                    mobs.forEach((m) => {
                        m.x = clamp(m.x * sx, minMobX + m.radius + 2, nw + m.radius);
                        m.y = clamp(m.y * sy, 34, Math.max(60, nh - 34));
                        m.targetY = clamp(m.targetY * sy, 34, Math.max(60, nh - 34));
                    });
                    bullets.forEach((b) => { b.x *= sx; b.y *= sy; });
                    enemyShots.forEach((s) => { s.x *= sx; s.y *= sy; });
                    if (boss) { boss.x = nw * 0.82; boss.y = clamp(boss.y * sy, 56, nh - 56); }
                }
                W = nw;
                H = nh;
                canvas.width = pw;
                canvas.height = ph;
                ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            }
        }

        function barrierX() {
            return Math.round(W * 0.175);
        }

        function turretPos() {
            return {x: Math.round(W * 0.082), y: Math.round(H * 0.5)};
        }

        function bulletsPerShot() {
            return 1 + (run ? run.double_shot_level : 0);
        }

        function updateBalanceText() {
            balanceEl.textContent = coin.format(balanceCoin) + " Coin";
        }

        function renderResumeBanner() {
            if (!activeRun || phase !== "lobby") {
                resumeEl.hidden = true;
                resumeConfirmEl.hidden = true;
                return;
            }
            const statusText = {
                playing: `Stage ${activeRun.current_stage}/${activeRun.stage_count} sedang berlangsung`,
                awaiting_upgrade: `Stage ${activeRun.cleared_stages}/${activeRun.stage_count} lulus — menunggu pilihan upgrade`,
                boss: "Fase Boss siap dilanjutkan",
            }[activeRun.status] || "Ronde aktif";
            resumeTitleEl.textContent = `Ronde Aktif: ${activeRun.difficulty_label}`;
            resumeDescEl.textContent = `${statusText} · Hadiah partial diterima: +${coin.format(activeRun.paid_partial_reward)} Coin.`;
            resumeEl.hidden = false;
        }

        function renderLobbyCards() {
            updateBalanceText();
            renderResumeBanner();
            DIFF_KEYS.forEach((key) => {
                const card = cardEls.get(key);
                const cfg = difficulties[key];
                if (!card || !cfg) return;
                const ready = Boolean(poolReady[key] && cfg.pool_ready);
                const badge = card.querySelector("[data-sh-badge]");
                const btn = card.querySelector("[data-sh-start]");
                const reason = card.querySelector("[data-sh-reason]");

                card.querySelector("[data-sh-entry]").textContent = coin.format(cfg.entry_cost) + " Coin";
                card.querySelector("[data-sh-stages]").textContent = `${cfg.stage_count} stage`;
                card.querySelector("[data-sh-duration]").textContent = `${cfg.mobs_per_stage} musuh · ${cfg.stage_seconds} dtk`;
                card.querySelector("[data-sh-stage-reward]").textContent = `+${coin.format(cfg.stage_reward)} Coin`;
                card.querySelector("[data-sh-boss-reward]").textContent = `+${coin.format(cfg.boss_reward)} Coin`;
                card.querySelector("[data-sh-max-reward]").textContent = `${coin.format(cfg.total_max_reward)} Coin`;

                let blockMsg = "";
                if (!cfg.enabled) {
                    badge.textContent = "Nonaktif";
                    badge.dataset.state = "off";
                    blockMsg = "Tingkat kesulitan sedang dinonaktifkan sementara waktu.";
                } else if (!ready) {
                    badge.textContent = "Belum Siap";
                    badge.dataset.state = "off";
                    blockMsg = "Hadiah untuk tingkat ini belum siap sementara waktu. Pilih tingkat lain atau coba lagi nanti.";
                } else if (balanceCoin < cfg.entry_cost) {
                    badge.textContent = "Saldo Kurang";
                    badge.dataset.state = "off";
                    blockMsg = "Saldo Celeste Coin Anda belum mencukupi biaya masuk tingkat ini.";
                } else if (activeRun) {
                    badge.textContent = "Ada Ronde Aktif";
                    badge.dataset.state = "off";
                    blockMsg = "Lanjutkan atau batalkan ronde yang sedang aktif terlebih dahulu.";
                } else {
                    badge.textContent = "Siap Dimainkan";
                    badge.dataset.state = "ready";
                }

                btn.disabled = busy || Boolean(blockMsg);
                btn.textContent = blockMsg ? "Tidak Tersedia" : `Mulai ${cfg.label}`;
                const repairVal = Number.isInteger(cfg.barrier_repair_amount) ? cfg.barrier_repair_amount : 0;
                reason.textContent = blockMsg || `Benteng ${cfg.barrier_hp} HP (pulih +${repairVal}/upgrade) · Boss ${cfg.boss_hp} HP.`;
            });
        }

        function applyServerState(state) {
            if (state.csrf) csrf = state.csrf;
            if (state.weapon_spec) weaponSpec = state.weapon_spec;
            if (state.difficulties) difficulties = state.difficulties;
            if (state.pool_ready) poolReady = state.pool_ready;
            if (typeof state.balance_coin === "number") balanceCoin = state.balance_coin;
            if ("active_run" in state) activeRun = state.active_run;
            if (phase === "lobby") {
                renderLobbyCards();
            } else {
                updateBalanceText();
            }
        }

        async function refreshState() {
            if (loading || busy || phase !== "lobby") return {skipped: true};
            loading = true;
            const ver = stateVersion;
            if (stateAbortController) stateAbortController.abort();
            const ac = new AbortController();
            stateAbortController = ac;
            try {
                const state = await request("/state", undefined, {signal: ac.signal});
                if (ver !== stateVersion || phase !== "lobby" || busy || !root.isConnected) {
                    return {aborted: true};
                }
                showNotice("");
                applyServerState(state);
                return {ok: true};
            } catch (error) {
                if (error?.aborted || error?.name === "AbortError" || ver !== stateVersion) {
                    return {aborted: true};
                }
                showNotice(error.message, "error");
                if (error.status === 401 || error.status === 403) {
                    cardEls.forEach((card) => {
                        const btn = card.querySelector("[data-sh-start]");
                        if (btn) btn.disabled = true;
                    });
                }
                return {ok: false, status: error.status};
            } finally {
                if (stateAbortController === ac) stateAbortController = null;
                loading = false;
            }
        }

        function buildSegments(stageCount) {
            segGrid.style.setProperty("--sh-stages", String(stageCount));
            segGrid.replaceChildren();
            segFills = [];
            for (let i = 0; i < stageCount; i++) {
                const seg = document.createElement("div");
                seg.className = "cw-sh-seg";
                const fill = document.createElement("i");
                seg.append(fill);
                segGrid.append(seg);
                segFills.push(fill);
            }
        }

        function updateHud() {
            if (!run) return;
            hudDiffEl.textContent = `${run.difficulty_label}`;
            hudWeaponEl.textContent = `Lv.${run.double_shot_level} · ${bulletsPerShot()} peluru`;
            hudEarnedEl.textContent = `+${coin.format(run.paid_partial_reward)} Coin`;

            const displayHp = clamp(Math.round(barrierHp), 0, run.barrier_hp);
            hpValueEl.textContent = `${displayHp}/${run.barrier_hp}`;
            hpBox.dataset.shield = "false";
            hpBox.dataset.low = String(displayHp <= Math.ceil(run.barrier_hp * 0.3));
            hpBox.dataset.hit = String(barrierFlash > 0);
            if (quitBtn) quitBtn.disabled = phase === "finishing" || phase === "result" || finishInFlight;

            const isBossPhase = phase === "boss"
                || phase === "boss_dying"
                || ((phase === "finishing" || phase === "result") && boss !== null);
            segWrap.hidden = isBossPhase;
            bossWrap.hidden = !isBossPhase;

            if (isBossPhase && boss) {
                const bhp = Math.max(0, Math.round(boss.hp));
                bossTextEl.textContent = `${bhp} / ${boss.maxHp} HP`;
                bossFill.style.width = `${clamp((bhp / boss.maxHp) * 100, 0, 100).toFixed(1)}%`;
            } else {
                const totalMobs = Math.max(1, run.mobs_per_stage);
                const killed = clamp(stageMobsKilled, 0, totalMobs);
                const remainMobs = Math.max(0, totalMobs - killed);
                if (phase === "awaiting_upgrade") {
                    segLabelEl.textContent = `Stage ${run.cleared_stages}/${run.stage_count} · Lulus`;
                    segTimerEl.textContent = "Gelombang tuntas";
                } else {
                    segLabelEl.textContent = `Stage ${run.current_stage}/${run.stage_count} · ${killed}/${totalMobs} musuh`;
                    segTimerEl.textContent = remainMobs > 0 ? `Sisa ${remainMobs} musuh` : "Gelombang tuntas";
                }
                segFills.forEach((fill, idx) => {
                    if (idx < run.cleared_stages) {
                        fill.style.width = "100%";
                    } else if (idx === run.current_stage - 1 && phase === "playing") {
                        fill.style.width = `${clamp((killed / totalMobs) * 100, 0, 100).toFixed(1)}%`;
                    } else {
                        fill.style.width = "0%";
                    }
                });
            }
        }

        function spawnParticles(x, y, color, count, speed = 150, size = 3) {
            const room = MAX_PARTICLES - particles.length;
            if (room <= 0) return;
            const requested = reducedMotion.matches ? Math.min(3, Math.ceil(count * 0.25)) : count;
            const actual = Math.min(room, requested);
            for (let i = 0; i < actual; i++) {
                const angle = Math.random() * Math.PI * 2;
                const spd = speed * (0.28 + Math.random() * 0.82);
                particles.push({
                    x, y,
                    vx: Math.cos(angle) * spd,
                    vy: Math.sin(angle) * spd,
                    life: 0.25 + Math.random() * 0.42,
                    maxLife: 0.67,
                    color,
                    size: size * (0.6 + Math.random() * 0.8),
                });
            }
        }

        function spawnFloat(x, y, text, color) {
            if (floats.length >= MAX_FLOATS) return;
            if (reducedMotion.matches && floats.length > 3) return;
            floats.push({x, y, text, color, life: 1.05, maxLife: 1.05});
        }

        function addShake(power, duration = 0.14) {
            if (reducedMotion.matches) return;
            shakePower = Math.max(shakePower, power);
            shakeTime = Math.max(shakeTime, duration);
        }

        function showArena() {
            lobbyEl.hidden = true;
            arenaWrap.hidden = false;
            quitConfirmEl.hidden = true;
            upgradeOverlay.hidden = true;
            retryOverlay.hidden = true;
            resultOverlay.hidden = true;
            syncCanvasSize();
            if (!stars.length) initStars();
            aimX = W * 0.78;
            aimY = H * 0.5;
        }

        function resetEntities() {
            bullets = [];
            mobs = [];
            enemyShots = [];
            particles = [];
            floats = [];
            fireAccMs = 0;
            muzzleFlash = 0;
            recoil = 0;
            barrierFlash = 0;
            healFlash = 0;
            shakeTime = 0;
            shakePower = 0;
        }

        function startStageLoop() {
            stageElapsedMs = 0;
            stageShotsFired = 0;
            stageMobHits = 0;
            stageMobsKilled = 0;
            stageSpawned = 0;
            lastMobSpawnMs = -9999;
            stageClearSent = false;
            bossFinishSent = false;
            defeatSent = false;
            boss = null;
            pendingBossVictory = null;
            resetEntities();
            buildSegments(run.stage_count);
            setPhase("playing");
            updateHud();
            announce(`Stage ${run.current_stage} dimulai.`);
            ensureRaf();
        }

        function startBossLoop() {
            bossElapsedMs = 0;
            bossShotsFired = 0;
            damageDealtBoss = 0;
            bossMobsSpawned = 0;
            bossCollapseTimer = 0;
            stageClearSent = false;
            bossFinishSent = false;
            defeatSent = false;
            pendingBossVictory = null;
            resetEntities();
            buildSegments(run.stage_count);
            segFills.forEach((fill) => { fill.style.width = "100%"; });
            boss = {
                x: W + 70,
                targetX: W * 0.81,
                y: H * 0.5,
                baseY: H * 0.5,
                hp: run.boss_hp,
                maxHp: run.boss_hp,
                radius: clamp(Math.min(W, H) * 0.135, 34, 54),
                hitFlash: 0,
                attackTimer: 2.2,
                telegraph: 0,
                telegraphTargetY: H * 0.5,
                bobPhase: 0,
            };
            setPhase("boss");
            updateHud();
            sfx.playBossAppear();
            spawnFloat(W * 0.5, H * 0.24, "PERINGATAN: BOSS DATANG!", "#f87171");
            announce("Fase Boss dimulai!");
            ensureRaf();
        }

        function spawnMob(isBossEscort = false) {
            const types = ["drone", "crawler", "orbiter", "brute"];
            const kind = isBossEscort
                ? types[(bossMobsSpawned) % types.length]
                : types[(stageSpawned + run.current_stage - 1) % types.length];
            const dmgBase = weaponSpec?.base_bullet_damage ?? 15;
            const diffScale = run.difficulty === "hard" ? 1.35 : run.difficulty === "normal" ? 1.12 : 1;
            const stageScale = 1 + (run.current_stage - 1) * 0.18;
            const hpTable = {
                drone: Math.round(dmgBase * 1.4 * diffScale * stageScale),
                crawler: Math.round(dmgBase * 2.1 * diffScale * stageScale),
                orbiter: Math.round(dmgBase * 1.7 * diffScale * stageScale),
                brute: Math.round(dmgBase * 3.1 * diffScale * stageScale),
            };
            const radiusTable = {drone: 14, crawler: 17, orbiter: 15, brute: 21};
            const dmgTable = {drone: 9, crawler: 13, orbiter: 11, brute: 18};
            const cooldownTable = {drone: 1.0, orbiter: 1.15, crawler: 1.25, brute: 1.5};
            const safeMaxY = Math.max(60, H - 34);
            const startY = 34 + Math.random() * (safeMaxY - 34);
            const targetY = 34 + Math.random() * (safeMaxY - 34);
            const bx = barrierX() + 10 + radiusTable[kind] + 2;
            const travelDist = Math.max(160, (W + radiusTable[kind]) - bx);
            const travelSec = (isBossEscort ? 6.4 : clamp(run.stage_seconds * 0.34, 4.8, 8.2))
                * (kind === "drone" ? 0.85 : kind === "brute" ? 1.24 : 1.0)
                * (0.9 + Math.random() * 0.22);
            const speed = Math.max(48, travelDist / travelSec);
            mobs.push({
                id: ++turretIdCounter,
                kind,
                x: W + radiusTable[kind],
                y: startY,
                targetY,
                startY,
                speed,
                hp: Math.max(dmgBase, hpTable[kind]),
                maxHp: Math.max(dmgBase, hpTable[kind]),
                radius: radiusTable[kind],
                contactDamage: dmgTable[kind],
                attackCooldown: cooldownTable[kind],
                attackTimer: 0,
                attacking: false,
                lungeOffset: 0,
                hitFlash: 0,
                phase: Math.random() * Math.PI * 2,
                rot: Math.random() * Math.PI * 2,
            });
        }

        function fireVolley() {
            if (!weaponSpec || !run) return;
            const count = bulletsPerShot();
            const origin = turretPos();
            const barrelLen = 30;
            const spreadRad = count === 1 ? 0 : 0.085;
            const speed = 780;
            const mx = origin.x + Math.cos(turretAngle) * barrelLen;
            const my = origin.y + Math.sin(turretAngle) * barrelLen;

            for (let i = 0; i < count; i++) {
                const offset = count === 1 ? 0 : (i - (count - 1) / 2) * spreadRad;
                const ang = turretAngle + offset;
                bullets.push({
                    x: mx,
                    y: my,
                    px: mx,
                    py: my,
                    vx: Math.cos(ang) * speed,
                    vy: Math.sin(ang) * speed,
                    damage: weaponSpec.base_bullet_damage,
                    life: 1.5,
                });
            }
            if (phase === "playing") {
                stageShotsFired += count;
            } else if (phase === "boss") {
                bossShotsFired += count;
            }
            recoil = 6;
            muzzleFlash = 0.075;
            sfx.playShoot(run.double_shot_level);
        }

        function damageBarrier(amount, hitY) {
            if (!run || defeatSent) return;
            if (phase !== "playing" && phase !== "boss") return;
            if (phase === "playing" && stageClearSent) return;
            if (phase === "boss" && bossFinishSent) return;
            const dmg = Math.max(1, Math.round(amount));
            const clampedHitY = clamp(Number.isFinite(hitY) ? hitY : H * 0.5, 16, H - 16);
            barrierHp = Math.max(0, barrierHp - dmg);
            barrierFlash = 0.22;
            barrierHitY = clampedHitY;
            addShake(5.5, 0.16);
            spawnParticles(barrierX() + 10, clampedHitY, "#ef4444", 9, 190, 3.2);
            spawnParticles(barrierX() + 10, clampedHitY, "#fde68a", 5, 150, 2.4);
            spawnFloat(barrierX() + 26, clampedHitY - 8, `-${dmg}`, "#fca5a5");
            sfx.playBarrierHit();
            saveBarrierSnapshot();
            updateHud();
            if (barrierHp <= 0) {
                defeatSent = true;
                sfx.playDefeat();
                triggerFinish("defeat");
            }
        }

        async function submitStageClear() {
            if (!run || stageClearSent) return;
            stageClearSent = true;
            const ver = stateVersion;
            const targetRunId = run.run_id;
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = 0;
            }
            setPhase("finishing");
            drawFrame();
            retryOverlay.hidden = true;
            const telemetry = {
                mobs_killed: Math.trunc(stageMobsKilled),
                shots_fired: Math.trunc(stageShotsFired),
                mob_hits: Math.trunc(Math.min(stageMobHits, stageShotsFired)),
                barrier_hp_after: clamp(Math.round(barrierHp), 1, run.barrier_hp),
            };
            const payload = {
                run_id: targetRunId,
                stage_index: run.current_stage,
                telemetry,
            };

            let attempt = 0;
            while (attempt < 3) {
                try {
                    const res = await request("/stage-clear", payload);
                    if (ver !== stateVersion || !run || run.run_id !== targetRunId || !root.isConnected) return;
                    balanceCoin = res.balance_coin;
                    run = {...res};
                    activeRun = {...res};
                    updateBalanceText();
                    updateHud();
                    notifyPortalRefresh();
                    saveBarrierSnapshot();
                    sfx.playStageClear();
                    spawnFloat(W * 0.45, H * 0.34, `+${coin.format(res.stage_reward_coin)} Coin`, "#6ee7b7");
                    openUpgradeOverlay(res.stage_reward_coin);
                    return;
                } catch (error) {
                    if (ver !== stateVersion || !run || run.run_id !== targetRunId || !root.isConnected) return;
                    if (error.status === 400 && /terlalu cepat/i.test(error.message) && attempt < 2) {
                        attempt++;
                        await sleep(400);
                        continue;
                    }
                    retryAction = () => {
                        stageClearSent = false;
                        submitStageClear();
                    };
                    retryMsgEl.textContent = error.message;
                    retryOverlay.hidden = false;
                    return;
                }
            }
        }

        function openUpgradeOverlay(rewardCoin) {
            if (!run || !weaponSpec) return;
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = 0;
            }
            setPhase("awaiting_upgrade");
            drawFrame();
            upgradeErrorEl.hidden = true;
            upgradeRewardEl.textContent = rewardCoin > 0
                ? `+${coin.format(rewardCoin)} Coin Diterima`
                : `Total partial: +${coin.format(run.paid_partial_reward)} Coin`;
            const isBeforeBoss = run.cleared_stages >= run.stage_count;
            upgradeTitleEl.textContent = isBeforeBoss
                ? "Stage Terakhir Lulus! Pilih Bekal Melawan Boss"
                : `Stage ${run.cleared_stages}/${run.stage_count} Lulus! Pilih Upgrade`;

            const maxLv = weaponSpec.max_double_shot_level ?? 3;
            const curLv = run.double_shot_level;
            const nextLv = Math.min(curLv + 1, maxLv);
            const curBullets = 1 + curLv;
            const nextBullets = 1 + nextLv;
            if (curLv >= maxLv) {
                upgradeDoubleMeta.textContent = `Level Maks (Lv. ${curLv} · ${curBullets} peluru)`;
                upgradeDoubleSub.textContent = "Daya tembak sudah maksimal — tetap dapat dipilih untuk lanjut.";
            } else {
                upgradeDoubleMeta.textContent = `Lv. ${curLv} → Lv. ${nextLv} (${curBullets} → ${nextBullets} peluru)`;
                upgradeDoubleSub.textContent = "Menambah proyektil paralel di setiap tembakan otomatis.";
            }

            const maxHp = run.barrier_hp;
            const curHp = clamp(Math.round(barrierHp), 0, maxHp);
            const repairAmt = Number.isInteger(run.barrier_repair_amount) ? run.barrier_repair_amount : 0;
            const nextHp = Math.min(maxHp, curHp + repairAmt);
            const actualGain = Math.max(0, nextHp - curHp);
            if (curHp >= maxHp) {
                upgradeRepairMeta.textContent = `Sudah penuh (${maxHp}/${maxHp} HP)`;
                upgradeRepairSub.textContent = "HP benteng sudah di batas maksimal. Tetap bisa dipilih untuk lanjut.";
            } else {
                upgradeRepairMeta.textContent = `+${coin.format(actualGain)} HP (${curHp} → ${nextHp}/${maxHp} HP)`;
                upgradeRepairSub.textContent = `Pulihkan benteng bertahap hingga batas maksimal ${maxHp} HP.`;
            }

            upgradeDoubleBtn.disabled = false;
            upgradeRepairBtn.disabled = false;
            upgradeOverlay.hidden = false;
            announce(`Pilih upgrade: Peluru Ganda atau Perbaikan Benteng.`);
            updateHud();
        }

        async function selectUpgrade(choice) {
            if (!run || busy) return;
            const ver = stateVersion;
            const targetRunId = run.run_id;
            busy = true;
            upgradeDoubleBtn.disabled = true;
            upgradeRepairBtn.disabled = true;
            upgradeErrorEl.hidden = true;
            try {
                const res = await request("/upgrade", {
                    run_id: targetRunId,
                    upgrade_choice: choice,
                });
                if (ver !== stateVersion || !run || run.run_id !== targetRunId || !root.isConnected) return;
                run = {...res};
                activeRun = {...res};
                if (typeof res.balance_coin === "number") balanceCoin = res.balance_coin;
                if (choice === "repair") {
                    const beforeHp = clamp(Math.round(barrierHp), 1, res.barrier_hp);
                    const repairAmt = Number.isInteger(res.barrier_repair_amount) ? res.barrier_repair_amount : 0;
                    barrierHp = Math.min(res.barrier_hp, beforeHp + repairAmt);
                    const gained = barrierHp - beforeHp;
                    healFlash = 0.55;
                    spawnFloat(barrierX() + 18, H * 0.42, gained > 0 ? `+${gained} HP` : "HP Penuh", "#34d399");
                } else {
                    spawnFloat(turretPos().x + 34, H * 0.36, `Peluru Ganda Lv.${res.double_shot_level}`, "#fde68a");
                }
                saveBarrierSnapshot();
                sfx.playUpgrade(choice);
                upgradeOverlay.hidden = true;
                updateHud();
                if (res.status === "boss") {
                    startBossLoop();
                } else {
                    startStageLoop();
                }
            } catch (error) {
                if (ver !== stateVersion || !run || run.run_id !== targetRunId || !root.isConnected) return;
                upgradeErrorEl.textContent = error.message;
                upgradeErrorEl.hidden = false;
                upgradeDoubleBtn.disabled = false;
                upgradeRepairBtn.disabled = false;
            } finally {
                busy = false;
            }
        }

        async function triggerFinish(outcome, victoryTelemetry = null) {
            if (finishInFlight) return;
            const targetRun = run || activeRun;
            if (!targetRun) return;
            finishInFlight = true;
            const ver = stateVersion;
            const targetRunId = targetRun.run_id;
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = 0;
            }
            setPhase("finishing");
            drawFrame();
            retryOverlay.hidden = true;
            quitConfirmEl.hidden = true;
            const payload = {
                run_id: targetRunId,
                outcome,
            };
            if (outcome === "victory" && victoryTelemetry) {
                payload.telemetry = victoryTelemetry;
            }
            let attempt = 0;
            while (attempt < 3) {
                try {
                    const res = await request("/finish", payload);
                    if (ver !== stateVersion || !root.isConnected) return;
                    finishInFlight = false;
                    clearBarrierSnapshot(targetRunId);
                    balanceCoin = res.balance_coin;
                    activeRun = null;
                    updateBalanceText();
                    notifyPortalRefresh();
                    showResultOverlay(res, targetRun);
                    return;
                } catch (error) {
                    if (ver !== stateVersion || !root.isConnected) return;
                    if (outcome === "victory" && error.status === 400 && /terlalu cepat/i.test(error.message) && attempt < 2) {
                        attempt++;
                        await sleep(450);
                        continue;
                    }
                    finishInFlight = false;
                    retryAction = () => triggerFinish(outcome, victoryTelemetry);
                    retryMsgEl.textContent = error.message;
                    retryOverlay.hidden = false;
                    return;
                }
            }
        }

        function showResultOverlay(res, targetRun) {
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = 0;
            }
            finishInFlight = false;
            setPhase("result");
            upgradeOverlay.hidden = true;
            retryOverlay.hidden = true;
            resultModal.dataset.outcome = res.outcome;
            const headings = {
                victory: "MENANG! Boss Berhasil Dikalahkan",
                defeat: "KALAH — Benteng Runtuh",
                abandoned: "Ronde Dibatalkan",
            };
            const subs = {
                victory: `Seluruh ${targetRun.stage_count} stage dan Boss berhasil ditaklukkan.`,
                defeat: "Hadiah partial dari stage yang sudah lulus tetap masuk ke saldo Anda.",
                abandoned: "Hadiah partial yang sudah diterima tetap tersimpan.",
            };
            resultTitleEl.textContent = headings[res.outcome] || "Hasil Ronde";
            resultSubEl.textContent = subs[res.outcome] || "";
            const net = res.total_reward_coin - targetRun.entry_cost;
            const netText = `${net >= 0 ? "+" : ""}${coin.format(net)} Coin`;
            const items = [
                {label: "Stage Tercapai", value: `${res.cleared_stages} / ${targetRun.stage_count}`},
                {label: "Biaya Masuk", value: `-${coin.format(targetRun.entry_cost)} Coin`},
                {label: "Hadiah Partial Stage", value: `+${coin.format(res.paid_partial_reward)} Coin`},
                {label: "Bonus Boss", value: `+${coin.format(res.boss_reward_coin)} Coin`},
                {label: "Total Hadiah", value: `+${coin.format(res.total_reward_coin)} Coin`},
                {label: "Untung / Rugi Bersih", value: netText, net: net >= 0 ? "pos" : "neg"},
                {label: "Saldo Terbaru", value: `${coin.format(res.balance_coin)} Coin`},
                {label: "Kesulitan", value: targetRun.difficulty_label || DIFF_LABELS[res.difficulty]},
            ];
            resultGridEl.replaceChildren(...items.map((item) => {
                const box = document.createElement("div");
                box.className = "cw-sh-result-item";
                if (item.net) box.dataset.net = item.net;
                const sp = document.createElement("span");
                sp.textContent = item.label;
                const st = document.createElement("strong");
                st.textContent = item.value;
                box.append(sp, st);
                return box;
            }));
            // Update HUD before showing result so Boss bar stays crisp on victory
            updateHud();
            if (res.outcome === "victory") sfx.playVictoryFanfare();
            resultOverlay.hidden = false;
            announce(`${resultTitleEl.textContent}. Total hadiah ${coin.format(res.total_reward_coin)} Coin. Saldo ${coin.format(res.balance_coin)} Coin.`);
        }

        function returnToLobby() {
            bumpStateVersion();
            if (rafId) {
                cancelAnimationFrame(rafId);
                rafId = 0;
            }
            finishInFlight = false;
            run = null;
            boss = null;
            pendingBossVictory = null;
            retryAction = null;
            stageClearSent = false;
            bossFinishSent = false;
            defeatSent = false;
            stageMobsKilled = 0;
            stageSpawned = 0;
            lastMobSpawnMs = -9999;
            resetEntities();
            arenaWrap.hidden = true;
            resultOverlay.hidden = true;
            upgradeOverlay.hidden = true;
            retryOverlay.hidden = true;
            lobbyEl.hidden = false;
            setPhase("lobby");
            renderLobbyCards();
            refreshState();
        }

        async function startGame(diff) {
            if (busy || phase !== "lobby") return;
            sfx.unlock();
            const ver = bumpStateVersion();
            busy = true;
            showNotice("");
            renderLobbyCards();
            try {
                const res = await request("/start", {difficulty: diff});
                if (ver !== stateVersion || !root.isConnected) return;
                if (res.weapon_spec) weaponSpec = res.weapon_spec;
                if (typeof res.balance_coin === "number") balanceCoin = res.balance_coin;
                run = {...res};
                activeRun = {...res};
                barrierHp = res.barrier_hp;
                saveBarrierSnapshot();
                updateBalanceText();
                notifyPortalRefresh();
                showArena();
                startStageLoop();
            } catch (error) {
                if (ver !== stateVersion || !root.isConnected) return;
                showNotice(error.message, "error");
                await refreshState();
            } finally {
                busy = false;
                if (phase === "lobby") renderLobbyCards();
            }
        }

        function resumeActiveRun() {
            if (!activeRun || busy) return;
            sfx.unlock();
            bumpStateVersion();
            run = {...activeRun};
            barrierHp = loadBarrierSnapshot(run);
            showArena();
            if (run.status === "awaiting_upgrade") {
                buildSegments(run.stage_count);
                stageElapsedMs = 0;
                updateHud();
                openUpgradeOverlay(0);
            } else if (run.status === "boss") {
                startBossLoop();
            } else {
                startStageLoop();
            }
        }

        function updateSimulation(dt) {
            const origin = turretPos();
            const targetAngle = clamp(Math.atan2(aimY - origin.y, aimX - origin.x), -1.38, 1.38);
            const blend = 1 - Math.exp(-16 * dt);
            turretAngle += (targetAngle - turretAngle) * blend;
            recoil = Math.max(0, recoil - dt * 28);
            muzzleFlash = Math.max(0, muzzleFlash - dt);
            barrierFlash = Math.max(0, barrierFlash - dt);
            healFlash = Math.max(0, healFlash - dt);
            if (shakeTime > 0) shakeTime = Math.max(0, shakeTime - dt);

            if (phase === "playing" && run && !stageClearSent && !defeatSent) {
                stageElapsedMs += dt * 1000;
                const totalMs = run.stage_seconds * 1000;
                // stage_seconds controls wave spawn pacing only (never deletes alive mobs or forces stage clear)
                const spawnStartMs = Math.min(400, totalMs * 0.04);
                const spawnEndMs = Math.max(spawnStartMs + 1000, totalMs * 0.72);
                const minEarlyGapMs = Math.max(360, Math.round(1800 / Math.max(1, run.mobs_per_stage)));
                while (stageSpawned < run.mobs_per_stage) {
                    const ratio = run.mobs_per_stage === 1 ? 0 : stageSpawned / (run.mobs_per_stage - 1);
                    const dueMs = spawnStartMs + ratio * (spawnEndMs - spawnStartMs);
                    const canEarlyPull = mobs.length === 0 && stageSpawned > 0 && (stageElapsedMs - lastMobSpawnMs) >= minEarlyGapMs;
                    if (stageElapsedMs >= dueMs || canEarlyPull) {
                        spawnMob(false);
                        stageSpawned++;
                        lastMobSpawnMs = stageElapsedMs;
                    } else {
                        break;
                    }
                }

                // Auto-fire
                const interval = weaponSpec?.base_fire_interval_ms ?? 200;
                fireAccMs += dt * 1000;
                while (fireAccMs >= interval) {
                    fireAccMs -= interval;
                    fireVolley();
                }

                if (
                    stageSpawned >= run.mobs_per_stage
                    && stageMobsKilled >= run.mobs_per_stage
                    && mobs.length === 0
                    && barrierHp > 0
                ) {
                    updateHud();
                    submitStageClear();
                }
            }

            if (phase === "boss" && boss && run && !bossFinishSent && !defeatSent) {
                bossElapsedMs += dt * 1000;
                boss.bobPhase += dt * 1.65;
                boss.hitFlash = Math.max(0, boss.hitFlash - dt);
                if (boss.x > boss.targetX) {
                    boss.x = Math.max(boss.targetX, boss.x - dt * 130);
                }
                boss.y = boss.baseY + Math.sin(boss.bobPhase) * Math.min(72, H * 0.22);

                // Boss escort mobs wave
                if (bossMobsSpawned < run.boss_mobs_count) {
                    const intervalSec = Math.max(1.1, 22 / Math.max(1, run.boss_mobs_count));
                    if (bossElapsedMs >= (bossMobsSpawned + 0.6) * intervalSec * 1000) {
                        spawnMob(true);
                        bossMobsSpawned++;
                    }
                }

                // Boss telegraph & attack
                if (boss.telegraph > 0) {
                    boss.telegraph -= dt;
                    if (boss.telegraph <= 0) {
                        const bx = barrierX();
                        const dy = boss.telegraphTargetY - boss.y;
                        const dx = bx - (boss.x - boss.radius * 0.7);
                        const len = Math.hypot(dx, dy) || 1;
                        const spd = 250;
                        enemyShots.push({
                            x: boss.x - boss.radius * 0.7,
                            y: boss.y,
                            vx: (dx / len) * spd,
                            vy: (dy / len) * spd,
                            r: 11,
                            damage: run.difficulty === "hard" ? 26 : run.difficulty === "normal" ? 22 : 18,
                            hp: (weaponSpec?.base_bullet_damage ?? 15) * 2,
                            hitFlash: 0,
                        });
                        addShake(3.5, 0.12);
                        sfx.playBossShot();
                        spawnParticles(boss.x - boss.radius * 0.7, boss.y, "#f97316", 12, 160, 4);
                        boss.attackTimer = run.difficulty === "hard" ? 2.6 : run.difficulty === "normal" ? 3.1 : 3.6;
                    }
                } else {
                    boss.attackTimer -= dt;
                    if (boss.attackTimer <= 0 && boss.x <= boss.targetX + 4) {
                        boss.telegraph = 1.05;
                        boss.telegraphTargetY = clamp(H * 0.28 + Math.random() * H * 0.44, 40, H - 40);
                        sfx.playBossCharge();
                    }
                }

                // Auto-fire during boss
                const interval = weaponSpec?.base_fire_interval_ms ?? 200;
                fireAccMs += dt * 1000;
                while (fireAccMs >= interval) {
                    fireAccMs -= interval;
                    fireVolley();
                }
            }

            if (phase === "boss_dying" && boss && run && !bossFinishSent) {
                bossElapsedMs += dt * 1000;
                bossCollapseTimer += dt;
                if (Math.random() < (reducedMotion.matches ? 0.2 : 0.7)) {
                    const ox = boss.x + (Math.random() - 0.5) * boss.radius * 1.8;
                    const oy = boss.y + (Math.random() - 0.5) * boss.radius * 1.8;
                    spawnParticles(ox, oy, Math.random() < 0.5 ? "#fde047" : "#f97316", 6, 200, 4);
                }
                const maxDps = bulletsPerShot() * (1000 / (weaponSpec?.base_fire_interval_ms ?? 200)) * (weaponSpec?.base_bullet_damage ?? 15);
                const minFloor = weaponSpec?.boss_min_duration_floor_s ?? 3;
                const minRatio = weaponSpec?.boss_min_duration_ratio ?? 0.75;
                const minBossMs = Math.max(minFloor, (run.boss_hp / maxDps) * minRatio) * 1000;
                if (bossCollapseTimer >= 0.7 && bossElapsedMs >= minBossMs + 250) {
                    bossFinishSent = true;
                    spawnParticles(boss.x, boss.y, "#fbbf24", 34, 280, 5);
                    triggerFinish("victory", pendingBossVictory);
                }
            }

            // Bullets movement & collisions
            const isActiveCombat = phase === "playing" || phase === "boss";
            for (let i = bullets.length - 1; i >= 0; i--) {
                const b = bullets[i];
                b.px = b.x;
                b.py = b.y;
                b.x += b.vx * dt;
                b.y += b.vy * dt;
                b.life -= dt;
                if (b.life <= 0 || b.x > W + 30 || b.x < -30 || b.y < -30 || b.y > H + 30) {
                    bullets.splice(i, 1);
                    continue;
                }
                if (!isActiveCombat) continue;

                let hit = false;
                // Check enemy boss bolts first (interceptable!)
                for (let j = enemyShots.length - 1; j >= 0; j--) {
                    const es = enemyShots[j];
                    if (Math.hypot(b.x - es.x, b.y - es.y) <= es.r + 7) {
                        es.hp -= b.damage;
                        es.hitFlash = 0.08;
                        spawnParticles(b.x, b.y, "#fde047", 4, 110, 2);
                        if (es.hp <= 0) {
                            spawnParticles(es.x, es.y, "#f97316", 12, 170, 3);
                            sfx.playMobExplode("drone");
                            enemyShots.splice(j, 1);
                        } else {
                            sfx.playHit();
                        }
                        hit = true;
                        break;
                    }
                }
                if (hit) { bullets.splice(i, 1); continue; }

                // Check mobs
                for (let j = mobs.length - 1; j >= 0; j--) {
                    const m = mobs[j];
                    if (Math.hypot(b.x - (m.x - (m.lungeOffset || 0)), b.y - m.y) <= m.radius + 6) {
                        m.hp -= b.damage;
                        m.hitFlash = 0.09;
                        if (phase === "playing") stageMobHits += 1;
                        spawnParticles(b.x, b.y, "#7dd3fc", 5, 130, 2.4);
                        if (m.hp <= 0) {
                            const explodeColor = m.kind === "brute" ? "#f97316" : m.kind === "orbiter" ? "#c084fc" : "#34d399";
                            spawnParticles(m.x, m.y, explodeColor, 14, 190, 3.2);
                            sfx.playMobExplode(m.kind);
                            if (phase === "playing") stageMobsKilled += 1;
                            mobs.splice(j, 1);
                        } else {
                            sfx.playHit();
                        }
                        hit = true;
                        break;
                    }
                }
                if (hit) { bullets.splice(i, 1); continue; }

                // Check Boss
                if (phase === "boss" && boss && boss.hp > 0) {
                    if (Math.hypot(b.x - boss.x, b.y - boss.y) <= boss.radius + 6) {
                        boss.hp = Math.max(0, boss.hp - b.damage);
                        boss.hitFlash = 0.08;
                        damageDealtBoss += b.damage;
                        spawnParticles(b.x, b.y, "#fde047", 5, 150, 2.5);
                        bullets.splice(i, 1);
                        if (boss.hp <= 0) {
                            sfx.playBossExplode();
                            pendingBossVictory = {
                                shots_fired: Math.max(1, Math.trunc(bossShotsFired)),
                                damage_dealt_boss: Math.max(run.boss_hp, Math.trunc(damageDealtBoss)),
                                barrier_hp_after: clamp(Math.round(barrierHp), 1, run.barrier_hp),
                            };
                            mobs = [];
                            enemyShots = [];
                            boss.telegraph = 0;
                            bossCollapseTimer = 0;
                            addShake(7, 0.28);
                            spawnFloat(boss.x, boss.y - boss.radius - 10, "BOSS TUMBANG!", "#fde047");
                            setPhase("boss_dying");
                        } else {
                            sfx.playHit();
                        }
                    }
                }
            }

            // Mobs movement & barrier melee attacks with cooldown
            const wallRight = barrierX() + 10;
            for (let i = mobs.length - 1; i >= 0; i--) {
                const m = mobs[i];
                m.hitFlash = Math.max(0, m.hitFlash - dt);
                m.lungeOffset = Math.max(0, (m.lungeOffset || 0) - dt * 36);
                m.phase += dt * 3.4;
                m.rot += dt * (m.kind === "orbiter" ? 2.2 : 0.9);
                if (phase === "playing" || phase === "boss") {
                    const stopX = wallRight + m.radius + 2;
                    if (!m.attacking) {
                        m.x -= m.speed * dt;
                        const dy = m.targetY - m.y;
                        m.y += dy * Math.min(1, dt * 1.4);
                        if (m.kind === "orbiter") m.y += Math.sin(m.phase) * 42 * dt;
                        m.y = clamp(m.y, 34, Math.max(60, H - 34));
                        if (m.x <= stopX) {
                            m.x = stopX;
                            m.attacking = true;
                            m.attackTimer = m.attackCooldown;
                            m.lungeOffset = 9;
                            damageBarrier(m.contactDamage, m.y);
                        }
                    } else {
                        m.x = stopX;
                        m.attackTimer -= dt;
                        if (m.attackTimer <= 0) {
                            m.attackTimer = m.attackCooldown;
                            m.lungeOffset = 9;
                            damageBarrier(m.contactDamage, m.y);
                        }
                    }
                }
            }

            // Enemy boss shots movement
            for (let i = enemyShots.length - 1; i >= 0; i--) {
                const es = enemyShots[i];
                es.hitFlash = Math.max(0, es.hitFlash - dt);
                if (phase === "playing" || phase === "boss") {
                    es.x += es.vx * dt;
                    es.y += es.vy * dt;
                    if (es.x - es.r <= wallRight) {
                        damageBarrier(es.damage, es.y);
                        enemyShots.splice(i, 1);
                    } else if (es.x < -30 || es.y < -30 || es.y > H + 30) {
                        enemyShots.splice(i, 1);
                    }
                }
            }

            // Particles & floating texts (in-place swap-remove compaction)
            for (let i = particles.length - 1; i >= 0; i--) {
                const p = particles[i];
                p.life -= dt;
                if (p.life <= 0) {
                    particles[i] = particles[particles.length - 1];
                    particles.pop();
                    continue;
                }
                p.x += p.vx * dt;
                p.y += p.vy * dt;
                p.vx *= 0.95;
                p.vy *= 0.95;
            }
            for (let i = floats.length - 1; i >= 0; i--) {
                const f = floats[i];
                f.life -= dt;
                if (f.life <= 0) {
                    floats[i] = floats[floats.length - 1];
                    floats.pop();
                    continue;
                }
                f.y -= 28 * dt;
            }

            updateHud();
        }

        function drawMob(m) {
            ctx.save();
            ctx.translate(m.x - (m.lungeOffset || 0), m.y);
            const flash = m.hitFlash > 0;
            const r = m.radius;

            if (m.kind === "drone") {
                // Twin-wing diamond drone with thruster glow
                ctx.fillStyle = flash ? "#ffffff" : "#10b981";
                ctx.strokeStyle = flash ? "#ffffff" : "#a7f3d0";
                ctx.lineWidth = 1.6;
                ctx.beginPath();
                ctx.moveTo(-r * 1.15, 0);
                ctx.lineTo(0, -r * 0.6);
                ctx.lineTo(r * 0.9, -r * 0.95);
                ctx.lineTo(r * 0.55, 0);
                ctx.lineTo(r * 0.9, r * 0.95);
                ctx.lineTo(0, r * 0.6);
                ctx.closePath();
                ctx.fill();
                ctx.stroke();
                ctx.fillStyle = flash ? "#ffffff" : "#022c22";
                ctx.beginPath();
                ctx.arc(-r * 0.15, 0, r * 0.28, 0, Math.PI * 2);
                ctx.fill();
            } else if (m.kind === "crawler") {
                // Segmented armored hexagonal carapace with pincers
                ctx.fillStyle = flash ? "#ffffff" : "#0ea5e9";
                ctx.strokeStyle = flash ? "#ffffff" : "#bae6fd";
                ctx.lineWidth = 1.8;
                ctx.beginPath();
                for (let k = 0; k < 6; k++) {
                    const a = (Math.PI / 3) * k;
                    const px = Math.cos(a) * r;
                    const py = Math.sin(a) * r * 0.85;
                    if (k === 0) ctx.moveTo(px, py);
                    else ctx.lineTo(px, py);
                }
                ctx.closePath();
                ctx.fill();
                ctx.stroke();
                // Pincers facing left
                ctx.strokeStyle = flash ? "#ffffff" : "#e0f2fe";
                ctx.lineWidth = 2.5;
                ctx.beginPath();
                ctx.moveTo(-r * 0.8, -r * 0.4);
                ctx.lineTo(-r * 1.28, -r * 0.15);
                ctx.moveTo(-r * 0.8, r * 0.4);
                ctx.lineTo(-r * 1.28, r * 0.15);
                ctx.stroke();
                ctx.fillStyle = "#fef08a";
                ctx.beginPath();
                ctx.arc(-r * 0.28, -r * 0.22, 2.2, 0, Math.PI * 2);
                ctx.arc(-r * 0.28, r * 0.22, 2.2, 0, Math.PI * 2);
                ctx.fill();
            } else if (m.kind === "orbiter") {
                // Plasma core with 3 orbiting energy shards
                const grad = ctx.createRadialGradient(-2, -2, 1, 0, 0, r * 0.72);
                grad.addColorStop(0, flash ? "#ffffff" : "#f5d0fe");
                grad.addColorStop(0.55, flash ? "#ffffff" : "#a855f7");
                grad.addColorStop(1, "#4c1d95");
                ctx.fillStyle = grad;
                ctx.beginPath();
                ctx.arc(0, 0, r * 0.68, 0, Math.PI * 2);
                ctx.fill();
                for (let k = 0; k < 3; k++) {
                    const a = m.rot + k * ((Math.PI * 2) / 3);
                    const ox = Math.cos(a) * r * 1.02;
                    const oy = Math.sin(a) * r * 1.02;
                    ctx.fillStyle = flash ? "#ffffff" : "#e879f9";
                    ctx.beginPath();
                    ctx.arc(ox, oy, 3.6, 0, Math.PI * 2);
                    ctx.fill();
                }
            } else {
                // Heavy octagonal siege brute
                ctx.fillStyle = flash ? "#ffffff" : "#ea580c";
                ctx.strokeStyle = flash ? "#ffffff" : "#fed7aa";
                ctx.lineWidth = 2.2;
                ctx.beginPath();
                for (let k = 0; k < 8; k++) {
                    const a = (Math.PI / 4) * k + Math.PI / 8;
                    const px = Math.cos(a) * r;
                    const py = Math.sin(a) * r * 0.92;
                    if (k === 0) ctx.moveTo(px, py);
                    else ctx.lineTo(px, py);
                }
                ctx.closePath();
                ctx.fill();
                ctx.stroke();
                ctx.fillStyle = flash ? "#ffffff" : "#7c2d12";
                ctx.fillRect(-r * 0.55, -r * 0.42, r * 0.45, r * 0.84);
                ctx.fillStyle = "#fde047";
                ctx.fillRect(-r * 0.9, -r * 0.25, 4, r * 0.5);
            }

            // Tiny HP bar when damaged
            if (m.hp < m.maxHp) {
                const bw = r * 1.9;
                ctx.fillStyle = "rgb(15 23 42 / 80%)";
                ctx.fillRect(-bw / 2, -r - 8, bw, 4);
                ctx.fillStyle = "#34d399";
                ctx.fillRect(-bw / 2, -r - 8, bw * clamp(m.hp / m.maxHp, 0, 1), 4);
            }
            ctx.restore();
        }

        function drawBoss() {
            if (!boss) return;
            const bx = barrierX();
            // Telegraph laser line
            if (boss.telegraph > 0) {
                const pulse = 0.45 + 0.55 * Math.abs(Math.sin(boss.telegraph * 14));
                ctx.save();
                ctx.strokeStyle = `rgba(248, 113, 113, ${pulse.toFixed(2)})`;
                ctx.lineWidth = 2 + (1 - boss.telegraph) * 4;
                ctx.setLineDash([8, 6]);
                ctx.beginPath();
                ctx.moveTo(boss.x - boss.radius * 0.72, boss.y);
                ctx.lineTo(bx, boss.telegraphTargetY);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.fillStyle = `rgba(248, 113, 113, ${(pulse * 0.55).toFixed(2)})`;
                ctx.beginPath();
                ctx.arc(boss.x - boss.radius * 0.75, boss.y, 10 + (1 - boss.telegraph) * 14, 0, Math.PI * 2);
                ctx.fill();
                ctx.restore();
            }

            ctx.save();
            ctx.translate(boss.x, boss.y);
            const r = boss.radius;
            const flash = boss.hitFlash > 0;

            // Side weapon pods with vents
            ctx.fillStyle = flash ? "#ffffff" : "#334155";
            ctx.strokeStyle = flash ? "#ffffff" : "#f87171";
            ctx.lineWidth = 2;
            ctx.fillRect(-r * 0.62, -r * 1.18, r * 1.0, r * 0.44);
            ctx.strokeRect(-r * 0.62, -r * 1.18, r * 1.0, r * 0.44);
            ctx.fillRect(-r * 0.62, r * 0.74, r * 1.0, r * 0.44);
            ctx.strokeRect(-r * 0.62, r * 0.74, r * 1.0, r * 0.44);
            ctx.fillStyle = "#fde047";
            ctx.fillRect(-r * 0.7, -r * 1.03, r * 0.14, r * 0.14);
            ctx.fillRect(-r * 0.7, r * 0.89, r * 0.14, r * 0.14);

            // Outer armored chassis
            ctx.fillStyle = flash ? "#ffffff" : "#7f1d1d";
            ctx.strokeStyle = flash ? "#ffffff" : "#fca5a5";
            ctx.lineWidth = 2.6;
            ctx.beginPath();
            ctx.moveTo(-r * 1.02, -r * 0.25);
            ctx.lineTo(-r * 0.48, -r * 0.88);
            ctx.lineTo(r * 0.68, -r * 0.75);
            ctx.lineTo(r * 0.98, 0);
            ctx.lineTo(r * 0.68, r * 0.75);
            ctx.lineTo(-r * 0.48, r * 0.88);
            ctx.lineTo(-r * 1.02, r * 0.25);
            ctx.closePath();
            ctx.fill();
            ctx.stroke();

            // Inner glowing reactor core
            const cg = ctx.createRadialGradient(-4, 0, 2, 0, 0, r * 0.48);
            cg.addColorStop(0, "#fef08a");
            cg.addColorStop(0.55, flash ? "#ffffff" : "#ef4444");
            cg.addColorStop(1, "#450a0a");
            ctx.fillStyle = cg;
            ctx.beginPath();
            ctx.arc(-r * 0.08, 0, r * 0.42, 0, Math.PI * 2);
            ctx.fill();

            // Armor jaw plates
            ctx.fillStyle = flash ? "#ffffff" : "#1e293b";
            ctx.fillRect(-r * 1.08, -r * 0.42, r * 0.36, r * 0.24);
            ctx.fillRect(-r * 1.08, r * 0.18, r * 0.36, r * 0.24);

            ctx.restore();
        }

        function drawFrame() {
            const dark = document.documentElement.dataset.ciTheme !== "light";
            ctx.save();
            if (shakeTime > 0 && !reducedMotion.matches) {
                const ox = (Math.random() - 0.5) * shakePower * 2;
                const oy = (Math.random() - 0.5) * shakePower * 2;
                ctx.translate(ox, oy);
            }

            // Atmospheric sky/backdrop
            const bg = ctx.createLinearGradient(0, 0, W, H);
            if (dark) {
                bg.addColorStop(0, "#0b1526");
                bg.addColorStop(0.55, "#102136");
                bg.addColorStop(1, "#181d2f");
            } else {
                bg.addColorStop(0, "#14263b");
                bg.addColorStop(0.6, "#1f3751");
                bg.addColorStop(1, "#2a3347");
            }
            ctx.fillStyle = bg;
            ctx.fillRect(0, 0, W, H);

            // Subtle tactical grid
            ctx.strokeStyle = "rgba(148, 163, 184, 0.08)";
            ctx.lineWidth = 1;
            const step = 42;
            for (let gx = step; gx < W; gx += step) {
                ctx.beginPath();
                ctx.moveTo(gx, 0);
                ctx.lineTo(gx, H);
                ctx.stroke();
            }
            for (let gy = step; gy < H; gy += step) {
                ctx.beginPath();
                ctx.moveTo(0, gy);
                ctx.lineTo(W, gy);
                ctx.stroke();
            }

            // Ambient stars
            const nowSec = performance.now() / 1000;
            stars.forEach((s) => {
                const alpha = s.a * (0.7 + 0.3 * Math.sin(nowSec * 1.6 + s.p));
                ctx.fillStyle = `rgba(226, 232, 240, ${alpha.toFixed(2)})`;
                ctx.beginPath();
                ctx.arc(s.x * W, s.y * H, s.r, 0, Math.PI * 2);
                ctx.fill();
            });

            // Vertical Fortress Barrier
            const bx = barrierX();
            const baseHp = run ? run.barrier_hp : 100;
            const hpRatio = clamp(barrierHp / baseHp, 0, 1);
            const wallW = 20;

            ctx.fillStyle = barrierFlash > 0 ? "#7f1d1d" : "#1e293b";
            ctx.fillRect(bx - wallW / 2, 0, wallW, H);
            const blockCount = 10;
            const bh = H / blockCount;
            for (let i = 0; i < blockCount; i++) {
                const blockCenterY = (i + 0.5) * bh;
                const nearImpact = barrierFlash > 0 && Math.abs(blockCenterY - barrierHitY) < bh * 1.4;
                ctx.fillStyle = nearImpact
                    ? "#ffffff"
                    : barrierFlash > 0
                        ? "#ef4444"
                        : i % 2 === 0 ? "#334155" : "#293548";
                ctx.fillRect(bx - wallW / 2 + 2, i * bh + 2, wallW - 4, bh - 4);
                ctx.strokeStyle = barrierFlash > 0 ? "#fee2e2" : "rgba(148, 163, 184, 0.35)";
                ctx.lineWidth = 1;
                ctx.strokeRect(bx - wallW / 2 + 2, i * bh + 2, wallW - 4, bh - 4);
            }
            // Damage cracks proportional to missing HP
            const damageLevel = 1 - hpRatio;
            if (damageLevel > 0.15) {
                ctx.strokeStyle = damageLevel > 0.6 ? "#fca5a5" : "#94a3b8";
                ctx.lineWidth = 1.6;
                const cracks = Math.ceil(damageLevel * 8);
                for (let c = 0; c < cracks; c++) {
                    const cy = ((c + 0.5) / cracks) * H;
                    ctx.beginPath();
                    ctx.moveTo(bx + wallW / 2 - 1, cy - 6);
                    ctx.lineTo(bx - 1, cy + 2);
                    ctx.lineTo(bx + 4, cy + 9);
                    ctx.stroke();
                }
            }
            // Brief emerald glow right after repair (no permanent shield above barrier_hp)
            if (healFlash > 0) {
                const alpha = clamp(healFlash, 0, 0.7);
                ctx.save();
                ctx.strokeStyle = `rgba(52, 211, 153, ${alpha.toFixed(2)})`;
                ctx.lineWidth = 4;
                ctx.shadowColor = "#34d399";
                ctx.shadowBlur = 12;
                ctx.beginPath();
                ctx.moveTo(bx + wallW / 2 + 6, 8);
                ctx.quadraticCurveTo(bx + wallW / 2 + 16, H * 0.5, bx + wallW / 2 + 6, H - 8);
                ctx.stroke();
                ctx.restore();
            }

            // Defender Guardian & Rotating Weapon
            const t = turretPos();
            ctx.fillStyle = "#0f172a";
            ctx.fillRect(0, t.y - 34, t.x + 8, 68);
            ctx.fillStyle = "#1e293b";
            ctx.strokeStyle = "#475569";
            ctx.lineWidth = 2;
            ctx.beginPath();
            ctx.arc(t.x, t.y, 24, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();

            ctx.save();
            ctx.translate(t.x, t.y);
            ctx.rotate(turretAngle);
            // Twin/quad barrels scale visually with double_shot_level
            const lv = run ? run.double_shot_level : 0;
            const recoilShift = -recoil;
            ctx.fillStyle = "#64748b";
            ctx.fillRect(4 + recoilShift, -7, 26, 14);
            ctx.fillStyle = "#38bdf8";
            ctx.fillRect(10 + recoilShift, -4, 18, 3);
            ctx.fillRect(10 + recoilShift, 1, 18, 3);
            if (lv >= 1) {
                ctx.fillStyle = "#fde68a";
                ctx.fillRect(12 + recoilShift, -10, 14, 3);
                ctx.fillRect(12 + recoilShift, 7, 14, 3);
            }
            if (muzzleFlash > 0) {
                ctx.fillStyle = "rgba(254, 240, 138, 0.92)";
                ctx.beginPath();
                ctx.arc(33 + recoilShift, 0, 9 + lv * 1.5, 0, Math.PI * 2);
                ctx.fill();
            }
            ctx.restore();

            // Guardian helmet/visor core
            ctx.fillStyle = "#0d9488";
            ctx.beginPath();
            ctx.arc(t.x, t.y, 12, 0, Math.PI * 2);
            ctx.fill();
            ctx.fillStyle = "#a7f3d0";
            ctx.beginPath();
            ctx.arc(t.x + 3, t.y - 2, 4.5, 0, Math.PI * 2);
            ctx.fill();

            // Subtle aim guide line
            if (phase === "playing" || phase === "boss") {
                ctx.save();
                ctx.strokeStyle = "rgba(56, 189, 248, 0.2)";
                ctx.lineWidth = 1.2;
                ctx.setLineDash([5, 7]);
                ctx.beginPath();
                ctx.moveTo(t.x + Math.cos(turretAngle) * 32, t.y + Math.sin(turretAngle) * 32);
                ctx.lineTo(aimX, aimY);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.strokeStyle = "rgba(125, 211, 252, 0.65)";
                ctx.lineWidth = 1.5;
                ctx.beginPath();
                ctx.arc(aimX, aimY, 8, 0, Math.PI * 2);
                ctx.stroke();
                ctx.restore();
            }

            // Player projectiles with sharp trails
            bullets.forEach((b) => {
                ctx.strokeStyle = "#38bdf8";
                ctx.lineWidth = 3;
                ctx.beginPath();
                ctx.moveTo(b.px - (b.vx * 0.015), b.py - (b.vy * 0.015));
                ctx.lineTo(b.x, b.y);
                ctx.stroke();
                ctx.fillStyle = "#fef9c3";
                ctx.beginPath();
                ctx.arc(b.x, b.y, 2.8, 0, Math.PI * 2);
                ctx.fill();
            });

            // Boss interceptable plasma bolts
            enemyShots.forEach((es) => {
                ctx.fillStyle = es.hitFlash > 0 ? "#ffffff" : "#f97316";
                ctx.strokeStyle = "#fde68a";
                ctx.lineWidth = 2;
                ctx.beginPath();
                ctx.arc(es.x, es.y, es.r, 0, Math.PI * 2);
                ctx.fill();
                ctx.stroke();
            });

            // Mobs & Boss
            mobs.forEach(drawMob);
            drawBoss();

            // Particles
            particles.forEach((p) => {
                const alpha = clamp(p.life / p.maxLife, 0, 1);
                ctx.globalAlpha = alpha;
                ctx.fillStyle = p.color;
                ctx.beginPath();
                ctx.arc(p.x, p.y, p.size, 0, Math.PI * 2);
                ctx.fill();
            });
            ctx.globalAlpha = 1;

            // Floating labels
            ctx.font = "800 14px system-ui, sans-serif";
            ctx.textAlign = "center";
            floats.forEach((f) => {
                const alpha = clamp(f.life / f.maxLife, 0, 1);
                ctx.globalAlpha = alpha;
                ctx.fillStyle = "#0b1422";
                ctx.fillText(f.text, f.x + 1, f.y + 1);
                ctx.fillStyle = f.color;
                ctx.fillText(f.text, f.x, f.y);
            });
            ctx.globalAlpha = 1;
            ctx.restore();
        }

        function tick(now) {
            if (!root.isConnected || document.hidden) {
                rafId = 0;
                return;
            }
            const dt = clamp((now - lastFrameAt) / 1000, 0, 0.05);
            lastFrameAt = now;
            if (phase === "playing" || phase === "boss" || phase === "boss_dying") {
                updateSimulation(dt);
                drawFrame();
            }
            if (!document.hidden && (phase === "playing" || phase === "boss" || phase === "boss_dying")) {
                rafId = requestAnimationFrame(tick);
            } else {
                rafId = 0;
            }
        }

        function ensureRaf() {
            if (!rafId && !document.hidden && root.isConnected && (phase === "playing" || phase === "boss" || phase === "boss_dying")) {
                lastFrameAt = performance.now();
                rafId = requestAnimationFrame(tick);
            }
        }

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
            if (root.isConnected && (phase === "playing" || phase === "boss" || phase === "boss_dying")) {
                ensureRaf();
            }
        };
        document.addEventListener("visibilitychange", handleVisibilityChange);

        // Pointer aiming (desktop hover auto-aim + mobile drag)
        function updateAimFromEvent(ev) {
            const rect = canvas.getBoundingClientRect();
            const origin = turretPos();
            const sx = rect.width > 0 ? W / rect.width : 1;
            const sy = rect.height > 0 ? H / rect.height : 1;
            aimX = clamp((ev.clientX - rect.left) * sx, origin.x + 12, W);
            aimY = clamp((ev.clientY - rect.top) * sy, 8, H - 8);
        }

        canvas.addEventListener("pointermove", (ev) => {
            if (phase === "playing" || phase === "boss") updateAimFromEvent(ev);
        });
        canvas.addEventListener("pointerdown", (ev) => {
            if (phase === "playing" || phase === "boss") {
                updateAimFromEvent(ev);
                if (canvas.setPointerCapture) {
                    try { canvas.setPointerCapture(ev.pointerId); } catch (_) { /* ignore */ }
                }
            }
        });

        // Wire SFX mute toggle & unlock on first user interaction
        syncSfxUi();
        sfxToggleBtn?.addEventListener("click", () => {
            const nextMuted = !sfx.isMuted();
            sfx.setMuted(nextMuted);
            if (!nextMuted) sfx.unlock();
            syncSfxUi();
            announce(nextMuted ? "Suara efek dimatikan." : "Suara efek diaktifkan.");
        });
        root.addEventListener("pointerdown", handleUnlock, {passive: true});
        root.addEventListener("keydown", handleUnlock, {passive: true});

        // Wire lobby buttons
        cardEls.forEach((card, key) => {
            const btn = card.querySelector("[data-sh-start]");
            btn?.addEventListener("click", () => startGame(key));
        });

        resumeBtn.addEventListener("click", resumeActiveRun);
        resumeAbandonBtn.addEventListener("click", () => { resumeConfirmEl.hidden = false; });
        resumeConfirmNo.addEventListener("click", () => { resumeConfirmEl.hidden = true; });
        resumeConfirmYes.addEventListener("click", async () => {
            if (!activeRun || busy || finishInFlight) return;
            bumpStateVersion();
            busy = true;
            resumeConfirmEl.hidden = true;
            run = {...activeRun};
            showArena();
            await triggerFinish("abandoned");
            busy = false;
        });

        quitBtn.addEventListener("click", () => {
            if (phase === "finishing" || phase === "result" || finishInFlight) return;
            quitConfirmEl.hidden = !quitConfirmEl.hidden;
        });
        quitConfirmNo.addEventListener("click", () => { quitConfirmEl.hidden = true; });
        quitConfirmYes.addEventListener("click", () => {
            quitConfirmEl.hidden = true;
            triggerFinish("abandoned");
        });

        upgradeDoubleBtn.addEventListener("click", () => selectUpgrade("double_shot"));
        upgradeRepairBtn.addEventListener("click", () => selectUpgrade("repair"));

        retryBtn.addEventListener("click", () => {
            if (typeof retryAction === "function") {
                const fn = retryAction;
                retryAction = null;
                fn();
            }
        });
        retryCancelBtn.addEventListener("click", () => returnToLobby());
        resultLobbyBtn.addEventListener("click", () => returnToLobby());

        const resizeObserver = new ResizeObserver(() => {
            if (phase !== "lobby") {
                syncCanvasSize();
                drawFrame();
            }
        });
        resizeObserver.observe(stageEl);

        refreshWhileVisible(
            refreshState,
            () => {
                bumpStateVersion();
                if (rafId) {
                    cancelAnimationFrame(rafId);
                    rafId = 0;
                }
                resizeObserver.disconnect();
                document.removeEventListener("visibilitychange", handleVisibilityChange);
                root.removeEventListener("pointerdown", handleUnlock);
                root.removeEventListener("keydown", handleUnlock);
                sfx.dispose();
            },
            () => phase !== "lobby" || busy
        );
        setPhase("lobby");
        refreshState();
    }

    function mountAdmin() {
        const poolBalanceEl = root.querySelector("[data-sh-pool-balance]");
        const reservedEl = root.querySelector("[data-sh-reserved-pool]");
        const activeRunsEl = root.querySelector("[data-sh-active-runs-count]");
        const availableEl = root.querySelector("[data-sh-available-pool]");
        const mainPoolEl = root.querySelector("[data-sh-main-pool-balance]");
        const gameStatsEl = root.querySelector("[data-sh-game-stats]");
        const roundStatsEl = root.querySelector("[data-sh-round-stats]");
        const transferStatsEl = root.querySelector("[data-sh-transfer-stats]");
        const poolWarningEl = root.querySelector("[data-sh-pool-warning]");
        const poolStatusEl = root.querySelector("[data-sh-pool-status]");
        const poolForms = Array.from(root.querySelectorAll("[data-sh-pool-form]"));

        const configForm = root.querySelector("[data-sh-admin-form]");
        const fieldset = configForm.querySelector("fieldset");
        const reloadBtn = configForm.querySelector("[data-sh-reload]");
        const statusEl = configForm.querySelector("[data-sh-admin-status]");
        const revEl = configForm.querySelector("[data-sh-revision]");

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

        function updateMaxPreview(diff) {
            const card = configForm.querySelector(`[data-sh-admin-diff="${diff}"]`);
            if (!card) return;
            const sc = Number(card.querySelector('[data-field="stage_count"]').value);
            const sr = Number(card.querySelector('[data-field="stage_reward"]').value);
            const br = Number(card.querySelector('[data-field="boss_reward"]').value);
            const preview = card.querySelector("[data-sh-max-preview]");
            if (Number.isInteger(sc) && Number.isInteger(sr) && Number.isInteger(br) && sc >= 0 && sr >= 0 && br >= 0) {
                preview.textContent = `${coin.format(sc * sr + br)} Coin`;
            } else {
                preview.textContent = "—";
            }
        }

        function renderPool(state) {
            poolBalanceEl.textContent = `${coin.format(state.shooter_pool_balance)} Coin`;
            reservedEl.textContent = `${coin.format(state.reserved_pool)} Coin`;
            activeRunsEl.textContent = `${coin.format(state.active_runs_count || 0)} ronde aktif`;
            availableEl.textContent = `${coin.format(state.available_pool)} Coin`;
            mainPoolEl.textContent = typeof state.main_pool_balance === "number"
                ? `${coin.format(state.main_pool_balance)} Coin`
                : "Tidak tersedia";

            const st = state.pool_stats || {};
            const net = st.net || 0;
            const netStr = `${net >= 0 ? "+" : ""}${coin.format(net)}`;
            gameStatsEl.textContent = `Masuk ${coin.format(st.total_in || 0)} · Keluar ${coin.format(st.total_out || 0)} · Bersih ${netStr} Coin`;
            roundStatsEl.textContent = `Mulai ${coin.format(st.rounds_started || 0)} · Menang ${coin.format(st.rounds_victory || 0)} · Kalah ${coin.format(st.rounds_defeat || 0)} · Batal ${coin.format(st.rounds_abandoned || 0)} · Kedaluwarsa ${coin.format(st.rounds_expired || 0)}`;
            transferStatsEl.textContent = `Total Top-Up ${coin.format(st.total_topup || 0)} Coin · Total Tarik ${coin.format(st.total_withdraw || 0)} Coin`;

            const low = Boolean(state.pool_low);
            poolWarningEl.hidden = false;
            poolWarningEl.dataset.low = String(low);
            poolWarningEl.setAttribute("role", low ? "alert" : "status");
            poolWarningEl.textContent = low
                ? `Perhatian: kas tersedia (${coin.format(state.available_pool)} Coin) lebih kecil dari hadiah maksimal tingkat aktif (${coin.format(state.max_active_payout)} Coin). Segera lakukan Top-Up kas.`
                : `Status kas sehat: kas tersedia (${coin.format(state.available_pool)} Coin) mencukupi hadiah maksimal tingkat aktif (${coin.format(state.max_active_payout)} Coin).`;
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
            DIFF_KEYS.forEach((diff) => {
                const cfg = state.difficulties?.[diff];
                const card = configForm.querySelector(`[data-sh-admin-diff="${diff}"]`);
                if (!cfg || !card) return;
                card.querySelector('[data-field="enabled"]').checked = Boolean(cfg.enabled);
                CONFIG_FIELDS.forEach((field) => {
                    const input = card.querySelector(`[data-field="${field}"]`);
                    if (input) input.value = String(cfg[field]);
                });
                updateMaxPreview(diff);
            });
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

        configForm.addEventListener("input", (ev) => {
            dirty = true;
            const card = ev.target.closest("[data-sh-admin-diff]");
            if (card) updateMaxPreview(card.dataset.shAdminDiff);
        });
        configForm.addEventListener("change", (ev) => {
            dirty = true;
            const card = ev.target.closest("[data-sh-admin-diff]");
            if (card) updateMaxPreview(card.dataset.shAdminDiff);
        });
        reloadBtn.addEventListener("click", () => refresh(true));

        poolForms.forEach((pf) => {
            pf.addEventListener("submit", async (ev) => {
                ev.preventDefault();
                if (poolBusy || !csrf) return;
                const action = pf.dataset.shPoolForm;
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

        configForm.addEventListener("submit", async (ev) => {
            ev.preventDefault();
            if (saving || !committed) return;
            const diffsPayload = {};
            for (const diff of DIFF_KEYS) {
                const card = configForm.querySelector(`[data-sh-admin-diff="${diff}"]`);
                const entry = {enabled: Boolean(card.querySelector('[data-field="enabled"]').checked)};
                for (const field of CONFIG_FIELDS) {
                    const input = card.querySelector(`[data-field="${field}"]`);
                    const val = input.valueAsNumber;
                    if (!Number.isInteger(val) || !input.checkValidity()) {
                        setConfigStatus(`Nilai ${DIFF_LABELS[diff]} (${field}) harus berupa bilangan bulat valid sesuai batas.`, "error");
                        input.focus();
                        return;
                    }
                    entry[field] = val;
                }
                if (entry.barrier_repair_amount > entry.barrier_hp) {
                    setConfigStatus(
                        `Nilai ${DIFF_LABELS[diff]}: Pemulihan Benteng (${entry.barrier_repair_amount}) tidak boleh melebihi Batas HP Benteng (${entry.barrier_hp}).`,
                        "error"
                    );
                    card.querySelector('[data-field="barrier_repair_amount"]')?.focus();
                    return;
                }
                diffsPayload[diff] = entry;
            }
            bumpAdminGen();
            saving = true;
            fieldset.disabled = true;
            try {
                const result = await request("/admin/config", {
                    revision: committed.revision,
                    difficulties: diffsPayload,
                });
                dirty = false;
                committed = result;
                applyConfig(result);
                setConfigStatus(`Konfigurasi Pertahanan Benteng tersimpan (revisi ${result.revision}).`, "success");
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

    if (root.dataset.shooterView === "worker") mountWorker();
    else mountAdmin();
})();
