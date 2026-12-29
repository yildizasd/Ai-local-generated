"""Work-only visual styles through the production portal mounts."""

from contextlib import ExitStack
from pathlib import Path
import re
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import auth
import bank_service
import main
import work_service
from ui_theme import DARK_MODE_HEAD, WORK_CSS

from tests.work_storage_fixture import patch_app_paths, patch_bank_paths


class WorkThemesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-work-themes-")))
        stack.enter_context(patch_app_paths(root))
        stack.enter_context(patch_bank_paths(bank_service, root))
        stack.enter_context(patch.multiple(main, DATA_FOLDER=str(root), USERS_FOLDER=str(root / "users")))
        stack.enter_context(patch.object(auth, "get_browser_state_secret", return_value="app-theme-fixture-secret"))
        stack.enter_context(patch.object(bank_service, "get_bank_browser_state_secret", return_value="bank-theme-fixture-secret"))
        stack.enter_context(patch.multiple(
            work_service,
            get_work_browser_state_secret=lambda: "work-theme-fixture-secret",
            WORK_SETTINGS_PATH=str(root / "work_settings.json"),
            WORK_PROFILES_PATH=str(root / "work_profiles.json"),
            WORK_ECONOMY_CONFIG_PATH=str(root / "work_economy_v2.json"),
        ))
        app = main._create_portal_app()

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
        cls.config = cls.configs["work"]
        cls.topbar, = [
            component["props"] for component in cls.config["components"]
            if component["type"] == "html" and 'id="work-theme-select"' in component["props"]["value"]
        ]

    def test_mount_preserves_shared_theme_and_injects_styles_in_topbar(self):
        from work_portal import WORK_JS

        self.assertEqual(self.config["css"], WORK_CSS)
        self.assertEqual(self.config["head"], DARK_MODE_HEAD)
        self.assertEqual(self.config["js"], WORK_JS)
        markup = self.topbar["value"]
        self.assertIn("data-ci-theme-toggle", markup)
        self.assertIn('for="work-theme-select"', markup)
        self.assertIn("Gaya tampilan", markup)
        self.assertEqual(re.findall(r'<option value="([^"]+)">', markup), [
            "default", "system", "modern", "old", "cyberpunk", "steampunk", "solarpunk",
        ])
        self.assertNotIn("data-work-theme", self.config["css"] + self.config["head"])
        css = self.topbar["head"]
        for theme, color in (
            ("modern", "#60a5fa"), ("old", "#8f6e3f"), ("cyberpunk", "#22d3ee"),
            ("steampunk", "#d96f32"), ("solarpunk", "rgba(224,180,76,0.42)"),
        ):
            with self.subTest(theme=theme):
                self.assertRegex(css, rf'html\[data-work-theme="{theme}"\]\s*\{{[^}}]*{re.escape(color)}')
        self.assertIn("@media (max-width: 900px)", css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)
        self.assertIn("font-variant-numeric: tabular-nums", css)
        self.assertNotIn("data:image/svg+xml", css)
        self.assertNotIn("clip-path", css)
        for existing in ("--ci-accent: #b45309;", "--ci-accent: #d97706;",
                         "--ci-accent-hover: #f59e0b;"):
            self.assertIn(existing, self.config["css"])

    def test_theme_is_only_in_the_work_mount(self):
        for portal, config in self.configs.items():
            with self.subTest(portal=portal):
                markup = str(config)
                for marker in ("data-work-theme", "work-theme-select", "celeste_work_theme_style",
                               "celeste_work_follow_system"):
                    self.assertEqual(marker in markup, portal == "work", marker)

    def test_slot_preferences_and_phase_3c_styles_stay_active(self):
        import work_portal as portal

        self.assertIn('const SOUND_KEY = "celeste_work_slot_sound";', self.config["js"])
        self.assertIn("localStorage.getItem(SOUND_KEY)", self.config["js"])
        self.assertIn('localStorage.setItem(SOUND_KEY, next ? "1" : "0")', self.config["js"])
        self.assertNotIn("celeste_work_slot_sound", self.topbar["js_on_load"])
        self.assertNotIn("--cw-cab-accent", self.topbar["head"])

        settings = {**portal._init_settings, "slot_custom_accent": "#50a1cc"}
        for preview in (False, True):
            html = portal._render_slot_machine_html(settings, is_preview=preview)
            self.assertIn('style="--cw-cab-accent: #50a1cc;"', html)
            self.assertIn("data-cw-sound-toggle", html)
            self.assertEqual("cw-slot-preview" in html, preview)

        templates = [component["props"].get("css_template") or "" for component in self.config["components"]]
        for css, token in (
            (portal._POOL_STATS_CSS, "--ci-success-text"),
            (portal._POOL_AUDIT_TABLE_CSS, "--ci-text"),
            (portal._SLOT_NOTE_CSS, "--ci-warn-text"),
            (portal._SLOT_CABINET_CONTRAST_CSS, "--ci-border-strong"),
            (portal._COIN_DIALOG_CSS, "--ci-danger-text"),
            (portal._INBOX_CSS, "--ci-accent-soft"),
        ):
            self.assertTrue(any(css in template for template in templates), token)
            self.assertIn(token, css)
            self.assertIn(token, self.topbar["head"])

    @unittest.skipUnless(which("node"), "Node.js is needed to run the Work theme script")
    def test_style_storage_and_system_mode_do_not_write_shared_preference(self):
        result = subprocess.run(
            ["node", "-e", """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync(0, 'utf8');
const styleKey = 'celeste_work_theme_style';
const systemKey = 'celeste_work_follow_system';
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
    const makeSelect = () => ({id: 'work-theme-select', value: 'default'});
    let select = makeSelect();
    const toggle = {closest: (selector) => selector === '[data-ci-theme-toggle]' ? toggle : null};
    const media = {...eventTarget(), matches: true};
    const storage = new Map([[styleKey, savedStyle], [sharedKey, 'light'], [systemKey, system ? '1' : '0'], ['celeste_app_theme_style', 'steampunk'], ['celeste_bank_theme_style', 'old'],
        ['celeste_work_slot_sound', '0']]);
    const attrs = new Map([['data-ci-theme', 'light']]);
    const observers = new Map();
    const node = () => ({style: {}, classList: {toggle() {}}});
    const root = {
        ...node(),
        getAttribute(name) { return attrs.get(name); },
        setAttribute(name, value) {
            attrs.set(name, value);
            if (name === 'data-ci-theme') observers.get(root)?.();
        },
    };
    const window = {...eventTarget(), matchMedia: () => media};
    const document = {documentElement: root, body: node()};
    const element = {
        ...eventTarget(),
        querySelector: (selector) => selector === '#work-theme-select' ? select : null,
        closest: node,
    };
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
        observe(target) { this.target = target; observers.set(target, this.callback); }
        disconnect() { observers.delete(this.target); }
    };
    vm.runInNewContext(script, {element, document, window, localStorage, MutationObserver});
    const choose = (mode) => {
        select.value = mode;
        element.dispatch('change', {target: select});
    };
    const renderTopbar = () => {
        select = makeSelect();
        observers.get(element)?.();
    };
    const clickToggle = () => element.dispatch('click', {target: toggle});
    return {attrs, root, get select() { return select; }, clickToggle, media, window, choose, renderTopbar, storage};
}

for (const style of styles) {
    const work = run(style);
    assert.equal(work.select.value, style);
    assert.equal(work.attrs.get('data-work-theme'), style);
    assert.equal(work.attrs.get('data-ci-theme'), 'light');
}
const work = run('solarpunk');
for (const style of styles) {
    work.choose(style);
    assert.equal(work.attrs.get('data-work-theme'), style);
    assert.equal(work.storage.get(styleKey), style);
    assert.equal(work.attrs.get('data-ci-theme'), 'light');
}
for (const saved of [null, '', 'system', 'bogus']) {
    assert.equal(run(saved, {system: true}).select.value, 'default');
}
const blocked = run('modern', {blocked: true});
assert.equal(blocked.select.value, 'default');
blocked.choose('old');
assert.equal(blocked.attrs.get('data-work-theme'), 'old');
assert.equal(blocked.storage.get(styleKey), 'modern');

work.choose('solarpunk');
work.renderTopbar();
assert.equal(work.select.value, 'solarpunk');
work.choose('modern');
assert.equal(work.attrs.get('data-work-theme'), 'modern');
assert.equal(work.storage.get('celeste_work_slot_sound'), '0');

const systemApp = run('default', {system: true});
assert.equal(systemApp.select.value, 'system');
assert.equal(systemApp.attrs.get('data-work-theme'), 'default');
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
systemApp.renderTopbar();
assert.equal(systemApp.select.value, 'system');
systemApp.clickToggle();
assert.equal(systemApp.select.value, 'default');
assert.equal(systemApp.storage.get(systemKey), '0');
systemApp.root.setAttribute('data-ci-theme', 'dark');
assert.equal(systemApp.attrs.get('data-ci-theme'), 'dark');
"""],
            input=self.topbar["js_on_load"], encoding="utf-8", capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
