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

import gradio as gr

from dev_vault import (
    AUTO_LOCK_SECONDS,
    change_master_password,
    delete_credential_note,
    emergency_reset_vault,
    generate_demo_password,
    get_vault_entry,
    initialize_vault,
    is_vault_unlocked,
    list_directory_accounts,
    lock_vault,
    recover_vault_with_key,
    regenerate_recovery_key,
    reset_account_password_and_save,
    save_credential_note,
    unlock_vault,
    vault_exists,
)
from ui_theme import APP_CSS, APP_THEME, DARK_MODE_HEAD, UI_ENHANCE_JS

VAULT_HOST = "127.0.0.1"
VAULT_PORT = 7861

VAULT_EXTRA_CSS = """
.cv-shell { max-width: 1220px; margin: 0 auto; padding: 14px 18px 40px 18px; }
.cv-stats-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 12px;
    margin: 12px 0 16px 0;
}
.cv-stat-card {
    background: var(--ci-surface, #111827);
    border: 1px solid var(--ci-border, rgba(148, 163, 184, 0.25));
    border-radius: 12px;
    padding: 14px 16px;
}
.cv-stat-label { font-size: 0.78rem; opacity: 0.75; margin-bottom: 4px; }
.cv-stat-value { font-size: 1.35rem; font-weight: 700; }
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
.cv-table tr:hover td { background: rgba(99, 102, 241, 0.06); }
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
    background: rgba(99, 102, 241, 0.16);
    border-color: rgba(99, 102, 241, 0.5);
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
"""

VAULT_TABLE_JS = r"""
(() => {
    if (window.__ciVaultTableBound) return;
    window.__ciVaultTableBound = true;

    const decodeB64Utf8 = (b64) => {
        try {
            const bin = atob(b64);
            const bytes = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
            return new TextDecoder("utf-8").decode(bytes);
        } catch (e) {
            return "";
        }
    };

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
            } else {
                const pw = decodeB64Utf8(toggleBtn.getAttribute("data-cv-pw-b64") || "");
                span.textContent = pw;
                toggleBtn.setAttribute("data-shown", "1");
                toggleBtn.textContent = "Sembunyikan";
                toggleBtn.setAttribute("aria-label", "Sembunyikan password");
            }
            return;
        }

        const copyBtn = ev.target.closest("[data-cv-copy]");
        if (copyBtn) {
            ev.preventDefault();
            const b64 = copyBtn.getAttribute("data-cv-pw-b64");
            const val = b64 !== null ? decodeB64Utf8(b64) : (copyBtn.getAttribute("data-cv-copy-text") || "");
            const ok = await copyText(val);
            const orig = copyBtn.getAttribute("data-cv-orig") || copyBtn.textContent;
            if (!copyBtn.getAttribute("data-cv-orig")) copyBtn.setAttribute("data-cv-orig", orig);
            copyBtn.textContent = ok ? "Tersalin!" : "Gagal";
            setTimeout(() => { copyBtn.textContent = orig; }, 1500);
        }
    });
})();
"""

VAULT_CSS = APP_CSS + "\n" + VAULT_EXTRA_CSS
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


