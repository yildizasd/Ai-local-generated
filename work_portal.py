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
- Panel Admin: Ekonomi Misi & Event, Visual & Branding (Live Preview),
  Logika & Probabilitas Slot (Kalkulator RTP, CRUD Nominal & Paket Multi-Spin),
  Balap Warna, Monitoring & Audit, serta Inbox.
"""
import base64
import html
import inspect
import json
import logging
import math
import os
import re
import secrets
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

import gradio as gr

import central_bank_service
import shop_service
import work_coin_pool
import work_economy_history
import work_office_service
import work_service
from config import ENABLE_LAN
from numeric_input import parse_whole_number
from shop_service import SHOP_TITLES, confirm_shop, get_shop_snapshot, preview_shop
from work_race_service import LANES as RACE_LANES, MODES as RACE_MODES, MAX_DENOMINATION, MAX_PAYOUT_MULTIPLIER
from work_shooter_service import (
    DIFFICULTIES as SHOOTER_DIFFICULTIES,
    DIFFICULTY_LABELS as SHOOTER_DIFFICULTY_LABELS,
    _CONFIG_INT_BOUNDS as SHOOTER_CONFIG_BOUNDS,
)
from work_tower_service import (
    _CONFIG_INT_BOUNDS as TOWER_CONFIG_BOUNDS,
    _CONFIG_LIST_SPECS as TOWER_LIST_SPECS,
)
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
    admin_adjust_coin_balance,
    preview_admin_coin_adjustment,
    admin_add_multi_package,
    admin_remove_bet_option,
    admin_remove_multi_package,
    admin_send_work_inbox,
    admin_update_multi_package,
    claim_quick_job,
    compute_slot_rtp_stats,
    delete_work_inbox_message,
    get_admin_audit_log_readonly,
    get_admin_dashboard_data,
    get_admin_work_inbox,
    get_slot_pool_status,
    get_work_browser_state_secret,
    get_work_mission_economy,
    get_work_settings,
    get_worker_snapshot,
    get_worker_work_inbox,
    has_work_admin,
    login_work_admin,
    login_worker_with_card,
    logout_work_session,
    mark_work_inbox_read,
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
    const MAX_ACTIVE_VOICES = 18;
    let audioCtx = null;
    let masterOut = null;
    let noiseBuffer = null;
    let activeVoices = 0;

    const safeDisconnect = (nodes) => {
        for (let i = 0; i < nodes.length; i++) {
            try { nodes[i].disconnect(); } catch (e) {}
        }
    };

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
            if (audioCtx && audioCtx.state === "suspended" && !document.hidden) {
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
        if (document.hidden === true) return;
        const ctx = getAudioCtx();
        if (!ctx || !masterOut || ctx.state !== "running") return;
        if (activeVoices >= MAX_ACTIVE_VOICES) return;
        let released = false;
        const nodes = [];
        activeVoices += 1;
        const finalize = () => {
            if (released) return;
            released = true;
            safeDisconnect(nodes);
            activeVoices = Math.max(0, activeVoices - 1);
        };
        try {
            const now = ctx.currentTime + (delaySec || 0);
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            nodes.push(osc, gain);
            osc.type = type || "triangle";
            osc.frequency.setValueAtTime(freq, now);
            if (endFreq) osc.frequency.exponentialRampToValueAtTime(endFreq, now + durSec);
            gain.gain.setValueAtTime(0.0001, now);
            gain.gain.linearRampToValueAtTime(gainVal || 0.14, now + 0.01);
            gain.gain.exponentialRampToValueAtTime(0.0001, now + durSec);
            osc.connect(gain);
            gain.connect(masterOut);
            osc.onended = finalize;
            osc.start(now);
            osc.stop(now + durSec + 0.03);
        } catch (e) {
            finalize();
        }
    };

    const playNoiseClick = (durSec, centerFreq, gainVal, delaySec) => {
        if (document.hidden === true) return;
        const ctx = getAudioCtx();
        if (!ctx || !masterOut || !noiseBuffer || ctx.state !== "running") return;
        if (activeVoices >= MAX_ACTIVE_VOICES) return;
        let released = false;
        const nodes = [];
        activeVoices += 1;
        const finalize = () => {
            if (released) return;
            released = true;
            safeDisconnect(nodes);
            activeVoices = Math.max(0, activeVoices - 1);
        };
        try {
            const now = ctx.currentTime + (delaySec || 0);
            const src = ctx.createBufferSource();
            src.buffer = noiseBuffer;
            const filter = ctx.createBiquadFilter();
            filter.type = "bandpass";
            filter.frequency.setValueAtTime(centerFreq || 2200, now);
            filter.Q.setValueAtTime(2.6, now);
            const gain = ctx.createGain();
            nodes.push(src, filter, gain);
            gain.gain.setValueAtTime(gainVal || 0.10, now);
            gain.gain.exponentialRampToValueAtTime(0.0001, now + (durSec || 0.03));
            src.connect(filter);
            filter.connect(gain);
            gain.connect(masterOut);
            src.onended = finalize;
            src.start(now);
            src.stop(now + (durSec || 0.03) + 0.01);
        } catch (e) {
            finalize();
        }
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
        if (layer._confettiTimer) {
            clearTimeout(layer._confettiTimer);
            layer._confettiTimer = null;
        }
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
        layer._confettiTimer = setTimeout(() => {
            layer._confettiTimer = null;
            layer.innerHTML = "";
        }, 2700);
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

    window.__cwPreLockTimer = window.__cwPreLockTimer || null;
    const clearPreLockTimer = () => {
        if (window.__cwPreLockTimer) {
            clearTimeout(window.__cwPreLockTimer);
            window.__cwPreLockTimer = null;
        }
    };

    let spinLocked = false;
    const lockSpinBtns = () => {
        spinLocked = true;
        setStatsPending(true);
        getSpinBtns().forEach(({ el }) => el.classList.add("cw-btn-spinning"));
    };

    const unlockSpinBtns = () => {
        clearPreLockTimer();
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
        clearPreLockTimer();
        lockSpinBtns();
        window.__cwPreLockTimer = setTimeout(unlockSpinBtns, 12000);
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
        clearPreLockTimer();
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

        clearPreLockTimer();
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

    const hasVisibleSlotCabinet = () => {
        const cabs = document.querySelectorAll(".cw-slot-cabinet");
        for (let i = 0; i < cabs.length; i++) {
            if (cabs[i].getClientRects().length > 0) return true;
        }
        return false;
    };

    const hasActiveCooldownNode = () => {
        const nodes = document.querySelectorAll("[data-cw-seconds]");
        const now = performance.now();
        for (let i = 0; i < nodes.length; i++) {
            const el = nodes[i];
            if (el.cwDeadline !== undefined) {
                if (el.cwDeadline > now) return true;
            } else if (Number(el.dataset.cwSeconds) > 0) {
                return true;
            }
        }
        return false;
    };

    const scanSlotCabinets = () => {
        syncSoundButtons();
        const activeCabs = document.querySelectorAll('.cw-slot-cabinet[data-spin-active="1"]');
        if (activeCabs.length === 0 && (window.__cwSlotTimers || []).length > 0 && !window.__cwPreLockTimer) {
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


    let cooldownTimer = null;
    const stopCooldownTimer = () => {
        if (cooldownTimer !== null) {
            clearInterval(cooldownTimer);
            cooldownTimer = null;
        }
    };

    const tickCooldowns = () => {
        if (document.hidden) {
            stopCooldownTimer();
            return false;
        }
        const nodes = document.querySelectorAll("[data-cw-seconds]");
        if (nodes.length === 0) {
            stopCooldownTimer();
            return false;
        }
        const now = performance.now();
        let anyActive = false;
        nodes.forEach((el) => {
            el.cwDeadline ??= now + Number(el.dataset.cwSeconds) * 1000;
            const remaining = el.cwDeadline - now;
            if (remaining > 0) anyActive = true;
            const label = String(Math.max(0, Math.ceil(remaining / 1000)));
            if (el.textContent !== label) el.textContent = label;
        });
        if (!anyActive) stopCooldownTimer();
        return anyActive;
    };

    const syncCooldownTimer = () => {
        if (document.hidden) {
            stopCooldownTimer();
            return;
        }
        if (tickCooldowns() && cooldownTimer === null) {
            cooldownTimer = setInterval(tickCooldowns, 250);
        }
    };

    document.addEventListener("visibilitychange", () => {
        if (document.hidden) {
            stopCooldownTimer();
            if (audioCtx && audioCtx.state === "running") {
                audioCtx.suspend().catch(() => {});
            }
            return;
        }
        syncCooldownTimer();
        if (hasVisibleSlotCabinet() || (window.__cwSlotTimers || []).length > 0) {
            scanSlotCabinets();
        }
    });

    const startObserver = () => {
        if (!document.body) return;
        let scheduled = false;
        const obs = new MutationObserver(() => {
            if (scheduled || document.hidden) return;
            const hasCab = hasVisibleSlotCabinet();
            const hasTimers = (window.__cwSlotTimers || []).length > 0;
            const hasCd = hasActiveCooldownNode();
            if (!hasCab && !hasTimers && !hasCd) return;
            scheduled = true;
            requestAnimationFrame(() => {
                scheduled = false;
                if (document.hidden) return;
                if (hasVisibleSlotCabinet() || (window.__cwSlotTimers || []).length > 0) {
                    scanSlotCabinets();
                }
                syncCooldownTimer();
            });
        });
        obs.observe(document.body, { childList: true, subtree: true });
        if (hasVisibleSlotCabinet()) scanSlotCabinets();
        syncCooldownTimer();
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


def _work_data_dir() -> str:
    return os.path.dirname(os.path.abspath(work_service.WORK_PROFILES_PATH))


def _load_work_coin_pool_audit_log_readonly(data_dir: str, limit: int = 25) -> List[dict]:
    return work_coin_pool.get_recent_pool_audit_log(limit=limit, data_folder=data_dir)


def _get_admin_work_coin_pool_snapshot(settings: Optional[dict] = None) -> dict:
    data_dir = _work_data_dir()
    try:
        pool = get_slot_pool_status(settings)
    except (WorkServiceError, work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, ValueError):
        return {"available": False, "error": "Status Pool Celeste Coin sementara tidak tersedia."}

    cb_available = True
    cb_initialized = False
    fx_rate_rp = central_bank_service.DEFAULT_CELESTE_FX_RATE_RP
    outstanding_principal_coin = 0
    accrued_interest_due_coin = 0
    try:
        cb_state = central_bank_service._load_state_unlocked(
            central_bank_service._resolve_cb_path(data_folder=data_dir)
        )
        cb_initialized = True
        fx_rate_rp = cb_state["config"]["celeste_fx_rate_rp"]
        outstanding_principal_coin = cb_state["coin_book"]["outstanding_principal_coin"]
        accrued_interest_due_coin = cb_state["coin_book"]["accrued_interest_due_coin"]
    except FileNotFoundError:
        pass
    except Exception:
        cb_available = False

    audit_log: List[dict] = []
    audit_error = ""
    try:
        audit_log = _load_work_coin_pool_audit_log_readonly(data_dir, limit=25)
    except Exception:
        audit_error = "Riwayat audit Pool sementara tidak tersedia."

    balance_coin = int(pool["balance_coin"])
    valuation_rp = balance_coin * fx_rate_rp
    return {
        "available": True,
        "pool": pool,
        "fx_rate_rp": fx_rate_rp,
        "valuation_rp": valuation_rp,
        "cb_available": cb_available,
        "cb_initialized": cb_initialized,
        "outstanding_principal_coin": outstanding_principal_coin,
        "accrued_interest_due_coin": accrued_interest_due_coin,
        "audit_log": audit_log,
        "audit_error": audit_error,
    }


_POOL_STATS_CSS = """
.cw-pool-stats-grid { margin-bottom: 12px; }
.cw-pool-state-note { opacity: 0.85; color: var(--ci-text-muted, var(--body-text-color-subdued)); }
.cw-pool-delta-ok { color: var(--ci-success-text, #065f46) !important; }
.cw-pool-delta-err { color: var(--ci-danger-text, #b91c1c) !important; }
"""

_POOL_AUDIT_TABLE_CSS = """
.cw-pool-audit-wrap {
    overflow-x: auto;
    margin-top: 10px;
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: 10px;
    background: var(--ci-surface, var(--background-fill-primary));
}
.cw-pool-audit-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.86rem;
    text-align: left;
    color: var(--ci-text, var(--body-text-color));
}
.cw-pool-audit-table thead tr {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
}
.cw-pool-audit-table th {
    padding: 8px;
    border-bottom: 1px solid var(--ci-border-strong, var(--border-color-primary));
    color: var(--ci-text-heading, var(--body-text-color));
    font-weight: 700;
    white-space: nowrap;
}
.cw-pool-audit-table td {
    padding: 8px;
    border-bottom: 1px solid var(--ci-border, var(--border-color-primary));
    color: var(--ci-text, var(--body-text-color));
}
.cw-pool-audit-table tbody tr:hover {
    background: var(--ci-row-hover, transparent);
}
.cw-pool-audit-table tbody tr:last-child td {
    border-bottom: 0;
}
.cw-pool-audit-nowrap {
    white-space: nowrap;
}
"""

_SLOT_NOTE_CSS = """
.cw-slot-warn {
    color: var(--ci-warn-text, #92400e);
    font-weight: 500;
}
"""

_SLOT_CABINET_CONTRAST_CSS = """
.cw-slot-cabinet {
    outline: 1px solid var(--ci-border-strong, rgba(148, 163, 184, 0.35));
    box-shadow: var(--ci-shadow-md, 0 14px 30px rgba(15, 23, 42, 0.32));
}
.cw-slot-cabinet .cw-slot-head {
    text-shadow: 0 1px 2px rgba(2, 6, 23, 0.85);
}
.cw-slot-cabinet .cw-slot-banner {
    color: #f8fafc;
    text-shadow: 0 1px 2px rgba(2, 6, 23, 0.85);
}
"""


def _render_admin_work_coin_pool_card_html(pool_snap: Optional[dict]) -> str:
    if pool_snap is None:
        return ""
    if not pool_snap.get("available"):
        err_txt = html.escape(str(pool_snap.get("error") or "Status Pool Celeste Coin tidak tersedia."))
        return render_status_html("warn", err_txt)

    pool = pool_snap["pool"]
    balance_coin = int(pool["balance_coin"])
    valuation_rp = int(pool_snap["valuation_rp"])
    fx_rate_rp = int(pool_snap["fx_rate_rp"])
    cb_initialized = bool(pool_snap.get("cb_initialized"))
    cb_available = bool(pool_snap.get("cb_available"))
    if not cb_available:
        fx_label = f"Kurs default: {_shop_rp(fx_rate_rp)} / Coin (Bank Sentral tidak tersedia)"
    elif cb_initialized:
        fx_label = f"Kurs Bank Sentral: {_shop_rp(fx_rate_rp)} / Coin (read-only)"
    else:
        fx_label = f"Kurs Bank Sentral: {_shop_rp(fx_rate_rp)} / Coin (read-only · default)"

    manual_net = int(pool["manual_adjustment_net_coin"])
    max_allowed_bet = int(pool["max_allowed_bet"])
    max_mult = int(pool["max_mult"])
    wagers_in = int(pool["total_wagers_in_coin"])
    payouts_out = int(pool["total_payouts_out_coin"])
    delta = int(pool["pool_invariant_delta"])
    delta_label = "Δ = 0 · Valid" if delta == 0 else f"Δ = {delta} · Perlu Periksa"
    delta_cls = "cw-pool-delta-ok" if delta == 0 else "cw-pool-delta-err"
    pool_state_note = "File pool aktif" if pool.get("pool_exists") else "Belum diinisialisasi (read-only)"
    outstanding = int(pool_snap["outstanding_principal_coin"])
    accrued = int(pool_snap["accrued_interest_due_coin"])

    return f"""
    <div class="cw-stats-grid cw-pool-stats-grid">
        <div class="cw-stat-card">
            <div class="cw-stat-label">Saldo Kas Bandar (work_coin_pool)</div>
            <div class="cw-stat-value">{html.escape(_coin(balance_coin))}</div>
            <div class="cw-stat-sub">Valuasi: {html.escape(_shop_rp(valuation_rp))} &bull; {html.escape(fx_label)}</div>
            <div class="cw-stat-sub cw-pool-state-note">{html.escape(pool_state_note)}</div>
        </div>
        <div class="cw-stat-card">
            <div class="cw-stat-label">Penyesuaian Manual Bersih</div>
            <div class="cw-stat-value">{html.escape(_signed_coin(manual_net))}</div>
            <div class="cw-stat-sub">Batas taruhan maks slot: {html.escape(_coin(max_allowed_bet))} ({html.escape(str(max_mult))}&times;)</div>
        </div>
        <div class="cw-stat-card cw-stat-card-violet">
            <div class="cw-stat-label">Kewajiban Bank Sentral (Read-Only)</div>
            <div class="cw-stat-value">{html.escape(_coin(outstanding))}</div>
            <div class="cw-stat-sub">Pokok Pinjaman &bull; Tunggakan Bunga: {html.escape(_coin(accrued))}</div>
        </div>
        <div class="cw-stat-card cw-stat-card-violet">
            <div class="cw-stat-label">Arus Slot Mini &amp; Invarian</div>
            <div class="cw-stat-value {delta_cls}">{html.escape(delta_label)}</div>
            <div class="cw-stat-sub">Taruhan Masuk: {html.escape(_coin(wagers_in))} &bull; Hadiah Keluar: {html.escape(_coin(payouts_out))}</div>
        </div>
    </div>
    """


def _render_admin_work_coin_pool_audit_html(pool_snap: Optional[dict]) -> str:
    if pool_snap is None:
        return ""
    if pool_snap.get("audit_error"):
        return render_status_html("warn", html.escape(str(pool_snap["audit_error"])))
    entries = pool_snap.get("audit_log") or []
    if not entries:
        return render_empty_state_html(
            "Belum ada riwayat penyesuaian Pool",
            "Penyesuaian manual Admin /work atau mutasi Bank Sentral akan tercatat di sini.",
        )

    def _is_strict_int(val) -> bool:
        return type(val) is int and not isinstance(val, bool)

    rows_html = []
    for entry in entries:
        details = entry.get("details") if isinstance(entry.get("details"), dict) else {}
        ts_txt = html.escape(str(entry.get("timestamp_wib") or "-"))
        raw_event = str(entry.get("event") or "")
        event_txt = html.escape(raw_event or "-")
        actor_txt = html.escape(str(entry.get("actor") or "-"))
        delta_val = None
        if raw_event == "CB_COIN_DEBIT":
            raw_delta = details.get("delta_coin")
            raw_total = details.get("total_debit_coin")
            raw_interest = details.get("interest_paid_coin")
            raw_principal = details.get("principal_repaid_coin")
            raw_amount = details.get("amount_coin")
            if _is_strict_int(raw_delta):
                delta_val = raw_delta
            elif _is_strict_int(raw_total) and raw_total > 0:
                delta_val = -raw_total
            elif (raw_interest is not None or raw_principal is not None) and (
                (raw_interest is None or (_is_strict_int(raw_interest) and raw_interest >= 0))
                and (raw_principal is None or (_is_strict_int(raw_principal) and raw_principal >= 0))
            ):
                debit_sum = (raw_interest if _is_strict_int(raw_interest) else 0) + (
                    raw_principal if _is_strict_int(raw_principal) else 0
                )
                if debit_sum > 0:
                    delta_val = -debit_sum
            elif _is_strict_int(raw_amount) and raw_amount > 0:
                delta_val = -raw_amount
        else:
            raw_delta = details.get("delta_coin")
            if raw_delta is None:
                raw_delta = details.get("amount_coin")
            if _is_strict_int(raw_delta):
                delta_val = raw_delta
        if _is_strict_int(delta_val):
            delta_txt = html.escape(_signed_coin(delta_val))
        else:
            delta_txt = "-"
        bal_after = details.get("balance_after_coin")
        if _is_strict_int(bal_after):
            bal_txt = html.escape(_coin(bal_after))
        else:
            bal_txt = "-"
        reason_raw = details.get("reason")
        if reason_raw is None:
            reason_raw = details.get("idempotency_key") or details.get("tx_id") or "-"
        reason_txt = html.escape(str(reason_raw))
        rows_html.append(
            "<tr>"
            f'<td class="cw-pool-audit-nowrap">{ts_txt}</td>'
            f'<td class="cw-pool-audit-nowrap">{event_txt}</td>'
            f'<td>{actor_txt}</td>'
            f'<td class="cw-pool-audit-nowrap">{delta_txt}</td>'
            f'<td class="cw-pool-audit-nowrap">{bal_txt}</td>'
            f'<td>{reason_txt}</td>'
            "</tr>"
        )

    return (
        '<div class="cw-pool-audit-wrap">'
        '<table class="cw-pool-audit-table">'
        '<thead><tr>'
        '<th>Waktu (WIB)</th>'
        '<th>Event</th>'
        '<th>Aktor</th>'
        '<th>Perubahan</th>'
        '<th>Saldo Akhir</th>'
        '<th>Alasan / Detail</th>'
        '</tr></thead>'
        f'<tbody>{"".join(rows_html)}</tbody>'
        '</table></div>'
    )


def _render_slot_note_html(snap: dict, bet=None, package_id=None) -> str:
    settings = snap["settings"]
    minimum = snap["min_bet_coin"]
    slot_note = f"Taruhan minimum {html.escape(_coin(minimum))} &bull; {_slot_status(snap)}"

    try:
        pool_status = get_slot_pool_status(settings)
    except (WorkServiceError, work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, ValueError):
        pool_status = None

    if pool_status is not None:
        max_allowed = int(pool_status["max_allowed_bet"])
        pool_bal = int(pool_status["balance_coin"])
        max_mult = int(pool_status["max_mult"])
        slot_note += (
            f"<br>Batas taruhan maksimum saat ini: <strong>{html.escape(_coin(max_allowed))}</strong> "
            f"(kas bandar {html.escape(_coin(pool_bal))} &bull; maks hadiah {html.escape(str(max_mult))}&times;)."
        )
        if max_allowed < minimum:
            slot_note += (
                '<br><span class="cw-slot-warn"><strong>Meja slot sementara menunggu pengisian kas bandar.</strong> '
                "Saldo kas bandar belum cukup menutup potensi hadiah maksimum taruhan minimum.</span>"
            )
        else:
            valid_bets = _bet_choices(settings, minimum)
            valid_pkgs = _package_choices(settings, minimum)
            selected_bet = _valid_choice(valid_bets, bet)
            selected_pkg_id = _valid_choice(valid_pkgs, package_id)
            warnings = []
            if type(selected_bet) is int and not isinstance(selected_bet, bool):
                max_payout = work_coin_pool.compute_max_slot_payout(selected_bet, max_mult)
                if pool_bal < max_payout:
                    warnings.append(
                        f"taruhan {html.escape(_coin(selected_bet))} (maks hadiah {html.escape(_coin(max_payout))})"
                    )
            if selected_pkg_id is not None:
                pkg = _find_package(settings, selected_pkg_id)
                if pkg is not None:
                    pkg_price = int(pkg["price_coin"])
                    max_payout = work_coin_pool.compute_max_slot_payout(pkg_price, max_mult)
                    if pool_bal < max_payout:
                        warnings.append(
                            f"paket {html.escape(str(pkg['count']))}&times; {html.escape(_coin(pkg_price))} "
                            f"(maks hadiah {html.escape(_coin(max_payout))})"
                        )
            if warnings:
                slot_note += (
                    '<br><span class="cw-slot-warn"><strong>Meja slot sementara menunggu pengisian kas bandar</strong> '
                    f"untuk {', '.join(warnings)}. "
                    f"Silakan turunkan taruhan ke maks {html.escape(_coin(max_allowed))} atau coba lagi nanti.</span>"
                )
    else:
        slot_note += (
            '<br><span class="cw-slot-warn">Status kas bandar sementara tidak tersedia.</span>'
        )

    if snap["celeste_coin"] < minimum:
        slot_note += "<br>Saldo belum cukup. Selesaikan Tugas Cepat atau misi untuk memperoleh Coin."
    if not _package_choices(settings, minimum):
        slot_note += "<br>Belum ada paket Multi-Spin aktif."
    return f'<div class="cw-ctrl-note">{slot_note}</div>'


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
                <label id="work-theme-choice" for="work-theme-select">
                    Gaya tampilan
                    <select id="work-theme-select">
                        <option value="default">Bawaan portal</option>
                        <option value="system">Sistem</option>
                        <option value="modern">Modern</option>
                        <option value="old">Old</option>
                        <option value="cyberpunk">Cyberpunk</option>
                        <option value="steampunk">Steampunk</option>
                        <option value="solarpunk">Solarpunk</option>
                    </select>
                </label>
                <a class="ci-nav-link ci-nav-link-outline" href="/work/office">Masuk Kantor</a>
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


_COIN_ASSET_CSS = """
.cw-coin-icon {
    display: inline-block;
    flex: none;
    object-fit: contain;
    border-radius: 50%;
    filter: drop-shadow(0 2px 3px #24160480);
}
.cw-coin-inline { display: flex; align-items: center; gap: .5rem; }
.cw-coin-hero { gap: .75rem; }
@media (hover: hover) and (prefers-reduced-motion: no-preference) {
    .cw-coin-hero .cw-coin-icon { transition: filter .18s ease, transform .18s ease; }
    .cw-coin-hero:hover .cw-coin-icon {
        filter: brightness(1.13) drop-shadow(0 2px 6px #d48d3080);
        transform: translateY(-2px);
    }
}
"""


@lru_cache(maxsize=1)
def _coin_asset_uri() -> str:
    path = Path(__file__).with_name("assets") / "celeste_coin_256.webp"
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    return "data:image/webp;base64," + base64.b64encode(data).decode("ascii")


def _coin_icon(size: int) -> str:
    uri = _coin_asset_uri()
    if not uri:
        return ""
    return f'<img class="cw-coin-icon" src="{uri}" alt="" width="{size}" height="{size}">'


def _render_worker_stats_html(snap: dict) -> str:
    return f"""
    <div class="cw-stats-grid">
        <div class="cw-stat-card cw-coin-inline cw-coin-hero">
            {_coin_icon(60)}
            <div>
                <div class="cw-stat-label">Saldo Celeste Coin</div>
                <div class="cw-stat-value">{_coin(snap['celeste_coin'])}</div>
            </div>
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
    inline_style = f' style="--cw-cab-accent: {html.escape(custom_accent, quote=True)};"' if custom_accent else ""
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


_WORK_ANALYTICS_CSS = """
.cw-ana-panel, .cw-ana-num, .cw-ana-kpi-val, .cw-ana-badge, .cw-ana-axis, .cw-badge-summary, .cw-badge-prog-meta {
    font-variant-numeric: tabular-nums;
}
.cw-ana-panel {
    margin-top: 12px;
    background: var(--ci-surface, var(--background-fill-primary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-md, 10px);
    padding: 14px 16px;
    color: var(--ci-text, var(--body-text-color));
    display: flex;
    flex-direction: column;
    gap: 12px;
}
.cw-ana-panel.cw-ana-empty {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    border-style: dashed;
    gap: 6px;
}
.cw-ana-head {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 10px;
    flex-wrap: wrap;
}
.cw-ana-title {
    font-size: 0.96rem;
    font-weight: 800;
    color: var(--ci-text-heading, var(--body-text-color));
    line-height: 1.25;
}
.cw-ana-sub {
    font-size: 0.78rem;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    margin-top: 2px;
}
.cw-ana-badge {
    display: inline-flex;
    align-items: center;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 0.74rem;
    font-weight: 700;
    white-space: nowrap;
    border: 1px solid var(--ci-border, var(--border-color-primary));
    background: var(--ci-surface-muted, var(--background-fill-secondary));
    color: var(--ci-text-secondary, var(--body-text-color));
}
.cw-ana-badge-pos {
    background: var(--ci-success-bg, var(--background-fill-secondary));
    color: var(--ci-success-text, var(--body-text-color));
    border-color: var(--ci-success-border, var(--border-color-primary));
}
.cw-ana-badge-neg {
    background: var(--ci-danger-bg, var(--background-fill-secondary));
    color: var(--ci-danger-text, var(--body-text-color));
    border-color: var(--ci-danger-border, var(--border-color-primary));
}
.cw-ana-badge-flat {
    background: var(--ci-accent-soft, var(--background-fill-secondary));
    color: var(--ci-accent-text, var(--body-text-color));
    border-color: var(--ci-accent-border, var(--border-color-primary));
}
.cw-ana-section-label {
    font-size: 0.76rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
}
.cw-ana-kpi-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 10px;
}
.cw-ana-kpi-grid-5 {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 10px;
}
.cw-ana-kpi-card {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-sm, 8px);
    padding: 10px 12px;
    min-width: 0;
}
.cw-ana-kpi-label {
    font-size: 0.74rem;
    font-weight: 700;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    margin-bottom: 4px;
}
.cw-ana-kpi-val {
    font-size: 1.02rem;
    font-weight: 800;
    color: var(--ci-text-heading, var(--body-text-color));
    overflow-wrap: anywhere;
}
.cw-ana-pos { color: var(--ci-success-text, var(--body-text-color)); }
.cw-ana-neg { color: var(--ci-danger-text, var(--body-text-color)); }
.cw-ana-flat { color: var(--ci-accent-text, var(--body-text-color)); }
.cw-ana-flow-up { --cw-flow-stroke: var(--ci-success-text, var(--color-accent)); }
.cw-ana-flow-down { --cw-flow-stroke: var(--ci-danger-text, var(--color-accent)); }
.cw-ana-flow-flat { --cw-flow-stroke: var(--ci-accent, var(--color-accent)); }
.cw-flow-chart-wrap {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-sm, 8px);
    padding: 10px 12px 8px;
}
.cw-flow-svg {
    display: block;
    width: 100%;
    height: 160px;
    overflow: visible;
}
.cw-flow-grid-line {
    stroke: var(--ci-border, var(--border-color-primary));
    stroke-width: 1;
    stroke-opacity: 0.65;
}
.cw-flow-zero-line {
    stroke: var(--ci-text-muted, var(--body-text-color-subdued));
    stroke-width: 1.1;
    stroke-dasharray: 4 4;
    stroke-opacity: 0.85;
}
.cw-flow-area {
    fill: var(--cw-flow-stroke, var(--ci-accent, var(--color-accent)));
    fill-opacity: 0.14;
}
.cw-flow-line {
    fill: none;
    stroke: var(--cw-flow-stroke, var(--ci-accent, var(--color-accent)));
    stroke-width: 2.25;
    stroke-linejoin: round;
    stroke-linecap: round;
}
.cw-flow-line-single, .cw-flow-flat {
    stroke-dasharray: 5 4;
}
.cw-flow-dot {
    fill: var(--cw-flow-stroke, var(--ci-accent, var(--color-accent)));
}
.cw-flow-dot-start {
    fill: var(--ci-surface, var(--background-fill-primary));
    stroke: var(--cw-flow-stroke, var(--ci-accent, var(--color-accent)));
    stroke-width: 2;
}
.cw-flow-dot-halo {
    fill: var(--cw-flow-stroke, var(--ci-accent, var(--color-accent)));
    fill-opacity: 0.2;
}
.cw-ana-axis {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    font-size: 0.74rem;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    margin-top: 6px;
    flex-wrap: wrap;
}
.cw-ana-note {
    font-size: 0.76rem;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    line-height: 1.45;
}
.cw-badge-summary {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    font-size: 0.82rem;
    font-weight: 700;
    color: var(--ci-text-secondary, var(--body-text-color));
    margin-bottom: 8px;
}
.cw-badge-card.cw-badge-locked {
    opacity: 0.88;
}
.cw-badge-prog {
    margin-top: 10px;
    display: flex;
    flex-direction: column;
    gap: 5px;
}
.cw-badge-prog-meta {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    font-size: 0.75rem;
    font-weight: 700;
    color: var(--ci-text-secondary, var(--body-text-color));
}
.cw-badge-prog-meta-done {
    color: var(--ci-success-text, var(--body-text-color));
}
.cw-badge-prog-svg {
    display: block;
    width: 100%;
    height: 6px;
    border-radius: 999px;
}
.cw-badge-prog-track {
    fill: var(--ci-track-bg, var(--background-fill-secondary));
}
.cw-badge-prog-fill {
    fill: var(--ci-accent, var(--color-accent));
}
.cw-badge-prog-fill-done {
    fill: var(--ci-success-text, var(--color-accent));
}
@media (max-width: 900px) {
    .cw-ana-kpi-grid, .cw-ana-kpi-grid-5 {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
}
@media (max-width: 640px) {
    .cw-ana-kpi-grid, .cw-ana-kpi-grid-5 {
        grid-template-columns: 1fr;
    }
}
@media (max-width: 520px) {
    .cw-ana-kpi-grid, .cw-ana-kpi-grid-5 {
        grid-template-columns: 1fr;
    }
}
"""

_WORK_MACRO_TREND_CSS = """
.cw-macro-panel, .cw-macro-kpi-val, .cw-macro-table td, .cw-macro-badge, .cw-macro-axis {
    font-variant-numeric: tabular-nums;
}
.cw-macro-panel {
    margin-top: 12px;
    background: var(--ci-surface, var(--background-fill-primary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-md, 10px);
    padding: 14px 16px;
    color: var(--ci-text, var(--body-text-color));
    display: flex;
    flex-direction: column;
    gap: 12px;
}
.cw-macro-panel.cw-macro-empty {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    border-style: dashed;
    gap: 6px;
}
.cw-macro-head {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 10px;
    flex-wrap: wrap;
}
.cw-macro-title {
    margin: 0;
    font-size: 0.98rem;
    font-weight: 800;
    color: var(--ci-text-heading, var(--body-text-color));
    line-height: 1.25;
}
.cw-macro-sub {
    margin: 2px 0 0;
    font-size: 0.78rem;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
}
.cw-macro-badge {
    display: inline-flex;
    align-items: center;
    padding: 2px 10px;
    border-radius: 999px;
    font-size: 0.73rem;
    font-weight: 700;
    white-space: nowrap;
    border: 1px solid var(--ci-border, var(--border-color-primary));
    background: var(--ci-surface-muted, var(--background-fill-secondary));
    color: var(--ci-text-secondary, var(--body-text-color));
}
.cw-macro-risk-rendah {
    background: var(--ci-success-bg, var(--background-fill-secondary));
    color: var(--ci-success-text, var(--body-text-color));
    border-color: var(--ci-success-border, var(--border-color-primary));
}
.cw-macro-risk-moderat {
    background: var(--ci-warn-bg, var(--background-fill-secondary));
    color: var(--ci-warn-text, var(--body-text-color));
    border-color: var(--ci-warn-border, var(--border-color-primary));
}
.cw-macro-risk-tinggi {
    background: var(--ci-accent-soft, var(--background-fill-secondary));
    color: var(--ci-accent-text, var(--body-text-color));
    border-color: var(--ci-accent-border, var(--border-color-primary));
}
.cw-macro-risk-kritis {
    background: var(--ci-danger-bg, var(--background-fill-secondary));
    color: var(--ci-danger-text, var(--body-text-color));
    border-color: var(--ci-danger-border, var(--border-color-primary));
}
.cw-macro-kpi-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 10px;
}
.cw-macro-kpi-card {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-sm, 8px);
    padding: 10px 12px;
    min-width: 0;
}
.cw-macro-kpi-label {
    font-size: 0.74rem;
    font-weight: 700;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    margin-bottom: 4px;
}
.cw-macro-kpi-val {
    font-size: 1.02rem;
    font-weight: 800;
    color: var(--ci-text-heading, var(--body-text-color));
    overflow-wrap: anywhere;
}
.cw-macro-kpi-sub {
    font-size: 0.73rem;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    margin-top: 3px;
}
.cw-macro-charts {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
}
.cw-macro-chart-card {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-sm, 8px);
    padding: 10px 12px;
    min-width: 0;
}
.cw-macro-chart-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    margin-bottom: 6px;
}
.cw-macro-chart-title {
    font-size: 0.82rem;
    font-weight: 800;
    color: var(--ci-text-heading, var(--body-text-color));
}
.cw-macro-legend {
    display: inline-flex;
    align-items: center;
    gap: 10px;
    font-size: 0.72rem;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    flex-wrap: wrap;
}
.cw-macro-svg {
    display: block;
    width: 100%;
    height: 150px;
    overflow: visible;
}
.cw-macro-grid-line {
    stroke: var(--ci-border, var(--border-color-primary));
    stroke-width: 1;
    stroke-opacity: 0.65;
}
.cw-macro-ref-100 {
    stroke: var(--ci-success-text, var(--color-accent));
    stroke-width: 1.1;
    stroke-dasharray: 4 4;
    stroke-opacity: 0.85;
}
.cw-macro-supply-area {
    fill: var(--ci-accent, var(--color-accent));
    fill-opacity: 0.14;
}
.cw-macro-supply-line {
    fill: none;
    stroke: var(--ci-accent, var(--color-accent));
    stroke-width: 2.2;
    stroke-linejoin: round;
    stroke-linecap: round;
}
.cw-macro-liab-line {
    fill: none;
    stroke: var(--ci-warn-text, var(--color-accent));
    stroke-width: 2;
    stroke-dasharray: 6 4;
    stroke-linejoin: round;
    stroke-linecap: round;
}
.cw-macro-cov-line {
    fill: none;
    stroke: var(--ci-success-text, var(--color-accent));
    stroke-width: 2.2;
    stroke-linejoin: round;
    stroke-linecap: round;
}
.cw-macro-line-single, .cw-macro-flat {
    stroke-dasharray: 5 4;
}
.cw-macro-dot {
    fill: var(--ci-accent, var(--color-accent));
}
.cw-macro-dot-liab {
    fill: var(--ci-warn-text, var(--color-accent));
}
.cw-macro-dot-cov {
    fill: var(--ci-success-text, var(--color-accent));
}
.cw-macro-dot-rendah { fill: var(--ci-success-text, var(--color-accent)); }
.cw-macro-dot-moderat { fill: var(--ci-warn-text, var(--color-accent)); }
.cw-macro-dot-tinggi { fill: var(--ci-accent-text, var(--color-accent)); }
.cw-macro-dot-kritis { fill: var(--ci-danger-text, var(--color-accent)); }
.cw-macro-na-marker {
    fill: var(--ci-surface, var(--background-fill-primary));
    stroke: var(--ci-text-muted, var(--body-text-color-subdued));
    stroke-width: 1.5;
}
.cw-macro-axis {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    font-size: 0.72rem;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    margin-top: 6px;
    flex-wrap: wrap;
}
.cw-macro-table-wrap {
    overflow-x: auto;
    max-height: 240px;
    overflow-y: auto;
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-sm, 8px);
    background: var(--ci-surface, var(--background-fill-primary));
}
.cw-macro-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.82rem;
    color: var(--ci-text, var(--body-text-color));
}
.cw-macro-table th, .cw-macro-table td {
    padding: 7px 10px;
    border-bottom: 1px solid var(--ci-border, var(--border-color-primary));
    text-align: left;
}
.cw-macro-table th {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    color: var(--ci-text-heading, var(--body-text-color));
    font-weight: 700;
    white-space: nowrap;
}
.cw-macro-table tbody tr:last-child td {
    border-bottom: 0;
}
.cw-macro-nowrap {
    white-space: nowrap;
}
.cw-macro-num {
    text-align: right;
    white-space: nowrap;
}
.cw-macro-more summary {
    cursor: pointer;
    font-size: 0.82rem;
    font-weight: 700;
    color: var(--ci-accent-text, var(--body-text-color));
    margin-bottom: 8px;
}
@media (max-width: 900px) {
    .cw-macro-kpi-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .cw-macro-charts {
        grid-template-columns: 1fr;
    }
}
@media (max-width: 640px) {
    .cw-macro-kpi-grid {
        grid-template-columns: 1fr;
    }
}
@media (max-width: 520px) {
    .cw-macro-kpi-grid {
        grid-template-columns: 1fr;
    }
}
"""


def _parse_strict_int(value) -> Optional[int]:
    return value if type(value) is int else None


def _parse_strict_nonneg_int(value, default: int = 0) -> int:
    return value if type(value) is int and value >= 0 else default


def _parse_activity_timestamp(raw) -> Optional[datetime]:
    if type(raw) is not str:
        return None
    text = raw.strip()
    if not text or len(text) > 48:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def compute_worker_analytics_summary(snap: Optional[dict]) -> dict:
    """Ringkas performa misi & Slot Mini pribadi murni di memori (tanpa lock/I/O)."""
    src = snap if isinstance(snap, dict) else {}
    quick_completed = _parse_strict_nonneg_int(src.get("quick_completed"))
    curate_completed = _parse_strict_nonneg_int(src.get("curate_completed"))
    quiz_completed = _parse_strict_nonneg_int(src.get("quiz_completed"))
    batch_completed = _parse_strict_nonneg_int(src.get("batch_completed"))
    slot_spins = _parse_strict_nonneg_int(src.get("slot_spins"))
    slot_jackpots = _parse_strict_nonneg_int(src.get("slot_jackpots"))
    slot_bet_total_coin = _parse_strict_nonneg_int(src.get("slot_bet_total_coin"))
    slot_payout_total_coin = _parse_strict_nonneg_int(src.get("slot_payout_total_coin"))
    return {
        "quick_completed": quick_completed,
        "curate_completed": curate_completed,
        "quiz_completed": quiz_completed,
        "batch_completed": batch_completed,
        "total_missions_completed": quick_completed + curate_completed + quiz_completed + batch_completed,
        "slot_spins": slot_spins,
        "slot_jackpots": slot_jackpots,
        "slot_bet_total_coin": slot_bet_total_coin,
        "slot_payout_total_coin": slot_payout_total_coin,
        "slot_net_coin": slot_payout_total_coin - slot_bet_total_coin,
    }


def _render_worker_performance_html(snap: Optional[dict]) -> str:
    stats = compute_worker_analytics_summary(snap)
    net = stats["slot_net_coin"]
    net_cls = "cw-ana-pos" if net > 0 else ("cw-ana-neg" if net < 0 else "cw-ana-flat")
    mission_cards = (
        ("Tugas Cepat", _format_int_id(stats["quick_completed"])),
        ("Kurasi Prompt AI", _format_int_id(stats["curate_completed"])),
        ("Kuis Kreatif", _format_int_id(stats["quiz_completed"])),
        ("Verifikasi Kode Batch", _format_int_id(stats["batch_completed"])),
    )
    missions_html = "".join(
        '<div class="cw-ana-kpi-card">'
        f'<div class="cw-ana-kpi-label">{html.escape(label, quote=True)}</div>'
        f'<div class="cw-ana-kpi-val">{html.escape(val, quote=True)}</div>'
        '</div>'
        for label, val in mission_cards
    )
    slot_cards = (
        ("Total Spin", _format_int_id(stats["slot_spins"]), ""),
        ("Jackpot", _format_int_id(stats["slot_jackpots"]), ""),
        ("Total Taruhan", _coin(stats["slot_bet_total_coin"]), ""),
        ("Total Hadiah", _coin(stats["slot_payout_total_coin"]), ""),
        ("Net Win/Loss", _signed_coin(net), f" {net_cls}"),
    )
    slot_html = "".join(
        '<div class="cw-ana-kpi-card">'
        f'<div class="cw-ana-kpi-label">{html.escape(label, quote=True)}</div>'
        f'<div class="cw-ana-kpi-val{cls}">{html.escape(val, quote=True)}</div>'
        '</div>'
        for label, val, cls in slot_cards
    )
    total_badge = html.escape(f"Total Misi: {_format_int_id(stats['total_missions_completed'])}", quote=True)
    return (
        '<section class="cw-ana-panel" aria-label="Ringkasan performa kerja dan Slot pribadi">'
        '<div class="cw-ana-head">'
        '<div>'
        '<div class="cw-ana-title">Ringkasan Performa Kerja &amp; Slot Pribadi</div>'
        '<div class="cw-ana-sub">Akumulasi sepanjang karier pekerja (read-only dari profil aktif).</div>'
        '</div>'
        f'<span class="cw-ana-badge cw-ana-badge-flat">{total_badge}</span>'
        '</div>'
        '<div class="cw-ana-section-label">Misi Selesai per Kategori</div>'
        f'<div class="cw-ana-kpi-grid">{missions_html}</div>'
        '<div class="cw-ana-section-label">Statistik Slot Mini Pribadi</div>'
        f'<div class="cw-ana-kpi-grid-5">{slot_html}</div>'
        '</section>'
    )


def build_worker_coin_flow_series(recent_activity, *, max_items: int = 30) -> dict:
    """Bangun seri kumulatif arus Coin bersih kronologis dari maks. 30 aktivitas terbaru."""
    limit = max(1, int(max_items))
    if not isinstance(recent_activity, list):
        recent_activity = []
    window = recent_activity[:limit]
    valid_records = []
    skipped_count = 0
    for orig_idx, item in enumerate(window):
        if not isinstance(item, dict):
            skipped_count += 1
            continue
        net_coin = _parse_strict_int(item.get("net_coin"))
        if net_coin is None:
            skipped_count += 1
            continue
        dt = _parse_activity_timestamp(item.get("time"))
        category = str(item.get("category") or "Aktivitas")
        title = str(item.get("title") or "")
        time_raw = str(item.get("time") or "")
        valid_records.append((orig_idx, dt, time_raw, category, title, net_coin))

    if not valid_records:
        return {
            "valid_count": 0,
            "skipped_count": skipped_count,
            "points": [],
            "total_net_coin": 0,
            "total_inflow_coin": 0,
            "total_outflow_coin": 0,
            "min_cumulative_coin": 0,
            "max_cumulative_coin": 0,
        }

    parsed_dts = [rec[1] for rec in valid_records if rec[1] is not None]
    all_aware = bool(parsed_dts) and all(dt.tzinfo is not None for dt in parsed_dts)

    def _sort_key(rec):
        orig_idx, dt = rec[0], rec[1]
        if dt is not None:
            dt_key = dt.astimezone(timezone.utc) if all_aware else dt.replace(tzinfo=None)
            return (1, dt_key, -orig_idx)
        return (0, datetime.min, -orig_idx)

    ordered = sorted(valid_records, key=_sort_key)
    running = 0
    total_inflow = 0
    total_outflow = 0
    points = []
    for idx, (_orig_idx, _dt, time_raw, category, title, net_coin) in enumerate(ordered, start=1):
        running += net_coin
        if net_coin > 0:
            total_inflow += net_coin
        elif net_coin < 0:
            total_outflow += -net_coin
        points.append({
            "index": idx,
            "time": time_raw,
            "category": category,
            "title": title,
            "net_coin": net_coin,
            "cumulative_coin": running,
        })

    cum_vals = [p["cumulative_coin"] for p in points]
    return {
        "valid_count": len(points),
        "skipped_count": skipped_count,
        "points": points,
        "total_net_coin": running,
        "total_inflow_coin": total_inflow,
        "total_outflow_coin": total_outflow,
        "min_cumulative_coin": min(cum_vals),
        "max_cumulative_coin": max(cum_vals),
    }


def _render_worker_coin_flow_svg(points: list, *, aria_label: str) -> str:
    w, h = 640.0, 160.0
    pad_x, pad_top, pad_bot = 18.0, 18.0, 18.0
    plot_w = w - pad_x * 2.0
    plot_h = h - pad_top - pad_bot
    mid_y = pad_top + plot_h * 0.5
    base_y = pad_top + plot_h
    safe_aria = html.escape(str(aria_label or "Grafik arus Coin bersih"), quote=True)

    grid_svg = (
        f'<line class="cw-flow-grid-line" x1="{pad_x:.1f}" y1="{pad_top:.1f}" x2="{w - pad_x:.1f}" y2="{pad_top:.1f}"/>'
        f'<line class="cw-flow-grid-line" x1="{pad_x:.1f}" y1="{mid_y:.1f}" x2="{w - pad_x:.1f}" y2="{mid_y:.1f}"/>'
        f'<line class="cw-flow-grid-line" x1="{pad_x:.1f}" y1="{base_y:.1f}" x2="{w - pad_x:.1f}" y2="{base_y:.1f}"/>'
    )

    if len(points) == 1:
        p = points[0]
        cx = w * 0.5
        val = p["cumulative_coin"]
        zero_svg = ""
        if val != 0:
            y_zero = base_y if val > 0 else pad_top
            zero_svg = (
                f'<line class="cw-flow-zero-line" x1="{pad_x:.1f}" y1="{y_zero:.1f}" '
                f'x2="{w - pad_x:.1f}" y2="{y_zero:.1f}"/>'
            )
        tip = html.escape(
            f"#{p['index']} • {p['category']} • {_signed_coin(p['net_coin'])} • Kumulatif {_signed_coin(val)}",
            quote=True,
        )
        body_svg = (
            f"{zero_svg}"
            f'<line class="cw-flow-line cw-flow-line-single" x1="{pad_x:.1f}" y1="{mid_y:.1f}" x2="{w - pad_x:.1f}" y2="{mid_y:.1f}"/>'
            f'<circle class="cw-flow-dot-halo" cx="{cx:.1f}" cy="{mid_y:.1f}" r="9"/>'
            f'<circle class="cw-flow-dot" cx="{cx:.1f}" cy="{mid_y:.1f}" r="4.5"><title>{tip}</title></circle>'
        )
    else:
        vals = [p["cumulative_coin"] for p in points]
        lo = min(vals)
        hi = max(vals)
        span = hi - lo
        count = len(points)
        zero_svg = ""
        anchor_y = base_y
        if lo < 0 < hi:
            y_zero = pad_top + (1.0 - (0 - lo) / span) * plot_h
            anchor_y = y_zero
            zero_svg = (
                f'<line class="cw-flow-zero-line" x1="{pad_x:.1f}" y1="{y_zero:.1f}" '
                f'x2="{w - pad_x:.1f}" y2="{y_zero:.1f}"/>'
            )
        elif hi == 0 and lo < 0:
            anchor_y = pad_top
            zero_svg = (
                f'<line class="cw-flow-zero-line" x1="{pad_x:.1f}" y1="{pad_top:.1f}" '
                f'x2="{w - pad_x:.1f}" y2="{pad_top:.1f}"/>'
            )
        elif lo == 0 and hi > 0:
            zero_svg = (
                f'<line class="cw-flow-zero-line" x1="{pad_x:.1f}" y1="{base_y:.1f}" '
                f'x2="{w - pad_x:.1f}" y2="{base_y:.1f}"/>'
            )

        coords = []
        for idx, val in enumerate(vals):
            x = pad_x + (idx / float(count - 1)) * plot_w
            y = mid_y if span == 0 else pad_top + (1.0 - (val - lo) / span) * plot_h
            coords.append((x, y))

        line_cls = "cw-flow-line cw-flow-flat" if span == 0 else "cw-flow-line"
        line_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
        first_x, first_y = coords[0]
        last_x, last_y = coords[-1]
        area_d = (
            f"M {first_x:.1f},{anchor_y:.1f} L "
            + " L ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
            + f" L {last_x:.1f},{anchor_y:.1f} Z"
        )
        dots_parts = []
        for p, (x, y) in zip(points, coords):
            tip = html.escape(
                f"#{p['index']} • {p['category']} • {_signed_coin(p['net_coin'])} "
                f"• Kumulatif {_signed_coin(p['cumulative_coin'])}",
                quote=True,
            )
            dots_parts.append(
                f'<circle class="cw-flow-dot" cx="{x:.1f}" cy="{y:.1f}" r="2.8"><title>{tip}</title></circle>'
            )
        dots_svg = "".join(dots_parts)
        body_svg = (
            f"{zero_svg}"
            f'<path class="cw-flow-area" d="{area_d}"/>'
            f'<polyline class="{line_cls}" points="{line_pts}"/>'
            f'{dots_svg}'
            f'<circle class="cw-flow-dot-start" cx="{first_x:.1f}" cy="{first_y:.1f}" r="3.6"/>'
            f'<circle class="cw-flow-dot-halo" cx="{last_x:.1f}" cy="{last_y:.1f}" r="8"/>'
            f'<circle class="cw-flow-dot" cx="{last_x:.1f}" cy="{last_y:.1f}" r="4.2"/>'
        )

    return (
        f'<svg class="cw-flow-svg" viewBox="0 0 {int(w)} {int(h)}" role="img" '
        f'aria-label="{safe_aria}" preserveAspectRatio="xMidYMid meet">'
        f"{grid_svg}{body_svg}</svg>"
    )


def _render_worker_coin_flow_html(snap: Optional[dict]) -> str:
    activities = snap.get("recent_activity") if isinstance(snap, dict) else []
    series = build_worker_coin_flow_series(activities, max_items=30)
    if series["valid_count"] == 0:
        return (
            '<section class="cw-ana-panel cw-ana-empty" aria-label="Grafik arus Coin bersih">'
            '<div class="cw-ana-title">Grafik Arus Coin Bersih (30 Aktivitas Terbaru)</div>'
            '<div class="cw-ana-note">Belum ada aktivitas Coin yang tercatat untuk digambar. '
            'Selesaikan misi atau putar Slot Mini untuk melihat grafik arus Coin Anda.</div>'
            '</section>'
        )

    total_net = series["total_net_coin"]
    if total_net > 0:
        tone_cls, badge_cls, badge_txt = "cw-ana-flow-up", "cw-ana-badge-pos", f"Surplus {_signed_coin(total_net)}"
    elif total_net < 0:
        tone_cls, badge_cls, badge_txt = "cw-ana-flow-down", "cw-ana-badge-neg", f"Defisit {_signed_coin(total_net)}"
    else:
        tone_cls, badge_cls, badge_txt = "cw-ana-flow-flat", "cw-ana-badge-flat", "Imbang (0 Coin)"

    points = series["points"]
    first_t = _fmt_time(points[0]["time"])
    last_t = _fmt_time(points[-1]["time"])
    range_txt = f"{_format_int_id(series['valid_count'])} aktivitas valid"
    if series["skipped_count"]:
        range_txt += f" • {_format_int_id(series['skipped_count'])} entri dilewati"
    aria_label = (
        f"Grafik kumulatif arus Coin bersih dari {series['valid_count']} aktivitas terbaru, "
        f"total bersih {_signed_coin(total_net)}"
    )
    svg_html = _render_worker_coin_flow_svg(points, aria_label=aria_label)
    range_cum = f"{_signed_coin(series['min_cumulative_coin'])} s/d {_signed_coin(series['max_cumulative_coin'])}"

    return (
        f'<section class="cw-ana-panel {tone_cls}" aria-label="Grafik arus Coin bersih">'
        '<div class="cw-ana-head">'
        '<div>'
        '<div class="cw-ana-title">Grafik Arus Coin Bersih (30 Aktivitas Terbaru)</div>'
        f'<div class="cw-ana-sub">Akumulasi kronologis ({html.escape(range_txt, quote=True)})</div>'
        '</div>'
        f'<span class="cw-ana-badge {badge_cls}">{html.escape(badge_txt, quote=True)}</span>'
        '</div>'
        '<div class="cw-ana-kpi-grid">'
        f'<div class="cw-ana-kpi-card"><div class="cw-ana-kpi-label">Arus Bersih</div><div class="cw-ana-kpi-val">{html.escape(_signed_coin(total_net), quote=True)}</div></div>'
        f'<div class="cw-ana-kpi-card"><div class="cw-ana-kpi-label">Total Masuk</div><div class="cw-ana-kpi-val cw-ana-pos">{html.escape(_signed_coin(series["total_inflow_coin"]), quote=True)}</div></div>'
        f'<div class="cw-ana-kpi-card"><div class="cw-ana-kpi-label">Total Keluar</div><div class="cw-ana-kpi-val cw-ana-neg">{html.escape(_signed_coin(-series["total_outflow_coin"]), quote=True)}</div></div>'
        f'<div class="cw-ana-kpi-card"><div class="cw-ana-kpi-label">Rentang Kumulatif</div><div class="cw-ana-kpi-val">{html.escape(range_cum, quote=True)}</div></div>'
        '</div>'
        f'<div class="cw-flow-chart-wrap">{svg_html}'
        '<div class="cw-ana-axis">'
        f'<span>Awal: {html.escape(first_t, quote=True)}</span>'
        f'<span>Akhir: {html.escape(last_t, quote=True)}</span>'
        '</div></div>'
        '</section>'
    )


def compute_badge_progress(badge_id: str, snap: Optional[dict], *, unlocked: bool = False) -> Optional[dict]:
    """Hitung progres kuantitatif untuk satu lencana karier dari snapshot pekerja."""
    src = snap if isinstance(snap, dict) else {}
    quick_done = _parse_strict_nonneg_int(src.get("quick_completed"))
    curate_done = _parse_strict_nonneg_int(src.get("curate_completed"))
    quiz_done = _parse_strict_nonneg_int(src.get("quiz_completed"))
    batch_done = _parse_strict_nonneg_int(src.get("batch_completed"))
    slot_spins = _parse_strict_nonneg_int(src.get("slot_spins"))
    slot_jackpots = _parse_strict_nonneg_int(src.get("slot_jackpots"))
    streak_days = _parse_strict_nonneg_int(src.get("streak_days"))
    rank = src.get("rank") if isinstance(src.get("rank"), dict) else {}
    rank_level = _parse_strict_nonneg_int(rank.get("level"), 1)
    if rank_level < 1:
        rank_level = 1

    specs = {
        "first_paycheck": (quick_done + curate_done + quiz_done + batch_done + slot_spins, 1, "Aktivitas"),
        "curate_pro": (curate_done, 5, "Kurasi"),
        "quiz_whiz": (quiz_done, 5, "Kuis"),
        "batch_sniper": (batch_done, 5, "Batch"),
        "slot_enthusiast": (slot_spins, 10, "Spin"),
        "jackpot_hunter": (slot_jackpots, 1, "Jackpot"),
        "streak_3": (streak_days, 3, "Hari Streak"),
        "senior_rank": (rank_level, 4, "Level"),
    }
    spec = specs.get(str(badge_id or ""))
    if spec is None:
        return None
    raw_current, target, unit = spec
    clamped = target if unlocked else min(raw_current, target)
    pct_tenths = 1000 if unlocked else min(1000, (clamped * 1000) // target)
    pct = pct_tenths / 10.0
    label = f"{_format_int_id(clamped)}/{_format_int_id(target)} {unit}"
    return {
        "current": clamped,
        "raw_current": raw_current,
        "target": target,
        "unit": unit,
        "pct": pct,
        "label": label,
    }


def _render_badges_html(snap: dict) -> str:
    badges = snap.get("badges", []) if isinstance(snap, dict) else []
    unlocked_count = sum(1 for b in badges if isinstance(b, dict) and b.get("unlocked"))
    cards = []
    for b in badges:
        if not isinstance(b, dict):
            continue
        unlocked = bool(b.get("unlocked"))
        card_cls = "cw-badge-card" if unlocked else "cw-badge-card cw-badge-locked"
        pill_cls = "cw-badge-pill" if unlocked else "cw-badge-pill cw-badge-pill-locked"
        pill_txt = "TERBUKA" if unlocked else "TERKUNCI"
        title_raw = str(b.get("title") or "")
        desc_raw = str(b.get("desc") or "")
        prog = compute_badge_progress(str(b.get("id") or ""), snap, unlocked=unlocked)
        prog_html = ""
        if prog is not None:
            fill_cls = "cw-badge-prog-fill cw-badge-prog-fill-done" if unlocked else "cw-badge-prog-fill"
            meta_cls = "cw-badge-prog-meta cw-badge-prog-meta-done" if unlocked else "cw-badge-prog-meta"
            right_txt = "100%" if unlocked else f"{_format_decimal_id(prog['pct'], 1)}%"
            left_txt = f"Tercapai · {prog['label']}" if unlocked else prog["label"]
            aria_lbl = html.escape(f"Progres {title_raw}: {prog['label']} ({right_txt})", quote=True)
            prog_html = (
                '<div class="cw-badge-prog">'
                f'<div class="{meta_cls}">'
                f'<span>{html.escape(left_txt, quote=True)}</span>'
                f'<span>{html.escape(right_txt, quote=True)}</span>'
                '</div>'
                f'<svg class="cw-badge-prog-svg" viewBox="0 0 100 6" preserveAspectRatio="none" '
                f'role="progressbar" aria-label="{aria_lbl}" aria-valuemin="0" '
                f'aria-valuemax="{prog["target"]}" aria-valuenow="{prog["current"]}">'
                '<rect class="cw-badge-prog-track" x="0" y="0" width="100" height="6" rx="3"/>'
                f'<rect class="{fill_cls}" x="0" y="0" width="{prog["pct"]:.1f}" height="6" rx="3"/>'
                '</svg>'
                '</div>'
            )
        cards.append(
            f'<div class="{card_cls}">'
            f'<div class="cw-badge-top">'
            f'<span class="cw-badge-title">{html.escape(title_raw, quote=True)}</span>'
            f'<span class="{pill_cls}">{pill_txt}</span>'
            f'</div>'
            f'<div class="cw-badge-desc">{html.escape(desc_raw, quote=True)}</div>'
            f'{prog_html}'
            f'</div>'
        )
    summary = (
        '<div class="cw-badge-summary">'
        f'<span>Terbuka: {unlocked_count} / {len(cards)} Lencana</span>'
        '</div>'
        if cards
        else ""
    )
    return f'{summary}<div class="cw-badge-grid">{"".join(cards)}</div>'


_UNSET = object()


def _load_work_economy_history_readonly(data_dir: Optional[str] = None) -> Optional[List[dict]]:
    target_dir = data_dir if data_dir is not None else _work_data_dir()
    return work_economy_history.collect_work_economy_history(data_folder=target_dir)


def _macro_risk_slug(risk_level: str) -> str:
    low = str(risk_level or "").strip().lower()
    return low if low in ("rendah", "moderat", "tinggi", "kritis") else "tinggi"


def build_work_economy_trend_series(records, *, days: Optional[int] = 30) -> dict:
    """Validasi & bentuk jendela tren ekonomi makro /work (read-only, tanpa lock/I/O)."""
    if records is None:
        return {"status": "corrupt", "records": [], "all_records": [], "total_available": 0, "shown_count": 0}
    if not isinstance(records, list):
        return {"status": "corrupt", "records": [], "all_records": [], "total_available": 0, "shown_count": 0}
    if len(records) == 0:
        return {"status": "empty", "records": [], "all_records": [], "total_available": 0, "shown_count": 0}

    max_days = work_economy_history.MAX_HISTORY_DAYS
    valid_by_date = {}
    for entry in records:
        if not isinstance(entry, dict):
            continue
        date_str = entry.get("date")
        coin_supply = _parse_strict_int(entry.get("coin_supply"))
        liability_rp = _parse_strict_int(entry.get("liability_rp"))
        idr_per_coin = _parse_strict_int(entry.get("idr_per_coin"))
        treasury_rp = _parse_strict_int(entry.get("treasury_rp"))
        risk_level = entry.get("risk_level")
        raw_cov = entry.get("coverage_ratio_pct")
        if (
            type(date_str) is not str
            or not date_str.strip()
            or coin_supply is None or coin_supply < 0
            or liability_rp is None or liability_rp < 0
            or idr_per_coin is None or idr_per_coin <= 0
            or treasury_rp is None
            or type(risk_level) is not str or not risk_level.strip()
        ):
            continue
        if raw_cov is None:
            cov_val = None
        elif type(raw_cov) in (int, float) and not isinstance(raw_cov, bool) and math.isfinite(raw_cov):
            cov_val = round(float(raw_cov), 2)
        else:
            continue
        valid_by_date[date_str.strip()] = {
            "date": date_str.strip(),
            "coin_supply": coin_supply,
            "liability_rp": liability_rp,
            "coverage_ratio_pct": cov_val,
            "risk_level": risk_level.strip(),
            "idr_per_coin": idr_per_coin,
            "treasury_rp": treasury_rp,
        }

    if not valid_by_date:
        return {"status": "corrupt", "records": [], "all_records": [], "total_available": 0, "shown_count": 0}

    ordered = [valid_by_date[k] for k in sorted(valid_by_date)]
    if len(ordered) > max_days:
        ordered = ordered[-max_days:]
    if type(days) is int and days > 0:
        window = ordered[-days:]
    else:
        window = list(ordered)

    first = window[0]
    latest = window[-1]
    cov_vals = [r["coverage_ratio_pct"] for r in window if r["coverage_ratio_pct"] is not None]
    return {
        "status": "ok",
        "records": window,
        "all_records": ordered,
        "total_available": len(ordered),
        "shown_count": len(window),
        "start_date": first["date"],
        "end_date": latest["date"],
        "first": first,
        "latest": latest,
        "coin_supply_delta": latest["coin_supply"] - first["coin_supply"],
        "liability_delta_rp": latest["liability_rp"] - first["liability_rp"],
        "min_supply": min(r["coin_supply"] for r in window),
        "max_supply": max(r["coin_supply"] for r in window),
        "min_liability_rp": min(r["liability_rp"] for r in window),
        "max_liability_rp": max(r["liability_rp"] for r in window),
        "min_coverage_pct": min(cov_vals) if cov_vals else None,
        "max_coverage_pct": max(cov_vals) if cov_vals else None,
    }


def _render_admin_economy_trend_svg(window_records: list) -> str:
    w, h = 520.0, 150.0
    pad_x, pad_top, pad_bot = 16.0, 18.0, 18.0
    plot_w = w - pad_x * 2.0
    plot_h = h - pad_top - pad_bot
    mid_y = pad_top + plot_h * 0.5
    base_y = pad_top + plot_h
    count = len(window_records)

    def _x_at(idx: int) -> float:
        return w * 0.5 if count == 1 else pad_x + (idx / float(count - 1)) * plot_w

    grid_svg = (
        f'<line class="cw-macro-grid-line" x1="{pad_x:.1f}" y1="{pad_top:.1f}" x2="{w - pad_x:.1f}" y2="{pad_top:.1f}"/>'
        f'<line class="cw-macro-grid-line" x1="{pad_x:.1f}" y1="{mid_y:.1f}" x2="{w - pad_x:.1f}" y2="{mid_y:.1f}"/>'
        f'<line class="cw-macro-grid-line" x1="{pad_x:.1f}" y1="{base_y:.1f}" x2="{w - pad_x:.1f}" y2="{base_y:.1f}"/>'
    )

    # Chart 1: coin_supply & liability_rp (masing-masing diskalakan independen ke tinggi plot)
    supplies = [r["coin_supply"] for r in window_records]
    liabs = [r["liability_rp"] for r in window_records]
    s_lo, s_hi = min(supplies), max(supplies)
    l_lo, l_hi = min(liabs), max(liabs)
    s_span = s_hi - s_lo
    l_span = l_hi - l_lo

    s_coords = [
        (_x_at(i), mid_y if s_span == 0 else pad_top + (1.0 - (v - s_lo) / s_span) * plot_h)
        for i, v in enumerate(supplies)
    ]
    l_coords = [
        (_x_at(i), mid_y if l_span == 0 else pad_top + (1.0 - (v - l_lo) / l_span) * plot_h)
        for i, v in enumerate(liabs)
    ]

    if count == 1:
        r0 = window_records[0]
        tip_s = html.escape(f"{r0['date']} • Suplai: {_coin(r0['coin_supply'])}", quote=True)
        tip_l = html.escape(f"{r0['date']} • Liabilitas: {_shop_rp(r0['liability_rp'])}", quote=True)
        c1_body = (
            f'<line class="cw-macro-supply-line cw-macro-line-single" x1="{pad_x:.1f}" y1="{mid_y:.1f}" x2="{w - pad_x:.1f}" y2="{mid_y:.1f}"/>'
            f'<circle class="cw-macro-dot" cx="{s_coords[0][0]:.1f}" cy="{s_coords[0][1]:.1f}" r="4.2"><title>{tip_s}</title></circle>'
            f'<circle class="cw-macro-dot-liab" cx="{l_coords[0][0]:.1f}" cy="{l_coords[0][1]:.1f}" r="3.4"><title>{tip_l}</title></circle>'
        )
    else:
        s_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in s_coords)
        l_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in l_coords)
        s_area = (
            f"M {s_coords[0][0]:.1f},{base_y:.1f} L "
            + " L ".join(f"{x:.1f},{y:.1f}" for x, y in s_coords)
            + f" L {s_coords[-1][0]:.1f},{base_y:.1f} Z"
        )
        s_cls = "cw-macro-supply-line cw-macro-flat" if s_span == 0 else "cw-macro-supply-line"
        s_dot_parts = []
        l_dot_parts = []
        for r, (sx, sy), (lx, ly) in zip(window_records, s_coords, l_coords):
            s_tip = html.escape(f"{r['date']} • Suplai: {_coin(r['coin_supply'])}", quote=True)
            l_tip = html.escape(f"{r['date']} • Liabilitas: {_shop_rp(r['liability_rp'])}", quote=True)
            s_dot_parts.append(
                f'<circle class="cw-macro-dot" cx="{sx:.1f}" cy="{sy:.1f}" r="2.6"><title>{s_tip}</title></circle>'
            )
            l_dot_parts.append(
                f'<circle class="cw-macro-dot-liab" cx="{lx:.1f}" cy="{ly:.1f}" r="2.3"><title>{l_tip}</title></circle>'
            )
        s_dots = "".join(s_dot_parts)
        l_dots = "".join(l_dot_parts)
        c1_body = (
            f'<path class="cw-macro-supply-area" d="{s_area}"/>'
            f'<polyline class="{s_cls}" points="{s_pts}"/>'
            f'<polyline class="cw-macro-liab-line" points="{l_pts}"/>'
            f"{s_dots}{l_dots}"
        )

    c1_aria = html.escape(
        f"Grafik tren suplai Coin dan estimasi liabilitas Rupiah selama {count} hari snapshot",
        quote=True,
    )
    c1_svg = (
        f'<svg class="cw-macro-svg" viewBox="0 0 {int(w)} {int(h)}" role="img" '
        f'aria-label="{c1_aria}" preserveAspectRatio="xMidYMid meet">{grid_svg}{c1_body}</svg>'
    )

    # Chart 2: coverage_ratio_pct & penanda N/A saat None + titik risiko
    cov_vals = [r["coverage_ratio_pct"] for r in window_records if r["coverage_ratio_pct"] is not None]
    ref_svg = ""
    if cov_vals:
        c_lo = min(cov_vals)
        c_hi = max(cov_vals)
        c_span = c_hi - c_lo
        if c_lo <= 100.0 <= c_hi and c_span > 0:
            y_100 = pad_top + (1.0 - (100.0 - c_lo) / c_span) * plot_h
            ref_svg = (
                f'<line class="cw-macro-ref-100" x1="{pad_x:.1f}" y1="{y_100:.1f}" '
                f'x2="{w - pad_x:.1f}" y2="{y_100:.1f}"/>'
            )
    else:
        c_lo, c_hi, c_span = 0.0, 0.0, 0.0

    segments = []
    current_seg = []
    cov_dots = []
    for i, r in enumerate(window_records):
        x = _x_at(i)
        cov = r["coverage_ratio_pct"]
        risk_slug = _macro_risk_slug(r["risk_level"])
        if cov is None:
            if current_seg:
                segments.append(current_seg)
                current_seg = []
            d = 4.2
            na_tip = html.escape(
                f"{r['date']} • Cakupan: N/A (liabilitas 0) • Risiko: {r['risk_level']}", quote=True,
            )
            cov_dots.append(
                f'<polygon class="cw-macro-na-marker" '
                f'points="{x:.1f},{mid_y - d:.1f} {x + d:.1f},{mid_y:.1f} {x:.1f},{mid_y + d:.1f} {x - d:.1f},{mid_y:.1f}">'
                f'<title>{na_tip}</title></polygon>'
            )
        else:
            y = mid_y if c_span == 0 else pad_top + (1.0 - (cov - c_lo) / c_span) * plot_h
            current_seg.append((x, y))
            cov_txt = f"{_format_decimal_id(cov, 2)}%"
            c_tip = html.escape(
                f"{r['date']} • Cakupan: {cov_txt} • Risiko: {r['risk_level']}", quote=True,
            )
            cov_dots.append(
                f'<circle class="cw-macro-dot-{risk_slug}" cx="{x:.1f}" cy="{y:.1f}" r="3.4">'
                f'<title>{c_tip}</title></circle>'
            )
    if current_seg:
        segments.append(current_seg)

    seg_svgs = []
    for seg in segments:
        if len(seg) >= 2:
            pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in seg)
            seg_cls = "cw-macro-cov-line cw-macro-flat" if c_span == 0 else "cw-macro-cov-line"
            seg_svgs.append(f'<polyline class="{seg_cls}" points="{pts}"/>')
        elif len(seg) == 1 and count == 1:
            seg_svgs.append(
                f'<line class="cw-macro-cov-line cw-macro-line-single" x1="{pad_x:.1f}" y1="{seg[0][1]:.1f}" '
                f'x2="{w - pad_x:.1f}" y2="{seg[0][1]:.1f}"/>'
            )

    c2_aria = html.escape(
        f"Grafik tren rasio cakupan kas terhadap liabilitas dan tingkat risiko selama {count} hari snapshot",
        quote=True,
    )
    c2_svg = (
        f'<svg class="cw-macro-svg" viewBox="0 0 {int(w)} {int(h)}" role="img" '
        f'aria-label="{c2_aria}" preserveAspectRatio="xMidYMid meet">{grid_svg}{ref_svg}'
        f'{"".join(seg_svgs)}{"".join(cov_dots)}</svg>'
    )

    first_date = html.escape(window_records[0]["date"], quote=True)
    last_date = html.escape(window_records[-1]["date"], quote=True)
    return (
        '<div class="cw-macro-charts">'
        '<div class="cw-macro-chart-card">'
        '<div class="cw-macro-chart-head">'
        '<span class="cw-macro-chart-title">Suplai Coin &amp; Estimasi Liabilitas</span>'
        '<span class="cw-macro-legend"><span>&mdash; Suplai Coin</span><span>-- Liabilitas Rp</span></span>'
        '</div>'
        f'{c1_svg}'
        f'<div class="cw-macro-axis"><span>{first_date}</span><span>Skala independen</span><span>{last_date}</span></div>'
        '</div>'
        '<div class="cw-macro-chart-card">'
        '<div class="cw-macro-chart-head">'
        '<span class="cw-macro-chart-title">Rasio Cakupan (%) &amp; Risiko</span>'
        '<span class="cw-macro-legend"><span>&mdash; Cakupan %</span><span>&loz; N/A</span></span>'
        '</div>'
        f'{c2_svg}'
        f'<div class="cw-macro-axis"><span>{first_date}</span><span>Garis 100% bila rentang mencakup</span><span>{last_date}</span></div>'
        '</div>'
        '</div>'
    )


def _render_macro_history_table(records_desc: list) -> str:
    rows = []
    for rec in records_desc:
        cov = rec["coverage_ratio_pct"]
        cov_txt = "N/A" if cov is None else f"{_format_decimal_id(cov, 2)}%"
        risk_lbl = str(rec["risk_level"])
        risk_cls = f"cw-macro-badge cw-macro-risk-{_macro_risk_slug(risk_lbl)}"
        rows.append(
            "<tr>"
            f'<td class="cw-macro-nowrap">{html.escape(rec["date"], quote=True)}</td>'
            f'<td class="cw-macro-num">{html.escape(_coin(rec["coin_supply"]), quote=True)}</td>'
            f'<td class="cw-macro-num">{html.escape(_shop_rp(rec["liability_rp"]), quote=True)}</td>'
            f'<td class="cw-macro-num">{html.escape(cov_txt, quote=True)}</td>'
            f'<td class="cw-macro-nowrap"><span class="{risk_cls}">{html.escape(risk_lbl, quote=True)}</span></td>'
            "</tr>"
        )
    return (
        '<div class="cw-macro-table-wrap">'
        '<table class="cw-macro-table">'
        '<thead><tr>'
        '<th scope="col">Tanggal</th>'
        '<th scope="col" class="cw-macro-num">Suplai Coin</th>'
        '<th scope="col" class="cw-macro-num">Liabilitas (Rp)</th>'
        '<th scope="col" class="cw-macro-num">Cakupan (%)</th>'
        '<th scope="col">Risiko</th>'
        '</tr></thead>'
        f'<tbody>{"".join(rows)}</tbody>'
        '</table></div>'
    )


def _render_admin_economy_trend_html(records: Optional[List[dict]], *, days: Optional[int] = 30) -> str:
    trend = build_work_economy_trend_series(records, days=days)
    status = trend["status"]
    if status == "empty":
        return (
            '<section class="ci-card cw-macro-panel cw-macro-empty" id="cw-admin-economy-trend" '
            'aria-labelledby="cw-admin-economy-trend-title">'
            '<h3 class="cw-macro-title" id="cw-admin-economy-trend-title">Tren Ekonomi Makro /work (Read-Only)</h3>'
            '<p class="cw-macro-sub">Belum ada snapshot riwayat ekonomi harian di '
            '<code>work_economy_history.json</code>. Snapshot disimpan dari Control Plane (<code>/control/</code>).</p>'
            '</section>'
        )
    if status == "corrupt":
        return (
            '<section class="ci-card cw-macro-panel cw-macro-empty" id="cw-admin-economy-trend" '
            'aria-labelledby="cw-admin-economy-trend-title">'
            '<h3 class="cw-macro-title" id="cw-admin-economy-trend-title">Tren Ekonomi Makro /work (Read-Only)</h3>'
            '<p class="cw-macro-sub">Data riwayat tren ekonomi makro sementara tidak tersedia atau rusak. '
            'Panel ini bersifat baca-saja dan tidak memodifikasi file apa pun.</p>'
            '</section>'
        )

    window = trend["records"]
    all_records = trend["all_records"]
    latest = trend["latest"]
    cov_latest = latest["coverage_ratio_pct"]
    cov_latest_txt = "N/A (Liabilitas 0)" if cov_latest is None else f"{_format_decimal_id(cov_latest, 2)}%"
    risk_latest = str(latest["risk_level"])
    risk_cls = f"cw-macro-badge cw-macro-risk-{_macro_risk_slug(risk_latest)}"
    shown = trend["shown_count"]
    total = trend["total_available"]
    if type(days) is int and days > 0 and total > shown:
        scope_badge = f"{shown} hari terakhir dari {total} tersimpan · Read-Only"
    else:
        scope_badge = f"{shown} hari snapshot · Read-Only"

    supply_delta = trend["coin_supply_delta"]
    liab_delta = trend["liability_delta_rp"]
    liab_delta_txt = ("+" if liab_delta > 0 else ("-" if liab_delta < 0 else "")) + _shop_rp(abs(liab_delta))
    more_html = ""
    if total > shown:
        more_html = (
            '<details class="cw-macro-more">'
            f'<summary>Lihat seluruh riwayat tersimpan ({total} hari, maks. {work_economy_history.MAX_HISTORY_DAYS} hari)</summary>'
            f'{_render_macro_history_table(list(reversed(all_records)))}'
            '</details>'
        )

    return (
        '<section class="ci-card cw-macro-panel" id="cw-admin-economy-trend" '
        'aria-labelledby="cw-admin-economy-trend-title">'
        '<div class="cw-macro-head">'
        '<div>'
        '<h3 class="cw-macro-title" id="cw-admin-economy-trend-title">Tren Ekonomi Makro /work (Read-Only)</h3>'
        f'<p class="cw-macro-sub">Sumber: <code>work_economy_history.json</code> ({html.escape(trend["start_date"], quote=True)} s/d {html.escape(trend["end_date"], quote=True)})</p>'
        '</div>'
        f'<span class="cw-macro-badge">{html.escape(scope_badge, quote=True)}</span>'
        '</div>'
        '<div class="cw-macro-kpi-grid">'
        '<div class="cw-macro-kpi-card">'
        '<div class="cw-macro-kpi-label">Suplai Coin Terbaru</div>'
        f'<div class="cw-macro-kpi-val">{html.escape(_coin(latest["coin_supply"]), quote=True)}</div>'
        f'<div class="cw-macro-kpi-sub">Perubahan rentang: {html.escape(_signed_coin(supply_delta), quote=True)}</div>'
        '</div>'
        '<div class="cw-macro-kpi-card">'
        '<div class="cw-macro-kpi-label">Liabilitas Terbaru</div>'
        f'<div class="cw-macro-kpi-val">{html.escape(_shop_rp(latest["liability_rp"]), quote=True)}</div>'
        f'<div class="cw-macro-kpi-sub">Perubahan rentang: {html.escape(liab_delta_txt, quote=True)}</div>'
        '</div>'
        '<div class="cw-macro-kpi-card">'
        '<div class="cw-macro-kpi-label">Rasio Cakupan</div>'
        f'<div class="cw-macro-kpi-val">{html.escape(cov_latest_txt, quote=True)}</div>'
        f'<div class="cw-macro-kpi-sub">Kurs: {html.escape(_shop_rp(latest["idr_per_coin"]), quote=True)} / Coin</div>'
        '</div>'
        '<div class="cw-macro-kpi-card">'
        '<div class="cw-macro-kpi-label">Tingkat Risiko</div>'
        f'<div class="cw-macro-kpi-val"><span class="{risk_cls}">{html.escape(risk_latest, quote=True)}</span></div>'
        f'<div class="cw-macro-kpi-sub">Kas Bank: {html.escape(_shop_rp(latest["treasury_rp"]), quote=True)}</div>'
        '</div>'
        '</div>'
        f'{_render_admin_economy_trend_svg(window)}'
        f'{_render_macro_history_table(list(reversed(window)))}'
        f'{more_html}'
        '</section>'
    )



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


def _render_coin_issuance_html(issuance: dict) -> str:
    if not issuance:
        return ""
    sources = (
        ("missions", "Hadiah tugas dan misi"),
        ("starter", "Starter Coin dan migrasi"),
        ("worker_adjust", "Kredit manual pekerja"),
        ("pool_adjust", "Kredit manual kas bandar"),
        ("topup", "Top-up Shop"),
    )

    def row(label, amounts):
        values = ["Tidak tersedia"] * 2 if amounts is None else [_coin(amount) for amount in amounts]
        cells = "".join(f"<td>{html.escape(value, quote=True)}</td>" for value in values)
        return f'<tr><th scope="row">{html.escape(label, quote=True)}</th>{cells}</tr>'

    rows = "".join(row(label, issuance[key]) for key, label in sources)
    totals = [sum(period) for period in zip(*(pair for pair in issuance.values() if pair is not None))]
    return f"""
    <section class="ci-card" id="cw-coin-issuance" aria-labelledby="cw-coin-issuance-title">
        <h3 id="cw-coin-issuance-title">Sumber Emisi Coin Non-CB</h3>
        <p>Kredit bruto tercatat menurut tanggal server. Starter, kredit pekerja, dan Top-up
        mengikuti retensi audit Work. Starter lama tanpa catatan nominal berada di luar cakupan.</p>
        <table>
            <thead><tr><th scope="col">Sumber</th><th scope="col">Hari ini</th>
                <th scope="col">Kumulatif tercatat</th></tr></thead>
            <tbody>{rows}</tbody>
            <tfoot>{row("Total tercatat", totals)}</tfoot>
        </table>
    </section>
    """


def _render_admin_stats_html(data: dict, pool_snap: Optional[dict] = None, economy_history=_UNSET) -> str:
    stats = data["stats"]
    workers = data["workers"]
    balance = sum(worker["celeste_coin"] for worker in workers)
    today = sum(worker["earned_today_coin"] for worker in workers)
    if pool_snap is None:
        pool_snap = _get_admin_work_coin_pool_snapshot(data.get("settings"))
    if economy_history is _UNSET:
        economy_history = _load_work_economy_history_readonly()
    net_slot = int(stats["slot_net_house_coin"])
    if pool_snap and pool_snap.get("available"):
        pool_balance_txt = _coin(int(pool_snap["pool"]["balance_coin"]))
        if pool_snap.get("cb_available", True):
            cb_debt_coin = int(pool_snap.get("outstanding_principal_coin", 0)) + int(
                pool_snap.get("accrued_interest_due_coin", 0)
            )
            cb_debt_txt = _coin(cb_debt_coin)
        else:
            cb_debt_txt = "Tidak tersedia"
    else:
        pool_balance_txt = "Tidak tersedia"
        cb_debt_txt = "Tidak tersedia"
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
            <div class="cw-stat-sub">Hadiah Misi Hari Ini {_coin(today)}</div>
        </div>
        <div class="cw-stat-card cw-stat-card-violet">
            <div class="cw-stat-label">Kas Bandar (Likuid)</div>
            <div class="cw-stat-value">{html.escape(pool_balance_txt)}</div>
            <div class="cw-stat-sub">Utang CB: {html.escape(cb_debt_txt)} &bull; Laba/Rugi Slot: {html.escape(_signed_coin(net_slot))}</div>
        </div>
        <div class="cw-stat-card cw-stat-card-violet">
            <div class="cw-stat-label">Aktivitas Slot Global</div>
            <div class="cw-stat-value">{stats['total_slot_spins']} spin</div>
            <div class="cw-stat-sub">Jackpot {stats['total_slot_jackpots']} kali</div>
        </div>
    </div>
    {_render_coin_issuance_html(data.get("coin_issuance"))}
    {_render_admin_economy_trend_html(economy_history)}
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
    return (
        _render_event_banner_html(snap), _render_career_html(snap), _render_worker_stats_html(snap),
        _render_slot_note_html(snap, bet=bet, package_id=package_id),
        *_slot_controls(snap, bet, package_id),
        f'<div class="cw-ctrl-note">{_mission_status(snap, "tugas_cepat")}</div>',
        *(_render_quick_job_card_html(job) for job in snap["quick_jobs"]),
        _render_choice_mission(snap, "curate", "kurasi_prompt", curate["title"], curate["brief"]),
        account_choices_update([(option["label"], option["label"]) for option in curate["options"]]),
        _render_choice_mission(snap, "quiz", "kuis_kreatif", quiz["category"], quiz["question"]),
        account_choices_update([(option["label"], option["label"]) for option in quiz["options"]]),
        _render_batch_html(snap),
        _render_worker_quotas(snap) + _render_worker_performance_html(snap) + _render_worker_coin_flow_html(snap),
        _render_badges_html(snap),
        empty,
        rows,
    )


def _monitoring_values(data: Optional[dict], keyword: str = "", worker=None, adjust_worker=None) -> tuple:
    if data is None:
        return "", [], account_choices_update([]), [], "", "", account_choices_update([]), [], "", ""
    workers = data["workers"]
    audit = data["audit_log"]
    pool_snap = _get_admin_work_coin_pool_snapshot(data.get("settings"))
    return (
        _render_admin_stats_html(data, pool_snap=pool_snap),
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
        account_choices_update(data["worker_choices"], adjust_worker),
        [
            [
                _fmt_time(entry["time"]), entry["worker"], entry["admin_username"], _signed_coin(entry["net_coin"]),
                entry["reason"], _coin(entry["balance_after_coin"]),
            ]
            for entry in data["coin_adjustments"]
        ],
        _render_admin_work_coin_pool_card_html(pool_snap),
        _render_admin_work_coin_pool_audit_html(pool_snap),
    )


def _package_editor(settings: dict, package_id=None) -> tuple:
    pkg = _find_package(settings, package_id)
    return (pkg["count"], pkg["price_coin"], pkg["enabled"]) if pkg else (None, None, True)


def _transition_tuple(
    token="", header="", *, snap=None, admin_data=None, audit_kw="", bet=None, package_id=None,
    message="", inbox=None, inbox_error="", admin_inbox=None, admin_inbox_error="",
):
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
        "", "", "", "", None,
        gr.update(value=_render_worker_inbox(inbox, inbox_error) if snap is not None else "", visible=snap is not None),
        *_admin_inbox_values(admin_inbox, "global", None),
        _admin_status(False, admin_inbox_error) if admin_inbox_error else "",
        "global", "", "",
        "", "", "",
    )


def _build_locked_tuple(msg: str = "") -> tuple:
    return _transition_tuple(message=msg)


def _build_worker_tuple(token: str, bet=None, package_id=None) -> tuple:
    ok, err, snap = get_worker_snapshot(token)
    if not ok:
        return _build_locked_tuple(f"**Sesi berakhir:** {err}")
    header = f"**{snap['holder_name']}** &bull; Kartu simulasi `9999 •••• •••• {snap['card_last4']}`"
    _, inbox_error, inbox = get_worker_work_inbox(token)
    return _transition_tuple(
        token, header, snap=snap, bet=bet, package_id=package_id, inbox=inbox, inbox_error=inbox_error,
    )


def _build_admin_tuple(token: str, admin_ctx: dict, audit_kw: str = "") -> tuple:
    ok, err, data = get_admin_dashboard_data(token, audit_keyword=audit_kw)
    if not ok:
        return _build_locked_tuple(f"**Sesi admin berakhir:** {err}")
    header = f"**{admin_ctx.get('display_name') or admin_ctx['username']}** &bull; Admin Work Hub"
    _, inbox_error, inbox = get_admin_work_inbox(token)
    return _transition_tuple(
        token, header, admin_data=data, audit_kw=audit_kw, admin_inbox=inbox, admin_inbox_error=inbox_error,
    )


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
        return (*_slot_controls(snap, bet, package_id), _render_slot_note_html(snap, bet=bet, package_id=package_id))
    return (
        account_choices_update([]), account_choices_update([]),
        gr.update(interactive=False), gr.update(interactive=False), "",
    )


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


def _require_admin(token: str, *, read_only: bool = False) -> None:
    if read_only:
        try:
            work_service._require_work_admin_unlocked(token, {}, read_only=True)
            return
        except WorkServiceError:
            raise gr.Error("Akses Admin Work Hub diperlukan.") from None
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


def _monitoring_result(token: str, keyword: str, worker, message: str, ok: bool = True, *, adjust_worker=None):
    loaded, err, data = get_admin_dashboard_data(token, audit_keyword=keyword)
    if not loaded:
        return (*(gr.update() for _ in monitoring_outputs), _admin_status(False, err))
    return (*_monitoring_values(data, keyword, worker, adjust_worker), _admin_status(ok, message))


def handle_admin_refresh_monitoring(token: str, audit_kw: str, worker=None, adjust_worker=None):
    _require_admin(token, read_only=True)
    return _monitoring_result(
        token, audit_kw, worker, "Data monitoring dan audit diperbarui.", adjust_worker=adjust_worker,
    )


def handle_admin_audit_filter(token: str, audit_kw: str):
    _require_admin(token, read_only=True)
    ok, _, audit = get_admin_audit_log_readonly(token, audit_keyword=audit_kw)
    if not ok:
        return gr.update(), gr.update()
    empty = "" if audit else render_empty_state_html(
        "Tidak ada aktivitas yang cocok" if str(audit_kw or "").strip() else "Belum ada aktivitas tercatat",
        "Ubah kata kunci pencarian atau perbarui monitoring.",
    )
    return _format_activity_rows(audit, audit=True), empty


def handle_admin_preview_coin_adjustment(token: str, target_user, action, amount, reason):
    _require_admin(token)
    error = ""
    note = reason.strip() if isinstance(reason, str) else ""
    if not isinstance(target_user, str) or not target_user.strip() or action not in ("Tambah", "Kurang"):
        error = "Pilih pekerja dan aksi yang valid."
    elif not note:
        error = "Alasan penyesuaian wajib diisi."
    else:
        try:
            amount = work_service.parse_admin_coin_adjust_amount(amount)
        except WorkServiceError as exc:
            error = str(exc)
    if error:
        return "", None, _admin_status(False, error)

    _, message, preview = preview_admin_coin_adjustment(token, action, target_user, amount)
    pending = (token, target_user, action, amount, note)
    return _render_coin_confirmation(preview, message), pending, ""


def handle_admin_cancel_coin_adjustment(token: str):
    _require_admin(token)
    return "", None


def handle_admin_adjust_coin(token: str, pending, audit_kw, worker):
    _require_admin(token)
    unchanged = (gr.skip(),) * len(monitoring_outputs)
    if not pending or pending[0] != token:
        message = "Buka kembali konfirmasi penyesuaian saldo."
        return (*unchanged, _admin_status(False, message), gr.skip(), gr.skip(), "", None)

    _, target_user, action, amount, reason = pending
    ok, message, balances = admin_adjust_coin_balance(token, target_user, action, amount, reason)
    if not ok:
        return (*unchanged, _admin_status(False, message), gr.skip(), gr.skip(), "", None)

    before = _coin(balances["balance_before_coin"])
    after = _coin(balances["balance_after_coin"])
    loaded, _, data = get_admin_dashboard_data(token, audit_keyword=audit_kw)
    updates = _monitoring_values(data, audit_kw, worker, target_user) if loaded else unchanged
    status = _admin_status(True, f"{message} Saldo sebelum {before}, saldo sesudah {after}.")
    return (*updates, status, "", "", "", None)


def _new_pool_adjust_intent_token() -> str:
    return f"WADM-POOL-{uuid.uuid4().hex}"


def _resolve_pool_adjust_intent_token(intent_token: Optional[str]) -> str:
    if isinstance(intent_token, str):
        cleaned = intent_token.strip()
        if (
            cleaned
            and len(cleaned) <= work_coin_pool.MAX_IDEMPOTENCY_KEY_LENGTH
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned)
        ):
            return cleaned
    return _new_pool_adjust_intent_token()


def handle_admin_adjust_work_coin_pool(token: str, action, amount, reason, intent_token: Optional[str] = None):
    _require_admin(token)
    idem_key = _resolve_pool_adjust_intent_token(intent_token)
    if action not in ("Tambah", "Kurang"):
        return gr.skip(), gr.skip(), _admin_status(False, "Pilih aksi Tambah atau Kurang yang valid."), gr.skip(), gr.skip(), gr.skip(), idem_key

    if isinstance(amount, (bool, float)):
        return (
            gr.skip(), gr.skip(),
            _admin_status(False, "Nominal Coin harus berupa bilangan bulat positif."),
            gr.skip(), gr.skip(), gr.skip(), idem_key,
        )
    try:
        parsed_amount = parse_whole_number(amount)
        if isinstance(parsed_amount, bool) or type(parsed_amount) is not int or parsed_amount < 1:
            raise ValueError
    except ValueError:
        return (
            gr.skip(), gr.skip(),
            _admin_status(False, "Nominal Coin harus berupa bilangan bulat positif."),
            gr.skip(), gr.skip(), gr.skip(), idem_key,
        )

    if not isinstance(reason, str):
        return gr.skip(), gr.skip(), _admin_status(False, "Alasan penyesuaian wajib diisi (minimal 3 karakter)."), gr.skip(), gr.skip(), gr.skip(), idem_key
    clean_reason = re.sub(r"\s+", " ", reason).strip()
    non_space_len = len(re.sub(r"\s+", "", clean_reason))
    if non_space_len < work_coin_pool.MIN_REASON_NON_SPACE_CHARS:
        return (
            gr.skip(), gr.skip(),
            _admin_status(False, f"Alasan penyesuaian wajib minimal {work_coin_pool.MIN_REASON_NON_SPACE_CHARS} karakter non-spasi."),
            gr.skip(), gr.skip(), gr.skip(), idem_key,
        )
    if len(clean_reason) > work_coin_pool.MAX_REASON_LENGTH:
        return (
            gr.skip(), gr.skip(),
            _admin_status(False, f"Alasan penyesuaian maksimal {work_coin_pool.MAX_REASON_LENGTH} karakter."),
            gr.skip(), gr.skip(), gr.skip(), idem_key,
        )

    delta_coin = parsed_amount if action == "Tambah" else -parsed_amount
    try:
        res = work_coin_pool.admin_adjust_work_coin_pool(
            token,
            delta_coin,
            clean_reason,
            idem_key,
            data_folder=_work_data_dir(),
        )
    except work_coin_pool.WorkCoinPoolAuthorizationError:
        raise gr.Error("Akses Admin Work Hub diperlukan.") from None
    except (
        work_coin_pool.WorkCoinPoolError,
        work_coin_pool.WorkCoinPoolStorageError,
        work_coin_pool.WorkCoinPoolInvariantError,
    ) as exc:
        pool_snap = _get_admin_work_coin_pool_snapshot()
        try:
            ok_dash, _, dash_data = get_admin_dashboard_data(token)
            stats_html = (
                _render_admin_stats_html(dash_data, pool_snap=pool_snap)
                if ok_dash and dash_data is not None
                else gr.skip()
            )
        except Exception:
            stats_html = gr.skip()
        return (
            _render_admin_work_coin_pool_card_html(pool_snap),
            _render_admin_work_coin_pool_audit_html(pool_snap),
            _admin_status(False, str(exc)),
            gr.skip(),
            gr.skip(),
            stats_html,
            idem_key,
        )

    pool_snap = _get_admin_work_coin_pool_snapshot()
    try:
        ok_dash, _, dash_data = get_admin_dashboard_data(token)
        stats_html = (
            _render_admin_stats_html(dash_data, pool_snap=pool_snap)
            if ok_dash and dash_data is not None
            else gr.skip()
        )
    except Exception:
        stats_html = gr.skip()
    before = _coin(res["balance_before_coin"])
    after = _coin(res["balance_after_coin"])
    if res.get("idempotent_replay"):
        msg = (
            f"Penyesuaian Kas Pool sudah tercatat sebelumnya ({_signed_coin(delta_coin)}, replay idempoten). "
            f"Saldo sebelum {before}, saldo sesudah {after}."
        )
    else:
        msg = f"Kas Pool berhasil disesuaikan ({_signed_coin(delta_coin)}). Saldo sebelum {before}, saldo sesudah {after}."
    status = _admin_status(True, msg)
    return (
        _render_admin_work_coin_pool_card_html(pool_snap),
        _render_admin_work_coin_pool_audit_html(pool_snap),
        status,
        "",
        "",
        stats_html,
        _new_pool_adjust_intent_token(),
    )


def handle_admin_suspend(token: str, target_user: str, reason: str, audit_kw: str):
    _require_admin(token)
    ok, msg = set_worker_suspension(token, target_user, suspended=True, reason=reason)
    return _monitoring_result(token, audit_kw, target_user, msg, ok=ok)



def _shop_rp(amount: int) -> str:
    return f"Rp {amount:,}".replace(",", ".")


_COIN_RISK_STYLES = {
    "KRITIS": ("critical", "Penambahan ini akan menaikkan suplai secara tajam."),
    "TINGGI": ("high", "Penambahan ini berpotensi mengurangi nilai psikologis Coin."),
    "MODERAT": ("moderate", "Penambahan ini mulai berdampak pada suplai beredar."),
    "RENDAH": ("low", "Penambahan ini berdampak kecil pada suplai beredar."),
    "NETRAL": ("neutral", "Pengurangan ini akan menurunkan suplai beredar."),
}


def _render_coin_confirmation(preview, message: str) -> str:
    def percent(value, signed=False):
        return format(value, "+.2f" if signed else ".2f").replace(".", ",") + "%"

    if preview is None:
        tone, badge = "neutral", "PROYEKSI BELUM TERSEDIA"
        metrics = ""
        warning = message
        fee = 10
    else:
        level = preview["risk_level"]
        tone, warning = _COIN_RISK_STYLES[level]
        pct = preview["pct_change"]
        change = percent(pct, signed=True) if pct is not None else "suplai awal 0 Coin"
        badge = f"{level} · {change}"
        supply = f"{_coin(preview['total_supply_before']).removesuffix(' Coin')} → {_coin(preview['total_supply_after'])}"
        book_delta = preview["book_value_delta_rp"]
        book = ("+" if book_delta >= 0 else "-") + _shop_rp(abs(book_delta))
        share = f"{percent(preview['target_share_before_pct'])} → {percent(preview['target_share_after_pct'])}"
        metrics = '<dl class="cw-coin-metrics">' + "".join(
            f"<div><dt>{label}</dt><dd>{value}</dd></div>"
            for label, value in (("Suplai Beredar", supply), ("Nilai Buku", book), ("Porsi Target", share))
        ) + "</dl>"
        fee = preview["cashout_fee_pct"]

    return f"""
        <dialog class="cw-coin-dialog" aria-labelledby="cw-coin-dialog-title">
            <div class="cw-coin-panel">
                <h3 id="cw-coin-dialog-title" class="cw-coin-inline">{_coin_icon(30)}Konfirmasi Penyesuaian Saldo</h3>
                <p class="cw-coin-risk {tone}">{badge}</p>
                {metrics}
                <p>{html.escape(warning)}</p>
                <p class="cw-coin-advisory">Advisory saja — tidak membatasi eksekusi admin.
                    Nilai tukar riil mengikuti kebijakan Shop &amp; potongan {fee}% (masuk Kas Bank).</p>
                <div class="cw-coin-dialog-actions">
                    <button type="button" data-coin-event="click" autofocus>Batal</button>
                    <button type="button" data-coin-event="submit">Tetap Kirim Coin</button>
                </div>
            </div>
        </dialog>
    """


_COIN_DIALOG_CSS = """
.cw-coin-dialog {
    position: fixed;
    inset: 0;
    box-sizing: border-box;
    margin: 0;
    width: 100%;
    height: 100%;
    max-width: none;
    max-height: none;
    padding: 1rem;
    border: 0;
    background: transparent;
    z-index: 1000;
}
.cw-coin-dialog[open] { display: flex; align-items: center; justify-content: center; }
.cw-coin-panel {
    box-sizing: border-box;
    width: min(44rem, 100%);
    max-height: 100%;
    overflow: auto;
    padding: clamp(1.25rem, 4vw, 2rem);
    border: 1px solid var(--ci-border-strong, var(--border-color-primary));
    border-radius: 1rem;
    background: var(--ci-surface, var(--background-fill-primary));
    color: var(--ci-text, var(--body-text-color));
    box-shadow: var(--ci-shadow-pop, 0 1rem 3rem rgba(15, 23, 42, 0.32));
}
.cw-coin-dialog::backdrop { position: fixed; inset: 0; background: rgba(15, 23, 42, 0.56); }
.cw-coin-dialog:is(html[data-ci-theme="dark"] *)::backdrop { background: rgba(2, 6, 23, 0.72); }
.cw-coin-panel h3 { margin: 0 0 .75rem; font-size: 1.45rem; line-height: 1.25; color: var(--ci-text-heading, var(--body-text-color)); }
.cw-coin-panel p { margin: .75rem 0; }
.cw-coin-risk {
    display: inline-block;
    border: 1px solid;
    border-radius: 999px;
    padding: .4rem .85rem;
    font-size: 1rem;
    font-weight: 800;
    font-variant-numeric: tabular-nums;
}
.cw-coin-risk.critical {
    background: var(--ci-danger-bg, #fee2e2);
    color: var(--ci-danger-text, #991b1b);
    border-color: var(--ci-danger-border, #fca5a5);
}
.cw-coin-risk.high { background: #ffedd5; color: #9a3412; border-color: #fdba74; }
.cw-coin-risk.moderate {
    background: var(--ci-warn-bg, #fef3c7);
    color: var(--ci-warn-text, #78350f);
    border-color: var(--ci-warn-border, #fcd34d);
}
.cw-coin-risk.low {
    background: var(--ci-success-bg, #dcfce7);
    color: var(--ci-success-text, #166534);
    border-color: var(--ci-success-border, #86efac);
}
.cw-coin-risk.neutral {
    background: var(--ci-surface-muted, #e2e8f0);
    color: var(--ci-text-secondary, #334155);
    border-color: var(--ci-border-strong, #cbd5e1);
}
.cw-coin-risk.high:is(html[data-ci-theme="dark"] *) {
    background: rgba(124, 45, 18, .4); color: #fdba74; border-color: #c2410c;
}
.cw-coin-metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: .7rem; margin: .9rem 0; }
.cw-coin-metrics div {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: .65rem;
    padding: .85rem;
}
.cw-coin-metrics dt, .cw-coin-advisory { color: var(--ci-text-muted, var(--body-text-color-subdued)); font-size: .82rem; }
.cw-coin-metrics dd {
    margin: .3rem 0 0;
    font-size: 1.1rem;
    font-weight: 700;
    color: var(--ci-text-heading, var(--body-text-color));
    font-variant-numeric: tabular-nums;
    overflow-wrap: anywhere;
}
@media (max-width: 900px) {
    .cw-coin-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
    .cw-coin-metrics { grid-template-columns: 1fr; }
}
@media (max-width: 34rem) {
    .cw-coin-metrics { grid-template-columns: 1fr; }
}
.cw-coin-dialog-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: .5rem; margin-top: 1rem; }
.cw-coin-dialog-actions button {
    padding: .55rem 1rem;
    border: 1px solid var(--ci-btn-sec-border, var(--border-color-primary));
    border-radius: .6rem;
    background: var(--ci-btn-sec-bg, var(--button-secondary-background-fill));
    color: var(--ci-btn-sec-text, var(--button-secondary-text-color));
    font-weight: 700;
    cursor: pointer;
}
.cw-coin-dialog-actions button:hover:not(:disabled) {
    background: var(--ci-btn-sec-hover, var(--background-fill-secondary));
}
.cw-coin-dialog-actions button[data-coin-event="submit"] {
    background: var(--ci-accent, var(--button-primary-background-fill));
    border-color: var(--ci-accent, transparent);
    color: #ffffff;
}
.cw-coin-dialog-actions button[data-coin-event="submit"]:hover:not(:disabled) {
    background: var(--ci-accent-hover, var(--button-primary-background-fill-hover));
    border-color: var(--ci-accent-hover, transparent);
}
.cw-coin-dialog-actions button:disabled { opacity: .6; cursor: wait; }
"""

_COIN_DIALOG_JS = """
let activeDialog;
function showConfirmation() {
    const dialog = element.querySelector("dialog");
    if (!dialog) {
        if (activeDialog) document.querySelector("#cw-coin-submit button, button#cw-coin-submit")?.focus();
        activeDialog = undefined;
        return;
    }
    if (dialog === activeDialog) return;
    activeDialog = dialog;
    const buttons = [...dialog.querySelectorAll("button")];
    const choose = (event) => {
        if (buttons[0].disabled) return;
        buttons.forEach((button) => { button.disabled = true; });
        trigger(event);
    };
    buttons.forEach((button) => button.addEventListener("click", () => choose(button.dataset.coinEvent)));
    dialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        choose("click");
    });
    dialog.showModal();
}
watch("value", () => requestAnimationFrame(showConfirmation));
showConfirmation();
"""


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
    spread_note = (
        f"  \n**Spread Top-up** {snapshot['topup_spread_pct']}% (masuk Kas Bank)"
        if snapshot.get("topup_spread_pct")
        else ""
    )
    rates = (
        f"**Kurs** 1 Coin = {_shop_rp(snapshot['idr_per_coin'])}{spread_note}  \n"
        f"**Cashout** Minimum {_coin(snapshot['min_cashout_coin'])}, potongan {snapshot['cashout_fee_pct']}% (masuk Kas Bank)"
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
        spread = f"**Spread ({terms['fee_pct']}%)** {_shop_rp(terms['fee_rp'])} (masuk Kas Bank)  \n" if terms["fee_pct"] else ""
        summary = (
            f"**Debit Bank** {_shop_rp(terms['net_rp'])} (masuk Kas Bank)  \n"
            f"{spread}"
            f"**Coin diterima** {_coin(terms['coin'])}"
        )
    else:
        summary = (
            f"**Coin dicairkan** {_coin(terms['coin'])}  \n"
            f"**Kotor** {_shop_rp(terms['gross_rp'])}  \n"
            f"**Potongan ({terms['fee_pct']}%)** {_shop_rp(terms['fee_rp'])} (masuk Kas Bank)  \n"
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


_INBOX_CATEGORIES = {"system": "Sistem", "coin_adjust": "Penyesuaian Coin", "announcement": "Pengumuman"}
_INBOX_MONTHS = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")


def _fmt_inbox_time(iso_str: str) -> str:
    try:
        timestamp = datetime.fromisoformat(iso_str)
    except ValueError:
        return iso_str or "-"
    return f"{timestamp:%d} {_INBOX_MONTHS[timestamp.month - 1]} {timestamp:%H:%M}"


_INBOX_CSS = """
.cw-inbox-button, .cw-inbox-drawer button {
    border: 1px solid var(--ci-btn-sec-border, var(--border-color-primary));
    border-radius: .6rem;
    background: var(--ci-btn-sec-bg, var(--button-secondary-background-fill));
    color: var(--ci-btn-sec-text, var(--button-secondary-text-color));
    padding: .35rem .65rem;
    cursor: pointer;
}
.cw-inbox-button:hover:not(:disabled), .cw-inbox-drawer button:hover:not(:disabled) {
    background: var(--ci-btn-sec-hover, var(--background-fill-secondary));
}
.cw-inbox-button { position: relative; font-size: 1.3rem; min-width: 2.75rem; min-height: 2.75rem; }
.cw-inbox-badge {
    position: absolute;
    top: -.35rem;
    right: -.35rem;
    min-width: 1.25rem;
    padding: .1rem .25rem;
    border-radius: 999px;
    background: #dc2626;
    color: #ffffff;
    border: 2px solid var(--ci-surface, var(--background-fill-primary));
    font-size: .72rem;
    font-weight: 700;
    line-height: 1.2;
}
.cw-inbox-drawer {
    position: fixed;
    inset: 0 0 0 auto;
    margin: 0;
    box-sizing: border-box;
    width: min(29rem, 100%);
    height: 100%;
    max-width: 100%;
    max-height: 100%;
    padding: 0;
    overflow: hidden;
    border: 1px solid var(--ci-border-strong, var(--border-color-primary));
    border-radius: .85rem 0 0 .85rem;
    background: var(--ci-surface, var(--background-fill-primary));
    color: var(--ci-text, var(--body-text-color));
    box-shadow: var(--ci-shadow-pop, 0 1rem 3rem rgba(15, 23, 42, 0.32));
}
.cw-inbox-drawer[open] { display: flex; flex-direction: column; }
.cw-inbox-drawer::backdrop { background: rgba(15, 23, 42, 0.45); }
.cw-inbox-drawer:is(html[data-ci-theme="dark"] *)::backdrop { background: rgba(2, 6, 23, 0.68); }
.cw-inbox-header { flex: none; padding: 1rem; border-bottom: 1px solid var(--ci-border, var(--border-color-primary)); }
.cw-inbox-heading, .cw-inbox-actions { display: flex; flex-wrap: wrap; align-items: center; gap: .65rem; }
.cw-inbox-heading { justify-content: space-between; }
.cw-inbox-heading h2 { margin: 0; color: var(--ci-text-heading, var(--body-text-color)); }
.cw-inbox-actions { margin-top: .65rem; }
.cw-inbox-actions p { margin: 0 auto 0 0; color: var(--ci-text-secondary, var(--body-text-color)); }
.cw-inbox-drawer button:disabled { opacity: .55; cursor: default; }
.cw-inbox-list { min-height: 0; overflow-y: auto; overscroll-behavior: contain; padding: 1rem; }
.cw-inbox-card {
    margin-bottom: .65rem;
    padding: .85rem;
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: .65rem;
    background: var(--ci-surface, var(--background-fill-primary));
    color: var(--ci-text, var(--body-text-color));
    overflow-wrap: anywhere;
}
.cw-inbox-card.unread {
    border-inline-start: .22rem solid var(--ci-accent);
    background: var(--ci-accent-soft, var(--background-fill-secondary));
}
.cw-inbox-card-heading { display: flex; flex-wrap: wrap; align-items: baseline; gap: .25rem .65rem; }
.cw-inbox-card-heading h3 { margin: 0; font-size: 1rem; line-height: 1.35; color: var(--ci-text-heading, var(--body-text-color)); }
.cw-inbox-card:not(.unread) h3 { color: var(--ci-text-muted, var(--body-text-color-subdued)); }
.cw-inbox-meta { margin: .25rem 0 0; font-size: .8rem; color: var(--ci-text-muted, var(--body-text-color-subdued)); }
.cw-inbox-unread {
    display: inline-flex;
    align-items: center;
    gap: .3rem;
    color: var(--ci-accent-text);
    font-size: .75rem;
}
.cw-inbox-dot {
    width: .45rem;
    height: .45rem;
    border-radius: 50%;
    background: var(--ci-accent);
}
.cw-inbox-body { margin: .6rem 0 0; line-height: 1.55; white-space: pre-wrap; }
.cw-inbox-card-actions { display: flex; flex-wrap: wrap; gap: .4rem; margin-top: .65rem; }
.cw-inbox-card-actions button { font-size: .82rem; }
"""

_INBOX_JS = """
let isOpen = false;
let scrollTop = 0;

function syncDrawer() {
    const drawer = element.querySelector("dialog");
    if (!drawer) {
        isOpen = false;
        scrollTop = 0;
        return;
    }
    if (isOpen && !drawer.open) {
        drawer.showModal();
        drawer.querySelector(".cw-inbox-list").scrollTop = scrollTop;
    }
    element.querySelector(".cw-inbox-button").setAttribute("aria-expanded", String(isOpen));
}

function closeDrawer() {
    isOpen = false;
    element.querySelector("dialog").close();
    syncDrawer();
    element.querySelector(".cw-inbox-button").focus();
}

element.addEventListener("click", (event) => {
    const button = event.target.closest("[data-inbox-action]");
    if (!button) return;
    const action = button.dataset.inboxAction;
    if (action === "close") {
        closeDrawer();
        return;
    }
    if (action === "open") {
        scrollTop = 0;
        isOpen = true;
        syncDrawer();
    } else {
        scrollTop = element.querySelector(".cw-inbox-list").scrollTop;
    }
    trigger("click", {action, message_id: button.dataset.messageId});
});

element.addEventListener("cancel", (event) => {
    event.preventDefault();
    closeDrawer();
}, true);

watch("value", () => requestAnimationFrame(syncDrawer));
"""


def _render_worker_inbox(data=None, error=""):
    unread = data["unread_count"] if data else 0
    badge = f'<span class="cw-inbox-badge" aria-hidden="true">{unread}</span>' if unread else ""
    cards = []
    for message in data["messages"] if data else []:
        unread_class = ""
        status = ""
        actions = []
        message_id = html.escape(message["id"])
        if message["unread"]:
            unread_class = " unread"
            status = (
                '<span class="cw-inbox-unread"><span class="cw-inbox-dot" aria-hidden="true"></span>'
                '<strong>Belum Dibaca</strong></span>'
            )
            actions.append(
                f'<button type="button" data-inbox-action="mark-one" data-message-id="{message_id}">'
                'Tandai dibaca</button>'
            )
        if message["target_type"] == "private":
            actions.append(
                f'<button type="button" data-inbox-action="delete" data-message-id="{message_id}">'
                'Hapus</button>'
            )
        card_actions = f'<div class="cw-inbox-card-actions">{"".join(actions)}</div>' if actions else ""
        title = html.escape(message["title"])
        sender = html.escape(message["sender_admin"])
        category = html.escape(_INBOX_CATEGORIES[message["category"]])
        time = html.escape(_fmt_inbox_time(message["created_at"]))
        sender_meta = f" · {sender}" if sender else ""
        body = html.escape(message["body"])
        is_coin_notice = message["category"] == "coin_adjust" and message["target_type"] == "private"
        coin_icon = _coin_icon(18) if is_coin_notice else ""
        heading = f'<h3 class="cw-coin-inline">{coin_icon}{title}</h3>' if coin_icon else f'<h3>{title}</h3>'
        cards.append(
            f'<article class="cw-inbox-card{unread_class}">'
            f'<div class="cw-inbox-card-heading">{heading}{status}</div>'
            f'<p class="cw-inbox-meta">{category} · <span title="UTC">{time}</span>{sender_meta}</p>'
            f'<p class="cw-inbox-body">{body}</p>{card_actions}</article>'
        )
    content = "".join(cards)
    if not content and not error:
        content = "<p>Belum ada pesan Inbox.</p>"
    disabled = "" if unread else " disabled"
    return f"""
        <div class="cw-coin-inline">
            {_coin_icon(22)}
            <button type="button" class="cw-inbox-button" data-inbox-action="open" title="Inbox"
                aria-label="Inbox, {unread} pesan belum dibaca" aria-haspopup="dialog"
                aria-controls="cw-inbox-drawer" aria-expanded="false">
            <span aria-hidden="true">&#9993;</span>{badge}
        </button>
        </div>
        <dialog class="cw-inbox-drawer" id="cw-inbox-drawer" aria-labelledby="cw-inbox-title">
            <header class="cw-inbox-header">
                <div class="cw-inbox-heading">
                    <h2 id="cw-inbox-title">Inbox</h2>
                    <button type="button" data-inbox-action="close" aria-label="Tutup Inbox" autofocus>&times;</button>
                </div>
                <div class="cw-inbox-actions">
                    <p>{unread} pesan belum dibaca</p>
                    <button type="button" data-inbox-action="refresh" aria-label="Perbarui Inbox"
                            title="Perbarui Inbox"><span aria-hidden="true">&#8635;</span></button>
                    <button type="button" data-inbox-action="mark-all"{disabled}>Tandai semua dibaca</button>
                </div>
            </header>
            <div class="cw-inbox-list">{render_status_html("danger", error)}{content}</div>
        </dialog>
    """


def handle_inbox_action(token: str, event: gr.EventData):
    action = getattr(event, "action", None)
    if action in ("open", "refresh"):
        _, error, data = get_worker_work_inbox(token)
        return _render_worker_inbox(data, error)
    message_id = getattr(event, "message_id", None)
    if action == "delete":
        ok, error, data = delete_work_inbox_message(token, message_id)
    elif action in ("mark-one", "mark-all"):
        ok, error, data = mark_work_inbox_read(token, message_id, all_messages=action == "mark-all")
    else:
        return gr.skip()
    if not ok:
        _, _, data = get_worker_work_inbox(token)
    return _render_worker_inbox(data, error)


def _admin_inbox_values(data, target_type, worker):
    choices = data["worker_choices"] if data else []
    private = target_type == "private"
    rows = [
        [
            _fmt_time(message["created_at"]), message["target_username"] or "Global",
            _INBOX_CATEGORIES[message["category"]], message["sender_admin"], message["title"], message["body"],
        ]
        for message in (data["messages"] if data else [])
    ]
    return {**account_choices_update(choices, worker if private else None), "interactive": private}, rows


def handle_admin_inbox_refresh(token: str, target_type, worker):
    _require_admin(token)
    ok, message, data = get_admin_work_inbox(token)
    return (*_admin_inbox_values(data, target_type, worker), "" if ok else _admin_status(False, message))


def handle_admin_send_inbox(token: str, target_type, worker, title, body):
    _require_admin(token)
    ok, message = admin_send_work_inbox(token, target_type, worker, title, body)
    if not ok:
        return gr.skip(), gr.skip(), _admin_status(False, message), gr.skip(), gr.skip()
    _, _, data = get_admin_work_inbox(token)
    updates = _admin_inbox_values(data, target_type, worker) if data else (gr.skip(), gr.skip())
    return (*updates, _admin_status(True, message), "", "")


def handle_admin_unsuspend(token: str, target_user: str, audit_kw: str):
    _require_admin(token)
    ok, msg = set_worker_suspension(token, target_user, suspended=False)
    return _monitoring_result(token, audit_kw, target_user, msg, ok=ok)


# ═══════════════════════════════════════════════════════════════
# HELPERS & HANDLERS SIMULASI & TARGET (TAHAP 2W-B, 100% READ-ONLY)
# ═══════════════════════════════════════════════════════════════

_logger = logging.getLogger(__name__)

_SIM_MAX_GOAL_AMOUNT = 100_000_000
_SIM_MAX_OFFICE_SHIFTS = 30
_SIM_OFFICE_ACCURACY_CHOICES = [
    ("0 / 3 Benar (0%)", 0),
    ("1 / 3 Benar (33%)", 1),
    ("2 / 3 Benar (67%)", 2),
    ("3 / 3 Benar (100%)", 3),
]


def _format_int_id(value: int) -> str:
    return f"{int(value):,}".replace(",", ".")


def _format_decimal_id(value: float, digits: int = 2) -> str:
    formatted = f"{float(value):,.{digits}f}"
    if "." in formatted:
        whole, frac = formatted.split(".", 1)
        frac = frac.rstrip("0")
        whole_id = whole.replace(",", ".")
        return f"{whole_id},{frac}" if frac else whole_id
    return formatted.replace(",", ".")


_SIM_GOAL_RANK_CHOICES = [
    (f"Level {lvl} — {title} ({_format_int_id(min_xp)} XP)", lvl)
    for lvl, title, min_xp, _ in work_service.CAREER_RANKS
    if lvl >= 2
]

_SIM_DEFAULT_MISSION_XP = {
    "tugas_cepat": max(work_service.QUICK_JOB_XP.values()),
    "kurasi_prompt": int(work_service.DEFAULT_WORK_SETTINGS["curate_xp"]),
    "kuis_kreatif": int(work_service.DEFAULT_WORK_SETTINGS["quiz_xp"]),
    "verifikasi_batch": int(work_service.DEFAULT_WORK_SETTINGS["batch_xp"]),
}


def _coerce_ui_whole_int_for_shop(raw):
    """Ubah float bulat terbatas dari gr.Number menjadi int; nilai lain diteruskan apa adanya."""
    if type(raw) is float and math.isfinite(raw) and raw.is_integer():
        return int(raw)
    return raw


def _parse_sim_whole_int(
    raw,
    *,
    field_label: str,
    allow_empty_as_zero: bool = False,
    allow_empty_as_none: bool = False,
    min_value: int = 0,
    max_value: int = _SIM_MAX_GOAL_AMOUNT,
) -> tuple[bool, str, Optional[int]]:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        if allow_empty_as_none:
            return True, "", None
        if allow_empty_as_zero:
            return True, "", 0
        return False, f"{field_label} wajib diisi.", None
    if isinstance(raw, bool):
        return False, f"{field_label} harus berupa angka bulat yang valid.", None
    if isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            return False, f"{field_label} harus berupa angka bulat terbatas.", None
        candidate = int(raw)
    elif isinstance(raw, int):
        candidate = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if len(text) > 64:
            return False, f"{field_label} terlalu panjang atau tidak valid.", None
        if not text.isascii():
            return False, f"{field_label} hanya boleh berisi digit angka bulat.", None
        digits = text[1:] if text.startswith("-") else text
        if not digits or not digits.isdecimal():
            return False, f"{field_label} harus berupa bilangan bulat tanpa desimal/simbol.", None
        candidate = text
    else:
        return False, f"{field_label} harus berupa angka bulat yang valid.", None

    try:
        value = parse_whole_number(candidate)
    except ValueError:
        return False, f"{field_label} harus berupa bilangan bulat yang valid.", None

    if value < 0:
        return False, f"{field_label} tidak boleh bernilai negatif.", None
    if value < min_value:
        return False, f"{field_label} harus minimal {_format_int_id(min_value)}.", None
    if value > max_value:
        return False, f"{field_label} terlalu besar (maksimal {_format_int_id(max_value)}).", None
    return True, "", value


def _load_active_work_economy_readonly() -> dict:
    """Baca kebijakan aktif ekonomi Work/Shop (cached, tanpa lock/write)."""
    return work_service.get_active_work_economy_config()


def _load_office_config_readonly() -> dict:
    """Baca konfigurasi /work/office secara murni read-only tanpa membuat file/lock."""
    if work_office_service.WORK_OFFICE_PATH != work_office_service._DEFAULT_WORK_OFFICE_PATH:
        return work_office_service.get_office_config_readonly()
    return work_office_service.get_office_config_readonly(data_folder=_work_data_dir())


def _office_tier_choices(cfg: Optional[dict] = None) -> list:
    tiers = (cfg or work_office_service.DEFAULT_OFFICE_CONFIG).get("tiers", {})
    return [
        (
            f"{tcfg['label']} ({_shop_rp(tcfg['min_salary_rp'])} – {_shop_rp(tcfg['max_salary_rp'])})",
            tid,
        )
        for tid, tcfg in tiers.items()
    ]


def _office_salary_field_props(cfg: Optional[dict], tier_id: Optional[str]) -> tuple[str, str]:
    tiers = (cfg or work_office_service.DEFAULT_OFFICE_CONFIG).get("tiers", {})
    tier_cfg = tiers.get(tier_id) if isinstance(tier_id, str) else None
    if not isinstance(tier_cfg, dict) and tiers:
        tier_cfg = next(iter(tiers.values()))
    if not isinstance(tier_cfg, dict):
        return "Gaji Harian (Rp, opsional)", "Kosongkan untuk nilai bawaan tier"
    min_s = int(tier_cfg["min_salary_rp"])
    max_s = int(tier_cfg["max_salary_rp"])
    def_s = int(tier_cfg.get("daily_salary_rp", min_s))
    label = f"Gaji Harian (Rp, opsional • rentang {_shop_rp(min_s)} – {_shop_rp(max_s)})"
    placeholder = f"Kosongkan = default {_shop_rp(def_s)}"
    return label, placeholder


_WORK_SIM_CSS = """
.cw-sim-panel, .cw-sim-num, .cw-sim-kpi-val, .cw-sim-row-val, .cw-sim-table td {
    font-variant-numeric: tabular-nums;
}
.cw-sim-panel {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-md, 10px);
    padding: 14px 16px;
    color: var(--ci-text, var(--body-text-color));
    display: flex;
    flex-direction: column;
    gap: 12px;
}
.cw-sim-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
}
.cw-sim-title {
    font-size: 0.96rem;
    font-weight: 800;
    color: var(--ci-text-heading, var(--body-text-color));
}
.cw-sim-badge {
    display: inline-flex;
    align-items: center;
    padding: 2px 10px;
    border-radius: 999px;
    font-size: 0.74rem;
    font-weight: 700;
    background: var(--ci-accent-soft, var(--background-fill-secondary));
    color: var(--ci-accent-text, var(--body-text-color));
    border: 1px solid var(--ci-accent-border, var(--border-color-primary));
}
.cw-sim-badge-ok {
    background: var(--ci-success-bg, var(--background-fill-secondary));
    color: var(--ci-success-text, var(--body-text-color));
    border-color: var(--ci-success-border, var(--border-color-primary));
}
.cw-sim-kpi-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 10px;
}
.cw-sim-kpi-card {
    background: var(--ci-surface, var(--background-fill-primary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-sm, 8px);
    padding: 10px 12px;
    min-width: 0;
}
.cw-sim-kpi-card-accent {
    border-color: var(--ci-accent-border, var(--border-color-primary));
    background: var(--ci-accent-soft, var(--background-fill-secondary));
}
.cw-sim-kpi-label {
    font-size: 0.74rem;
    font-weight: 700;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    margin-bottom: 4px;
}
.cw-sim-kpi-val {
    font-size: 1.06rem;
    font-weight: 800;
    color: var(--ci-text-heading, var(--body-text-color));
    overflow-wrap: anywhere;
}
.cw-sim-kpi-sub {
    font-size: 0.74rem;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    margin-top: 3px;
}
.cw-sim-progress-wrap {
    display: flex;
    flex-direction: column;
    gap: 5px;
}
.cw-sim-progress-meta {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    font-size: 0.8rem;
    color: var(--ci-text-secondary, var(--body-text-color));
    flex-wrap: wrap;
}
.cw-sim-progress-track {
    width: 100%;
    height: 10px;
    border-radius: 999px;
    background: var(--ci-track-bg, var(--background-fill-secondary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    overflow: hidden;
}
.cw-sim-progress-fill {
    height: 100%;
    border-radius: 999px;
    background: var(--ci-accent, var(--color-accent));
}
.cw-sim-progress-fill-done {
    background: var(--ci-success-text, var(--color-accent));
}
.cw-sim-rows {
    display: flex;
    flex-direction: column;
    gap: 6px;
}
.cw-sim-row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    padding: 6px 0;
    border-bottom: 1px solid var(--ci-border, var(--border-color-primary));
    font-size: 0.84rem;
    color: var(--ci-text-secondary, var(--body-text-color));
    flex-wrap: wrap;
}
.cw-sim-row:last-child {
    border-bottom: 0;
}
.cw-sim-row-val {
    font-weight: 700;
    color: var(--ci-text-heading, var(--body-text-color));
    text-align: right;
}
.cw-sim-table-wrap {
    overflow-x: auto;
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-sm, 8px);
    background: var(--ci-surface, var(--background-fill-primary));
}
.cw-sim-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.84rem;
    color: var(--ci-text, var(--body-text-color));
}
.cw-sim-table th,
.cw-sim-table td {
    padding: 8px 10px;
    border-bottom: 1px solid var(--ci-border, var(--border-color-primary));
    text-align: left;
}
.cw-sim-table th {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    color: var(--ci-text-heading, var(--body-text-color));
    font-weight: 700;
    white-space: nowrap;
}
.cw-sim-table .cw-sim-col-num {
    text-align: right;
    white-space: nowrap;
}
.cw-sim-table tbody tr:last-child td {
    border-bottom: 0;
}
.cw-sim-table tr.cw-sim-row-total td {
    font-weight: 800;
    background: var(--ci-accent-soft, var(--background-fill-secondary));
    color: var(--ci-text-heading, var(--body-text-color));
}
.cw-sim-notes {
    margin: 0;
    padding-left: 18px;
    font-size: 0.8rem;
    color: var(--ci-text-secondary, var(--body-text-color));
    display: flex;
    flex-direction: column;
    gap: 3px;
}
.cw-sim-alert {
    border-radius: var(--ci-radius-sm, 8px);
    padding: 9px 12px;
    font-size: 0.83rem;
    border: 1px solid var(--ci-border, var(--border-color-primary));
    color: var(--ci-text, var(--body-text-color));
    background: var(--ci-surface, var(--background-fill-primary));
}
.cw-sim-alert-warn {
    background: var(--ci-warn-bg, var(--background-fill-secondary));
    color: var(--ci-warn-text, var(--body-text-color));
    border-color: var(--ci-warn-border, var(--border-color-primary));
}
.cw-sim-alert-danger {
    background: var(--ci-danger-bg, var(--background-fill-secondary));
    color: var(--ci-danger-text, var(--body-text-color));
    border-color: var(--ci-danger-border, var(--border-color-primary));
}
.cw-sim-alert-success {
    background: var(--ci-success-bg, var(--background-fill-secondary));
    color: var(--ci-success-text, var(--body-text-color));
    border-color: var(--ci-success-border, var(--border-color-primary));
}
.cw-sim-disclaimer {
    font-size: 0.78rem;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    line-height: 1.45;
}
@media (max-width: 900px) {
    .cw-sim-kpi-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .cw-sim-row {
        flex-direction: column;
        align-items: flex-start;
        gap: 2px;
    }
    .cw-sim-row-val {
        text-align: left;
    }
}
@media (max-width: 640px) {
    .cw-sim-kpi-grid {
        grid-template-columns: 1fr;
    }
}
@media (max-width: 520px) {
    .cw-sim-kpi-grid {
        grid-template-columns: 1fr;
    }
}
"""


# ─── Bagian A: Estimasi Konversi Coin <-> Rupiah (Indikatif) ───

def _render_sim_fx_placeholder_html() -> str:
    return (
        '<div class="cw-sim-panel">'
        '<div class="cw-sim-head">'
        '<div class="cw-sim-title">Estimasi Konversi Coin &harr; Rupiah</div>'
        '<span class="cw-sim-badge">Read-Only</span>'
        '</div>'
        '<div class="cw-sim-disclaimer">'
        'Pilih arah konversi, masukkan nominal bilangan bulat positif, lalu klik '
        '<strong>Hitung Estimasi</strong> atau <strong>Perbarui Kebijakan</strong> untuk membaca kurs dan biaya aktif.'
        '</div>'
        '</div>'
    )


def _render_sim_fx_estimate_html(ok: bool, msg: str, estimate: Optional[dict]) -> str:
    esc = lambda v: html.escape(str(v), quote=True)
    if not ok or not isinstance(estimate, dict):
        return (
            '<div class="cw-sim-panel">'
            f'<div class="cw-sim-alert cw-sim-alert-danger">{esc(msg or "Estimasi konversi tidak dapat dihitung.")}</div>'
            '</div>'
        )

    is_topup = estimate["kind"] == "topup"
    policy_ver = int(estimate.get("policy_version", 0))
    policy_label = f"Kebijakan v{policy_ver}" if policy_ver > 0 else "Kebijakan Bawaan v0"
    dir_title = "Top-Up: Rupiah -> Celeste Coin" if is_topup else "Cashout: Celeste Coin -> Rupiah"
    rate_str = esc(_shop_rp(estimate["idr_per_coin"]))
    gross_str = esc(_shop_rp(estimate["gross_rp"]))
    fee_pct = int(estimate["fee_pct"])
    fee_rp_str = esc(_shop_rp(estimate["fee_rp"]))
    net_rp_str = esc(_shop_rp(estimate["net_rp"]))
    coin_str = esc(_format_int_id(estimate["coin"]))
    eff_rate_str = esc(f"Rp {_format_decimal_id(estimate['effective_rate_rp_per_coin'], 2)}")
    fee_label = "Spread Top-Up" if is_topup else "Biaya Cashout"
    fee_sign = "+" if is_topup else "-"
    round_label = "ke atas (ceil)" if estimate.get("rounding_mode") == "ceil" else "ke bawah (floor)"

    warn_html = ""
    if is_topup and estimate.get("rate_adjusted"):
        warn_html = (
            '<div class="cw-sim-alert cw-sim-alert-warn">'
            f'<strong>Penyesuaian Kelipatan Kurs:</strong> Input <span class="cw-sim-num">{esc(_shop_rp(estimate["input_amount"]))}</span> '
            f'disesuaikan ke kelipatan bawah <span class="cw-sim-num">{esc(_shop_rp(estimate["adjusted_amount"]))}</span> '
            f'(sisa <span class="cw-sim-num">{esc(_shop_rp(estimate["remainder_rp"]))}</span>, '
            f'kelipatan atas <span class="cw-sim-num">{esc(_shop_rp(estimate["nearest_upper_rp"]))}</span>). '
            'Transaksi nyata di Shop wajib tepat kelipatan kurs aktif.'
            '</div>'
        )
    elif (not is_topup) and (not estimate.get("meets_min_cashout", True)):
        warn_html = (
            '<div class="cw-sim-alert cw-sim-alert-warn">'
            f'<strong>Di Bawah Minimum Cashout:</strong> Batas minimum Shop adalah '
            f'<span class="cw-sim-num">{esc(_format_int_id(estimate["min_cashout_coin"]))} Coin</span> '
            f'(kurang <span class="cw-sim-num">{esc(_format_int_id(estimate["shortfall_coin"]))} Coin</span> lagi). '
            'Angka di bawah ini bersifat indikatif.'
            '</div>'
        )

    if is_topup:
        net_kpi_label = "Coin Neto Diterima"
        net_kpi_val = f"{coin_str} Coin"
        net_row = (
            f'<div class="cw-sim-row"><span>Total debit Rupiah (bruto + spread)</span>'
            f'<span class="cw-sim-row-val">{net_rp_str}</span></div>'
        )
    else:
        net_kpi_label = "Rupiah Neto Diterima"
        net_kpi_val = net_rp_str
        net_row = (
            f'<div class="cw-sim-row"><span>Celeste Coin dicairkan</span>'
            f'<span class="cw-sim-row-val">{coin_str} Coin</span></div>'
        )

    daily_cap = int(estimate.get("daily_cashout_cap_coin", 0))
    daily_cap_row = (
        f'<div class="cw-sim-row"><span>Plafon Cashout harian aktif</span>'
        f'<span class="cw-sim-row-val">{esc(_format_int_id(daily_cap))} Coin / rekening</span></div>'
        if daily_cap > 0
        else ""
    )
    notes_items = "".join(f"<li>{esc(note)}</li>" for note in (estimate.get("rule_notes") or ()))

    return (
        '<div class="cw-sim-panel">'
        '<div class="cw-sim-head">'
        f'<div class="cw-sim-title">{esc(dir_title)}</div>'
        f'<span class="cw-sim-badge">{esc(policy_label)}</span>'
        '</div>'
        f'{warn_html}'
        '<div class="cw-sim-kpi-grid">'
        f'<div class="cw-sim-kpi-card"><div class="cw-sim-kpi-label">Kurs Aktif</div><div class="cw-sim-kpi-val">{rate_str} / Coin</div></div>'
        f'<div class="cw-sim-kpi-card"><div class="cw-sim-kpi-label">Nominal Bruto</div><div class="cw-sim-kpi-val">{gross_str}</div></div>'
        f'<div class="cw-sim-kpi-card"><div class="cw-sim-kpi-label">{esc(fee_label)} ({esc(fee_pct)}%)</div><div class="cw-sim-kpi-val">{esc(fee_sign)}{fee_rp_str}</div></div>'
        f'<div class="cw-sim-kpi-card cw-sim-kpi-card-accent"><div class="cw-sim-kpi-label">{esc(net_kpi_label)}</div><div class="cw-sim-kpi-val">{net_kpi_val}</div></div>'
        '</div>'
        '<div class="cw-sim-rows">'
        f'{net_row}'
        f'<div class="cw-sim-row"><span>Kurs efektif (termasuk biaya)</span><span class="cw-sim-row-val">{eff_rate_str} / Coin</span></div>'
        f'<div class="cw-sim-row"><span>Arah pembulatan biaya</span><span class="cw-sim-row-val">{esc(round_label)}</span></div>'
        f'<div class="cw-sim-row"><span>Batas minimum Cashout</span><span class="cw-sim-row-val">{esc(_format_int_id(estimate["min_cashout_coin"]))} Coin</span></div>'
        f'{daily_cap_row}'
        '</div>'
        f'<ul class="cw-sim-notes">{notes_items}</ul>'
        '<div class="cw-sim-disclaimer">'
        'Ini adalah <strong>estimasi kebijakan read-only (indikatif)</strong>. Saldo rekening/Coin, likuiditas pool '
        'dan Kas Bank, serta kuota harian tetap divalidasi saat transaksi nyata di tab <strong>Shop</strong>.'
        '</div>'
        '</div>'
    )


def handle_sim_fx_direction_change(direction: str):
    if direction == "cashout":
        return gr.update(label="Nominal Celeste Coin (bilangan bulat)")
    return gr.update(label="Nominal Rupiah (Rp, kelipatan kurs aktif)")


def handle_sim_fx_estimate(direction: str, raw_amount) -> str:
    try:
        config = _load_active_work_economy_readonly()
    except Exception:
        _logger.warning("Gagal membaca kebijakan ekonomi aktif untuk simulator konversi.")
        return _render_sim_fx_estimate_html(
            False,
            "Kebijakan ekonomi aktif sementara tidak dapat dibaca. Silakan coba lagi.",
            None,
        )
    try:
        ok, msg, est = shop_service.quote_shop_policy_estimate(
            direction,
            _coerce_ui_whole_int_for_shop(raw_amount),
            config,
        )
    except Exception:
        _logger.warning("Gagal menghitung estimasi konversi Shop pada simulator /work.")
        return _render_sim_fx_estimate_html(
            False,
            "Estimasi konversi tidak dapat diproses saat ini.",
            None,
        )
    return _render_sim_fx_estimate_html(ok, msg, est)


# ─── Bagian B: Perencana Target Coin & Pangkat/XP Harian ───

def calculate_work_goal_plan(
    mode: str,
    current_raw,
    target_coin_raw=None,
    target_level_raw=None,
    daily_rate_raw=None,
    economy_config: Optional[dict] = None,
) -> tuple[bool, str, Optional[dict]]:
    """Kalkulator murni target Coin & pangkat/XP harian (integer ceil, tanpa lock/I/O)."""
    if not isinstance(mode, str) or mode not in ("coin", "rank"):
        return False, "Mode perencana tidak valid. Pilih Target Celeste Coin atau Target Pangkat/Level Karier.", None

    if not isinstance(economy_config, dict):
        return False, "Konfigurasi ekonomi misi aktif tidak valid.", None
    daily_cap_coin = economy_config.get("daily_cap_coin")
    tab_rules = economy_config.get("tab_rules")
    if type(daily_cap_coin) is not int or daily_cap_coin < 1 or not isinstance(tab_rules, dict):
        return False, "Konfigurasi plafon harian aktif tidak valid.", None

    mission_breakdown = []
    for tab_key, tab_title in MISSION_TABS.items():
        rule = tab_rules.get(tab_key)
        if not isinstance(rule, dict):
            return False, "Aturan misi harian aktif tidak lengkap.", None
        reward_coin = rule.get("reward_coin")
        max_per_day = rule.get("max_per_day")
        if type(reward_coin) is not int or reward_coin < 1 or type(max_per_day) is not int or max_per_day < 1:
            return False, "Aturan hadiah/kuota misi harian aktif tidak valid.", None
        xp_per_task = _SIM_DEFAULT_MISSION_XP[tab_key]
        mission_breakdown.append({
            "tab": tab_key,
            "title": tab_title,
            "reward_coin": reward_coin,
            "max_per_day": max_per_day,
            "max_coin_per_day": reward_coin * max_per_day,
            "xp_per_task": xp_per_task,
            "max_xp_per_day": xp_per_task * max_per_day,
        })

    mission_coin_capacity = sum(item["max_coin_per_day"] for item in mission_breakdown)
    auto_daily_coin = min(daily_cap_coin, mission_coin_capacity) if mission_coin_capacity > 0 else daily_cap_coin
    auto_daily_xp = sum(item["max_xp_per_day"] for item in mission_breakdown)
    if auto_daily_coin < 1 or auto_daily_xp < 1:
        return False, "Kapasitas misi harian aktif tidak valid.", None

    current_label = "Coin Saat Ini" if mode == "coin" else "XP Saat Ini"
    ok_cur, msg_cur, current_value = _parse_sim_whole_int(
        current_raw,
        field_label=current_label,
        allow_empty_as_zero=True,
        min_value=0,
        max_value=_SIM_MAX_GOAL_AMOUNT,
    )
    if not ok_cur:
        return False, msg_cur, None

    target_level = None
    target_rank_title = None
    current_rank = None
    if mode == "coin":
        ok_tgt, msg_tgt, target_value = _parse_sim_whole_int(
            target_coin_raw,
            field_label="Target Celeste Coin",
            allow_empty_as_zero=False,
            min_value=1,
            max_value=_SIM_MAX_GOAL_AMOUNT,
        )
        if not ok_tgt:
            return False, msg_tgt, None
        auto_rate = auto_daily_coin
        unit = "Coin"
        rate_label = "Estimasi Pendapatan Coin Harian"
    else:
        ok_lvl, msg_lvl, target_level = _parse_sim_whole_int(
            target_level_raw,
            field_label="Target Level Karier",
            allow_empty_as_zero=False,
            min_value=2,
            max_value=6,
        )
        if not ok_lvl:
            return False, msg_lvl, None
        rank_entry = next((entry for entry in work_service.CAREER_RANKS if entry[0] == target_level), None)
        if rank_entry is None:
            return False, "Target Level Karier tidak ditemukan.", None
        target_rank_title = str(rank_entry[1])
        target_value = int(rank_entry[2])
        current_rank = work_service.compute_rank_info(current_value)
        auto_rate = auto_daily_xp
        unit = "XP"
        rate_label = "Estimasi XP Harian"

    # Selalu validasi input laju harian eksplisit secara fail-closed (termasuk saat target sudah tercapai).
    ok_rate, msg_rate, explicit_rate = _parse_sim_whole_int(
        daily_rate_raw,
        field_label=rate_label,
        allow_empty_as_none=True,
        min_value=1,
        max_value=_SIM_MAX_GOAL_AMOUNT,
    )
    if not ok_rate:
        return False, msg_rate, None

    if explicit_rate is None:
        daily_rate = auto_rate
        used_auto_rate = True
    else:
        daily_rate = explicit_rate
        used_auto_rate = False

    already_reached = current_value >= target_value
    shortfall = max(0, target_value - current_value)
    surplus = max(0, current_value - target_value)
    days_needed = 0 if already_reached else (shortfall + daily_rate - 1) // daily_rate
    progress_tenths = 1000 if already_reached else min(1000, (current_value * 1000) // target_value)
    progress_pct = progress_tenths / 10.0

    return True, "", {
        "mode": mode,
        "unit": unit,
        "current_value": current_value,
        "target_value": target_value,
        "target_level": target_level,
        "target_rank_title": target_rank_title,
        "current_rank": current_rank,
        "already_reached": already_reached,
        "shortfall": shortfall,
        "surplus": surplus,
        "daily_rate": daily_rate,
        "used_auto_rate": used_auto_rate,
        "days_needed": days_needed,
        "progress_pct": progress_pct,
        "daily_cap_coin": daily_cap_coin,
        "mission_coin_capacity": mission_coin_capacity,
        "auto_daily_coin": auto_daily_coin,
        "auto_daily_xp": auto_daily_xp,
        "mission_breakdown": mission_breakdown,
    }


def _render_sim_goal_placeholder_html() -> str:
    return (
        '<div class="cw-sim-panel">'
        '<div class="cw-sim-head">'
        '<div class="cw-sim-title">Perencana Target Coin &amp; Pangkat/XP Harian</div>'
        '<span class="cw-sim-badge">Simulasi Lokal</span>'
        '</div>'
        '<div class="cw-sim-disclaimer">'
        'Pilih mode target, isi posisi saat ini serta target, lalu klik <strong>Hitung Target Harian</strong>. '
        'Kosongkan estimasi harian untuk memakai plafon/kapasitas misi aktif secara otomatis.'
        '</div>'
        '</div>'
    )


def _render_sim_goal_plan_html(ok: bool, msg: str, result: Optional[dict]) -> str:
    esc = lambda v: html.escape(str(v), quote=True)
    if not ok or not isinstance(result, dict):
        return (
            '<div class="cw-sim-panel">'
            f'<div class="cw-sim-alert cw-sim-alert-danger">{esc(msg or "Input perencana target tidak valid.")}</div>'
            '</div>'
        )

    is_coin = result["mode"] == "coin"
    unit = str(result["unit"])
    cur_str = esc(f"{_format_int_id(result['current_value'])} {unit}")
    tgt_str = esc(f"{_format_int_id(result['target_value'])} {unit}")
    rate_str = esc(f"{_format_int_id(result['daily_rate'])} {unit}/hari")
    rate_src = "Otomatis dari kapasitas misi aktif" if result["used_auto_rate"] else "Input manual"
    pct = max(0.0, min(100.0, float(result.get("progress_pct", 0.0))))
    pct_label = esc(_format_decimal_id(pct, 1))
    already = bool(result.get("already_reached"))
    shortfall_str = esc(f"{_format_int_id(result['shortfall'])} {unit}")
    days_str = esc(f"{_format_int_id(result['days_needed'])} hari")

    if is_coin:
        title_txt = "Hasil Perencanaan Target Celeste Coin"
        rank_card = ""
    else:
        cur_rank = result["current_rank"]
        title_txt = f"Hasil Perencanaan Target Level {result['target_level']} ({result['target_rank_title']})"
        rank_card = (
            '<div class="cw-sim-kpi-card">'
            '<div class="cw-sim-kpi-label">Pangkat Saat Ini &rarr; Target</div>'
            f'<div class="cw-sim-kpi-val">Lv.{esc(cur_rank["level"])} &rarr; Lv.{esc(result["target_level"])}</div>'
            f'<div class="cw-sim-kpi-sub">{esc(cur_rank["title"])} &rarr; {esc(result["target_rank_title"])}</div>'
            '</div>'
        )

    if already:
        surplus = int(result.get("surplus", 0))
        surplus_note = (
            f' Melebihi target sebesar <strong class="cw-sim-num">{esc(_format_int_id(surplus))} {esc(unit)}</strong>.'
            if surplus > 0
            else " Posisi saat ini tepat memenuhi target."
        )
        badge_html = '<span class="cw-sim-badge cw-sim-badge-ok">Target Tercapai</span>'
        alert_html = f'<div class="cw-sim-alert cw-sim-alert-success"><strong>Target sudah tercapai!</strong>{surplus_note}</div>'
        fill_cls = "cw-sim-progress-fill cw-sim-progress-fill-done"
    else:
        badge_html = '<span class="cw-sim-badge">Dalam Rencana</span>'
        alert_html = ""
        fill_cls = "cw-sim-progress-fill"

    mission_rows = "".join(
        "<tr>"
        f"<td>{esc(item['title'])}</td>"
        f'<td class="cw-sim-col-num">{esc(_format_int_id(item["max_per_day"]))}&times;</td>'
        f'<td class="cw-sim-col-num">{esc(_format_int_id(item["reward_coin"]))} Coin</td>'
        f'<td class="cw-sim-col-num">{esc(_format_int_id(item["max_coin_per_day"]))} Coin</td>'
        f'<td class="cw-sim-col-num">{esc(_format_int_id(item["max_xp_per_day"]))} XP</td>'
        "</tr>"
        for item in result["mission_breakdown"]
    )
    cap_note = (
        f"Plafon harian Coin aktif: {_format_int_id(result['daily_cap_coin'])} Coin &bull; "
        f"Kapasitas gabungan misi: {_format_int_id(result['mission_coin_capacity'])} Coin / hari &bull; "
        f"Referensi XP misi bawaan: {_format_int_id(result['auto_daily_xp'])} XP / hari"
    )

    return (
        '<div class="cw-sim-panel">'
        '<div class="cw-sim-head">'
        f'<div class="cw-sim-title">{esc(title_txt)}</div>'
        f'{badge_html}'
        '</div>'
        f'{alert_html}'
        '<div class="cw-sim-progress-wrap">'
        f'<div class="cw-sim-progress-meta"><span>Progres ({cur_str} / {tgt_str})</span><span class="cw-sim-num">{pct_label}%</span></div>'
        f'<div class="cw-sim-progress-track"><div class="{fill_cls}" style="width: {pct:.1f}%;"></div></div>'
        '</div>'
        '<div class="cw-sim-kpi-grid">'
        f'<div class="cw-sim-kpi-card"><div class="cw-sim-kpi-label">Kekurangan {esc(unit)}</div><div class="cw-sim-kpi-val">{shortfall_str}</div></div>'
        f'<div class="cw-sim-kpi-card cw-sim-kpi-card-accent"><div class="cw-sim-kpi-label">Estimasi Waktu (ceil)</div><div class="cw-sim-kpi-val">{days_str}</div></div>'
        f'<div class="cw-sim-kpi-card"><div class="cw-sim-kpi-label">Laju Harian Dipakai</div><div class="cw-sim-kpi-val">{rate_str}</div><div class="cw-sim-kpi-sub">{esc(rate_src)}</div></div>'
        f'{rank_card}'
        '</div>'
        '<div class="cw-sim-table-wrap">'
        '<table class="cw-sim-table">'
        '<thead><tr>'
        '<th>Misi Harian</th>'
        '<th class="cw-sim-col-num">Kuota</th>'
        '<th class="cw-sim-col-num">Hadiah/Tugas</th>'
        '<th class="cw-sim-col-num">Maks Coin/Hari</th>'
        '<th class="cw-sim-col-num">Ref XP/Hari</th>'
        '</tr></thead>'
        f'<tbody>{mission_rows}</tbody>'
        '</table></div>'
        f'<div class="cw-sim-disclaimer">{cap_note}. '
        'Aritmetika integer murni (pembulatan ke atas). Referensi XP memakai nilai bawaan misi tanpa membaca '
        '<code>work_settings.json</code>. Tidak mencakup hadiah acak Slot Mini maupun transaksi Shop.</div>'
        '</div>'
    )


def handle_sim_goal_mode_change(mode: str):
    is_rank = mode == "rank"
    return gr.update(visible=not is_rank), gr.update(visible=is_rank)


def handle_sim_goal_submit(mode, current_coin, target_coin, daily_coin, current_xp, target_level, daily_xp) -> str:
    if mode == "rank":
        return handle_sim_goal_plan(mode, current_xp, None, target_level, daily_xp)
    return handle_sim_goal_plan(mode, current_coin, target_coin, None, daily_coin)


def handle_sim_goal_plan(mode: str, current_raw, target_coin_raw, target_level_raw, daily_rate_raw) -> str:
    try:
        economy_cfg = _load_active_work_economy_readonly()
    except Exception:
        _logger.warning("Gagal membaca kebijakan ekonomi aktif untuk perencana target /work.")
        return _render_sim_goal_plan_html(
            False,
            "Konfigurasi plafon harian aktif sementara tidak dapat dibaca. Silakan coba lagi.",
            None,
        )
    ok, msg, res = calculate_work_goal_plan(
        mode,
        current_raw,
        target_coin_raw=target_coin_raw,
        target_level_raw=target_level_raw,
        daily_rate_raw=daily_rate_raw,
        economy_config=economy_cfg,
    )
    return _render_sim_goal_plan_html(ok, msg, res)


# ─── Bagian C: Simulasi Gaji Shift Kantor (/work/office) ───

def calculate_office_payroll_simulation(
    tier_id,
    accuracy_score_raw,
    shift_count_raw,
    daily_salary_raw=None,
    office_config: Optional[dict] = None,
) -> tuple[bool, str, Optional[dict]]:
    """Simulasi murni gaji shift /work/office menggunakan _calculate_payroll_estimate (integer murni)."""
    if not isinstance(office_config, dict):
        return False, "Konfigurasi Kantor sementara tidak valid.", None
    tiers = office_config.get("tiers")
    payroll_tax_pct = office_config.get("payroll_tax_pct")
    max_bonus_pct = office_config.get("max_accuracy_bonus_pct")
    pay_period_mode = str(office_config.get("pay_period_mode") or "daily")
    if (
        not isinstance(tiers, dict)
        or not tiers
        or type(payroll_tax_pct) is not int
        or not 0 <= payroll_tax_pct <= work_office_service.MAX_TAX_PCT
        or type(max_bonus_pct) is not int
        or not 0 <= max_bonus_pct <= work_office_service.MAX_ACCURACY_BONUS_PCT
    ):
        return False, "Konfigurasi payroll Kantor tidak valid.", None

    if not isinstance(tier_id, str) or tier_id not in tiers:
        return False, "Tier karyawan tidak valid. Pilih salah satu tier yang tersedia.", None
    tier_cfg = tiers[tier_id]
    if not isinstance(tier_cfg, dict):
        return False, "Data tier karyawan tidak valid.", None
    min_salary_rp = tier_cfg.get("min_salary_rp")
    max_salary_rp = tier_cfg.get("max_salary_rp")
    default_salary_rp = tier_cfg.get("daily_salary_rp", min_salary_rp)
    if (
        type(min_salary_rp) is not int
        or type(max_salary_rp) is not int
        or type(default_salary_rp) is not int
        or not (1 <= min_salary_rp <= default_salary_rp <= max_salary_rp)
    ):
        return False, "Rentang gaji tier tidak valid.", None

    total_tasks = work_office_service.DAILY_SHIFT_TASK_COUNT
    ok_acc, msg_acc, accuracy_score = _parse_sim_whole_int(
        accuracy_score_raw,
        field_label="Skor Akurasi",
        allow_empty_as_zero=False,
        min_value=0,
        max_value=total_tasks,
    )
    if not ok_acc:
        return False, msg_acc, None

    ok_cnt, msg_cnt, shift_count = _parse_sim_whole_int(
        shift_count_raw,
        field_label="Jumlah Shift",
        allow_empty_as_zero=False,
        min_value=1,
        max_value=_SIM_MAX_OFFICE_SHIFTS,
    )
    if not ok_cnt:
        return False, msg_cnt, None

    is_salary_empty = daily_salary_raw is None or (isinstance(daily_salary_raw, str) and daily_salary_raw.strip() == "")
    if is_salary_empty:
        daily_salary_rp = default_salary_rp
        used_default_salary = True
    else:
        ok_sal, msg_sal, parsed_sal = _parse_sim_whole_int(
            daily_salary_raw,
            field_label="Gaji Harian",
            allow_empty_as_none=False,
            min_value=1,
            max_value=1_000_000_000,
        )
        if not ok_sal:
            return False, msg_sal, None
        if parsed_sal < min_salary_rp or parsed_sal > max_salary_rp:
            return (
                False,
                f"Gaji Harian untuk tier {tier_cfg.get('label', tier_id)} harus berada di rentang "
                f"{_shop_rp(min_salary_rp)} – {_shop_rp(max_salary_rp)}.",
                None,
            )
        daily_salary_rp = parsed_sal
        used_default_salary = False

    per_shift = work_office_service._calculate_payroll_estimate(
        base_salary_rp=daily_salary_rp,
        correct_count=accuracy_score,
        total_tasks=total_tasks,
        max_accuracy_bonus_pct=max_bonus_pct,
        payroll_tax_pct=payroll_tax_pct,
        pay_period_mode=pay_period_mode,
    )
    totals = {
        "base_salary_rp": per_shift["base_salary_rp"] * shift_count,
        "bonus_rp": per_shift["bonus_rp"] * shift_count,
        "gross_rp": per_shift["gross_rp"] * shift_count,
        "tax_rp": per_shift["tax_rp"] * shift_count,
        "net_rp": per_shift["net_rp"] * shift_count,
    }

    role_group = str(tier_cfg.get("role_group") or work_office_service.ROLE_GROUP_REGULAR)
    return True, "", {
        "tier_id": tier_id,
        "tier_label": str(tier_cfg.get("label") or tier_id),
        "role_group": role_group,
        "min_salary_rp": min_salary_rp,
        "max_salary_rp": max_salary_rp,
        "daily_salary_rp": daily_salary_rp,
        "used_default_salary": used_default_salary,
        "accuracy_score": accuracy_score,
        "total_tasks": total_tasks,
        "shift_count": shift_count,
        "payroll_tax_pct": payroll_tax_pct,
        "max_accuracy_bonus_pct": max_bonus_pct,
        "pay_period_mode": pay_period_mode,
        "per_shift": per_shift,
        "totals": totals,
    }


def _render_sim_office_placeholder_html() -> str:
    return (
        '<div class="cw-sim-panel">'
        '<div class="cw-sim-head">'
        '<div class="cw-sim-title">Simulasi Gaji Shift Kantor (/work/office)</div>'
        '<span class="cw-sim-badge">Read-Only</span>'
        '</div>'
        '<div class="cw-sim-disclaimer">'
        'Pilih tier karyawan, skor akurasi, dan jumlah shift, lalu klik <strong>Hitung Simulasi Gaji</strong> '
        'untuk melihat rincian gaji pokok, bonus akurasi, pajak payroll, dan gaji bersih diterima.'
        '</div>'
        '</div>'
    )


def _render_sim_office_payroll_html(ok: bool, msg: str, result: Optional[dict]) -> str:
    esc = lambda v: html.escape(str(v), quote=True)
    if not ok or not isinstance(result, dict):
        return (
            '<div class="cw-sim-panel">'
            f'<div class="cw-sim-alert cw-sim-alert-danger">{esc(msg or "Input simulasi gaji kantor tidak valid.")}</div>'
            '</div>'
        )

    per = result["per_shift"]
    tot = result["totals"]
    n_shift = int(result["shift_count"])
    role_txt = "HRD" if result["role_group"] == work_office_service.ROLE_GROUP_HRD else "Karyawan Umum"
    sal_src = "Default tier aktif" if result["used_default_salary"] else "Input kustom dalam rentang tier"
    acc_txt = f"{result['accuracy_score']}/{result['total_tasks']}"
    bonus_pct = int(result["max_accuracy_bonus_pct"])
    tax_pct = int(result["payroll_tax_pct"])

    return (
        '<div class="cw-sim-panel">'
        '<div class="cw-sim-head">'
        f'<div class="cw-sim-title">Simulasi Gaji &mdash; {esc(result["tier_label"])} ({esc(n_shift)} Shift)</div>'
        f'<span class="cw-sim-badge">{esc(role_txt)}</span>'
        '</div>'
        '<div class="cw-sim-kpi-grid">'
        f'<div class="cw-sim-kpi-card"><div class="cw-sim-kpi-label">Gaji Bersih / Shift</div><div class="cw-sim-kpi-val">{esc(_shop_rp(per["net_rp"]))}</div><div class="cw-sim-kpi-sub">{esc(sal_src)}</div></div>'
        f'<div class="cw-sim-kpi-card cw-sim-kpi-card-accent"><div class="cw-sim-kpi-label">Total Gaji Bersih ({esc(n_shift)} Shift)</div><div class="cw-sim-kpi-val">{esc(_shop_rp(tot["net_rp"]))}</div></div>'
        f'<div class="cw-sim-kpi-card"><div class="cw-sim-kpi-label">Bonus Akurasi / Shift</div><div class="cw-sim-kpi-val">{esc(_shop_rp(per["bonus_rp"]))}</div><div class="cw-sim-kpi-sub">Skor {esc(acc_txt)} &bull; maks {esc(bonus_pct)}%</div></div>'
        f'<div class="cw-sim-kpi-card"><div class="cw-sim-kpi-label">Potongan Pajak / Shift</div><div class="cw-sim-kpi-val">{esc(_shop_rp(per["tax_rp"]))}</div><div class="cw-sim-kpi-sub">Tarif pajak {esc(tax_pct)}%</div></div>'
        '</div>'
        '<div class="cw-sim-table-wrap">'
        '<table class="cw-sim-table">'
        '<thead><tr>'
        '<th>Komponen Gaji</th>'
        '<th class="cw-sim-col-num">Per 1 Shift</th>'
        f'<th class="cw-sim-col-num">Total {esc(n_shift)} Shift</th>'
        '</tr></thead>'
        '<tbody>'
        f'<tr><td>Gaji Pokok</td><td class="cw-sim-col-num">{esc(_shop_rp(per["base_salary_rp"]))}</td><td class="cw-sim-col-num">{esc(_shop_rp(tot["base_salary_rp"]))}</td></tr>'
        f'<tr><td>Bonus Akurasi ({esc(acc_txt)})</td><td class="cw-sim-col-num">{esc(_shop_rp(per["bonus_rp"]))}</td><td class="cw-sim-col-num">{esc(_shop_rp(tot["bonus_rp"]))}</td></tr>'
        f'<tr><td>Gaji Bruto</td><td class="cw-sim-col-num">{esc(_shop_rp(per["gross_rp"]))}</td><td class="cw-sim-col-num">{esc(_shop_rp(tot["gross_rp"]))}</td></tr>'
        f'<tr><td>Potongan Pajak ({esc(tax_pct)}%)</td><td class="cw-sim-col-num">-{esc(_shop_rp(per["tax_rp"]))}</td><td class="cw-sim-col-num">-{esc(_shop_rp(tot["tax_rp"]))}</td></tr>'
        f'<tr class="cw-sim-row-total"><td>Gaji Bersih Diterima</td><td class="cw-sim-col-num">{esc(_shop_rp(per["net_rp"]))}</td><td class="cw-sim-col-num">{esc(_shop_rp(tot["net_rp"]))}</td></tr>'
        '</tbody>'
        '</table></div>'
        '<div class="cw-sim-rows">'
        f'<div class="cw-sim-row"><span>Rentang gaji tier {esc(result["tier_label"])}</span><span class="cw-sim-row-val">{esc(_shop_rp(result["min_salary_rp"]))} &ndash; {esc(_shop_rp(result["max_salary_rp"]))}</span></div>'
        f'<div class="cw-sim-row"><span>Aturan payroll aktif</span><span class="cw-sim-row-val">Bonus maks {esc(bonus_pct)}% &middot; Pajak {esc(tax_pct)}%</span></div>'
        '</div>'
        '<div class="cw-sim-disclaimer">'
        'Ini adalah <strong>simulasi indikatif read-only</strong> (aritmetika integer murni). Pembayaran nyata tetap '
        'tunduk pada anggaran kas perusahaan (<code>company_cash</code>), kuota, dan status kepegawaian aktif di '
        '<code>/work/office</code>.'
        '</div>'
        '</div>'
    )


def handle_sim_office_tier_change(tier_id):
    cfg = _load_office_config_readonly()
    label, placeholder = _office_salary_field_props(cfg, tier_id)
    return gr.update(label=label, placeholder=placeholder)


def handle_sim_office_payroll(tier_id, accuracy_score_raw, shift_count_raw, daily_salary_raw) -> str:
    cfg = _load_office_config_readonly()
    ok, msg, res = calculate_office_payroll_simulation(
        tier_id,
        accuracy_score_raw,
        shift_count_raw,
        daily_salary_raw=daily_salary_raw,
        office_config=cfg,
    )
    return _render_sim_office_payroll_html(ok, msg, res)


def handle_sim_office_refresh(tier_id, accuracy_score_raw, shift_count_raw, daily_salary_raw):
    cfg = _load_office_config_readonly()
    choices = _office_tier_choices(cfg)
    tiers = cfg.get("tiers", {})
    selected = tier_id if isinstance(tier_id, str) and tier_id in tiers else (next(iter(tiers.keys()), None))
    label, placeholder = _office_salary_field_props(cfg, selected)
    ok, msg, res = calculate_office_payroll_simulation(
        selected,
        accuracy_score_raw,
        shift_count_raw,
        daily_salary_raw=daily_salary_raw,
        office_config=cfg,
    )
    return (
        gr.update(choices=choices, value=selected),
        gr.update(label=label, placeholder=placeholder),
        _render_sim_office_payroll_html(ok, msg, res),
    )


# ═══════════════════════════════════════════════════════════════
# PAPAN PERINGKAT PRESTASI PEKERJA (TAHAP 2W-D, 100% READ-ONLY)
# ═══════════════════════════════════════════════════════════════

_WORK_LEADERBOARD_CSS = """
.cw-lb-panel, .cw-lb-num, .cw-lb-kpi-val, .cw-lb-badge, .cw-lb-table td, .cw-lb-table th {
    font-variant-numeric: tabular-nums;
}
.cw-lb-panel {
    margin-top: 10px;
    background: var(--ci-surface, var(--background-fill-primary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-md, 10px);
    padding: 14px 16px;
    color: var(--ci-text, var(--body-text-color));
    display: flex;
    flex-direction: column;
    gap: 12px;
}
.cw-lb-panel.cw-lb-empty {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    border-style: dashed;
    gap: 6px;
}
.cw-lb-head {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 10px;
    flex-wrap: wrap;
}
.cw-lb-title {
    font-size: 0.96rem;
    font-weight: 800;
    color: var(--ci-text-heading, var(--body-text-color));
    line-height: 1.25;
}
.cw-lb-sub {
    font-size: 0.78rem;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    margin-top: 2px;
}
.cw-lb-badge {
    display: inline-flex;
    align-items: center;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 0.72rem;
    font-weight: 700;
    white-space: nowrap;
    border: 1px solid var(--ci-border, var(--border-color-primary));
    background: var(--ci-surface-muted, var(--background-fill-secondary));
    color: var(--ci-text-secondary, var(--body-text-color));
}
.cw-lb-badge-accent {
    background: var(--ci-accent-soft, var(--background-fill-secondary));
    color: var(--ci-accent-text, var(--body-text-color));
    border-color: var(--ci-accent-border, var(--border-color-primary));
}
.cw-lb-badge-warn {
    background: var(--ci-warn-bg, var(--background-fill-secondary));
    color: var(--ci-warn-text, var(--body-text-color));
    border-color: var(--ci-warn-border, var(--border-color-primary));
}
.cw-lb-badge-danger {
    background: var(--ci-danger-bg, var(--background-fill-secondary));
    color: var(--ci-danger-text, var(--body-text-color));
    border-color: var(--ci-danger-border, var(--border-color-primary));
}
.cw-lb-badge-success {
    background: var(--ci-success-bg, var(--background-fill-secondary));
    color: var(--ci-success-text, var(--body-text-color));
    border-color: var(--ci-success-border, var(--border-color-primary));
}
.cw-lb-alert {
    border-radius: var(--ci-radius-sm, 8px);
    padding: 9px 12px;
    font-size: 0.82rem;
    border: 1px solid var(--ci-border, var(--border-color-primary));
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    color: var(--ci-text, var(--body-text-color));
}
.cw-lb-alert-warn {
    background: var(--ci-warn-bg, var(--background-fill-secondary));
    color: var(--ci-warn-text, var(--body-text-color));
    border-color: var(--ci-warn-border, var(--border-color-primary));
}
.cw-lb-alert-danger {
    background: var(--ci-danger-bg, var(--background-fill-secondary));
    color: var(--ci-danger-text, var(--body-text-color));
    border-color: var(--ci-danger-border, var(--border-color-primary));
}
.cw-lb-self-card {
    background: var(--ci-surface-subtle, var(--background-fill-secondary));
    border: 1px solid var(--ci-accent-border, var(--border-color-primary));
    border-radius: var(--ci-radius-sm, 8px);
    padding: 12px 14px;
    display: flex;
    flex-direction: column;
    gap: 8px;
}
.cw-lb-kpi-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 10px;
}
.cw-lb-kpi {
    background: var(--ci-surface, var(--background-fill-primary));
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-sm, 8px);
    padding: 9px 11px;
    min-width: 0;
}
.cw-lb-kpi-label {
    font-size: 0.72rem;
    font-weight: 700;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    margin-bottom: 3px;
}
.cw-lb-kpi-val {
    font-size: 1rem;
    font-weight: 800;
    color: var(--ci-text-heading, var(--body-text-color));
    overflow-wrap: anywhere;
}
.cw-lb-table-wrap {
    overflow-x: auto;
    border: 1px solid var(--ci-border, var(--border-color-primary));
    border-radius: var(--ci-radius-sm, 8px);
}
.cw-lb-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.84rem;
    color: var(--ci-text, var(--body-text-color));
}
.cw-lb-table th,
.cw-lb-table td {
    padding: 8px 10px;
    text-align: left;
    border-bottom: 1px solid var(--ci-border, var(--border-color-primary));
    vertical-align: middle;
}
.cw-lb-table th {
    background: var(--ci-surface-muted, var(--background-fill-secondary));
    color: var(--ci-text-secondary, var(--body-text-color));
    font-size: 0.75rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.03em;
    white-space: nowrap;
}
.cw-lb-table tbody tr:last-child td {
    border-bottom: none;
}
.cw-lb-table tbody tr:hover td {
    background: var(--ci-row-hover, var(--background-fill-secondary));
}
.cw-lb-row-self td {
    background: var(--ci-accent-soft, var(--background-fill-secondary));
    font-weight: 700;
}
.cw-lb-col-num {
    text-align: right;
    white-space: nowrap;
}
.cw-lb-col-rank {
    width: 64px;
    white-space: nowrap;
}
.cw-lb-rank-pill {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 34px;
    padding: 2px 7px;
    border-radius: 999px;
    font-size: 0.76rem;
    font-weight: 800;
    border: 1px solid var(--ci-border, var(--border-color-primary));
    background: var(--ci-surface-muted, var(--background-fill-secondary));
    color: var(--ci-text-heading, var(--body-text-color));
}
.cw-lb-rank-top {
    background: var(--ci-accent-soft, var(--background-fill-secondary));
    color: var(--ci-accent-text, var(--body-text-color));
    border-color: var(--ci-accent-border, var(--border-color-primary));
}
.cw-lb-footer {
    font-size: 0.76rem;
    color: var(--ci-text-muted, var(--body-text-color-subdued));
    line-height: 1.4;
}
@media (max-width: 900px) {
    .cw-lb-kpi-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .cw-lb-table th,
    .cw-lb-table td {
        padding: 7px 8px;
        font-size: 0.8rem;
    }
}
@media (max-width: 640px) {
    .cw-lb-kpi-grid {
        grid-template-columns: 1fr;
    }
}
@media (max-width: 520px) {
    .cw-lb-panel {
        padding: 12px;
    }
    .cw-lb-kpi-grid {
        grid-template-columns: 1fr;
    }
}
"""

_LEADERBOARD_METRIC_META = {
    "xp": ("XP / Pangkat", "XP"),
    "streak": ("Streak Aktif", "Hari"),
    "missions": ("Total Misi Selesai", "Misi"),
}


def _render_leaderboard_placeholder_html() -> str:
    return (
        '<div class="cw-lb-panel cw-lb-empty">'
        '<div class="cw-lb-title">Papan Peringkat Prestasi (On-Demand)</div>'
        '<div class="cw-lb-sub">'
        'Pilih metrik lalu klik <strong>Perbarui Peringkat</strong> untuk memuat Top-10 pekerja '
        'aktif secara anonim (ter-masking) tanpa lock maupun penulisan file.'
        '</div>'
        '</div>'
    )


def _render_worker_leaderboard_html(board: dict) -> str:
    """Render HTML aman papan peringkat pekerja anonim/ter-masking."""
    if not isinstance(board, dict):
        return (
            '<div class="cw-lb-panel cw-lb-empty">'
            '<div class="cw-lb-title">Papan Peringkat Tidak Tersedia</div>'
            '<div class="cw-lb-sub">Data peringkat sementara tidak dapat dimuat.</div>'
            '</div>'
        )

    metric = str(board.get("metric") or "xp")
    metric_label, metric_unit = _LEADERBOARD_METRIC_META.get(metric, _LEADERBOARD_METRIC_META["xp"])
    esc_metric_label = html.escape(metric_label, quote=True)
    esc_metric_unit = html.escape(metric_unit, quote=True)

    notices = []
    if board.get("metric_fallback"):
        notices.append(
            '<div class="cw-lb-alert cw-lb-alert-warn">'
            'Metrik yang diminta tidak dikenal atau dibatasi; menampilkan fallback aman '
            '<strong>XP / Pangkat</strong>.'
            '</div>'
        )

    if board.get("storage_error"):
        return (
            '<div class="cw-lb-panel cw-lb-empty">'
            + "".join(notices)
            + '<div class="cw-lb-title">Papan Peringkat Tidak Tersedia</div>'
            '<div class="cw-lb-sub">'
            'Berkas profil pekerja gagal dibaca atau rusak. Tidak ada berkas yang diubah.'
            '</div>'
            '</div>'
        )

    entries = board.get("entries") if isinstance(board.get("entries"), list) else []
    total_ranked = board.get("total_ranked_workers")
    if type(total_ranked) is not int or total_ranked < 0:
        total_ranked = len(entries)

    if board.get("self_suspended"):
        notices.append(
            '<div class="cw-lb-alert cw-lb-alert-danger">'
            'Akun Anda saat ini berstatus <strong>ditangguhkan (suspended)</strong> sehingga '
            'dikecualikan dari daftar peringkat pekerja.'
            '</div>'
        )

    if total_ranked == 0 or not entries:
        return (
            '<div class="cw-lb-panel cw-lb-empty">'
            + "".join(notices)
            + '<div class="cw-lb-head">'
            '<div>'
            f'<div class="cw-lb-title">Papan Peringkat · {esc_metric_label}</div>'
            '<div class="cw-lb-sub">Belum ada pekerja aktif yang dapat diperingkatkan.</div>'
            '</div>'
            '<span class="cw-lb-badge">Read-Only · Anonim</span>'
            '</div>'
            '<div class="cw-lb-footer">'
            'Perlindungan privasi: nama pekerja lain selalu ter-masking, akun suspended dikecualikan, '
            'dan data finansial tidak pernah dibaca atau ditampilkan.'
            '</div>'
            '</div>'
        )

    # Kartu "Posisi Anda"
    self_rank = board.get("self_rank")
    self_value = board.get("self_value")
    gap_to_next = board.get("gap_to_next_rank")
    self_level = board.get("self_rank_level")
    self_title = str(board.get("self_rank_title") or "")

    if board.get("self_suspended"):
        self_card_html = (
            '<div class="cw-lb-self-card">'
            '<div class="cw-lb-head">'
            '<div class="cw-lb-title">Posisi Anda</div>'
            '<span class="cw-lb-badge cw-lb-badge-danger">Dikecualikan (Suspended)</span>'
            '</div>'
            '<div class="cw-lb-sub">Akun yang ditangguhkan tidak masuk ke dalam peringkat aktif.</div>'
            '</div>'
        )
    elif type(self_rank) is int and self_rank >= 1 and type(self_value) is int:
        rank_badge = f"#{self_rank} dari {total_ranked}"
        if self_rank == 1:
            gap_text = "Peringkat #1 (Tertinggi)"
            gap_class = "cw-lb-badge cw-lb-badge-success"
            gap_badge_text = "Memimpin"
        else:
            safe_gap = gap_to_next if type(gap_to_next) is int and gap_to_next >= 0 else 0
            gap_text = f"+{safe_gap:,} {esc_metric_unit}".replace(",", ".")
            gap_class = "cw-lb-badge cw-lb-badge-accent"
            gap_badge_text = "Mengejar Peringkat"
        rank_meta = (
            f"Lv.{self_level} {html.escape(self_title, quote=True)}"
            if type(self_level) is int and self_title
            else "-"
        )
        fmt_self_val = f"{self_value:,} {esc_metric_unit}".replace(",", ".")
        self_card_html = (
            '<div class="cw-lb-self-card">'
            '<div class="cw-lb-head">'
            '<div class="cw-lb-title">Posisi Anda</div>'
            f'<span class="{gap_class}">{html.escape(gap_badge_text, quote=True)}</span>'
            '</div>'
            '<div class="cw-lb-kpi-grid">'
            '<div class="cw-lb-kpi">'
            '<div class="cw-lb-kpi-label">Peringkat Saat Ini</div>'
            f'<div class="cw-lb-kpi-val">{html.escape(rank_badge, quote=True)}</div>'
            '</div>'
            '<div class="cw-lb-kpi">'
            f'<div class="cw-lb-kpi-label">Nilai {esc_metric_label}</div>'
            f'<div class="cw-lb-kpi-val">{fmt_self_val}</div>'
            '</div>'
            '<div class="cw-lb-kpi">'
            '<div class="cw-lb-kpi-label">Selisih ke Peringkat Atas</div>'
            f'<div class="cw-lb-kpi-val">{gap_text}</div>'
            '</div>'
            '<div class="cw-lb-kpi">'
            '<div class="cw-lb-kpi-label">Pangkat Karier</div>'
            f'<div class="cw-lb-kpi-val">{rank_meta}</div>'
            '</div>'
            '</div>'
            '</div>'
        )
    else:
        self_card_html = (
            '<div class="cw-lb-self-card">'
            '<div class="cw-lb-head">'
            '<div class="cw-lb-title">Posisi Anda</div>'
            '<span class="cw-lb-badge">Belum Terperingkat</span>'
            '</div>'
            '<div class="cw-lb-sub">'
            'Selesaikan misi atau login sebagai pekerja aktif untuk melihat peringkat pribadi Anda.'
            '</div>'
            '</div>'
        )

    rows_html = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        r_num = item.get("rank")
        if type(r_num) is not int or r_num < 1:
            continue
        is_self = bool(item.get("is_self"))
        row_cls = "cw-lb-row-self" if is_self else ""
        rank_cls = "cw-lb-rank-pill cw-lb-rank-top" if r_num <= 3 else "cw-lb-rank-pill"
        display_label = "Anda" if is_self else str(item.get("label") or "***")
        esc_label = html.escape(display_label, quote=True)
        self_pill = ' <span class="cw-lb-badge cw-lb-badge-accent">Anda</span>' if is_self else ""
        lvl = item.get("rank_level")
        r_title = str(item.get("rank_title") or "")
        esc_rank_str = (
            f"Lv.{lvl} {html.escape(r_title, quote=True)}"
            if type(lvl) is int and r_title
            else "-"
        )
        xp_val = item.get("xp") if type(item.get("xp")) is int and item.get("xp") >= 0 else 0
        streak_val = item.get("streak_days") if type(item.get("streak_days")) is int and item.get("streak_days") >= 0 else 0
        missions_val = item.get("missions_total") if type(item.get("missions_total")) is int and item.get("missions_total") >= 0 else 0
        main_val = item.get("value") if type(item.get("value")) is int and item.get("value") >= 0 else 0
        fmt_main = f"{main_val:,} {esc_metric_unit}".replace(",", ".")
        fmt_xp = f"{xp_val:,}".replace(",", ".")
        fmt_streak = f"{streak_val:,} hr".replace(",", ".")
        fmt_missions = f"{missions_val:,}".replace(",", ".")
        label_cell = esc_label if not is_self else f"Pekerja{self_pill}"

        rows_html.append(
            f'<tr class="{row_cls}">'
            f'<td class="cw-lb-col-rank"><span class="{rank_cls}">#{r_num}</span></td>'
            f'<td>{label_cell}</td>'
            f'<td>{esc_rank_str}</td>'
            f'<td class="cw-lb-col-num"><strong>{fmt_main}</strong></td>'
            f'<td class="cw-lb-col-num">{fmt_xp}</td>'
            f'<td class="cw-lb-col-num">{fmt_streak}</td>'
            f'<td class="cw-lb-col-num">{fmt_missions}</td>'
            '</tr>'
        )

    table_html = (
        '<div class="cw-lb-table-wrap">'
        '<table class="cw-lb-table">'
        '<thead><tr>'
        '<th class="cw-lb-col-rank">Rank</th>'
        '<th>Pekerja</th>'
        '<th>Pangkat</th>'
        f'<th class="cw-lb-col-num">{esc_metric_label}</th>'
        '<th class="cw-lb-col-num">XP</th>'
        '<th class="cw-lb-col-num">Streak</th>'
        '<th class="cw-lb-col-num">Misi</th>'
        '</tr></thead>'
        f'<tbody>{"".join(rows_html)}</tbody>'
        '</table>'
        '</div>'
    )

    shown_count = len(rows_html)
    return (
        '<div class="cw-lb-panel">'
        + "".join(notices)
        + '<div class="cw-lb-head">'
        '<div>'
        f'<div class="cw-lb-title">Top-{shown_count} Pekerja · {esc_metric_label}</div>'
        f'<div class="cw-lb-sub">Menampilkan {shown_count} dari {total_ranked} pekerja aktif (akun suspended dikecualikan).</div>'
        '</div>'
        '<span class="cw-lb-badge">Read-Only · Anonim</span>'
        '</div>'
        + self_card_html
        + table_html
        + '<div class="cw-lb-footer">'
        'Perlindungan privasi ketat: username pekerja lain selalu disamarkan (ter-masking). '
        'Peringkat hanya memakai prestasi non-finansial (XP, streak, dan total misi selesai) '
        'tanpa saldo Coin, nomor rekening, atau data kartu.'
        '</div>'
        '</div>'
    )


def handle_worker_leaderboard_refresh(token: str, metric: str = "xp") -> str:
    """Callback on-demand papan peringkat pekerja (100% read-only, tanpa lock/tulis)."""
    worker_username = work_service.resolve_worker_username_readonly(token)
    board = work_service.get_worker_leaderboard_readonly(worker_username, metric=metric, limit=10)
    return _render_worker_leaderboard_html(board)


# ═══════════════════════════════════════════════════════════════
# ANTARMUKA CELESTE WORK HUB
# ═══════════════════════════════════════════════════════════════

_WORK_THEME_STYLE = """
html[data-work-theme] #work-theme-choice {
    display: inline-flex; align-items: center; gap: .45rem; flex-wrap: wrap;
    max-width: 100%; color: var(--ci-text-secondary); font-size: .84rem; font-weight: 600;
}
html[data-work-theme] #work-theme-select {
    max-width: 100%; min-height: 2.25rem; padding: .3rem .55rem;
    background: var(--ci-input-bg); color: var(--ci-text);
    border: 1px solid var(--ci-input-border); border-radius: var(--ci-radius-sm);
}
@media (max-width: 900px) {
    html[data-work-theme] .ci-topbar .ci-nav-actions { flex: 1 1 100%; min-width: 0; gap: .5rem; }
}
@media (max-width: 520px) {
    html[data-work-theme] #work-theme-choice { flex: 1 1 100%; width: 100%; justify-content: space-between; }
    html[data-work-theme] #work-theme-select { flex: 1 1 140px; min-width: 0; }
}

html[data-work-theme="modern"] {
    --work-bg: #090e1a; --work-card: #101828; --work-raised: #172238;
    --work-border: #33445e; --work-accent: #60a5fa; --work-radius: 12px;
    --work-text: #ecf4ff; --work-muted: #b3c4db;
}
html[data-work-theme="old"] {
    --work-bg: #211b15; --work-card: #282018; --work-raised: #382d20;
    --work-border: #8f6e3f; --work-accent: #e9bc7a; --work-radius: 4px;
    --work-text: #f8ead3; --work-muted: #d4bea2;
    --work-texture: repeating-linear-gradient(0deg, #b68d4c12 0 1px, transparent 1px 5px);
}
html[data-work-theme="cyberpunk"] {
    --work-bg: #04070d; --work-card: #0b111d; --work-raised: #101828;
    --work-border: #1e2e44; --work-accent: #22d3ee; --work-radius: 2px;
    --work-text: #e9f7ff; --work-muted: #a6bdd3;
    --work-texture: repeating-linear-gradient(90deg, #00d4e60a 0 1px, transparent 1px 32px);
}
html[data-work-theme="steampunk"] {
    --work-bg: #0e1012; --work-card: #1b1c1d; --work-raised: #29231f;
    --work-border: #776051; --work-accent: #d96f32; --work-radius: 5px;
    --work-text: #fbebd9; --work-muted: #cfbfb0;
    --work-texture: repeating-linear-gradient(0deg, #d8a43e0d 0 1px, transparent 1px 4px);
}
html[data-work-theme="solarpunk"] {
    --work-bg: #071713; --work-card: #0d2922; --work-raised: #17372c;
    --work-border: rgba(224,180,76,0.42); --work-accent: #f3cb6c; --work-radius: 14px;
    --work-text: #f0faef; --work-muted: #bbd8cb;
    --work-texture: repeating-linear-gradient(60deg, #69d5b211 0 1px, transparent 1px 40px);
}

html[data-work-theme]:not([data-work-theme="default"]),
html[data-work-theme]:not([data-work-theme="default"]) .gradio-container {
    color-scheme: dark !important;
    --ci-bg: var(--work-bg); --ci-topbar-bg: var(--work-card);
    --ci-surface: var(--work-card); --ci-surface-subtle: var(--work-bg);
    --ci-surface-elevated: var(--work-raised); --ci-surface-muted: var(--work-raised);
    --ci-surface-hover: var(--work-raised); --ci-row-hover: var(--work-raised);
    --ci-input-bg: var(--work-bg); --ci-input-border: var(--work-border);
    --ci-border: var(--work-border); --ci-border-strong: var(--work-border);
    --ci-text: var(--work-text); --ci-text-heading: var(--work-text);
    --ci-text-secondary: var(--work-muted); --ci-text-muted: var(--work-muted);
    --ci-placeholder: var(--work-muted); --ci-btn-sec-text: var(--work-text);
    --ci-btn-sec-bg: var(--work-card); --ci-btn-sec-hover: var(--work-raised);
    --ci-btn-sec-border: var(--work-border); --ci-pw-hover-bg: var(--work-raised);
    --ci-accent: var(--work-accent); --ci-accent-hover: var(--work-accent);
    --ci-accent-text: var(--work-accent); --ci-accent-border: var(--work-border);
    --ci-accent-soft: var(--work-raised); --ci-accent-ring: var(--work-accent);
    --ci-tab-hover-bg: var(--work-raised); --ci-tab-active-bg: var(--work-card);
    --ci-scroll-track: var(--work-bg); --ci-scroll-thumb: var(--work-border);
    --ci-scroll-thumb-hover: var(--work-muted); --ci-track-bg: var(--work-raised);
    --ci-radius-sm: min(var(--work-radius), 8px);
    --ci-radius-md: var(--work-radius); --ci-radius-lg: var(--work-radius);
    --cw-violet: #c4b5fd; --cw-violet-soft: #2d2240; --cw-violet-border: #755b9c;
    --cw-gold-bright: #ffdb83; --ci-job-reward: #a5efd5;
    --ci-success-bg: #12392c; --ci-success-text: #a5efd5; --ci-success-border: #387d64;
    --ci-warn-bg: #3d2e16; --ci-warn-text: #ffe0a2; --ci-warn-strong: #fff0c8; --ci-warn-border: #ba853b;
    --ci-danger-bg: #3b1b22; --ci-danger-text: #ffc4ca; --ci-danger-border: #a5555d;
    --ci-purple-bg: #2d2240; --ci-purple-text: #ddc9fc; --ci-purple-border: #755b9c;
    --ci-shadow-sm: none; --ci-shadow-md: 0 4px 12px #0005;
    --ci-shadow-pop: 0 6px 14px #0007;
    --body-background-fill: var(--work-bg); --body-text-color: var(--work-text);
    --body-text-color-subdued: var(--work-muted);
    --block-background-fill: var(--work-card); --block-border-color: var(--work-border);
    --block-radius: var(--work-radius); --border-color-primary: var(--work-border);
    --background-fill-primary: var(--work-card); --background-fill-secondary: var(--work-raised);
    --input-background-fill: var(--work-bg); --input-border-color: var(--work-border);
    --input-placeholder-color: var(--work-muted); --input-radius: var(--ci-radius-sm);
    --table-even-background-fill: var(--work-card); --table-odd-background-fill: var(--work-raised);
    --table-border-color: var(--work-border); --table-row-focus: var(--work-raised);
    --slider-color: var(--work-accent); --link-text-color: var(--work-accent);
    --link-text-color-visited: var(--work-accent); --link-text-color-hover: var(--work-text);
}
html[data-work-theme]:not([data-work-theme="default"]),
html[data-work-theme]:not([data-work-theme="default"]) body {
    background-color: var(--work-bg) !important;
    background-image: var(--work-texture, none) !important;
    background-attachment: scroll !important;
}
html[data-work-theme]:not([data-work-theme="default"]) .ci-topbar {
    backdrop-filter: none; -webkit-backdrop-filter: none;
}
html[data-work-theme]:not([data-work-theme="default"]) .gradio-container
    :is(button.primary, .cw-coin-dialog-actions button[data-coin-event="submit"]) {
    color: var(--work-bg) !important;
}
html[data-work-theme]:not([data-work-theme="default"]) .cw-shell {
    font-variant-numeric: tabular-nums;
}
html[data-work-theme]:not([data-work-theme="default"]) .cw-shell :is(.cw-stat-card, .cw-job-card,
    .cw-badge-card, .cw-ctrl-card, .cw-pool-audit-wrap, .cw-coin-panel, .cw-inbox-card) {
    border-radius: var(--work-radius) !important;
}
html[data-work-theme]:not([data-work-theme="default"]) .cw-coin-risk.high {
    background: #482718 !important; color: #ffc199 !important; border-color: #c97546 !important;
}
html[data-work-theme]:not([data-work-theme="default"]) :is(.cw-coin-dialog, .cw-inbox-drawer)::backdrop {
    background: rgba(2,6,23,0.72) !important;
}
html[data-work-theme="old"] :is(.ci-brand-name, .ci-auth-title, .cw-stat-label, .cw-coin-panel h3,
    .cw-inbox-heading h2, .prose h1, .prose h2, .prose h3, .prose h4,
    .gradio-container label > span, .label-wrap span) {
    font-family: "Palatino Linotype", "Book Antiqua", Palatino, Georgia, serif;
}
html[data-work-theme="old"] .ci-topbar { border: 3px double #b68d4c; }
html[data-work-theme="steampunk"] .ci-topbar { border: 2px solid #d8a43e; }
html[data-work-theme="steampunk"] .ci-brand-tag { border-color: #3fa38d; color: #a2e4d5 !important; }
html[data-work-theme="solarpunk"] .ci-topbar { box-shadow: inset 0 1px rgba(255,238,178,0.35); }
html[data-work-theme="solarpunk"] .ci-brand-tag { color: #81e0c3 !important; }

@media (prefers-reduced-motion: reduce) {
    html[data-work-theme], html[data-work-theme] body,
    html[data-work-theme] .gradio-container *,
    html[data-work-theme] .gradio-container *::before,
    html[data-work-theme] .gradio-container *::after {
        transition: none !important; animation-duration: .001ms !important;
        animation-iteration-count: 1 !important; scroll-behavior: auto !important;
    }
    html[data-work-theme] .cw-confetti-layer { display: none; }
}
"""

_WORK_THEME_JS = """
(() => {
if (typeof window.__ciWorkThemeCleanup === 'function') {
    try { window.__ciWorkThemeCleanup(); } catch {}
}
const root = document.documentElement;
const styleKey = 'celeste_work_theme_style';
const systemKey = 'celeste_work_follow_system';
const sharedKey = 'celeste_theme_mode';
const styles = ['default', 'modern', 'old', 'cyberpunk', 'steampunk', 'solarpunk'];
const systemScheme = window.matchMedia('(prefers-color-scheme: dark)');
let followsSystem = false;
let sharedMode = root.getAttribute('data-ci-theme') === 'light' ? 'light' : 'dark';

// Local display changes never write the shared light/dark preference.
function applyBaseMode(mode) {
    const dark = mode === 'dark';
    const background = dark ? '#0b1120' : '#f4f6f9';
    root.setAttribute('data-ci-theme', mode);
    root.style.colorScheme = mode;
    root.style.backgroundColor = background;
    document.body.style.backgroundColor = background;
    for (const node of [root, document.body, element.closest('.gradio-container')]) {
        node?.classList.toggle('dark', dark);
    }
}

function syncSystemMode() {
    if (!followsSystem) return;
    const mode = systemScheme.matches ? 'dark' : 'light';
    if (root.getAttribute('data-ci-theme') !== mode) applyBaseMode(mode);
}

const themeObserver = new MutationObserver(syncSystemMode);

// Saving portal settings can replace the topbar's HTML.
function syncThemeSelect() {
    const select = element.querySelector('#work-theme-select');
    const choice = followsSystem ? 'system' : root.getAttribute('data-work-theme');
    if (select && select.value !== choice) select.value = choice;
}

function applyChoice(choice) {
    if (followsSystem) {
        themeObserver.disconnect();
        applyBaseMode(sharedMode);
    }
    followsSystem = choice === 'system';
    const style = styles.includes(choice) ? choice : 'default';
    root.setAttribute('data-work-theme', style);
    syncThemeSelect();
    if (followsSystem) {
        sharedMode = root.getAttribute('data-ci-theme') === 'light' ? 'light' : 'dark';
        syncSystemMode();
        themeObserver.observe(root, {attributeFilter: ['data-ci-theme']});
    }
}

let initialChoice = 'default';
try {
    const saved = localStorage.getItem(styleKey);
    if (styles.includes(saved)) initialChoice = saved;
    if (saved === 'default' && localStorage.getItem(systemKey) === '1') initialChoice = 'system';
} catch {
    initialChoice = 'default';
}
applyChoice(initialChoice);

const selectObserver = new MutationObserver(syncThemeSelect);
selectObserver.observe(element, {childList: true, subtree: true});
const handleChange = (event) => {
    if (event.target.id !== 'work-theme-select') return;
    applyChoice(event.target.value);
    try {
        localStorage.setItem(styleKey, root.getAttribute('data-work-theme'));
        localStorage.setItem(systemKey, followsSystem ? '1' : '0');
    } catch {}
};
const handleClick = (event) => {
    if (!followsSystem || !event.target.closest?.('[data-ci-theme-toggle]')) return;
    // Let the existing delegated handler toggle from the currently displayed mode.
    followsSystem = false;
    themeObserver.disconnect();
    syncThemeSelect();
    try { localStorage.setItem(systemKey, '0'); } catch {}
};
const handleStorage = (event) => {
    if (event.key === sharedKey && (event.newValue === 'light' || event.newValue === 'dark')) {
        sharedMode = event.newValue;
    }
};
element.addEventListener('change', handleChange);
element.addEventListener('click', handleClick);
systemScheme.addEventListener('change', syncSystemMode);
window.addEventListener('storage', handleStorage);

window.__ciWorkThemeCleanup = () => {
    themeObserver.disconnect();
    selectObserver.disconnect();
    element.removeEventListener?.('change', handleChange);
    element.removeEventListener?.('click', handleClick);
    systemScheme.removeEventListener?.('change', syncSystemMode);
    window.removeEventListener?.('storage', handleStorage);
};
})();
"""

_init_settings = get_work_settings()
_init_economy = get_work_mission_economy(_init_settings)

_RACE_ASSETS = Path(__file__).with_name("assets")
_RACE_CSS = (_RACE_ASSETS / "work_race.css").read_text(encoding="utf-8")
_RACE_JS = (_RACE_ASSETS / "work_race.js").read_text(encoding="utf-8")
_RACE_BALANCE_CSS = """
#cw-worker-stats .cw-coin-hero .cw-stat-value { position: relative; }
#cw-worker-stats[data-race-running] .cw-coin-hero .cw-stat-value { visibility: hidden; }
#cw-worker-stats[data-race-running] .cw-coin-hero .cw-stat-value::before {
    position: absolute;
    inset: 0;
    content: var(--race-held-balance);
    visibility: visible;
    white-space: nowrap;
}
@media (max-width: 680px) {
    .gradio-container .cw-race-tab { padding-inline: 0 !important; }
}
"""


def _worker_race_html():
    colors = "".join(
        f'<label class="cw-race-color"><input type="radio" name="race-color" value="{color}"'
        f'{" checked" if index == 0 else ""}><span><i data-lane="{color}"></i>{label}</span></label>'
        for index, (color, label) in enumerate(RACE_LANES.items())
    )
    lanes = "".join(f'<span><i data-lane="{color}"></i>{label}</span>' for color, label in RACE_LANES.items())
    return f"""
        <section class="cw-race" data-race-view="worker" data-phase="idle">
            <div class="cw-race-heading">
                <div>
                    <h2>Balap Warna</h2>
                    <p>Pilih warna yang akan finis pertama.</p>
                </div>
                <div class="cw-race-balance">
                    <span>Saldo Celeste Coin</span>
                    <strong data-race-balance>—</strong>
                </div>
            </div>
            <div class="cw-race-layout">
                <div class="cw-race-track" aria-label="Lintasan balapan">
                    <div class="cw-race-flags" aria-hidden="true"><span>START</span><span>FINISH</span></div>
                    <div class="cw-race-lanes" aria-hidden="true">{lanes}</div>
                    <canvas aria-hidden="true"></canvas>
                </div>
                <form class="cw-race-form">
                    <fieldset disabled>
                        <legend>Pilihan warna</legend>
                        <div class="cw-race-colors">{colors}</div>
                        <label class="cw-race-field">Nominal Celeste Coin
                            <select name="amount"><option value="">Memuat…</option></select>
                        </label>
                        <p class="cw-race-payout" data-race-payout>Hadiah menang —</p>
                        <p class="cw-race-pool-hint" data-race-pool-hint hidden role="status"></p>
                        <button class="cw-race-primary" type="submit">Mulai Balapan</button>
                    </fieldset>
                </form>
            </div>
            <div class="cw-race-result" role="status" aria-live="polite" aria-atomic="true">
                <strong data-race-result>Siap di garis START</strong>
                <span data-race-detail>Pilih warna dan nominal untuk mulai.</span>
            </div>
        </section>
    """


def _admin_race_html():
    modes = "".join(f'<option value="{mode}">{label}</option>' for mode, label in RACE_MODES.items())
    colors = "".join(f'<option value="{color}">{label}</option>' for color, label in RACE_LANES.items())
    return f"""
        <section class="cw-race" data-race-view="admin">
            <div class="cw-race-heading"><h2>Pengaturan Balap Warna</h2></div>
            <div class="cw-race-mode" data-mode="random" role="status">
                <span>Mode aktif</span>
                <strong data-race-mode>Memuat…</strong>
            </div>
            <section class="cw-race-pool" aria-label="Kas Balap Warna">
                <div class="cw-race-pool-metrics">
                    <div class="cw-race-pool-metric">
                        <span>Saldo Kas Balap Warna</span>
                        <strong data-race-pool-balance>—</strong>
                    </div>
                    <div class="cw-race-pool-metric">
                        <span>Saldo Kas Utama /work</span>
                        <strong data-race-main-pool-balance>—</strong>
                    </div>
                    <div class="cw-race-pool-metric cw-race-pool-metric-wide">
                        <span>Ringkasan Ronde</span>
                        <small data-race-pool-summary>Masuk — · Keluar — · Bersih —</small>
                    </div>
                </div>
                <p class="cw-race-pool-warning" data-race-pool-warning hidden role="alert"></p>
                <div class="cw-race-pool-forms">
                    <form class="cw-race-pool-form" data-race-pool-form="top_up">
                        <label class="cw-race-field">Top-Up dari Kas Utama (Coin)
                            <input type="number" name="amount" min="1" step="1" inputmode="numeric" placeholder="Mis. 100" required>
                        </label>
                        <button class="cw-race-primary" type="submit">Top-Up</button>
                    </form>
                    <form class="cw-race-pool-form" data-race-pool-form="withdraw">
                        <label class="cw-race-field">Tarik ke Kas Utama (Coin)
                            <input type="number" name="amount" min="1" step="1" inputmode="numeric" placeholder="Mis. 50" required>
                        </label>
                        <button type="submit">Tarik</button>
                    </form>
                </div>
                <p class="cw-race-pool-status" data-race-pool-status role="status" aria-live="polite"></p>
            </section>
            <form class="cw-race-admin">
                <fieldset disabled>
                    <div class="cw-race-admin-grid">
                        <div class="cw-race-admin-card">
                            <h3>Nominal Celeste Coin</h3>
                            <ul class="cw-race-options" aria-label="Daftar nominal Celeste Coin"></ul>
                            <div class="cw-race-add">
                                <label class="cw-race-field">Nominal baru
                                    <input type="number" name="new_amount" min="1" max="{MAX_DENOMINATION}" step="1" inputmode="numeric">
                                </label>
                                <button type="button" data-race-add>Tambah</button>
                            </div>
                        </div>
                        <div class="cw-race-admin-card cw-race-admin-fields">
                            <label class="cw-race-field">Pengali hadiah
                                <input type="number" name="multiplier" min="1" max="{MAX_PAYOUT_MULTIPLIER}" step="1" required>
                            </label>
                            <label class="cw-race-field">Mode pemenang
                                <select name="mode">{modes}</select>
                            </label>
                            <label class="cw-race-field">Warna pemenang
                                <select name="winner" disabled>{colors}</select>
                            </label>
                        </div>
                    </div>
                    <div class="cw-race-actions">
                        <button class="cw-race-primary" type="submit">Simpan Pengaturan</button>
                        <button type="button" data-race-reload>Muat Ulang</button>
                    </div>
                </fieldset>
                <p class="cw-race-admin-status" role="status" aria-live="polite"></p>
            </form>
        </section>
    """


def _refresh_worker_after_race(token, bet, package_id):
    ok, _, snapshot = get_worker_snapshot(token)
    return _worker_values(snapshot, bet, package_id) if ok else tuple(gr.skip() for _ in worker_outputs)


_SHOOTER_CSS = (_RACE_ASSETS / "work_shooter.css").read_text(encoding="utf-8")
_SHOOTER_JS = (_RACE_ASSETS / "work_shooter.js").read_text(encoding="utf-8")
_SHOOTER_TAB_CSS = """
@media (max-width: 680px) {
    .gradio-container .cw-shooter-tab { padding-inline: 0 !important; }
}
"""
_SHOOTER_FIELD_LABELS = (
    ("entry_cost", "Biaya Masuk (Coin)"),
    ("stage_reward", "Hadiah / Stage (Coin)"),
    ("boss_reward", "Bonus Boss (Coin)"),
    ("stage_count", "Jumlah Stage"),
    ("stage_seconds", "Waktu Spawn Gelombang (dtk)"),
    ("mobs_per_stage", "Mob / Stage"),
    ("boss_mobs_count", "Mob Fase Boss"),
    ("boss_hp", "HP Boss"),
    ("barrier_hp", "Batas HP Benteng"),
    ("barrier_repair_amount", "Pemulihan Benteng (HP)"),
)


def _worker_shooter_html():
    cards = "".join(
        f"""
        <article class="cw-sh-card" data-sh-card="{diff}" data-diff="{diff}">
            <div class="cw-sh-card-head">
                <h3>{SHOOTER_DIFFICULTY_LABELS[diff]}</h3>
                <span class="cw-sh-badge" data-sh-badge data-state="off">Memuat…</span>
            </div>
            <div class="cw-sh-entry">
                <span>Biaya Masuk</span>
                <strong data-sh-entry>—</strong>
            </div>
            <dl class="cw-sh-specs">
                <dt>Jumlah stage</dt><dd data-sh-stages>—</dd>
                <dt>Gelombang / stage</dt><dd data-sh-duration>—</dd>
                <dt>Hadiah / stage</dt><dd data-sh-stage-reward>—</dd>
                <dt>Bonus Boss</dt><dd data-sh-boss-reward>—</dd>
            </dl>
            <div class="cw-sh-max-reward">
                <span>Total Hadiah Maks</span>
                <strong data-sh-max-reward>—</strong>
            </div>
            <p class="cw-sh-card-reason" data-sh-reason>Menunggu status arena…</p>
            <button class="cw-sh-primary" type="button" data-sh-start disabled>Memuat…</button>
        </article>
        """
        for diff in SHOOTER_DIFFICULTIES
    )
    return f"""
        <section class="cw-shooter" data-shooter-view="worker" data-phase="lobby">
            <div class="cw-sh-heading">
                <div>
                    <h2>Pertahanan Benteng</h2>
                    <p>Bertahan dari gelombang musuh, pilih upgrade antar stage, lalu kalahkan Boss.</p>
                </div>
                <div class="cw-sh-heading-side">
                    <button class="cw-sh-sfx-btn" type="button" data-sh-sfx-toggle data-muted="false" aria-pressed="false" aria-label="Matikan suara efek">
                        <svg class="cw-sh-sfx-icon" data-sh-sfx-icon-on viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                            <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon>
                            <path d="M15.54 8.46a5 5 0 0 1 0 7.07"></path>
                            <path d="M19.07 4.93a10 10 0 0 1 0 14.14"></path>
                        </svg>
                        <svg class="cw-sh-sfx-icon" data-sh-sfx-icon-off viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" hidden>
                            <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon>
                            <line x1="23" y1="9" x2="17" y2="15"></line>
                            <line x1="17" y1="9" x2="23" y2="15"></line>
                        </svg>
                        <span data-sh-sfx-label>Suara On</span>
                    </button>
                    <div class="cw-sh-balance">
                        <span>Saldo Celeste Coin</span>
                        <strong data-sh-balance>—</strong>
                    </div>
                </div>
            </div>
            <p class="cw-sh-notice" data-sh-notice hidden role="status" aria-live="polite"></p>
            <div data-sh-lobby>
                <section class="cw-sh-resume" data-sh-resume hidden aria-label="Ronde aktif">
                    <div class="cw-sh-resume-info">
                        <strong data-sh-resume-title>Ronde Aktif</strong>
                        <p data-sh-resume-desc>—</p>
                    </div>
                    <div class="cw-sh-resume-actions">
                        <button class="cw-sh-primary" type="button" data-sh-resume-btn>Lanjutkan</button>
                        <button class="cw-sh-danger-btn" type="button" data-sh-resume-abandon>Menyerah / Batalkan</button>
                    </div>
                    <div class="cw-sh-abandon-confirm" data-sh-resume-confirm hidden>
                        <span>Yakin ingin menyerah dan membatalkan ronde aktif ini? Hadiah partial yang sudah masuk tetap disimpan.</span>
                        <div>
                            <button class="cw-sh-danger-btn" type="button" data-sh-resume-confirm-yes>Ya, Batalkan</button>
                            <button type="button" data-sh-resume-confirm-no>Kembali</button>
                        </div>
                    </div>
                </section>
                <div class="cw-sh-cards">{cards}</div>
                <p class="cw-sh-tips">Kontrol: arahkan kursor mouse (desktop) atau tahan &amp; geser jari di arena (mobile) untuk membidik. Senjata menembak otomatis.</p>
            </div>
            <div class="cw-sh-arena-wrap" data-sh-arena hidden>
                <div class="cw-sh-hud">
                    <div class="cw-sh-hud-main">
                        <div class="cw-sh-hud-meta">
                            <span class="cw-sh-pill" data-sh-hud-diff>—</span>
                            <span class="cw-sh-pill" data-tone="weapon" data-sh-hud-weapon>Lv.0 · 1 peluru</span>
                            <span class="cw-sh-pill" data-tone="coin" data-sh-hud-earned>+0 Coin</span>
                        </div>
                        <div class="cw-sh-segments-wrap" data-sh-segments-wrap>
                            <div class="cw-sh-segments-label">
                                <span data-sh-stage-label>Stage 1/3 · 0/12 musuh</span>
                                <span data-sh-stage-timer>Sisa 12 musuh</span>
                            </div>
                            <div class="cw-sh-segments" data-sh-segments aria-label="Progres stage"></div>
                        </div>
                        <div class="cw-sh-bossbar-wrap" data-sh-bossbar-wrap hidden>
                            <div class="cw-sh-bossbar-label">
                                <span>BOSS</span>
                                <span data-sh-boss-hp-text>0 / 0 HP</span>
                            </div>
                            <div class="cw-sh-bossbar"><i data-sh-boss-fill></i></div>
                        </div>
                    </div>
                    <div class="cw-sh-hud-side">
                        <div class="cw-sh-hp-box" data-sh-hp-box>
                            <span>HP Benteng</span>
                            <strong data-sh-hp-value>—</strong>
                        </div>
                        <button type="button" data-sh-quit-btn>Menyerah</button>
                    </div>
                </div>
                <div class="cw-sh-inline-confirm" data-sh-quit-confirm hidden>
                    <span>Yakin ingin menyerah? Hadiah partial dari stage yang sudah lulus tetap masuk ke saldo Anda.</span>
                    <div>
                        <button class="cw-sh-danger-btn" type="button" data-sh-quit-confirm-yes>Ya, Menyerah</button>
                        <button type="button" data-sh-quit-confirm-no>Lanjut Main</button>
                    </div>
                </div>
                <div class="cw-sh-stage" data-sh-stage>
                    <canvas data-sh-canvas aria-label="Arena permainan Pertahanan Benteng"></canvas>
                    <span class="cw-sh-stage-hint" aria-hidden="true">Arahkan kursor / geser jari · Auto-Fire aktif</span>
                    <div class="cw-sh-overlay" data-sh-upgrade-overlay hidden role="dialog" aria-modal="true" aria-label="Pilihan upgrade antar stage">
                        <div class="cw-sh-modal">
                            <span class="cw-sh-reward-chip" data-sh-upgrade-reward>+0 Coin</span>
                            <h3 data-sh-upgrade-title>Stage Lulus! Pilih Upgrade</h3>
                            <p>Pilih satu peningkatan sebelum ronde berikutnya otomatis dimulai.</p>
                            <div class="cw-sh-upgrade-grid">
                                <button class="cw-sh-upgrade-btn" type="button" data-sh-upgrade-double data-choice="double_shot">
                                    <strong>Peluru Ganda</strong>
                                    <small data-sh-upgrade-double-meta>—</small>
                                    <span class="cw-sh-up-sub" data-sh-upgrade-double-sub>—</span>
                                </button>
                                <button class="cw-sh-upgrade-btn" type="button" data-sh-upgrade-repair data-choice="repair">
                                    <strong>Perbaikan Benteng</strong>
                                    <small data-sh-upgrade-repair-meta>—</small>
                                    <span class="cw-sh-up-sub" data-sh-upgrade-repair-sub>—</span>
                                </button>
                            </div>
                            <p class="cw-sh-notice" data-sh-upgrade-error data-kind="error" hidden role="alert"></p>
                        </div>
                    </div>
                    <div class="cw-sh-overlay" data-sh-retry-overlay hidden role="alertdialog" aria-label="Kendala koneksi">
                        <div class="cw-sh-modal">
                            <h3>Sinkronisasi Server Tertunda</h3>
                            <p data-sh-retry-msg>Gagal menghubungi server. Coba lagi untuk melanjutkan.</p>
                            <div class="cw-sh-modal-actions">
                                <button class="cw-sh-primary" type="button" data-sh-retry-btn>Coba Lagi</button>
                                <button class="cw-sh-secondary-dark" type="button" data-sh-retry-cancel>Kembali ke Lobi</button>
                            </div>
                        </div>
                    </div>
                    <div class="cw-sh-overlay" data-sh-result-overlay hidden role="dialog" aria-modal="true" aria-label="Hasil ronde">
                        <div class="cw-sh-modal" data-sh-result-modal data-outcome="victory">
                            <h3 data-sh-result-title>Hasil Ronde</h3>
                            <p data-sh-result-sub>—</p>
                            <div class="cw-sh-result-grid" data-sh-result-grid></div>
                            <div class="cw-sh-modal-actions">
                                <button class="cw-sh-primary" type="button" data-sh-result-lobby>Kembali ke Lobi</button>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
            <span class="cw-sh-sr" data-sh-announce role="status" aria-live="polite" aria-atomic="true"></span>
        </section>
    """


def _admin_shooter_html():
    diff_cards = []
    for diff in SHOOTER_DIFFICULTIES:
        fields_html = []
        for field_key, field_label in _SHOOTER_FIELD_LABELS:
            low, high = SHOOTER_CONFIG_BOUNDS[field_key]
            fields_html.append(
                f'<label class="cw-sh-field">{field_label}'
                f'<input type="number" data-field="{field_key}" min="{low}" max="{high}" step="1" inputmode="numeric" required>'
                f'</label>'
            )
        diff_cards.append(
            f"""
            <article class="cw-sh-diff-card" data-sh-admin-diff="{diff}" data-diff="{diff}">
                <div class="cw-sh-diff-head">
                    <h3>{SHOOTER_DIFFICULTY_LABELS[diff]}</h3>
                    <label class="cw-sh-toggle">
                        <input type="checkbox" data-field="enabled">
                        <span>Aktif</span>
                    </label>
                </div>
                <div class="cw-sh-fields-grid">{''.join(fields_html)}</div>
                <div class="cw-sh-max-preview">
                    <span>Pratinjau Hadiah Maks</span>
                    <strong data-sh-max-preview>—</strong>
                </div>
            </article>
            """
        )
    return f"""
        <section class="cw-shooter" data-shooter-view="admin">
            <div class="cw-sh-heading">
                <div>
                    <h2>Pengaturan Pertahanan Benteng</h2>
                    <p>Kelola kas terpisah, reservasi hadiah aktif, dan parameter 3 tingkat kesulitan.</p>
                </div>
            </div>
            <section class="cw-sh-pool-panel" aria-label="Kas Pertahanan Benteng">
                <div class="cw-sh-pool-metrics">
                    <div class="cw-sh-metric" data-tone="win">
                        <span>Saldo Kas Pertahanan Benteng</span>
                        <strong data-sh-pool-balance>—</strong>
                    </div>
                    <div class="cw-sh-metric" data-tone="warn">
                        <span>Dana Direservasi</span>
                        <strong data-sh-reserved-pool>—</strong>
                        <small data-sh-active-runs-count>0 ronde aktif</small>
                    </div>
                    <div class="cw-sh-metric" data-tone="shield">
                        <span>Kas Tersedia</span>
                        <strong data-sh-available-pool>—</strong>
                    </div>
                    <div class="cw-sh-metric">
                        <span>Saldo Kas Utama /work</span>
                        <strong data-sh-main-pool-balance>—</strong>
                    </div>
                </div>
                <div class="cw-sh-stats-grid">
                    <div class="cw-sh-stats-box">
                        <h4>Statistik Permainan</h4>
                        <p data-sh-game-stats>Masuk — · Keluar — · Bersih —</p>
                        <p data-sh-round-stats>Mulai — · Menang — · Kalah — · Batal — · Kedaluwarsa —</p>
                    </div>
                    <div class="cw-sh-stats-box">
                        <h4>Mutasi Modal Kas (Terpisah)</h4>
                        <p data-sh-transfer-stats>Total Top-Up — · Total Tarik —</p>
                    </div>
                </div>
                <p class="cw-sh-pool-warning" data-sh-pool-warning data-low="false" role="status">Memeriksa kecukupan kas arena…</p>
                <div class="cw-sh-pool-forms">
                    <form class="cw-sh-pool-form" data-sh-pool-form="topup">
                        <label class="cw-sh-field">Top-Up dari Kas Utama (Coin)
                            <input type="number" name="amount" min="1" step="1" inputmode="numeric" placeholder="Mis. 500" required>
                        </label>
                        <button class="cw-sh-primary" type="submit">Top-Up</button>
                    </form>
                    <form class="cw-sh-pool-form" data-sh-pool-form="withdraw">
                        <label class="cw-sh-field">Tarik ke Kas Utama (Coin)
                            <input type="number" name="amount" min="1" step="1" inputmode="numeric" placeholder="Mis. 200" required>
                        </label>
                        <button type="submit">Tarik</button>
                    </form>
                </div>
                <p class="cw-sh-pool-status" data-sh-pool-status role="status" aria-live="polite"></p>
            </section>
            <form class="cw-sh-admin-form" data-sh-admin-form>
                <fieldset disabled>
                    <div class="cw-sh-diff-grid">{''.join(diff_cards)}</div>
                    <div class="cw-sh-admin-actions">
                        <button class="cw-sh-primary" type="submit">Simpan Pengaturan</button>
                        <button type="button" data-sh-reload>Muat Ulang</button>
                        <span class="cw-sh-rev-tag" data-sh-revision>Revisi —</span>
                    </div>
                </fieldset>
                <p class="cw-sh-admin-status" data-sh-admin-status role="status" aria-live="polite"></p>
            </form>
        </section>
    """


def _refresh_worker_after_shooter(token, bet, package_id):
    ok, _, snapshot = get_worker_snapshot(token)
    return _worker_values(snapshot, bet, package_id) if ok else tuple(gr.skip() for _ in worker_outputs)


_TOWER_CSS = (_RACE_ASSETS / "work_tower.css").read_text(encoding="utf-8")
_TOWER_JS = (_RACE_ASSETS / "work_tower.js").read_text(encoding="utf-8")
_TOWER_TAB_CSS = """
@media (max-width: 680px) {
    .gradio-container .cw-tower-tab { padding-inline: 0 !important; }
}
"""


def _worker_tower_html():
    return """
        <section class="cw-tower" data-tower-view="worker" data-phase="lobby">
            <div class="cw-tw-heading">
                <div>
                    <h2>Menara Taktis</h2>
                    <p>Bangun formasi 4 jenis unit pada peta berliku prosedural, hadang 3 gelombang musuh, dan amankan bonus di tiap gelombang.</p>
                </div>
                <div class="cw-tw-heading-side">
                    <button class="cw-tw-sfx-btn" type="button" data-tw-sfx-toggle data-muted="false" aria-pressed="false" aria-label="Matikan suara efek">
                        <svg class="cw-tw-sfx-icon" data-tw-sfx-icon-on viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                            <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon>
                            <path d="M15.54 8.46a5 5 0 0 1 0 7.07"></path>
                            <path d="M19.07 4.93a10 10 0 0 1 0 14.14"></path>
                        </svg>
                        <svg class="cw-tw-sfx-icon" data-tw-sfx-icon-off viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" hidden>
                            <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon>
                            <line x1="23" y1="9" x2="17" y2="15"></line>
                            <line x1="17" y1="9" x2="23" y2="15"></line>
                        </svg>
                        <span data-tw-sfx-label>Suara On</span>
                    </button>
                    <div class="cw-tw-balance">
                        <span>Saldo Celeste Coin</span>
                        <strong data-tw-balance>—</strong>
                    </div>
                </div>
            </div>
            <p class="cw-tw-notice-slot" data-tw-notice data-state="idle" role="status" aria-live="polite">Siap memulai ekspedisi Menara Taktis.</p>
            <div class="cw-tw-lobby" data-tw-lobby>
                <section class="cw-tw-resume" data-tw-resume hidden aria-label="Ronde aktif">
                    <div class="cw-tw-resume-info">
                        <strong data-tw-resume-title>Ronde Aktif</strong>
                        <p data-tw-resume-desc>—</p>
                    </div>
                    <div class="cw-tw-resume-actions">
                        <button class="cw-tw-primary" type="button" data-tw-resume-btn>Lanjutkan Ronde</button>
                        <button class="cw-tw-danger-btn" type="button" data-tw-resume-abandon>Menyerah / Batalkan</button>
                    </div>
                    <div class="cw-tw-inline-confirm" data-tw-resume-confirm hidden>
                        <span>Yakin ingin menyerah dan membatalkan ronde aktif ini? Bonus gelombang yang sudah lulus tetap tersimpan.</span>
                        <div>
                            <button class="cw-tw-danger-btn" type="button" data-tw-resume-confirm-yes>Ya, Batalkan</button>
                            <button type="button" data-tw-resume-confirm-no>Kembali</button>
                        </div>
                    </div>
                </section>
                <div class="cw-tw-lobby-grid">
                    <article class="cw-tw-mode-card">
                        <div class="cw-tw-card-head">
                            <h3>Mode Standar</h3>
                            <span class="cw-tw-badge" data-tw-badge data-state="off">Memuat…</span>
                        </div>
                        <div class="cw-tw-entry-box">
                            <span>Biaya Masuk</span>
                            <strong data-tw-entry-cost>—</strong>
                        </div>
                        <dl class="cw-tw-specs">
                            <dt>Poin Game awal</dt><dd data-tw-starting-points>—</dd>
                            <dt>Nyawa markas</dt><dd data-tw-base-lives>—</dd>
                            <dt>Refund jual unit</dt><dd data-tw-refund-percent>—</dd>
                        </dl>
                        <div class="cw-tw-wave-rewards" data-tw-lobby-wave-rewards></div>
                        <div class="cw-tw-max-reward">
                            <span>Total Bonus Maksimal</span>
                            <strong data-tw-max-reward>—</strong>
                        </div>
                        <p class="cw-tw-reason" data-tw-lobby-reason>Menunggu status arena…</p>
                        <button class="cw-tw-primary" type="button" data-tw-start-btn disabled>Memuat…</button>
                    </article>
                    <section class="cw-tw-units-box" aria-label="Ringkasan 4 unit pertahanan">
                        <h3>Armada Pertahanan (4 Unit)</h3>
                        <div class="cw-tw-unit-summary-grid" data-tw-unit-summary></div>
                        <p class="cw-tw-tips">Tips: Tempatkan unit di tikungan agar jangkauan maksimal. Anda dapat membeli maupun menjual unit di fase persiapan maupun di tengah gelombang.</p>
                    </section>
                </div>
            </div>
            <div class="cw-tw-arena-wrap" data-tw-arena hidden>
                <div class="cw-tw-hud">
                    <div class="cw-tw-hud-metrics">
                        <div class="cw-tw-hud-chip" data-tw-hud-wave-chip data-tone="wave">
                            <span data-tw-hud-phase>Persiapan</span>
                            <strong data-tw-hud-wave>Gelombang 1/3</strong>
                        </div>
                        <div class="cw-tw-hud-chip" data-tone="points">
                            <span>Poin Game</span>
                            <strong data-tw-hud-points>—</strong>
                        </div>
                        <div class="cw-tw-hud-chip" data-tw-hud-lives-chip data-tone="lives" data-low="false">
                            <span>Nyawa Markas</span>
                            <strong data-tw-hud-lives>—</strong>
                        </div>
                        <div class="cw-tw-hud-chip" data-tone="reward">
                            <span>Bonus Diamankan</span>
                            <strong data-tw-hud-reward>+0 Coin</strong>
                        </div>
                        <div class="cw-tw-hud-chip">
                            <span>Progres</span>
                            <strong data-tw-hud-mobs>Siap</strong>
                        </div>
                    </div>
                    <div class="cw-tw-hud-actions">
                        <button class="cw-tw-primary" type="button" data-tw-start-wave-btn>Mulai Gelombang 1</button>
                        <button type="button" data-tw-quit-btn>Menyerah</button>
                    </div>
                </div>
                <div class="cw-tw-inline-confirm" data-tw-quit-confirm hidden>
                    <span>Yakin ingin menyerah? Bonus dari gelombang yang sudah lulus tetap masuk ke saldo Anda.</span>
                    <div>
                        <button class="cw-tw-danger-btn" type="button" data-tw-quit-confirm-yes>Ya, Menyerah</button>
                        <button type="button" data-tw-quit-confirm-no>Lanjut Main</button>
                    </div>
                </div>
                <div class="cw-tw-stage" data-tw-stage>
                    <canvas data-tw-canvas aria-label="Peta taktis permainan Menara Taktis"></canvas>
                    <span class="cw-tw-stage-hint" aria-hidden="true">Klik / tap slot untuk beli atau jual unit</span>
                    <div class="cw-tw-overlay" data-tw-retry-overlay hidden role="alertdialog" aria-label="Kendala koneksi">
                        <div class="cw-tw-modal">
                            <h3>Sinkronisasi Server Tertunda</h3>
                            <p data-tw-retry-msg>Gagal menghubungi server. Coba lagi untuk melanjutkan.</p>
                            <div class="cw-tw-modal-actions">
                                <button class="cw-tw-primary" type="button" data-tw-retry-btn>Coba Lagi</button>
                                <button class="cw-tw-secondary-dark" type="button" data-tw-retry-cancel>Kembali ke Lobi</button>
                            </div>
                        </div>
                    </div>
                    <div class="cw-tw-overlay" data-tw-result-overlay hidden role="dialog" aria-modal="true" aria-label="Hasil ronde">
                        <div class="cw-tw-modal" data-tw-result-modal data-outcome="victory">
                            <h3 data-tw-result-title>Hasil Ronde</h3>
                            <p data-tw-result-sub>—</p>
                            <div class="cw-tw-wave-breakdown" data-tw-result-waves></div>
                            <div class="cw-tw-result-grid" data-tw-result-grid></div>
                            <div class="cw-tw-modal-actions">
                                <button class="cw-tw-primary" type="button" data-tw-result-again>Main Lagi</button>
                                <button class="cw-tw-secondary-dark" type="button" data-tw-result-lobby>Kembali ke Lobi</button>
                            </div>
                        </div>
                    </div>
                </div>
                <section class="cw-tw-slot-panel" data-tw-slot-panel aria-label="Panel aksi slot">
                    <div class="cw-tw-slot-head">
                        <strong data-tw-slot-title>Pilih Slot Strategis di Peta</strong>
                        <span data-tw-slot-meta>—</span>
                    </div>
                    <div class="cw-tw-slot-body" data-tw-slot-body></div>
                </section>
            </div>
            <span class="cw-tw-sr" data-tw-announce role="status" aria-live="polite" aria-atomic="true"></span>
        </section>
    """


def _admin_tower_html():
    def _int_input(field_key, label):
        low, high = TOWER_CONFIG_BOUNDS[field_key]
        return (
            f'<label class="cw-tw-field">{label}'
            f'<input type="number" data-field="{field_key}" min="{low}" max="{high}" step="1" inputmode="numeric" required>'
            f'</label>'
        )

    def _list_inputs(spec_key, prefix_labels):
        length, low, high, _ = TOWER_LIST_SPECS[spec_key]
        return "".join(
            f'<label class="cw-tw-field">{prefix_labels[i]}'
            f'<input type="number" data-field="{spec_key}_{i}" min="{low}" max="{high}" step="1" inputmode="numeric" required>'
            f'</label>'
            for i in range(length)
        )

    return f"""
        <section class="cw-tower" data-tower-view="admin">
            <div class="cw-tw-heading">
                <div>
                    <h2>Pengaturan Menara Taktis</h2>
                    <p>Kelola kas terpisah, reservasi bonus gelombang aktif, harga unit/tier, serta parameter ekonomi.</p>
                </div>
            </div>
            <section class="cw-tw-pool-panel" aria-label="Kas Menara Taktis">
                <div class="cw-tw-pool-metrics">
                    <div class="cw-tw-metric" data-tone="win">
                        <span>Saldo Kas Menara Taktis</span>
                        <strong data-tw-pool-balance>—</strong>
                    </div>
                    <div class="cw-tw-metric" data-tone="warn">
                        <span>Dana Direservasi</span>
                        <strong data-tw-reserved-pool>—</strong>
                        <small data-tw-active-runs-count>0 ronde aktif</small>
                    </div>
                    <div class="cw-tw-metric" data-tone="info">
                        <span>Kas Tersedia</span>
                        <strong data-tw-available-pool>—</strong>
                    </div>
                    <div class="cw-tw-metric">
                        <span>Saldo Kas Utama /work</span>
                        <strong data-tw-main-pool-balance>—</strong>
                    </div>
                </div>
                <div class="cw-tw-stats-grid">
                    <div class="cw-tw-stats-box">
                        <h4>Statistik Permainan</h4>
                        <p data-tw-game-stats>Masuk — · Keluar — · Bersih —</p>
                        <p data-tw-round-stats>Mulai — · Menang — · Kalah — · Batal — · Kedaluwarsa —</p>
                    </div>
                    <div class="cw-tw-stats-box">
                        <h4>Mutasi Modal Kas (Terpisah)</h4>
                        <p data-tw-transfer-stats>Total Top-Up — · Total Tarik —</p>
                    </div>
                </div>
                <p class="cw-tw-pool-warning" data-tw-pool-warning data-low="false" role="status">Memeriksa kecukupan kas arena…</p>
                <div class="cw-tw-pool-forms">
                    <form class="cw-tw-pool-form" data-tw-pool-form="topup">
                        <label class="cw-tw-field">Top-Up dari Kas Utama (Coin)
                            <input type="number" name="amount" min="1" step="1" inputmode="numeric" placeholder="Mis. 500" required>
                        </label>
                        <button class="cw-tw-primary" type="submit">Top-Up</button>
                    </form>
                    <form class="cw-tw-pool-form" data-tw-pool-form="withdraw">
                        <label class="cw-tw-field">Tarik ke Kas Utama (Coin)
                            <input type="number" name="amount" min="1" step="1" inputmode="numeric" placeholder="Mis. 200" required>
                        </label>
                        <button type="submit">Tarik</button>
                    </form>
                </div>
                <p class="cw-tw-pool-status" data-tw-pool-status role="status" aria-live="polite"></p>
            </section>
            <form class="cw-tw-admin-form" data-tw-admin-form>
                <fieldset disabled>
                    <div class="cw-tw-admin-groups">
                        <article class="cw-tw-admin-card">
                            <div class="cw-tw-admin-card-head">
                                <h3>Ekonomi &amp; Markas</h3>
                                <label class="cw-tw-toggle">
                                    <input type="checkbox" data-field="enabled">
                                    <span>Aktif</span>
                                </label>
                            </div>
                            <div class="cw-tw-fields-grid">
                                {_int_input("entry_cost", "Biaya Masuk (Coin)")}
                                {_int_input("starting_points", "Poin Game Awal")}
                                {_int_input("base_lives", "Nyawa Markas")}
                                {_int_input("sell_refund_percent", "Refund Jual (%)")}
                            </div>
                        </article>
                        <article class="cw-tw-admin-card">
                            <div class="cw-tw-admin-card-head">
                                <h3>Bonus Gelombang (Coin)</h3>
                            </div>
                            <div class="cw-tw-fields-grid-3">
                                {_list_inputs("wave_rewards", ("Gelombang 1", "Gelombang 2", "Gelombang 3"))}
                            </div>
                            <div class="cw-tw-max-preview">
                                <span>Pratinjau Total Hadiah Maksimal</span>
                                <strong data-tw-admin-max-preview>—</strong>
                            </div>
                        </article>
                        <article class="cw-tw-admin-card cw-tw-admin-card-full">
                            <div class="cw-tw-admin-card-head">
                                <h3>Harga Unit &amp; Tier (Poin Game)</h3>
                            </div>
                            <div class="cw-tw-fields-grid">
                                <div class="cw-tw-unit-cfg-block">
                                    <h4>Pemanah &amp; Meriam</h4>
                                    <div class="cw-tw-fields-grid">
                                        {_int_input("archer_cost", "Pemanah (T1)")}
                                        {_int_input("cannon_cost", "Meriam (T1)")}
                                    </div>
                                </div>
                                <div class="cw-tw-unit-cfg-block">
                                    <h4>Penyihir (Magis &amp; Slow)</h4>
                                    <div class="cw-tw-fields-grid">
                                        {_list_inputs("mage_tier_costs", ("Penyihir T1", "Penyihir T2"))}
                                    </div>
                                </div>
                            </div>
                            <div class="cw-tw-unit-cfg-block">
                                <h4>Army (4 Prajurit Penghadang Jalur — harga tidak menurun)</h4>
                                <div class="cw-tw-fields-grid-4">
                                    {_list_inputs("army_tier_costs", ("Army T1", "Army T2", "Army T3", "Army T4"))}
                                </div>
                            </div>
                        </article>
                    </div>
                    <div class="cw-tw-admin-actions">
                        <button class="cw-tw-primary" type="submit">Simpan Pengaturan</button>
                        <button type="button" data-tw-reload>Muat Ulang</button>
                        <span class="cw-tw-rev-tag" data-tw-revision>Revisi —</span>
                    </div>
                </fieldset>
                <p class="cw-tw-admin-status" data-tw-admin-status role="status" aria-live="polite"></p>
            </form>
        </section>
    """


def _refresh_worker_after_tower(token, bet, package_id):
    ok, _, snapshot = get_worker_snapshot(token)
    return _worker_values(snapshot, bet, package_id) if ok else tuple(gr.skip() for _ in worker_outputs)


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
        work_topbar_html = gr.HTML(
            _render_topbar_html(_init_settings),
            head=f"<style>{_WORK_THEME_STYLE}{_RACE_BALANCE_CSS}{_SHOOTER_TAB_CSS}{_TOWER_TAB_CSS}</style>",
            js_on_load=_WORK_THEME_JS,
        )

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
                worker_inbox_html = gr.HTML(
                    "", visible=False, scale=0, min_width=78, elem_classes=["cw-inbox-slot"],
                    css_template=_COIN_ASSET_CSS + _INBOX_CSS, js_on_load=_INBOX_JS,
                )

            # ───────────────────────────────────────────────────
            #  TAMPILAN PEKERJA
            # ───────────────────────────────────────────────────
            with gr.Column(visible=False) as work_worker_view:
                work_event_banner_html = gr.HTML("")
                work_career_html = gr.HTML("", elem_id="cw-worker-career")
                work_stats_html = gr.HTML("", elem_id="cw-worker-stats", css_template=_COIN_ASSET_CSS)

                with gr.Tabs():

                    with gr.TabItem("Slot Mini"):
                        with gr.Column(elem_classes=["ci-card", "cw-slot-card"]):
                            gr.Markdown(
                                "Putar **Slot Mini** dengan Celeste Coin. Pilih nominal untuk satu putaran atau paket Multi-Spin.",
                                elem_classes=["cw-slot-intro"],
                            )
                            with gr.Row(elem_classes=["cw-slot-workspace"]):
                                with gr.Column(scale=6, min_width=280, elem_classes=["cw-slot-stage-col"]):
                                    slot_machine_html = gr.HTML(_render_slot_machine_html(_init_settings), css_template=_SLOT_CABINET_CONTRAST_CSS)
                                with gr.Column(scale=5, min_width=280, elem_classes=["cw-slot-ctrl-col"]):
                                    slot_note_html = gr.HTML("", css_template=_SLOT_NOTE_CSS)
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

                    with gr.TabItem("Balap Warna", elem_classes=["cw-race-tab"]):
                        worker_race_html = gr.HTML(_worker_race_html(), css_template=_RACE_CSS, js_on_load=_RACE_JS)

                    with gr.TabItem("Pertahanan Benteng", elem_classes=["cw-shooter-tab"]):
                        worker_shooter_html = gr.HTML(_worker_shooter_html(), css_template=_SHOOTER_CSS, js_on_load=_SHOOTER_JS)

                    with gr.TabItem("Menara Taktis", elem_classes=["cw-tower-tab"]):
                        worker_tower_html = gr.HTML(_worker_tower_html(), css_template=_TOWER_CSS, js_on_load=_TOWER_JS)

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
                            work_quotas_html = gr.HTML("", css_template=_WORK_ANALYTICS_CSS)
                            gr.Markdown("### Lencana Karier")
                            work_badges_html = gr.HTML("", css_template=_WORK_ANALYTICS_CSS)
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
                            # Panel Leaderboard Prestasi (Tahap 2W-D — 100% read-only, di luar TRANSITION_OUTPUT_COUNT)
                            gr.Markdown(
                                "### Papan Peringkat Prestasi Pekerja (Anonim & Read-Only)\n"
                                "Bandingkan progres XP/Pangkat, Streak Aktif, atau Total Misi Selesai "
                                "secara anonim tanpa menampilkan saldo Coin maupun data finansial."
                            )
                            with gr.Row():
                                lb_metric_radio = gr.Radio(
                                    choices=[
                                        ("XP / Pangkat", "xp"),
                                        ("Streak Aktif", "streak"),
                                        ("Total Misi Selesai", "missions"),
                                    ],
                                    value="xp",
                                    label="Metrik Peringkat",
                                    scale=3,
                                )
                                lb_refresh_btn = gr.Button("Perbarui Peringkat", variant="secondary", scale=1)
                            lb_result_html = gr.HTML(
                                _render_leaderboard_placeholder_html(),
                                css_template=_WORK_LEADERBOARD_CSS,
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
                                        gr.HTML(
                                            f'<h3 class="cw-coin-inline">{_coin_icon(24)}{html.escape(SHOP_TITLES[kind])}</h3>',
                                            css_template=_COIN_ASSET_CSS,
                                        )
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

                    # TAB 8: SIMULASI & TARGET (Tahap 2W-B — 100% read-only, di luar TRANSITION_OUTPUT_COUNT)
                    with gr.TabItem("Simulasi & Target") as worker_sim_tab:
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### A. Estimasi Konversi Coin \u2194 Rupiah (Indikatif)\n"
                                "Pratinjau estimasi Top-Up dan Cashout memakai kebijakan aktif tanpa lock maupun penulisan file."
                            )
                            with gr.Row():
                                sim_fx_direction_radio = gr.Radio(
                                    choices=[
                                        ("Top-Up: Rupiah -> Coin", "topup"),
                                        ("Cashout: Coin -> Rupiah", "cashout"),
                                    ],
                                    value="topup",
                                    label="Arah Konversi",
                                    scale=2,
                                )
                                sim_fx_amount_input = gr.Number(
                                    value=100_000,
                                    minimum=1,
                                    precision=0,
                                    label="Nominal Rupiah (Rp, kelipatan kurs aktif)",
                                    scale=2,
                                    min_width=220,
                                )
                            with gr.Row():
                                sim_fx_submit_btn = gr.Button("Hitung Estimasi", variant="primary", scale=2)
                                sim_fx_refresh_btn = gr.Button("Perbarui Kebijakan", variant="secondary", scale=1)
                            sim_fx_result_html = gr.HTML(
                                _render_sim_fx_placeholder_html(),
                                css_template=_WORK_SIM_CSS,
                            )

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### B. Perencana Target Coin & Pangkat/XP Harian\n"
                                "Hitung kebutuhan hari (pembulatan ke atas integer murni) berdasarkan plafon dan kapasitas misi harian aktif."
                            )
                            sim_goal_mode_radio = gr.Radio(
                                choices=[
                                    ("Target Celeste Coin", "coin"),
                                    ("Target Pangkat/Level Karier", "rank"),
                                ],
                                value="coin",
                                label="Mode Target",
                            )
                            with gr.Column(visible=True) as sim_goal_coin_fields:
                                with gr.Row():
                                    sim_goal_current_coin_input = gr.Number(
                                        value=0,
                                        minimum=0,
                                        precision=0,
                                        label="Saldo Celeste Coin Saat Ini (opsional >= 0)",
                                        min_width=220,
                                    )
                                    sim_goal_target_coin_input = gr.Number(
                                        value=500,
                                        minimum=1,
                                        precision=0,
                                        label="Target Celeste Coin (> 0)",
                                        min_width=220,
                                    )
                                sim_goal_daily_coin_input = gr.Textbox(
                                    label="Estimasi Pendapatan Coin Harian (opsional; kosongkan = otomatis)",
                                    placeholder="Kosongkan untuk pakai plafon/kapasitas misi harian aktif",
                                )
                            with gr.Column(visible=False) as sim_goal_rank_fields:
                                with gr.Row():
                                    sim_goal_current_xp_input = gr.Number(
                                        value=0,
                                        minimum=0,
                                        precision=0,
                                        label="XP Saat Ini (opsional >= 0)",
                                        min_width=220,
                                    )
                                    sim_goal_target_level_dd = gr.Dropdown(
                                        choices=_SIM_GOAL_RANK_CHOICES,
                                        value=2,
                                        label="Target Level Karier (Level 2–6)",
                                        min_width=220,
                                    )
                                sim_goal_daily_xp_input = gr.Textbox(
                                    label="Estimasi XP Harian (opsional; kosongkan = otomatis)",
                                    placeholder="Kosongkan untuk pakai kapasitas XP misi harian aktif",
                                )
                            sim_goal_submit_btn = gr.Button("Hitung Target Harian", variant="primary")
                            sim_goal_result_html = gr.HTML(
                                _render_sim_goal_placeholder_html(),
                                css_template=_WORK_SIM_CSS,
                            )

                        _init_office_sal_label, _init_office_sal_ph = _office_salary_field_props(
                            work_office_service.DEFAULT_OFFICE_CONFIG,
                            "junior_1",
                        )
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### C. Simulasi Gaji Shift Kantor (`/work/office`)\n"
                                "Estimasi gaji pokok, bonus akurasi, potongan pajak, dan gaji bersih diterima tanpa menyentuh file maupun lock Kantor."
                            )
                            with gr.Row():
                                sim_office_tier_dd = gr.Dropdown(
                                    choices=_office_tier_choices(work_office_service.DEFAULT_OFFICE_CONFIG),
                                    value="junior_1",
                                    label="Tier Karyawan",
                                    scale=2,
                                    min_width=240,
                                )
                                sim_office_shifts_input = gr.Number(
                                    value=1,
                                    minimum=1,
                                    maximum=_SIM_MAX_OFFICE_SHIFTS,
                                    precision=0,
                                    label="Jumlah Shift (1–30)",
                                    scale=1,
                                    min_width=160,
                                )
                            with gr.Row():
                                sim_office_accuracy_radio = gr.Radio(
                                    choices=_SIM_OFFICE_ACCURACY_CHOICES,
                                    value=3,
                                    label="Skor Akurasi Shift (dari 3 soal)",
                                    scale=2,
                                )
                                sim_office_salary_input = gr.Textbox(
                                    value="",
                                    label=_init_office_sal_label,
                                    placeholder=_init_office_sal_ph,
                                    scale=2,
                                    min_width=240,
                                )
                            with gr.Row():
                                sim_office_submit_btn = gr.Button("Hitung Simulasi Gaji", variant="primary", scale=2)
                                sim_office_refresh_btn = gr.Button("Perbarui Konfigurasi Kantor", variant="secondary", scale=1)
                            sim_office_result_html = gr.HTML(
                                _render_sim_office_placeholder_html(),
                                css_template=_WORK_SIM_CSS,
                            )

            # ───────────────────────────────────────────────────
            #  TAMPILAN ADMIN WORK HUB
            # ───────────────────────────────────────────────────
            with gr.Column(visible=False) as work_admin_view:
                work_admin_stats_html = gr.HTML("", css_template=_WORK_MACRO_TREND_CSS)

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
                            adm_slot_preview_html = gr.HTML(_render_slot_machine_html(_init_settings, is_preview=True), css_template=_SLOT_CABINET_CONTRAST_CSS)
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
                    with gr.TabItem("Balap Warna", elem_classes=["cw-race-tab"]):
                        gr.HTML(_admin_race_html(), css_template=_RACE_CSS, js_on_load=_RACE_JS)

                    with gr.TabItem("Pertahanan Benteng", elem_classes=["cw-shooter-tab"]):
                        gr.HTML(_admin_shooter_html(), css_template=_SHOOTER_CSS, js_on_load=_SHOOTER_JS)

                    with gr.TabItem("Menara Taktis", elem_classes=["cw-tower-tab"]):
                        gr.HTML(_admin_tower_html(), css_template=_TOWER_CSS, js_on_load=_TOWER_JS)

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
                            gr.Markdown("### Atur Saldo Celeste Coin")
                            with gr.Row():
                                adm_coin_target = AccountDropdown(choices=[], allow_custom_value=False, label="Pilih Pekerja")
                                adm_coin_action = gr.Radio(choices=["Tambah", "Kurang"], value="Tambah", label="Aksi")
                                adm_coin_amount = gr.Textbox(
                                    label=f"Nominal Coin (maks. {_coin(work_service.MAX_WORK_COIN_ADJUST_AMOUNT)} per aksi)",
                                    placeholder="Contoh: 25",
                                )
                            adm_coin_reason = gr.Textbox(label="Alasan (Wajib)", placeholder="Contoh: Bonus, Koreksi, atau Uji Coba")
                            adm_coin_submit = gr.Button("Terapkan Penyesuaian", variant="primary", elem_id="cw-coin-submit")
                            adm_coin_status = gr.HTML("")
                            adm_coin_confirmation = gr.HTML(
                                "", container=False, css_template=_COIN_ASSET_CSS + _COIN_DIALOG_CSS,
                                js_on_load=_COIN_DIALOG_JS,
                            )
                            adm_coin_pending = gr.State(None)
                            adm_coin_history = gr.Dataframe(
                                headers=["Waktu", "Pekerja", "Admin", "Perubahan", "Alasan", "Saldo Akhir"],
                                datatype=["str", "str", "str", "str", "str", "str"],
                                interactive=False,
                                label="10 Penyesuaian Saldo Terbaru",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Kas Bandar Slot Mini (`work_coin_pool`)")
                            adm_pool_status_html = gr.HTML("", css_template=_POOL_STATS_CSS)
                            with gr.Row():
                                adm_pool_action = gr.Radio(choices=["Tambah", "Kurang"], value="Tambah", label="Aksi Kas Pool")
                                adm_pool_amount = gr.Textbox(label="Nominal Coin (Integer Positif)", placeholder="Contoh: 1000")
                            adm_pool_reason = gr.Textbox(label="Alasan Penyesuaian (Wajib, min. 3 karakter)", placeholder="Contoh: Pengisian awal kas bandar")
                            adm_pool_intent_state = gr.State(_new_pool_adjust_intent_token)
                            adm_pool_submit_btn = gr.Button("Terapkan Penyesuaian Kas Pool", variant="primary")
                            adm_pool_status_md = gr.HTML("")
                            gr.Markdown("#### Riwayat Penyesuaian & Audit Pool (Terbaru)")
                            adm_pool_audit_html = gr.HTML("", css_template=_POOL_AUDIT_TABLE_CSS)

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

                    with gr.TabItem("Inbox") as adm_inbox_tab:
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Kirim Pesan Inbox")
                            with gr.Row():
                                adm_inbox_scope = gr.Radio(
                                    choices=[("Global", "global"), ("Privat", "private")],
                                    value="global", label="Target",
                                )
                                adm_inbox_worker = AccountDropdown(
                                    choices=[], label="Pilih Pekerja", interactive=False,
                                )
                            adm_inbox_title = gr.Textbox(label="Judul")
                            adm_inbox_body = gr.Textbox(label="Isi Pesan", lines=4)
                            adm_inbox_send_btn = gr.Button("Kirim Pesan", variant="primary")
                            adm_inbox_status = gr.HTML("")
                            adm_inbox_history = gr.Dataframe(
                                value=[], headers=["Waktu (UTC)", "Target", "Kategori", "Admin", "Judul", "Isi"],
                                datatype=["str"] * 6, interactive=False, label="10 Pesan Inbox Terakhir",
                                wrap=False, column_widths=[135, 110, 150, 120, 190, 360],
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
        adm_coin_target, adm_coin_history,
        adm_pool_status_html, adm_pool_audit_html,
    ]

    adm_inbox_outputs = [adm_inbox_worker, adm_inbox_history, adm_inbox_status]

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
        adm_coin_status, adm_coin_amount, adm_coin_reason, adm_coin_confirmation, adm_coin_pending,
        worker_inbox_html, *adm_inbox_outputs, adm_inbox_scope, adm_inbox_title, adm_inbox_body,
        adm_pool_status_md, adm_pool_amount, adm_pool_reason,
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
                document.cookie = "celeste_work_session=; Path=/work; Max-Age=0; SameSite=Strict";
            } else if (typeof token === "string" && (token.startsWith("WRKS-") || token.startsWith("WADM-"))) {
                const sec = window.location.protocol === "https:" ? "; Secure" : "";
                document.cookie = "celeste_work_session=" + encodeURIComponent(token) + "; Path=/work; SameSite=Strict" + sec;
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
    worker_race_html.click(
        fn=_refresh_worker_after_race, inputs=slot_inputs, outputs=worker_outputs,
        api_visibility="private", show_progress="hidden",
    )
    worker_shooter_html.click(
        fn=_refresh_worker_after_shooter, inputs=slot_inputs, outputs=worker_outputs,
        api_visibility="private", show_progress="hidden",
    )
    worker_tower_html.click(
        fn=_refresh_worker_after_tower, inputs=slot_inputs, outputs=worker_outputs,
        api_visibility="private", show_progress="hidden",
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

    worker_inbox_html.click(
        handle_inbox_action, inputs=[work_session_state], outputs=worker_inbox_html,
        api_visibility="private", show_progress="hidden", trigger_mode="once",
    )
    adm_inbox_scope.input(
        lambda target: gr.update(interactive=target == "private", value=None),
        inputs=[adm_inbox_scope], outputs=[adm_inbox_worker],
        api_visibility="private", show_progress="hidden",
    )
    adm_inbox_tab.select(
        handle_admin_inbox_refresh, inputs=[work_session_state, adm_inbox_scope, adm_inbox_worker],
        outputs=adm_inbox_outputs, api_visibility="private", show_progress="minimal",
    )
    adm_inbox_send_btn.click(
        handle_admin_send_inbox,
        inputs=[work_session_state, adm_inbox_scope, adm_inbox_worker, adm_inbox_title, adm_inbox_body],
        outputs=adm_inbox_outputs + [adm_inbox_title, adm_inbox_body],
        preprocess=False, api_visibility="private", trigger_mode="once", show_progress="minimal",
    )

    # Terima pilihan lama dari klien untuk divalidasi pada daftar terbaru di service/handler.
    for control in (slot_bet_radio, slot_multi_dropdown):
        control.input(fn=handle_slot_choice, inputs=slot_inputs, outputs=slot_choice_outputs + [slot_note_html], preprocess=False, show_progress="hidden")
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
        fn=handle_admin_refresh_monitoring,
        inputs=[work_session_state, adm_audit_search, work_admin_target_dd, adm_coin_target],
        outputs=monitoring_outputs + [work_admin_suspend_status], show_progress="minimal",
    )
    coin_confirmation_outputs = [adm_coin_confirmation, adm_coin_pending]
    coin_adjustment_event = {
        "api_visibility": "private", "trigger_mode": "once", "show_progress": "hidden",
        "concurrency_id": "admin-coin-adjustment",
    }
    adm_coin_submit.click(
        fn=handle_admin_preview_coin_adjustment,
        inputs=[work_session_state, adm_coin_target, adm_coin_action, adm_coin_amount, adm_coin_reason],
        outputs=coin_confirmation_outputs + [adm_coin_status],
        preprocess=False, **coin_adjustment_event,
    )
    adm_coin_confirmation.click(
        fn=handle_admin_cancel_coin_adjustment, inputs=[work_session_state],
        outputs=coin_confirmation_outputs, **coin_adjustment_event,
    )
    adm_coin_confirmation.submit(
        fn=handle_admin_adjust_coin,
        inputs=[work_session_state, adm_coin_pending, adm_audit_search, work_admin_target_dd],
        outputs=monitoring_outputs + [adm_coin_status, adm_coin_amount, adm_coin_reason] + coin_confirmation_outputs,
        preprocess=False, **coin_adjustment_event,
    )
    for _pool_input_comp in (adm_pool_action, adm_pool_amount, adm_pool_reason):
        _pool_input_comp.input(
            fn=_new_pool_adjust_intent_token,
            inputs=[],
            outputs=[adm_pool_intent_state],
            api_visibility="private",
            show_progress="hidden",
        )
    adm_pool_submit_btn.click(
        fn=handle_admin_adjust_work_coin_pool,
        inputs=[work_session_state, adm_pool_action, adm_pool_amount, adm_pool_reason, adm_pool_intent_state],
        outputs=[adm_pool_status_html, adm_pool_audit_html, adm_pool_status_md, adm_pool_amount, adm_pool_reason, work_admin_stats_html, adm_pool_intent_state],
        preprocess=False, trigger_mode="once", api_visibility="private", show_progress="minimal",
    )
    adm_audit_search.input(
        fn=handle_admin_audit_filter, inputs=[work_session_state, adm_audit_search],
        outputs=[work_admin_audit_table, work_admin_audit_empty_html],
        trigger_mode="always_last", show_progress="hidden",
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

    # Wiring Tahap 2W-B: Tab "Simulasi & Target" (mandiri, 100% read-only, di luar TRANSITION_OUTPUT_COUNT)
    sim_fx_direction_radio.change(
        fn=handle_sim_fx_direction_change,
        inputs=[sim_fx_direction_radio],
        outputs=[sim_fx_amount_input],
        api_visibility="private",
        show_progress="hidden",
    )
    sim_fx_submit_btn.click(
        fn=handle_sim_fx_estimate,
        inputs=[sim_fx_direction_radio, sim_fx_amount_input],
        outputs=[sim_fx_result_html],
        api_visibility="private",
        show_progress="minimal",
    )
    sim_fx_refresh_btn.click(
        fn=handle_sim_fx_estimate,
        inputs=[sim_fx_direction_radio, sim_fx_amount_input],
        outputs=[sim_fx_result_html],
        api_visibility="private",
        show_progress="minimal",
    )
    sim_goal_mode_radio.change(
        fn=handle_sim_goal_mode_change,
        inputs=[sim_goal_mode_radio],
        outputs=[sim_goal_coin_fields, sim_goal_rank_fields],
        api_visibility="private",
        queue=False,
        show_progress="hidden",
    )
    sim_goal_submit_btn.click(
        fn=handle_sim_goal_submit,
        inputs=[
            sim_goal_mode_radio,
            sim_goal_current_coin_input, sim_goal_target_coin_input, sim_goal_daily_coin_input,
            sim_goal_current_xp_input, sim_goal_target_level_dd, sim_goal_daily_xp_input,
        ],
        outputs=[sim_goal_result_html],
        # The planner validates only the inputs for the selected mode.
        preprocess=False,
        api_visibility="private",
        show_progress="minimal",
    )
    sim_office_tier_dd.change(
        fn=handle_sim_office_tier_change,
        inputs=[sim_office_tier_dd],
        outputs=[sim_office_salary_input],
        api_visibility="private",
        show_progress="hidden",
    )
    sim_office_submit_btn.click(
        fn=handle_sim_office_payroll,
        inputs=[sim_office_tier_dd, sim_office_accuracy_radio, sim_office_shifts_input, sim_office_salary_input],
        outputs=[sim_office_result_html],
        api_visibility="private",
        show_progress="minimal",
    )
    sim_office_refresh_btn.click(
        fn=handle_sim_office_refresh,
        inputs=[sim_office_tier_dd, sim_office_accuracy_radio, sim_office_shifts_input, sim_office_salary_input],
        outputs=[sim_office_tier_dd, sim_office_salary_input, sim_office_result_html],
        api_visibility="private",
        show_progress="minimal",
    )

    # Wiring Tahap 2W-D: Papan Peringkat Prestasi Pekerja (mandiri, 100% read-only, di luar TRANSITION_OUTPUT_COUNT)
    lb_metric_radio.change(
        fn=handle_worker_leaderboard_refresh,
        inputs=[work_session_state, lb_metric_radio],
        outputs=[lb_result_html],
        api_visibility="private",
        show_progress="hidden",
    )
    lb_refresh_btn.click(
        fn=handle_worker_leaderboard_refresh,
        inputs=[work_session_state, lb_metric_radio],
        outputs=[lb_result_html],
        api_visibility="private",
        show_progress="minimal",
    )
    work_session_state.change(
        fn=lambda _tok: _render_leaderboard_placeholder_html(),
        inputs=[work_session_state],
        outputs=[lb_result_html],
        api_visibility="private",
        show_progress="hidden",
    )


if __name__ == "__main__":
    from fastapi import FastAPI
    import uvicorn
    from config import DATA_FOLDER
    from work_race_portal import router as work_race_router
    from work_shooter_portal import router as work_shooter_router
    from work_tower_portal import router as work_tower_router

    display_host = "<IP-Laptop>" if ENABLE_LAN else "127.0.0.1"
    print(f"Celeste Work Hub : http://{display_host}:{WORK_PORT}/")
    app = FastAPI(title="Celeste Work Hub")
    app.include_router(work_race_router)
    app.include_router(work_shooter_router)
    app.include_router(work_tower_router)
    mount_kwargs = {"blocked_paths": [DATA_FOLDER]}
    if "theme" in inspect.signature(gr.mount_gradio_app).parameters:
        mount_kwargs.update(theme=WORK_THEME, css=WORK_CSS, js=WORK_JS, head=DARK_MODE_HEAD)
    gr.mount_gradio_app(app, work_demo.queue(), path="/", **mount_kwargs)
    uvicorn.run(app, host=WORK_HOST, port=WORK_PORT)
