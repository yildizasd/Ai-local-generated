"""
vault.py: Antarmuka web lokal pribadi (Celeste Personal Credential Vault).

Keamanan & Isolasi:
- Terpasang di `/vault/` pada server utama `main.py` di balik middleware *localhost-only*
  (hanya 127.0.0.1 / ::1; akses dari LAN/Wi-Fi otomatis ditolak HTTP 403).
- Juga dapat dijalankan mandiri lewat `python vault.py` (127.0.0.1:7861).
- Menggunakan enkripsi Zero-Knowledge Dual-Slot (Master Password + Recovery Key).
- Auto-sync dari Encrypted Staging Inbox saat dibuka atau disinkronkan.
- Token sesi & DEK hanya disimpan di RAM (tidak pernah memakai localStorage / BrowserState).
"""
import base64
import html
import inspect
import logging
import json
import re
from datetime import datetime
from functools import partial

import gradio as gr

from config import DATA_FOLDER
from vault_backup_ui import BACKUP_CSS, BACKUP_HTML, BACKUP_JS
from dev_vault import (
    recover_pending_account_deletion,
    ACCOUNT_DELETION_ERROR,
    AUTO_LOCK_SECONDS,
    change_master_password,
    delete_credential_note,
    emergency_reset_vault,
    execute_permanent_account_deletion,
    fetch_credential_password_for_action,
    generate_demo_password,
    get_vault_entry,
    initialize_vault,
    is_vault_unlocked,
    list_active_sessions,
    list_directory_accounts,
    list_vault_audit_logs,
    lock_vault,
    preview_permanent_account_deletion,
    record_vault_audit_event,
    recover_vault_with_key,
    regenerate_recovery_key,
    reset_account_password_and_save,
    revoke_active_session,
    revoke_other_sessions,
    save_credential_note,
    unlock_vault,
    vault_exists,
)
from account_dropdown import AccountDropdown, account_choices_update
from ui_theme import APP_CSS, APP_THEME, DARK_MODE_HEAD, UI_ENHANCE_JS, format_status_html, render_empty_state_html, render_status_html

_logger = logging.getLogger(__name__)

VAULT_HOST = "127.0.0.1"
VAULT_PORT = 7861
_control_authority = None

VAULT_EXTRA_CSS = """
.cv-shell { width: 100%; max-width: 1220px; min-width: 0; margin: 0 auto; padding: 14px 18px 40px 18px; box-sizing: border-box; }
.cv-stats-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 12px;
    margin: 12px 0 16px 0;
}
.cv-stat-card {
    background: var(--ci-surface, #111827);
    border: 1px solid var(--ci-border-strong, rgba(148, 163, 184, 0.25));
    border-top: 3px solid var(--ci-accent);
    border-radius: var(--ci-radius-md);
    padding: 14px 16px;
    box-shadow: var(--ci-shadow-sm);
}
.cv-stat-label { font-size: 0.76rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; color: var(--ci-text-muted) !important; margin-bottom: 4px; }
.cv-stat-value { font-size: 1.35rem; font-weight: 800; color: var(--ci-text-heading) !important; font-variant-numeric: tabular-nums; }
.cv-recovery-banner {
    border: 2px solid #f59e0b !important;
    background: rgba(245, 158, 11, 0.10) !important;
    border-radius: 12px;
    padding: 14px 16px;
    margin-bottom: 14px;
}
.cv-recovery-code {
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 1.25rem;
    font-weight: 700;
    letter-spacing: 0.08em;
    padding: 10px 14px;
    border-radius: 8px;
    border: 1px dashed #f59e0b;
    display: inline-block;
    margin: 8px 0;
    user-select: all;
}
.cv-table-wrap {
    width: 100%;
    max-width: 100%;
    min-width: 0;
    box-sizing: border-box;
    overflow-x: auto;
    border: 1px solid var(--ci-border, rgba(148, 163, 184, 0.25));
    border-radius: 12px;
    background: var(--ci-surface, #111827);
}
.cv-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.88rem;
}
.cv-table th {
    text-align: left;
    padding: 11px 12px;
    font-size: 0.76rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    opacity: 0.8;
    border-bottom: 1px solid var(--ci-border, rgba(148, 163, 184, 0.25));
    white-space: nowrap;
}
.cv-table td {
    padding: 11px 12px;
    border-bottom: 1px solid var(--ci-border, rgba(148, 163, 184, 0.14));
    vertical-align: middle;
}
.cv-table tr:last-child td { border-bottom: none; }
.cv-table tr:hover td:not(.cv-mod-detail-cell) { background: var(--ci-row-hover); }
.cv-badge {
    display: inline-block;
    font-size: 0.72rem;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 999px;
    white-space: nowrap;
}
.cv-badge-app { background: rgba(59, 130, 246, 0.16); color: #60a5fa; border: 1px solid rgba(59, 130, 246, 0.35); }
.cv-badge-bank { background: rgba(16, 185, 129, 0.16); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.35); }
.cv-badge-work { background: rgba(245, 158, 11, 0.16); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.35); }
.cv-badge-admin { background: rgba(245, 158, 11, 0.16); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.35); }
.cv-badge-neutral { background: rgba(148, 163, 184, 0.14); color: inherit; border: 1px solid rgba(148, 163, 184, 0.28); }
.cv-badge-blocked { background: rgba(239, 68, 68, 0.16); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.35); }
html[data-ci-theme="light"] .cv-badge-app { background: #eff6ff; color: #1d4ed8; border-color: #bfdbfe; }
html[data-ci-theme="light"] .cv-badge-bank { background: #ecfdf5; color: #047857; border-color: #a7f3d0; }
html[data-ci-theme="light"] .cv-badge-work,
html[data-ci-theme="light"] .cv-badge-admin { background: #fffbeb; color: #92400e; border-color: #fde68a; }
html[data-ci-theme="light"] .cv-badge-blocked { background: #fef2f2; color: #b91c1c; border-color: #fecaca; }
.cv-mono { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 0.85rem; }
.cv-user-cell, .cv-pw-cell {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
}
.cv-pw-text {
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 0.85rem;
    letter-spacing: 0.04em;
    padding: 3px 8px;
    border-radius: 6px;
    background: rgba(148, 163, 184, 0.12);
    min-width: 96px;
}
.cv-mini-btn {
    border: 1px solid var(--ci-border, rgba(148, 163, 184, 0.32));
    background: transparent;
    color: inherit;
    font-size: 0.74rem;
    font-weight: 600;
    padding: 3px 8px;
    border-radius: 6px;
    cursor: pointer;
    transition: background 0.15s ease, border-color 0.15s ease;
    white-space: nowrap;
}
.cv-mini-btn:hover {
    background: var(--ci-accent-soft);
    border-color: var(--ci-accent-border);
}
.cv-muted-tag { font-size: 0.78rem; opacity: 0.65; font-style: italic; }
.cv-empty-card {
    padding: 28px 16px;
    text-align: center;
    border: 1px dashed var(--ci-border, rgba(148, 163, 184, 0.35));
    border-radius: 12px;
    opacity: 0.8;
}
@media (max-width: 768px) {
    .cv-stats-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}

/* Lock Screen Redesign (clean, proportional, no tab overflow) */
.cv-lock-card {
    max-width: 540px !important;
    width: 100% !important;
    margin: 28px auto 44px auto !important;
    background: var(--ci-surface) !important;
    border: 1px solid var(--ci-border-strong) !important;
    border-radius: 16px !important;
    padding: 28px 32px 24px 32px !important;
    box-shadow: var(--ci-shadow-md) !important;
    gap: 12px !important;
}
.cv-lock-card > .form,
.cv-lock-card .cv-lock-panel,
.cv-lock-card .cv-lock-panel > .form {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    padding: 0 !important;
}
.cv-lock-head {
    margin-bottom: 14px;
    padding-bottom: 12px;
    border-bottom: 1px solid var(--ci-border);
}
.cv-lock-title-row {
    display: flex;
    align-items: center;
    gap: 9px;
    margin-bottom: 5px;
}
.cv-lock-icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 28px;
    height: 28px;
    border-radius: 8px;
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text);
    border: 1px solid var(--ci-accent-border);
    flex-shrink: 0;
}
.cv-lock-title {
    margin: 0 !important;
    font-size: 1.2rem !important;
    font-weight: 800 !important;
    letter-spacing: -0.02em;
    color: var(--ci-text-heading) !important;
    line-height: 1.25;
}
.cv-lock-sub {
    margin: 0 !important;
    font-size: 0.85rem;
    line-height: 1.48;
    color: var(--ci-text-muted) !important;
}
.cv-lock-links-row {
    display: flex !important;
    justify-content: center !important;
    align-items: center !important;
    gap: 18px !important;
    flex-wrap: wrap !important;
    margin-top: 8px !important;
    padding-top: 4px !important;
}
.cv-back-row {
    display: flex !important;
    justify-content: flex-start !important;
    align-items: center !important;
    margin-bottom: 4px !important;
}
.cv-text-link {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    color: var(--ci-text-muted) !important;
    font-size: 0.82rem !important;
    font-weight: 600 !important;
    padding: 4px 6px !important;
    min-height: 0 !important;
    min-width: 0 !important;
    width: auto !important;
    flex: 0 0 auto !important;
    cursor: pointer !important;
    text-decoration: none !important;
    transition: color 0.15s ease !important;
}
.cv-text-link:hover {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    color: var(--ci-accent-text) !important;
    text-decoration: underline !important;
}
.cv-text-link-danger:hover {
    color: #dc2626 !important;
}
html[data-ci-theme="dark"] .cv-text-link-danger:hover {
    color: #f87171 !important;
}
.cv-lock-status-wrap {
    margin-top: 4px !important;
}
.cv-lock-status-wrap:empty {
    display: none !important;
    margin: 0 !important;
}
.cv-status-box {
    border-radius: 10px;
    padding: 11px 14px;
    margin-top: 8px;
    font-size: 0.85rem;
    line-height: 1.5;
    border: 1px solid var(--ci-border-strong);
    background: var(--ci-surface-subtle);
    color: var(--ci-text-secondary) !important;
}
.cv-status-box strong { color: var(--ci-text-heading) !important; }
.cv-status-box code {
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 0.82rem;
    padding: 1px 6px;
    border-radius: 5px;
    background: var(--ci-surface-elevated);
    border: 1px solid var(--ci-border-strong);
}
.cv-status-info {
    background: var(--ci-accent-soft);
    border-color: var(--ci-accent-border);
    color: var(--ci-accent-text) !important;
}
.cv-status-info strong { color: var(--ci-accent-text) !important; }
.cv-status-error {
    background: rgba(239, 68, 68, 0.1);
    border-color: rgba(239, 68, 68, 0.34);
    color: #dc2626 !important;
}
.cv-status-error strong { color: #b91c1c !important; }
html[data-ci-theme="dark"] .cv-status-error { color: #fca5a5 !important; }
html[data-ci-theme="dark"] .cv-status-error strong { color: #fecaca !important; }
.cv-status-success {
    background: var(--ci-success-bg);
    border-color: var(--ci-success-border);
    color: var(--ci-success-text) !important;
}
.cv-status-success strong { color: var(--ci-success-text) !important; }
.cv-lock-security-foot {
    margin-top: 14px;
    padding-top: 13px;
    border-top: 1px solid var(--ci-border);
    display: flex;
    align-items: flex-start;
    gap: 9px;
    font-size: 0.78rem;
    line-height: 1.48;
    color: var(--ci-text-muted) !important;
}
.cv-lock-security-foot svg {
    flex-shrink: 0;
    margin-top: 2px;
    color: var(--ci-accent-text);
}
.cv-lock-security-foot strong {
    color: var(--ci-text-secondary) !important;
    font-weight: 700;
}
/* Ensure show/hide eye icon inside lock card is never clipped */
.cv-lock-card .ci-pw-host {
    position: relative !important;
    overflow: visible !important;
}
.cv-lock-card .ci-pw-input {
    padding-right: 44px !important;
}
.cv-lock-card .ci-pw-toggle {
    z-index: 30 !important;
}
@media (max-width: 640px) {
    .cv-lock-card {
        margin: 14px auto 28px auto !important;
        padding: 22px 18px 20px 18px !important;
    }
}

/* Active Sessions Monitor */
.cv-sess-stats-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 12px;
    margin: 4px 0 14px 0;
}
.cv-stat-card.cv-sess-app { border-top: 3px solid #3b82f6; }
.cv-stat-card.cv-sess-bank { border-top: 3px solid #10b981; }
.cv-stat-card.cv-sess-work { border-top: 3px solid #f59e0b; }
.cv-stat-card.cv-sess-total { border-top: 3px solid var(--ci-accent); }
.cv-stat-sub { font-size: 0.74rem; color: var(--ci-text-muted) !important; margin-top: 3px; }
.cv-badge-vault { background: var(--ci-accent-soft); color: var(--ci-accent-text) !important; border: 1px solid var(--ci-accent-border); }
.cv-status-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 0.74rem;
    font-weight: 700;
    padding: 3px 9px;
    border-radius: 999px;
    white-space: nowrap;
}
.cv-status-live {
    background: var(--ci-success-bg);
    color: var(--ci-success-text) !important;
    border: 1px solid var(--ci-success-border);
}
.cv-status-current {
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}
.cv-status-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: currentColor;
    display: inline-block;
}
.cv-revoke-btn {
    border: 1px solid rgba(239, 68, 68, 0.42);
    background: rgba(239, 68, 68, 0.08);
    color: #dc2626;
    font-size: 0.74rem;
    font-weight: 700;
    padding: 4px 10px;
    border-radius: 7px;
    cursor: pointer;
    transition: background 0.15s ease, border-color 0.15s ease;
    white-space: nowrap;
}
.cv-revoke-btn:hover {
    background: rgba(239, 68, 68, 0.18);
    border-color: rgba(239, 68, 68, 0.65);
}
html[data-ci-theme="dark"] .cv-revoke-btn { color: #fca5a5; }
.cv-revoke-btn:disabled { opacity: 0.55; cursor: wait; }
.cv-sess-confirm-bar {
    background: rgba(239, 68, 68, 0.08) !important;
    border: 1px solid rgba(239, 68, 68, 0.35) !important;
    border-radius: 11px !important;
    padding: 12px 16px !important;
    margin: 4px 0 10px 0 !important;
    gap: 10px !important;
}
.cv-hidden-bridge {
    position: absolute !important;
    width: 1px !important;
    height: 1px !important;
    overflow: hidden !important;
    opacity: 0 !important;
    pointer-events: none !important;
}
@media (max-width: 768px) {
    .cv-sess-stats-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}

/* Audit Log Akses Sensitif */
.cv-audit-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px;
    margin: 4px 0 12px 0;
}
.cv-append-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 0.74rem;
    font-weight: 700;
    padding: 3px 10px;
    border-radius: 999px;
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}
.cv-status-fail {
    background: rgba(239, 68, 68, 0.12);
    color: #dc2626;
    border: 1px solid rgba(239, 68, 68, 0.34);
}
html[data-ci-theme="dark"] .cv-status-fail { color: #fca5a5; }

/* Permanent Account Deletion Modal */
body.cv-modal-open { overflow: hidden !important; }
.cv-modal-backdrop {
    position: fixed !important;
    inset: 0 !important;
    z-index: 9999 !important;
    background: rgba(15, 23, 42, 0.72) !important;
    backdrop-filter: blur(4px);
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
    padding: 16px !important;
    overflow: hidden !important;
}
.cv-modal-card {
    width: 100% !important;
    max-width: 580px !important;
    max-height: calc(100vh - 32px) !important;
    margin: auto !important;
    overflow: hidden !important;
    display: flex !important;
    flex-direction: column !important;
    flex-wrap: nowrap !important;
    background: var(--ci-surface, #111827) !important;
    border: 1px solid rgba(239, 68, 68, 0.42) !important;
    border-radius: 16px !important;
    padding: 0 !important;
    box-shadow: 0 24px 64px rgba(0, 0, 0, 0.55) !important;
    gap: 0 !important;
}
.cv-modal-header {
    display: flex !important;
    align-items: center !important;
    justify-content: space-between !important;
    gap: 12px !important;
    flex: 0 0 auto !important;
    padding: 14px 18px !important;
    border-bottom: 1px solid var(--ci-border-strong) !important;
    background: var(--ci-surface, #111827) !important;
}
.cv-modal-close-btn {
    min-width: 34px !important;
    width: 34px !important;
    height: 34px !important;
    padding: 0 !important;
    flex: 0 0 34px !important;
    font-size: 1.25rem !important;
    line-height: 1 !important;
    border-radius: 8px !important;
}
.cv-modal-body {
    flex: 1 1 auto !important;
    min-height: 0 !important;
    overflow-y: auto !important;
    overscroll-behavior: contain;
    display: flex !important;
    flex-direction: column !important;
    flex-wrap: nowrap !important;
    padding: 14px 18px !important;
    gap: 8px !important;
}
.cv-modal-body > * {
    flex: 0 0 auto !important;
    min-height: auto !important;
}
.cv-modal-footer {
    flex: 0 0 auto !important;
    display: flex !important;
    gap: 10px !important;
    padding: 12px 18px !important;
    border-top: 1px solid var(--ci-border-strong) !important;
    background: var(--ci-surface, #111827) !important;
}
.cv-modal-head { margin-bottom: 6px; }
.cv-modal-title {
    margin: 0;
    font-size: 1.12rem;
    font-weight: 800;
    color: #ef4444 !important;
    line-height: 1.28;
    word-break: break-word;
    overflow-wrap: anywhere;
}
html[data-ci-theme="light"] .cv-modal-title { color: #dc2626 !important; }
.cv-modal-title code,
.cv-del-alert code {
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 0.88em;
    padding: 1px 6px;
    border-radius: 5px;
    background: rgba(148, 163, 184, 0.18);
    border: 1px solid rgba(148, 163, 184, 0.34);
    color: inherit !important;
    word-break: break-word;
    overflow-wrap: anywhere;
}
.cv-modal-sub {
    margin: 3px 0 0 0;
    font-size: 0.82rem;
    color: var(--ci-text-secondary) !important;
}
.cv-del-badges {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    margin: 6px 0 8px 0;
}
.cv-del-alert {
    border-radius: 10px;
    padding: 8px 11px;
    margin-bottom: 7px;
    font-size: 0.81rem;
    line-height: 1.42;
    border: 1px solid var(--ci-border-strong);
}
.cv-del-alert strong { font-weight: 700; color: inherit !important; }
.cv-del-alert ul { margin: 4px 0 0 18px; padding: 0; }
.cv-del-alert li { margin: 2px 0; color: inherit !important; }
.cv-del-alert-danger {
    background: rgba(239, 68, 68, 0.1);
    border-color: rgba(239, 68, 68, 0.36);
    color: #b91c1c !important;
}
html[data-ci-theme="dark"] .cv-del-alert-danger { color: #fecaca !important; }
.cv-del-alert-warn {
    background: rgba(245, 158, 11, 0.11);
    border-color: rgba(245, 158, 11, 0.38);
    color: #92400e !important;
}
html[data-ci-theme="dark"] .cv-del-alert-warn { color: #fde68a !important; }
.cv-del-alert-info {
    background: var(--ci-accent-soft);
    border-color: var(--ci-accent-border);
    color: var(--ci-text-secondary) !important;
}
.cv-del-alert-info strong { color: var(--ci-text-heading) !important; }

/* Compact Grouped Directory (1 row per unique account) */
.cv-dir-summary {
    font-size: 0.8rem;
    color: var(--ci-text-muted) !important;
    margin: 2px 0 8px 0;
}
.cv-mod-badges-wrap {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    align-items: center;
}
.cv-mod-toggle-btn {
    border: 1px solid var(--ci-accent-border) !important;
    background: var(--ci-accent-soft) !important;
    color: var(--ci-accent-text) !important;
    white-space: nowrap;
}
.cv-mod-detail-row[hidden] { display: none !important; }
.cv-mod-detail-cell {
    padding: 0 12px 12px 12px !important;
    background: var(--ci-surface-subtle, rgba(15, 23, 42, 0.35));
}
.cv-mod-detail-list {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding-top: 10px;
}
.cv-mod-detail-item {
    display: grid;
    grid-template-columns: minmax(135px, auto) minmax(95px, auto) 1fr auto;
    gap: 8px 12px;
    align-items: center;
    padding: 9px 12px;
    border-radius: 10px;
    border: 1px solid var(--ci-border, rgba(148, 163, 184, 0.22));
    background: var(--ci-surface, #111827);
}
.cv-mod-detail-meta {
    font-size: 0.74rem;
    color: var(--ci-text-muted) !important;
    margin-top: 3px;
}
@media (max-width: 900px) {
    .cv-shell { width: 100% !important; max-width: 100% !important; min-width: 0 !important; box-sizing: border-box !important; padding: 8px 6px 28px 6px; }
    .cv-shell > div, .cv-stats-grid, .cv-sess-stats-grid, .cv-stat-card, .cv-recovery-banner, .cv-table-wrap { min-width: 0 !important; max-width: 100% !important; box-sizing: border-box !important; }
    .cv-stats-grid, .cv-sess-stats-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .cv-filter-row { flex-wrap: wrap !important; align-items: flex-end !important; gap: 10px !important; }
    .cv-filter-row > .block { flex: 1 1 220px !important; min-width: 0 !important; }
    .cv-filter-row > button { flex: 0 0 auto !important; width: auto !important; min-width: max-content !important; white-space: nowrap !important; word-break: normal !important; overflow-wrap: normal !important; }
}
@media (max-width: 768px) {
    .cv-mod-detail-item { grid-template-columns: 1fr; }
}
.cv-recovery-actions { margin: 6px 0 8px 0; }
@media (max-width: 640px) {
    .cv-shell { padding: 6px 2px 24px 2px; }
    .cv-stats-grid, .cv-sess-stats-grid { grid-template-columns: 1fr !important; }
    .cv-filter-row > .block { flex: 1 1 100% !important; width: 100% !important; }
    .cv-filter-row > button { flex: 1 0 auto !important; min-width: max-content !important; }
    .cv-modal-backdrop { padding: 8px !important; }
    .cv-modal-card { max-height: calc(100vh - 16px) !important; }
    .cv-modal-header { padding: 12px 14px !important; }
    .cv-modal-body { padding: 12px 14px !important; }
    .cv-modal-footer { padding: 10px 14px !important; flex-wrap: wrap !important; }
    .cv-recovery-code { font-size: 0.98rem; word-break: break-all; padding: 8px 10px; }
    .cv-table th, .cv-table td { padding: 8px 9px; font-size: 0.82rem; }
}
@media (max-width: 520px) {
    .cv-shell { padding: 4px 0 24px 0; }
    .cv-stats-grid, .cv-sess-stats-grid { grid-template-columns: 1fr !important; }
    .cv-lock-card { padding: 18px 14px !important; }
    .cv-recovery-banner { padding: 12px 12px; }
}
@media (max-width: 420px) {
    .cv-lock-card { padding: 18px 14px !important; }
    .cv-stats-grid, .cv-sess-stats-grid { grid-template-columns: 1fr !important; }
    .cv-recovery-banner { padding: 12px 12px; }
}
"""