def _render_directory_table_html(items: list, reveal_all: bool = False) -> str:
    if not items:
        return '<div class="cv-empty-card">Tidak ada akun yang cocok dengan filter pencarian.</div>'

    rows_html = []
    for it in items:
        portal = str(it.get("portal", ""))
        portal_cls = (
            "cv-badge-app" if portal == "app"
            else ("cv-badge-bank" if portal == "bank"
                  else ("cv-badge-work" if portal == "work" else "cv-badge-neutral"))
        )
        portal_label = html.escape(str(it.get("portal_label", "")))
        uname_raw = str(it.get("username", ""))
        uname_esc = html.escape(uname_raw)
        role_raw = str(it.get("role_tier", ""))
        role_cls = "cv-badge-admin" if "ADMIN" in role_raw else "cv-badge-neutral"
        role_esc = html.escape(role_raw)
        meta_raw = str(it.get("meta", ""))
        meta_esc = html.escape(meta_raw)
        if "DIBLOKIR" in meta_raw:
            meta_html = f'<span class="cv-badge cv-badge-blocked">{meta_esc}</span>'
        else:
            meta_html = f'<span class="cv-mono">{meta_esc}</span>'

        if it.get("has_password"):
            pw_b64 = base64.b64encode(str(it.get("password", "")).encode("utf-8")).decode("ascii")
            pw_text = html.escape(str(it.get("password", ""))) if reveal_all else "••••••••"
            shown_attr = "1" if reveal_all else "0"
            toggle_lbl = "Sembunyikan" if reveal_all else "Lihat"
            pw_cell = (
                f'<div class="cv-pw-cell">'
                f'<span class="cv-pw-text">{pw_text}</span>'
                f'<button type="button" class="cv-mini-btn" data-cv-toggle-pw data-shown="{shown_attr}" '
                f'data-cv-pw-b64="{pw_b64}" aria-label="{toggle_lbl} password">{toggle_lbl}</button>'
                f'<button type="button" class="cv-mini-btn" data-cv-copy data-cv-pw-b64="{pw_b64}" '
                f'aria-label="Salin password">Salin</button>'
                f'</div>'
            )
        else:
            pw_cell = '<span class="cv-muted-tag">Belum tercatat &bull; login 1&times; atau reset</span>'

        note_esc = html.escape(str(it.get("note", "") or "-"))
        created_esc = html.escape(str(it.get("created_at", "-")))

        rows_html.append(
            f"<tr>"
            f'<td><span class="cv-badge {portal_cls}">{portal_label}</span></td>'
            f'<td><div class="cv-user-cell"><span class="cv-mono"><strong>{uname_esc}</strong></span>'
            f'<button type="button" class="cv-mini-btn" data-cv-copy data-cv-copy-text="{uname_esc}" aria-label="Salin username">Salin</button></div></td>'
            f'<td><span class="cv-badge {role_cls}">{role_esc}</span></td>'
            f"<td>{meta_html}</td>"
            f"<td>{pw_cell}</td>"
            f"<td>{note_esc}</td>"
            f'<td class="cv-mono">{created_esc}</td>'
            f"</tr>"
        )

    return (
        '<div class="cv-table-wrap">'
        '<table class="cv-table">'
        "<thead><tr>"
        "<th>Portal</th><th>Username</th><th>Role / Tier</th>"
        "<th>No. Rekening / Status</th><th>Password</th><th>Catatan</th><th>Dibuat</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows_html)}</tbody>"
        "</table></div>"
    )


def _render_recovery_banner_html(recovery_key: str) -> str:
    rk = html.escape(str(recovery_key or ""))
    return f"""
    <div class="cv-recovery-banner">
        <strong>SIMPAN RECOVERY KEY INI DI TEMPAT AMAN (HANYA DITAMPILKAN SEKALI)</strong><br/>
        Jika suatu saat Anda lupa <em>Master Password</em>, gunakan kode di bawah ini pada tab
        <strong>Pulihkan dengan Recovery Key</strong> agar seluruh catatan kredensial tetap bisa dibuka:
        <div><span class="cv-recovery-code">{rk}</span></div>
        <small>Catatan: Recovery Key tidak pernah disimpan dalam bentuk teks biasa di disk.</small>
    </div>
    """


def _toggle_btn_label(revealed: bool) -> str:
    return "Sembunyikan Semua" if revealed else "Perlihatkan Semua"


def _lock_mode_updates():
    exists = vault_exists()
    return (
        gr.update(visible=not exists),  # vault_setup_group
        gr.update(visible=exists),      # vault_unlock_group
    )


