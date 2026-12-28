"""App-only visual styles through the mounted Gradio component."""

import importlib
import re
from shutil import which
import subprocess
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import gradio as gr

import auth
from ui_theme import APP_CSS, APP_THEME, DARK_MODE_HEAD, UI_ENHANCE_JS


class AppThemesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(auth, "get_browser_state_secret", return_value="app-theme-fixture-secret"):
            ui = importlib.import_module("ui")
        app = gr.mount_gradio_app(
            FastAPI(), ui.demo, path="/app",
            theme=APP_THEME, css=APP_CSS, head=DARK_MODE_HEAD, js=UI_ENHANCE_JS,
        )
        with TestClient(app) as client:
            response = client.get("/app/config")
        response.raise_for_status()
        cls.config = response.json()
        cls.topbar, = [
            component["props"] for component in cls.config["components"]
            if component["type"] == "html" and 'id="app-theme-select"' in component["props"]["value"]
        ]

    def test_mount_preserves_shared_theme_and_injects_styles_in_topbar(self):
        self.assertEqual(self.config["css"], APP_CSS)
        self.assertEqual(self.config["head"], DARK_MODE_HEAD)
        self.assertEqual(self.config["js"], UI_ENHANCE_JS)
        markup = self.topbar["value"]
        self.assertIn("data-ci-theme-toggle", markup)
        self.assertIn('for="app-theme-select"', markup)
        self.assertIn("Gaya tampilan", markup)
        self.assertEqual(re.findall(r'<option value="([^"]+)">', markup), [
            "default", "system", "modern", "old", "cyberpunk", "steampunk", "solarpunk",
        ])
        self.assertNotIn("data-app-theme", self.config["css"] + self.config["head"])
        css = self.topbar["head"]
        for theme, color in (
            ("modern", "#60a5fa"), ("old", "#8f6e3f"), ("cyberpunk", "#22d3ee"),
            ("steampunk", "#d96f32"), ("solarpunk", "rgba(224,180,76,0.42)"),
        ):
            with self.subTest(theme=theme):
                self.assertRegex(css, rf'html\[data-app-theme="{theme}"\]\s*\{{[^}}]*{re.escape(color)}')
        self.assertIn("@media (max-width: 900px)", css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)
        self.assertNotIn("data:image/svg+xml", css)

    @unittest.skipUnless(which("node"), "Node.js is needed to run the app theme script")
    def test_style_storage_and_system_mode_do_not_write_shared_preference(self):
        result = subprocess.run(
            ["node", "-e", """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync(0, 'utf8');
const styleKey = 'celeste_app_theme_style';
const systemKey = 'celeste_app_follow_system';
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
    const storage = new Map([[styleKey, savedStyle], [sharedKey, 'light'], [systemKey, system ? '1' : '0']]);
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
    const selectors = {'#app-theme-select': select, '[data-ci-theme-toggle]': toggle};
    const element = {querySelector: (selector) => selectors[selector], closest: node};
    const localStorage = {
        getItem(key) {
            if (blocked) throw Error('blocked');
            return storage.get(key);
        },
        setItem(key, value) {
            assert.notEqual(key, sharedKey);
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
    const app = run(style);
    assert.equal(app.select.value, style);
    assert.equal(app.attrs.get('data-app-theme'), style);
    assert.equal(app.attrs.get('data-ci-theme'), 'light');
}
const app = run('solarpunk');
for (const style of styles) {
    app.choose(style);
    assert.equal(app.attrs.get('data-app-theme'), style);
    assert.equal(app.storage.get(styleKey), style);
    assert.equal(app.attrs.get('data-ci-theme'), 'light');
}
for (const saved of [null, '', 'system', 'bogus']) {
    assert.equal(run(saved, {system: true}).select.value, 'default');
}
const blocked = run('modern', {blocked: true});
assert.equal(blocked.select.value, 'default');
blocked.choose('old');
assert.equal(blocked.attrs.get('data-app-theme'), 'old');
assert.equal(blocked.storage.get(styleKey), 'modern');

const systemApp = run('default', {system: true});
assert.equal(systemApp.select.value, 'system');
assert.equal(systemApp.attrs.get('data-app-theme'), 'default');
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
