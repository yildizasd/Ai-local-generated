"""
work_portal.py: Antarmuka web mandiri Celeste Work Hub (/work/).

Arsitektur:
- Terpisah dari /bank/ (Celeste Bank) dan /app/ (AI Studio).
- Pekerja masuk menggunakan Kartu Debit Virtual Celeste Bank (16 digit awalan 9999,
  MM/YY, CVV). Hanya token sesi opaque WRKS-... yang disimpan di BrowserState.
- Admin Work Hub masuk menggunakan username & password khusus (work_users.json),
  otomatis disinkronkan ke Celeste Vault (/vault/).
- Mesin Slot Mini memakai animasi gulungan vertikal 3D berhenti berurutan (1→2→3),
  Near-Miss Suspense Reel 3, Confetti emas, audio Web Audio API dengan compressor,
  serta 2 mode Multi-Spin (Putar Otomatis berurutan + tombol Lewati vs Instan).
- Panel Admin 4 Tab: Ekonomi Misi & Event, Visual & Branding (Live Preview),
  Logika & Probabilitas Slot (Kalkulator RTP, CRUD Nominal & Paket Multi-Spin),
  serta Monitoring & Audit.
"""
import base64
import html
import inspect
import json
import secrets
from datetime import datetime
from typing import List, Optional

import gradio as gr

from config import ENABLE_LAN
from shop_service import SHOP_TITLES, confirm_shop, get_shop_snapshot, preview_shop
from account_dropdown import AccountDropdown, account_choices_update
from ui_theme import DARK_MODE_HEAD, UI_ENHANCE_JS, WORK_CSS, WORK_THEME, format_status_html, render_empty_state_html, render_status_html
from work_service import (
    DEFAULT_WORK_SETTINGS,
    WORK_JOBS,
    WorkServiceError,
    MAX_BET_OPTIONS,
    MAX_MULTI_PACKAGES,
    SLOT_RNG_PRESETS,
    admin_add_bet_option,
    admin_add_multi_package,
    admin_remove_bet_option,
    admin_remove_multi_package,
    admin_update_multi_package,
    claim_quick_job,
    compute_slot_rtp_stats,
    get_admin_dashboard_data,
    get_work_browser_state_secret,
    get_work_mission_economy,
    get_work_settings,
    get_worker_snapshot,
    has_work_admin,
    login_work_admin,
    login_worker_with_card,
    logout_work_session,
    refresh_batch_challenge,
    refresh_curate_challenge,
    refresh_quiz_challenge,
    resolve_work_session,
    set_worker_suspension,
    setup_first_work_admin,
    spin_mini_slot,
    submit_batch_code,
    submit_curate_answer,
    submit_quiz_answer,
    update_work_settings,
)

WORK_HOST = "0.0.0.0" if ENABLE_LAN else "127.0.0.1"
WORK_PORT = 7862

MULTI_EXEC_AUTO = "Putar Otomatis"
MULTI_EXEC_INSTANT = "Instan"

