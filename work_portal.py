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
  Logika & Probabilitas Slot (Kalkulator RTP, Pity System, CRUD Nominal & Paket Multi-Spin),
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

from bank_service import WORK_JOBS, format_rupiah
from config import ENABLE_LAN
from ui_theme import DARK_MODE_HEAD, UI_ENHANCE_JS, WORK_CSS, WORK_THEME
from work_service import (
    ALL_WORKERS_TARGET,
    MAX_BET_OPTIONS,
    MAX_MULTI_PACKAGES,
    SLOT_RNG_PRESETS,
    admin_add_bet_option,
    admin_add_multi_package,
    admin_adjust_worker_tickets,
    admin_remove_bet_option,
    admin_remove_multi_package,
    admin_update_multi_package,
    claim_quick_job,
    compute_slot_rtp_stats,
    get_admin_dashboard_data,
    get_work_browser_state_secret,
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

SLOT_MODE_TICKET = "Pakai Tiket Gratis"
SLOT_MODE_BET = "Taruhan Simulasi (Rp)"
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
PITY_TIER_CHOICES = [
    ("Double (2 Kembar)", "double"),
    ("Straight (Berurutan)", "straight"),
    ("Jackpot (3 Kembar)", "jackpot"),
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
        const hosts = document.querySelectorAll('#cw-slot-spin-btn, [id^="cw-slot-multi-"]');
        const list = [];
        hosts.forEach((host) => {
            const el = host.tagName === "BUTTON" ? host : host.querySelector("button");
            if (el) list.push({ id: host.id, el });
        });
        return list;
    };

    const lockSpinBtns = () => {
        getSpinBtns().forEach(({ el }) => {
            el.setAttribute("data-cw-was-disabled", el.disabled ? "1" : "0");
            el.disabled = true;
            el.classList.add("cw-btn-spinning");
        });
    };

    const unlockSpinBtns = () => {
        getSpinBtns().forEach(({ el }) => {
            const wasDis = el.getAttribute("data-cw-was-disabled") === "1";
            el.disabled = wasDis;
            el.removeAttribute("data-cw-was-disabled");
            el.classList.remove("cw-btn-spinning");
        });
    };

    const formatRpJs = (val) => {
        const n = Math.round(Number(val) || 0);
        const abs = Math.abs(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".");
        return (n < 0 ? "-Rp " : "Rp ") + abs;
    };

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
        let timers = [];
        const addTimer = (fn, ms) => {
            const id = setTimeout(() => {
                if (!aborted) fn();
            }, ms);
            timers.push(id);
            return id;
        };
        const clearAllTimers = () => {
            timers.forEach((id) => clearTimeout(id));
            timers = [];
        };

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
                '<div class="cw-hud-cell"><div class="cw-hud-label">TERKUMPUL</div><div class="cw-hud-val cw-hud-pos" data-cw-run-pay>Rp 0</div></div>' +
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
                const isTicket = payload.mode === "ticket";
                const valLbl = isTicket ? "HADIAH" : "HASIL BERSIH";
                const valNum = isTicket ? payload.total_payout_rp : payload.total_net_rp;
                const valTxt = valNum > 0 ? "+" + formatRpJs(valNum) : formatRpJs(valNum);
                const valCls = fJp ? "cw-hud-val cw-hud-gold" : (valNum > 0 ? "cw-hud-val cw-hud-pos" : (valNum < 0 ? "cw-hud-val cw-hud-neg" : "cw-hud-val"));

                let tagsHtml = "";
                const tags = [];
                if (payload.pity) tags.push('<span class="cw-slot-result-badge">PITY GUARANTEE AKTIF</span>');
                if (Array.isArray(payload.badges) && payload.badges.length > 0) {
                    tags.push('<span class="cw-slot-result-badge">Lencana: ' + payload.badges.join(", ") + '</span>');
                }
                if (tags.length > 0) tagsHtml = '<div class="cw-result-tags">' + tags.join("") + '</div>';

                resultPanel.innerHTML =
                    '<div class="cw-result-hud">' +
                    '<div class="cw-hud-cell"><div class="cw-hud-label">' + valLbl + '</div><div class="' + valCls + '">' + valTxt + '</div></div>' +
                    '<div class="cw-hud-cell"><div class="cw-hud-label">XP</div><div class="cw-hud-val cw-hud-xp">+' + payload.total_xp + ' XP</div></div>' +
                    '<div class="cw-hud-cell"><div class="cw-hud-label">SALDO BANK</div><div class="cw-hud-val">' + payload.final_bal_str + '</div></div>' +
                    '</div>' + tagsHtml + '<div class="cw-round-chips"></div>';
                const cFinal = resultPanel.querySelector(".cw-round-chips");
                rounds.forEach((r) => cFinal.appendChild(buildChipEl(r, false)));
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
                if (runPayEl) runPayEl.textContent = "+" + formatRpJs(runningPay);
                if (runXpEl) runXpEl.textContent = "+" + runningXp + " XP";
                if (runRoundEl) runRoundEl.textContent = r.i + " / " + totalN;
                if (chipsBox) chipsBox.appendChild(buildChipEl(r, true));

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

            setTimeout(() => {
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
                if (stopTicks) return;
                const elapsed = Date.now() - startTs;
                if (elapsed >= totalMs) return;
                const progress = Math.min(1, elapsed / totalMs);
                const intensity = 1.0 - progress * 0.28;
                playTick(intensity);
                const nextGap = Math.round(55 + progress * progress * 110);
                tickTimeout = setTimeout(scheduleTick, nextGap);
            };
            scheduleTick();
        }

        if (nearMiss) {
            setTimeout(() => {
                windows[2].classList.add("cw-reel-suspense");
                if (banner) banner.textContent = "HAMPIR KEMBAR 3 — MENUNGGU REEL TERAKHIR...";
                if (soundOn) playSuspense();
            }, durs[1]);
        }

        setTimeout(() => {
            stopTicks = true;
            if (tickTimeout) clearTimeout(tickTimeout);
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


def _fmt_short_rp(amount: int) -> str:
    val = abs(int(amount))
    if val >= 1_000_000:
        return f"Rp {val / 1_000_000:.1f}jt".replace(".", ",")
    if val >= 1_000 and val % 1000 == 0:
        return f"Rp {val // 1000}rb"
    if val >= 1_000:
        return f"Rp {val / 1000:.1f}rb".replace(".", ",")
    return f"Rp {val}"


def _bet_choices_from_settings(settings: dict) -> List[str]:
    return [format_rupiah(int(v)) for v in settings.get("slot_bet_options", [2_000, 5_000, 10_000])]


def _parse_bet_label(label: str, settings: dict) -> int:
    opts = list(settings.get("slot_bet_options", [2_000, 5_000, 10_000]))
    for v in opts:
        if format_rupiah(int(v)) == str(label or "").strip():
            return int(v)
    digits = "".join(ch for ch in str(label or "") if ch.isdigit())
    if digits:
        val = int(digits)
        if val in opts:
            return val
    return int(opts[0])


def _single_spin_btn_update(s: dict, mode_label: str, bet_label: str = ""):
    base_txt = str(s.get("slot_button_text", "PUTAR SLOT SEKARANG"))
    if mode_label == SLOT_MODE_BET:
        choices = _bet_choices_from_settings(s)
        active = bet_label if (bet_label in choices) else choices[0]
        label = f"{base_txt} — {active}"
    else:
        label = base_txt
    return gr.update(value=label, interactive=not bool(s.get("slot_maintenance", False)))


def _multi_btn_updates(s: dict, mode_label: str) -> list:
    is_bet = (mode_label == SLOT_MODE_BET)
    bet_enabled = bool(s.get("slot_bet_enabled", True))
    not_maint = not bool(s.get("slot_maintenance", False))
    pkgs = list(s.get("slot_multi_packages", []))

    upds = []
    for i in range(MAX_MULTI_PACKAGES):
        if i < len(pkgs):
            p = pkgs[i]
            cnt = int(p["count"])
            price = int(p["price_rp"])
            enabled = bool(p["enabled"])
            if is_bet:
                label = f"Putar {cnt}× — {format_rupiah(price)}"
                vis = enabled and bet_enabled
            else:
                label = f"Putar {cnt}× — {cnt} Tiket"
                vis = enabled
            upds.append(gr.update(value=label, visible=vis, interactive=not_maint))
        else:
            upds.append(gr.update(visible=False))
    return upds


def _render_admin_bets_html(s: dict) -> str:
    opts = list(s.get("slot_bet_options", []))
    if not opts:
        return '<div class="cw-ctrl-note">Belum ada nominal taruhan.</div>'
    chips = "".join(f'<span class="cw-admin-chip">{html.escape(format_rupiah(v))}</span>' for v in opts)
    return f'<div class="cw-admin-chips">{chips}</div>'


def _admin_del_bet_choices(s: dict) -> list:
    return [(format_rupiah(int(v)), int(v)) for v in s.get("slot_bet_options", [])]


def _format_admin_multi_rows(s: dict) -> list:
    rows = []
    for idx, p in enumerate(s.get("slot_multi_packages", []), start=1):
        cnt = int(p["count"])
        price = int(p["price_rp"])
        per_spin = int(round(price / max(1, cnt)))
        rows.append([
            f"#{idx}",
            f"{cnt}×",
            format_rupiah(price),
            format_rupiah(per_spin),
            "AKTIF" if p.get("enabled", True) else "NONAKTIF",
        ])
    return rows


def _admin_multi_choices(s: dict) -> list:
    out = []
    for idx, p in enumerate(s.get("slot_multi_packages", []), start=1):
        st = "AKTIF" if p.get("enabled", True) else "NONAKTIF"
        out.append((f"#{idx} — {int(p['count'])}× ({format_rupiah(p['price_rp'])}) [{st}]", idx))
    return out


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
    mult = float(snap.get("event_multiplier", 1.0))
    banner = str(snap.get("event_banner", "") or "").strip()
    if mult == 1.0 and not banner:
        return ""
    badge_txt = f"EVENT {mult:g}×" if mult != 1.0 else "PENGUMUMAN"
    text_txt = banner or f"Bonus penggali upah kerja aktif sebesar {mult:g}× untuk seluruh tugas & misi!"
    return f"""
    <div class="cw-event-banner">
        <span class="cw-event-badge">{html.escape(badge_txt)}</span>
        <span class="cw-event-text">{html.escape(text_txt)}</span>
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
                <span class="cw-xp-pill">Multiplier Pangkat {rank['multiplier']:g}×</span>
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


def _render_worker_stats_html(snap: dict) -> str:
    total_mult = float(snap.get("total_multiplier", 1.0))
    rank_mult = float(snap["rank"]["multiplier"])
    ev_mult = float(snap.get("event_multiplier", 1.0))
    mult_sub = f"Pangkat {rank_mult:g}× × Event {ev_mult:g}×"
    return f"""
    <div class="cw-stats-grid">
        <div class="cw-stat-card">
            <div class="cw-stat-label">Saldo Celeste Bank</div>
            <div class="cw-stat-value">{html.escape(format_rupiah(snap['balance_rp']))}</div>
            <div class="cw-stat-sub">Sinkron real-time ke rekening bank</div>
        </div>
        <div class="cw-stat-card">
            <div class="cw-stat-label">Penghasilan Hari Ini</div>
            <div class="cw-stat-value">{html.escape(format_rupiah(snap['work_earned_today_rp']))}</div>
            <div class="cw-stat-sub">Total karier: {html.escape(format_rupiah(snap['total_earned_rp']))}</div>
        </div>
        <div class="cw-stat-card cw-stat-card-violet">
            <div class="cw-stat-label">Tiket Mini Game</div>
            <div class="cw-stat-value">{int(snap['free_tickets'])} tiket</div>
            <div class="cw-stat-sub">Maks. simpan {int(snap['max_stored_tickets'])} • refill {int(snap['daily_free_tickets'])}/hari</div>
        </div>
        <div class="cw-stat-card cw-stat-card-violet">
            <div class="cw-stat-label">Multiplier Total Upah</div>
            <div class="cw-stat-value">{total_mult:g}×</div>
            <div class="cw-stat-sub">{html.escape(mult_sub)}</div>
        </div>
    </div>
    """


def _build_reel_strip_html(final_digit: int, filler_count: int) -> str:
    cells = [str(secrets.randbelow(10)) for _ in range(filler_count)]
    cells.append(str(final_digit))
    return "".join(f'<div class="cw-reel-cell">{html.escape(c)}</div>' for c in cells)


def _render_result_summary_html(spin_result: dict) -> str:
    """HUD Metric Strip 3-kolom minimalis (tanpa mengulang angka/tier yang sudah tampil di atas)."""
    xp_g = int(spin_result["xp_gained"])
    new_bal = format_rupiah(spin_result["new_balance_rp"])
    is_jp = spin_result["tier"] in ("mega_jackpot", "jackpot")

    if spin_result["mode"] == "ticket":
        pay = int(spin_result["payout_rp"])
        val_label = "HADIAH"
        val_text = f"+{format_rupiah(pay)}" if pay > 0 else "Rp 0"
        val_cls = "cw-hud-val cw-hud-gold" if is_jp else ("cw-hud-val cw-hud-pos" if pay > 0 else "cw-hud-val")
    else:
        net = int(spin_result["net_rp"])
        val_label = "HASIL BERSIH"
        if net > 0:
            val_text = f"+{format_rupiah(net)}"
            val_cls = "cw-hud-val cw-hud-gold" if is_jp else "cw-hud-val cw-hud-pos"
        elif net < 0:
            val_text = format_rupiah(net)
            val_cls = "cw-hud-val cw-hud-neg"
        else:
            val_text = "Rp 0"
            val_cls = "cw-hud-val"

    hud_html = (
        f'<div class="cw-result-hud">'
        f'<div class="cw-hud-cell"><div class="cw-hud-label">{val_label}</div><div class="{val_cls}">{html.escape(val_text)}</div></div>'
        f'<div class="cw-hud-cell"><div class="cw-hud-label">XP</div><div class="cw-hud-val cw-hud-xp">+{xp_g} XP</div></div>'
        f'<div class="cw-hud-cell"><div class="cw-hud-label">SALDO BANK</div><div class="cw-hud-val">{html.escape(new_bal)}</div></div>'
        f'</div>'
    )

    tags = []
    if spin_result.get("pity_triggered"):
        tags.append('<span class="cw-slot-result-badge">PITY GUARANTEE AKTIF</span>')
    badges = spin_result.get("new_badge_titles") or []
    if badges:
        tags.append(f'<span class="cw-slot-result-badge">Lencana: {html.escape(", ".join(badges))}</span>')
    tags_html = f'<div class="cw-result-tags">{"".join(tags)}</div>' if tags else ""

    chips_html = ""
    rounds = spin_result.get("rounds") or []
    if int(spin_result.get("spin_count", 1)) > 1 and rounds:
        chip_items = []
        for r in rounds:
            d_txt = "-".join(str(x) for x in r["digits"])
            r_pay = int(r["payout_rp"])
            r_tier = r["tier"]
            if r_tier in ("mega_jackpot", "jackpot"):
                cls = "cw-rchip cw-rchip-jp"
                extra = f" ★ +{_fmt_short_rp(r_pay)}"
            elif r_pay > 0 and r_tier != "base":
                cls = "cw-rchip cw-rchip-win"
                extra = f" +{_fmt_short_rp(r_pay)}"
            elif r_pay > 0:
                cls = "cw-rchip"
                extra = f" +{_fmt_short_rp(r_pay)}"
            else:
                cls = "cw-rchip"
                extra = ""
            chip_items.append(f'<span class="{cls}">#{int(r["index"])} {d_txt}{html.escape(extra)}</span>')
        chips_html = f'<div class="cw-round-chips">{"".join(chip_items)}</div>'

    return hud_html + tags_html + chips_html


def _encode_auto_rounds_b64(spin_result: dict) -> str:
    payload = {
        "mode": spin_result["mode"],
        "total_payout_rp": int(spin_result["payout_rp"]),
        "total_net_rp": int(spin_result["net_rp"]),
        "total_xp": int(spin_result["xp_gained"]),
        "final_bal_str": format_rupiah(spin_result["new_balance_rp"]),
        "final_banner": str(spin_result["tier_label"]),
        "final_tier": str(spin_result["tier"]),
        "best_digits": list(spin_result["digits"]),
        "pity": bool(spin_result.get("pity_triggered")),
        "badges": list(spin_result.get("new_badge_titles") or []),
        "rounds": [
            {
                "i": int(r["index"]),
                "d": list(r["digits"]),
                "tier": str(r["tier"]),
                "label": str(r["tier_label"]),
                "pay": int(r["payout_rp"]),
                "xp": int(r["xp_gain"]),
                "short_pay": _fmt_short_rp(r["payout_rp"]),
            }
            for r in (spin_result.get("rounds") or [])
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
    bet_enabled = bool(settings.get("slot_bet_enabled", True))

    maint_html = ""
    if settings.get("slot_maintenance", False) and not is_preview:
        maint_msg = html.escape(str(settings.get("slot_maintenance_msg", "Mesin Slot Mini sedang dalam pemeliharaan.")))
        maint_html = f'<div class="cw-maint-box"><strong>MAINTENANCE SLOT MINI:</strong> {maint_msg}</div>'

    pills_html = []
    if worker_snap:
        pity_th = int(worker_snap.get("slot_pity_threshold", 0))
        if pity_th > 0:
            streak = int(worker_snap.get("bet_miss_streak", 0))
            hot_cls = "cw-pity-pill cw-pity-pill-hot" if (streak + 1 >= pity_th) else "cw-pity-pill"
            pills_html.append(f'<span class="{hot_cls}">Pity: {streak}/{pity_th}</span>')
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
        near_miss = bool(spin_result.get("near_miss"))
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
        banner_txt = "PRATINJAU KABINET" if is_preview else "SIAP DIPUTAR — PILIH MODE & TEKAN PUTAR"
        result_panel = '<div class="cw-slot-result-panel"></div>'

    cab_html = f"""
    {maint_html}
    <div class="cw-slot-cabinet cw-skin-{html.escape(skin)}"{inline_style}{data_attrs}>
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

    t_mega = format_rupiah(settings.get("slot_ticket_mega_rp", 50_000))
    t_tri = format_rupiah(settings.get("slot_ticket_triple_rp", 25_000))
    t_str = format_rupiah(settings.get("slot_ticket_straight_rp", 10_000))
    t_dbl = format_rupiah(settings.get("slot_ticket_double_rp", 8_000))
    t_min = format_rupiah(settings.get("slot_ticket_base_min_rp", 2_000))
    t_max = format_rupiah(max(int(settings.get("slot_ticket_base_min_rp", 2_000)), 24 * int(settings.get("slot_ticket_base_step_rp", 200))))
    m_mega = f"{float(settings.get('slot_bet_mega_mult', 15.0)):g}×" if bet_enabled else "Nonaktif"
    m_tri = f"{float(settings.get('slot_bet_triple_mult', 8.0)):g}×" if bet_enabled else "Nonaktif"
    m_str = f"{float(settings.get('slot_bet_straight_mult', 3.0)):g}×" if bet_enabled else "Nonaktif"
    m_dbl = f"{float(settings.get('slot_bet_double_mult', 2.0)):g}×" if bet_enabled else "Nonaktif"
    rng_label = "Fair RNG (0–9)" if settings.get("slot_rng_mode") == "fair" else "Custom Win-Rate"

    return cab_html + f"""
    <div class="cw-payout-grid">
        <div class="cw-payout-item"><strong>7 - 7 - 7 (Mega)</strong><span>Tiket: {html.escape(t_mega)} • Bet: {html.escape(m_mega)}</span></div>
        <div class="cw-payout-item"><strong>3 Kembar (Triple)</strong><span>Tiket: {html.escape(t_tri)} • Bet: {html.escape(m_tri)}</span></div>
        <div class="cw-payout-item"><strong>Berurutan (Straight)</strong><span>Tiket: {html.escape(t_str)} • Bet: {html.escape(m_str)}</span></div>
        <div class="cw-payout-item"><strong>2 Kembar (Double)</strong><span>Tiket: {html.escape(t_dbl)} • Bet: {html.escape(m_dbl)}</span></div>
        <div class="cw-payout-item"><strong>Lainnya • {html.escape(rng_label)}</strong><span>Tiket: {html.escape(t_min)}–{html.escape(t_max)}</span></div>
    </div>
    """


def _render_rtp_card_html(settings: dict) -> str:
    stats = compute_slot_rtp_stats(settings)
    rtp_cls = "cw-rtp-metric cw-rtp-good" if stats["bet_rtp_pct"] <= 100.0 else "cw-rtp-metric cw-rtp-warn"
    mode_txt = "Fair RNG Alami (0–9 Seragam)" if stats["rng_mode"] == "fair" else "Custom Win-Rate (%)"
    return f"""
    <div class="cw-rtp-box">
        <strong>Kalkulator Matematika &amp; Estimasi RTP &mdash; {html.escape(mode_txt)}</strong>
        <div class="cw-rtp-grid">
            <div class="{rtp_cls}"><span>Estimasi RTP (Bet)</span><strong>{stats['bet_rtp_pct']:g}%</strong></div>
            <div class="cw-rtp-metric"><span>House Edge</span><strong>{stats['house_edge_pct']:g}%</strong></div>
            <div class="cw-rtp-metric"><span>Win Rate Total</span><strong>{stats['win_rate_pct']:g}%</strong></div>
            <div class="cw-rtp-metric"><span>Zonk / Base Rate</span><strong>{stats['miss_rate_pct']:g}%</strong></div>
            <div class="cw-rtp-metric"><span>Nilai Tiket Rata-rata</span><strong>{html.escape(format_rupiah(stats['ticket_ev_rp']))}</strong></div>
        </div>
        <div style="font-size:11.5px;opacity:0.8;margin-top:8px;">
            Mega 7-7-7: <strong>{stats['p_mega_pct']:g}%</strong> &bull;
            Triple: <strong>{stats['p_triple_pct']:g}%</strong> &bull;
            Straight: <strong>{stats['p_straight_pct']:g}%</strong> &bull;
            Double: <strong>{stats['p_double_pct']:g}%</strong>
            *(Belum memperhitungkan bonus Pity System)*
        </div>
    </div>
    """


def _render_quick_job_card_html(job: dict, ticket_req: bool = False) -> str:
    cost_pill = '<span class="cw-ticket-cost-pill">Biaya: 1 Tiket</span>' if ticket_req else ""
    return f"""
    <div class="cw-job-card">
        <div class="cw-job-head">
            <div class="cw-job-title">{html.escape(job['title'])}</div>
            <div class="cw-job-badge">{html.escape(job['badge'])}</div>
        </div>
        <div class="cw-job-desc">{html.escape(job['desc'])}</div>
        <div class="cw-job-footer">
            <span class="cw-job-reward">+{html.escape(format_rupiah(job['effective_reward']))}</span>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
                {cost_pill}
                <span class="cw-xp-pill">+{int(job['xp'])} XP</span>
            </div>
        </div>
    </div>
    """


def _render_curate_html(snap: dict) -> str:
    ch = snap["curate_challenge"]
    reward_str = format_rupiah(snap["curate_effective_reward"])
    req_t = bool(snap.get("settings", {}).get("ticket_req_curate", False))
    t_pill = (
        '<span class="cw-ticket-cost-pill">Biaya: 1 Tiket</span>'
        if req_t
        else ""
    )
    t_suffix = "" if req_t else " • +1 Tiket"
    opts_html = "".join(
        f'<div class="cw-prompt-choice"><span class="cw-opt-tag">Opsi {html.escape(o["label"])}</span>'
        f'{html.escape(o["text"])}</div>'
        for o in ch.get("options", [])
    )
    return f"""
    <div class="cw-brief-box">
        <div class="cw-job-head">
            <div class="cw-brief-title">Brief Klien: {html.escape(ch.get('title', ''))}</div>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
                {t_pill}
                <span class="cw-xp-pill">+{html.escape(reward_str)} • +{int(snap['curate_xp'])} XP{t_suffix}</span>
            </div>
        </div>
        <p class="cw-brief-text">{html.escape(ch.get('brief', ''))}</p>
        <div class="cw-option-list">{opts_html}</div>
    </div>
    """


def _render_quiz_html(snap: dict) -> str:
    ch = snap["quiz_challenge"]
    reward_str = format_rupiah(snap["quiz_effective_reward"])
    req_t = bool(snap.get("settings", {}).get("ticket_req_quiz", False))
    t_pill = (
        '<span class="cw-ticket-cost-pill">Biaya: 1 Tiket</span>'
        if req_t
        else ""
    )
    t_suffix = "" if req_t else " • +1 Tiket"
    opts_html = "".join(
        f'<div class="cw-prompt-choice"><span class="cw-opt-tag">{html.escape(o["label"])}</span>'
        f'{html.escape(o["text"])}</div>'
        for o in ch.get("options", [])
    )
    return f"""
    <div class="cw-quiz-box">
        <div class="cw-job-head">
            <div class="cw-brief-title">Kategori: {html.escape(ch.get('category', 'Kreatif'))}</div>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
                {t_pill}
                <span class="cw-xp-pill">+{html.escape(reward_str)} • +{int(snap['quiz_xp'])} XP{t_suffix}</span>
            </div>
        </div>
        <p class="cw-brief-text"><strong>{html.escape(ch.get('question', ''))}</strong></p>
        <div class="cw-option-list">{opts_html}</div>
    </div>
    """


def _render_batch_html(snap: dict) -> str:
    ch = snap["batch_challenge"]
    reward_str = format_rupiah(snap["batch_effective_reward"])
    req_t = bool(snap.get("settings", {}).get("ticket_req_batch", False))
    t_txt = "Biaya: 1 Tiket" if req_t else "+1 Tiket"
    return f"""
    <div class="cw-batch-ticket">
        <div class="cw-batch-meta">
            Node {html.escape(str(ch.get('node_id', 'CPU-01')))} &bull;
            Model: {html.escape(str(ch.get('model', 'Deliberate v6')))} &bull;
            {int(ch.get('frames', 8))} Frame &bull;
            Hadiah +{html.escape(reward_str)} / +{int(snap['batch_xp'])} XP / {t_txt}
        </div>
        <div class="cw-batch-code">{html.escape(str(ch.get('code', 'CLST-0000-000')))}</div>
        <div class="cw-batch-hint">Ketik ulang kode batch di atas secara presisi (teks dikunci dari seleksi copy-paste).</div>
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


def _format_activity_rows(items: List[dict]) -> list:
    rows = []
    for it in items:
        net = int(it.get("net_rp", 0))
        net_str = f"+{format_rupiah(net)}" if net > 0 else format_rupiah(net)
        td = int(it.get("ticket_delta", 0))
        td_str = f"+{td}" if td > 0 else (str(td) if td < 0 else "-")
        rows.append([
            _fmt_time(it.get("time", "")),
            str(it.get("category", "")),
            str(it.get("title", "")),
            net_str,
            f"+{int(it.get('xp', 0))} XP",
            td_str,
        ])
    return rows


def _render_admin_stats_html(stats: dict) -> str:
    net_house = int(stats.get("slot_net_house_rp", 0))
    net_str = f"+{format_rupiah(net_house)}" if net_house > 0 else format_rupiah(net_house)
    return f"""
    <div class="cw-stats-grid">
        <div class="cw-stat-card">
            <div class="cw-stat-label">Total Pekerja Terdaftar</div>
            <div class="cw-stat-value">{int(stats.get('worker_count', 0))} orang</div>
            <div class="cw-stat-sub">Ditangguhkan: {int(stats.get('suspended_count', 0))}</div>
        </div>
        <div class="cw-stat-card">
            <div class="cw-stat-label">Total Gaji &amp; Misi Keluar</div>
            <div class="cw-stat-value">{html.escape(format_rupiah(stats.get('total_paid_rp', 0)))}</div>
            <div class="cw-stat-sub">Cepat: {html.escape(format_rupiah(stats.get('total_quick_paid_rp', 0)))} • Misi: {html.escape(format_rupiah(stats.get('total_mission_paid_rp', 0)))}</div>
        </div>
        <div class="cw-stat-card cw-stat-card-violet">
            <div class="cw-stat-label">Slot Mini (Taruhan vs Payout)</div>
            <div class="cw-stat-value">{html.escape(net_str)}</div>
            <div class="cw-stat-sub">Masuk: {html.escape(format_rupiah(stats.get('total_slot_bet_rp', 0)))} • Keluar: {html.escape(format_rupiah(stats.get('total_slot_payout_rp', 0)))}</div>
        </div>
        <div class="cw-stat-card cw-stat-card-violet">
            <div class="cw-stat-label">Aktivitas Slot Global</div>
            <div class="cw-stat-value">{int(stats.get('total_slot_spins', 0))} spin</div>
            <div class="cw-stat-sub">Total Jackpot: {int(stats.get('total_slot_jackpots', 0))} kali</div>
        </div>
    </div>
    """


def _format_admin_workers_rows(workers: List[dict]) -> list:
    rows = []
    for w in workers:
        st = f"DITANGGUHKAN ({w['suspend_reason']})" if w["suspended"] else "AKTIF"
        rows.append([
            w["bank_username"],
            w["account_number"],
            f"Lv.{w['level']} {w['rank_title']}",
            str(w["xp"]),
            f"{w['streak_days']} hr",
            f"{int(w['free_tickets'])} tiket",
            format_rupiah(w["total_earned_rp"]),
            f"{w['slot_spins']} / {w['slot_jackpots']}",
            st,
        ])
    return rows


def _format_admin_audit_rows(items: List[dict]) -> list:
    rows = []
    for it in items:
        net = int(it.get("net_rp", 0))
        net_str = f"+{format_rupiah(net)}" if net > 0 else format_rupiah(net)
        rows.append([
            _fmt_time(it.get("time", "")),
            str(it.get("worker", "")),
            str(it.get("category", "")),
            str(it.get("title", "")),
            net_str,
            f"+{int(it.get('xp', 0))} XP",
        ])
    return rows


def _auth_mode_updates():
    has_adm = has_work_admin()
    return (
        gr.update(visible=not has_adm),
        gr.update(visible=has_adm),
    )


def _econ_values(s: dict) -> tuple:
    q = s.get("quick_job_rewards", {})
    return (
        float(s.get("event_multiplier", 1.0)),
        str(s.get("event_banner", "")),
        int(s.get("daily_free_tickets", 5)),
        int(s.get("max_stored_tickets", 30)),
        bool(s.get("ticket_req_quick", False)),
        bool(s.get("ticket_req_curate", False)),
        bool(s.get("ticket_req_quiz", False)),
        bool(s.get("ticket_req_batch", False)),
        int(q.get("review_prompt", 5_000)),
        int(q.get("kurasi_gambar", 8_000)),
        int(q.get("desain_mini", 15_000)),
        int(q.get("shift_malam", 25_000)),
        int(s.get("curate_base_reward", 12_000)),
        int(s.get("curate_xp", 35)),
        int(s.get("quiz_base_reward", 10_000)),
        int(s.get("quiz_xp", 30)),
        int(s.get("batch_base_reward", 14_000)),
        int(s.get("batch_xp", 35)),
    )


def _visual_values(s: dict) -> tuple:
    return (
        str(s.get("portal_title", "CELESTE WORK HUB")),
        str(s.get("portal_tagline", "")),
        str(s.get("slot_title", "CELESTE MINI SLOT • 3-REEL ANGKA ACAK")),
        str(s.get("slot_button_text", "PUTAR SLOT SEKARANG")),
        str(s.get("slot_skin", "imperial_gold")),
        str(s.get("slot_custom_accent", "")),
        str(s.get("slot_reel_style", "classic")),
        str(s.get("slot_spin_speed", "normal")),
        bool(s.get("slot_confetti_enabled", True)),
        bool(s.get("slot_near_miss_enabled", True)),
        bool(s.get("slot_sound_default", True)),
    )


def _slot_logic_values(s: dict) -> tuple:
    return (
        bool(s.get("slot_maintenance", False)),
        str(s.get("slot_maintenance_msg", "")),
        bool(s.get("slot_bet_enabled", True)),
        int(s.get("slot_ticket_mega_rp", 50_000)),
        int(s.get("slot_ticket_triple_rp", 25_000)),
        int(s.get("slot_ticket_straight_rp", 10_000)),
        int(s.get("slot_ticket_double_rp", 8_000)),
        int(s.get("slot_ticket_base_min_rp", 2_000)),
        int(s.get("slot_ticket_base_step_rp", 200)),
        float(s.get("slot_bet_mega_mult", 15.0)),
        float(s.get("slot_bet_triple_mult", 8.0)),
        float(s.get("slot_bet_straight_mult", 3.0)),
        float(s.get("slot_bet_double_mult", 2.0)),
        str(s.get("slot_rng_mode", "fair")),
        float(s.get("slot_prob_mega_pct", 0.1)),
        float(s.get("slot_prob_triple_pct", 0.9)),
        float(s.get("slot_prob_straight_pct", 1.6)),
        float(s.get("slot_prob_double_pct", 27.0)),
        int(s.get("slot_cooldown_seconds", 0)),
        int(s.get("slot_daily_spin_limit", 0)),
        int(s.get("slot_pity_threshold", 0)),
        str(s.get("slot_pity_min_tier", "double")),
    )


def _slot_bet_visibility(mode_label: str, slot_bet_enabled: bool):
    return gr.update(visible=(mode_label == SLOT_MODE_BET) and bool(slot_bet_enabled))


# ═══════════════════════════════════════════════════════════════
# TRANSITION BUILDERS (EXACT OUTPUT PARITY WITH transition_outputs)
# ═══════════════════════════════════════════════════════════════

def _build_locked_tuple(msg: str = "") -> tuple:
    setup_upd, login_upd = _auth_mode_updates()
    s = get_work_settings()
    bet_choices = _bet_choices_from_settings(s)
    del_bet_choices = _admin_del_bet_choices(s)
    multi_choices = _admin_multi_choices(s)
    return (
        _render_topbar_html(s),                     # topbar
        "",                                         # browser state
        "",                                         # ram state
        gr.update(visible=True),                    # auth view
        gr.update(visible=False),                   # app view
        gr.update(visible=False),                   # worker view
        gr.update(visible=False),                   # admin view
        "",                                         # header md
        "",                                         # event banner
        "",                                         # career html
        "",                                         # stats html
        "",                                         # slot machine html
        gr.update(value=SLOT_MODE_TICKET),          # slot mode radio
        gr.update(choices=bet_choices, value=bet_choices[0], visible=False),  # slot bet radio
        _single_spin_btn_update(s, SLOT_MODE_TICKET, bet_choices[0]),         # slot_spin_btn
        *_multi_btn_updates(s, SLOT_MODE_TICKET),   # 8 multi buttons
        "",                                         # slot_status_md
        "", "", "", "",                             # 4 quick job htmls
        "",                                         # quick_status_md
        "",                                         # curate brief
        gr.update(value="A"),                       # curate choice
        "",                                         # curate status
        "",                                         # quiz card
        gr.update(value="A"),                       # quiz choice
        "",                                         # quiz status
        "",                                         # batch ticket
        "",                                         # batch code input
        "",                                         # batch status
        "",                                         # badges html
        [],                                         # history table
        "",                                         # admin stats
        [],                                         # admin workers table
        gr.update(choices=[], value=None),          # admin target dd
        gr.update(choices=[("Semua Pekerja (Massal)", ALL_WORKERS_TARGET)], value=ALL_WORKERS_TARGET),  # adm_ticket_target_dd
        [],                                         # admin audit table
        *_econ_values(s),                           # 18 econ inputs
        *_visual_values(s),                         # 11 visual inputs
        _render_slot_machine_html(s, is_preview=True),  # adm_slot_preview_html
        *_slot_logic_values(s),                     # 22 slot logic inputs
        _render_rtp_card_html(s),                   # adm_rtp_html
        _render_admin_bets_html(s),                 # adm_bets_html
        gr.update(choices=del_bet_choices, value=del_bet_choices[-1][1] if del_bet_choices else None),  # adm_del_bet_dd
        _format_admin_multi_rows(s),                # adm_multi_table
        gr.update(choices=multi_choices, value=multi_choices[0][1] if multi_choices else None),         # adm_edit_multi_dd
        setup_upd,                                  # work_admin_setup_group
        login_upd,                                  # work_admin_login_group
        msg,                                        # work_auth_status_md
        "",                                         # work_admin_settings_status
        "",                                         # adm_visual_status_md
        "",                                         # adm_slot_logic_status_md
        "",                                         # adm_bet_crud_status
        "",                                         # adm_multi_crud_status
        "",                                         # work_admin_suspend_status
        "",                                         # adm_ticket_status_md
    )


def _build_worker_tuple(token: str, slot_html: Optional[str] = None, mode_label: str = SLOT_MODE_TICKET, bet_label: str = "") -> tuple:
    ok, err, snap = get_worker_snapshot(token)
    if not ok or not snap:
        return _build_locked_tuple(f"**Sesi berakhir:** {err}" if err else "")

    setup_upd, login_upd = _auth_mode_updates()
    s = snap["settings"]
    bet_enabled = bool(snap.get("slot_bet_enabled", True))
    mode_choices = [SLOT_MODE_TICKET, SLOT_MODE_BET] if bet_enabled else [SLOT_MODE_TICKET]
    active_mode = mode_label if (mode_label in mode_choices) else SLOT_MODE_TICKET
    bet_choices = _bet_choices_from_settings(s)
    active_bet = bet_label if (bet_label in bet_choices) else bet_choices[0]
    del_bet_choices = _admin_del_bet_choices(s)
    multi_choices = _admin_multi_choices(s)

    header_md = (
        f"**{snap['holder_name']}** &bull; Kartu: `9999 •••• •••• {snap['card_last4']}` "
        f"&bull; Rek: `{snap['account_number']}`"
    )
    q_req = bool(s.get("ticket_req_quick", False))
    q_htmls = [_render_quick_job_card_html(j, ticket_req=q_req) for j in snap["quick_jobs"]]
    while len(q_htmls) < 4:
        q_htmls.append("")

    final_slot_html = slot_html if slot_html is not None else _render_slot_machine_html(s, worker_snap=snap)

    return (
        _render_topbar_html(s),
        token,
        token,
        gr.update(visible=False),
        gr.update(visible=True),
        gr.update(visible=True),
        gr.update(visible=False),
        header_md,
        _render_event_banner_html(snap),
        _render_career_html(snap),
        _render_worker_stats_html(snap),
        final_slot_html,
        gr.update(choices=mode_choices, value=active_mode),
        gr.update(choices=bet_choices, value=active_bet, visible=(active_mode == SLOT_MODE_BET and bet_enabled)),
        _single_spin_btn_update(s, active_mode, active_bet),
        *_multi_btn_updates(s, active_mode),
        "",
        q_htmls[0], q_htmls[1], q_htmls[2], q_htmls[3],
        "",
        _render_curate_html(snap),
        gr.update(value="A"),
        "",
        _render_quiz_html(snap),
        gr.update(value="A"),
        "",
        _render_batch_html(snap),
        "",
        "",
        _render_badges_html(snap),
        _format_activity_rows(snap["recent_activity"]),
        "",
        [],
        gr.update(choices=[], value=None),
        gr.update(choices=[("Semua Pekerja (Massal)", ALL_WORKERS_TARGET)], value=ALL_WORKERS_TARGET),
        [],
        *_econ_values(s),
        *_visual_values(s),
        _render_slot_machine_html(s, is_preview=True),
        *_slot_logic_values(s),
        _render_rtp_card_html(s),
        _render_admin_bets_html(s),
        gr.update(choices=del_bet_choices, value=del_bet_choices[-1][1] if del_bet_choices else None),
        _format_admin_multi_rows(s),
        gr.update(choices=multi_choices, value=multi_choices[0][1] if multi_choices else None),
        setup_upd,
        login_upd,
        "", "", "", "", "", "", "", "",
    )


def _build_admin_tuple(token: str, admin_ctx: dict, audit_kw: str = "") -> tuple:
    ok, err, data = get_admin_dashboard_data(token, audit_keyword=audit_kw)
    if not ok:
        return _build_locked_tuple(f"**Sesi Admin berakhir:** {err}" if err else "")

    setup_upd, login_upd = _auth_mode_updates()
    s = data["settings"]
    bet_choices = _bet_choices_from_settings(s)
    del_bet_choices = _admin_del_bet_choices(s)
    multi_choices = _admin_multi_choices(s)
    header_md = (
        f"**{admin_ctx.get('display_name') or admin_ctx['username']}** "
        f"&bull; Role: `ADMIN WORK HUB` &bull; Pengaturan Visual, Ekonomi & Audit"
    )
    return (
        _render_topbar_html(s),
        token,
        token,
        gr.update(visible=False),
        gr.update(visible=True),
        gr.update(visible=False),
        gr.update(visible=True),
        header_md,
        "", "", "", "",
        gr.update(value=SLOT_MODE_TICKET),
        gr.update(choices=bet_choices, value=bet_choices[0], visible=False),
        _single_spin_btn_update(s, SLOT_MODE_TICKET, bet_choices[0]),
        *_multi_btn_updates(s, SLOT_MODE_TICKET),
        "",
        "", "", "", "",
        "",
        "",
        gr.update(value="A"),
        "",
        "",
        gr.update(value="A"),
        "",
        "",
        "",
        "",
        "",
        [],
        _render_admin_stats_html(data["stats"]),
        _format_admin_workers_rows(data["workers"]),
        gr.update(choices=data["worker_choices"], value=None),
        gr.update(choices=data["ticket_target_choices"], value=ALL_WORKERS_TARGET),
        _format_admin_audit_rows(data["audit_log"]),
        *_econ_values(s),
        *_visual_values(s),
        _render_slot_machine_html(s, is_preview=True),
        *_slot_logic_values(s),
        _render_rtp_card_html(s),
        _render_admin_bets_html(s),
        gr.update(choices=del_bet_choices, value=del_bet_choices[-1][1] if del_bet_choices else None),
        _format_admin_multi_rows(s),
        gr.update(choices=multi_choices, value=multi_choices[0][1] if multi_choices else None),
        setup_upd,
        login_upd,
        "", "", "", "", "", "", "", "",
    )


def _worker_partial_updates(snap: dict) -> tuple:
    q_req = bool(snap.get("settings", {}).get("ticket_req_quick", False))
    q_htmls = [_render_quick_job_card_html(j, ticket_req=q_req) for j in snap["quick_jobs"]]
    while len(q_htmls) < 4:
        q_htmls.append("")
    return (
        _render_event_banner_html(snap),
        _render_career_html(snap),
        _render_worker_stats_html(snap),
        q_htmls[0], q_htmls[1], q_htmls[2], q_htmls[3],
        _render_curate_html(snap),
        _render_quiz_html(snap),
        _render_batch_html(snap),
        _render_badges_html(snap),
        _format_activity_rows(snap["recent_activity"]),
    )


# ═══════════════════════════════════════════════════════════════
# EVENT HANDLERS
# ═══════════════════════════════════════════════════════════════

def handle_boot(browser_token: str, mode_label: str, bet_label: str = ""):
    role, ctx, err = resolve_work_session(browser_token)
    if role == "worker":
        return _build_worker_tuple(browser_token, mode_label=mode_label, bet_label=bet_label)
    if role == "work_admin" and ctx:
        return _build_admin_tuple(browser_token, ctx)
    return _build_locked_tuple(f"**Perhatian:** {err}" if err else "")


def handle_card_login(card_number: str, expiry: str, cvv: str):
    ok, msg, token = login_worker_with_card(card_number, expiry, cvv)
    if not ok or not token:
        return _build_locked_tuple(f"**Gagal:** {msg}") + (gr.update(),)
    return _build_worker_tuple(token) + ("",)


def handle_admin_setup(username: str, display_name: str, password: str, confirm_pw: str):
    ok, msg, token = setup_first_work_admin(username, password, confirm_pw, display_name=display_name)
    if not ok or not token:
        return _build_locked_tuple(f"**Gagal:** {msg}") + ("", "")
    role, ctx, _ = resolve_work_session(token)
    if role == "work_admin" and ctx:
        return _build_admin_tuple(token, ctx) + ("", "")
    return _build_locked_tuple("") + ("", "")


def handle_admin_login(username: str, password: str):
    ok, msg, token = login_work_admin(username, password)
    if not ok or not token:
        return _build_locked_tuple(f"**Gagal:** {msg}") + ("",)
    role, ctx, _ = resolve_work_session(token)
    if role == "work_admin" and ctx:
        return _build_admin_tuple(token, ctx) + ("",)
    return _build_locked_tuple("") + ("",)


def handle_logout(token: str):
    logout_work_session(token)
    return _build_locked_tuple("Anda telah keluar dari Celeste Work Hub.")


def handle_refresh_all(token: str, mode_label: str, bet_label: str, audit_kw: str):
    role, ctx, err = resolve_work_session(token)
    if role == "worker":
        return _build_worker_tuple(token, mode_label=mode_label, bet_label=bet_label)
    if role == "work_admin" and ctx:
        return _build_admin_tuple(token, ctx, audit_kw=audit_kw)
    return _build_locked_tuple(f"**Sesi berakhir:** {err}" if err else "")


def handle_slot_mode_change(mode_label: str, bet_label: str):
    s = get_work_settings()
    return (
        _slot_bet_visibility(mode_label, bool(s.get("slot_bet_enabled", True))),
        _single_spin_btn_update(s, mode_label, bet_label),
        *_multi_btn_updates(s, mode_label),
    )


def handle_slot_bet_change(mode_label: str, bet_label: str):
    return _single_spin_btn_update(get_work_settings(), mode_label, bet_label)


def _make_spin_handler(multi_pkg: int):
    def _handler(token: str, mode_label: str, bet_label: str, multi_exec: str):
        settings = get_work_settings()
        mode = "bet" if mode_label == SLOT_MODE_BET else "ticket"
        bet_rp = _parse_bet_label(bet_label, settings) if (mode == "bet" and multi_pkg == 0) else None
        ok, msg, res = spin_mini_slot(token, mode, bet_rp, multi_pkg=multi_pkg)
        ok_s, err_s, snap = get_worker_snapshot(token)
        if not ok_s or not snap:
            return (
                (gr.update(),) * 12
                + (gr.update(), f"**Sesi berakhir:** {err_s}", gr.update())
                + (gr.update(),) * MAX_MULTI_PACKAGES
            )

        if ok and res:
            exec_mode = multi_exec if multi_pkg >= 1 else MULTI_EXEC_INSTANT
            slot_html = _render_slot_machine_html(
                snap["settings"], spin_result=res, worker_snap=snap, multi_exec=exec_mode
            )
            status_md = ""
        else:
            slot_html = _render_slot_machine_html(snap["settings"], spin_result=None, worker_snap=snap)
            status_md = f"**Gagal:** {msg}"

        return (
            *_worker_partial_updates(snap),
            slot_html,
            status_md,
            _single_spin_btn_update(snap["settings"], mode_label, bet_label),
            *_multi_btn_updates(snap["settings"], mode_label),
        )
    return _handler


def _make_quick_job_handler(job_id: str):
    def _handler(token: str):
        ok, msg, _ = claim_quick_job(token, job_id)
        ok_s, err_s, snap = get_worker_snapshot(token)
        if not ok_s or not snap:
            return (gr.update(),) * 13 + (f"**Sesi berakhir:** {err_s}",)
        return (*_worker_partial_updates(snap), msg if ok else f"**Gagal:** {msg}")
    return _handler


def handle_curate_submit(token: str, choice_label: str):
    ok, msg, _ = submit_curate_answer(token, choice_label)
    ok_s, err_s, snap = get_worker_snapshot(token)
    if not ok_s or not snap:
        return (gr.update(),) * 13 + (f"**Sesi berakhir:** {err_s}",)
    return (*_worker_partial_updates(snap), msg if ok else f"**Belum tepat:** {msg}")


def handle_curate_refresh(token: str):
    ok, msg, _ = refresh_curate_challenge(token)
    ok_s, err_s, snap = get_worker_snapshot(token)
    if not ok_s or not snap:
        return (gr.update(),) * 13 + (f"**Sesi berakhir:** {err_s}",)
    return (*_worker_partial_updates(snap), msg if ok else f"**Gagal:** {msg}")


def handle_quiz_submit(token: str, choice_label: str):
    ok, msg, _ = submit_quiz_answer(token, choice_label)
    ok_s, err_s, snap = get_worker_snapshot(token)
    if not ok_s or not snap:
        return (gr.update(),) * 13 + (f"**Sesi berakhir:** {err_s}",)
    return (*_worker_partial_updates(snap), msg if ok else f"**Belum tepat:** {msg}")


def handle_quiz_refresh(token: str):
    ok, msg, _ = refresh_quiz_challenge(token)
    ok_s, err_s, snap = get_worker_snapshot(token)
    if not ok_s or not snap:
        return (gr.update(),) * 13 + (f"**Sesi berakhir:** {err_s}",)
    return (*_worker_partial_updates(snap), msg if ok else f"**Gagal:** {msg}")


def handle_batch_submit(token: str, code_input: str):
    ok, msg, _ = submit_batch_code(token, code_input)
    ok_s, err_s, snap = get_worker_snapshot(token)
    if not ok_s or not snap:
        return (gr.update(),) * 14 + (f"**Sesi berakhir:** {err_s}",)
    next_input = "" if ok else gr.update()
    return (*_worker_partial_updates(snap), next_input, msg if ok else f"**Belum cocok:** {msg}")


def handle_batch_refresh(token: str):
    ok, msg, _ = refresh_batch_challenge(token)
    ok_s, err_s, snap = get_worker_snapshot(token)
    if not ok_s or not snap:
        return (gr.update(),) * 14 + (f"**Sesi berakhir:** {err_s}",)
    return (*_worker_partial_updates(snap), "", msg if ok else f"**Gagal:** {msg}")


def handle_admin_save_econ(
    token: str,
    event_mult, event_banner, daily_t, max_t,
    treq_quick, treq_curate, treq_quiz, treq_batch,
    q_review, q_kurasi, q_desain, q_shift,
    c_rew, c_xp, qz_rew, qz_xp, b_rew, b_xp,
):
    patch = {
        "event_multiplier": event_mult,
        "event_banner": event_banner,
        "daily_free_tickets": daily_t,
        "max_stored_tickets": max_t,
        "ticket_req_quick": bool(treq_quick),
        "ticket_req_curate": bool(treq_curate),
        "ticket_req_quiz": bool(treq_quiz),
        "ticket_req_batch": bool(treq_batch),
        "quick_job_rewards": {
            "review_prompt": q_review,
            "kurasi_gambar": q_kurasi,
            "desain_mini": q_desain,
            "shift_malam": q_shift,
        },
        "curate_base_reward": c_rew,
        "curate_xp": c_xp,
        "quiz_base_reward": qz_rew,
        "quiz_xp": qz_xp,
        "batch_base_reward": b_rew,
        "batch_xp": b_xp,
    }
    ok, msg, saved = update_work_settings(token, patch)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return (f"{prefix} {msg}", *_econ_values(saved))


def handle_admin_preview_visual(
    slot_title, slot_skin, slot_custom_accent, slot_reel_style,
    slot_spin_speed, slot_confetti, slot_near_miss, slot_sound_def,
):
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
    token: str,
    portal_title, portal_tagline, slot_title, slot_btn_text,
    slot_skin, slot_custom_accent, slot_reel_style, slot_spin_speed,
    slot_confetti, slot_near_miss, slot_sound_def,
    cur_mode, cur_bet,
):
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
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return (
        f"{prefix} {msg}",
        *_visual_values(saved),
        _render_slot_machine_html(saved, is_preview=True),
        _render_topbar_html(saved),
        _single_spin_btn_update(saved, cur_mode or SLOT_MODE_TICKET, cur_bet or ""),
    )


def handle_admin_preview_rtp(
    t_mega, t_triple, t_straight, t_double, t_base_min, t_base_step,
    m_mega, m_triple, m_straight, m_double,
    rng_mode, p_mega, p_triple, p_straight, p_double,
):
    cur = get_work_settings()
    cur.update({
        "slot_ticket_mega_rp": t_mega,
        "slot_ticket_triple_rp": t_triple,
        "slot_ticket_straight_rp": t_straight,
        "slot_ticket_double_rp": t_double,
        "slot_ticket_base_min_rp": t_base_min,
        "slot_ticket_base_step_rp": t_base_step,
        "slot_bet_mega_mult": m_mega,
        "slot_bet_triple_mult": m_triple,
        "slot_bet_straight_mult": m_straight,
        "slot_bet_double_mult": m_double,
        "slot_rng_mode": rng_mode,
        "slot_prob_mega_pct": p_mega,
        "slot_prob_triple_pct": p_triple,
        "slot_prob_straight_pct": p_straight,
        "slot_prob_double_pct": p_double,
    })
    return _render_rtp_card_html(cur)


def _make_rng_preset_handler(preset_key: str):
    def _handler(
        t_mega, t_triple, t_straight, t_double, t_base_min, t_base_step,
        m_mega, m_triple, m_straight, m_double,
    ):
        preset = SLOT_RNG_PRESETS[preset_key]
        cur = get_work_settings()
        cur.update({
            "slot_ticket_mega_rp": t_mega,
            "slot_ticket_triple_rp": t_triple,
            "slot_ticket_straight_rp": t_straight,
            "slot_ticket_double_rp": t_double,
            "slot_ticket_base_min_rp": t_base_min,
            "slot_ticket_base_step_rp": t_base_step,
            "slot_bet_mega_mult": m_mega,
            "slot_bet_triple_mult": m_triple,
            "slot_bet_straight_mult": m_straight,
            "slot_bet_double_mult": m_double,
            **preset,
        })
        return (
            preset["slot_rng_mode"],
            preset["slot_prob_mega_pct"],
            preset["slot_prob_triple_pct"],
            preset["slot_prob_straight_pct"],
            preset["slot_prob_double_pct"],
            _render_rtp_card_html(cur),
        )
    return _handler


def _bet_sync_outputs(saved: dict, msg: str, cur_mode: str) -> tuple:
    bet_choices = _bet_choices_from_settings(saved)
    del_choices = _admin_del_bet_choices(saved)
    return (
        msg,
        _render_admin_bets_html(saved),
        gr.update(choices=del_choices, value=del_choices[-1][1] if del_choices else None),
        gr.update(choices=bet_choices, value=bet_choices[0]),
        _single_spin_btn_update(saved, cur_mode or SLOT_MODE_TICKET, bet_choices[0]),
    )


def handle_admin_add_bet(token: str, new_amount, cur_mode: str):
    ok, msg, saved = admin_add_bet_option(token, new_amount)
    return _bet_sync_outputs(saved, f"{'**Berhasil:**' if ok else '**Gagal:**'} {msg}", cur_mode)


def handle_admin_del_bet(token: str, target_amount, cur_mode: str):
    ok, msg, saved = admin_remove_bet_option(token, target_amount)
    return _bet_sync_outputs(saved, f"{'**Berhasil:**' if ok else '**Gagal:**'} {msg}", cur_mode)


def _multi_sync_outputs(saved: dict, msg: str, cur_mode: str) -> tuple:
    m_choices = _admin_multi_choices(saved)
    return (
        msg,
        _format_admin_multi_rows(saved),
        gr.update(choices=m_choices, value=m_choices[0][1] if m_choices else None),
        *_multi_btn_updates(saved, cur_mode or SLOT_MODE_TICKET),
    )


def handle_admin_select_multi_pkg(pkg_idx):
    s = get_work_settings()
    pkgs = list(s.get("slot_multi_packages", []))
    try:
        idx = int(pkg_idx)
    except (TypeError, ValueError):
        return gr.update(), gr.update(), gr.update()
    if 1 <= idx <= len(pkgs):
        p = pkgs[idx - 1]
        return int(p["count"]), int(p["price_rp"]), bool(p.get("enabled", True))
    return gr.update(), gr.update(), gr.update()


def handle_admin_add_multi(token: str, count, price_rp, cur_mode: str):
    ok, msg, saved = admin_add_multi_package(token, count, price_rp, enabled=True)
    return _multi_sync_outputs(saved, f"{'**Berhasil:**' if ok else '**Gagal:**'} {msg}", cur_mode)


def handle_admin_update_multi(token: str, pkg_idx, count, price_rp, enabled, cur_mode: str):
    ok, msg, saved = admin_update_multi_package(token, pkg_idx, count, price_rp, enabled=bool(enabled))
    return _multi_sync_outputs(saved, f"{'**Berhasil:**' if ok else '**Gagal:**'} {msg}", cur_mode)


def handle_admin_del_multi(token: str, pkg_idx, cur_mode: str):
    ok, msg, saved = admin_remove_multi_package(token, pkg_idx)
    return _multi_sync_outputs(saved, f"{'**Berhasil:**' if ok else '**Gagal:**'} {msg}", cur_mode)


def handle_admin_save_slot_logic(
    token: str,
    maint_cb, maint_msg, bet_cb,
    t_mega, t_triple, t_straight, t_double, t_base_min, t_base_step,
    m_mega, m_triple, m_straight, m_double,
    rng_mode, p_mega, p_triple, p_straight, p_double,
    cooldown, daily_limit, pity_th, pity_tier,
    cur_worker_mode, cur_worker_bet,
):
    patch = {
        "slot_maintenance": bool(maint_cb),
        "slot_maintenance_msg": maint_msg,
        "slot_bet_enabled": bool(bet_cb),
        "slot_ticket_mega_rp": t_mega,
        "slot_ticket_triple_rp": t_triple,
        "slot_ticket_straight_rp": t_straight,
        "slot_ticket_double_rp": t_double,
        "slot_ticket_base_min_rp": t_base_min,
        "slot_ticket_base_step_rp": t_base_step,
        "slot_bet_mega_mult": m_mega,
        "slot_bet_triple_mult": m_triple,
        "slot_bet_straight_mult": m_straight,
        "slot_bet_double_mult": m_double,
        "slot_rng_mode": rng_mode,
        "slot_prob_mega_pct": p_mega,
        "slot_prob_triple_pct": p_triple,
        "slot_prob_straight_pct": p_straight,
        "slot_prob_double_pct": p_double,
        "slot_cooldown_seconds": cooldown,
        "slot_daily_spin_limit": daily_limit,
        "slot_pity_threshold": pity_th,
        "slot_pity_min_tier": pity_tier,
    }
    ok, msg, saved = update_work_settings(token, patch)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    mode = cur_worker_mode or SLOT_MODE_TICKET
    return (
        f"{prefix} {msg}",
        *_slot_logic_values(saved),
        _render_rtp_card_html(saved),
        _single_spin_btn_update(saved, mode, cur_worker_bet or ""),
        *_multi_btn_updates(saved, mode),
    )


def handle_admin_refresh_monitoring(token: str, audit_kw: str):
    ok, err, data = get_admin_dashboard_data(token, audit_keyword=audit_kw)
    if not ok:
        return gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), f"**Gagal:** {err}"
    return (
        _render_admin_stats_html(data["stats"]),
        _format_admin_workers_rows(data["workers"]),
        gr.update(choices=data["worker_choices"]),
        gr.update(choices=data["ticket_target_choices"]),
        _format_admin_audit_rows(data["audit_log"]),
        "Data monitoring & audit diperbarui.",
    )


def handle_admin_suspend(token: str, target_user: str, reason: str, audit_kw: str):
    ok, msg = set_worker_suspension(token, target_user, suspended=True, reason=reason)
    ok_d, _, data = get_admin_dashboard_data(token, audit_keyword=audit_kw)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    if not ok_d:
        return gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), f"{prefix} {msg}"
    return (
        _render_admin_stats_html(data["stats"]),
        _format_admin_workers_rows(data["workers"]),
        gr.update(choices=data["worker_choices"], value=target_user),
        gr.update(choices=data["ticket_target_choices"]),
        _format_admin_audit_rows(data["audit_log"]),
        f"{prefix} {msg}",
    )


def handle_admin_unsuspend(token: str, target_user: str, audit_kw: str):
    ok, msg = set_worker_suspension(token, target_user, suspended=False, reason="")
    ok_d, _, data = get_admin_dashboard_data(token, audit_keyword=audit_kw)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    if not ok_d:
        return gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), f"{prefix} {msg}"
    return (
        _render_admin_stats_html(data["stats"]),
        _format_admin_workers_rows(data["workers"]),
        gr.update(choices=data["worker_choices"], value=target_user),
        gr.update(choices=data["ticket_target_choices"]),
        _format_admin_audit_rows(data["audit_log"]),
        f"{prefix} {msg}",
    )


def _make_admin_ticket_handler(action: str):
    def _handler(token: str, target_user: str, amount, reason: str, audit_kw: str):
        ok, msg, _ = admin_adjust_worker_tickets(token, target_user, action, amount, reason)
        ok_d, _, data = get_admin_dashboard_data(token, audit_keyword=audit_kw)
        prefix = "**Berhasil:**" if ok else "**Gagal:**"
        if not ok_d:
            return gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), f"{prefix} {msg}"
        return (
            _render_admin_stats_html(data["stats"]),
            _format_admin_workers_rows(data["workers"]),
            gr.update(choices=data["worker_choices"]),
            gr.update(choices=data["ticket_target_choices"], value=target_user or ALL_WORKERS_TARGET),
            _format_admin_audit_rows(data["audit_log"]),
            f"{prefix} {msg}",
        )
    return _handler


# ═══════════════════════════════════════════════════════════════
# ANTARMUKA CELESTE WORK HUB
# ═══════════════════════════════════════════════════════════════

_init_settings = get_work_settings()
_init_bet_choices = _bet_choices_from_settings(_init_settings)
_init_del_bet_choices = _admin_del_bet_choices(_init_settings)
_init_multi_choices = _admin_multi_choices(_init_settings)
_init_pkgs = list(_init_settings.get("slot_multi_packages", []))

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
                                <p class="ci-auth-subtitle">Buat akun Admin Work pertama untuk mengatur visual, logika Slot Mini, paket Multi-Spin, event multiplier, &amp; monitoring pekerja.</p>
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

            work_auth_status_md = gr.Markdown("")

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
                work_career_html = gr.HTML("")
                work_stats_html = gr.HTML("")

                with gr.Tabs():
                    # TAB 1: SLOT MINI (2 PANEL BERDAMPINGAN ANTI-BINGUNG)
                    with gr.TabItem("Slot Mini"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### Mesin Slot Mini (3-Reel Angka Acak)\n"
                                "Putar menggunakan **Tiket Spin Gratis** atau **Taruhan Simulasi (`Rp`)** langsung dari saldo Celeste Bank Anda."
                            )
                            slot_machine_html = gr.HTML(_render_slot_machine_html(_init_settings))

                            slot_mode_radio = gr.Radio(
                                choices=[SLOT_MODE_TICKET, SLOT_MODE_BET],
                                value=SLOT_MODE_TICKET,
                                label="Mode Putaran",
                            )

                            with gr.Row(equal_height=True):
                                # PANEL KIRI: PUTAR TUNGGAL (1×) — Aksen Oranye
                                with gr.Column(scale=1, min_width=290, elem_classes=["cw-ctrl-card", "cw-ctrl-single"]):
                                    gr.HTML("""
                                        <div class="cw-ctrl-head">
                                            <span class="cw-ctrl-badge-single">Putar Tunggal (1×)</span>
                                        </div>
                                        <p class="cw-ctrl-note">Nominal di bawah <strong>khusus</strong> untuk tombol putar oranye (1×).</p>
                                    """)
                                    slot_bet_radio = gr.Radio(
                                        choices=_init_bet_choices,
                                        value=_init_bet_choices[0],
                                        label="Nominal Taruhan 1×",
                                        visible=False,
                                    )
                                    slot_spin_btn = gr.Button(
                                        str(_init_settings["slot_button_text"]),
                                        variant="primary",
                                        elem_id="cw-slot-spin-btn",
                                    )

                                # PANEL KANAN: PAKET MULTI-SPIN — Aksen Violet
                                with gr.Column(scale=1, min_width=290, elem_classes=["cw-ctrl-card", "cw-ctrl-multi"]):
                                    gr.HTML("""
                                        <div class="cw-ctrl-head">
                                            <span class="cw-ctrl-badge-multi">Paket Multi-Spin</span>
                                        </div>
                                        <p class="cw-ctrl-note">Harga paket <strong>tetap &amp; terpisah</strong> dari nominal taruhan 1× di kiri.</p>
                                    """)
                                    slot_multi_exec_radio = gr.Radio(
                                        choices=[MULTI_EXEC_AUTO, MULTI_EXEC_INSTANT],
                                        value=MULTI_EXEC_AUTO,
                                        label="Mode Putar Multi-Spin",
                                    )
                                    slot_multi_btns = []
                                    with gr.Column(elem_classes=["cw-multi-btn-grid"]):
                                        for i in range(MAX_MULTI_PACKAGES):
                                            vis = i < len(_init_pkgs) and bool(_init_pkgs[i].get("enabled", True))
                                            lbl = (
                                                f"Putar {int(_init_pkgs[i]['count'])}× — {int(_init_pkgs[i]['count'])} Tiket"
                                                if i < len(_init_pkgs)
                                                else ""
                                            )
                                            slot_multi_btns.append(
                                                gr.Button(
                                                    lbl,
                                                    variant="secondary",
                                                    visible=vis,
                                                    elem_id=f"cw-slot-multi-{i}-btn",
                                                    elem_classes=["cw-multi-pkg-btn"],
                                                )
                                            )

                            slot_status_md = gr.Markdown("")

                    # TAB 2: TUGAS CEPAT (1-KLIK)
                    with gr.TabItem("Tugas Cepat"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### Tugas Cepat (1-Klik)\n"
                                "Upah di bawah sudah otomatis dikalikan dengan **Multiplier Pangkat** dan **Event Multiplier** aktif."
                            )
                            quick_status_md = gr.Markdown("")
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

                    # TAB 3: KURASI PROMPT AI
                    with gr.TabItem("Kurasi Prompt AI"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### Misi Kurasi Prompt AI\n"
                                "Pilih satu opsi prompt yang paling akurat, detail, dan bebas cacat sesuai **Brief Klien** "
                                "untuk meraih upah, XP, dan **+1 Tiket Spin**."
                            )
                            curate_brief_html = gr.HTML("")
                            curate_choice_radio = gr.Radio(choices=["A", "B", "C"], value="A", label="Pilih Opsi Prompt Terbaik")
                            with gr.Row():
                                curate_submit_btn = gr.Button("Kirim Kurasi", variant="primary", scale=2)
                                curate_refresh_btn = gr.Button("Ganti Brief", variant="secondary", scale=1)
                            curate_status_md = gr.Markdown("")

                    # TAB 4: KUIS KREATIF
                    with gr.TabItem("Kuis Kreatif"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### Kuis Kreatif & AI Studio\n"
                                "Uji pengetahuan Anda seputar fotografi, komposisi, warna, dan parameter AI Image Generation "
                                "untuk mendapatkan upah, XP, dan **+1 Tiket Spin**."
                            )
                            quiz_card_html = gr.HTML("")
                            quiz_choice_radio = gr.Radio(choices=["A", "B", "C", "D"], value="A", label="Pilih Jawaban Anda")
                            with gr.Row():
                                quiz_submit_btn = gr.Button("Kirim Jawaban", variant="primary", scale=2)
                                quiz_refresh_btn = gr.Button("Soal Berikutnya", variant="secondary", scale=1)
                            quiz_status_md = gr.Markdown("")

                    # TAB 5: VERIFIKASI KODE BATCH
                    with gr.TabItem("Verifikasi Kode Batch"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### Verifikasi Kode Batch Operator\n"
                                "Ketik ulang kode batch yang tampil pada tiket operator secara akurat "
                                "untuk bonus upah, XP, dan **+1 Tiket Spin**."
                            )
                            batch_ticket_html = gr.HTML("")
                            batch_code_input = gr.Textbox(label="Masukkan Kode Batch", placeholder="Contoh: CLST-ABCD-234")
                            with gr.Row():
                                batch_submit_btn = gr.Button("Verifikasi Batch", variant="primary", scale=2)
                                batch_refresh_btn = gr.Button("Buat Kode Baru", variant="secondary", scale=1)
                            batch_status_md = gr.Markdown("")

                    # TAB 6: PROFIL & RIWAYAT
                    with gr.TabItem("Profil & Riwayat"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Galeri Lencana Karier (Achievements)")
                            work_badges_html = gr.HTML("")
                            gr.Markdown("### 30 Aktivitas Kerja & Slot Terbaru")
                            work_history_table = gr.Dataframe(
                                headers=["Waktu", "Kategori", "Aktivitas", "Nominal Bersih", "XP", "Tiket"],
                                datatype=["str", "str", "str", "str", "str", "str"],
                                interactive=False,
                                label="Riwayat Aktivitas",
                            )

            # ───────────────────────────────────────────────────
            #  TAMPILAN ADMIN WORK HUB (4 TAB DINAMIS)
            # ───────────────────────────────────────────────────
            with gr.Column(visible=False) as work_admin_view:
                work_admin_stats_html = gr.HTML("")

                with gr.Tabs():
                    # TAB ADMIN 1: EKONOMI MISI & EVENT
                    with gr.TabItem("Ekonomi Misi & Event"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Kontrol Event Bonus & Kuota Tiket Harian")
                            with gr.Row():
                                adm_event_mult = gr.Number(value=1.0, minimum=0.5, maximum=5.0, step=0.25, label="Event Multiplier Global (×)")
                                adm_daily_tickets = gr.Number(value=5, minimum=0, maximum=50, precision=0, label="Kuota Tiket Gratis Harian")
                                adm_max_tickets = gr.Number(value=30, minimum=5, maximum=200, precision=0, label="Batas Maksimal Simpan Tiket")
                            adm_event_banner = gr.Textbox(
                                label="Banner Pengumuman Event (Kosongkan untuk menyembunyikan)",
                                placeholder="Contoh: Event Akhir Pekan! Seluruh upah kerja dikalikan 2×!",
                            )
                            gr.Markdown("#### Aturan Konsumsi Tiket Universal pada Mini Game Lain")
                            with gr.Row():
                                adm_treq_quick = gr.Checkbox(value=False, label="Tugas Cepat Wajib 1 Tiket")
                                adm_treq_curate = gr.Checkbox(value=False, label="Kurasi Prompt Wajib 1 Tiket")
                                adm_treq_quiz = gr.Checkbox(value=False, label="Kuis Kreatif Wajib 1 Tiket")
                                adm_treq_batch = gr.Checkbox(value=False, label="Kode Batch Wajib 1 Tiket")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Tarif Upah Dasar Tugas Cepat (Rp)")
                            with gr.Row():
                                adm_q_review = gr.Number(value=5_000, minimum=100, precision=0, label="Review Prompt AI")
                                adm_q_kurasi = gr.Number(value=8_000, minimum=100, precision=0, label="Kurasi Galeri")
                                adm_q_desain = gr.Number(value=15_000, minimum=100, precision=0, label="Freelance Desain Mini")
                                adm_q_shift = gr.Number(value=25_000, minimum=100, precision=0, label="Shift Operator Render")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Tarif Upah Dasar & XP Misi Interaktif")
                            with gr.Row():
                                adm_curate_reward = gr.Number(value=12_000, minimum=100, precision=0, label="Kurasi Prompt (Rp)")
                                adm_curate_xp = gr.Number(value=35, minimum=0, precision=0, label="Kurasi Prompt (XP)")
                                adm_quiz_reward = gr.Number(value=10_000, minimum=100, precision=0, label="Kuis Kreatif (Rp)")
                                adm_quiz_xp = gr.Number(value=30, minimum=0, precision=0, label="Kuis Kreatif (XP)")
                            with gr.Row():
                                adm_batch_reward = gr.Number(value=14_000, minimum=100, precision=0, label="Kode Batch (Rp)")
                                adm_batch_xp = gr.Number(value=35, minimum=0, precision=0, label="Kode Batch (XP)")
                            adm_save_econ_btn = gr.Button("Simpan Ekonomi Misi & Event", variant="primary")
                            work_admin_settings_status = gr.Markdown("")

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
                            adm_visual_status_md = gr.Markdown("")

                    # TAB ADMIN 3: LOGIKA, NOMINAL DINAMIS, PAKET MULTI-SPIN & PROBABILITAS
                    with gr.TabItem("Logika & Probabilitas Slot"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(f"### Kelola Nominal Taruhan 1× (Dinamis, s/d {MAX_BET_OPTIONS} Pilihan)")
                            adm_bets_html = gr.HTML(_render_admin_bets_html(_init_settings))
                            with gr.Row():
                                adm_new_bet_input = gr.Number(value=25_000, minimum=100, maximum=10_000_000, precision=0, label="Tambah Nominal Baru (Rp)", scale=2)
                                adm_add_bet_btn = gr.Button("+ Tambah Nominal", variant="primary", scale=1)
                            with gr.Row():
                                adm_del_bet_dd = gr.Dropdown(
                                    choices=_init_del_bet_choices,
                                    value=_init_del_bet_choices[-1][1] if _init_del_bet_choices else None,
                                    label="Pilih Nominal untuk Dihapus",
                                    scale=2,
                                )
                                adm_del_bet_btn = gr.Button("Hapus Nominal", variant="stop", scale=1)
                            adm_bet_crud_status = gr.Markdown("")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(f"### Kelola Tombol Paket Multi-Spin (Dinamis, s/d {MAX_MULTI_PACKAGES} Tombol Persegi Panjang)")
                            adm_multi_table = gr.Dataframe(
                                headers=["#", "Putaran", "Harga Paket", "Efektif / Spin", "Status"],
                                datatype=["str", "str", "str", "str", "str"],
                                value=_format_admin_multi_rows(_init_settings),
                                interactive=False,
                                label="Daftar Paket Multi-Spin Aktif",
                            )
                            gr.Markdown("#### Tambah Paket Multi-Spin Baru")
                            with gr.Row():
                                adm_new_multi_cnt = gr.Number(value=25, minimum=2, maximum=100, precision=0, label="Jumlah Putaran (2–100)")
                                adm_new_multi_price = gr.Number(value=40_000, minimum=200, maximum=10_000_000, precision=0, label="Harga Paket (Rp)")
                                adm_add_multi_btn = gr.Button("+ Tambah Paket Multi-Spin", variant="primary")
                            gr.Markdown("#### Edit atau Hapus Paket Terdaftar")
                            with gr.Row():
                                adm_edit_multi_dd = gr.Dropdown(
                                    choices=_init_multi_choices,
                                    value=_init_multi_choices[0][1] if _init_multi_choices else None,
                                    label="Pilih Paket",
                                )
                                adm_edit_multi_cnt = gr.Number(value=int(_init_pkgs[0]["count"]) if _init_pkgs else 5, minimum=2, maximum=100, precision=0, label="Putaran Baru")
                                adm_edit_multi_price = gr.Number(value=int(_init_pkgs[0]["price_rp"]) if _init_pkgs else 9_000, minimum=200, maximum=10_000_000, precision=0, label="Harga Baru (Rp)")
                                adm_edit_multi_en = gr.Checkbox(value=bool(_init_pkgs[0]["enabled"]) if _init_pkgs else True, label="Aktif")
                            with gr.Row():
                                adm_update_multi_btn = gr.Button("Perbarui Paket", variant="secondary")
                                adm_del_multi_btn = gr.Button("Hapus Paket", variant="stop")
                            adm_multi_crud_status = gr.Markdown("")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Operasional & Mode Maintenance")
                            with gr.Row():
                                adm_slot_maint_cb = gr.Checkbox(value=False, label="Mode Maintenance Slot Mini (Kunci Sementara)")
                                adm_slot_bet_cb = gr.Checkbox(value=True, label="Izinkan Mode Taruhan Simulasi (Rp)")
                            adm_slot_maint_msg = gr.Textbox(value=_init_settings["slot_maintenance_msg"], label="Pesan Maintenance untuk Pekerja")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Tabel Hadiah Tiket (Rp) & Multiplier Taruhan (×)")
                            with gr.Row():
                                adm_t_mega = gr.Number(value=50_000, minimum=0, precision=0, label="Tiket: 7-7-7 Mega (Rp)")
                                adm_t_triple = gr.Number(value=25_000, minimum=0, precision=0, label="Tiket: 3 Kembar (Rp)")
                                adm_t_straight = gr.Number(value=10_000, minimum=0, precision=0, label="Tiket: Straight (Rp)")
                                adm_t_double = gr.Number(value=8_000, minimum=0, precision=0, label="Tiket: Double (Rp)")
                            with gr.Row():
                                adm_t_base_min = gr.Number(value=2_000, minimum=0, precision=0, label="Tiket: Base Min (Rp)")
                                adm_t_base_step = gr.Number(value=200, minimum=0, precision=0, label="Tiket: Base per Poin Digit (Rp)")
                            with gr.Row():
                                adm_m_mega = gr.Number(value=15.0, minimum=0, maximum=200, step=0.5, label="Bet: 7-7-7 Mega (×)")
                                adm_m_triple = gr.Number(value=8.0, minimum=0, maximum=200, step=0.5, label="Bet: 3 Kembar (×)")
                                adm_m_straight = gr.Number(value=3.0, minimum=0, maximum=200, step=0.25, label="Bet: Straight (×)")
                                adm_m_double = gr.Number(value=2.0, minimum=0, maximum=200, step=0.25, label="Bet: Double (×)")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Mode Probabilitas (RNG) & Kalkulator RTP")
                            adm_rng_mode = gr.Radio(choices=RNG_MODE_CHOICES, value="fair", label="Mode Undian Angka")
                            with gr.Row():
                                adm_preset_fair_btn = gr.Button("Preset Fair Alami", variant="secondary")
                                adm_preset_gen_btn = gr.Button("Preset Dermawan", variant="secondary")
                                adm_preset_bal_btn = gr.Button("Preset Seimbang", variant="secondary")
                                adm_preset_strict_btn = gr.Button("Preset Ketat", variant="secondary")
                            with gr.Row():
                                adm_p_mega = gr.Number(value=0.1, minimum=0, maximum=50, step=0.1, label="Peluang Mega 7-7-7 (%)")
                                adm_p_triple = gr.Number(value=0.9, minimum=0, maximum=50, step=0.1, label="Peluang Triple (%)")
                                adm_p_straight = gr.Number(value=1.6, minimum=0, maximum=50, step=0.1, label="Peluang Straight (%)")
                                adm_p_double = gr.Number(value=27.0, minimum=0, maximum=90, step=0.5, label="Peluang Double (%)")
                            adm_rtp_html = gr.HTML(_render_rtp_card_html(_init_settings))

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Proteksi Permainan & Pity System (Anti-Zonk Beruntun)")
                            with gr.Row():
                                adm_slot_cooldown = gr.Number(value=0, minimum=0, maximum=60, precision=0, label="Cooldown Antar Spin (detik)")
                                adm_slot_daily_limit = gr.Number(value=0, minimum=0, maximum=1000, precision=0, label="Batas Spin Harian (0 = Bebas)")
                                adm_slot_pity_th = gr.Number(value=0, minimum=0, maximum=30, precision=0, label="Pity Threshold (0 = Nonaktif)")
                                adm_slot_pity_tier = gr.Dropdown(choices=PITY_TIER_CHOICES, value="double", label="Hadiah Minimum Pity")
                            adm_save_slot_logic_btn = gr.Button("Simpan Logika & Probabilitas Slot", variant="primary")
                            adm_slot_logic_status_md = gr.Markdown("")

                    # TAB ADMIN 4: MONITORING PEKERJA & AUDIT
                    with gr.TabItem("Monitoring Pekerja & Audit"):
                        with gr.Column(elem_classes=["ci-card"]):
                            with gr.Row():
                                gr.Markdown("### Daftar Pekerja & Penangguhan Akses", scale=3)
                                adm_refresh_btn = gr.Button("Perbarui Monitoring", variant="secondary", scale=0)
                            work_admin_workers_table = gr.Dataframe(
                                headers=["Username Bank", "No. Rekening", "Pangkat", "XP", "Streak", "Tiket", "Total Upah", "Spin / JP", "Status"],
                                datatype=["str", "str", "str", "str", "str", "str", "str", "str", "str"],
                                interactive=False,
                                label="Daftar Pekerja Celeste Work Hub",
                            )
                            with gr.Row():
                                work_admin_target_dd = gr.Dropdown(choices=[], value=None, allow_custom_value=False, label="Pilih Pekerja", scale=2)
                                adm_suspend_reason = gr.Textbox(label="Alasan Penangguhan (Opsional)", placeholder="Contoh: Aktivitas tidak wajar / jeda evaluasi", scale=2)
                            with gr.Row():
                                adm_suspend_btn = gr.Button("Tangguhkan Pekerja", variant="stop")
                                adm_unsuspend_btn = gr.Button("Aktifkan Kembali", variant="secondary")
                            work_admin_suspend_status = gr.Markdown("")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### Kelola Tiket Mini Game Pekerja\n"
                                "Tambah, kurangi, atau setel saldo **Tiket Universal** untuk 1 pekerja atau seluruh pekerja sekaligus "
                                "(opsi Tambah & Setel dapat melewati batas maksimal simpan tiket; Kurangi dibatasi minimal `0`)."
                            )
                            with gr.Row():
                                adm_ticket_target_dd = gr.Dropdown(
                                    choices=[("Semua Pekerja (Massal)", ALL_WORKERS_TARGET)],
                                    value=ALL_WORKERS_TARGET,
                                    allow_custom_value=False,
                                    label="Target Pekerja (Individu atau Massal)",
                                    scale=2,
                                )
                                adm_ticket_amount = gr.Number(value=5, minimum=0, maximum=10_000, precision=0, label="Jumlah Tiket", scale=1)
                                adm_ticket_reason = gr.Textbox(
                                    label="Catatan / Alasan (Opsional)",
                                    placeholder="Contoh: Bonus event akhir pekan / koreksi tiket",
                                    scale=2,
                                )
                            with gr.Row():
                                adm_ticket_add_btn = gr.Button("+ Tambah Tiket", variant="primary")
                                adm_ticket_sub_btn = gr.Button("- Kurangi Tiket", variant="stop")
                                adm_ticket_set_btn = gr.Button("Setel ke Angka", variant="secondary")
                            adm_ticket_status_md = gr.Markdown("")

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Audit Aktivitas Global (Read-Only)")
                            adm_audit_search = gr.Textbox(label="Filter Waktu, Pekerja, Kategori, atau Aktivitas", placeholder="Contoh: Slot, Kurasi, budi...")
                            work_admin_audit_table = gr.Dataframe(
                                headers=["Waktu", "Pekerja", "Kategori", "Aktivitas", "Nominal Bersih", "XP"],
                                datatype=["str", "str", "str", "str", "str", "str"],
                                interactive=False,
                                label="Log Audit Aktivitas Work Hub (200 Terbaru)",
                            )

    # ═══════════════════════════════════════════════════════════
    #  EVENT WIRING
    # ═══════════════════════════════════════════════════════════
    econ_inputs = [
        adm_event_mult, adm_event_banner, adm_daily_tickets, adm_max_tickets,
        adm_treq_quick, adm_treq_curate, adm_treq_quiz, adm_treq_batch,
        adm_q_review, adm_q_kurasi, adm_q_desain, adm_q_shift,
        adm_curate_reward, adm_curate_xp, adm_quiz_reward, adm_quiz_xp, adm_batch_reward, adm_batch_xp,
    ]
    visual_inputs = [
        adm_portal_title, adm_portal_tagline, adm_slot_title, adm_slot_btn_text,
        adm_slot_skin, adm_slot_custom_accent, adm_slot_reel_style, adm_slot_spin_speed,
        adm_slot_confetti_cb, adm_slot_near_miss_cb, adm_slot_sound_cb,
    ]
    slot_logic_inputs = [
        adm_slot_maint_cb, adm_slot_maint_msg, adm_slot_bet_cb,
        adm_t_mega, adm_t_triple, adm_t_straight, adm_t_double, adm_t_base_min, adm_t_base_step,
        adm_m_mega, adm_m_triple, adm_m_straight, adm_m_double,
        adm_rng_mode, adm_p_mega, adm_p_triple, adm_p_straight, adm_p_double,
        adm_slot_cooldown, adm_slot_daily_limit, adm_slot_pity_th, adm_slot_pity_tier,
    ]

    transition_outputs = [
        work_topbar_html,
        work_session_browser_state,
        work_session_state,
        work_auth_view,
        work_app_view,
        work_worker_view,
        work_admin_view,
        work_header_md,
        work_event_banner_html,
        work_career_html,
        work_stats_html,
        slot_machine_html,
        slot_mode_radio,
        slot_bet_radio,
        slot_spin_btn,
        *slot_multi_btns,
        slot_status_md,
        quick_job_htmls[0],
        quick_job_htmls[1],
        quick_job_htmls[2],
        quick_job_htmls[3],
        quick_status_md,
        curate_brief_html,
        curate_choice_radio,
        curate_status_md,
        quiz_card_html,
        quiz_choice_radio,
        quiz_status_md,
        batch_ticket_html,
        batch_code_input,
        batch_status_md,
        work_badges_html,
        work_history_table,
        work_admin_stats_html,
        work_admin_workers_table,
        work_admin_target_dd,
        adm_ticket_target_dd,
        work_admin_audit_table,
        *econ_inputs,
        *visual_inputs,
        adm_slot_preview_html,
        *slot_logic_inputs,
        adm_rtp_html,
        adm_bets_html,
        adm_del_bet_dd,
        adm_multi_table,
        adm_edit_multi_dd,
        work_admin_setup_group,
        work_admin_login_group,
        work_auth_status_md,
        work_admin_settings_status,
        adm_visual_status_md,
        adm_slot_logic_status_md,
        adm_bet_crud_status,
        adm_multi_crud_status,
        work_admin_suspend_status,
        adm_ticket_status_md,
    ]
    TRANSITION_OUTPUT_COUNT = len(transition_outputs)

    worker_partial_outputs = [
        work_event_banner_html,
        work_career_html,
        work_stats_html,
        quick_job_htmls[0],
        quick_job_htmls[1],
        quick_job_htmls[2],
        quick_job_htmls[3],
        curate_brief_html,
        quiz_card_html,
        batch_ticket_html,
        work_badges_html,
        work_history_table,
    ]

    work_demo.load(fn=handle_boot, inputs=[work_session_browser_state, slot_mode_radio, slot_bet_radio], outputs=transition_outputs)

    work_card_login_btn.click(
        fn=handle_card_login,
        inputs=[work_card_number_input, work_card_expiry_input, work_card_cvv_input],
        outputs=transition_outputs + [work_card_cvv_input],
    )
    work_card_cvv_input.submit(
        fn=handle_card_login,
        inputs=[work_card_number_input, work_card_expiry_input, work_card_cvv_input],
        outputs=transition_outputs + [work_card_cvv_input],
    )

    wa_setup_btn.click(
        fn=handle_admin_setup,
        inputs=[wa_setup_username, wa_setup_display, wa_setup_password, wa_setup_confirm],
        outputs=transition_outputs + [wa_setup_password, wa_setup_confirm],
    )
    wa_login_btn.click(
        fn=handle_admin_login,
        inputs=[wa_login_username, wa_login_password],
        outputs=transition_outputs + [wa_login_password],
    )
    wa_login_password.submit(
        fn=handle_admin_login,
        inputs=[wa_login_username, wa_login_password],
        outputs=transition_outputs + [wa_login_password],
    )

    work_logout_btn.click(fn=handle_logout, inputs=[work_session_state], outputs=transition_outputs)
    work_refresh_btn.click(fn=handle_refresh_all, inputs=[work_session_state, slot_mode_radio, slot_bet_radio, adm_audit_search], outputs=transition_outputs)

    slot_mode_radio.change(
        fn=handle_slot_mode_change,
        inputs=[slot_mode_radio, slot_bet_radio],
        outputs=[slot_bet_radio, slot_spin_btn] + slot_multi_btns,
    )
    slot_bet_radio.change(
        fn=handle_slot_bet_change,
        inputs=[slot_mode_radio, slot_bet_radio],
        outputs=[slot_spin_btn],
    )

    spin_outputs = worker_partial_outputs + [slot_machine_html, slot_status_md, slot_spin_btn] + slot_multi_btns
    spin_inputs = [work_session_state, slot_mode_radio, slot_bet_radio, slot_multi_exec_radio]
    slot_spin_btn.click(fn=_make_spin_handler(0), inputs=spin_inputs, outputs=spin_outputs)
    for idx, m_btn in enumerate(slot_multi_btns, start=1):
        m_btn.click(fn=_make_spin_handler(idx), inputs=spin_inputs, outputs=spin_outputs)

    for jid, jbtn in quick_job_btns:
        jbtn.click(fn=_make_quick_job_handler(jid), inputs=[work_session_state], outputs=worker_partial_outputs + [quick_status_md])

    curate_submit_btn.click(fn=handle_curate_submit, inputs=[work_session_state, curate_choice_radio], outputs=worker_partial_outputs + [curate_status_md])
    curate_refresh_btn.click(fn=handle_curate_refresh, inputs=[work_session_state], outputs=worker_partial_outputs + [curate_status_md])

    quiz_submit_btn.click(fn=handle_quiz_submit, inputs=[work_session_state, quiz_choice_radio], outputs=worker_partial_outputs + [quiz_status_md])
    quiz_refresh_btn.click(fn=handle_quiz_refresh, inputs=[work_session_state], outputs=worker_partial_outputs + [quiz_status_md])

    batch_submit_btn.click(fn=handle_batch_submit, inputs=[work_session_state, batch_code_input], outputs=worker_partial_outputs + [batch_code_input, batch_status_md])
    batch_code_input.submit(fn=handle_batch_submit, inputs=[work_session_state, batch_code_input], outputs=worker_partial_outputs + [batch_code_input, batch_status_md])
    batch_refresh_btn.click(fn=handle_batch_refresh, inputs=[work_session_state], outputs=worker_partial_outputs + [batch_code_input, batch_status_md])

    # Admin Tab 1: Ekonomi
    adm_save_econ_btn.click(
        fn=handle_admin_save_econ,
        inputs=[work_session_state] + econ_inputs,
        outputs=[work_admin_settings_status] + econ_inputs,
    )

    # Admin Tab 2: Visual & Live Preview
    visual_preview_inputs = [
        adm_slot_title, adm_slot_skin, adm_slot_custom_accent, adm_slot_reel_style,
        adm_slot_spin_speed, adm_slot_confetti_cb, adm_slot_near_miss_cb, adm_slot_sound_cb,
    ]
    for ctrl in visual_preview_inputs:
        ctrl.change(fn=handle_admin_preview_visual, inputs=visual_preview_inputs, outputs=[adm_slot_preview_html])
    adm_save_visual_btn.click(
        fn=handle_admin_save_visual,
        inputs=[work_session_state] + visual_inputs + [slot_mode_radio, slot_bet_radio],
        outputs=[adm_visual_status_md] + visual_inputs + [adm_slot_preview_html, work_topbar_html, slot_spin_btn],
    )

    # Admin Tab 3: CRUD Nominal Taruhan Dinamis
    bet_crud_outputs = [adm_bet_crud_status, adm_bets_html, adm_del_bet_dd, slot_bet_radio, slot_spin_btn]
    adm_add_bet_btn.click(
        fn=handle_admin_add_bet,
        inputs=[work_session_state, adm_new_bet_input, slot_mode_radio],
        outputs=bet_crud_outputs,
    )
    adm_del_bet_btn.click(
        fn=handle_admin_del_bet,
        inputs=[work_session_state, adm_del_bet_dd, slot_mode_radio],
        outputs=bet_crud_outputs,
    )

    # Admin Tab 3: CRUD Paket Multi-Spin Dinamis
    multi_crud_outputs = [adm_multi_crud_status, adm_multi_table, adm_edit_multi_dd] + slot_multi_btns
    adm_edit_multi_dd.change(
        fn=handle_admin_select_multi_pkg,
        inputs=[adm_edit_multi_dd],
        outputs=[adm_edit_multi_cnt, adm_edit_multi_price, adm_edit_multi_en],
    )
    adm_add_multi_btn.click(
        fn=handle_admin_add_multi,
        inputs=[work_session_state, adm_new_multi_cnt, adm_new_multi_price, slot_mode_radio],
        outputs=multi_crud_outputs,
    )
    adm_update_multi_btn.click(
        fn=handle_admin_update_multi,
        inputs=[work_session_state, adm_edit_multi_dd, adm_edit_multi_cnt, adm_edit_multi_price, adm_edit_multi_en, slot_mode_radio],
        outputs=multi_crud_outputs,
    )
    adm_del_multi_btn.click(
        fn=handle_admin_del_multi,
        inputs=[work_session_state, adm_edit_multi_dd, slot_mode_radio],
        outputs=multi_crud_outputs,
    )

    # Admin Tab 3: Probabilitas, Preset, Live RTP & Proteksi
    rtp_inputs = [
        adm_t_mega, adm_t_triple, adm_t_straight, adm_t_double, adm_t_base_min, adm_t_base_step,
        adm_m_mega, adm_m_triple, adm_m_straight, adm_m_double,
        adm_rng_mode, adm_p_mega, adm_p_triple, adm_p_straight, adm_p_double,
    ]
    for ctrl in rtp_inputs:
        ctrl.change(fn=handle_admin_preview_rtp, inputs=rtp_inputs, outputs=[adm_rtp_html])

    preset_payout_inputs = rtp_inputs[:10]
    preset_outputs = [adm_rng_mode, adm_p_mega, adm_p_triple, adm_p_straight, adm_p_double, adm_rtp_html]
    adm_preset_fair_btn.click(fn=_make_rng_preset_handler("fair"), inputs=preset_payout_inputs, outputs=preset_outputs)
    adm_preset_gen_btn.click(fn=_make_rng_preset_handler("generous"), inputs=preset_payout_inputs, outputs=preset_outputs)
    adm_preset_bal_btn.click(fn=_make_rng_preset_handler("balanced"), inputs=preset_payout_inputs, outputs=preset_outputs)
    adm_preset_strict_btn.click(fn=_make_rng_preset_handler("strict"), inputs=preset_payout_inputs, outputs=preset_outputs)

    adm_save_slot_logic_btn.click(
        fn=handle_admin_save_slot_logic,
        inputs=[work_session_state] + slot_logic_inputs + [slot_mode_radio, slot_bet_radio],
        outputs=[adm_slot_logic_status_md] + slot_logic_inputs + [adm_rtp_html, slot_spin_btn] + slot_multi_btns,
    )

    # Admin Tab 4: Monitoring & Audit
    monitoring_outputs = [
        work_admin_stats_html,
        work_admin_workers_table,
        work_admin_target_dd,
        adm_ticket_target_dd,
        work_admin_audit_table,
        work_admin_suspend_status,
    ]
    adm_refresh_btn.click(fn=handle_admin_refresh_monitoring, inputs=[work_session_state, adm_audit_search], outputs=monitoring_outputs)
    adm_audit_search.change(fn=handle_admin_refresh_monitoring, inputs=[work_session_state, adm_audit_search], outputs=monitoring_outputs)
    adm_suspend_btn.click(fn=handle_admin_suspend, inputs=[work_session_state, work_admin_target_dd, adm_suspend_reason, adm_audit_search], outputs=monitoring_outputs)
    adm_unsuspend_btn.click(fn=handle_admin_unsuspend, inputs=[work_session_state, work_admin_target_dd, adm_audit_search], outputs=monitoring_outputs)

    # Admin Tab 4: Kelola Tiket Mini Game
    ticket_admin_outputs = [
        work_admin_stats_html,
        work_admin_workers_table,
        work_admin_target_dd,
        adm_ticket_target_dd,
        work_admin_audit_table,
        adm_ticket_status_md,
    ]
    ticket_admin_inputs = [work_session_state, adm_ticket_target_dd, adm_ticket_amount, adm_ticket_reason, adm_audit_search]
    adm_ticket_add_btn.click(fn=_make_admin_ticket_handler("add"), inputs=ticket_admin_inputs, outputs=ticket_admin_outputs)
    adm_ticket_sub_btn.click(fn=_make_admin_ticket_handler("subtract"), inputs=ticket_admin_inputs, outputs=ticket_admin_outputs)
    adm_ticket_set_btn.click(fn=_make_admin_ticket_handler("set"), inputs=ticket_admin_inputs, outputs=ticket_admin_outputs)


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
