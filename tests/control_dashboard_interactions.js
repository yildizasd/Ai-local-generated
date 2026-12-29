const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

let focused;
function element(selectors = {}) {
    const listeners = new Map();
    return {
        hidden: false,
        value: '',
        querySelector(selector) { return selectors[selector] ?? null; },
        querySelectorAll(selector) { return selectors[selector] ?? []; },
        closest() { return null; },
        matches() { return false; },
        setAttribute(name, value) { this[name] = value; },
        focus() { focused = this; },
        addEventListener(type, handler) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(handler);
        },
        dispatch(type, target, properties = {}) {
            const event = {
                target, defaultPrevented: false, ...properties,
                preventDefault() { this.defaultPrevented = true; },
            };
            for (const handler of listeners.get(type) ?? []) handler(event);
            return event.defaultPrevented;
        },
    };
}

const summary = element();
const system = element();
const centralBank = element();
const panels = {'panel-summary': summary, 'panel-system': system, 'panel-central-bank': centralBank};
const tabs = Object.keys(panels).map((id) => ({
    ...element(),
    id: id.replace('panel-', 'tab-'),
    getAttribute(name) { return name === 'aria-controls' ? id : this[name]; },
}));
const search = element();
const kind = element();
const count = element();
const reset = element();
const rows = [
    {textContent: 'Pencairan Dana /bank <b>contoh</b>', dataset: {auditEvent: 'BANK_LOAN_INJECTED'}},
    {textContent: 'Perubahan kurs', dataset: {auditEvent: 'FX_RATE_UPDATED'}},
];
const audit = element({
    '#cb-audit-search': search, '#cb-audit-kind': kind, '#cb-audit-count': count, '[data-audit-event]': rows,
});
for (const control of [search, kind]) {
    control.matches = (selector) => selector === '#cb-audit-search, #cb-audit-kind';
}
search.closest = (selector) => ({
    '#cb-history-audit': audit,
    '[hidden]': centralBank.hidden ? centralBank : audit.hidden ? audit : null,
})[selector] ?? null;
kind.closest = (selector) => selector === '#cb-history-audit' ? audit : null;
reset.closest = (selector) => ({'#cb-history-audit': audit, '#cb-audit-reset': reset})[selector] ?? null;

const helpToggle = element();
const help = element({summary: helpToggle});
const interestPeriod = element();
const interestTarget = {...element(), value: 'work'};
const interestForm = element({'input[name="target_period_ym"]': interestPeriod, '[name="target"]': interestTarget});
const interestShortcut = {...element(), dataset: {cbInterestPeriod: '2026-01'}};
interestShortcut.closest = (selector) => selector === '[data-cb-interest-period]' ? interestShortcut : null;
const dialog = element({form: element()});
const forbidden = () => assert.fail('Shortcut triggered a click, submission or network request');
const source = process.argv.includes('--stdin') ? null : fs.readFileSync(
    path.join(__dirname, '..', 'control_plane_web.py'), 'utf8',
).replace(/\r\n/g, '\n');
const [themeInit, scriptSource] = source === null ? JSON.parse(fs.readFileSync(0, 'utf8')) :
    ['_DASHBOARD_THEME_INIT_SCRIPT', '_DASHBOARD_SCRIPT'].map((name) =>
        source.match(new RegExp('^' + name + ' = """([\\s\\S]*?)^"""', 'm'))[1],
    );

function createRoot() {
    const attrs = new Map();
    return {
        style: {colorScheme: ''},
        setAttribute(name, value) { attrs.set(name, String(value)); },
        removeAttribute(name) { attrs.delete(name); },
        getAttribute(name) { return attrs.has(name) ? attrs.get(name) : null; },
    };
}

function createStorage(initial = {}, fail = false) {
    const data = new Map(Object.entries(initial));
    return {
        getItem(key) {
            if (fail) throw new Error('blocked');
            return data.has(key) ? data.get(key) : null;
        },
        setItem(key, value) {
            if (fail) throw new Error('blocked');
            data.set(key, String(value));
        },
        snapshot() { return Object.fromEntries(data); },
    };
}

function makeDashboardEnv(storage, root = createRoot(), sessionStorage = createStorage(), visibleTabs = tabs) {
    const theme = element();
    const dash = element({
        '#control-tabs': element({'[role="tab"]': visibleTabs}),
        '#cb-history-audit': audit,
        '#shortcut-help': help,
        '#cb-run-interest-form': interestForm,
        '#cb-run-interest-form input[name="target_period_ym"]': interestPeriod,
        '#control-theme-select': theme,
        get '#shortcut-help[open]'() { return help.open ? help : null; },
    });
    const doc = element({
        '#control-snapshot': dash, '#action-confirm': dialog, '#summary-refresh': element(),
    });
    doc.documentElement = root;
    doc.getElementById = (id) => panels[id];
    theme.click = theme.submit = theme.requestSubmit = forbidden;
    vm.runInNewContext(scriptSource, {
        document: doc, localStorage: storage, sessionStorage, fetch: forbidden, setInterval() {}, performance,
    });
    return {theme, root, dashboard: dash, document: doc};
}

const themeStorage = createStorage();
const tabStorage = createStorage();
const {theme, root, dashboard, document} = makeDashboardEnv(themeStorage, createRoot(), tabStorage);
for (const target of [...tabs, dashboard, dialog, search, kind, reset, document,
                      interestForm, interestPeriod, interestShortcut, document.querySelector('#summary-refresh')]) {
    target.click = target.submit = target.requestSubmit = forbidden;
}