SKIN_CHOICES = [
    ("Imperial Gold", "imperial_gold"),
    ("Cyber Neon", "cyber_neon"),
    ("Emerald Royale", "emerald_royale"),
    ("Midnight Obsidian", "midnight_obsidian"),
]
REEL_STYLE_CHOICES = [
    ("Klasik (Ivory)", "classic"),
    ("Metalik Emas", "metallic_gold"),
    ("Neon Glow", "neon_glow"),
]
SPEED_CHOICES = [
    ("Cepat", "fast"),
    ("Normal", "normal"),
    ("Dramatis", "dramatic"),
]
RNG_MODE_CHOICES = [
    ("Fair RNG Alami (0–9)", "fair"),
    ("Custom Win-Rate (%)", "custom"),
]
# IIFE wajib untuk Gradio 6.0: auto-format kartu + engine animasi 3D + Putar Otomatis/Instan + Web Audio + Confetti
WORK_EXTRA_JS = r"""
(() => {
    if (window.__ciWorkPortalBound) return;
    window.__ciWorkPortalBound = true;

    const SOUND_KEY = "celeste_work_slot_sound";
    let audioCtx = null;
    let masterOut = null;
    let noiseBuffer = null;

    const decodeB64Utf8 = (b64) => {
        try {
            const bin = atob(b64 || "");
            const bytes = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
            return new TextDecoder("utf-8").decode(bytes);
        } catch (e) {
            return "";
        }
    };

    const getAudioCtx = () => {
        try {
            if (!audioCtx) {
                const Ctx = window.AudioContext || window.webkitAudioContext;
                if (Ctx) {
                    audioCtx = new Ctx();
                    const comp = audioCtx.createDynamicsCompressor();
                    comp.threshold.setValueAtTime(-14, audioCtx.currentTime);
                    comp.knee.setValueAtTime(18, audioCtx.currentTime);
                    comp.ratio.setValueAtTime(6, audioCtx.currentTime);
                    comp.attack.setValueAtTime(0.004, audioCtx.currentTime);
                    comp.release.setValueAtTime(0.18, audioCtx.currentTime);
                    const mg = audioCtx.createGain();
                    mg.gain.setValueAtTime(0.92, audioCtx.currentTime);
                    mg.connect(comp);
                    comp.connect(audioCtx.destination);
                    masterOut = mg;

                    const len = Math.floor(audioCtx.sampleRate * 0.12);
                    noiseBuffer = audioCtx.createBuffer(1, len, audioCtx.sampleRate);
                    const data = noiseBuffer.getChannelData(0);
                    for (let i = 0; i < len; i++) data[i] = Math.random() * 2 - 1;
                }
            }
            if (audioCtx && audioCtx.state === "suspended") {
                audioCtx.resume().catch(() => {});
            }
        } catch (e) {}
        return audioCtx;
    };

    const isSoundEnabled = (cab) => {
        try {
            const saved = localStorage.getItem(SOUND_KEY);
            if (saved === "1") return true;
            if (saved === "0") return false;
        } catch (e) {}
        return cab ? cab.getAttribute("data-sound-default") !== "0" : true;
    };

    const syncSoundButtons = () => {
        document.querySelectorAll("[data-cw-sound-toggle]").forEach((btn) => {
            const cab = btn.closest(".cw-slot-cabinet");
            const on = isSoundEnabled(cab);
            btn.textContent = on ? "Suara: ON" : "Suara: OFF";
            btn.setAttribute("aria-pressed", on ? "true" : "false");
        });
    };

    const playTone = (freq, durSec, type, gainVal, delaySec, endFreq) => {
        const ctx = getAudioCtx();
        if (!ctx || !masterOut) return;
        try {
            const now = ctx.currentTime + (delaySec || 0);
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = type || "triangle";
            osc.frequency.setValueAtTime(freq, now);
            if (endFreq) osc.frequency.exponentialRampToValueAtTime(endFreq, now + durSec);
            gain.gain.setValueAtTime(0.0001, now);
            gain.gain.linearRampToValueAtTime(gainVal || 0.14, now + 0.01);
            gain.gain.exponentialRampToValueAtTime(0.0001, now + durSec);
            osc.connect(gain);
            gain.connect(masterOut);
            osc.start(now);
            osc.stop(now + durSec + 0.03);
        } catch (e) {}
    };

    const playNoiseClick = (durSec, centerFreq, gainVal, delaySec) => {
        const ctx = getAudioCtx();
        if (!ctx || !masterOut || !noiseBuffer) return;
        try {
            const now = ctx.currentTime + (delaySec || 0);
            const src = ctx.createBufferSource();
            src.buffer = noiseBuffer;
            const filter = ctx.createBiquadFilter();
            filter.type = "bandpass";
            filter.frequency.setValueAtTime(centerFreq || 2200, now);
            filter.Q.setValueAtTime(2.6, now);
            const gain = ctx.createGain();
            gain.gain.setValueAtTime(gainVal || 0.10, now);
            gain.gain.exponentialRampToValueAtTime(0.0001, now + (durSec || 0.03));
            src.connect(filter);
            filter.connect(gain);
            gain.connect(masterOut);
            src.start(now);
            src.stop(now + (durSec || 0.03) + 0.01);
        } catch (e) {}
    };

    const playTick = (intensity) => {
        const k = intensity || 1.0;
        playTone(780 + Math.random() * 190, 0.045, "triangle", 0.16 * k, 0, 390);
        playNoiseClick(0.026, 2400 + Math.random() * 500, 0.12 * k, 0);
    };

    const playReelStop = (idx) => {
        playTone(145 + idx * 24, 0.14, "sine", 0.28, 0, 55);
        playTone(880 + idx * 150, 0.065, "triangle", 0.13, 0.01, 440);
        playNoiseClick(0.035, 1600, 0.14, 0);
    };

    const playSuspense = () => {
        playTone(240, 0.58, "sawtooth", 0.11, 0, 760);
        playTone(360, 0.52, "triangle", 0.09, 0.05, 880);
        playTone(110, 0.10, "sine", 0.22, 0.04, 65);
        playTone(110, 0.10, "sine", 0.22, 0.30, 65);
    };

    const playCoinShower = (count, startDelay) => {
        const base = startDelay || 0.25;
        for (let i = 0; i < count; i++) {
            const d = base + Math.random() * 1.45;
            const f = 2200 + Math.random() * 1600;
            playTone(f, 0.09, "sine", 0.085, d, f * 1.18);
            playTone(f * 1.5, 0.05, "triangle", 0.045, d + 0.01, f * 1.7);
        }
    };

    const playWin = (tier) => {
        if (tier === "mega_jackpot") {
            playTone(90, 0.55, "sine", 0.36, 0, 38);
            playNoiseClick(0.09, 1200, 0.20, 0);
            const fanfare = [523.25, 659.25, 783.99, 1046.5, 1318.5, 1567.98];
            fanfare.forEach((n, i) => {
                playTone(n, 0.26, "sawtooth", 0.13, i * 0.085);
                playTone(n, 0.30, "triangle", 0.20, i * 0.085);
            });
            playCoinShower(22, 0.22);
            [523.25, 659.25, 783.99, 987.77, 1046.5].forEach((n) => playTone(n, 0.95, "triangle", 0.12, 0.58));
            playTone(1046.5, 0.85, "sine", 0.16, 0.62, 1568);
        } else if (tier === "jackpot") {
            playTone(95, 0.42, "sine", 0.30, 0, 44);
            const notes = [523.25, 659.25, 783.99, 1046.5, 1318.5, 1567.98];
            notes.forEach((n, i) => {
                playTone(n, 0.22, "sawtooth", 0.10, i * 0.08);
                playTone(n, 0.26, "triangle", 0.18, i * 0.08);
            });
            playCoinShower(14, 0.24);
            [523.25, 659.25, 783.99, 1046.5].forEach((n) => playTone(n, 0.65, "triangle", 0.11, 0.52));
        } else {
            const notes = [440, 554.37, 659.25, 880];
            notes.forEach((n, i) => {
                playTone(n, 0.18, "triangle", 0.15, i * 0.075);
                playTone(n * 2, 0.10, "sine", 0.06, i * 0.075);
            });
        }
    };

    const playMiss = () => {
        playTone(250, 0.16, "sine", 0.11, 0, 195);
        playTone(180, 0.24, "sine", 0.10, 0.13, 135);
    };

    const spawnConfetti = (cab, tier) => {
        const layer = cab.querySelector(".cw-confetti-layer");
        if (!layer) return;
        layer.innerHTML = "";
        const colors = ["#fbbf24", "#fde047", "#a78bfa", "#22d3ee", "#34d399", "#fb7185"];
        const count = (tier === "mega_jackpot" || tier === "jackpot") ? 40 : 24;
        for (let i = 0; i < count; i++) {
            const p = document.createElement("span");
            p.className = "cw-confetti-piece";
            p.style.left = (4 + Math.random() * 92) + "%";
            p.style.backgroundColor = colors[i % colors.length];
            p.style.animationDuration = (1.1 + Math.random() * 1.15) + "s";
            p.style.animationDelay = (Math.random() * 0.25) + "s";
            p.style.transform = "rotate(" + Math.floor(Math.random() * 360) + "deg)";
            layer.appendChild(p);
        }
        setTimeout(() => { layer.innerHTML = ""; }, 2700);
    };

    const getSpinBtns = () => {
        const hosts = document.querySelectorAll('#cw-slot-spin-btn, .cw-multi-pkg-btn');
        const list = [];
        hosts.forEach((host) => {
            const el = host.tagName === "BUTTON" ? host : host.querySelector("button");
            if (el) list.push({ id: host.id, el });
        });
        return list;
    };

    window.__cwSlotTimers = window.__cwSlotTimers || [];
    const registerSlotTimer = (fn, ms) => {
        const id = setTimeout(() => {
            window.__cwSlotTimers = window.__cwSlotTimers.filter((x) => x !== id);
            fn();
        }, ms);
        window.__cwSlotTimers.push(id);
        return id;
    };
    const clearAllGlobalSlotTimers = () => {
        (window.__cwSlotTimers || []).forEach((id) => clearTimeout(id));
        window.__cwSlotTimers = [];
    };

    const setStatsPending = (pending) => {
        document.querySelectorAll("#cw-worker-stats, #cw-worker-career, #cw-worker-history").forEach((el) => {
            el.classList.toggle("cw-stats-pending", !!pending);
        });
    };

    let __cwPreLockTimer = null;

    let spinLocked = false;
    const lockSpinBtns = () => {
        spinLocked = true;
        setStatsPending(true);
        getSpinBtns().forEach(({ el }) => el.classList.add("cw-btn-spinning"));
    };

    const unlockSpinBtns = () => {
        if (__cwPreLockTimer) {
            clearTimeout(__cwPreLockTimer);
            __cwPreLockTimer = null;
        }
        spinLocked = false;
        setStatsPending(false);
        getSpinBtns().forEach(({ el }) => el.classList.remove("cw-btn-spinning"));
    };

    window.__cwUnlockIfIdle = () => {
        const activeCab = document.querySelector('.cw-slot-cabinet[data-spin-active="1"]');
        if (!activeCab) unlockSpinBtns();
    };

    document.addEventListener("click", (ev) => {
        const spinEl = ev.target?.closest?.("#cw-slot-spin-btn, .cw-multi-pkg-btn");
        if (!spinEl) return;
        if (spinLocked) {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            return;
        }
        if (spinEl.disabled || spinEl.querySelector("button:disabled")) return;
        lockSpinBtns();
        __cwPreLockTimer = setTimeout(unlockSpinBtns, 12000);
    }, true);

    const formatCoinJs = (val) => Number(val).toLocaleString("id-ID") + " Coin";

    const buildChipEl = (r, animate) => {
        const sp = document.createElement("span");
        const isJp = r.tier === "mega_jackpot" || r.tier === "jackpot";
        const isWin = r.pay > 0 && r.tier !== "base";
        sp.className = "cw-rchip" + (isJp ? " cw-rchip-jp" : (isWin ? " cw-rchip-win" : "")) + (animate ? " cw-rchip-anim" : "");
        const dTxt = r.d.join("-");
        let extra = "";
        if (isJp) extra = " ★ +" + r.short_pay;
        else if (r.pay > 0) extra = " +" + r.short_pay;
        sp.textContent = "#" + r.i + " " + dTxt + extra;
        return sp;
    };

    const buildStripNodes = (strip, finalDigit, fillerCount) => {
        strip.innerHTML = "";
        for (let k = 0; k < fillerCount; k++) {
            const c = document.createElement("div");
            c.className = "cw-reel-cell";
            c.textContent = String(Math.floor(Math.random() * 10));
            strip.appendChild(c);
        }
        const f = document.createElement("div");
        f.className = "cw-reel-cell";
        f.textContent = String(finalDigit);
        strip.appendChild(f);
    };

    const runAutoSpinSequence = (cab) => {
        const raw = decodeB64Utf8(cab.getAttribute("data-rounds-b64") || "");
        let payload = null;
        try { payload = JSON.parse(raw); } catch (e) { payload = null; }
        if (!payload || !Array.isArray(payload.rounds) || payload.rounds.length === 0) {
            return runInstantSpin(cab);
        }

        const strips = Array.from(cab.querySelectorAll(".cw-reel-strip"));
        const windows = Array.from(cab.querySelectorAll(".cw-reel-window"));
        const banner = cab.querySelector(".cw-slot-banner");
        const resultPanel = cab.querySelector(".cw-slot-result-panel");
        const skipBtn = cab.querySelector("[data-cw-skip-auto]");
        if (strips.length !== 3 || windows.length !== 3) return;

        const soundOn = isSoundEnabled(cab);
        const confettiOn = cab.getAttribute("data-confetti") === "1";
        const nearMissEn = cab.getAttribute("data-near-miss-enabled") === "1";
        const rounds = payload.rounds;
        const totalN = rounds.length;

        let aborted = false;
        const addTimer = (fn, ms) => registerSlotTimer(() => {
            if (aborted || !cab.isConnected) {
                aborted = true;
                return;
            }
            fn();
        }, ms);
        const clearAllTimers = () => {
            clearAllGlobalSlotTimers();
        };
        clearAllGlobalSlotTimers();

        lockSpinBtns();
        if (skipBtn) skipBtn.classList.add("is-visible");

        // Siapkan HUD progres langsung & area chip ronde
        let chipsBox = null;
        let runPayEl = null;
        let runXpEl = null;
        let runRoundEl = null;
        if (resultPanel) {
            resultPanel.classList.add("cw-result-multi", "is-revealed");
            resultPanel.innerHTML =
                '<div class="cw-result-hud">' +
                '<div class="cw-hud-cell"><div class="cw-hud-label">TERKUMPUL</div><div class="cw-hud-val cw-hud-pos" data-cw-run-pay>0 Coin</div></div>' +
                '<div class="cw-hud-cell"><div class="cw-hud-label">XP</div><div class="cw-hud-val cw-hud-xp" data-cw-run-xp>+0 XP</div></div>' +
                '<div class="cw-hud-cell"><div class="cw-hud-label">RONDE</div><div class="cw-hud-val" data-cw-run-round>0 / ' + totalN + '</div></div>' +
                '</div>' +
                '<div class="cw-round-chips" data-cw-auto-chips></div>';
            runPayEl = resultPanel.querySelector("[data-cw-run-pay]");
            runXpEl = resultPanel.querySelector("[data-cw-run-xp]");
            runRoundEl = resultPanel.querySelector("[data-cw-run-round]");
            chipsBox = resultPanel.querySelector("[data-cw-auto-chips]");
        }

        const finishAll = (wasSkipped) => {
            if (aborted) return;
            aborted = true;
            clearAllTimers();
            if (skipBtn) skipBtn.classList.remove("is-visible");

            strips.forEach((strip, idx) => {
                strip.classList.remove("is-spinning");
                strip.style.transition = "none";
                strip.style.transform = "translateY(0px)";
                buildStripNodes(strip, payload.best_digits[idx], 0);
            });

            const fTier = payload.final_tier || "base";
            const fJp = fTier === "mega_jackpot" || fTier === "jackpot";
            const fWin = fJp || fTier === "straight" || fTier === "double" || fTier === "base";
            windows.forEach((w) => {
                w.classList.remove("cw-reel-suspense", "cw-reel-win", "cw-reel-jackpot", "cw-reel-miss");
                w.classList.add(fJp ? "cw-reel-jackpot" : (fWin ? "cw-reel-win" : "cw-reel-miss"));
            });
            if (fJp) cab.classList.add("cw-slot-jackpot");

            if (banner) {
                banner.textContent = payload.final_banner || "";
                banner.classList.remove("cw-slot-banner-win", "cw-slot-banner-miss");
                banner.classList.add(fWin ? "cw-slot-banner-win" : "cw-slot-banner-miss");
            }

            if (resultPanel) {
                const valNum = payload.total_net_coin;
                const valTxt = valNum > 0 ? "+" + formatCoinJs(valNum) : formatCoinJs(valNum);
                const valCls = fJp ? "cw-hud-val cw-hud-gold" : (valNum > 0 ? "cw-hud-val cw-hud-pos" : (valNum < 0 ? "cw-hud-val cw-hud-neg" : "cw-hud-val"));

                let tagsHtml = "";
                const tags = [];
                if (Array.isArray(payload.badges) && payload.badges.length > 0) {
                    tags.push('<span class="cw-slot-result-badge">Lencana: ' + payload.badges.join(", ") + '</span>');
                }
                if (tags.length > 0) tagsHtml = '<div class="cw-result-tags">' + tags.join("") + '</div>';

                resultPanel.innerHTML =
                    '<div class="cw-result-hud">' +
                    '<div class="cw-hud-cell"><div class="cw-hud-label">HASIL BERSIH</div><div class="' + valCls + '">' + valTxt + '</div></div>' +
                    '<div class="cw-hud-cell"><div class="cw-hud-label">XP</div><div class="cw-hud-val cw-hud-xp">+' + payload.total_xp + ' XP</div></div>' +
                    '<div class="cw-hud-cell"><div class="cw-hud-label">SALDO COIN</div><div class="cw-hud-val">' + payload.final_bal_str + '</div></div>' +
                    '</div>' + tagsHtml + '<div class="cw-round-chips"></div>';
                const cFinal = resultPanel.querySelector(".cw-round-chips");
                rounds.forEach((r) => cFinal.appendChild(buildChipEl(r, false)));
                cFinal.scrollTop = 0;
                resultPanel.classList.add("cw-result-multi", "is-revealed");
            }

            if (wasSkipped && soundOn) {
                if (fWin) playWin(fTier);
                else playMiss();
            }
            if (wasSkipped && confettiOn && fJp) spawnConfetti(cab, fTier);
            unlockSpinBtns();
        };

        if (skipBtn) {
            skipBtn.onclick = (ev) => {
                ev.preventDefault();
                finishAll(true);
            };
        }

        let runningPay = 0;
        let runningXp = 0;
        const playRound = (idx) => {
            if (aborted) return;
            if (idx >= totalN) {
                finishAll(false);
                return;
            }
            const r = rounds[idx];
            const isJp = r.tier === "mega_jackpot" || r.tier === "jackpot";
            const isWin = isJp || r.tier === "straight" || r.tier === "double";
            const nearMiss = r.d[0] === r.d[1] && nearMissEn && isJp;
            const durs = isJp ? [650, 1000, 1450] : [420, 640, 860];
            const counts = isJp ? [12, 18, 28] : [8, 12, 16];

            windows.forEach((w) => w.classList.remove("cw-reel-suspense", "cw-reel-win", "cw-reel-jackpot", "cw-reel-miss"));
            if (banner) {
                banner.classList.remove("cw-slot-banner-win", "cw-slot-banner-miss");
                banner.textContent = "PUTAR OTOMATIS " + r.i + "/" + totalN + "...";
            }

            strips.forEach((strip, sIdx) => {
                buildStripNodes(strip, r.d[sIdx], counts[sIdx]);
                const firstCell = strip.querySelector(".cw-reel-cell");
                const cellH = firstCell && firstCell.offsetHeight > 0 ? firstCell.offsetHeight : 112;
                const finalY = -(counts[sIdx] * cellH);

                strip.style.transition = "none";
                strip.style.transform = "translateY(0px)";
                void strip.offsetHeight;

                strip.classList.add("is-spinning");
                strip.style.transition = `transform ${durs[sIdx]}ms cubic-bezier(0.12, 0.85, 0.18, 1.02)`;
                strip.style.transform = `translateY(${finalY}px)`;

                addTimer(() => {
                    strip.classList.remove("is-spinning");
                    if (soundOn) playReelStop(sIdx);
                }, durs[sIdx]);
            });

            if (soundOn) {
                const startTs = Date.now();
                const tickLoop = () => {
                    if (aborted || Date.now() - startTs >= durs[2] - 70) return;
                    playTick(0.85);
                    addTimer(tickLoop, 90);
                };
                tickLoop();
            }

            if (nearMiss) {
                addTimer(() => {
                    windows[2].classList.add("cw-reel-suspense");
                    if (soundOn) playSuspense();
                }, durs[1]);
            }

            addTimer(() => {
                windows[2].classList.remove("cw-reel-suspense");
                const wCls = isJp ? "cw-reel-jackpot" : (isWin ? "cw-reel-win" : "cw-reel-miss");
                windows.forEach((w) => w.classList.add(wCls));
                if (isJp) cab.classList.add("cw-slot-jackpot");

                if (banner) {
                    banner.textContent = "RONDE " + r.i + "/" + totalN + " • " + r.label;
                    banner.classList.add((isWin || r.tier === "base") ? "cw-slot-banner-win" : "cw-slot-banner-miss");
                }

                runningPay += r.pay;
                runningXp += r.xp;
                if (runPayEl) runPayEl.textContent = "+" + formatCoinJs(runningPay);
                if (runXpEl) runXpEl.textContent = "+" + runningXp + " XP";
                if (runRoundEl) runRoundEl.textContent = r.i + " / " + totalN;
                if (chipsBox) {
                    chipsBox.appendChild(buildChipEl(r, true));
                    chipsBox.scrollTop = chipsBox.scrollHeight;
                }

                if (soundOn) {
                    if (isJp) playWin(r.tier);
                    else if (isWin) playWin("double");
                }
                if (confettiOn && isJp) spawnConfetti(cab, r.tier);

                const pauseMs = isJp ? 980 : 250;
                addTimer(() => playRound(idx + 1), pauseMs);
            }, durs[2] + 60);
        };

        playRound(0);
    };

    const runInstantSpin = (cab) => {
        const strips = Array.from(cab.querySelectorAll(".cw-reel-strip"));
        const windows = Array.from(cab.querySelectorAll(".cw-reel-window"));
        const banner = cab.querySelector(".cw-slot-banner");
        const resultPanel = cab.querySelector(".cw-slot-result-panel");
        const skipBtn = cab.querySelector("[data-cw-skip-auto]");
        if (skipBtn) skipBtn.classList.remove("is-visible");
        if (strips.length !== 3 || windows.length !== 3) return;

        const speed = cab.getAttribute("data-spin-speed") || "normal";
        const speedMap = {
            fast: { durs: [650, 950, 1250], extra: 350 },
            normal: { durs: [1050, 1550, 2100], extra: 650 },
            dramatic: { durs: [1450, 2150, 2950], extra: 950 },
        };
        const cfg = speedMap[speed] || speedMap.normal;
        const nearMiss = cab.getAttribute("data-near-miss") === "1" && cab.getAttribute("data-near-miss-enabled") === "1";
        const durs = [cfg.durs[0], cfg.durs[1], cfg.durs[2] + (nearMiss ? cfg.extra : 0)];
        const tier = cab.getAttribute("data-result-tier") || "base";
        const soundOn = isSoundEnabled(cab);
        const confettiOn = cab.getAttribute("data-confetti") === "1";
        const finalBanner = cab.getAttribute("data-final-banner") || "";
        const isWin = tier === "mega_jackpot" || tier === "jackpot" || tier === "straight" || tier === "double" || tier === "base";
        const isJackpot = tier === "mega_jackpot" || tier === "jackpot";

        clearAllGlobalSlotTimers();
        lockSpinBtns();
        if (resultPanel) resultPanel.classList.remove("is-revealed");

        strips.forEach((strip, idx) => {
            const firstCell = strip.querySelector(".cw-reel-cell");
            const cellH = firstCell && firstCell.offsetHeight > 0 ? firstCell.offsetHeight : 112;
            const steps = Math.max(0, strip.children.length - 1);
            const finalY = -(steps * cellH);

            strip.style.transition = "none";
            strip.style.transform = "translateY(0px)";
            void strip.offsetHeight;

            strip.classList.add("is-spinning");
            strip.style.transition = `transform ${durs[idx]}ms cubic-bezier(0.12, 0.85, 0.18, 1.02)`;
            strip.style.transform = `translateY(${finalY}px)`;

            registerSlotTimer(() => {
                if (!cab.isConnected) return;
                strip.classList.remove("is-spinning");
                if (soundOn) playReelStop(idx);
            }, durs[idx]);
        });

        let stopTicks = false;
        let tickTimeout = null;
        if (soundOn) {
            const startTs = Date.now();
            const totalMs = Math.max(200, durs[2] - 80);
            const scheduleTick = () => {
                if (stopTicks || !cab.isConnected) return;
                const elapsed = Date.now() - startTs;
                if (elapsed >= totalMs) return;
                const progress = Math.min(1, elapsed / totalMs);
                const intensity = 1.0 - progress * 0.28;
                playTick(intensity);
                const nextGap = Math.round(55 + progress * progress * 110);
                tickTimeout = registerSlotTimer(scheduleTick, nextGap);
            };
            scheduleTick();
        }

        if (nearMiss) {
            registerSlotTimer(() => {
                if (!cab.isConnected) return;
                windows[2].classList.add("cw-reel-suspense");
                if (banner) banner.textContent = "HAMPIR KEMBAR 3 — MENUNGGU REEL TERAKHIR...";
                if (soundOn) playSuspense();
            }, durs[1]);
        }

        registerSlotTimer(() => {
            stopTicks = true;
            if (tickTimeout) clearTimeout(tickTimeout);
            if (!cab.isConnected) {
                unlockSpinBtns();
                return;
            }
            windows[2].classList.remove("cw-reel-suspense");

            const winCls = isJackpot ? "cw-reel-jackpot" : (isWin ? "cw-reel-win" : "cw-reel-miss");
            windows.forEach((w) => w.classList.add(winCls));
            if (isJackpot) cab.classList.add("cw-slot-jackpot");

            if (banner) {
                banner.textContent = finalBanner;
                banner.classList.remove("cw-slot-banner-win", "cw-slot-banner-miss");
                banner.classList.add(isWin ? "cw-slot-banner-win" : "cw-slot-banner-miss");
            }
            if (resultPanel) resultPanel.classList.add("is-revealed");

            if (soundOn) {
                if (isWin) playWin(tier);
                else playMiss();
            }
            if (confettiOn && (isJackpot || tier === "straight" || tier === "double")) {
                spawnConfetti(cab, tier);
            }
            unlockSpinBtns();
        }, durs[2] + 90);
    };

    const runSlotSpin = (cab) => {
        const nonce = cab.getAttribute("data-spin-nonce") || "";
        if (!nonce || window.__ciLastSlotNonce === nonce) return;
        window.__ciLastSlotNonce = nonce;
        if (cab.getAttribute("data-spin-active") !== "1") return;

        if (cab.getAttribute("data-multi-exec") === "auto") {
            runAutoSpinSequence(cab);
        } else {
            runInstantSpin(cab);
        }
    };

    const scanSlotCabinets = () => {
        syncSoundButtons();
        const activeCabs = document.querySelectorAll('.cw-slot-cabinet[data-spin-active="1"]');
        if (activeCabs.length === 0 && (window.__cwSlotTimers || []).length > 0 && !__cwPreLockTimer) {
            clearAllGlobalSlotTimers();
            unlockSpinBtns();
        }
        document.querySelectorAll(".cw-slot-cabinet[data-spin-nonce]").forEach((cab) => {
            if (cab.getAttribute("data-spin-active") === "1") {
                runSlotSpin(cab);
            }
        });
    };

    document.addEventListener("input", (ev) => {
        const el = ev.target;
        if (!el || el.tagName !== "INPUT") return;

        if (el.closest(".cw-card-num-field")) {
            const digits = el.value.replace(/\D/g, "").slice(0, 16);
            const formatted = digits.replace(/(\d{4})(?=\d)/g, "$1 ").trim();
            if (el.value !== formatted) el.value = formatted;
            return;
        }
        if (el.closest(".cw-card-exp-field")) {
            const digits = el.value.replace(/\D/g, "").slice(0, 4);
            const formatted = digits.length > 2 ? digits.slice(0, 2) + "/" + digits.slice(2) : digits;
            if (el.value !== formatted) el.value = formatted;
            return;
        }
        if (el.closest(".cw-card-cvv-field")) {
            const digits = el.value.replace(/\D/g, "").slice(0, 3);
            if (el.value !== digits) el.value = digits;
        }
    });

    document.addEventListener("click", (ev) => {
        const sBtn = ev.target.closest("[data-cw-sound-toggle]");
        if (sBtn) {
            ev.preventDefault();
            const cab = sBtn.closest(".cw-slot-cabinet");
            const next = !isSoundEnabled(cab);
            try { localStorage.setItem(SOUND_KEY, next ? "1" : "0"); } catch (e) {}
            if (next) playTone(660, 0.08, "triangle", 0.14, 0, 880);
            syncSoundButtons();
        }
    });


    const tickCooldowns = () => {
        const now = performance.now();
        document.querySelectorAll("[data-cw-seconds]").forEach((el) => {
            el.cwDeadline ??= now + Number(el.dataset.cwSeconds) * 1000;
            const label = String(Math.max(0, Math.ceil((el.cwDeadline - now) / 1000)));
            if (el.textContent !== label) el.textContent = label;
        });
    };

    const startObserver = () => {
        if (!document.body) return;
        let scheduled = false;
        const obs = new MutationObserver(() => {
            if (scheduled) return;
            scheduled = true;
            requestAnimationFrame(() => {
                scheduled = false;
                scanSlotCabinets();
            });
        });
        obs.observe(document.body, { childList: true, subtree: true });
        scanSlotCabinets();
        setInterval(tickCooldowns, 250);
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", startObserver, { once: true });
    } else {
        startObserver();
    }
})();
"""