VAULT_TABLE_JS = r"""
(() => {
    if (window.__ciVaultTableBound) return;
    window.__ciVaultTableBound = true;

    const copyText = async (text) => {
        if (navigator.clipboard && window.isSecureContext) {
            try {
                await navigator.clipboard.writeText(text);
                return true;
            } catch (e) {}
        }
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        let ok = false;
        try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
        document.body.removeChild(ta);
        return ok;
    };

    const setBridgeValue = (el, val) => {
        if (!el) return;
        const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
        if (setter) setter.call(el, val);
        else el.value = val;
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
    };

    const restoreBtnLater = (btn, label, delayMs) => {
        if (!btn) return;
        setTimeout(() => {
            if (btn.isConnected) {
                btn.textContent = label;
                btn.disabled = false;
            }
        }, delayMs);
    };

    const pwCtrl = {
        queue: [],
        active: null,
        timer: null,
        seq: 0,
        enqueue(item) {
            this.queue.push(item);
            if (!this.active) this.dispatchNext();
        },
        dispatchNext() {
            if (this.active || !this.queue.length) return;
            const inputEl = document.querySelector("#cv-pw-req input, #cv-pw-req textarea");
            const trigBtn = document.querySelector("#cv-pw-trigger");
            const cur = this.queue.shift();
            if (!inputEl || !trigBtn) {
                if (cur.rejectBlob) { try { cur.rejectBlob(new Error("Bridge unavailable")); } catch (e) {} }
                if (cur.btn) { cur.btn.textContent = cur.origText; cur.btn.disabled = false; }
                return this.dispatchNext();
            }
            this.active = cur;
            this.timer = setTimeout(() => {
                if (!this.active || this.active.req_id !== cur.req_id) return;
                this.active = null;
                this.timer = null;
                if (cur.rejectBlob) { try { cur.rejectBlob(new Error("Timeout")); } catch (e) {} }
                if (cur.btn && cur.btn.isConnected) {
                    cur.btn.textContent = cur.action === "copy" ? "Gagal" : cur.origText;
                    if (cur.action === "copy") restoreBtnLater(cur.btn, cur.origText, 1200);
                    else cur.btn.disabled = false;
                }
                this.dispatchNext();
            }, 12000);
            const payload = JSON.stringify({
                req_id: cur.req_id,
                action: cur.action,
                account_key: cur.account_key,
            });
            setBridgeValue(inputEl, payload);
            setTimeout(() => { trigBtn.click(); }, 20);
        },
        async handleResponse(rawPayload) {
            let data = null;
            try { data = JSON.parse(String(rawPayload || "")); } catch (e) { return; }
            if (!data || !this.active || data.req_id !== this.active.req_id) return;
            if (this.timer) { clearTimeout(this.timer); this.timer = null; }
            const cur = this.active;
            this.active = null;

            if (cur.action === "reveal") {
                if (data.ok && cur.span && cur.span.isConnected) {
                    cur.span.textContent = data.password || "";
                    if (cur.btn && cur.btn.isConnected) {
                        cur.btn.setAttribute("data-shown", "1");
                        cur.btn.textContent = "Sembunyikan";
                        cur.btn.setAttribute("aria-label", "Sembunyikan password");
                        cur.btn.disabled = false;
                    }
                } else if (cur.btn && cur.btn.isConnected) {
                    cur.btn.textContent = cur.origText;
                    cur.btn.disabled = false;
                }
            } else if (cur.action === "copy") {
                let ok = false;
                if (data.ok) {
                    const pw = String(data.password || "");
                    if (cur.resolveBlob && cur.clipWritePromise) {
                        try {
                            cur.resolveBlob(new Blob([pw], { type: "text/plain" }));
                            await cur.clipWritePromise;
                            ok = true;
                        } catch (e) {
                            ok = await copyText(pw);
                        }
                    } else {
                        ok = await copyText(pw);
                    }
                } else if (cur.rejectBlob) {
                    try { cur.rejectBlob(new Error(data.error || "Failed")); } catch (e) {}
                }
                if (cur.btn && cur.btn.isConnected) {
                    cur.btn.textContent = ok ? "Tersalin!" : "Gagal";
                    restoreBtnLater(cur.btn, cur.origText, 1500);
                }
            }
            this.dispatchNext();
        },
    };
    window.__ciVaultPw = pwCtrl;

    document.addEventListener("click", async (ev) => {
        const toggleBtn = ev.target.closest("[data-cv-toggle-pw]");
        if (toggleBtn) {
            ev.preventDefault();
            const cell = toggleBtn.closest(".cv-pw-cell");
            if (!cell) return;
            const span = cell.querySelector(".cv-pw-text");
            if (!span) return;
            const isShown = toggleBtn.getAttribute("data-shown") === "1";
            if (isShown) {
                span.textContent = "••••••••";
                toggleBtn.setAttribute("data-shown", "0");
                toggleBtn.textContent = "Lihat";
                toggleBtn.setAttribute("aria-label", "Perlihatkan password");
            } else if (!toggleBtn.disabled) {
                const accountKey = toggleBtn.getAttribute("data-cv-account-key") || "";
                if (!accountKey) return;
                const origText = toggleBtn.getAttribute("data-cv-orig") || toggleBtn.textContent || "Lihat";
                toggleBtn.setAttribute("data-cv-orig", origText);
                toggleBtn.disabled = true;
                toggleBtn.textContent = "Memuat...";
                pwCtrl.seq += 1;
                pwCtrl.enqueue({
                    req_id: `pw-${Date.now()}-${pwCtrl.seq}`,
                    action: "reveal",
                    account_key: accountKey,
                    btn: toggleBtn,
                    span,
                    origText,
                });
            }
            return;
        }

        const copyPwBtn = ev.target.closest("[data-cv-copy-pw]");
        if (copyPwBtn && !copyPwBtn.disabled) {
            ev.preventDefault();
            const accountKey = copyPwBtn.getAttribute("data-cv-account-key") || "";
            if (!accountKey) return;
            const origText = copyPwBtn.getAttribute("data-cv-orig") || copyPwBtn.textContent || "Salin";
            copyPwBtn.setAttribute("data-cv-orig", origText);
            copyPwBtn.disabled = true;
            copyPwBtn.textContent = "Menyalin...";

            let resolveBlob = null;
            let rejectBlob = null;
            let clipWritePromise = null;
            if (
                navigator.clipboard &&
                typeof navigator.clipboard.write === "function" &&
                typeof ClipboardItem !== "undefined" &&
                window.isSecureContext
            ) {
                try {
                    const blobPromise = new Promise((resolve, reject) => {
                        resolveBlob = resolve;
                        rejectBlob = reject;
                    });
                    clipWritePromise = navigator.clipboard.write([
                        new ClipboardItem({ "text/plain": blobPromise }),
                    ]);
                    clipWritePromise.catch(() => {});
                } catch (e) {
                    resolveBlob = null;
                    rejectBlob = null;
                    clipWritePromise = null;
                }
            }
            pwCtrl.seq += 1;
            pwCtrl.enqueue({
                req_id: `pw-${Date.now()}-${pwCtrl.seq}`,
                action: "copy",
                account_key: accountKey,
                btn: copyPwBtn,
                origText,
                resolveBlob,
                rejectBlob,
                clipWritePromise,
            });
            return;
        }

        const copyBtn = ev.target.closest("[data-cv-copy]");
        if (copyBtn) {
            ev.preventDefault();
            const val = copyBtn.getAttribute("data-cv-copy-text") || "";
            const ok = await copyText(val);
            const orig = copyBtn.getAttribute("data-cv-orig") || copyBtn.textContent;
            if (!copyBtn.getAttribute("data-cv-orig")) copyBtn.setAttribute("data-cv-orig", orig);
            copyBtn.textContent = ok ? "Tersalin!" : "Gagal";
            setTimeout(() => { copyBtn.textContent = orig; }, 1500);
            return;
        }

        const revokeBtn = ev.target.closest("[data-cv-revoke-sess]");
        if (revokeBtn && !revokeBtn.disabled) {
            ev.preventDefault();
            const sid = revokeBtn.getAttribute("data-cv-revoke-sess") || "";
            const inputEl = document.querySelector("#cv-sess-revoke-id input, #cv-sess-revoke-id textarea");
            const trigBtn = document.querySelector("#cv-sess-revoke-trigger");
            if (!sid || !inputEl || !trigBtn) return;
            const origText = revokeBtn.textContent || "Putus Sesi";
            revokeBtn.disabled = true;
            revokeBtn.textContent = "Memutus...";
            setTimeout(() => {
                if (revokeBtn.isConnected && revokeBtn.disabled) {
                    revokeBtn.disabled = false;
                    revokeBtn.textContent = origText;
                }
            }, 15000);
            const proto = inputEl.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
            const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
            if (setter) setter.call(inputEl, sid);
            else inputEl.value = sid;
            inputEl.dispatchEvent(new Event("input", { bubbles: true }));
            inputEl.dispatchEvent(new Event("change", { bubbles: true }));
            setTimeout(() => { trigBtn.click(); }, 30);
            return;
        }

        const delBtn = ev.target.closest("[data-cv-del-user]");
        if (delBtn && !delBtn.disabled) {
            ev.preventDefault();
            const uname = delBtn.getAttribute("data-cv-del-user") || "";
            const inputEl = document.querySelector("#cv-del-target-user input, #cv-del-target-user textarea");
            const trigBtn = document.querySelector("#cv-del-preview-trigger");
            if (!uname || !inputEl || !trigBtn) return;
            const origText = delBtn.textContent || "Hapus Permanen";
            delBtn.disabled = true;
            delBtn.textContent = "Memuat...";
            setTimeout(() => {
                if (delBtn.isConnected && delBtn.disabled) {
                    delBtn.disabled = false;
                    delBtn.textContent = origText;
                }
            }, 15000);
            const proto = inputEl.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
            const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
            if (setter) setter.call(inputEl, uname);
            else inputEl.value = uname;
            inputEl.dispatchEvent(new Event("input", { bubbles: true }));
            inputEl.dispatchEvent(new Event("change", { bubbles: true }));
            setTimeout(() => { trigBtn.click(); }, 30);
            return;
        }

        const modBtn = ev.target.closest("[data-cv-toggle-mods]");
        if (modBtn) {
            ev.preventDefault();
            const uid = modBtn.getAttribute("data-cv-toggle-mods") || "";
            if (!uid) return;
            let panel = null;
            if (window.CSS && typeof window.CSS.escape === "function") {
                panel = document.querySelector('[data-cv-mods-panel="' + window.CSS.escape(uid) + '"]');
            }
            if (!panel) {
                panel = Array.from(document.querySelectorAll("[data-cv-mods-panel]")).find(
                    (el) => el.getAttribute("data-cv-mods-panel") === uid
                ) || null;
            }
            if (!panel) return;
            const willShow = panel.hasAttribute("hidden");
            if (willShow) panel.removeAttribute("hidden");
            else panel.setAttribute("hidden", "");
            const cnt = modBtn.getAttribute("data-cv-mod-count") || "";
            const suffix = cnt ? " (" + cnt + ")" : "";
            modBtn.setAttribute("aria-expanded", willShow ? "true" : "false");
            modBtn.textContent = willShow ? ("Tutup Modul" + suffix) : ("Lihat Modul Terdaftar" + suffix);
        }
    });

    const isModalVisible = () => {
        const bd = document.querySelector(".cv-modal-backdrop");
        if (!bd) return false;
        const cs = window.getComputedStyle(bd);
        return cs.display !== "none" && cs.visibility !== "hidden" && !bd.classList.contains("hide");
    };

    const syncModalBodyLock = () => {
        if (!document.body) return;
        document.body.classList.toggle("cv-modal-open", isModalVisible());
    };

    document.addEventListener("keydown", (ev) => {
        if (ev.key !== "Escape") return;
        if (!isModalVisible()) return;
        const cancelBtn = document.querySelector("#cv-del-cancel-btn");
        if (!cancelBtn || cancelBtn.disabled) return;
        ev.preventDefault();
        cancelBtn.click();
    });

    if (document.body) {
        const mo = new MutationObserver(() => requestAnimationFrame(syncModalBodyLock));
        mo.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["class", "style"] });
    }
    setTimeout(syncModalBodyLock, 120);
})();
"""

