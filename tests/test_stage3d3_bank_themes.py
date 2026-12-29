"""Bank-only visual styles through the production portal mounts."""

import re
from shutil import which
import subprocess
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import auth
import bank_service
import work_service
from main import _create_portal_app
from ui_theme import BANK_CSS, DARK_MODE_HEAD, UI_ENHANCE_JS


class BankThemesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (patch.object(auth, "get_browser_state_secret", return_value="app-theme-fixture-secret"),
              patch.object(bank_service, "get_bank_browser_state_secret", return_value="bank-theme-fixture-secret"),
              patch.object(work_service, "get_work_browser_state_secret", return_value="work-theme-fixture-secret")):
            app = _create_portal_app()

        # The configuration requests do not start the production lifespan.
        client = TestClient(app, base_url="http://127.0.0.1:7860", client=("127.0.0.1", 12345))
        try:
            cls.configs = {}
            for portal in ("bank", "app", "work", "vault"):
                response = client.get(f"/{portal}/config")
                response.raise_for_status()
                cls.configs[portal] = response.json()
        finally:
            client.close()
        cls.config = cls.configs["bank"]
        cls.topbar, = [
            component["props"] for component in cls.config["components"]
            if component["type"] == "html" and 'id="bank-theme-select"' in component["props"]["value"]
        ]

    def test_mount_preserves_shared_theme_and_injects_styles_in_topbar(self):
        self.assertEqual(self.config["css"], BANK_CSS)
        self.assertEqual(self.config["head"], DARK_MODE_HEAD)
        self.assertEqual(self.config["js"], UI_ENHANCE_JS)
        markup = self.topbar["value"]
        self.assertIn("data-ci-theme-toggle", markup)
        self.assertIn('for="bank-theme-select"', markup)
        self.assertIn("Gaya tampilan", markup)
        self.assertEqual(re.findall(r'<option value="([^"]+)">', markup), [
            "default", "system", "modern", "old", "cyberpunk", "steampunk", "solarpunk",
        ])
        self.assertNotIn("data-bank-theme", self.config["css"] + self.config["head"])
        css = self.topbar["head"]
        for theme, color in (
            ("modern", "#60a5fa"), ("old", "#8f6e3f"), ("cyberpunk", "#22d3ee"),
            ("steampunk", "#d96f32"), ("solarpunk", "rgba(224,180,76,0.42)"),
        ):
            with self.subTest(theme=theme):
                self.assertRegex(css, rf'html\[data-bank-theme="{theme}"\]\s*\{{[^}}]*{re.escape(color)}')
        self.assertIn("@media (max-width: 900px)", css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)
        self.assertIn("font-variant-numeric: tabular-nums", css)
        self.assertNotIn("data:image/svg+xml", css)
        self.assertNotIn("clip-path", css)
        self.assertIn("--ci-accent: #0f766e;", self.config["css"])
        self.assertIn("--ci-accent: #0d9488;", self.config["css"])
        self.assertRegex(self.config["css"], r"\.cb-bar-transfer\s*\{[^}]*#38bdf8")

    def test_theme_is_only_in_the_bank_mount(self):
        for portal, config in self.configs.items():
            with self.subTest(portal=portal):
                markup = str(config)
                for marker in ("data-bank-theme", "bank-theme-select", "celeste_bank_theme_style",
                               "celeste_bank_follow_system"):
                    self.assertEqual(marker in markup, portal == "bank", marker)

    def test_auth_output_count_and_order(self):
        from bank_portal import AUTH_OUTPUT_COUNT, auth_transition_outputs
        import bank_portal

        expected = """
            bank_session_state bank_auth_view bank_app_view bank_header_md bank_customer_view bank_admin_view
            bank_stats_html bank_admin_stats_html bank_card_html bank_card_info_md bank_recent_table bank_otp_html
            bank_mutations_table bank_card_status bank_deposit_status bank_otp_status bank_transfer_status
            bank_transfer_policy_md bank_vault_id_state bank_account_switcher_dd bank_logout_all_btn
            bank_add_account_panel bank_add_acc_open_state bank_tab_user_box bank_card_revealed_state
            bank_toggle_card_btn auth_accounts_table auth_target_dd auth_treasury_md auth_treasury_table
            auth_sub_tax_input auth_trf_fee_input auth_trf_tax_input auth_allow_reg_cb auth_status_md
            bank_transfer_preview_html analytics_locked_html analytics_content_group analytics_month_dd
            analytics_report_html analytics_table goals_locked_html goals_content_group goals_summary_html
            goals_cards_html goals_select_dd goals_edit_dd stmt_locked_html stmt_content_group stmt_month_dd
            stmt_summary_html stmt_table stmt_dl_html_btn stmt_dl_csv_btn stmt_status_md prio_locked_html
            prio_content_group wealth_summary_html fx_wallets_html fx_tx_table inv_summary_html inv_holdings_table
            inv_tx_table advisor_report_html adv_start_input adv_end_input adv_summary_html adv_table
            adv_dl_html_btn adv_dl_csv_btn adv_status_md
        """.split()
        self.assertEqual(AUTH_OUTPUT_COUNT, 71)
        self.assertEqual(len(expected), AUTH_OUTPUT_COUNT)
        self.assertEqual(auth_transition_outputs, [getattr(bank_portal, name) for name in expected])

    @unittest.skipUnless(which("node"), "Node.js is needed to run the Bank theme script")
    def test_style_storage_and_system_mode_do_not_write_shared_preference(self):
        result = subprocess.run(
            ["node", "-e", """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync(0, 'utf8');
const styleKey = 'celeste_bank_theme_style';
const systemKey = 'celeste_bank_follow_system';
const sharedKey = 'celeste_theme_mode';
const styles = ['default', 'modern', 'old', 'cyberpunk', 'steampunk', 'solarpunk'];

function eventTarget() {
    const handlers = new Map();
    return {
        addEventListener(name, handler) { handlers.set(name, handler); },
        dispatch(name, event) { handlers.get(name)?.(event); },
    };
}

function run(savedStyle, {blocked = false, system = false} = {}) {
    const select = eventTarget();
    const toggle = eventTarget();
    const media = {...eventTarget(), matches: true};
    const storage = new Map([[styleKey, savedStyle], [sharedKey, 'light'], [systemKey, system ? '1' : '0'], ['celeste_app_theme_style', 'steampunk']]);
    const attrs = new Map([['data-ci-theme', 'light']]);
    let observe;
    const node = () => ({style: {}, classList: {toggle() {}}});
    const root = {
        ...node(),
        getAttribute(name) { return attrs.get(name); },
        setAttribute(name, value) {
            attrs.set(name, value);
            if (name === 'data-ci-theme') observe?.();
        },
    };
    const window = {...eventTarget(), matchMedia: () => media};
    const document = {documentElement: root, body: node()};
    const selectors = {'#bank-theme-select': select, '[data-ci-theme-toggle]': toggle};
    const element = {querySelector: (selector) => selectors[selector], closest: node};
    const localStorage = {
        getItem(key) {
            if (blocked) throw Error('blocked');
            return storage.get(key);
        },
        setItem(key, value) {
            assert.ok([styleKey, systemKey].includes(key), key);
            if (blocked) throw Error('blocked');
            storage.set(key, value);
        },
    };
    const MutationObserver = class {
        constructor(callback) { this.callback = callback; }
        observe() { observe = this.callback; }
        disconnect() { observe = undefined; }
    };
    vm.runInNewContext(script, {element, document, window, localStorage, MutationObserver});
    const choose = (mode) => {
        select.value = mode;
        select.dispatch('change');
    };
    return {attrs, root, select, toggle, media, window, choose, storage};
}

for (const style of styles) {
    const bank = run(style);
    assert.equal(bank.select.value, style);
    assert.equal(bank.attrs.get('data-bank-theme'), style);
    assert.equal(bank.attrs.get('data-ci-theme'), 'light');
}
const bank = run('solarpunk');
for (const style of styles) {
    bank.choose(style);
    assert.equal(bank.attrs.get('data-bank-theme'), style);
    assert.equal(bank.storage.get(styleKey), style);
    assert.equal(bank.attrs.get('data-ci-theme'), 'light');
}
for (const saved of [null, '', 'system', 'bogus']) {
    assert.equal(run(saved, {system: true}).select.value, 'default');
}
const blocked = run('modern', {blocked: true});
assert.equal(blocked.select.value, 'default');
blocked.choose('old');
assert.equal(blocked.attrs.get('data-bank-theme'), 'old');
assert.equal(blocked.storage.get(styleKey), 'modern');

const systemApp = run('default', {system: true});
assert.equal(systemApp.select.value, 'system');
assert.equal(systemApp.attrs.get('data-bank-theme'), 'default');
assert.equal(systemApp.attrs.get('data-ci-theme'), 'dark');
systemApp.media.matches = false;
systemApp.media.dispatch('change');
assert.equal(systemApp.attrs.get('data-ci-theme'), 'light');
systemApp.window.dispatch('storage', {key: sharedKey, newValue: 'dark'});
systemApp.root.setAttribute('data-ci-theme', 'dark');
assert.equal(systemApp.attrs.get('data-ci-theme'), 'light');
systemApp.choose('modern');
assert.equal(systemApp.attrs.get('data-ci-theme'), 'dark');
systemApp.choose('system');
assert.equal(systemApp.storage.get(styleKey), 'default');
assert.equal(systemApp.storage.get(systemKey), '1');
systemApp.toggle.dispatch('click');
assert.equal(systemApp.select.value, 'default');
assert.equal(systemApp.storage.get(systemKey), '0');
systemApp.root.setAttribute('data-ci-theme', 'dark');
assert.equal(systemApp.attrs.get('data-ci-theme'), 'dark');
"""],
            input=self.topbar["js_on_load"], encoding="utf-8", capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