def _locked_transition(msg: str = "") -> tuple:
    setup_upd, unlock_upd = _lock_mode_updates()
    return (
        "",                                         # 0  vault_token_state
        False,                                      # 1  reveal_pw_state
        gr.update(visible=True),                    # 2  vault_lock_view
        gr.update(visible=False),                   # 3  vault_main_view
        setup_upd,                                  # 4  vault_setup_group
        unlock_upd,                                 # 5  vault_unlock_group
        msg,                                        # 6  vault_lock_status_md
        gr.update(visible=False),                   # 7  vault_recovery_banner
        "",                                         # 8  vault_recovery_html
        "",                                         # 9  vault_stats_html
        "",                                         # 10 vault_dir_html
        gr.update(choices=[], value=None),          # 11 vault_account_dd
        gr.update(value=_toggle_btn_label(False)),  # 12 vault_reveal_btn
        "",                                         # 13 vault_sync_notice_md
    )


def _unlocked_transition(
    token: str,
    portal_label: str = "Semua",
    keyword: str = "",
    recovery_key: str | None = None,
    reveal: bool = False,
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
        f"**Auto-Sync:** **{absorbed}** kredensial baru dari `/app` & `/bank` otomatis diserap dan dienkripsi ke brankas."
        if absorbed > 0
        else ""
    )
    choices = data.get("choices", [])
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
        _render_directory_table_html(data.get("items", []), reveal),   # 10 vault_dir_html
        gr.update(choices=choices),                                    # 11 vault_account_dd
        gr.update(value=_toggle_btn_label(reveal)),                    # 12 vault_reveal_btn
        sync_notice,                                                   # 13 vault_sync_notice_md
    )


# ═══════════════════════════════════════════════════════════════
# EVENT HANDLERS
# ═══════════════════════════════════════════════════════════════

def handle_boot(token: str, portal_label: str, keyword: str):
    if token and is_vault_unlocked(token):
        return _unlocked_transition(token, portal_label, keyword, reveal=False)
    return _locked_transition("")


def handle_setup(master_pw: str, confirm_pw: str, portal_label: str, keyword: str):
    ok, msg, token, rec_key = initialize_vault(master_pw, confirm_pw)
    if not ok:
        return _locked_transition(f"**Gagal:** {msg}") + ("", "")
    return _unlocked_transition(token, portal_label, keyword, recovery_key=rec_key, reveal=False) + ("", "")


def handle_unlock(master_pw: str, portal_label: str, keyword: str):
    ok, msg, token = unlock_vault(master_pw)
    if not ok:
        return _locked_transition(f"**Gagal:** {msg}") + ("",)
    return _unlocked_transition(token, portal_label, keyword, reveal=False) + ("",)


def handle_recover(rec_key: str, new_pw: str, confirm_pw: str, rotate: bool, portal_label: str, keyword: str):
    ok, msg, token, new_rec_key = recover_vault_with_key(
        rec_key, new_pw, confirm_pw, rotate_recovery_key=bool(rotate)
    )
    if not ok:
        return _locked_transition(f"**Gagal:** {msg}") + ("", "", "")
    return _unlocked_transition(token, portal_label, keyword, recovery_key=new_rec_key, reveal=False) + ("", "", "")


def handle_emergency_reset(confirm_phrase: str):
    ok, msg = emergency_reset_vault(confirm_phrase)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return _locked_transition(f"{prefix} {msg}") + ("",)


def handle_lock(token: str):
    lock_vault(token)
    return _locked_transition("Brankas telah dikunci dan kunci di RAM telah dihapus.")


def handle_refresh_dir(token: str, portal_label: str, keyword: str):
    return _unlocked_transition(token, portal_label, keyword, reveal=False)


def handle_toggle_reveal(token: str, currently_revealed: bool, portal_label: str, keyword: str):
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
    absorbed = int(data.get("absorbed_count", 0))
    sync_notice = (
        f"**Auto-Sync:** **{absorbed}** kredensial baru otomatis diserap ke brankas."
        if absorbed > 0
        else ""
    )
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
        _render_directory_table_html(data.get("items", []), next_reveal),
        gr.update(choices=data.get("choices", [])),
        gr.update(value=_toggle_btn_label(next_reveal)),
        sync_notice,
    )


