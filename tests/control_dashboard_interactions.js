const assert = require('node:assert/strict');
const fs = require('node:fs');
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
const panels = {'panel-summary': summary, 'panel-system': system};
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
    '[hidden]': system.hidden ? system : audit.hidden ? audit : null,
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
const scriptSource = fs.readFileSync(0, 'utf8');

function createRoot() {
    const attrs = new Map();
    return {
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

function makeThemeControls() {
    const buttons = ['system', 'light', 'dark'].map((mode) => {
        const btn = {
            ...element(),
            dataset: {themeOption: mode},
            getAttribute(name) { return this[name]; },
        };
        btn.closest = (selector) => selector === '#control-theme-toggle [data-theme-option]' ? btn : null;
        return btn;
    });
    const toggle = element({'[data-theme-option]': buttons});
    return {toggle, buttons};
}

function makeDashboardEnv(storage) {
    const theme = makeThemeControls();
    const root = createRoot();
    const dash = element({
        '#control-tabs': element({'[role="tab"]': tabs}),
        '#cb-history-audit': audit,
        '#shortcut-help': help,
        '#cb-run-interest-form': interestForm,
        '#cb-run-interest-form input[name="target_period_ym"]': interestPeriod,
        '#control-theme-toggle': theme.toggle,
        get '#shortcut-help[open]'() { return help.open ? help : null; },
    });
    const doc = element({
        '#control-snapshot': dash, '#action-confirm': dialog, '#summary-refresh': element(),
    });
    doc.documentElement = root;
    doc.getElementById = (id) => panels[id];
    for (const target of [theme.toggle, ...theme.buttons]) {
        target.click = target.submit = target.requestSubmit = forbidden;
    }
    vm.runInNewContext(scriptSource, {
        document: doc, localStorage: storage, fetch: forbidden, setInterval() {}, performance,
    });
    return {theme, root, dashboard: dash, document: doc};
}

const themeStorage = createStorage();
const {theme, root, dashboard, document} = makeDashboardEnv(themeStorage);
for (const target of [...tabs, dashboard, dialog, search, kind, reset, document,
                      interestForm, interestPeriod, interestShortcut, document.querySelector('#summary-refresh')]) {
    target.click = target.submit = target.requestSubmit = forbidden;
}

const pressedStates = (buttons) => buttons.map((btn) => btn['aria-pressed']);
assert.equal(root.getAttribute('data-theme'), null);
assert.deepEqual(pressedStates(theme.buttons), ['true', 'false', 'false']);

dashboard.dispatch('click', theme.buttons[1]);
assert.equal(root.getAttribute('data-theme'), 'light');
assert.equal(themeStorage.getItem('celeste_control_theme'), 'light');
assert.deepEqual(pressedStates(theme.buttons), ['false', 'true', 'false']);

dashboard.dispatch('click', theme.buttons[2]);
assert.equal(root.getAttribute('data-theme'), 'dark');
assert.equal(themeStorage.getItem('celeste_control_theme'), 'dark');
assert.deepEqual(pressedStates(theme.buttons), ['false', 'false', 'true']);

dashboard.dispatch('click', theme.buttons[0]);
assert.equal(root.getAttribute('data-theme'), null);
assert.equal(themeStorage.getItem('celeste_control_theme'), 'system');
assert.deepEqual(pressedStates(theme.buttons), ['true', 'false', 'false']);

const darkBoot = makeDashboardEnv(createStorage({celeste_control_theme: 'dark'}));
assert.equal(darkBoot.root.getAttribute('data-theme'), 'dark');
assert.deepEqual(pressedStates(darkBoot.theme.buttons), ['false', 'false', 'true']);

const lightBoot = makeDashboardEnv(createStorage({celeste_control_theme: 'light'}));
assert.equal(lightBoot.root.getAttribute('data-theme'), 'light');
assert.deepEqual(pressedStates(lightBoot.theme.buttons), ['false', 'true', 'false']);

const invalidBoot = makeDashboardEnv(createStorage({celeste_control_theme: 'sepia'}));
assert.equal(invalidBoot.root.getAttribute('data-theme'), null);
assert.deepEqual(pressedStates(invalidBoot.theme.buttons), ['true', 'false', 'false']);

const blockedBoot = makeDashboardEnv(createStorage({}, true));
assert.equal(blockedBoot.root.getAttribute('data-theme'), null);
assert.deepEqual(pressedStates(blockedBoot.theme.buttons), ['true', 'false', 'false']);
blockedBoot.dashboard.dispatch('click', blockedBoot.theme.buttons[2]);
assert.equal(blockedBoot.root.getAttribute('data-theme'), 'dark');
assert.deepEqual(pressedStates(blockedBoot.theme.buttons), ['false', 'false', 'true']);
blockedBoot.dashboard.dispatch('click', blockedBoot.theme.buttons[1]);
assert.equal(blockedBoot.root.getAttribute('data-theme'), 'light');
assert.deepEqual(pressedStates(blockedBoot.theme.buttons), ['false', 'true', 'false']);
blockedBoot.dashboard.dispatch('click', blockedBoot.theme.buttons[0]);
assert.equal(blockedBoot.root.getAttribute('data-theme'), null);
assert.deepEqual(pressedStates(blockedBoot.theme.buttons), ['true', 'false', 'false']);

// Restore active tabs/panels to a clean state for keyboard & filter checks.
summary.hidden = false;
system.hidden = true;
tabs[0]['aria-selected'] = 'true';
tabs[1]['aria-selected'] = 'false';

const press = (key, target = dashboard, properties = {}) => document.dispatch('keydown', target, {key, ...properties});
assert.equal(press('/'), false);
assert.equal(press('2', dashboard, {altKey: true}), true);
assert.equal(focused, tabs[1]);
assert.equal(system.hidden, false);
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
assert.equal(system.hidden, false);