WORK_JS = UI_ENHANCE_JS + "\n" + WORK_EXTRA_JS


# ═══════════════════════════════════════════════════════════════
# HELPER RENDER HTML, TABEL & DINAMIS BUTTON
# ═══════════════════════════════════════════════════════════════

def _fmt_time(iso_str: str) -> str:
    if not iso_str:
        return "-"
    try:
        return datetime.fromisoformat(iso_str).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(iso_str)



def _coin(amount: int) -> str:
    return f"{int(amount):,}".replace(",", ".") + " Coin"


def _signed_coin(amount: int) -> str:
    return ("+" if amount > 0 else "") + _coin(amount)


def _valid_choice(choices, selected):
    return selected if type(selected) in (int, str) and any(selected == value for _, value in choices) else None


def _bet_choices(settings: dict, minimum: int = 1) -> list:
    return [(_coin(amount), amount) for amount in settings["slot_bet_options"] if amount >= minimum]


def _package_choices(settings: dict, minimum: Optional[int] = None) -> list:
    return [
        (f"{pkg['count']}× • {_coin(pkg['price_coin'])}" + (" [Nonaktif]" if not pkg["enabled"] else ""), pkg["id"])
        for pkg in settings["slot_multi_packages"]
        if minimum is None or (pkg["enabled"] and pkg["price_coin"] >= pkg["count"] * minimum)
    ]


def _find_package(settings: dict, package_id: Optional[str]) -> Optional[dict]:
    return next((pkg for pkg in settings["slot_multi_packages"] if pkg["id"] == package_id), None)


def _slot_button_updates(snap: dict, bet, package_id) -> tuple:
    settings = snap["settings"]
    balance = snap["celeste_coin"]
    limit = settings["slot_daily_spin_limit"]
    allowed = not settings["slot_maintenance"]
    spins_left = max(0, limit - snap["daily"]["slot_spins"]) if limit else float("inf")
    pkg = _find_package(settings, package_id)
    return (
        gr.update(
            value=settings["slot_button_text"],
            interactive=allowed and bet is not None and balance >= bet and spins_left >= 1,
        ),
        gr.update(interactive=allowed and pkg is not None and balance >= pkg["price_coin"] and spins_left >= pkg["count"]),
    )


def _slot_controls(snap: dict, bet=None, package_id=None) -> tuple:
    settings = snap["settings"]
    minimum = snap["min_bet_coin"]
    bets = _bet_choices(settings, minimum)
    packages = _package_choices(settings, minimum)
    bet = _valid_choice(bets, bet)
    package_id = _valid_choice(packages, package_id)
    return (
        account_choices_update(bets, bet),
        account_choices_update(packages, package_id),
        *_slot_button_updates(snap, bet, package_id),
    )


def _render_admin_bets_html(settings: dict) -> str:
    return '<div class="cw-admin-chips">' + "".join(
        f'<span class="cw-admin-chip">{label}</span>' for label, _ in _bet_choices(settings)
    ) + '</div>'


def _format_admin_multi_rows(settings: dict) -> list:
    rows = []
    for pkg in settings["slot_multi_packages"]:
        low, remainder = divmod(pkg["price_coin"], pkg["count"])
        per_spin = f"{low}–{low + 1} Coin" if remainder else _coin(low)
        rows.append([
            pkg["id"], str(pkg["count"]), _coin(pkg["price_coin"]), per_spin,
            "AKTIF" if pkg["enabled"] else "NONAKTIF",
        ])
    return rows


def _render_topbar_html(settings: dict) -> str:
    title = html.escape(str(settings.get("portal_title", "CELESTE WORK HUB")))
    tagline = html.escape(str(settings.get("portal_tagline", "")))
    return f"""
        <div class="ci-topbar">
            <div class="ci-brand-group">
                <div class="ci-brand-row">
                    <span class="ci-brand-name">{title}</span>
                    <span class="ci-brand-tag">Portal Kerja &amp; Bonus</span>
                </div>
                <p class="ci-brand-sub">{tagline}</p>
            </div>
            <div class="ci-nav-actions">
                <button type="button" class="ci-theme-btn" data-ci-theme-toggle aria-label="Beralih ke mode terang">
                    <span class="ci-theme-icon"></span>
                    <span class="ci-theme-label">Mode Terang</span>
                </button>
                <a class="ci-nav-link ci-nav-link-outline" href="/bank/">Celeste Bank</a>
                <a class="ci-nav-link ci-nav-link-outline" href="/app/">AI Studio</a>
            </div>
        </div>
        <div class="ci-notice-banner">
            <span class="ci-notice-banner-text">
                <strong>AUTENTIKASI KARTU DEBIT VIRTUAL</strong> &mdash; Pekerja masuk dengan kartu simulasi <code>9999...</code> dari <code>/bank/</code>. Nomor kartu &amp; CVV <strong>tidak pernah</strong> disimpan oleh Work Hub.
            </span>
        </div>
    """


def _render_event_banner_html(snap: dict) -> str:
    banner = str(snap.get("event_banner", "") or "").strip()
    if not banner:
        return ""
    return f"""
    <div class="cw-event-banner">
        <span class="cw-event-badge">PENGUMUMAN</span>
        <span class="cw-event-text">{html.escape(banner)}</span>
    </div>
    """


def _render_career_html(snap: dict) -> str:
    rank = snap["rank"]
    streak = int(snap.get("streak_days", 0))
    next_note = (
        f"Menuju {html.escape(rank['next_title'])} ({rank['xp']:,} / {rank['next_xp']:,} XP)".replace(",", ".")
        if rank["level"] < 6
        else f"Pangkat Tertinggi Tercapai ({rank['xp']:,} XP)".replace(",", ".")
    )
    return f"""
    <div class="cw-career-hero">
        <div class="cw-career-top">
            <div class="cw-rank-group">
                <span class="cw-rank-pill">Level {int(rank['level'])}</span>
                <span class="cw-rank-title">{html.escape(rank['title'])}</span>
                <span class="cw-xp-pill">{rank['xp']:,} XP</span>
            </div>
            <span class="cw-streak-pill">Streak Kerja: {streak} Hari</span>
        </div>
        <div class="cw-xp-meta">
            <span>Progres XP Karier</span>
            <span>{next_note} ({rank['progress_pct']:g}%)</span>
        </div>
        <div class="cw-xp-track">
            <div class="cw-xp-fill" style="width: {rank['progress_pct']}%;"></div>
        </div>
    </div>
    """



MISSION_TABS = {
    "tugas_cepat": "Tugas Cepat",
    "kurasi_prompt": "Kurasi Prompt AI",
    "kuis_kreatif": "Kuis Kreatif",
    "verifikasi_batch": "Verifikasi Kode Batch",
}


def _render_worker_stats_html(snap: dict) -> str:
    return f"""
    <div class="cw-stats-grid">
        <div class="cw-stat-card">
            <div class="cw-stat-label">Saldo Celeste Coin</div>
            <div class="cw-stat-value">{_coin(snap['celeste_coin'])}</div>
        </div>
        <div class="cw-stat-card cw-stat-card-violet">
            <div class="cw-stat-label">Hadiah Misi Hari Ini</div>
            <div class="cw-stat-value">{snap['daily']['reward_coin']}/{snap['daily_cap_coin']} Coin</div>
            <div class="cw-stat-sub">Total hadiah karier {_coin(snap['total_reward_coin'])}</div>
        </div>
    </div>
    """


def _countdown(seconds: int) -> str:
    return f'<span data-cw-seconds="{int(seconds)}">{int(seconds)}</span> detik'


def _mission_status(snap: dict, tab: str) -> str:
    rule = snap["tab_rules"][tab]
    daily = snap["daily"]
    maximum = rule["max_per_day"]
    remaining = max(0, maximum - daily["completed"].get(tab, 0))
    details = [
        f"Sisa kuota {remaining}/{maximum}",
        f"Hadiah {_coin(rule['reward_coin'])}",
        f"Biaya {_coin(rule['cost_coin'])}",
    ]
    if "max_skips_per_day" in rule:
        cap = rule["max_skips_per_day"]
        skips = max(0, cap - daily["skips"].get(tab, 0))
        details.append(f"Sisa lewati {skips}/{cap}")
    timers = snap["seconds_remaining"]
    if tab == "tugas_cepat":
        details.append(f"Cooldown {rule['cooldown_seconds']} detik · sisa {_countdown(timers['quick_cooldown'])}")
    if tab == "verifikasi_batch":
        details.extend((
            f"Jeda minimum {rule['min_completion_seconds']} detik · sisa {_countdown(timers['batch_minimum'])}",
            f"Cooldown percobaan {rule['rate_limit_seconds']} detik · sisa {_countdown(timers['batch_cooldown'])}",
        ))
    return " &bull; ".join(details)


def _slot_status(snap: dict) -> str:
    settings = snap["settings"]
    limit = settings["slot_daily_spin_limit"]
    left = f"{max(0, limit - snap['daily']['slot_spins'])}/{limit}" if limit else "tanpa batas"
    cooldown = _countdown(snap["seconds_remaining"]["slot_cooldown"])
    return f"Sisa putaran {left} &bull; Cooldown tersisa {cooldown}"


def _render_worker_quotas(snap: dict) -> str:
    rows = [f"<li><strong>Slot Mini</strong> · {_slot_status(snap)}</li>"]
    rows.extend(f"<li><strong>{title}</strong> · {_mission_status(snap, tab)}</li>" for tab, title in MISSION_TABS.items())
    return f'<div class="cw-ctrl-note"><ul>{"".join(rows)}</ul></div>'


def _build_reel_strip_html(final_digit: int, filler_count: int) -> str:
    cells = [str(secrets.randbelow(10)) for _ in range(filler_count)]
    cells.append(str(final_digit))
    return "".join(f'<div class="cw-reel-cell">{html.escape(c)}</div>' for c in cells)



def _render_result_summary_html(spin_result: dict) -> str:
    net = spin_result["net_coin"]
    is_jackpot = spin_result["tier"] in ("mega_jackpot", "jackpot")
    color = "cw-hud-gold" if is_jackpot else ("cw-hud-pos" if net > 0 else "cw-hud-neg" if net < 0 else "")
    badges = spin_result.get("new_badge_titles") or []
    tags = (
        f'<div class="cw-result-tags"><span class="cw-slot-result-badge">Lencana: {html.escape(", ".join(badges))}</span></div>'
        if badges else ""
    )
    chips = []
    if spin_result["spin_count"] > 1:
        for result in spin_result["rounds"]:
            digits = "-".join(str(digit) for digit in result["digits"])
            payout = result["payout_coin"]
            tier = result["tier"]
            style = "cw-rchip-jp" if tier in ("mega_jackpot", "jackpot") else ("cw-rchip-win" if payout else "")
            label = f" +{_coin(payout)}" if payout else ""
            chips.append(f'<span class="cw-rchip {style}">#{result["index"]} {digits}{label}</span>')
    rounds = f'<div class="cw-round-chips">{"".join(chips)}</div>' if chips else ""
    return f"""
    <div class="cw-result-hud">
        <div class="cw-hud-cell"><div class="cw-hud-label">HASIL BERSIH</div><div class="cw-hud-val {color}">{_signed_coin(net)}</div></div>
        <div class="cw-hud-cell"><div class="cw-hud-label">XP</div><div class="cw-hud-val cw-hud-xp">+{spin_result['xp_gained']} XP</div></div>
        <div class="cw-hud-cell"><div class="cw-hud-label">SALDO COIN</div><div class="cw-hud-val">{_coin(spin_result['celeste_coin'])}</div></div>
    </div>
    {tags}{rounds}
    """