def handle_select_account(token: str, account_key: str):
    if not account_key:
        return "", "", ""
    ok, err, ent = get_vault_entry(token, account_key)
    if not ok:
        return "", "", ("Brankas terkunci otomatis — silakan buka kembali." if err == "LOCKED" else f"**Gagal:** {err}")
    status = (
        f"Entri terakhir diperbarui: `{ent['updated_at']}`"
        if ent.get("recorded")
        else "Akun ini belum memiliki catatan password di brankas."
    )
    return ent.get("password", ""), ent.get("note", ""), status


def handle_save_note(token: str, account_key: str, password: str, note: str, portal_label: str, keyword: str):
    ok, msg = save_credential_note(token, account_key, password, note)
    if not ok:
        if msg == "LOCKED":
            return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("",)
        return (gr.update(),) * 14 + (f"**Gagal:** {msg}",)
    return _unlocked_transition(token, portal_label, keyword, reveal=False) + (f"**Berhasil:** {msg}",)


def handle_delete_note(token: str, account_key: str, portal_label: str, keyword: str):
    ok, msg = delete_credential_note(token, account_key)
    if not ok:
        if msg == "LOCKED":
            return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("", "", "")
        return (gr.update(),) * 14 + (f"**Gagal:** {msg}", gr.update(), gr.update())
    return _unlocked_transition(token, portal_label, keyword, reveal=False) + (f"**Berhasil:** {msg}", "", "")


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
            return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("", "", "")
        return (gr.update(),) * 14 + (f"**Gagal:** {msg}", gr.update(), gr.update())
    return _unlocked_transition(token, portal_label, keyword, reveal=False) + (f"**Berhasil:** {msg}", "", "")


def handle_change_master_pw(token: str, current_pw: str, new_pw: str, confirm_pw: str):
    ok, msg = change_master_password(token, current_pw, new_pw, confirm_pw)
    if not ok:
        if msg == "LOCKED":
            return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("", "", "", "")
        return (gr.update(),) * 14 + (f"**Gagal:** {msg}", "", "", "")
    return (gr.update(),) * 14 + (f"**Berhasil:** {msg}", "", "", "")


