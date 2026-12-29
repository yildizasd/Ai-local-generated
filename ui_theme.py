"""
ui_theme.py: Sistem desain adaptif Dark Mode & Light Mode (tema Gradio, CSS responsif,
dan JS interaktif untuk toggle tema + tombol tampilkan/sembunyikan kata sandi)
untuk CelesteImperia AI Studio (/app) dan Celeste Bank (/bank).
"""
import html
import inspect
import re
import gradio as gr


def render_status_html(kind: str, message: str) -> str:
    """Render kotak status semantik adaptif Light/Dark Mode dengan HTML aman."""
    text = str(message or "").strip()
    if not text:
        return ""
    norm_kind = str(kind or "info").strip().lower()
    if norm_kind not in ("success", "warn", "danger", "info"):
        norm_kind = "info"
    escaped = html.escape(text)
    escaped = re.sub(r"\*\*([^\n*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    escaped = escaped.replace("\n", "<br>")
    return f'<div class="ci-status-box ci-status-{norm_kind}" role="status">{escaped}</div>'


def format_status_html(message: str, default_kind: str = "info") -> str:
    """Konversi pesan status teks/markdown ringan menjadi kotak status semantik."""
    text = str(message or "").strip()
    if not text:
        return ""
    low = text.lower()
    if any(tok in low for tok in ("**gagal", "**error", "**sesi berakhir", "**diblokir", "**ditolak")):
        kind = "danger"
    elif any(tok in low for tok in ("**peringatan", "**belum", "**perhatian", "**batal")):
        kind = "warn"
    elif any(tok in low for tok in ("**berhasil", "**sukses", "berhasil disimpan", "berhasil dikirim", "dikembalikan ke nilai default")):
        kind = "success"
    else:
        kind = default_kind
    return render_status_html(kind, text)


def render_empty_state_html(title: str, subtitle: str = "") -> str:
    """Render komponen empty state seragam adaptif Light/Dark Mode."""
    t = html.escape(str(title or "").strip())
    if not t:
        return ""
    s = html.escape(str(subtitle or "").strip())
    sub_html = f'<div class="ci-empty-sub">{s}</div>' if s else ""
    return f'<div class="ci-empty-state" role="status"><div class="ci-empty-title">{t}</div>{sub_html}</div>'


DARK_MODE_HEAD = """
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="color-scheme" content="dark light">
<script>
(function () {
    var mode = 'dark';
    try {
        var saved = localStorage.getItem('celeste_theme_mode');
        if (saved === 'light' || saved === 'dark') mode = saved;
    } catch (e) {}
    document.documentElement.setAttribute('data-ci-theme', mode);
    document.documentElement.style.colorScheme = mode;
    document.documentElement.classList.toggle('dark', mode === 'dark');
    document.documentElement.style.backgroundColor = mode === 'dark' ? '#0b1120' : '#f4f6f9';
    if (document.body) {
        document.body.classList.toggle('dark', mode === 'dark');
        document.body.style.backgroundColor = mode === 'dark' ? '#0b1120' : '#f4f6f9';
    }
})();
</script>
"""


# PENTING: Gradio 6.0 mengeksekusi config.js langsung di dalam <script> tag,
# sehingga WAJIB memakai IIFE (() => { ... })(); agar langsung dijalankan browser.
UI_ENHANCE_JS = """
(() => {
    const THEME_KEY = 'celeste_theme_mode';
    const EYE_SVG = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>';
    const EYE_OFF_SVG = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/><path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c6.5 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"/><path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3.5 7 10 7a9.74 9.74 0 0 0 5.39-1.61"/><line x1="2" x2="22" y1="2" y2="22"/></svg>';
    const SUN_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>';
    const MOON_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>';

    function getSavedTheme() {
        try {
            const saved = localStorage.getItem(THEME_KEY);
            if (saved === 'light' || saved === 'dark') return saved;
        } catch (e) {}
        return 'dark';
    }

    function updateThemeButtons(mode) {
        const isDark = mode === 'dark';
        document.querySelectorAll('[data-ci-theme-toggle]').forEach((btn) => {
            const iconEl = btn.querySelector('.ci-theme-icon');
            const labelEl = btn.querySelector('.ci-theme-label');
            const nextLabel = isDark ? 'Mode Terang' : 'Mode Gelap';
            const aria = isDark ? 'Beralih ke mode terang' : 'Beralih ke mode gelap';
            if (iconEl) iconEl.innerHTML = isDark ? SUN_SVG : MOON_SVG;
            if (labelEl) labelEl.textContent = nextLabel;
            btn.setAttribute('aria-label', aria);
            btn.setAttribute('title', aria);
            btn.setAttribute('aria-pressed', isDark ? 'true' : 'false');
        });
    }

    function applyTheme(mode) {
        const cleanMode = mode === 'light' ? 'light' : 'dark';
        const isDark = cleanMode === 'dark';
        const bg = isDark ? '#0b1120' : '#f4f6f9';

        document.documentElement.setAttribute('data-ci-theme', cleanMode);
        document.documentElement.style.colorScheme = cleanMode;
        document.documentElement.style.backgroundColor = bg;
        document.documentElement.classList.toggle('dark', isDark);

        if (document.body) {
            document.body.classList.toggle('dark', isDark);
            document.body.style.backgroundColor = bg;
        }

        document.querySelectorAll('.gradio-container').forEach((el) => {
            el.classList.toggle('dark', isDark);
        });

        updateThemeButtons(cleanMode);
    }

    function positionToggleButton(input, btn) {
        const parent = input.parentElement;
        if (!parent) return;
        const h = input.offsetHeight;
        if (h > 0) {
            btn.style.top = (input.offsetTop + h / 2) + 'px';
            btn.style.transform = 'translateY(-50%)';
        } else {
            btn.style.top = '50%';
            btn.style.transform = 'translateY(-50%)';
        }
    }

    function enhancePasswordInputs(root) {
        const scope = root || document;
        const inputs = scope.querySelectorAll('input[type="password"]:not([data-ci-pw-bound])');
        inputs.forEach((input) => {
            const parent = input.parentElement;
            if (!parent) return;

            input.setAttribute('data-ci-pw-bound', '1');
            input.classList.add('ci-pw-input');
            parent.classList.add('ci-pw-host');

            // Hindari duplikasi jika tombol sudah ada di parent yang sama
            let btn = parent.querySelector(':scope > .ci-pw-toggle');
            if (!btn) {
                btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'ci-pw-toggle';
                btn.setAttribute('aria-label', 'Tampilkan kata sandi');
                btn.setAttribute('title', 'Tampilkan kata sandi');
                btn.setAttribute('aria-pressed', 'false');
                btn.innerHTML = EYE_SVG;

                btn.addEventListener('mousedown', (e) => {
                    e.preventDefault();
                });

                btn.addEventListener('click', (e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    const isHidden = input.type === 'password';
                    input.type = isHidden ? 'text' : 'password';
                    const label = isHidden ? 'Sembunyikan kata sandi' : 'Tampilkan kata sandi';
                    btn.setAttribute('aria-label', label);
                    btn.setAttribute('title', label);
                    btn.setAttribute('aria-pressed', isHidden ? 'true' : 'false');
                    btn.innerHTML = isHidden ? EYE_OFF_SVG : EYE_SVG;
                    input.focus();
                });

                // Sisipkan sebagai sibling tepat setelah input (tanpa memindahkan node Svelte)
                input.insertAdjacentElement('afterend', btn);
            }

            positionToggleButton(input, btn);
        });

        // Perbarui posisi tombol untuk input yang baru muncul (mis. tab / accordion dibuka)
        scope.querySelectorAll('input[data-ci-pw-bound]').forEach((input) => {
            const parent = input.parentElement;
            if (!parent) return;
            const btn = parent.querySelector(':scope > .ci-pw-toggle');
            if (btn) positionToggleButton(input, btn);
        });
    }

    function decodeB64Utf8(b64) {
        try {
            const bin = atob(b64 || '');
            const bytes = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
            return new TextDecoder('utf-8').decode(bytes);
        } catch (err) {
            return '';
        }
    }

    async function copyToClipboard(text) {
        if (navigator.clipboard && window.isSecureContext) {
            try {
                await navigator.clipboard.writeText(text);
                return true;
            } catch (err) {}
        }
        try {
            const ta = document.createElement('textarea');
            ta.value = text;
            ta.style.position = 'fixed';
            ta.style.left = '-9999px';
            ta.style.opacity = '0';
            document.body.appendChild(ta);
            ta.focus();
            ta.select();
            const ok = document.execCommand('copy');
            document.body.removeChild(ta);
            return !!ok;
        } catch (err) {
            return false;
        }
    }

    function flashBtnLabel(btn, tempText, fallbackAttr) {
        if (!btn) return;
        const orig = btn.getAttribute('data-ci-orig-label')
            || btn.getAttribute(fallbackAttr)
            || btn.textContent
            || '';
        if (!btn.getAttribute('data-ci-orig-label')) {
            btn.setAttribute('data-ci-orig-label', orig);
        }
        if (btn.__ciFlashTimer) clearTimeout(btn.__ciFlashTimer);
        btn.textContent = tempText;
        btn.classList.add('is-copied');
        btn.__ciFlashTimer = setTimeout(() => {
            btn.textContent = orig;
            btn.classList.remove('is-copied');
            btn.__ciFlashTimer = null;
        }, 1800);
    }

    function syncTabScroll(tabNav) {
        if (!tabNav) return;
        const prevBtn = tabNav.__ciTabPrev;
        const nextBtn = tabNav.__ciTabNext;
        const maxScroll = tabNav.scrollWidth - tabNav.clientWidth;
        const canLeft = maxScroll > 6 && tabNav.scrollLeft > 4;
        const canRight = maxScroll > 6 && tabNav.scrollLeft < maxScroll - 4;
        tabNav.classList.toggle('ci-tabs-can-left', canLeft);
        tabNav.classList.toggle('ci-tabs-can-right', canRight);

        const topPx = tabNav.offsetTop || 0;
        const hPx = Math.max(30, (tabNav.offsetHeight || 40) - 2);
        [prevBtn, nextBtn].forEach((b) => {
            if (!b) return;
            b.style.top = topPx + 'px';
            b.style.height = hPx + 'px';
        });
        if (prevBtn) prevBtn.classList.toggle('is-visible', canLeft);
        if (nextBtn) nextBtn.classList.toggle('is-visible', canRight);
    }

    function enhanceTabBars(root) {
        const scope = root || document;
        scope.querySelectorAll('.gradio-container .tab-nav, .gradio-container [role="tablist"]').forEach((tabNav) => {
            const parent = tabNav.parentElement;
            if (!parent) return;
            parent.classList.add('ci-tabnav-host');

            if (!tabNav.getAttribute('data-ci-tabscroll-bound')) {
                tabNav.setAttribute('data-ci-tabscroll-bound', '1');

                const prevBtn = document.createElement('button');
                prevBtn.type = 'button';
                prevBtn.className = 'ci-tab-scroll-btn ci-tab-scroll-prev';
                prevBtn.setAttribute('aria-label', 'Geser tab ke kiri');
                prevBtn.setAttribute('title', 'Geser tab ke kiri');
                prevBtn.innerHTML = '&#8249;';
                prevBtn.addEventListener('click', (ev) => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    const step = Math.max(180, Math.round(tabNav.clientWidth * 0.55));
                    tabNav.scrollBy({ left: -step, behavior: 'smooth' });
                });

                const nextBtn = document.createElement('button');
                nextBtn.type = 'button';
                nextBtn.className = 'ci-tab-scroll-btn ci-tab-scroll-next';
                nextBtn.setAttribute('aria-label', 'Geser tab ke kanan');
                nextBtn.setAttribute('title', 'Geser tab ke kanan');
                nextBtn.innerHTML = '&#8250;';
                nextBtn.addEventListener('click', (ev) => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    const step = Math.max(180, Math.round(tabNav.clientWidth * 0.55));
                    tabNav.scrollBy({ left: step, behavior: 'smooth' });
                });

                // Sisipkan sebagai sibling agar tidak memindahkan node Svelte
                tabNav.insertAdjacentElement('afterend', nextBtn);
                tabNav.insertAdjacentElement('afterend', prevBtn);
                tabNav.__ciTabPrev = prevBtn;
                tabNav.__ciTabNext = nextBtn;

                tabNav.addEventListener('scroll', () => {
                    syncTabScroll(tabNav);
                }, { passive: true });
            }

            syncTabScroll(tabNav);
        });
    }

    function syncTableScroll(wrap) {
        if (!wrap) return;
        const maxScroll = wrap.scrollWidth - wrap.clientWidth;
        const hasOverflow = maxScroll > 6;
        const canLeft = hasOverflow && wrap.scrollLeft > 4;
        const canRight = hasOverflow && wrap.scrollLeft < maxScroll - 4;
        wrap.classList.toggle('ci-tbl-overflow', hasOverflow);
        wrap.classList.toggle('ci-tbl-can-left', canLeft);
        wrap.classList.toggle('ci-tbl-can-right', canRight);
        if (wrap.__ciHintEl) {
            wrap.__ciHintEl.classList.toggle('is-visible', hasOverflow);
        }
    }

    function enhanceScrollableTables(root) {
        const scope = root || document;
        const seen = new Set();
        scope.querySelectorAll('.cv-table-wrap, .ci-wide-table .table-wrap, .gradio-dataframe .table-wrap').forEach((wrap) => {
            if (seen.has(wrap)) return;
            seen.add(wrap);
            if (!wrap.getAttribute('data-ci-tblscroll-bound')) {
                wrap.setAttribute('data-ci-tblscroll-bound', '1');
                const parent = wrap.parentElement;
                if (parent && !wrap.__ciHintEl) {
                    const hint = document.createElement('div');
                    hint.className = 'ci-tbl-scroll-hint';
                    hint.setAttribute('aria-hidden', 'true');
                    hint.innerHTML = 'Geser tabel ke kanan untuk melihat kolom lainnya &rarr;';
                    wrap.insertAdjacentElement('beforebegin', hint);
                    wrap.__ciHintEl = hint;
                }
                wrap.addEventListener('scroll', () => {
                    syncTableScroll(wrap);
                }, { passive: true });
            }
            syncTableScroll(wrap);
        });
    }

    function applyAll() {
        applyTheme(getSavedTheme());
        enhancePasswordInputs(document);
        enhanceTabBars(document);
        enhanceScrollableTables(document);
    }

    window.__ciApplyEnhancements = applyAll;

    if (window.__ciUiEnhanced) {
        applyAll();
        return;
    }
    window.__ciUiEnhanced = true;

    // Event delegation: tombol Dark/Light, Copy, Download & auto-center Tab aktif
    document.addEventListener('click', async (e) => {
        const target = e.target && e.target.closest ? e.target : null;
        if (!target) return;

        const toggleBtn = target.closest('[data-ci-theme-toggle]');
        if (toggleBtn) {
            e.preventDefault();
            const current = document.documentElement.getAttribute('data-ci-theme') || getSavedTheme();
            const next = current === 'dark' ? 'light' : 'dark';
            try {
                localStorage.setItem(THEME_KEY, next);
            } catch (err) {}
            applyTheme(next);
            return;
        }

        const copyBtn = target.closest('[data-ci-copy], [data-ci-copy-b64]');
        if (copyBtn) {
            e.preventDefault();
            e.stopPropagation();
            const text = copyBtn.hasAttribute('data-ci-copy-b64')
                ? decodeB64Utf8(copyBtn.getAttribute('data-ci-copy-b64') || '')
                : (copyBtn.getAttribute('data-ci-copy') || '');
            if (!text) return;
            const ok = await copyToClipboard(text);
            flashBtnLabel(copyBtn, ok ? 'Tersalin!' : 'Gagal salin', 'data-ci-copy-label');
            return;
        }

        const dlBtn = target.closest('[data-ci-download-b64]');
        if (dlBtn) {
            e.preventDefault();
            e.stopPropagation();
            const content = decodeB64Utf8(dlBtn.getAttribute('data-ci-download-b64') || '');
            if (!content) return;
            const filename = dlBtn.getAttribute('data-ci-download-name') || 'celeste-export.txt';
            try {
                const blob = new Blob([content], { type: 'text/plain;charset=utf-8' });
                const url = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;
                a.download = filename;
                a.style.display = 'none';
                document.body.appendChild(a);
                a.click();
                document.body.removeChild(a);
                setTimeout(() => URL.revokeObjectURL(url), 1000);
                flashBtnLabel(dlBtn, 'Terunduh!', 'data-ci-download-label');
            } catch (err) {
                flashBtnLabel(dlBtn, 'Gagal unduh', 'data-ci-download-label');
            }
            return;
        }

        const tabBtn = target.closest('.gradio-container .tab-nav button, .gradio-container [role="tab"]');
        if (tabBtn) {
            setTimeout(() => {
                try {
                    tabBtn.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' });
                } catch (err) {}
                enhanceTabBars(document);
                enhanceScrollableTables(document);
            }, 90);
        }
    });

    // Sinkronisasi tema otomatis antar tab (/app & /bank)
    window.addEventListener('storage', (e) => {
        if (e.key === THEME_KEY && (e.newValue === 'light' || e.newValue === 'dark')) {
            applyTheme(e.newValue);
        }
    });

    window.addEventListener('resize', () => {
        enhancePasswordInputs(document);
        enhanceTabBars(document);
        enhanceScrollableTables(document);
    });

    applyAll();

    // Pantau perubahan DOM Svelte (tab baru, accordion dibuka, login/logout)
    let scheduled = false;
    function startObserver() {
        if (!document.body) return;
        const observer = new MutationObserver(() => {
            if (scheduled) return;
            scheduled = true;
            requestAnimationFrame(() => {
                scheduled = false;
                enhancePasswordInputs(document);
                enhanceTabBars(document);
                enhanceScrollableTables(document);
                updateThemeButtons(document.documentElement.getAttribute('data-ci-theme') || getSavedTheme());
            });
        });
        observer.observe(document.body, {
            childList: true,
            subtree: true,
            attributes: true,
            attributeFilter: ['class', 'style', 'hidden', 'aria-hidden'],
        });
    }

    if (document.body) {
        startObserver();
    } else {
        document.addEventListener('DOMContentLoaded', () => {
            applyAll();
            startObserver();
        });
    }

    // Fallback singkat selama hidrasi awal Svelte
    let tries = 0;
    const timer = setInterval(() => {
        tries += 1;
        applyAll();
        if (tries >= 12) clearInterval(timer);
    }, 300);
})();
"""


def _build_adaptive_theme(
    primary_hue,
    light_accent: str,
    light_accent_hover: str,
    light_accent_soft: str,
    light_accent_text: str,
    dark_accent: str,
    dark_accent_hover: str,
    dark_accent_soft: str,
    dark_accent_text: str,
):
    """
    Bangun tema Gradio adaptif dengan token Light Mode dan Dark Mode terpisah
    sehingga kedua mode sama-sama tajam, bersih, dan nyaman dilihat.
    """
    font_sans = [
        gr.themes.GoogleFont("Plus Jakarta Sans"),
        gr.themes.GoogleFont("Inter"),
        "ui-sans-serif",
        "system-ui",
        "-apple-system",
        "Segoe UI",
        "sans-serif",
    ]
    font_mono = [
        gr.themes.GoogleFont("JetBrains Mono"),
        "ui-monospace",
        "SFMono-Regular",
        "Consolas",
        "monospace",
    ]

    theme = gr.themes.Base(
        primary_hue=primary_hue,
        secondary_hue=gr.themes.colors.slate,
        neutral_hue=gr.themes.colors.slate,
        radius_size=gr.themes.sizes.radius_md,
        spacing_size=gr.themes.sizes.spacing_md,
        text_size=gr.themes.sizes.text_md,
        font=font_sans,
        font_mono=font_mono,
    )

    desired_tokens = {
        # Canvas & teks utama
        "body_background_fill": "#f4f6f9",
        "body_background_fill_dark": "#0b1120",
        "body_text_color": "#0f172a",
        "body_text_color_dark": "#f1f5f9",
        "body_text_color_subdued": "#475569",
        "body_text_color_subdued_dark": "#94a3b8",
        # Permukaan komponen
        "background_fill_primary": "#ffffff",
        "background_fill_primary_dark": "#111827",
        "background_fill_secondary": "#f8fafc",
        "background_fill_secondary_dark": "#0f172a",
        "border_color_primary": "#cbd5e1",
        "border_color_primary_dark": "#263348",
        "border_color_accent": light_accent,
        "border_color_accent_dark": dark_accent,
        "border_color_accent_subdued": light_accent_soft,
        "border_color_accent_subdued_dark": dark_accent_soft,
        "color_accent": light_accent,
        "color_accent_soft": light_accent_soft,
        "color_accent_soft_dark": dark_accent_soft,
        # Blok & kartu
        "block_background_fill": "#ffffff",
        "block_background_fill_dark": "#111827",
        "block_border_color": "#e2e8f0",
        "block_border_color_dark": "#1e293b",
        "block_border_width": "1px",
        "block_label_background_fill": "#f8fafc",
        "block_label_background_fill_dark": "#162033",
        "block_label_border_color": "#e2e8f0",
        "block_label_border_color_dark": "#263348",
        "block_label_text_color": "#334155",
        "block_label_text_color_dark": "#cbd5e1",
        "block_title_text_color": "#0f172a",
        "block_title_text_color_dark": "#f1f5f9",
        "block_info_text_color": "#64748b",
        "block_info_text_color_dark": "#94a3b8",
        "panel_background_fill": "#f8fafc",
        "panel_background_fill_dark": "#0f172a",
        "panel_border_color": "#e2e8f0",
        "panel_border_color_dark": "#1e293b",
        # Form input
        "input_background_fill": "#ffffff",
        "input_background_fill_dark": "#0f172a",
        "input_background_fill_focus": "#ffffff",
        "input_background_fill_focus_dark": "#0f172a",
        "input_border_color": "#cbd5e1",
        "input_border_color_dark": "#334155",
        "input_border_color_focus": light_accent,
        "input_border_color_focus_dark": dark_accent,
        "input_border_width": "1px",
        "input_placeholder_color": "#94a3b8",
        "input_placeholder_color_dark": "#64748b",
        # Checkbox & Radio
        "checkbox_background_color": "#ffffff",
        "checkbox_background_color_dark": "#0f172a",
        "checkbox_background_color_hover": "#f8fafc",
        "checkbox_background_color_hover_dark": "#1e293b",
        "checkbox_background_color_selected": light_accent,
        "checkbox_background_color_selected_dark": dark_accent,
        "checkbox_border_color": "#94a3b8",
        "checkbox_border_color_dark": "#475569",
        "checkbox_border_color_focus": light_accent,
        "checkbox_border_color_focus_dark": dark_accent,
        "checkbox_border_color_selected": light_accent,
        "checkbox_border_color_selected_dark": dark_accent,
        "checkbox_label_background_fill": "#f8fafc",
        "checkbox_label_background_fill_dark": "#0f172a",
        "checkbox_label_background_fill_hover": "#f1f5f9",
        "checkbox_label_background_fill_hover_dark": "#1e293b",
        "checkbox_label_background_fill_selected": light_accent_soft,
        "checkbox_label_background_fill_selected_dark": dark_accent_soft,
        "checkbox_label_border_color": "#cbd5e1",
        "checkbox_label_border_color_dark": "#263348",
        "checkbox_label_border_color_selected": light_accent,
        "checkbox_label_border_color_selected_dark": dark_accent,
        "checkbox_label_text_color": "#1e293b",
        "checkbox_label_text_color_dark": "#e2e8f0",
        "checkbox_label_text_color_selected": light_accent_text,
        "checkbox_label_text_color_selected_dark": dark_accent_text,
        # Slider
        "slider_color": light_accent,
        "slider_color_dark": dark_accent,
        # Tabel Dataframe
        "table_even_background_fill": "#ffffff",
        "table_even_background_fill_dark": "#111827",
        "table_odd_background_fill": "#f8fafc",
        "table_odd_background_fill_dark": "#0f172a",
        "table_border_color": "#e2e8f0",
        "table_border_color_dark": "#1e293b",
        "table_row_focus": light_accent_soft,
        "table_row_focus_dark": dark_accent_soft,
        # Tombol utama & sekunder
        "button_primary_background_fill": light_accent,
        "button_primary_background_fill_dark": dark_accent,
        "button_primary_background_fill_hover": light_accent_hover,
        "button_primary_background_fill_hover_dark": dark_accent_hover,
        "button_primary_border_color": light_accent,
        "button_primary_border_color_dark": dark_accent,
        "button_primary_text_color": "#ffffff",
        "button_primary_text_color_dark": "#ffffff",
        "button_secondary_background_fill": "#ffffff",
        "button_secondary_background_fill_dark": "#1e293b",
        "button_secondary_background_fill_hover": "#f1f5f9",
        "button_secondary_background_fill_hover_dark": "#263348",
        "button_secondary_border_color": "#cbd5e1",
        "button_secondary_border_color_dark": "#334155",
        "button_secondary_text_color": "#0f172a",
        "button_secondary_text_color_dark": "#e2e8f0",
        # Tautan
        "link_text_color": light_accent,
        "link_text_color_dark": dark_accent_text,
        "link_text_color_active": light_accent_hover,
        "link_text_color_active_dark": dark_accent_hover,
        "link_text_color_hover": light_accent_hover,
        "link_text_color_hover_dark": "#ffffff",
        "link_text_color_visited": light_accent,
        "link_text_color_visited_dark": dark_accent_text,
    }

    valid_params = set(inspect.signature(theme.set).parameters.keys())
    filtered_tokens = {k: v for k, v in desired_tokens.items() if k in valid_params}
    return theme.set(**filtered_tokens)


APP_THEME = _build_adaptive_theme(
    primary_hue=gr.themes.colors.blue,
    light_accent="#1d4ed8",
    light_accent_hover="#1e40af",
    light_accent_soft="#eff6ff",
    light_accent_text="#1e3a8a",
    dark_accent="#2563eb",
    dark_accent_hover="#3b82f6",
    dark_accent_soft="rgba(59, 130, 246, 0.16)",
    dark_accent_text="#93c5fd",
)

BANK_THEME = _build_adaptive_theme(
    primary_hue=gr.themes.colors.teal,
    light_accent="#0f766e",
    light_accent_hover="#115e59",
    light_accent_soft="#f0fdfa",
    light_accent_text="#134e4a",
    dark_accent="#0d9488",
    dark_accent_hover="#14b8a6",
    dark_accent_soft="rgba(20, 184, 166, 0.16)",
    dark_accent_text="#5eead4",
)

WORK_THEME = _build_adaptive_theme(
    primary_hue=gr.themes.colors.amber,
    light_accent="#b45309",
    light_accent_hover="#92400e",
    light_accent_soft="#fffbeb",
    light_accent_text="#78350f",
    dark_accent="#d97706",
    dark_accent_hover="#f59e0b",
    dark_accent_soft="rgba(245, 158, 11, 0.16)",
    dark_accent_text="#fcd34d",
)


SHARED_BASE_CSS = """
/* ─── LIGHT MODE TOKENS ───────────────────────────────────── */
:root,
html[data-ci-theme="light"],
html[data-ci-theme="light"] .gradio-container {
    color-scheme: light !important;
    --ci-bg: #f4f6f9;
    --ci-bg-glow-1: rgba(29, 78, 216, 0.05);
    --ci-bg-glow-2: rgba(99, 102, 241, 0.04);
    --ci-topbar-bg: rgba(255, 255, 255, 0.90);
    --ci-surface: #ffffff;
    --ci-surface-subtle: #f8fafc;
    --ci-surface-elevated: #f8fafc;
    --ci-surface-muted: #f1f5f9;
    --ci-surface-hover: #f1f5f9;
    --ci-input-bg: #ffffff;
    --ci-input-border: #cbd5e1;
    --ci-placeholder: #94a3b8;
    --ci-border: #e2e8f0;
    --ci-border-strong: #cbd5e1;
    --ci-text: #0f172a;
    --ci-text-heading: #0f172a;
    --ci-text-secondary: #334155;
    --ci-text-muted: #64748b;
    --ci-btn-sec-bg: #ffffff;
    --ci-btn-sec-hover: #f1f5f9;
    --ci-btn-sec-border: #cbd5e1;
    --ci-btn-sec-text: #0f172a;
    --ci-scroll-track: #f1f5f9;
    --ci-scroll-thumb: #cbd5e1;
    --ci-scroll-thumb-hover: #94a3b8;
    --ci-tab-hover-bg: rgba(15, 23, 42, 0.04);
    --ci-tab-active-bg: #ffffff;
    --ci-row-hover: rgba(15, 23, 42, 0.03);
    --ci-track-bg: #e2e8f0;
    --ci-success-bg: #ecfdf5;
    --ci-success-border: #a7f3d0;
    --ci-success-text: #065f46;
    --ci-warn-bg: #fffbeb;
    --ci-warn-border: #fde68a;
    --ci-warn-text: #92400e;
    --ci-warn-strong: #78350f;
    --ci-danger-bg: #fef2f2;
    --ci-danger-border: #fecaca;
    --ci-danger-text: #b91c1c;
    --ci-purple-bg: #f5f3ff;
    --ci-purple-border: #ddd6fe;
    --ci-purple-text: #6d28d9;
    --ci-pw-hover-bg: rgba(15, 23, 42, 0.07);
    --ci-radius-sm: 8px;
    --ci-radius-md: 12px;
    --ci-radius-lg: 16px;
    --ci-shadow-sm: 0 1px 3px rgba(15, 23, 42, 0.06);
    --ci-shadow-md: 0 10px 28px rgba(15, 23, 42, 0.08);
    --ci-shadow-pop: 0 12px 28px rgba(15, 23, 42, 0.12);
    --ci-plan-featured-bg: linear-gradient(180deg, rgba(29, 78, 216, 0.05) 0%, #ffffff 42%);
    --ci-plan-ultra-bg: linear-gradient(180deg, rgba(109, 40, 217, 0.05) 0%, #ffffff 42%);
    --ci-plan-featured-border: #1d4ed8;
    --ci-plan-ultra-border: #6d28d9;
    --ci-otp-code-bg: #f8fafc;
    --ci-otp-code-border: #94a3b8;
    --ci-otp-code-text: #0f172a;
    --ci-job-reward: #047857;
}

/* ─── DARK MODE TOKENS ────────────────────────────────────── */
html[data-ci-theme="dark"],
html[data-ci-theme="dark"] .gradio-container {
    color-scheme: dark !important;
    --ci-bg: #0b1120;
    --ci-topbar-bg: rgba(17, 24, 39, 0.88);
    --ci-surface: #111827;
    --ci-surface-subtle: #0f172a;
    --ci-surface-elevated: #162033;
    --ci-surface-muted: #1e293b;
    --ci-surface-hover: #263348;
    --ci-input-bg: #0f172a;
    --ci-input-border: #334155;
    --ci-placeholder: #64748b;
    --ci-border: #1e293b;
    --ci-border-strong: #334155;
    --ci-text: #f1f5f9;
    --ci-text-heading: #f8fafc;
    --ci-text-secondary: #cbd5e1;
    --ci-text-muted: #94a3b8;
    --ci-btn-sec-bg: #1e293b;
    --ci-btn-sec-hover: #263348;
    --ci-btn-sec-border: #334155;
    --ci-btn-sec-text: #e2e8f0;
    --ci-scroll-track: #0b1120;
    --ci-scroll-thumb: #334155;
    --ci-scroll-thumb-hover: #475569;
    --ci-tab-hover-bg: rgba(148, 163, 184, 0.08);
    --ci-tab-active-bg: rgba(17, 24, 39, 0.85);
    --ci-row-hover: rgba(148, 163, 184, 0.06);
    --ci-track-bg: #1e293b;
    --ci-success-bg: rgba(16, 185, 129, 0.14);
    --ci-success-border: rgba(16, 185, 129, 0.35);
    --ci-success-text: #6ee7b7;
    --ci-warn-bg: rgba(245, 158, 11, 0.11);
    --ci-warn-border: rgba(245, 158, 11, 0.32);
    --ci-warn-text: #fde68a;
    --ci-warn-strong: #fef3c7;
    --ci-danger-bg: rgba(239, 68, 68, 0.14);
    --ci-danger-border: rgba(239, 68, 68, 0.35);
    --ci-danger-text: #fca5a5;
    --ci-purple-bg: rgba(139, 92, 246, 0.16);
    --ci-purple-border: rgba(139, 92, 246, 0.36);
    --ci-purple-text: #c4b5fd;
    --ci-pw-hover-bg: rgba(148, 163, 184, 0.16);
    --ci-shadow-sm: 0 2px 8px rgba(0, 0, 0, 0.28);
    --ci-shadow-md: 0 12px 32px rgba(0, 0, 0, 0.42);
    --ci-shadow-pop: 0 14px 32px rgba(0, 0, 0, 0.48);
    --ci-plan-featured-bg: linear-gradient(180deg, rgba(37, 99, 235, 0.11) 0%, #111827 42%);
    --ci-plan-ultra-bg: linear-gradient(180deg, rgba(139, 92, 246, 0.11) 0%, #111827 42%);
    --ci-plan-featured-border: #3b82f6;
    --ci-plan-ultra-border: #8b5cf6;
    --ci-otp-code-bg: #0b1120;
    --ci-otp-code-border: rgba(20, 184, 166, 0.55);
    --ci-otp-code-text: #5eead4;
    --ci-job-reward: #34d399;
}

html, body {
    box-sizing: border-box;
    max-width: 100%;
    background-color: var(--ci-bg) !important;
    background-image:
        radial-gradient(circle at 12% 0%, var(--ci-bg-glow-1), transparent 36%),
        radial-gradient(circle at 88% 4%, var(--ci-bg-glow-2), transparent 34%) !important;
    background-attachment: fixed !important;
    color: var(--ci-text) !important;
    -webkit-font-smoothing: antialiased;
    -moz-osx-font-smoothing: grayscale;
    scrollbar-color: var(--ci-scroll-thumb) var(--ci-scroll-track);
    transition: background-color 0.2s ease, color 0.2s ease;
}

gradio-app {
    display: block;
    width: 100%;
    max-width: 100%;
    min-width: 0;
    box-sizing: border-box;
}

.gradio-container {
    width: 100% !important;
    max-width: 1280px !important;
    min-width: 0 !important;
    box-sizing: border-box !important;
    margin: 0 auto !important;
    padding: 20px 24px 48px 24px !important;
    background: transparent !important;
    color: var(--ci-text) !important;
}

/* Scrollbar */
::-webkit-scrollbar { width: 8px; height: 8px; }
::-webkit-scrollbar-track { background: var(--ci-scroll-track); }
::-webkit-scrollbar-thumb { background: var(--ci-scroll-thumb); border-radius: 999px; }
::-webkit-scrollbar-thumb:hover { background: var(--ci-scroll-thumb-hover); }

/* Sembunyikan footer bawaan Gradio */
footer, .gradio-container footer, .built-with {
    display: none !important;
}

/* Tipografi & Markdown */
.gradio-container {
    color: var(--ci-text);
    overflow-x: clip !important;
}

:where(.gradio-container) p,
:where(.gradio-container) li,
:where(.gradio-container) span,
:where(.gradio-container) label {
    color: var(--ci-text);
}

.prose, .markdown-text, .md {
    color: var(--ci-text) !important;
    font-size: 0.935rem;
    line-height: 1.6;
}

.prose h1, .prose h2, .prose h3, .prose h4 {
    color: var(--ci-text-heading) !important;
    font-weight: 700 !important;
    letter-spacing: -0.02em;
    margin-top: 0.25rem !important;
    margin-bottom: 0.5rem !important;
}

.prose p {
    color: var(--ci-text-secondary) !important;
    margin-bottom: 0.45rem !important;
}

.prose strong, .prose b {
    color: var(--ci-text-heading) !important;
    font-weight: 650;
}

.prose code {
    background: var(--ci-surface-muted) !important;
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-border-strong) !important;
    border-radius: 6px !important;
    padding: 2px 6px !important;
    font-size: 0.84em !important;
    font-weight: 600;
}

/* Top Navigation Bar */
.ci-topbar {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 16px;
    flex-wrap: wrap;
    background: var(--ci-topbar-bg);
    backdrop-filter: blur(10px);
    -webkit-backdrop-filter: blur(10px);
    border: 1px solid var(--ci-border-strong);
    border-radius: var(--ci-radius-lg);
    padding: 16px 24px;
    margin-bottom: 16px;
    box-shadow: var(--ci-shadow-sm);
    transition: background-color 0.2s ease, border-color 0.2s ease;
}

.ci-brand-group {
    display: flex;
    flex-direction: column;
    gap: 3px;
}

.ci-brand-row {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
}

.ci-brand-name {
    font-size: 1.25rem;
    font-weight: 800;
    letter-spacing: -0.02em;
    color: var(--ci-text-heading) !important;
    line-height: 1.2;
}

.ci-brand-tag {
    display: inline-flex;
    align-items: center;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.05em;
    text-transform: uppercase;
    white-space: nowrap;
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}

.ci-brand-sub {
    font-size: 0.85rem;
    color: var(--ci-text-muted) !important;
    margin: 0 !important;
}

.ci-nav-actions {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
}

/* Theme Toggle Button */
.ci-theme-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 7px;
    padding: 8px 14px;
    border-radius: var(--ci-radius-sm);
    background: var(--ci-btn-sec-bg);
    color: var(--ci-btn-sec-text) !important;
    border: 1px solid var(--ci-btn-sec-border);
    font-family: inherit;
    font-size: 0.84rem;
    font-weight: 600;
    line-height: 1.2;
    cursor: pointer;
    box-shadow: var(--ci-shadow-sm);
    transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
    white-space: nowrap;
}

.ci-theme-btn:hover {
    background: var(--ci-btn-sec-hover);
    border-color: var(--ci-accent);
}

.ci-theme-icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--ci-accent-text) !important;
}

.ci-theme-icon svg {
    display: block;
}

.ci-theme-label {
    color: var(--ci-btn-sec-text) !important;
}

.ci-nav-link {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: 9px 16px;
    border-radius: var(--ci-radius-sm);
    background: var(--ci-accent);
    color: #ffffff !important;
    text-decoration: none !important;
    font-size: 0.85rem;
    font-weight: 600;
    letter-spacing: -0.01em;
    border: 1px solid var(--ci-accent);
    transition: background-color 0.15s ease, border-color 0.15s ease;
    white-space: nowrap;
}

.ci-nav-link:hover {
    background: var(--ci-accent-hover);
    border-color: var(--ci-accent-hover);
    color: #ffffff !important;
}

.ci-nav-link-outline {
    background: var(--ci-btn-sec-bg);
    color: var(--ci-btn-sec-text) !important;
    border: 1px solid var(--ci-btn-sec-border);
}

.ci-nav-link-outline:hover {
    background: var(--ci-btn-sec-hover);
    border-color: var(--ci-accent);
    color: var(--ci-text-heading) !important;
}

/* Notice / Alert Banner */
.ci-notice-banner {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 14px;
    flex-wrap: wrap;
    background: var(--ci-warn-bg);
    border: 1px solid var(--ci-warn-border);
    border-left: 4px solid #d97706;
    border-radius: var(--ci-radius-md);
    padding: 12px 18px;
    margin: 6px 0 16px 0;
}

.ci-notice-banner-text {
    font-size: 0.84rem;
    line-height: 1.5;
    color: var(--ci-warn-text) !important;
    font-weight: 500;
}

.ci-notice-banner-text strong {
    color: var(--ci-warn-strong) !important;
    font-weight: 700;
    letter-spacing: 0.02em;
}

/* Auth Card */
.ci-auth-wrapper {
    max-width: 460px !important;
    width: 100% !important;
    margin: 28px auto 44px auto !important;
    background: var(--ci-surface) !important;
    border: 1px solid var(--ci-border-strong) !important;
    border-radius: var(--ci-radius-lg) !important;
    padding: 28px 30px !important;
    box-shadow: var(--ci-shadow-md) !important;
}

.ci-auth-header {
    margin-bottom: 14px;
    padding-bottom: 12px;
    border-bottom: 1px solid var(--ci-border);
}

.ci-auth-title {
    font-size: 1.22rem;
    font-weight: 700;
    color: var(--ci-text-heading) !important;
    margin: 0 0 4px 0;
    letter-spacing: -0.02em;
}

.ci-auth-subtitle {
    font-size: 0.86rem;
    color: var(--ci-text-muted) !important;
    margin: 0;
}

/* Workspace Account Toolbar */
.ci-account-bar {
    display: flex !important;
    background: var(--ci-surface) !important;
    border: 1px solid var(--ci-border-strong) !important;
    border-radius: var(--ci-radius-md) !important;
    padding: 12px 18px !important;
    margin-bottom: 14px !important;
    align-items: center !important;
    height: auto !important;
    min-height: 0 !important;
    gap: 10px !important;
    flex-wrap: wrap !important;
    box-shadow: var(--ci-shadow-sm) !important;
}

.ci-account-bar.equal-height {
    align-items: center !important;
}

.ci-account-bar > * {
    height: auto !important;
    min-height: 0 !important;
    align-self: center !important;
}

.ci-account-bar .prose,
.ci-account-bar .prose p {
    margin: 0 !important;
    min-height: 0 !important;
    height: auto !important;
}

.ci-account-bar .prose code,
.ci-account-bar code {
    white-space: nowrap !important;
    word-break: normal !important;
    overflow-wrap: normal !important;
}

.ci-account-bar > .gradio-dropdown,
.ci-account-bar .wrap {
    min-width: 175px;
}

/* Inline Add Account Panel */
.ci-add-account-panel {
    margin-bottom: 16px !important;
    border-left: 4px solid var(--ci-accent) !important;
    padding: 16px 20px !important;
    background: var(--ci-surface) !important;
}

.ci-add-account-panel h4 {
    margin-top: 0 !important;
    margin-bottom: 4px !important;
}

/* Surface Cards */
.ci-card {
    background: var(--ci-surface) !important;
    border: 1px solid var(--ci-border-strong) !important;
    border-radius: var(--ci-radius-md) !important;
    padding: 18px 20px !important;
    box-shadow: var(--ci-shadow-sm) !important;
    overflow: visible !important;
}

.ci-subtle-box {
    background: var(--ci-surface-subtle) !important;
    border: 1px solid var(--ci-border-strong) !important;
    border-radius: var(--ci-radius-sm) !important;
    padding: 12px 14px !important;
}

/* Badges / Status Pills */
.ci-pill {
    display: inline-flex;
    align-items: center;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    line-height: 1.4;
}

.ci-pill-neutral {
    background: var(--ci-surface-muted);
    color: var(--ci-text-secondary) !important;
    border: 1px solid var(--ci-border-strong);
}

.ci-pill-primary {
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}

.ci-pill-purple {
    background: var(--ci-purple-bg);
    color: var(--ci-purple-text) !important;
    border: 1px solid var(--ci-purple-border);
}

.ci-pill-success {
    background: var(--ci-success-bg);
    color: var(--ci-success-text) !important;
    border: 1px solid var(--ci-success-border);
}

.ci-pill-warn {
    background: var(--ci-warn-bg);
    color: var(--ci-warn-text) !important;
    border: 1px solid var(--ci-warn-border);
}

.ci-pill-danger {
    background: var(--ci-danger-bg);
    color: var(--ci-danger-text) !important;
    border: 1px solid var(--ci-danger-border);
}

/* Form Controls & Inputs */
.gradio-container input[type="text"],
.gradio-container input[type="password"],
.gradio-container input[type="email"],
.gradio-container input[type="number"],
.gradio-container textarea,
.gradio-container select {
    background-color: var(--ci-input-bg) !important;
    color: var(--ci-text) !important;
    border-color: var(--ci-input-border) !important;
    border-radius: var(--ci-radius-sm) !important;
    font-size: 0.92rem !important;
}

.gradio-container input::placeholder,
.gradio-container textarea::placeholder {
    color: var(--ci-placeholder) !important;
}

.gradio-container input:focus,
.gradio-container textarea:focus,
.gradio-container select:focus {
    border-color: var(--ci-accent) !important;
    box-shadow: 0 0 0 3px var(--ci-accent-ring) !important;
    outline: none !important;
}

/* Autofill dark/light sync */
.gradio-container input:-webkit-autofill,
.gradio-container input:-webkit-autofill:hover,
.gradio-container input:-webkit-autofill:focus {
    -webkit-text-fill-color: var(--ci-text) !important;
    -webkit-box-shadow: 0 0 0 1000px var(--ci-input-bg) inset !important;
    transition: background-color 5000s ease-in-out 0s !important;
}

.gradio-container label > span,
.gradio-container .label-wrap span {
    color: var(--ci-text-secondary) !important;
    font-weight: 600 !important;
    font-size: 0.86rem !important;
}

/* Password Show/Hide Toggle */
.gradio-container input[type="password"]::-ms-reveal,
.gradio-container input[type="password"]::-ms-clear {
    display: none !important;
}

.ci-pw-host {
    position: relative !important;
}

.ci-pw-input {
    padding-right: 44px !important;
}

.ci-pw-toggle {
    position: absolute !important;
    right: 8px !important;
    top: 50%;
    transform: translateY(-50%);
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    width: 30px !important;
    height: 30px !important;
    min-width: 30px !important;
    min-height: 30px !important;
    flex: none !important;
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: 1px solid transparent !important;
    border-radius: 6px !important;
    color: var(--ci-text-muted) !important;
    cursor: pointer !important;
    box-shadow: none !important;
    opacity: 1 !important;
    visibility: visible !important;
    pointer-events: auto !important;
    z-index: 20 !important;
    transition: color 0.15s ease, background-color 0.15s ease !important;
}

.ci-pw-toggle:hover {
    color: var(--ci-text-heading) !important;
    background: var(--ci-pw-hover-bg) !important;
    border-color: transparent !important;
}

.ci-pw-toggle:focus-visible {
    outline: none !important;
    border-color: var(--ci-accent) !important;
    color: var(--ci-text-heading) !important;
}

.ci-pw-toggle svg {
    pointer-events: none;
    display: block;
}

/* Dropdown menu list */
.gradio-container ul.options,
.gradio-container .options {
    background: var(--ci-surface) !important;
    border: 1px solid var(--ci-border-strong) !important;
    box-shadow: var(--ci-shadow-pop) !important;
    z-index: 60 !important;
}

.gradio-container ul.options li.item,
.gradio-container .options .item {
    color: var(--ci-text) !important;
    background: var(--ci-surface) !important;
}

.gradio-container ul.options li.item:hover,
.gradio-container ul.options li.item.selected,
.gradio-container .options .item:hover,
.gradio-container .options .item.selected {
    background: var(--ci-accent-soft) !important;
    color: var(--ci-accent-text) !important;
}

/* Buttons */
.gradio-container button {
    font-weight: 600 !important;
    letter-spacing: -0.01em !important;
    border-radius: var(--ci-radius-sm) !important;
    transition: background-color 0.15s ease, border-color 0.15s ease, box-shadow 0.15s ease !important;
}

.gradio-container button.primary {
    background: var(--ci-accent) !important;
    border-color: var(--ci-accent) !important;
    color: #ffffff !important;
    box-shadow: var(--ci-shadow-sm) !important;
}

.gradio-container button.primary:hover {
    background: var(--ci-accent-hover) !important;
    border-color: var(--ci-accent-hover) !important;
}

.gradio-container button.secondary,
.gradio-container button.lg.secondary {
    background: var(--ci-btn-sec-bg) !important;
    border-color: var(--ci-btn-sec-border) !important;
    color: var(--ci-btn-sec-text) !important;
}

.gradio-container button.secondary:hover,
.gradio-container button.lg.secondary:hover {
    background: var(--ci-btn-sec-hover) !important;
    border-color: var(--ci-border-strong) !important;
    color: var(--ci-text-heading) !important;
}

.gradio-container button.stop,
.gradio-container button.lg.stop {
    background: var(--ci-danger-bg) !important;
    border: 1px solid var(--ci-danger-border) !important;
    color: var(--ci-danger-text) !important;
}

.gradio-container button.stop:hover:not(:disabled),
.gradio-container button.lg.stop:hover:not(:disabled) {
    background: #dc2626 !important;
    border-color: #dc2626 !important;
    color: #ffffff !important;
}

html[data-ci-theme="dark"] .gradio-container button.stop:hover:not(:disabled),
html[data-ci-theme="dark"] .gradio-container button.lg.stop:hover:not(:disabled) {
    background: #ef4444 !important;
    border-color: #ef4444 !important;
    color: #ffffff !important;
}

.gradio-container button:disabled,
.gradio-container button[disabled] {
    opacity: 0.55 !important;
    cursor: not-allowed !important;
}

/* Semantic Status Alert Boxes */
.ci-status-box {
    padding: 10px 14px;
    border-radius: var(--ci-radius-sm);
    font-size: 0.86rem;
    line-height: 1.5;
    border: 1px solid var(--ci-border-strong);
    margin: 6px 0;
    word-break: break-word;
}
.ci-status-box strong { font-weight: 700; color: inherit !important; }
.ci-status-box code {
    font-size: 0.82em;
    padding: 1px 5px;
    border-radius: 5px;
    background: rgba(148, 163, 184, 0.18);
    border: 1px solid rgba(148, 163, 184, 0.3);
    color: inherit !important;
}
.ci-status-success {
    background: var(--ci-success-bg);
    border-color: var(--ci-success-border);
    color: var(--ci-success-text) !important;
}
.ci-status-warn {
    background: var(--ci-warn-bg);
    border-color: var(--ci-warn-border);
    color: var(--ci-warn-text) !important;
}
.ci-status-danger {
    background: var(--ci-danger-bg);
    border-color: var(--ci-danger-border);
    color: var(--ci-danger-text) !important;
}
.ci-status-info {
    background: var(--ci-accent-soft);
    border-color: var(--ci-accent-border);
    color: var(--ci-accent-text) !important;
}

.ci-confirm-check {
    margin: 4px 0 6px 0 !important;
    padding: 8px 12px !important;
    border-radius: var(--ci-radius-sm) !important;
    background: var(--ci-surface-subtle) !important;
    border: 1px dashed var(--ci-border-strong) !important;
}

/* Shared Empty State */
.ci-empty-state {
    background: var(--ci-surface-subtle);
    border: 1px dashed var(--ci-border-strong);
    border-radius: var(--ci-radius-md);
    padding: 20px 18px;
    text-align: center;
    margin: 8px 0;
}
.ci-empty-title {
    font-size: 0.92rem;
    font-weight: 700;
    color: var(--ci-text-heading) !important;
    margin-bottom: 4px;
}
.ci-empty-sub {
    font-size: 0.82rem;
    color: var(--ci-text-muted) !important;
    line-height: 1.5;
    max-width: 520px;
    margin: 0 auto;
}

/* Copy & Client-Side Download Utilities */
.ci-copy-row {
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
}
.ci-copy-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    border: 1px solid var(--ci-border-strong);
    background: var(--ci-btn-sec-bg);
    color: var(--ci-btn-sec-text) !important;
    font-size: 0.78rem;
    font-weight: 700;
    line-height: 1.2;
    padding: 5px 11px;
    border-radius: 7px;
    cursor: pointer;
    transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
    white-space: nowrap;
}
.ci-copy-btn:hover {
    border-color: var(--ci-accent);
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
}
.ci-copy-btn.is-copied {
    background: var(--ci-success-bg) !important;
    border-color: var(--ci-success-border) !important;
    color: var(--ci-success-text) !important;
}
.ci-copy-btn-on-dark {
    background: rgba(255, 255, 255, 0.14);
    border: 1px solid rgba(255, 255, 255, 0.34);
    color: #f8fafc !important;
}
.ci-copy-btn-on-dark:hover {
    background: rgba(255, 255, 255, 0.24);
    border-color: rgba(255, 255, 255, 0.56);
    color: #ffffff !important;
}
.ci-copy-btn-on-dark.is-copied {
    background: rgba(16, 185, 129, 0.28) !important;
    border-color: rgba(110, 231, 183, 0.78) !important;
    color: #ecfdf5 !important;
}

/* Tabs Navigation & Scroll Affordance */
.ci-tabnav-host {
    position: relative !important;
}
.gradio-container .tab-nav,
.gradio-container [role="tablist"] {
    border-bottom: 1px solid var(--ci-border-strong) !important;
    gap: 4px !important;
    overflow-x: auto !important;
    scroll-behavior: smooth;
    scrollbar-width: thin;
    padding-bottom: 0 !important;
    margin-bottom: 16px !important;
    background: transparent !important;
    transition: padding-left 0.15s ease, padding-right 0.15s ease;
}
.gradio-container .tab-nav.ci-tabs-can-left,
.gradio-container [role="tablist"].ci-tabs-can-left {
    padding-left: 36px !important;
    -webkit-mask-image: linear-gradient(to right, transparent 0, #000 34px, #000 100%);
    mask-image: linear-gradient(to right, transparent 0, #000 34px, #000 100%);
}
.gradio-container .tab-nav.ci-tabs-can-right,
.gradio-container [role="tablist"].ci-tabs-can-right {
    padding-right: 36px !important;
    -webkit-mask-image: linear-gradient(to left, transparent 0, #000 34px, #000 100%);
    mask-image: linear-gradient(to left, transparent 0, #000 34px, #000 100%);
}
.gradio-container .tab-nav.ci-tabs-can-left.ci-tabs-can-right,
.gradio-container [role="tablist"].ci-tabs-can-left.ci-tabs-can-right {
    -webkit-mask-image: linear-gradient(to right, transparent 0, #000 34px, #000 calc(100% - 34px), transparent 100%);
    mask-image: linear-gradient(to right, transparent 0, #000 34px, #000 calc(100% - 34px), transparent 100%);
}
.ci-tab-scroll-btn {
    position: absolute;
    z-index: 8;
    width: 30px;
    display: none;
    align-items: center;
    justify-content: center;
    border: 1px solid var(--ci-border-strong);
    background: var(--ci-surface);
    color: var(--ci-text-heading) !important;
    font-size: 1.2rem;
    font-weight: 800;
    line-height: 1;
    cursor: pointer;
    border-radius: 8px;
    box-shadow: var(--ci-shadow-sm);
    padding: 0;
}
.ci-tab-scroll-btn:hover {
    border-color: var(--ci-accent);
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
}
.ci-tab-scroll-btn.is-visible {
    display: inline-flex;
}
.ci-tab-scroll-prev { left: 0; }
.ci-tab-scroll-next { right: 0; }

.gradio-container .tab-nav button,
.gradio-container [role="tab"] {
    background: transparent !important;
    color: var(--ci-text-muted) !important;
    font-weight: 600 !important;
    font-size: 0.9rem !important;
    padding: 11px 18px !important;
    border: none !important;
    border-bottom: 2px solid transparent !important;
    border-radius: 8px 8px 0 0 !important;
    white-space: nowrap !important;
}

.gradio-container .tab-nav button:hover,
.gradio-container [role="tab"]:hover {
    color: var(--ci-text-heading) !important;
    background: var(--ci-tab-hover-bg) !important;
}

.gradio-container .tab-nav button.selected,
.gradio-container [role="tab"][aria-selected="true"] {
    color: var(--ci-accent-text) !important;
    border-bottom: 2px solid var(--ci-accent) !important;
    background: var(--ci-tab-active-bg) !important;
    font-weight: 700 !important;
}

/* Accordions */
.gradio-container .accordion {
    background: var(--ci-surface) !important;
    border: 1px solid var(--ci-border-strong) !important;
    border-radius: var(--ci-radius-md) !important;
    overflow: visible !important;
}

.gradio-container .accordion > button.label-wrap {
    background: var(--ci-surface-elevated) !important;
    color: var(--ci-text-heading) !important;
    border-radius: calc(var(--ci-radius-md) - 1px) !important;
}

/* Gallery & Media dropzones */
.gradio-container .gallery-container,
.gradio-container .image-container,
.gradio-container .upload-container {
    background: var(--ci-surface-subtle) !important;
    border-color: var(--ci-border-strong) !important;
}

/* Tables / Dataframes */
.gradio-container table {
    border-collapse: collapse !important;
    width: 100% !important;
    font-size: 0.86rem !important;
    background: var(--ci-surface) !important;
}

.gradio-container thead th {
    background: var(--ci-surface-elevated) !important;
    color: var(--ci-text-secondary) !important;
    font-weight: 700 !important;
    text-transform: uppercase !important;
    font-size: 0.74rem !important;
    letter-spacing: 0.04em !important;
    border-bottom: 1px solid var(--ci-border-strong) !important;
}

.gradio-container tbody td {
    color: var(--ci-text) !important;
    border-bottom: 1px solid var(--ci-border) !important;
}

.gradio-container tbody tr:hover td:not(.cv-mod-detail-cell) {
    background: var(--ci-row-hover) !important;
}

/* Wide Table Horizontal Scroll Polish */
.ci-wide-table .table-wrap,
.gradio-dataframe .table-wrap,
.cv-table-wrap {
    overflow-x: auto !important;
    -webkit-overflow-scrolling: touch;
    position: relative;
}
.ci-wide-table thead th,
.cv-table thead th {
    position: sticky;
    top: 0;
    z-index: 2;
    white-space: nowrap !important;
}
.ci-wide-table tbody td {
    font-variant-numeric: tabular-nums;
    vertical-align: top;
    min-width: 78px;
    overflow-wrap: anywhere;
    word-break: break-word;
    max-width: 320px;
}
.ci-tbl-can-right {
    box-shadow: inset -14px 0 12px -12px rgba(15, 23, 42, 0.34) !important;
}
.ci-tbl-can-left {
    box-shadow: inset 14px 0 12px -12px rgba(15, 23, 42, 0.34) !important;
}
.ci-tbl-can-left.ci-tbl-can-right {
    box-shadow: inset 14px 0 12px -12px rgba(15, 23, 42, 0.34), inset -14px 0 12px -12px rgba(15, 23, 42, 0.34) !important;
}
html[data-ci-theme="dark"] .ci-tbl-can-right {
    box-shadow: inset -16px 0 14px -10px rgba(0, 0, 0, 0.65) !important;
}
html[data-ci-theme="dark"] .ci-tbl-can-left {
    box-shadow: inset 16px 0 14px -10px rgba(0, 0, 0, 0.65) !important;
}
html[data-ci-theme="dark"] .ci-tbl-can-left.ci-tbl-can-right {
    box-shadow: inset 16px 0 14px -10px rgba(0, 0, 0, 0.65), inset -16px 0 14px -10px rgba(0, 0, 0, 0.65) !important;
}
.ci-tbl-scroll-hint {
    display: none;
    font-size: 0.74rem;
    font-weight: 600;
    color: var(--ci-text-muted) !important;
    margin: 0 0 6px 0;
    text-align: right;
    letter-spacing: 0.01em;
}
.ci-tbl-scroll-hint.is-visible {
    display: block;
}

/* Token Counter */
.ci-token-meter { margin-top: -2px; margin-bottom: 4px; }
.ci-token-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 12px; margin-bottom: 5px; }
.ci-token-count { font-weight: 700; font-variant-numeric: tabular-nums; }
.ci-token-rem { color: var(--ci-text-muted) !important; font-size: 11.5px; }
.ci-token-track { width: 100%; height: 5px; background: var(--ci-track-bg); border-radius: 999px; overflow: hidden; }
.ci-token-fill { height: 100%; border-radius: 999px; transition: width 0.2s ease, background-color 0.2s ease; }
.ci-token-safe .ci-token-count, .ci-token-count.ci-token-safe { color: var(--ci-success-text) !important; }
.ci-token-safe .ci-token-fill { background: #059669 !important; }
html[data-ci-theme="dark"] .ci-token-safe .ci-token-fill { background: #34d399 !important; }
.ci-token-warn .ci-token-count, .ci-token-count.ci-token-warn { color: var(--ci-warn-text) !important; }
.ci-token-warn .ci-token-fill { background: #d97706 !important; }
html[data-ci-theme="dark"] .ci-token-warn .ci-token-fill { background: #fbbf24 !important; }
.ci-token-danger .ci-token-count, .ci-token-count.ci-token-danger { color: var(--ci-danger-text) !important; }
.ci-token-danger .ci-token-fill { background: #dc2626 !important; }
html[data-ci-theme="dark"] .ci-token-danger .ci-token-fill { background: #f87171 !important; }

/* Responsive Breakpoints */
@media (max-width: 900px) {
    html, body, gradio-app {
        width: 100% !important;
        max-width: 100% !important;
        min-width: 0 !important;
        overflow-x: clip !important;
    }
    .gradio-container {
        width: 100% !important;
        max-width: 100% !important;
        min-width: 0 !important;
        box-sizing: border-box !important;
        padding: 14px 14px 36px 14px !important;
        overflow-x: clip !important;
    }
    .gradio-container main,
    .gradio-container .fillable,
    .gradio-container .app,
    .gradio-container .wrap,
    .gradio-container .contain,
    .gradio-container .styler,
    .gradio-container .gap,
    .gradio-container .stretch,
    .gradio-container .column,
    .gradio-container .column > div,
    .gradio-container [class*="svelte-"].column,
    .gradio-container .row,
    .gradio-container .gr-row,
    .gradio-container .row > :not(button):not(.cw-inbox-slot),
    .gradio-container .gr-row > :not(button):not(.cw-inbox-slot),
    .gradio-container .column > *,
    .gradio-container .form,
    .gradio-container .block,
    .gradio-container .block > div,
    .gradio-container .group,
    .gradio-container .gr-group,
    .gradio-container .tabs,
    .gradio-container .tabs > div,
    .gradio-container .tab-wrapper,
    .gradio-container .tab-wrapper > div,
    .gradio-container .tab-container,
    .gradio-container .tabitem,
    .gradio-container .tabitem > div,
    .gradio-container [role="tabpanel"],
    .gradio-container [role="tabpanel"] > div,
    .gradio-container .accordion,
    .gradio-container .gradio-html,
    .gradio-container .gradio-html > div,
    .gradio-container .html-container,
    .gradio-container .html-container > div,
    .gradio-container .gradio-dataframe,
    .gradio-container .prose,
    .gradio-container .markdown,
    .gradio-container .md,
    .ci-topbar,
    .ci-brand-group,
    .ci-brand-row,
    .ci-nav-actions,
    .ci-notice-banner,
    .ci-notice-banner-text,
    .ci-account-bar,
    .ci-card,
    .ci-subtle-box,
    .ci-auth-wrapper {
        box-sizing: border-box !important;
        min-width: 0 !important;
        max-width: 100% !important;
    }
    .gradio-container .row,
    .gradio-container .gr-row {
        flex-wrap: wrap !important;
    }
    .gradio-container .row > button {
        word-break: normal !important;
        overflow-wrap: normal !important;
    }
    .ci-account-bar {
        flex-wrap: wrap !important;
        padding: 12px 14px !important;
        gap: 10px !important;
        align-items: center !important;
    }
    .ci-account-bar > .gradio-markdown,
    .ci-account-bar > .markdown,
    .ci-account-bar > .md,
    .ci-account-bar > .prose,
    .ci-account-bar > .block:has(.prose) {
        flex: 1 1 100% !important;
        width: 100% !important;
        min-width: 0 !important;
        max-width: 100% !important;
        height: auto !important;
        min-height: 0 !important;
    }
    .ci-account-bar .prose,
    .ci-account-bar .prose p,
    .ci-account-bar .markdown,
    .ci-account-bar .md {
        overflow-wrap: normal !important;
        word-break: normal !important;
        line-height: 1.45;
    }
    .ci-account-bar .prose code,
    .ci-account-bar code {
        display: inline-block;
        white-space: nowrap !important;
        overflow-wrap: normal !important;
        word-break: normal !important;
    }
    .ci-account-bar > .gradio-dropdown,
    .ci-account-bar > .wrap {
        flex: 1 1 200px !important;
        min-width: 185px !important;
        width: auto !important;
        max-width: 100% !important;
    }
    .ci-account-bar > .gradio-checkbox {
        flex: 0 0 auto !important;
        width: auto !important;
        min-width: max-content !important;
        max-width: 100% !important;
    }
    .ci-account-bar > button,
    .ci-account-bar button:not(.cw-inbox-button) {
        flex: 0 0 auto !important;
        width: auto !important;
        min-width: max-content !important;
        max-width: 100% !important;
        white-space: nowrap !important;
        word-break: normal !important;
        overflow-wrap: normal !important;
        height: auto !important;
    }
    .ci-account-bar > .cw-inbox-slot {
        flex: 0 0 auto !important;
        width: auto !important;
        min-width: max-content !important;
        max-width: 100% !important;
        height: auto !important;
        min-height: 0 !important;
        padding: 0 !important;
    }
    .ci-topbar { padding: 14px 16px; }
    .ci-tabnav-host {
        max-width: 100% !important;
        min-width: 0 !important;
        overflow-x: clip !important;
    }
    .gradio-container .tab-nav,
    .gradio-container [role="tablist"] {
        width: 100% !important;
        max-width: 100% !important;
        min-width: 0 !important;
        box-sizing: border-box !important;
        overflow-x: auto !important;
    }
    .ci-wide-table,
    .gradio-dataframe,
    .ci-wide-table .table-wrap,
    .gradio-dataframe .table-wrap,
    .cv-table-wrap {
        max-width: 100% !important;
        min-width: 0 !important;
        box-sizing: border-box !important;
        overflow-x: auto !important;
    }
    .prose,
    .prose p,
    .prose li,
    .prose a,
    .prose code,
    .gradio-html p,
    .gradio-html a,
    .gradio-html code,
    .ci-notice-banner-text,
    .ci-notice-banner-text code,
    .ci-brand-sub {
        overflow-wrap: anywhere;
        word-break: break-word;
    }
}

@media (max-width: 640px) {
    .gradio-container { padding: 10px 10px 28px 10px !important; }
    .gradio-container .row,
    .gradio-container .gr-row { flex-wrap: wrap !important; }
    .gradio-container .row > .column { flex: 1 1 100% !important; width: 100% !important; }
    .gradio-container .column,
    .gradio-container [class*="svelte-"].column,
    .gradio-container .form,
    .gradio-container .block { min-width: 0 !important; max-width: 100% !important; }
    .ci-auth-wrapper { margin: 12px auto 24px auto !important; padding: 20px 18px !important; }
    .ci-card { padding: 14px 12px !important; }
    .ci-topbar { flex-direction: column; align-items: flex-start; }
    .ci-nav-actions { width: 100%; }
    .ci-nav-actions > * { min-width: 0; max-width: 100%; }
    .ci-nav-link, .ci-theme-btn { flex: 1 1 auto; }
    .ci-account-bar { padding: 10px 12px !important; gap: 8px !important; }
    .ci-account-bar > .block:not(.cw-inbox-slot):not(.gradio-button),
    .ci-account-bar > .gradio-markdown,
    .ci-account-bar > .markdown,
    .ci-account-bar > .md,
    .ci-account-bar > .prose,
    .ci-account-bar > .gradio-dropdown,
    .ci-account-bar > .gradio-checkbox,
    .ci-account-bar .wrap {
        flex: 1 1 100% !important;
        min-width: 0 !important;
        width: 100% !important;
        height: auto !important;
        min-height: 0 !important;
    }
    .ci-account-bar > button,
    .ci-account-bar button:not(.cw-inbox-button) {
        flex: 1 0 auto !important;
        width: auto !important;
        min-width: max-content !important;
        max-width: 100% !important;
        white-space: nowrap !important;
        word-break: normal !important;
        overflow-wrap: normal !important;
        height: auto !important;
    }
    .ci-account-bar > .cw-inbox-slot {
        flex: 0 0 auto !important;
        width: auto !important;
        min-width: max-content !important;
        height: auto !important;
    }
    .gradio-container .tab-nav button,
    .gradio-container [role="tab"] { padding: 9px 12px !important; font-size: 0.84rem !important; }
}

@media (max-width: 520px) {
    .gradio-container { padding: 8px 8px 24px 8px !important; }
    .ci-topbar { padding: 12px 12px; gap: 10px; }
    .ci-nav-actions { width: 100%; gap: 8px; }
    .ci-nav-link, .ci-theme-btn {
        flex: 1 1 auto;
        white-space: normal;
        text-align: center;
        padding: 8px 10px;
        font-size: 0.82rem;
    }
    .ci-notice-banner { padding: 10px 12px; gap: 8px; }
    .gradio-container .prose table:not(.cv-table),
    .gradio-container .markdown-text table:not(.cv-table) {
        display: block;
        width: 100%;
        max-width: 100%;
        overflow-x: auto;
    }
}

@media (max-width: 420px) {
    .gradio-container { padding: 8px 8px 24px 8px !important; }
    .ci-topbar { padding: 12px 12px; gap: 10px; }
    .ci-brand-name { font-size: 1.05rem; }
    .ci-nav-link, .ci-theme-btn { padding: 8px 10px; font-size: 0.8rem; }
    .ci-auth-wrapper { padding: 16px 14px !important; }
}
"""


APP_CSS = SHARED_BASE_CSS + """
:root,
html[data-ci-theme="light"],
html[data-ci-theme="light"] .gradio-container {
    --ci-accent: #1d4ed8;
    --ci-accent-hover: #1e40af;
    --ci-accent-soft: #eff6ff;
    --ci-accent-text: #1e3a8a;
    --ci-accent-border: #bfdbfe;
    --ci-accent-ring: rgba(29, 78, 216, 0.16);
    --ci-bg-glow-1: rgba(29, 78, 216, 0.05);
    --ci-bg-glow-2: rgba(109, 40, 217, 0.04);
}

html[data-ci-theme="dark"],
html[data-ci-theme="dark"] .gradio-container {
    --ci-accent: #2563eb;
    --ci-accent-hover: #3b82f6;
    --ci-accent-soft: rgba(59, 130, 246, 0.16);
    --ci-accent-text: #93c5fd;
    --ci-accent-border: rgba(59, 130, 246, 0.35);
    --ci-accent-ring: rgba(59, 130, 246, 0.24);
    --ci-bg-glow-1: rgba(37, 99, 235, 0.12);
    --ci-bg-glow-2: rgba(124, 58, 237, 0.09);
}

/* Pricing Plans Grid */
.ci-plans-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
    gap: 16px;
    margin: 14px 0 18px 0;
}

.ci-plan-card {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border-strong);
    border-radius: var(--ci-radius-md);
    padding: 22px 22px 20px 22px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    box-shadow: var(--ci-shadow-sm);
    transition: border-color 0.15s ease, transform 0.15s ease, box-shadow 0.15s ease;
}

.ci-plan-card:hover {
    transform: translateY(-2px);
    box-shadow: var(--ci-shadow-md);
}

.ci-plan-card-featured {
    border: 1.5px solid var(--ci-plan-featured-border);
    background: var(--ci-plan-featured-bg);
}

.ci-plan-card-ultra {
    border: 1.5px solid var(--ci-plan-ultra-border);
    background: var(--ci-plan-ultra-bg);
}

.ci-plan-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 12px; }
.ci-plan-name { font-size: 1.05rem; font-weight: 800; letter-spacing: 0.04em; color: var(--ci-text-heading) !important; }
.ci-plan-price-main { font-size: 1.55rem; font-weight: 800; color: var(--ci-text-heading) !important; letter-spacing: -0.025em; line-height: 1.2; font-variant-numeric: tabular-nums; }
.ci-plan-price-period { font-size: 0.82rem; font-weight: 500; color: var(--ci-text-muted) !important; }
.ci-plan-price-sub { font-size: 0.83rem; color: var(--ci-text-secondary) !important; margin-top: 4px; font-variant-numeric: tabular-nums; }
.ci-plan-bonus { display: inline-block; margin-top: 10px; background: var(--ci-success-bg); color: var(--ci-success-text) !important; border: 1px solid var(--ci-success-border); border-radius: 999px; padding: 3px 10px; font-size: 11.5px; font-weight: 700; }
.ci-plan-divider { height: 1px; background: var(--ci-border); margin: 16px 0 14px 0; }
.ci-plan-features { list-style: none !important; padding: 0 !important; margin: 0 !important; display: flex; flex-direction: column; gap: 8px; }
.ci-plan-feature-row { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; font-size: 0.84rem; color: var(--ci-text-secondary) !important; }
.ci-plan-feature-val { font-weight: 700; color: var(--ci-text) !important; text-align: right; }
.ci-plan-feature-muted { color: var(--ci-placeholder) !important; font-weight: 500; }

/* Digital Invoice Card */
.ci-invoice-card {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border-strong);
    border-top: 4px solid #10b981;
    border-radius: var(--ci-radius-md);
    padding: 20px 24px;
    max-width: 540px;
    margin: 14px 0;
    box-shadow: var(--ci-shadow-md);
}
.ci-invoice-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding-bottom: 12px; margin-bottom: 14px; border-bottom: 1px solid var(--ci-border); }
.ci-invoice-title { font-size: 1rem; font-weight: 800; color: var(--ci-text-heading) !important; letter-spacing: -0.01em; }
.ci-invoice-rows { display: flex; flex-direction: column; gap: 8px; }
.ci-invoice-row { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; font-size: 0.86rem; }
.ci-invoice-label { color: var(--ci-text-muted) !important; }
.ci-invoice-val { color: var(--ci-text) !important; font-weight: 600; text-align: right; }
.ci-invoice-total { margin-top: 8px; padding-top: 10px; border-top: 1px dashed var(--ci-border-strong); font-size: 0.96rem; }
.ci-invoice-cashback {
    margin-top: 8px;
    padding: 8px 11px;
    border-radius: 8px;
    background: var(--ci-success-bg);
    border: 1px solid var(--ci-success-border);
    font-size: 0.86rem;
}
.ci-invoice-cashback .ci-invoice-label,
.ci-invoice-cashback .ci-invoice-val {
    color: var(--ci-success-text) !important;
    font-weight: 700 !important;
}

/* Subscription Order Summary Card (2-column modern layout) */
.ci-order-card {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border-strong);
    border-top: 3px solid var(--ci-accent);
    border-radius: var(--ci-radius-md);
    padding: 18px 20px;
    margin: 12px 0 14px 0;
    box-shadow: var(--ci-shadow-sm);
}
.ci-order-card-ultra {
    border-top-color: var(--ci-plan-ultra-border);
}
.ci-order-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px;
    padding-bottom: 12px;
    margin-bottom: 14px;
    border-bottom: 1px solid var(--ci-border);
}
.ci-order-title-group {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px;
}
.ci-order-badge {
    display: inline-flex;
    align-items: center;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 800;
    letter-spacing: 0.06em;
    text-transform: uppercase;
}
.ci-order-badge-pro {
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}
.ci-order-badge-ultra {
    background: var(--ci-purple-bg);
    color: var(--ci-purple-text) !important;
    border: 1px solid var(--ci-purple-border);
}
.ci-order-title {
    font-size: 1.02rem;
    font-weight: 800;
    color: var(--ci-text-heading) !important;
    letter-spacing: -0.015em;
}
.ci-order-status-pill {
    display: inline-flex;
    align-items: center;
    padding: 4px 11px;
    border-radius: 999px;
    font-size: 11.5px;
    font-weight: 700;
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}
.ci-order-status-warn {
    background: var(--ci-danger-bg);
    color: var(--ci-danger-text) !important;
    border-color: var(--ci-danger-border);
}
.ci-order-grid {
    display: grid;
    grid-template-columns: 1.05fr 1fr;
    gap: 14px;
}
@media (max-width: 720px) {
    .ci-order-grid {
        grid-template-columns: 1fr;
    }
}
.ci-order-panel {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border);
    border-radius: var(--ci-radius-md);
    padding: 14px 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
}
.ci-order-panel-title {
    font-size: 11px;
    font-weight: 800;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--ci-text-muted) !important;
}
.ci-order-benefit-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
}
.ci-order-benefit-box {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border);
    border-radius: 9px;
    padding: 10px 12px;
}
.ci-order-benefit-lbl {
    font-size: 11px;
    font-weight: 600;
    color: var(--ci-text-muted) !important;
    margin-bottom: 3px;
}
.ci-order-benefit-val {
    font-size: 0.96rem;
    font-weight: 800;
    color: var(--ci-text-heading) !important;
    font-variant-numeric: tabular-nums;
}
.ci-order-benefit-sub {
    font-size: 11px;
    color: var(--ci-text-secondary) !important;
    margin-top: 2px;
}
.ci-order-benefit-muted {
    color: var(--ci-placeholder) !important;
    font-weight: 600;
}
.ci-order-meta-list {
    display: flex;
    flex-direction: column;
    gap: 8px;
}
.ci-order-meta-row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    font-size: 0.83rem;
}
.ci-order-meta-lbl {
    color: var(--ci-text-muted) !important;
    flex-shrink: 0;
}
.ci-order-meta-val {
    color: var(--ci-text) !important;
    font-weight: 600;
    text-align: right;
}
.ci-order-price-rows {
    display: flex;
    flex-direction: column;
    gap: 9px;
}
.ci-order-price-row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    font-size: 0.88rem;
    color: var(--ci-text-secondary) !important;
    font-variant-numeric: tabular-nums;
}
.ci-order-price-row strong {
    color: var(--ci-text) !important;
    font-weight: 700;
}
.ci-order-total-row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    margin-top: 4px;
    padding-top: 11px;
    border-top: 1px dashed var(--ci-border-strong);
    font-variant-numeric: tabular-nums;
}
.ci-order-total-lbl {
    font-size: 0.9rem;
    font-weight: 700;
    color: var(--ci-text) !important;
}
.ci-order-total-val {
    font-size: 1.24rem;
    font-weight: 800;
    color: var(--ci-text-heading) !important;
    letter-spacing: -0.02em;
}
.ci-order-cashback-strip {
    background: var(--ci-success-bg);
    border: 1px solid var(--ci-success-border);
    border-radius: 9px;
    padding: 9px 12px;
    font-size: 0.81rem;
    line-height: 1.45;
    color: var(--ci-success-text) !important;
}
.ci-order-cashback-strip strong {
    color: var(--ci-success-text) !important;
}
.ci-order-cashback-sub {
    display: block;
    font-size: 11px;
    opacity: 0.85;
    margin-top: 2px;
}
.ci-order-alert {
    background: var(--ci-danger-bg);
    border: 1px solid var(--ci-danger-border);
    border-radius: var(--ci-radius-sm);
    padding: 9px 12px;
    font-size: 0.82rem;
    color: var(--ci-danger-text) !important;
    line-height: 1.45;
}
.ci-order-foot {
    margin-top: 12px;
    padding-top: 10px;
    border-top: 1px solid var(--ci-border);
    font-size: 12px;
    color: var(--ci-text-muted) !important;
    line-height: 1.5;
}
.ci-order-foot code {
    font-size: 11.5px;
    padding: 1px 6px;
    border-radius: 5px;
    background: var(--ci-surface-elevated);
    border: 1px solid var(--ci-border-strong);
    color: var(--ci-text) !important;
}
.ci-order-notice {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border);
    border-radius: 11px;
    padding: 12px 15px;
    font-size: 0.86rem;
    color: var(--ci-text-secondary) !important;
    margin: 8px 0 12px 0;
}

/* Subscription Discount Styles (pricing cards, order summary & invoice) */
.ci-price-strike {
    text-decoration: line-through;
    color: var(--ci-text-muted) !important;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
}
.ci-discount-badge {
    display: inline-flex;
    align-items: center;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 800;
    letter-spacing: 0.02em;
    background: var(--ci-warn-bg);
    color: var(--ci-warn-text) !important;
    border: 1px solid var(--ci-warn-border);
    white-space: nowrap;
}
.ci-plan-price-row {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
    margin-bottom: 4px;
    font-size: 0.82rem;
}
.ci-order-discount-row {
    color: var(--ci-success-text) !important;
    font-weight: 700 !important;
}
.ci-order-discount-row strong {
    color: var(--ci-success-text) !important;
}

/* Resolution Meta Pill */
.ci-res-meta {
    display: inline-block;
    font-size: 12px;
    font-weight: 600;
    color: var(--ci-text-secondary) !important;
    background: var(--ci-surface-elevated);
    border: 1px solid var(--ci-border-strong);
    border-radius: 6px;
    padding: 3px 10px;
    font-variant-numeric: tabular-nums;
}

/* Responsive History Gallery (4 desktop / 3 tablet / 2 mobile) */
.ci-history-gallery .grid-container {
    grid-template-columns: repeat(4, minmax(0, 1fr)) !important;
}
@media (max-width: 1024px) {
    .ci-history-gallery .grid-container {
        grid-template-columns: repeat(3, minmax(0, 1fr)) !important;
    }
}
@media (max-width: 900px) {
    .ci-plans-grid,
    .ci-order-benefit-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
}
@media (max-width: 768px) {
    .ci-app-two-col {
        flex-direction: column !important;
        flex-wrap: nowrap !important;
        gap: 12px !important;
    }
    .ci-app-two-col > *,
    .ci-app-two-col > .column,
    .ci-app-two-col > .gr-column,
    .ci-app-two-col > .ci-card {
        flex: 1 1 100% !important;
        width: 100% !important;
        max-width: 100% !important;
        min-width: 0 !important;
        box-sizing: border-box !important;
    }
}
@media (max-width: 640px) {
    .ci-history-gallery .grid-container {
        grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
    }
    .ci-history-gallery .gallery-container {
        height: auto !important;
        max-height: 460px !important;
    }
    .ci-plans-grid,
    .ci-order-grid,
    .ci-order-benefit-grid {
        grid-template-columns: 1fr !important;
    }
}
@media (max-width: 520px) {
    .ci-plans-grid,
    .ci-order-grid,
    .ci-order-benefit-grid {
        grid-template-columns: 1fr !important;
    }
    .ci-plan-card,
    .ci-invoice-card,
    .ci-order-card,
    .ci-order-panel {
        min-width: 0;
        max-width: 100%;
        box-sizing: border-box;
        padding: 14px 12px;
    }
    .ci-invoice-row,
    .ci-order-meta-row,
    .ci-order-price-row,
    .ci-order-total-row,
    .ci-plan-feature-row {
        flex-wrap: wrap;
        gap: 6px;
    }
}
"""


BANK_CSS = SHARED_BASE_CSS + """
:root,
html[data-ci-theme="light"],
html[data-ci-theme="light"] .gradio-container {
    --ci-accent: #0f766e;
    --ci-accent-hover: #115e59;
    --ci-accent-soft: #f0fdfa;
    --ci-accent-text: #134e4a;
    --ci-accent-border: #99f6e4;
    --ci-accent-ring: rgba(15, 118, 110, 0.16);
    --ci-bg-glow-1: rgba(15, 118, 110, 0.06);
    --ci-bg-glow-2: rgba(14, 165, 233, 0.04);
}

html[data-ci-theme="dark"],
html[data-ci-theme="dark"] .gradio-container {
    --ci-accent: #0d9488;
    --ci-accent-hover: #14b8a6;
    --ci-accent-soft: rgba(20, 184, 166, 0.16);
    --ci-accent-text: #5eead4;
    --ci-accent-border: rgba(20, 184, 166, 0.35);
    --ci-accent-ring: rgba(20, 184, 166, 0.24);
    --ci-bg-glow-1: rgba(13, 148, 136, 0.13);
    --ci-bg-glow-2: rgba(14, 165, 233, 0.08);
}

.cb-shell { max-width: 1180px; margin: 0 auto; }

/* KPI Metrics Grid */
.cb-stats-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 14px;
    margin: 8px 0 18px 0;
}

.cb-stat-card {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border-strong);
    border-top: 3px solid var(--ci-accent);
    border-radius: 12px;
    padding: 16px 18px;
    box-shadow: var(--ci-shadow-sm);
}
.cb-stat-label { font-size: 11.5px; font-weight: 700; color: var(--ci-text-muted) !important; margin-bottom: 6px; text-transform: uppercase; letter-spacing: 0.05em; }
.cb-stat-value { font-size: 1.4rem; font-weight: 800; color: var(--ci-text-heading) !important; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }

/* Admin Tahap 5A: distribusi tier & Kas Admin vs Cashback */
.cb-adm-sec-title { font-size: 12.5px; font-weight: 800; color: var(--ci-text-secondary) !important; text-transform: uppercase; letter-spacing: 0.06em; margin: 6px 0 -4px 2px; }
.cb-adm-sub { font-size: 11.5px; color: var(--ci-text-muted) !important; margin-top: 4px; line-height: 1.35; }
.cb-stat-card.cb-tier-card-regular { border-top-color: #14b8a6; }
.cb-stat-card.cb-tier-card-premium { border-top-color: #94a3b8; }
.cb-stat-card.cb-tier-card-priority { border-top-color: #f59e0b; }
.cb-stat-card.cb-adm-cashback-card { border-top-color: #f59e0b; }
.cb-adm-net-pos { color: var(--ci-success-text) !important; }
.cb-adm-net-neg { color: var(--ci-danger-text) !important; }
.cb-adm-compare { margin: 2px 0 14px 0; }

/* Virtual Debit Card (selalu elegan gelap seperti kartu premium) */
.cb-debit-card {
    background: radial-gradient(circle at 86% 14%, rgba(20, 184, 166, 0.32) 0%, transparent 45%),
                linear-gradient(135deg, #0f172a 0%, #1e293b 52%, #134e4a 100%);
    color: #f8fafc !important;
    border-radius: 18px;
    padding: 24px 26px;
    width: 100%;
    max-width: 440px;
    margin: 4px auto 14px auto;
    box-shadow: 0 16px 32px rgba(15, 23, 42, 0.32);
    border: 1px solid rgba(94, 234, 212, 0.22);
    box-sizing: border-box;
}
.cb-debit-card * { color: #f8fafc; }
.cb-card-top { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 22px; }
.cb-bank-brand { font-size: 1.05rem; font-weight: 800; letter-spacing: 0.06em; text-transform: uppercase; color: #ffffff !important; }
.cb-card-badge { font-size: 10.5px; font-weight: 700; padding: 4px 10px; border-radius: 999px; background: rgba(255, 255, 255, 0.14); color: #e2e8f0 !important; letter-spacing: 0.06em; text-transform: uppercase; }
.cb-chip { width: 42px; height: 30px; border-radius: 6px; background: linear-gradient(135deg, #f8fafc 0%, #94a3b8 100%); margin-bottom: 18px; border: 1px solid rgba(255, 255, 255, 0.35); }
.cb-card-number { font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 1.25rem; letter-spacing: 0.12em; font-weight: 700; margin-bottom: 20px; color: #ffffff !important; word-break: break-word; }
.cb-card-bottom { display: flex; justify-content: space-between; gap: 12px; align-items: flex-end; flex-wrap: wrap; }
.cb-card-meta-label { font-size: 10px; color: #94a3b8 !important; text-transform: uppercase; letter-spacing: 0.08em; font-weight: 600; }
.cb-card-meta-val { font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.92rem; font-weight: 700; margin-top: 3px; color: #f8fafc !important; }
.cb-card-balance-row { margin-top: 16px; padding-top: 12px; border-top: 1px solid rgba(255, 255, 255, 0.14); display: flex; justify-content: space-between; align-items: center; gap: 10px; }
.cb-card-balance-val { font-size: 1.15rem; font-weight: 800; color: #5eead4 !important; font-variant-numeric: tabular-nums; }
.cb-card-cvv-val { color: #5eead4 !important; letter-spacing: 0.14em; }
.cb-card-toggle-wrap { max-width: 440px; margin: 0 auto 12px auto !important; }

.cb-card-tier-sub {
    display: block;
    font-size: 0.68rem;
    font-weight: 700;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: rgba(248, 250, 252, 0.85) !important;
    opacity: 0.85;
    margin-top: 2px;
}

/* Tiered Virtual Debit Card Skins (Platinum & Infinite) */
.cb-debit-card-platinum {
    background:
        linear-gradient(125deg, rgba(255, 255, 255, 0.18) 0%, rgba(255, 255, 255, 0.02) 34%, transparent 52%),
        radial-gradient(circle at 86% 12%, rgba(226, 232, 240, 0.36) 0%, transparent 46%),
        linear-gradient(135deg, #1e293b 0%, #64748b 46%, #334155 76%, #0f172a 100%) !important;
    border: 1px solid rgba(226, 232, 240, 0.55) !important;
    box-shadow: 0 18px 36px rgba(15, 23, 42, 0.42), inset 0 1px 0 rgba(255, 255, 255, 0.36) !important;
}
.cb-debit-card-platinum .cb-card-meta-label { color: #e2e8f0 !important; }
.cb-debit-card-platinum .cb-chip {
    background: linear-gradient(135deg, #f8fafc 0%, #cbd5e1 48%, #64748b 100%) !important;
    border-color: rgba(255, 255, 255, 0.6) !important;
}
.cb-debit-card-platinum .cb-card-badge {
    background: rgba(226, 232, 240, 0.24) !important;
    color: #f8fafc !important;
    border: 1px solid rgba(226, 232, 240, 0.52);
}
.cb-debit-card-platinum .cb-card-balance-val,
.cb-debit-card-platinum .cb-card-cvv-val { color: #f1f5f9 !important; }

.cb-debit-card-infinite {
    background:
        linear-gradient(128deg, rgba(253, 224, 71, 0.14) 0%, transparent 34%, transparent 62%, rgba(217, 119, 6, 0.12) 100%),
        radial-gradient(circle at 88% 12%, rgba(251, 191, 36, 0.28) 0%, transparent 45%),
        linear-gradient(135deg, #050506 0%, #141418 48%, #261e11 82%, #0b0a09 100%) !important;
    border: 1px solid rgba(251, 191, 36, 0.62) !important;
    box-shadow: 0 22px 42px rgba(0, 0, 0, 0.56), inset 0 1px 0 rgba(253, 224, 71, 0.36) !important;
}
.cb-debit-card-infinite .cb-bank-brand { color: #fde68a !important; }
.cb-debit-card-infinite .cb-chip {
    background: linear-gradient(135deg, #fef08a 0%, #f59e0b 52%, #b45309 100%) !important;
    border-color: rgba(254, 240, 138, 0.72) !important;
}
.cb-debit-card-infinite .cb-card-badge {
    background: rgba(245, 158, 11, 0.22) !important;
    color: #fde68a !important;
    border: 1px solid rgba(251, 191, 36, 0.62);
}
.cb-debit-card-infinite .cb-card-balance-val,
.cb-debit-card-infinite .cb-card-cvv-val { color: #fcd34d !important; }

/* Tier Progress Bar & Active Benefits Strip */
.cb-tier-progress-wrap {
    margin-top: 10px;
}
.cb-tier-progress-meta {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    font-size: 0.78rem;
    color: var(--ci-text-secondary) !important;
    margin-bottom: 5px;
}
.cb-tier-progress-track {
    width: 100%;
    height: 8px;
    border-radius: 999px;
    background: var(--ci-track-bg);
    overflow: hidden;
    border: 1px solid var(--ci-border);
}
.cb-tier-progress-fill {
    height: 100%;
    border-radius: 999px;
    transition: width 0.3s ease;
}
.cb-tier-fill-regular { background: linear-gradient(90deg, #0d9488 0%, #14b8a6 100%); }
.cb-tier-fill-premium { background: linear-gradient(90deg, #475569 0%, #94a3b8 100%); }
.cb-tier-fill-priority { background: linear-gradient(90deg, #b45309 0%, #fbbf24 100%); }
.cb-tier-fill-ok { background: linear-gradient(90deg, #0d9488 0%, #14b8a6 100%); }
.cb-tier-fill-warn { background: linear-gradient(90deg, #d97706 0%, #fbbf24 100%); }
.cb-tier-fill-danger { background: linear-gradient(90deg, #dc2626 0%, #f87171 100%); }

.cb-tier-benefits-row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 8px;
    margin-top: 10px;
}
.cb-tier-benefit-item {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border);
    border-radius: 9px;
    padding: 8px 11px;
}
.cb-tier-benefit-lbl {
    font-size: 10px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--ci-text-muted) !important;
}
.cb-tier-benefit-val {
    font-size: 0.92rem;
    font-weight: 800;
    color: var(--ci-text-heading) !important;
    margin-top: 2px;
    font-variant-numeric: tabular-nums;
}
.cb-tier-benefit-sub {
    font-size: 0.72rem;
    color: var(--ci-text-muted) !important;
    margin-top: 1px;
}

.cb-grace-bar-track {
    width: 100%;
    height: 6px;
    border-radius: 999px;
    background: rgba(245, 158, 11, 0.22);
    overflow: hidden;
    margin-top: 6px;
}
.cb-grace-bar-fill {
    height: 100%;
    border-radius: 999px;
    background: linear-gradient(90deg, #ef4444 0%, #f59e0b 100%);
}

/* Live Transfer Fee & Tax Estimator */
.cb-trf-preview {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-left: 4px solid var(--ci-accent);
    border-radius: 12px;
    padding: 13px 16px;
    margin: 4px 0 8px 0;
}
.cb-trf-preview-head {
    font-size: 0.78rem;
    font-weight: 800;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--ci-text-muted) !important;
    margin-bottom: 8px;
}
.cb-trf-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    font-size: 0.86rem;
    padding: 4px 0;
    color: var(--ci-text-secondary) !important;
    font-variant-numeric: tabular-nums;
}
.cb-trf-total {
    margin-top: 6px;
    padding-top: 8px;
    border-top: 1px dashed var(--ci-border-strong);
    font-size: 0.94rem;
    font-weight: 800;
    color: var(--ci-text-heading) !important;
}
.cb-trf-free-badge {
    display: inline-block;
    font-size: 0.74rem;
    font-weight: 800;
    padding: 2px 9px;
    border-radius: 999px;
    background: var(--ci-success-bg);
    color: var(--ci-success-text) !important;
    border: 1px solid var(--ci-success-border);
}
.cb-trf-strike {
    text-decoration: line-through;
    opacity: 0.6;
    margin-right: 6px;
    font-size: 0.8rem;
}
.cb-trf-tax-note {
    font-size: 0.72rem;
    color: var(--ci-text-muted) !important;
    margin-left: 4px;
}

/* Phase 3: Premium Feature Locked State */
.cb-locked-card {
    background: linear-gradient(135deg, var(--ci-surface) 0%, var(--ci-surface-subtle) 100%);
    border: 1.5px dashed rgba(148, 163, 184, 0.55);
    border-radius: 14px;
    padding: 28px 26px;
    text-align: center;
    max-width: 680px;
    margin: 14px auto;
    box-shadow: var(--ci-shadow-sm);
}
.cb-locked-badge {
    display: inline-block;
    font-size: 11px;
    font-weight: 800;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    padding: 4px 12px;
    border-radius: 999px;
    background: var(--ci-warn-bg);
    color: var(--ci-warn-text) !important;
    border: 1px solid var(--ci-warn-border);
    margin-bottom: 10px;
}
html[data-ci-theme="dark"] .cb-locked-badge { color: #fde68a !important; }
.cb-locked-title {
    font-size: 1.25rem;
    font-weight: 800;
    color: var(--ci-text-heading) !important;
    margin: 0 0 8px 0;
}
.cb-locked-desc {
    font-size: 0.9rem;
    color: var(--ci-text-secondary) !important;
    line-height: 1.55;
    margin: 0 auto 14px auto;
    max-width: 540px;
}
.cb-locked-list {
    display: inline-flex;
    flex-direction: column;
    gap: 6px;
    text-align: left;
    font-size: 0.84rem;
    color: var(--ci-text-secondary) !important;
    background: var(--ci-surface-elevated);
    border: 1px solid var(--ci-border);
    border-radius: 10px;
    padding: 12px 18px;
    margin-bottom: 12px;
}
.cb-locked-note {
    font-size: 0.82rem;
    color: var(--ci-text-muted) !important;
}

/* Phase 3: Financial Analytics */
.cb-analytics-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
    gap: 12px;
    margin: 8px 0 14px 0;
}
.cb-analytics-card {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-radius: 11px;
    padding: 13px 15px;
}
.cb-analytics-lbl { font-size: 10.5px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em; color: var(--ci-text-muted) !important; }
.cb-analytics-val { font-size: 1.22rem; font-weight: 800; color: var(--ci-text-heading) !important; margin-top: 4px; font-variant-numeric: tabular-nums; }
.cb-analytics-pos { color: var(--ci-success-text) !important; }
.cb-analytics-neg { color: var(--ci-danger-text) !important; }
.cb-analytics-sub { font-size: 0.74rem; color: var(--ci-text-muted) !important; margin-top: 2px; }

.cb-chart-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
    gap: 14px;
    margin: 8px 0 14px 0;
}
.cb-chart-box {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-radius: 12px;
    padding: 15px 17px;
}
.cb-chart-title {
    font-size: 0.88rem;
    font-weight: 800;
    color: var(--ci-text-heading) !important;
    margin-bottom: 11px;
    letter-spacing: -0.01em;
}
.cb-bar-row { margin-bottom: 10px; }
.cb-bar-row:last-child { margin-bottom: 0; }
.cb-bar-meta {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    font-size: 0.8rem;
    color: var(--ci-text-secondary) !important;
    margin-bottom: 4px;
    font-variant-numeric: tabular-nums;
}
.cb-bar-track {
    width: 100%;
    height: 9px;
    border-radius: 999px;
    background: var(--ci-track-bg);
    overflow: hidden;
}
.cb-bar-fill { height: 100%; border-radius: 999px; transition: width 0.25s ease; }
.cb-bar-inflow { background: linear-gradient(90deg, #059669 0%, #34d399 100%); }
.cb-bar-outflow { background: linear-gradient(90deg, #b91c1c 0%, #f87171 100%); }
.cb-bar-transfer { background: linear-gradient(90deg, #0284c7 0%, #38bdf8 100%); }
.cb-bar-purchase { background: linear-gradient(90deg, #7c3aed 0%, #a78bfa 100%); }
.cb-bar-tax { background: linear-gradient(90deg, #d97706 0%, #fbbf24 100%); }
.cb-bar-fee { background: linear-gradient(90deg, #db2777 0%, #f472b6 100%); }
.cb-bar-cashback { background: linear-gradient(90deg, #0d9488 0%, #2dd4bf 100%); }
.cb-bar-other { background: linear-gradient(90deg, #475569 0%, #94a3b8 100%); }

.cb-split-callout {
    background: var(--ci-surface-elevated);
    border: 1px solid var(--ci-border-strong);
    border-left: 4px solid #d97706;
    border-radius: 10px;
    padding: 11px 14px;
    font-size: 0.82rem;
    color: var(--ci-text-secondary) !important;
    margin-bottom: 12px;
    line-height: 1.5;
}

/* Phase 3: Savings Goals (Non-Destructive Earmarking) */
.cb-goal-summary {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 12px;
    margin: 6px 0 14px 0;
}
.cb-goal-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
    gap: 12px;
    margin: 8px 0 14px 0;
}
.cb-goal-card {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-radius: 12px;
    padding: 14px 16px;
}
.cb-goal-card-done { border-color: #10b981; }
.cb-goal-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 6px; }
.cb-goal-title { font-weight: 800; font-size: 0.96rem; color: var(--ci-text-heading) !important; }
.cb-goal-badge {
    font-size: 10px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.05em;
    padding: 2px 8px; border-radius: 999px;
    background: var(--ci-accent-soft); color: var(--ci-accent-text) !important; border: 1px solid var(--ci-accent-border);
}
.cb-goal-badge-done { background: var(--ci-success-bg); color: var(--ci-success-text) !important; border-color: var(--ci-success-border); }
.cb-goal-progress-track { width: 100%; height: 9px; border-radius: 999px; background: var(--ci-track-bg); overflow: hidden; margin: 8px 0; }
.cb-goal-progress-fill { height: 100%; border-radius: 999px; background: linear-gradient(90deg, #0d9488 0%, #34d399 100%); }
.cb-goal-meta { font-size: 0.78rem; color: var(--ci-text-muted) !important; line-height: 1.45; }
.cb-goal-warn {
    margin-bottom: 10px; padding: 9px 12px; border-radius: var(--ci-radius-sm);
    font-size: 0.82rem; font-weight: 600;
    background: var(--ci-warn-bg); border: 1px solid var(--ci-warn-border); color: var(--ci-warn-text) !important;
}

/* Phase 3: Monthly Statement */
.cb-stmt-card {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-top: 3px solid var(--ci-accent);
    border-radius: 12px;
    padding: 15px 18px;
    margin: 8px 0 12px 0;
}
.cb-stmt-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 10px;
    margin-top: 10px;
}
.cb-stmt-item {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border);
    border-radius: 9px;
    padding: 10px 12px;
}

/* Phase 4: Priority Lounge (Obsidian & Imperial Gold) */
.cb-locked-card-priority {
    background:
        radial-gradient(circle at 86% 12%, rgba(251, 191, 36, 0.16) 0%, transparent 45%),
        linear-gradient(135deg, #09090b 0%, #18181b 55%, #272013 100%) !important;
    border: 1.5px solid rgba(251, 191, 36, 0.52) !important;
    color: #f8fafc !important;
}
.cb-locked-card-priority .cb-locked-title { color: #fde68a !important; }
.cb-locked-card-priority .cb-locked-desc,
.cb-locked-card-priority .cb-locked-note { color: #cbd5e1 !important; }
.cb-locked-card-priority .cb-locked-badge {
    background: rgba(245, 158, 11, 0.22) !important;
    color: #fde68a !important;
    border-color: rgba(251, 191, 36, 0.6) !important;
}
.cb-locked-card-priority .cb-locked-list,
.cb-locked-card-priority .cb-locked-list span {
    background: rgba(255, 255, 255, 0.06) !important;
    border-color: rgba(251, 191, 36, 0.28) !important;
    color: #f1f5f9 !important;
}
.cb-locked-card-priority .cb-locked-list span {
    background: transparent !important;
    border: none !important;
}

.cb-wealth-hero {
    background:
        radial-gradient(circle at 90% 10%, rgba(251, 191, 36, 0.24) 0%, transparent 45%),
        linear-gradient(135deg, #0c0a09 0%, #1c1917 60%, #292011 100%);
    border: 1px solid rgba(251, 191, 36, 0.45);
    border-radius: 14px;
    padding: 18px 22px;
    color: #f8fafc !important;
    margin-bottom: 14px;
}
.cb-wealth-hero * { color: #f8fafc; }
.cb-wealth-hero .cb-pl-pos { color: #34d399 !important; }
.cb-wealth-hero .cb-pl-neg { color: #f87171 !important; }
.cb-wealth-lbl { font-size: 11px; font-weight: 800; letter-spacing: 0.08em; text-transform: uppercase; color: #fcd34d !important; }
.cb-wealth-val { font-size: 1.95rem; font-weight: 900; letter-spacing: -0.02em; margin: 4px 0; font-variant-numeric: tabular-nums; }
.cb-wealth-sub { font-size: 0.82rem; color: #d6d3d1 !important; }

.cb-fx-grid, .cb-inv-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 12px;
    margin: 8px 0 14px 0;
}
.cb-fx-card, .cb-inv-card {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-top: 3px solid #d97706;
    border-radius: 12px;
    padding: 13px 15px;
}
.cb-fx-code { font-size: 0.78rem; font-weight: 800; letter-spacing: 0.08em; color: var(--ci-text-muted) !important; text-transform: uppercase; }
.cb-fx-bal { font-size: 1.28rem; font-weight: 900; color: var(--ci-text-heading) !important; margin: 4px 0 2px 0; font-variant-numeric: tabular-nums; }
.cb-fx-meta { font-size: 0.76rem; color: var(--ci-text-muted) !important; }
.cb-pl-pos { color: var(--ci-success-text) !important; font-weight: 800; }
.cb-pl-neg { color: var(--ci-danger-text) !important; font-weight: 800; }

.cb-advisor-score {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
    background: linear-gradient(135deg, var(--ci-surface-subtle) 0%, var(--ci-surface-elevated) 100%);
    border: 1px solid rgba(245, 158, 11, 0.42);
    border-radius: 12px;
    padding: 16px 20px;
    margin-bottom: 12px;
}
.cb-advisor-list { display: flex; flex-direction: column; gap: 10px; }
.cb-advisor-item {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-left: 4px solid var(--ci-accent);
    border-radius: 10px;
    padding: 12px 15px;
}
.cb-adv-high { border-left-color: #ef4444; }
.cb-adv-mid { border-left-color: #f59e0b; }
.cb-adv-opt { border-left-color: #10b981; }
.cb-adv-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 4px; }
.cb-adv-tag {
    font-size: 10px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.06em;
    padding: 2px 8px; border-radius: 999px; background: var(--ci-surface-elevated); border: 1px solid var(--ci-border-strong);
}
.cb-adv-box {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-top: 3px solid #d97706;
    border-radius: 12px;
    padding: 15px 18px;
    margin: 8px 0 12px 0;
}

/* Customer Banking Tier Status Banner */
.cb-tier-banner {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border-strong);
    border-left: 4px solid var(--ci-accent);
    border-radius: 12px;
    padding: 13px 16px;
    margin: 4px 0 12px 0;
    box-shadow: var(--ci-shadow-sm);
}
.cb-tier-banner-premium { border-left-color: #64748b; }
.cb-tier-banner-priority { border-left-color: #d97706; }
.cb-tier-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    margin-bottom: 6px;
}
.cb-tier-pill {
    display: inline-block;
    font-size: 11px;
    font-weight: 800;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    padding: 3px 10px;
    border-radius: 999px;
}
.cb-tier-regular {
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}
.cb-tier-premium {
    background: rgba(148, 163, 184, 0.18);
    color: var(--ci-text-heading) !important;
    border: 1px solid rgba(148, 163, 184, 0.5);
}
.cb-tier-priority {
    background: var(--ci-warn-bg);
    color: var(--ci-warn-text) !important;
    border: 1px solid var(--ci-warn-border);
}
html[data-ci-theme="dark"] .cb-tier-priority { color: #fcd34d !important; }
.cb-tier-meta {
    font-size: 0.82rem;
    color: var(--ci-text-secondary) !important;
    line-height: 1.45;
}
.cb-tier-flags {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 8px;
}
.cb-tier-flag-chip {
    font-size: 10.5px;
    font-weight: 700;
    padding: 2px 9px;
    border-radius: 999px;
    background: var(--ci-surface-elevated);
    color: var(--ci-text-secondary) !important;
    border: 1px solid var(--ci-border-strong);
}
.cb-grace-warn {
    margin-top: 8px;
    padding: 7px 11px;
    border-radius: var(--ci-radius-sm);
    font-size: 0.8rem;
    font-weight: 600;
    background: var(--ci-warn-bg);
    border: 1px solid var(--ci-warn-border);
    color: var(--ci-warn-text) !important;
}

/* Work Portal Task Cards */
.cb-job-card {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-radius: 12px;
    padding: 16px 18px;
    margin-bottom: 8px;
    box-shadow: var(--ci-shadow-sm);
    transition: border-color 0.15s ease;
}
.cb-job-card:hover { border-color: var(--ci-accent); }
.cb-job-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 6px; }
.cb-job-title { font-weight: 700; font-size: 0.98rem; color: var(--ci-text-heading) !important; }
.cb-job-badge { font-size: 10.5px; font-weight: 700; padding: 3px 9px; border-radius: 999px; background: var(--ci-accent-soft); color: var(--ci-accent-text) !important; border: 1px solid var(--ci-accent-border); text-transform: uppercase; letter-spacing: 0.04em; }
.cb-job-desc { font-size: 0.85rem; color: var(--ci-text-muted) !important; margin-bottom: 10px; line-height: 1.45; }
.cb-job-reward { font-size: 1.08rem; font-weight: 800; color: var(--ci-job-reward) !important; font-variant-numeric: tabular-nums; }

/* OTP Verification Inbox */
.cb-otp-list { display: flex; flex-direction: column; gap: 12px; margin-top: 8px; }
.cb-otp-empty { background: var(--ci-surface-subtle); border: 1px dashed var(--ci-border-strong); border-radius: 12px; padding: 32px 20px; text-align: center; color: var(--ci-text-muted) !important; font-size: 0.9rem; line-height: 1.6; }
.cb-otp-card { background: var(--ci-surface-subtle); border: 1px solid var(--ci-border-strong); border-left: 4px solid var(--ci-accent); border-radius: 12px; padding: 16px 20px; box-shadow: var(--ci-shadow-sm); }
.cb-otp-card-inactive { border-left-color: var(--ci-text-muted); opacity: 0.78; }
.cb-otp-card-top { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 6px; }
.cb-otp-title { font-weight: 700; font-size: 0.96rem; color: var(--ci-text-heading) !important; }
.cb-otp-status { font-size: 10.5px; font-weight: 700; padding: 3px 10px; border-radius: 999px; text-transform: uppercase; letter-spacing: 0.05em; }
.cb-otp-active { background: var(--ci-success-bg); color: var(--ci-success-text) !important; border: 1px solid var(--ci-success-border); }
.cb-otp-used { background: var(--ci-surface-muted); color: var(--ci-text-secondary) !important; border: 1px solid var(--ci-border-strong); }
.cb-otp-expired { background: var(--ci-danger-bg); color: var(--ci-danger-text) !important; border: 1px solid var(--ci-danger-border); }
.cb-otp-context { font-size: 0.85rem; color: var(--ci-text-secondary) !important; margin-bottom: 10px; }
.cb-otp-code { display: inline-block; font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 1.45rem; font-weight: 800; letter-spacing: 0.24em; color: var(--ci-otp-code-text) !important; background: var(--ci-otp-code-bg); border: 1px solid var(--ci-otp-code-border); border-radius: 8px; padding: 7px 16px; margin-bottom: 10px; }
.cb-otp-meta { font-size: 11.5px; color: var(--ci-text-muted) !important; font-variant-numeric: tabular-nums; }

.cb-otp-code-row { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 10px; }
.cb-otp-code-row .cb-otp-code { margin-bottom: 0; }
.cb-card-acc-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; font-size: 0.82rem; color: rgba(248, 250, 252, 0.88) !important; }
.cb-card-acc-num { font-family: 'JetBrains Mono', ui-monospace, monospace; font-weight: 700; letter-spacing: 0.04em; color: #ffffff !important; }
.cb-card-number-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin: 12px 0 16px 0; }
.cb-card-number-row .cb-card-number { margin: 0; }

@media (max-width: 900px) {
    .cb-shell { width: 100%; max-width: 100%; min-width: 0; box-sizing: border-box; }
    .cb-shell > div { min-width: 0 !important; max-width: 100% !important; box-sizing: border-box !important; }
    .cb-card-summary-row > .column {
        flex: 1 1 100% !important;
        width: 100% !important;
    }
    .cb-debit-card {
        width: 100%;
        max-width: 400px;
        height: auto;
        min-height: 205px;
        padding: 18px 20px;
        margin: 4px auto 14px auto;
    }
    .cb-card-toggle-wrap { max-width: 400px; }
    .cb-card-top { margin-bottom: 14px; gap: 8px; }
    .cb-card-badge { white-space: nowrap; flex-shrink: 0; }
    .cb-chip { width: 38px; height: 27px; margin-bottom: 12px; }
    .cb-card-acc-row { margin-bottom: 10px; gap: 6px; font-size: 0.78rem; }
    .cb-card-acc-num { white-space: nowrap; }
    .cb-card-acc-row .ci-copy-btn,
    .cb-card-number-row .ci-copy-btn { white-space: nowrap; flex-shrink: 0; }
    .cb-card-number-row { margin: 8px 0 12px 0; gap: 8px; }
    .cb-card-number { font-size: 1.08rem; letter-spacing: 0.08em; margin-bottom: 12px; word-break: normal; overflow-wrap: normal; }
    .cb-card-bottom { gap: 10px; }
    .cb-card-balance-row { margin-top: 12px; padding-top: 10px; }
    .cb-card-balance-val { font-size: 1.05rem; white-space: nowrap; }
    .cb-stats-grid,
    .cb-tier-benefits-row,
    .cb-analytics-grid,
    .cb-chart-grid,
    .cb-goal-summary,
    .cb-goal-grid,
    .cb-stmt-grid,
    .cb-fx-grid,
    .cb-inv-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .cb-stat-card,
    .cb-tier-banner,
    .cb-tier-benefit-item,
    .cb-analytics-card,
    .cb-chart-box,
    .cb-goal-card,
    .cb-stmt-card,
    .cb-fx-card,
    .cb-inv-card,
    .cb-wealth-hero,
    .cb-locked-card,
    .cb-trf-preview,
    .cb-otp-card {
        min-width: 0;
        max-width: 100%;
        box-sizing: border-box;
    }
}

@media (max-width: 640px) {
    .cb-debit-card { max-width: 390px; min-height: 190px; padding: 16px 16px; }
    .cb-card-toggle-wrap { max-width: 390px; }
    .cb-card-number { font-size: 0.98rem; letter-spacing: 0.06em; }
    .cb-otp-code { font-size: 1.2rem; letter-spacing: 0.16em; }
    .cb-stats-grid,
    .cb-tier-benefits-row,
    .cb-analytics-grid,
    .cb-chart-grid,
    .cb-goal-summary,
    .cb-goal-grid,
    .cb-stmt-grid,
    .cb-fx-grid,
    .cb-inv-grid {
        grid-template-columns: 1fr !important;
    }
}

@media (max-width: 520px) {
    .cb-stats-grid,
    .cb-tier-benefits-row,
    .cb-analytics-grid,
    .cb-chart-grid,
    .cb-goal-summary,
    .cb-goal-grid,
    .cb-stmt-grid,
    .cb-fx-grid,
    .cb-inv-grid {
        grid-template-columns: 1fr !important;
    }
    .cb-tier-banner,
    .cb-stat-card,
    .cb-wealth-hero,
    .cb-locked-card,
    .cb-trf-preview,
    .cb-otp-card {
        padding: 12px 12px;
    }
    .cb-tier-head,
    .cb-card-top,
    .cb-card-balance-row,
    .cb-bar-meta,
    .cb-goal-head,
    .cb-job-head {
        flex-wrap: wrap;
    }
    .cb-stat-value,
    .cb-tier-meta,
    .cb-wealth-val,
    .cb-fx-bal {
        overflow-wrap: anywhere;
        word-break: break-word;
    }
}

@media (max-width: 420px) {
    .cb-debit-card { padding: 14px 14px; min-height: 180px; }
    .cb-card-number { font-size: 0.9rem; letter-spacing: 0.04em; }
    .cb-bank-brand { font-size: 0.92rem; }
    .cb-card-badge { font-size: 9.5px; padding: 3px 8px; }
    .cb-card-bottom { flex-wrap: wrap; gap: 10px; }
    .cb-stats-grid { grid-template-columns: 1fr !important; }
    .cb-tier-top, .cb-wealth-top { flex-direction: column; align-items: flex-start; gap: 6px; }
}
"""


WORK_CSS = SHARED_BASE_CSS + """
:root,
html[data-ci-theme="light"],
html[data-ci-theme="light"] .gradio-container {
    --ci-accent: #b45309;
    --ci-accent-hover: #92400e;
    --ci-accent-soft: #fffbeb;
    --ci-accent-text: #78350f;
    --ci-accent-border: #fcd34d;
    --ci-accent-ring: rgba(180, 83, 9, 0.18);
    --ci-bg-glow-1: rgba(217, 119, 6, 0.07);
    --ci-bg-glow-2: rgba(124, 58, 237, 0.05);
    --cw-violet: #7c3aed;
    --cw-violet-soft: #f5f3ff;
    --cw-violet-border: #c4b5fd;
    --cw-gold-bright: #d97706;
}

html[data-ci-theme="dark"],
html[data-ci-theme="dark"] .gradio-container {
    --ci-accent: #d97706;
    --ci-accent-hover: #f59e0b;
    --ci-accent-soft: rgba(245, 158, 11, 0.16);
    --ci-accent-text: #fcd34d;
    --ci-accent-border: rgba(245, 158, 11, 0.38);
    --ci-accent-ring: rgba(245, 158, 11, 0.25);
    --ci-bg-glow-1: rgba(217, 119, 6, 0.13);
    --ci-bg-glow-2: rgba(139, 92, 246, 0.11);
    --cw-violet: #a78bfa;
    --cw-violet-soft: rgba(139, 92, 246, 0.16);
    --cw-violet-border: rgba(167, 139, 250, 0.38);
    --cw-gold-bright: #fbbf24;
}

.cw-shell { max-width: 1180px; margin: 0 auto; }

/* Card Terminal Preview on Login */
.cw-card-preview {
    background: radial-gradient(circle at 86% 16%, rgba(245, 158, 11, 0.30) 0%, transparent 45%),
                radial-gradient(circle at 12% 90%, rgba(139, 92, 246, 0.28) 0%, transparent 48%),
                linear-gradient(135deg, #1e1b4b 0%, #0f172a 56%, #451a03 100%);
    color: #f8fafc !important;
    border-radius: 16px;
    padding: 20px 22px;
    margin-bottom: 14px;
    border: 1px solid rgba(252, 211, 77, 0.28);
    box-shadow: 0 14px 28px rgba(15, 23, 42, 0.28);
}
.cw-card-preview * { color: #f8fafc; }
.cw-cp-top { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 12px; }
.cw-cp-brand { font-size: 0.92rem; font-weight: 800; letter-spacing: 0.08em; text-transform: uppercase; color: #fcd34d !important; }
.cw-cp-tag { font-size: 10px; font-weight: 700; padding: 3px 9px; border-radius: 999px; background: rgba(255, 255, 255, 0.14); letter-spacing: 0.06em; text-transform: uppercase; }
.cw-cp-num { font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 1.15rem; font-weight: 700; letter-spacing: 0.14em; margin-bottom: 10px; }
.cw-cp-hint { font-size: 0.8rem; color: #cbd5e1 !important; line-height: 1.45; margin: 0; }

/* Event Multiplier Banner */
.cw-event-banner {
    background: linear-gradient(90deg, rgba(217, 119, 6, 0.18) 0%, rgba(124, 58, 237, 0.18) 100%);
    border: 1px solid var(--ci-accent-border);
    border-left: 4px solid var(--cw-gold-bright);
    border-radius: 12px;
    padding: 12px 16px;
    margin: 6px 0 12px 0;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
}
.cw-event-badge {
    font-size: 11px;
    font-weight: 800;
    padding: 3px 10px;
    border-radius: 999px;
    background: var(--ci-accent);
    color: #ffffff !important;
    letter-spacing: 0.06em;
    text-transform: uppercase;
}
.cw-event-text { font-size: 0.9rem; font-weight: 600; color: var(--ci-text-heading) !important; flex: 1; }

/* Career Rank Hero + XP Bar */
.cw-career-hero {
    background: linear-gradient(135deg, var(--ci-surface) 0%, var(--ci-surface-subtle) 100%);
    border: 1px solid var(--ci-border-strong);
    border-left: 4px solid var(--cw-violet);
    border-radius: 14px;
    padding: 16px 20px;
    margin: 8px 0 14px 0;
    box-shadow: var(--ci-shadow-sm);
}
.cw-career-top {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
    margin-bottom: 10px;
}
.cw-rank-group { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.cw-rank-pill {
    font-size: 11px;
    font-weight: 800;
    padding: 4px 10px;
    border-radius: 999px;
    background: var(--cw-violet-soft);
    color: var(--cw-violet) !important;
    border: 1px solid var(--cw-violet-border);
    text-transform: uppercase;
    letter-spacing: 0.05em;
}
.cw-rank-title { font-size: 1.15rem; font-weight: 800; color: var(--ci-text-heading) !important; }
.cw-streak-pill {
    font-size: 12px;
    font-weight: 700;
    padding: 4px 12px;
    border-radius: 999px;
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}
.cw-xp-meta {
    display: flex;
    justify-content: space-between;
    font-size: 12px;
    color: var(--ci-text-muted) !important;
    margin-bottom: 6px;
    font-variant-numeric: tabular-nums;
}
.cw-xp-track {
    width: 100%;
    height: 10px;
    background: var(--ci-surface-muted);
    border-radius: 999px;
    overflow: hidden;
    border: 1px solid var(--ci-border);
}
.cw-xp-fill {
    height: 100%;
    background: linear-gradient(90deg, var(--cw-violet) 0%, var(--cw-gold-bright) 100%);
    border-radius: 999px;
    transition: width 0.35s ease;
}

/* KPI Grid */
.cw-stats-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 14px;
    margin: 6px 0 18px 0;
}
.cw-stat-card {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border-strong);
    border-top: 3px solid var(--ci-accent);
    border-radius: 12px;
    padding: 15px 18px;
    box-shadow: var(--ci-shadow-sm);
}
.cw-stat-card-violet { border-top-color: var(--cw-violet); }
.cw-stat-label { font-size: 11.5px; font-weight: 700; color: var(--ci-text-muted) !important; margin-bottom: 5px; text-transform: uppercase; letter-spacing: 0.05em; }
.cw-stat-value { font-size: 1.35rem; font-weight: 800; color: var(--ci-text-heading) !important; font-variant-numeric: tabular-nums; }
.cw-stat-sub { font-size: 11.5px; color: var(--ci-text-muted) !important; margin-top: 3px; }

/* Slot Mini Cabinet — 3D Vertical Reels, Skins, Confetti & Anti-Spoiler Result */
@keyframes cwReelPop {
    0% { transform: scale(0.86) translateY(-6px); opacity: 0.55; }
    65% { transform: scale(1.06) translateY(2px); opacity: 1; }
    100% { transform: scale(1) translateY(0); opacity: 1; }
}
@keyframes cwJackpotGlow {
    0%, 100% { box-shadow: 0 0 18px rgba(245, 158, 11, 0.35), 0 18px 36px rgba(15, 23, 42, 0.38); }
    50% { box-shadow: 0 0 42px rgba(251, 191, 36, 0.85), 0 18px 36px rgba(15, 23, 42, 0.38); }
}
@keyframes cwSuspensePulse {
    0%, 100% { box-shadow: 0 0 12px rgba(251, 191, 36, 0.55), inset 0 6px 12px rgba(0, 0, 0, 0.25); transform: scale(1); }
    50% { box-shadow: 0 0 28px rgba(251, 191, 36, 0.98), inset 0 6px 12px rgba(0, 0, 0, 0.15); transform: scale(1.03); }
}
@keyframes cwConfettiFall {
    0% { transform: translateY(-24px) rotate(0deg) scale(1); opacity: 1; }
    80% { opacity: 1; }
    100% { transform: translateY(340px) rotate(680deg) scale(0.85); opacity: 0; }
}

.cw-slot-cabinet {
    --cw-cab-accent: #fcd34d;
    --cw-cab-border: rgba(252, 211, 77, 0.42);
    position: relative;
    overflow: hidden;
    background: radial-gradient(circle at 50% 0%, rgba(245, 158, 11, 0.20) 0%, transparent 56%),
                linear-gradient(160deg, #1e1b4b 0%, #0f172a 58%, #1c1917 100%);
    border: 2px solid var(--cw-cab-border);
    border-radius: 20px;
    padding: 14px 18px 16px 18px;
    text-align: center;
    box-shadow: 0 18px 36px rgba(15, 23, 42, 0.38);
    margin-bottom: 8px;
}
.cw-skin-imperial_gold {
    --cw-cab-accent: #fcd34d;
    --cw-cab-border: rgba(252, 211, 77, 0.48);
    background: radial-gradient(circle at 50% 0%, rgba(245, 158, 11, 0.26) 0%, transparent 58%),
                linear-gradient(160deg, #271a06 0%, #111827 56%, #1c1917 100%);
}
.cw-skin-cyber_neon {
    --cw-cab-accent: #22d3ee;
    --cw-cab-border: rgba(34, 211, 238, 0.50);
    background: radial-gradient(circle at 50% 0%, rgba(168, 85, 247, 0.28) 0%, transparent 58%),
                radial-gradient(circle at 85% 95%, rgba(34, 211, 238, 0.22) 0%, transparent 52%),
                linear-gradient(160deg, #1e103d 0%, #0b1120 62%, #082f49 100%);
}
.cw-skin-emerald_royale {
    --cw-cab-accent: #34d399;
    --cw-cab-border: rgba(52, 211, 153, 0.46);
    background: radial-gradient(circle at 50% 0%, rgba(16, 185, 129, 0.26) 0%, transparent 58%),
                linear-gradient(160deg, #064e3b 0%, #0f172a 60%, #022c22 100%);
}
.cw-skin-midnight_obsidian {
    --cw-cab-accent: #e2e8f0;
    --cw-cab-border: rgba(148, 163, 184, 0.44);
    background: radial-gradient(circle at 50% 0%, rgba(148, 163, 184, 0.16) 0%, transparent 56%),
                linear-gradient(160deg, #020617 0%, #111827 55%, #09090b 100%);
}
.cw-slot-cabinet.cw-slot-jackpot { animation: cwJackpotGlow 1.5s ease-in-out infinite; border-color: #fbbf24; }

.cw-confetti-layer {
    position: absolute;
    inset: 0;
    pointer-events: none;
    overflow: hidden;
    z-index: 6;
}
.cw-confetti-piece {
    position: absolute;
    top: -14px;
    width: 9px;
    height: 15px;
    border-radius: 2px;
    animation: cwConfettiFall linear forwards;
    opacity: 0;
}

.cw-slot-topbar {
    position: relative;
    z-index: 3;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    margin-bottom: 10px;
}
.cw-slot-head {
    font-size: 0.78rem;
    font-weight: 800;
    letter-spacing: 0.15em;
    text-transform: uppercase;
    color: var(--cw-cab-accent) !important;
    text-align: left;
}
.cw-slot-pills {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
}
.cw-pity-pill, .cw-limit-pill {
    font-size: 11px;
    font-weight: 700;
    padding: 4px 10px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.10);
    color: #f1f5f9 !important;
    border: 1px solid rgba(255, 255, 255, 0.22);
    font-variant-numeric: tabular-nums;
}
.cw-pity-pill-hot {
    background: rgba(245, 158, 11, 0.28);
    border-color: #fbbf24;
    color: #fef08a !important;
}
.cw-sound-btn {
    border: 1px solid rgba(255, 255, 255, 0.28);
    background: rgba(15, 23, 42, 0.55);
    color: #f8fafc !important;
    font-size: 11px;
    font-weight: 700;
    padding: 4px 11px;
    border-radius: 999px;
    cursor: pointer;
    transition: background 0.15s ease, border-color 0.15s ease;
}
.cw-sound-btn:hover { background: rgba(255, 255, 255, 0.18); border-color: var(--cw-cab-accent); }

.cw-slot-stage {
    position: relative;
    display: flex;
    justify-content: center;
    align-items: center;
    padding: 8px 8px;
    margin: 0 auto 10px auto;
    max-width: 390px;
    border-radius: 18px;
    background: rgba(0, 0, 0, 0.34);
    border: 1px solid rgba(255, 255, 255, 0.14);
    box-shadow: inset 0 8px 20px rgba(0, 0, 0, 0.55);
}
.cw-payline {
    position: absolute;
    left: 6px;
    right: 6px;
    top: 50%;
    height: 2px;
    transform: translateY(-50%);
    background: linear-gradient(90deg, transparent 0%, var(--cw-cab-accent) 18%, var(--cw-cab-accent) 82%, transparent 100%);
    opacity: 0.42;
    pointer-events: none;
    z-index: 4;
}
.cw-slot-reels {
    position: relative;
    z-index: 2;
    display: flex;
    justify-content: center;
    align-items: center;
    gap: 14px;
}
.cw-reel-window {
    position: relative;
    width: 96px;
    height: 112px;
    border-radius: 16px;
    overflow: hidden;
    border: 3px solid #cbd5e1;
    box-shadow: inset 0 8px 16px rgba(15, 23, 42, 0.25), 0 8px 18px rgba(0, 0, 0, 0.45);
    transition: border-color 0.25s ease, box-shadow 0.25s ease;
}
.cw-reel-window::before,
.cw-reel-window::after {
    content: "";
    position: absolute;
    left: 0;
    right: 0;
    height: 28px;
    pointer-events: none;
    z-index: 3;
}
.cw-reel-window::before { top: 0; background: linear-gradient(180deg, rgba(15, 23, 42, 0.42) 0%, transparent 100%); }
.cw-reel-window::after { bottom: 0; background: linear-gradient(0deg, rgba(15, 23, 42, 0.42) 0%, transparent 100%); }

.cw-reel-strip {
    display: flex;
    flex-direction: column;
    will-change: transform;
    transform: translateY(0px);
}
.cw-reel-strip.is-spinning { filter: blur(0.9px); }

.cw-reel-cell {
    height: 112px;
    min-height: 112px;
    width: 100%;
    display: flex;
    align-items: center;
    justify-content: center;
    font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 3.1rem;
    font-weight: 900;
    line-height: 1;
    user-select: none;
}

/* 3 Gaya Angka Reel */
.cw-rstyle-classic {
    background: linear-gradient(180deg, #f8fafc 0%, #e2e8f0 50%, #f8fafc 100%);
    color: #0f172a !important;
}
.cw-rstyle-classic .cw-reel-cell { color: #0f172a !important; }

.cw-rstyle-metallic_gold {
    background: linear-gradient(180deg, #fef9c3 0%, #f59e0b 48%, #fef08a 100%);
    border-color: #fbbf24;
    color: #451a03 !important;
}
.cw-rstyle-metallic_gold .cw-reel-cell { color: #451a03 !important; text-shadow: 0 2px 0 rgba(255, 255, 255, 0.35); }

.cw-rstyle-neon_glow {
    background: linear-gradient(180deg, #090d16 0%, #111827 50%, #090d16 100%);
    border-color: var(--cw-cab-accent);
    color: var(--cw-cab-accent) !important;
}
.cw-rstyle-neon_glow .cw-reel-cell {
    color: var(--cw-cab-accent) !important;
    text-shadow: 0 0 12px var(--cw-cab-accent), 0 0 22px rgba(255, 255, 255, 0.25);
}

/* Status Reel */
.cw-reel-suspense {
    border-color: #fbbf24 !important;
    animation: cwSuspensePulse 0.42s ease-in-out infinite !important;
}
.cw-reel-win {
    border-color: #f59e0b !important;
    box-shadow: 0 0 18px rgba(245, 158, 11, 0.55), inset 0 6px 12px rgba(15, 23, 42, 0.18) !important;
}
.cw-reel-jackpot {
    border-color: #fef08a !important;
    box-shadow: 0 0 28px rgba(251, 191, 36, 0.88), inset 0 6px 12px rgba(15, 23, 42, 0.12) !important;
    animation: cwReelPop 0.38s ease-out;
}
.cw-reel-miss { border-color: #64748b !important; opacity: 0.84; }

.cw-slot-banner {
    display: inline-block;
    padding: 6px 18px;
    border-radius: 999px;
    font-size: 0.84rem;
    font-weight: 800;
    letter-spacing: 0.07em;
    background: rgba(255, 255, 255, 0.10);
    color: #f8fafc !important;
    border: 1px solid rgba(255, 255, 255, 0.20);
    transition: background 0.25s ease, border-color 0.25s ease, color 0.25s ease;
}
.cw-slot-banner-win { background: rgba(245, 158, 11, 0.28); color: #fef08a !important; border-color: #fbbf24; }
.cw-slot-banner-miss { background: rgba(239, 68, 68, 0.22); color: #fca5a5 !important; border-color: rgba(248, 113, 113, 0.50); }

/* Anti-Spoiler Minimalist 3-Column HUD Result Strip & Multi-Spin Chips */
.cw-slot-result-panel {
    width: 100%;
    max-width: 760px;
    height: 172px;
    margin: 10px auto 0 auto;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    overflow: hidden;
    opacity: 0;
    visibility: hidden;
    pointer-events: none;
    transform: translateY(6px);
    transition: opacity 0.3s ease, transform 0.3s ease, visibility 0.3s ease;
}
.cw-slot-result-panel.cw-result-multi {
    justify-content: flex-start;
}
.cw-slot-result-panel.is-revealed {
    opacity: 1;
    visibility: visible;
    pointer-events: auto;
    transform: translateY(0);
}
.cw-slot-cabinet.cw-slot-preview .cw-slot-result-panel {
    display: none;
}
.cw-result-idle-note {
    font-size: 0.78rem;
    color: rgba(148, 163, 184, 0.75) !important;
    letter-spacing: 0.02em;
}
.cw-result-hud {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    width: 100%;
    max-width: 390px;
    flex-shrink: 0;
    margin: 0 auto;
    background: rgba(15, 23, 42, 0.52);
    backdrop-filter: blur(8px);
    -webkit-backdrop-filter: blur(8px);
    border: 1px solid rgba(255, 255, 255, 0.13);
    border-radius: 14px;
    overflow: hidden;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.06);
}
.cw-hud-cell {
    padding: 8px 8px;
    text-align: center;
    border-right: 1px solid rgba(255, 255, 255, 0.09);
}
.cw-hud-cell:last-child { border-right: none; }
.cw-hud-label {
    font-size: 9.5px;
    font-weight: 700;
    letter-spacing: 0.10em;
    text-transform: uppercase;
    color: #94a3b8 !important;
    margin-bottom: 3px;
}
.cw-hud-val {
    font-size: 0.96rem;
    font-weight: 800;
    color: #f8fafc !important;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
}
.cw-hud-pos { color: #34d399 !important; }
.cw-hud-gold { color: #fde047 !important; }
.cw-hud-neg { color: #fb7185 !important; }
.cw-hud-xp { color: #c4b5fd !important; }

.cw-result-tags {
    display: flex;
    justify-content: center;
    gap: 6px;
    flex-wrap: wrap;
    flex-shrink: 0;
    margin-top: 6px;
}
.cw-slot-result-badge {
    display: inline-block;
    font-size: 0.74rem;
    font-weight: 800;
    padding: 2px 9px;
    border-radius: 999px;
    background: rgba(167, 139, 250, 0.22);
    border: 1px solid rgba(167, 139, 250, 0.48);
    color: #ddd6fe !important;
}

.cw-round-chips {
    width: 100%;
    flex: 1 1 auto;
    min-height: 0;
    max-height: 104px;
    overflow-y: auto;
    overscroll-behavior: contain;
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    align-content: flex-start;
    gap: 6px;
    margin-top: 8px;
    padding: 6px 8px;
    border-radius: 10px;
    background: rgba(15, 23, 42, 0.36);
    border: 1px solid rgba(255, 255, 255, 0.10);
    scrollbar-width: thin;
    scrollbar-color: rgba(148, 163, 184, 0.45) transparent;
}
.cw-round-chips::-webkit-scrollbar { width: 6px; }
.cw-round-chips::-webkit-scrollbar-track { background: transparent; }
.cw-round-chips::-webkit-scrollbar-thumb {
    background: rgba(148, 163, 184, 0.45);
    border-radius: 999px;
}
.cw-round-chips::-webkit-scrollbar-thumb:hover {
    background: rgba(148, 163, 184, 0.7);
}
.cw-rchip {
    font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 11px;
    font-weight: 600;
    padding: 3px 8px;
    border-radius: 8px;
    border: 1px solid rgba(255, 255, 255, 0.11);
    background: rgba(15, 23, 42, 0.46);
    color: #94a3b8 !important;
    white-space: nowrap;
}
.cw-rchip-win {
    border-color: rgba(52, 211, 153, 0.45);
    background: rgba(16, 185, 129, 0.14);
    color: #a7f3d0 !important;
}
.cw-rchip-jp {
    border-color: #fbbf24;
    background: rgba(245, 158, 11, 0.24);
    color: #fef08a !important;
    font-weight: 800;
}

.cw-maint-box {
    background: var(--ci-danger-bg);
    border: 1px solid var(--ci-danger-border);
    border-left: 4px solid var(--ci-danger-text);
    border-radius: var(--ci-radius-md);
    padding: 14px 18px;
    margin-bottom: 12px;
    font-size: 0.92rem;
    color: var(--ci-danger-text) !important;
}

.cw-stats-pending {
    filter: blur(5px);
    opacity: 0.55;
    transition: filter 0.18s ease, opacity 0.18s ease;
    pointer-events: none;
    user-select: none;
}

.cw-rtp-box {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-left: 4px solid var(--cw-violet);
    border-radius: 12px;
    padding: 14px 16px;
    margin: 10px 0 12px 0;
}
.cw-rtp-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(145px, 1fr));
    gap: 10px;
    margin-top: 8px;
}
.cw-rtp-metric {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border);
    border-radius: 10px;
    padding: 10px 12px;
}
.cw-rtp-metric span { display: block; font-size: 11px; font-weight: 700; text-transform: uppercase; color: var(--ci-text-muted) !important; margin-bottom: 3px; }
.cw-rtp-metric strong { font-size: 1.15rem; font-weight: 800; color: var(--ci-text-heading) !important; font-variant-numeric: tabular-nums; }
.cw-rtp-good strong { color: #047857 !important; }
.cw-rtp-warn strong { color: #b45309 !important; }
html[data-ci-theme="dark"] .cw-rtp-good strong { color: #34d399 !important; }
html[data-ci-theme="dark"] .cw-rtp-warn strong { color: #fbbf24 !important; }
.cw-rtp-note { font-size: 11.5px; color: var(--ci-text-muted) !important; margin-top: 8px; }

.cw-payout-details {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border);
    border-radius: 10px;
    padding: 6px 12px;
}
.cw-payout-summary {
    cursor: pointer;
    font-size: 0.82rem;
    font-weight: 700;
    color: var(--ci-text-secondary) !important;
    list-style: none;
    display: flex;
    align-items: center;
    justify-content: space-between;
    user-select: none;
}
.cw-payout-summary::-webkit-details-marker { display: none; }
.cw-payout-summary::after {
    content: "▾";
    font-size: 0.85rem;
    color: var(--ci-accent-text);
    transition: transform 0.2s ease;
}
.cw-payout-details[open] .cw-payout-summary::after {
    transform: rotate(180deg);
}
.cw-payout-details[open] .cw-payout-grid {
    margin-top: 8px;
}
.cw-payout-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(145px, 1fr));
    gap: 8px;
    margin-top: 8px;
}
.cw-payout-item {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border);
    border-radius: 10px;
    padding: 8px 10px;
    font-size: 0.82rem;
}
.cw-payout-item strong { display: block; color: var(--ci-text-heading) !important; margin-bottom: 2px; }
.cw-payout-item span { color: var(--ci-accent-text) !important; font-weight: 700; font-variant-numeric: tabular-nums; }

/* Quick Job Cards */
.cw-job-card {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-radius: 12px;
    padding: 16px 18px;
    margin-bottom: 8px;
    box-shadow: var(--ci-shadow-sm);
    transition: border-color 0.15s ease, transform 0.15s ease;
}
.cw-job-card:hover { border-color: var(--ci-accent); transform: translateY(-1px); }
.cw-job-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 6px; }
.cw-job-title { font-weight: 800; font-size: 1rem; color: var(--ci-text-heading) !important; }
.cw-job-badge {
    font-size: 10.5px; font-weight: 700; padding: 3px 9px; border-radius: 999px;
    background: var(--ci-accent-soft); color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border); text-transform: uppercase; letter-spacing: 0.04em;
}
.cw-job-desc { font-size: 0.86rem; color: var(--ci-text-muted) !important; margin-bottom: 12px; line-height: 1.45; }
.cw-job-footer { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
.cw-job-reward { font-size: 1.12rem; font-weight: 800; color: var(--ci-job-reward) !important; font-variant-numeric: tabular-nums; }
.cw-xp-pill {
    font-size: 11px; font-weight: 700; padding: 3px 9px; border-radius: 999px;
    background: var(--cw-violet-soft); color: var(--cw-violet) !important;
    border: 1px solid var(--cw-violet-border);
}

/* Interactive Challenge Cards */
.cw-brief-box, .cw-quiz-box {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-left: 4px solid var(--ci-accent);
    border-radius: 12px;
    padding: 16px 18px;
    margin-bottom: 12px;
}
.cw-brief-title { font-size: 1.04rem; font-weight: 800; color: var(--ci-text-heading) !important; margin-bottom: 6px; }
.cw-brief-text { font-size: 0.92rem; color: var(--ci-text-secondary) !important; line-height: 1.55; margin: 0; }
.cw-option-list { display: flex; flex-direction: column; gap: 9px; margin-top: 10px; }
.cw-prompt-choice {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border-strong);
    border-radius: 10px;
    padding: 11px 14px;
    font-size: 0.88rem;
    line-height: 1.45;
    color: var(--ci-text) !important;
}
.cw-opt-tag {
    display: inline-block;
    font-weight: 800;
    font-size: 0.78rem;
    padding: 2px 8px;
    border-radius: 6px;
    margin-right: 8px;
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}

/* Batch Verification Ticket (anti copy-paste) */
.cw-batch-ticket {
    background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%);
    color: #f8fafc !important;
    border: 1px solid rgba(167, 139, 250, 0.42);
    border-radius: 14px;
    padding: 22px 24px;
    text-align: center;
    margin-bottom: 12px;
    box-shadow: 0 12px 26px rgba(15, 23, 42, 0.28);
}
.cw-batch-ticket * { color: #f8fafc; }
.cw-batch-meta { font-size: 0.8rem; color: #cbd5e1 !important; margin-bottom: 12px; letter-spacing: 0.04em; text-transform: uppercase; }
.cw-batch-code {
    display: inline-block;
    font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 1.85rem;
    font-weight: 900;
    letter-spacing: 0.16em;
    padding: 12px 22px;
    border-radius: 10px;
    background: rgba(167, 139, 250, 0.14);
    border: 2px dashed #fcd34d;
    color: #fde68a !important;
    user-select: none;
    -webkit-user-select: none;
    -moz-user-select: none;
    -ms-user-select: none;
}
.cw-batch-hint { font-size: 0.78rem; color: #94a3b8 !important; margin-top: 10px; }

/* Badges Gallery */
.cw-badge-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 12px;
    margin: 8px 0 16px 0;
}
.cw-badge-card {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-accent-border);
    border-radius: 12px;
    padding: 14px 16px;
    box-shadow: var(--ci-shadow-sm);
}
.cw-badge-locked {
    border-color: var(--ci-border);
    border-style: dashed;
    opacity: 0.62;
}
.cw-badge-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 5px; }
.cw-badge-title { font-weight: 800; font-size: 0.94rem; color: var(--ci-text-heading) !important; }
.cw-badge-pill {
    font-size: 10px; font-weight: 800; padding: 2px 8px; border-radius: 999px;
    text-transform: uppercase; letter-spacing: 0.05em;
    background: var(--ci-accent-soft); color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}
.cw-badge-pill-locked { background: var(--ci-surface-muted); color: var(--ci-text-muted) !important; border-color: var(--ci-border-strong); }
.cw-badge-desc { font-size: 0.82rem; color: var(--ci-text-muted) !important; line-height: 1.4; }

/* 2-Panel Control Cards (Putar Tunggal 1x vs Paket Multi-Spin) */
.cw-ctrl-card {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border-strong);
    border-radius: 14px;
    padding: 12px 14px;
    gap: 8px !important;
    box-shadow: var(--ci-shadow-sm);
}
.cw-ctrl-single { border-top: 3px solid var(--ci-accent); }
.cw-ctrl-multi { border-top: 3px solid var(--cw-violet); }
.cw-ctrl-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
    margin-bottom: 2px;
}
.cw-ctrl-badge-single {
    font-size: 10.5px;
    font-weight: 800;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    padding: 3px 10px;
    border-radius: 999px;
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}
.cw-ctrl-badge-multi {
    font-size: 10.5px;
    font-weight: 800;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    padding: 3px 10px;
    border-radius: 999px;
    background: var(--cw-violet-soft);
    color: var(--cw-violet) !important;
    border: 1px solid var(--cw-violet-border);
}
.cw-ctrl-note {
    font-size: 0.78rem;
    color: var(--ci-text-muted) !important;
    margin: 0;
    line-height: 1.4;
}

/* Dynamic Rectangular Multi-Spin Grid */
.cw-multi-btn-grid {
    display: grid !important;
    grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
    gap: 8px !important;
    padding: 0 !important;
}
.cw-multi-pkg-btn {
    margin: 0 !important;
    min-width: 0 !important;
}
.cw-multi-pkg-btn button {
    width: 100% !important;
    min-height: 40px !important;
    border-radius: 10px !important;
    font-weight: 700 !important;
    font-size: 0.86rem !important;
}

/* Skip Auto-Spin Button inside Cabinet */
.cw-skip-btn {
    display: none;
    border: 1px solid #fbbf24;
    background: rgba(245, 158, 11, 0.24);
    color: #fef08a !important;
    font-size: 11px;
    font-weight: 800;
    padding: 4px 11px;
    border-radius: 999px;
    cursor: pointer;
    transition: background 0.15s ease;
}
.cw-skip-btn:hover { background: rgba(245, 158, 11, 0.42); }
.cw-skip-btn.is-visible { display: inline-block; }

/* Progressive Round Chip Pop-in Animation */
@keyframes cwChipPop {
    0% { opacity: 0; transform: scale(0.82) translateY(4px); }
    100% { opacity: 1; transform: scale(1) translateY(0); }
}
.cw-rchip-anim { animation: cwChipPop 0.24s ease-out forwards; }

/* Admin Bet Options Chip Preview */
.cw-admin-chips {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin: 6px 0 10px 0;
}
.cw-admin-chip {
    display: inline-flex;
    align-items: center;
    padding: 6px 13px;
    border-radius: 9px;
    font-size: 0.86rem;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text) !important;
    border: 1px solid var(--ci-accent-border);
}

/* Non-destructive Spin Button Locking (preserves Gradio/Svelte reactive text nodes) */
.cw-btn-spinning {
    opacity: 0.72 !important;
    cursor: wait !important;
    pointer-events: none !important;
    animation: cwBtnPulse 1.1s ease-in-out infinite;
}
@keyframes cwBtnPulse {
    0%, 100% { filter: brightness(1); }
    50% { filter: brightness(1.12); }
}

/* Ticket Cost Pill for Mini-Games when Ticket Requirement is Enabled */
.cw-ticket-cost-pill {
    font-size: 11px;
    font-weight: 700;
    padding: 3px 9px;
    border-radius: 999px;
    background: var(--ci-warn-bg);
    color: var(--ci-warn-text) !important;
    border: 1px solid var(--ci-warn-border);
}

/* Info Callout (also useful for /bank -> /work CTA) */
.cw-cta-card {
    background: linear-gradient(135deg, var(--ci-accent-soft) 0%, var(--ci-surface-subtle) 100%);
    border: 1px solid var(--ci-accent-border);
    border-radius: 12px;
    padding: 16px 18px;
    margin-bottom: 12px;
}

/* 2-Column Sticky Slot Mini Workspace */
.cw-slot-card {
    padding: 14px 16px !important;
    gap: 10px !important;
    overflow: visible !important;
}
.cw-slot-intro {
    margin: 0 !important;
}
.cw-slot-intro p {
    margin: 0 !important;
    font-size: 0.88rem !important;
    line-height: 1.4 !important;
}
.cw-slot-workspace {
    align-items: flex-start !important;
    gap: 14px !important;
    overflow: visible !important;
}
.cw-slot-stage-col {
    gap: 0 !important;
}
.cw-slot-ctrl-col {
    gap: 10px !important;
}
@media (min-width: 960px) {
    .cw-slot-stage-col {
        position: sticky !important;
        top: 12px !important;
        align-self: flex-start !important;
    }
}
@media (max-width: 959px) {
    .cw-slot-workspace {
        flex-direction: column !important;
    }
    .cw-slot-stage-col {
        position: static !important;
        width: 100% !important;
    }
    .cw-slot-ctrl-col {
        width: 100% !important;
    }
}

@media (max-width: 900px) {
    .cw-shell { width: 100%; max-width: 100%; min-width: 0; box-sizing: border-box; }
    .cw-shell > div { min-width: 0 !important; max-width: 100% !important; box-sizing: border-box !important; }
    .cw-card-preview {
        width: 100%;
        max-width: 420px;
        height: auto;
        min-height: 150px;
        margin: 0 auto 14px auto;
        padding: 16px 18px;
    }
    .cw-cp-tag { white-space: nowrap; flex-shrink: 0; }
    .cw-cp-num { font-size: 1.04rem; letter-spacing: 0.1em; word-break: normal; overflow-wrap: normal; }
    .cw-stats-grid,
    .cw-badge-grid,
    .cw-rtp-grid,
    .cw-payout-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .cw-event-banner,
    .cw-career-hero,
    .cw-stat-card,
    .cw-card-preview,
    .cw-slot-cabinet,
    .cw-ctrl-card,
    .cw-job-card,
    .cw-badge-card,
    .cw-brief-box,
    .cw-quiz-box,
    .cw-batch-ticket,
    .cw-rtp-box {
        min-width: 0;
        max-width: 100%;
        box-sizing: border-box;
    }
}

@media (max-width: 640px) {
    .cw-card-preview { max-width: 390px; padding: 14px 14px; min-height: 135px; }
    .cw-cp-num { font-size: 0.95rem; letter-spacing: 0.06em; }
    .cw-slot-cabinet { padding: 12px 12px 14px 12px; }
    .cw-slot-topbar { flex-wrap: wrap; gap: 6px 8px; margin-bottom: 8px; align-items: center; justify-content: space-between; }
    .cw-slot-head { font-size: 0.7rem; letter-spacing: 0.08em; line-height: 1.3; flex: 1 1 auto; min-width: 0; }
    .cw-slot-pills { gap: 6px; flex-wrap: wrap; flex-shrink: 0; }
    .cw-sound-btn, .cw-limit-pill, .cw-pity-pill { font-size: 10.5px; padding: 3px 9px; white-space: nowrap; }
    .cw-slot-stage { padding: 6px 6px; margin-bottom: 8px; max-width: 100%; }
    .cw-reel-window { width: 78px; height: 92px; border-radius: 13px; }
    .cw-reel-cell { height: 92px; min-height: 92px; font-size: 2.35rem; }
    .cw-slot-reels { gap: 10px; }
    .cw-slot-banner { font-size: 0.76rem; padding: 5px 12px; letter-spacing: 0.05em; }
    .cw-slot-result-panel { height: auto !important; min-height: 68px; overflow: visible !important; margin-top: 8px; }
    .cw-slot-result-panel.cw-result-multi { justify-content: flex-start; }
    .cw-result-hud { grid-template-columns: repeat(3, minmax(0, 1fr)) !important; max-width: 100%; gap: 0; border-radius: 12px; }
    .cw-hud-cell { padding: 6px 4px; min-width: 0; }
    .cw-hud-label { font-size: 8.5px; letter-spacing: 0.05em; margin-bottom: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .cw-hud-val { font-size: 0.8rem; font-variant-numeric: tabular-nums; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .cw-round-chips { display: flex !important; flex-wrap: wrap !important; justify-content: center !important; align-content: flex-start; flex: 0 0 auto !important; width: 100%; box-sizing: border-box; max-height: 180px !important; overflow-y: auto !important; -webkit-overflow-scrolling: touch; gap: 5px; margin-top: 8px; padding: 6px 6px; }
    .cw-rchip { font-size: 10.5px; padding: 3px 7px; font-variant-numeric: tabular-nums; }
    .cw-stats-grid,
    .cw-badge-grid,
    .cw-rtp-grid,
    .cw-payout-grid {
        grid-template-columns: 1fr !important;
    }
    .cw-multi-btn-grid { grid-template-columns: 1fr !important; }
    .cw-batch-code { font-size: 1.3rem; letter-spacing: 0.1em; padding: 10px 14px; }
}

@media (max-width: 520px) {
    .cw-stats-grid,
    .cw-badge-grid,
    .cw-rtp-grid,
    .cw-payout-grid,
    .cw-multi-btn-grid {
        grid-template-columns: 1fr !important;
    }
    .cw-event-banner,
    .cw-career-hero,
    .cw-stat-card,
    .cw-card-preview {
        padding: 12px 12px;
    }
    .cw-career-top,
    .cw-xp-meta,
    .cw-job-head,
    .cw-job-footer,
    .cw-cp-top,
    .cw-slot-topbar {
        flex-wrap: wrap;
    }
    .cw-event-text,
    .cw-rank-title,
    .cw-stat-value,
    .cw-batch-code {
        overflow-wrap: anywhere;
        word-break: break-word;
    }
}

@media (max-width: 420px) {
    .cw-slot-cabinet { padding: 12px 10px !important; }
    .cw-reel-window { width: 68px; height: 84px; }
    .cw-reel-cell { height: 84px; min-height: 84px; font-size: 2.05rem; }
    .cw-slot-reels { gap: 8px; }
    .cw-result-hud { grid-template-columns: repeat(3, minmax(0, 1fr)) !important; }
    .cw-hud-cell { padding: 5px 3px; }
    .cw-hud-label { font-size: 8px; letter-spacing: 0.03em; }
    .cw-hud-val { font-size: 0.75rem; }
    .cw-stats-grid { grid-template-columns: 1fr !important; }
}
"""