HANDLE_PW_RES_JS = '(payload) => { try { if (window.__ciVaultPw && payload) window.__ciVaultPw.handleResponse(payload); } catch (e) {} return ""; }'

VAULT_CSS = APP_CSS + "\n" + VAULT_EXTRA_CSS + "\n" + BACKUP_CSS
VAULT_JS = UI_ENHANCE_JS + "\n" + VAULT_TABLE_JS


# ═══════════════════════════════════════════════════════════════
# HELPER RENDER & STATE
# ═══════════════════════════════════════════════════════════════

def _portal_filter_key(label: str) -> str:
    txt = str(label or "").lower()
    if "app" in txt:
        return "app"
    if "bank" in txt:
        return "bank"
    if "work" in txt:
        return "work"
    return "all"


def _render_stats_html(data: dict) -> str:
    return f"""
    <div class="cv-stats-grid">
        <div class="cv-stat-card">
            <div class="cv-stat-label">Total Akun /app</div>
            <div class="cv-stat-value">{int(data.get('app_count', 0))}</div>
        </div>
        <div class="cv-stat-card">
            <div class="cv-stat-label">Total Akun /bank</div>
            <div class="cv-stat-value">{int(data.get('bank_count', 0))}</div>
        </div>
        <div class="cv-stat-card">
            <div class="cv-stat-label">Total Akun /work</div>
            <div class="cv-stat-value">{int(data.get('work_count', 0))}</div>
        </div>
        <div class="cv-stat-card">
            <div class="cv-stat-label">Password Tercatat</div>
            <div class="cv-stat-value">{int(data.get('recorded_count', 0))}</div>
        </div>
        <div class="cv-stat-card">
            <div class="cv-stat-label">Belum Dicatat</div>
            <div class="cv-stat-value">{int(data.get('unrecorded_count', 0))}</div>
        </div>
    </div>
    """


def _build_pw_cell_html(it: dict, reveal_all: bool) -> str:
    key_esc = html.escape(str(it.get("key", "")))
    if it.get("has_password"):
        pw_text = html.escape(str(it.get("password", ""))) if reveal_all else "••••••••"
        shown_attr = "1" if reveal_all else "0"
        toggle_lbl = "Sembunyikan" if reveal_all else "Lihat"
        return (
            f'<div class="cv-pw-cell">'
            f'<span class="cv-pw-text">{pw_text}</span>'
            f'<button type="button" class="cv-mini-btn" data-cv-toggle-pw data-shown="{shown_attr}" '
            f'data-cv-account-key="{key_esc}" aria-label="{toggle_lbl} password">{toggle_lbl}</button>'
            f'<button type="button" class="cv-mini-btn" data-cv-copy-pw data-cv-account-key="{key_esc}" '
            f'aria-label="Salin password">Salin</button>'
            f'</div>'
        )
    if str(it.get("auth_type") or "password") == "card":
        return '<span class="cv-muted-tag">Login via Kartu Bank</span>'
    return '<span class="cv-muted-tag">Belum tercatat &bull; login 1&times; atau reset</span>'


def _render_directory_table_html(items: list, reveal_all: bool = False, is_filtered: bool = False) -> str:
    if not items:
        if is_filtered:
            return render_empty_state_html(
                "Tidak ada akun yang cocok dengan filter pencarian",
                "Ubah filter sistem atau kosongkan kata kunci pencarian untuk melihat seluruh akun.",
            )
        return render_empty_state_html(
            "Belum ada akun terdaftar di brankas",
            "Akun baru dari /app, /bank, dan /work akan otomatis tersinkronisasi saat dibuat atau saat Anda menekan Sinkronkan Akun.",
        )

    portal_order = {"app": 0, "bank": 1, "work": 2}
    portal_badge_map = {
        "app": ("/app", "cv-badge-app"),
        "bank": ("/bank", "cv-badge-bank"),
        "work": ("/work", "cv-badge-work"),
    }

    groups_map: dict = {}
    for it in items:
        norm_u = str(it.get("username", "")).strip().lower() or str(it.get("key", ""))
        groups_map.setdefault(norm_u, []).append(it)

    groups = []
    for norm_u, grp in groups_map.items():
        grp.sort(key=lambda x: (portal_order.get(str(x.get("portal", "")).lower(), 9), str(x.get("role_tier", ""))))
        is_admin = any("ADMIN" in str(x.get("role_tier", "")) for x in grp)
        groups.append((0 if is_admin else 1, norm_u, is_admin, grp))
    groups.sort(key=lambda g: (g[0], g[1]))

    rows_html = []
    for _sort_g, norm_u, is_admin, grp in groups:
        display_uname = str(grp[0].get("username") or norm_u)
        uname_esc = html.escape(display_uname)
        uid_esc = html.escape(norm_u)

        admin_pill = ' <span class="cv-badge cv-badge-admin">ADMIN</span>' if is_admin else ""
        acc_cell = (
            f'<div class="cv-user-cell"><span class="cv-mono"><strong>{uname_esc}</strong></span>'
            f'<button type="button" class="cv-mini-btn" data-cv-copy data-cv-copy-text="{uname_esc}" aria-label="Salin username">Salin</button>'
            f'{admin_pill}</div>'
        )

        mod_badges = []
        seen_portals = set()
        status_flags = set()
        for it in grp:
            p = str(it.get("portal", "")).lower()
            if p not in seen_portals:
                seen_portals.add(p)
                p_lbl, p_cls = portal_badge_map.get(p, (str(it.get("portal_label") or p or "Arsip"), "cv-badge-neutral"))
                mod_badges.append(f'<span class="cv-badge {p_cls}">{html.escape(p_lbl)}</span>')
            meta_up = str(it.get("meta", "")).upper()
            if "DIBLOKIR" in meta_up:
                status_flags.add("DIBLOKIR")
            if "DITANGGUHKAN" in meta_up:
                status_flags.add("DITANGGUHKAN")
        for flag in sorted(status_flags):
            mod_badges.append(f'<span class="cv-badge cv-badge-blocked">{flag}</span>')
        mods_cell = f'<div class="cv-mod-badges-wrap">{"".join(mod_badges)}</div>'

        pw_items = [x for x in grp if str(x.get("auth_type") or "password") != "card" or x.get("has_password")]
        pw_recorded = sum(1 for x in grp if x.get("has_password"))
        if len(grp) == 1 and grp[0].get("has_password"):
            cred_cell = _build_pw_cell_html(grp[0], reveal_all)
        elif not pw_items:
            cred_cell = '<span class="cv-muted-tag">Login via Kartu Bank</span>'
        else:
            cred_cell = f'<span class="cv-muted-tag">{pw_recorded}/{len(pw_items)} password tercatat</span>'

        mod_count = len(grp)
        expanded_attr = "true" if reveal_all else "false"
        btn_label = f"Tutup Modul ({mod_count})" if reveal_all else f"Lihat Modul Terdaftar ({mod_count})"
        detail_btn = (
            f'<button type="button" class="cv-mini-btn cv-mod-toggle-btn" '
            f'data-cv-toggle-mods="{uid_esc}" data-cv-mod-count="{mod_count}" '
            f'aria-expanded="{expanded_attr}">{btn_label}</button>'
        )

        if is_admin:
            action_cell = '<span class="cv-muted-tag">Dilindungi (Admin)</span>'
        else:
            action_cell = (
                f'<button type="button" class="cv-revoke-btn" data-cv-del-user="{uname_esc}" '
                f'aria-label="Hapus permanen akun {uname_esc}">Hapus Permanen</button>'
            )

        rows_html.append(
            f'<tr data-cv-acc-row="{uid_esc}">'
            f"<td>{acc_cell}</td>"
            f"<td>{mods_cell}</td>"
            f"<td>{cred_cell}</td>"
            f"<td>{detail_btn}</td>"
            f"<td>{action_cell}</td>"
            f"</tr>"
        )

        detail_cards = []
        for it in grp:
            p = str(it.get("portal", "")).lower()
            _short_lbl, p_cls = portal_badge_map.get(p, ("Arsip", "cv-badge-neutral"))
            p_full = html.escape(str(it.get("portal_label", "")))
            role_raw = str(it.get("role_tier", ""))
            role_cls = "cv-badge-admin" if "ADMIN" in role_raw else "cv-badge-neutral"
            role_esc = html.escape(role_raw)
            meta_raw = str(it.get("meta", ""))
            meta_esc = html.escape(meta_raw)
            if "DIBLOKIR" in meta_raw or "DITANGGUHKAN" in meta_raw:
                meta_html = f'<span class="cv-badge cv-badge-blocked">{meta_esc}</span>'
            else:
                meta_html = f'<span class="cv-mono">{meta_esc}</span>'
            note_esc = html.escape(str(it.get("note", "") or "-"))
            created_esc = html.escape(str(it.get("created_at", "-")))
            pw_html = _build_pw_cell_html(it, reveal_all)
            detail_cards.append(
                '<div class="cv-mod-detail-item">'
                f'<div><span class="cv-badge {p_cls}">{p_full}</span></div>'
                f'<div><span class="cv-badge {role_cls}">{role_esc}</span></div>'
                f'<div><div>{meta_html}</div>'
                f'<div class="cv-mod-detail-meta">Catatan: {note_esc} &bull; Update: <span class="cv-mono">{created_esc}</span></div></div>'
                f'<div>{pw_html}</div>'
                '</div>'
            )

        hidden_attr = "" if reveal_all else " hidden"
        rows_html.append(
            f'<tr class="cv-mod-detail-row" data-cv-mods-panel="{uid_esc}"{hidden_attr}>'
            f'<td colspan="5" class="cv-mod-detail-cell">'
            f'<div class="cv-mod-detail-list">{"".join(detail_cards)}</div>'
            f'</td></tr>'
        )

    summary_html = (
        f'<div class="cv-dir-summary">Menampilkan <strong>{len(groups)}</strong> akun unik '
        f'({len(items)} entri modul)</div>'
    )
    return (
        summary_html
        + '<div class="cv-table-wrap">'
        '<table class="cv-table">'
        "<thead><tr>"
        "<th>Akun</th><th>Modul Terdaftar</th><th>Kredensial / Status</th>"
        "<th>Detail Modul</th><th>Aksi</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows_html)}</tbody>"
        "</table></div>"
    )


def _render_recovery_banner_html(recovery_key: str) -> str:
    rk_raw = str(recovery_key or "")
    rk = html.escape(rk_raw)
    rk_b64 = base64.b64encode(rk_raw.encode("utf-8")).decode("ascii")
    ts_local = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    txt_content = (
        "CELESTE IMPERIA — DEVELOPER VAULT RECOVERY KEY\n"
        f"Dibuat pada : {ts_local} (waktu lokal)\n"
        f"Recovery Key: {rk_raw}\n\n"
        "PERINGATAN KEAMANAN:\n"
        "- Simpan file ini di media offline atau password manager terenkripsi.\n"
        "- Recovery Key tidak pernah disimpan dalam bentuk teks biasa di server.\n"
        "- Siapa pun yang memiliki kode ini dapat memulihkan Master Password brankas lokal.\n"
    )
    txt_b64 = base64.b64encode(txt_content.encode("utf-8")).decode("ascii")
    return f"""
    <div class="cv-recovery-banner">
        <strong>SIMPAN RECOVERY KEY INI DI TEMPAT AMAN (HANYA DITAMPILKAN SEKALI)</strong><br/>
        Jika suatu saat Anda lupa <em>Master Password</em>, gunakan kode di bawah ini pada tombol
        <strong>Pulihkan dengan Recovery Key</strong> di halaman kunci agar seluruh catatan kredensial tetap bisa dibuka:
        <div><span class="cv-recovery-code">{rk}</span></div>
        <div class="ci-copy-row cv-recovery-actions">
            <button type="button" class="ci-copy-btn" data-ci-copy-b64="{rk_b64}" data-ci-copy-label="Salin Recovery Key" aria-label="Salin Recovery Key">Salin Recovery Key</button>
            <button type="button" class="ci-copy-btn" data-ci-download-b64="{txt_b64}" data-ci-download-name="celeste-vault-recovery-key.txt" data-ci-download-label="Unduh (.txt)" aria-label="Unduh Recovery Key sebagai file teks">Unduh (.txt)</button>
        </div>
        <small>Catatan: Recovery Key tidak pernah disimpan dalam bentuk teks biasa di disk.</small>
    </div>
    """