const visualThemes = ['modern', 'old', 'cyberpunk', 'steampunk', 'solarpunk'];
const modes = ['light', 'dark', ...visualThemes, 'system'];
const key = 'celeste_control_theme';
function assertRootTheme(root, mode) {
    assert.equal(root.getAttribute('data-theme'), mode === 'system' ? null : mode);
    assert.equal(root.style.colorScheme, visualThemes.includes(mode) ? 'dark' : '');
}
function assertThemeBoot(storage, expected) {
    const snapshot = storage.snapshot();
    const bootRoot = createRoot();
    vm.runInNewContext(themeInit, {document: {documentElement: bootRoot}, localStorage: storage});
    assertRootTheme(bootRoot, expected);
    const boot = makeDashboardEnv(storage, bootRoot);
    assertRootTheme(boot.root, expected);
    assert.equal(boot.theme.value, expected);
    assert.deepEqual(storage.snapshot(), snapshot);
    return boot;
}

assertRootTheme(root, 'system');
assert.equal(theme.value, 'system');
for (const mode of modes) {
    theme.value = mode;
    theme.dispatch('change', theme);
    assertRootTheme(root, mode);
    assert.equal(themeStorage.getItem(key), mode);
    assertThemeBoot(createStorage({[key]: mode}), mode);
}

for (const stored of [{}, {[key]: ''}, {[key]: 'sepia'}, {control_access_theme: 'steampunk'}]) {
    assertThemeBoot(createStorage(stored), 'system');
}
const blockedStorage = createStorage({[key]: 'cyberpunk'}, true);
const blockedBoot = assertThemeBoot(blockedStorage, 'system');
for (const mode of ['solarpunk', 'light', 'system']) {
    blockedBoot.theme.value = mode;
    blockedBoot.theme.dispatch('change', blockedBoot.theme);
    assertRootTheme(blockedBoot.root, mode);
    assert.equal(blockedBoot.theme.value, mode);
    assert.deepEqual(blockedStorage.snapshot(), {[key]: 'cyberpunk'});
}

const press = (key, target = dashboard, properties = {}) => document.dispatch('keydown', target, {key, ...properties});
assert.equal(press('/'), false);
assert.equal(press('2', dashboard, {altKey: true}), true);
assert.equal(focused, tabs[1]);
assert.equal(system.hidden, false);
assert.equal(press('/'), false);
assert.equal(press('3', dashboard, {altKey: true}), true);
assert.equal(focused, tabs[2]);
assert.equal(system.hidden, true);
assert.equal(centralBank.hidden, false);
dashboard.dispatch('click', interestShortcut);
assert.equal(interestPeriod.value, '2026-01');
assert.equal(interestTarget.value, 'work');
assert.equal(focused, interestPeriod);
assert.equal(summary.hidden, true);
audit.hidden = true;
assert.equal(press('/'), false);
audit.hidden = false;
assert.equal(press('/'), true);
assert.equal(focused, search);

search.value = ' <B>contoh</B> ';
dashboard.dispatch('input', search);
assert.deepEqual(rows.map((row) => row.hidden), [false, true]);
assert.equal(count.textContent, 'Menampilkan 1 dari 2 entri');
kind.value = 'FX_RATE_UPDATED';
dashboard.dispatch('input', kind);
assert.deepEqual(rows.map((row) => row.hidden), [true, true]);
assert.equal(count.textContent, 'Menampilkan 0 dari 2 entri');
assert.equal(press('Escape', search), true);
assert.equal(focused, audit);
assert.equal(count.textContent, 'Menampilkan 2 dari 2 entri');
search.value = 'bank_loan_injected';
dashboard.dispatch('input', search);
assert.deepEqual(rows.map((row) => row.hidden), [false, true]);
dashboard.dispatch('click', reset);
assert.equal(search.value, '');
assert.equal(kind.value, '');
assert.equal(count.textContent, 'Menampilkan 2 dari 2 entri');

for (const tag of ['input', 'textarea', 'select', '[contenteditable]']) {
    const editable = element();
    editable.closest = (selector) => selector.split(', ').includes(tag) ? editable : null;
    assert.equal(press('1', editable, {altKey: true}), false);
    assert.equal(press('/', editable), false);
}
dialog.open = true;
for (const key of ['1', '/', 'Escape', 'Enter']) {
    assert.equal(press(key, dashboard, {altKey: key === '1'}), false);
}
dialog.open = false;
help.open = true;
assert.equal(press('Escape'), true);
assert.equal(help.open, false);
assert.equal(focused, helpToggle);
assert.equal(press('9', dashboard, {altKey: true}), false);
assert.equal(press('Enter'), false);
assert.equal(centralBank.hidden, false);

const tabKey = 'celeste_control_tab';
assert.equal(tabStorage.getItem(tabKey), 'tab-central-bank');
makeDashboardEnv(themeStorage, createRoot(), tabStorage);
assert.equal(tabs[2]['aria-selected'], 'true');
assert.equal(centralBank.hidden, false);
assert.equal(summary.hidden, true);
const observer = makeDashboardEnv(themeStorage, createRoot(), tabStorage, [tabs[0]]);
assert.equal(observer.document.dispatch('keydown', observer.dashboard, {key: '3', altKey: true}), false);
assert.equal(tabs[0]['aria-selected'], 'true');
assert.equal(summary.hidden, false);
