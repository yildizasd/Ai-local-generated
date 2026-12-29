"""Loopback browser gateway and the paired Vault's operator panel."""

from collections import deque
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest, digest
from html import escape
from io import BytesIO
import json
import logging
from math import ceil
import os
import re
from secrets import token_bytes, token_urlsafe
from threading import Lock
from time import monotonic
from urllib.parse import parse_qsl
from uuid import uuid4

from fastapi import Request
from PIL import Image, ImageDraw, ImageFont
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from control_plane import (
    ACTION_CAPABILITIES, ACTION_COMMIT_SECONDS, APP_CAPABILITIES, APP_ELEVATION_SECONDS,
    APP_BILLING_RECONCILE, BILLING_ELEVATION_SECONDS,
    APP_CREDIT_OVERRIDE, APP_OVERRIDE_CAPABILITIES, APP_OVERRIDE_ELEVATION_SECONDS, APP_SUBSCRIPTION_OVERRIDE,
    APP_FREEZE_DISABLE, APP_FREEZE_ENABLE,
    APP_RESTORE, APP_REVOKE, APP_SUSPEND, BANK_BALANCE_ADJUST, BANK_BALANCE_ADJUST_CREDIT,
    BANK_BALANCE_ADJUST_DEBIT, BANK_BALANCE_ADJUST_ELEVATION_SECONDS, BANK_BLOCK,
    BANK_FREEZE_CAPABILITIES, BANK_FREEZE_CONFIRMATIONS, BANK_FREEZE_DISABLE, BANK_FREEZE_ENABLE,
    BANK_FREEZE_STATE_FULL, BANK_FREEZE_STATE_NORMAL, BANK_FREEZE_STATE_WEB_ONLY,
    BANK_PAYMENT_ELEVATION_SECONDS, BANK_PAYMENT_RECONCILE,
    BANK_SESSION_ELEVATION_SECONDS,
    BANK_SESSION_REVOKE, BANK_SESSION_REVOKE_SCOPES, BANK_SESSION_SCOPE_BANK_AND_WORK,
    BANK_SESSION_SCOPE_BANK_ONLY, BANK_UNBLOCK, BUNDLE_CAPABILITIES,
    FREEZE_DISABLE, FREEZE_ENABLE, MAX_BANK_BALANCE_ADJUST_REASON_LENGTH, OBSERVER, OPERATOR,
    REDEMPTION_SECONDS, REQUEST_SECONDS, SOVEREIGN,
    STATUS_READ, STEP_UP_CAPABILITIES, WORK_ADMIN_SESSION_REVOKE,
    WORK_ADMIN_SESSION_REVOKE_CONFIRMATION, WORK_FREEZE_CAPABILITIES, WORK_FREEZE_CONFIRMATIONS,
    WORK_COIN_ADJUST, WORK_COIN_ELEVATION_SECONDS,
    WORK_ECONOMY_POLICY, WORK_ECONOMY_POLICY_CONFIRMATION,
    WORK_FREEZE_DISABLE, WORK_FREEZE_ENABLE, WORK_RESTORE, WORK_SESSION_ELEVATION_SECONDS,
    WORK_SESSION_REVOKE, WORK_SHOP_ELEVATION_SECONDS, WORK_SHOP_RECOVER, WORK_SUSPEND,
    normalize_bank_balance_adjust_reason, valid_bank_balance_adjust_direction,
    valid_bank_freeze_confirmation, valid_execution_key, valid_work_freeze_confirmation,
)
from control_plane_actions import (
    BANK_RECONCILE_OP_CANCEL_INTENT, BANK_RECONCILE_OP_RESOLVE_REFUND, BANK_RECONCILE_OPERATIONS,
    MAX_APP_OVERRIDE_CREDIT, MAX_APP_OVERRIDE_REASON_LENGTH, MAX_BANK_BALANCE_ADJUST_RP,
    MAX_WORK_COIN_ADJUST_AMOUNT, list_targets,
    valid_bank_balance_adjust_amount, valid_bank_reconcile_target,
    valid_target_id, valid_work_coin_adjust_amount,
)
from control_plane_ipc import BridgeUnavailable
from control_plane_status import (
    APP_CREDIT_POCKETS, APP_SUBSCRIPTION_FLAGS, WORK_SHOP_JOURNAL_TARGET,
    collect_app_override_targets, collect_bank_balance_targets,
    collect_bank_reconciliation_items,
    collect_bank_session_targets, collect_status_summary, collect_trial_reconcile_targets,
    collect_work_admin_session_targets, collect_work_coin_targets, collect_work_economy_history,
    collect_work_economy_status, collect_work_shop_journal_status,
    collect_work_worker_session_targets, resolve_data_folder,
    unresolved_trial_checkout, valid_app_override_target,
)
from dev_vault import AUTO_LOCK_SECONDS
from numeric_input import parse_whole_number
from work_economy_history import upsert_work_economy_snapshot
from work_economy_policy import _POLICY_RANGES, validate_work_economy_policy


CONTROL_PATH = "/control/"
STATUS_SUMMARY_PATH = CONTROL_PATH + "api/status-summary"
ACTIONS_PATH = CONTROL_PATH + "api/actions"
APP_ACCESS_PATH = CONTROL_PATH + "request-app-access"
BILLING_ACCESS_PATH = CONTROL_PATH + "request-billing-access"
OVERRIDE_ACCESS_PATH = CONTROL_PATH + "request-override-access"
BANK_SESSION_ACCESS_PATH = CONTROL_PATH + "request-bank-session-access"
BANK_PAYMENT_ACCESS_PATH = CONTROL_PATH + "request-bank-payment-access"
BANK_BALANCE_ACCESS_PATH = CONTROL_PATH + "request-bank-balance-access"
WORK_SESSION_ACCESS_PATH = CONTROL_PATH + "request-work-session-access"
WORK_SHOP_ACCESS_PATH = CONTROL_PATH + "request-work-shop-access"
WORK_COIN_ACCESS_PATH = CONTROL_PATH + "request-work-coin-access"
FREEZE_PATH = CONTROL_PATH + "api/freeze"
APP_FREEZE_PATH = CONTROL_PATH + "api/freeze-app"
WORK_FREEZE_PATH = CONTROL_PATH + "api/freeze-work"
WORK_ECONOMY_PATH = CONTROL_PATH + "api/work-economy"
WORK_ECONOMY_SNAPSHOT_PATH = CONTROL_PATH + "api/work-economy-snapshot"
CENTRAL_BANK_FX_PATH = CONTROL_PATH + "api/central-bank/fx-rate"
CENTRAL_BANK_RATES_PATH = CONTROL_PATH + "api/central-bank/interest-rates"
CENTRAL_BANK_LOAN_PATH = CONTROL_PATH + "api/central-bank/loan"
CENTRAL_BANK_REPAY_PATH = CONTROL_PATH + "api/central-bank/repay"
CENTRAL_BANK_INTEREST_RUN_PATH = CONTROL_PATH + "api/central-bank/run-interest"
CENTRAL_BANK_RECONCILE_PATH = CONTROL_PATH + "api/central-bank/reconcile"
PANEL_PATH = "/control-access/"
PENDING_COOKIE = "__Host-ci-control-pending"
SESSION_COOKIE = "__Host-ci-control-session"
VAULT_COOKIE = "__Host-ci-vault-browser"
MAX_BROWSER_PENDING = 16
REQUEST_LIMIT = 8
REDEEM_LIMIT = 5
RATE_WINDOW = 60
_PENDING_COOKIE_SECONDS = REQUEST_SECONDS + REDEMPTION_SECONDS
_LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
_COOKIE_VALUE = re.compile(r"[A-Za-z0-9_-]{43}")
_PUBLIC_ID = re.compile(r"[a-f0-9]{32}")
_COOKIE_OPTIONS = {"path": "/", "secure": True, "httponly": True, "samesite": "strict"}
_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
_DENIED = "Akses ditolak."
_LOGGER = logging.getLogger(__name__)
_AUTHORITY_URL = "http://127.0.0.1:7861/"
_BACKUP_URL = "http://127.0.0.1:7860/vault/"
_WIB = timezone(timedelta(hours=7), "WIB")
_MONTHS_ID = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")

_DASHBOARD_SCRIPT = """
const dashboard = document.querySelector('#control-snapshot');
const refresh = document.querySelector('#summary-refresh');
const button = refresh.querySelector('button');
const notice = document.querySelector('#summary-notice');
const result = document.querySelector('#action-notice');
const dialog = document.querySelector('#action-confirm');
const dialogForm = dialog.querySelector('form');
const overrideDetails = dialog.querySelector('#override-details');
const bankSessionDetails = dialog.querySelector('#bank-session-details');
const bankReconcileDetails = dialog.querySelector('#bank-reconcile-details');
const bankBalanceDetails = dialog.querySelector('#bank-balance-details');
const workSessionDetails = dialog.querySelector('#work-session-details');
const workShopDetails = dialog.querySelector('#work-shop-details');
const workCoinDetails = dialog.querySelector('#work-coin-details');
const workAdminSessionDetails = dialog.querySelector('#work-admin-session-details');
const workEconomyDetails = dialog.querySelector('#work-economy-details');
const workEconomyConfirmation = workEconomyDetails?.querySelector('input[name="confirmation"]');
const bankFreezeDetails = dialog.querySelector('#bank-freeze-details');
const workFreezeDetails = dialog.querySelector('#work-freeze-details');
const confirmButton = dialogForm.querySelector('button[value="confirm"]');
const filters = new Map();
const DASHBOARD_TAB_KEY = 'celeste_control_tab';
let tabs;
let activeTabId = 'tab-summary';
try {
    activeTabId = sessionStorage.getItem(DASHBOARD_TAB_KEY) || activeTabId;
} catch {}
let pendingAction;
const elevationDeadlines = new Map();
let restricted = false;

function selectTab(tab) {
    activeTabId = tab.id;
    try {
        sessionStorage.setItem(DASHBOARD_TAB_KEY, activeTabId);
    } catch {}
    for (const candidate of tabs) {
        const selected = candidate === tab;
        candidate.setAttribute('aria-selected', String(selected));
        candidate.tabIndex = selected ? 0 : -1;
        document.getElementById(candidate.getAttribute('aria-controls')).hidden = !selected;
    }
}

function restoreTabs() {
    const tablist = dashboard.querySelector('#control-tabs');
    tabs = [...tablist.querySelectorAll('[role="tab"]')];
    selectTab(tabs.find((tab) => tab.id === activeTabId) || tabs[0]);
    tablist.hidden = false;
    dashboard.querySelector('#shortcut-help').hidden = false;
}

const DASHBOARD_THEME_KEY = 'celeste_control_theme';
const DASHBOARD_VISUAL_THEMES = ['modern', 'old', 'cyberpunk', 'steampunk', 'solarpunk'];
const DASHBOARD_THEMES = ['system', 'light', 'dark', ...DASHBOARD_VISUAL_THEMES];
const themeSelect = dashboard.querySelector('#control-theme-select');

function readStoredTheme() {
    try {
        const saved = localStorage.getItem(DASHBOARD_THEME_KEY);
        return DASHBOARD_THEMES.includes(saved) ? saved : 'system';
    } catch {
        return 'system';
    }
}

function applyDashboardTheme(mode, persist = false) {
    const next = DASHBOARD_THEMES.includes(mode) ? mode : 'system';
    const root = document.documentElement;
    if (next === 'system') {
        root.removeAttribute('data-theme');
    } else {
        root.setAttribute('data-theme', next);
    }
    root.style.colorScheme = DASHBOARD_VISUAL_THEMES.includes(next) ? 'dark' : '';
    if (persist) {
        try {
            localStorage.setItem(DASHBOARD_THEME_KEY, next);
        } catch {}
    }
    themeSelect.value = next;
}

restoreTabs();
applyDashboardTheme(readStoredTheme());
themeSelect.addEventListener('change', () => applyDashboardTheme(themeSelect.value, true));
dashboard.addEventListener('click', (event) => {
    const tab = event.target.closest('#control-tabs [role="tab"]');
    if (tab) selectTab(tab);
});
dashboard.addEventListener('keydown', (event) => {
    const cbTab = event.target.closest('[data-cb-history-tab], [data-cb-op-tab]');
    const siblings = cbTab ? [...cbTab.closest('[role="tablist"]').querySelectorAll('[role="tab"]')] : tabs;
    let index = siblings.indexOf(event.target);
    if (index < 0) return;
    switch (event.key) {
        case 'ArrowRight': index = (index + 1) % siblings.length; break;
        case 'ArrowLeft': index = (index + siblings.length - 1) % siblings.length; break;
        case 'Home': index = 0; break;
        case 'End': index = siblings.length - 1; break;
        default: return;
    }
    event.preventDefault();
    if (cbTab) siblings[index].click();
    else selectTab(siblings[index]);
    siblings[index].focus();
});

function applyAuditFilter(panel) {
    const query = panel.querySelector('#cb-audit-search').value.trim().toLowerCase();
    const kind = panel.querySelector('#cb-audit-kind').value;
    const rows = panel.querySelectorAll('[data-audit-event]');
    let visible = 0;
    for (const row of rows) {
        const matchesQuery = row.textContent.toLowerCase().includes(query)
            || row.dataset.auditEvent.toLowerCase().includes(query);
        row.hidden = !matchesQuery || (kind !== '' && kind !== row.dataset.auditEvent);
        if (!row.hidden) visible++;
    }
    panel.querySelector('#cb-audit-count').textContent = `Menampilkan ${visible} dari ${rows.length} entri`;
}

function resetAuditFilter(panel) {
    panel.querySelector('#cb-audit-search').value = '';
    panel.querySelector('#cb-audit-kind').value = '';
    applyAuditFilter(panel);
}

dashboard.addEventListener('input', (event) => {
    if (event.target.matches('#cb-audit-search, #cb-audit-kind')) {
        applyAuditFilter(event.target.closest('#cb-history-audit'));
    }
});
dashboard.addEventListener('click', (event) => {
    if (event.target.closest('#cb-audit-reset')) {
        resetAuditFilter(event.target.closest('#cb-history-audit'));
    }
});

document.addEventListener('keydown', (event) => {
    if (restricted || dialog.open || event.defaultPrevented || event.isComposing || event.repeat
            || event.ctrlKey || event.metaKey) return;
    const target = event.target;
    const auditPanel = dashboard.querySelector('#cb-history-audit');
    const search = auditPanel?.querySelector('#cb-audit-search');
    if (event.key === 'Escape' && !event.altKey && search && target === search) {
        event.preventDefault();
        resetAuditFilter(auditPanel);
        auditPanel.focus();
        return;
    }
    if (target.closest('input, textarea, select, [contenteditable]')) return;

    if (event.altKey && !event.shiftKey && /^[1-9]$/.test(event.key)) {
        const tab = tabs[Number(event.key) - 1];
        if (!tab) return;
        event.preventDefault();
        selectTab(tab);
        tab.focus();
    } else if (!event.altKey && event.key === '/' && search && !search.closest('[hidden]')) {
        event.preventDefault();
        search.focus();
    } else if (!event.altKey && event.key === 'Escape') {
        const help = dashboard.querySelector('#shortcut-help[open]');
        if (!help) return;
        event.preventDefault();
        help.open = false;
        help.querySelector('summary').focus();
    }
});

function applyFilter(table) {
    const query = table.querySelector('[data-search]').value.trim().toLowerCase();
    const state = table.querySelector('[data-state-filter]').value;
    let visible = 0;
    for (const row of table.querySelectorAll('tr[data-account-state]')) {
        const id = row.querySelector('code').textContent.toLowerCase();
        row.hidden = !id.includes(query) || (state !== 'all' && row.dataset.accountState !== state);
        if (!row.hidden) visible++;
    }
    table.querySelector('[data-filter-empty]').hidden = visible > 0;
}

dashboard.addEventListener('input', (event) => {
    if (!event.target.matches('[data-search], [data-state-filter]')) return;
    const table = event.target.closest('[data-account-table]');
    filters.set(table.dataset.accountTable, [
        table.querySelector('[data-search]').value, table.querySelector('[data-state-filter]').value,
    ]);
    applyFilter(table);
});

function formatCountdown(seconds) {
    const minutes = String(Math.floor(seconds / 60)).padStart(2, '0');
    const remainder = String(seconds % 60).padStart(2, '0');
    return minutes + ':' + remainder;
}

function updateBankSessionModal() {
    if (!bankSessionDetails || bankSessionDetails.disabled) return;
    const selected = bankSessionDetails.querySelector('input[name="scope"]:checked');
    const withWork = selected?.value === 'bank_and_work';
    const impact = bankSessionDetails.querySelector('#bank-session-impact');
    const impactText = bankSessionDetails.querySelector('[data-impact-text]');
    const confirmCheckbox = bankSessionDetails.querySelector('[data-bank-session-confirm]');
    impact.classList.toggle('impact-warning', !withWork);
    impact.classList.toggle('impact-danger', withWork);
    impactText.textContent = withWork
        ? 'Pencabutan ini segera memutus semua sesi aktif nasabah di /bank sekaligus memutus sesi pekerja /work yang terikat pada kartu aktif target. Pengguna harus login ulang pada kedua portal.'
        : 'Pencabutan ini segera memutus semua sesi aktif nasabah di /bank sehingga pengguna harus login ulang. Sesi pekerja /work tidak disentuh.';
    confirmButton.disabled = !confirmCheckbox?.checked;
}

function updateBankReconcileModal(operation) {
    if (!bankReconcileDetails || bankReconcileDetails.disabled) return;
    const isRefund = operation === 'resolve_refund';
    const impact = bankReconcileDetails.querySelector('#bank-reconcile-impact');
    const impactText = bankReconcileDetails.querySelector('[data-bank-reconcile-impact-text]');
    const confirmCheckbox = bankReconcileDetails.querySelector('[data-bank-reconcile-confirm]');
    impact.classList.toggle('impact-warning', !isRefund);
    impact.classList.toggle('impact-danger', isRefund);
    impactText.textContent = isRefund
        ? 'Rekonsiliasi refund menjalankan mutasi saldo 3-arah secara atomik: mendebit saldo merchant, membalik pajak dari kas bank (treasury), mengembalikan dana ke pembayar, serta membalik cashback bila ada. Pastikan kecukupan saldo dan kecocokan transaksi di portal terkait sebelum mengonfirmasi.'
        : 'Pembatalan ini mengubah status intent pembayaran pending menjadi cancelled dan menonaktifkan OTP terkait milik pembayar. Saldo, mutasi, kas bank (treasury), pajak, dan cashback tidak disentuh.';
    confirmButton.disabled = !confirmCheckbox?.checked;
}

function syncBankReconcileConfirm() {
    if (!bankReconcileDetails || bankReconcileDetails.disabled) return;
    const confirmCheckbox = bankReconcileDetails.querySelector('[data-bank-reconcile-confirm]');
    confirmButton.disabled = !confirmCheckbox?.checked;
}

function syncWorkSessionConfirm() {
    if (!workSessionDetails || workSessionDetails.disabled) return;
    const confirmCheckbox = workSessionDetails.querySelector('[data-work-session-confirm]');
    confirmButton.disabled = !confirmCheckbox?.checked;
}

function syncWorkShopConfirm() {
    if (!workShopDetails || workShopDetails.disabled) return;
    const checkbox = workShopDetails.querySelector('[data-work-shop-confirm]');
    confirmButton.disabled = !checkbox.checked || !(elevationDeadlines.get('work-shop') > performance.now());
}

function updateWorkCoinModal() {
    if (!workCoinDetails || workCoinDetails.disabled || !pendingAction) return;
    const isDebit = workCoinDetails.querySelector('[name="direction"]').value === 'debit';
    const amountInput = workCoinDetails.querySelector('[name="amount_coin"]');
    const rawAmount = amountInput.value;
    const amount = /^[0-9]{1,6}$/.test(rawAmount) ? BigInt(rawAmount) : 0n;
    const amountOk = amount > 0n && amount <= BigInt(amountInput.dataset.maxCoin);
    const reason = workCoinDetails.querySelector('[name="reason"]').value.trim();
    const reasonOk = reason.length > 0 && [...reason].length <= 200
        && !/[\\p{C}\\p{Z}]/u.test(reason.replaceAll(' ', ''));
    const current = BigInt(pendingAction.dataset.currentCoin);
    const next = isDebit ? current - amount : current + amount;
    const impact = workCoinDetails.querySelector('#work-coin-impact');
    impact.classList.toggle('impact-warning', !isDebit);
    impact.classList.toggle('impact-danger', isDebit);
    workCoinDetails.querySelector('[data-work-coin-impact-text]').textContent = isDebit
        ? 'Debit mengurangi saldo pekerja dan suplai Celeste Coin.'
        : 'Kredit menambah saldo pekerja dan suplai Celeste Coin.';
    workCoinDetails.querySelector('[data-coin-before]').textContent = current.toLocaleString('id-ID') + ' Coin';
    workCoinDetails.querySelector('[data-coin-after]').textContent = amountOk
        ? next.toLocaleString('id-ID') + ' Coin' : '—';
    const confirmed = workCoinDetails.querySelector('[data-work-coin-confirm]').checked;
    confirmButton.disabled = !(amountOk && next >= 0n && reasonOk && confirmed
        && elevationDeadlines.get('work-coin') > performance.now());
}

function updateWorkAdminSessionModal(word) {
    if (!workAdminSessionDetails) return;
    const wordEl = workAdminSessionDetails.querySelector('[data-work-admin-confirm-word]');
    const input = workAdminSessionDetails.querySelector('[data-work-admin-session-input]');
    if (wordEl) wordEl.textContent = word;
    input.value = '';
    input.dataset.expectedWord = word;
    input.pattern = word;
    input.maxLength = word.length;
    confirmButton.disabled = true;
}

function syncWorkAdminSessionConfirm() {
    if (!workAdminSessionDetails || workAdminSessionDetails.disabled) return;
    const input = workAdminSessionDetails.querySelector('[data-work-admin-session-input]');
    confirmButton.disabled = !input || input.value !== input.dataset.expectedWord;
}

const WORK_ECONOMY_IMPACTS = {
    idr_per_coin: { name: 'Kurs', label1: 'Liabilitas', val1: '=', label2: 'Cakupan', val2: '=', note: 'Tidak ada efek windfall' },
    cashout_fee_pct: { name: 'Fee Cashout', kas: '↑', supply: '=', note: 'Fee masuk kas; terlalu tinggi kurangi nyaman' },
    min_cashout_coin: { name: 'Min. Cashout', kas: '↑', supply: '=', note: 'Tahan penarikan nilai kecil' },
    daily_cap_coin: { name: 'Plafon Misi', kas: '↑', supply: '↓', note: 'Rem cetak Coin harian & inflasi suplai' },
    daily_cashout_cap_coin: { name: 'Plafon Cashout', kas: '↑', supply: '=', note: 'Rem arus keluar kas harian (0 = nonaktif)' },
    topup_spread_pct: { name: 'Spread Top-up', kas: '↑', supply: '=', note: 'Bantalan cegah arbitrase & tambah kas' },
};

const WORK_ECONOMY_RISK_CLASSES = {
    Rendah: 'guide-risk-low',
    Moderat: 'guide-risk-moderate',
    Tinggi: 'guide-risk-high',
    Kritis: 'guide-risk-critical',
};

function parseEconomyBigInt(input) {
    if (!input) return null;
    const raw = input.value.trim();
    if (!/^\\d+$/.test(raw)) return null;
    const value = BigInt(raw);
    const minRaw = input.min.trim();
    const maxRaw = input.max.trim();
    if (/^\\d+$/.test(minRaw) && value < BigInt(minRaw)) return null;
    if (/^\\d+$/.test(maxRaw) && value > BigInt(maxRaw)) return null;
    return value;
}

function formatRpBigInt(value) {
    const abs = value < 0n ? -value : value;
    return (value < 0n ? '−' : '') + 'Rp ' + abs.toLocaleString('id-ID');
}

function formatRpCompact(value) {
    const abs = value < 0n ? -value : value;
    const sign = value < 0n ? '−' : '';
    const n = Number(abs);
    if (!Number.isFinite(n)) return sign + abs.toLocaleString('id-ID');
    if (abs >= 1000000n) {
        const val = n / 1000000;
        const text = Number.isInteger(val)
            ? String(val)
            : val.toLocaleString('id-ID', { maximumFractionDigits: 1 });
        return sign + text + 'jt';
    }
    if (abs >= 1000n) {
        const val = n / 1000;
        const text = Number.isInteger(val)
            ? String(val)
            : val.toLocaleString('id-ID', { maximumFractionDigits: 1 });
        return sign + text + 'rb';
    }
    return sign + abs.toLocaleString('id-ID');
}

function projectEconomyRisk(treasury, liability) {
    if (liability === 0n || treasury >= liability) return 'Rendah';
    if (100n * treasury >= 75n * liability) return 'Moderat';
    if (100n * treasury >= 50n * liability) return 'Tinggi';
    return 'Kritis';
}

function computeCoverageNumber(treasury, liability) {
    if (liability === 0n) return null;
    const pct = (Number(treasury) * 100) / Number(liability);
    return Number.isFinite(pct) ? pct : null;
}

function formatCoverageText(pct) {
    if (pct === null) return '—';
    return pct.toLocaleString('id-ID', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + '%';
}

function formatDeltaPct(pct, basePct) {
    if (pct === null || basePct === null) return { text: '—', tone: 'flat' };
    const diff = Math.round((pct - basePct) * 100) / 100;
    const abs = Math.abs(diff).toLocaleString('id-ID', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (diff > 0) return { text: '+' + abs + '%', tone: 'up' };
    if (diff < 0) return { text: '−' + abs + '%', tone: 'down' };
    return { text: '+0,00%', tone: 'flat' };
}

function economyParamStatus(field, value, defaultIdr, risk) {
    const tight = risk !== 'Rendah';
    if (value === null) return { label: '—', cls: '' };
    switch (field) {
        case 'idr_per_coin':
            if (defaultIdr === null || value === defaultIdr) return { label: 'Stabil', cls: 'status-ideal' };
            if (value > defaultIdr) {
                if (risk === 'Tinggi' || risk === 'Kritis') return { label: 'Rawan', cls: 'status-risky' };
                return { label: 'Waspada', cls: 'status-tighten' };
            }
            return { label: 'Turun', cls: 'status-tighten' };
        case 'cashout_fee_pct':
            if (!tight) {
                if (value === 0n) return { label: 'Rawan', cls: 'status-risky' };
                return value >= 8n && value <= 12n ? { label: 'Ideal', cls: 'status-ideal' }
                    : { label: 'Perketat', cls: 'status-tighten' };
            }
            if (value < 8n) return { label: 'Rawan', cls: 'status-risky' };
            return value >= 12n && value <= 18n ? { label: 'Ideal', cls: 'status-ideal' }
                : { label: 'Perketat', cls: 'status-tighten' };
        case 'min_cashout_coin':
            if (value >= 50n && value <= 150n) return { label: 'Ideal', cls: 'status-ideal' };
            if (value < 25n) return { label: 'Rawan', cls: 'status-risky' };
            return { label: 'Perketat', cls: 'status-tighten' };
        case 'daily_cap_coin':
            if (!tight) {
                if (value >= 25n && value <= 50n) return { label: 'Ideal', cls: 'status-ideal' };
                if (value > 100n) return { label: 'Rawan', cls: 'status-risky' };
                return { label: 'Perketat', cls: 'status-tighten' };
            }
            if (value >= 15n && value <= 30n) return { label: 'Ideal', cls: 'status-ideal' };
            if (value > 50n) return { label: 'Rawan', cls: 'status-risky' };
            return { label: 'Perketat', cls: 'status-tighten' };
        case 'daily_cashout_cap_coin':
            if (value === 0n) return { label: 'Rawan', cls: 'status-risky' };
            if (!tight) {
                return value >= 150n && value <= 300n ? { label: 'Ideal', cls: 'status-ideal' }
                    : { label: 'Perketat', cls: 'status-tighten' };
            }
            if (value >= 100n && value <= 150n) return { label: 'Ideal', cls: 'status-ideal' };
            if (value > 300n) return { label: 'Rawan', cls: 'status-risky' };
            return { label: 'Perketat', cls: 'status-tighten' };
        case 'topup_spread_pct':
            if (value === 0n) return { label: 'Rawan', cls: 'status-risky' };
            return value >= 2n && value <= 5n ? { label: 'Ideal', cls: 'status-ideal' }
                : { label: 'Perketat', cls: 'status-tighten' };
        default:
            return { label: '—', cls: '' };
    }
}

function makeEconomyChipIcon(tone) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 16 16');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('stroke', 'currentColor');
    path.setAttribute('stroke-width', '1.6');
    path.setAttribute('stroke-linecap', 'round');
    path.setAttribute('stroke-linejoin', 'round');
    if (tone === 'ok') {
        path.setAttribute('d', 'M3.5 8.5 6.5 11.5 12.5 4.5');
    } else if (tone === 'warn' || tone === 'danger') {
        path.setAttribute('d', 'M8 2.5 14 13H2L8 2.5Zm0 4.2v3m0 1.8h.01');
    } else {
        path.setAttribute('d', 'M8 3.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9Zm0 3.2v2.8m0 1.5h.01');
    }
    svg.appendChild(path);
    return svg;
}

function workEconomyImpact(fieldKey, idr, defaultIdr) {
    if (fieldKey === 'idr_per_coin') {
        if (idr === null) {
            return { name: 'Kurs', label1: 'Liabilitas', val1: '—', label2: 'Cakupan', val2: '—', note: 'Input kurs belum valid' };
        }
        if (defaultIdr === null || idr === defaultIdr) {
            return { name: 'Kurs', label1: 'Liabilitas', val1: '=', label2: 'Cakupan', val2: '=', note: 'Tidak ada efek windfall' };
        }
        if (idr > defaultIdr) {
            return { name: 'Kurs', label1: 'Liabilitas', val1: '↑', label2: 'Cakupan', val2: '↓', note: 'Efek windfall pemegang Coin' };
        }
        return { name: 'Kurs', label1: 'Liabilitas', val1: '↓', label2: 'Cakupan', val2: '↑', note: 'Nilai tukar Coin pekerja ↓' };
    }
    const base = WORK_ECONOMY_IMPACTS[fieldKey];
    return { name: base.name, label1: 'Kas', val1: base.kas, label2: 'Suplai', val2: base.supply, note: base.note };
}

function updateWorkEconomyGuide(form, activeFieldName) {
    const card = form?.closest('#work-economy-policy');
    const guide = card?.querySelector('#work-economy-guide');
    if (!form || !guide) return;

    const fieldKey = activeFieldName && Object.hasOwn(WORK_ECONOMY_IMPACTS, activeFieldName)
        ? activeFieldName
        : 'idr_per_coin';

    for (const row of guide.querySelectorAll('tr[data-matrix-row]')) {
        row.classList.toggle('is-active', row.dataset.matrixRow === fieldKey);
    }

    const supplyRaw = (form.dataset.coinSupply || '').trim();
    const treasuryRaw = (form.dataset.treasuryRp || '').trim();
    if (!/^\\d+$/.test(supplyRaw) || !/^-?\\d+$/.test(treasuryRaw)) return;
    const supply = BigInt(supplyRaw);
    const treasury = BigInt(treasuryRaw);

    const values = {
        idr_per_coin: parseEconomyBigInt(form.elements.idr_per_coin),
        cashout_fee_pct: parseEconomyBigInt(form.elements.cashout_fee_pct),
        min_cashout_coin: parseEconomyBigInt(form.elements.min_cashout_coin),
        daily_cap_coin: parseEconomyBigInt(form.elements.daily_cap_coin),
        daily_cashout_cap_coin: parseEconomyBigInt(form.elements.daily_cashout_cap_coin),
        topup_spread_pct: parseEconomyBigInt(form.elements.topup_spread_pct),
    };
    const idr = values.idr_per_coin;
    const feePct = values.cashout_fee_pct;
    const dailyCashoutCap = values.daily_cashout_cap_coin;
    const spreadPct = values.topup_spread_pct;
    const defaultIdrRaw = (form.elements.idr_per_coin.defaultValue || '').trim();
    const defaultIdr = /^\\d+$/.test(defaultIdrRaw) ? BigInt(defaultIdrRaw) : null;

    const impact = workEconomyImpact(fieldKey, idr, defaultIdr);
    const impactName = guide.querySelector('[data-guide-impact-name]');
    const impactLabel1 = guide.querySelector('[data-guide-impact-label1]');
    const impactVal1 = guide.querySelector('[data-guide-impact-val1]');
    const impactLabel2 = guide.querySelector('[data-guide-impact-label2]');
    const impactVal2 = guide.querySelector('[data-guide-impact-val2]');
    const impactNote = guide.querySelector('[data-guide-impact-note]');
    if (impactName) impactName.textContent = impact.name;
    if (impactLabel1) impactLabel1.textContent = impact.label1;
    if (impactVal1) impactVal1.textContent = impact.val1;
    if (impactLabel2) impactLabel2.textContent = impact.label2;
    if (impactVal2) impactVal2.textContent = impact.val2;
    if (impactNote) impactNote.textContent = impact.note;

    const liabilityAfterEl = form.querySelector('[data-liability-after]');
    const coverageAfterEl = guide.querySelector('[data-guide-coverage-after]');
    const coverageDeltaEl = guide.querySelector('[data-guide-coverage-delta]');
    const riskAfterEl = guide.querySelector('[data-guide-risk-after]');
    const surplusEl = guide.querySelector('[data-guide-surplus]');
    const gaugeBefore = card.querySelector('[data-gauge-before]');
    const gaugeAfter = card.querySelector('[data-gauge-after]');
    const gaugeOverlap = card.querySelector('[data-gauge-overlap]');
    const baseCovRaw = (guide.dataset.baseCoverage || '').trim();
    const baseCov = baseCovRaw !== '' && Number.isFinite(Number(baseCovRaw)) ? Number(baseCovRaw) : null;
    let projectedRisk = null;

    if (idr !== null) {
        const liability = supply * idr;
        const pct = computeCoverageNumber(treasury, liability);
        projectedRisk = projectEconomyRisk(treasury, liability);
        const delta = formatDeltaPct(pct, baseCov);
        const diffRp = treasury - liability;
        if (liabilityAfterEl) liabilityAfterEl.textContent = formatRpBigInt(liability);
        if (coverageAfterEl) coverageAfterEl.textContent = formatCoverageText(pct);
        if (coverageDeltaEl) {
            coverageDeltaEl.textContent = delta.text;
            coverageDeltaEl.dataset.deltaTone = delta.tone;
        }
        if (riskAfterEl) {
            riskAfterEl.textContent = projectedRisk;
            riskAfterEl.className = 'guide-risk-badge ' + (WORK_ECONOMY_RISK_CLASSES[projectedRisk] || '');
        }
        if (surplusEl) {
            if (diffRp >= 0n) {
                surplusEl.textContent = 'Surplus +' + formatRpBigInt(diffRp);
                surplusEl.dataset.surplusTone = 'ok';
            } else {
                surplusEl.textContent = 'Defisit ' + formatRpBigInt(diffRp);
                surplusEl.dataset.surplusTone = 'danger';
            }
        }
        if (gaugeAfter) {
            if (pct === null) {
                gaugeAfter.setAttribute('visibility', 'hidden');
                if (gaugeBefore) {
                    gaugeBefore.setAttribute('r', '4.5');
                    gaugeBefore.setAttribute('fill', '#94a3b8');
                }
                if (gaugeOverlap) gaugeOverlap.hidden = true;
            } else {
                const afterCx = Math.min(Math.max(pct, 0), 125) * 2;
                const beforeCx = baseCov !== null ? Math.min(Math.max(baseCov, 0), 125) * 2 : null;
                const stacked = beforeCx !== null && Math.abs(afterCx - beforeCx) < 4;
                const exact = beforeCx !== null && Math.abs(afterCx - beforeCx) < 0.05;
                gaugeAfter.setAttribute('cx', afterCx.toFixed(1));
                gaugeAfter.removeAttribute('visibility');
                if (stacked) {
                    if (gaugeBefore) {
                        gaugeBefore.setAttribute('r', '7.4');
                        gaugeBefore.setAttribute('fill', '#64748b');
                    }
                    gaugeAfter.setAttribute('r', '3.8');
                    gaugeAfter.setAttribute('stroke', '#0f172a');
                    gaugeAfter.setAttribute('stroke-width', '1.2');
                    if (gaugeOverlap) {
                        gaugeOverlap.hidden = false;
                        gaugeOverlap.textContent = exact ? 'Sama' : 'Bertumpuk';
                    }
                } else {
                    if (gaugeBefore) {
                        gaugeBefore.setAttribute('r', '4.5');
                        gaugeBefore.setAttribute('fill', '#94a3b8');
                    }
                    gaugeAfter.setAttribute('r', '5.0');
                    gaugeAfter.setAttribute('stroke', '#f0f9ff');
                    gaugeAfter.setAttribute('stroke-width', '1.5');
                    if (gaugeOverlap) gaugeOverlap.hidden = true;
                }
            }
        }
    } else {
        if (liabilityAfterEl) liabilityAfterEl.textContent = '—';
        if (coverageAfterEl) coverageAfterEl.textContent = '—';
        if (coverageDeltaEl) {
            coverageDeltaEl.textContent = '—';
            coverageDeltaEl.dataset.deltaTone = 'flat';
        }
        if (riskAfterEl) {
            riskAfterEl.textContent = '—';
            riskAfterEl.className = 'guide-risk-badge';
        }
        if (surplusEl) {
            surplusEl.textContent = '—';
            surplusEl.dataset.surplusTone = 'flat';
        }
        if (gaugeAfter) gaugeAfter.setAttribute('visibility', 'hidden');
        if (gaugeBefore) {
            gaugeBefore.setAttribute('r', '4.5');
            gaugeBefore.setAttribute('fill', '#94a3b8');
        }
        if (gaugeOverlap) gaugeOverlap.hidden = true;
    }

    const topupUserEl = guide.querySelector('[data-sim-topup-user]');
    const topupKasEl = guide.querySelector('[data-sim-topup-kas]');
    const topupGrossEl = guide.querySelector('[data-sim-topup-gross]');
    const topupSpreadEl = guide.querySelector('[data-sim-topup-spread]');
    if (idr !== null && spreadPct !== null) {
        const gross = 100n * idr;
        const spread = (gross * spreadPct + 99n) / 100n;
        const total = gross + spread;
        if (topupUserEl) topupUserEl.textContent = '−' + formatRpBigInt(total);
        if (topupKasEl) topupKasEl.textContent = '+' + formatRpBigInt(total);
        if (topupGrossEl) topupGrossEl.textContent = formatRpCompact(gross);
        if (topupSpreadEl) topupSpreadEl.textContent = formatRpCompact(spread);
    } else {
        for (const el of [topupUserEl, topupKasEl, topupGrossEl, topupSpreadEl]) {
            if (el) el.textContent = '—';
        }
    }

    const cashoutUserEl = guide.querySelector('[data-sim-cashout-user]');
    const cashoutKasEl = guide.querySelector('[data-sim-cashout-kas]');
    const cashoutFeeEl = guide.querySelector('[data-sim-cashout-fee]');
    const cashoutWarnEl = guide.querySelector('[data-sim-cashout-warn]');
    if (idr !== null && feePct !== null) {
        const gross = 100n * idr;
        const fee = (gross * feePct) / 100n;
        const net = gross - fee;
        if (cashoutUserEl) cashoutUserEl.textContent = '+' + formatRpBigInt(net);
        if (cashoutKasEl) cashoutKasEl.textContent = '−' + formatRpBigInt(net);
        if (cashoutFeeEl) cashoutFeeEl.textContent = '+' + formatRpCompact(fee);
        if (cashoutWarnEl) {
            if (treasury < net) {
                cashoutWarnEl.hidden = false;
                cashoutWarnEl.title = 'Kas kurang ' + formatRpBigInt(net - treasury) + ' untuk cashout 100 Coin';
            } else {
                cashoutWarnEl.hidden = true;
                cashoutWarnEl.removeAttribute('title');
            }
        }
    } else {
        for (const el of [cashoutUserEl, cashoutKasEl, cashoutFeeEl]) {
            if (el) el.textContent = '—';
        }
        if (cashoutWarnEl) cashoutWarnEl.hidden = true;
    }

    const activeRisk = projectedRisk || (guide.dataset.baseRisk || 'Rendah');
    const isTight = activeRisk !== 'Rendah';
    const refModeEl = guide.querySelector('[data-guide-ref-mode]');
    if (refModeEl) {
        refModeEl.textContent = isTight ? 'Ketat · ' + activeRisk : 'Normal · Rendah';
    }
    const idealLabels = {
        idr_per_coin: 'Stabil',
        cashout_fee_pct: isTight ? '12–18%' : '8–12%',
        min_cashout_coin: '50–150',
        daily_cap_coin: isTight ? '15–30' : '25–50',
        daily_cashout_cap_coin: isTight ? '100–150' : '150–300',
        topup_spread_pct: '2–5%',
    };
    const currentLabels = {
        idr_per_coin: idr !== null ? formatRpBigInt(idr) : '—',
        cashout_fee_pct: feePct !== null ? String(feePct) + '%' : '—',
        min_cashout_coin: values.min_cashout_coin !== null ? values.min_cashout_coin.toLocaleString('id-ID') : '—',
        daily_cap_coin: values.daily_cap_coin !== null ? values.daily_cap_coin.toLocaleString('id-ID') : '—',
        daily_cashout_cap_coin: dailyCashoutCap !== null ? dailyCashoutCap.toLocaleString('id-ID') : '—',
        topup_spread_pct: spreadPct !== null ? String(spreadPct) + '%' : '—',
    };
    for (const [name, val] of Object.entries(values)) {
        const row = guide.querySelector('tr[data-matrix-row="' + name + '"]');
        if (!row) continue;
        const curEl = row.querySelector('[data-matrix-current]');
        const idealEl = row.querySelector('[data-matrix-ideal]');
        const statusEl = row.querySelector('[data-matrix-status]');
        if (curEl) curEl.textContent = currentLabels[name];
        if (idealEl) idealEl.textContent = idealLabels[name];
        if (statusEl) {
            const st = economyParamStatus(name, val, defaultIdr, activeRisk);
            statusEl.textContent = st.label;
            statusEl.className = 'guide-status-chip ' + st.cls;
        }
    }

    const chipsEl = card.querySelector('[data-economy-chips]');
    if (!chipsEl) return;
    const allValid = Object.values(values).every((v) => v !== null);
    const chips = [];
    if (!allValid) {
        chips.push({ tone: 'neutral', text: 'Input belum lengkap' });
    } else {
        const liability = supply * idr;
        const diffRp = treasury - liability;
        if (diffRp < 0n) {
            chips.push({ tone: 'danger', text: 'Kurang Kas: ' + formatRpBigInt(diffRp) });
        } else {
            chips.push({ tone: 'ok', text: 'Surplus Kas: +' + formatRpBigInt(diffRp) });
        }
        if (defaultIdr !== null && idr > defaultIdr) {
            chips.push({ tone: 'warn', text: 'Efek Windfall Kurs' });
        }
        if (dailyCashoutCap === 0n) {
            chips.push({ tone: 'warn', text: 'Tanpa Rem Harian' });
        } else {
            chips.push({ tone: 'ok', text: 'Rem Harian: ' + dailyCashoutCap.toLocaleString('id-ID') + ' Coin' });
        }
        if (feePct === 0n) {
            chips.push({ tone: 'warn', text: 'Fee Cashout: 0%' });
        } else {
            chips.push({ tone: 'ok', text: 'Fee Masuk Kas: ' + String(feePct) + '%' });
        }
        if (spreadPct === 0n) {
            chips.push({ tone: 'warn', text: 'Spread Top-up: 0%' });
        } else {
            chips.push({ tone: 'ok', text: 'Spread Top-up: ' + String(spreadPct) + '%' });
        }
    }
    const chipNodes = chips.map((chip) => {
        const span = document.createElement('span');
        span.className = 'status-chip';
        span.dataset.chipTone = chip.tone;
        span.appendChild(makeEconomyChipIcon(chip.tone));
        span.appendChild(document.createTextNode(chip.text));
        return span;
    });
    chipsEl.replaceChildren(...chipNodes);
}

dashboard.addEventListener('input', (event) => {
    const input = event.target;
    if (!input.matches('#work-economy-form input[type="number"]')) return;
    input.setCustomValidity(input.value && !/^[0-9]{1,7}$/.test(input.value) ? 'Masukkan bilangan bulat.' : '');
    updateWorkEconomyGuide(input.form, input.name);
});

dashboard.addEventListener('focusin', (event) => {
    const input = event.target;
    if (!input.matches('#work-economy-form input[type="number"]')) return;
    updateWorkEconomyGuide(input.form, input.name);
});

function syncWorkEconomyConfirm() {
    confirmButton.disabled = workEconomyConfirmation.value !== workEconomyConfirmation.pattern;
}

function formatRp(value) {
    return 'Rp ' + String(Math.abs(value)).replace(/\\B(?=(\\d{3})+(?!\\d))/g, '.');
}

function updateBankBalanceModal() {
    if (!bankBalanceDetails || bankBalanceDetails.disabled || !pendingAction) return;
    const selected = bankBalanceDetails.querySelector('input[name="direction"]:checked');
    const isDebit = selected?.value === 'debit';
    const impact = bankBalanceDetails.querySelector('#bank-balance-impact');
    const impactText = bankBalanceDetails.querySelector('[data-bank-balance-impact-text]');
    const amountInput = bankBalanceDetails.querySelector('[data-bank-balance-amount]');
    const reasonInput = bankBalanceDetails.querySelector('[data-bank-balance-reason]');
    const beforeEl = bankBalanceDetails.querySelector('[data-balance-before]');
    const afterEl = bankBalanceDetails.querySelector('[data-balance-after]');
    const confirmCheckbox = bankBalanceDetails.querySelector('[data-bank-balance-confirm]');
    const current = Number(pendingAction.dataset.currentBalance);
    const rawAmount = amountInput ? amountInput.value.trim() : '';
    const amountValid = /^[0-9]{1,9}$/.test(rawAmount);
    const amount = amountValid ? Number(rawAmount) : 0;
    const amountOk = amountValid && amount >= 1 && amount <= 100000000;
    const reason = reasonInput ? reasonInput.value.trim() : '';
    const reasonOk = reason.length >= 1 && reason.length <= 200;

    impact.classList.toggle('impact-warning', !isDebit);
    impact.classList.toggle('impact-danger', isDebit);
    impactText.textContent = isDebit
        ? 'Aksi ini menulis jurnal penyesuaian debit yang mengurangi saldo nasabah dan mencatat lawan akun pada kas/treasury Celeste Bank. Pastikan nominal dan alasan koreksi sudah tepat sebelum mengonfirmasi.'
        : 'Aksi ini menulis jurnal penyesuaian kredit yang menambah saldo nasabah dan mencatat lawan akun pada kas/treasury Celeste Bank. Pastikan nominal dan alasan koreksi sudah tepat sebelum mengonfirmasi.';

    if (beforeEl) beforeEl.textContent = Number.isFinite(current) ? formatRp(current) : '—';
    if (afterEl) {
        if (!Number.isFinite(current) || !amountOk) {
            afterEl.textContent = '—';
        } else {
            const next = isDebit ? current - amount : current + amount;
            afterEl.textContent = (next < 0 ? '−' : '') + formatRp(next);
        }
    }
    confirmButton.disabled = !(amountOk && reasonOk && confirmCheckbox?.checked);
}

function updateBankFreezeModal(mode, word, globalFrozen) {
    if (!bankFreezeDetails) return;
    const impact = bankFreezeDetails.querySelector('#bank-freeze-impact');
    const impactText = bankFreezeDetails.querySelector('[data-bank-impact-text]');
    const wordEl = bankFreezeDetails.querySelector('[data-bank-confirm-word]');
    const input = bankFreezeDetails.querySelector('[data-bank-freeze-input]');
    impact.classList.toggle('impact-warning', mode === 'web_only');
    impact.classList.toggle('impact-danger', mode === 'full');
    impact.classList.toggle('impact-restore', mode === 'normal');
    if (mode === 'web_only') {
        impactText.textContent = 'Akses Web/API /bank (termasuk /bank/*, /api/bank/*, dan WebSocket) akan ditahan dengan HTTP 503. Transaksi gateway Python seperti checkout /app dan Shop /work tetap berjalan normal.';
    } else if (mode === 'full') {
        impactText.textContent = 'Akses Web/API /bank sekaligus seluruh transaksi gateway Python Bank akan ditahan. Checkout dan pembayaran /app, login/sesi pekerja /work, serta top-up/cashout Shop /work akan ditolak sementara hingga dibuka kembali.';
    } else {
        impactText.textContent = globalFrozen
            ? 'Freeze khusus /bank akan dinonaktifkan sehingga status /bank kembali normal secara independen. Selama Freeze Global masih aktif, akses /bank, checkout /app, dan Shop /work tetap ditahan oleh Freeze Global.'
            : 'Freeze khusus /bank akan dinonaktifkan. Akses Web/API /bank, checkout /app, dan Shop /work akan kembali berjalan normal dengan sesi yang tersimpan.';
    }
    wordEl.textContent = word;
    input.value = '';
    input.dataset.expectedWord = word;
    input.pattern = word;
    input.maxLength = word.length;
    confirmButton.disabled = true;
}

function syncBankFreezeConfirm() {
    if (!bankFreezeDetails || bankFreezeDetails.disabled) return;
    const input = bankFreezeDetails.querySelector('[data-bank-freeze-input]');
    confirmButton.disabled = !input || input.value !== input.dataset.expectedWord;
}

function updateWorkFreezeModal(actionKind, word, globalFrozen) {
    if (!workFreezeDetails) return;
    const impact = workFreezeDetails.querySelector('#work-freeze-impact');
    const impactText = workFreezeDetails.querySelector('[data-work-freeze-impact-text]');
    const wordEl = workFreezeDetails.querySelector('[data-work-freeze-confirm-word]');
    const input = workFreezeDetails.querySelector('[data-work-freeze-input]');
    const isFreeze = actionKind === 'freeze';
    impact.classList.toggle('impact-danger', isFreeze);
    impact.classList.toggle('impact-restore', !isFreeze);
    if (isFreeze) {
        impactText.textContent = 'Akses portal Celeste Work (/work, termasuk /work/*, /api/work/*, dan WebSocket) akan ditahan dengan HTTP 503. Sesi pekerja tetap tersimpan dan portal /app, /bank, /control/, serta /vault/ tidak terpengaruh.';
    } else {
        impactText.textContent = globalFrozen
            ? 'Freeze khusus /work akan dinonaktifkan sehingga status /work kembali normal secara independen. Selama Freeze Global masih aktif, akses /work tetap ditahan oleh Freeze Global.'
            : 'Freeze khusus /work akan dinonaktifkan. Akses portal Celeste Work (/work) akan kembali berjalan normal dengan sesi yang tersimpan.';
    }
    wordEl.textContent = word;
    input.value = '';
    input.dataset.expectedWord = word;
    input.pattern = word;
    input.maxLength = word.length;
    confirmButton.disabled = true;
}

function syncWorkFreezeConfirm() {
    if (!workFreezeDetails || workFreezeDetails.disabled) return;
    const input = workFreezeDetails.querySelector('[data-work-freeze-input]');
    confirmButton.disabled = !input || input.value !== input.dataset.expectedWord;
}

function updateElevation() {
    let overrideExpired = false;
    for (const counter of dashboard.querySelectorAll('[data-elevation-seconds]')) {
        const deadline = elevationDeadlines.get(counter.dataset.elevationSeconds);
        const seconds = Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
        const display = counter.dataset.elevationFormat === 'mmss' ? formatCountdown(seconds) : String(seconds);
        if (counter.textContent !== display) {
            counter.textContent = display;
            if (seconds === 0 && counter.closest('#app-override')) overrideExpired = true;
        }
        if (seconds === 0 && counter.dataset.elevationSeconds === 'billing') {
            for (const action of dashboard.querySelectorAll('[data-billing-action]')) action.disabled = true;
        }
        if (seconds === 0 && counter.dataset.elevationSeconds === 'bank-session') {
            for (const action of dashboard.querySelectorAll('[data-bank-session-action]')) action.disabled = true;
        }
        if (seconds === 0 && counter.dataset.elevationSeconds === 'bank-payment') {
            for (const action of dashboard.querySelectorAll('[data-bank-reconcile-action]')) action.disabled = true;
        }
        if (seconds === 0 && counter.dataset.elevationSeconds === 'bank-balance') {
            for (const action of dashboard.querySelectorAll('[data-bank-balance-action]')) action.disabled = true;
        }
        if (seconds === 0 && counter.dataset.elevationSeconds === 'work-session') {
            for (const action of dashboard.querySelectorAll('[data-work-session-action]')) action.disabled = true;
        }
        if (seconds === 0 && counter.dataset.elevationSeconds === 'work-shop') {
            for (const action of dashboard.querySelectorAll('[data-work-shop-action]')) action.disabled = true;
            syncWorkShopConfirm();
        }
        if (seconds === 0 && counter.dataset.elevationSeconds === 'work-coin') {
            for (const action of dashboard.querySelectorAll('[data-work-coin-action]')) action.disabled = true;
            updateWorkCoinModal();
        }
    }
    const overrideTable = dashboard.querySelector('[data-override-table]');
    if (overrideTable) {
        for (const action of overrideTable.querySelectorAll('[data-override-action]')) {
            if (elevationDeadlines.get(action.dataset.overrideAction) <= performance.now()) action.disabled = true;
        }
        const overrideCounters = dashboard.querySelectorAll('#app-override [data-elevation-seconds]');
        if ([...overrideCounters].every((counter) => counter.textContent === '0')) overrideTable.remove();
    }
    if (overrideExpired && !restricted && !button.disabled && !dialog.open
            && !elevationDeadlines.has('work-coin')) refresh.requestSubmit();
}

function resetElevation() {
    elevationDeadlines.clear();
    const now = performance.now();
    for (const counter of dashboard.querySelectorAll('[data-elevation-seconds]')) {
        const initial = Number(counter.dataset.initialSeconds ?? counter.textContent);
        elevationDeadlines.set(counter.dataset.elevationSeconds, now + initial * 1000);
    }
}

function replaceSnapshot(html) {
    const fragment = document.createElement('template');
    fragment.innerHTML = html;
    const ids = ['dashboard-status', 'dashboard-panels'];
    const incoming = ids.map((id) => fragment.content.querySelector('#' + id));
    if (incoming.some((element) => !element)) throw new Error();

    const focused = document.activeElement;
    for (const selector of ['#cb-audit-search', '#cb-audit-kind']) {
        const previous = dashboard.querySelector(selector);
        const replacement = incoming[1].querySelector(selector);
        if (previous && replacement) {
            replacement.value = previous.value;
            if (replacement.value !== previous.value) replacement.value = '';
        }
    }
    const nextHelp = incoming[1].querySelector('#shortcut-help');
    nextHelp.open = dashboard.querySelector('#shortcut-help').open;
    for (const confirmation of dashboard.querySelectorAll('[data-freeze-confirmation]')) {
        const nextConfirmation = incoming[1].querySelector('#' + confirmation.id);
        if (nextConfirmation && confirmation.pattern === nextConfirmation.pattern) {
            nextConfirmation.value = confirmation.value;
        }
    }
    for (const [index, id] of ids.entries()) {
        document.getElementById(id).replaceWith(incoming[index]);
    }
    for (const table of dashboard.querySelectorAll('[data-account-table]')) {
        const filter = filters.get(table.dataset.accountTable);
        if (!filter) continue;
        table.querySelector('[data-search]').value = filter[0];
        table.querySelector('[data-state-filter]').value = filter[1];
        applyFilter(table);
    }
    restoreTabs();
    const economyForm = dashboard.querySelector('#work-economy-form');
    if (economyForm) updateWorkEconomyGuide(economyForm, 'idr_per_coin');
    applyCbUiState();
    const auditPanel = dashboard.querySelector('#cb-history-audit');
    if (auditPanel?.querySelector('#cb-audit-search')) applyAuditFilter(auditPanel);
    if (pendingCbMessage) {
        const cbResult = dashboard.querySelector('#cb-action-result');
        if (cbResult) {
            cbResult.textContent = pendingCbMessage.text;
            cbResult.dataset.tone = pendingCbMessage.tone;
        }
        pendingCbMessage = undefined;
    }
    if (focused.id && !focused.isConnected) {
        const replacement = document.getElementById(focused.id);
        if (replacement) replacement.focus({preventScroll: true});
    }
    resetElevation();
}

function endAccess() {
    restricted = true;
    notice.textContent = 'Akses berakhir. Membuka halaman akses…';
    dashboard.hidden = true;
    dashboard.replaceChildren();
    window.location.replace(refresh.action);
}

refresh.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (restricted || button.disabled || dialog.open) return;
    button.disabled = true;
    button.textContent = 'Memuat…';
    notice.textContent = 'Sedang memuat ringkasan.';
    dashboard.setAttribute('aria-busy', 'true');
    try {
        const response = await fetch(refresh.dataset.endpoint, {
            headers: {Accept: 'text/html'},
            cache: 'no-store',
        });
        if (response.status === 403) {
            endAccess();
            return;
        }
        if (!response.ok || !response.headers.get('content-type')?.startsWith('text/html')) {
            throw new Error();
        }
        replaceSnapshot(await response.text());
        notice.textContent = 'Ringkasan diperbarui.';
    } catch {
        notice.textContent = 'Gagal memuat ringkasan. Coba lagi.';
    } finally {
        dashboard.removeAttribute('aria-busy');
        if (!restricted) {
            button.disabled = false;
            button.textContent = 'Muat Ulang Ringkasan';
        }
    }
});

function confirmAction(action) {
    if (restricted || button.disabled || dialog.open || action.disabled) return;
    const override = action.dataset.overrideAction;
    const bankSession = action.hasAttribute('data-bank-session-action');
    const bankReconcile = action.dataset.bankReconcileAction;
    const bankBalance = action.hasAttribute('data-bank-balance-action');
    const workSession = action.hasAttribute('data-work-session-action');
    const workShop = action.hasAttribute('data-work-shop-action');
    const workCoin = action.hasAttribute('data-work-coin-action');
    const workAdminSession = action.hasAttribute('data-work-admin-session-action');
    const workEconomy = action.hasAttribute('data-work-economy-action');
    const bankFreeze = action.dataset.bankFreezeAction;
    const workFreeze = action.dataset.workFreezeAction;
    if (!dialog.showModal) {
        if (!override && !bankSession && !bankReconcile && !bankBalance && !workSession && !workShop
                && !workCoin && !workAdminSession && !workEconomy && !bankFreeze && !workFreeze
                && window.confirm(action.dataset.confirm)) {
            submitAction(action.form, action);
        }
        return;
    }
    pendingAction = action;
    dialogForm.reset();
    if (overrideDetails) {
        overrideDetails.hidden = overrideDetails.disabled = !override;
        for (const group of overrideDetails.querySelectorAll('[data-override-fields]')) {
            group.hidden = group.disabled = group.dataset.overrideFields !== override;
        }
        overrideDetails.querySelector('[data-override-validation]').textContent = '';
    }
    if (bankSessionDetails) {
        bankSessionDetails.hidden = bankSessionDetails.disabled = !bankSession;
    }
    if (bankReconcileDetails) {
        bankReconcileDetails.hidden = bankReconcileDetails.disabled = !bankReconcile;
    }
    if (bankBalanceDetails) {
        bankBalanceDetails.hidden = bankBalanceDetails.disabled = !bankBalance;
    }
    if (workSessionDetails) {
        workSessionDetails.hidden = workSessionDetails.disabled = !workSession;
    }
    if (workShopDetails) {
        workShopDetails.hidden = workShopDetails.disabled = !workShop;
    }
    if (workCoinDetails) {
        workCoinDetails.hidden = workCoinDetails.disabled = !workCoin;
    }
    if (workAdminSessionDetails) {
        workAdminSessionDetails.hidden = workAdminSessionDetails.disabled = !workAdminSession;
    }
    if (workEconomyDetails) {
        workEconomyDetails.hidden = workEconomyDetails.disabled = !workEconomy;
    }
    if (bankFreezeDetails) {
        bankFreezeDetails.hidden = bankFreezeDetails.disabled = !bankFreeze;
    }
    if (workFreezeDetails) {
        workFreezeDetails.hidden = workFreezeDetails.disabled = !workFreeze;
    }
    if (bankSession && bankSessionDetails) {
        updateBankSessionModal();
    } else if (bankReconcile && bankReconcileDetails) {
        updateBankReconcileModal(bankReconcile);
    } else if (bankBalance && bankBalanceDetails) {
        updateBankBalanceModal();
    } else if (workSession && workSessionDetails) {
        syncWorkSessionConfirm();
    } else if (workShop && workShopDetails) {
        syncWorkShopConfirm();
    } else if (workCoin && workCoinDetails) {
        updateWorkCoinModal();
    } else if (workAdminSession && workAdminSessionDetails) {
        updateWorkAdminSessionModal(action.dataset.confirmWord);
    } else if (workEconomy && workEconomyDetails) {
        const rate = action.form.elements.idr_per_coin;
        workEconomyDetails.querySelector('[data-windfall]').hidden = rate.valueAsNumber <= Number(rate.defaultValue);
        syncWorkEconomyConfirm();
    } else if (bankFreeze && bankFreezeDetails) {
        updateBankFreezeModal(bankFreeze, action.dataset.confirmWord, action.dataset.globalFrozen === '1');
    } else if (workFreeze && workFreezeDetails) {
        updateWorkFreezeModal(workFreeze, action.dataset.confirmWord, action.dataset.globalFrozen === '1');
    } else {
        confirmButton.disabled = false;
    }
    dialog.querySelector('#confirmation-message').textContent = action.dataset.confirm;
    dialog.returnValue = 'cancel';
    dialog.showModal();
}

if (bankSessionDetails) {
    bankSessionDetails.addEventListener('change', updateBankSessionModal);
}
if (bankReconcileDetails) {
    bankReconcileDetails.addEventListener('change', syncBankReconcileConfirm);
}
if (bankBalanceDetails) {
    bankBalanceDetails.addEventListener('change', updateBankBalanceModal);
    bankBalanceDetails.addEventListener('input', updateBankBalanceModal);
}
if (workSessionDetails) {
    workSessionDetails.addEventListener('change', syncWorkSessionConfirm);
}
if (workShopDetails) {
    workShopDetails.addEventListener('change', syncWorkShopConfirm);
}
if (workCoinDetails) {
    workCoinDetails.addEventListener('input', updateWorkCoinModal);
}
if (workAdminSessionDetails) {
    workAdminSessionDetails.addEventListener('input', syncWorkAdminSessionConfirm);
}
if (workEconomyConfirmation) {
    workEconomyConfirmation.addEventListener('input', syncWorkEconomyConfirm);
}
if (bankFreezeDetails) {
    bankFreezeDetails.addEventListener('input', syncBankFreezeConfirm);
}
if (workFreezeDetails) {
    workFreezeDetails.addEventListener('input', syncWorkFreezeConfirm);
}

dialogForm.addEventListener('submit', (event) => {
    if (event.submitter?.value !== 'confirm') return;
    event.preventDefault();
    const action = pendingAction;
    if (!action?.isConnected) return;
    const bankSession = action.hasAttribute('data-bank-session-action');
    const bankReconcile = action.dataset.bankReconcileAction;
    const bankBalance = action.hasAttribute('data-bank-balance-action');
    const workSession = action.hasAttribute('data-work-session-action');
    const workShop = action.hasAttribute('data-work-shop-action');
    const workCoin = action.hasAttribute('data-work-coin-action');
    const workAdminSession = action.hasAttribute('data-work-admin-session-action');
    const workEconomy = action.hasAttribute('data-work-economy-action');
    const bankFreeze = action.dataset.bankFreezeAction;
    const workFreeze = action.dataset.workFreezeAction;
    if (bankReconcile && bankReconcileDetails) {
        const checkbox = bankReconcileDetails.querySelector('[data-bank-reconcile-confirm]');
        if (!checkbox?.checked) return;
    }
    if (bankBalance && bankBalanceDetails) {
        const amountInput = bankBalanceDetails.querySelector('[data-bank-balance-amount]');
        const reasonInput = bankBalanceDetails.querySelector('[data-bank-balance-reason]');
        const checkbox = bankBalanceDetails.querySelector('[data-bank-balance-confirm]');
        const rawAmount = amountInput ? amountInput.value.trim() : '';
        const amount = /^[0-9]{1,9}$/.test(rawAmount) ? Number(rawAmount) : 0;
        const reason = reasonInput ? reasonInput.value.trim() : '';
        if (!checkbox?.checked || amount < 1 || amount > 100000000 || reason.length < 1 || reason.length > 200) return;
    }
    if (workSession && workSessionDetails) {
        const checkbox = workSessionDetails.querySelector('[data-work-session-confirm]');
        if (!checkbox?.checked) return;
    }
    if (workShop) {
        syncWorkShopConfirm();
        if (confirmButton.disabled) return;
    }
    if (workCoin) {
        updateWorkCoinModal();
        if (confirmButton.disabled) return;
    }
    if (workAdminSession && workAdminSessionDetails) {
        const input = workAdminSessionDetails.querySelector('[data-work-admin-session-input]');
        if (!input || input.value !== input.dataset.expectedWord) return;
    }
    if (workEconomy) {
        syncWorkEconomyConfirm();
        if (confirmButton.disabled || !action.form.checkValidity()) return;
    }
    if (bankFreeze && bankFreezeDetails) {
        const input = bankFreezeDetails.querySelector('[data-bank-freeze-input]');
        if (!input || input.value !== input.dataset.expectedWord) return;
    }
    if (workFreeze && workFreezeDetails) {
        const input = workFreezeDetails.querySelector('[data-work-freeze-input]');
        if (!input || input.value !== input.dataset.expectedWord) return;
    }
    const fields = action.dataset.overrideAction || bankSession || bankReconcile || bankBalance || workSession
        || workShop || workCoin || workAdminSession || workEconomy || bankFreeze || workFreeze
        ? new FormData(dialogForm) : [];
    if (action.dataset.overrideAction &&
        [...fields].every(([name, value]) => name === 'reason' || name === 'confirmation' || !value)) {
        overrideDetails.querySelector('[data-override-validation]').textContent = 'Isi minimal satu nilai baru.';
        return;
    }
    pendingAction = undefined;
    dialog.close();
    submitAction(action.form, action, fields);
});

dialog.addEventListener('close', () => {
    if (!dialog.open) {
        pendingAction = undefined;
        confirmButton.disabled = false;
    }
});

dashboard.addEventListener('click', (event) => {
    const action = event.target.closest('button[type="button"][data-confirm]');
    if (action) confirmAction(action);
});

let pendingCbMessage;
let activeCbHistoryTab = 'loans';
const activeCbOpTabs = {bank: 'loan', work: 'loan'};

function formatCbBpsPct(raw) {
    const num = Number(raw);
    if (!Number.isFinite(num) || raw === '' || num < 0) return '';
    return `= ${(num / 100).toFixed(2).replace('.', ',')}%/bulan`;
}

function applyCbUiState() {
    const panel = dashboard.querySelector('#central-bank-panel');
    if (!panel) return;
    const historyTabs = panel.querySelectorAll('[data-cb-history-tab]');
    const historyPanels = panel.querySelectorAll('[data-cb-history-panel]');
    for (const tab of historyTabs) {
        const selected = tab.dataset.cbHistoryTab === activeCbHistoryTab;
        tab.setAttribute('aria-selected', String(selected));
        tab.tabIndex = selected ? 0 : -1;
    }
    for (const sec of historyPanels) {
        sec.hidden = sec.dataset.cbHistoryPanel !== activeCbHistoryTab;
    }
    for (const group of ['bank', 'work']) {
        const activeOp = activeCbOpTabs[group] || 'loan';
        const opTabs = panel.querySelectorAll(`[data-cb-op-group="${group}"][data-cb-op-tab]`);
        const opPanels = panel.querySelectorAll(`[data-cb-op-group="${group}"][data-cb-op-panel]`);
        for (const tab of opTabs) {
            const selected = tab.dataset.cbOpTab === activeOp;
            tab.setAttribute('aria-selected', String(selected));
            tab.tabIndex = selected ? 0 : -1;
        }
        for (const sec of opPanels) {
            sec.hidden = sec.dataset.cbOpPanel !== activeOp;
        }
    }
    const ratesForm = panel.querySelector('#cb-interest-rates-form');
    if (ratesForm) {
        for (const fieldName of ['bank_bps', 'work_bps']) {
            const input = ratesForm.querySelector(`input[name="${fieldName}"]`);
            const note = ratesForm.querySelector(`[data-cb-bps-for="${fieldName}"]`);
            if (input && note) note.textContent = formatCbBpsPct(input.value);
        }
    }
}

dashboard.addEventListener('click', (event) => {
    const periodShortcut = event.target.closest('[data-cb-interest-period]');
    if (periodShortcut) {
        const input = dashboard.querySelector('#cb-run-interest-form input[name="target_period_ym"]');
        if (input && !input.disabled) {
            input.value = periodShortcut.dataset.cbInterestPeriod;
            input.focus();
        }
        return;
    }
    const historyTab = event.target.closest('[data-cb-history-tab]');
    if (historyTab && dashboard.contains(historyTab)) {
        activeCbHistoryTab = historyTab.dataset.cbHistoryTab;
        applyCbUiState();
        return;
    }
    const opTab = event.target.closest('[data-cb-op-tab]');
    if (opTab && dashboard.contains(opTab)) {
        const group = opTab.dataset.cbOpGroup;
        if (group === 'bank' || group === 'work') {
            activeCbOpTabs[group] = opTab.dataset.cbOpTab;
            applyCbUiState();
        }
    }
});

dashboard.addEventListener('input', (event) => {
    const input = event.target;
    if (!input.matches || !input.matches('#cb-interest-rates-form input[name="bank_bps"], #cb-interest-rates-form input[name="work_bps"]')) {
        return;
    }
    const note = input.form && input.form.querySelector(`[data-cb-bps-for="${input.name}"]`);
    if (note) note.textContent = formatCbBpsPct(input.value);
});

function setCbResult(text, tone = 'info') {
    const cbResult = dashboard.querySelector('#cb-action-result');
    if (cbResult) {
        cbResult.textContent = text;
        cbResult.dataset.tone = tone;
    }
    result.textContent = text;
}

function formatCbOutcome(actionUrl, payload) {
    const data = payload && typeof payload === 'object' ? payload.result : null;
    if (actionUrl.endsWith('/api/central-bank/run-interest') && data && data.results && typeof data.results === 'object') {
        const parts = Object.entries(data.results).map(([tgt, info]) => {
            const st = info && typeof info === 'object' ? (info.status || 'UNKNOWN') : 'UNKNOWN';
            return `${tgt}: ${st}`;
        });
        return `Bunga bulanan ${data.period_ym || ''} selesai (${parts.join(', ')}).`;
    }
    if (actionUrl.endsWith('/api/central-bank/reconcile') && data && typeof data === 'object') {
        const c = Array.isArray(data.reconciled_committed) ? data.reconciled_committed.length : 0;
        const a = Array.isArray(data.reconciled_aborted) ? data.reconciled_aborted.length : 0;
        const p = typeof data.pending_remaining === 'number' ? data.pending_remaining : 0;
        const chk = typeof data.checked === 'number' ? data.checked : 0;
        return `Rekonsiliasi selesai: diperiksa ${chk}, committed ${c}, aborted ${a}, sisa pending ${p}.`;
    }
    if (actionUrl.endsWith('/api/central-bank/fx-rate') && data && typeof data === 'object') {
        return `Kurs diperbarui: Rp ${data.old_rate_rp} → Rp ${data.new_rate_rp}.`;
    }
    if (actionUrl.endsWith('/api/central-bank/interest-rates') && data && typeof data === 'object') {
        return `Suku bunga diperbarui (bank: ${data.bank_monthly_interest_bps} bps, work: ${data.work_monthly_interest_bps} bps).`;
    }
    if (data && typeof data === 'object' && data.tx_id) {
        return `Operasi Bank Sentral berhasil (TX ${data.tx_id}, status ${data.status || 'COMMITTED'}).`;
    }
    return 'Operasi Bank Sentral berhasil.';
}

async function submitCentralBankForm(form, action) {
    if (!action || action.disabled || button.disabled || restricted) return;
    button.disabled = true;
    action.disabled = true;
    setCbResult('Sedang memproses permintaan Bank Sentral…', 'info');
    let completed = false;
    try {
        const body = new URLSearchParams(new FormData(form));
        const response = await fetch(form.action, {
            method: 'POST',
            body,
            cache: 'no-store',
        });
        let payload = null;
        try { payload = await response.json(); } catch { payload = null; }
        if (response.status === 403) {
            if (payload && payload.detail === 'Akses ditolak.') {
                endAccess();
            } else {
                setCbResult((payload && payload.detail) || 'Akses ditolak.', 'err');
            }
            return;
        }
        if (!response.ok) {
            const detail = (payload && typeof payload.detail === 'string' && payload.detail)
                ? payload.detail
                : 'Operasi Bank Sentral gagal.';
            setCbResult(detail, 'err');
            return;
        }
        const message = formatCbOutcome(form.action, payload);
        pendingCbMessage = {text: message, tone: 'ok'};
        setCbResult(message, 'ok');
        completed = true;
    } catch {
        setCbResult('Operasi Bank Sentral gagal. Muat ulang ringkasan untuk memeriksa status.', 'err');
    } finally {
        if (!restricted) {
            action.disabled = false;
            button.disabled = false;
            updateElevation();
            if (completed) refresh.requestSubmit();
        }
    }
}

dashboard.addEventListener('submit', (event) => {
    const form = event.target;
    if (form.matches('[data-cb-form]')) {
        event.preventDefault();
        if (!restricted && !button.disabled && !dialog.open) {
            submitCentralBankForm(form, event.submitter || form.querySelector('button[type="submit"]'));
        }
        return;
    }
    if (form.matches('#work-economy-snapshot-form')) {
        event.preventDefault();
        if (!restricted && !button.disabled && !dialog.open) {
            submitAction(form, event.submitter || form.querySelector('button'));
        }
        return;
    }
    if (form.closest('#app-override') && form.matches('[action="/control/request-override-access"]')) {
        event.preventDefault();
        if (!restricted && !button.disabled && !dialog.open) {
            submitAction(form, event.submitter || form.querySelector('button'));
        }
        return;
    }
    if (!form.matches('[data-freeze-form], #work-economy-form, #app-access-request, #billing-access-request, #bank-session-access-request, #bank-payment-access-request, #bank-balance-access-request, #work-session-access-request, #work-shop-access-request, #work-coin-access-request')) return;
    event.preventDefault();
    confirmAction(event.submitter || form.querySelector('button'));
});

async function submitAction(form, action, fields = []) {
    if (action.disabled) return;
    button.disabled = true;
    action.disabled = true;
    result.textContent = 'Sedang menjalankan aksi.';
    let completed = false;
    try {
        const body = new URLSearchParams(new FormData(form));
        for (const [name, value] of fields) {
            if (value !== '') body.append(name, value);
        }
        if (action.matches('[data-app-action], [data-billing-action]')) body.set('confirmation', 'confirmed');
        const response = await fetch(form.action, {
            method: 'POST',
            body,
            cache: 'no-store',
        });
        if (response.status === 403) {
            if (action.matches('[data-billing-action], [data-override-action], [data-bank-session-action], [data-bank-reconcile-action], [data-bank-balance-action], [data-work-session-action], [data-work-shop-action], [data-work-coin-action]') || form.closest('#app-override')) {
                result.textContent = 'Aksi gagal. Memeriksa status akses…';
                completed = true;
            } else if (form.matches('#app-access-request, #billing-access-request, #bank-session-access-request, #bank-payment-access-request, #bank-balance-access-request, #work-session-access-request, #work-shop-access-request, #work-coin-access-request') && !response.redirected) {
                result.textContent = 'Aksi gagal. Muat ulang ringkasan untuk memeriksa status.';
            } else {
                endAccess();
            }
            return;
        }
        if (!response.ok) throw new Error();
        completed = true;
        result.textContent = 'Aksi berhasil.';
    } catch {
        result.textContent = 'Aksi gagal. Muat ulang ringkasan untuk memeriksa status.';
    } finally {
        if (!restricted) {
            action.disabled = false;
            button.disabled = false;
            updateElevation();
            if (completed) refresh.requestSubmit();
        }
    }
}

resetElevation();
const initialEconomyForm = dashboard.querySelector('#work-economy-form');
if (initialEconomyForm) updateWorkEconomyGuide(initialEconomyForm, 'idr_per_coin');
applyCbUiState();
setInterval(updateElevation, 1000);
setInterval(() => {
    if (!document.hidden && !restricted && !button.disabled && !dialog.open && !pendingAction
            && !tabs.some((tab) => tab.id === 'tab-system')
            && !elevationDeadlines.has('work-shop') && !elevationDeadlines.has('work-coin')) {
        refresh.requestSubmit();
    }
}, 30000);
"""
_SCRIPT_HASH = b64encode(sha256(_DASHBOARD_SCRIPT.encode()).digest()).decode("ascii")
_DASHBOARD_THEME_INIT_SCRIPT = """
(() => {
  const root = document.documentElement;
  const visualThemes = ['modern', 'old', 'cyberpunk', 'steampunk', 'solarpunk'];
  let saved;
  try {
    saved = localStorage.getItem('celeste_control_theme');
  } catch {}
  const visualTheme = visualThemes.includes(saved);
  if (visualTheme || saved === 'light' || saved === 'dark') {
    root.setAttribute('data-theme', saved);
  } else {
    root.removeAttribute('data-theme');
  }
  root.style.colorScheme = visualTheme ? 'dark' : '';
})();
"""
_DASHBOARD_THEME_INIT_HASH = b64encode(sha256(_DASHBOARD_THEME_INIT_SCRIPT.encode()).digest()).decode("ascii")
_ACCESS_GUIDE = f"""
<section class="access-guide" aria-labelledby="access-steps">
  <h2 id="access-steps">Cara mendapatkan akses</h2>
  <ol>
    <li>Tekan <strong>Request Access</strong>, lalu pilih bundle.</li>
    <li>Buka Vault Otoritas Control Plane di
      <a href="{_AUTHORITY_URL}" target="_blank" rel="noopener">{_AUTHORITY_URL}</a>.
      Buka panel <strong>Control Plane Access</strong>, cocokkan kode pairing atau referensi permintaan Sovereign,
      lalu tekan <strong>Setujui</strong>.</li>
    <li>Kembali ke halaman ini dan tekan <strong>Tukar Persetujuan</strong> setelah akses disetujui.</li>
  </ol>
</section>
"""
_VAULT_PURPOSE = (f'<p>Vault Otoritas Control Plane di port <code>7861</code> menangani persetujuan akses. '
                  f'Backup &amp; Restore tersedia di <a href="{_BACKUP_URL}">{_BACKUP_URL}</a>.</p>')

_VAULT_THEME_INIT_SCRIPT = """
(() => {
  const valid = ['modern', 'old', 'cyberpunk', 'steampunk', 'solarpunk'];
  const key = 'control_access_theme';
  let theme = 'modern';
  try {
    const saved = localStorage.getItem(key);
    if (saved === 'fantasy') {
      theme = 'solarpunk';
      localStorage.setItem(key, theme);
    } else if (valid.includes(saved)) {
      theme = saved;
    }
  } catch {}
  document.documentElement.dataset.theme = theme;
})();
"""

_VAULT_PANEL_STYLE = """
  :root, :root[data-theme="modern"] {
    color-scheme: dark;
    /* Typography (system font stack only — no external CDNs) */
    --font-display: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, system-ui, sans-serif;
    --font-body: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, system-ui, sans-serif;
    --font-mono: ui-monospace, 'Cascadia Code', 'SFMono-Regular', Menlo, Consolas, monospace;

    /* Page & Surfaces (Obsidian Clean / Executive Dark) */
    --bg-page: #090e1a;
    --bg-page-end: #0b1120;
    --bg-radial: radial-gradient(ellipse 80% 44rem at 50% -10%, rgba(96, 165, 250, 0.11), rgba(11, 17, 32, 0) 70%);
    --bg-surface: #101828;
    --bg-surface-elevated: #131d31;
    --bg-inset: #0c1322;
    --bg-hover: #1b2840;
    --bg-chip: #1a263b;

    /* Borders, Shadows & Highlights */
    --border-subtle: #1e2a40;
    --border-default: #26344d;
    --border-strong: #3d5173;
    --border-inbox: #355078;
    --shadow-card: 0 10px 28px rgba(0, 0, 0, 0.32), 0 1px 2px rgba(0, 0, 0, 0.28);
    --shadow-toast: 0 12px 32px rgba(0, 0, 0, 0.52), 0 2px 6px rgba(0, 0, 0, 0.32);
    --inner-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.045);
    --focus-ring: #60a5fa;
    --focus-ring-offset: 2px;

    /* Text */
    --text-primary: #f1f5f9;
    --text-secondary: #cbd5e1;
    --text-muted: #94a3b8;

    /* Semantic Accents */
    --accent: #60a5fa;
    --accent-hover: #93c5fd;
    --accent-ink: #061325;
    --accent-soft: #172a47;
    --accent-border: #3b6ea5;
    --success: #34d399;
    --success-ink: #a7f3d0;
    --success-soft: #0f2f28;
    --success-border: #1e6b56;
    --warning: #f59e0b;
    --warning-ink: #fde68a;
    --warning-soft: #332510;
    --warning-border: #8a5d19;
    --danger: #f43f5e;
    --danger-ink: #fecdd3;
    --danger-soft: #371622;
    --danger-border: #9f2944;
    --info: #38bdf8;
    --info-ink: #bae6fd;
    --info-soft: #102a3d;
    --info-border: #256389;

    /* Module Badges */
    --module-app-bg: #172a47;
    --module-app-ink: #93c5fd;
    --module-app-border: #284b7a;
    --module-bank-bg: #113030;
    --module-bank-ink: #99f6e4;
    --module-bank-border: #225e5c;
    --module-work-bg: #261e40;
    --module-work-ink: #ddd6fe;
    --module-work-border: #4c3b7d;

    /* Risk Accent Bars */
    --risk-default: #4b6182;
    --risk-app: #60a5fa;
    --risk-billing: #f59e0b;
    --risk-override: #f43f5e;
    --risk-bank-session: #2dd4bf;
    --risk-bank-payment: #fb923c;
    --risk-bank-balance: #f43f5e;
    --risk-work-session: #a78bfa;

    /* Callouts */
    --callout-info-bg: #12243c;
    --callout-info-border: #2f5482;
    --callout-info-ink: #e2e8f0;
    --callout-warn-bg: #2d2111;
    --callout-warn-border: #8a5d19;
    --callout-warn-ink: #fde68a;
    --callout-danger-bg: #351724;
    --callout-danger-border: #9f2944;
    --callout-danger-ink: #fecdd3;
    --callout-teal-bg: #102b30;
    --callout-teal-border: #24686b;
    --callout-teal-ink: #99f6e4;
    --callout-orange-bg: #332013;
    --callout-orange-border: #a8551f;
    --callout-orange-ink: #fed7aa;
    --callout-violet-bg: #231a3a;
    --callout-violet-border: #6344a6;
    --callout-violet-ink: #ddd6fe;

    /* Radii */
    --radius-panel: 12px;
    --radius-entry: 10px;
    --radius-control: 8px;
    --radius-badge: 8px;
    --radius-callout: 8px;
    --radius-toast: 10px;

    /* Progress Bar, Toast, Scrollbar & Motion */
    --progress-track: #1b2840;
    --progress-fill: #34d399;
    --progress-fill-soon: #f59e0b;
    --progress-fill-critical: #f43f5e;
    --toast-bg: #131d31;
    --toast-border: #3d5173;
    --toast-ink: #f1f5f9;
    --toast-dot-ok: #34d399;
    --toast-dot-error: #f59e0b;
    --scrollbar-thumb: #3c4f6e;
    --scrollbar-track: #0c1322;
    --highlight-flash: #243b5e;
    --transition-fast: 160ms ease;

    font: 15.5px/1.5 var(--font-body);
  }
  :root[data-theme="old"] {
    color-scheme: dark;
    /* Vintage Book Serif & Typewriter Monospace (offline system font stacks only) */
    --font-display: "Palatino Linotype", "Book Antiqua", Palatino, "Times New Roman", Georgia, serif;
    --font-body: "Palatino Linotype", "Book Antiqua", Palatino, "Times New Roman", Georgia, serif;
    --font-mono: "Courier New", Courier, "Lucida Console", monospace;

    /* Warm Dark Archival Parchment, Laid-Paper Fibers & Vignette */
    --bg-page: #15110d;
    --bg-page-end: #1b1611;
    --bg-radial:
      radial-gradient(ellipse 85% 44rem at 50% -6%, rgba(206, 152, 66, 0.11), rgba(20, 16, 12, 0) 68%),
      radial-gradient(ellipse 115% 100% at 50% 48%, rgba(0, 0, 0, 0) 52%, rgba(7, 5, 3, 0.62) 100%),
      repeating-linear-gradient(0deg, rgba(239, 231, 218, 0.018) 0 1px, transparent 1px 4px),
      repeating-linear-gradient(90deg, rgba(200, 146, 59, 0.013) 0 1px, transparent 1px 18px),
      repeating-linear-gradient(45deg, rgba(0, 0, 0, 0.05) 0 1px, transparent 1px 7px);
    --bg-surface: #211b15;
    --bg-surface-elevated: #282018;
    --bg-inset: #19140f;
    --bg-hover: #332a20;
    --bg-chip: #2b231a;

    /* Borders, Shadows & Highlights */
    --border-subtle: #3d3226;
    --border-default: #5c4934;
    --border-strong: #8f6e3f;
    --border-inbox: #b68d4c;
    --shadow-card: 0 10px 26px rgba(0, 0, 0, 0.52), 0 2px 4px rgba(0, 0, 0, 0.44);
    --shadow-toast: 0 12px 30px rgba(0, 0, 0, 0.65), 0 2px 6px rgba(0, 0, 0, 0.45);
    --inner-highlight: inset 0 1px 0 rgba(255, 236, 198, 0.1);
    --focus-ring: #dfa84f;
    --focus-ring-offset: 2px;

    /* Warm Cream & Parchment Text */
    --text-primary: #efe7da;
    --text-secondary: #c4b59f;
    --text-muted: #b09f89;

    /* Semantic Accents (Antique Brass, Olive-Sage, Copper Amber, Maroon Wax-Seal) */
    --accent: #c8923b;
    --accent-hover: #e0ad58;
    --accent-ink: #16110b;
    --accent-soft: #312415;
    --accent-border: #8f6e3f;
    --success: #7da87b;
    --success-ink: #dcebd9;
    --success-soft: #1b281c;
    --success-border: #4f704e;
    --warning: #d98a2b;
    --warning-ink: #f6dcaf;
    --warning-soft: #332312;
    --warning-border: #966220;
    --danger: #8f2f29;
    --danger-ink: #fbe6dc;
    --danger-soft: #361816;
    --danger-border: #9e3d36;
    --info: #89a7b8;
    --info-ink: #e0ebf1;
    --info-soft: #1c252b;
    --info-border: #516b7a;

    /* Archival Module Badges */
    --module-app-bg: #1e252c;
    --module-app-ink: #d1dfec;
    --module-app-border: #566e85;
    --module-bank-bg: #1a2822;
    --module-bank-ink: #cbe5d8;
    --module-bank-border: #4e7865;
    --module-work-bg: #2a1e28;
    --module-work-ink: #e8d3e6;
    --module-work-border: #7d5977;

    /* Archival Risk Accent Bars */
    --risk-default: #857056;
    --risk-app: #7c97b0;
    --risk-billing: #d98a2b;
    --risk-override: #a83c35;
    --risk-bank-session: #6c9a8b;
    --risk-bank-payment: #c97336;
    --risk-bank-balance: #a83c35;
    --risk-work-session: #9a79ab;

    /* Archival Impact Callouts */
    --callout-info-bg: #1e2326;
    --callout-info-border: #5f747d;
    --callout-info-ink: #ece5d9;
    --callout-warn-bg: #2e2112;
    --callout-warn-border: #9f6722;
    --callout-warn-ink: #f6dfb8;
    --callout-danger-bg: #331817;
    --callout-danger-border: #983a34;
    --callout-danger-ink: #f9d4ce;
    --callout-teal-bg: #182520;
    --callout-teal-border: #4d786b;
    --callout-teal-ink: #d4ebe3;
    --callout-orange-bg: #322013;
    --callout-orange-border: #a86129;
    --callout-orange-ink: #f7dac1;
    --callout-violet-bg: #251c2a;
    --callout-violet-border: #725480;
    --callout-violet-ink: #e8dbf0;

    /* Sharp Archival Radii (1px-2px) */
    --radius-panel: 2px;
    --radius-entry: 2px;
    --radius-control: 2px;
    --radius-badge: 1px;
    --radius-callout: 2px;
    --radius-toast: 2px;

    /* Brass Ink Gauge Progress Bar, Toast & Scrollbar */
    --progress-track: #17120d;
    --progress-fill: #c8923b;
    --progress-fill-soon: #d98a2b;
    --progress-fill-critical: #a83c35;
    --toast-bg: #261f17;
    --toast-border: #b68d4c;
    --toast-ink: #efe7da;
    --toast-dot-ok: #7da87b;
    --toast-dot-error: #d98a2b;
    --scrollbar-thumb: #6b563e;
    --scrollbar-track: #16110c;
    --highlight-flash: #47351d;
  }
  * { box-sizing: border-box; }
  html { background-color: var(--bg-page); }
  body {
    margin: 0;
    min-height: 100vh;
    background: var(--bg-radial), linear-gradient(180deg, var(--bg-page) 0%, var(--bg-page-end) 100%);
    color: var(--text-primary);
    font-family: var(--font-body);
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
  }
  main { max-width: 84rem; margin: auto; padding: clamp(.75rem, 2vw, 1.65rem); }
  h1, h2, p, ul { margin: 0; }
  h1, h2, h3 { font-family: var(--font-display); }
  h1 { font-size: clamp(1.45rem, 2.4vw, 2rem); line-height: 1.15; letter-spacing: -.03em; font-weight: 700; }
  h2 { font-size: 1.08rem; line-height: 1.35; letter-spacing: -.015em; font-weight: 650; }
  h3 { margin: 0; font-size: .94rem; line-height: 1.35; font-weight: 650; }
  a { color: var(--accent); text-underline-offset: 2px; }
  a:hover { color: var(--accent-hover); }
  code { font-family: var(--font-mono); font-size: .9em; overflow-wrap: anywhere; }
  svg { width: 1.1em; height: 1.1em; flex: none; }
  :focus-visible { outline: 2px solid var(--focus-ring); outline-offset: var(--focus-ring-offset); }
  .panel-header { margin-bottom: 1.1rem; padding-bottom: .9rem; border-bottom: 1px solid var(--border-subtle); }
  .panel-header, .header-title, nav, .actions, .row-heading, .ttl-controls, .stepper,
  .catalog-header, .filters, .panel-heading, .catalog-meta, .catalog-links, .theme-switcher {
    display: flex; flex-wrap: wrap; align-items: center; gap: .48rem;
  }
  .panel-header, .catalog-header, .panel-heading { justify-content: space-between; gap: .6rem 1rem; }
  .header-title { gap: .45rem .7rem; }
  .security-note { color: var(--text-muted); font-size: .82rem; line-height: 1.45; }
  .theme-switcher {
    flex-wrap: nowrap; gap: .4rem; padding: .16rem .22rem .16rem .58rem;
    min-height: 2.25rem; background: var(--bg-surface); border: 1px solid var(--border-default);
    border-radius: var(--radius-control); box-shadow: var(--inner-highlight);
    transition: border-color var(--transition-fast), background-color var(--transition-fast);
  }
  .theme-switcher:hover { border-color: var(--border-strong); }
  .theme-switcher-label {
    display: inline-flex; align-items: center; gap: .32rem;
    color: var(--text-muted); font-size: .78rem; font-weight: 600; white-space: nowrap;
  }
  .theme-switcher-label svg { color: var(--accent); width: .98rem; height: .98rem; }
  .theme-select {
    appearance: auto; min-height: 1.78rem; padding: .16rem .45rem;
    background: var(--bg-inset); color: var(--text-primary);
    border: 1px solid var(--border-subtle); border-radius: calc(var(--radius-control) - 2px);
    font: inherit; font-size: .8rem; font-weight: 600; cursor: pointer;
    transition: border-color var(--transition-fast), background-color var(--transition-fast), color var(--transition-fast);
  }
  .theme-select:hover { border-color: var(--border-strong); background: var(--bg-hover); }
  .badge, .countdown, .module-badge, .pending-badge, .catalog-state, .filter-count {
    display: inline-flex; align-items: center; width: fit-content;
    padding: .16rem .52rem; border-radius: var(--radius-badge);
    font-size: .76rem; font-weight: 650; border: 1px solid transparent;
  }
  .badge, .countdown {
    color: var(--success-ink); background: var(--success-soft); border-color: var(--success-border);
  }
  .module-badge {
    background: var(--module-app-bg); color: var(--module-app-ink);
    border-color: var(--module-app-border); white-space: nowrap;
  }
  .module-badge[data-module="bank"] {
    background: var(--module-bank-bg); color: var(--module-bank-ink); border-color: var(--module-bank-border);
  }
  .module-badge[data-module="work"] {
    background: var(--module-work-bg); color: var(--module-work-ink); border-color: var(--module-work-border);
  }
  .pending-badge, .catalog-state, .filter-count {
    background: var(--bg-chip); color: var(--text-muted); border-color: var(--border-subtle);
  }
  .pending-badge.has-pending {
    color: var(--warning-ink); background: var(--warning-soft); border-color: var(--warning-border);
  }
  .badge-offline, .countdown-soon {
    color: var(--warning-ink); background: var(--warning-soft); border-color: var(--warning-border);
  }
  .countdown-critical {
    color: var(--danger-ink); background: var(--danger-soft); border-color: var(--danger-border);
  }
  .countdown { font-family: var(--font-mono); font-variant-numeric: tabular-nums; letter-spacing: .01em; }
  .grid { display: grid; gap: .95rem; }
  .overview { grid-template-columns: minmax(0, 64fr) minmax(0, 36fr); align-items: start; margin-bottom: 1.4rem; }
  .entry-list.is-scrollable {
    overflow-y: auto; overscroll-behavior-y: contain; scrollbar-gutter: stable;
    scrollbar-width: thin; scrollbar-color: var(--scrollbar-thumb) var(--scrollbar-track);
    padding: .2rem; overflow-anchor: none;
  }
  #approval-queue.is-scrollable { max-height: min(66vh, 44rem); }
  .sessions .entry-list.is-scrollable { max-height: 18rem; }
  .active-elevation-panel { display: grid; gap: .6rem; border-top: 1px solid var(--border-subtle); padding-top: .8rem; }
  .catalog-header { margin-bottom: .75rem; }
  .elevations { grid-template-columns: repeat(3, minmax(0, 1fr)); align-items: start; gap: .72rem; }
  .card {
    display: flex; flex-direction: column; gap: .65rem; min-width: 0;
    background: var(--bg-surface); border: 1px solid var(--border-default);
    border-radius: var(--radius-panel); padding: clamp(.85rem, 1.35vw, 1.15rem);
    box-shadow: var(--inner-highlight), var(--shadow-card);
    transition: border-color var(--transition-fast), background-color var(--transition-fast);
  }
  .inbox { background: var(--bg-surface-elevated); border-color: var(--border-inbox); }
  .catalog-item { gap: .42rem; box-shadow: var(--inner-highlight); }
  .catalog-item:hover { border-color: var(--border-strong); background: var(--bg-surface-elevated); }
  .catalog-meta { gap: .38rem; }
  .catalog-capability { font-size: .78rem; color: var(--text-muted); }
  .impact-details summary { width: fit-content; color: var(--accent); cursor: pointer; font-size: .82rem; font-weight: 550; }
  .impact-details summary:hover { color: var(--accent-hover); }
  .impact-details[open] .callout { margin-top: .5rem; }
  .queue-link code { opacity: .88; }
  .filters button[aria-pressed="true"] {
    background: var(--accent-soft); border-color: var(--accent-border); color: var(--accent-hover);
  }
  .catalog-state[data-state="pending"] {
    color: var(--warning-ink); background: var(--warning-soft); border-color: var(--warning-border);
  }
  .catalog-state[data-state="active"] {
    color: var(--success-ink); background: var(--success-soft); border-color: var(--success-border);
  }
  .inbox .entry { border-inline-start: 3px solid var(--risk, var(--risk-default)); }
  .inbox .entry > .catalog-state { display: none; }
  .entry.is-processing { border-color: var(--border-strong); opacity: .92; }
  .entry.is-highlighted, .entry:target { outline: 2px solid var(--focus-ring); outline-offset: -2px; }
  .entry.is-highlighted { animation: queue-highlight 1.15s ease-out; }
  @keyframes queue-highlight { from { background: var(--highlight-flash); } }
  .entry.is-collapsing { overflow: hidden; pointer-events: none; }
  .app-card { --risk: var(--risk-app); }
  .billing-card, .work-shop-card, .work-coin-card { --risk: var(--risk-billing); }
  .override-card { --risk: var(--risk-override); }
  .bank-session-card { --risk: var(--risk-bank-session); }
  .bank-payment-card { --risk: var(--risk-bank-payment); }
  .bank-balance-card { --risk: var(--risk-bank-balance); }
  .work-session-card { --risk: var(--risk-work-session); }
  .empty {
    display: flex; align-items: center; gap: .65rem; color: var(--text-muted);
    background: var(--bg-inset); border: 1px dashed var(--border-default);
    border-radius: var(--radius-control); padding: .72rem .8rem; font-size: .9rem;
  }
  .empty svg { color: var(--success); }
  .entry-list { list-style: none; padding: 0; display: grid; gap: .68rem; align-content: start; }
  .entry {
    display: grid; gap: .5rem; background: var(--bg-inset);
    border: 1px solid var(--border-subtle); border-radius: var(--radius-entry);
    padding: .82rem; scroll-margin: .45rem;
    box-shadow: var(--inner-highlight);
    transition: border-color var(--transition-fast), background-color var(--transition-fast);
  }
  .entry:hover { border-color: var(--border-default); }
  .entry-row { display: flex; flex-wrap: wrap; align-items: center; gap: .45rem; }
  .entry-details { flex: 1 1 10rem; min-width: 0; display: grid; gap: .28rem; }
  .entry-row form { margin-inline-start: auto; max-width: 100%; }
  .row-heading { font-size: .96rem; }
  .row-heading .reference { margin-inline-start: auto; }
  .reference, .ttl-help, .expired { color: var(--text-muted); }
  .reference { font-family: var(--font-mono); font-size: .8rem; }
  .capabilities { font-size: .8rem; list-style: none; padding: 0; display: flex; flex-wrap: wrap; gap: .28rem .42rem; }
  .capabilities li {
    background: var(--bg-chip); color: var(--text-secondary);
    border: 1px solid var(--border-subtle); border-radius: 6px; padding: .1rem .38rem;
  }
  .bundle-capabilities summary { color: var(--accent); cursor: pointer; font-size: .84rem; font-weight: 550; }
  .bundle-capabilities summary:hover { color: var(--accent-hover); }
  .bundle-capabilities .capabilities { margin-top: .32rem; }
  .callout, .sovereign-warning {
    display: grid; gap: .26rem; padding: .62rem .75rem; border-radius: var(--radius-callout);
    background: var(--callout-info-bg); border: 1px solid var(--callout-info-border);
    color: var(--callout-info-ink); font-size: .86rem; line-height: 1.48;
  }
  .callout-heading { display: flex; align-items: center; gap: .45rem; font-weight: 650; }
  .billing-card .callout, .work-shop-card .callout, .work-coin-card .callout, .sovereign-warning {
    background: var(--callout-warn-bg); border-color: var(--callout-warn-border); color: var(--callout-warn-ink);
  }
  .override-card .callout {
    background: var(--callout-danger-bg); border-color: var(--callout-danger-border); color: var(--callout-danger-ink);
  }
  .bank-session-card .callout {
    background: var(--callout-teal-bg); border-color: var(--callout-teal-border); color: var(--callout-teal-ink);
  }
  .bank-payment-card .callout {
    background: var(--callout-orange-bg); border-color: var(--callout-orange-border); color: var(--callout-orange-ink);
  }
  .bank-balance-card .callout {
    background: var(--callout-danger-bg); border-color: var(--callout-danger-border); color: var(--callout-danger-ink);
  }
  .work-session-card .callout {
    background: var(--callout-violet-bg); border-color: var(--callout-violet-border); color: var(--callout-violet-ink);
  }
  .callout ul { padding-inline-start: 1.2rem; }
  .callout li + li { margin-top: .22rem; }
  .pairing { display: flex; flex-wrap: wrap; align-items: center; gap: .25rem .65rem; font-size: .82rem; color: var(--text-secondary); }
  .pairing img { display: block; max-width: 100%; height: auto; border-radius: 6px; border: 1px solid var(--border-subtle); }
  .actions { padding-top: .2rem; gap: .55rem; }
  .button, button, .queue-link {
    display: inline-flex; justify-content: center; align-items: center; gap: .45rem;
    min-height: 2.25rem; padding: .34rem .72rem; background: var(--bg-surface); color: var(--text-primary);
    border: 1px solid var(--border-strong); border-radius: var(--radius-control); font: inherit;
    font-size: .82rem; font-weight: 600; text-align: center; text-decoration: none; cursor: pointer;
    box-shadow: var(--inner-highlight);
    transition: background-color var(--transition-fast), border-color var(--transition-fast), color var(--transition-fast), box-shadow var(--transition-fast);
  }
  .button:hover, button:not(:disabled):hover, .queue-link:hover {
    background: var(--bg-hover); border-color: var(--accent-border); color: var(--text-primary);
  }
  .button:active, button:not(:disabled):active, .queue-link:active { filter: brightness(.92); }
  button:disabled { opacity: .5; cursor: default; }
  .queue-link {
    background: transparent; color: var(--accent); border-color: var(--border-default);
    min-height: 2rem; padding: .22rem .5rem; box-shadow: none;
  }
  .primary {
    background: var(--accent-soft); border-color: var(--accent-border); color: var(--text-primary);
  }
  .primary:hover, button.primary:not(:disabled):hover {
    background: var(--bg-hover); border-color: var(--accent);
  }
  .approve {
    background: var(--accent); border-color: var(--accent); color: var(--accent-ink);
    font-weight: 700; box-shadow: none;
  }
  button.approve:not(:disabled):hover {
    background: var(--accent-hover); border-color: var(--accent-hover); color: var(--accent-ink);
  }
  .revoke {
    background: transparent; border-color: var(--danger); color: var(--danger-ink); box-shadow: none;
  }
  button.revoke:not(:disabled):hover {
    background: var(--danger-soft); border-color: var(--danger); color: var(--danger-ink);
  }
  .ttl-form { padding-top: .7rem; border-top: 1px solid var(--border-subtle); }
  .ttl-form label { display: block; margin-bottom: .38rem; font-size: .87rem; font-weight: 650; color: var(--text-secondary); }
  .ttl-help, .expired, .ttl-error { font-size: .8rem; }
  .ttl-help { margin-top: .48rem; }
  .ttl-error { margin-top: .35rem; color: var(--danger-ink); }
  .stepper { flex-wrap: nowrap; gap: .28rem; font-size: .82rem; color: var(--text-secondary); }
  .stepper button { min-width: 2.25rem; padding-inline: .45rem; }
  .stepper button:disabled { opacity: .55; cursor: default; }
  .stepper input {
    width: 2.9rem; min-height: 2.25rem; padding: .3rem; border-radius: var(--radius-control); text-align: center;
    font-family: var(--font-mono); font-size: .88rem; font-weight: 600;
    background: var(--bg-inset); color: var(--text-primary); border: 1px solid var(--border-strong);
    transition: border-color var(--transition-fast);
  }
  .stepper input:invalid { border-color: var(--danger); }
  .timer { display: grid; grid-template-columns: auto minmax(0, 1fr); align-items: center; gap: .35rem .6rem; }
  .expired { grid-column: 1 / -1; }
  .expired:empty { position: absolute; }
  progress {
    width: 100%; height: .32rem; appearance: none; border: none;
    border-radius: 99rem; overflow: hidden; background: var(--progress-track);
    accent-color: var(--progress-fill);
  }
  progress::-webkit-progress-bar { background: var(--progress-track); border-radius: 99rem; }
  progress::-webkit-progress-value { background: var(--progress-fill); border-radius: 99rem; transition: width var(--transition-fast), background-color var(--transition-fast); }
  progress::-moz-progress-bar { background: var(--progress-fill); border-radius: 99rem; }
  .countdown-soon + progress { accent-color: var(--progress-fill-soon); }
  .countdown-soon + progress::-webkit-progress-value { background: var(--progress-fill-soon); }
  .countdown-soon + progress::-moz-progress-bar { background: var(--progress-fill-soon); }
  .countdown-critical + progress { accent-color: var(--progress-fill-critical); }
  .countdown-critical + progress::-webkit-progress-value { background: var(--progress-fill-critical); }
  .countdown-critical + progress::-moz-progress-bar { background: var(--progress-fill-critical); }
  .vault-toasts {
    position: fixed; z-index: 2; inset-inline-end: 1rem; inset-block-end: 1rem;
    display: grid; gap: .5rem; width: min(23.5rem, calc(100% - 2rem)); pointer-events: none;
  }
  .vault-toast {
    display: flex; align-items: center; gap: .65rem; padding: .8rem 1rem;
    border-radius: var(--radius-toast); color: var(--toast-ink);
    background: var(--toast-bg); border: 1px solid var(--toast-border);
    box-shadow: var(--inner-highlight), var(--shadow-toast);
    font-size: .88rem; font-weight: 600; animation: toast-in .22s ease-out;
  }
  .vault-toast::before {
    content: ''; width: .52rem; height: .52rem; flex: none;
    border-radius: 50%; background: var(--toast-dot-ok);
  }
  .vault-toast.is-error::before { background: var(--toast-dot-error); }
  @keyframes toast-in { from { opacity: 0; transform: translateY(.4rem); } }
  [hidden] { display: none !important; }
  html.theme-transitioning,
  html.theme-transitioning body,
  html.theme-transitioning .card,
  html.theme-transitioning .entry,
  html.theme-transitioning .callout,
  html.theme-transitioning .sovereign-warning,
  html.theme-transitioning .panel-header,
  html.theme-transitioning .theme-switcher,
  html.theme-transitioning .theme-select,
  html.theme-transitioning .button,
  html.theme-transitioning button,
  html.theme-transitioning .badge,
  html.theme-transitioning .module-badge,
  html.theme-transitioning .pending-badge,
  html.theme-transitioning .catalog-state,
  html.theme-transitioning .countdown {
    transition: background-color 200ms ease, color 200ms ease, border-color 200ms ease, box-shadow 200ms ease;
  }
  :root[data-theme="old"] body {
    background-attachment: fixed;
    letter-spacing: .008em;
  }
  :root[data-theme="old"] h1 {
    font-variant: small-caps;
    letter-spacing: .06em;
    font-weight: 700;
    text-shadow: 0 1px 0 rgba(0, 0, 0, 0.7);
  }
  :root[data-theme="old"] h2,
  :root[data-theme="old"] h3 {
    font-variant: small-caps;
    letter-spacing: .08em;
    font-weight: 700;
  }
  :root[data-theme="old"] .panel-header {
    padding-bottom: 1.05rem;
    margin-bottom: 1.25rem;
    border-bottom: 4px double #8f6e3f;
    box-shadow: 0 5px 0 -4px rgba(182, 141, 76, 0.35);
  }
  :root[data-theme="old"] .card {
    position: relative;
    background-image: linear-gradient(180deg, rgba(255, 236, 200, 0.03) 0%, rgba(0, 0, 0, 0.08) 100%);
    border: 3px double var(--border-default);
    box-shadow: inset 0 0 0 1px rgba(182, 141, 76, 0.14), inset 0 1px 0 rgba(255, 236, 198, 0.08), var(--shadow-card);
  }
  :root[data-theme="old"] .card::before {
    content: '';
    position: absolute;
    inset: 5px;
    pointer-events: none;
    background:
      linear-gradient(#b68d4c, #b68d4c) top left / 11px 1px no-repeat,
      linear-gradient(#b68d4c, #b68d4c) top left / 1px 11px no-repeat,
      linear-gradient(#b68d4c, #b68d4c) top right / 11px 1px no-repeat,
      linear-gradient(#b68d4c, #b68d4c) top right / 1px 11px no-repeat,
      linear-gradient(#b68d4c, #b68d4c) bottom left / 11px 1px no-repeat,
      linear-gradient(#b68d4c, #b68d4c) bottom left / 1px 11px no-repeat,
      linear-gradient(#b68d4c, #b68d4c) bottom right / 11px 1px no-repeat,
      linear-gradient(#b68d4c, #b68d4c) bottom right / 1px 11px no-repeat;
    opacity: .52;
  }
  :root[data-theme="old"] .inbox {
    border: 3px double var(--border-inbox);
    box-shadow: inset 0 0 0 1px rgba(200, 146, 59, 0.2), inset 0 1px 0 rgba(255, 236, 198, 0.1), var(--shadow-card);
  }
  :root[data-theme="old"] .inbox::before { opacity: .82; }
  :root[data-theme="old"] .catalog-item {
    border: 1px solid var(--border-default);
    box-shadow: inset 0 0 0 2px var(--bg-surface), inset 0 0 0 3px rgba(143, 110, 63, 0.34), 0 3px 10px rgba(0, 0, 0, 0.36);
  }
  :root[data-theme="old"] .catalog-item::before { inset: 4px; opacity: .42; }
  :root[data-theme="old"] .catalog-item:hover {
    border-color: var(--border-strong);
    box-shadow: inset 0 0 0 2px var(--bg-surface-elevated), inset 0 0 0 3px rgba(182, 141, 76, 0.45), 0 4px 12px rgba(0, 0, 0, 0.44);
  }
  :root[data-theme="old"] .entry {
    background-image: linear-gradient(180deg, rgba(255, 238, 208, 0.02) 0%, rgba(0, 0, 0, 0.07) 100%);
    border: 1px solid var(--border-default);
    box-shadow: inset 0 0 0 2px var(--bg-inset), inset 0 0 0 3px rgba(143, 110, 63, 0.26);
  }
  :root[data-theme="old"] .inbox .entry {
    border-inline-start: 4px solid var(--risk, var(--risk-default));
  }
  :root[data-theme="old"] .entry:hover {
    border-color: var(--border-strong);
  }
  :root[data-theme="old"] .row-heading strong {
    font-family: var(--font-display);
    font-size: 1rem;
    letter-spacing: .02em;
  }
  :root[data-theme="old"] .callout-heading,
  :root[data-theme="old"] .sovereign-warning strong,
  :root[data-theme="old"] .ttl-form label,
  :root[data-theme="old"] .theme-switcher-label {
    font-family: var(--font-display);
    text-transform: uppercase;
    letter-spacing: .09em;
    font-size: .78rem;
  }
  :root[data-theme="old"] .reference,
  :root[data-theme="old"] .reference code,
  :root[data-theme="old"] .countdown,
  :root[data-theme="old"] .capabilities code,
  :root[data-theme="old"] .catalog-capability,
  :root[data-theme="old"] .filter-count,
  :root[data-theme="old"] .stepper input {
    font-family: var(--font-mono);
  }
  :root[data-theme="old"] .badge,
  :root[data-theme="old"] .module-badge,
  :root[data-theme="old"] .pending-badge,
  :root[data-theme="old"] .catalog-state,
  :root[data-theme="old"] .countdown,
  :root[data-theme="old"] .filter-count {
    border-radius: 1px;
    padding: .15rem .48rem;
    box-shadow: inset 0 0 0 1px rgba(255, 236, 198, 0.06);
  }
  :root[data-theme="old"] .badge,
  :root[data-theme="old"] .module-badge,
  :root[data-theme="old"] .pending-badge,
  :root[data-theme="old"] .catalog-state {
    text-transform: uppercase;
    letter-spacing: .09em;
    font-size: .7rem;
    font-weight: 700;
  }
  :root[data-theme="old"] .capabilities li,
  :root[data-theme="old"] .pairing img {
    border-radius: 1px;
  }
  :root[data-theme="old"] .callout,
  :root[data-theme="old"] .sovereign-warning {
    border-radius: 2px;
    box-shadow: inset 0 0 0 2px rgba(21, 17, 13, 0.45), inset 0 0 0 3px rgba(239, 231, 218, 0.06);
    line-height: 1.56;
    font-size: .88rem;
  }
  :root[data-theme="old"] .empty {
    border-radius: 2px;
    border-style: double;
    border-width: 3px;
    border-color: var(--border-subtle);
    font-style: italic;
  }
  :root[data-theme="old"] .theme-switcher {
    background: linear-gradient(180deg, #2a2219 0%, #1f1913 100%);
    border: 1px solid #8f6e3f;
    border-radius: 2px;
    box-shadow: inset 0 1px 0 rgba(255, 236, 198, 0.14), 0 2px 0 rgba(0, 0, 0, 0.65);
  }
  :root[data-theme="old"] .theme-select {
    border-radius: 1px;
    border-color: #6b5438;
    font-family: var(--font-display);
    text-transform: uppercase;
    letter-spacing: .06em;
    font-size: .74rem;
  }
  :root[data-theme="old"] .theme-select option {
    background: var(--bg-surface);
    color: var(--text-primary);
  }
  :root[data-theme="old"] .button,
  :root[data-theme="old"] button,
  :root[data-theme="old"] .queue-link {
    border-radius: 2px;
    font-family: var(--font-display);
    font-size: .75rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: .09em;
    background: linear-gradient(180deg, #352b20 0%, #241d15 100%);
    border: 1px solid #8f6e3f;
    color: var(--text-primary);
    box-shadow: inset 0 1px 0 rgba(255, 236, 198, 0.18), inset 0 -1px 0 rgba(0, 0, 0, 0.35), 0 2px 0 rgba(0, 0, 0, 0.65);
  }
  :root[data-theme="old"] .button:hover,
  :root[data-theme="old"] button:not(:disabled):hover,
  :root[data-theme="old"] .queue-link:hover {
    background: linear-gradient(180deg, #433627 0%, #2e241a 100%);
    border-color: #b68d4c;
    color: #f9f2e6;
  }
  :root[data-theme="old"] .button:active,
  :root[data-theme="old"] button:not(:disabled):active,
  :root[data-theme="old"] .queue-link:active {
    background: linear-gradient(180deg, #211a13 0%, #2b2218 100%);
    box-shadow: inset 0 2px 3px rgba(0, 0, 0, 0.55), 0 1px 0 rgba(0, 0, 0, 0.65);
    filter: none;
  }
  :root[data-theme="old"] .queue-link {
    background: linear-gradient(180deg, #2c2319 0%, #1f1912 100%);
    color: #e4ba70;
    border-color: #7a5e39;
    padding: .24rem .56rem;
  }
  :root[data-theme="old"] .primary {
    background: linear-gradient(180deg, #4d391e 0%, #332512 100%);
    border-color: #b68d4c;
    color: #f6e7cc;
  }
  :root[data-theme="old"] .primary:hover,
  :root[data-theme="old"] button.primary:not(:disabled):hover {
    background: linear-gradient(180deg, #5e4624 0%, #3f2e17 100%);
    border-color: #d6a95f;
    color: #fff3de;
  }
  :root[data-theme="old"] .approve {
    padding-inline: .96rem;
    background: linear-gradient(180deg, #d7a34d 0%, #b37d2b 100%);
    border-color: #e7bf72;
    color: #17110a;
    box-shadow: inset 0 1px 0 rgba(255, 244, 214, 0.45), inset 0 0 0 2px rgba(179, 125, 43, 0.65), inset 0 0 0 3px rgba(23, 17, 10, 0.34), 0 2px 0 rgba(0, 0, 0, 0.72);
  }
  :root[data-theme="old"] button.approve:not(:disabled):hover {
    background: linear-gradient(180deg, #e3b25f 0%, #c28c36 100%);
    border-color: #f2cf8b;
    color: #140f09;
    box-shadow: inset 0 1px 0 rgba(255, 247, 222, 0.55), inset 0 0 0 2px rgba(194, 140, 54, 0.65), inset 0 0 0 3px rgba(20, 15, 9, 0.38), 0 2px 0 rgba(0, 0, 0, 0.72);
  }
  :root[data-theme="old"] button.approve:not(:disabled):active {
    background: linear-gradient(180deg, #a37024 0%, #bd8631 100%);
    border-color: #d29c45;
    box-shadow: inset 0 2px 4px rgba(0, 0, 0, 0.5), 0 1px 0 rgba(0, 0, 0, 0.72);
    filter: none;
  }
  :root[data-theme="old"] .actions form[action$="reject"] button,
  :root[data-theme="old"] .revoke {
    padding-inline: .92rem;
    background: linear-gradient(180deg, #862c27 0%, #651f1c 100%);
    border-color: #b5544d;
    color: #fbf0e4;
    box-shadow: inset 0 1px 0 rgba(255, 220, 210, 0.22), inset 0 0 0 2px rgba(90, 26, 23, 0.6), inset 0 0 0 3px rgba(215, 118, 108, 0.28), 0 2px 0 rgba(0, 0, 0, 0.72);
  }
  :root[data-theme="old"] .actions form[action$="reject"] button:not(:disabled):hover,
  :root[data-theme="old"] button.revoke:not(:disabled):hover {
    background: linear-gradient(180deg, #9a342e 0%, #762521 100%);
    border-color: #cf6b63;
    color: #fff7ef;
    box-shadow: inset 0 1px 0 rgba(255, 228, 220, 0.28), inset 0 0 0 2px rgba(105, 30, 26, 0.6), inset 0 0 0 3px rgba(226, 134, 124, 0.36), 0 2px 0 rgba(0, 0, 0, 0.72);
  }
  :root[data-theme="old"] .actions form[action$="reject"] button:not(:disabled):active,
  :root[data-theme="old"] button.revoke:not(:disabled):active {
    background: linear-gradient(180deg, #5c1c19 0%, #71231f 100%);
    border-color: #9e433d;
    box-shadow: inset 0 2px 4px rgba(0, 0, 0, 0.55), 0 1px 0 rgba(0, 0, 0, 0.72);
    filter: none;
  }
  :root[data-theme="old"] .stepper button {
    font-family: var(--font-mono);
    font-size: 1rem;
    font-weight: 700;
    letter-spacing: 0;
    text-transform: none;
    background: linear-gradient(180deg, #3c3227 0%, #231c15 100%);
    border-color: #8f6e3f;
    box-shadow: inset 0 1px 0 rgba(255, 236, 198, 0.22), inset 0 -1px 0 rgba(0, 0, 0, 0.45), 0 2px 0 rgba(0, 0, 0, 0.75);
  }
  :root[data-theme="old"] .stepper input {
    border-radius: 2px;
    background: #14100c;
    border: 1px solid #8f6e3f;
    color: #f3e4c8;
    box-shadow: inset 0 2px 4px rgba(0, 0, 0, 0.72), 0 1px 0 rgba(255, 236, 198, 0.08);
  }
  :root[data-theme="old"] .filters {
    gap: .28rem;
    align-items: flex-end;
    border-bottom: 1px solid #6b5539;
    padding-bottom: 0;
  }
  :root[data-theme="old"] .filters button {
    min-height: 2.05rem;
    padding: .28rem .68rem;
    margin-bottom: -1px;
    border-radius: 3px 3px 0 0;
    border: 1px solid #594630;
    border-bottom: 1px solid #6b5539;
    background: linear-gradient(180deg, #272018 0%, #1d1712 100%);
    color: var(--text-secondary);
    box-shadow: inset 0 1px 0 rgba(255, 236, 198, 0.08);
  }
  :root[data-theme="old"] .filters button:not(:disabled):hover {
    background: linear-gradient(180deg, #33291e 0%, #241d15 100%);
    border-color: #8f6e3f;
    border-bottom-color: #6b5539;
    color: var(--text-primary);
  }
  :root[data-theme="old"] .filters button[aria-pressed="true"] {
    background: linear-gradient(180deg, #3c2f1d 0%, #241d15 100%);
    border-color: #b68d4c;
    border-bottom-color: #241d15;
    color: #f3d79e;
    box-shadow: inset 0 2px 0 #c8923b;
  }
  :root[data-theme="old"] .filters button:not(:disabled):active {
    transform: none;
    box-shadow: inset 0 2px 0 #b68d4c;
  }
  @media (prefers-reduced-motion: no-preference) {
    :root[data-theme="old"] .button:active,
    :root[data-theme="old"] button:not(:disabled):not([data-vault-filter]):active,
    :root[data-theme="old"] .queue-link:active {
      transform: translateY(1px);
    }
  }
  :root[data-theme="old"] progress {
    height: .46rem;
    border-radius: 1px;
    border: 1px solid #6b5438;
    background: var(--progress-track);
    box-shadow: inset 0 1px 3px rgba(0, 0, 0, 0.72);
  }
  :root[data-theme="old"] progress::-webkit-progress-bar {
    background:
      repeating-linear-gradient(90deg, transparent 0 11px, rgba(200, 146, 59, 0.16) 11px 12px),
      var(--progress-track);
    border-radius: 1px;
  }
  :root[data-theme="old"] progress::-webkit-progress-value {
    background:
      repeating-linear-gradient(90deg, rgba(22, 16, 10, 0.24) 0 1px, transparent 1px 12px),
      linear-gradient(180deg, #ddb062 0%, #b68332 55%, #8f6220 100%);
    border-radius: 0;
  }
  :root[data-theme="old"] progress::-moz-progress-bar {
    background:
      repeating-linear-gradient(90deg, rgba(22, 16, 10, 0.24) 0 1px, transparent 1px 12px),
      linear-gradient(180deg, #ddb062 0%, #b68332 55%, #8f6220 100%);
    border-radius: 0;
  }
  :root[data-theme="old"] .countdown-soon + progress::-webkit-progress-value {
    background:
      repeating-linear-gradient(90deg, rgba(22, 16, 10, 0.24) 0 1px, transparent 1px 12px),
      linear-gradient(180deg, #e59b3e 0%, var(--progress-fill-soon) 100%);
  }
  :root[data-theme="old"] .countdown-soon + progress::-moz-progress-bar {
    background:
      repeating-linear-gradient(90deg, rgba(22, 16, 10, 0.24) 0 1px, transparent 1px 12px),
      linear-gradient(180deg, #e59b3e 0%, var(--progress-fill-soon) 100%);
  }
  :root[data-theme="old"] .countdown-critical + progress::-webkit-progress-value {
    background:
      repeating-linear-gradient(90deg, rgba(22, 16, 10, 0.24) 0 1px, transparent 1px 12px),
      linear-gradient(180deg, #c24b43 0%, var(--progress-fill-critical) 100%);
  }
  :root[data-theme="old"] .countdown-critical + progress::-moz-progress-bar {
    background:
      repeating-linear-gradient(90deg, rgba(22, 16, 10, 0.24) 0 1px, transparent 1px 12px),
      linear-gradient(180deg, #c24b43 0%, var(--progress-fill-critical) 100%);
  }
  :root[data-theme="old"] .vault-toast {
    border: 3px double var(--toast-border);
    box-shadow: inset 0 0 0 1px rgba(255, 236, 198, 0.1), var(--shadow-toast);
  }
  :root[data-theme="old"] .vault-toast::before {
    border-radius: 1px;
    transform: rotate(45deg);
  }
  :root[data-theme="cyberpunk"] {
    --font-display: "Segoe UI", "Bahnschrift", system-ui, sans-serif;
    --font-body: var(--font-display);
    --font-mono: "Cascadia Mono", "Consolas", "Lucida Console", monospace;

    --bg-page: #04070d;
    --bg-page-end: #080d16;
    --bg-radial:
      repeating-linear-gradient(0deg, #00000022 0 1px, transparent 1px 5px),
      repeating-linear-gradient(0deg, #7795b515 0 1px, transparent 1px 32px),
      repeating-linear-gradient(90deg, #7795b515 0 1px, transparent 1px 32px);
    --bg-surface: #0b111d;
    --bg-surface-elevated: #101828;
    --bg-inset: #080d16;
    --bg-hover: #142131;
    --bg-chip: #101c2b;
    --border-subtle: #1e2e44;
    --border-default: #1e2e44;
    --border-strong: #435b72;
    --border-inbox: #31475d;
    --inner-highlight: none;
    --shadow-card: 0 6px 18px #0006;
    --focus-ring: #22d3ee;
    --text-primary: #e6eff8;
    --text-secondary: #c1d1e2;
    --text-muted: #9cabc1;

    --accent: #00d4e6;
    --accent-hover: #81ecf5;
    --accent-ink: #041317;
    --accent-soft: #0a242d;
    --accent-border: #26717f;
    --success: #00d98b;
    --success-ink: #7ff5c1;
    --success-soft: #071f1b;
    --success-border: #1e755f;
    --warning: #e5c100;
    --warning-ink: #ffe78d;
    --warning-soft: #251e0b;
    --warning-border: #816617;
    --danger: #ff3b5c;
    --danger-ink: #ffd1da;
    --danger-soft: #2c101a;
    --danger-border: #9e3148;

    --module-app-bg: #0b2331;
    --module-app-ink: #a2e6ff;
    --module-app-border: #2c627b;
    --module-bank-bg: #0a251f;
    --module-bank-ink: #a1eed9;
    --module-bank-border: #286755;
    --module-work-bg: #1a1b32;
    --module-work-ink: #d7dcff;
    --module-work-border: #515c91;

    --risk-default: #435b72;
    --risk-app: #3b8599;
    --risk-billing: var(--warning);
    --risk-override: var(--danger);
    --risk-bank-session: #3b8a7b;
    --risk-bank-payment: #f59e0b;
    --risk-bank-balance: var(--danger);
    --risk-work-session: #7989c2;

    --callout-info-bg: #0c1e2c;
    --callout-info-border: #31566d;
    --callout-info-ink: #d3e8f7;
    --callout-warn-bg: var(--warning-soft);
    --callout-warn-border: var(--warning-border);
    --callout-warn-ink: var(--warning-ink);
    --callout-danger-bg: var(--danger-soft);
    --callout-danger-border: var(--danger-border);
    --callout-danger-ink: var(--danger-ink);
    --callout-teal-bg: #0b211f;
    --callout-teal-border: #286755;
    --callout-teal-ink: #b6f5e5;
    --callout-orange-bg: #281b0d;
    --callout-orange-border: #8b5d24;
    --callout-orange-ink: #ffdfa7;
    --callout-violet-bg: #1a1b32;
    --callout-violet-border: #515c91;
    --callout-violet-ink: #e1e6ff;

    --radius-panel: 0px;
    --radius-entry: 0px;
    --radius-control: 2px;
    --radius-badge: 0px;
    --radius-callout: 0px;
    --radius-toast: 0px;
    --progress-track: #101d2c;
    --progress-fill: var(--success);
    --progress-fill-soon: var(--warning);
    --progress-fill-critical: var(--danger);
    --toast-bg: var(--bg-surface-elevated);
    --toast-border: var(--border-strong);
    --toast-ink: var(--text-primary);
    --toast-dot-ok: var(--success);
    --toast-dot-error: var(--danger);
    --scrollbar-thumb: var(--border-strong);
    --scrollbar-track: var(--bg-inset);
    --transition-fast: 130ms ease;
  }

  :root[data-theme="cyberpunk"] .panel-header {
    border-image: linear-gradient(90deg, var(--accent) 2.5rem, var(--accent-border) 32%, var(--border-subtle) 75%) 1;
  }
  :root[data-theme="cyberpunk"] #authority-status {
    border-inline-start: 1px solid var(--border-strong);
    padding-inline-start: .7rem;
  }
  :root[data-theme="cyberpunk"] :is(h2, .theme-switcher-label, .callout-heading, .sovereign-warning strong, .ttl-form label) {
    letter-spacing: .1em;
    text-transform: uppercase;
  }
  :root[data-theme="cyberpunk"] h2 { font-size: .96rem; }
  :root[data-theme="cyberpunk"] :is(.badge, .countdown, .module-badge, .pending-badge, .catalog-state, .filter-count) {
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    letter-spacing: .08em;
    text-transform: uppercase;
    padding-inline: .48rem;
    clip-path: polygon(0 0, calc(100% - 4px) 0, 100% 4px, 100% 100%, 4px 100%, 0 calc(100% - 4px));
  }
  :root[data-theme="cyberpunk"] :is(.capabilities li, .pairing img) { border-radius: 2px; }
  :root[data-theme="cyberpunk"] :is(.callout, .sovereign-warning) { border-inline-start-width: 2px; }

  :root[data-theme="cyberpunk"] .card {
    position: relative;
    --corner-ink: var(--border-strong);
  }
  :root[data-theme="cyberpunk"] .card::before {
    content: '';
    position: absolute;
    inset: 4px;
    pointer-events: none;
    background:
      linear-gradient(var(--corner-ink), var(--corner-ink)) left top / 12px 1px,
      linear-gradient(var(--corner-ink), var(--corner-ink)) left top / 1px 6px,
      linear-gradient(var(--corner-ink), var(--corner-ink)) right bottom / 9px 1px,
      linear-gradient(var(--corner-ink), var(--corner-ink)) right bottom / 1px 5px;
    background-repeat: no-repeat;
  }
  /* Chamfer the decorative corner so keyboard outlines and panel contents stay intact. */
  :root[data-theme="cyberpunk"] .card::after {
    content: '';
    position: absolute;
    inset: -1px -1px auto auto;
    width: 10px;
    height: 10px;
    background: linear-gradient(45deg, var(--corner-ink) 48%, var(--bg-page) 55%);
    clip-path: polygon(0 0, 100% 0, 100% 100%, 82% 100%, 0 18%);
    pointer-events: none;
  }
  :root[data-theme="cyberpunk"] .inbox { --corner-ink: var(--accent-border); }
  :root[data-theme="cyberpunk"] .catalog-item:has(.catalog-state[data-state="pending"]) {
    --corner-ink: var(--warning-border);
    border-inline-start-color: var(--warning);
  }
  :root[data-theme="cyberpunk"] .inbox .entry:has(.actions .approve) {
    border-inline-start: 2px solid var(--warning);
  }
  :root[data-theme="cyberpunk"] .inbox .entry:is(.is-highlighted, :target) {
    outline-color: var(--accent);
    box-shadow: inset 0 0 12px #00d4e61c;
  }
  :root[data-theme="cyberpunk"] .inbox .entry.is-highlighted { animation-name: vault-cyberpunk-highlight; }
  @keyframes vault-cyberpunk-highlight {
    0%, 55% { background-color: var(--accent-soft); }
    28%, 100% { background-color: var(--bg-inset); }
  }

  :root[data-theme="cyberpunk"] :is(.button, button, .queue-link) {
    letter-spacing: .08em;
    text-transform: uppercase;
  }
  :root[data-theme="cyberpunk"] .queue-link code { text-transform: none; }
  :root[data-theme="cyberpunk"] :is(.primary, .approve, .revoke, .actions :where(form[action$="reject"] button)) {
    position: relative;
    isolation: isolate;
    background: transparent;
    border-color: transparent;
    border-radius: 0;
    --action-face: var(--accent-soft);
    --action-edge: var(--accent-border);
    --action-glow: #00d4e633;
  }
  :root[data-theme="cyberpunk"] .approve {
    --action-face: var(--accent);
    --action-edge: var(--accent);
  }
  :root[data-theme="cyberpunk"] :is(.revoke, .actions :where(form[action$="reject"] button)) {
    --action-face: #6f1b30;
    --action-edge: var(--danger);
    --action-glow: #ff3b5c36;
    color: #fff0f3;
  }
  :root[data-theme="cyberpunk"] :is(.primary, .approve, .revoke, .actions :where(form[action$="reject"] button))::before {
    content: '';
    position: absolute;
    inset: -1px;
    z-index: -1;
    pointer-events: none;
    border: 1px solid var(--action-edge);
    background: linear-gradient(45deg, var(--action-face) calc(100% - 5px), var(--action-edge) calc(100% - 5px));
    clip-path: polygon(0 0, calc(100% - 6px) 0, 100% 6px, 100% 100%, 0 100%);
  }
  :root[data-theme="cyberpunk"] :is(.primary, .approve, .revoke, .actions :where(form[action$="reject"] button)):not(:disabled):hover {
    background: transparent;
    border-color: transparent;
    box-shadow: 0 0 8px var(--action-glow);
  }
  :root[data-theme="cyberpunk"] .primary:not(:disabled):hover { --action-edge: var(--accent); }
  :root[data-theme="cyberpunk"] .approve:not(:disabled):hover {
    --action-face: var(--success);
    --action-edge: var(--success-ink);
    --action-glow: #00d98b32;
  }
  :root[data-theme="cyberpunk"] :is(.revoke, .actions :where(form[action$="reject"] button)):not(:disabled):hover {
    --action-face: #8a203a;
    --action-edge: #ff6580;
    color: #fff0f3;
  }
  @media (prefers-reduced-motion: no-preference) {
    :root[data-theme="cyberpunk"] :is(.primary, .approve, .revoke, .actions :where(form[action$="reject"] button)):not(:disabled):active {
      transform: translateY(1px);
    }
  }
  :root[data-theme="cyberpunk"] .stepper button { font: 700 1rem var(--font-mono); }
  :root[data-theme="cyberpunk"] .filters {
    gap: .25rem;
    padding: .23rem;
    border: 1px solid var(--border-default);
    background: var(--bg-inset);
  }
  :root[data-theme="cyberpunk"] .filters button[aria-pressed="true"] {
    border-color: var(--accent-border);
    box-shadow: inset 0 -2px var(--accent), 0 0 7px #00d4e622;
  }

  :root[data-theme="cyberpunk"] progress {
    --meter-fill: var(--progress-fill);
    --meter-segments: repeating-linear-gradient(90deg, transparent 0 7px, #04070dcc 7px 9px);
    height: .5rem;
    border: 1px solid var(--border-subtle);
    border-radius: 0;
    box-shadow: 0 0 5px #00d4e620;
  }
  :root[data-theme="cyberpunk"] .entry:has(.actions .approve) progress,
  :root[data-theme="cyberpunk"] .countdown-soon + progress { --meter-fill: var(--progress-fill-soon); }
  :root[data-theme="cyberpunk"] .timer .countdown-critical + progress { --meter-fill: var(--progress-fill-critical); }
  :root[data-theme="cyberpunk"] progress::-webkit-progress-bar {
    background: var(--meter-segments), var(--progress-track);
    border-radius: 0;
  }
  :root[data-theme="cyberpunk"] progress::-webkit-progress-value {
    background: var(--meter-segments), var(--meter-fill);
    border-radius: 0;
  }
  :root[data-theme="cyberpunk"] progress::-moz-progress-bar {
    background: var(--meter-segments), var(--meter-fill);
    border-radius: 0;
  }
  :root[data-theme="cyberpunk"] .vault-toast { border-inline-start: 2px solid var(--success); }
  :root[data-theme="cyberpunk"] .vault-toast.is-error { border-inline-start-color: var(--danger); }
  :root[data-theme="cyberpunk"] .vault-toast::before { border-radius: 0; }

  :root[data-theme="steampunk"] {
    --font-display: "Bahnschrift", "Franklin Gothic Medium", "Segoe UI", system-ui, sans-serif;
    --font-body: "Segoe UI", system-ui, sans-serif;
    --font-mono: "Cascadia Mono", "Consolas", monospace;

    --bg-page: #0e1012;
    --bg-page-end: #171514;
    --bg-radial:
      radial-gradient(ellipse at 50% 100%, #d96f3226, transparent 59%),
      radial-gradient(ellipse at 50% 20%, #4d616c1f, transparent 72%),
      repeating-linear-gradient(0deg, #c0d0d70a 0 1px, transparent 1px 4px),
      repeating-linear-gradient(0deg, #08090bbf 0 1px, transparent 1px 76px),
      repeating-linear-gradient(90deg, #08090bbf 0 1px, transparent 1px 152px);
    --bg-surface: #1b1c1d;
    --bg-surface-elevated: #23201d;
    --bg-inset: #141719;
    --bg-hover: #25292b;
    --bg-chip: #25292b;
    --border-subtle: #44494a;
    --border-default: #626160;
    --border-strong: #997555;
    --border-inbox: #a95d37;
    --inner-highlight: inset 0 1px 0 #dce4e525;
    --shadow-card: 0 3px 0 #0a0b0c, 0 9px 22px #08090ba6;
    --focus-ring: #82d7c2;
    --text-primary: #f0eeea;
    --text-secondary: #d4d6d5;
    --text-muted: #b5bdbc;

    --accent: #d8a43e;
    --accent-hover: #ffd078;
    --accent-ink: #211408;
    --accent-soft: #382c20;
    --accent-border: var(--border-strong);
    --copper: #d96f32;
    --brass-light: #f5ca6e;
    --success: #3fa38d;
    --success-ink: #baf0e1;
    --success-soft: #142d29;
    --success-border: #3b8778;
    --warning: #e09132;
    --warning-ink: #ffdc9e;
    --warning-soft: #392512;
    --warning-border: #aa692c;
    --danger: #c24438;
    --danger-ink: #ffe1d7;
    --danger-soft: #371a16;
    --danger-border: #ab5547;

    --module-app-bg: #2f2b22;
    --module-app-ink: #ffdd97;
    --module-app-border: var(--border-strong);
    --module-bank-bg: var(--success-soft);
    --module-bank-ink: var(--success-ink);
    --module-bank-border: var(--success-border);
    --module-work-bg: #382219;
    --module-work-ink: #f6c8ad;
    --module-work-border: #a36245;

    --risk-default: var(--border-strong);
    --risk-app: var(--copper);
    --risk-billing: var(--warning);
    --risk-override: var(--danger);
    --risk-bank-session: var(--success);
    --risk-bank-payment: var(--warning);
    --risk-bank-balance: var(--danger);
    --risk-work-session: var(--accent);
    --callout-info-bg: #26292a;
    --callout-info-border: var(--border-strong);
    --callout-info-ink: var(--text-primary);
    --callout-warn-bg: var(--warning-soft);
    --callout-warn-border: var(--warning-border);
    --callout-warn-ink: var(--warning-ink);
    --callout-danger-bg: var(--danger-soft);
    --callout-danger-border: var(--danger-border);
    --callout-danger-ink: var(--danger-ink);
    --callout-teal-bg: var(--success-soft);
    --callout-teal-border: var(--success-border);
    --callout-teal-ink: var(--success-ink);
    --callout-orange-bg: var(--warning-soft);
    --callout-orange-border: var(--warning-border);
    --callout-orange-ink: var(--warning-ink);
    --callout-violet-bg: var(--module-work-bg);
    --callout-violet-border: var(--module-work-border);
    --callout-violet-ink: var(--module-work-ink);

    --radius-panel: 4px;
    --radius-entry: 5px;
    --radius-control: 5px;
    --radius-badge: 3px;
    --radius-callout: 4px;
    --radius-toast: 6px;
    --progress-track: linear-gradient(#090a0c 10%, #292d2f 85%, #484b4b);
    --progress-fill: linear-gradient(90deg, var(--copper), var(--brass-light));
    --progress-fill-soon: linear-gradient(90deg, #b54424, #ffc15d);
    --progress-fill-critical: linear-gradient(90deg, #8a2b24, #f48263);
    --gauge-ticks: repeating-linear-gradient(90deg, transparent 0 8px, #0e1012c0 8px 10px);
    --gauge-gloss: linear-gradient(#fff4d561, transparent 42%, #0e10123f);
    --toast-bg: var(--bg-surface-elevated);
    --toast-border: var(--border-strong);
    --toast-ink: var(--text-primary);
    --toast-dot-ok: var(--success);
    --toast-dot-error: var(--danger);
    --scrollbar-thumb: var(--border-strong);
    --scrollbar-track: var(--bg-inset);
    --highlight-flash: #42352c;
  }

  :root[data-theme="steampunk"] body { isolation: isolate; }
  :root[data-theme="steampunk"] body::before,
  :root[data-theme="steampunk"] body::after,
  :root[data-theme="steampunk"] main::before {
    content: "";
    position: fixed;
    /* Keep the plumes below the opaque panels and limit them to the lower viewport. */
    z-index: -1;
    inset: auto auto -4rem -3rem;
    width: clamp(13rem, 40vw, 31rem);
    height: clamp(13rem, 37vh, 26rem);
    pointer-events: none;
    opacity: 0;
    background:
      radial-gradient(ellipse at 30% 58%, rgba(225, 212, 192, .95) 8%, transparent 61%),
      radial-gradient(ellipse at 62% 71%, rgba(195, 200, 205, .88) 12%, transparent 62%),
      radial-gradient(ellipse at 37% 24%, rgba(225, 212, 192, .74) 6%, transparent 56%);
    filter: blur(32px);
    --steam-peak: .32;
    --steam-drift: 1.5rem;
    animation: vault-steam-rise 10s linear -3s infinite;
  }
  :root[data-theme="steampunk"] body::after {
    inset: auto -3rem -4rem auto;
    filter: blur(38px);
    --steam-peak: .29;
    --steam-drift: -2.5rem;
    animation-duration: 15s;
    animation-delay: -9s;
  }
  :root[data-theme="steampunk"] main::before {
    inset: auto 0 -5rem;
    width: clamp(12rem, 34vw, 25rem);
    margin-inline: auto;
    filter: blur(44px);
    --steam-peak: .22;
    --steam-drift: 2rem;
    animation-duration: 20s;
    animation-delay: -13s;
  }
  @keyframes vault-steam-rise {
    0% { opacity: 0; transform: translateY(3rem) scale(.78); }
    33% { opacity: var(--steam-peak); }
    100% { opacity: 0; transform: translate(var(--steam-drift), -30vh) scale(1.32); }
  }
  :root[data-theme="steampunk"] main::after {
    content: "";
    position: fixed;
    inset: -3rem -2.5rem auto auto;
    z-index: -1;
    width: clamp(8rem, 14vw, 13rem);
    aspect-ratio: 1;
    border-radius: 50%;
    pointer-events: none;
    opacity: .26;
    background:
      radial-gradient(circle closest-side, #609486 0 9%, #161a1c 10% 20%,
        #88a5a0 21% 24%, #161a1c 25% 57%, #be8555 58% 63%,
        #57463b 64% 79%, #bf744c 80% 84%, transparent 85%),
      repeating-conic-gradient(from -6deg, #bf744c 0 12deg, transparent 12deg 30deg);
    animation: vault-steampunk-gear 100s linear infinite;
  }
  @keyframes vault-steampunk-gear { to { transform: rotate(1turn); } }

  :root[data-theme="steampunk"] .panel-header {
    border-bottom: 3px solid var(--copper);
    box-shadow: 0 1px 0 #ffd18570, 0 4px 0 #0a0b0d, inset 0 -2px 0 #0a0b0d;
  }
  :root[data-theme="steampunk"] :is(h1, h2, h3, .row-heading strong, .callout-heading, .sovereign-warning strong, .ttl-form label, .theme-switcher-label, .theme-select, .button, button, .queue-link) {
    font-family: var(--font-display);
    font-weight: 700;
    letter-spacing: .035em;
    text-transform: uppercase;
  }
  :root[data-theme="steampunk"] .queue-link code { text-transform: none; }
  :root[data-theme="steampunk"] :is(.reference, .countdown, .pending-badge, .filter-count, .module-badge, .stepper button, .stepper input, .catalog-capability) {
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
  }
  :root[data-theme="steampunk"] .card {
    position: relative;
    border-width: 2px;
    background-image:
      linear-gradient(180deg, #b2bcc312, transparent 3.5rem),
      repeating-linear-gradient(0deg, #e0e8ea04 0 1px, transparent 1px 5px);
    padding-inline: clamp(1.05rem, 1.5vw, 1.25rem);
    box-shadow: inset 0 0 0 1px #0d1011, inset 0 2px 0 #d5dfdf24, var(--shadow-card);
  }
  :root[data-theme="steampunk"] .card::before {
    content: "";
    position: absolute;
    inset: 4px;
    pointer-events: none;
    --rivet: radial-gradient(circle closest-side at 50% 50%,
      #d1a374 0 24%, #946541 40%, #64442f 61%, #1c1512 76%, #ad7251 91%, transparent 100%);
    background: var(--rivet) top left, var(--rivet) top right,
      var(--rivet) bottom left, var(--rivet) bottom right;
    background-size: 10px 10px;
    background-repeat: no-repeat;
  }
  :root[data-theme="steampunk"] :is(.badge, .module-badge, .pending-badge, .catalog-state, .filter-count) {
    box-shadow: var(--inner-highlight), inset 0 -1px 0 #0c0806a6;
    text-shadow: 0 1px #100b08;
  }
  :root[data-theme="steampunk"] :is(.button, button, .queue-link) {
    background: linear-gradient(var(--metal-top, #3d4244), var(--metal-base, #22272a));
    border: 2px solid var(--metal-edge, var(--border-strong));
    color: var(--metal-ink, var(--text-primary));
    box-shadow: inset 0 2px 0 #fff2d850, inset 0 -2px 0 #07090b66, 0 3px 0 #090a0b;
  }
  :root[data-theme="steampunk"] :is(.primary, .filters button[aria-pressed="true"]) {
    --metal-top: #33534c;
    --metal-base: #1a302e;
    --metal-edge: var(--success);
    --metal-ink: var(--success-ink);
  }
  :root[data-theme="steampunk"] .approve {
    --metal-top: var(--brass-light);
    --metal-base: #d78745;
    --metal-edge: var(--accent);
    --metal-ink: var(--accent-ink);
  }
  :root[data-theme="steampunk"] :is(.revoke, .actions form[action$="reject"] button) {
    --metal-top: #713b31;
    --metal-base: #461f1b;
    --metal-edge: var(--copper);
    --metal-ink: var(--danger-ink);
  }
  :root[data-theme="steampunk"] :is(.button, button, .queue-link):not(:disabled):hover {
    background: linear-gradient(var(--metal-top, #43494b), var(--metal-base, #282e31));
    border-color: var(--accent-hover);
    color: var(--metal-ink, var(--text-primary));
    box-shadow: inset 0 2px 0 #fff2d880, inset 0 -2px 0 #07090b66, 0 3px 0 #090a0b;
  }
  :root[data-theme="steampunk"] :is(.button, button, .queue-link):not(:disabled):active {
    box-shadow: inset 0 1px 3px #100b0899, 0 1px 0 #100b08;
  }
  @media (prefers-reduced-motion: no-preference) {
    :root[data-theme="steampunk"] :is(.button, button, .queue-link):not(:disabled):active {
      transform: translateY(1px);
    }
  }
  :root[data-theme="steampunk"] .stepper input {
    box-shadow: inset 0 2px 3px #100b08;
  }
  :root[data-theme="steampunk"] .filters button[aria-pressed="true"] {
    border-color: var(--success);
    box-shadow: inset 0 0 0 1px #111a19, inset 0 2px 4px #111a1980;
  }
  :root[data-theme="steampunk"] progress {
    height: .72rem;
    border: 2px solid var(--border-strong);
    accent-color: var(--accent);
    background: var(--gauge-ticks), var(--progress-track);
    box-shadow: inset 0 2px 3px #000d;
    --gauge-fill: var(--progress-fill);
  }
  :root[data-theme="steampunk"] .countdown-soon + progress { --gauge-fill: var(--progress-fill-soon); }
  :root[data-theme="steampunk"] .countdown-critical + progress { --gauge-fill: var(--progress-fill-critical); }
  :root[data-theme="steampunk"] progress::-webkit-progress-bar {
    background: var(--gauge-ticks), var(--progress-track);
    box-shadow: inset 0 2px 3px #000c;
  }
  :root[data-theme="steampunk"] progress::-webkit-progress-value {
    background: var(--gauge-ticks), var(--gauge-gloss), var(--gauge-fill);
  }
  :root[data-theme="steampunk"] progress::-moz-progress-bar {
    background: var(--gauge-ticks), var(--gauge-gloss), var(--gauge-fill);
  }
  :root[data-theme="steampunk"] .vault-toast { border-inline-start: 3px solid var(--success); }
  :root[data-theme="steampunk"] .vault-toast.is-error { border-inline-start-color: var(--danger); }

  :root[data-theme="solarpunk"] {
    color-scheme: dark;
    --font-display: "Palatino Linotype", "Book Antiqua", Georgia, serif;
    --font-body: "Segoe UI", system-ui, sans-serif;
    --font-mono: "Cascadia Mono", Consolas, monospace;

    --bg-page: #071713;
    --bg-page-end: #122e25;
    --bg-radial: radial-gradient(ellipse 52rem 28rem at 88% 0%, rgba(232, 184, 75, .14), transparent 80%);
    --solar-glass: linear-gradient(152deg, rgba(20, 52, 42, .78), rgba(10, 28, 23, .88));
    --solar-rim: rgba(224, 180, 76, .42);
    --solar-specular: inset 0 1px 0 rgba(255, 238, 178, .35);
    --solar-control: linear-gradient(155deg, rgba(255, 222, 143, .13), rgba(255, 222, 143, .02) 65%);
    --bg-surface: #162e26;
    --bg-surface-elevated: #1c382e;
    --bg-inset: #10231d;
    --bg-hover: #28463a;
    --bg-chip: #203a30;

    --border-subtle: #2c5949;
    --border-default: rgba(198, 162, 74, .32);
    --border-strong: #907840;
    --border-inbox: #927845;
    --shadow-card: inset 0 0 18px rgba(108, 190, 146, .07), 0 12px 28px rgba(3, 14, 10, .46);
    --shadow-toast: 0 12px 30px rgba(4, 13, 9, .48);
    --inner-highlight: inset 0 0 0 1px #2c5949, inset 0 1px 6px rgba(3, 14, 10, .24);
    --focus-ring: #e0b34a;

    --text-primary: #edf3ea;
    --text-secondary: #c7d8ce;
    --text-muted: #a4bcae;
    --accent: #e0b34a;
    --accent-hover: #f8d67e;
    --accent-soft: #3d3521;
    --accent-border: #aa8845;
    --success: #34c78a;
    --success-ink: #a4ebc6;
    --success-soft: #17392c;
    --success-border: #458469;
    --warning: #e39a32;
    --warning-ink: #ffdaa2;
    --warning-soft: #3c2d1b;
    --warning-border: #98673b;
    --danger: #c95140;
    --danger-ink: #ffbfb2;
    --danger-soft: #3a2421;
    --danger-border: #a35d50;

    --module-app-bg: #1c3739;
    --module-app-ink: #b3e4df;
    --module-app-border: #4a7f7d;
    --module-bank-bg: var(--success-soft);
    --module-bank-ink: var(--success-ink);
    --module-bank-border: var(--success-border);
    --module-work-bg: #333726;
    --module-work-ink: #dce6b7;
    --module-work-border: #777f4d;
    --risk-default: var(--accent);
    --risk-app: #66baa9;
    --risk-billing: var(--warning);
    --risk-override: var(--danger);
    --risk-bank-session: var(--success);
    --risk-bank-payment: #d78144;
    --risk-bank-balance: var(--danger);
    --risk-work-session: #9db36f;

    --callout-info-bg: var(--module-app-bg);
    --callout-info-border: var(--module-app-border);
    --callout-info-ink: var(--module-app-ink);
    --callout-warn-bg: var(--warning-soft);
    --callout-warn-border: var(--warning-border);
    --callout-warn-ink: var(--warning-ink);
    --callout-danger-bg: var(--danger-soft);
    --callout-danger-border: var(--danger-border);
    --callout-danger-ink: var(--danger-ink);
    --callout-teal-bg: var(--module-bank-bg);
    --callout-teal-border: var(--module-bank-border);
    --callout-teal-ink: var(--module-bank-ink);
    --callout-orange-bg: #422d21;
    --callout-orange-border: #a26b48;
    --callout-orange-ink: #ffd3ae;
    --callout-violet-bg: var(--module-work-bg);
    --callout-violet-border: var(--module-work-border);
    --callout-violet-ink: var(--module-work-ink);

    --radius-panel: 14px;
    --progress-track: #0a1914;
    --progress-fill: linear-gradient(90deg, #219769, #42d9bc 52%, #f1c35e);
    --progress-fill-soon: linear-gradient(90deg, #b27029, var(--warning), #f1bf58);
    --progress-fill-critical: linear-gradient(90deg, #a53e32, var(--danger), #e98569);
    --toast-bg: var(--bg-surface);
    --toast-border: var(--border-strong);
    --toast-ink: var(--text-primary);
    --toast-dot-ok: var(--success);
    --toast-dot-error: var(--danger);
    --scrollbar-thumb: #627c64;
    --scrollbar-track: var(--bg-inset);
    --highlight-flash: #485638;
  }
  :root[data-theme="solarpunk"] body {
    isolation: isolate;
    background: var(--bg-radial), linear-gradient(152deg, var(--bg-page), #0d2922 54%, var(--bg-page-end));
  }
  :root[data-theme="solarpunk"] .solar-atmosphere[hidden] {
    display: block !important;
    position: fixed;
    inset: 0;
    z-index: -1;
    overflow: hidden;
    pointer-events: none;
  }
  :root[data-theme="solarpunk"] .solar-atmosphere svg {
    display: block;
    width: 100%;
    height: 100%;
  }
  :root[data-theme="solarpunk"] .solar-atmosphere::before {
    content: '';
    position: absolute;
    inset: -8%;
    background:
      linear-gradient(123deg, transparent 8%, #ffe9a5 14%, transparent 23%),
      linear-gradient(119deg, transparent 19%, #ffdf87 24%, transparent 29%),
      linear-gradient(55deg, transparent 57%, #ffdf98 66%, transparent 74%);
    filter: blur(18px);
    opacity: .14;
  }
  :root[data-theme="solarpunk"] .solar-atmosphere::after,
  :root[data-theme="solarpunk"] .solar-motes {
    content: '';
    position: absolute;
    inset: 0;
    background:
      radial-gradient(circle at 12% 74%, #ffe3a2 0 1px, transparent 2.6px),
      radial-gradient(circle at 44% 16%, #8fe2b9 0 1px, transparent 2.4px),
      radial-gradient(circle at 76% 57%, #f4c86e 0 1.3px, transparent 3px),
      radial-gradient(circle at 93% 30%, #c1f0bd 0 .8px, transparent 2px);
    background-size: 230px 270px;
    opacity: .25;
  }
  :root[data-theme="solarpunk"] .solar-motes {
    background-position: 54px 90px;
    background-size: 310px 220px;
    opacity: .18;
  }
  @media (prefers-reduced-motion: no-preference) {
    :root[data-theme="solarpunk"] .solar-atmosphere::before {
      animation: vault-solar-sunbeams 20s ease-in-out infinite alternate;
      will-change: transform, opacity;
    }
    :root[data-theme="solarpunk"] .solar-atmosphere::after {
      animation: vault-solar-motes 24s linear infinite;
    }
    :root[data-theme="solarpunk"] .solar-motes {
      animation: vault-solar-motes 35s linear -12s infinite;
    }
  }
  @keyframes vault-solar-sunbeams {
    from { opacity: .12; transform: translateX(-2%); }
    to { opacity: .20; transform: translateX(2%); }
  }
  @keyframes vault-solar-motes {
    from { opacity: 0; transform: translate(0, 12vh); }
    16%, 80% { opacity: .32; }
    to { opacity: 0; transform: translate(3vw, -22vh); }
  }
  :root[data-theme="solarpunk"] :is(h1, h2, h3, .row-heading strong) {
    font-family: var(--font-display);
    letter-spacing: .01em;
  }
  :root[data-theme="solarpunk"] .panel-header h1 { color: #ffedbd; }
  @supports (background-clip: text) {
    :root[data-theme="solarpunk"] .panel-header h1 {
      background: linear-gradient(170deg, #fff5d9 20%, #f4ce78 82%);
      background-clip: text;
      color: transparent;
    }
  }
  :root[data-theme="solarpunk"] :is(.card, .panel-header) {
    position: relative;
    background: var(--solar-glass);
    border: 1px solid var(--solar-rim);
    box-shadow: var(--solar-specular), var(--shadow-card);
  }
  :root[data-theme="solarpunk"] :is(.overview > .card, .panel-header) {
    backdrop-filter: blur(12px);
  }
  :root[data-theme="solarpunk"] .panel-header {
    padding: clamp(.75rem, 1.4vw, 1.1rem);
    border-radius: var(--radius-panel);
  }
  :root[data-theme="solarpunk"] :is(.inbox, .sessions, .panel-header)::before,
  :root[data-theme="solarpunk"] :is(.inbox, .sessions, .panel-header)::after {
    content: '';
    position: absolute;
    inset: 3px 3px auto auto;
    width: 72px;
    height: 38px;
    /* A curling stem with two leaves, cut from the gold gradient. */
    clip-path: path("M 0 12 C 19 0 40 2 53 13 C 66 24 58 34 50 30 C 43 27 47 19 53 22 C 49 21 46 26 51 28 C 57 31 64 24 52 14 C 39 4 20 2 0 13 Z M 23 6 Q 38 1 47 7 Q 35 11 23 6 Z M 40 9 Q 43 21 54 22 Q 51 12 40 9 Z M 36 1 H 57 Q 71 1 71 15 V 33 H 70 V 15 Q 70 2 57 2 H 36 Z");
    background: linear-gradient(120deg, #588f69, #f4cd76 78%);
    opacity: .52;
    pointer-events: none;
  }
  :root[data-theme="solarpunk"] :is(.inbox, .sessions, .panel-header)::after {
    inset: auto auto 3px 3px;
    transform: rotate(180deg);
    opacity: .36;
  }
  :root[data-theme="solarpunk"] .catalog-item {
    transition: border-color var(--transition-fast), box-shadow var(--transition-fast), transform var(--transition-fast);
  }
  :root[data-theme="solarpunk"] .catalog-item:hover {
    border-color: var(--accent-border);
    box-shadow: var(--solar-specular), var(--shadow-card), 0 0 18px rgba(170, 199, 107, .18);
  }
  @media (hover: hover) and (prefers-reduced-motion: no-preference) {
    :root[data-theme="solarpunk"] .catalog-item:hover { transform: translateY(-2px); }
  }
  :root[data-theme="solarpunk"] :is(.callout, .sovereign-warning, .vault-toast) { border-inline-start-width: 3px; }
  :root[data-theme="solarpunk"] .vault-toast { border-inline-start-color: var(--success); }
  :root[data-theme="solarpunk"] .vault-toast.is-error { border-inline-start-color: var(--danger); }
  :root[data-theme="solarpunk"] .reference code {
    color: #ffebba;
    font-weight: 650;
    letter-spacing: .045em;
  }
  :root[data-theme="solarpunk"] .pairing img {
    /* The filter recolors the issued PNG, including its antialiased glyphs. */
    filter: url(#vault-solar-pairing-ink) drop-shadow(0 2px 4px rgba(2, 11, 7, .65));
    background: #edf3fa;
    border-color: #6482b0;
    padding: 2px;
    border-radius: var(--radius-control);
    box-shadow: inset 0 0 0 1px #c3c8d3;
  }
  :root[data-theme="solarpunk"] :is(.panel-header .button, .theme-switcher, .theme-select, .filters button) {
    background-image: var(--solar-control);
    border-color: var(--solar-rim);
    box-shadow: var(--solar-specular), 0 2px 5px rgba(4, 15, 10, .38);
  }
  :root[data-theme="solarpunk"] .theme-select option { background: var(--bg-surface); color: var(--text-primary); }
  :root[data-theme="solarpunk"] .filters button[aria-pressed="false"] {
    background-color: var(--filter-bg, var(--bg-surface));
    color: var(--filter-ink, var(--text-primary));
  }
  :root[data-theme="solarpunk"] :is(.panel-header .button, .theme-switcher, .theme-select, .filters button):hover {
    background-image: linear-gradient(155deg, rgba(255, 222, 143, .22), transparent 75%);
    border-color: var(--accent-border);
  }
  :root[data-theme="solarpunk"] .filters button[aria-pressed="true"] {
    background: linear-gradient(160deg, #ffe6a3, #dba743);
    border-color: #f4cd76;
    color: #261b0c;
  }
  :root[data-theme="solarpunk"] [data-vault-filter="app"] {
    --filter-bg: var(--module-app-bg);
    --filter-ink: var(--module-app-ink);
  }
  :root[data-theme="solarpunk"] [data-vault-filter="bank"] {
    --filter-bg: var(--module-bank-bg);
    --filter-ink: var(--module-bank-ink);
  }
  :root[data-theme="solarpunk"] [data-vault-filter="work"] {
    --filter-bg: var(--module-work-bg);
    --filter-ink: var(--module-work-ink);
  }
  :root[data-theme="solarpunk"] .filter-count {
    font-family: var(--font-mono);
    background: var(--bg-inset);
    color: var(--text-secondary);
  }
  :root[data-theme="solarpunk"] .filters button[aria-pressed="true"] .filter-count {
    border-color: var(--accent-border);
    color: var(--accent-hover);
  }
  :root[data-theme="solarpunk"] :is(.button, button, .queue-link):where(:not(.panel-header *, .filters *)) {
    box-shadow: var(--inner-highlight), 0 2px 4px rgba(3, 12, 8, .42);
  }
  :root[data-theme="solarpunk"] .approve {
    --action-top: #61dba7;
    --action-bottom: #26966b;
    --action-edge: #76dfae;
    --action-hover: #8ae8b8;
    --action-ink: #071e15;
    --action-glow: rgba(133, 224, 161, .28);
  }
  :root[data-theme="solarpunk"] :is(.revoke, .actions :where(form[action$="reject"] button)) {
    --action-top: #a74838;
    --action-bottom: #6d232e;
    --action-edge: #cf7b62;
    --action-hover: #b64b3a;
    --action-ink: #fff9ef;
    --action-glow: rgba(222, 109, 82, .26);
  }
  :root[data-theme="solarpunk"] :is(.approve, .revoke, .actions :where(form[action$="reject"] button)),
  :root[data-theme="solarpunk"] :is(.approve, .revoke, .actions :where(form[action$="reject"] button)):not(:disabled):hover {
    background: linear-gradient(180deg, var(--action-top), var(--action-bottom));
    border-color: var(--action-edge);
    color: var(--action-ink);
    font-weight: 700;
    box-shadow: var(--solar-specular), inset 0 -1px 0 rgba(0, 0, 0, .24), 0 2px 4px rgba(3, 12, 8, .5);
  }
  :root[data-theme="solarpunk"] :is(.approve, .revoke, .actions :where(form[action$="reject"] button)):not(:disabled):hover {
    --action-top: var(--action-hover);
    box-shadow: var(--solar-specular), 0 0 12px var(--action-glow);
  }
  :root[data-theme="solarpunk"] progress {
    --solar-charge: var(--progress-fill);
    --solar-charge-tip: #ffe4a0;
    height: .48rem;
    accent-color: var(--success);
    box-shadow: inset 0 0 0 1px #2c5949, inset 0 2px 4px rgba(0, 0, 0, .5);
  }
  :root[data-theme="solarpunk"] progress::-webkit-progress-bar {
    box-shadow: inset 0 0 0 1px #2c5949, inset 0 2px 4px rgba(0, 0, 0, .5);
  }
  :root[data-theme="solarpunk"] .countdown-soon + progress {
    --solar-charge: var(--progress-fill-soon);
    --solar-charge-tip: #ffd688;
    accent-color: var(--warning);
  }
  :root[data-theme="solarpunk"] .countdown-critical + progress {
    --solar-charge: var(--progress-fill-critical);
    --solar-charge-tip: #ffb794;
    accent-color: var(--danger);
  }
  :root[data-theme="solarpunk"] .timer .countdown + progress {
    --solar-meter-background:
      linear-gradient(112deg, transparent 45%, rgba(255, 250, 214, .55) 50%, transparent 55%)
        var(--vault-solar-sheen, 100%) center / 250% 100% no-repeat,
      var(--solar-charge);
    --solar-meter-glow: inset -3px 0 5px var(--solar-charge-tip);
  }
  :root[data-theme="solarpunk"] .timer .countdown + progress::-webkit-progress-value {
    background: var(--solar-meter-background);
    box-shadow: var(--solar-meter-glow);
  }
  :root[data-theme="solarpunk"] .timer .countdown + progress::-moz-progress-bar {
    background: var(--solar-meter-background);
    box-shadow: var(--solar-meter-glow);
  }
  @property --vault-solar-sheen {
    syntax: "<percentage>";
    inherits: true;
    initial-value: 100%;
  }
  @media (prefers-reduced-motion: no-preference) {
    :root[data-theme="solarpunk"] .timer progress { animation: vault-solar-charge 3.5s ease-in-out infinite; }
  }
  @keyframes vault-solar-charge {
    0%, 22% { --vault-solar-sheen: 100%; }
    80%, 100% { --vault-solar-sheen: 0%; }
  }

  @media (max-width: 55rem) {
    .overview { grid-template-columns: minmax(0, 1fr); }
    .elevations { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
  @media (max-width: 36rem) {
    .elevations { grid-template-columns: minmax(0, 1fr); }
    .panel-header { margin-bottom: .65rem; }
    .button, button, .stepper input, .queue-link, .theme-switcher { min-height: 2.6rem; }
    .inbox .row-heading strong { flex: 1 1 70%; }
    .inbox .row-heading .reference { margin-inline-start: 0; }
    .inbox .entry { gap: .38rem; padding: .58rem; }
    .inbox .callout { line-height: 1.4; }
  }
  @media (prefers-reduced-motion: reduce) {
    :root[data-theme="cyberpunk"] { --transition-fast: 0ms; }
    :root[data-theme="steampunk"] { --transition-fast: 0ms; }
    :root[data-theme="steampunk"] body::before,
    :root[data-theme="steampunk"] body::after,
    :root[data-theme="steampunk"] main::before { display: none; }
    :root[data-theme="steampunk"] main::after { animation: none; }
    *, *::before, *::after { animation: none !important; transition: none !important; }
  }
"""

_VAULT_PANEL_SCRIPT = """
(() => {
  const byId = id => document.getElementById(id);
  const queue = byId('approval-queue');
  const catalog = byId('elevation-catalog');
  const filters = Array.from(document.querySelectorAll('[data-vault-filter]'));
  const refreshLink = byId('vault-refresh');
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  const deadlines = new WeakMap();
  let filter = 'all';
  let loading;
  let actions = 0;
  let collapsing = 0;
  let pointer;
  let guardedPoint;
  let highlight;
  let highlightTimeout;

  function updateTimers() {
    const now = performance.now();
    for (const timer of document.querySelectorAll('[data-remaining]')) {
      if (!deadlines.has(timer)) deadlines.set(timer, now + Number(timer.dataset.remaining) * 1000);
      const seconds = Math.max(0, Math.ceil((deadlines.get(timer) - now) / 1000));
      const pill = timer.querySelector('.countdown');
      const progress = timer.querySelector('progress');
      const expired = timer.querySelector('.expired');
      const minutes = String(Math.floor(seconds / 60)).padStart(2, '0');
      const remainder = String(seconds % 60).padStart(2, '0');
      const time = minutes + ':' + remainder;
      if (pill.textContent !== time) pill.textContent = time;
      pill.classList.toggle('countdown-soon', seconds >= 10 && seconds < 30);
      pill.classList.toggle('countdown-critical', seconds < 10);
      if (progress && progress.value !== Math.min(seconds, progress.max)) progress.value = Math.min(seconds, progress.max);
      const message = seconds ? '' : 'Kedaluwarsa — klik Perbarui';
      if (expired.textContent !== message) expired.textContent = message;
    }
  }

  function applyFilter() {
    for (const button of filters) button.setAttribute('aria-pressed', String(button.dataset.vaultFilter === filter));
    for (const card of catalog.children) card.hidden = filter !== 'all' && card.dataset.module !== filter;
  }

  for (const button of filters) {
    button.addEventListener('click', () => {
      filter = button.dataset.vaultFilter;
      applyFilter();
    });
  }
  byId('elevation-filters').hidden = false;

  catalog.addEventListener('click', event => {
    const link = event.target.closest('[data-queue-link]');
    if (!link) return;
    event.preventDefault();
    const entry = byId(link.hash.slice(1));
    if (entry?.parentElement !== queue || entry.classList.contains('is-collapsing')) return;
    clearTimeout(highlightTimeout);
    highlight?.classList.remove('is-highlighted');
    highlight = entry;
    entry.focus({preventScroll: true});
    entry.scrollIntoView({behavior: reducedMotion.matches ? 'instant' : 'smooth', block: 'nearest'});
    entry.classList.add('is-highlighted');
    highlightTimeout = setTimeout(() => {
      entry.classList.remove('is-highlighted');
      highlight = null;
    }, 1200);
  });

  function toast(message, error = false) {
    const notice = document.createElement('p');
    notice.className = error ? 'vault-toast is-error' : 'vault-toast';
    notice.textContent = message;
    byId('vault-toasts').append(notice);
    setTimeout(() => notice.remove(), 5000);
  }

  function updateListState(list) {
    list.hidden = !list.childElementCount;
    list.classList.toggle('is-scrollable', list.childElementCount > 3);
    list.nextElementSibling.hidden = !list.hidden;
  }

  function syncList(list, snapshot) {
    const top = list.getBoundingClientRect().top;
    const scroll = list.scrollTop;
    const incomingIds = new Set(Array.from(snapshot.children, entry => entry.id));
    const anchor = scroll && Array.from(list.children).find(entry =>
      incomingIds.has(entry.id) && entry.getBoundingClientRect().bottom > top);
    const offset = anchor && anchor.getBoundingClientRect().top - top;
    const focused = list.contains(document.activeElement);
    for (const entry of Array.from(list.children)) {
      if (!incomingIds.has(entry.id)) entry.remove();
    }
    let position = list.firstElementChild;
    for (const incoming of Array.from(snapshot.children)) {
      const current = byId(incoming.id);
      const entry = current?.parentElement === list ? current : incoming;
      if (entry !== position) list.insertBefore(entry, position);
      position = entry.nextElementSibling;
      if (entry === incoming) continue;
      const timer = entry.querySelector('[data-remaining]');
      const nextTimer = incoming.querySelector('[data-remaining]');
      deadlines.set(timer, Math.min(deadlines.get(timer) ?? Infinity,
        performance.now() + Number(nextTimer.dataset.remaining) * 1000));
      for (const input of entry.querySelectorAll('[name="csrf"]')) {
        input.value = incoming.querySelector('[name="csrf"]').value;
      }
    }
    updateListState(list);
    if (anchor) {
      list.scrollTop += anchor.getBoundingClientRect().top - list.getBoundingClientRect().top - offset;
    } else {
      list.scrollTop = scroll;
    }
    if (focused && !list.contains(document.activeElement)) {
      byId(list === queue ? 'pending-title' : 'active-title').focus({preventScroll: true});
    }
  }

  async function refresh(manual = false) {
    if (actions || loading) return;
    const controller = new AbortController();
    loading = controller;
    try {
      const response = await fetch(refreshLink.href, {cache: 'no-store', signal: controller.signal});
      if (response.status === 403) {
        if (!controller.signal.aborted) location.assign(refreshLink.href);
        return;
      }
      if (!response.ok) throw new Error();
      const snapshot = new DOMParser().parseFromString(await response.text(), 'text/html');
      if (controller.signal.aborted) return;
      if (!snapshot.getElementById(queue.id)) throw new Error();
      for (const id of [queue.id, 'active-sessions', 'active-elevations']) syncList(byId(id), snapshot.getElementById(id));
      for (const id of ['authority-status', 'pending-count']) {
        const current = byId(id);
        const incoming = snapshot.getElementById(id);
        if (!current.isEqualNode(incoming)) current.replaceWith(incoming);
      }
      for (const button of filters) {
        const counter = button.querySelector('.filter-count');
        const incoming = snapshot.querySelector('[data-vault-filter="' + button.dataset.vaultFilter + '"] .filter-count');
        if (!counter.isEqualNode(incoming)) counter.replaceWith(incoming);
      }
      for (const incoming of Array.from(snapshot.getElementById(catalog.id).children)) {
        const current = byId(incoming.getAttribute('aria-labelledby')).closest('.catalog-item');
        const details = incoming.querySelector('details');
        if (details) details.open = current.querySelector('details')?.open ?? false;
        incoming.hidden = current.hidden;
        if (current.isEqualNode(incoming)) continue;
        const focusedLink = current.contains(document.activeElement) && document.activeElement.hash;
        current.replaceWith(incoming);
        if (focusedLink) {
          const link = Array.from(incoming.querySelectorAll('[data-queue-link]')).find(link => link.hash === focusedLink);
          (link || filters.find(button => button.dataset.vaultFilter === filter)).focus({preventScroll: true});
        }
      }
      const minutes = byId('ttl-minutes');
      const nextMinutes = snapshot.getElementById('ttl-minutes');
      if (Boolean(minutes) !== Boolean(nextMinutes)) {
        byId('vault-ttl').replaceChildren(...snapshot.getElementById('vault-ttl').childNodes);
        setupTtl();
      } else if (minutes) {
        if (minutes.defaultValue !== nextMinutes.defaultValue) {
          const edited = minutes === document.activeElement || minutes.value !== minutes.defaultValue;
          const value = minutes.value;
          minutes.defaultValue = nextMinutes.defaultValue;
          if (edited) minutes.value = value;
          minutes.dispatchEvent(new Event('input'));
        }
        minutes.form.elements.csrf.value = nextMinutes.form.elements.csrf.value;
      }
      updateTimers();
    } catch {
      if (manual && !controller.signal.aborted) toast('Panel gagal diperbarui. Coba lagi.', true);
    } finally {
      if (loading === controller) loading = null;
    }
  }

  refreshLink.addEventListener('click', event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    refresh(true);
  });
  setInterval(() => { if (!document.hidden) refresh(); }, 30000);

  function samePoint(event, point) {
    return Math.hypot(event.clientX - point.clientX, event.clientY - point.clientY) < 8;
  }

  document.addEventListener('pointermove', event => {
    if (guardedPoint && !samePoint(event, guardedPoint)) guardedPoint = null;
  });
  document.addEventListener('click', event => {
    if (!event.detail || !event.target.closest('#approval-queue .actions button')) return;
    if (collapsing || (guardedPoint && samePoint(event, guardedPoint)
        && (guardedPoint.pointerType !== 'touch' || performance.now() < guardedPoint.until))) {
      event.preventDefault();
      return;
    }
    pointer = event;
    setTimeout(() => { pointer = null; }, 0);
  }, true);

  document.addEventListener('submit', async event => {
    const form = event.target;
    const entry = form.closest('.entry');
    const list = entry?.parentElement;
    if (!list || ![queue.id, 'active-sessions', 'active-elevations'].includes(list.id)) return;
    event.preventDefault();
    if (entry.classList.contains('is-processing')) return;
    const origin = pointer?.target.closest('button') === event.submitter ? pointer : null;
    const body = new URLSearchParams(new FormData(form));
    const reference = body.get('request_id').slice(0, 8);
    const buttons = entry.querySelectorAll('button[type="submit"]');
    if (form.contains(document.activeElement)) entry.focus({preventScroll: true});
    entry.classList.add('is-processing');
    entry.setAttribute('aria-busy', 'true');
    for (const button of buttons) button.disabled = true;
    actions++;
    loading?.abort();
    loading = null;
    try {
      // Successful native POSTs redirect back to the panel. Refresh once all decisions settle.
      const response = await fetch(form.action, {method: 'POST', body, redirect: 'manual', cache: 'no-store'});
      if (response.type !== 'opaqueredirect') throw new Error();
      const label = form.action.endsWith('approve') ? 'Disetujui' : list === queue ? 'Ditolak' : 'Dicabut';
      toast(label + ' · ' + reference);
      if (list === queue) {
        collapsing++;
        entry.classList.add('is-collapsing');
        if (!reducedMotion.matches && entry.animate) {
          await entry.animate([
            {height: entry.getBoundingClientRect().height + 'px', opacity: 1},
            {height: 0, opacity: 0, paddingBlock: 0, borderBlockWidth: 0}
          ], {duration: 250, easing: 'ease-in-out', fill: 'forwards'}).finished.catch(() => {});
        }
        collapsing--;
        if (origin) guardedPoint = {
          clientX: origin.clientX, clientY: origin.clientY, pointerType: origin.pointerType,
          until: performance.now() + 400
        };
      }
      const focused = entry.contains(document.activeElement);
      entry.remove();
      updateListState(list);
      if (focused) byId(list === queue ? 'pending-title' : 'active-title').focus({preventScroll: true});
    } catch {
      toast('Aksi gagal · ' + reference + '. Status sedang diperbarui.', true);
      entry.classList.remove('is-processing');
      entry.removeAttribute('aria-busy');
      for (const button of buttons) button.disabled = false;
    } finally {
      actions--;
      if (!actions) refresh();
    }
  });

  function setupTtl() {
    const minutes = byId('ttl-minutes');
    if (!minutes) return;
    const error = byId('ttl-error');
    const steppers = Array.from(minutes.form.querySelectorAll('[data-ttl-step]'));
    const min = 15;
    const max = 30;
    function updateStepper() {
      const value = Number(minutes.value);
      const valid = minutes.validity.valid;
      error.hidden = valid;
      minutes.setAttribute('aria-invalid', String(!valid));
      for (const button of steppers) {
        const next = value + Number(button.dataset.ttlStep);
        button.disabled = valid && (next < min || next > max);
      }
    }
    for (const button of steppers) {
      button.hidden = false;
      button.addEventListener('click', () => {
        const value = Number(minutes.value);
        const next = Number.isInteger(value) && minutes.value !== ''
          ? Math.min(max, Math.max(min, value + Number(button.dataset.ttlStep))) : min;
        minutes.value = String(next);
        updateStepper();
      });
    }
    minutes.addEventListener('input', updateStepper);
    minutes.addEventListener('invalid', updateStepper);
    updateStepper();
  }

  function setupTheme() {
    const select = byId('vault-theme-select');
    if (!select) return;
    const THEME_KEY = 'control_access_theme';
    const VALID_THEMES = ['modern', 'old', 'cyberpunk', 'steampunk', 'solarpunk'];
    let transitionTimer;
    const apply = (value, animate = false) => {
      const next = value === 'fantasy' ? 'solarpunk' : (VALID_THEMES.includes(value) ? value : 'modern');
      const changed = document.documentElement.dataset.theme !== next;
      if (animate && changed && !reducedMotion.matches) {
        clearTimeout(transitionTimer);
        document.documentElement.classList.add('theme-transitioning');
        transitionTimer = setTimeout(() => {
          document.documentElement.classList.remove('theme-transitioning');
        }, 220);
      }
      document.documentElement.dataset.theme = next;
      if (select.value !== next) select.value = next;
      return next;
    };
    apply(document.documentElement.dataset.theme, false);
    select.addEventListener('change', () => {
      const next = apply(select.value, true);
      try { localStorage.setItem(THEME_KEY, next); } catch {}
    });
    window.addEventListener('storage', event => {
      if (event.key === THEME_KEY) apply(event.newValue, true);
    });
  }

  setupTheme();
  setupTtl();
  updateTimers();
  setInterval(updateTimers, 250);
})();
"""
_VAULT_SCRIPT_HASH = b64encode(sha256(_VAULT_PANEL_SCRIPT.encode()).digest()).decode("ascii")
_VAULT_THEME_INIT_HASH = b64encode(sha256(_VAULT_THEME_INIT_SCRIPT.encode()).digest()).decode("ascii")
_VAULT_PANEL_CSP = (
    _HEADERS["Content-Security-Policy"]
    + f"; script-src 'sha256-{_VAULT_SCRIPT_HASH}' 'sha256-{_VAULT_THEME_INIT_HASH}'; connect-src 'self'"
)

_VAULT_ICONS = {
    "check": '<path d="m4 12 5 5L20 6"/>',
    "stop": '<circle cx="12" cy="12" r="9"/><rect x="9" y="9" width="6" height="6" rx=".5"/>',
    "warning": '<path d="M12 3 2 21h20L12 3Zm0 6v5m0 3h.01"/>',
    "palette": '<path d="M12 3a9 9 0 1 0 0 18c1.1 0 2-.9 2-2 0-.5-.2-1-.5-1.3-.3-.4-.5-.8-.5-1.2 0-1.1.9-2 2-2h2.4a3.6 3.6 0 0 0 3.6-3.6C21 6.4 17 3 12 3Z"/><circle cx="7.5" cy="11.5" r="1"/><circle cx="10" cy="7.5" r="1"/><circle cx="14.5" cy="7.5" r="1"/>',
}

_SUMMARY_LABELS = {
    "app": ("AI Image Studio", {"auth": "Akun", "credits": "Kredit", "billing": "Billing"}),
    "bank": ("Celeste Bank", {"users": "Akun", "ledger": "Ledger"}),
    "work": ("Celeste Work", {"profiles": "Profil pekerja", "admins": "Admin"}),
}
_METRIC_LABELS = {
    "registered_accounts": "Akun terdaftar",
    "credit_accounts": "Akun kredit",
    "daily_balance_total": "Saldo harian",
    "bonus_balance_total": "Saldo bonus",
    "legacy_balance_total": "Saldo kredit lama",
    "invoices": "Total invoice",
    "paid_invoices": "Invoice lunas",
    "recorded_pending_checkouts": "Checkout menunggu",
    "blocked_accounts": "Akun diblokir",
    "unblocked_accounts": "Akun tanpa blokir",
    "ledger_accounts": "Akun di ledger",
    "worker_profiles": "Total profil pekerja",
    "suspended_workers": "Pekerja ditangguhkan",
    "admin_accounts": "Akun admin",
}
_ACTION_LABELS = {
    BANK_BLOCK: "Blokir", BANK_UNBLOCK: "Buka Blokir",
    WORK_SUSPEND: "Tangguhkan", WORK_RESTORE: "Pulihkan",
    APP_SUSPEND: "Tangguhkan", APP_RESTORE: "Pulihkan", APP_REVOKE: "Cabut Semua Sesi",
}
_APP_CONFIRMATIONS = {
    APP_SUSPEND: "Tangguhkan akses /app untuk {target}? Login dan penggunaan sesi akun ini akan ditolak.",
    APP_RESTORE: "Pulihkan akses /app untuk {target}? Sesi akun ini yang masih valid dapat dipakai kembali.",
    APP_REVOKE: "Cabut semua sesi /app untuk {target}? Pengguna harus login kembali.",
}
_FREEZE_CONFIRMATIONS = {FREEZE_ENABLE: "FREEZE", FREEZE_DISABLE: "UNFREEZE"}
_APP_FREEZE_CONFIRMATIONS = {APP_FREEZE_ENABLE: "FREEZE APP", APP_FREEZE_DISABLE: "UNFREEZE APP"}
_OVERRIDE_LABELS = {APP_CREDIT_OVERRIDE: "Override Kredit", APP_SUBSCRIPTION_OVERRIDE: "Override Langganan"}
_OVERRIDE_FIELDS = {APP_CREDIT_OVERRIDE: APP_CREDIT_POCKETS, APP_SUBSCRIPTION_OVERRIDE: APP_SUBSCRIPTION_FLAGS}


def _set_cookie(response, name, value, *, max_age=None):
    response.set_cookie(name, value, max_age=max_age, **_COOKIE_OPTIONS)


def _cookie(request, name):
    value = request.cookies.get(name, "")
    return value if _COOKIE_VALUE.fullmatch(value) else ""


def _denied(status=403):
    return PlainTextResponse(_DENIED, status)


def _same_host(request, host):
    return bool(request.client and request.client.host in _LOOPBACK and request.headers.getlist("host") == [host])


def _same_origin(request, host):
    return _same_host(request, host) and request.headers.getlist("origin") == [f"http://{host}"]


class BrowserAccessMiddleware:
    def __init__(self, app, *, host, prefix, vault_panel=None):
        self.app = app
        self.host = host
        self.prefix = prefix
        self.vault_panel = vault_panel

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        request = Request(scope) if scope["type"] == "http" else None
        path = re.sub(r"/+", "/", scope["path"]).lower()
        guarded = path == self.prefix.rstrip("/") or path.startswith(self.prefix)
        reserved_host = self.vault_panel is None and any(
            key == b"host" and value.partition(b":")[0].lower().rstrip(b".") == b"control.localhost"
            for key, value in scope["headers"]
        )
        if guarded or reserved_host:
            if request is None:
                return await send({"type": "websocket.close", "code": 1008})

            started = False

            async def protected_send(message):
                nonlocal started
                if message["type"] == "http.response.start":
                    started = True
                    headers = _HEADERS
                    if scope.get("state", {}).get("control_dashboard"):
                        headers = {**_HEADERS, "Content-Security-Policy": _DASHBOARD_CSP}
                    elif self.vault_panel is not None and scope.get("state", {}).get("vault_panel_document"):
                        headers = {**_HEADERS, "Content-Security-Policy": _VAULT_PANEL_CSP}
                    message["headers"] += [(key.lower().encode(), value.encode()) for key, value in headers.items()]
                await send(message)

            if (not guarded or not _same_host(request, self.host) or scope["query_string"]
                    or request.method not in ("GET", "POST")
                    or (request.method == "POST" and not _same_origin(request, self.host))):
                return await _denied()(scope, receive, protected_send)
            try:
                return await self.app(scope, receive, protected_send)
            except Exception as exc:
                _LOGGER.error("Operasi web Control Plane gagal (%s)", type(exc).__name__)
                if not started:
                    return await _denied(500)(scope, receive, protected_send)

        if self.vault_panel is not None and request is not None:
            scope.setdefault("state", {})["control_vault_panel"] = self.vault_panel
            if (path == "/" and request.method == "GET" and _same_host(request, self.host)
                    and not _cookie(request, VAULT_COOKIE)):
                cookie = Response()
                _set_cookie(cookie, VAULT_COOKIE, token_urlsafe(32))

                async def vault_root_send(message):
                    if message["type"] == "http.response.start" and message["status"] == 200:
                        message["headers"] += [(b"set-cookie", cookie.headers["set-cookie"].encode())]
                    await send(message)

                return await self.app(scope, receive, vault_root_send)
        return await self.app(scope, receive, send)


async def _form(request, *, max_fields=3, app_overrides=False, max_bytes=1024):
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
        return {}
    raw = bytearray()
    effective_max_bytes = 3072 if app_overrides else max_bytes
    try:
        async for chunk in request.stream():
            if len(raw) + len(chunk) > effective_max_bytes:
                return {}
            raw.extend(chunk)
        pairs = parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=8 if app_overrides else max_fields, errors="strict")
    except (ClientDisconnect, ValueError):
        return {}
    form = dict(pairs)
    if len(form) != len(pairs):
        return {}
    if app_overrides and form.get("capability") in (*APP_OVERRIDE_CAPABILITIES, BANK_BALANCE_ADJUST, WORK_COIN_ADJUST):
        return form
    return form if len(raw) <= effective_max_bytes and len(pairs) <= max_fields else {}


def _nonce(key, browser, purpose):
    return digest(key, f"{purpose}:{browser}".encode("ascii"), "sha256").hex()


def _csrf_valid(key, browser, purpose, form):
    supplied = form.get("csrf", "")
    return bool(browser and len(supplied) == 64 and supplied.isascii()
                and compare_digest(supplied, _nonce(key, browser, purpose)))


def _button(action, csrf, label, fields=""):
    return (f'<form method="post" action="{action}"><input type="hidden" name="csrf" value="{csrf}">'
            f'{fields}<button type="submit">{label}</button></form>')


_DASHBOARD_STYLE = """
  body:has(.dashboard) { --page: #f2f5f9; --ink: #16243a; --muted: #526179; --line: #dbe3ed; }
  .dashboard {
    max-width: none; margin: 0; padding: 0 0 2.5rem; font-size: .94rem;
    --top: #111d30; --top-muted: #bac9dd; --radius: .85rem;
    --danger-bg: #fff1e8; --danger-ink: #8c350d; --danger-line: #eabd9e;
    --restore-line: #a3d6bb;
  }
  .dashboard [hidden] { display: none !important; }
  .dashboard form { margin: 0; }
  .dashboard h2 { font-size: 1.35rem; line-height: 1.3; }
  .dashboard h3 { font-size: 1.05rem; margin: 0; }
  .dashboard p:last-child { margin-bottom: 0; }
  .dashboard button { font-size: .86rem; min-height: 2.45rem; }
  .dashboard button:hover:not(:disabled) { filter: brightness(.92); }
  .dashboard-shell { width: min(100% - 2rem, 82rem); margin-inline: auto; }
  .dashboard-header { background: var(--top); color: #f6f8ff; border-bottom: 1px solid #34445d; }
  .dashboard-header .dashboard-shell {
    display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: .6rem 1rem; padding-block: .8rem;
  }
  .dashboard-header h1 { margin: 0; align-self: center; font-size: clamp(1.14rem, 2.5vw, 1.45rem); }
  .dashboard-header h1 span { color: #9db2cd; font-weight: 400; }
  .dashboard-header :focus-visible { outline-color: #b9d6ff; }
  .dashboard-toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; }
  .dashboard #control-theme-select {
    max-width: 100%; min-height: 2.45rem; padding: .28rem .58rem;
    border-radius: .55rem; background: #1b2a42; border-color: #667993;
    color: #f3f7ff; font-size: .86rem; font-weight: 600; color-scheme: dark;
  }
  #summary-refresh button { background: #dbebff; color: #18385f; border-color: #dbebff; }
  #control-logout button { background: transparent; color: #f3f7ff; border-color: #667993; }
  .session-status { grid-column: 1 / -1; display: flex; flex-wrap: wrap; gap: .4rem 1rem;
    margin: 0; align-items: center; font-size: .82rem; }
  .session-status > div { display: flex; align-items: center; flex-wrap: wrap; gap: .3rem .45rem; }
  .session-status dt, .session-status small { color: var(--top-muted); }
  .session-status dd { margin: 0; }
  .session-status time, .session-status [data-elevation-seconds] { font-variant-numeric: tabular-nums; }
  .session-role, .session-elevation { border-radius: 1rem; background: #263750; }
  .session-role { display: inline-block; padding: .15rem .55rem; color: #e0eaff; }
  .session-elevation { padding: .15rem .5rem; }
  .dashboard-nav { background: var(--card); border-bottom: 1px solid var(--line); }
  #control-tabs { display: flex; gap: .2rem .65rem; overflow-x: auto; padding-block: .2rem; }
  #control-tabs:has(#tab-central-bank) { flex-wrap: wrap; }
  #control-tabs button {
    flex: none; white-space: nowrap; background: transparent; color: var(--muted);
    border: 0; border-bottom: 3px solid transparent; border-radius: .4rem .4rem 0 0;
  }
  #control-tabs button[aria-selected="true"] {
    background: var(--page); color: var(--accent); border-bottom-color: var(--accent);
  }
  #control-tabs button:focus-visible { outline-offset: -3px; }
  #shortcut-help { padding-block: .35rem; color: var(--muted); font-size: .8rem; }
  #shortcut-help summary { width: fit-content; cursor: pointer; }
  #shortcut-help p { margin: .35rem 0 0; }
  .daily-stats {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(11rem, 1fr)); gap: .5rem;
    margin: 0 0 1rem;
  }
  .daily-stats > div { padding: .55rem .75rem; background: var(--card); border: 1px solid var(--line);
    border-radius: .5rem; }
  .daily-stats dt { color: var(--muted); font-size: .8rem; }
  .daily-stats dd { margin: .2rem 0 0; font-size: 1.15rem; font-weight: 700; }
  .daily-stats dd, #cb-audit-count { font-variant-numeric: tabular-nums; }
  .cb-audit-controls { display: flex; flex-wrap: wrap; align-items: end; gap: .5rem .75rem; }
  .cb-audit-controls label { display: grid; gap: .25rem; flex: 1 1 11rem; min-width: 0; }
  .cb-audit-controls :is(input, select) { box-sizing: border-box; width: 100%; min-width: 0; }
  #cb-audit-count { margin: .3rem 0 .5rem; color: var(--muted); font-size: .85rem; }
  .dashboard-notices { display: flex; flex-wrap: wrap; gap: 0 1rem; color: var(--muted); font-size: .82rem; }
  .dashboard-notices p { margin: .6rem 0 0; }
  .dashboard-notices p:empty { margin: 0; }
  .dashboard-panel-content { padding-top: 1rem; }
  .dashboard-panel { border: 0; padding: 0; }
  .panel-heading { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: .25rem 1rem; margin-bottom: .85rem; }
  .panel-heading h2, .panel-heading p { margin: 0; }
  .panel-heading p, .source-note, .panel-note { color: var(--muted); }
  .portal-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: .85rem; }
  .freeze-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .85rem; }
  .portal-card, .dashboard-card {
    min-width: 0; padding: clamp(.85rem, 2vw, 1.25rem); background: var(--card);
    border: 1px solid var(--line); border-radius: var(--radius); box-shadow: 0 2px 5px #111d300a;
  }
  .portal-card + .dashboard-card, .app-kpis + .dashboard-card, .dashboard-card + .dashboard-card, .freeze-grid + .dashboard-card { margin-top: .85rem; }
  .freeze-grid > .dashboard-card + .dashboard-card { margin-top: 0; }
  .card-heading, .source-title { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .35rem; }
  .card-heading h3 { font-size: 1.1rem; }
  .portal-path { color: var(--accent); background: var(--page); border-radius: .35rem; padding: .15rem .45rem; }
  .source { margin-top: .9rem; padding: .8rem 0 0; }
  .source-title h4 { margin: 0; font-size: .88rem; }
  .availability {
    display: inline-flex; align-items: center; gap: .32rem; padding: .18rem .55rem;
    border-radius: 1rem; font-size: .74rem; font-weight: 700; white-space: nowrap;
  }
  .availability::before { content: ""; width: .4rem; height: .4rem; border-radius: 50%; background: currentColor; }
  .availability-ok { background: var(--ok-bg); color: var(--ok-ink); }
  .availability-unavailable { background: var(--down-bg); color: var(--down-ink); }
  .availability-danger { background: #fee2e2; color: #7f1d1d; }
  .availability-neutral { background: var(--page); color: var(--muted); }
  .metrics { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .5rem; margin: .6rem 0 0; }
  .metrics div { padding: .55rem .65rem; background: var(--page); border-radius: .5rem; }
  .metrics dt { font-size: .78rem; color: var(--muted); }
  .metrics dd { margin: .12rem 0 0; font-size: 1.3rem; font-weight: 700; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
  .source-note { margin: .5rem 0 0; font-size: .85rem; }
  .app-kpis { margin-bottom: .85rem; }
  .table-tools { display: flex; flex-wrap: wrap; align-items: end; gap: .6rem; margin: .85rem 0; }
  .table-tools label { display: grid; gap: .25rem; font-size: .84rem; color: var(--muted); }
  .dashboard input, .dashboard select {
    min-width: 0; color: var(--ink); background: var(--card); border: 1px solid var(--line);
    border-radius: .45rem; font-size: .9rem;
  }
  .table-tools input { width: min(100%, 21rem); }
  .table-tools label:first-child { flex: 1 1 14rem; }
  .table-scroll { overflow-x: auto; border: 1px solid var(--line); border-radius: .65rem; }
  .account-table { width: 100%; border-collapse: collapse; text-align: left; }
  .account-table th, .account-table td { padding: .62rem .72rem; border-bottom: 1px solid var(--line); }
  .account-table thead th { background: var(--page); color: var(--muted); font-size: .8rem; }
  .account-table tr:last-child > td, .account-table tr:last-child > th[scope="row"] { border-bottom: 0; }
  .account-table th[scope="row"] { width: 48%; }
  .trial-table th[scope="row"] { width: auto; }
  .override-table th[scope="row"] { width: auto; }
  .bank-session-table th[scope="row"] { width: auto; }
  .bank-session-table td { font-variant-numeric: tabular-nums; }
  #bank-sessions .panel-note, #bank-reconcile .panel-note, #bank-balance .panel-note, #work-sessions .panel-note, #work-shop-recovery .panel-note, #work-admin-sessions .panel-note { margin: .65rem 0; }
  .bank-reconcile-section + .bank-reconcile-section { margin-top: 1rem; }
  .bank-reconcile-section h4 { margin: 0 0 .5rem; font-size: .95rem; }
  .bank-reconcile-table th[scope="row"], .bank-balance-table th[scope="row"], .work-session-table th[scope="row"], .work-admin-session-table th[scope="row"] { width: auto; }
  .bank-reconcile-table td, .bank-balance-table td { font-variant-numeric: tabular-nums; white-space: nowrap; }
  .work-session-table td, .work-admin-session-table td { font-variant-numeric: tabular-nums; }
  .tier-badge {
    display: inline-block; padding: .13rem .48rem; border: 1px solid var(--line);
    border-radius: .35rem; color: var(--accent); font-size: .74rem; font-weight: 700; white-space: nowrap;
  }
  .override-scopes { display: flex; flex-wrap: wrap; gap: .8rem 1.5rem; margin: .65rem 0; }
  .override-scopes form { margin-top: .4rem; }
  #override-details, #override-details fieldset, #bank-session-details, #bank-reconcile-details, #bank-balance-details, #work-session-details, #work-shop-details, #work-admin-session-details, #work-economy-details, #bank-freeze-details, #work-freeze-details {
    border: 0; padding: 0; margin: 0 0 .65rem; min-width: 0; flex: 1 0 100%;
  }
  .bank-balance-field, .work-coin-field { display: grid; gap: .25rem; margin: 0 0 .65rem; font-size: .88rem; }
  .bank-balance-field input, .work-coin-field :is(input, select) { width: 100%; max-width: 100%; }
  .balance-preview {
    display: flex; flex-wrap: wrap; align-items: center; gap: .4rem .6rem;
    padding: .55rem .7rem; margin: 0 0 .75rem; background: var(--page);
    border: 1px solid var(--line); border-radius: .5rem; font-size: .88rem;
    font-variant-numeric: tabular-nums;
  }
  .balance-preview strong { color: var(--ink); }
  .work-economy-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 11rem), 1fr)); gap: .75rem; margin: .85rem 0; }
  .work-economy-grid label { display: grid; min-width: 0; gap: .25rem; font-size: .88rem; }
  .work-economy-grid input { width: 100%; }
  .work-economy-grid dt { color: var(--muted); font-size: .82rem; }
  .work-economy-grid dd { margin: .2rem 0 0; font-weight: 700; overflow-wrap: anywhere; }
  .work-economy-preview { overflow-wrap: anywhere; }
  .work-economy-split {
    display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.05fr);
    gap: 1rem; align-items: start; margin-top: .85rem;
  }
  .work-economy-left { display: grid; gap: .75rem; min-width: 0; }
  #work-economy-form .work-economy-grid { margin: 0 0 .7rem; gap: .6rem .65rem; }
  #work-economy-form .work-economy-grid label { align-content: space-between; font-size: .82rem; }
  #work-economy-form .work-economy-preview { margin-bottom: .65rem; font-size: .84rem; }
  .work-economy-preview strong { white-space: nowrap; }
  .economy-gauge-card, .economy-status-strip, .work-economy-guide {
    --guide-bg: #101827; --guide-surface: #1a2538; --guide-line: #3d4d65;
    --guide-ink: #edf3fc; --guide-muted: #b5c3d8; --guide-accent: #b0caff;
    --guide-ok-bg: #214438; --guide-ok-ink: #c6f6db; --guide-ok-line: #477b66;
    --guide-warn-bg: #3f3112; --guide-warn-ink: #fef08a; --guide-warn-line: #eab308;
    --guide-high-bg: #563420; --guide-high-ink: #ffe1c8; --guide-high-line: #94634a;
    --guide-danger-bg: #451a1a; --guide-danger-ink: #fecaca; --guide-danger-line: #ef4444;
    background: var(--guide-bg); color: var(--guide-ink); border: 1px solid var(--guide-line);
    border-radius: .7rem; min-width: 0; overflow-wrap: anywhere;
  }
  .economy-gauge-card { padding: .7rem .85rem; display: grid; gap: .4rem; }
  .gauge-header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .3rem .6rem; }
  .gauge-header h4 { margin: 0; font-size: .84rem; color: var(--guide-ink); }
  .gauge-legend { display: flex; flex-wrap: wrap; align-items: center; gap: .4rem .6rem; font-size: .72rem; color: var(--guide-muted); }
  .gauge-overlap-note {
    padding: .04rem .36rem; border-radius: .35rem;
    background: var(--guide-surface); border: 1px solid var(--guide-line);
    color: var(--guide-accent); font-size: .68rem; font-weight: 600; white-space: nowrap;
  }
  .gauge-dot { display: inline-block; width: .48rem; height: .48rem; border-radius: 50%; margin-right: .22rem; vertical-align: middle; }
  .gauge-dot-before { background: #94a3b8; border: 1.5px solid #e2e8f0; }
  .gauge-dot-after { background: #38bdf8; border: 1.5px solid #f0f9ff; }
  .economy-gauge-svg { width: 100%; height: auto; display: block; }
  .gauge-zones { display: flex; flex-wrap: wrap; justify-content: space-between; gap: .2rem .5rem; font-size: .7rem; color: var(--guide-muted); }
  .gauge-zones span[data-zone="kritis"] { color: var(--guide-danger-ink); }
  .gauge-zones span[data-zone="tinggi"] { color: var(--guide-high-ink); }
  .gauge-zones span[data-zone="moderat"] { color: var(--guide-warn-ink); }
  .gauge-zones span[data-zone="rendah"] { color: var(--guide-ok-ink); }
  .economy-status-strip { display: flex; flex-wrap: wrap; gap: .42rem; padding: .62rem .72rem; }
  .status-chip {
    display: inline-flex; align-items: center; gap: .3rem; padding: .2rem .52rem;
    border-radius: 1rem; font-size: .75rem; font-weight: 600;
    border: 1px solid var(--guide-line); background: var(--guide-surface); color: var(--guide-ink);
    font-variant-numeric: tabular-nums; max-width: 100%; white-space: nowrap;
  }
  .status-chip svg { width: .85rem; height: .85rem; flex: none; }
  .status-chip[data-chip-tone="danger"] { background: var(--guide-danger-bg); border-color: var(--guide-danger-line); color: var(--guide-danger-ink); }
  .status-chip[data-chip-tone="warn"] { background: var(--guide-warn-bg); border-color: var(--guide-warn-line); color: var(--guide-warn-ink); }
  .status-chip[data-chip-tone="ok"] { background: var(--guide-ok-bg); border-color: var(--guide-ok-line); color: var(--guide-ok-ink); }
  .work-economy-guide { padding: .8rem .9rem; display: grid; gap: .62rem; font-size: .82rem; }
  .work-economy-guide code { color: var(--guide-accent); }
  .guide-header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .3rem .5rem; }
  .guide-header h4 { margin: 0; font-size: .92rem; color: var(--guide-ink); }
  .guide-tag, .guide-mode-pill {
    font-size: .71rem; padding: .12rem .48rem; border-radius: 1rem;
    background: var(--guide-surface); border: 1px solid var(--guide-line); color: var(--guide-muted); white-space: nowrap;
  }
  .guide-kpi-row, .guide-flow-row { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .55rem; min-width: 0; }
  .guide-kpi-card, .guide-flow-card {
    padding: .58rem .68rem; border-radius: .58rem; background: var(--guide-surface);
    border: 1px solid var(--guide-line); display: grid; gap: .24rem; min-width: 0;
    font-variant-numeric: tabular-nums;
  }
  .guide-card-label { font-size: .72rem; color: var(--guide-muted); }
  .guide-kpi-val { display: flex; flex-wrap: wrap; align-items: center; gap: .26rem; font-size: .92rem; font-weight: 700; color: var(--guide-ink); }
  .guide-kpi-val > span, .guide-kpi-val > strong, .guide-delta, .guide-surplus { white-space: nowrap; }
  .guide-delta { font-size: .74rem; font-weight: 600; color: var(--guide-muted); }
  .guide-delta[data-delta-tone="up"] { color: var(--guide-ok-ink); }
  .guide-delta[data-delta-tone="down"] { color: var(--guide-danger-ink); }
  .guide-surplus { font-size: .73rem; font-weight: 600; color: var(--guide-muted); }
  .guide-surplus[data-surplus-tone="ok"] { color: var(--guide-ok-ink); }
  .guide-surplus[data-surplus-tone="danger"] { color: var(--guide-danger-ink); }
  .guide-flow-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .25rem; }
  .guide-flow-tag { font-size: .71rem; font-weight: 700; letter-spacing: .03em; color: var(--guide-accent); }
  .guide-flow-warn {
    display: inline-flex; align-items: center; gap: .2rem; padding: .06rem .35rem;
    border-radius: .35rem; background: var(--guide-warn-bg); border: 1px solid var(--guide-warn-line);
    color: var(--guide-warn-ink); font-size: .68rem; font-weight: 700;
  }
  .guide-flow-warn svg { width: .72rem; height: .72rem; flex: none; }
  .guide-flow-track { display: flex; flex-wrap: wrap; align-items: center; gap: .25rem .32rem; font-size: .79rem; color: var(--guide-ink); }
  .guide-flow-track > span, .guide-flow-track strong { white-space: nowrap; }
  .guide-flow-track svg { width: .9rem; height: .9rem; flex: none; color: var(--guide-accent); }
  .guide-flow-sub { font-size: .72rem; color: var(--guide-muted); }
  .guide-matrix-card {
    padding: .58rem .68rem; border-radius: .58rem; background: var(--guide-surface);
    border: 1px solid var(--guide-line); display: grid; gap: .4rem; min-width: 0;
  }
  .guide-matrix-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .25rem .45rem; }
  .guide-matrix-head h5 { margin: 0; font-size: .8rem; color: var(--guide-accent); }
  .guide-matrix-head small { color: var(--guide-muted); font-size: .7rem; }
  .guide-matrix { width: 100%; border-collapse: collapse; table-layout: fixed; font-size: .76rem; font-variant-numeric: tabular-nums; }
  .guide-matrix th, .guide-matrix td {
    padding: .34rem .26rem; border-bottom: 1px solid var(--guide-line);
    text-align: left; vertical-align: middle; overflow-wrap: break-word;
  }
  .guide-matrix thead th { color: var(--guide-muted); font-size: .7rem; font-weight: 600; }
  .guide-matrix th:nth-child(1), .guide-matrix td:nth-child(1) { width: 28%; }
  .guide-matrix th:nth-child(2), .guide-matrix td:nth-child(2) { width: 28%; }
  .guide-matrix th:nth-child(3), .guide-matrix td:nth-child(3) { width: 20%; color: var(--guide-muted); }
  .guide-matrix th:nth-child(4), .guide-matrix td:nth-child(4) { width: 24%; }
  .guide-matrix td[data-matrix-current] { white-space: nowrap; overflow-wrap: normal; }
  .guide-matrix tbody tr:last-child td, .guide-matrix tbody tr:last-child th { border-bottom: 0; }
  .guide-matrix tbody tr.is-active { background: #1e314e; }
  .guide-matrix tbody th { color: var(--guide-ink); font-weight: 600; }
  .guide-status-chip {
    display: inline-block; padding: .08rem .38rem; border-radius: .35rem;
    font-size: .69rem; font-weight: 700; border: 1px solid var(--guide-line); white-space: nowrap;
  }
  .status-ideal { background: var(--guide-ok-bg); color: var(--guide-ok-ink); border-color: var(--guide-ok-line); }
  .status-tighten { background: var(--guide-warn-bg); color: var(--guide-warn-ink); border-color: var(--guide-warn-line); }
  .status-risky { background: var(--guide-danger-bg); color: var(--guide-danger-ink); border-color: var(--guide-danger-line); }
  .guide-impact-bar {
    display: flex; flex-wrap: wrap; align-items: center; gap: .2rem .42rem;
    padding: .42rem .58rem; border-radius: .45rem; background: var(--guide-bg);
    border: 1px solid var(--guide-line); font-size: .74rem; color: var(--guide-muted);
  }
  .guide-impact-bar strong { color: var(--guide-ink); }
  .guide-impact-bar b { color: var(--guide-accent); }
  .guide-risk-badge {
    display: inline-block; padding: .1rem .42rem; border-radius: .35rem;
    font-size: .72rem; font-weight: 700; border: 1px solid var(--guide-line);
  }
  .guide-risk-low { background: var(--guide-ok-bg); color: var(--guide-ok-ink); border-color: var(--guide-ok-line); }
  .guide-risk-moderate { background: var(--guide-warn-bg); color: var(--guide-warn-ink); border-color: var(--guide-warn-line); }
  .guide-risk-high { background: var(--guide-high-bg); color: var(--guide-high-ink); border-color: var(--guide-high-line); }
  .guide-risk-critical { background: var(--guide-danger-bg); color: var(--guide-danger-ink); border-color: var(--guide-danger-line); }
  .work-economy-trend {
    --trend-bg: #101827; --trend-surface: #1a2538; --trend-line: #3d4d65;
    --trend-ink: #edf3fc; --trend-muted: #b5c3d8; --trend-accent: #38bdf8;
    --trend-warn: #f59e0b; --trend-ok: #22c55e; --trend-danger: #ef4444;
    margin-top: 1rem; padding: .85rem .95rem; border-radius: .7rem;
    background: var(--trend-bg); color: var(--trend-ink); border: 1px solid var(--trend-line);
    display: grid; gap: .7rem; min-width: 0; overflow-wrap: anywhere;
  }
  .trend-header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .5rem .75rem; }
  .trend-header-title { display: flex; flex-wrap: wrap; align-items: center; gap: .4rem .55rem; min-width: 0; }
  .trend-header h4 { margin: 0; font-size: .92rem; color: var(--trend-ink); }
  .trend-count-pill {
    font-size: .72rem; padding: .12rem .5rem; border-radius: 1rem;
    background: var(--trend-surface); border: 1px solid var(--trend-line);
    color: var(--trend-muted); white-space: nowrap; font-variant-numeric: tabular-nums;
  }
  #work-economy-snapshot-form { margin: 0; }
  .trend-save-btn {
    background: var(--trend-surface); color: var(--trend-ink);
    border: 1px solid #4f7cc8; border-radius: .5rem; padding: .38rem .75rem;
    font-size: .82rem; font-weight: 600; cursor: pointer; white-space: nowrap;
  }
  .trend-save-btn:hover:not(:disabled) { background: #223451; }
  .trend-save-btn:disabled { opacity: .55; cursor: not-allowed; }
  .trend-empty, .trend-unavailable {
    margin: 0; padding: .75rem .85rem; border-radius: .55rem;
    background: var(--trend-surface); border: 1px dashed var(--trend-line);
    color: var(--trend-muted); font-size: .84rem;
  }
  .trend-chart-wrap {
    padding: .55rem .65rem; border-radius: .55rem;
    background: var(--trend-surface); border: 1px solid var(--trend-line); min-width: 0;
  }
  .economy-trend-svg { width: 100%; max-width: 100%; height: auto; display: block; }
  .trend-single-note { margin: .4rem 0 0; font-size: .76rem; color: var(--trend-muted); }
  .trend-legend {
    display: flex; flex-wrap: wrap; align-items: center; gap: .35rem .85rem;
    margin-top: .45rem; font-size: .72rem; color: var(--trend-muted);
  }
  .trend-legend-item { display: inline-flex; align-items: center; gap: .3rem; white-space: nowrap; }
  .trend-kr-note { white-space: normal; }
  .trend-swatch-line { display: inline-block; width: .85rem; height: 2px; background: var(--trend-accent); border-radius: 1px; }
  .trend-swatch-na {
    display: inline-block; width: .52rem; height: .52rem;
    border: 1.5px solid #cbd5e1; background: var(--trend-bg); transform: rotate(45deg);
  }
  .trend-swatch-ver { display: inline-block; width: .85rem; height: 0; border-top: 2px dashed var(--trend-warn); }
  .trend-table-wrap { width: 100%; max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
  .trend-table {
    width: 100%; border-collapse: collapse; font-size: .78rem;
    font-variant-numeric: tabular-nums; background: var(--trend-surface);
    border: 1px solid var(--trend-line); border-radius: .55rem; overflow: hidden;
  }
  .trend-table th, .trend-table td {
    padding: .42rem .55rem; border-bottom: 1px solid var(--trend-line);
    text-align: left; vertical-align: middle;
  }
  .trend-table thead th { color: var(--trend-muted); font-size: .72rem; font-weight: 600; white-space: nowrap; }
  .trend-table tbody tr:last-child td, .trend-table tbody tr:last-child th { border-bottom: 0; }
  .trend-table tbody th { color: var(--trend-ink); font-weight: 600; white-space: nowrap; }
  .trend-num { white-space: nowrap; font-variant-numeric: tabular-nums; }
  .trend-ver-badge {
    display: inline-block; margin-left: .3rem; padding: .05rem .34rem; border-radius: .35rem;
    background: #3f3112; border: 1px solid #eab308; color: #fef08a;
    font-size: .66rem; font-weight: 700; white-space: nowrap;
  }
  .trend-na-pill {
    display: inline-block; padding: .05rem .36rem; border-radius: .35rem;
    background: var(--trend-bg); border: 1px dashed #64748b; color: #cbd5e1;
    font-size: .71rem; white-space: nowrap;
  }
  #override-details label { display: block; margin-bottom: .45rem; }
  #override-details input, #override-details select { max-width: 100%; }
  .scope-options { display: grid; gap: .5rem; margin: .5rem 0 .75rem; }
  .scope-option {
    display: flex; align-items: flex-start; gap: .55rem; padding: .6rem .7rem;
    border: 1px solid var(--line); border-radius: .55rem; background: var(--page); cursor: pointer;
  }
  .scope-option input { margin-top: .2rem; flex: none; }
  .scope-option span { display: grid; gap: .12rem; }
  .scope-option small { color: var(--muted); font-size: .82rem; }
  .impact-callout {
    display: grid; gap: .35rem; padding: .7rem .8rem; margin: 0 0 .75rem;
    border-radius: .55rem; border: 1px solid; font-size: .86rem;
  }
  .impact-callout p { margin: 0; }
  .impact-heading { display: flex; align-items: center; gap: .45rem; }
  .impact-callout svg { width: 1.1rem; height: 1.1rem; flex: none; }
  .impact-warning { background: #fef9c3; border-color: #ca8a04; color: #713f12; }
  .impact-danger { background: #fee2e2; border-color: #dc2626; color: #7f1d1d; }
  .impact-restore { background: var(--ok-bg); border-color: var(--restore-line); color: var(--ok-ink); }
  .bank-confirm-label { display: grid; gap: .3rem; font-size: .88rem; }
  .bank-confirm-label input { width: 100%; max-width: 100%; }
  .bank-freeze-actions, .work-freeze-actions { display: flex; flex-wrap: wrap; gap: .5rem; }
  .confirm-check { display: flex; align-items: flex-start; gap: .5rem; font-size: .88rem; cursor: pointer; }
  .confirm-check input { margin-top: .2rem; flex: none; }
  #action-confirm button:disabled { opacity: .55; cursor: not-allowed; }
  #trial-reconcile .panel-note { margin: .65rem 0; }
  .account-table tbody tr:hover { background: var(--page); }
  .account-user { display: flex; align-items: center; gap: .55rem; overflow-wrap: anywhere; }
  .avatar {
    display: grid; place-items: center; flex: 0 0 1.8rem; height: 1.8rem; border-radius: .5rem;
    color: var(--accent); background: var(--page); font: 700 .7rem system-ui, sans-serif;
  }
  .row-actions { display: flex; flex-wrap: wrap; gap: .4rem; }
  .row-actions button { min-height: 2.1rem; padding: .32rem .55rem; }
  .dashboard .action-danger { background: var(--danger-bg); color: var(--danger-ink); border-color: var(--danger-line); }
  .dashboard .action-restore { background: var(--ok-bg); color: var(--ok-ink); border-color: var(--restore-line); }
  .dashboard .action-neutral { background: var(--card); color: var(--ink); border-color: var(--line); }
  .filter-empty { text-align: center; color: var(--muted); }
  .freeze-controls { display: flex; flex-direction: column; }
  .freeze-controls > form, .bank-freeze-actions, .work-freeze-actions { margin-top: auto; }
  .freeze-controls form { display: flex; flex-wrap: wrap; align-items: end; gap: .65rem; }
  .freeze-controls label { display: grid; min-width: 0; max-width: 100%; gap: .25rem; }
  .freeze-controls input { max-width: 100%; }
  .freeze-controls p { margin: .65rem 0 .85rem; }
  #action-confirm {
    width: min(28rem, 100% - 2rem); padding: 1.35rem; border: 1px solid var(--line);
    border-radius: var(--radius); background: var(--card); color: var(--ink);
    box-shadow: 0 1rem 3rem #10182744;
  }
  #action-confirm::backdrop { background: #0a1528a6; }
  #action-confirm form { display: flex; flex-wrap: wrap; justify-content: end; gap: .5rem; }
  .cb-panel { display: grid; grid-template-columns: minmax(0, 1fr); gap: 1.05rem; margin-top: 1rem; font-variant-numeric: tabular-nums; }
  .cb-header {
    display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between;
    gap: .55rem .9rem; padding-bottom: .75rem; border-bottom: 1px solid var(--line);
  }
  .cb-header h3 { margin: 0; font-size: 1.1rem; letter-spacing: -.01em; }
  .cb-header-badges { display: flex; flex-wrap: wrap; gap: .42rem; align-items: center; }
  .cb-subtext { margin: .22rem 0 0; font-size: .82rem; color: var(--muted); }
  .cb-badge {
    display: inline-flex; align-items: center; gap: .25rem; padding: .2rem .6rem; border-radius: 999px;
    font-size: .74rem; font-weight: 700; border: 1px solid var(--line); white-space: nowrap;
  }
  .cb-badge-ok { background: #def5e9; color: #135237; border-color: #96d2b2; }
  .cb-badge-err { background: #fee2e2; color: #991b1b; border-color: #fca5a5; }
  .cb-badge-warn { background: #fef3c7; color: #92400e; border-color: #f59e0b; }
  .cb-badge-muted { background: #f1f5f9; color: #475569; border-color: #cbd5e1; }
  .cb-interest-reminder {
    display: grid; gap: .55rem; padding: .75rem .9rem; border: 1px solid var(--line);
    border-radius: .65rem; background: var(--card); font-variant-numeric: tabular-nums;
  }
  .cb-interest-reminder[data-tone="warn"] { background: #fffbeb; border-color: #f59e0b; }
  .cb-interest-reminder[data-tone="err"] { background: #fef2f2; border-color: #fca5a5; }
  .cb-interest-reminder h4, .cb-interest-reminder p { margin: 0; }
  .cb-interest-targets { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .5rem 1rem; }
  .cb-interest-target { display: grid; justify-items: start; align-content: start; gap: .35rem; }
  .cb-interest-shortcuts { display: flex; flex-wrap: wrap; gap: .35rem; }
  .daily-stats dd.cb-interest-daily { display: grid; gap: .25rem; font-size: .82rem; }
  .cb-interest-daily .cb-badge, .cb-interest-target .cb-badge { white-space: normal; overflow-wrap: anywhere; }
  .cb-alert-danger {
    padding: .75rem .9rem; border-radius: .65rem; border: 1px solid #ef4444;
    background: #fee2e2; color: #7f1d1d; font-size: .84rem; display: grid; gap: .3rem;
  }
  .cb-alert-danger strong { font-size: .88rem; }
  .cb-alert-danger ul { margin: 0; padding-left: 1.2rem; }
  .cb-pill {
    display: inline-flex; align-items: center; padding: .14rem .5rem; border-radius: 999px;
    font-size: .73rem; font-weight: 700; border: 1px solid transparent; white-space: nowrap;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  .cb-pill-bank { background: #e0f2fe; color: #0369a1; border-color: #7dd3fc; }
  .cb-pill-work { background: #fef3c7; color: #b45309; border-color: #fcd34d; }
  .cb-pill-neutral { background: #f1f5f9; color: #475569; border-color: #cbd5e1; }
  .cb-kpi-strip { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: .7rem; }
  .cb-kpi-card {
    padding: .78rem .9rem; border-radius: .65rem; border: 1px solid var(--line);
    border-top: 3px solid #64748b; background: var(--card, #fff);
    display: grid; gap: .2rem; min-width: 0;
  }
  .cb-kpi-bank { border-top-color: #38bdf8; }
  .cb-kpi-work { border-top-color: #f59e0b; }
  .cb-kpi-label { font-size: .75rem; font-weight: 600; color: var(--muted); }
  .cb-kpi-value {
    font-size: 1.08rem; font-weight: 800; color: var(--ink);
    font-variant-numeric: tabular-nums; overflow-wrap: anywhere;
  }
  .cb-kpi-sub { font-size: .74rem; color: var(--muted); font-variant-numeric: tabular-nums; }
  .cb-workspaces, .cb-valuation-grid, .cb-policy-grid {
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .85rem;
  }
  .cb-workspace {
    padding: .95rem 1rem; border-radius: .7rem; border: 1px solid var(--line);
    background: var(--card, #fff); display: grid; gap: .85rem; min-width: 0;
    align-content: start;
  }
  .cb-workspace-bank { border-top: 3px solid #38bdf8; }
  .cb-workspace-work { border-top: 3px solid #f59e0b; }
  .cb-workspace-head {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: .4rem; padding-bottom: .5rem; border-bottom: 1px solid var(--line);
  }
  .cb-workspace-title { display: inline-flex; align-items: center; gap: .48rem; margin: 0; font-size: .97rem; }
  .cb-book-card, .cb-form-card {
    padding: .85rem .95rem; border-radius: .65rem; border: 1px solid var(--line);
    background: var(--card, #fff); display: grid; gap: .55rem; min-width: 0; align-content: start;
  }
  .cb-book-card h4, .cb-form-card h4 { margin: 0; font-size: .93rem; }
  .cb-card-pending-active { border-color: #f59e0b; background: #fffbeb; }
  .cb-kv { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .5rem .7rem; margin: 0; }
  .cb-kv div { min-width: 0; padding: .35rem .5rem; border-radius: .45rem; background: var(--page); }
  .cb-kv dt { font-size: .74rem; color: var(--muted); }
  .cb-kv dd {
    margin: .12rem 0 0; font-weight: 700; font-size: .9rem;
    overflow-wrap: anywhere; font-variant-numeric: tabular-nums;
  }
  .cb-kv .cb-due-alert { background: #fef3c7; border: 1px solid #f59e0b; }
  .cb-kv .cb-due-alert dd { color: #b45309; }
  .cb-kv .cb-due-zero dd { color: var(--muted); font-weight: 600; }
  .cb-ops-box {
    display: grid; gap: .6rem; padding-top: .65rem; border-top: 1px dashed var(--line);
  }
  .cb-ops-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .45rem; }
  .cb-ops-title { margin: 0; font-size: .84rem; font-weight: 700; color: var(--muted); }
  .cb-op-tabs {
    display: inline-flex; gap: .2rem; padding: .18rem; border-radius: .5rem;
    background: var(--page); border: 1px solid var(--line);
  }
  .dashboard .cb-op-tab {
    min-height: 0; padding: .28rem .62rem; border: 0; border-radius: .38rem;
    background: transparent; color: var(--muted); font-size: .78rem; font-weight: 600;
    cursor: pointer; white-space: nowrap;
  }
  .dashboard .cb-op-tab-bank[aria-selected="true"] { background: #0369a1; color: #fff; }
  .dashboard .cb-op-tab-work[aria-selected="true"] { background: #f59e0b; color: #271a05; }
  .cb-op-panel { display: grid; gap: .5rem; }
  .cb-op-panel[hidden] { display: none; }
  .cb-policy-section { display: grid; gap: .65rem; padding-top: .25rem; }
  .cb-section-heading {
    display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between;
    gap: .3rem .6rem; border-bottom: 1px solid var(--line); padding-bottom: .38rem;
  }
  .cb-section-heading h4 { margin: 0; font-size: .96rem; letter-spacing: -.01em; }
  .cb-form { display: grid; gap: .55rem; }
  .cb-form-row { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .55rem; }
  .cb-form label { display: grid; gap: .22rem; font-size: .8rem; color: var(--muted); min-width: 0; }
  .cb-form input, .cb-form select { width: 100%; min-width: 0; font-variant-numeric: tabular-nums; }
  .cb-bps-note { font-size: .73rem; font-weight: 600; color: var(--muted); margin-left: .25rem; }
  .cb-hint { margin: 0; font-size: .77rem; color: var(--muted); }
  .cb-warning {
    margin: 0; padding: .48rem .65rem; border-radius: .48rem; font-size: .8rem; font-weight: 600;
    background: #fef3c7; border: 1px solid #f59e0b; color: #78350f;
  }
  .cb-result {
    margin: 0; padding: .5rem .72rem; border-radius: .5rem; font-size: .84rem;
    border: 1px solid var(--line); background: #f8fafc; color: var(--ink); min-height: 1.2rem;
  }
  .cb-result:empty { display: none; }
  .cb-result[data-tone="ok"] { background: #def5e9; border-color: #96d2b2; color: #135237; }
  .cb-result[data-tone="err"] { background: #fee2e2; border-color: #fca5a5; color: #991b1b; }
  .dashboard .cb-btn {
    border-radius: .48rem; padding: .46rem .85rem; font-size: .84rem; font-weight: 700;
    border: 1px solid transparent; cursor: pointer; transition: background-color .12s ease, border-color .12s ease;
  }
  .dashboard .cb-btn:disabled { opacity: .52; cursor: not-allowed; }
  .dashboard .cb-btn-bank { background: #0369a1; color: #fff; border-color: #0369a1; }
  .dashboard .cb-btn-bank:hover:not(:disabled) { background: #075985; }
  .dashboard .cb-btn-work { background: #f59e0b; color: #271a05; border-color: #d97706; }
  .dashboard .cb-btn-work:hover:not(:disabled) { background: #fbbf24; }
  .dashboard .cb-btn-policy { background: #334155; color: #fff; border-color: #1e293b; }
  .dashboard .cb-btn-policy:hover:not(:disabled) { background: #1e293b; }
  .cb-history-panel { display: grid; gap: .65rem; padding-top: .25rem; }
  .cb-tabs {
    display: flex; gap: .25rem; overflow-x: auto; -webkit-overflow-scrolling: touch;
    border-bottom: 1px solid var(--line); padding-bottom: 0;
  }
  .dashboard .cb-tab {
    display: inline-flex; align-items: center; gap: .4rem; min-height: 0;
    padding: .5rem .8rem; border: 0; border-bottom: 2px solid transparent; border-radius: .45rem .45rem 0 0;
    background: transparent; color: var(--muted); font-size: .83rem; font-weight: 600;
    cursor: pointer; white-space: nowrap;
  }
  .dashboard .cb-tab:hover { color: var(--ink); background: var(--page); }
  .dashboard .cb-tab[aria-selected="true"] {
    color: var(--accent); border-bottom-color: var(--accent); background: var(--page);
  }
  .cb-tab-count {
    display: inline-flex; align-items: center; justify-content: center;
    min-width: 1.25rem; height: 1.2rem; padding: 0 .35rem; border-radius: 999px;
    background: #e2e8f0; color: #334155; font-size: .71rem; font-weight: 700;
    font-variant-numeric: tabular-nums;
  }
  .cb-tab[aria-selected="true"] .cb-tab-count { background: var(--accent); color: #fff; }
  .cb-history-pane[hidden] { display: none; }
  .cb-table-wrap { width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; border: 1px solid var(--line); border-radius: .55rem; }
  .cb-table { width: 100%; border-collapse: collapse; font-size: .79rem; font-variant-numeric: tabular-nums; }
  .cb-table th, .cb-table td {
    padding: .46rem .6rem; border-bottom: 1px solid var(--line); text-align: left; vertical-align: middle;
  }
  .cb-table thead th { background: #f1f5f9; color: #334155; font-weight: 700; white-space: nowrap; }
  .cb-table tbody tr:last-child td { border-bottom: 0; }
  .cb-table tbody tr:hover { background: var(--page); }
  .cb-num { white-space: nowrap; font-weight: 600; font-variant-numeric: tabular-nums; text-align: right; }
  .cb-time { white-space: nowrap; color: var(--muted); font-size: .76rem; }
  .cb-empty {
    margin: 0; padding: .9rem; text-align: center; font-size: .82rem; color: var(--muted);
    border: 1px dashed var(--line); border-radius: .55rem;
  }
  @media (max-width: 66rem) {
    .portal-grid, .freeze-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .work-economy-split { grid-template-columns: minmax(0, 1fr); }
  }
  @media (max-width: 56.25rem) {
    .dashboard-header .dashboard-shell { grid-template-columns: minmax(0, 1fr); }
    .daily-stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .cb-interest-targets { grid-template-columns: minmax(0, 1fr); }
    .cb-kpi-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .cb-workspaces, .cb-valuation-grid, .cb-policy-grid { grid-template-columns: minmax(0, 1fr); }
  }
  @media (max-width: 44rem) {
    .portal-grid, .freeze-grid { grid-template-columns: minmax(0, 1fr); }
    .cb-kv, .cb-form-row { grid-template-columns: minmax(0, 1fr); }
    .guide-kpi-row, .guide-flow-row { grid-template-columns: minmax(0, 1fr); }
    .guide-matrix { font-size: .72rem; }
    .guide-matrix th, .guide-matrix td { padding: .3rem .2rem; }
    .work-economy-trend { padding: .7rem .7rem; }
    .trend-table { font-size: .73rem; }
    .trend-table th, .trend-table td { padding: .36rem .42rem; }
    .account-table th, .account-table td { padding: .53rem .45rem; }
    .account-table th[scope="row"] { width: auto; }
  }
  @media (max-width: 36rem) {
    .cb-kpi-strip { grid-template-columns: minmax(0, 1fr); }
  }
  :root[data-theme="light"]:has(.dashboard) {
    color-scheme: light;
    --page: #f2f5f9; --card: #fff; --ink: #16243a; --muted: #526179; --line: #dbe3ed;
    --accent: #1746a2; --action: #1746a2; --action-ink: #fff;
    --ok-bg: #def5e9; --ok-ink: #135237; --down-bg: #ffeadb; --down-ink: #843b12;
  }
  :root[data-theme="light"] body:has(.dashboard) { --page: #f2f5f9; --ink: #16243a; --muted: #526179; --line: #dbe3ed; }
  :root[data-theme="dark"]:has(.dashboard) {
    color-scheme: dark;
    --page: #101827; --card: #1a2538; --ink: #edf3fc; --muted: #b5c3d8; --line: #3d4d65;
    --accent: #b0caff; --action: #b0caff; --action-ink: #122346;
    --ok-bg: #214438; --ok-ink: #c6f6db; --down-bg: #563420; --down-ink: #ffe1c8;
  }
  :root[data-theme="dark"] body:has(.dashboard) { --page: #101827; --ink: #edf3fc; --muted: #b5c3d8; --line: #3d4d65; }
  :root[data-theme="dark"] .dashboard { --danger-bg: #563420; --danger-ink: #ffe1c8; --danger-line: #94634a; --restore-line: #477b66; }
  :root[data-theme="dark"] .dashboard-header { background: #0d1626; }
  :root[data-theme="dark"] .dashboard .impact-warning { background: #3f3112; border-color: #eab308; color: #fef08a; }
  :root[data-theme="dark"] .dashboard .impact-danger { background: #451a1a; border-color: #ef4444; color: #fecaca; }
  :root[data-theme="dark"] .dashboard .availability-danger { background: #451a1a; color: #fecaca; }
  :root[data-theme="dark"] .dashboard .cb-kpi-card,
  :root[data-theme="dark"] .dashboard .cb-workspace,
  :root[data-theme="dark"] .dashboard .cb-book-card,
  :root[data-theme="dark"] .dashboard .cb-form-card { background: #1a2538; }
  :root[data-theme="dark"] .dashboard .cb-card-pending-active { background: #312510; border-color: #eab308; }
  :root[data-theme="dark"] .dashboard .cb-badge-ok { background: #214438; color: #c6f6db; border-color: #477b66; }
  :root[data-theme="dark"] .dashboard .cb-badge-err { background: #451a1a; color: #fecaca; border-color: #ef4444; }
  :root[data-theme="dark"] .dashboard .cb-badge-warn { background: #3f3112; color: #fef08a; border-color: #eab308; }
  :root[data-theme="dark"] .dashboard .cb-badge-muted { background: #233047; color: #cbd5e1; border-color: #475569; }
  :root[data-theme="dark"] .dashboard .cb-alert-danger { background: #451a1a; border-color: #ef4444; color: #fecaca; }
  :root[data-theme="dark"] .dashboard .cb-pill-bank { background: #0c2e45; color: #7dd3fc; border-color: #0284c7; }
  :root[data-theme="dark"] .dashboard .cb-pill-work { background: #3b2a0d; color: #fcd34d; border-color: #d97706; }
  :root[data-theme="dark"] .dashboard .cb-pill-neutral { background: #233047; color: #cbd5e1; border-color: #475569; }
  :root[data-theme="dark"] .dashboard .cb-kv .cb-due-alert { background: #3f3112; border-color: #eab308; }
  :root[data-theme="dark"] .dashboard .cb-kv .cb-due-alert dd { color: #fde68a; }
  :root[data-theme="dark"] .dashboard .cb-warning { background: #3f3112; border-color: #eab308; color: #fef08a; }
  :root[data-theme="dark"] .dashboard .cb-result { background: #152033; color: #edf3fc; }
  :root[data-theme="dark"] .dashboard .cb-result[data-tone="ok"] { background: #214438; border-color: #477b66; color: #c6f6db; }
  :root[data-theme="dark"] .dashboard .cb-result[data-tone="err"] { background: #451a1a; border-color: #ef4444; color: #fecaca; }
  :root[data-theme="dark"] .dashboard .cb-btn-policy { background: #334155; color: #f8fafc; border-color: #475569; }
  :root[data-theme="dark"] .dashboard .cb-btn-policy:hover:not(:disabled) { background: #475569; }
  :root[data-theme="dark"] .dashboard .cb-tab-count { background: #233047; color: #cbd5e1; }
  :root[data-theme="dark"] .dashboard .cb-tab[aria-selected="true"] .cb-tab-count { background: #b0caff; color: #122346; }
  :root[data-theme="dark"] .dashboard .cb-table thead th { background: #152033; color: #cbd5e1; }
  @media (prefers-color-scheme: dark) {
    :root:is(:not([data-theme]), [data-theme="dark"]) body:has(.dashboard) { --page: #101827; --ink: #edf3fc; --muted: #b5c3d8; --line: #3d4d65; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .dashboard { --danger-bg: #563420; --danger-ink: #ffe1c8; --danger-line: #94634a; --restore-line: #477b66; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .dashboard-header { background: #0d1626; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .impact-warning { background: #3f3112; border-color: #eab308; color: #fef08a; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .impact-danger { background: #451a1a; border-color: #ef4444; color: #fecaca; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .availability-danger { background: #451a1a; color: #fecaca; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-kpi-card,
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-workspace,
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-book-card,
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-form-card { background: #1a2538; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-card-pending-active { background: #312510; border-color: #eab308; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-badge-ok { background: #214438; color: #c6f6db; border-color: #477b66; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-badge-err { background: #451a1a; color: #fecaca; border-color: #ef4444; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-badge-warn { background: #3f3112; color: #fef08a; border-color: #eab308; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-badge-muted { background: #233047; color: #cbd5e1; border-color: #475569; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-alert-danger { background: #451a1a; border-color: #ef4444; color: #fecaca; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-pill-bank { background: #0c2e45; color: #7dd3fc; border-color: #0284c7; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-pill-work { background: #3b2a0d; color: #fcd34d; border-color: #d97706; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-pill-neutral { background: #233047; color: #cbd5e1; border-color: #475569; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-kv .cb-due-alert { background: #3f3112; border-color: #eab308; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-kv .cb-due-alert dd { color: #fde68a; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-warning { background: #3f3112; border-color: #eab308; color: #fef08a; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-result { background: #152033; color: #edf3fc; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-result[data-tone="ok"] { background: #214438; border-color: #477b66; color: #c6f6db; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-result[data-tone="err"] { background: #451a1a; border-color: #ef4444; color: #fecaca; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .dashboard .cb-btn-policy { background: #334155; color: #f8fafc; border-color: #475569; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .dashboard .cb-btn-policy:hover:not(:disabled) { background: #475569; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-tab-count { background: #233047; color: #cbd5e1; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-tab[aria-selected="true"] .cb-tab-count { background: #b0caff; color: #122346; }
    :root:is(:not([data-theme]), [data-theme="dark"]) .cb-table thead th { background: #152033; color: #cbd5e1; }
  }

  :root[data-theme="modern"] body:has(.dashboard) {
    --page: #0b1120; --card: #101828; --surface: #131d31; --line: #30405a;
    --ink: #edf4ff; --muted: #acbdd5; --accent: #60a5fa; --action-ink: #09101e;
    --bank: #60a5fa; --work: #34d399; --warning: #f59e0b; --danger: #f43f5e;
    --panel-radius: 12px; --control-radius: 8px; --panel-edge: 1px solid var(--line);
    --panel-shadow: inset 0 1px #ffffff0f, 0 6px 18px #03060d40;
    --dashboard-font: system-ui, "Segoe UI", sans-serif;
    background: linear-gradient(152deg, #090e1a, #0b1120);
  }
  :root[data-theme="old"] body:has(.dashboard) {
    --page: #211b15; --card: #282018; --surface: #33291e; --line: #8f6e3f;
    --ink: #f5e6ce; --muted: #d0ba9b; --accent: #ecc68c; --action-ink: #291b10;
    --bank: #99d1dc; --work: #efbe70; --warning: #e8af59; --danger: #d66159;
    --risk-bg: #6e2420; --risk-ink: #fff0e7;
    --panel-radius: 4px; --control-radius: 3px; --panel-edge: 3px double #b68d4c;
    --panel-shadow: inset 0 0 0 1px #17110c;
    --dashboard-font: "Palatino Linotype", "Book Antiqua", Palatino, Georgia, serif;
    --dashboard-mono: "Courier New", monospace;
    background: repeating-linear-gradient(0deg, #e9bd7510 0 1px, transparent 1px 5px),
      linear-gradient(155deg, #211b15, #282018);
  }
  :root[data-theme="cyberpunk"] body:has(.dashboard) {
    --page: #080d16; --card: #0b111d; --surface: #101828; --line: #1e2e44;
    --ink: #e8f4ff; --muted: #a4bad0; --accent: #22d3ee; --action-ink: #04070d;
    --bank: #00d4e6; --work: #00d98b; --warning: #e5c100; --danger: #ff3b5c;
    --panel-radius: 2px; --control-radius: 0px; --panel-edge: 1px solid var(--line);
    --dashboard-font: "Segoe UI", system-ui, sans-serif;
    --dashboard-mono: "Cascadia Mono", Consolas, monospace;
    background: repeating-linear-gradient(0deg, #22d3ee09 0 1px, transparent 1px 5px),
      repeating-linear-gradient(90deg, #22d3ee07 0 1px, transparent 1px 32px),
      linear-gradient(150deg, #04070d, #080d16);
  }
  :root[data-theme="steampunk"] body:has(.dashboard) {
    --page: #171514; --card: #1b1c1d; --surface: #23201d; --line: #655549;
    --ink: #f8eadb; --muted: #cbbbad; --accent: #d96f32; --action-ink: #170e08;
    --bank: #75d7c4; --work: #d8a43e; --warning: #f0bc57; --danger: #ea886e;
    --panel-radius: 6px; --control-radius: 4px; --panel-edge: 2px solid var(--line);
    --panel-shadow: inset 0 1px #d8a43e28, 0 3px 8px #0006;
    --dashboard-font: "Bahnschrift", "Franklin Gothic Medium", "Segoe UI", sans-serif;
    --dashboard-mono: Consolas, monospace;
    background: repeating-linear-gradient(0deg, #c4a8890c 0 1px, transparent 1px 4px),
      linear-gradient(155deg, #0e1012, #171514);
  }
  :root[data-theme="solarpunk"] body:has(.dashboard) {
    --page: #0d2922; --card: #102c23; --surface: #16372c; --line: rgba(224,180,76,0.42);
    --ink: #f3f9eb; --muted: #b6d2c2; --accent: #f5cc6b; --action-ink: #182010;
    --bank: #70e1c5; --work: #f5cc6b; --warning: #ffdb83; --danger: #ff8f91;
    --panel-radius: 14px; --control-radius: 8px; --panel-edge: 1px solid var(--line);
    --panel-shadow: inset 0 1px rgba(255,238,178,0.35), 0 6px 18px #04120c55;
    --panel-fill: linear-gradient(160deg, rgba(20,52,42,0.78), rgba(10,28,23,0.88));
    --dashboard-font: system-ui, "Segoe UI", sans-serif;
    background: repeating-linear-gradient(60deg, #e0b44c0b 0 1px, transparent 1px 36px),
      repeating-linear-gradient(120deg, #70e1c50c 0 1px, transparent 1px 36px),
      linear-gradient(155deg, #071713, #0d2922 56%, #122e25);
  }

  :root:is([data-theme="modern"], [data-theme="old"], [data-theme="cyberpunk"], [data-theme="steampunk"], [data-theme="solarpunk"]) .dashboard {
    font-family: var(--dashboard-font);
    --action: var(--accent);
    --top-muted: var(--muted);
    --ok-bg: #12382b; --ok-ink: #b4f7d9; --restore-line: var(--work);
    --down-bg: #35280f; --down-ink: #ffe3a7;
    --danger-bg: var(--risk-bg, #3c1920);
    --danger-ink: var(--risk-ink, #ffd1d8);
    --danger-line: var(--danger);
    --radius: var(--panel-radius);

    & .dashboard-header { background: var(--card); color: var(--ink); border-color: var(--line); }
    & :is(.dashboard-header h1 span, .session-role) { color: var(--muted); }
    & :is(.session-role, .session-elevation) { background: var(--surface); }
    & :is(#control-theme-select, #control-logout button, .cb-btn-policy, .cb-btn-policy:hover:not(:disabled)) {
      background: var(--surface); color: var(--ink); border-color: var(--line);
    }
    & #summary-refresh button { background: var(--action); color: var(--action-ink); border-color: var(--action); }
    & :focus-visible { outline-color: var(--accent); }
    & :is(.portal-card, .dashboard-card, #action-confirm) {
      background: var(--panel-fill, var(--card)); border: var(--panel-edge); box-shadow: var(--panel-shadow, none);
    }
    & :is(.daily-stats > div, .cb-workspace, .cb-book-card, .cb-form-card, .cb-kpi-card) {
      background: var(--surface); border-radius: var(--radius);
    }
    & :is(button, input, select, #control-theme-select, .table-scroll, .cb-table-wrap, .cb-badge, .cb-pill) {
      border-radius: var(--control-radius);
    }
    & :is(.cb-kpi-bank, .cb-workspace-bank) { border-top-color: var(--bank); }
    & :is(.cb-kpi-work, .cb-workspace-work) { border-top-color: var(--work); }
    & .cb-pill-bank { background: var(--page); color: var(--bank); border-color: var(--bank); }
    & .cb-pill-work { background: var(--page); color: var(--work); border-color: var(--work); }
    & :is(.cb-btn-bank, .cb-btn-bank:hover:not(:disabled), .cb-op-tab-bank[aria-selected="true"]) {
      background: var(--bank); color: var(--action-ink); border-color: var(--bank);
    }
    & :is(.cb-btn-work, .cb-btn-work:hover:not(:disabled), .cb-op-tab-work[aria-selected="true"]) {
      background: var(--work); color: var(--action-ink); border-color: var(--work);
    }
    & :is(.cb-tab-count, .cb-pill-neutral, .cb-badge-muted, .cb-table thead th) {
      background: var(--page); color: var(--muted); border-color: var(--line);
    }
    & .cb-tab[aria-selected="true"] .cb-tab-count { background: var(--accent); color: var(--action-ink); }
    & :is(.cb-result, .cb-interest-reminder) { background: var(--card); color: var(--ink); }
    & :is(.impact-warning, .cb-badge-warn, .cb-warning, .cb-card-pending-active, .cb-kv .cb-due-alert,
          .cb-interest-reminder[data-tone="warn"]) {
      background: var(--down-bg); color: var(--down-ink); border-color: var(--warning);
    }
    & :is(.cb-card-pending-active dt, .cb-kv .cb-due-alert dd) { color: var(--down-ink); }
    & :is(.impact-danger, .availability-danger, .cb-alert-danger, .cb-badge-err, .cb-result[data-tone="err"],
          .cb-interest-reminder[data-tone="err"]) {
      background: var(--danger-bg); color: var(--danger-ink); border-color: var(--danger-line);
    }
    & :is(.cb-badge-ok, .cb-result[data-tone="ok"]) {
      background: var(--ok-bg); color: var(--ok-ink); border-color: var(--restore-line);
    }
    & :is(.cb-pill, code, input[type="number"], .cb-num, .cb-kpi-value, .balance-preview, .metrics dd) {
      font-family: var(--dashboard-mono, ui-monospace, Consolas, monospace);
    }
    & :is(.cb-kpi-strip, .cb-kv, .account-table, .balance-preview, input[type="number"]) {
      font-variant-numeric: tabular-nums;
    }
  }
  :root[data-theme="old"] .dashboard button {
    box-shadow: inset 0 1px #fff3, inset 0 -2px #0006; text-shadow: 0 1px #0003;
  }
  :root[data-theme="old"] .dashboard button.action-danger { background: linear-gradient(#8f2f29, #6e2420); }
  :root[data-theme="cyberpunk"] .dashboard :is(#control-tabs, .cb-op-tabs) button[aria-selected="true"] {
    box-shadow: inset 0 -1px #22d3ee66;
  }
  :root[data-theme="steampunk"] .dashboard :is(.portal-card, .dashboard-card) {
    background:
      radial-gradient(circle at 6px 6px, #d8a43e 0 1px, #3fa38d 1px 2px, transparent 3px) top left / 14px 14px no-repeat,
      radial-gradient(circle at 8px 6px, #d8a43e 0 1px, #3fa38d 1px 2px, transparent 3px) top right / 14px 14px no-repeat,
      radial-gradient(circle at 6px 8px, #d8a43e 0 1px, #3fa38d 1px 2px, transparent 3px) bottom left / 14px 14px no-repeat,
      radial-gradient(circle at 8px 8px, #d8a43e 0 1px, #3fa38d 1px 2px, transparent 3px) bottom right / 14px 14px no-repeat,
      linear-gradient(155deg, #1b1c1d, #23201d);
  }
  @media (prefers-reduced-motion: reduce) {
    .dashboard *, .dashboard *::before, .dashboard *::after { animation: none; transition: none; }
  }
"""


_PAGE_STYLE = """
  :root {
    color-scheme: light dark; font: 16px/1.5 system-ui, sans-serif;
    --page: #f2f5fa; --card: #fff; --ink: #17243a; --muted: #45566e;
    --line: #d5deea; --accent: #1746a2; --action: #1746a2; --action-ink: #fff;
    --ok-bg: #def5e9; --ok-ink: #135237; --down-bg: #ffeadb; --down-ink: #843b12;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --page: #101827; --card: #1a2538; --ink: #edf3fc; --muted: #b5c3d8;
      --line: #3d4d65; --accent: #b0caff; --action: #b0caff; --action-ink: #122346;
      --ok-bg: #214438; --ok-ink: #c6f6db; --down-bg: #563420; --down-ink: #ffe1c8;
    }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--page); color: var(--ink); }
  main { max-width: 46rem; margin: clamp(1rem, 5vh, 3rem) auto; padding: 0 clamp(1rem, 4vw, 2rem) 2rem; }
  a { color: var(--accent); overflow-wrap: anywhere; }
  section { border-top: 1px solid var(--line); padding: 1rem 0; }
  h1, h2, p { margin: 0 0 .75rem; }
  h1 { font-size: clamp(1.8rem, 4vw, 2.5rem); line-height: 1.15; }
  form { display: inline-block; margin: 0 .5rem .75rem 0; }
  button, input, select { font: inherit; padding: .5rem .75rem; }
  button {
    background: var(--action); color: var(--action-ink); border: 1px solid var(--action);
    border-radius: .5rem; font-weight: 650; cursor: pointer;
  }
  button:disabled { opacity: .7; cursor: wait; }
  :focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
  img { display: block; max-width: 100%; height: auto; margin-bottom: .4rem; border-radius: .25rem; }
  li { padding-bottom: .75rem; }
  .access-guide, .access-action {
    padding: 1rem 1.25rem; margin: 0 0 1rem; background: var(--card);
    border: 1px solid var(--line); border-radius: .75rem;
  }
  .access-guide h2 { font-size: 1.1rem; }
  .access-guide ol { margin: 0; padding-inline-start: 1.4rem; }
  .access-guide li:last-child, .access-action > :last-child { padding-bottom: 0; margin-bottom: 0; }
  .sovereign-warning {
    padding: .75rem; margin-top: .75rem; border: 1px solid currentColor; border-radius: .5rem;
    background: var(--down-bg); color: var(--down-ink);
  }
"""


_DASHBOARD_CSP = _HEADERS["Content-Security-Policy"].replace(
    "style-src 'unsafe-inline'",
    "style-src " + " ".join(
        f"'sha256-{b64encode(sha256(style.encode()).digest()).decode('ascii')}'"
        for style in (_PAGE_STYLE, _DASHBOARD_STYLE)
    ),
) + f"; script-src 'sha256-{_SCRIPT_HASH}' 'sha256-{_DASHBOARD_THEME_INIT_HASH}'; connect-src 'self'"


def _page(title, body, status=200, *, refresh=False, dashboard=False):
    refresh_tag = '<meta http-equiv="refresh" content="3">' if refresh else ""
    heading = "" if dashboard else f"<h1>{title}</h1>"
    theme_init = f"<script>{_DASHBOARD_THEME_INIT_SCRIPT}</script>" if dashboard else ""
    dashboard_style = f"<style>{_DASHBOARD_STYLE}</style>" if dashboard else ""
    layout = ' class="dashboard"' if dashboard else ""
    script = f"<script>{_DASHBOARD_SCRIPT}</script>" if dashboard else ""
    return HTMLResponse(f"""<!doctype html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">{refresh_tag}<title>{title}</title>{theme_init}
<style>{_PAGE_STYLE}</style>{dashboard_style}</head><body><main{layout}>{heading}{body}</main>{script}</body></html>""", status)


def _local_time(value, *, show_utc=True):
    local = datetime.fromisoformat(value).astimezone(_WIB)
    label = f"{local.day} {_MONTHS_ID[local.month - 1]} {local.year}, {local:%H.%M.%S %Z}"
    iso = escape(value, quote=True)
    title = f' title="{iso}"' if show_utc else ""
    return f'<time datetime="{iso}"{title}>{label}</time>'


_DASHBOARD_TABS = {
    "summary": "Ringkasan Status",
    "bank": "Celeste Bank",
    "work": "Celeste Work",
    "app": "AI Image Studio /app",
    "system": "Kontrol Sistem",
    "central-bank": "Bank Sentral",
}
_RESTORE_ACTIONS = (BANK_UNBLOCK, WORK_RESTORE, APP_RESTORE)
_STEP_UP_LABELS = {
    "inactive": "Belum aktif",
    "pending": "Menunggu persetujuan",
    "active": "Aktif",
}


def _dashboard_tabs(keys, *, audit_available=False):
    tabs = "".join(
        f'<button type="button" aria-keyshortcuts="Alt+{index}" role="tab" id="tab-{key}" '
        f'aria-controls="panel-{key}">{_DASHBOARD_TABS[key]}</button>'
        for index, key in enumerate(keys, 1)
    )
    tab_keys = '<kbd>Alt+1</kbd>'
    if len(keys) > 1:
        tab_keys += f'–<kbd>Alt+{len(keys)}</kbd>'
    audit_keys = ' · <kbd>/</kbd> Cari di Log Audit · <kbd>Esc</kbd> Reset filter saat mencari' if audit_available else ''
    return ('<nav class="dashboard-nav" aria-label="Navigasi Control Plane">'
            f'<div class="dashboard-shell" id="control-tabs" role="tablist" hidden>{tabs}</div>'
            '<details class="dashboard-shell" id="shortcut-help" hidden><summary id="shortcut-help-toggle">Pintasan keyboard</summary>'
            f'<p>{tab_keys} Pilih tab{audit_keys} · <kbd>Esc</kbd> Tutup bantuan</p></details></nav>')


def _render_daily_stats(status, central_bank, interest_due):
    elevations = [entry for key, entry in status.items() if key.endswith("_elevation")]
    elevations.extend(status.get("override_elevations", {}).values())
    pending = sum(entry["state"] == "pending" for entry in elevations)
    metrics = [("Persetujuan sesi menunggu", pending)]
    if status["bundle"] == SOVEREIGN:
        bank = central_bank or {}
        metrics.extend((
            ("Aksi Bank Sentral hari ini (WIB)", bank.get("daily_audit_count")),
            ("Transaksi Bank Sentral tercatat", bank.get("transaction_count")),
            ("Transaksi Bank Sentral tertunda", bank.get("pending_count")),
        ))
    cards = "".join(
        f'<div><dt>{label}</dt><dd>{_fmt_cb_int(value) if value is not None else "—"}</dd></div>'
        for label, value in metrics
    )
    if interest_due is not None:
        period = escape(interest_due["current_period_ym"], quote=True)
        targets = "".join(
            f'<span>/{target} · {_render_cb_interest_badge(entry)}</span>'
            for target, entry in interest_due["targets"].items()
        )
        missed = sum(entry["missed_count"] for entry in interest_due["targets"].values())
        backlog = f'<span>Periode sebelumnya belum tercatat: {_fmt_cb_int(missed)} (per target)</span>' if missed else ""
        cards += (
            f'<div><dt>Bunga bulanan {period} WIB</dt>'
            f'<dd class="cb-interest-daily">{targets}{backlog}</dd></div>'
        )
    return f'<dl class="daily-stats" aria-label="Ringkasan sesi harian (WIB)">{cards}</dl>'


def _dashboard_panel(key, content, detail=""):
    return (f'<section class="dashboard-panel" role="tabpanel" id="panel-{key}" aria-labelledby="tab-{key}">'
            f'<div class="panel-heading"><h2>{_DASHBOARD_TABS[key]}</h2>{detail}</div>{content}</section>')


def _availability(label, style):
    return f'<span class="availability availability-{style}">{label}</span>'


def _render_portal_card(summary, portal, *, kpis=False, frozen=False, bank_freeze_state=BANK_FREEZE_STATE_NORMAL):
    label, sources = _SUMMARY_LABELS[portal]
    card_class = "portal-card app-kpis" if kpis else "portal-card"
    title = "KPI /app" if kpis else label
    sections = [f'<article class="{card_class}"><div class="card-heading"><h3>{title}</h3>'
                f'<code class="portal-path">/{portal}</code></div>']
    if frozen:
        sections.append(f'<p class="source-note">{_availability("FROZEN", "unavailable")}</p>')
    elif portal == "bank" and bank_freeze_state != BANK_FREEZE_STATE_NORMAL:
        sections.append(f'<p class="source-note">{_bank_freeze_badge(bank_freeze_state)}</p>')
    for source, source_label in sources.items():
        data = summary["portals"][portal][source]
        available = data["status"] == "ok"
        badge = _availability("OK", "ok") if available else _availability("Unavailable", "unavailable")
        sections.append(f'<section class="source"><div class="source-title"><h4>{source_label}</h4>{badge}</div>')
        if available:
            metrics = "".join(
                f"<div><dt>{label}</dt><dd>{escape(format(data[key], ',').replace(',', '.'))}</dd></div>"
                for key, label in _METRIC_LABELS.items() if key in data
            )
            sections.append(f'<dl class="metrics">{metrics}</dl>')
        else:
            sections.append('<p class="source-note">Data tidak tersedia.</p>')
        sections.append("</section>")
    return "".join(sections) + "</article>"


def _render_status_summary(summary, *, app_only_frozen, bank_only_state=BANK_FREEZE_STATE_NORMAL,
                           work_only_frozen=False):
    cards = "".join(
        _render_portal_card(
            summary, portal,
            frozen=(portal == "app" and app_only_frozen) or (portal == "work" and work_only_frozen),
            bank_freeze_state=bank_only_state if portal == "bank" else BANK_FREEZE_STATE_NORMAL,
        )
        for portal in _SUMMARY_LABELS
    )
    return _dashboard_panel("summary", f'<div class="portal-grid">{cards}</div>',
                            f'<p>Diambil pada {_local_time(summary["fetched_at"])}</p>')


def _action_form(target_id, capability, csrf, *, checkout_id=None):
    billing_fields = ""
    if checkout_id is not None:
        checkout = escape(checkout_id)
        billing_fields = f'<input type="hidden" name="checkout_id" value="{checkout}">'
        label = "Rekonsiliasi"
        prompt = (f"Rekonsiliasi {checkout}? Konfirmasi bahwa Celeste Bank tidak mendebit dana "
                  "atau dana sudah dikembalikan.")
        action_attr = " data-billing-action"
    else:
        label = _ACTION_LABELS[capability]
        prompt = escape(_APP_CONFIRMATIONS.get(capability, "{label} {target}?").format(label=label, target=target_id))
        action_attr = " data-app-action" if capability in APP_CAPABILITIES else ""
    variant = "neutral" if capability == APP_REVOKE else "restore" if capability in _RESTORE_ACTIONS else "danger"
    return (f'<form method="post" action="{ACTIONS_PATH}">'
            f'<input type="hidden" name="csrf" value="{csrf}">'
            f'<input type="hidden" name="capability" value="{escape(capability)}">'
            f'<input type="hidden" name="target_id" value="{escape(target_id)}">'
            f'{billing_fields}'
            f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
            f'<button class="action-{variant}" type="button"{action_attr} data-confirm="{prompt}">{label}</button></form>')


def _render_account_table(portal, rows, capabilities, csrf):
    if rows is None:
        return '<p class="panel-note">Data tidak tersedia.</p>'
    if not rows:
        return '<p class="panel-note">Belum ada target.</p>'
    restricted_label = "Diblokir" if portal == "bank" else "Ditangguhkan"
    sections = [
        f'<div data-account-table="{portal}"><div class="table-tools">'
        f'<label>Cari pengguna<input type="search" id="search-{portal}" data-search placeholder="Cari pengguna..."></label>'
        f'<label>Status<select id="filter-{portal}" data-state-filter>'
        f'<option value="all">Semua</option><option value="active">Aktif</option>'
        f'<option value="restricted">{restricted_label}</option></select></label></div>'
        f'<div class="table-scroll"><table class="account-table" aria-labelledby="heading-{portal}">'
        '<thead><tr><th scope="col">Pengguna</th><th scope="col">Status</th><th scope="col">Aksi</th></tr></thead><tbody>',
    ]
    for row in rows:
        target = row["id"]
        state = "restricted" if row["restricted"] else "active"
        badge = _availability(restricted_label, "unavailable") if row["restricted"] else _availability("Aktif", "ok")
        actions = [row["capability"]]
        if portal == "app":
            actions.append(APP_REVOKE)
        forms = "".join(_action_form(target, cap, csrf) for cap in actions if cap in capabilities)
        sections.append(
            f'<tr data-account-state="{state}"><th scope="row"><span class="account-user">'
            f'<span class="avatar" aria-hidden="true">{escape(target[:2].upper())}</span><code>{escape(target)}</code>'
            f'</span></th><td>{badge}</td><td><div class="row-actions">{forms}</div></td></tr>'
        )
    sections.append('<tr data-filter-empty hidden><td class="filter-empty" colspan="3">Pengguna tidak ditemukan.</td></tr>'
                    '</tbody></table></div></div>')
    return "".join(sections)


def _render_operator_panel(portal, rows, capabilities, csrf):
    table = _render_account_table(portal, rows, capabilities, csrf)
    content = f'<article class="portal-card"><h3 id="heading-{portal}">Aksi Reversibel</h3>{table}</article>'
    return _dashboard_panel(portal, content)


def _render_elevation_badge(elevation, *, scope="", mmss=False):
    if elevation is None:
        return _availability("Terbatas", "neutral")
    state = elevation["state"]
    if state == "active":
        raw_seconds = max(0, int(elevation["remaining_seconds"]))
        counter_scope = f'="{escape(scope)}"' if scope else ""
        if mmss:
            minutes, remainder = divmod(raw_seconds, 60)
            formatted = f"{minutes:02d}:{remainder:02d}"
            return (f'{_availability("Aktif", "ok")} '
                    f'<small><span data-elevation-seconds{counter_scope} data-elevation-format="mmss" '
                    f'data-initial-seconds="{raw_seconds}">{formatted}</span> tersisa</small>')
        seconds = escape(str(raw_seconds))
        return (f'{_availability("Aktif", "ok")} '
                f'<small><span data-elevation-seconds{counter_scope}>{seconds}</span> detik tersisa</small>')
    return _availability(_STEP_UP_LABELS[state], "unavailable" if state == "pending" else "neutral")


def _render_bank_session_table(rows, csrf):
    if rows is None:
        return '<p class="panel-note">Tidak tersedia.</p>'
    if not rows:
        return '<p class="panel-note">Belum ada akun /bank.</p>'
    entries = []
    for row in rows:
        username = row["username"]
        role = row["role"]
        role_label = "Admin Bank" if role == "bank_admin" else "Nasabah"
        blocked_badge = _availability("Diblokir", "unavailable") if row["blocked"] else _availability("Aktif", "ok")
        bank_count = escape(str(row["bank_sessions"])) if row["bank_sessions"] is not None else "Tidak tersedia"
        work_count = escape(str(row["work_sessions"])) if row["work_sessions"] is not None else "Tidak tersedia"
        if role == "bank_admin":
            action_cell = '<span class="panel-note">—</span>'
        else:
            escaped_user = escape(username)
            action_cell = (
                f'<div class="row-actions"><form method="post" action="{ACTIONS_PATH}">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="capability" value="{BANK_SESSION_REVOKE}">'
                f'<input type="hidden" name="target_id" value="{escaped_user}">'
                f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
                f'<button type="button" class="action-danger" data-bank-session-action '
                f'data-confirm="Cabut sesi aktif untuk {escaped_user}?">Cabut Sesi</button></form></div>'
            )
        entries.append(
            f'<tr><th scope="row"><div class="account-user"><code>{escape(username)}</code></div></th>'
            f'<td><span class="tier-badge">{role_label}</span></td><td>{blocked_badge}</td>'
            f'<td>{bank_count}</td><td>{work_count}</td><td>{action_cell}</td></tr>'
        )
    return (
        '<div class="table-scroll" data-bank-session-table tabindex="0" role="region" '
        'aria-labelledby="heading-bank-sessions">'
        '<table class="account-table bank-session-table" aria-labelledby="heading-bank-sessions">'
        '<thead><tr><th scope="col">Akun</th><th scope="col">Role</th><th scope="col">Status</th>'
        '<th scope="col">Sesi /bank</th><th scope="col">Sesi /work terkait</th>'
        f'<th scope="col">Aksi</th></tr></thead><tbody>{"".join(entries)}</tbody></table></div>'
    )


def _render_bank_session_panel(elevation, rows, request_csrf, action_csrf):
    if elevation is None:
        body = '<p class="panel-note">Tidak tersedia.</p>'
    elif elevation["state"] == "inactive":
        body = (
            '<p class="panel-note">Ajukan persetujuan terpisah di Vault untuk mencabut sesi aktif nasabah /bank.</p>'
            f'<form id="bank-session-access-request" method="post" action="{BANK_SESSION_ACCESS_PATH}">'
            f'<input type="hidden" name="csrf" value="{request_csrf}">'
            '<button type="submit" data-confirm="Kirim permintaan elevasi pencabutan sesi /bank untuk disetujui di Vault?">'
            'Minta Akses Cabut Sesi</button></form>'
        )
    elif elevation["state"] == "pending":
        reference = escape(elevation["public_id"])
        body = (f'<p class="panel-note">Menunggu persetujuan di <a href="{_AUTHORITY_URL}" target="_blank" '
                f'rel="noopener">Vault</a>. Cocokkan referensi <code>{reference}</code>, lalu muat ulang ringkasan.</p>')
    else:
        body = _render_bank_session_table(rows, action_csrf)
    return (
        '<article class="dashboard-card" id="bank-sessions"><div class="card-heading">'
        '<h3 id="heading-bank-sessions">Sesi Aktif &amp; Pencabutan Paksa</h3>'
        '<div aria-label="Status elevasi pencabutan sesi /bank">'
        f'{_render_elevation_badge(elevation, scope="bank-session", mmss=True)}</div></div>'
        f'{body}</article>'
    )


def _render_bank_session_fields():
    warning_icon = _vault_icon("warning")
    return (
        '<fieldset id="bank-session-details" hidden disabled>'
        '<legend>Pilih cakupan pencabutan</legend>'
        '<div class="scope-options">'
        f'<label class="scope-option"><input type="radio" name="scope" value="{BANK_SESSION_SCOPE_BANK_ONLY}" checked>'
        '<span><strong>Hanya sesi /bank</strong>'
        '<small>Memutus semua sesi aktif nasabah di portal /bank.</small></span></label>'
        f'<label class="scope-option"><input type="radio" name="scope" value="{BANK_SESSION_SCOPE_BANK_AND_WORK}">'
        '<span><strong>Sesi /bank + sesi /work terkait</strong>'
        '<small>Memutus sesi /bank sekaligus memutus sesi pekerja /work yang terikat pada kartu aktif target.</small>'
        '</span></label></div>'
        '<div class="impact-callout impact-warning" id="bank-session-impact" role="note">'
        f'<strong class="impact-heading">{warning_icon}Peringatan Dampak Operator</strong>'
        '<p data-impact-text>Pencabutan ini segera memutus semua sesi aktif nasabah di /bank sehingga pengguna '
        'harus login ulang. Sesi pekerja /work tidak disentuh.</p></div>'
        '<label class="confirm-check">'
        '<input type="checkbox" name="confirmation" value="confirmed" data-bank-session-confirm required>'
        'Saya memahami dampaknya dan mengonfirmasi pencabutan sesi ini.</label></fieldset>'
    )


def _format_rp(amount):
    return "—" if amount is None else f"Rp {format(amount, ',').replace(',', '.')}"


def _format_iso_ts(value):
    return f'<time datetime="{escape(value)}">{escape(value.replace("T", " "))}</time>' if value else "—"


def _render_bank_reconcile_tables(items, csrf):
    if items is None:
        return '<p class="panel-note">Tidak tersedia.</p>'

    refunds = items.get("payments_needs_reconciliation", [])
    if not refunds:
        refund_body = '<p class="panel-note">Tidak ada refund yang perlu direkonsiliasi.</p>'
    else:
        refund_rows = []
        status_badge = _availability("Perlu rekonsiliasi", "unavailable")
        for row in refunds:
            pid = row["payment_id"]
            escaped_pid = escape(pid)
            origin_label = "Gateway OTP" if row.get("origin") == "gateway_otp" else "Gateway Langsung"
            action_cell = (
                f'<div class="row-actions"><form method="post" action="{ACTIONS_PATH}">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="capability" value="{BANK_PAYMENT_RECONCILE}">'
                f'<input type="hidden" name="operation" value="{BANK_RECONCILE_OP_RESOLVE_REFUND}">'
                f'<input type="hidden" name="target_id" value="{escaped_pid}">'
                f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
                f'<button type="button" class="action-danger" '
                f'data-bank-reconcile-action="{BANK_RECONCILE_OP_RESOLVE_REFUND}" '
                f'data-confirm="Rekonsiliasi refund untuk pembayaran {escaped_pid}?">'
                'Rekonsiliasi Refund</button></form></div>'
            )
            refund_rows.append(
                f'<tr><th scope="row"><code>{escaped_pid}</code></th>'
                f'<td>{origin_label}</td>'
                f'<td>{escape(_format_rp(row.get("total_charged_rp")))}</td>'
                f'<td>{escape(_format_rp(row.get("tax_rp")))}</td>'
                f'<td>{escape(_format_rp(row.get("cashback_rp")))}</td>'
                f'<td>{_format_iso_ts(row.get("recorded_at"))}</td>'
                f'<td>{status_badge}</td><td>{action_cell}</td></tr>'
            )
        refund_body = (
            '<div class="table-scroll" tabindex="0" role="region" aria-labelledby="heading-bank-reconcile-refunds">'
            '<table class="account-table bank-reconcile-table" aria-labelledby="heading-bank-reconcile-refunds">'
            '<thead><tr><th scope="col">ID Pembayaran</th><th scope="col">Asal</th>'
            '<th scope="col">Total</th><th scope="col">Pajak</th><th scope="col">Cashback</th>'
            '<th scope="col">Tercatat</th><th scope="col">Status</th><th scope="col">Aksi</th></tr></thead>'
            f'<tbody>{"".join(refund_rows)}</tbody></table></div>'
        )

    intents = items.get("pending_intents", [])
    if not intents:
        intent_body = '<p class="panel-note">Tidak ada intent pending.</p>'
    else:
        intent_rows = []
        status_badge = _availability("Pending", "unavailable")
        for row in intents:
            iid = row["intent_id"]
            escaped_iid = escape(iid)
            origin_label = "Gateway OTP" if row.get("origin") == "gateway_otp" else "Gateway Langsung"
            action_cell = (
                f'<div class="row-actions"><form method="post" action="{ACTIONS_PATH}">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="capability" value="{BANK_PAYMENT_RECONCILE}">'
                f'<input type="hidden" name="operation" value="{BANK_RECONCILE_OP_CANCEL_INTENT}">'
                f'<input type="hidden" name="target_id" value="{escaped_iid}">'
                f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
                f'<button type="button" class="action-neutral" '
                f'data-bank-reconcile-action="{BANK_RECONCILE_OP_CANCEL_INTENT}" '
                f'data-confirm="Batalkan intent pending {escaped_iid}?">'
                'Batalkan Intent</button></form></div>'
            )
            intent_rows.append(
                f'<tr><th scope="row"><code>{escaped_iid}</code></th>'
                f'<td>{origin_label}</td>'
                f'<td>{escape(_format_rp(row.get("total_charged_rp")))}</td>'
                f'<td>{escape(_format_rp(row.get("tax_rp")))}</td>'
                f'<td>{_format_iso_ts(row.get("created_at"))}</td>'
                f'<td>{_format_iso_ts(row.get("expires_at"))}</td>'
                f'<td>{status_badge}</td><td>{action_cell}</td></tr>'
            )
        intent_body = (
            '<div class="table-scroll" tabindex="0" role="region" aria-labelledby="heading-bank-reconcile-intents">'
            '<table class="account-table bank-reconcile-table" aria-labelledby="heading-bank-reconcile-intents">'
            '<thead><tr><th scope="col">ID Intent</th><th scope="col">Asal</th>'
            '<th scope="col">Total</th><th scope="col">Pajak</th><th scope="col">Dibuat</th>'
            '<th scope="col">Kedaluwarsa</th><th scope="col">Status</th><th scope="col">Aksi</th></tr></thead>'
            f'<tbody>{"".join(intent_rows)}</tbody></table></div>'
        )

    return (
        '<div data-bank-reconcile-tables>'
        '<section class="bank-reconcile-section">'
        '<h4 id="heading-bank-reconcile-refunds">Refund <code>needs_reconciliation</code></h4>'
        f'{refund_body}</section>'
        '<section class="bank-reconcile-section">'
        '<h4 id="heading-bank-reconcile-intents">Intent <code>pending</code></h4>'
        f'{intent_body}</section></div>'
    )


def _render_bank_reconcile_panel(elevation, items, request_csrf, action_csrf):
    if elevation is None:
        body = '<p class="panel-note">Tidak tersedia.</p>'
    elif elevation["state"] == "inactive":
        body = (
            '<p class="panel-note">Ajukan persetujuan terpisah di Vault untuk merekonsiliasi refund tertunda '
            'atau membatalkan intent pembayaran pending di /bank.</p>'
            f'<form id="bank-payment-access-request" method="post" action="{BANK_PAYMENT_ACCESS_PATH}">'
            f'<input type="hidden" name="csrf" value="{request_csrf}">'
            '<button type="submit" data-confirm="Kirim permintaan elevasi rekonsiliasi transaksi /bank untuk disetujui di Vault?">'
            'Minta Akses Rekonsiliasi Bank</button></form>'
        )
    elif elevation["state"] == "pending":
        reference = escape(elevation["public_id"])
        body = (f'<p class="panel-note">Menunggu persetujuan di <a href="{_AUTHORITY_URL}" target="_blank" '
                f'rel="noopener">Vault</a>. Cocokkan referensi <code>{reference}</code>, lalu muat ulang ringkasan.</p>')
    else:
        body = _render_bank_reconcile_tables(items, action_csrf)
    return (
        '<article class="dashboard-card" id="bank-reconcile"><div class="card-heading">'
        '<h3 id="heading-bank-reconcile">Rekonsiliasi Refund &amp; Intent Tertunda</h3>'
        '<div aria-label="Status elevasi rekonsiliasi transaksi /bank">'
        f'{_render_elevation_badge(elevation, scope="bank-payment", mmss=True)}</div></div>'
        f'{body}</article>'
    )


def _render_bank_reconcile_fields():
    warning_icon = _vault_icon("warning")
    return (
        '<fieldset id="bank-reconcile-details" hidden disabled>'
        '<div class="impact-callout impact-warning" id="bank-reconcile-impact" role="note">'
        f'<strong class="impact-heading">{warning_icon}Peringatan Dampak Finansial</strong>'
        '<p data-bank-reconcile-impact-text></p></div>'
        '<label class="confirm-check">'
        '<input type="checkbox" name="confirmation" value="confirmed" data-bank-reconcile-confirm required>'
        'Saya memahami dampak finansialnya dan mengonfirmasi eksekusi rekonsiliasi ini.</label></fieldset>'
    )


def _render_bank_balance_table(rows, csrf):
    if rows is None:
        return '<p class="panel-note">Tidak tersedia.</p>'
    if not rows:
        return '<p class="panel-note">Belum ada akun /bank.</p>'
    tier_labels = {"regular": "Regular", "premium": "Premium", "priority": "Priority"}
    entries = []
    for row in rows:
        username = row["username"]
        role = row["role"]
        role_label = "Admin Bank" if role == "bank_admin" else "Nasabah"
        blocked_badge = _availability("Diblokir", "unavailable") if row["blocked"] else _availability("Aktif", "ok")
        tier_label = tier_labels.get(row["tier"], "—")
        balance_rp = row["balance_rp"]
        balance_text = escape(_format_rp(balance_rp)) if balance_rp is not None else "—"
        if role == "bank_admin" or balance_rp is None:
            action_cell = '<span class="panel-note">—</span>'
        else:
            escaped_user = escape(username)
            action_cell = (
                f'<div class="row-actions"><form method="post" action="{ACTIONS_PATH}">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="capability" value="{BANK_BALANCE_ADJUST}">'
                f'<input type="hidden" name="target_id" value="{escaped_user}">'
                f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
                f'<button type="button" class="action-danger" data-bank-balance-action '
                f'data-target-user="{escaped_user}" data-current-balance="{escape(str(balance_rp))}" '
                f'data-confirm="Catat jurnal penyesuaian saldo untuk {escaped_user}?">'
                'Sesuaikan Saldo</button></form></div>'
            )
        entries.append(
            f'<tr><th scope="row"><div class="account-user"><code>{escape(username)}</code></div></th>'
            f'<td><span class="tier-badge">{role_label}</span></td><td>{blocked_badge}</td>'
            f'<td>{tier_label}</td><td>{balance_text}</td><td>{action_cell}</td></tr>'
        )
    return (
        '<div class="table-scroll" data-bank-balance-table tabindex="0" role="region" '
        'aria-labelledby="heading-bank-balance">'
        '<table class="account-table bank-balance-table" aria-labelledby="heading-bank-balance">'
        '<thead><tr><th scope="col">Akun</th><th scope="col">Role</th><th scope="col">Status</th>'
        '<th scope="col">Tier</th><th scope="col">Saldo</th>'
        f'<th scope="col">Aksi</th></tr></thead><tbody>{"".join(entries)}</tbody></table></div>'
    )


def _render_bank_balance_panel(elevation, rows, request_csrf, action_csrf):
    if elevation is None:
        body = '<p class="panel-note">Tidak tersedia.</p>'
    elif elevation["state"] == "inactive":
        body = (
            '<p class="panel-note">Ajukan persetujuan terpisah di Vault untuk mencatat jurnal penyesuaian '
            'saldo nasabah /bank (kredit atau debit terhadap lawan akun kas/treasury).</p>'
            f'<form id="bank-balance-access-request" method="post" action="{BANK_BALANCE_ACCESS_PATH}">'
            f'<input type="hidden" name="csrf" value="{request_csrf}">'
            '<button type="submit" data-confirm="Kirim permintaan elevasi penyesuaian saldo /bank untuk disetujui di Vault?">'
            'Minta Akses Penyesuaian Saldo</button></form>'
        )
    elif elevation["state"] == "pending":
        reference = escape(elevation["public_id"])
        body = (f'<p class="panel-note">Menunggu persetujuan di <a href="{_AUTHORITY_URL}" target="_blank" '
                f'rel="noopener">Vault</a>. Cocokkan referensi <code>{reference}</code>, lalu muat ulang ringkasan.</p>')
    else:
        body = _render_bank_balance_table(rows, action_csrf)
    return (
        '<article class="dashboard-card" id="bank-balance"><div class="card-heading">'
        '<h3 id="heading-bank-balance">Jurnal Penyesuaian Saldo Bank</h3>'
        '<div aria-label="Status elevasi penyesuaian saldo /bank">'
        f'{_render_elevation_badge(elevation, scope="bank-balance", mmss=True)}</div></div>'
        f'{body}</article>'
    )


def _render_bank_balance_fields():
    warning_icon = _vault_icon("warning")
    return (
        '<fieldset id="bank-balance-details" hidden disabled>'
        '<legend>Detail jurnal penyesuaian</legend>'
        '<div class="scope-options">'
        f'<label class="scope-option"><input type="radio" name="direction" value="{BANK_BALANCE_ADJUST_CREDIT}" checked>'
        '<span><strong>Kredit (+ saldo)</strong>'
        '<small>Menambah saldo nasabah dengan lawan akun kas/treasury.</small></span></label>'
        f'<label class="scope-option"><input type="radio" name="direction" value="{BANK_BALANCE_ADJUST_DEBIT}">'
        '<span><strong>Debit (− saldo)</strong>'
        '<small>Mengurangi saldo nasabah dengan lawan akun kas/treasury.</small></span></label></div>'
        '<label class="bank-balance-field">Nominal penyesuaian (Rp)'
        '<input type="text" name="amount_rp" inputmode="numeric" pattern="[0-9]{1,9}" maxlength="9" '
        'placeholder="Contoh: 50000" data-bank-balance-amount required></label>'
        '<label class="bank-balance-field">Alasan koreksi (1–200 karakter)'
        f'<input type="text" name="reason" maxlength="{MAX_BANK_BALANCE_ADJUST_REASON_LENGTH}" '
        'placeholder="Contoh: Koreksi selisih settlement" data-bank-balance-reason required></label>'
        '<div class="balance-preview" aria-live="polite">'
        '<span>Pratinjau saldo:</span> <strong data-balance-before>—</strong> '
        '<span aria-hidden="true">→</span> <strong data-balance-after>—</strong></div>'
        '<div class="impact-callout impact-warning" id="bank-balance-impact" role="note">'
        f'<strong class="impact-heading">{warning_icon}Peringatan Dampak Finansial</strong>'
        '<p data-bank-balance-impact-text></p></div>'
        '<label class="confirm-check">'
        '<input type="checkbox" name="confirmation" value="confirmed" data-bank-balance-confirm required>'
        'Saya memahami bahwa aksi ini menulis jurnal penyesuaian terhadap saldo nasabah dan lawan akun '
        'kas/treasury.</label></fieldset>'
    )


def _render_work_session_table(rows, csrf):
    if rows is None:
        return '<p class="panel-note">Tidak tersedia.</p>'
    if not rows:
        return '<p class="panel-note">Belum ada profil atau sesi pekerja /work.</p>'
    entries = []
    for row in rows:
        username = row["username"]
        escaped_user = escape(username)
        suspended = row["suspended"]
        if suspended is True:
            status_badge = _availability("Ditangguhkan", "unavailable")
        elif suspended is False:
            status_badge = _availability("Aktif", "ok")
        else:
            status_badge = _availability("Tidak tersedia", "neutral")
        orphan_note = '<small class="panel-note">Di luar profil</small>' if not row["in_profiles"] else ""
        count_text = escape(str(row["active_sessions"]))
        action_cell = (
            f'<div class="row-actions"><form method="post" action="{ACTIONS_PATH}">'
            f'<input type="hidden" name="csrf" value="{csrf}">'
            f'<input type="hidden" name="capability" value="{WORK_SESSION_REVOKE}">'
            f'<input type="hidden" name="target_id" value="{escaped_user}">'
            f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
            f'<button type="button" class="action-danger" data-work-session-action '
            f'data-confirm="Cabut semua sesi pekerja /work untuk {escaped_user}?">'
            'Cabut Sesi Pekerja</button></form></div>'
        )
        entries.append(
            f'<tr><th scope="row"><div class="account-user"><code>{escaped_user}</code></div>{orphan_note}</th>'
            f'<td>{status_badge}</td><td>{count_text}</td><td>{action_cell}</td></tr>'
        )
    return (
        '<div class="table-scroll" data-work-session-table tabindex="0" role="region" '
        'aria-labelledby="heading-work-sessions">'
        '<table class="account-table work-session-table" aria-labelledby="heading-work-sessions">'
        '<thead><tr><th scope="col">Pekerja</th><th scope="col">Status</th>'
        '<th scope="col">Sesi <code>WRKS-</code> aktif</th>'
        f'<th scope="col">Aksi</th></tr></thead><tbody>{"".join(entries)}</tbody></table></div>'
    )


def _render_work_session_panel(elevation, rows, request_csrf, action_csrf):
    if elevation is None:
        body = '<p class="panel-note">Tidak tersedia.</p>'
    elif elevation["state"] == "inactive":
        body = (
            '<p class="panel-note">Ajukan persetujuan terpisah di Vault untuk mencabut sesi aktif pekerja '
            '<code>WRKS-</code> di /work tanpa menyentuh sesi /bank.</p>'
            f'<form id="work-session-access-request" method="post" action="{WORK_SESSION_ACCESS_PATH}">'
            f'<input type="hidden" name="csrf" value="{request_csrf}">'
            '<button type="submit" data-confirm="Kirim permintaan elevasi pencabutan sesi pekerja /work untuk disetujui di Vault?">'
            'Minta Akses Cabut Sesi Pekerja</button></form>'
        )
    elif elevation["state"] == "pending":
        reference = escape(elevation["public_id"])
        body = (f'<p class="panel-note">Menunggu persetujuan di <a href="{_AUTHORITY_URL}" target="_blank" '
                f'rel="noopener">Vault</a>. Cocokkan referensi <code>{reference}</code>, lalu muat ulang ringkasan.</p>')
    else:
        body = _render_work_session_table(rows, action_csrf)
    return (
        '<article class="dashboard-card" id="work-sessions"><div class="card-heading">'
        '<h3 id="heading-work-sessions">Sesi Aktif Pekerja (<code>/work</code>)</h3>'
        '<div aria-label="Status elevasi pencabutan sesi pekerja /work">'
        f'{_render_elevation_badge(elevation, scope="work-session", mmss=True)}</div></div>'
        f'{body}</article>'
    )


def _render_work_session_fields():
    warning_icon = _vault_icon("warning")
    return (
        '<fieldset id="work-session-details" hidden disabled>'
        '<div class="impact-callout impact-warning" id="work-session-impact" role="note">'
        f'<strong class="impact-heading">{warning_icon}Peringatan Dampak Operator</strong>'
        '<p>Pencabutan ini segera memutus seluruh sesi pekerja <code>WRKS-</code> milik target di '
        '<code>/work</code> sehingga pekerja harus login ulang. Sesi <code>/bank</code> dan sesi admin '
        '<code>/work</code> tidak disentuh.</p></div>'
        '<label class="confirm-check">'
        '<input type="checkbox" name="confirmation" value="confirmed" data-work-session-confirm required>'
        'Saya memahami dampaknya dan mengonfirmasi pencabutan sesi pekerja ini.</label></fieldset>'
    )


def _render_work_shop_status(journal, csrf):
    if journal is None:
        return '<p class="panel-note">Tidak tersedia.</p>'
    recoverable = journal["recoverable"] is True
    labels = {
        "none": ("Tidak Ada", "neutral"),
        "pending": ("Pending (Dapat Dipulihkan)", "unavailable"),
        "committed": ("Committed", "ok"),
        "rolled_back": ("Rolled Back", "ok"),
    }
    state = journal["state"]
    if state == "pending" and not recoverable:
        state = "corrupt"
    label, style = labels.get(state, ("Korup / Perlu Cek Manual", "unavailable"))
    badge = f'<p class="panel-note">Status jurnal {_availability(label, style)}</p>'
    if not recoverable:
        return badge + '<button class="action-danger" type="button" disabled>Rollback Jurnal Pending</button>'
    return badge + (
        f'<form method="post" action="{ACTIONS_PATH}">'
        f'<input type="hidden" name="csrf" value="{csrf}">'
        f'<input type="hidden" name="capability" value="{WORK_SHOP_RECOVER}">'
        f'<input type="hidden" name="target_id" value="{escape(journal["target_id"])}">'
        f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
        '<button type="button" class="action-danger" data-work-shop-action '
        'data-confirm="Rollback jurnal transaksi Shop yang macet?">Rollback Jurnal Pending</button></form>'
    )


def _render_work_shop_panel(elevation, journal, request_csrf, action_csrf):
    if elevation["state"] == "inactive":
        body = (
            f'<form id="work-shop-access-request" method="post" action="{WORK_SHOP_ACCESS_PATH}">'
            f'<input type="hidden" name="csrf" value="{request_csrf}">'
            '<button type="submit" data-confirm="Kirim permintaan elevasi pemulihan jurnal Shop ke Vault?">'
            'Minta Akses Pemulihan Jurnal Shop</button></form>'
        )
    elif elevation["state"] == "pending":
        reference = escape(elevation["public_id"])
        body = (f'<p class="panel-note">Menunggu persetujuan di <a href="{_AUTHORITY_URL}" target="_blank" '
                f'rel="noopener">Vault 7861</a>. Cocokkan referensi <code>{reference}</code>, lalu muat ulang ringkasan.</p>')
    else:
        body = _render_work_shop_status(journal, action_csrf)
    return (
        '<article class="dashboard-card" id="work-shop-recovery"><div class="card-heading">'
        '<h3>Pemulihan Jurnal Shop (<code>.shop_transaction.json</code>)</h3>'
        '<div aria-label="Status elevasi pemulihan jurnal Shop">'
        f'{_render_elevation_badge(elevation, scope="work-shop", mmss=True)}</div></div>'
        f'{body}</article>'
    )


def _render_work_shop_fields():
    return (
        '<fieldset id="work-shop-details" hidden disabled>'
        '<div class="impact-callout impact-danger" role="note">'
        f'<strong class="impact-heading">{_vault_icon("warning")}Peringatan Dampak Rollback</strong>'
        '<p>Rollback mengembalikan <code>bank_ledger.json</code> dan <code>work_profiles.json</code> '
        'ke snapshot sebelum transaksi Shop yang macet, termasuk saldo rupiah dan Celeste Coin.</p></div>'
        '<label class="confirm-check">'
        '<input type="checkbox" name="confirmation" value="confirmed" data-work-shop-confirm required>'
        'Saya memahami dampaknya dan mengonfirmasi rollback jurnal Shop.</label></fieldset>'
    )


def _render_work_coin_targets(snapshot, csrf, *, expired):
    if snapshot is None:
        return '<p class="panel-note">Tidak tersedia.</p>'
    journal_pending = snapshot["shop_journal_pending"]
    warning = (
        '<p class="panel-note" role="status">Pulihkan jurnal Shop terlebih dahulu untuk menyesuaikan Celeste Coin.</p>'
        if journal_pending else ""
    )
    total = f'{snapshot["total_coin"]:,}'.replace(",", ".")
    summary = f'{warning}<p class="panel-note">Total saldo pekerja: <strong>{total} Coin</strong></p>'
    if not snapshot["targets"]:
        return summary + '<p class="panel-note">Belum ada profil pekerja /work.</p>'
    disabled = " disabled" if journal_pending or expired else ""
    entries = []
    for row in snapshot["targets"]:
        username = escape(row["username"])
        badge = _availability("Ditangguhkan", "unavailable") if row["suspended"] else _availability("Aktif", "ok")
        balance = row["celeste_coin"]
        balance_text, action = "—", "—"
        if balance is not None:
            balance_text = f'{balance:,}'.replace(",", ".") + " Coin"
            action = (
                f'<form method="post" action="{ACTIONS_PATH}">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="capability" value="{WORK_COIN_ADJUST}">'
                f'<input type="hidden" name="target_id" value="{username}">'
                f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
                f'<button type="button" data-work-coin-action data-current-coin="{balance}" '
                f'data-confirm="Sesuaikan Celeste Coin untuk {username}?"{disabled}>Sesuaikan Coin</button></form>'
            )
        entries.append(
            f'<tr><th scope="row"><div class="account-user"><code>{username}</code></div></th>'
            f'<td>{badge}</td><td>{balance_text}</td><td>{action}</td></tr>'
        )
    return summary + (
        '<div class="table-scroll" tabindex="0" role="region" aria-labelledby="heading-work-coin">'
        '<table class="account-table" aria-labelledby="heading-work-coin">'
        '<thead><tr><th scope="col">Pekerja</th><th scope="col">Status</th>'
        '<th scope="col">Saldo</th><th scope="col">Aksi</th></tr></thead>'
        f'<tbody>{"".join(entries)}</tbody></table></div>'
    )


def _render_work_coin_panel(elevation, snapshot, request_csrf, action_csrf):
    if elevation["state"] == "inactive":
        body = (
            f'<form id="work-coin-access-request" method="post" action="{WORK_COIN_ACCESS_PATH}">'
            f'<input type="hidden" name="csrf" value="{request_csrf}">'
            '<button type="submit" data-confirm="Kirim permintaan akses penyesuaian Coin ke Vault?">'
            'Minta Akses Penyesuaian Coin</button></form>'
        )
    elif elevation["state"] == "pending":
        reference = escape(elevation["public_id"])
        body = (f'<p class="panel-note">Menunggu persetujuan di <a href="{_AUTHORITY_URL}" target="_blank" '
                f'rel="noopener">Vault 7861</a>. Cocokkan referensi <code>{reference}</code>, lalu muat ulang ringkasan.</p>')
    else:
        body = _render_work_coin_targets(snapshot, action_csrf, expired=elevation["remaining_seconds"] <= 0)
    return (
        '<article class="dashboard-card" id="work-coin-adjust"><div class="card-heading">'
        '<h3 id="heading-work-coin">Penyesuaian Celeste Coin (<code>/work</code>)</h3>'
        '<div aria-label="Status elevasi penyesuaian Coin">'
        f'{_render_elevation_badge(elevation, scope="work-coin", mmss=True)}</div></div>'
        f'{body}</article>'
    )


def _render_work_coin_fields():
    return (
        '<fieldset id="work-coin-details" hidden disabled>'
        '<legend>Detail penyesuaian Coin</legend>'
        '<label class="work-coin-field">Arah penyesuaian<select name="direction">'
        '<option value="credit">Kredit (+ Coin)</option><option value="debit">Debit (− Coin)</option></select></label>'
        '<label class="work-coin-field">Jumlah Coin (1–100.000)'
        '<input type="text" name="amount_coin" inputmode="numeric" pattern="[0-9]{1,6}" maxlength="6" '
        f'data-max-coin="{MAX_WORK_COIN_ADJUST_AMOUNT}" required></label>'
        '<label class="work-coin-field">Alasan koreksi (1–200 karakter)'
        '<input type="text" name="reason" required></label>'
        '<div class="balance-preview" aria-live="polite">'
        '<span>Pratinjau saldo:</span> <strong data-coin-before>—</strong> '
        '<span>→</span> <strong data-coin-after>—</strong></div>'
        '<div class="impact-callout impact-warning" id="work-coin-impact" role="note">'
        f'<strong class="impact-heading">{_vault_icon("warning")}Peringatan Dampak Ekonomi</strong>'
        '<p data-work-coin-impact-text></p></div>'
        '<label class="confirm-check">'
        '<input type="checkbox" name="confirmation" value="confirmed" data-work-coin-confirm required>'
        'Saya memahami dampak terhadap saldo pekerja dan suplai Celeste Coin.</label></fieldset>'
    )


def _render_work_admin_session_table(rows, csrf):
    if rows is None:
        return '<p class="panel-note">Tidak tersedia.</p>'
    if not rows:
        return '<p class="panel-note">Belum ada akun admin /work.</p>'
    entries = []
    for row in rows:
        username = row["username"]
        escaped_user = escape(username)
        count_text = escape(str(row["active_sessions"]))
        action_cell = (
            f'<div class="row-actions"><form method="post" action="{ACTIONS_PATH}">'
            f'<input type="hidden" name="csrf" value="{csrf}">'
            f'<input type="hidden" name="capability" value="{WORK_ADMIN_SESSION_REVOKE}">'
            f'<input type="hidden" name="target_id" value="{escaped_user}">'
            f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
            f'<button type="button" class="action-danger" data-work-admin-session-action '
            f'data-confirm-word="{escape(WORK_ADMIN_SESSION_REVOKE_CONFIRMATION, quote=True)}" '
            f'data-confirm="Cabut seluruh sesi admin /work untuk {escaped_user}?">'
            'Cabut Sesi Admin</button></form></div>'
        )
        entries.append(
            f'<tr><th scope="row"><div class="account-user"><code>{escaped_user}</code></div></th>'
            f'<td><span class="tier-badge">work_admin</span></td><td>{count_text}</td>'
            f'<td>{action_cell}</td></tr>'
        )
    return (
        '<div class="table-scroll" data-work-admin-session-table tabindex="0" role="region" '
        'aria-labelledby="heading-work-admin-sessions">'
        '<table class="account-table work-admin-session-table" aria-labelledby="heading-work-admin-sessions">'
        '<thead><tr><th scope="col">Akun Admin</th><th scope="col">Role</th>'
        '<th scope="col">Sesi <code>WADM-</code> aktif</th>'
        f'<th scope="col">Aksi</th></tr></thead><tbody>{"".join(entries)}</tbody></table></div>'
    )


def _render_work_admin_session_panel(rows, action_csrf):
    body = _render_work_admin_session_table(rows, action_csrf)
    return (
        '<article class="dashboard-card" id="work-admin-sessions">'
        '<div class="card-heading">'
        '<h3 id="heading-work-admin-sessions">Sesi Admin <code>/work</code> (<code>work_admin</code>)</h3>'
        '</div>'
        '<p class="panel-note">Mencabut seluruh token sesi admin <code>WADM-</code> target tanpa menghapus '
        'akun pada <code>work_users.json</code>.</p>'
        f'{body}</article>'
    )


def _render_work_admin_session_fields():
    warning_icon = _vault_icon("warning")
    word = escape(WORK_ADMIN_SESSION_REVOKE_CONFIRMATION, quote=True)
    return (
        '<fieldset id="work-admin-session-details" hidden disabled>'
        '<div class="impact-callout impact-danger" id="work-admin-session-impact" role="note">'
        f'<strong class="impact-heading">{warning_icon}Peringatan Dampak Sovereign</strong>'
        '<p>Pencabutan ini segera memutus seluruh sesi admin <code>WADM-</code> milik target sehingga admin '
        'harus login ulang. Akun admin di <code>work_users.json</code> tidak dihapus dan sesi pekerja '
        '<code>/work</code> tidak disentuh.</p></div>'
        '<label class="bank-confirm-label">'
        f'<span>Ketik <strong data-work-admin-confirm-word>{word}</strong> untuk melanjutkan</span>'
        '<input type="text" name="confirmation" data-work-admin-session-input autocomplete="off" required>'
        '</label></fieldset>'
    )


_WORK_ECONOMY_LABELS = {
    "idr_per_coin": "Kurs (Rp per Coin)",
    "cashout_fee_pct": "Potongan Cashout (%)",
    "min_cashout_coin": "Minimum Cashout (Coin)",
    "daily_cap_coin": "Plafon Hadiah Misi Harian (Coin)",
    "daily_cashout_cap_coin": "Plafon Cashout Harian (Coin, 0 = tanpa plafon)",
    "topup_spread_pct": "Spread Top-up (%)",
}


def _work_economy_risk_class(risk_level):
    return {
        "Rendah": "guide-risk-low",
        "Moderat": "guide-risk-moderate",
        "Tinggi": "guide-risk-high",
        "Kritis": "guide-risk-critical",
    }.get(risk_level, "")


def _format_rp_compact(value):
    sign = "−" if value < 0 else ""
    amount = abs(value)
    if amount >= 1_000_000:
        scaled = amount / 1_000_000
        text = str(int(scaled)) if scaled.is_integer() else f"{scaled:.1f}".replace(".", ",")
        return f"{sign}{text}jt"
    if amount >= 1_000:
        scaled = amount / 1_000
        text = str(int(scaled)) if scaled.is_integer() else f"{scaled:.1f}".replace(".", ",")
        return f"{sign}{text}rb"
    return f"{sign}{amount:,}".replace(",", ".")


def _economy_svg(kind):
    paths = {
        "warn": "M8 2.5 14 13H2L8 2.5Zm0 4.2v3m0 1.8h.01",
        "danger": "M8 2.5 14 13H2L8 2.5Zm0 4.2v3m0 1.8h.01",
        "ok": "M3.5 8.5 6.5 11.5 12.5 4.5",
        "arrow-right": "M2.5 8h10.5M9.5 4.5 13 8l-3.5 3.5",
        "arrow-left": "M13.5 8H3M6.5 4.5 3 8l3.5 3.5",
    }
    return (
        '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true">'
        f'<path d="{paths[kind]}" stroke="currentColor" stroke-width="1.6" '
        'stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )


def _work_economy_param_status(field, value, default_idr, risk_level):
    tight = risk_level != "Rendah"
    if field == "idr_per_coin":
        if value == default_idr:
            return "Stabil", "status-ideal"
        if value > default_idr:
            if risk_level in ("Tinggi", "Kritis"):
                return "Rawan", "status-risky"
            return "Waspada", "status-tighten"
        return "Turun", "status-tighten"
    if field == "cashout_fee_pct":
        if not tight:
            if value == 0:
                return "Rawan", "status-risky"
            return ("Ideal", "status-ideal") if 8 <= value <= 12 else ("Perketat", "status-tighten")
        if value < 8:
            return "Rawan", "status-risky"
        return ("Ideal", "status-ideal") if 12 <= value <= 18 else ("Perketat", "status-tighten")
    if field == "min_cashout_coin":
        if 50 <= value <= 150:
            return "Ideal", "status-ideal"
        return ("Rawan", "status-risky") if value < 25 else ("Perketat", "status-tighten")
    if field == "daily_cap_coin":
        if not tight:
            if 25 <= value <= 50:
                return "Ideal", "status-ideal"
            return ("Rawan", "status-risky") if value > 100 else ("Perketat", "status-tighten")
        if 15 <= value <= 30:
            return "Ideal", "status-ideal"
        return ("Rawan", "status-risky") if value > 50 else ("Perketat", "status-tighten")
    if field == "daily_cashout_cap_coin":
        if value == 0:
            return "Rawan", "status-risky"
        if not tight:
            return ("Ideal", "status-ideal") if 150 <= value <= 300 else ("Perketat", "status-tighten")
        if 100 <= value <= 150:
            return "Ideal", "status-ideal"
        return ("Rawan", "status-risky") if value > 300 else ("Perketat", "status-tighten")
    if field == "topup_spread_pct":
        if value == 0:
            return "Rawan", "status-risky"
        return ("Ideal", "status-ideal") if 2 <= value <= 5 else ("Perketat", "status-tighten")
    return "—", ""


def _render_work_economy_left_visuals(snapshot):
    policy = snapshot["policy"]
    diff_rp = snapshot["treasury_balance_rp"] - snapshot["estimated_liability_rp"]
    ratio = snapshot["coverage_ratio_pct"]
    if ratio is None:
        marker_vis = ' visibility="hidden"'
        marker_cx = "0.0"
        before_r, before_fill = "4.5", "#94a3b8"
        after_r, after_stroke, after_sw = "5.0", "#f0f9ff", "1.5"
        overlap_hidden = " hidden"
    else:
        marker_vis = ""
        marker_cx = f"{min(max(ratio, 0.0), 125.0) * 2:.1f}"
        before_r, before_fill = "7.4", "#64748b"
        after_r, after_stroke, after_sw = "3.8", "#0f172a", "1.2"
        overlap_hidden = ""

    gauge = (
        '<section class="economy-gauge-card" aria-label="Meteran Rasio Cakupan">'
        '<div class="gauge-header"><h4>Meteran Rasio Cakupan</h4>'
        '<div class="gauge-legend">'
        '<span><i class="gauge-dot gauge-dot-before"></i>Sebelum</span>'
        '<span><i class="gauge-dot gauge-dot-after"></i>Sesudah</span>'
        f'<span class="gauge-overlap-note" data-gauge-overlap{overlap_hidden}>Sama</span>'
        '</div></div>'
        '<svg class="economy-gauge-svg" viewBox="0 0 250 40" role="img" '
        'aria-label="Meteran zona risiko rasio cakupan 0 hingga 125 persen">'
        '<rect x="0" y="13" width="100" height="12" rx="3" fill="#7f1d1d" opacity=".82"/>'
        '<rect x="100" y="13" width="50" height="12" fill="#9a3412" opacity=".85"/>'
        '<rect x="150" y="13" width="50" height="12" fill="#a16207" opacity=".88"/>'
        '<rect x="200" y="13" width="50" height="12" rx="3" fill="#166534" opacity=".9"/>'
        '<line x1="100" y1="10" x2="100" y2="28" stroke="#cbd5e1" stroke-width=".9" opacity=".65"/>'
        '<line x1="150" y1="10" x2="150" y2="28" stroke="#cbd5e1" stroke-width=".9" opacity=".65"/>'
        '<line x1="200" y1="10" x2="200" y2="28" stroke="#cbd5e1" stroke-width=".9" opacity=".65"/>'
        f'<circle data-gauge-before cx="{marker_cx}" cy="19" r="{before_r}" fill="{before_fill}" stroke="#f8fafc" stroke-width="1.5"{marker_vis}/>'
        f'<circle data-gauge-after cx="{marker_cx}" cy="19" r="{after_r}" fill="#38bdf8" stroke="{after_stroke}" stroke-width="{after_sw}"{marker_vis}/>'
        '<text x="2" y="38" fill="#94a3b8" font-size="7.2">0%</text>'
        '<text x="93" y="38" fill="#cbd5e1" font-size="7.2">50%</text>'
        '<text x="143" y="38" fill="#cbd5e1" font-size="7.2">75%</text>'
        '<text x="190" y="38" fill="#cbd5e1" font-size="7.2">100%</text>'
        '<text x="228" y="38" fill="#94a3b8" font-size="7.2">125%+</text>'
        '</svg>'
        '<div class="gauge-zones">'
        '<span data-zone="kritis">Kritis &lt;50%</span>'
        '<span data-zone="tinggi">Tinggi 50–74%</span>'
        '<span data-zone="moderat">Moderat 75–99%</span>'
        '<span data-zone="rendah">Rendah ≥100%</span>'
        '</div></section>'
    )

    chips = []
    if diff_rp < 0:
        chips.append(("danger", f"Kurang Kas: −{_format_rp(abs(diff_rp))}"))
    else:
        chips.append(("ok", f"Surplus Kas: +{_format_rp(diff_rp)}"))
    if policy["daily_cashout_cap_coin"] == 0:
        chips.append(("warn", "Tanpa Rem Harian"))
    else:
        cap_txt = f"{policy['daily_cashout_cap_coin']:,}".replace(",", ".")
        chips.append(("ok", f"Rem Harian: {cap_txt} Coin"))
    if policy["cashout_fee_pct"] == 0:
        chips.append(("warn", "Fee Cashout: 0%"))
    else:
        chips.append(("ok", f"Fee Masuk Kas: {policy['cashout_fee_pct']}%"))
    if policy["topup_spread_pct"] == 0:
        chips.append(("warn", "Spread Top-up: 0%"))
    else:
        chips.append(("ok", f"Spread Top-up: {policy['topup_spread_pct']}%"))
    chips_html = "".join(
        f'<span class="status-chip" data-chip-tone="{tone}">{_economy_svg(tone)}{escape(text)}</span>'
        for tone, text in chips
    )
    return gauge + f'<div class="economy-status-strip" data-economy-chips aria-live="polite">{chips_html}</div>'


def _render_work_economy_guide(snapshot):
    policy = snapshot["policy"]
    liability_rp = snapshot["estimated_liability_rp"]
    treasury_rp = snapshot["treasury_balance_rp"]
    diff_rp = treasury_rp - liability_rp
    ratio = snapshot["coverage_ratio_pct"]
    coverage = "—" if ratio is None else f"{ratio:,.2f}".translate(str.maketrans(",.", ".,")) + "%"
    base_cov_attr = "" if ratio is None else f"{ratio:.4f}"
    risk_raw = snapshot["risk_level"]
    risk = escape(risk_raw)
    risk_cls = _work_economy_risk_class(risk_raw)
    is_tight = risk_raw != "Rendah"

    if diff_rp >= 0:
        surplus_text = f"Surplus +{_format_rp(diff_rp)}"
        surplus_tone = "ok"
    else:
        surplus_text = f"Defisit −{_format_rp(abs(diff_rp))}"
        surplus_tone = "danger"

    gross_100 = 100 * policy["idr_per_coin"]
    topup_spread = (gross_100 * policy["topup_spread_pct"] + 99) // 100
    topup_total = gross_100 + topup_spread
    cashout_fee = gross_100 * policy["cashout_fee_pct"] // 100
    cashout_net = gross_100 - cashout_fee
    cashout_warn_hidden = "" if treasury_rp < cashout_net else " hidden"
    cashout_warn_title = (
        f' title="Kas kurang {_format_rp(cashout_net - treasury_rp)} untuk cashout 100 Coin"'
        if treasury_rp < cashout_net
        else ""
    )

    ref_mode = f"Ketat · {risk}" if is_tight else "Normal · Rendah"
    matrix_defs = (
        ("idr_per_coin", "Kurs", _format_rp(policy["idr_per_coin"]), "Stabil"),
        ("cashout_fee_pct", "Fee Cashout", f"{policy['cashout_fee_pct']}%", "12–18%" if is_tight else "8–12%"),
        ("min_cashout_coin", "Min. Cashout", f"{policy['min_cashout_coin']:,}".replace(",", "."), "50–150"),
        ("daily_cap_coin", "Plafon Misi", f"{policy['daily_cap_coin']:,}".replace(",", "."), "15–30" if is_tight else "25–50"),
        ("daily_cashout_cap_coin", "Plafon Cashout", f"{policy['daily_cashout_cap_coin']:,}".replace(",", "."), "100–150" if is_tight else "150–300"),
        ("topup_spread_pct", "Spread Top-up", f"{policy['topup_spread_pct']}%", "2–5%"),
    )
    rows_html = []
    for field, label, current_text, ideal_text in matrix_defs:
        status_label, status_cls = _work_economy_param_status(field, policy[field], policy["idr_per_coin"], risk_raw)
        active_cls = ' class="is-active"' if field == "idr_per_coin" else ""
        rows_html.append(
            f'<tr data-matrix-row="{field}"{active_cls}>'
            f'<th scope="row">{escape(label)}</th>'
            f'<td data-matrix-current>{escape(current_text)}</td>'
            f'<td data-matrix-ideal>{escape(ideal_text)}</td>'
            f'<td><span class="guide-status-chip {status_cls}" data-matrix-status>{status_label}</span></td></tr>'
        )

    return (
        f'<aside class="work-economy-guide" id="work-economy-guide" '
        f'aria-labelledby="work-economy-guide-title" data-base-risk="{risk}" data-base-coverage="{base_cov_attr}">'
        '<div class="guide-header">'
        '<h4 id="work-economy-guide-title">Panduan &amp; Saran Ideal</h4>'
        '<span class="guide-tag">Baca-saja · Live</span></div>'
        '<div class="guide-kpi-row">'
        '<div class="guide-kpi-card"><span class="guide-card-label">Rasio Cakupan</span>'
        '<div class="guide-kpi-val">'
        f'<span>{coverage}</span><span aria-hidden="true">→</span>'
        f'<strong data-guide-coverage-after>{coverage}</strong></div>'
        '<span class="guide-delta" data-guide-coverage-delta data-delta-tone="flat">+0,00%</span></div>'
        '<div class="guide-kpi-card"><span class="guide-card-label">Risiko Suplai</span>'
        '<div class="guide-kpi-val">'
        f'<span class="guide-risk-badge {risk_cls}">{risk}</span>'
        '<span aria-hidden="true">→</span>'
        f'<span class="guide-risk-badge {risk_cls}" data-guide-risk-after>{risk}</span></div>'
        f'<span class="guide-surplus" data-guide-surplus data-surplus-tone="{surplus_tone}">'
        f'{escape(surplus_text)}</span></div></div>'
        '<div class="guide-flow-row">'
        '<div class="guide-flow-card">'
        '<div class="guide-flow-head"><span class="guide-flow-tag">TOP-UP · 100 Coin</span></div>'
        '<div class="guide-flow-track">'
        f'<span>User <strong data-sim-topup-user>−{_format_rp(topup_total)}</strong></span>'
        f'{_economy_svg("arrow-right")}'
        f'<span>Kas <strong data-sim-topup-kas>+{_format_rp(topup_total)}</strong></span></div>'
        f'<span class="guide-flow-sub">Pokok <span data-sim-topup-gross>{_format_rp_compact(gross_100)}</span> '
        f'· Spread <span data-sim-topup-spread>{_format_rp_compact(topup_spread)}</span></span></div>'
        '<div class="guide-flow-card">'
        '<div class="guide-flow-head"><span class="guide-flow-tag">CASHOUT · 100 Coin</span>'
        f'<span class="guide-flow-warn" data-sim-cashout-warn{cashout_warn_hidden}{cashout_warn_title}>'
        f'{_economy_svg("warn")}Kas kurang</span></div>'
        '<div class="guide-flow-track">'
        f'<span>User <strong data-sim-cashout-user>+{_format_rp(cashout_net)}</strong></span>'
        f'{_economy_svg("arrow-left")}'
        f'<span>Kas <strong data-sim-cashout-kas>−{_format_rp(cashout_net)}</strong></span></div>'
        f'<span class="guide-flow-sub">Fee <span data-sim-cashout-fee>+{_format_rp_compact(cashout_fee)}</span> '
        'ke Kas</span></div></div>'
        '<section class="guide-matrix-card" aria-label="Matriks Saat Ini vs Ideal">'
        '<div class="guide-matrix-head"><h5>Saat Ini vs Ideal</h5>'
        f'<span class="guide-mode-pill" data-guide-ref-mode>{ref_mode}</span></div>'
        '<table class="guide-matrix"><thead><tr>'
        '<th scope="col">Parameter</th><th scope="col">Saat Ini</th>'
        '<th scope="col">Ideal</th><th scope="col">Status</th>'
        f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table>'
        '<div class="guide-impact-bar" aria-live="polite">'
        '<strong data-guide-impact-name>Kurs</strong>'
        '<span>·</span><span><span data-guide-impact-label1>Liabilitas</span>: <b data-guide-impact-val1>=</b></span>'
        '<span>·</span><span><span data-guide-impact-label2>Cakupan</span>: <b data-guide-impact-val2>=</b></span>'
        '<span>·</span><span data-guide-impact-note>Tidak ada efek windfall</span></div>'
        '<div class="guide-matrix-head"><small>Saran referensi (bukan aturan wajib)</small></div>'
        '</section></aside>'
    )


_TREND_RISK_COLORS = {
    "Rendah": "#22c55e",
    "Moderat": "#eab308",
    "Tinggi": "#f97316",
    "Kritis": "#ef4444",
}


def _format_pct_id(value):
    return f"{value:,.2f}".translate(str.maketrans(",.", ".,")) + "%"


def _render_work_economy_trend_svg(records):
    chart_records = list(records[-30:])
    x0, x1 = 50.0, 556.0
    y0, y1 = 28.0, 166.0
    width = x1 - x0
    height = y1 - y0
    non_null = [item["coverage_ratio_pct"] for item in chart_records if item["coverage_ratio_pct"] is not None]
    if non_null:
        raw_max = max(non_null)
        padded_max = max(raw_max * 1.18, raw_max + 15.0)
        y_max = max(125.0, float(ceil(padded_max / 25.0) * 25))
        y_min = min(0.0, float((int(min(non_null)) // 25) * 25))
    else:
        y_max = 125.0
        y_min = 0.0
    span = y_max - y_min if y_max > y_min else 125.0

    def map_x(index):
        if len(chart_records) == 1:
            return (x0 + x1) / 2.0
        return x0 + (index / (len(chart_records) - 1)) * width

    def map_y(value):
        return y1 - ((value - y_min) / span) * height

    band_parts = []
    for band_lo, band_hi, band_fill, band_opacity, band_label, label_color in (
        (100.0, y_max, "#22c55e", ".07", "Aman / Rendah", "#86efac"),
        (75.0, 100.0, "#eab308", ".06", "Moderat", "#fde047"),
        (50.0, 75.0, "#f97316", ".07", "Tinggi", "#fdba74"),
        (y_min, 50.0, "#ef4444", ".08", "Kritis", "#fca5a5"),
    ):
        lo = max(band_lo, y_min)
        hi = min(band_hi, y_max)
        if hi > lo:
            by_top = map_y(hi)
            by_bot = map_y(lo)
            mid_y = min(max((by_top + by_bot) / 2.0 + 3.0, y0 + 10.0), y1 - 3.0)
            band_parts.append(
                f'<rect x="{x0:.1f}" y="{by_top:.1f}" width="{width:.1f}" '
                f'height="{by_bot - by_top:.1f}" fill="{band_fill}" opacity="{band_opacity}"/>'
                f'<text x="{x1 + 6.0:.1f}" y="{mid_y:.1f}" text-anchor="start" '
                f'fill="{label_color}" font-size="8.6" data-risk-zone="true">{escape(band_label)}</text>'
            )

    grid_parts = []
    for level, color, dashed in (
        (0.0, "#64748b", False),
        (50.0, "#ef4444", True),
        (75.0, "#eab308", True),
        (100.0, "#22c55e", True),
    ):
        if y_min <= level <= y_max:
            ly = map_y(level)
            dash = ' stroke-dasharray="4 4"' if dashed else ""
            grid_parts.append(
                f'<line x1="{x0:.1f}" y1="{ly:.1f}" x2="{x1:.1f}" y2="{ly:.1f}" '
                f'stroke="{color}" stroke-width="1" opacity=".55"{dash}/>'
                f'<text x="{x0 - 6:.1f}" y="{ly + 3.2:.1f}" text-anchor="end" '
                f'fill="#b5c3d8" font-size="9.5">{int(level)}%</text>'
            )
    top_y = map_y(y_max)
    top_label = f"{int(y_max)}%" if y_max > 125.0 else "125%+"
    grid_parts.append(
        f'<line x1="{x0:.1f}" y1="{top_y:.1f}" x2="{x1:.1f}" y2="{top_y:.1f}" '
        'stroke="#3d4d65" stroke-width="1" opacity=".55"/>'
        f'<text x="{x0 - 6:.1f}" y="{top_y + 3.2:.1f}" text-anchor="end" '
        f'fill="#94a3b8" font-size="9.5">{escape(top_label)}</text>'
    )

    last_non_null_idx = max(
        (i for i, item in enumerate(chart_records) if item["coverage_ratio_pct"] is not None),
        default=None,
    )
    show_all_labels = len(chart_records) <= 7

    segments = []
    current_segment = []
    version_markers = []
    point_markers = []
    value_labels = []
    prev = None
    for idx, item in enumerate(chart_records):
        cx = map_x(idx)
        date_esc = escape(item["date"], quote=True)
        pv = item["policy_version"]
        fv = item["formula_version"]
        risk = item["risk_level"]
        risk_esc = escape(risk, quote=True)
        if prev is not None and (prev["formula_version"], prev["policy_version"]) != (fv, pv):
            label_x = min(max(cx, x0 + 24.0), x1 - 24.0)
            prev_tag = f"K{prev['policy_version']}/R{prev['formula_version']}"
            curr_tag = f"K{pv}/R{fv}"
            version_markers.append(
                f'<g data-version-change="true">'
                f'<line x1="{cx:.1f}" y1="{y0:.1f}" x2="{cx:.1f}" y2="{y1:.1f}" '
                'stroke="#f59e0b" stroke-width="1.2" stroke-dasharray="4 3" opacity=".85"/>'
                f'<text x="{label_x:.1f}" y="{y0 - 7:.1f}" text-anchor="middle" '
                f'fill="#fef08a" font-size="8.6">{escape(curr_tag)}</text>'
                f'<title>{date_esc}: Perubahan versi {escape(prev_tag)} ke {escape(curr_tag)}</title>'
                '</g>'
            )

        cov = item["coverage_ratio_pct"]
        if cov is None:
            if current_segment:
                segments.append(current_segment)
                current_segment = []
            dy = y0 + 10.0
            diamond = f"{cx:.1f},{dy - 4.8:.1f} {cx + 4.8:.1f},{dy:.1f} {cx:.1f},{dy + 4.8:.1f} {cx - 4.8:.1f},{dy:.1f}"
            point_markers.append(
                f'<g data-null-coverage="true">'
                f'<line x1="{cx:.1f}" y1="{y0:.1f}" x2="{cx:.1f}" y2="{y1:.1f}" '
                'stroke="#94a3b8" stroke-width="1" stroke-dasharray="2 3" opacity=".6"/>'
                f'<polygon points="{diamond}" fill="#101827" stroke="#cbd5e1" stroke-width="1.5"/>'
                f'<title>{date_esc}: Rasio cakupan N/A (Liabilitas Rp 0) · K{pv}/R{fv}</title>'
                '</g>'
            )
        else:
            cy = map_y(cov)
            current_segment.append(f"{cx:.1f},{cy:.1f}")
            color = _TREND_RISK_COLORS.get(risk, "#38bdf8")
            cov_esc = escape(_format_pct_id(cov), quote=True)
            point_markers.append(
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4.2" fill="{color}" '
                'stroke="#f8fafc" stroke-width="1.2" data-coverage-point="true">'
                f'<title>{date_esc}: {cov_esc} ({risk_esc}) · K{pv}/R{fv}</title></circle>'
            )
            if show_all_labels or idx == last_non_null_idx:
                if cx < x0 + 34.0:
                    anchor, lx = "start", max(cx, x0 + 4.0)
                elif cx > x1 - 34.0:
                    anchor, lx = "end", min(cx, x1 - 4.0)
                else:
                    anchor, lx = "middle", cx
                ly = cy + 15.0 if cy - 8.5 < y0 + 11.0 else cy - 8.5
                value_labels.append(
                    f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}" '
                    f'fill="#e2e8f0" font-size="9" font-weight="600" '
                    f'data-point-label="true">{cov_esc}</text>'
                )
        prev = item
    if current_segment:
        segments.append(current_segment)

    line_parts = [
        f'<polyline fill="none" stroke="#38bdf8" stroke-width="2.2" '
        f'stroke-linejoin="round" stroke-linecap="round" points="{" ".join(seg)}"/>'
        for seg in segments if len(seg) >= 2
    ]

    if len(chart_records) == 1:
        label_indices = (0,)
    elif len(chart_records) == 2:
        label_indices = (0, 1)
    else:
        label_indices = (0, len(chart_records) // 2, len(chart_records) - 1)
    x_labels = []
    for idx in label_indices:
        cx = map_x(idx)
        anchor = "start" if idx == 0 and len(chart_records) > 1 else (
            "end" if idx == len(chart_records) - 1 and len(chart_records) > 1 else "middle"
        )
        x_labels.append(
            f'<text x="{cx:.1f}" y="188" text-anchor="{anchor}" fill="#b5c3d8" '
            f'font-size="9.5">{escape(chart_records[idx]["date"])}</text>'
        )

    single_note = (
        '<p class="trend-single-note">Baru 1 snapshot — butuh minimal 2 tanggal berbeda '
        'untuk membentuk garis tren.</p>'
        if len(chart_records) == 1 else ""
    )

    return (
        '<div class="trend-chart-wrap">'
        '<svg class="economy-trend-svg" viewBox="0 0 660 204" role="img" '
        'aria-label="Grafik tren harian rasio cakupan ekonomi work dan bank">'
        f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{width:.1f}" height="{height:.1f}" '
        'rx="4" fill="#101827" stroke="#2c3a52" stroke-width="1"/>'
        f'{"".join(band_parts)}{"".join(grid_parts)}{"".join(version_markers)}'
        f'{"".join(line_parts)}{"".join(point_markers)}{"".join(value_labels)}'
        f'{"".join(x_labels)}</svg>{single_note}'
        '<div class="trend-legend">'
        '<span class="trend-legend-item"><i class="trend-swatch-line"></i>Rasio Cakupan (%)</span>'
        '<span class="trend-legend-item"><i class="trend-swatch-na"></i>Liabilitas 0 (N/A)</span>'
        '<span class="trend-legend-item"><i class="trend-swatch-ver"></i>Perubahan Versi Rumus/Kebijakan</span>'
        '<span class="trend-legend-item trend-kr-note"><strong>K</strong> = Versi Kebijakan '
        '(<code>policy_version</code>), <strong>R</strong> = Versi Rumus (<code>formula_version</code>)</span>'
        '</div></div>'
    )


def _render_work_economy_trend(history, snapshot_csrf):
    count_pill = ""
    if isinstance(history, list):
        count_pill = f'<span class="trend-count-pill">{len(history)} / 365 hari</span>'
    save_form = (
        f'<form method="post" action="{WORK_ECONOMY_SNAPSHOT_PATH}" id="work-economy-snapshot-form">'
        f'<input type="hidden" name="csrf" value="{escape(snapshot_csrf, quote=True)}">'
        '<button class="trend-save-btn" type="submit">Simpan Snapshot Hari Ini</button></form>'
    )
    header = (
        '<section class="work-economy-trend" id="work-economy-trend" '
        'aria-labelledby="work-economy-trend-title">'
        '<div class="trend-header">'
        f'<div class="trend-header-title"><h4 id="work-economy-trend-title">Tren Harian Rasio Cakupan</h4>'
        f'{count_pill}</div>{save_form}</div>'
    )
    if history is None:
        return header + '<p class="trend-unavailable">Riwayat snapshot tidak tersedia.</p></section>'
    if not history:
        return header + (
            '<p class="trend-empty">Belum ada snapshot harian tersimpan. '
            'Tekan <strong>Simpan Snapshot Hari Ini</strong> untuk mulai mencatat tren rasio cakupan.</p></section>'
        )

    chart_html = _render_work_economy_trend_svg(history)
    version_changed = set()
    for idx in range(1, len(history)):
        prev_item = history[idx - 1]
        curr_item = history[idx]
        if (prev_item["formula_version"], prev_item["policy_version"]) != (
            curr_item["formula_version"], curr_item["policy_version"]
        ):
            version_changed.add(curr_item["date"])

    table_rows = []
    for item in reversed(history[-14:]):
        date_esc = escape(item["date"])
        cov = item["coverage_ratio_pct"]
        cov_html = (
            '<span class="trend-na-pill">N/A (Liab. 0)</span>'
            if cov is None else escape(_format_pct_id(cov))
        )
        supply_txt = f"{item['coin_supply']:,}".replace(",", ".")
        ver_text = f"K{item['policy_version']} / R{item['formula_version']}"
        ver_badge = '<span class="trend-ver-badge">Berubah</span>' if item["date"] in version_changed else ""
        table_rows.append(
            '<tr>'
            f'<th scope="row">{date_esc}</th>'
            f'<td class="trend-num">{cov_html}</td>'
            f'<td class="trend-num">{escape(_format_rp(item["treasury_rp"]))}</td>'
            f'<td class="trend-num">{escape(supply_txt)}</td>'
            f'<td class="trend-num">{escape(_format_rp(item["liability_rp"]))}</td>'
            f'<td class="trend-num">{escape(_format_rp(item["idr_per_coin"]))}</td>'
            f'<td class="trend-num">{escape(ver_text)}{ver_badge}</td>'
            '</tr>'
        )
    table_html = (
        '<div class="trend-table-wrap"><table class="trend-table">'
        '<thead><tr>'
        '<th scope="col">Tanggal</th><th scope="col">Rasio Cakupan</th>'
        '<th scope="col">Kas Bank</th><th scope="col">Suplai Coin</th>'
        '<th scope="col">Liabilitas</th><th scope="col">Kurs</th>'
        '<th scope="col">Versi Kebijakan/Rumus</th>'
        f'</tr></thead><tbody>{"".join(table_rows)}</tbody></table></div>'
    )
    return header + chart_html + table_html + "</section>"


def _render_work_economy_panel(snapshot, csrf, history=None, snapshot_csrf=""):
    heading = (
        '<article class="dashboard-card" id="work-economy-policy">'
        '<div class="card-heading"><h3>Kebijakan Ekonomi &amp; Pengendali Inflasi <code>/work</code></h3></div>'
    )
    if snapshot is None:
        return heading + '<p class="panel-note">Tidak tersedia.</p></article>'

    supply = snapshot["total_coin_supply"]
    supply_text = f"{supply:,}".replace(",", ".")
    liability = _format_rp(snapshot["estimated_liability_rp"])
    treasury_rp = snapshot["treasury_balance_rp"]
    ratio = snapshot["coverage_ratio_pct"]
    coverage = "—" if ratio is None else f"{ratio:,.2f}".translate(str.maketrans(",.", ".,")) + "%"
    risk = escape(snapshot["risk_level"])
    policy = snapshot["policy"]
    inputs = "".join(
        f'<label>{_WORK_ECONOMY_LABELS[name]}<input name="{name}" type="number" inputmode="numeric" '
        f'min="{minimum}" max="{maximum}" step="1" value="{policy[name]:d}" required></label>'
        for name, (minimum, maximum) in _POLICY_RANGES.items()
    )
    left_visuals = _render_work_economy_left_visuals(snapshot)
    guide = _render_work_economy_guide(snapshot)
    trend = _render_work_economy_trend(history, snapshot_csrf)
    return (
        heading + '<dl class="work-economy-grid">'
        f'<div><dt>Total Coin Beredar</dt><dd>{supply_text}</dd></div>'
        f'<div><dt>Estimasi Liabilitas Rp</dt><dd>{liability}</dd></div>'
        f'<div><dt>Saldo Kas Bank (<code>treasury</code>)</dt><dd>{_format_rp(treasury_rp)}</dd></div>'
        f'<div><dt>Rasio Cakupan (%)</dt><dd>{coverage}</dd></div>'
        f'<div><dt>Risiko Suplai</dt><dd><span class="tier-badge">{risk}</span></dd></div></dl>'
        '<div class="work-economy-split">'
        '<div class="work-economy-left">'
        f'<form method="post" action="{WORK_ECONOMY_PATH}" id="work-economy-form" '
        f'data-coin-supply="{supply:d}" data-treasury-rp="{treasury_rp:d}">'
        f'<input type="hidden" name="csrf" value="{escape(csrf, quote=True)}">'
        f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
        f'<div class="work-economy-grid">{inputs}</div>'
        '<div class="balance-preview work-economy-preview" aria-live="polite">'
        '<span>Estimasi Liabilitas Rp (sebelum → sesudah)</span>'
        f'<strong>{liability}</strong><span aria-hidden="true">→</span>'
        f'<strong data-liability-after>{liability}</strong></div>'
        '<button class="action-danger" type="submit" data-work-economy-action '
        'data-confirm="Perbarui kebijakan ekonomi /work?">Tinjau Pembaruan</button>'
        f'</form>{left_visuals}</div>{guide}</div>{trend}</article>'
    )


def _render_work_economy_fields():
    word = escape(WORK_ECONOMY_POLICY_CONFIRMATION, quote=True)
    return (
        '<fieldset id="work-economy-details" hidden disabled>'
        '<div class="impact-callout impact-danger" role="note">'
        f'<strong class="impact-heading">{_vault_icon("warning")}Dampak Pembaruan Kebijakan</strong>'
        '<p data-windfall hidden>Kenaikan kurs memberi efek <em>windfall</em> bagi pemegang Coin '
        'dan menaikkan estimasi liabilitas Bank.</p>'
        '<p><code>ShopQuote</code> lama menjadi tidak berlaku. Transaksi Shop memerlukan pratinjau baru.</p></div>'
        '<label class="bank-confirm-label">'
        f'<span>Ketik <strong>{word}</strong> untuk melanjutkan</span>'
        f'<input name="confirmation" type="text" pattern="{word}" maxlength="{len(word)}" '
        'autocomplete="off" spellcheck="false" required></label></fieldset>'
    )


def _fmt_cb_int(value):
    return format(int(value), ",").replace(",", ".")


def _fmt_cb_rp(value):
    return f"Rp\u00a0{_fmt_cb_int(value)}"


def _fmt_cb_coin(value):
    return f"{_fmt_cb_int(value)}\u00a0Coin"


def _central_bank():
    """Lazy import `central_bank_service` agar cold import `main.py` bebas impor Gradio."""
    import central_bank_service
    return central_bank_service


def _cb_wib_datetime(raw):
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    timestamp = datetime.fromisoformat(raw)
    return timestamp.astimezone(_WIB) if timestamp.tzinfo is not None else timestamp


def _count_cb_audit_today(entries, today):
    count = 0
    for entry in entries:
        raw = entry.get("timestamp_wib") if isinstance(entry, dict) else None
        if not isinstance(raw, str):
            continue
        try:
            count += _cb_wib_datetime(raw).date() == today
        except (ValueError, OverflowError):
            continue
    return count


def _collect_central_bank_snapshot(data_folder=None):
    """Baca snapshot lengkap Bank Sentral secara baca-saja tanpa membuat file/lock baru."""
    cb_mod = _central_bank()
    import work_coin_pool

    folder = data_folder or resolve_data_folder()
    try:
        now_wib = datetime.now(_WIB)
        status = cb_mod.get_central_bank_status(data_folder=folder, now=now_wib)
        try:
            pool_path = work_coin_pool._resolve_pool_path(data_folder=folder)
            pool_state = work_coin_pool._load_state_unlocked(pool_path)
            manual_adjustment = pool_state["manual_adjustment_net_coin"]
        except FileNotFoundError:
            manual_adjustment = 0
        loan_history = []
        fx_history = []
        audit_log = []
        daily_audit_count = transaction_count = 0
        if status.get("initialized"):
            cb_file = os.path.join(folder, cb_mod.CENTRAL_BANK_FILENAME)
            with open(cb_file, "r", encoding="utf-8") as fh:
                raw = json.load(fh, parse_constant=cb_mod._reject_json_constant)
            if not isinstance(raw, dict):
                raise cb_mod.CentralBankStorageError("Root central_bank.json tidak valid.")
            audit_entries = raw.get("audit_log")
            if isinstance(audit_entries, list):
                daily_audit_count = _count_cb_audit_today(audit_entries, now_wib.date())
            transaction_count = len(raw.get("pending_txs", {}))
            for key, target in (
                ("loan_history", loan_history),
                ("fx_history", fx_history),
                ("audit_log", audit_log),
            ):
                entries = raw.get(key)
                if isinstance(entries, list):
                    target.extend(reversed(entries[-50:]))
        rb = status["rupiah_book"]
        cb = status["coin_book"]
        snapshot = dict(status)
        snapshot["current_period_ym"] = now_wib.strftime("%Y-%m")
        snapshot["manual_adjustment_net_coin"] = manual_adjustment
        snapshot["net_circulating_rp"] = (
            rb["total_issued_rp"] - rb["total_principal_repaid_rp"] - rb["total_interest_burned_rp"]
        )
        snapshot["net_circulating_coin"] = (
            cb["total_issued_coin"] - cb["total_principal_repaid_coin"] - cb["total_interest_burned_coin"]
        )
        snapshot["loan_history"] = loan_history
        snapshot["fx_history"] = fx_history
        snapshot["audit_log"] = audit_log
        snapshot["daily_audit_count"] = daily_audit_count
        snapshot["transaction_count"] = transaction_count
        return snapshot
    except (
        cb_mod.CentralBankStorageError,
        cb_mod.CentralBankInvariantError,
        work_coin_pool.WorkCoinPoolStorageError,
        OSError,
        ValueError,
        TypeError,
    ) as exc:
        _LOGGER.error("Gagal membaca snapshot Bank Sentral (%s)", type(exc).__name__)
        return None


_CB_MONTHS_ID = (
    "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Agu", "Sep", "Okt", "Nov", "Des",
)

_CB_LOAN_KIND_LABELS = {
    "loan": "Pinjaman",
    "repay": "Pelunasan",
}

_CB_INTEREST_STATUS_LABELS = {
    "PAID": "Lunas",
    "PARTIAL": "Sebagian",
    "ALREADY_RUN": "Sudah Dijalankan",
    "ZERO_PRINCIPAL": "Pokok Nol",
    "ZERO_INTEREST": "Bunga Nol",
    "BLOCKED_BY_FREEZE": "Terblokir Freeze",
}

_CB_AUDIT_EVENT_LABELS = {
    "CENTRAL_BANK_INITIALIZED": "Inisialisasi Bank Sentral",
    "BANK_LOAN_INJECTED": "Suntik Pinjaman /bank",
    "WORK_COIN_LOAN_INJECTED": "Suntik Pinjaman /work",
    "BANK_OBLIGATION_REPAID": "Pelunasan Kewajiban /bank",
    "WORK_OBLIGATION_REPAID": "Pelunasan Kewajiban /work",
    "MONTHLY_INTEREST_RUN": "Eksekusi Bunga Bulanan",
    "CELESTE_FX_RATE_UPDATED": "Pembaruan Kurs",
    "INTEREST_RATES_UPDATED": "Pembaruan Suku Bunga",
    "PENDING_TX_RECONCILED_COMMITTED": "Rekonsiliasi Pending (Selesai)",
    "PENDING_TX_RECONCILED_ABORTED": "Rekonsiliasi Pending (Dibatalkan)",
}


def _fmt_cb_bps_pct(bps):
    return f"{int(bps) / 100:.2f}".replace(".", ",")


def _fmt_cb_wib_time(raw_iso):
    if not raw_iso:
        return "—"
    raw_str = str(raw_iso)
    esc_raw = escape(raw_str, quote=True)
    try:
        dt = _cb_wib_datetime(raw_str)
        month_name = _CB_MONTHS_ID[dt.month - 1]
        label = f"{dt.day} {month_name} {dt.year} · {dt.hour:02d}:{dt.minute:02d} WIB"
        return f'<time datetime="{esc_raw}" title="{esc_raw}">{escape(label, quote=True)}</time>'
    except (ValueError, OverflowError):
        return esc_raw


def _cb_target_pill(target):
    key = str(target or "")
    if key == "bank":
        return '<span class="cb-pill cb-pill-bank">/bank</span>'
    if key == "work":
        return '<span class="cb-pill cb-pill-work">/work</span>'
    if key == "all":
        return '<span class="cb-pill cb-pill-neutral">Semua</span>'
    return f'<span class="cb-pill cb-pill-neutral">{escape(key or "—", quote=True)}</span>'


def _cb_tab_count(count):
    return f' <span class="cb-tab-count">{_fmt_cb_int(count)}</span>'


def _cb_interest_due(snapshot, *, bank_frozen, work_frozen):
    current_period_ym = snapshot["current_period_ym"]
    initialized = snapshot["initialized"]
    initial_period_ym = snapshot["system_launch_ym"].strip()
    runs = snapshot["interest_runs"]
    previous_periods = []
    if initialized:
        start_year, start_month = map(int, initial_period_ym.split("-"))
        end_year, end_month = map(int, current_period_ym.split("-"))
        for month_index in range(start_year * 12 + start_month - 1, end_year * 12 + end_month - 1):
            year, month = divmod(month_index, 12)
            previous_periods.append(f"{year:04d}-{month + 1:02d}")

    targets = {}
    for target, principal, frozen in (
        ("bank", snapshot["rupiah_book"]["outstanding_principal_rp"], bank_frozen),
        ("work", snapshot["coin_book"]["outstanding_principal_coin"], work_frozen),
    ):
        run_key = f"{target}:{current_period_ym}"
        last_status = None
        if not initialized:
            label, tone = "Belum diinisialisasi", "muted"
        elif run_key in runs:
            label, tone = "Sudah Dijalankan", "ok"
            run = runs[run_key]
            if isinstance(run, dict):
                last_status = run.get("status")
        elif current_period_ym < initial_period_ym:
            label, tone = "Tidak Ada Kewajiban", "muted"
        elif frozen:
            label, tone = "Terblokir Freeze", "err"
        elif principal > 0:
            label, tone = "Perlu Dijalankan", "warn"
        else:
            label, tone = "Tidak Ada Kewajiban", "muted"

        missed = [period for period in previous_periods if f"{target}:{period}" not in runs]
        targets[target] = {
            "label": label, "tone": tone, "last_status": last_status,
            "missed_periods": missed[:3], "missed_count": len(missed), "frozen": frozen,
        }
    return {"current_period_ym": current_period_ym, "targets": targets}


def _render_cb_interest_badge(entry):
    label = entry["label"]
    if entry["last_status"]:
        label = f'{label} ({entry["last_status"]})'
    return f'<span class="cb-badge cb-badge-{entry["tone"]}">{escape(label, quote=True)}</span>'


def _cb_interest_shortcut(period):
    period = escape(period, quote=True)
    return (
        f'<button type="button" data-cb-interest-period="{period}">Isi periode {period}</button>'
    )


def _render_cb_interest_reminder(interest_due):
    targets = interest_due["targets"]
    period = interest_due["current_period_ym"]
    tone = "muted"
    if any(entry["tone"] == "err" or (entry["frozen"] and entry["missed_count"]) for entry in targets.values()):
        tone = "err"
    elif any(entry["tone"] == "warn" or entry["missed_count"] for entry in targets.values()):
        tone = "warn"

    rows = []
    for target, entry in targets.items():
        backlog = ""
        if entry["missed_count"]:
            count = _fmt_cb_int(entry["missed_count"])
            periods = entry["missed_periods"]
            preview = escape(", ".join(periods), quote=True)
            more = " …" if entry["missed_count"] > len(periods) else ""
            blocked = " · Terblokir Freeze" if entry["frozen"] else ""
            backlog = f'<p>Periode sebelumnya belum tercatat: <strong>{count}</strong> ({preview}{more}){blocked}</p>'
            if not entry["frozen"]:
                shortcuts = "".join(_cb_interest_shortcut(item) for item in periods)
                backlog += f'<div class="cb-interest-shortcuts">{shortcuts}</div>'
        rows.append(
            f'<div class="cb-interest-target"><div>{_cb_target_pill(target)} '
            f'{_render_cb_interest_badge(entry)}</div>{backlog}</div>'
        )
    current_shortcut = ""
    if any(entry["tone"] == "warn" for entry in targets.values()):
        current_shortcut = f'<div>{_cb_interest_shortcut(period)}</div>'
    return (
        f'<section id="cb-interest-reminder" class="cb-interest-reminder" data-tone="{tone}" '
        'aria-labelledby="cb-interest-reminder-title">'
        f'<h4 id="cb-interest-reminder-title">Bunga bulanan {escape(period, quote=True)} WIB</h4>'
        f'<div class="cb-interest-targets">{"".join(rows)}</div>'
        f'{current_shortcut}</section>'
    )


def _render_central_bank_panel(snapshot, *, csrf_tokens, global_frozen, bank_freeze_state, work_frozen, interest_due):
    if snapshot is None:
        return (
            '<article class="portal-card cb-panel" id="central-bank-panel">'
            '<h3>Bank Sentral (Khusus Sovereign)</h3>'
            '<p class="source-note">Tidak tersedia.</p></article>'
        )

    cb_mod = _central_bank()
    cfg = snapshot["config"]
    rb = snapshot["rupiah_book"]
    cb = snapshot["coin_book"]
    manual_adjustment = snapshot["manual_adjustment_net_coin"]
    manual_sign = "+" if manual_adjustment > 0 else ""
    total_pool_capital = cb["total_issued_coin"] + manual_adjustment
    eq = snapshot["equivalent_rp"]
    inv = snapshot["invariants"]
    fx_rate = snapshot["celeste_fx_rate_rp"]
    bank_bps = int(cfg["bank_monthly_interest_bps"])
    work_bps = int(cfg["work_monthly_interest_bps"])
    max_pct = cfg["fx_max_change_pct_per_update"]
    initialized = bool(snapshot.get("initialized"))
    inv_ok = bool(snapshot.get("invariant_ok"))
    pending_count = int(snapshot.get("pending_count", 0))
    pending_ids = snapshot.get("pending_tx_ids") or []
    current_ym_wib = snapshot["current_period_ym"]

    init_badge = (
        '<span class="cb-badge cb-badge-ok">Aktif</span>'
        if initialized
        else '<span class="cb-badge cb-badge-muted">Belum diinisialisasi (baca-saja)</span>'
    )
    balance_badge = (
        '<span class="cb-badge cb-badge-ok" title="Seluruh invarian buku &amp; lintas sistem bernilai Δ = 0">Kas Seimbang</span>'
        if inv_ok
        else '<span class="cb-badge cb-badge-err">Kas Tidak Seimbang</span>'
    )
    pending_badge = (
        f'<span class="cb-badge cb-badge-warn">Pending: {_fmt_cb_int(pending_count)}</span>'
        if pending_count > 0
        else '<span class="cb-badge cb-badge-muted">Pending: 0</span>'
    )

    invariant_alert_html = ""
    if not inv_ok:
        delta_items = []
        for label, delta_key, ok_key, fmt in (
            ("Buku Rupiah", "rupiah_book_delta", "rupiah_book_ok", _fmt_cb_rp),
            ("Lintas /bank", "cross_bank_delta_rp", "cross_bank_ok", _fmt_cb_rp),
            ("Buku Coin", "coin_book_delta", "coin_book_ok", _fmt_cb_coin),
            ("Lintas /work", "cross_work_delta_coin", "cross_work_ok", _fmt_cb_coin),
            ("Pool /work", "work_pool_invariant_delta", None, _fmt_cb_coin),
        ):
            delta = inv[delta_key]
            if delta != 0:
                delta_items.append(
                    f"<li>{label}: selisih <strong>Δ = {escape(fmt(delta), quote=True)}</strong></li>"
                )
            elif ok_key and not inv[ok_key]:
                delta_items.append(f"<li>{label}: rincian pencatatan perlu diperiksa (Δ = 0).</li>")
        items_html = "".join(delta_items) or "<li>Terdeteksi ketidaksesuaian invarian kas.</li>"
        invariant_alert_html = (
            '<div class="cb-alert-danger" role="alert">'
            '<strong>Peringatan: Selisih Invarian Kas Terdeteksi</strong>'
            f'<ul>{items_html}</ul></div>'
        )

    # Peringatan & disable tombol pinjaman bila ada tunggakan bunga atau Freeze aktif
    bank_loan_reasons = []
    if rb["accrued_interest_due_rp"] > 0:
        bank_loan_reasons.append(
            f"Masih terdapat tunggakan bunga Rupiah ({_fmt_cb_rp(rb['accrued_interest_due_rp'])})."
        )
    if global_frozen:
        bank_loan_reasons.append("Freeze Global sedang aktif.")
    elif bank_freeze_state == BANK_FREEZE_STATE_FULL:
        bank_loan_reasons.append("Freeze /bank mode FULL sedang aktif.")
    bank_loan_disabled = " disabled" if bank_loan_reasons else ""
    bank_loan_warn = (
        f'<p class="cb-warning" role="alert">{escape(" ".join(bank_loan_reasons), quote=True)}</p>'
        if bank_loan_reasons
        else ""
    )

    work_loan_reasons = []
    if cb["accrued_interest_due_coin"] > 0:
        work_loan_reasons.append(
            f"Masih terdapat tunggakan bunga Coin ({_fmt_cb_coin(cb['accrued_interest_due_coin'])})."
        )
    if global_frozen:
        work_loan_reasons.append("Freeze Global sedang aktif.")
    elif work_frozen:
        work_loan_reasons.append("Freeze /work sedang aktif.")
    work_loan_disabled = " disabled" if work_loan_reasons else ""
    work_loan_warn = (
        f'<p class="cb-warning" role="alert">{escape(" ".join(work_loan_reasons), quote=True)}</p>'
        if work_loan_reasons
        else ""
    )

    bank_total_due = rb["accrued_interest_due_rp"] + rb["outstanding_principal_rp"]
    work_total_due = cb["accrued_interest_due_coin"] + cb["outstanding_principal_coin"]
    bank_due_cls = "cb-due-alert" if rb["accrued_interest_due_rp"] > 0 else "cb-due-zero"
    work_due_cls = "cb-due-alert" if cb["accrued_interest_due_coin"] > 0 else "cb-due-zero"

    # Riwayat Pinjaman & Pelunasan
    loan_history = snapshot.get("loan_history") or []
    loan_rows = []
    for entry in loan_history:
        tgt = str(entry.get("target") or "")
        kind_raw = str(entry.get("kind") or "")
        kind_label = _CB_LOAN_KIND_LABELS.get(kind_raw, kind_raw or "—")
        if tgt == "bank":
            amt_text = _fmt_cb_rp(entry.get("amount_rp", 0))
            fx_text = "—"
            eq_text = _fmt_cb_rp(entry.get("equivalent_rp", entry.get("amount_rp", 0)))
        else:
            amt_text = _fmt_cb_coin(entry.get("amount_coin", 0))
            fx_used = entry.get("fx_rate_used")
            fx_text = _fmt_cb_rp(fx_used) if fx_used is not None else "—"
            eq_text = _fmt_cb_rp(entry.get("equivalent_rp", 0))
        loan_rows.append(
            "<tr>"
            f'<td class="cb-time">{_fmt_cb_wib_time(entry.get("executed_at_wib"))}</td>'
            f"<td><code>{escape(str(entry.get('tx_id') or '—'), quote=True)}</code></td>"
            f'<td title="{escape(kind_raw, quote=True)}">{escape(kind_label, quote=True)}</td>'
            f"<td>{_cb_target_pill(tgt)}</td>"
            f'<td class="cb-num">{escape(amt_text, quote=True)}</td>'
            f'<td class="cb-num">{escape(fx_text, quote=True)}</td>'
            f'<td class="cb-num">{escape(eq_text, quote=True)}</td>'
            f"<td>{escape(str(entry.get('reason') or '—'), quote=True)}</td>"
            f"<td>{escape(str(entry.get('actor') or '—'), quote=True)}</td>"
            "</tr>"
        )
    loan_table_html = (
        '<div class="cb-table-wrap"><table class="cb-table"><thead><tr>'
        '<th>Waktu (WIB)</th><th>TX ID</th><th>Jenis</th><th>Target</th>'
        '<th class="cb-num">Nominal</th><th class="cb-num">Kurs</th>'
        '<th class="cb-num">Nilai Setara Rp</th><th>Alasan</th><th>Aktor</th>'
        f'</tr></thead><tbody>{"".join(loan_rows)}</tbody></table></div>'
        if loan_rows
        else '<p class="cb-empty">Belum ada riwayat pinjaman atau pelunasan.</p>'
    )

    # Riwayat Bunga Bulanan
    interest_runs = snapshot.get("interest_runs") or {}
    interest_rows = []
    for run_key in sorted(interest_runs.keys(), reverse=True):
        run = interest_runs[run_key]
        raw_key = str(run_key)
        if ":" in raw_key:
            tgt_key, period_label = raw_key.split(":", 1)
        else:
            tgt_key, period_label = ("work" if raw_key.startswith("work:") else "bank"), raw_key
        is_work = tgt_key == "work"
        fmt_val = _fmt_cb_coin if is_work else _fmt_cb_rp
        status_raw = str(run.get("status") or "")
        status_label = _CB_INTEREST_STATUS_LABELS.get(status_raw, status_raw or "—")
        status_cls = (
            "cb-badge-ok" if status_raw == "PAID"
            else "cb-badge-warn" if status_raw in ("PARTIAL", "BLOCKED_BY_FREEZE")
            else "cb-badge-muted"
        )
        rate_bps = int(run.get("rate_bps_used", 0))
        fx_used = run.get("fx_rate_used")
        eq_rp = run.get("equivalent_rp")
        fx_text = _fmt_cb_rp(fx_used) if fx_used is not None else "—"
        eq_text = _fmt_cb_rp(eq_rp) if eq_rp is not None else "—"
        interest_rows.append(
            "<tr>"
            f"<td><code>{escape(period_label, quote=True)}</code></td>"
            f"<td>{_cb_target_pill(tgt_key)}</td>"
            f'<td><span class="cb-badge {status_cls}" title="{escape(status_raw, quote=True)}">'
            f"{escape(status_label, quote=True)}</span></td>"
            f'<td class="cb-num">{escape(fmt_val(run.get("principal_snapshot", 0)), quote=True)}</td>'
            f'<td class="cb-num">{escape(f"{rate_bps} bps", quote=True)}</td>'
            f'<td class="cb-num">{escape(fmt_val(run.get("interest_charged", 0)), quote=True)}</td>'
            f'<td class="cb-num">{escape(fmt_val(run.get("paid_now", 0)), quote=True)}</td>'
            f'<td class="cb-num">{escape(fmt_val(run.get("added_to_arrears", 0)), quote=True)}</td>'
            f'<td class="cb-num">{escape(fx_text, quote=True)}</td>'
            f'<td class="cb-num">{escape(eq_text, quote=True)}</td>'
            f'<td class="cb-time">{_fmt_cb_wib_time(run.get("executed_at_wib"))}</td>'
            f"<td>{escape(str(run.get('actor') or '—'), quote=True)}</td>"
            "</tr>"
        )
    interest_table_html = (
        '<div class="cb-table-wrap"><table class="cb-table"><thead><tr>'
        '<th>Periode</th><th>Target</th><th>Status</th><th class="cb-num">Pokok Snapshot</th>'
        '<th class="cb-num">Suku Bunga</th><th class="cb-num">Bunga Dibebankan</th>'
        '<th class="cb-num">Dibayar</th><th class="cb-num">Tunggakan</th>'
        '<th class="cb-num">Kurs Dipakai</th><th class="cb-num">Nilai Setara Rp</th>'
        '<th>Waktu (WIB)</th><th>Aktor</th>'
        f'</tr></thead><tbody>{"".join(interest_rows)}</tbody></table></div>'
        if interest_rows
        else '<p class="cb-empty">Belum ada eksekusi bunga bulanan.</p>'
    )

    # Riwayat Perubahan Kurs
    fx_history = snapshot.get("fx_history") or []
    fx_rows = []
    for entry in fx_history:
        fx_rows.append(
            "<tr>"
            f'<td class="cb-time">{_fmt_cb_wib_time(entry.get("executed_at_wib"))}</td>'
            f'<td class="cb-num">{escape(_fmt_cb_rp(entry.get("old_rate_rp", 0)), quote=True)} → '
            f'{escape(_fmt_cb_rp(entry.get("new_rate_rp", 0)), quote=True)}</td>'
            f"<td>{escape(str(entry.get('reason') or '—'), quote=True)}</td>"
            f"<td>{escape(str(entry.get('actor') or '—'), quote=True)}</td>"
            "</tr>"
        )
    fx_table_html = (
        '<div class="cb-table-wrap"><table class="cb-table"><thead><tr>'
        '<th>Waktu (WIB)</th><th class="cb-num">Perubahan Kurs</th><th>Alasan</th><th>Aktor</th>'
        f'</tr></thead><tbody>{"".join(fx_rows)}</tbody></table></div>'
        if fx_rows
        else '<p class="cb-empty">Belum ada riwayat perubahan kurs.</p>'
    )

    # Log Audit Bank Sentral (escape ketat untuk seluruh teks bebas)
    audit_log = snapshot.get("audit_log") or []
    audit_rows = []
    audit_kinds = {}
    for entry in audit_log:
        raw_event = str(entry.get("event") or "")
        event_label = _CB_AUDIT_EVENT_LABELS.get(raw_event, raw_event or "—")
        if raw_event:
            audit_kinds[raw_event] = event_label
        details = entry.get("details") if isinstance(entry.get("details"), dict) else {}
        detail_parts = []
        if details.get("target"):
            detail_parts.append(f"Target: /{details['target']}")
        if details.get("tx_id"):
            detail_parts.append(f"TX: {details['tx_id']}")
        if details.get("run_key"):
            detail_parts.append(f"Periode: {details['run_key']}")
        if details.get("status"):
            st_raw = str(details["status"])
            detail_parts.append(f"Status: {_CB_INTEREST_STATUS_LABELS.get(st_raw, st_raw)}")
        if details.get("old_rate_rp") is not None and details.get("new_rate_rp") is not None:
            detail_parts.append(
                f"Kurs: {_fmt_cb_rp(details['old_rate_rp'])} → {_fmt_cb_rp(details['new_rate_rp'])}"
            )
        if details.get("reason"):
            detail_parts.append(f"Alasan: {details['reason']}")
        detail_text = " · ".join(str(p) for p in detail_parts) or "—"
        audit_rows.append(
            f'<tr data-audit-event="{escape(raw_event, quote=True)}">'
            f'<td class="cb-time">{_fmt_cb_wib_time(entry.get("timestamp_wib"))}</td>'
            f'<td title="{escape(raw_event, quote=True)}"><strong>{escape(event_label, quote=True)}</strong></td>'
            f"<td>{escape(str(entry.get('actor') or '—'), quote=True)}</td>"
            f"<td>{escape(detail_text, quote=True)}</td>"
            "</tr>"
        )
    audit_options = "".join(
        f'<option value="{escape(event, quote=True)}">{escape(label, quote=True)}</option>'
        for event, label in sorted(audit_kinds.items(), key=lambda item: item[1].casefold())
    )
    audit_controls = (
        '<div class="cb-audit-controls">'
        '<label>Cari log audit<input type="search" id="cb-audit-search" autocomplete="off" aria-keyshortcuts="/"></label>'
        '<label>Jenis aksi<select id="cb-audit-kind"><option value="">Semua jenis aksi</option>'
        f'{audit_options}</select></label><button type="button" id="cb-audit-reset">Reset filter</button></div>'
        f'<p id="cb-audit-count" role="status">Menampilkan {len(audit_rows)} dari {len(audit_rows)} entri</p>'
    )
    audit_table_html = audit_controls + (
        '<div class="cb-table-wrap"><table class="cb-table"><thead><tr>'
        '<th>Waktu (WIB)</th><th>Aktivitas</th><th>Aktor</th><th>Detail</th>'
        f'</tr></thead><tbody>{"".join(audit_rows)}</tbody></table></div>'
        if audit_rows
        else '<p class="cb-empty">Belum ada log audit Bank Sentral.</p>'
    )

    pending_ids_html = (
        f'<p class="cb-hint">ID Pending: {", ".join(escape(str(tid), quote=True) for tid in pending_ids)}</p>'
        if pending_ids
        else '<p class="cb-hint">Tidak ada transaksi tertunda saat ini.</p>'
    )
    reconcile_card_cls = "cb-form-card cb-card-pending-active" if pending_count > 0 else "cb-form-card"

    history_tabs = []
    history_panels = []
    for key, label, count, table in (
        ("loans", "Pinjaman & Pelunasan", len(loan_rows), loan_table_html),
        ("interest", "Bunga Bulanan", len(interest_rows), interest_table_html),
        ("fx", "Perubahan Kurs", len(fx_rows), fx_table_html),
        ("audit", "Log Audit", len(audit_rows), audit_table_html),
    ):
        selected = key == "loans"
        history_tabs.append(
            f'<button type="button" role="tab" class="cb-tab" id="cb-tab-{key}" '
            f'data-cb-history-tab="{key}" aria-controls="cb-history-{key}" '
            f'aria-selected="{str(selected).lower()}" tabindex="{0 if selected else -1}">'
            f'{escape(label, quote=True)}{_cb_tab_count(count)}</button>'
        )
        hidden = "" if selected else " hidden"
        history_panels.append(
            f'<div class="cb-history-pane" role="tabpanel" id="cb-history-{key}" '
            f'aria-labelledby="cb-tab-{key}" tabindex="0" data-cb-history-panel="{key}"{hidden}>{table}</div>'
        )

    fx_csrf = escape(csrf_tokens["fx_rate"], quote=True)
    rates_csrf = escape(csrf_tokens["interest_rates"], quote=True)
    loan_csrf = escape(csrf_tokens["loan"], quote=True)
    repay_csrf = escape(csrf_tokens["repay"], quote=True)
    run_csrf = escape(csrf_tokens["run_interest"], quote=True)
    reconcile_csrf = escape(csrf_tokens["reconcile"], quote=True)

    return (
        '<article class="portal-card cb-panel" id="central-bank-panel">'
        '<div class="cb-header">'
        '<div><h3>Bank Sentral (Khusus Sovereign)</h3>'
        f'<p class="cb-subtext">Periode awal sistem: <code>{escape(str(snapshot["system_launch_ym"]), quote=True)}</code></p></div>'
        f'<div class="cb-header-badges">{init_badge}{balance_badge}{pending_badge}</div>'
        '</div>'
        f'{_render_cb_interest_reminder(interest_due)}'
        f'{invariant_alert_html}'
        '<p id="cb-action-result" class="cb-result" role="status" aria-live="polite"></p>'

        # Baris Ringkasan KPI Eksekutif (4 Kartu Ringkas)
        '<div class="cb-kpi-strip" aria-label="Ringkasan Eksekutif Bank Sentral">'
        '<div class="cb-kpi-card">'
        '<span class="cb-kpi-label">Kurs Aktif</span>'
        f'<strong class="cb-kpi-value">{escape(_fmt_cb_rp(fx_rate), quote=True)} / Coin</strong>'
        f'<span class="cb-kpi-sub">Batas {_fmt_cb_int(cb_mod.MIN_FX_RATE_RP)} – {_fmt_cb_int(cb_mod.MAX_FX_RATE_RP)} · ±{max_pct}%/ubah</span>'
        '</div>'
        '<div class="cb-kpi-card">'
        '<span class="cb-kpi-label">Total Kewajiban Gabungan</span>'
        f'<strong class="cb-kpi-value">{escape(_fmt_cb_rp(eq["total_combined_obligation_rp"]), quote=True)}</strong>'
        '<span class="cb-kpi-sub">Pada kurs aktif</span>'
        '</div>'
        '<div class="cb-kpi-card cb-kpi-bank">'
        '<span class="cb-kpi-label">Utang Pokok /bank</span>'
        f'<strong class="cb-kpi-value">{escape(_fmt_cb_rp(rb["outstanding_principal_rp"]), quote=True)}</strong>'
        f'<span class="cb-kpi-sub">Bunga {bank_bps} bps ({_fmt_cb_bps_pct(bank_bps)}%/bulan)</span>'
        '</div>'
        '<div class="cb-kpi-card cb-kpi-work">'
        '<span class="cb-kpi-label">Utang Pokok /work</span>'
        f'<strong class="cb-kpi-value">{escape(_fmt_cb_coin(cb["outstanding_principal_coin"]), quote=True)}</strong>'
        f'<span class="cb-kpi-sub">≈ {escape(_fmt_cb_rp(eq["outstanding_principal_coin_rp"]), quote=True)}</span>'
        '</div>'
        '</div>'

        # Workspace 2 Kolom Side-by-Side: /bank vs /work
        '<div class="cb-workspaces">'

        # Kolom Kiri — /bank · Rupiah
        '<section class="cb-workspace cb-workspace-bank" aria-labelledby="cb-rupiah-book-title">'
        '<div class="cb-workspace-head">'
        '<h4 class="cb-workspace-title" id="cb-rupiah-book-title">'
        '<span class="cb-pill cb-pill-bank">/bank</span> Rupiah</h4>'
        f'<span class="cb-hint">Bunga: <strong>{bank_bps} bps</strong> ({_fmt_cb_bps_pct(bank_bps)}%/bulan)</span>'
        '</div>'
        '<dl class="cb-kv">'
        f'<div><dt>Total Pinjaman Bank Sentral</dt><dd>{escape(_fmt_cb_rp(rb["total_issued_rp"]), quote=True)}</dd></div>'
        f'<div><dt>Pokok Sudah Dilunasi</dt><dd>{escape(_fmt_cb_rp(rb["total_principal_repaid_rp"]), quote=True)}</dd></div>'
        f'<div><dt>Bunga Sudah Dibakar</dt><dd>{escape(_fmt_cb_rp(rb["total_interest_burned_rp"]), quote=True)}</dd></div>'
        f'<div><dt>Beredar Bersih</dt><dd>{escape(_fmt_cb_rp(snapshot["net_circulating_rp"]), quote=True)}</dd></div>'
        f'<div><dt>Sisa Pokok Utang</dt><dd>{escape(_fmt_cb_rp(rb["outstanding_principal_rp"]), quote=True)}</dd></div>'
        f'<div class="{bank_due_cls}"><dt>Tunggakan Bunga</dt><dd>{escape(_fmt_cb_rp(rb["accrued_interest_due_rp"]), quote=True)}</dd></div>'
        f'<div><dt>Kas Cadangan /bank</dt><dd>{escape(_fmt_cb_rp(inv["bank_treasury_balance_rp"]), quote=True)}</dd></div>'
        f'<div><dt>Total Kewajiban /bank</dt><dd>{escape(_fmt_cb_rp(bank_total_due), quote=True)}</dd></div>'
        '</dl>'
        '<div class="cb-ops-box">'
        '<div class="cb-ops-head"><h5 class="cb-ops-title">Operasi Likuiditas /bank</h5>'
        '<div class="cb-op-tabs" role="tablist" aria-label="Operasi likuiditas /bank">'
        '<button type="button" role="tab" class="cb-op-tab cb-op-tab-bank" data-cb-op-group="bank" data-cb-op-tab="loan" aria-selected="true">Suntik Pinjaman</button>'
        '<button type="button" role="tab" class="cb-op-tab cb-op-tab-bank" data-cb-op-group="bank" data-cb-op-tab="repay" aria-selected="false">Lunasi Kewajiban</button>'
        '</div></div>'
        '<div class="cb-op-panel" data-cb-op-group="bank" data-cb-op-panel="loan">'
        f'<p class="cb-hint">Maks per pinjaman: {_fmt_cb_rp(cfg["bank_max_single_loan_rp"])}.</p>'
        f'{bank_loan_warn}'
        f'<form id="cb-loan-bank-form" class="cb-form" method="post" action="{CENTRAL_BANK_LOAN_PATH}" data-cb-form>'
        f'<input type="hidden" name="csrf" value="{loan_csrf}">'
        '<input type="hidden" name="target" value="bank">'
        f'<input type="hidden" name="idempotency_key" value="cb-loan-bank-{uuid4().hex}">'
        '<div class="cb-form-row">'
        f'<label>Nominal (Rp)<input name="amount" type="number" min="1" max="{cfg["bank_max_single_loan_rp"]}" step="1" required></label>'
        '<label>Alasan<input name="reason" type="text" maxlength="300" required></label>'
        f'</div><button class="cb-btn cb-btn-bank" type="submit"{bank_loan_disabled}>Suntik Pinjaman /bank</button></form>'
        '</div>'
        '<div class="cb-op-panel" data-cb-op-group="bank" data-cb-op-panel="repay" hidden>'
        f'<p class="cb-hint">Prioritas: tunggakan bunga → pokok. Total kewajiban: {_fmt_cb_rp(bank_total_due)}.</p>'
        f'<form id="cb-repay-bank-form" class="cb-form" method="post" action="{CENTRAL_BANK_REPAY_PATH}" data-cb-form>'
        f'<input type="hidden" name="csrf" value="{repay_csrf}">'
        '<input type="hidden" name="target" value="bank">'
        f'<input type="hidden" name="idempotency_key" value="cb-repay-bank-{uuid4().hex}">'
        '<div class="cb-form-row">'
        '<label>Nominal (Rp)<input name="amount" type="number" min="1" step="1" required></label>'
        '<label>Alasan<input name="reason" type="text" maxlength="300" required></label>'
        '</div><button class="cb-btn cb-btn-bank" type="submit">Lunasi Kewajiban /bank</button></form>'
        '</div>'
        '</div></section>'

        # Kolom Kanan — /work · Celeste Coin
        '<section class="cb-workspace cb-workspace-work" aria-labelledby="cb-coin-book-title">'
        '<div class="cb-workspace-head">'
        '<h4 class="cb-workspace-title" id="cb-coin-book-title">'
        '<span class="cb-pill cb-pill-work">/work</span> Celeste Coin</h4>'
        f'<span class="cb-hint">Bunga: <strong>{work_bps} bps</strong> ({_fmt_cb_bps_pct(work_bps)}%/bulan)</span>'
        '</div>'
        '<dl class="cb-kv">'
        f'<div><dt>Total Pinjaman Bank Sentral</dt><dd>{escape(_fmt_cb_coin(cb["total_issued_coin"]), quote=True)}</dd></div>'
        f'<div><dt>Pokok Sudah Dilunasi</dt><dd>{escape(_fmt_cb_coin(cb["total_principal_repaid_coin"]), quote=True)}</dd></div>'
        f'<div><dt>Bunga Sudah Dibakar</dt><dd>{escape(_fmt_cb_coin(cb["total_interest_burned_coin"]), quote=True)}</dd></div>'
        f'<div><dt>Beredar Bersih</dt><dd>{escape(_fmt_cb_coin(snapshot["net_circulating_coin"]), quote=True)}</dd></div>'
        f'<div><dt>Sisa Pokok Utang</dt><dd>{escape(_fmt_cb_coin(cb["outstanding_principal_coin"]), quote=True)}</dd></div>'
        f'<div class="{work_due_cls}"><dt>Tunggakan Bunga</dt><dd>{escape(_fmt_cb_coin(cb["accrued_interest_due_coin"]), quote=True)}</dd></div>'
        f'<div><dt>Kas Bandar Slot /work</dt><dd>{escape(_fmt_cb_coin(inv["work_pool_balance_coin"]), quote=True)}</dd></div>'
        f'<div><dt>Total Kewajiban /work</dt><dd>{escape(_fmt_cb_coin(work_total_due), quote=True)}</dd></div>'
        '<div><dt>Penyesuaian Manual /work</dt>'
        f'<dd>{escape(manual_sign + _fmt_cb_coin(manual_adjustment), quote=True)}</dd>'
        '<p class="cb-hint">Penyesuaian bersih di luar pinjaman Bank Sentral.</p></div>'
        '<div><dt>Total Modal Masuk Pool</dt>'
        f'<dd>{escape(_fmt_cb_coin(total_pool_capital), quote=True)}</dd>'
        '<p class="cb-hint">Total pinjaman ditambah penyesuaian manual bersih.</p></div>'
        '</dl>'
        '<div class="cb-ops-box">'
        '<div class="cb-ops-head"><h5 class="cb-ops-title">Operasi Likuiditas /work</h5>'
        '<div class="cb-op-tabs" role="tablist" aria-label="Operasi likuiditas /work">'
        '<button type="button" role="tab" class="cb-op-tab cb-op-tab-work" data-cb-op-group="work" data-cb-op-tab="loan" aria-selected="true">Suntik Pinjaman</button>'
        '<button type="button" role="tab" class="cb-op-tab cb-op-tab-work" data-cb-op-group="work" data-cb-op-tab="repay" aria-selected="false">Lunasi Kewajiban</button>'
        '</div></div>'
        '<div class="cb-op-panel" data-cb-op-group="work" data-cb-op-panel="loan">'
        f'<p class="cb-hint">Maks per pinjaman: {_fmt_cb_coin(cfg["work_max_single_loan_coin"])}.</p>'
        f'{work_loan_warn}'
        f'<form id="cb-loan-work-form" class="cb-form" method="post" action="{CENTRAL_BANK_LOAN_PATH}" data-cb-form>'
        f'<input type="hidden" name="csrf" value="{loan_csrf}">'
        '<input type="hidden" name="target" value="work">'
        f'<input type="hidden" name="idempotency_key" value="cb-loan-work-{uuid4().hex}">'
        '<div class="cb-form-row">'
        f'<label>Nominal (Coin)<input name="amount" type="number" min="1" max="{cfg["work_max_single_loan_coin"]}" step="1" required></label>'
        '<label>Alasan<input name="reason" type="text" maxlength="300" required></label>'
        f'</div><button class="cb-btn cb-btn-work" type="submit"{work_loan_disabled}>Suntik Pinjaman /work</button></form>'
        '</div>'
        '<div class="cb-op-panel" data-cb-op-group="work" data-cb-op-panel="repay" hidden>'
        f'<p class="cb-hint">Prioritas: tunggakan bunga → pokok. Total kewajiban: {_fmt_cb_coin(work_total_due)}.</p>'
        f'<form id="cb-repay-work-form" class="cb-form" method="post" action="{CENTRAL_BANK_REPAY_PATH}" data-cb-form>'
        f'<input type="hidden" name="csrf" value="{repay_csrf}">'
        '<input type="hidden" name="target" value="work">'
        f'<input type="hidden" name="idempotency_key" value="cb-repay-work-{uuid4().hex}">'
        '<div class="cb-form-row">'
        '<label>Nominal (Coin)<input name="amount" type="number" min="1" step="1" required></label>'
        '<label>Alasan<input name="reason" type="text" maxlength="300" required></label>'
        '</div><button class="cb-btn cb-btn-work" type="submit">Lunasi Kewajiban /work</button></form>'
        '</div>'
        '</div></section>'
        '</div>'

        # Valuasi Berjalan vs Historis (Terpisah Jelas)
        '<div class="cb-valuation-grid">'
        '<section class="cb-book-card">'
        '<h4>Nilai Setara Rupiah (Kurs Aktif)</h4>'
        f'<p class="cb-hint">Menggunakan kurs berjalan {_fmt_cb_rp(eq["fx_rate_rp"])}/Coin (ikut berubah bila kurs diperbarui).</p>'
        '<dl class="cb-kv">'
        f'<div><dt>Pokok Coin Berjalan</dt><dd>{escape(_fmt_cb_rp(eq["outstanding_principal_coin_rp"]), quote=True)}</dd></div>'
        f'<div><dt>Tunggakan Bunga Coin</dt><dd>{escape(_fmt_cb_rp(eq["accrued_interest_due_coin_rp"]), quote=True)}</dd></div>'
        f'<div><dt>Total Kewajiban Coin</dt><dd>{escape(_fmt_cb_rp(eq["total_obligation_coin_rp"]), quote=True)}</dd></div>'
        f'<div><dt>Total Kewajiban Gabungan</dt><dd>{escape(_fmt_cb_rp(eq["total_combined_obligation_rp"]), quote=True)}</dd></div>'
        '</dl></section>'
        '<section class="cb-book-card">'
        '<h4>Total Bunga Coin Terbakar (Historis)</h4>'
        '<p class="cb-hint">Nilai terkunci pada kurs saat masing-masing bunga Coin dibakar; tidak berubah saat kurs diperbarui.</p>'
        '<dl class="cb-kv">'
        f'<div><dt>Nilai Historis Terkunci</dt><dd>{escape(_fmt_cb_rp(snapshot["historical_interest_burned_equivalent_rp"]), quote=True)}</dd></div>'
        f'<div><dt>Total Bunga Coin Dibakar</dt><dd>{escape(_fmt_cb_coin(cb["total_interest_burned_coin"]), quote=True)}</dd></div>'
        '</dl></section>'
        '</div>'

        # Sekat Khusus: Kebijakan & Pemeliharaan
        '<section class="cb-policy-section" aria-labelledby="cb-policy-heading">'
        '<div class="cb-section-heading">'
        '<h4 id="cb-policy-heading">Kebijakan &amp; Pemeliharaan</h4>'
        '<span class="cb-hint">Pengaturan kurs, suku bunga bulanan, dan rekonsiliasi</span>'
        '</div>'
        '<div class="cb-policy-grid">'

        # Ubah Kurs
        '<section class="cb-form-card"><h4>Ubah Kurs Rp / Coin</h4>'
        f'<p class="cb-hint">Rentang: {_fmt_cb_int(cb_mod.MIN_FX_RATE_RP)} – '
        f'{_fmt_cb_int(cb_mod.MAX_FX_RATE_RP)} Rp/Coin · Batas langkah: ±{max_pct}% per ubah.</p>'
        f'<form id="cb-fx-rate-form" class="cb-form" method="post" action="{CENTRAL_BANK_FX_PATH}" data-cb-form>'
        f'<input type="hidden" name="csrf" value="{fx_csrf}">'
        '<div class="cb-form-row">'
        f'<label>Kurs Baru (Rp/Coin)<input name="new_rate_rp" type="number" min="{cb_mod.MIN_FX_RATE_RP}" '
        f'max="{cb_mod.MAX_FX_RATE_RP}" step="1" value="{fx_rate}" required></label>'
        '<label>Alasan (min 3 karakter)<input name="reason" type="text" maxlength="300" required></label>'
        '</div><button class="cb-btn cb-btn-policy" type="submit">Perbarui Kurs</button></form></section>'

        # Ubah Suku Bunga Bulanan
        '<section class="cb-form-card"><h4>Ubah Suku Bunga Bulanan</h4>'
        f'<p class="cb-hint">Rentang: {cb_mod.MIN_INTEREST_BPS} – {cb_mod.MAX_INTEREST_BPS} bps (100 bps = 1,00%/bulan).</p>'
        f'<form id="cb-interest-rates-form" class="cb-form" method="post" action="{CENTRAL_BANK_RATES_PATH}" data-cb-form>'
        f'<input type="hidden" name="csrf" value="{rates_csrf}">'
        '<div class="cb-form-row">'
        f'<label><span>Bunga /bank (bps) <span class="cb-bps-note" data-cb-bps-for="bank_bps">= {_fmt_cb_bps_pct(bank_bps)}%/bulan</span></span>'
        f'<input name="bank_bps" type="number" min="{cb_mod.MIN_INTEREST_BPS}" '
        f'max="{cb_mod.MAX_INTEREST_BPS}" step="1" value="{bank_bps}"></label>'
        f'<label><span>Bunga /work (bps) <span class="cb-bps-note" data-cb-bps-for="work_bps">= {_fmt_cb_bps_pct(work_bps)}%/bulan</span></span>'
        f'<input name="work_bps" type="number" min="{cb_mod.MIN_INTEREST_BPS}" '
        f'max="{cb_mod.MAX_INTEREST_BPS}" step="1" value="{work_bps}"></label>'
        '</div>'
        '<label>Alasan (opsional)<input name="reason" type="text" maxlength="300"></label>'
        '<button class="cb-btn cb-btn-policy" type="submit">Perbarui Suku Bunga</button></form></section>'

        # Jalankan Bunga Bulanan (WIB)
        '<section class="cb-form-card"><h4>Jalankan Bunga Bulanan (WIB)</h4>'
        '<p class="cb-hint">Menagih bunga pokok per periode bulan WIB pada target yang dipilih.</p>'
        f'<form id="cb-run-interest-form" class="cb-form" method="post" action="{CENTRAL_BANK_INTEREST_RUN_PATH}" data-cb-form>'
        f'<input type="hidden" name="csrf" value="{run_csrf}">'
        '<div class="cb-form-row">'
        f'<label>Periode (YYYY-MM WIB)<input name="target_period_ym" type="text" pattern="\\d{{4}}-(0[1-9]|1[0-2])" '
        f'value="{escape(current_ym_wib, quote=True)}" maxlength="7" required></label>'
        '<label>Target<select name="target">'
        '<option value="all" selected>Semua (/bank &amp; /work)</option>'
        '<option value="bank">/bank saja</option>'
        '<option value="work">/work saja</option>'
        '</select></label>'
        '</div><button class="cb-btn cb-btn-policy" type="submit">Jalankan Bunga Bulanan</button></form></section>'

        # Rekonsiliasi Transaksi Tertunda
        f'<section class="{reconcile_card_cls}"><h4>Rekonsiliasi Transaksi Tertunda</h4>'
        f'<p class="cb-hint">Jumlah transaksi tertunda: <strong>{_fmt_cb_int(pending_count)}</strong>.</p>'
        f'{pending_ids_html}'
        f'<form id="cb-reconcile-form" class="cb-form" method="post" action="{CENTRAL_BANK_RECONCILE_PATH}" data-cb-form>'
        f'<input type="hidden" name="csrf" value="{reconcile_csrf}">'
        '<button class="cb-btn cb-btn-policy" type="submit">Rekonsiliasi Transaksi Tertunda</button></form></section>'
        '</div></section>'

        # Riwayat & Audit dengan 4 Tab Vanilla JS
        '<section class="cb-history-panel" aria-label="Riwayat dan Audit Bank Sentral">'
        '<div class="cb-tabs" role="tablist" aria-label="Kategori Riwayat Bank Sentral">'
        f'{"".join(history_tabs)}</div>{"".join(history_panels)}'
        '</section>'
        '</article>'
    )


def _render_trial_table(rows, csrf):
    if rows is None:
        return '<p class="panel-note">Data tidak tersedia.</p>'
    if not rows:
        return '<p class="panel-note">Tidak ada settlement yang perlu direkonsiliasi.</p>'
    entries = []
    badge = _availability("Perlu rekonsiliasi", "unavailable")
    for target, row in rows:
        checkout = row["checkout_id"]
        timestamp = row["created_at"]
        created = f'<time datetime="{escape(timestamp)}">{escape(timestamp.replace("T", " "))}</time>' if timestamp else "—"
        action = _action_form(target, APP_BILLING_RECONCILE, csrf, checkout_id=checkout)
        entries.append(
            f'<tr><th scope="row"><code>{escape(checkout)}</code></th><td><code>{escape(target)}</code></td>'
            f'<td>{created}</td><td>{badge}</td><td><div class="row-actions">{action}</div></td></tr>'
        )
    return (
        '<p class="panel-note">Cocokkan checkout dengan Celeste Bank sebelum merekonsiliasi.</p>'
        '<div class="table-scroll" tabindex="0" role="region" aria-labelledby="heading-trial-reconcile">'
        '<table class="account-table trial-table" aria-labelledby="heading-trial-reconcile">'
        '<thead><tr><th scope="col">Checkout</th><th scope="col">Akun</th><th scope="col">Dibuat</th>'
        f'<th scope="col">Status</th><th scope="col">Aksi</th></tr></thead><tbody>{"".join(entries)}</tbody></table></div>'
    )


def _render_trial_reconcile(elevation, rows, request_csrf, action_csrf):
    if elevation["state"] == "inactive":
        body = (
            '<p class="panel-note">Ajukan persetujuan terpisah di Vault untuk membuka rekonsiliasi billing.</p>'
            f'<form id="billing-access-request" method="post" action="{BILLING_ACCESS_PATH}">'
            f'<input type="hidden" name="csrf" value="{request_csrf}">'
            '<button type="submit" data-confirm="Kirim permintaan elevasi rekonsiliasi untuk disetujui di Vault?">'
            'Minta Akses Rekonsiliasi</button></form>'
        )
    elif elevation["state"] == "pending":
        reference = escape(elevation["public_id"])
        body = (f'<p class="panel-note">Menunggu persetujuan di <a href="{_AUTHORITY_URL}" target="_blank" rel="noopener">'
                f'Vault</a>. Cocokkan referensi <code>{reference}</code>, lalu muat ulang ringkasan.</p>')
    else:
        body = _render_trial_table(rows, action_csrf)
    return (
        '<article class="dashboard-card" id="trial-reconcile"><div class="card-heading">'
        '<h3 id="heading-trial-reconcile">Rekonsiliasi Trial Settlements</h3>'
        f'<div aria-label="Status elevasi rekonsiliasi">{_render_elevation_badge(elevation, scope="billing")}</div></div>'
        f'{body}</article>'
    )


def _render_override_action(target, capability, csrf):
    label = _OVERRIDE_LABELS[capability]
    return (
        f'<form method="post" action="{ACTIONS_PATH}">'
        f'<input type="hidden" name="csrf" value="{csrf}">'
        f'<input type="hidden" name="capability" value="{capability}">'
        f'<input type="hidden" name="target_id" value="{escape(target)}">'
        f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
        f'<button type="button" class="action-danger" data-override-action="{capability}" '
        f'data-confirm="{label} untuk {escape(target)}?">{label}</button></form>'
    )


def _render_override_table(rows, capabilities, csrf):
    if rows is None:
        return '<p class="panel-note">Data tidak tersedia.</p>'
    if not rows:
        return '<p class="panel-note">Belum ada akun.</p>'
    tier_labels = {"free": "Free", "pro": "Pro", "ultra": "Ultra"}
    entries = []
    for row in rows:
        tier = tier_labels.get(row["active_tier"], "Tidak tersedia")
        balances = "".join(f'<td>{escape(str(row[field])) if row[field] is not None else "—"}</td>'
                           for field in APP_CREDIT_POCKETS)
        legacy = row.get("legacy_balance")
        legacy_note = f'<small>Saldo lama {escape(str(legacy))}</small>' if legacy is not None else ""
        badge_labels = {True: ("Ya", "ok"), False: ("Tidak", "neutral"), None: ("Tidak tersedia", "neutral")}
        badges = "".join(f'<td>{_availability(*badge_labels[row[field]])}</td>' for field in APP_SUBSCRIPTION_FLAGS)
        forms = "".join(
            _render_override_action(row["username"], cap, csrf)
            for cap in capabilities
            if cap != APP_CREDIT_OVERRIDE or all(row[field] is not None for field in APP_CREDIT_POCKETS)
        )
        entries.append(
            f'<tr><th scope="row"><div class="account-user"><code>{escape(row["username"])}</code>'
            f'</div>{legacy_note}</th><td><span class="tier-badge">{tier}</span></td>'
            f'{balances}{badges}<td><div class="row-actions">{forms}</div></td></tr>'
        )
    return (
        '<div class="table-scroll" data-override-table tabindex="0" role="region" aria-labelledby="heading-override">'
        '<table class="account-table override-table" aria-labelledby="heading-override">'
        '<thead><tr><th scope="col">Akun</th><th scope="col">Tier aktif</th>'
        '<th scope="col">Saldo harian</th><th scope="col">Saldo bonus</th>'
        '<th scope="col"><code>pro_trial_used</code></th>'
        '<th scope="col" title="Penanda riwayat checkout yang dapat berbeda dari tier aktif.">'
        '<code>has_paid_subscription</code></th>'
        f'<th scope="col">Aksi</th></tr></thead><tbody>{"".join(entries)}</tbody></table></div>'
    )


def _render_override_panel(elevations, rows, capabilities, request_csrf, action_csrf):
    scopes = []
    for cap, elevation in elevations.items():
        state = elevation["state"]
        if state == "inactive":
            detail = _button(
                OVERRIDE_ACCESS_PATH, request_csrf, "Minta Akses Override",
                f'<input type="hidden" name="capability" value="{cap}">',
            )
        elif state == "pending":
            reference = escape(elevation["public_id"])
            detail = (f'<p class="panel-note">Cocokkan referensi <code>{reference}</code> di '
                      f'<a href="{_AUTHORITY_URL}" target="_blank" rel="noopener">Vault</a>.</p>')
        else:
            detail = ""
        scopes.append(f'<div><strong>{_OVERRIDE_LABELS[cap]}</strong> '
                      f'{_render_elevation_badge(elevation, scope=cap)}{detail}</div>')
    table = _render_override_table(rows, capabilities, action_csrf) if capabilities else ""
    return (
        '<article class="dashboard-card" id="app-override">'
        '<h3 id="heading-override">Override Kredit &amp; Langganan Darurat</h3>'
        f'<div class="override-scopes">{"".join(scopes)}</div>{table}</article>'
    )


def _render_override_fields():
    credit = "".join(
        f'<label>{label} <input type="text" name="{field}" inputmode="numeric" '
        f'pattern="[0-9]{{1,7}}" maxlength="7"></label>'
        for field, label in zip(APP_CREDIT_POCKETS, ("Saldo harian baru", "Saldo bonus baru"))
    )
    subscription = "".join(
        f'<label><code>{field}</code> <select name="{field}"><option value="">Pertahankan</option>'
        '<option value="true">Ya</option><option value="false">Tidak</option></select></label>'
        for field in APP_SUBSCRIPTION_FLAGS
    )
    return (
        '<fieldset id="override-details" hidden disabled>'
        f'<fieldset data-override-fields="{APP_CREDIT_OVERRIDE}" hidden disabled>'
        '<legend>Saldo baru (0–1.000.000 per kantong)</legend>'
        f'{credit}</fieldset>'
        f'<fieldset data-override-fields="{APP_SUBSCRIPTION_OVERRIDE}" hidden disabled>'
        f'<legend>Penanda baru</legend>{subscription}</fieldset>'
        f'<label>Alasan <input name="reason" required maxlength="{MAX_APP_OVERRIDE_REASON_LENGTH}"></label>'
        '<label><input type="checkbox" name="confirmation" value="confirmed" required> '
        'Saya mengonfirmasi perubahan ini.</label><p role="status" data-override-validation></p></fieldset>'
    )


def _parse_override_value(capability, form, fields):
    updates = form.keys() - fields - {"reason"}
    reason = form.get("reason", "").strip()
    if (not updates or not updates <= set(_OVERRIDE_FIELDS[capability])
            or not 1 <= len(reason) <= MAX_APP_OVERRIDE_REASON_LENGTH or not reason.isprintable()):
        return None
    if capability == APP_CREDIT_OVERRIDE:
        if any(re.fullmatch(r"[0-9]{1,7}", form[field]) is None for field in updates):
            return None
        balances = {field: int(form[field]) for field in updates}
        if any(amount > MAX_APP_OVERRIDE_CREDIT for amount in balances.values()):
            return None
        return {**balances, "reason": reason}
    if any(form[field] not in ("true", "false") for field in updates):
        return None
    # The Vault adapter accepts only the flag updates for subscription overrides.
    return {field: form[field] == "true" for field in updates}


def _render_app_panel(summary, status, rows, request_csrf, action_csrf, reconcile_panel, override_panel):
    elevation = status.get("app_elevation")
    kpis = ""
    if elevation is None:
        body = '<p class="panel-note">Data tidak tersedia.</p>'
    elif elevation["state"] == "inactive":
        body = ('<p>Ajukan persetujuan tambahan untuk menangguhkan atau memulihkan akun, '
                'atau mencabut semua sesi akun /app.</p>'
                f'<form id="app-access-request" method="post" action="{APP_ACCESS_PATH}">'
                f'<input type="hidden" name="csrf" value="{request_csrf}">'
                '<button type="submit" data-confirm="Kirim permintaan elevasi /app untuk disetujui di Vault?">'
                'Minta Akses /app</button></form>')
    elif elevation["state"] == "pending":
        reference = escape(elevation["public_id"])
        body = (f'<p>Menunggu persetujuan di <a href="{_AUTHORITY_URL}" target="_blank" rel="noopener">Vault</a>. '
                f'Cocokkan referensi <code>{reference}</code>, lalu muat ulang ringkasan.</p>')
    else:
        kpis = _render_portal_card(summary, "app", kpis=True)
        body = _render_account_table("app", rows, status["capabilities"], action_csrf)
    return _dashboard_panel(
        "app", f'{kpis}<article class="dashboard-card"><h3 id="heading-app">Manajemen Akses /app</h3>{body}</article>'
        f'{reconcile_panel}{override_panel}',
        f'<p>Elevasi (step-up) {_render_elevation_badge(elevation)}</p>',
    )


def _freeze_badge(frozen):
    return _availability("FROZEN", "unavailable") if frozen else _availability("NORMAL", "ok")


def _bank_freeze_badge(state):
    if state == BANK_FREEZE_STATE_WEB_ONLY:
        return _availability("FROZEN (Web/API)", "unavailable")
    if state == BANK_FREEZE_STATE_FULL:
        return _availability("FROZEN (Penuh)", "danger")
    return _availability("NORMAL", "ok")


def _render_dashboard_status(status):
    freeze = status["freeze"]
    bundle = status["bundle"]
    capabilities = escape(", ".join(status["capabilities"]), quote=True)
    elevation = ""
    if bundle == OPERATOR:
        elevation = (f'<div class="session-elevation"><dt>Elevasi /app</dt>'
                     f'<dd>{_render_elevation_badge(status.get("app_elevation"))}</dd></div>')
    return (
        '<dl class="session-status" id="dashboard-status">'
        f'<div><dt>Peran</dt><dd><strong class="session-role" title="{capabilities}">{escape(bundle)}</strong></dd></div>'
        f'<div id="global-status"><dt>Status sistem global</dt><dd>{_freeze_badge(freeze["frozen"])}</dd>'
        f'<dd><small>Terakhir diubah</small> {_local_time(freeze["changed_at"], show_utc=False)}</dd></div>'
        f'<div><dt>Batas waktu efektif sesi</dt><dd>{_local_time(status["effective_deadline"])}</dd></div>'
        f'{elevation}</dl>'
    )


def _render_freeze_controls(status, csrf, *, app=False, global_frozen=False):
    frozen = status["frozen"]
    if app:
        title = "Status Portal AI Image Studio (/app)"
        scope, path, confirmation_id = "app", APP_FREEZE_PATH, "app-freeze-confirmation"
        capability = APP_FREEZE_DISABLE if frozen else APP_FREEZE_ENABLE
        word = _APP_FREEZE_CONFIRMATIONS[capability]
        label = "Nonaktifkan Freeze /app" if frozen else "Aktifkan Freeze /app"
        prompt = "Nonaktifkan Freeze khusus /app?" if frozen else "Hentikan akses ke portal /app?"
        note = "Akses /app sedang ditahan oleh Freeze Global." if global_frozen else "Aksi ini berlaku untuk portal /app."
        if frozen and global_frozen:
            prompt += " Akses /app tetap ditahan oleh Freeze Global."
    else:
        title = "Kontrol Global (Freeze / Unfreeze)"
        scope, path, confirmation_id = "global", FREEZE_PATH, "freeze-confirmation"
        capability = FREEZE_DISABLE if frozen else FREEZE_ENABLE
        word = _FREEZE_CONFIRMATIONS[capability]
        label = "Pulihkan Layanan (Unfreeze)" if frozen else "Aktifkan Freeze Global"
        verb = "Pulihkan" if frozen else "Hentikan"
        prompt = f"{verb} akses global ke portal /app, /bank, dan /work?"
        note = "Aksi ini berdampak pada semua pengguna /app, /bank, dan /work."
    variant = "restore" if frozen else "danger"
    return (f'<article class="dashboard-card freeze-controls"><div class="card-heading"><h3>{title}</h3>'
            f'{_freeze_badge(frozen)}</div>'
            f'<p class="panel-note">Terakhir diubah {_local_time(status["changed_at"], show_utc=False)}</p>'
            f'<p class="panel-note">{note}</p>'
            f'<form id="{scope}-freeze-form" method="post" action="{path}" data-freeze-form>'
            f'<input type="hidden" name="csrf" value="{escape(csrf, quote=True)}">'
            f'<input type="hidden" name="capability" value="{escape(capability, quote=True)}">'
            f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
            f'<label><span>Ketik <strong>{word}</strong></span> <input id="{confirmation_id}" name="confirmation" '
            f'data-freeze-confirmation pattern="{word}" maxlength="{len(word)}" size="{max(10, len(word))}" '
            f'autocomplete="off" required></label>'
            f'<button class="action-{variant}" type="submit" data-confirm="{escape(prompt, quote=True)}">'
            f'{label}</button></form></article>')


def _render_bank_freeze_controls(bank_status, csrf, *, global_frozen=False):
    state = bank_status["state"]
    if state == BANK_FREEZE_STATE_NORMAL:
        note = "Seluruh akses Web/API /bank serta transaksi gateway Python berjalan normal."
        actions = (
            (BANK_FREEZE_ENABLE, BANK_FREEZE_STATE_WEB_ONLY, "Freeze Web/API (/bank saja)", "danger",
             "Bekukan akses Web/API portal Celeste Bank (/bank)?"),
            (BANK_FREEZE_ENABLE, BANK_FREEZE_STATE_FULL, "Freeze Penuh (termasuk transaksi)", "danger",
             "Bekukan akses Web/API dan seluruh transaksi gateway Celeste Bank (/bank)?"),
        )
    elif state == BANK_FREEZE_STATE_WEB_ONLY:
        note = "Akses Web/API /bank sedang dibekukan. Transaksi gateway Python masih berjalan."
        actions = (
            (BANK_FREEZE_ENABLE, BANK_FREEZE_STATE_FULL, "Eskalasi ke Freeze Penuh", "danger",
             "Eskalasi Freeze /bank ke mode penuh termasuk transaksi gateway?"),
            (BANK_FREEZE_DISABLE, BANK_FREEZE_STATE_NORMAL, "Unfreeze /bank", "restore",
             "Nonaktifkan Freeze khusus Celeste Bank (/bank)?"),
        )
    else:
        note = "Akses Web/API /bank dan seluruh transaksi gateway Python sedang dibekukan."
        actions = (
            (BANK_FREEZE_ENABLE, BANK_FREEZE_STATE_WEB_ONLY, "Turun ke Web/API saja", "neutral",
             "Turunkan Freeze /bank ke mode Web/API saja sehingga transaksi gateway dibuka kembali?"),
            (BANK_FREEZE_DISABLE, BANK_FREEZE_STATE_NORMAL, "Unfreeze /bank", "restore",
             "Nonaktifkan Freeze khusus Celeste Bank (/bank)?"),
        )
    if global_frozen:
        note = "Akses /bank dan transaksi gateway sedang ditahan oleh Freeze Global."
    forms = []
    global_flag = "1" if global_frozen else "0"
    for capability, mode, label, variant, prompt in actions:
        word = BANK_FREEZE_CONFIRMATIONS[(capability, mode)]
        if mode == BANK_FREEZE_STATE_NORMAL and global_frozen:
            prompt += " Akses /bank tetap ditahan oleh Freeze Global."
        forms.append(
            f'<form method="post" action="{FREEZE_PATH}" data-bank-freeze-form>'
            f'<input type="hidden" name="csrf" value="{escape(csrf, quote=True)}">'
            f'<input type="hidden" name="capability" value="{escape(capability, quote=True)}">'
            f'<input type="hidden" name="mode" value="{escape(mode, quote=True)}">'
            f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
            f'<button class="action-{variant}" type="button" data-bank-freeze-action="{escape(mode, quote=True)}" '
            f'data-confirm-word="{escape(word, quote=True)}" data-global-frozen="{global_flag}" '
            f'data-confirm="{escape(prompt, quote=True)}">{label}</button></form>'
        )
    return (
        f'<article class="dashboard-card freeze-controls" id="bank-freeze-card">'
        f'<div class="card-heading"><h3>Status Portal Celeste Bank (/bank)</h3>{_bank_freeze_badge(state)}</div>'
        f'<p class="panel-note">Terakhir diubah {_local_time(bank_status["changed_at"], show_utc=False)}</p>'
        f'<p class="panel-note">{note}</p>'
        f'<div class="bank-freeze-actions">{"".join(forms)}</div></article>'
    )


def _render_bank_freeze_fields():
    warning_icon = _vault_icon("warning")
    return (
        '<fieldset id="bank-freeze-details" hidden disabled>'
        '<div class="impact-callout impact-warning" id="bank-freeze-impact" role="note">'
        f'<strong class="impact-heading">{warning_icon}Peringatan Dampak</strong>'
        '<p data-bank-impact-text></p></div>'
        '<label class="bank-confirm-label">'
        '<span>Ketik <strong data-bank-confirm-word></strong> untuk melanjutkan</span>'
        '<input type="text" name="confirmation" data-bank-freeze-input autocomplete="off" required>'
        '</label></fieldset>'
    )


def _render_work_freeze_controls(work_status, csrf, *, global_frozen=False):
    frozen = work_status["frozen"]
    capability = WORK_FREEZE_DISABLE if frozen else WORK_FREEZE_ENABLE
    word = WORK_FREEZE_CONFIRMATIONS[capability]
    action_kind = "unfreeze" if frozen else "freeze"
    label = "Unfreeze /work" if frozen else "Freeze /work"
    variant = "restore" if frozen else "danger"
    if frozen:
        note = "Akses portal /work sedang dibekukan."
        prompt = "Nonaktifkan Freeze khusus Celeste Work (/work)?"
        if global_frozen:
            prompt += " Akses /work tetap ditahan oleh Freeze Global."
    else:
        note = "Seluruh akses portal Celeste Work (/work) berjalan normal."
        prompt = "Bekukan akses portal Celeste Work (/work)?"
    if global_frozen:
        note = "Akses /work sedang ditahan oleh Freeze Global."
    global_flag = "1" if global_frozen else "0"
    return (
        f'<article class="dashboard-card freeze-controls" id="work-freeze-card">'
        f'<div class="card-heading"><h3>Status Portal Celeste Work (/work)</h3>{_freeze_badge(frozen)}</div>'
        f'<p class="panel-note">Terakhir diubah {_local_time(work_status["changed_at"], show_utc=False)}</p>'
        f'<p class="panel-note">{note}</p>'
        f'<div class="work-freeze-actions">'
        f'<form method="post" action="{WORK_FREEZE_PATH}" data-work-freeze-form>'
        f'<input type="hidden" name="csrf" value="{escape(csrf, quote=True)}">'
        f'<input type="hidden" name="capability" value="{escape(capability, quote=True)}">'
        f'<input type="hidden" name="idempotency_key" value="{uuid4().hex}">'
        f'<button class="action-{variant}" type="button" data-work-freeze-action="{action_kind}" '
        f'data-confirm-word="{escape(word, quote=True)}" data-global-frozen="{global_flag}" '
        f'data-confirm="{escape(prompt, quote=True)}">{label}</button></form></div></article>'
    )


def _render_work_freeze_fields():
    warning_icon = _vault_icon("warning")
    return (
        '<fieldset id="work-freeze-details" hidden disabled>'
        '<div class="impact-callout impact-danger" id="work-freeze-impact" role="note">'
        f'<strong class="impact-heading">{warning_icon}Peringatan Dampak</strong>'
        '<p data-work-freeze-impact-text></p></div>'
        '<label class="bank-confirm-label">'
        '<span>Ketik <strong data-work-freeze-confirm-word></strong> untuk melanjutkan</span>'
        '<input type="text" name="confirmation" data-work-freeze-input autocomplete="off" required>'
        '</label></fieldset>'
    )


def _pairing_view(url):
    return (f'<img src="{url}.png" alt="Kode pairing" width="256" height="40">'
            f'<p><a href="{url}.txt" target="_blank" rel="noopener">Buka kode sebagai teks</a></p>')


def _pairing_response(code, kind):
    if not code or kind not in ("png", "txt"):
        return _denied()
    if kind == "txt":
        return PlainTextResponse(code)
    image = Image.new("RGB", (256, 40), "#edf3fa")
    ImageDraw.Draw(image).text((128, 20), code, font=ImageFont.load_default(size=22), anchor="mm", fill="#14243b")
    with BytesIO() as stream:
        image.save(stream, format="PNG")
        return Response(stream.getvalue(), media_type="image/png")


class _RateLimit:
    """One sliding window shared by loopback callers, regardless of cookie rotation."""

    def __init__(self, limit):
        self.limit = limit
        self.attempts = deque()

    def check(self):
        now = monotonic()
        while self.attempts and self.attempts[0] + RATE_WINDOW <= now:
            self.attempts.popleft()
        if len(self.attempts) >= self.limit:
            return PlainTextResponse(_DENIED, 429, headers={
                "Retry-After": str(ceil(self.attempts[0] + RATE_WINDOW - now)),
            })
        return None


class ControlBrowser:
    def __init__(self):
        self.key = token_bytes(32)
        self.lock = Lock()
        self.pending = {}
        self.request_rate = _RateLimit(REQUEST_LIMIT)
        self.redeem_rate = _RateLimit(REDEEM_LIMIT)

    @staticmethod
    def _call(request, operation, body):
        client = getattr(request.app.state, "control_plane_client", None)
        if client is not None:
            try:
                return client.call(operation, body)
            except BridgeUnavailable:
                _LOGGER.debug("IPC Control Plane tidak tersedia untuk operasi %s", operation)
        return {"ok": False}

    @staticmethod
    def _allows_status(request, token):
        client = getattr(request.app.state, "control_plane_client", None)
        try:
            return bool(token and client is not None and client.allows(token, STATUS_READ))
        except BridgeUnavailable:
            return False

    def _session_details(self, request, token):
        result = self._call(request, "session_status", {"capability": STATUS_READ, "token": token})
        bundle = result.get("bundle")
        if result.get("ok") and bundle in BUNDLE_CAPABILITIES:
            seconds = result["remaining_seconds"]
            deadline = datetime.now().astimezone() + timedelta(seconds=seconds)
            capabilities = BUNDLE_CAPABILITIES[bundle]
            status = {"bundle": bundle, "capability": STATUS_READ, "capabilities": capabilities,
                      "remaining_seconds": seconds, "freeze": result["freeze"],
                      "effective_deadline": deadline.isoformat(timespec="seconds")}
            if bundle in STEP_UP_CAPABILITIES:
                elevation = status["app_elevation"] = result["app_elevation"]
                if elevation["state"] == "active":
                    status["capabilities"] += STEP_UP_CAPABILITIES[bundle]
            return status
        return None

    def _session_status(self, request, token):
        return self._session_details(request, token) if self._allows_status(request, token) else None

    def _authorized_summary(self, request, token, *, dashboard=False):
        if self._allows_status(request, token):
            summary = collect_status_summary()
            freeze = self._call(request, "freeze_status", {}) if dashboard else None
            if freeze is not None and (not freeze.get("ok") or not isinstance(freeze.get("bank_freeze"), dict)
                                       or not isinstance(freeze.get("work_freeze"), dict)):
                return None
            # Reconfirm with the authority after reading, before releasing the snapshot.
            if status := self._session_details(request, token):
                targets = None
                if dashboard and any(cap in ACTION_CAPABILITIES for cap in status["capabilities"]):
                    targets = list_targets(include_app=status["app_elevation"]["state"] == "active")
                    if not (status := self._session_details(request, token)):
                        return None
                if dashboard and status["bundle"] == OPERATOR:
                    if (not self._billing_snapshot(request, token, status, targets)
                            or not self._override_snapshot(request, token, status, targets)
                            or not self._bank_session_snapshot(request, token, status, targets)
                            or not self._bank_payment_snapshot(request, token, status, targets)
                            or not self._bank_balance_snapshot(request, token, status, targets)
                            or not self._work_session_snapshot(request, token, status, targets)
                            or not self._work_shop_snapshot(request, token, status, targets)
                            or not self._work_coin_snapshot(request, token, status, targets)):
                        return None
                elif dashboard and status["bundle"] == SOVEREIGN:
                    rows = collect_work_admin_session_targets()
                    if not (status := self._session_details(request, token)) or status["bundle"] != SOVEREIGN:
                        return None
                    economy = collect_work_economy_status()
                    if not (status := self._session_details(request, token)) or status["bundle"] != SOVEREIGN:
                        return None
                    history = collect_work_economy_history()
                    if not (status := self._session_details(request, token)) or status["bundle"] != SOVEREIGN:
                        return None
                    cb_snapshot = _collect_central_bank_snapshot()
                    if not (status := self._session_details(request, token)) or status["bundle"] != SOVEREIGN:
                        return None
                    targets = {
                        "work_admin_sessions": rows,
                        "work_economy": economy,
                        "work_economy_history": history,
                        "central_bank": cb_snapshot,
                    }
                if freeze is not None:
                    status["freeze"] = {key: freeze[key] for key in ("frozen", "changed_at")}
                    status["app_freeze"] = freeze["app_freeze"]
                    status["bank_freeze"] = freeze["bank_freeze"]
                    status["work_freeze"] = freeze["work_freeze"]
                return summary, status, targets
        return None

    def _billing_snapshot(self, request, token, status, targets):
        operation, body = "check_billing_elevation", {"token": token}
        result = self._call(request, operation, body)
        if not result.get("ok"):
            return False
        elevation = result["billing_elevation"]
        if elevation["state"] == "active":
            rows = collect_trial_reconcile_targets()
            result = self._call(request, operation, body)
            if not result.get("ok"):
                return False
            latest = result["billing_elevation"]
            if latest["state"] == "active":
                status["capabilities"] += (APP_BILLING_RECONCILE,)
                if rows is not None and latest["public_id"] == elevation["public_id"]:
                    targets["trial_reconcile"] = [(target, row) for target, row in rows if valid_target_id(target)]
            elevation = latest
        status["billing_elevation"] = elevation
        return True

    def _override_elevations(self, request, token):
        elevations = {}
        for cap in APP_OVERRIDE_CAPABILITIES:
            result = self._call(request, "check_app_override_elevation", {"token": token, "capability": cap})
            if not result.get("ok"):
                return None
            elevations[cap] = result["override_elevation"]
        return elevations

    def _override_snapshot(self, request, token, status, targets):
        elevations = self._override_elevations(request, token)
        if elevations is None:
            return False
        active = {cap: state["public_id"] for cap, state in elevations.items() if state["state"] == "active"}
        if active:
            rows = collect_app_override_targets()
            elevations = self._override_elevations(request, token)
            if elevations is None:
                return False
            capabilities = tuple(cap for cap, state in elevations.items()
                                 if state["state"] == "active" and active.get(cap) == state["public_id"])
            if capabilities:
                status["capabilities"] += capabilities
                targets["override"] = rows
        status["override_elevations"] = elevations
        return True

    def _bank_session_snapshot(self, request, token, status, targets):
        operation, body = "check_bank_session_elevation", {"token": token}
        result = self._call(request, operation, body)
        if not result.get("ok"):
            return False
        elevation = result["bank_session_elevation"]
        if elevation["state"] == "active":
            rows = collect_bank_session_targets()
            result = self._call(request, operation, body)
            if not result.get("ok"):
                return False
            latest = result["bank_session_elevation"]
            if latest["state"] == "active":
                status["capabilities"] += (BANK_SESSION_REVOKE,)
                if latest["public_id"] == elevation["public_id"]:
                    targets["bank_sessions"] = rows
            elevation = latest
        status["bank_session_elevation"] = elevation
        return True

    def _bank_payment_snapshot(self, request, token, status, targets):
        operation, body = "check_bank_payment_elevation", {"token": token}
        result = self._call(request, operation, body)
        if not result.get("ok"):
            return False
        elevation = result["bank_payment_elevation"]
        if elevation["state"] == "active":
            items = collect_bank_reconciliation_items()
            result = self._call(request, operation, body)
            if not result.get("ok"):
                return False
            latest = result["bank_payment_elevation"]
            if latest["state"] == "active":
                status["capabilities"] += (BANK_PAYMENT_RECONCILE,)
                if latest["public_id"] == elevation["public_id"]:
                    targets["bank_reconcile"] = items
            elevation = latest
        status["bank_payment_elevation"] = elevation
        return True

    def _bank_balance_snapshot(self, request, token, status, targets):
        operation, body = "check_bank_balance_elevation", {"token": token}
        result = self._call(request, operation, body)
        if not result.get("ok"):
            return False
        elevation = result["bank_balance_elevation"]
        if elevation["state"] == "active":
            rows = collect_bank_balance_targets()
            result = self._call(request, operation, body)
            if not result.get("ok"):
                return False
            latest = result["bank_balance_elevation"]
            if latest["state"] == "active":
                status["capabilities"] += (BANK_BALANCE_ADJUST,)
                if latest["public_id"] == elevation["public_id"]:
                    targets["bank_balance"] = rows
            elevation = latest
        status["bank_balance_elevation"] = elevation
        return True

    def _work_session_snapshot(self, request, token, status, targets):
        operation, body = "check_work_session_elevation", {"token": token}
        result = self._call(request, operation, body)
        if not result.get("ok"):
            return False
        elevation = result["work_session_elevation"]
        if elevation["state"] == "active":
            rows = collect_work_worker_session_targets()
            result = self._call(request, operation, body)
            if not result.get("ok"):
                return False
            latest = result["work_session_elevation"]
            if latest["state"] == "active":
                status["capabilities"] += (WORK_SESSION_REVOKE,)
                if latest["public_id"] == elevation["public_id"]:
                    targets["work_sessions"] = rows
            elevation = latest
        status["work_session_elevation"] = elevation
        return True

    def _work_shop_snapshot(self, request, token, status, targets):
        operation, body = "check_work_shop_elevation", {"token": token}
        result = self._call(request, operation, body)
        if not result.get("ok"):
            return False
        elevation = result["work_shop_elevation"]
        if elevation["state"] == "active":
            journal = collect_work_shop_journal_status()
            result = self._call(request, operation, body)
            if not result.get("ok"):
                return False
            latest = result["work_shop_elevation"]
            if latest["state"] == "active":
                status["capabilities"] += (WORK_SHOP_RECOVER,)
                if latest["public_id"] == elevation["public_id"]:
                    targets["work_shop_journal"] = journal
            elevation = latest
        status["work_shop_elevation"] = elevation
        return True

    def _work_coin_snapshot(self, request, token, status, targets):
        operation, body = "check_work_coin_elevation", {"token": token}
        result = self._call(request, operation, body)
        if not result.get("ok"):
            return False
        elevation = result["work_coin_elevation"]
        if elevation["state"] == "active":
            snapshot = collect_work_coin_targets()
            result = self._call(request, operation, body)
            if not result.get("ok"):
                return False
            latest = result["work_coin_elevation"]
            if latest["state"] == "active":
                status["capabilities"] += (WORK_COIN_ADJUST,)
                if latest["public_id"] == elevation["public_id"]:
                    targets["work_coin"] = snapshot
            elevation = latest
        status["work_coin_elevation"] = elevation
        return True

    def _dashboard_panels(self, summary, status, targets, token):
        bundle = status["bundle"]
        cb_snapshot = (targets or {}).get("central_bank") if bundle == SOVEREIGN else None
        capabilities = status["capabilities"]
        global_status, app_status = status["freeze"], status["app_freeze"]
        bank_status, work_status = status["bank_freeze"], status["work_freeze"]
        interest_due = None if cb_snapshot is None else _cb_interest_due(
            cb_snapshot,
            bank_frozen=global_status["frozen"] or bank_status["state"] == BANK_FREEZE_STATE_FULL,
            work_frozen=global_status["frozen"] or work_status["frozen"],
        )
        bank_only_state = (
            bank_status["state"]
            if bank_status["frozen"] and not global_status["frozen"]
            else BANK_FREEZE_STATE_NORMAL
        )
        panels = {"summary": _render_status_summary(
            summary,
            app_only_frozen=app_status["frozen"] and not global_status["frozen"],
            bank_only_state=bank_only_state,
            work_only_frozen=work_status["frozen"] and not global_status["frozen"],
        )}
        if bundle == OPERATOR:
            targets = targets or {}
            action_csrf = _nonce(self.key, token, "execute")
            request_csrf = _nonce(self.key, token, "request-app-access")
            bank_table = _render_account_table("bank", targets.get("bank"), capabilities, action_csrf)
            bank_session_panel = _render_bank_session_panel(
                status["bank_session_elevation"], targets.get("bank_sessions"),
                _nonce(self.key, token, "request-bank-session-access"), action_csrf,
            )
            bank_reconcile_panel = _render_bank_reconcile_panel(
                status["bank_payment_elevation"], targets.get("bank_reconcile"),
                _nonce(self.key, token, "request-bank-payment-access"), action_csrf,
            )
            bank_balance_panel = _render_bank_balance_panel(
                status["bank_balance_elevation"], targets.get("bank_balance"),
                _nonce(self.key, token, "request-bank-balance-access"), action_csrf,
            )
            panels["bank"] = _dashboard_panel(
                "bank",
                f'<article class="portal-card"><h3 id="heading-bank">Aksi Reversibel</h3>{bank_table}</article>'
                f'{bank_session_panel}{bank_reconcile_panel}{bank_balance_panel}',
            )
            work_table = _render_account_table("work", targets.get("work"), capabilities, action_csrf)
            work_session_panel = _render_work_session_panel(
                status["work_session_elevation"], targets.get("work_sessions"),
                _nonce(self.key, token, "request-work-session-access"), action_csrf,
            )
            work_shop_panel = _render_work_shop_panel(
                status["work_shop_elevation"], targets.get("work_shop_journal"),
                _nonce(self.key, token, "request-work-shop-access"), action_csrf,
            )
            work_coin_panel = _render_work_coin_panel(
                status["work_coin_elevation"], targets.get("work_coin"),
                _nonce(self.key, token, "request-work-coin-access"), action_csrf,
            )
            panels["work"] = _dashboard_panel(
                "work",
                f'<article class="portal-card"><h3 id="heading-work">Aksi Reversibel</h3>{work_table}</article>'
                f'{work_session_panel}{work_shop_panel}{work_coin_panel}',
            )
            reconcile_panel = _render_trial_reconcile(
                status["billing_elevation"], targets.get("trial_reconcile"),
                _nonce(self.key, token, "request-billing-access"), action_csrf,
            )
            override_panel = _render_override_panel(
                status["override_elevations"], targets.get("override"),
                tuple(cap for cap in APP_OVERRIDE_CAPABILITIES if cap in capabilities),
                _nonce(self.key, token, "request-override-access"), action_csrf,
            )
            panels["app"] = _render_app_panel(summary, status, targets.get("app"), request_csrf, action_csrf,
                                              reconcile_panel, override_panel)
        elif bundle == SOVEREIGN:
            targets = targets or {}
            freeze_csrf = _nonce(self.key, token, "freeze")
            global_card = _render_freeze_controls(global_status, freeze_csrf)
            app_card = _render_freeze_controls(app_status, _nonce(self.key, token, "freeze-app"),
                                               app=True, global_frozen=global_status["frozen"])
            bank_card = _render_bank_freeze_controls(bank_status, freeze_csrf,
                                                     global_frozen=global_status["frozen"])
            work_card = _render_work_freeze_controls(work_status, _nonce(self.key, token, "freeze-work"),
                                                     global_frozen=global_status["frozen"])
            work_admin_panel = _render_work_admin_session_panel(
                targets.get("work_admin_sessions"), _nonce(self.key, token, "execute"),
            )
            work_economy_panel = _render_work_economy_panel(
                targets.get("work_economy"),
                _nonce(self.key, token, "work-economy"),
                history=targets.get("work_economy_history"),
                snapshot_csrf=_nonce(self.key, token, "work-economy-snapshot"),
            )
            central_bank_panel = _render_central_bank_panel(
                cb_snapshot,
                csrf_tokens={
                    "fx_rate": _nonce(self.key, token, "cb-fx-rate"),
                    "interest_rates": _nonce(self.key, token, "cb-interest-rates"),
                    "loan": _nonce(self.key, token, "cb-loan"),
                    "repay": _nonce(self.key, token, "cb-repay"),
                    "run_interest": _nonce(self.key, token, "cb-run-interest"),
                    "reconcile": _nonce(self.key, token, "cb-reconcile"),
                },
                global_frozen=bool(global_status["frozen"]),
                bank_freeze_state=bank_status["state"],
                work_frozen=bool(work_status["frozen"]),
                interest_due=interest_due,
            )
            panels["system"] = _dashboard_panel(
                "system",
                f'<div class="freeze-grid">{global_card}{app_card}{bank_card}{work_card}</div>'
                f'{work_admin_panel}{work_economy_panel}',
            )
            panels["central-bank"] = _dashboard_panel("central-bank", central_bank_panel)
        return (
            f'<div id="dashboard-panels">{_dashboard_tabs(panels, audit_available=cb_snapshot is not None)}'
            f'<div class="dashboard-shell dashboard-panel-content">{_render_daily_stats(status, cb_snapshot, interest_due)}'
            f'{"".join(panels.values())}</div></div>'
        )

    def _dashboard_fragment(self, summary, status, targets, token):
        return _render_dashboard_status(status) + self._dashboard_panels(summary, status, targets, token)

    def _restricted(self, request, *, status=403, pending_body="", refresh=False):
        browser = _cookie(request, PENDING_COOKIE) or token_urlsafe(32)
        action = pending_body or _button(
            CONTROL_PATH + "request-access", _nonce(self.key, browser, "request"), "Request Access",
        )
        body = f'<div class="access-action">{action}</div>{_ACCESS_GUIDE}'
        response = _page("Access Restricted", body, status, refresh=refresh)
        if not _cookie(request, PENDING_COOKIE):
            _set_cookie(response, PENDING_COOKIE, browser, max_age=_PENDING_COOKIE_SECONDS)
        if SESSION_COOKIE in request.cookies:
            response.delete_cookie(SESSION_COOKIE, **_COOKIE_OPTIONS)
        return response

    def _browser_request(self, browser):
        entry = self.pending.get(_nonce(self.key, browser, "binding"))
        if entry and monotonic() < entry[1] + REDEMPTION_SECONDS:
            return entry
        return None

    def page(self, request):
        token = _cookie(request, SESSION_COOKIE)
        if SESSION_COOKIE in request.cookies:
            snapshot = self._authorized_summary(request, token, dashboard=True)
            if snapshot is None:
                return self._restricted(request)
            summary, status, targets = snapshot
            logout = _button(CONTROL_PATH + "logout", _nonce(self.key, token, "logout"), "Akhiri Sesi / Logout")
            override_fields = _render_override_fields() if status["bundle"] == OPERATOR else ""
            bank_session_fields = _render_bank_session_fields() if status["bundle"] == OPERATOR else ""
            bank_reconcile_fields = _render_bank_reconcile_fields() if status["bundle"] == OPERATOR else ""
            bank_balance_fields = _render_bank_balance_fields() if status["bundle"] == OPERATOR else ""
            work_session_fields = _render_work_session_fields() if status["bundle"] == OPERATOR else ""
            work_shop_fields = _render_work_shop_fields() if status["bundle"] == OPERATOR else ""
            work_coin_fields = _render_work_coin_fields() if status["bundle"] == OPERATOR else ""
            work_admin_session_fields = _render_work_admin_session_fields() if status["bundle"] == SOVEREIGN else ""
            work_economy_fields = _render_work_economy_fields() if status["bundle"] == SOVEREIGN else ""
            bank_freeze_fields = _render_bank_freeze_fields() if status["bundle"] == SOVEREIGN else ""
            work_freeze_fields = _render_work_freeze_fields() if status["bundle"] == SOVEREIGN else ""
            request.state.control_dashboard = True
            body = (
                '<div id="control-snapshot"><header class="dashboard-header"><div class="dashboard-shell">'
                '<h1>CelesteImperia <span>/</span> Control Plane</h1><div class="dashboard-toolbar">'
                '<select id="control-theme-select" aria-label="Pilih tema tampilan">'
                '<option value="system">Sistem</option><option value="light">Terang</option>'
                '<option value="dark">Gelap</option><option value="modern">Modern</option>'
                '<option value="old">Old</option><option value="cyberpunk">Cyberpunk</option>'
                '<option value="steampunk">Steampunk</option><option value="solarpunk">Solarpunk</option></select>'
                f'<form id="summary-refresh" method="get" action="{CONTROL_PATH}" data-endpoint="{STATUS_SUMMARY_PATH}">'
                f'<button>Muat Ulang Ringkasan</button></form><div id="control-logout">{logout}</div></div>'
                f'{_render_dashboard_status(status)}</div></header>'
                '<div class="dashboard-shell dashboard-notices"><p id="summary-notice" role="status"></p>'
                '<p id="action-notice" role="status"></p></div>'
                f'{self._dashboard_panels(summary, status, targets, token)}'
                '<dialog id="action-confirm" aria-labelledby="confirmation-title" aria-describedby="confirmation-message">'
                '<h2 id="confirmation-title">Konfirmasi aksi</h2><p id="confirmation-message"></p>'
                f'<form method="dialog">{override_fields}{bank_session_fields}{bank_reconcile_fields}{bank_balance_fields}'
                f'{work_session_fields}{work_shop_fields}{work_coin_fields}{work_admin_session_fields}'
                f'{bank_freeze_fields}{work_freeze_fields}{work_economy_fields}'
                '<button class="action-neutral" value="cancel" formnovalidate autofocus>Batal</button>'
                '<button value="confirm">Konfirmasi</button></form></dialog></div>'
            )
            return _page("CelesteImperia / Control Plane", body, dashboard=True)
        browser = _cookie(request, PENDING_COOKIE)
        with self.lock:
            entry = self._browser_request(browser)
            if entry:
                request_id, deadline, bundle = entry
                result = self._call(request, "poll", {"request_id": request_id})
                if result.get("grant_id"):
                    body = _button(CONTROL_PATH + "redeem", _nonce(self.key, browser, "redeem"), "Tukar Persetujuan")
                    return self._restricted(request, status=200, pending_body=f"<p>Akses {bundle} disetujui.</p>{body}")
                if result.get("state") == "pending":
                    seconds = max(0, ceil(deadline - monotonic()))
                    body = (f"<p>Menunggu persetujuan {bundle} di Vault. Sisa waktu permintaan {seconds} detik.</p>"
                            f'<p><a href="{CONTROL_PATH}">Periksa status</a></p>')
                    if bundle == SOVEREIGN:
                        public_id = escape(result["public_id"])
                        body += f"<p>Cocokkan referensi permintaan <code>{public_id}</code> di Vault.</p>"
                    else:
                        body += _pairing_view(CONTROL_PATH + "pairing")
                    return self._restricted(request, status=200, refresh=True, pending_body=body)
                self.pending.pop(_nonce(self.key, browser, "binding"), None)
        return self._restricted(request)

    def status(self, request):
        token = _cookie(request, SESSION_COOKIE)
        if token and (data := self._session_status(request, token)):
            return JSONResponse(data)
        response = JSONResponse({"detail": _DENIED}, 403)
        if SESSION_COOKIE in request.cookies:
            response.delete_cookie(SESSION_COOKIE, **_COOKIE_OPTIONS)
        return response

    def status_summary(self, request):
        token = _cookie(request, SESSION_COOKIE)
        dashboard = request.headers.get("accept") == "text/html"
        if snapshot := self._authorized_summary(request, token, dashboard=dashboard):
            summary, status, targets = snapshot
            headers = {"Vary": "Accept"}
            if dashboard:
                return HTMLResponse(self._dashboard_fragment(summary, status, targets, token), headers=headers)
            return JSONResponse(summary, headers=headers)
        response = JSONResponse({"detail": _DENIED}, 403)
        response.delete_cookie(SESSION_COOKIE, **_COOKIE_OPTIONS)
        return response

    def execute(self, request, form):
        token = _cookie(request, SESSION_COOKIE)
        if not token:
            return self._execution_denied(clear=True)
        if not _csrf_valid(self.key, token, "execute", form):
            return self._execution_denied()
        capability = form.get("capability")
        billing_action = capability == APP_BILLING_RECONCILE
        override_action = capability in APP_OVERRIDE_CAPABILITIES
        bank_session_action = capability == BANK_SESSION_REVOKE
        bank_payment_action = capability == BANK_PAYMENT_RECONCILE
        bank_balance_action = capability == BANK_BALANCE_ADJUST
        work_session_action = capability == WORK_SESSION_REVOKE
        work_shop_action = capability == WORK_SHOP_RECOVER
        work_coin_action = capability == WORK_COIN_ADJUST
        work_admin_session_action = capability == WORK_ADMIN_SESSION_REVOKE
        if (not billing_action and not override_action and not bank_session_action
                and not bank_payment_action and not bank_balance_action
                and not work_session_action and not work_shop_action and not work_coin_action
                and not work_admin_session_action
                and capability not in ACTION_CAPABILITIES):
            return self._execution_denied()
        app_action = capability in APP_CAPABILITIES
        authorization = self._call(request, "authorize_action", {"token": token, "capability": capability})
        if not authorization.get("ok"):
            return self._execution_denied(clear=app_action or not authorization.get("session_active"))
        target_id, key = form.get("target_id"), form.get("idempotency_key")
        fields = {"csrf", "capability", "target_id", "idempotency_key"}
        if work_coin_action:
            fields.update(("confirmation", "direction", "amount_coin", "reason"))
            if form.keys() - fields:
                return self._execution_denied()
        if (app_action or billing_action or override_action or bank_session_action
                or bank_payment_action or bank_balance_action or work_session_action or work_shop_action
                or work_coin_action):
            fields.add("confirmation")
            if form.get("confirmation") != "confirmed":
                return self._execution_denied(400)
        if work_admin_session_action:
            fields.add("confirmation")
            supplied_confirmation = form.get("confirmation")
            if (type(supplied_confirmation) is not str or not supplied_confirmation.isascii()
                    or not compare_digest(supplied_confirmation, WORK_ADMIN_SESSION_REVOKE_CONFIRMATION)):
                return self._execution_denied(400)
        checkout_id = form.get("checkout_id")
        if billing_action:
            fields.add("checkout_id")
            if not unresolved_trial_checkout({"checkout_id": checkout_id}):
                return self._execution_denied(400)
        scope = form.get("scope")
        if bank_session_action:
            fields.add("scope")
            if scope not in BANK_SESSION_REVOKE_SCOPES:
                return self._execution_denied(400)
        operation_kind = form.get("operation")
        if bank_payment_action:
            fields.add("operation")
            if operation_kind not in BANK_RECONCILE_OPERATIONS:
                return self._execution_denied(400)
        direction = amount_rp = amount_coin = reason = None
        if bank_balance_action:
            fields.update(("direction", "amount_rp", "reason"))
            direction = form.get("direction")
            raw_amount = form.get("amount_rp")
            if (not valid_bank_balance_adjust_direction(direction)
                    or type(raw_amount) is not str or re.fullmatch(r"[0-9]{1,9}", raw_amount) is None):
                return self._execution_denied(400)
            amount_rp = int(raw_amount)
            reason = normalize_bank_balance_adjust_reason(form.get("reason"))
            if not valid_bank_balance_adjust_amount(amount_rp) or reason is None:
                return self._execution_denied(400)
        if work_coin_action:
            direction = form.get("direction")
            raw_amount = form.get("amount_coin", "")
            if direction not in ("credit", "debit") or re.fullmatch(r"[0-9]{1,6}", raw_amount) is None:
                return self._execution_denied(400)
            amount_coin = int(raw_amount)
            reason = normalize_bank_balance_adjust_reason(form.get("reason"))
            if not valid_work_coin_adjust_amount(amount_coin) or reason is None:
                return self._execution_denied(400)
        if override_action:
            value = _parse_override_value(capability, form, fields)
            valid = value is not None and valid_app_override_target(target_id)
        elif bank_payment_action:
            valid = form.keys() == fields and valid_bank_reconcile_target(operation_kind, target_id)
        elif work_shop_action:
            valid = form.keys() == fields and isinstance(target_id, str) and (
                target_id == WORK_SHOP_JOURNAL_TARGET
                or (target_id.startswith("SHOP-") and valid_execution_key(target_id[5:]))
            )
        else:
            valid = form.keys() == fields and valid_target_id(target_id)
        if not valid or not valid_execution_key(key):
            return self._execution_denied(400)
        body = {
            "token": token, "capability": capability, "vault_epoch": authorization["vault_epoch"],
            "target_id": target_id, "idempotency_key": key, "commit_deadline": monotonic() + ACTION_COMMIT_SECONDS,
        }
        if app_action:
            body["app_elevation_id"] = authorization["app_elevation_id"]
        operation = "execute_action"
        if billing_action:
            operation = "execute_billing_reconcile"
            del body["capability"]  # The billing IPC operation identifies the capability.
            body.update(checkout_id=checkout_id, billing_elevation_id=authorization["billing_elevation_id"])
        if override_action:
            operation = "execute_app_override"
            body.update(value=value, override_elevation_id=authorization["override_elevation_id"])
        if bank_session_action:
            operation = "execute_bank_session_revoke"
            del body["capability"]  # The bank session IPC operation identifies the capability.
            body.update(scope=scope, bank_session_elevation_id=authorization["bank_session_elevation_id"])
        if bank_payment_action:
            operation = "execute_bank_payment_reconcile"
            del body["capability"]  # The bank payment IPC operation identifies the capability.
            body.update(
                operation=operation_kind,
                bank_payment_elevation_id=authorization["bank_payment_elevation_id"],
            )
        if bank_balance_action:
            operation = "execute_bank_balance_adjust"
            del body["capability"]  # The bank balance IPC operation identifies the capability.
            body.update(
                direction=direction,
                amount_rp=amount_rp,
                reason=reason,
                bank_balance_elevation_id=authorization["bank_balance_elevation_id"],
            )
        if work_session_action:
            operation = "execute_work_session_revoke"
            del body["capability"]  # The work session IPC operation identifies the capability.
            body.update(work_session_elevation_id=authorization["work_session_elevation_id"])
        if work_shop_action:
            operation = "execute_work_shop_recover"
            del body["capability"]
            body.update(work_shop_elevation_id=authorization["work_shop_elevation_id"])
        if work_coin_action:
            operation = "execute_work_coin_adjust"
            del body["capability"]
            body.update(
                work_coin_elevation_id=authorization["work_coin_elevation_id"],
                direction=direction, amount_coin=amount_coin, reason=reason,
            )
        if work_admin_session_action:
            operation = "execute_work_admin_session_revoke"
            del body["capability"]  # The work admin session IPC operation identifies the capability.
            body.update(confirmation=WORK_ADMIN_SESSION_REVOKE_CONFIRMATION)
        result = self._call(request, operation, body)
        if result.get("ok"):
            return JSONResponse({"outcome": "succeeded", "execution_id": result["execution_id"]})
        status = {"target": 404, "conflict": 409, "limit": 429, "busy": 503, "storage": 500}.get(result.get("reason"))
        return self._execution_denied(status or 403, clear=status is None)

    def execute_freeze(self, request, form):
        if form.get("capability") in BANK_FREEZE_CAPABILITIES:
            return self._execute_bank_freeze(request, form)
        return self._execute_freeze(request, form, "freeze", _FREEZE_CONFIRMATIONS)

    def _execute_bank_freeze(self, request, form):
        token = _cookie(request, SESSION_COOKIE)
        if not token:
            return self._execution_denied(clear=True)
        capability = form.get("capability")
        if capability not in BANK_FREEZE_CAPABILITIES or not _csrf_valid(self.key, token, "freeze", form):
            return self._execution_denied()
        authorization = self._call(request, "authorize_action", {"token": token, "capability": capability})
        if not authorization.get("ok"):
            return self._execution_denied(clear=not authorization.get("session_active"))
        if form.keys() != {"csrf", "capability", "mode", "confirmation", "idempotency_key"}:
            return self._execution_denied(400)
        mode, confirmation, key = form["mode"], form["confirmation"], form["idempotency_key"]
        if not valid_bank_freeze_confirmation(capability, mode, confirmation) or not valid_execution_key(key):
            return self._execution_denied(400)
        result = self._call(request, "execute_bank_freeze", {
            "token": token, "capability": capability, "vault_epoch": authorization["vault_epoch"],
            "mode": mode, "confirmation": confirmation, "idempotency_key": key,
            "commit_deadline": monotonic() + ACTION_COMMIT_SECONDS,
        })
        if result.get("ok"):
            return JSONResponse({"outcome": "succeeded", "execution_id": result["execution_id"]})
        status = {"conflict": 409, "limit": 429, "storage": 500}.get(result.get("reason"))
        return self._execution_denied(status or 403, clear=status is None)

    def execute_app_freeze(self, request, form):
        return self._execute_freeze(request, form, "freeze-app", _APP_FREEZE_CONFIRMATIONS)

    def execute_work_economy(self, request, form):
        token = _cookie(request, SESSION_COOKIE)
        if not token:
            return self._execution_denied(clear=True)
        if not _csrf_valid(self.key, token, "work-economy", form):
            return self._execution_denied()
        authorization = self._call(request, "authorize_action", {"token": token, "capability": WORK_ECONOMY_POLICY})
        if not authorization.get("ok"):
            return self._execution_denied(clear=not authorization.get("session_active"))
        if form.keys() != {"csrf", "confirmation", "idempotency_key", *_POLICY_RANGES}:
            return self._execution_denied(400)
        confirmation, key = form["confirmation"], form["idempotency_key"]
        if confirmation != WORK_ECONOMY_POLICY_CONFIRMATION or not valid_execution_key(key):
            return self._execution_denied(400)
        if any(not re.fullmatch(r"[0-9]{1,7}", form[name]) for name in _POLICY_RANGES):
            return self._execution_denied(400)
        try:
            policy = {name: parse_whole_number(form[name]) for name in _POLICY_RANGES}
            validate_work_economy_policy(policy)
        except ValueError:
            return self._execution_denied(400)

        result = self._call(request, "execute_work_economy_policy", {
            "token": token, "vault_epoch": authorization["vault_epoch"], "policy": policy,
            "confirmation": confirmation, "idempotency_key": key,
            "commit_deadline": monotonic() + ACTION_COMMIT_SECONDS,
        })
        if result.get("ok"):
            return JSONResponse({"outcome": "succeeded", "execution_id": result["execution_id"]})
        status = {"conflict": 409, "limit": 429, "busy": 503, "storage": 500}.get(result.get("reason"))
        return self._execution_denied(status or 403, clear=status is None)

    def execute_work_economy_snapshot(self, request, form):
        token = _cookie(request, SESSION_COOKIE)
        if not token:
            return self._execution_denied(clear=True)
        if not _csrf_valid(self.key, token, "work-economy-snapshot", form):
            return self._execution_denied()
        authorization = self._call(request, "authorize_action", {"token": token, "capability": WORK_ECONOMY_POLICY})
        if not authorization.get("ok"):
            return self._execution_denied(clear=not authorization.get("session_active"))
        if form.keys() != {"csrf"}:
            return self._execution_denied(400)
        epoch = authorization.get("vault_epoch")
        snapshot = collect_work_economy_status()
        if snapshot is None:
            return self._execution_denied(503)
        recheck = self._call(request, "authorize_action", {"token": token, "capability": WORK_ECONOMY_POLICY})
        if not recheck.get("ok") or recheck.get("vault_epoch") != epoch:
            return self._execution_denied(clear=not recheck.get("session_active"))
        try:
            record = upsert_work_economy_snapshot(snapshot, data_folder=resolve_data_folder())
        except (OSError, ValueError, TypeError) as exc:
            _LOGGER.error("Penyimpanan snapshot ekonomi /work gagal (%s)", type(exc).__name__)
            return self._execution_denied(500)
        after = self._call(request, "authorize_action", {"token": token, "capability": WORK_ECONOMY_POLICY})
        if not after.get("ok") or after.get("vault_epoch") != epoch:
            return self._execution_denied(clear=not after.get("session_active"))
        return JSONResponse({"outcome": "succeeded", "record": record})

    def _authorize_cb_sovereign(self, request, form, purpose):
        token = _cookie(request, SESSION_COOKIE)
        if not token:
            return None, self._execution_denied(clear=True)
        if not _csrf_valid(self.key, token, purpose, form):
            return None, self._execution_denied()
        authorization = self._call(request, "authorize_action", {"token": token, "capability": WORK_ECONOMY_POLICY})
        if not authorization.get("ok"):
            return None, self._execution_denied(clear=not authorization.get("session_active"))
        return (token, authorization.get("vault_epoch")), None

    @staticmethod
    def _cb_actor_context():
        return {
            "bundle": SOVEREIGN,
            "role": "control_sovereign",
            "surface": "/control",
            "actor": "control_sovereign",
            "authenticated": True,
        }

    def _run_cb_operation(self, request, token, epoch, operation):
        cb_mod = _central_bank()
        recheck = self._call(request, "authorize_action", {"token": token, "capability": WORK_ECONOMY_POLICY})
        if not recheck.get("ok") or recheck.get("vault_epoch") != epoch:
            return self._execution_denied(clear=not recheck.get("session_active"))
        try:
            result = operation()
        except cb_mod.CentralBankAuthorizationError:
            return self._execution_denied(403)
        except cb_mod.CentralBankValidationError as exc:
            return JSONResponse({"detail": str(exc)}, 400)
        except (
            cb_mod.CentralBankArrearsBlockError,
            cb_mod.CentralBankInsufficientBalanceError,
            cb_mod.CentralBankPendingTxError,
        ) as exc:
            return JSONResponse({"detail": str(exc)}, 409)
        except cb_mod.CentralBankFreezeError as exc:
            return JSONResponse({"detail": str(exc)}, 503)
        except (
            cb_mod.CentralBankStorageError,
            cb_mod.CentralBankInvariantError,
            OSError,
        ) as exc:
            _LOGGER.error("Operasi Bank Sentral gagal (%s)", type(exc).__name__)
            return self._execution_denied(500)
        after = self._call(request, "authorize_action", {"token": token, "capability": WORK_ECONOMY_POLICY})
        if not after.get("ok") or after.get("vault_epoch") != epoch:
            return self._execution_denied(clear=not after.get("session_active"))
        return JSONResponse({"outcome": "succeeded", "result": result})

    def execute_cb_fx_rate(self, request, form):
        auth, error = self._authorize_cb_sovereign(request, form, "cb-fx-rate")
        if error is not None:
            return error
        if form.keys() != {"csrf", "new_rate_rp", "reason"}:
            return self._execution_denied(400)
        raw_rate = form["new_rate_rp"]
        if not re.fullmatch(r"[0-9]{1,7}", raw_rate):
            return JSONResponse({"detail": "new_rate_rp harus berupa bilangan bulat positif."}, 400)
        new_rate = int(raw_rate)
        reason = form["reason"]
        token, epoch = auth
        folder = resolve_data_folder()
        cb_mod = _central_bank()
        return self._run_cb_operation(
            request,
            token,
            epoch,
            lambda: cb_mod.update_celeste_fx_rate(
                self._cb_actor_context(),
                new_rate,
                reason,
                data_folder=folder,
            ),
        )

    def execute_cb_interest_rates(self, request, form):
        auth, error = self._authorize_cb_sovereign(request, form, "cb-interest-rates")
        if error is not None:
            return error
        if form.keys() != {"csrf", "bank_bps", "work_bps", "reason"}:
            return self._execution_denied(400)
        raw_bank = form["bank_bps"].strip()
        raw_work = form["work_bps"].strip()
        if raw_bank != "" and not re.fullmatch(r"[0-9]{1,4}", raw_bank):
            return JSONResponse({"detail": "bank_bps harus berupa bilangan bulat 0..2000."}, 400)
        if raw_work != "" and not re.fullmatch(r"[0-9]{1,4}", raw_work):
            return JSONResponse({"detail": "work_bps harus berupa bilangan bulat 0..2000."}, 400)
        bank_bps = int(raw_bank) if raw_bank != "" else None
        work_bps = int(raw_work) if raw_work != "" else None
        reason = form["reason"]
        token, epoch = auth
        folder = resolve_data_folder()
        cb_mod = _central_bank()
        return self._run_cb_operation(
            request,
            token,
            epoch,
            lambda: cb_mod.update_interest_rates(
                self._cb_actor_context(),
                bank_bps=bank_bps,
                work_bps=work_bps,
                reason=reason,
                data_folder=folder,
            ),
        )

    def execute_cb_loan(self, request, form):
        auth, error = self._authorize_cb_sovereign(request, form, "cb-loan")
        if error is not None:
            return error
        if form.keys() != {"csrf", "target", "amount", "reason", "idempotency_key"}:
            return self._execution_denied(400)
        target = form["target"]
        raw_amount = form["amount"]
        if target not in ("bank", "work"):
            return JSONResponse({"detail": "target harus berupa 'bank' atau 'work'."}, 400)
        if not re.fullmatch(r"[0-9]{1,12}", raw_amount):
            return JSONResponse({"detail": "Nominal pinjaman harus berupa bilangan bulat positif."}, 400)
        amount = int(raw_amount)
        reason = form["reason"]
        idem_key = form["idempotency_key"]
        token, epoch = auth
        folder = resolve_data_folder()
        cb_mod = _central_bank()
        if target == "bank":
            op = lambda: cb_mod.inject_bank_loan_rp(
                self._cb_actor_context(), amount, reason, idem_key, data_folder=folder,
            )
        else:
            op = lambda: cb_mod.inject_work_coin_loan(
                self._cb_actor_context(), amount, reason, idem_key, data_folder=folder,
            )
        return self._run_cb_operation(request, token, epoch, op)

    def execute_cb_repay(self, request, form):
        auth, error = self._authorize_cb_sovereign(request, form, "cb-repay")
        if error is not None:
            return error
        if form.keys() != {"csrf", "target", "amount", "reason", "idempotency_key"}:
            return self._execution_denied(400)
        target = form["target"]
        raw_amount = form["amount"]
        if target not in ("bank", "work"):
            return JSONResponse({"detail": "target harus berupa 'bank' atau 'work'."}, 400)
        if not re.fullmatch(r"[0-9]{1,12}", raw_amount):
            return JSONResponse({"detail": "Nominal pelunasan harus berupa bilangan bulat positif."}, 400)
        amount = int(raw_amount)
        reason = form["reason"]
        idem_key = form["idempotency_key"]
        token, epoch = auth
        folder = resolve_data_folder()
        cb_mod = _central_bank()
        if target == "bank":
            op = lambda: cb_mod.repay_bank_obligation_rp(
                self._cb_actor_context(), amount, reason, idem_key, data_folder=folder,
            )
        else:
            op = lambda: cb_mod.repay_work_coin_obligation(
                self._cb_actor_context(), amount, reason, idem_key, data_folder=folder,
            )
        return self._run_cb_operation(request, token, epoch, op)

    def execute_cb_run_interest(self, request, form):
        auth, error = self._authorize_cb_sovereign(request, form, "cb-run-interest")
        if error is not None:
            return error
        if form.keys() != {"csrf", "target_period_ym", "target"}:
            return self._execution_denied(400)
        period_ym = form["target_period_ym"]
        target = form["target"]
        if target not in ("all", "bank", "work"):
            return JSONResponse({"detail": "target harus berupa 'all', 'bank', atau 'work'."}, 400)
        token, epoch = auth
        folder = resolve_data_folder()
        cb_mod = _central_bank()
        return self._run_cb_operation(
            request,
            token,
            epoch,
            lambda: cb_mod.run_monthly_interest(
                self._cb_actor_context(), period_ym, target=target, data_folder=folder,
            ),
        )

    def execute_cb_reconcile(self, request, form):
        auth, error = self._authorize_cb_sovereign(request, form, "cb-reconcile")
        if error is not None:
            return error
        if form.keys() != {"csrf"}:
            return self._execution_denied(400)
        token, epoch = auth
        folder = resolve_data_folder()
        cb_mod = _central_bank()
        return self._run_cb_operation(
            request,
            token,
            epoch,
            lambda: cb_mod.reconcile_pending_txs(
                self._cb_actor_context(), data_folder=folder,
            ),
        )

    def execute_work_freeze(self, request, form):
        token = _cookie(request, SESSION_COOKIE)
        if not token:
            return self._execution_denied(clear=True)
        capability = form.get("capability")
        if capability not in WORK_FREEZE_CAPABILITIES or not _csrf_valid(self.key, token, "freeze-work", form):
            return self._execution_denied()
        authorization = self._call(request, "authorize_action", {"token": token, "capability": capability})
        if not authorization.get("ok"):
            return self._execution_denied(clear=not authorization.get("session_active"))
        if form.keys() != {"csrf", "capability", "confirmation", "idempotency_key"}:
            return self._execution_denied(400)
        confirmation, key = form["confirmation"], form["idempotency_key"]
        if not valid_work_freeze_confirmation(capability, confirmation) or not valid_execution_key(key):
            return self._execution_denied(400)
        result = self._call(request, "execute_freeze", {
            "token": token, "capability": capability, "vault_epoch": authorization["vault_epoch"],
            "confirmation": confirmation, "idempotency_key": key,
            "commit_deadline": monotonic() + ACTION_COMMIT_SECONDS,
        })
        if result.get("ok"):
            return JSONResponse({"outcome": "succeeded", "execution_id": result["execution_id"]})
        status = {"conflict": 409, "limit": 429, "storage": 500}.get(result.get("reason"))
        return self._execution_denied(status or 403, clear=status is None)

    def _execute_freeze(self, request, form, purpose, confirmations):
        token = _cookie(request, SESSION_COOKIE)
        if not token:
            return self._execution_denied(clear=True)
        capability = form.get("capability")
        if capability not in confirmations or not _csrf_valid(self.key, token, purpose, form):
            return self._execution_denied()
        authorization = self._call(request, "authorize_action", {"token": token, "capability": capability})
        if not authorization.get("ok"):
            return self._execution_denied(clear=not authorization.get("session_active"))
        key = form.get("idempotency_key")
        if (form.keys() != {"csrf", "capability", "confirmation", "idempotency_key"}
                or form["confirmation"] != confirmations[capability] or not valid_execution_key(key)):
            return self._execution_denied(400)
        result = self._call(request, "execute_freeze", {
            "token": token, "capability": capability, "vault_epoch": authorization["vault_epoch"],
            "idempotency_key": key, "commit_deadline": monotonic() + ACTION_COMMIT_SECONDS,
        })
        if result.get("ok"):
            return JSONResponse({"outcome": "succeeded", "execution_id": result["execution_id"]})
        status = {"conflict": 409, "limit": 429, "storage": 500}.get(result.get("reason"))
        return self._execution_denied(status or 403, clear=status is None)

    @staticmethod
    def _execution_denied(status=403, *, clear=False):
        response = JSONResponse({"detail": _DENIED}, status)
        if clear:
            response.delete_cookie(SESSION_COOKIE, **_COOKIE_OPTIONS)
        return response

    def pairing(self, request, kind):
        with self.lock:
            entry = self._browser_request(_cookie(request, PENDING_COOKIE))
            code = self._call(request, "pairing", {"request_id": entry[0]}).get("pairing_code") if entry else ""
        return _pairing_response(code, kind)

    def mutate(self, request, action, form):
        token = _cookie(request, SESSION_COOKIE)
        if action == "request-override-access":
            if not token:
                return self._execution_denied(clear=True)
            capability = form.get("capability")
            if (form.keys() != {"csrf", "capability"} or capability not in APP_OVERRIDE_CAPABILITIES
                    or not _csrf_valid(self.key, token, action, form)):
                return self._execution_denied()
            result = self._call(request, "request_app_override_elevation", {
                "token": token, "capability": capability, "commit_deadline": monotonic() + ACTION_COMMIT_SECONDS,
            })
            if result.get("ok"):
                return RedirectResponse(CONTROL_PATH, 303)
            return self._execution_denied(clear=not result.get("session_active"))
        if action in ("request-app-access", "request-billing-access", "request-bank-session-access",
                      "request-bank-payment-access", "request-bank-balance-access", "request-work-session-access",
                      "request-work-shop-access", "request-work-coin-access"):
            if not token:
                return self._execution_denied(clear=True)
            if form.keys() != {"csrf"} or not _csrf_valid(self.key, token, action, form):
                return self._execution_denied()
            operation = {
                "request-app-access": "request_app_elevation",
                "request-billing-access": "request_billing_elevation",
                "request-bank-session-access": "request_bank_session_elevation",
                "request-bank-payment-access": "request_bank_payment_elevation",
                "request-bank-balance-access": "request_bank_balance_elevation",
                "request-work-session-access": "request_work_session_elevation",
                "request-work-shop-access": "request_work_shop_elevation",
                "request-work-coin-access": "request_work_coin_elevation",
            }[action]
            result = self._call(request, operation, {
                "token": token, "commit_deadline": monotonic() + ACTION_COMMIT_SECONDS,
            })
            if result.get("ok"):
                return RedirectResponse(CONTROL_PATH, 303)
            return self._execution_denied(clear=not result.get("session_active"))
        if action == "logout":
            if not _csrf_valid(self.key, token, action, form):
                return _denied()
            live = self._session_status(request, token)
            if live:
                self._call(request, "logout", {"capability": STATUS_READ, "token": token})
            response = RedirectResponse(CONTROL_PATH, 303) if live else self._restricted(request)
            if live:
                response.delete_cookie(SESSION_COOKIE, **_COOKIE_OPTIONS)
            return response

        browser = _cookie(request, PENDING_COOKIE)
        if action == "request-access":
            if not _csrf_valid(self.key, browser, "request", form):
                return _denied()
            if token and self._session_status(request, token):
                return _denied()
            bundles = ('<label>Bundle <select name="bundle">'
                       '<option value="Observer" selected>Observer</option>'
                       '<option value="Operator">Operator</option>'
                       '<option value="Sovereign">Sovereign</option></select></label> ')
            choice = _button(CONTROL_PATH + "request", _nonce(self.key, browser, "request"), "Kirim Permintaan", bundles)
            return _page("Request Access", f'<div class="access-action">{choice}</div>{_ACCESS_GUIDE}')
        if action not in ("request", "redeem") or not _csrf_valid(self.key, browser, action, form):
            return _denied()
        if token and self._session_status(request, token):
            return _denied()
        binding = _nonce(self.key, browser, "binding")
        with self.lock:
            if action == "request":
                return self._request_access(request, browser, binding, form.get("bundle", OBSERVER))
            return self._redeem(request, binding, browser)

    def _request_access(self, request, browser, binding, bundle):
        if bundle not in BUNDLE_CAPABILITIES:
            return _denied()
        if limited := self.request_rate.check():
            return limited
        self.request_rate.attempts.append(monotonic())
        self.pending = {key: entry for key, entry in self.pending.items()
                        if monotonic() < entry[1] + REDEMPTION_SECONDS}
        if self._browser_request(browser):
            return RedirectResponse(CONTROL_PATH, 303)
        if len(self.pending) >= MAX_BROWSER_PENDING:
            return PlainTextResponse(_DENIED, 429)
        result = self._call(request, "request", {"bundle": bundle})
        if not result.get("ok"):
            return self._restricted(request)
        self.pending[binding] = (result["request_id"], monotonic() + REQUEST_SECONDS, bundle)
        response = RedirectResponse(CONTROL_PATH, 303)
        _set_cookie(response, PENDING_COOKIE, browser, max_age=_PENDING_COOKIE_SECONDS)
        return response

    def _redeem(self, request, binding, browser):
        if limited := self.redeem_rate.check():
            return limited
        entry = self._browser_request(browser)
        grant = self._call(request, "poll", {"request_id": entry[0]}).get("grant_id") if entry else None
        result = self._call(request, "redeem", {"grant_id": grant}) if grant else {}
        if not result.get("ok"):
            self.redeem_rate.attempts.append(monotonic())
            return self._restricted(request)
        del self.pending[binding]
        response = RedirectResponse(CONTROL_PATH, 303)
        _set_cookie(response, SESSION_COOKIE, result["token"])
        response.delete_cookie(PENDING_COOKIE, **_COOKIE_OPTIONS)
        return response


def install_control_browser(app, port):
    browser = ControlBrowser()
    app.add_middleware(BrowserAccessMiddleware, host=f"control.localhost:{port}", prefix=CONTROL_PATH)

    @app.get(CONTROL_PATH.rstrip("/"), include_in_schema=False)
    def control_slash():
        return RedirectResponse(CONTROL_PATH)

    @app.get(CONTROL_PATH, include_in_schema=False)
    def control_page(request: Request):
        return browser.page(request)

    @app.get(CONTROL_PATH + "api/status", include_in_schema=False)
    def control_status(request: Request):
        return browser.status(request)

    @app.get(STATUS_SUMMARY_PATH, include_in_schema=False)
    def control_status_summary(request: Request):
        return browser.status_summary(request)

    @app.get(CONTROL_PATH + "pairing.{kind}", include_in_schema=False)
    def control_pairing(request: Request, kind: str):
        return browser.pairing(request, kind)

    @app.post(ACTIONS_PATH, include_in_schema=False)
    async def control_execute(request: Request):
        return await run_in_threadpool(browser.execute, request, await _form(request, max_fields=6, app_overrides=True))

    @app.post(FREEZE_PATH, include_in_schema=False)
    async def control_execute_freeze(request: Request):
        return await run_in_threadpool(browser.execute_freeze, request, await _form(request, max_fields=5))

    @app.post(APP_FREEZE_PATH, include_in_schema=False)
    async def control_execute_app_freeze(request: Request):
        return await run_in_threadpool(browser.execute_app_freeze, request, await _form(request, max_fields=4))

    @app.post(WORK_FREEZE_PATH, include_in_schema=False)
    async def control_execute_work_freeze(request: Request):
        return await run_in_threadpool(browser.execute_work_freeze, request, await _form(request, max_fields=4))

    @app.post(WORK_ECONOMY_PATH, include_in_schema=False)
    async def control_execute_work_economy(request: Request):
        return await run_in_threadpool(browser.execute_work_economy, request, await _form(request, max_fields=9))

    @app.post(WORK_ECONOMY_SNAPSHOT_PATH, include_in_schema=False)
    async def control_execute_work_economy_snapshot(request: Request):
        return await run_in_threadpool(browser.execute_work_economy_snapshot, request, await _form(request, max_fields=2))

    @app.post(CENTRAL_BANK_FX_PATH, include_in_schema=False)
    async def control_execute_cb_fx_rate(request: Request):
        return await run_in_threadpool(browser.execute_cb_fx_rate, request, await _form(request, max_fields=3, max_bytes=3072))

    @app.post(CENTRAL_BANK_RATES_PATH, include_in_schema=False)
    async def control_execute_cb_interest_rates(request: Request):
        return await run_in_threadpool(browser.execute_cb_interest_rates, request, await _form(request, max_fields=4, max_bytes=3072))

    @app.post(CENTRAL_BANK_LOAN_PATH, include_in_schema=False)
    async def control_execute_cb_loan(request: Request):
        return await run_in_threadpool(browser.execute_cb_loan, request, await _form(request, max_fields=5, max_bytes=3072))

    @app.post(CENTRAL_BANK_REPAY_PATH, include_in_schema=False)
    async def control_execute_cb_repay(request: Request):
        return await run_in_threadpool(browser.execute_cb_repay, request, await _form(request, max_fields=5, max_bytes=3072))

    @app.post(CENTRAL_BANK_INTEREST_RUN_PATH, include_in_schema=False)
    async def control_execute_cb_run_interest(request: Request):
        return await run_in_threadpool(browser.execute_cb_run_interest, request, await _form(request, max_fields=3, max_bytes=1024))

    @app.post(CENTRAL_BANK_RECONCILE_PATH, include_in_schema=False)
    async def control_execute_cb_reconcile(request: Request):
        return await run_in_threadpool(browser.execute_cb_reconcile, request, await _form(request, max_fields=1, max_bytes=1024))

    @app.post(CONTROL_PATH + "{action}", include_in_schema=False)
    async def control_mutate(request: Request, action: str):
        return await run_in_threadpool(browser.mutate, request, action, await _form(request))


def _vault_icon(name):
    return ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{_VAULT_ICONS[name]}</svg>')


def _vault_timer(seconds, max_ttl=None):
    seconds = max(0, int(seconds))
    minutes, remainder = divmod(seconds, 60)
    tone = " countdown-critical" if seconds < 10 else " countdown-soon" if seconds < 30 else ""
    progress = ""
    if type(max_ttl) is int and max_ttl > 0:
        progress = f'<progress max="{max_ttl}" value="{min(seconds, max_ttl)}" aria-label="Sisa waktu"></progress>'
    expired = "Kedaluwarsa — klik Perbarui" if not seconds else ""
    return (f'<div class="timer" data-remaining="{seconds}">'
            f'<span class="countdown{tone}">{minutes:02d}:{remainder:02d}</span>{progress}'
            f'<span class="expired" role="status">{expired}</span></div>')


def _vault_request_form(action, csrf, public_id, label, style=""):
    icon = _vault_icon("stop") if style == "revoke" else ""
    return (f'<form method="post" action="{escape(PANEL_PATH + action)}">'
            f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
            f'<input type="hidden" name="request_id" value="{escape(public_id)}">'
            f'<button type="submit" class="{escape(style)}">{icon}{escape(label)}</button></form>')


def _vault_decision(scope, csrf, public_id):
    approve = _vault_request_form(scope + "approve", csrf, public_id, "Setujui", "approve")
    reject = _vault_request_form(scope + "reject", csrf, public_id, "Tolak")
    return f'<div class="actions">{approve}{reject}</div>'


def _vault_capabilities(capabilities):
    items = "".join(f"<li><code>{escape(capability)}</code></li>" for capability in capabilities)
    return f'<ul class="capabilities">{items}</ul>'


def _vault_callout(title, body):
    return (f'<div class="callout"><strong class="callout-heading">{_vault_icon("warning")}'
            f'{escape(title)}</strong>{body}</div>')


def _vault_list(items, empty_message, *, list_id, checked=False):
    scroll = " is-scrollable" if len(items) > 3 else ""
    hidden = " hidden" if not items else ""
    empty_hidden = " hidden" if items else ""
    icon = _vault_icon("check") if checked else ""
    return (f'<ul class="entry-list{scroll}" id="{escape(list_id)}"{hidden}>{"".join(items)}</ul>'
            f'<p class="empty"{empty_hidden}>{icon}{escape(empty_message)}</p>')


def _vault_elevation(entry, csrf, module, scope, title, label, active_ttl, capabilities, warning):
    public_id = entry["public_id"]
    active = entry["state"] == "active"
    status = "Aktif" if active else "Menunggu persetujuan"
    reference = (f'<span class="reference">Ref. <code title="{escape(public_id)}">'
                 f'{escape(public_id[:8])}</code></span>')
    timer = _vault_timer(entry["remaining_seconds"], entry.get("max_ttl", active_ttl if active else REQUEST_SECONDS))
    heading = (f'<div class="row-heading"><span class="module-badge" data-module="{module}">/{module}</span>'
               f'<strong>{escape(title)}</strong>{reference}</div>')
    capability = entry.get("capability")
    capability_list = _vault_capabilities((capability,) if capability else capabilities)
    if active:
        controls = _vault_request_form(scope + "-revoke", csrf, public_id, "Cabut " + label, "revoke")
        warning = _vault_impact_details(warning)
    else:
        controls = _vault_decision(scope + "-", csrf, public_id)
    return (f'<li class="entry {scope}-card" data-elevation="{scope}" id="request-{escape(public_id)}" tabindex="-1">'
            f'{heading}<span class="catalog-state" data-state="{entry["state"]}">{status}</span>'
            f'{capability_list}{timer}{warning}{controls}</li>')


def _vault_impact_details(warning):
    return f'<details class="impact-details"><summary>Detail dampak</summary>{warning}</details>'


def _vault_catalog_card(module, scope, title, short_name, warning, entries):
    active = sum(entry["state"] == "active" for entry in entries)
    waiting = len(entries) - active
    states = "".join(
        f'<span class="catalog-state" data-state="{state}">{count} {label}</span>'
        for count, state, label in ((waiting, "pending", "menunggu"), (active, "active", "aktif")) if count
    ) or '<span class="catalog-state">Tidak ada</span>'
    links = "".join(
        f'<a class="queue-link" href="#request-{escape(entry["public_id"])}" data-queue-link>'
        f'Lihat di Antrean <code>{escape(entry["public_id"][:8])}</code></a>'
        for entry in entries if entry["state"] == "pending"
    )
    links_group = f'<div class="catalog-links">{links}</div>' if links else ""
    details = _vault_impact_details(warning) if not entries else ""
    return (f'<section class="card {scope}-card catalog-item" data-module="{module}" '
            f'aria-labelledby="{scope}-title"><div class="catalog-meta">'
            f'<span class="module-badge" data-module="{module}">/{module}</span>{states}</div>'
            f'<h3 id="{scope}-title">{escape(title)}</h3><code class="catalog-capability">{escape(short_name)}</code>'
            f'{links_group}{details}</section>')


def _vault_catalog_filters(counts):
    buttons = []
    for module, label in (("all", "Semua"), ("app", "/app"), ("bank", "/bank"), ("work", "/work")):
        count = counts.get(module, 0)
        counter = f'<span class="filter-count" aria-label="{count} elevasi aktif atau menunggu">{count}</span>'
        pressed = "true" if module == "all" else "false"
        buttons.append(f'<button type="button" data-vault-filter="{module}" aria-pressed="{pressed}" '
                       f'aria-controls="elevation-catalog">{label}{counter}</button>')
    return ('<div class="filters" id="elevation-filters" role="group" aria-label="Filter modul" hidden>'
            + "".join(buttons) + "</div>")


def _vault_ttl_form(csrf, minutes):
    return f"""<form class="ttl-form" method="post" action="{escape(PANEL_PATH + 'ttl')}">
      <input type="hidden" name="csrf" value="{escape(csrf)}">
      <label for="ttl-minutes">TTL Sesi (15–30 menit)</label>
      <div class="ttl-controls">
        <div class="stepper">
          <button type="button" data-ttl-step="-1" aria-label="Kurangi satu menit" hidden>−</button>
          <input type="text" id="ttl-minutes" name="minutes" inputmode="numeric" pattern="1[5-9]|2[0-9]|30"
                 maxlength="2" required value="{escape(str(minutes))}" aria-describedby="ttl-help ttl-error">
          <button type="button" data-ttl-step="1" aria-label="Tambah satu menit" hidden>+</button>
          <span>menit</span>
        </div>
        <button type="submit" class="primary">Simpan TTL</button>
      </div>
      <p class="ttl-help" id="ttl-help">TTL baru berlaku untuk permintaan yang disetujui setelah TTL disimpan.</p>
      <p class="ttl-error" id="ttl-error" role="status" hidden>Masukkan bilangan bulat antara 15 dan 30 menit.</p>
    </form>"""


class VaultControlPanel:
    def __init__(self, authority, host):
        self.authority = authority
        self.host = host
        self.key = token_bytes(32)
        self.lock = Lock()
        self.bindings = {}

    def _binding(self, request):
        cookie = _cookie(request, VAULT_COOKIE)
        return _nonce(self.key, cookie, "vault-binding") if cookie else ""

    def bind(self, request, token):
        binding = self._binding(request)
        if not binding or not _same_origin(request, self.host):
            return ""
        with self.lock:
            self.bindings.pop(binding, None)
            if len(self.bindings) >= 256:
                del self.bindings[next(iter(self.bindings))]
            self.bindings[binding] = (token, token_urlsafe(32))
        return (f'<h2>Control Plane Access</h2>{_VAULT_PURPOSE}<p><a href="{PANEL_PATH}" target="_blank" rel="noopener">'
                'Buka panel persetujuan</a></p>')

    def _session(self, request):
        with self.lock:
            return self.bindings.get(self._binding(request), ("", ""))

    def page(self, request):
        token, session_binding = self._session(request)
        data = self.authority.operator_panel(token) if token else None
        if data is None:
            return _page("Access Restricted", '<p><a href="/">Buka Vault</a></p>', 403)
        csrf = _nonce(self.key, session_binding, "operator")
        pending, active = [], []
        for public_id, seconds in data["pending"]:
            bundle = data["bundles"][public_id]
            reference = f'<code>{escape(public_id[:8])}</code>'
            if bundle == SOVEREIGN:
                reference = f'Referensi permintaan <code>{escape(public_id)}</code>'
                warning = ('<div class="sovereign-warning"><strong>Peringatan Sovereign</strong>'
                           '<p>Freeze Global menghentikan akses ke /app, /bank, dan /work, termasuk pengguna yang '
                           'sudah login. Bundle ini juga memberi wewenang Freeze dan Unfreeze khusus /app. '
                           'Akses /app hanya dapat dibuka kembali ketika status Global dan /app sama-sama NORMAL.</p></div>')
            else:
                pairing = _pairing_view(escape(PANEL_PATH + "pairing/" + public_id))
                impact = ('Operator dapat memblokir atau membuka blokir rekening Bank serta menangguhkan atau '
                          'memulihkan pekerja Work.' if bundle == OPERATOR else
                          'Observer dapat membaca ringkasan status portal.')
                warning = f'<div class="pairing">{pairing}</div>' + _vault_callout("Dampak persetujuan", f"<p>{impact}</p>")
            timer = _vault_timer(seconds, REQUEST_SECONDS)
            actions = _vault_decision("", csrf, public_id)
            capabilities = _vault_capabilities(BUNDLE_CAPABILITIES[bundle])
            if bundle == SOVEREIGN:
                capabilities = ('<details class="bundle-capabilities"><summary>Capability Sovereign</summary>'
                                f'{capabilities}</details>')
            pending.append(
                f'<li class="entry" id="request-{escape(public_id)}" tabindex="-1">'
                f'<div class="row-heading"><span class="module-badge">Bundle</span><strong>{escape(bundle)}</strong>'
                f'</div><div class="reference">{reference}</div>{timer}{warning}{capabilities}{actions}</li>'
            )
        for public_id, label, seconds in data["active"]:
            bundle = escape(data["bundles"][public_id])
            timer = _vault_timer(seconds, REDEMPTION_SECONDS if label == "Grant" else AUTO_LOCK_SECONDS)
            action = _vault_request_form("revoke", csrf, public_id, "Cabut Sesi", "revoke")
            active.append(f'<li class="entry entry-row" id="session-{escape(public_id)}-{label}" tabindex="-1">'
                          '<div class="entry-details">'
                          f'<div class="row-heading"><strong>{escape(label)}</strong><span>{bundle}</span></div>'
                          f'<div class="reference">Referensi <code>{escape(public_id[:8])}</code></div>'
                          f'{timer}</div>{action}</li>')

        app_warning = _vault_callout(
            "Peringatan dampak /app",
            '<p>Penangguhan menghentikan login dan akses sesi akun target. Pemulihan membuka akses kembali. '
            'Pencabutan memutus semua sesi akun target dan mengharuskan login ulang. '
            f'Elevasi berlaku maksimal {APP_ELEVATION_SECONDS // 60} menit.</p>',
        )
        billing_warning = _vault_callout(
            "Peringatan dampak finansial",
            f'<p>Capability <code>{escape(APP_BILLING_RECONCILE)}</code> untuk <code>trial_settlements</code> /app.</p>'
            '<p>Keputusan rekonsiliasi yang keliru dapat membuka kembali penawaran Trial untuk pembayaran yang '
            'belum tuntas dan berisiko memicu debit ganda. Cocokkan pembayaran terkait dengan transaksi Celeste '
            f'Bank sebelum rekonsiliasi. Elevasi berlaku maksimal {BILLING_ELEVATION_SECONDS} detik.</p>',
        )
        override_warning = _vault_callout(
            "Peringatan dampak finansial",
            f'<ul><li><code>{escape(APP_CREDIT_OVERRIDE)}</code> dapat menambah atau mengurangi saldo kredit akun.</li>'
            f'<li><code>{escape(APP_SUBSCRIPTION_OVERRIDE)}</code> dapat mengaktifkan atau menonaktifkan '
            'penanda darurat yang memengaruhi hak akses langganan akun.</li></ul>'
            f'<p>Setiap capability memerlukan persetujuan sendiri dan berlaku maksimal '
            f'{APP_OVERRIDE_ELEVATION_SECONDS} detik.</p>',
        )
        bank_session_warning = _vault_callout(
            "Peringatan dampak sesi /bank",
            f'<p>Capability <code>{escape(BANK_SESSION_REVOKE)}</code> memutus sesi aktif nasabah di '
            '<code>/bank</code> sehingga pengguna harus login ulang.</p>'
            '<p>Opsi cakupan dapat ikut memutus sesi pekerja <code>/work</code> yang memakai kartu rekening '
            f'target. Elevasi berlaku maksimal {BANK_SESSION_ELEVATION_SECONDS} detik.</p>',
        )
        bank_payment_warning = _vault_callout(
            "Peringatan dampak finansial /bank",
            f'<p>Capability <code>{escape(BANK_PAYMENT_RECONCILE)}</code> mencakup rekonsiliasi refund '
            '<code>needs_reconciliation</code> dan pembatalan <code>payment_intents</code> berstatus '
            '<code>pending</code> di Celeste Bank.</p>'
            '<p>Kesalahan rekonsiliasi berdampak langsung pada saldo nasabah, kas bank, dan status pembayaran '
            'merchant. Verifikasi kecukupan saldo dan bukti transaksi sebelum menyetujui. '
            f'Elevasi berlaku maksimal {BANK_PAYMENT_ELEVATION_SECONDS} detik.</p>',
        )
        bank_balance_warning = _vault_callout(
            "Peringatan dampak finansial nyata /bank",
            f'<p>Capability <code>{escape(BANK_BALANCE_ADJUST)}</code> mencatat jurnal koreksi '
            '<code>credit</code>/<code>debit</code> yang langsung mengubah saldo nasabah dan lawan akun '
            'kas/<code>treasury</code> Celeste Bank.</p>'
            '<p>Kesalahan arah, nominal, atau alasan koreksi menimbulkan dampak finansial nyata dan perubahan buku besar. '
            'Verifikasi target, arah koreksi, nominal, dan alasan tertulis sebelum menyetujui. '
            f'Elevasi berlaku maksimal {BANK_BALANCE_ADJUST_ELEVATION_SECONDS} detik.</p>',
        )
        work_session_warning = _vault_callout(
            "Peringatan dampak sesi pekerja /work",
            f'<p>Capability <code>{escape(WORK_SESSION_REVOKE)}</code> memutus token sesi pekerja '
            '<code>WRKS-</code> di <code>/work</code> sehingga pekerja harus login ulang.</p>'
            '<p>Aksi ini tidak menyentuh sesi nasabah <code>/bank</code> maupun sesi admin <code>/work</code>. '
            f'Elevasi berlaku maksimal {WORK_SESSION_ELEVATION_SECONDS} detik.</p>',
        )
        work_shop_warning = _vault_callout(
            "Peringatan rollback lintas /bank dan /work",
            f'<p>Capability <code>{escape(WORK_SHOP_RECOVER)}</code> mengizinkan pemulihan '
            '<code>.shop_transaction.json</code>. Rollback mengembalikan <code>bank_ledger.json</code> ↔ '
            '<code>work_profiles.json</code> ke kondisi sebelum transaksi Shop, termasuk saldo rupiah dan Celeste Coin.</p>'
            f'<p>Verifikasi transaksi yang tertunda sebelum menyetujui. '
            f'Elevasi berlaku maksimal {WORK_SHOP_ELEVATION_SECONDS} detik.</p>',
        )
        work_coin_warning = _vault_callout(
            "Peringatan perubahan suplai Celeste Coin",
            f'<p>Capability <code>{escape(WORK_COIN_ADJUST)}</code> mengizinkan penambahan atau pengurangan '
            'saldo <code>celeste_coin</code> pekerja. Kredit menambah suplai Coin dan debit menguranginya.</p>'
            f'<p>Elevasi berlaku maksimal {WORK_COIN_ELEVATION_SECONDS} detik.</p>',
        )
        elevations = (
            ("app", "app", "Elevasi Akses /app", "Suspend · Restore · Revoke",
             "Elevasi /app", APP_ELEVATION_SECONDS, APP_CAPABILITIES, app_warning, data["app_elevations"]),
            ("app", "billing", "Elevasi Rekonsiliasi Trial", APP_BILLING_RECONCILE,
             "Elevasi Rekonsiliasi", BILLING_ELEVATION_SECONDS, (APP_BILLING_RECONCILE,),
             billing_warning, data["billing_elevations"]),
            ("app", "override", "Elevasi Override Kredit & Langganan", "app.credit.override · app.subscription.override",
             "Elevasi Override", APP_OVERRIDE_ELEVATION_SECONDS, APP_OVERRIDE_CAPABILITIES,
             override_warning, data["override_elevations"]),
            ("bank", "bank-session", "Elevasi Pencabutan Sesi /bank", BANK_SESSION_REVOKE,
             "Elevasi Sesi /bank", BANK_SESSION_ELEVATION_SECONDS, (BANK_SESSION_REVOKE,),
             bank_session_warning, data["bank_session_elevations"]),
            ("bank", "bank-payment", "Elevasi Rekonsiliasi Transaksi /bank", BANK_PAYMENT_RECONCILE,
             "Elevasi Rekonsiliasi Bank", BANK_PAYMENT_ELEVATION_SECONDS, (BANK_PAYMENT_RECONCILE,),
             bank_payment_warning, data["bank_payment_elevations"]),
            ("bank", "bank-balance", "Elevasi Penyesuaian Saldo /bank", BANK_BALANCE_ADJUST,
             "Elevasi Penyesuaian Saldo Bank", BANK_BALANCE_ADJUST_ELEVATION_SECONDS, (BANK_BALANCE_ADJUST,),
             bank_balance_warning, data["bank_balance_elevations"]),
            ("work", "work-session", "Elevasi Pencabutan Sesi Pekerja /work", WORK_SESSION_REVOKE,
             "Elevasi Sesi Pekerja /work", WORK_SESSION_ELEVATION_SECONDS, (WORK_SESSION_REVOKE,),
             work_session_warning, data["work_session_elevations"]),
            ("work", "work-shop", "Elevasi Pemulihan Jurnal Shop /work", WORK_SHOP_RECOVER,
             "Elevasi Pemulihan Jurnal Shop", WORK_SHOP_ELEVATION_SECONDS, (WORK_SHOP_RECOVER,),
             work_shop_warning, data["work_shop_elevations"]),
            ("work", "work-coin", "Elevasi Penyesuaian Celeste Coin /work", WORK_COIN_ADJUST,
             "Elevasi Penyesuaian Celeste Coin", WORK_COIN_ELEVATION_SECONDS, (WORK_COIN_ADJUST,),
             work_coin_warning, data["work_coin_elevations"]),
        )
        catalog, pending_elevations, active_elevations = [], [], []
        counts = {"app": 0, "bank": 0, "work": 0}
        for module, scope, title, short_name, label, max_ttl, capabilities, warning, entries in elevations:
            catalog.append(_vault_catalog_card(module, scope, title, short_name, warning, entries))
            counts[module] += len(entries)
            for entry in entries:
                queue = active_elevations if entry["state"] == "active" else pending_elevations
                queue.append(_vault_elevation(entry, csrf, module, scope, title, label, max_ttl, capabilities, warning))

        queue = pending_elevations + pending
        pending_count = len(pending) + len(pending_elevations)
        pending_tone = " has-pending" if pending_count else ""
        ttl = _vault_ttl_form(csrf, data["ttl"]) if data["live"] else ""
        badge = ('<span class="badge">Otoritas Aktif · Port 7861</span>' if data["live"] else
                 '<span class="badge badge-offline">Koneksi Control Plane Terputus · Port 7861</span>')
        active_list = _vault_list(active, "Tidak ada grant atau sesi aktif.", list_id="active-sessions")
        elevation_list = _vault_list(active_elevations, "Tidak ada elevasi aktif.", list_id="active-elevations")
        queue_list = _vault_list(queue, "Tidak ada permintaan tertunda.",
                                 checked=True, list_id="approval-queue")
        request.state.vault_panel_document = True
        return HTMLResponse(f"""<!doctype html>
<html lang="id" data-theme="modern">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Control Plane Access</title>
  <script id="vault-theme-init">{_VAULT_THEME_INIT_SCRIPT}</script>
  <style>{_VAULT_PANEL_STYLE}</style>
</head>
<body>
<div class="solar-atmosphere" hidden aria-hidden="true">
  <svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMin slice" focusable="false">
    <defs>
      <pattern id="vault-solar-honeycomb" width="72" height="42" patternUnits="userSpaceOnUse">
        <path d="M 0 0 H 24 L 36 21 H 60 L 72 0 M 0 42 H 24 L 36 21 M 60 21 L 72 42"
              fill="none" stroke="#b3d3a2" stroke-opacity=".08"/>
      </pattern>
      <filter id="vault-solar-pairing-ink" color-interpolation-filters="sRGB">
        <feComponentTransfer>
          <feFuncR type="linear" slope="-1.1014" intercept="1.0472"/>
          <feFuncG type="linear" slope="-.9855" intercept="1.0137"/>
          <feFuncB type="linear" slope="-.7801" intercept=".8236"/>
        </feComponentTransfer>
      </filter>
    </defs>
    <rect width="1440" height="900" fill="url(#vault-solar-honeycomb)"/>
    <path d="M -160 720 Q 40 60 720 8 Q 1400 60 1600 720
             M -60 790 Q 190 135 720 8 Q 1250 135 1500 790
             M 130 860 Q 380 190 720 8 Q 1060 190 1310 860
             M 360 900 Q 520 260 720 8 Q 920 260 1080 900
             M 720 8 V 900"
          fill="none" stroke="#efd084" stroke-opacity=".15"/>
    <path d="M -50 130 Q 460 315 1490 130 M -50 280 Q 560 445 1490 280
             M -50 470 Q 560 600 1490 470"
          fill="none" stroke="#a2d5b5" stroke-opacity=".11"/>
  </svg>
  <span class="solar-motes"></span>
</div>
<main>
  <header class="panel-header">
    <div class="header-title">
      <h1>Control Plane Access</h1>
      <span id="authority-status">{badge}</span>
    </div>
    <nav aria-label="Navigasi Vault Otoritas Control Plane">
      <div class="theme-switcher">
        <label class="theme-switcher-label" for="vault-theme-select">{_vault_icon("palette")}<span>Tema</span></label>
        <select id="vault-theme-select" class="theme-select" aria-label="Pilih tema tampilan">
          <option value="modern" selected>Modern</option>
          <option value="old">Old · Archive</option>
          <option value="cyberpunk">Cyberpunk</option>
          <option value="steampunk">Steampunk</option>
          <option value="solarpunk">Solarpunk</option>
        </select>
      </div>
      <a class="button" href="/">Vault</a>
      <a class="button primary" id="vault-refresh" href="{escape(PANEL_PATH)}">Perbarui</a>
      <a class="button" href="{escape(_BACKUP_URL)}">Buka Backup &amp; Restore</a>
    </nav>
  </header>
  <div class="grid overview">
    <section class="card inbox" aria-labelledby="pending-title">
      <div class="panel-heading">
        <h2 id="pending-title" tabindex="-1">Permintaan Tertunda</h2>
        <span id="pending-count" class="pending-badge{pending_tone}">{pending_count} tertunda</span>
      </div>
      {queue_list}
    </section>
    <section class="card sessions" aria-labelledby="active-title">
      <h2 id="active-title" tabindex="-1">Sesi Aktif &amp; Kontrol TTL</h2>{active_list}
      <div id="vault-ttl">{ttl}</div>
      <p class="security-note">Sesi Control Plane berakhir lebih awal saat Vault dikunci atau setelah 10 menit tanpa aktivitas Vault.</p>
      <div class="active-elevation-panel">
        <h3>Elevasi Aktif</h3>{elevation_list}
      </div>
    </section>
  </div>
  <section aria-labelledby="catalog-title">
    <div class="catalog-header">
      <h2 id="catalog-title">Katalog Elevasi</h2>{_vault_catalog_filters(counts)}
    </div>
    <div class="grid elevations" id="elevation-catalog">{"".join(catalog)}</div>
  </section>
</main>
<div class="vault-toasts" id="vault-toasts" role="status" aria-live="polite" aria-atomic="false"></div>
<script>{_VAULT_PANEL_SCRIPT}</script>
</body>
</html>""")

    def pairing(self, request, public_id, kind):
        token, _ = self._session(request)
        if not token or not _PUBLIC_ID.fullmatch(public_id):
            return _denied()
        return _pairing_response(self.authority.operator_pairing_code(token, public_id), kind)

    def mutate(self, request, action, form):
        with self.lock:
            token, session_binding = self.bindings.get(self._binding(request), ("", ""))
            if not token or not _csrf_valid(self.key, session_binding, "operator", form):
                return _denied()
            if action == "ttl":
                try:
                    ok = self.authority.set_ttl_minutes(token, form.get("minutes"))
                except ValueError:
                    return _denied(400)
            else:
                public_id = form.get("request_id", "")
                if not _PUBLIC_ID.fullmatch(public_id):
                    return _denied()
                if action in ("app-approve", "app-reject", "app-revoke"):
                    ok = form.keys() == {"csrf", "request_id"} and self.authority.operator_app_elevation(
                        token, action, public_id,
                    )
                elif action in ("billing-approve", "billing-reject", "billing-revoke"):
                    ok = form.keys() == {"csrf", "request_id"} and self.authority.operator_billing_elevation(
                        token, action, public_id,
                    )
                elif action in ("override-approve", "override-reject", "override-revoke"):
                    ok = form.keys() == {"csrf", "request_id"} and self.authority.operator_app_override_elevation(
                        token, action, public_id,
                    )
                elif action in ("bank-session-approve", "bank-session-reject", "bank-session-revoke"):
                    ok = form.keys() == {"csrf", "request_id"} and self.authority.operator_bank_session_elevation(
                        token, action, public_id,
                    )
                elif action in ("bank-payment-approve", "bank-payment-reject", "bank-payment-revoke"):
                    ok = form.keys() == {"csrf", "request_id"} and self.authority.operator_bank_payment_elevation(
                        token, action, public_id,
                    )
                elif action in ("bank-balance-approve", "bank-balance-reject", "bank-balance-revoke"):
                    ok = form.keys() == {"csrf", "request_id"} and self.authority.operator_bank_balance_elevation(
                        token, action, public_id,
                    )
                elif action in ("work-session-approve", "work-session-reject", "work-session-revoke"):
                    ok = form.keys() == {"csrf", "request_id"} and self.authority.operator_work_session_elevation(
                        token, action, public_id,
                    )
                elif action in ("work-shop-approve", "work-shop-reject", "work-shop-revoke"):
                    ok = form.keys() == {"csrf", "request_id"} and self.authority.operator_work_shop_elevation(
                        token, action, public_id,
                    )
                elif action in ("work-coin-approve", "work-coin-reject", "work-coin-revoke"):
                    ok = form.keys() == {"csrf", "request_id"} and self.authority.operator_work_coin_elevation(
                        token, action, public_id,
                    )
                else:
                    ok = self.authority.operator_action(token, action, public_id)
        return RedirectResponse(PANEL_PATH, 303) if ok else _denied()


def install_vault_control_panel(app, authority, host):
    panel = VaultControlPanel(authority, host)
    app.add_middleware(BrowserAccessMiddleware, host=host, prefix=PANEL_PATH, vault_panel=panel)

    @app.get(PANEL_PATH, include_in_schema=False)
    def vault_control_page(request: Request):
        return panel.page(request)

    @app.get(PANEL_PATH + "pairing/{public_id}.{kind}", include_in_schema=False)
    def vault_control_pairing(request: Request, public_id: str, kind: str):
        return panel.pairing(request, public_id, kind)

    @app.post(PANEL_PATH + "{action}", include_in_schema=False)
    async def vault_control_mutate(request: Request, action: str):
        return await run_in_threadpool(panel.mutate, request, action, await _form(request))