def _toggle_btn_label(revealed: bool) -> str:
    return "Sembunyikan Semua" if revealed else "Perlihatkan Semua"


VIEW_OUTPUT_COUNT = 17


def _render_lock_status_html(msg: str) -> str:
    raw = str(msg or "").strip()
    if not raw:
        return ""
    if raw.startswith("**Gagal:**") or raw.startswith("**Terkunci Otomatis:**"):
        cls = "cv-status-error"
    elif raw.startswith("**Berhasil:**"):
        cls = "cv-status-success"
    else:
        cls = "cv-status-info"
    safe = html.escape(raw)
    safe = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe)
    safe = re.sub(r"`([^`]+)`", r"<code>\1</code>", safe)
    return f'<div class="cv-status-box {cls}">{safe}</div>'


def _show_unlock_subpanel(mode: str) -> tuple:
    m = str(mode or "main")
    return (
        gr.update(visible=(m == "main")),
        gr.update(visible=(m == "recover")),
        gr.update(visible=(m == "reset")),
        "",
    )


def _lock_mode_updates():
    exists = vault_exists()
    return (
        gr.update(visible=not exists),  # vault_setup_group
        gr.update(visible=exists),      # vault_unlock_group
    )


def _locked_transition(msg: str = "", subpanel: str = "main") -> tuple:
    setup_upd, unlock_upd = _lock_mode_updates()
    m = str(subpanel or "main")
    return (
        "",                                         # 0  vault_token_state
        False,                                      # 1  reveal_pw_state
        gr.update(visible=True),                    # 2  vault_lock_view
        gr.update(visible=False),                   # 3  vault_main_view
        setup_upd,                                  # 4  vault_setup_group
        unlock_upd,                                 # 5  vault_unlock_group
        _render_lock_status_html(msg),              # 6  vault_lock_status_md
        gr.update(visible=False),                   # 7  vault_recovery_banner
        "",                                         # 8  vault_recovery_html
        "",                                         # 9  vault_stats_html
        "",                                         # 10 vault_dir_html
        gr.update(choices=[], value=None),          # 11 vault_account_dd
        gr.update(value=_toggle_btn_label(False)),  # 12 vault_reveal_btn
        "",                                         # 13 vault_sync_notice_md
        gr.update(visible=(m == "main")),           # 14 unlock_main_panel
        gr.update(visible=(m == "recover")),        # 15 unlock_recover_panel
        gr.update(visible=(m == "reset")),          # 16 unlock_reset_panel
    )


def _unlocked_transition(
    token: str,
    portal_label: str = "Semua",
    keyword: str = "",
    recovery_key: str | None = None,
    reveal: bool = False,
    selected_account=None,
) -> tuple:
    ok, err, data = list_directory_accounts(
        token,
        portal_filter=_portal_filter_key(portal_label),
        keyword=keyword,
        reveal_passwords=reveal,
    )
    if not ok:
        lock_msg = (
            "**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit. "
            "Silakan masukkan Master Password kembali."
            if err == "LOCKED"
            else f"**Gagal:** {err}"
        )
        return _locked_transition(lock_msg)

    show_banner = bool(recovery_key)
    banner_html = _render_recovery_banner_html(recovery_key) if show_banner else ""
    absorbed = int(data.get("absorbed_count", 0))
    sync_notice = (
        render_status_html("success", f"**Auto-Sync:** **{absorbed}** kredensial baru dari `/app`, `/bank`, atau `/work` otomatis diserap dan dienkripsi ke brankas.")
        if absorbed > 0
        else ""
    )
    choices = data.get("choices", [])
    is_filtered = (_portal_filter_key(portal_label) != "all") or bool(str(keyword or "").strip())
    return (
        token,                                                         # 0  vault_token_state
        bool(reveal),                                                  # 1  reveal_pw_state
        gr.update(visible=False),                                      # 2  vault_lock_view
        gr.update(visible=True),                                       # 3  vault_main_view
        gr.update(visible=False),                                      # 4  vault_setup_group
        gr.update(visible=True),                                       # 5  vault_unlock_group
        "",                                                            # 6  vault_lock_status_md
        gr.update(visible=show_banner),                                # 7  vault_recovery_banner
        banner_html,                                                   # 8  vault_recovery_html
        _render_stats_html(data),                                      # 9  vault_stats_html
        _render_directory_table_html(data.get("items", []), reveal, is_filtered=is_filtered),   # 10 vault_dir_html
        account_choices_update(choices, selected_account),                                    # 11 vault_account_dd
        gr.update(value=_toggle_btn_label(reveal)),                    # 12 vault_reveal_btn
        sync_notice,                                                   # 13 vault_sync_notice_md
        gr.update(visible=True),                                       # 14 unlock_main_panel
        gr.update(visible=False),                                      # 15 unlock_recover_panel
        gr.update(visible=False),                                      # 16 unlock_reset_panel
    )


# ═══════════════════════════════════════════════════════════════
# EVENT HANDLERS
# ═══════════════════════════════════════════════════════════════

def handle_boot(token: str, portal_label: str, keyword: str):
    if token and is_vault_unlocked(token):
        return _unlocked_transition(token, portal_label, keyword, reveal=False)
    return _locked_transition("")


def _paired_control_panel(request: gr.Request):
    raw_request = request.request if request is not None else None
    return getattr(raw_request.state, "control_vault_panel", None) if raw_request is not None else None


def _control_panel_link(request: gr.Request, token: str) -> str:
    panel = _paired_control_panel(request)
    return panel.bind(request.request, token) if panel is not None and token else ""


def _legacy_backup_token(token: str, request: gr.Request) -> str:
    return "" if _paired_control_panel(request) is not None else token


def handle_setup(master_pw: str, confirm_pw: str, portal_label: str, keyword: str, request: gr.Request):
    ok, msg, token, rec_key = initialize_vault(master_pw, confirm_pw)
    if not ok:
        gr.Warning(msg)
        return _locked_transition(f"**Gagal:** {msg}") + ("", "", "")
    gr.Info("Brankas berhasil diinisialisasi. Simpan Recovery Key Anda.")
    view = _unlocked_transition(token, portal_label, keyword, recovery_key=rec_key, reveal=False)
    return view + ("", "", _control_panel_link(request, view[0]))


def handle_unlock(master_pw: str, portal_label: str, keyword: str, request: gr.Request):
    ok, msg, token = unlock_vault(master_pw)
    if not ok:
        gr.Warning(msg)
        return _locked_transition(f"**Gagal:** {msg}") + ("", "")
    gr.Info("Brankas berhasil dibuka.")
    view = _unlocked_transition(token, portal_label, keyword, reveal=False)
    return view + ("", _control_panel_link(request, view[0]))


def handle_recover(
    rec_key: str, new_pw: str, confirm_pw: str, rotate: bool, portal_label: str, keyword: str, request: gr.Request,
):
    ok, msg, token, new_rec_key = recover_vault_with_key(
        rec_key, new_pw, confirm_pw, rotate_recovery_key=bool(rotate)
    )
    if not ok:
        gr.Warning(msg)
        return _locked_transition(f"**Gagal:** {msg}", subpanel="recover") + ("", "", "", "")
    gr.Info("Brankas berhasil dipulihkan.")
    view = _unlocked_transition(token, portal_label, keyword, recovery_key=new_rec_key, reveal=False)
    return view + ("", "", "", _control_panel_link(request, view[0]))