def handle_regen_recovery_key(token: str, current_pw: str):
    ok, msg, new_key = regenerate_recovery_key(token, current_pw)
    if not ok:
        if msg == "LOCKED":
            return _locked_transition("**Terkunci Otomatis:** Brankas dikunci karena tidak aktif selama 10 menit.") + ("", "")
        return (gr.update(),) * 14 + (f"**Gagal:** {msg}", "")
    res = list((gr.update(),) * 14)
    res[7] = gr.update(visible=True)
    res[8] = _render_recovery_banner_html(new_key)
    return tuple(res) + (f"**Berhasil:** {msg}", "")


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
            <div class="ci-notice-banner">
                <span class="ci-notice-banner-text">
                    <strong>ZERO-KNOWLEDGE &bull; 127.0.0.1 ONLY</strong> &mdash; Dienkripsi murni dari <em>Master Password</em> Anda. Otomatis menyinkronkan akun baru &amp; login berhasil, dan diblokir dari jaringan Wi-Fi/LAN.
                </span>
            </div>
        """)

        # ═══════════════════════════════════════════════════════
        #  TAMPILAN TERKUNCI (SETUP / UNLOCK / RECOVERY / RESET)
        # ═══════════════════════════════════════════════════════
        with gr.Column(visible=True, elem_classes=["ci-auth-wrapper"]) as vault_lock_view:
            with gr.Group(visible=False) as vault_setup_group:
                gr.HTML("""
                    <div class="ci-auth-header">
                        <h2 class="ci-auth-title">Inisialisasi Brankas Pribadi</h2>
                        <p class="ci-auth-subtitle">Buat Master Password baru (minimal 8 karakter). Sistem juga akan membuat 1 kode <strong>Recovery Key</strong> untuk pemulihan darurat.</p>
                    </div>
                """)
                setup_master_pw = gr.Textbox(label="Master Password (min. 8 karakter)", type="password", placeholder="Gunakan password kuat yang mudah Anda ingat")
                setup_confirm_pw = gr.Textbox(label="Konfirmasi Master Password", type="password", placeholder="Ulangi Master Password")
                setup_init_btn = gr.Button("Buat Brankas Terenkripsi", variant="primary")

            with gr.Group(visible=True) as vault_unlock_group:
                with gr.Tabs():
                    with gr.TabItem("Buka Brankas"):
                        unlock_master_pw = gr.Textbox(label="Master Password", type="password", placeholder="Masukkan Master Password Anda")
                        unlock_btn = gr.Button("Buka Brankas", variant="primary")

                    with gr.TabItem("Pulihkan dengan Recovery Key"):
                        gr.Markdown("Lupa Master Password? Masukkan **Recovery Key** (`CLST-XXXX-XXXX-XXXX-XXXX`) yang Anda simpan saat inisialisasi untuk mengatur ulang Master Password tanpa kehilangan catatan.")
                        recover_key_input = gr.Textbox(label="Recovery Key", placeholder="CLST-XXXX-XXXX-XXXX-XXXX")
                        recover_new_pw = gr.Textbox(label="Master Password Baru (min. 8 karakter)", type="password", placeholder="Minimal 8 karakter")
                        recover_confirm_pw = gr.Textbox(label="Konfirmasi Master Password Baru", type="password", placeholder="Ulangi Master Password baru")
                        recover_rotate_cb = gr.Checkbox(label="Buat Recovery Key baru setelah pemulihan (direkomendasikan)", value=True)
                        recover_btn = gr.Button("Pulihkan & Buka Brankas", variant="primary")

                    with gr.TabItem("Reset Brankas Darurat"):
                        gr.Markdown(
                            "> **Perhatian:** Jika Anda lupa *Master Password* **dan** *Recovery Key*, file `dev_vault.enc.json` "
                            "tidak dapat didekripsi. Menghapus file brankas hanya menghapus catatan pengingat — **seluruh akun "
                            "`/app` dan `/bank` tetap 100% aman** dan akan langsung tampil kembali setelah Anda membuat Master Password baru."
                        )
                        reset_confirm_input = gr.Textbox(label="Ketik RESET BRANKAS untuk konfirmasi", placeholder="RESET BRANKAS")
                        reset_vault_btn = gr.Button("Hapus File Brankas & Mulai Ulang", variant="stop")

            vault_lock_status_md = gr.Markdown("")

        # ═══════════════════════════════════════════════════════
        #  TAMPILAN TERBUKA
        # ═══════════════════════════════════════════════════════
        with gr.Column(visible=False) as vault_main_view:
            with gr.Row(elem_classes=["ci-account-bar"]):
                gr.Markdown(f"**Status Brankas:** Terbuka (auto-lock otomatis setelah **{AUTO_LOCK_SECONDS // 60} menit** tidak aktif)", scale=2)
                vault_refresh_btn = gr.Button("Sinkronkan Akun", variant="secondary", scale=0)
                vault_lock_btn = gr.Button("Kunci Brankas", variant="stop", scale=0)

            vault_sync_notice_md = gr.Markdown("")

            with gr.Column(visible=False) as vault_recovery_banner:
                vault_recovery_html = gr.HTML("")
                vault_dismiss_banner_btn = gr.Button("Saya Sudah Mencatat Recovery Key (Tutup Banner)", variant="secondary")

            vault_stats_html = gr.HTML("")

            with gr.Tabs():
                # TAB 1: DIREKTORI SELURUH AKUN
                with gr.TabItem("Direktori Seluruh Akun"):
                    with gr.Column(elem_classes=["ci-card"]):
                        with gr.Row():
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

                        vault_dir_html = gr.HTML("")

                # TAB 2: CATAT / EDIT & RESET PASSWORD
                with gr.TabItem("Catat / Edit & Reset Password"):
                    with gr.Column(elem_classes=["ci-card"]):
                        vault_account_dd = gr.Dropdown(
                            choices=[],
                            value=None,
                            allow_custom_value=False,
                            label="Pilih Akun (/app, /bank, atau /work)",
                        )
                        vault_entry_status_md = gr.Markdown("")

                        with gr.Accordion("Simpan / Edit Catatan Kredensial (Hanya di Brankas)", open=True):
                            gr.Markdown("Menyimpan atau mengubah catatan di sini **tidak mengubah** password login asli di `/app` atau `/bank`.")
                            edit_pw_input = gr.Textbox(label="Password Pengingat", type="password", placeholder="Masukkan password akun untuk disimpan di brankas")
                            edit_note_input = gr.Textbox(label="Catatan Pribadi (Opsional)", placeholder="Contoh: Rekening merchant AI Studio / akun uji coba")
                            with gr.Row():
                                edit_save_btn = gr.Button("Simpan ke Brankas", variant="primary", scale=1)
                                edit_delete_btn = gr.Button("Hapus Catatan dari Brankas", variant="stop", scale=0)

                        with gr.Accordion("Reset Password Akun & Simpan ke Brankas", open=False):
                            gr.Markdown(
                                "Mengganti password **asli** akun di `users.json` atau `bank_users.json`, "
                                "mencabut sesi login lama akun tersebut, dan langsung mencatat password barunya ke brankas."
                            )
                            with gr.Row():
                                rst_new_pw = gr.Textbox(label="Password Baru (min. 6 karakter)", type="password", placeholder="Minimal 6 karakter")
                                rst_confirm_pw = gr.Textbox(label="Konfirmasi Password Baru", type="password", placeholder="Ulangi password baru")
                            with gr.Row():
                                rst_gen_btn = gr.Button("Buat Password Acak", variant="secondary", scale=0)
                                rst_update_note_cb = gr.Checkbox(label="Perbarui juga kolom Catatan Pribadi dengan teks di atas", value=False)
                            rst_submit_btn = gr.Button("Reset Password Akun & Simpan ke Brankas", variant="primary")
                            rst_status_md = gr.Markdown("")

                # TAB 3: KEAMANAN BRANKAS
                with gr.TabItem("Keamanan Brankas"):
                    with gr.Column(elem_classes=["ci-card"]):
                        with gr.Accordion("Ubah Master Password", open=True):
                            chg_cur_pw = gr.Textbox(label="Master Password Saat Ini", type="password")
                            chg_new_pw = gr.Textbox(label="Master Password Baru (min. 8 karakter)", type="password")
                            chg_confirm_pw = gr.Textbox(label="Konfirmasi Master Password Baru", type="password")
                            chg_save_btn = gr.Button("Ubah Master Password", variant="primary")
                            chg_status_md = gr.Markdown("")

                        with gr.Accordion("Rotasi / Buat Recovery Key Baru", open=False):
                            gr.Markdown("Membuat Recovery Key baru akan langsung menonaktifkan Recovery Key sebelumnya.")
                            regen_cur_pw = gr.Textbox(label="Konfirmasi Master Password Saat Ini", type="password")
                            regen_btn = gr.Button("Buat Recovery Key Baru", variant="secondary")
                            regen_status_md = gr.Markdown("")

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
    ]

    vault_demo.load(
        fn=handle_boot,
        inputs=[vault_token_state, vault_portal_filter, vault_search_input],
        outputs=view_outputs,
    )
    setup_init_btn.click(
        fn=handle_setup,
        inputs=[setup_master_pw, setup_confirm_pw, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [setup_master_pw, setup_confirm_pw],
    )
    unlock_btn.click(
        fn=handle_unlock,
        inputs=[unlock_master_pw, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [unlock_master_pw],
    )
    unlock_master_pw.submit(
        fn=handle_unlock,
        inputs=[unlock_master_pw, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [unlock_master_pw],
    )
    recover_btn.click(
        fn=handle_recover,
        inputs=[recover_key_input, recover_new_pw, recover_confirm_pw, recover_rotate_cb, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [recover_key_input, recover_new_pw, recover_confirm_pw],
    )
    reset_vault_btn.click(
        fn=handle_emergency_reset,
        inputs=[reset_confirm_input],
        outputs=view_outputs + [reset_confirm_input],
    )
    vault_lock_btn.click(
        fn=handle_lock,
        inputs=[vault_token_state],
        outputs=view_outputs,
    )
    vault_dismiss_banner_btn.click(
        fn=lambda: (gr.update(visible=False), ""),
        outputs=[vault_recovery_banner, vault_recovery_html],
    )
    vault_refresh_btn.click(
        fn=handle_refresh_dir,
        inputs=[vault_token_state, vault_portal_filter, vault_search_input],
        outputs=view_outputs,
    )
    vault_portal_filter.change(
        fn=handle_refresh_dir,
        inputs=[vault_token_state, vault_portal_filter, vault_search_input],
        outputs=view_outputs,
    )
    vault_search_input.change(
        fn=handle_refresh_dir,
        inputs=[vault_token_state, vault_portal_filter, vault_search_input],
        outputs=view_outputs,
    )
    vault_reveal_btn.click(
        fn=handle_toggle_reveal,
        inputs=[vault_token_state, reveal_pw_state, vault_portal_filter, vault_search_input],
        outputs=view_outputs,
    )
    vault_account_dd.change(
        fn=handle_select_account,
        inputs=[vault_token_state, vault_account_dd],
        outputs=[edit_pw_input, edit_note_input, vault_entry_status_md],
    )
    edit_save_btn.click(
        fn=handle_save_note,
        inputs=[vault_token_state, vault_account_dd, edit_pw_input, edit_note_input, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [vault_entry_status_md],
    )
    edit_delete_btn.click(
        fn=handle_delete_note,
        inputs=[vault_token_state, vault_account_dd, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [vault_entry_status_md, edit_pw_input, edit_note_input],
    )
    rst_gen_btn.click(
        fn=lambda: (lambda p: (p, p))(generate_demo_password(12)),
        outputs=[rst_new_pw, rst_confirm_pw],
    )
    rst_submit_btn.click(
        fn=handle_reset_account_pw,
        inputs=[vault_token_state, vault_account_dd, rst_new_pw, rst_confirm_pw, rst_update_note_cb, edit_note_input, vault_portal_filter, vault_search_input],
        outputs=view_outputs + [rst_status_md, rst_new_pw, rst_confirm_pw],
    )
    chg_save_btn.click(
        fn=handle_change_master_pw,
        inputs=[vault_token_state, chg_cur_pw, chg_new_pw, chg_confirm_pw],
        outputs=view_outputs + [chg_status_md, chg_cur_pw, chg_new_pw, chg_confirm_pw],
    )
    regen_btn.click(
        fn=handle_regen_recovery_key,
        inputs=[vault_token_state, regen_cur_pw],
        outputs=view_outputs + [regen_status_md, regen_cur_pw],
    )


if __name__ == "__main__":
    print(f"Celeste Personal Vault : http://{VAULT_HOST}:{VAULT_PORT}/")
    print("Mode Jaringan          : 127.0.0.1 ONLY (tidak dapat diakses dari LAN)")
    _launch_kwargs = {
        "server_name": VAULT_HOST,
        "server_port": VAULT_PORT,
        "share": False,
    }
    if _launch_has_style:
        _launch_kwargs["theme"] = APP_THEME
        _launch_kwargs["css"] = VAULT_CSS
        _launch_kwargs["js"] = VAULT_JS
        _launch_kwargs["head"] = DARK_MODE_HEAD
    vault_demo.launch(**_launch_kwargs)