def _encode_auto_rounds_b64(spin_result: dict) -> str:
    payload = {
        "total_net_coin": spin_result["net_coin"],
        "total_xp": spin_result["xp_gained"],
        "final_bal_str": _coin(spin_result["celeste_coin"]),
        "final_banner": spin_result["tier_label"],
        "final_tier": spin_result["tier"],
        "best_digits": spin_result["digits"],
        "badges": spin_result.get("new_badge_titles") or [],
        "rounds": [
            {
                "i": result["index"],
                "d": result["digits"],
                "tier": result["tier"],
                "label": result["tier_label"],
                "pay": result["payout_coin"],
                "xp": result["xp_gained"],
                "short_pay": _coin(result["payout_coin"]),
            }
            for result in spin_result["rounds"]
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def _render_slot_machine_html(
    settings: dict,
    spin_result: Optional[dict] = None,
    worker_snap: Optional[dict] = None,
    is_preview: bool = False,
    multi_exec: str = MULTI_EXEC_INSTANT,
) -> str:
    skin = str(settings.get("slot_skin", "imperial_gold"))
    reel_style = str(settings.get("slot_reel_style", "classic"))
    custom_accent = str(settings.get("slot_custom_accent", "") or "").strip()
    inline_style = f' style="--cw-cab-accent: {html.escape(custom_accent)};"' if custom_accent else ""
    slot_title = html.escape(str(settings.get("slot_title", "CELESTE MINI SLOT • 3-REEL ANGKA ACAK")))
    speed = str(settings.get("slot_spin_speed", "normal"))
    confetti = "1" if settings.get("slot_confetti_enabled", True) else "0"
    near_miss_en = "1" if settings.get("slot_near_miss_enabled", True) else "0"
    sound_def = "1" if settings.get("slot_sound_default", True) else "0"

    maint_html = ""
    if settings.get("slot_maintenance", False) and not is_preview:
        maint_msg = html.escape(str(settings.get("slot_maintenance_msg", "Mesin Slot Mini sedang dalam pemeliharaan.")))
        maint_html = f'<div class="cw-maint-box"><strong>MAINTENANCE SLOT MINI:</strong> {maint_msg}</div>'

    pills_html = []
    if worker_snap:
        lim = int(worker_snap.get("slot_daily_spin_limit", 0))
        if lim > 0:
            used = int(worker_snap.get("slot_spins_today", 0))
            pills_html.append(f'<span class="cw-limit-pill">Spin Hari Ini: {used}/{lim}</span>')
    pills_html.append('<button type="button" class="cw-skip-btn" data-cw-skip-auto>Lewati ke Hasil ⏭</button>')
    pills_html.append('<button type="button" class="cw-sound-btn" data-cw-sound-toggle aria-pressed="true">Suara: ON</button>')

    is_auto_multi = bool(
        spin_result and not is_preview
        and int(spin_result.get("spin_count", 1)) > 1
        and multi_exec == MULTI_EXEC_AUTO
    )
    exec_attr = "auto" if is_auto_multi else "instant"

    if spin_result and not is_preview:
        digits = spin_result["digits"]
        near_miss = spin_result["tier"] in ("mega_jackpot", "jackpot")
        nonce = html.escape(str(spin_result["spin_nonce"]))
        tier = html.escape(str(spin_result["tier"]))
        final_banner = html.escape(str(spin_result["tier_label"]))
        counts = (14, 20, 34 if near_miss else 26)
        reels_html = "".join(
            f'<div class="cw-reel-window cw-rstyle-{html.escape(reel_style)}">'
            f'<div class="cw-reel-strip">{_build_reel_strip_html(digits[i], counts[i])}</div>'
            f'</div>'
            for i in range(3)
        )
        rounds_attr = f' data-rounds-b64="{_encode_auto_rounds_b64(spin_result)}"' if is_auto_multi else ""
        data_attrs = (
            f' data-spin-active="1" data-spin-nonce="{nonce}" data-spin-speed="{html.escape(speed)}"'
            f' data-multi-exec="{exec_attr}"{rounds_attr}'
            f' data-near-miss="{"1" if near_miss else "0"}" data-near-miss-enabled="{near_miss_en}"'
            f' data-confetti="{confetti}" data-sound-default="{sound_def}"'
            f' data-result-tier="{tier}" data-final-banner="{final_banner}"'
        )
        banner_txt = "MEMUTAR OTOMATIS..." if is_auto_multi else "MEMUTAR REEL..."
        panel_cls = "cw-slot-result-panel cw-result-multi" if int(spin_result.get("spin_count", 1)) > 1 else "cw-slot-result-panel"
        result_panel = f'<div class="{panel_cls}">{_render_result_summary_html(spin_result)}</div>'
    else:
        reels_html = "".join(
            f'<div class="cw-reel-window cw-rstyle-{html.escape(reel_style)}">'
            f'<div class="cw-reel-strip"><div class="cw-reel-cell">7</div></div>'
            f'</div>'
            for _ in range(3)
        )
        data_attrs = (
            f' data-spin-active="0" data-multi-exec="{exec_attr}" data-sound-default="{sound_def}"'
            f' data-confetti="{confetti}" data-near-miss-enabled="{near_miss_en}"'
        )
        banner_txt = "PRATINJAU KABINET" if is_preview else "SIAP DIPUTAR — PILIH TARUHAN ATAU PAKET"
        result_panel = (
            '<div class="cw-slot-result-panel"></div>'
            if is_preview
            else '<div class="cw-slot-result-panel is-revealed"><div class="cw-result-idle-note">Hasil putaran &amp; rincian multi-spin akan tampil di sini.</div></div>'
        )

    preview_cls = " cw-slot-preview" if is_preview else ""
    cab_html = f"""
    {maint_html}
    <div class="cw-slot-cabinet cw-skin-{html.escape(skin)}{preview_cls}"{inline_style}{data_attrs}>
        <div class="cw-confetti-layer"></div>
        <div class="cw-slot-topbar">
            <div class="cw-slot-head">{slot_title}</div>
            <div class="cw-slot-pills">{"".join(pills_html)}</div>
        </div>
        <div class="cw-slot-stage">
            <div class="cw-payline"></div>
            <div class="cw-slot-reels">{reels_html}</div>
        </div>
        <div class="cw-slot-banner">{banner_txt}</div>
        {result_panel}
    </div>
    """

    if is_preview:
        return cab_html


    payouts = (
        ("7 - 7 - 7 (Mega)", "mega"), ("3 Kembar (Triple)", "triple"),
        ("Berurutan (Straight)", "straight"), ("2 Kembar (Double)", "double"),
    )
    items = "".join(
        f'<div class="cw-payout-item"><strong>{label}</strong><span>{settings[f"slot_bet_{key}_mult"]}× taruhan Coin</span></div>'
        for label, key in payouts
    )
    return cab_html + f"""
    <details class="cw-payout-details">
        <summary class="cw-payout-summary">Lihat Tabel Hadiah</summary>
        <div class="cw-payout-grid">
            {items}
            <div class="cw-payout-item"><strong>Kombinasi lainnya</strong><span>0 Coin</span></div>
        </div>
    </details>
    """


def _render_rtp_card_html(settings: dict) -> str:
    try:
        stats = compute_slot_rtp_stats(settings)
    except WorkServiceError:
        return render_status_html("danger", "Parameter RNG tidak valid. RTP wajib 85%–90%.")
    valid = stats["rtp_valid"]
    rtp_cls = "cw-rtp-metric cw-rtp-good" if valid else "cw-rtp-metric cw-rtp-warn"
    guard = "RTP memenuhi batas 85%–90%." if valid else "RTP di luar batas 85%–90%. Pengaturan ini tidak dapat disimpan."
    mode_txt = "Fair RNG Alami (0–9 Seragam)" if stats["rng_mode"] == "fair" else "Custom Win-Rate (%)"
    return f"""
    <div class="cw-rtp-box">
        <strong>Kalkulator Matematika &amp; Estimasi RTP &mdash; {html.escape(mode_txt)}</strong>
        <div class="cw-rtp-grid">
            <div class="{rtp_cls}"><span>Estimasi RTP (Bet)</span><strong>{stats['bet_rtp_pct']:g}%</strong></div>
            <div class="cw-rtp-metric"><span>House Edge</span><strong>{stats['house_edge_pct']:g}%</strong></div>
            <div class="cw-rtp-metric"><span>Win Rate Total</span><strong>{stats['win_rate_pct']:g}%</strong></div>
            <div class="cw-rtp-metric"><span>Zonk / Base Rate</span><strong>{stats['miss_rate_pct']:g}%</strong></div>
        </div>
        <div class="cw-rtp-note">
            Mega 7-7-7: <strong>{stats['p_mega_pct']:g}%</strong> &bull;
            Triple: <strong>{stats['p_triple_pct']:g}%</strong> &bull;
            Straight: <strong>{stats['p_straight_pct']:g}%</strong> &bull;
            Double: <strong>{stats['p_double_pct']:g}%</strong>
            <p>{guard} Pity nonaktif.</p>
        </div>
    </div>
    """



def _render_quick_job_card_html(job: dict) -> str:
    return f"""
    <div class="cw-job-card">
        <div class="cw-job-head">
            <div class="cw-job-title">{html.escape(job['title'])}</div>
            <div class="cw-job-badge">{html.escape(job['badge'])}</div>
        </div>
        <div class="cw-job-desc">{html.escape(job['desc'])}</div>
        <div class="cw-job-footer">
            <span class="cw-job-reward">+{_coin(job['reward_coin'])}</span>
            <span class="cw-xp-pill">+{int(job['xp'])} XP</span>
        </div>
    </div>
    """


def _render_choice_mission(snap: dict, mission: str, tab: str, title: str, prompt: str) -> str:
    challenge = snap[f"{mission}_challenge"]
    options = "".join(
        f'<div class="cw-prompt-choice"><span class="cw-opt-tag">{html.escape(option["label"])}</span>'
        f'{html.escape(option["text"])}</div>'
        for option in challenge["options"]
    )
    return f"""
    <div class="cw-brief-box">
        <div class="cw-job-head">
            <div class="cw-brief-title">{html.escape(title)}</div>
            <span class="cw-xp-pill">+{snap[f'{mission}_xp']} XP</span>
        </div>
        <p class="cw-brief-text">{html.escape(prompt)}</p>
        <div class="cw-option-list">{options}</div>
        <p class="cw-ctrl-note">{_mission_status(snap, tab)}</p>
    </div>
    """


def _render_batch_html(snap: dict) -> str:
    challenge = snap["batch_challenge"]
    if "code_png_b64" in challenge:
        picture = (
            f'<img src="data:image/png;base64,{html.escape(challenge["code_png_b64"], quote=True)}"'
            ' alt="Gambar kode verifikasi batch" width="408" height="96" style="max-width:100%;height:auto">'
        )
    else:
        picture = html.escape(challenge["code"])
    return f"""
    <div class="cw-batch-ticket">
        <div class="cw-batch-meta">
            Node {html.escape(challenge['node_id'])} &bull; {html.escape(challenge['model'])} &bull;
            {challenge['frames']} Frame &bull; +{snap['batch_xp']} XP
        </div>
        <div class="cw-batch-code">{picture}</div>
        <div class="cw-batch-hint">{_mission_status(snap, 'verifikasi_batch')}</div>
    </div>
    """


def _render_badges_html(snap: dict) -> str:
    cards = []
    for b in snap.get("badges", []):
        unlocked = bool(b.get("unlocked"))
        card_cls = "cw-badge-card" if unlocked else "cw-badge-card cw-badge-locked"
        pill_cls = "cw-badge-pill" if unlocked else "cw-badge-pill cw-badge-pill-locked"
        pill_txt = "TERBUKA" if unlocked else "TERKUNCI"
        cards.append(
            f'<div class="{card_cls}">'
            f'<div class="cw-badge-top">'
            f'<span class="cw-badge-title">{html.escape(b["title"])}</span>'
            f'<span class="{pill_cls}">{pill_txt}</span>'
            f'</div>'
            f'<div class="cw-badge-desc">{html.escape(b["desc"])}</div>'
            f'</div>'
        )
    return f'<div class="cw-badge-grid">{"".join(cards)}</div>'



def _format_activity_rows(items: List[dict], *, audit: bool = False) -> list:
    rows = []
    for item in items:
        net = item.get("net_coin")
        rows.append([
            _fmt_time(item.get("time", "")),
            *([str(item.get("worker", ""))] if audit else []),
            str(item.get("category", "")),
            str(item.get("title", "")),
            _signed_coin(net) if net is not None else "—",
            f"+{int(item.get('xp', 0))} XP",
        ])
    return rows


def _render_admin_stats_html(data: dict) -> str:
    stats = data["stats"]
    workers = data["workers"]
    balance = sum(worker["celeste_coin"] for worker in workers)
    today = sum(worker["earned_today_coin"] for worker in workers)
    return f"""
    <div class="cw-stats-grid">
        <div class="cw-stat-card">
            <div class="cw-stat-label">Pekerja Terdaftar</div>
            <div class="cw-stat-value">{stats['worker_count']} orang</div>
            <div class="cw-stat-sub">Ditangguhkan {stats['suspended_count']}</div>
        </div>
        <div class="cw-stat-card">
            <div class="cw-stat-label">Total Saldo Coin</div>
            <div class="cw-stat-value">{_coin(balance)}</div>
            <div class="cw-stat-sub">Total Coin Hari Ini {_coin(today)}</div>
        </div>
        <div class="cw-stat-card cw-stat-card-violet">
            <div class="cw-stat-label">Hasil Bersih Slot Mini</div>
            <div class="cw-stat-value">{_signed_coin(stats['slot_net_house_coin'])}</div>
            <div class="cw-stat-sub">Taruhan {_coin(stats['total_slot_bet_coin'])} &bull; Hadiah {_coin(stats['total_slot_payout_coin'])}</div>
        </div>
        <div class="cw-stat-card cw-stat-card-violet">
            <div class="cw-stat-label">Aktivitas Slot Global</div>
            <div class="cw-stat-value">{stats['total_slot_spins']} spin</div>
            <div class="cw-stat-sub">Jackpot {stats['total_slot_jackpots']} kali</div>
        </div>
    </div>
    """


def _format_admin_workers_rows(workers: List[dict], daily_cap: int) -> list:
    rows = []
    for worker in workers:
        status = f"DITANGGUHKAN ({worker['suspend_reason']})" if worker["suspended"] else "AKTIF"
        rows.append([
            worker["bank_username"],
            f"Lv.{worker['level']} {worker['rank_title']}",
            str(worker["xp"]),
            f"{worker['streak_days']} hari",
            _coin(worker["celeste_coin"]),
            f"{worker['earned_today_coin']}/{daily_cap} Coin",
            f"{worker['slot_spins']} / {worker['slot_jackpots']}",
            status,
        ])
    return rows


def _auth_mode_updates():
    has_adm = has_work_admin()
    return (
        gr.update(visible=not has_adm),
        gr.update(visible=has_adm),
    )



def _econ_cap_html(economy: dict) -> str:
    amounts = [
        f"{title} {_coin(economy['tab_rules'][tab]['reward_coin'] * economy['tab_rules'][tab]['max_per_day'])}"
        for tab, title in MISSION_TABS.items()
    ]
    return f"<strong>Plafon harian {_coin(economy['daily_cap_coin'])}</strong><br>" + " &bull; ".join(amounts)


def _econ_values(settings: dict, economy: dict) -> tuple:
    return (
        settings["event_banner"],
        *(economy["tab_rules"][tab]["reward_coin"] for tab in MISSION_TABS),
        settings["curate_xp"], settings["quiz_xp"], settings["batch_xp"],
    )


def _visual_values(s: dict) -> tuple:
    return (
        s["portal_title"], s["portal_tagline"], s["slot_title"], s["slot_button_text"],
        s["slot_skin"], s["slot_custom_accent"], s["slot_reel_style"], s["slot_spin_speed"],
        s["slot_confetti_enabled"], s["slot_near_miss_enabled"], s["slot_sound_default"],
    )


_PAYOUT_KEYS = tuple(f"slot_bet_{tier}_mult" for tier in ("mega", "triple", "straight", "double"))
_PROB_KEYS = tuple(f"slot_prob_{tier}_pct" for tier in ("mega", "triple", "straight", "double"))
_RNG_KEYS = (*_PAYOUT_KEYS, "slot_rng_mode", *_PROB_KEYS)


def _slot_logic_values(settings: dict) -> tuple:
    return (
        settings["slot_maintenance"], settings["slot_maintenance_msg"],
        *(settings[key] for key in _RNG_KEYS),
        settings["slot_cooldown_seconds"], settings["slot_daily_spin_limit"],
    )


def _worker_values(snap: Optional[dict], bet=None, package_id=None) -> tuple:
    if snap is None:
        return (
            "", "", "", "",
            account_choices_update([]), account_choices_update([]),
            gr.update(interactive=False), gr.update(interactive=False),
            "", *("" for _ in WORK_JOBS),
            "", account_choices_update([]), "", account_choices_update([]),
            "", "", "", "", [],
        )

    curate = snap["curate_challenge"]
    quiz = snap["quiz_challenge"]
    rows = _format_activity_rows(snap["recent_activity"])
    empty = "" if rows else render_empty_state_html(
        "Belum ada riwayat aktivitas", "Selesaikan misi atau putar Slot Mini untuk mencatat aktivitas.",
    )
    slot_note = f"Taruhan minimum {_coin(snap['min_bet_coin'])} &bull; {_slot_status(snap)}"
    if snap["celeste_coin"] < snap["min_bet_coin"]:
        slot_note += "<br>Saldo belum cukup. Selesaikan Tugas Cepat atau misi untuk memperoleh Coin."
    if not _package_choices(snap["settings"], snap["min_bet_coin"]):
        slot_note += "<br>Belum ada paket Multi-Spin aktif."
    return (
        _render_event_banner_html(snap), _render_career_html(snap), _render_worker_stats_html(snap),
        f'<div class="cw-ctrl-note">{slot_note}</div>',
        *_slot_controls(snap, bet, package_id),
        f'<div class="cw-ctrl-note">{_mission_status(snap, "tugas_cepat")}</div>',
        *(_render_quick_job_card_html(job) for job in snap["quick_jobs"]),
        _render_choice_mission(snap, "curate", "kurasi_prompt", curate["title"], curate["brief"]),
        account_choices_update([(option["label"], option["label"]) for option in curate["options"]]),
        _render_choice_mission(snap, "quiz", "kuis_kreatif", quiz["category"], quiz["question"]),
        account_choices_update([(option["label"], option["label"]) for option in quiz["options"]]),
        _render_batch_html(snap), _render_worker_quotas(snap), _render_badges_html(snap), empty, rows,
    )


def _monitoring_values(data: Optional[dict], keyword: str = "", worker=None) -> tuple:
    if data is None:
        return "", [], account_choices_update([]), [], "", ""
    workers = data["workers"]
    audit = data["audit_log"]
    return (
        _render_admin_stats_html(data),
        _format_admin_workers_rows(workers, data["economy"]["daily_cap_coin"]),
        account_choices_update(data["worker_choices"], worker),
        _format_activity_rows(audit, audit=True),
        "" if workers else render_empty_state_html(
            "Belum ada pekerja terdaftar", "Pekerja terdaftar saat masuk dengan kartu debit virtual.",
        ),
        "" if audit else render_empty_state_html(
            "Tidak ada aktivitas yang cocok" if str(keyword or "").strip() else "Belum ada aktivitas tercatat",
            "Ubah kata kunci pencarian atau perbarui monitoring.",
        ),
    )


def _package_editor(settings: dict, package_id=None) -> tuple:
    pkg = _find_package(settings, package_id)
    return (pkg["count"], pkg["price_coin"], pkg["enabled"]) if pkg else (None, None, True)


def _transition_tuple(token="", header="", *, snap=None, admin_data=None, audit_kw="", bet=None, package_id=None, message=""):
    settings = admin_data["settings"] if admin_data else _init_settings
    economy = admin_data["economy"] if admin_data else _init_economy
    setup, login = _auth_mode_updates()
    return (
        gr.update(),
        token, token,
        gr.update(visible=not token), gr.update(visible=bool(token)),
        gr.update(visible=snap is not None), gr.update(visible=admin_data is not None),
        header,
        *_worker_values(snap, bet, package_id),
        _render_slot_machine_html(snap["settings"], worker_snap=snap) if snap else "",
        "", "", "", "", "", "",
        *_monitoring_values(admin_data, audit_kw),
        *_econ_values(settings, economy),
        _econ_cap_html(economy),
        *_visual_values(settings),
        _render_slot_machine_html(settings, is_preview=True),
        *_slot_logic_values(settings),
        _render_rtp_card_html(settings),
        _render_admin_bets_html(settings),
        account_choices_update(_bet_choices(settings)),
        _format_admin_multi_rows(settings),
        account_choices_update(_package_choices(settings)),
        *_package_editor(settings),
        setup, login,
        format_status_html(message),
        "", "", "", "", "", "",
    )


def _build_locked_tuple(msg: str = "") -> tuple:
    return _transition_tuple(message=msg)


def _build_worker_tuple(token: str, bet=None, package_id=None) -> tuple:
    ok, err, snap = get_worker_snapshot(token)
    if not ok:
        return _build_locked_tuple(f"**Sesi berakhir:** {err}")
    header = f"**{snap['holder_name']}** &bull; Kartu simulasi `9999 •••• •••• {snap['card_last4']}`"
    return _transition_tuple(token, header, snap=snap, bet=bet, package_id=package_id)


def _build_admin_tuple(token: str, admin_ctx: dict, audit_kw: str = "") -> tuple:
    ok, err, data = get_admin_dashboard_data(token, audit_keyword=audit_kw)
    if not ok:
        return _build_locked_tuple(f"**Sesi admin berakhir:** {err}")
    header = f"**{admin_ctx.get('display_name') or admin_ctx['username']}** &bull; Admin Work Hub"
    return _transition_tuple(token, header, admin_data=data, audit_kw=audit_kw)


def handle_boot(browser_token: str, bet=None, package_id=None):
    role, ctx, err = resolve_work_session(browser_token)
    if role == "worker":
        return _build_worker_tuple(browser_token, bet, package_id)
    if role == "work_admin" and ctx:
        return _build_admin_tuple(browser_token, ctx)
    if browser_token:
        return _build_locked_tuple(err or "Sesi Work Hub lama telah berakhir. Silakan masuk kembali.")
    return _build_locked_tuple()


def handle_card_login(card_number: str, expiry: str, cvv: str):
    ok, msg, token = login_worker_with_card(card_number, expiry, cvv)
    if not ok or not token:
        return _build_locked_tuple(f"**Gagal:** {msg}") + ("",)
    return _build_worker_tuple(token) + ("",)


def handle_admin_setup(username: str, display_name: str, password: str, confirm_pw: str):
    ok, msg, token = setup_first_work_admin(username, password, confirm_pw, display_name=display_name)
    return (handle_boot(token) if ok else _build_locked_tuple(f"**Gagal:** {msg}")) + ("", "")


def handle_admin_login(username: str, password: str):
    ok, msg, token = login_work_admin(username, password)
    return (handle_boot(token) if ok else _build_locked_tuple(f"**Gagal:** {msg}")) + ("",)


def handle_logout(token: str):
    logout_work_session(token)
    return _build_locked_tuple("Anda telah keluar dari Celeste Work Hub.")


def handle_refresh_all(token: str, bet, package_id, audit_kw: str):
    role, ctx, err = resolve_work_session(token)
    if role == "work_admin" and ctx:
        return _build_admin_tuple(token, ctx, audit_kw=audit_kw)
    if role == "worker":
        return _build_worker_tuple(token, bet, package_id)
    return _build_locked_tuple(err or "Sesi Work Hub telah berakhir. Silakan masuk kembali.")


def handle_slot_choice(token: str, bet, package_id):
    ok, _, snap = get_worker_snapshot(token)
    if ok:
        return _slot_controls(snap, bet, package_id)
    return account_choices_update([]), account_choices_update([]), gr.update(interactive=False), gr.update(interactive=False)


def _worker_feedback(token: str, bet, package_id, ok: bool, message: str):
    valid, err, snap = get_worker_snapshot(token)
    if not valid:
        return _worker_values(None), None, render_status_html("danger", f"Sesi berakhir. {err}")
    level = "success" if ok else "warn"
    return _worker_values(snap, bet, package_id), snap, format_status_html(message, level)


def _make_spin_handler(multi: bool):
    def _handler(token: str, bet, package_id, multi_exec: str):
        if (multi and not package_id) or (not multi and bet is None):
            ok, msg, result = False, "Pilih nominal taruhan atau paket yang tersedia.", None
        elif multi:
            ok, msg, result = spin_mini_slot(token, mode="coin", package_id=package_id)
        else:
            ok, msg, result = spin_mini_slot(token, mode="coin", bet_amount_coin=bet)
        worker, snap, status = _worker_feedback(token, bet, package_id, ok, msg)
        if not ok or result is None or snap is None:
            # Ganti kabinet agar pengunci animasi selesai ketika putaran ditolak.
            cabinet = _render_slot_machine_html(snap["settings"], worker_snap=snap) if snap else ""
            return (*worker, cabinet, status)
        cabinet = _render_slot_machine_html(
            snap["settings"], spin_result=result, worker_snap=snap,
            multi_exec=multi_exec if multi else MULTI_EXEC_INSTANT,
        )
        return (*worker, cabinet, "")
    return _handler


def _make_quick_job_handler(job_id: str):
    def _handler(token: str, bet, package_id):
        ok, msg, _ = claim_quick_job(token, job_id)
        worker, _, status = _worker_feedback(token, bet, package_id, ok, msg)
        return (*worker, status)
    return _handler


def _make_choice_handler(operation, *, submit: bool):
    def _handler(token: str, bet, package_id, choice=None):
        if submit and choice is None:
            ok, msg = False, "Pilih satu jawaban sebelum mengirim."
        elif submit:
            ok, msg, _ = operation(token, choice)
        else:
            ok, msg, _ = operation(token)
        worker, _, status = _worker_feedback(token, bet, package_id, ok, msg)
        return (*worker, status)
    return _handler


handle_curate_submit = _make_choice_handler(submit_curate_answer, submit=True)
handle_curate_refresh = _make_choice_handler(refresh_curate_challenge, submit=False)
handle_quiz_submit = _make_choice_handler(submit_quiz_answer, submit=True)
handle_quiz_refresh = _make_choice_handler(refresh_quiz_challenge, submit=False)


def handle_batch_submit(token: str, bet, package_id, code_input: str):
    ok, msg, _ = submit_batch_code(token, code_input)
    worker, _, status = _worker_feedback(token, bet, package_id, ok, msg)
    return (*worker, "" if ok else gr.update(), status)


def handle_batch_refresh(token: str, bet, package_id):
    ok, msg, _ = refresh_batch_challenge(token)
    worker, _, status = _worker_feedback(token, bet, package_id, ok, msg)
    return (*worker, "" if ok else gr.update(), status)


def _require_admin(token: str) -> None:
    role, _, _ = resolve_work_session(token)
    if role != "work_admin":
        raise gr.Error("Akses Admin Work Hub diperlukan.")


def _admin_status(ok: bool, message: str) -> str:
    return format_status_html(message, "success" if ok else "danger")


def handle_admin_save_econ(token: str, event_banner, quick, curate, quiz, batch, curate_xp, quiz_xp, batch_xp):
    _require_admin(token)
    ok, msg, saved = update_work_settings(token, {
        "event_banner": event_banner,
        "mission_rewards_coin": dict(zip(MISSION_TABS, (quick, curate, quiz, batch))),
        "curate_xp": curate_xp, "quiz_xp": quiz_xp, "batch_xp": batch_xp,
    })
    if not ok:
        return (_admin_status(False, msg), *(gr.update() for _ in range(len(econ_inputs) + 1)))
    economy = get_work_mission_economy(saved)
    return (_admin_status(True, msg), *_econ_values(saved, economy), _econ_cap_html(economy))


def handle_admin_preview_visual(
    token: str, slot_title, slot_skin, slot_custom_accent, slot_reel_style,
    slot_spin_speed, slot_confetti, slot_near_miss, slot_sound_def,
):
    _require_admin(token)
    cur = get_work_settings()
    cur.update({
        "slot_title": slot_title,
        "slot_skin": slot_skin,
        "slot_custom_accent": slot_custom_accent,
        "slot_reel_style": slot_reel_style,
        "slot_spin_speed": slot_spin_speed,
        "slot_confetti_enabled": bool(slot_confetti),
        "slot_near_miss_enabled": bool(slot_near_miss),
        "slot_sound_default": bool(slot_sound_def),
    })
    return _render_slot_machine_html(cur, is_preview=True)


def handle_admin_save_visual(
    token: str, portal_title, portal_tagline, slot_title, slot_btn_text,
    slot_skin, slot_custom_accent, slot_reel_style, slot_spin_speed,
    slot_confetti, slot_near_miss, slot_sound_def,
):
    _require_admin(token)
    patch = {
        "portal_title": portal_title,
        "portal_tagline": portal_tagline,
        "slot_title": slot_title,
        "slot_button_text": slot_btn_text,
        "slot_skin": slot_skin,
        "slot_custom_accent": slot_custom_accent,
        "slot_reel_style": slot_reel_style,
        "slot_spin_speed": slot_spin_speed,
        "slot_confetti_enabled": bool(slot_confetti),
        "slot_near_miss_enabled": bool(slot_near_miss),
        "slot_sound_default": bool(slot_sound_def),
    }
    ok, msg, saved = update_work_settings(token, patch)
    if not ok:
        return (_admin_status(False, msg), *(gr.update() for _ in range(len(visual_inputs) + 2)))
    return (
        _admin_status(True, msg),
        *_visual_values(saved),
        _render_slot_machine_html(saved, is_preview=True),
        _render_topbar_html(saved),
    )


def handle_admin_preview_rtp(token: str, *values):
    _require_admin(token)
    return _render_rtp_card_html(dict(zip(_RNG_KEYS, values)))


def _make_rng_preset_handler(preset_key: str):
    def _handler(token: str):
        _require_admin(token)
        settings = {**DEFAULT_WORK_SETTINGS, **SLOT_RNG_PRESETS[preset_key]}
        return (*(settings[key] for key in _RNG_KEYS), _render_rtp_card_html(settings))
    return _handler


def _bet_sync_outputs(settings: dict, status: str, selected) -> tuple:
    return status, _render_admin_bets_html(settings), account_choices_update(_bet_choices(settings), selected)


def handle_admin_add_bet(token: str, amount, selected=None):
    _require_admin(token)
    ok, msg, saved = admin_add_bet_option(token, amount)
    return _bet_sync_outputs(saved, _admin_status(ok, msg), selected)


def handle_admin_del_bet(token: str, amount):
    _require_admin(token)
    ok, msg, saved = admin_remove_bet_option(token, amount)
    return _bet_sync_outputs(saved, _admin_status(ok, msg), amount)


def _multi_sync_outputs(settings: dict, status: str, package_id) -> tuple:
    return (
        status, _format_admin_multi_rows(settings), account_choices_update(_package_choices(settings), package_id),
        *_package_editor(settings, package_id),
    )


def handle_admin_select_multi_pkg(token: str, package_id):
    _require_admin(token)
    return _package_editor(get_work_settings(), package_id)


def handle_admin_add_multi(token: str, count, price_coin, selected=None):
    _require_admin(token)
    ok, msg, saved = admin_add_multi_package(token, count, price_coin)
    return _multi_sync_outputs(saved, _admin_status(ok, msg), selected)


def handle_admin_update_multi(token: str, package_id, count, price_coin, enabled):
    _require_admin(token)
    ok, msg, saved = admin_update_multi_package(token, package_id, count, price_coin, enabled=enabled)
    return _multi_sync_outputs(saved, _admin_status(ok, msg), package_id)


def handle_admin_del_multi(token: str, package_id):
    _require_admin(token)
    ok, msg, saved = admin_remove_multi_package(token, package_id)
    return _multi_sync_outputs(saved, _admin_status(ok, msg), package_id)


def handle_admin_save_slot_logic(token: str, maintenance, maintenance_msg, *values):
    _require_admin(token)
    *rng, cooldown, daily_limit = values
    patch = {
        "slot_maintenance": maintenance, "slot_maintenance_msg": maintenance_msg,
        **dict(zip(_RNG_KEYS, rng)), "slot_cooldown_seconds": cooldown, "slot_daily_spin_limit": daily_limit,
    }
    ok, msg, saved = update_work_settings(token, patch)
    if not ok:
        unchanged = (gr.update(),) * len(slot_logic_inputs)
        return (_admin_status(False, msg), *unchanged, _render_rtp_card_html(patch))
    return (_admin_status(True, msg), *_slot_logic_values(saved), _render_rtp_card_html(saved))


def _monitoring_result(token: str, keyword: str, worker, message: str, ok: bool = True):
    loaded, err, data = get_admin_dashboard_data(token, audit_keyword=keyword)
    if not loaded:
        return (*(gr.update() for _ in monitoring_outputs), _admin_status(False, err))
    return (*_monitoring_values(data, keyword, worker), _admin_status(ok, message))


def handle_admin_refresh_monitoring(token: str, audit_kw: str, worker=None):
    _require_admin(token)
    return _monitoring_result(token, audit_kw, worker, "Data monitoring dan audit diperbarui.")


def handle_admin_audit_filter(token: str, audit_kw: str):
    _require_admin(token)
    ok, _, data = get_admin_dashboard_data(token, audit_keyword=audit_kw)
    if not ok:
        return gr.update(), gr.update()
    _, _, _, rows, _, empty = _monitoring_values(data, audit_kw)
    return rows, empty


def handle_admin_suspend(token: str, target_user: str, reason: str, audit_kw: str):
    _require_admin(token)
    ok, msg = set_worker_suspension(token, target_user, suspended=True, reason=reason)
    return _monitoring_result(token, audit_kw, target_user, msg, ok=ok)



def _shop_rp(amount: int) -> str:
    return f"Rp {amount:,}".replace(",", ".")


def _shop_snapshot_values(snapshot=None):
    if snapshot is None:
        return "", "", "", []
    rows = [
        [
            item["time"], SHOP_TITLES[item["kind"]], _coin(item["coin_delta"]),
            _shop_rp(item["gross_rp"]), _shop_rp(item["fee_rp"]), _shop_rp(item["net_rp"]),
        ]
        for item in snapshot["history"]
    ]
    rates = (
        f"**Kurs** 1 Coin = {_shop_rp(snapshot['idr_per_coin'])}  \n"
        f"**Cashout** Minimum {_coin(snapshot['min_cashout_coin'])}, potongan {snapshot['cashout_fee_pct']}%"
    )
    return _coin(snapshot["celeste_coin"]), _shop_rp(snapshot["balance_rp"]), rates, rows


def _shop_client(request: gr.Request):
    return request.client.host if request and request.client else None


def _clear_shop_quote():
    return None, "", gr.update(interactive=False)


def handle_shop_refresh(token: str, request: gr.Request = None):
    ok, message, snapshot = get_shop_snapshot(token, client=_shop_client(request))
    return (*_shop_snapshot_values(snapshot), "" if ok else message)


def handle_shop_preview(token: str, kind: str, amount, request: gr.Request = None):
    ok, message, quote = preview_shop(token, kind, amount, client=_shop_client(request))
    if not ok:
        return None, message, gr.update(interactive=False)
    terms = quote.terms
    if kind == "topup":
        summary = (
            f"**Debit Bank** {_shop_rp(terms['gross_rp'])}  \n"
            f"**Coin diterima** {_coin(terms['coin'])}"
        )
    else:
        summary = (
            f"**Coin dicairkan** {_coin(terms['coin'])}  \n"
            f"**Kotor** {_shop_rp(terms['gross_rp'])}  \n"
            f"**Potongan ({terms['fee_pct']}%)** {_shop_rp(terms['fee_rp'])}  \n"
            f"**Bersih ke Bank** {_shop_rp(terms['net_rp'])}"
        )
    return quote, summary, gr.update(interactive=True)


def handle_shop_confirm(token: str, quote, amount, request: gr.Request = None):
    ok, message, snapshot = confirm_shop(token, quote, amount, client=_shop_client(request))
    if not ok:
        return (*(gr.skip() for _ in shop_snapshot_outputs), message, gr.skip(), gr.skip(), gr.skip())
    return (*_shop_snapshot_values(snapshot), message, *_clear_shop_quote())


def handle_shop_session_change(token: str, request: gr.Request = None):
    if isinstance(token, str) and token.startswith("WRKS-"):
        snapshot_values = handle_shop_refresh(token, request)
    else:
        snapshot_values = (*_shop_snapshot_values(), "")
    return (*snapshot_values, None, None, *_clear_shop_quote(), *_clear_shop_quote())


def handle_admin_unsuspend(token: str, target_user: str, audit_kw: str):
    _require_admin(token)
    ok, msg = set_worker_suspension(token, target_user, suspended=False)
    return _monitoring_result(token, audit_kw, target_user, msg, ok=ok)


# ═══════════════════════════════════════════════════════════════
# ANTARMUKA CELESTE WORK HUB
# ═══════════════════════════════════════════════════════════════

_init_settings = get_work_settings()
_init_economy = get_work_mission_economy(_init_settings)

_blocks_kwargs = {"title": "Celeste Work Hub — Portal Kerja, Karier & Bonus"}
if "theme" not in inspect.signature(gr.mount_gradio_app).parameters:
    _blocks_kwargs["theme"] = WORK_THEME
    _blocks_kwargs["css"] = WORK_CSS
    _blocks_kwargs["js"] = WORK_JS
    _blocks_kwargs["head"] = DARK_MODE_HEAD

with gr.Blocks(**_blocks_kwargs) as work_demo:
    work_session_browser_state = gr.BrowserState(
        default_value="",
        storage_key="celeste_work_session_v1",
        secret=get_work_browser_state_secret(),
    )
    work_session_state = gr.State("")

    with gr.Column(elem_classes=["cw-shell"]):
        work_topbar_html = gr.HTML(_render_topbar_html(_init_settings))

        # ═══════════════════════════════════════════════════════
        #  LAYAR MASUK (PEKERJA VIA KARTU / ADMIN WORK HUB)
        # ═══════════════════════════════════════════════════════
        with gr.Column(visible=True, elem_classes=["ci-auth-wrapper"]) as work_auth_view:
            with gr.Tabs():
                with gr.TabItem("Masuk Pekerja (Kartu Debit)"):
                    gr.HTML("""
                        <div class="cw-card-preview">
                            <div class="cw-cp-top">
                                <span class="cw-cp-brand">CELESTE BANK DEBIT TERMINAL</span>
                                <span class="cw-cp-tag">TAP / SWIPE SIMULASI</span>
                            </div>
                            <div class="cw-cp-num">9999 &bull;&bull;&bull;&bull; &bull;&bull;&bull;&bull; &bull;&bull;&bull;&bull;</div>
                            <p class="cw-cp-hint">Belum punya kartu debit virtual? Buka <a href="/bank/" style="color:#fcd34d;text-decoration:underline;">Celeste Bank (/bank/)</a> &rarr; Tab <strong>Kartu &amp; Ringkasan</strong> &rarr; <strong>Terbitkan Kartu Virtual Baru</strong>, lalu klik <em>Perlihatkan Nomor &amp; CVV</em>.</p>
                        </div>
                    """)
                    work_card_number_input = gr.Textbox(
                        label="Nomor Kartu Debit Virtual (16 digit, awalan 9999)",
                        placeholder="9999 1234 5678 9012",
                        elem_classes=["cw-card-num-field"],
                    )
                    with gr.Row():
                        work_card_expiry_input = gr.Textbox(
                            label="Masa Berlaku (MM/YY)",
                            placeholder="12/29",
                            elem_classes=["cw-card-exp-field"],
                            min_width=140,
                        )
                        work_card_cvv_input = gr.Textbox(
                            label="CVV Simulasi (3 digit)",
                            placeholder="123",
                            type="password",
                            elem_classes=["cw-card-cvv-field"],
                            min_width=140,
                        )
                    work_card_login_btn = gr.Button("Verifikasi Kartu & Masuk Work Hub", variant="primary")

                with gr.TabItem("Admin Work Hub"):
                    with gr.Group(visible=False) as work_admin_setup_group:
                        gr.HTML("""
                            <div class="ci-auth-header">
                                <h2 class="ci-auth-title">Inisialisasi Admin Work Hub</h2>
                                <p class="ci-auth-subtitle">Buat akun Admin Work pertama untuk mengatur visual, logika Slot Mini, paket Multi-Spin, ekonomi misi, dan monitoring pekerja.</p>
                            </div>
                        """)
                        wa_setup_username = gr.Textbox(label="Username Admin Work", placeholder="contoh: workadmin")
                        wa_setup_display = gr.Textbox(label="Nama Tampilan (Opsional)", placeholder="Admin Work Hub")
                        wa_setup_password = gr.Textbox(label="Password (min. 6 karakter)", type="password")
                        wa_setup_confirm = gr.Textbox(label="Konfirmasi Password", type="password")
                        wa_setup_btn = gr.Button("Buat Admin Work Hub", variant="primary")

                    with gr.Group(visible=True) as work_admin_login_group:
                        gr.HTML("""
                            <div class="ci-auth-header">
                                <h2 class="ci-auth-title">Login Admin Work Hub</h2>
                                <p class="ci-auth-subtitle">Kelola tampilan visual, nominal taruhan, paket Multi-Spin, probabilitas Slot Mini, &amp; audit pekerja.</p>
                            </div>
                        """)
                        wa_login_username = gr.Textbox(label="Username Admin Work", placeholder="contoh: workadmin")
                        wa_login_password = gr.Textbox(label="Password", type="password")
                        wa_login_btn = gr.Button("Masuk sebagai Admin Work", variant="primary")

            work_auth_status_md = gr.HTML("")

        # ═══════════════════════════════════════════════════════
        #  DASHBOARD UTAMA (PEKERJA & ADMIN WORK)
        # ═══════════════════════════════════════════════════════
        with gr.Column(visible=False) as work_app_view:
            with gr.Row(elem_classes=["ci-account-bar"]):
                work_header_md = gr.Markdown("", scale=2)
                work_refresh_btn = gr.Button("Sinkronkan Data", variant="secondary", scale=0)
                work_logout_btn = gr.Button("Lepas Kartu / Keluar", variant="secondary", scale=0)

            # ───────────────────────────────────────────────────
            #  TAMPILAN PEKERJA (6 TAB HYBRID + GAMIFIKASI)
            # ───────────────────────────────────────────────────
            with gr.Column(visible=False) as work_worker_view:
                work_event_banner_html = gr.HTML("")
                work_career_html = gr.HTML("", elem_id="cw-worker-career")
                work_stats_html = gr.HTML("", elem_id="cw-worker-stats")

                with gr.Tabs():

                    with gr.TabItem("Slot Mini"):
                        with gr.Column(elem_classes=["ci-card", "cw-slot-card"]):
                            gr.Markdown(
                                "Putar **Slot Mini** dengan Celeste Coin. Pilih nominal untuk satu putaran atau paket Multi-Spin.",
                                elem_classes=["cw-slot-intro"],
                            )
                            with gr.Row(elem_classes=["cw-slot-workspace"]):
                                with gr.Column(scale=6, min_width=280, elem_classes=["cw-slot-stage-col"]):
                                    slot_machine_html = gr.HTML(_render_slot_machine_html(_init_settings))
                                with gr.Column(scale=5, min_width=280, elem_classes=["cw-slot-ctrl-col"]):
                                    slot_note_html = gr.HTML("")
                                    with gr.Column(elem_classes=["cw-ctrl-card", "cw-ctrl-single"]):
                                        slot_bet_radio = gr.Radio(
                                            choices=_bet_choices(_init_settings), value=None, label="Nominal Taruhan 1× (Coin)",
                                        )
                                        slot_spin_btn = gr.Button(
                                            _init_settings["slot_button_text"], variant="primary", interactive=False, elem_id="cw-slot-spin-btn",
                                        )
                                    with gr.Column(elem_classes=["cw-ctrl-card", "cw-ctrl-multi"]):
                                        slot_multi_dropdown = gr.Dropdown(choices=[], value=None, label="Paket Multi-Spin")
                                        slot_multi_exec_radio = gr.Radio(
                                            choices=[MULTI_EXEC_AUTO, MULTI_EXEC_INSTANT], value=MULTI_EXEC_AUTO, label="Animasi Multi-Spin",
                                        )
                                        slot_multi_btn = gr.Button(
                                            "Putar Paket", variant="secondary", interactive=False, elem_classes=["cw-multi-pkg-btn"],
                                        )
                                    slot_status_md = gr.HTML("")

                    # TAB 2: TUGAS CEPAT (1-KLIK)
                    with gr.TabItem("Tugas Cepat"):
                        with gr.Column(elem_classes=["ci-card"]):
                            quick_summary_html = gr.HTML("")
                            quick_job_htmls = []
                            quick_job_btns = []
                            for i in range(0, len(WORK_JOBS), 2):
                                with gr.Row():
                                    for job in WORK_JOBS[i:i + 2]:
                                        with gr.Column(min_width=280):
                                            j_html = gr.HTML("")
                                            j_btn = gr.Button(f"Klaim {job['title']}", variant="primary")
                                            quick_job_htmls.append(j_html)
                                            quick_job_btns.append((job["id"], j_btn))
                            quick_status_md = gr.HTML("")

                    # TAB 3: KURASI PROMPT AI
                    with gr.TabItem("Kurasi Prompt AI"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("Pilih prompt yang paling sesuai dengan brief klien.")
                            curate_brief_html = gr.HTML("")
                            curate_choice_radio = gr.Radio(choices=[], value=None, label="Pilih Opsi Prompt Terbaik")
                            with gr.Row():
                                curate_submit_btn = gr.Button("Kirim Kurasi", variant="primary", scale=2)
                                curate_refresh_btn = gr.Button("Ganti Brief", variant="secondary", scale=1)
                            curate_status_md = gr.HTML("")

                    # TAB 4: KUIS KREATIF
                    with gr.TabItem("Kuis Kreatif"):
                        with gr.Column(elem_classes=["ci-card"]):
                            quiz_card_html = gr.HTML("")
                            quiz_choice_radio = gr.Radio(choices=[], value=None, label="Pilih Jawaban Anda")
                            with gr.Row():
                                quiz_submit_btn = gr.Button("Kirim Jawaban", variant="primary", scale=2)
                                quiz_refresh_btn = gr.Button("Soal Berikutnya", variant="secondary", scale=1)
                            quiz_status_md = gr.HTML("")

                    # TAB 5: VERIFIKASI KODE BATCH
                    with gr.TabItem("Verifikasi Kode Batch"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("Ketik ulang kode batch yang ditampilkan.")
                            batch_challenge_html = gr.HTML("")
                            batch_code_input = gr.Textbox(label="Masukkan Kode Batch", placeholder="Contoh: CLST-ABCD-234")
                            with gr.Row():
                                batch_submit_btn = gr.Button("Verifikasi Batch", variant="primary", scale=2)
                                batch_refresh_btn = gr.Button("Buat Kode Baru", variant="secondary", scale=1)
                            batch_status_md = gr.HTML("")

                    # TAB 6: PROFIL & RIWAYAT
                    with gr.TabItem("Profil & Riwayat"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Kuota dan Cooldown")
                            work_quotas_html = gr.HTML("")
                            gr.Markdown("### Lencana Karier")
                            work_badges_html = gr.HTML("")
                            gr.Markdown("### 30 Aktivitas Kerja & Slot Terbaru")
                            work_history_empty_html = gr.HTML("")
                            work_history_table = gr.Dataframe(
                                headers=["Waktu", "Kategori", "Aktivitas", "Coin Bersih", "XP"],
                                datatype=["str", "str", "str", "str", "str"],
                                interactive=False,
                                label="Riwayat Aktivitas",
                                elem_id="cw-worker-history",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )

                    with gr.TabItem("Shop") as shop_tab:
                        with gr.Column(elem_classes=["ci-card"]):
                            with gr.Row():
                                shop_coin_balance = gr.Textbox(label="Saldo Celeste Coin", interactive=False)
                                shop_bank_balance = gr.Textbox(label="Saldo Bank", interactive=False)
                            shop_rates = gr.Markdown("")
                            shop_refresh_btn = gr.Button("Perbarui Saldo & Riwayat")
                            shop_status = gr.Markdown("")
                            shop_forms = []
                            with gr.Row():
                                for kind, unit, placeholder in (
                                    ("topup", "Rp", "Masukkan kelipatan kurs"),
                                    ("cashout", "Coin", "Masukkan jumlah Coin"),
                                ):
                                    with gr.Column(min_width=260):
                                        gr.Markdown(f"### {SHOP_TITLES[kind]}")
                                        direction = gr.State(kind)
                                        quote = gr.State(None)
                                        amount = gr.Textbox(label=f"Nominal {SHOP_TITLES[kind]} ({unit})", placeholder=placeholder)
                                        preview_btn = gr.Button(f"Pratinjau {SHOP_TITLES[kind]}")
                                        summary = gr.Markdown("")
                                        confirm_btn = gr.Button(
                                            f"Konfirmasi {SHOP_TITLES[kind]}", variant="primary", interactive=False,
                                        )
                                        shop_forms.append((direction, quote, amount, preview_btn, summary, confirm_btn))
                            shop_history = gr.Dataframe(
                                value=[], headers=["Waktu", "Transaksi", "Perubahan Coin", "Kotor", "Potongan", "Bersih"],
                                datatype=["str"] * 6, interactive=False, label="10 Transaksi Shop Terakhir",
                                wrap=True, elem_classes=["ci-wide-table"],
                            )


            # ───────────────────────────────────────────────────
            #  TAMPILAN ADMIN WORK HUB (4 TAB DINAMIS)
            # ───────────────────────────────────────────────────
            with gr.Column(visible=False) as work_admin_view:
                work_admin_stats_html = gr.HTML("")

                with gr.Tabs():

                    with gr.TabItem("Ekonomi Misi & Event"):
                        with gr.Column(elem_classes=["ci-card"]):
                            adm_event_banner = gr.Textbox(label="Banner Pengumuman Event (Opsional)")
                        with gr.Column(elem_classes=["ci-card"]):
                            adm_econ_cap = gr.HTML(_econ_cap_html(_init_economy))
                            with gr.Row():
                                adm_quick_reward = gr.Number(value=1, minimum=1, step=1, label="Tugas Cepat (Coin)")
                                adm_curate_reward = gr.Number(value=5, minimum=1, step=1, label="Kurasi Prompt (Coin)")
                                adm_quiz_reward = gr.Number(value=4, minimum=1, step=1, label="Kuis Kreatif (Coin)")
                                adm_batch_reward = gr.Number(value=5, minimum=1, step=1, label="Verifikasi Batch (Coin)")
                            with gr.Row():
                                adm_curate_xp = gr.Number(value=35, minimum=0, maximum=500, step=1, label="Kurasi Prompt (XP)")
                                adm_quiz_xp = gr.Number(value=30, minimum=0, maximum=500, step=1, label="Kuis Kreatif (XP)")
                                adm_batch_xp = gr.Number(value=35, minimum=0, maximum=500, step=1, label="Verifikasi Batch (XP)")
                            adm_save_econ_btn = gr.Button("Simpan Ekonomi Misi & Event", variant="primary")
                            work_admin_settings_status = gr.HTML("")

                    # TAB ADMIN 2: VISUAL & BRANDING
                    with gr.TabItem("Visual & Branding"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Identitas & Teks Dinamis Portal")
                            with gr.Row():
                                adm_portal_title = gr.Textbox(value=_init_settings["portal_title"], label="Judul Portal Kerja")
                                adm_slot_btn_text = gr.Textbox(value=_init_settings["slot_button_text"], label="Teks Tombol Putar Slot")
                            adm_portal_tagline = gr.Textbox(value=_init_settings["portal_tagline"], label="Tagline Header Portal")
                            adm_slot_title = gr.Textbox(value=_init_settings["slot_title"], label="Judul Kabinet Slot Mini")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Skin Kabinet, Gaya Reel & Pengaturan Animasi")
                            with gr.Row():
                                adm_slot_skin = gr.Dropdown(choices=SKIN_CHOICES, value=_init_settings["slot_skin"], label="Tema / Skin Kabinet")
                                adm_slot_custom_accent = gr.Textbox(
                                    value=_init_settings["slot_custom_accent"],
                                    label="Warna Aksen Kustom HEX (Opsional)",
                                    placeholder="#fbbf24 atau kosongkan",
                                )
                                adm_slot_reel_style = gr.Dropdown(choices=REEL_STYLE_CHOICES, value=_init_settings["slot_reel_style"], label="Gaya Angka Reel")
                            adm_slot_spin_speed = gr.Radio(choices=SPEED_CHOICES, value=_init_settings["slot_spin_speed"], label="Kecepatan Animasi Putaran Reel")
                            with gr.Row():
                                adm_slot_confetti_cb = gr.Checkbox(value=_init_settings["slot_confetti_enabled"], label="Aktifkan Confetti Saat Menang / Jackpot")
                                adm_slot_near_miss_cb = gr.Checkbox(value=_init_settings["slot_near_miss_enabled"], label="Aktifkan Near-Miss Suspense Reel 3")
                                adm_slot_sound_cb = gr.Checkbox(value=_init_settings["slot_sound_default"], label="Aktifkan Efek Suara (Default)")
                            gr.Markdown("#### Pratinjau Langsung Kabinet Slot Mini")
                            adm_slot_preview_html = gr.HTML(_render_slot_machine_html(_init_settings, is_preview=True))
                            adm_save_visual_btn = gr.Button("Simpan Pengaturan Visual & Branding", variant="primary")
                            adm_visual_status_md = gr.HTML("")

                    # TAB ADMIN 3: LOGIKA, NOMINAL DINAMIS, PAKET MULTI-SPIN & PROBABILITAS
                    with gr.TabItem("Logika & Probabilitas Slot"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(f"### Nominal Taruhan 1× (Maks. {MAX_BET_OPTIONS} Pilihan)")
                            adm_bets_html = gr.HTML(_render_admin_bets_html(_init_settings))
                            with gr.Row():
                                adm_new_bet_input = gr.Number(value=_init_economy["slot_mini"]["min_bet_coin"], minimum=1, maximum=10_000_000, step=1, label="Tambah Nominal (Coin)", scale=2)
                                adm_add_bet_btn = gr.Button("+ Tambah Nominal", variant="primary", scale=1)
                            adm_del_bet_confirm_cb = gr.Checkbox(
                                value=False,
                                label="Saya yakin ingin menghapus nominal taruhan yang dipilih",
                                elem_classes=["ci-confirm-check"],
                            )
                            with gr.Row():
                                adm_del_bet_dd = gr.Dropdown(
                                    choices=_bet_choices(_init_settings),
                                    value=None,
                                    label="Pilih Nominal untuk Dihapus",
                                    scale=2,
                                )
                                adm_del_bet_btn = gr.Button("Hapus Nominal", variant="stop", interactive=False, scale=1)
                            adm_bet_crud_status = gr.HTML("")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(f"### Paket Multi-Spin (Maks. {MAX_MULTI_PACKAGES} Paket)")
                            adm_multi_table = gr.Dataframe(
                                headers=["ID Paket", "Putaran", "Harga Paket", "Taruhan per Putaran", "Status"],
                                datatype=["str", "str", "str", "str", "str"],
                                value=_format_admin_multi_rows(_init_settings),
                                interactive=False,
                                label="Daftar Paket Multi-Spin",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )
                            gr.Markdown("#### Tambah Paket Multi-Spin Baru")
                            with gr.Row():
                                adm_new_multi_cnt = gr.Number(value=5, minimum=2, maximum=100, step=1, label="Jumlah Putaran (2–100)")
                                adm_new_multi_price = gr.Number(value=5 * _init_economy["slot_mini"]["min_bet_coin"], minimum=1, maximum=10_000_000, step=1, label="Harga Paket (Coin)")
                                adm_add_multi_btn = gr.Button("+ Tambah Paket Multi-Spin", variant="primary")
                            gr.Markdown("#### Edit atau Hapus Paket Terdaftar")
                            with gr.Row():
                                adm_edit_multi_dd = gr.Dropdown(
                                    choices=_package_choices(_init_settings), value=None, label="Pilih Paket",
                                )
                                adm_edit_multi_cnt = gr.Number(minimum=2, maximum=100, step=1, label="Jumlah Putaran Baru")
                                adm_edit_multi_price = gr.Number(minimum=1, maximum=10_000_000, step=1, label="Harga Baru (Coin)")
                                adm_edit_multi_en = gr.Checkbox(value=True, label="Aktif")
                            adm_del_multi_confirm_cb = gr.Checkbox(
                                value=False,
                                label="Saya yakin ingin menghapus paket multi-spin yang dipilih",
                                elem_classes=["ci-confirm-check"],
                            )
                            with gr.Row():
                                adm_update_multi_btn = gr.Button("Perbarui Paket", variant="secondary")
                                adm_del_multi_btn = gr.Button("Hapus Paket", variant="stop", interactive=False)
                            adm_multi_crud_status = gr.HTML("")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Operasional Slot Mini")
                            adm_slot_maint_cb = gr.Checkbox(value=_init_settings["slot_maintenance"], label="Mode Maintenance Slot Mini")
                            adm_slot_maint_msg = gr.Textbox(value=_init_settings["slot_maintenance_msg"], label="Pesan Maintenance untuk Pekerja")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Pengali Hadiah Slot (× Taruhan Coin)")
                            with gr.Row():
                                adm_m_mega = gr.Number(value=_init_settings["slot_bet_mega_mult"], minimum=0, maximum=200, step=1, label="Mega 7-7-7")
                                adm_m_triple = gr.Number(value=_init_settings["slot_bet_triple_mult"], minimum=0, maximum=200, step=1, label="Triple")
                                adm_m_straight = gr.Number(value=_init_settings["slot_bet_straight_mult"], minimum=0, maximum=200, step=1, label="Straight")
                                adm_m_double = gr.Number(value=_init_settings["slot_bet_double_mult"], minimum=0, maximum=200, step=1, label="Double")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Mode Probabilitas (RNG) & Kalkulator RTP")
                            adm_rng_mode = gr.Radio(choices=RNG_MODE_CHOICES, value=_init_settings["slot_rng_mode"], label="Mode Undian Angka")
                            with gr.Row():
                                adm_preset_fair_btn = gr.Button("Preset Fair Alami", variant="secondary")
                                adm_preset_gen_btn = gr.Button("Preset Dermawan", variant="secondary")
                                adm_preset_bal_btn = gr.Button("Preset Seimbang", variant="secondary")
                                adm_preset_strict_btn = gr.Button("Preset Ketat", variant="secondary")
                            with gr.Row():
                                adm_p_mega = gr.Number(value=_init_settings["slot_prob_mega_pct"], minimum=0, maximum=100, step=0.01, label="Peluang Mega 7-7-7 (%)")
                                adm_p_triple = gr.Number(value=_init_settings["slot_prob_triple_pct"], minimum=0, maximum=100, step=0.01, label="Peluang Triple (%)")
                                adm_p_straight = gr.Number(value=_init_settings["slot_prob_straight_pct"], minimum=0, maximum=100, step=0.01, label="Peluang Straight (%)")
                                adm_p_double = gr.Number(value=_init_settings["slot_prob_double_pct"], minimum=0, maximum=100, step=0.01, label="Peluang Double (%)")
                            adm_rtp_html = gr.HTML(_render_rtp_card_html(_init_settings))

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Batas Putaran")
                            with gr.Row():
                                adm_slot_cooldown = gr.Number(value=_init_settings["slot_cooldown_seconds"], minimum=0, maximum=60, step=1, label="Cooldown Antar Spin (detik)")
                                adm_slot_daily_limit = gr.Number(value=_init_settings["slot_daily_spin_limit"], minimum=0, maximum=1000, step=1, label="Batas Spin Harian (0 = Bebas)")
                            adm_save_slot_logic_btn = gr.Button("Simpan Logika & Probabilitas Slot", variant="primary")
                            adm_slot_logic_status_md = gr.HTML("")

                    # TAB ADMIN 4: MONITORING PEKERJA & AUDIT
                    with gr.TabItem("Monitoring Pekerja & Audit"):
                        with gr.Column(elem_classes=["ci-card"]):
                            with gr.Row():
                                gr.Markdown("### Daftar Pekerja & Penangguhan Akses", scale=3)
                                adm_refresh_btn = gr.Button("Perbarui Monitoring", variant="secondary", scale=0)
                            work_admin_workers_empty_html = gr.HTML("")
                            work_admin_workers_table = gr.Dataframe(
                                headers=["Username Pekerja", "Pangkat", "XP", "Streak", "Saldo Coin", "Coin Hari Ini", "Spin / JP", "Status"],
                                datatype=["str", "str", "str", "str", "str", "str", "str", "str"],
                                interactive=False,
                                label="Daftar Pekerja Celeste Work Hub",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )
                            with gr.Row():
                                work_admin_target_dd = AccountDropdown(choices=[], value=None, allow_custom_value=False, label="Pilih Pekerja", scale=2)
                                adm_suspend_reason = gr.Textbox(label="Alasan Penangguhan (Opsional)", placeholder="Contoh: Aktivitas tidak wajar / jeda evaluasi", scale=2)
                            adm_suspend_confirm_cb = gr.Checkbox(
                                value=False,
                                label="Saya yakin ingin menangguhkan akses pekerja yang dipilih",
                                elem_classes=["ci-confirm-check"],
                            )
                            with gr.Row():
                                adm_suspend_btn = gr.Button("Tangguhkan Pekerja", variant="stop", interactive=False)
                                adm_unsuspend_btn = gr.Button("Aktifkan Kembali", variant="secondary")
                            work_admin_suspend_status = gr.HTML("")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Audit Aktivitas Global (Read-Only)")
                            adm_audit_search = gr.Textbox(label="Filter Waktu, Pekerja, Kategori, atau Aktivitas", placeholder="Contoh: Slot, Kurasi, budi...")
                            work_admin_audit_empty_html = gr.HTML("")
                            work_admin_audit_table = gr.Dataframe(
                                headers=["Waktu", "Pekerja", "Kategori", "Aktivitas", "Coin Bersih", "XP"],
                                datatype=["str", "str", "str", "str", "str", "str"],
                                interactive=False,
                                label="Log Audit Aktivitas Work Hub (200 Terbaru)",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )

    # ═══════════════════════════════════════════════════════════
    #  EVENT WIRING
    # ═══════════════════════════════════════════════════════════

    econ_inputs = [
        adm_event_banner, adm_quick_reward, adm_curate_reward, adm_quiz_reward, adm_batch_reward,
        adm_curate_xp, adm_quiz_xp, adm_batch_xp,
    ]
    visual_inputs = [
        adm_portal_title, adm_portal_tagline, adm_slot_title, adm_slot_btn_text,
        adm_slot_skin, adm_slot_custom_accent, adm_slot_reel_style, adm_slot_spin_speed,
        adm_slot_confetti_cb, adm_slot_near_miss_cb, adm_slot_sound_cb,
    ]
    rtp_inputs = [
        adm_m_mega, adm_m_triple, adm_m_straight, adm_m_double,
        adm_rng_mode, adm_p_mega, adm_p_triple, adm_p_straight, adm_p_double,
    ]
    slot_logic_inputs = [
        adm_slot_maint_cb, adm_slot_maint_msg, *rtp_inputs, adm_slot_cooldown, adm_slot_daily_limit,
    ]
    package_editor_outputs = [adm_edit_multi_cnt, adm_edit_multi_price, adm_edit_multi_en]
    slot_inputs = [work_session_state, slot_bet_radio, slot_multi_dropdown]
    slot_choice_outputs = [slot_bet_radio, slot_multi_dropdown, slot_spin_btn, slot_multi_btn]

    worker_outputs = [
        work_event_banner_html, work_career_html, work_stats_html, slot_note_html,
        *slot_choice_outputs,
        quick_summary_html, *quick_job_htmls,
        curate_brief_html, curate_choice_radio,
        quiz_card_html, quiz_choice_radio,
        batch_challenge_html, work_quotas_html, work_badges_html, work_history_empty_html, work_history_table,
    ]
    monitoring_outputs = [
        work_admin_stats_html, work_admin_workers_table, work_admin_target_dd, work_admin_audit_table,
        work_admin_workers_empty_html, work_admin_audit_empty_html,
    ]

    transition_outputs = [
        work_topbar_html, work_session_browser_state, work_session_state,
        work_auth_view, work_app_view, work_worker_view, work_admin_view, work_header_md,
        *worker_outputs,
        slot_machine_html, slot_status_md, quick_status_md, curate_status_md, quiz_status_md,
        batch_code_input, batch_status_md,
        *monitoring_outputs,
        *econ_inputs, adm_econ_cap,
        *visual_inputs, adm_slot_preview_html,
        *slot_logic_inputs, adm_rtp_html, adm_bets_html, adm_del_bet_dd,
        adm_multi_table, adm_edit_multi_dd, *package_editor_outputs,
        work_admin_setup_group, work_admin_login_group, work_auth_status_md,
        work_admin_settings_status, adm_visual_status_md, adm_slot_logic_status_md, adm_bet_crud_status,
        adm_multi_crud_status, work_admin_suspend_status,
    ]
    TRANSITION_OUTPUT_COUNT = len(transition_outputs)

    work_demo.load(
        fn=handle_boot, inputs=[work_session_browser_state, slot_bet_radio, slot_multi_dropdown],
        outputs=transition_outputs, preprocess=False,
    )
    # Gradio menyimpan nilai BrowserState yang truthy. Hapus token tersimpan ketika sesi dikosongkan.
    work_session_browser_state.change(
        fn=None, inputs=[work_session_browser_state], show_progress="hidden",
        js="""(token) => {
            if (token === "") {
                try { localStorage.removeItem("celeste_work_session_v1"); } catch (_) {}
            }
        }""",
    )
    for event in (work_card_login_btn.click, work_card_cvv_input.submit):
        event(
            fn=handle_card_login, inputs=[work_card_number_input, work_card_expiry_input, work_card_cvv_input],
            outputs=transition_outputs + [work_card_cvv_input],
        )
    wa_setup_btn.click(
        fn=handle_admin_setup, inputs=[wa_setup_username, wa_setup_display, wa_setup_password, wa_setup_confirm],
        outputs=transition_outputs + [wa_setup_password, wa_setup_confirm],
    )
    for event in (wa_login_btn.click, wa_login_password.submit):
        event(
            fn=handle_admin_login, inputs=[wa_login_username, wa_login_password],
            outputs=transition_outputs + [wa_login_password],
        )
    work_logout_btn.click(fn=handle_logout, inputs=[work_session_state], outputs=transition_outputs).then(
        fn=lambda: ("", "", ""), outputs=[work_card_number_input, work_card_expiry_input, work_card_cvv_input],
        show_progress="hidden",
    )
    work_refresh_btn.click(
        fn=handle_refresh_all, inputs=slot_inputs + [adm_audit_search], outputs=transition_outputs, preprocess=False, show_progress="minimal",
    )


    shop_snapshot_outputs = [shop_coin_balance, shop_bank_balance, shop_rates, shop_history]
    shop_refresh_outputs = [*shop_snapshot_outputs, shop_status]
    shop_quote_outputs = [[quote, summary, confirm_btn] for _, quote, _, _, summary, confirm_btn in shop_forms]
    for event in (shop_tab.select, shop_refresh_btn.click):
        event(
            handle_shop_refresh, inputs=[work_session_state], outputs=shop_refresh_outputs,
            api_visibility="private", show_progress="minimal",
        )
    work_session_state.change(
        handle_shop_session_change, inputs=[work_session_state],
        outputs=shop_refresh_outputs + [form[2] for form in shop_forms] + sum(shop_quote_outputs, []),
        api_visibility="private", show_progress="hidden",
    )
    for (direction, quote, amount, preview_btn, _, confirm_btn), outputs in zip(shop_forms, shop_quote_outputs):
        amount.input(_clear_shop_quote, outputs=outputs, api_visibility="private", show_progress="hidden")
        preview_btn.click(
            handle_shop_preview, inputs=[work_session_state, direction, amount], outputs=outputs,
            preprocess=False, trigger_mode="once", api_visibility="private", show_progress="minimal",
        )
        confirm_btn.click(
            handle_shop_confirm, inputs=[work_session_state, quote, amount], outputs=shop_refresh_outputs + outputs,
            preprocess=False, trigger_mode="once", api_visibility="private", show_progress="minimal",
        )

    # Terima pilihan lama dari klien untuk divalidasi pada daftar terbaru di service/handler.
    for control in (slot_bet_radio, slot_multi_dropdown):
        control.input(fn=handle_slot_choice, inputs=slot_inputs, outputs=slot_choice_outputs, preprocess=False, show_progress="hidden")
    for multi, button in ((False, slot_spin_btn), (True, slot_multi_btn)):
        button.click(
            fn=_make_spin_handler(multi), inputs=slot_inputs + [slot_multi_exec_radio],
            outputs=worker_outputs + [slot_machine_html, slot_status_md], preprocess=False,
            trigger_mode="once", show_progress="minimal",
        ).then(
            fn=None, js="() => { if (window.__cwUnlockIfIdle) window.__cwUnlockIfIdle(); }", show_progress="hidden",
        )
    for job_id, button in quick_job_btns:
        button.click(
            fn=_make_quick_job_handler(job_id), inputs=slot_inputs,
            outputs=worker_outputs + [quick_status_md], preprocess=False, trigger_mode="once", show_progress="minimal",
        )

    for submit_btn, refresh_btn, radio, output, submit, refresh in (
        (curate_submit_btn, curate_refresh_btn, curate_choice_radio, curate_status_md, handle_curate_submit, handle_curate_refresh),
        (quiz_submit_btn, quiz_refresh_btn, quiz_choice_radio, quiz_status_md, handle_quiz_submit, handle_quiz_refresh),
    ):
        submit_btn.click(
            fn=submit, inputs=slot_inputs + [radio], outputs=worker_outputs + [output], preprocess=False,
            trigger_mode="once", show_progress="minimal",
        )
        refresh_btn.click(
            fn=refresh, inputs=slot_inputs, outputs=worker_outputs + [output], preprocess=False, trigger_mode="once", show_progress="minimal",
        )
    for event in (batch_submit_btn.click, batch_code_input.submit):
        event(
            fn=handle_batch_submit, inputs=slot_inputs + [batch_code_input], outputs=worker_outputs + [batch_code_input, batch_status_md], preprocess=False,
            trigger_mode="once", show_progress="minimal",
        )
    batch_refresh_btn.click(
        fn=handle_batch_refresh, inputs=slot_inputs, outputs=worker_outputs + [batch_code_input, batch_status_md], preprocess=False,
        trigger_mode="once", show_progress="minimal",
    )

    adm_save_econ_btn.click(
        fn=handle_admin_save_econ, inputs=[work_session_state] + econ_inputs,
        outputs=[work_admin_settings_status] + econ_inputs + [adm_econ_cap],
    )
    visual_preview_inputs = [
        work_session_state, adm_slot_title, adm_slot_skin, adm_slot_custom_accent, adm_slot_reel_style,
        adm_slot_spin_speed, adm_slot_confetti_cb, adm_slot_near_miss_cb, adm_slot_sound_cb,
    ]
    for control in visual_preview_inputs[1:]:
        control.input(fn=handle_admin_preview_visual, inputs=visual_preview_inputs, outputs=[adm_slot_preview_html])
    adm_save_visual_btn.click(
        fn=handle_admin_save_visual, inputs=[work_session_state] + visual_inputs,
        outputs=[adm_visual_status_md] + visual_inputs + [adm_slot_preview_html, work_topbar_html],
    )

    bet_crud_outputs = [adm_bet_crud_status, adm_bets_html, adm_del_bet_dd]
    adm_add_bet_btn.click(
        fn=handle_admin_add_bet, inputs=[work_session_state, adm_new_bet_input, adm_del_bet_dd],
        outputs=bet_crud_outputs, preprocess=False, trigger_mode="once", show_progress="minimal",
    )
    adm_del_bet_btn.click(
        fn=handle_admin_del_bet, inputs=[work_session_state, adm_del_bet_dd],
        outputs=bet_crud_outputs, preprocess=False, trigger_mode="once", show_progress="minimal",
    ).then(
        fn=lambda: (False, gr.update(interactive=False)), outputs=[adm_del_bet_confirm_cb, adm_del_bet_btn], show_progress="hidden",
    )

    multi_crud_outputs = [adm_multi_crud_status, adm_multi_table, adm_edit_multi_dd, *package_editor_outputs]
    adm_edit_multi_dd.input(
        fn=handle_admin_select_multi_pkg, inputs=[work_session_state, adm_edit_multi_dd], outputs=package_editor_outputs, preprocess=False,
    )
    adm_add_multi_btn.click(
        fn=handle_admin_add_multi, inputs=[work_session_state, adm_new_multi_cnt, adm_new_multi_price, adm_edit_multi_dd],
        outputs=multi_crud_outputs, preprocess=False, trigger_mode="once", show_progress="minimal",
    )
    adm_update_multi_btn.click(
        fn=handle_admin_update_multi, inputs=[work_session_state, adm_edit_multi_dd, *package_editor_outputs],
        outputs=multi_crud_outputs, preprocess=False, trigger_mode="once", show_progress="minimal",
    )
    adm_del_multi_btn.click(
        fn=handle_admin_del_multi, inputs=[work_session_state, adm_edit_multi_dd],
        outputs=multi_crud_outputs, preprocess=False, trigger_mode="once", show_progress="minimal",
    ).then(
        fn=lambda: (False, gr.update(interactive=False)), outputs=[adm_del_multi_confirm_cb, adm_del_multi_btn], show_progress="hidden",
    )

    for control in rtp_inputs:
        control.input(fn=handle_admin_preview_rtp, inputs=[work_session_state] + rtp_inputs, outputs=[adm_rtp_html])
    for key, button in (
        ("fair", adm_preset_fair_btn), ("generous", adm_preset_gen_btn),
        ("balanced", adm_preset_bal_btn), ("strict", adm_preset_strict_btn),
    ):
        button.click(fn=_make_rng_preset_handler(key), inputs=[work_session_state], outputs=rtp_inputs + [adm_rtp_html])
    adm_save_slot_logic_btn.click(
        fn=handle_admin_save_slot_logic, inputs=[work_session_state] + slot_logic_inputs,
        outputs=[adm_slot_logic_status_md] + slot_logic_inputs + [adm_rtp_html],
    )

    adm_refresh_btn.click(
        fn=handle_admin_refresh_monitoring, inputs=[work_session_state, adm_audit_search, work_admin_target_dd],
        outputs=monitoring_outputs + [work_admin_suspend_status], show_progress="minimal",
    )
    adm_audit_search.input(
        fn=handle_admin_audit_filter, inputs=[work_session_state, adm_audit_search],
        outputs=[work_admin_audit_table, work_admin_audit_empty_html], show_progress="hidden",
    )
    adm_suspend_btn.click(
        fn=handle_admin_suspend, inputs=[work_session_state, work_admin_target_dd, adm_suspend_reason, adm_audit_search],
        outputs=monitoring_outputs + [work_admin_suspend_status], trigger_mode="once", show_progress="minimal",
    ).then(
        fn=lambda: (False, gr.update(interactive=False)), outputs=[adm_suspend_confirm_cb, adm_suspend_btn], show_progress="hidden",
    )
    adm_unsuspend_btn.click(
        fn=handle_admin_unsuspend, inputs=[work_session_state, work_admin_target_dd, adm_audit_search],
        outputs=monitoring_outputs + [work_admin_suspend_status], trigger_mode="once", show_progress="minimal",
    )
    for confirm, button in (
        (adm_del_bet_confirm_cb, adm_del_bet_btn), (adm_del_multi_confirm_cb, adm_del_multi_btn),
        (adm_suspend_confirm_cb, adm_suspend_btn),
    ):
        confirm.change(fn=lambda checked: gr.update(interactive=bool(checked)), inputs=[confirm], outputs=[button], show_progress="hidden")


if __name__ == "__main__":
    display_host = "<IP-Laptop>" if ENABLE_LAN else "127.0.0.1"
    print(f"Celeste Work Hub : http://{display_host}:{WORK_PORT}/")
    _launch_kwargs = {
        "server_name": WORK_HOST,
        "server_port": WORK_PORT,
        "share": False,
    }
    if "theme" in inspect.signature(gr.Blocks.launch).parameters:
        _launch_kwargs["theme"] = WORK_THEME
        _launch_kwargs["css"] = WORK_CSS
        _launch_kwargs["js"] = WORK_JS
        _launch_kwargs["head"] = DARK_MODE_HEAD
    work_demo.launch(**_launch_kwargs)