def handle_emergency_reset(confirm_phrase: str):
    ok, msg = emergency_reset_vault(confirm_phrase)
    if ok:
        gr.Info("Brankas telah direset darurat.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return _locked_transition(f"{prefix} {msg}", subpanel=("main" if ok else "reset")) + ("",)


def handle_lock(token: str):
    if _control_authority is None:
        lock_vault(token)
    else:
        _control_authority.lock_vault(token)
    gr.Info("Brankas dikunci dan kunci di RAM telah dihapus.")
    return _locked_transition("Brankas telah dikunci dan kunci di RAM telah dihapus.")


def handle_refresh_dir(token: str, portal_label: str, keyword: str, selected_account=None):
    return _unlocked_transition(token, portal_label, keyword, reveal=False, selected_account=selected_account)


def handle_manual_sync_dir(token: str, portal_label: str, keyword: str, selected_account=None):
    res = list(handle_refresh_dir(token, portal_label, keyword, selected_account))
    if res[0] and not res[13]:
        res[13] = render_status_html("info", "Sinkronisasi selesai — tidak ada akun baru di inbox.")
        gr.Info("Sinkronisasi selesai — tidak ada akun baru di inbox.")
    elif res[0] and res[13]:
        gr.Info("Sinkronisasi selesai — kredensial baru berhasil diserap.")
    return tuple(res)


def handle_toggle_reveal(token: str, currently_revealed: bool, portal_label: str, keyword: str, selected_account=None):
    next_reveal = not bool(currently_revealed)
    ok, err, data = list_directory_accounts(
        token,
        portal_filter=_portal_filter_key(portal_label),
        keyword=keyword,
        reveal_passwords=next_reveal,
    )
    if not ok:
        lock_msg = (
            "**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit."
            if err == "LOCKED"
            else f"**Gagal:** {err}"
        )
        return _locked_transition(lock_msg)
    if next_reveal:
        record_vault_audit_event(token, "REVEAL_ALL", "vault", f"Direktori ({portal_label})", True)
    absorbed = int(data.get("absorbed_count", 0))
    sync_notice = (
        render_status_html("success", f"**Auto-Sync:** **{absorbed}** kredensial baru otomatis diserap ke brankas.")
        if absorbed > 0
        else ""
    )
    is_filtered = (_portal_filter_key(portal_label) != "all") or bool(str(keyword or "").strip())
    return (
        token,
        next_reveal,
        gr.update(visible=False),
        gr.update(visible=True),
        gr.update(),
        gr.update(),
        "",
        gr.update(),
        gr.update(),
        _render_stats_html(data),
        _render_directory_table_html(data.get("items", []), next_reveal, is_filtered=is_filtered),
        account_choices_update(data.get("choices", []), selected_account),
        gr.update(value=_toggle_btn_label(next_reveal)),
        sync_notice,
        gr.update(),
        gr.update(),
        gr.update(),
    )


def handle_select_account(token: str, account_key: str):
    if not account_key:
        return "", "", ""
    ok, err, ent = get_vault_entry(token, account_key, require_known_account=True)
    if not ok:
        msg = "Brankas terkunci otomatis — silakan buka kembali." if err == "LOCKED" else f"**Gagal:** {err}"
        return "", "", format_status_html(msg, "danger")
    status = (
        render_status_html("info", f"Entri terakhir diperbarui: `{ent['updated_at']}`")
        if ent.get("recorded")
        else render_status_html("warn", "Akun ini belum memiliki catatan password di brankas.")
    )
    return ent.get("password", ""), ent.get("note", ""), status


def handle_save_note(token: str, account_key: str, password: str, note: str, portal_label: str, keyword: str):
    ok, msg = save_credential_note(token, account_key, password, note, require_known_account=True)
    if not ok:
        if msg == "LOCKED":
            gr.Warning("Brankas terkunci otomatis.")
            return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("",)
        gr.Warning(msg)
        return (gr.update(),) * VIEW_OUTPUT_COUNT + (format_status_html(f"**Gagal:** {msg}"),)
    gr.Info("Catatan kredensial disimpan ke brankas.")
    return _unlocked_transition(token, portal_label, keyword, reveal=False, selected_account=account_key) + (format_status_html(f"**Berhasil:** {msg}"),)


def handle_delete_note(token: str, account_key: str, portal_label: str, keyword: str):
    ok, msg = delete_credential_note(token, account_key)
    if not ok:
        if msg == "LOCKED":
            gr.Warning("Brankas terkunci otomatis.")
            return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("", "", "")
        gr.Warning(msg)
        return (gr.update(),) * VIEW_OUTPUT_COUNT + (format_status_html(f"**Gagal:** {msg}"), gr.update(), gr.update())
    gr.Info("Catatan kredensial dihapus dari brankas.")
    return _unlocked_transition(token, portal_label, keyword, reveal=False, selected_account=account_key) + (format_status_html(f"**Berhasil:** {msg}"), "", "")


def handle_reset_account_pw(
    token: str,
    account_key: str,
    new_pw: str,
    confirm_pw: str,
    update_note_flag: bool,
    note_text: str,
    portal_label: str,
    keyword: str,
):
    note_arg = note_text if update_note_flag else None
    ok, msg = reset_account_password_and_save(token, account_key, new_pw, confirm_pw, note=note_arg)
    if not ok:
        if msg == "LOCKED":
            gr.Warning("Brankas terkunci otomatis.")
            return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("", "", "")
        gr.Warning(msg)
        return (gr.update(),) * VIEW_OUTPUT_COUNT + (format_status_html(f"**Gagal:** {msg}"), gr.update(), gr.update())
    gr.Info("Password akun berhasil direset & disimpan ke brankas.")
    return _unlocked_transition(token, portal_label, keyword, reveal=False, selected_account=account_key) + (format_status_html(f"**Berhasil:** {msg}"), "", "")


def handle_change_master_pw(token: str, current_pw: str, new_pw: str, confirm_pw: str):
    ok, msg = change_master_password(token, current_pw, new_pw, confirm_pw)
    if not ok:
        if msg == "LOCKED":
            gr.Warning("Brankas terkunci otomatis.")
            return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("", "", "", "")
        gr.Warning(msg)
        return (gr.update(),) * VIEW_OUTPUT_COUNT + (format_status_html(f"**Gagal:** {msg}"), "", "", "")
    gr.Info("Master Password berhasil diubah.")
    return (gr.update(),) * VIEW_OUTPUT_COUNT + (format_status_html(f"**Berhasil:** {msg}"), "", "", "")


def handle_regen_recovery_key(token: str, current_pw: str):
    ok, msg, new_key = regenerate_recovery_key(token, current_pw)
    if not ok:
        if msg == "LOCKED":
            gr.Warning("Brankas terkunci otomatis.")
            return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("", "")
        gr.Warning(msg)
        return (gr.update(),) * VIEW_OUTPUT_COUNT + (format_status_html(f"**Gagal:** {msg}"), "")
    res = list((gr.update(),) * VIEW_OUTPUT_COUNT)
    res[7] = gr.update(visible=True)
    res[8] = _render_recovery_banner_html(new_key)
    gr.Info("Recovery Key baru berhasil dibuat.")
    return tuple(res) + (format_status_html(f"**Berhasil:** {msg}"), "")


# ═══════════════════════════════════════════════════════════════
# ACTIVE SESSIONS MONITOR (TAB 4)
# ═══════════════════════════════════════════════════════════════

def _fmt_sess_time(iso_str: str) -> str:
    s = str(iso_str or "").strip()
    if not s:
        return "-"
    try:
        return datetime.fromisoformat(s).strftime("%d/%m/%Y %H:%M:%S")
    except Exception:
        return s


def _render_sessions_stats_html(data: dict) -> str:
    return f"""
    <div class="cv-sess-stats-grid">
        <div class="cv-stat-card cv-sess-app">
            <div class="cv-stat-label">Sesi Aktif /app</div>
            <div class="cv-stat-value">{int(data.get('app_count', 0))}</div>
            <div class="cv-stat-sub">AI Studio</div>
        </div>
        <div class="cv-stat-card cv-sess-bank">
            <div class="cv-stat-label">Sesi Aktif /bank</div>
            <div class="cv-stat-value">{int(data.get('bank_count', 0))}</div>
            <div class="cv-stat-sub">Celeste Bank</div>
        </div>
        <div class="cv-stat-card cv-sess-work">
            <div class="cv-stat-label">Sesi Aktif /work</div>
            <div class="cv-stat-value">{int(data.get('work_count', 0))}</div>
            <div class="cv-stat-sub">Work Hub</div>
        </div>
        <div class="cv-stat-card cv-sess-total">
            <div class="cv-stat-label">Total Sesi Aktif</div>
            <div class="cv-stat-value">{int(data.get('total_count', 0))}</div>
            <div class="cv-stat-sub">Termasuk {int(data.get('vault_count', 0))} sesi /vault</div>
        </div>
    </div>
    """


def _render_sessions_table_html(items: list) -> str:
    if not items:
        return '<div class="cv-empty-card">Tidak ada sesi aktif pada filter modul ini.</div>'

    rows = []
    for it in items:
        portal = str(it.get("portal", ""))
        p_cls = (
            "cv-badge-app" if portal == "app"
            else ("cv-badge-bank" if portal == "bank"
                  else ("cv-badge-work" if portal == "work" else "cv-badge-vault"))
        )
        p_lbl = html.escape(str(it.get("portal_label", portal)))
        uname = html.escape(str(it.get("username", "-")))
        role_lbl = html.escape(str(it.get("role_label", "")))
        role_cls = "cv-badge-admin" if "ADMIN" in role_lbl else "cv-badge-neutral"
        device = html.escape(str(it.get("device_label", "-")))
        created = html.escape(_fmt_sess_time(it.get("created_at", "")))
        last_act = html.escape(_fmt_sess_time(it.get("last_activity", "")))
        if it.get("is_current"):
            status_html = '<span class="cv-status-pill cv-status-current"><span class="cv-status-dot"></span>Sesi Saat Ini</span>'
            action_html = '<span class="cv-muted-tag">Aktif di tab ini</span>'
        else:
            sid = html.escape(str(it.get("session_id", "")))
            status_html = '<span class="cv-status-pill cv-status-live"><span class="cv-status-dot"></span>Aktif</span>'
            action_html = f'<button type="button" class="cv-revoke-btn" data-cv-revoke-sess="{sid}">Logout Paksa</button>'

        rows.append(
            f"<tr>"
            f'<td><span class="cv-badge {p_cls}">{p_lbl}</span></td>'
            f'<td><div class="cv-user-cell"><span class="cv-mono"><strong>{uname}</strong></span>'
            f'<span class="cv-badge {role_cls}">{role_lbl}</span></div></td>'
            f"<td>{device}</td>"
            f'<td class="cv-mono">{created}</td>'
            f'<td class="cv-mono">{last_act}</td>'
            f"<td>{status_html}</td>"
            f"<td>{action_html}</td>"
            f"</tr>"
        )

    return (
        '<div class="cv-table-wrap">'
        '<table class="cv-table">'
        "<thead><tr>"
        "<th>Modul</th><th>Akun &amp; Role</th><th>Perangkat / Browser</th>"
        "<th>Waktu Login</th><th>Aktivitas Terakhir</th><th>Status</th><th>Aksi</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
    )


def handle_sessions_load(token: str, portal_label: str, status_msg: str = ""):
    ok, err, data = list_active_sessions(token, portal_filter=_portal_filter_key(portal_label))
    if not ok:
        lock_msg = (
            "**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit."
            if err == "LOCKED"
            else f"**Gagal:** {err}"
        )
        return _locked_transition(lock_msg) + ("", "", gr.update(visible=False), "", "")
    return (gr.update(),) * VIEW_OUTPUT_COUNT + (
        _render_sessions_stats_html(data),
        _render_sessions_table_html(data.get("items", [])),
        gr.update(visible=False),
        "",
        _render_lock_status_html(status_msg),
    )


def handle_sessions_ask_revoke_others(token: str, portal_label: str):
    pf = _portal_filter_key(portal_label)
    ok, err, data = list_active_sessions(token, portal_filter=pf)
    if not ok:
        lock_msg = "**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit." if err == "LOCKED" else f"**Gagal:** {err}"
        return _locked_transition(lock_msg) + ("", "", gr.update(visible=False), "", "")
    cnt = int(data.get("other_in_filter_count", 0))
    if cnt <= 0:
        return (gr.update(),) * VIEW_OUTPUT_COUNT + (
            _render_sessions_stats_html(data),
            _render_sessions_table_html(data.get("items", [])),
            gr.update(visible=False),
            "",
            _render_lock_status_html("Tidak ada sesi lain yang aktif pada filter modul ini."),
        )
    scope = "seluruh modul" if pf == "all" else f"`/{pf}`"
    confirm_text = (
        f"**Konfirmasi:** Yakin ingin memutus **{cnt}** sesi lain yang aktif pada {scope}? "
        "Sesi **Celeste Vault** Anda saat ini tetap terbuka."
    )
    return (gr.update(),) * VIEW_OUTPUT_COUNT + (
        _render_sessions_stats_html(data),
        _render_sessions_table_html(data.get("items", [])),
        gr.update(visible=True),
        confirm_text,
        "",
    )


def handle_sessions_confirm_revoke_others(token: str, portal_label: str):
    ok, msg, _ = revoke_other_sessions(token, portal_filter=_portal_filter_key(portal_label))
    if not ok and msg == "LOCKED":
        gr.Warning("Brankas terkunci otomatis.")
        return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("", "", gr.update(visible=False), "", "")
    if ok:
        gr.Info("Sesi lain berhasil diputus.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return handle_sessions_load(token, portal_label, f"{prefix} {msg}")


def handle_sessions_cancel_revoke_others():
    return gr.update(visible=False), "", ""


def handle_sessions_revoke_one(token: str, session_id: str, portal_label: str):
    if not str(session_id or "").strip():
        return (gr.update(),) * (VIEW_OUTPUT_COUNT + 5) + ("",)
    ok, msg = revoke_active_session(token, session_id)
    if not ok and msg == "LOCKED":
        gr.Warning("Brankas terkunci otomatis.")
        return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("", "", gr.update(visible=False), "", "", "")
    if ok:
        gr.Info("Sesi berhasil diputus.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return handle_sessions_load(token, portal_label, f"{prefix} {msg}") + ("",)


# ═══════════════════════════════════════════════════════════════
# AUDIT LOG AKSES SENSITIF (TAB 5 — APPEND-ONLY)
# ═══════════════════════════════════════════════════════════════

def _audit_module_key(label: str) -> str:
    txt = str(label or "").lower()
    if "/vault" in txt:
        return "vault"
    if "/app" in txt:
        return "app"
    if "/bank" in txt:
        return "bank"
    if "/work" in txt:
        return "work"
    return "all"


def _audit_category_key(label: str) -> str:
    txt = str(label or "").lower()
    if "akses brankas" in txt:
        return "vault_access"
    if "reveal" in txt or "copy" in txt:
        return "reveal_copy"
    if "ubah" in txt or "reset" in txt:
        return "password_change"
    if "force logout" in txt:
        return "force_logout"
    if "hapus permanen" in txt:
        return "account_deletion"
    return "all"


AUDIT_PAGE_SIZE = 25


def _render_audit_table_html(data: dict) -> str:
    total = int(data.get("total_count", 0))
    shown = int(data.get("filtered_count", 0))
    items = data.get("items", [])
    page = data["page"]
    page_count = data["page_count"]
    archive_note = " &middot; Arsip lama tersimpan" if data.get("has_archives") else ""

    header_html = (
        '<div class="cv-audit-head">'
        '<span class="cv-append-pill">Append-Only &bull; Read-Only</span>'
        f'<span class="cv-stat-sub" role="status">Halaman {page} dari {page_count}</span>'
        f'<span class="cv-stat-sub">Menampilkan <strong>{len(items)}</strong> dari <strong>{shown}</strong> log terfilter (total aktif: <strong>{total}</strong>){archive_note}</span>'
        '</div>'
    )
    if not items:
        if total == 0:
            return header_html + render_empty_state_html(
                "Belum ada aktivitas audit di log aktif",
                "Aktivitas sensitif seperti membuka brankas, reveal/copy password, force logout, atau hapus akun akan muncul di sini.",
            )
        return header_html + render_empty_state_html(
            "Tidak ada entri audit yang cocok dengan filter",
            "Ubah filter modul asal atau jenis aktivitas untuk melihat catatan audit lainnya.",
        )

    mod_map = {
        "vault": ("/vault", "cv-badge-vault"),
        "app": ("/app", "cv-badge-app"),
        "bank": ("/bank", "cv-badge-bank"),
        "work": ("/work", "cv-badge-work"),
        "all": ("Semua Modul", "cv-badge-neutral"),
    }
    rows = []
    for e in items:
        ts = html.escape(_fmt_sess_time(e.get("time", "")))
        act_lbl = html.escape(str(e.get("action_label") or e.get("action") or "-"))
        mod_raw = str(e.get("module") or "vault").lower()
        mod_lbl, mod_cls = mod_map.get(mod_raw, (f"/{mod_raw}", "cv-badge-neutral"))
        target = html.escape(str(e.get("target") or "-"))
        status_raw = str(e.get("status") or "Berhasil")
        if status_raw == "Gagal":
            st_html = '<span class="cv-status-pill cv-status-fail"><span class="cv-status-dot"></span>Gagal</span>'
        else:
            st_html = '<span class="cv-status-pill cv-status-live"><span class="cv-status-dot"></span>Berhasil</span>'
        rows.append(
            f"<tr>"
            f'<td class="cv-mono">{ts}</td>'
            f"<td><strong>{act_lbl}</strong></td>"
            f'<td><span class="cv-badge {mod_cls}">{html.escape(mod_lbl)}</span></td>'
            f'<td class="cv-mono">{target}</td>'
            f"<td>{st_html}</td>"
            f"</tr>"
        )

    return (
        header_html
        + '<div class="cv-table-wrap"><table class="cv-table">'
        + "<thead><tr><th>Waktu</th><th>Aktivitas</th><th>Modul Asal</th><th>Akun / Target</th><th>Status</th></tr></thead>"
        + f"<tbody>{''.join(rows)}</tbody>"
        + "</table></div>"
    )


def handle_audit_load(token: str, mod_label: str, cat_label: str, page: int = 1, *, page_step: int = 0):
    ok, err, data = list_vault_audit_logs(
        token,
        module_filter=_audit_module_key(mod_label),
        category_filter=_audit_category_key(cat_label),
        limit=AUDIT_PAGE_SIZE,
        page=page + page_step,
    )
    if not ok:
        lock_msg = "**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit." if err == "LOCKED" else f"**Gagal:** {err}"
        return _locked_transition(lock_msg) + ("", 1, gr.update(interactive=False), gr.update(interactive=False))
    current_page = data["page"]
    return (gr.update(),) * VIEW_OUTPUT_COUNT + (
        _render_audit_table_html(data),
        current_page,
        gr.update(interactive=current_page > 1),
        gr.update(interactive=current_page < data["page_count"]),
    )


def handle_pw_action_request(token: str, req_json: str):
    """Ambil password on-demand dari backend dengan audit log wajib (`REVEAL_PASSWORD`/`COPY_PASSWORD`)."""
    raw = str(req_json or "").strip()
    if not raw:
        return (gr.update(),) * VIEW_OUTPUT_COUNT + ("", "")
    try:
        obj = json.loads(raw)
    except Exception:
        return (gr.update(),) * VIEW_OUTPUT_COUNT + ("", "")
    if not isinstance(obj, dict):
        return (gr.update(),) * VIEW_OUTPUT_COUNT + ("", "")

    req_id = str(obj.get("req_id") or "")
    action = str(obj.get("action") or "").strip().lower()
    account_key = str(obj.get("account_key") or "").strip()
    audit_action = "REVEAL_PASSWORD" if action == "reveal" else ("COPY_PASSWORD" if action == "copy" else "")
    if not req_id or not audit_action or not account_key:
        return (gr.update(),) * VIEW_OUTPUT_COUNT + (
            "",
            json.dumps({"req_id": req_id, "ok": False, "action": action, "password": "", "error": "Permintaan tidak valid."}),
        )

    ok, err, pw = fetch_credential_password_for_action(token, account_key, audit_action)
    if err == "LOCKED":
        return _locked_transition(
            "**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit."
        ) + (
            "",
            json.dumps({"req_id": req_id, "ok": False, "locked": True, "action": action, "password": "", "error": err}),
        )
    return (gr.update(),) * VIEW_OUTPUT_COUNT + (
        "",
        json.dumps({"req_id": req_id, "ok": ok, "action": action, "password": pw if ok else "", "error": err}),
    )


def handle_audit_client_event(token: str, payload_json: str):
    raw = str(payload_json or "").strip()
    if not raw or not token:
        return ""
    try:
        import json as _json
        obj = _json.loads(raw)
        if isinstance(obj, dict):
            record_vault_audit_event(
                token,
                str(obj.get("action") or ""),
                str(obj.get("module") or "vault"),
                str(obj.get("target") or "-"),
                True,
            )
    except Exception:
        pass
    return ""


# ═══════════════════════════════════════════════════════════════
# HAPUS PERMANEN AKUN — MODAL PERINGATAN DINAMIS
# ═══════════════════════════════════════════════════════════════

def _fmt_rp_vault(amount: int) -> str:
    val = int(round(amount or 0))
    prefix = "-Rp " if val < 0 else "Rp "
    return f"{prefix}{abs(val):,}".replace(",", ".")


def _render_delete_preview_html(preview: dict) -> str:
    uname = html.escape(str(preview.get("username") or "-"))
    can_delete = bool(preview.get("can_delete"))
    affected = list(preview.get("affected_modules") or [])
    bank = preview.get("bank") or {}
    work = preview.get("work") or {}
    app_info = preview.get("app") or {}
    sess = preview.get("sessions") or {}
    vault_info = preview.get("vault") or {}

    mod_badges = []
    badge_cls_map = {
        "bank": ("/bank", "cv-badge-bank"),
        "work": ("/work", "cv-badge-work"),
        "app": ("/app", "cv-badge-app"),
        "vault": ("/vault", "cv-badge-vault"),
    }
    for m in affected:
        lbl, cls = badge_cls_map.get(str(m).lower(), (f"/{m}", "cv-badge-neutral"))
        mod_badges.append(f'<span class="cv-badge {cls}">{html.escape(lbl)}</span>')
    badges_html = f'<div class="cv-del-badges">{"".join(mod_badges)}</div>' if mod_badges else ""

    blocks = []
    if not can_delete:
        reasons_li = "".join(f"<li>{html.escape(str(r))}</li>" for r in (preview.get("blocking_reasons") or []))
        blocks.append(
            '<div class="cv-del-alert cv-del-alert-danger">'
            "<strong>Penghapusan Diblokir</strong>"
            f"<ul>{reasons_li}</ul>"
            "</div>"
        )

    if bank.get("exists"):
        assets = bank.get("assets") or {}
        total_rp = int(assets.get("total_transfer_rp", 0) or 0)
        idr_rp = int(assets.get("idr_balance_rp", 0) or 0)
        fx_rp = int(assets.get("fx_value_idr", 0) or 0)
        inv_rp = int(assets.get("investment_value_idr", 0) or 0)
        parts = []
        if idr_rp > 0:
            parts.append(f"IDR {_fmt_rp_vault(idr_rp)}")
        if fx_rp > 0:
            parts.append(f"FX {_fmt_rp_vault(fx_rp)}")
        if inv_rp > 0:
            parts.append(f"Investasi {_fmt_rp_vault(inv_rp)}")
        breakdown = f" ({' + '.join(parts)})" if parts else ""
        card_line = (
            f"<li>Kartu debit virtual <code>•••• {html.escape(str(bank.get('card_last4') or '----'))}</code> "
            f"({html.escape(str(bank.get('card_type') or 'STANDARD'))}) akan <strong>dinonaktifkan/diblokir permanen</strong>.</li>"
            if bank.get("has_card")
            else "<li>Tidak ada kartu debit virtual aktif terkait.</li>"
        )
        intent_line = (
            f"<li>{int(bank.get('pending_intents_count', 0))} transaksi pembayaran <em>pending</em> akan dibatalkan otomatis.</li>"
            if int(bank.get("pending_intents_count", 0) or 0) > 0
            else ""
        )
        admin_bank = html.escape(str(bank.get("transfer_target_admin") or "bank_admin"))
        blocks.append(
            '<div class="cv-del-alert cv-del-alert-danger">'
            "<strong>Dampak Celeste Bank (/bank)</strong>"
            "<ul>"
            f"<li>No. Rekening: <code>{html.escape(str(bank.get('account_number') or '-'))}</code></li>"
            f"{card_line}"
            f"<li><strong>Seluruh sisa saldo akan ditransfer ke Admin /bank</strong> (<code>{admin_bank}</code>): "
            f"<strong>{html.escape(_fmt_rp_vault(total_rp))}</strong>{html.escape(breakdown)}.</li>"
            f"{intent_line}"
            "</ul></div>"
        )

    if work.get("exists"):
        admin_work = html.escape(str(work.get("transfer_target_admin") or "work_admin"))
        blocks.append(
            '<div class="cv-del-alert cv-del-alert-warn">'
            "<strong>Dampak Work Hub (/work)</strong>"
            "<ul>"
            "<li>Akun/profil pekerja akan <strong>dihapus permanen</strong>.</li>"
            f"<li><strong>Seluruh hasil kerja akan dialihkan ke Admin /work</strong> (<code>{admin_work}</code>): "
            f"{int(work.get('tasks_completed', 0))} tugas, {int(work.get('xp', 0))} XP, "
            f"{int(work.get('slot_spins', 0))} spin slot, {int(work.get('badges_count', 0))} badge, "
            f"{int(work.get('recent_activity_count', 0))} aktivitas.</li>"
            "</ul></div>"
        )

    if app_info.get("exists"):
        app_only = (not bank.get("exists")) and (not work.get("exists"))
        title_txt = "Info AI Studio (/app) — Tanpa Pengalihan Aset" if app_only else "Dampak AI Studio (/app)"
        lead_line = (
            "<li><strong>Tidak ada pengalihan aset/dana</strong>; akun ini hanya terkait <code>/app</code> dan akan dihapus bersih.</li>"
            if app_only
            else "<li>Data akun <code>/app</code> dihapus bersih tanpa pengalihan aset/dana.</li>"
        )
        blocks.append(
            '<div class="cv-del-alert cv-del-alert-info">'
            f"<strong>{title_txt}</strong>"
            "<ul>"
            f"{lead_line}"
            f"<li>Tier: <strong>{html.escape(str(app_info.get('tier') or 'free').upper())}</strong> &bull; "
            f"Kredit: <strong>{int(app_info.get('total_credits', 0))}</strong> &bull; "
            f"Checkout pending dihapus: <strong>{int(app_info.get('pending_checkouts_count', 0))}</strong>.</li>"
            f"<li>Folder output ({int(app_info.get('output_files_count', 0))} file) akan dihapus; "
            f"<strong>{int(app_info.get('historical_invoices_preserved_count', 0))} invoice historis</strong> tetap dipertahankan.</li>"
            "</ul></div>"
        )

    sess_total = int(sess.get("total", 0) or 0)
    vault_total = int(vault_info.get("total_keys", 0) or 0)
    blocks.append(
        '<div class="cv-del-alert cv-del-alert-info">'
        "<strong>Sesi Aktif &amp; Kredensial /vault</strong>"
        "<ul>"
        f"<li>Putus paksa <strong>{sess_total}</strong> sesi aktif "
        f"(/app: {int(sess.get('app', 0))}, /bank: {int(sess.get('bank', 0))}, /work: {int(sess.get('work', 0))}).</li>"
        f"<li>Hapus <strong>{vault_total}</strong> catatan kredensial terkait dari brankas terenkripsi.</li>"
        "</ul></div>"
    )

    return (
        '<div class="cv-modal-head">'
        f'<h3 class="cv-modal-title">Hapus Permanen Akun: <code>{uname}</code></h3>'
        '<p class="cv-modal-sub">Tindakan ini berjalan secara <strong>atomik (all-or-nothing)</strong> dan tidak dapat dibatalkan.</p>'
        "</div>"
        f"{badges_html}"
        f"{''.join(blocks)}"
    )


def _closed_del_modal_tail(dir_status: str = "") -> tuple:
    return (
        "",                                          # del_target_state
        False,                                       # del_can_delete_state
        gr.update(visible=False),                    # del_modal_overlay
        "",                                          # del_modal_preview_html
        gr.update(value="", interactive=False),      # del_confirm_input
        gr.update(value=False, interactive=False),   # del_ack_checkbox
        gr.update(value="", interactive=False),      # del_reason_input
        gr.update(interactive=False),                # del_execute_btn
        "",                                          # del_modal_error_html
        "",                                          # del_target_bridge_box
        dir_status,                                  # dir_status_html
    )


def _cleanup_if_locked(tok: str) -> tuple:
    """Bersihkan input sensitif, status, tabel Tab 4/5 & tutup modal jika brankas terkunci."""
    if tok and is_vault_unlocked(tok):
        return (gr.update(),) * 29
    return (
        "",                                         # edit_pw_input
        "",                                         # edit_note_input
        "",                                         # rst_new_pw
        "",                                         # rst_confirm_pw
        "",                                         # vault_entry_status_md
        "",                                         # rst_status_md
        "",                                         # chg_status_md
        "",                                         # regen_status_md
        "",                                         # dir_status_html
        "",                                         # sess_stats_html
        "",                                         # sess_table_html
        "",                                         # sess_status_html
        "",                                         # audit_table_html
        1,                                          # audit_page_state
        gr.update(interactive=False),               # audit_prev_btn
        gr.update(interactive=False),               # audit_next_btn
        "",                                         # del_target_state
        False,                                      # del_can_delete_state
        gr.update(visible=False),                   # del_modal_overlay
        "",                                         # del_modal_preview_html
        gr.update(value="", interactive=False),     # del_confirm_input
        gr.update(value=False, interactive=False),  # del_ack_checkbox
        gr.update(value="", interactive=False),     # del_reason_input
        gr.update(interactive=False, value="Hapus Permanen Sekarang"),  # del_execute_btn
        "",                                         # del_modal_error_html
        False,                                      # edit_delete_confirm_cb
        gr.update(interactive=False),               # edit_delete_btn
        "",                                         # pw_req_bridge_box
        "",                                         # pw_res_bridge_box
    )


def handle_open_delete_modal(token: str, target_user: str):
    raw_user = str(target_user or "").strip().lower()
    if not raw_user:
        return (gr.update(),) * VIEW_OUTPUT_COUNT + (gr.update(),) * 11
    try:
        ok, err, preview = preview_permanent_account_deletion(token, raw_user)
    except Exception:
        _logger.exception("Gagal menyiapkan pratinjau penghapusan akun dari antarmuka vault")
        ok, err, preview = False, "Pratinjau penghapusan akun gagal dimuat.", {}
    if err == "LOCKED":
        gr.Warning("Brankas terkunci otomatis.")
        return _locked_transition(
            "**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit."
        ) + _closed_del_modal_tail("")
    if not ok:
        gr.Warning(err)
        return (gr.update(),) * VIEW_OUTPUT_COUNT + _closed_del_modal_tail(
            _render_lock_status_html(f"**Gagal:** {err}")
        )
    can_del = bool(preview.get("can_delete"))
    uname = str(preview.get("username") or raw_user).strip().lower()
    return (gr.update(),) * VIEW_OUTPUT_COUNT + (
        uname,
        can_del,
        gr.update(visible=True),
        _render_delete_preview_html(preview),
        gr.update(value="", interactive=can_del, placeholder=f"Ketik {uname} untuk konfirmasi"),
        gr.update(value=False, interactive=can_del),
        gr.update(value="", interactive=can_del),
        gr.update(interactive=False),
        "",
        "",
        "",
    )


def handle_delete_confirm_guard(target_user: str, can_delete: bool, confirm_text: str, ack_checked: bool):
    tgt = str(target_user or "").strip().lower()
    typed = str(confirm_text or "").strip().lower()
    ready = bool(can_delete) and bool(tgt) and (typed == tgt) and bool(ack_checked)
    return gr.update(interactive=ready)


def handle_close_delete_modal():
    return _closed_del_modal_tail("")[:-2]


def handle_execute_delete_modal(
    token: str,
    target_user: str,
    can_delete: bool,
    confirm_text: str,
    ack_checked: bool,
    reason_text: str,
    portal_label: str,
    keyword: str,
):
    if not can_delete:
        return (gr.update(),) * VIEW_OUTPUT_COUNT + (
            gr.update(), gr.update(), gr.update(visible=True), gr.update(),
            gr.update(), gr.update(), gr.update(), gr.update(interactive=False),
            _render_lock_status_html("**Gagal:** Akun ini tidak dapat dihapus karena diblokir aturan keamanan."),
            "", gr.update(),
        )
    if not ack_checked:
        return (gr.update(),) * VIEW_OUTPUT_COUNT + (
            gr.update(), gr.update(), gr.update(visible=True), gr.update(),
            gr.update(), gr.update(), gr.update(), gr.update(interactive=False),
            _render_lock_status_html("**Gagal:** Centang kotak persetujuan penghapusan permanen terlebih dahulu."),
            "", gr.update(),
        )
    try:
        ok, msg, _res = execute_permanent_account_deletion(token, target_user, confirm_text, reason_text)
    except Exception:
        _logger.exception("Gagal menjalankan penghapusan akun dari antarmuka vault")
        ok, msg = False, ACCOUNT_DELETION_ERROR
    if msg == "LOCKED":
        gr.Warning("Brankas terkunci otomatis.")
        return _locked_transition(
            "**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit."
        ) + _closed_del_modal_tail("")
    if not ok:
        gr.Warning(msg)
        return (gr.update(),) * VIEW_OUTPUT_COUNT + (
            gr.update(), gr.update(), gr.update(visible=True), gr.update(),
            gr.update(), gr.update(), gr.update(), gr.update(),
            _render_lock_status_html(f"**Gagal:** {msg}"),
            "", gr.update(),
        )
    gr.Info(f"Akun {target_user} berhasil dihapus permanen.")
    return _unlocked_transition(token, portal_label, keyword, reveal=False) + _closed_del_modal_tail(
        _render_lock_status_html(f"**Berhasil:** {msg}")
    )


# ═══════════════════════════════════════════════════════════════
# ANTARMUKA GRADIO LOKAL
# ═══════════════════════════════════════════════════════════════

_launch_has_style = "theme" in inspect.signature(gr.Blocks.launch).parameters
_blocks_kwargs = {"title": "Celeste Personal Credential Vault (Localhost Only)"}
if not _launch_has_style:
    _blocks_kwargs["theme"] = APP_THEME
    _blocks_kwargs["css"] = VAULT_CSS
    _blocks_kwargs["js"] = VAULT_JS
    _blocks_kwargs["head"] = DARK_MODE_HEAD

with gr.Blocks(**_blocks_kwargs) as vault_demo:
    # RAM-only state (TIDAK disimpan di BrowserState/localStorage)
    vault_token_state = gr.State("")
    reveal_pw_state = gr.State(False)
    audit_page_state = gr.State(1)
    del_target_state = gr.State("")
    del_can_delete_state = gr.State(False)

    with gr.Column(elem_classes=["cv-shell"]):
        gr.HTML("""
            <div class="ci-topbar">
                <div class="ci-brand-group">
                    <div class="ci-brand-row">
                        <span class="ci-brand-name">CELESTE VAULT</span>
                        <span class="ci-brand-tag">Localhost Only</span>
                    </div>
                    <p class="ci-brand-sub">Brankas pengingat kredensial pribadi (Zero-Knowledge) di luar otoritas AI Studio (/app), Celeste Bank (/bank), dan Work Hub (/work).</p>
                </div>
                <div class="ci-nav-actions">
                    <button type="button" class="ci-theme-btn" data-ci-theme-toggle aria-label="Beralih ke mode terang">
                        <span class="ci-theme-icon"></span>
                        <span class="ci-theme-label">Mode Terang</span>
                    </button>
                </div>
            </div>
        """)

        # ═══════════════════════════════════════════════════════
        #  TAMPILAN TERKUNCI (SETUP / UNLOCK / RECOVERY / RESET)
        # ═══════════════════════════════════════════════════════
        with gr.Column(visible=True, elem_classes=["cv-lock-card"]) as vault_lock_view:
            with gr.Column(visible=False, elem_classes=["cv-lock-panel"]) as vault_setup_group:
                gr.HTML("""
                    <div class="cv-lock-head">
                        <div class="cv-lock-title-row">
                            <span class="cv-lock-icon" aria-hidden="true">
                                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
                            </span>
                            <h2 class="cv-lock-title">Inisialisasi Brankas Pribadi</h2>
                        </div>
                        <p class="cv-lock-sub">Buat Master Password baru (minimal 8 karakter). Sistem juga akan membuat 1 kode <strong>Recovery Key</strong> untuk pemulihan darurat.</p>
                    </div>
                """)
                setup_master_pw = gr.Textbox(label="Master Password (min. 8 karakter)", type="password", placeholder="Gunakan password kuat yang mudah Anda ingat")
                setup_confirm_pw = gr.Textbox(label="Konfirmasi Master Password", type="password", placeholder="Ulangi Master Password")
                setup_init_btn = gr.Button("Buat Brankas Terenkripsi", variant="primary")

            with gr.Column(visible=True, elem_classes=["cv-lock-panel"]) as vault_unlock_group:
                with gr.Column(visible=True, elem_classes=["cv-lock-panel"]) as unlock_main_panel:
                    gr.HTML("""
                        <div class="cv-lock-head">
                            <div class="cv-lock-title-row">
                                <span class="cv-lock-icon" aria-hidden="true">
                                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
                                </span>
                                <h2 class="cv-lock-title">Buka Brankas</h2>
                            </div>
                            <p class="cv-lock-sub">Masukkan Master Password untuk mendekripsi catatan kredensial Anda di memori lokal (RAM).</p>
                        </div>
                    """)
                    unlock_master_pw = gr.Textbox(label="Master Password", type="password", placeholder="Masukkan Master Password Anda")
                    unlock_btn = gr.Button("Buka Brankas", variant="primary")
                    with gr.Row(elem_classes=["cv-lock-links-row"]):
                        goto_recover_btn = gr.Button("Pulihkan dengan Recovery Key", elem_classes=["cv-text-link"])
                        goto_reset_btn = gr.Button("Reset Brankas Darurat", elem_classes=["cv-text-link", "cv-text-link-danger"])

                with gr.Column(visible=False, elem_classes=["cv-lock-panel"]) as unlock_recover_panel:
                    with gr.Row(elem_classes=["cv-back-row"]):
                        back_from_recover_btn = gr.Button("← Kembali ke Buka Brankas", elem_classes=["cv-text-link"])
                    gr.HTML("""
                        <div class="cv-lock-head">
                            <h2 class="cv-lock-title">Pulihkan dengan Recovery Key</h2>
                            <p class="cv-lock-sub">Masukkan <strong>Recovery Key</strong> (<code>CLST-XXXX-XXXX-XXXX-XXXX</code>) untuk mengatur ulang Master Password tanpa kehilangan catatan.</p>
                        </div>
                    """)
                    recover_key_input = gr.Textbox(label="Recovery Key", placeholder="CLST-XXXX-XXXX-XXXX-XXXX")
                    recover_new_pw = gr.Textbox(label="Master Password Baru (min. 8 karakter)", type="password", placeholder="Minimal 8 karakter")
                    recover_confirm_pw = gr.Textbox(label="Konfirmasi Master Password Baru", type="password", placeholder="Ulangi Master Password baru")
                    recover_rotate_cb = gr.Checkbox(label="Buat Recovery Key baru setelah pemulihan (direkomendasikan)", value=True)
                    recover_btn = gr.Button("Pulihkan & Buka Brankas", variant="primary")

                with gr.Column(visible=False, elem_classes=["cv-lock-panel"]) as unlock_reset_panel:
                    with gr.Row(elem_classes=["cv-back-row"]):
                        back_from_reset_btn = gr.Button("← Kembali ke Buka Brankas", elem_classes=["cv-text-link"])
                    gr.HTML("""
                        <div class="cv-lock-head">
                            <h2 class="cv-lock-title">Reset Brankas Darurat</h2>
                            <p class="cv-lock-sub">Gunakan opsi ini hanya jika Anda lupa Master Password <strong>dan</strong> Recovery Key.</p>
                        </div>
                    """)
                    gr.Markdown(
                        "> **Perhatian:** Menghapus file `dev_vault.enc.json` hanya menghapus catatan pengingat — "
                        "**seluruh akun `/app` dan `/bank` tetap 100% aman** dan akan langsung tampil kembali "
                        "setelah Anda membuat Master Password baru."
                    )
                    reset_confirm_input = gr.Textbox(
                        label="Konfirmasi reset darurat",
                        placeholder="RESET BRANKAS <token lokal>",
                        info="Buat token lokal satu kali sesuai petunjuk reset di SYSTEM_MAP.md.",
                        type="password",
                    )
                    reset_vault_btn = gr.Button("Hapus File Brankas & Mulai Ulang", variant="stop")

            vault_lock_status_md = gr.HTML("", elem_classes=["cv-lock-status-wrap"])

            gr.HTML("""
                <div class="cv-lock-security-foot">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10"/><path d="m9 12 2 2 4-4"/></svg>
                    <div><strong>Zero-Knowledge &bull; 127.0.0.1 Only</strong> &mdash; Dienkripsi murni dari Master Password Anda di RAM lokal, auto-sync akun baru, dan diblokir dari Wi-Fi/LAN.</div>
                </div>
            """)

        # ═══════════════════════════════════════════════════════
        #  TAMPILAN TERBUKA
        # ═══════════════════════════════════════════════════════
        with gr.Column(visible=False) as vault_main_view:
            with gr.Row(elem_classes=["ci-account-bar"]):
                gr.Markdown(f"**Status Brankas:** Terbuka (auto-lock otomatis setelah **{AUTO_LOCK_SECONDS // 60} menit** tidak aktif)", scale=2)
                vault_refresh_btn = gr.Button("Sinkronkan Akun", variant="secondary", scale=0)
                vault_lock_btn = gr.Button("Kunci Brankas", variant="stop", scale=0)

            vault_sync_notice_md = gr.HTML("")
            vault_control_panel_link = gr.HTML("")

            with gr.Column(visible=False) as vault_recovery_banner:
                vault_recovery_html = gr.HTML("")
                vault_dismiss_banner_btn = gr.Button("Saya Sudah Mencatat Recovery Key (Tutup Banner)", variant="secondary")

            vault_stats_html = gr.HTML("")

            with gr.Tabs():
                # TAB 1: DIREKTORI SELURUH AKUN
                with gr.TabItem("Direktori Seluruh Akun"):
                    with gr.Column(elem_classes=["ci-card"]):
                        with gr.Row(elem_classes=["cv-filter-row"]):
                            vault_portal_filter = gr.Radio(
                                choices=["Semua", "AI Studio (/app)", "Celeste Bank (/bank)", "Work Hub (/work)"],
                                value="Semua",
                                label="Filter Sistem",
                                scale=2,
                            )
                            vault_search_input = gr.Textbox(
                                label="Cari Username / Role / Rekening / Catatan",
                                placeholder="Ketik kata kunci...",
                                scale=2,
                            )
                            vault_reveal_btn = gr.Button("Perlihatkan Semua", variant="secondary", scale=0)

                        dir_status_html = gr.HTML("", elem_classes=["cv-lock-status-wrap"])
                        vault_dir_html = gr.HTML("")

                # TAB 2: CATAT / EDIT & RESET PASSWORD
                with gr.TabItem("Catat / Edit & Reset Password"):
                    with gr.Column(elem_classes=["ci-card"]):
                        vault_account_dd = AccountDropdown(
                            choices=[],
                            value=None,
                            allow_custom_value=False,
                            label="Pilih Akun (/app, /bank, atau /work)",
                        )
                        vault_entry_status_md = gr.HTML("")

                        with gr.Accordion("Simpan / Edit Catatan Kredensial (Hanya di Brankas)", open=True):
                            gr.Markdown("Menyimpan atau mengubah catatan di sini **tidak mengubah** password login asli di `/app`, `/bank`, atau `/work`.")
                            edit_pw_input = gr.Textbox(label="Password Pengingat", type="password", placeholder="Masukkan password akun untuk disimpan di brankas")
                            edit_note_input = gr.Textbox(label="Catatan Pribadi (Opsional)", placeholder="Contoh: Rekening merchant AI Studio / akun uji coba")
                            edit_delete_confirm_cb = gr.Checkbox(
                                value=False,
                                label="Saya yakin ingin menghapus catatan kredensial akun ini dari brankas",
                                elem_classes=["ci-confirm-check"],
                            )
                            with gr.Row():
                                edit_save_btn = gr.Button("Simpan ke Brankas", variant="primary", interactive=False, scale=1)
                                edit_delete_btn = gr.Button("Hapus Catatan dari Brankas", variant="stop", interactive=False, scale=0)

                        with gr.Accordion("Reset Password Akun & Simpan ke Brankas", open=False):
                            gr.Markdown(
                                "Mengganti password **asli** akun di `users.json`, `bank_users.json`, atau `work_users.json`, "
                                "mencabut sesi login lama akun tersebut, dan langsung mencatat password barunya ke brankas."
                            )
                            with gr.Row():
                                rst_new_pw = gr.Textbox(label="Password Baru (min. 6 karakter)", type="password", placeholder="Minimal 6 karakter")
                                rst_confirm_pw = gr.Textbox(label="Konfirmasi Password Baru", type="password", placeholder="Ulangi password baru")
                            with gr.Row():
                                rst_gen_btn = gr.Button("Buat Password Acak", variant="secondary", scale=0)
                                rst_update_note_cb = gr.Checkbox(label="Perbarui juga kolom Catatan Pribadi dengan teks di atas", value=False)
                            rst_submit_btn = gr.Button("Reset Password Akun & Simpan ke Brankas", variant="primary", interactive=False)
                            rst_status_md = gr.HTML("")

                # TAB 3: KEAMANAN BRANKAS
                with gr.TabItem("Keamanan Brankas"):
                    with gr.Column(elem_classes=["ci-card"]):
                        with gr.Accordion("Ubah Master Password", open=True):
                            chg_cur_pw = gr.Textbox(label="Master Password Saat Ini", type="password")
                            chg_new_pw = gr.Textbox(label="Master Password Baru (min. 8 karakter)", type="password")
                            chg_confirm_pw = gr.Textbox(label="Konfirmasi Master Password Baru", type="password")
                            chg_save_btn = gr.Button("Ubah Master Password", variant="primary")
                            chg_status_md = gr.HTML("")

                        with gr.Accordion("Rotasi / Buat Recovery Key Baru", open=False):
                            gr.Markdown("Membuat Recovery Key baru akan langsung menonaktifkan Recovery Key sebelumnya.")
                            regen_cur_pw = gr.Textbox(label="Konfirmasi Master Password Saat Ini", type="password")
                            regen_btn = gr.Button("Buat Recovery Key Baru", variant="secondary")
                            regen_status_md = gr.HTML("")

                # TAB 4: ACTIVE SESSIONS MONITOR
                with gr.TabItem("Active Sessions") as vault_sessions_tab:
                    with gr.Column(elem_classes=["ci-card"]):
                        sess_stats_html = gr.HTML("")
                        with gr.Row():
                            sess_portal_filter = gr.Radio(
                                choices=["Semua", "AI Studio (/app)", "Celeste Bank (/bank)", "Work Hub (/work)"],
                                value="Semua",
                                label="Filter Modul",
                                scale=3,
                            )
                            sess_refresh_btn = gr.Button("Segarkan", variant="secondary", scale=0)
                            sess_revoke_others_btn = gr.Button("Putus Semua Sesi Lain", variant="stop", scale=0)

                        with gr.Column(visible=False, elem_classes=["cv-sess-confirm-bar"]) as sess_confirm_group:
                            sess_confirm_md = gr.Markdown("")
                            with gr.Row():
                                sess_confirm_yes_btn = gr.Button("Ya, Putus Sekarang", variant="stop", scale=0)
                                sess_confirm_cancel_btn = gr.Button("Batal", variant="secondary", scale=0)

                        sess_status_html = gr.HTML("", elem_classes=["cv-lock-status-wrap"])
                        sess_table_html = gr.HTML("")

                        with gr.Row(elem_classes=["cv-hidden-bridge"]):
                            sess_revoke_id_box = gr.Textbox(value="", elem_id="cv-sess-revoke-id", interactive=True, show_label=False)
                            sess_revoke_trigger_btn = gr.Button("Trigger Revoke", elem_id="cv-sess-revoke-trigger")

                # TAB 5: AUDIT LOG AKSES SENSITIF (APPEND-ONLY)
                with gr.TabItem("Audit Log") as vault_audit_tab:
                    with gr.Column(elem_classes=["ci-card"]):
                        with gr.Row():
                            audit_module_filter = gr.Dropdown(
                                choices=[
                                    "Semua Modul",
                                    "Celeste Vault (/vault)",
                                    "AI Studio (/app)",
                                    "Celeste Bank (/bank)",
                                    "Work Hub (/work)",
                                ],
                                value="Semua Modul",
                                allow_custom_value=False,
                                label="Filter Modul Asal",
                                scale=2,
                            )
                            audit_category_filter = gr.Dropdown(
                                choices=[
                                    "Semua Aktivitas",
                                    "Akses Brankas (Buka/Kunci)",
                                    "Reveal / Copy Password",
                                    "Ubah / Reset Password",
                                    "Force Logout Sesi",
                                    "Hapus Permanen Akun",
                                ],
                                value="Semua Aktivitas",
                                allow_custom_value=False,
                                label="Filter Jenis Aktivitas",
                                scale=2,
                            )
                            audit_refresh_btn = gr.Button("Segarkan", variant="secondary", scale=0)
                        audit_table_html = gr.HTML("")
                        with gr.Row():
                            audit_prev_btn = gr.Button("Sebelumnya", interactive=False)
                            audit_next_btn = gr.Button("Berikutnya", interactive=False)

                if __name__ != "__main__":
                    with gr.TabItem("Backup & Restore", render_children=True):
                        backup_panel = gr.HTML(
                            value="", html_template=BACKUP_HTML, js_on_load=BACKUP_JS,
                            apply_default_css=False, elem_id="cv-backup",
                        )

            with gr.Row(elem_classes=["cv-hidden-bridge"]):
                audit_event_payload_box = gr.Textbox(value="", elem_id="cv-audit-payload", interactive=True, show_label=False)
                audit_event_trigger_btn = gr.Button("Record Audit", elem_id="cv-audit-trigger")
                pw_req_bridge_box = gr.Textbox(value="", elem_id="cv-pw-req", interactive=True, show_label=False)
                pw_res_bridge_box = gr.Textbox(value="", elem_id="cv-pw-res", interactive=False, show_label=False)
                pw_action_trigger_btn = gr.Button("Fetch Password", elem_id="cv-pw-trigger")
                del_target_bridge_box = gr.Textbox(value="", elem_id="cv-del-target-user", interactive=True, show_label=False)
                del_preview_trigger_btn = gr.Button("Preview Delete", elem_id="cv-del-preview-trigger")

            # Modal Peringatan Dinamis Hapus Permanen Akun (sticky header/footer + single scroll body)
            with gr.Column(visible=False, elem_classes=["cv-modal-backdrop"]) as del_modal_overlay:
                with gr.Column(elem_classes=["cv-modal-card"]):
                    with gr.Row(elem_classes=["cv-modal-header"]):
                        gr.HTML('<div class="cv-modal-title" style="font-size:1rem;">Konfirmasi Hapus Permanen Akun</div>')
                        del_close_x_btn = gr.Button(
                            "×",
                            variant="secondary",
                            scale=0,
                            elem_id="cv-del-close-x",
                            elem_classes=["cv-modal-close-btn"],
                        )
                    with gr.Column(elem_classes=["cv-modal-body"]):
                        del_modal_preview_html = gr.HTML("")
                        del_confirm_input = gr.Textbox(
                            label="Ketik ulang username target untuk konfirmasi",
                            placeholder="Masukkan username target",
                            interactive=False,
                        )
                        del_ack_checkbox = gr.Checkbox(
                            label="Saya memahami tindakan ini permanen, tidak dapat dibatalkan, dan menyetujui pengalihan/penghapusan data di atas.",
                            value=False,
                            interactive=False,
                        )
                        del_reason_input = gr.Textbox(
                            label="Alasan Penghapusan (Opsional, dicatat di Audit Log)",
                            placeholder="Contoh: Permintaan pemilik akun / pembersihan akun uji",
                            interactive=False,
                        )
                        del_modal_error_html = gr.HTML("", elem_classes=["cv-lock-status-wrap"])
                    with gr.Row(elem_classes=["cv-modal-footer"]):
                        del_cancel_btn = gr.Button("Batal", variant="secondary", scale=1, elem_id="cv-del-cancel-btn")
                        del_execute_btn = gr.Button("Hapus Permanen Sekarang", variant="stop", interactive=False, scale=1, elem_id="cv-del-exec-btn")

    # ═══════════════════════════════════════════════════════════
    #  EVENT WIRING
    # ═══════════════════════════════════════════════════════════
    view_outputs = [
        vault_token_state,
        reveal_pw_state,
        vault_lock_view,
        vault_main_view,
        vault_setup_group,
        vault_unlock_group,
        vault_lock_status_md,
        vault_recovery_banner,
        vault_recovery_html,
        vault_stats_html,
        vault_dir_html,
        vault_account_dd,
        vault_reveal_btn,
        vault_sync_notice_md,
        unlock_main_panel,
        unlock_recover_panel,
        unlock_reset_panel,
    ]

    if __name__ != "__main__":
        # Supply the current session only as a RAM-only component prop.
        vault_token_state.change(
            fn=_legacy_backup_token,
            inputs=vault_token_state,
            outputs=backup_panel,
            api_visibility="private",
            queue=False,
            show_progress="hidden",
        )

    _subpanel_outputs = [unlock_main_panel, unlock_recover_panel, unlock_reset_panel, vault_lock_status_md]
    goto_recover_btn.click(fn=lambda: _show_unlock_subpanel("recover"), outputs=_subpanel_outputs)
    goto_reset_btn.click(fn=lambda: _show_unlock_subpanel("reset"), outputs=_subpanel_outputs)
    back_from_recover_btn.click(fn=lambda: _show_unlock_subpanel("main"), outputs=_subpanel_outputs)
    back_from_reset_btn.click(fn=lambda: _show_unlock_subpanel("main"), outputs=_subpanel_outputs)

    vault_demo.load(
        fn=handle_boot,
        inputs=[vault_token_state, vault_portal_filter, vault_search_input],
        outputs=view_outputs,
    )
    setup_init_btn.click(
        fn=handle_setup,
        inputs=[setup_master_pw, setup_confirm_pw, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [setup_master_pw, setup_confirm_pw, vault_control_panel_link],
    )
    unlock_btn.click(
        fn=handle_unlock,
        inputs=[unlock_master_pw, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [unlock_master_pw, vault_control_panel_link],
    )
    unlock_master_pw.submit(
        fn=handle_unlock,
        inputs=[unlock_master_pw, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [unlock_master_pw, vault_control_panel_link],
    )
    recover_btn.click(
        fn=handle_recover,
        inputs=[recover_key_input, recover_new_pw, recover_confirm_pw, recover_rotate_cb, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [recover_key_input, recover_new_pw, recover_confirm_pw, vault_control_panel_link],
    )
    reset_vault_btn.click(
        fn=handle_emergency_reset,
        inputs=[reset_confirm_input],
        outputs=view_outputs + [reset_confirm_input],
    )
    _lock_cleanup_outputs = [
        edit_pw_input,
        edit_note_input,
        rst_new_pw,
        rst_confirm_pw,
        vault_entry_status_md,
        rst_status_md,
        chg_status_md,
        regen_status_md,
        dir_status_html,
        sess_stats_html,
        sess_table_html,
        sess_status_html,
        audit_table_html,
        audit_page_state,
        audit_prev_btn,
        audit_next_btn,
        del_target_state,
        del_can_delete_state,
        del_modal_overlay,
        del_modal_preview_html,
        del_confirm_input,
        del_ack_checkbox,
        del_reason_input,
        del_execute_btn,
        del_modal_error_html,
        edit_delete_confirm_cb,
        edit_delete_btn,
        pw_req_bridge_box,
        pw_res_bridge_box,
    ]

    vault_lock_btn.click(
        fn=handle_lock,
        inputs=[vault_token_state],
        outputs=view_outputs,
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )
    vault_dismiss_banner_btn.click(
        fn=lambda: (gr.update(visible=False), ""),
        outputs=[vault_recovery_banner, vault_recovery_html],
    )
    vault_refresh_btn.click(
        fn=handle_manual_sync_dir,
        inputs=[vault_token_state, vault_portal_filter, vault_search_input, vault_account_dd],
        outputs=view_outputs,
        show_progress="minimal",
    ).then(
        fn=lambda: "", outputs=[dir_status_html], show_progress="hidden",
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )
    vault_portal_filter.change(
        fn=handle_refresh_dir,
        inputs=[vault_token_state, vault_portal_filter, vault_search_input, vault_account_dd],
        outputs=view_outputs,
    ).then(
        fn=lambda: "", outputs=[dir_status_html], show_progress="hidden",
    )
    vault_search_input.change(
        fn=handle_refresh_dir,
        inputs=[vault_token_state, vault_portal_filter, vault_search_input, vault_account_dd],
        outputs=view_outputs,
    ).then(
        fn=lambda: "", outputs=[dir_status_html], show_progress="hidden",
    )
    vault_reveal_btn.click(
        fn=handle_toggle_reveal,
        inputs=[vault_token_state, reveal_pw_state, vault_portal_filter, vault_search_input, vault_account_dd],
        outputs=view_outputs,
        show_progress="minimal",
    ).then(
        fn=lambda: "", outputs=[dir_status_html], show_progress="hidden",
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )
    vault_account_dd.change(
        fn=handle_select_account,
        inputs=[vault_token_state, vault_account_dd],
        outputs=[edit_pw_input, edit_note_input, vault_entry_status_md],
    ).then(
        fn=lambda acc: (False, gr.update(interactive=False), gr.update(interactive=bool(acc)), gr.update(interactive=bool(acc))),
        inputs=[vault_account_dd],
        outputs=[edit_delete_confirm_cb, edit_delete_btn, edit_save_btn, rst_submit_btn],
        show_progress="hidden",
    )
    edit_delete_confirm_cb.change(
        fn=lambda ok: gr.update(interactive=bool(ok)),
        inputs=[edit_delete_confirm_cb],
        outputs=[edit_delete_btn],
        show_progress="hidden",
    )
    edit_save_btn.click(
        fn=handle_save_note,
        inputs=[vault_token_state, vault_account_dd, edit_pw_input, edit_note_input, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [vault_entry_status_md],
        trigger_mode="once",
        show_progress="minimal",
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )
    edit_delete_btn.click(
        fn=lambda: gr.update(interactive=False, value="Menghapus..."),
        outputs=[edit_delete_btn],
        show_progress="hidden",
    ).then(
        fn=handle_delete_note,
        inputs=[vault_token_state, vault_account_dd, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [vault_entry_status_md, edit_pw_input, edit_note_input],
        trigger_mode="once",
        show_progress="minimal",
    ).then(
        fn=lambda: (False, gr.update(interactive=False, value="Hapus Catatan dari Brankas")),
        outputs=[edit_delete_confirm_cb, edit_delete_btn],
        show_progress="hidden",
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )
    rst_gen_btn.click(
        fn=lambda: (lambda p: (p, p))(generate_demo_password(12)),
        outputs=[rst_new_pw, rst_confirm_pw],
    )
    rst_submit_btn.click(
        fn=handle_reset_account_pw,
        inputs=[vault_token_state, vault_account_dd, rst_new_pw, rst_confirm_pw, rst_update_note_cb, edit_note_input, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [rst_status_md, rst_new_pw, rst_confirm_pw],
        trigger_mode="once",
        show_progress="minimal",
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )
    chg_save_btn.click(
        fn=handle_change_master_pw,
        inputs=[vault_token_state, chg_cur_pw, chg_new_pw, chg_confirm_pw],
        outputs=view_outputs + [chg_status_md, chg_cur_pw, chg_new_pw, chg_confirm_pw],
        trigger_mode="once",
        show_progress="minimal",
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )
    regen_btn.click(
        fn=handle_regen_recovery_key,
        inputs=[vault_token_state, regen_cur_pw],
        outputs=view_outputs + [regen_status_md, regen_cur_pw],
        trigger_mode="once",
        show_progress="minimal",
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )

    # Wiring Active Sessions Monitor (mandiri, VIEW_OUTPUT_COUNT tetap 17)
    _sess_outputs = view_outputs + [
        sess_stats_html,
        sess_table_html,
        sess_confirm_group,
        sess_confirm_md,
        sess_status_html,
    ]
    vault_sessions_tab.select(
        fn=handle_sessions_load,
        inputs=[vault_token_state, sess_portal_filter],
        outputs=_sess_outputs,
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )
    sess_portal_filter.change(
        fn=handle_sessions_load,
        inputs=[vault_token_state, sess_portal_filter],
        outputs=_sess_outputs,
    )
    sess_refresh_btn.click(
        fn=handle_sessions_load,
        inputs=[vault_token_state, sess_portal_filter],
        outputs=_sess_outputs,
    )
    sess_revoke_others_btn.click(
        fn=handle_sessions_ask_revoke_others,
        inputs=[vault_token_state, sess_portal_filter],
        outputs=_sess_outputs,
    )
    sess_confirm_yes_btn.click(
        fn=handle_sessions_confirm_revoke_others,
        inputs=[vault_token_state, sess_portal_filter],
        outputs=_sess_outputs,
    )
    sess_confirm_cancel_btn.click(
        fn=handle_sessions_cancel_revoke_others,
        outputs=[sess_confirm_group, sess_confirm_md, sess_status_html],
    )
    sess_revoke_trigger_btn.click(
        fn=handle_sessions_revoke_one,
        inputs=[vault_token_state, sess_revoke_id_box, sess_portal_filter],
        outputs=_sess_outputs + [sess_revoke_id_box],
    )

    # Wiring Audit Log Akses Sensitif (append-only, VIEW_OUTPUT_COUNT tetap 17)
    _audit_inputs = [vault_token_state, audit_module_filter, audit_category_filter]
    _audit_outputs = view_outputs + [audit_table_html, audit_page_state, audit_prev_btn, audit_next_btn]
    vault_audit_tab.select(
        fn=handle_audit_load,
        inputs=_audit_inputs,
        outputs=_audit_outputs,
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )
    audit_module_filter.change(
        fn=handle_audit_load,
        inputs=_audit_inputs,
        outputs=_audit_outputs,
    )
    audit_category_filter.change(
        fn=handle_audit_load,
        inputs=_audit_inputs,
        outputs=_audit_outputs,
    )
    audit_refresh_btn.click(
        fn=handle_audit_load,
        inputs=_audit_inputs,
        outputs=_audit_outputs,
    )
    for button, step in ((audit_prev_btn, -1), (audit_next_btn, 1)):
        button.click(
            fn=partial(handle_audit_load, page_step=step),
            inputs=_audit_inputs + [audit_page_state],
            outputs=_audit_outputs,
        )
    audit_event_trigger_btn.click(
        fn=handle_audit_client_event,
        inputs=[vault_token_state, audit_event_payload_box],
        outputs=[audit_event_payload_box],
    )
    pw_action_trigger_btn.click(
        fn=handle_pw_action_request,
        inputs=[vault_token_state, pw_req_bridge_box],
        outputs=view_outputs + [pw_req_bridge_box, pw_res_bridge_box],
        show_progress="hidden",
    ).then(
        fn=None,
        inputs=[pw_res_bridge_box],
        outputs=[pw_res_bridge_box],
        js=HANDLE_PW_RES_JS,
        show_progress="hidden",
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )

    # Wiring Modal Hapus Permanen Akun (mandiri, VIEW_OUTPUT_COUNT tetap 17)
    _del_modal_outputs = view_outputs + [
        del_target_state,
        del_can_delete_state,
        del_modal_overlay,
        del_modal_preview_html,
        del_confirm_input,
        del_ack_checkbox,
        del_reason_input,
        del_execute_btn,
        del_modal_error_html,
        del_target_bridge_box,
        dir_status_html,
    ]
    del_preview_trigger_btn.click(
        fn=handle_open_delete_modal,
        inputs=[vault_token_state, del_target_bridge_box],
        outputs=_del_modal_outputs,
        show_progress="minimal",
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )
    del_confirm_input.change(
        fn=handle_delete_confirm_guard,
        inputs=[del_target_state, del_can_delete_state, del_confirm_input, del_ack_checkbox],
        outputs=[del_execute_btn],
    )
    del_ack_checkbox.change(
        fn=handle_delete_confirm_guard,
        inputs=[del_target_state, del_can_delete_state, del_confirm_input, del_ack_checkbox],
        outputs=[del_execute_btn],
    )
    _del_close_outputs = [
        del_target_state,
        del_can_delete_state,
        del_modal_overlay,
        del_modal_preview_html,
        del_confirm_input,
        del_ack_checkbox,
        del_reason_input,
        del_execute_btn,
        del_modal_error_html,
    ]
    del_cancel_btn.click(fn=handle_close_delete_modal, outputs=_del_close_outputs)
    del_close_x_btn.click(fn=handle_close_delete_modal, outputs=_del_close_outputs)

    def _restore_del_modal_controls(target_user, can_del, confirm_text, ack_checked):
        still_open = bool(str(target_user or "").strip())
        if not still_open:
            return (
                gr.update(interactive=True),
                gr.update(interactive=True),
                gr.update(interactive=False),
                gr.update(interactive=False),
                gr.update(interactive=False),
                gr.update(interactive=False, value="Hapus Permanen Sekarang"),
            )
        tgt = str(target_user or "").strip().lower()
        typed = str(confirm_text or "").strip().lower()
        ready = bool(can_del) and bool(tgt) and (typed == tgt) and bool(ack_checked)
        return (
            gr.update(interactive=True),
            gr.update(interactive=True),
            gr.update(interactive=bool(can_del)),
            gr.update(interactive=bool(can_del)),
            gr.update(interactive=bool(can_del)),
            gr.update(interactive=ready, value="Hapus Permanen Sekarang"),
        )

    del_execute_btn.click(
        fn=lambda: (
            gr.update(interactive=False),
            gr.update(interactive=False),
            gr.update(interactive=False),
            gr.update(interactive=False),
            gr.update(interactive=False),
            gr.update(interactive=False, value="Menghapus Permanen..."),
        ),
        outputs=[del_cancel_btn, del_close_x_btn, del_confirm_input, del_ack_checkbox, del_reason_input, del_execute_btn],
        show_progress="hidden",
    ).then(
        fn=handle_execute_delete_modal,
        inputs=[
            vault_token_state,
            del_target_state,
            del_can_delete_state,
            del_confirm_input,
            del_ack_checkbox,
            del_reason_input,
            vault_portal_filter,
            vault_search_input,
        ],
        outputs=_del_modal_outputs,
        trigger_mode="once",
        show_progress="minimal",
    ).then(
        fn=_restore_del_modal_controls,
        inputs=[del_target_state, del_can_delete_state, del_confirm_input, del_ack_checkbox],
        outputs=[del_cancel_btn, del_close_x_btn, del_confirm_input, del_ack_checkbox, del_reason_input, del_execute_btn],
        show_progress="hidden",
    ).then(
        fn=_cleanup_if_locked,
        inputs=[vault_token_state],
        outputs=_lock_cleanup_outputs,
        show_progress="hidden",
    )


def create_paired_vault_app(credentials):
    from fastapi import FastAPI

    from control_plane import ControlAuthority
    from control_plane_actions import (
        AppOverrideRequests, BankBalanceAdjustRequests, BankPaymentReconcileRequests,
        WorkCoinAdjustRequests, WorkEconomyPolicyRequests, WorkSessionRevokeRequests, WorkShopRecoverRequests,
        prepare_app_override,
        prepare_bank_balance_adjust,
        prepare_bank_payment_reconcile, prepare_bank_session_revoke, prepare_billing_reconcile,
        prepare_work_coin_adjust, prepare_work_economy_policy, prepare_work_session_revoke, prepare_work_shop_recover,
    )
    from control_plane_ipc import BridgeServer
    from control_plane_web import install_vault_control_panel

    class PairedVaultAuthority(
        AppOverrideRequests, BankPaymentReconcileRequests, BankBalanceAdjustRequests,
        WorkSessionRevokeRequests, WorkShopRecoverRequests, WorkCoinAdjustRequests, WorkEconomyPolicyRequests,
        ControlAuthority,
    ):
        pass

    global _control_authority
    app = FastAPI(title="Celeste Personal Vault")
    authority = PairedVaultAuthority(
        prepare_billing_reconcile=prepare_billing_reconcile, prepare_app_override=prepare_app_override,
        prepare_bank_session_revoke=prepare_bank_session_revoke,
        prepare_bank_payment_reconcile=prepare_bank_payment_reconcile,
        prepare_bank_balance_adjust=prepare_bank_balance_adjust,
        prepare_work_session_revoke=prepare_work_session_revoke,
        prepare_work_shop_recover=prepare_work_shop_recover,
        prepare_work_coin_adjust=prepare_work_coin_adjust,
        prepare_work_economy_policy=prepare_work_economy_policy,
    )
    BridgeServer(authority, credentials, port=VAULT_PORT).install(app)
    app.state.control_plane_authority = authority
    install_vault_control_panel(app, authority, f"{VAULT_HOST}:{VAULT_PORT}")
    app = gr.mount_gradio_app(
        app, vault_demo, path="/", blocked_paths=[DATA_FOLDER], show_error=False,
        theme=APP_THEME, css=VAULT_CSS, js=VAULT_JS, head=DARK_MODE_HEAD,
    )
    _control_authority = authority
    return app


if __name__ == "__main__":
    import sys

    from control_plane_ipc import BridgeUnavailable, MAX_FRAME_BYTES, PAIRED_FLAG, read_bootstrap

    paired = sys.argv[1:] == [PAIRED_FLAG]
    if paired:
        try:
            credentials = read_bootstrap()
        except BridgeUnavailable as exc:
            raise SystemExit(str(exc)) from None

    recover_pending_account_deletion()
    print(f"Celeste Personal Vault : http://{VAULT_HOST}:{VAULT_PORT}/")
    print("Mode Jaringan          : 127.0.0.1 ONLY (tidak dapat diakses dari LAN)")
    _launch_kwargs = {
        "server_name": VAULT_HOST,
        "server_port": VAULT_PORT,
        "share": False,
        "show_error": False,
        "blocked_paths": [DATA_FOLDER],
    }
    if _launch_has_style:
        _launch_kwargs["theme"] = APP_THEME
        _launch_kwargs["css"] = VAULT_CSS
        _launch_kwargs["js"] = VAULT_JS
        _launch_kwargs["head"] = DARK_MODE_HEAD
    if paired:
        import uvicorn

        uvicorn.run(
            create_paired_vault_app(credentials), host=VAULT_HOST, port=VAULT_PORT, workers=1,
            proxy_headers=False, access_log=False, log_level="warning",
            ws_max_size=MAX_FRAME_BYTES, ws_max_queue=4, ws_per_message_deflate=False,
        )
    else:
        vault_demo.launch(**_launch_kwargs)
