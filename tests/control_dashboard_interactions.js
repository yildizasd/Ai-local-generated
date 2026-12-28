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
const dashboard = element({
    '#control-tabs': element({'[role="tab"]': tabs}),
    '#cb-history-audit': audit,
    '#shortcut-help': help,
    '#cb-run-interest-form': interestForm,
    '#cb-run-interest-form input[name="target_period_ym"]': interestPeriod,
    get '#shortcut-help[open]'() { return help.open ? help : null; },
});
const dialog = element({form: element()});
const document = element({
    '#control-snapshot': dashboard, '#action-confirm': dialog, '#summary-refresh': element(),
});
document.getElementById = (id) => panels[id];
const forbidden = () => assert.fail('Shortcut triggered a click, submission or network request');
for (const target of [...tabs, dashboard, dialog, search, kind, reset, document,
                      interestForm, interestPeriod, interestShortcut, document.querySelector('#summary-refresh')]) {
    target.click = target.submit = target.requestSubmit = forbidden;
}
vm.runInNewContext(fs.readFileSync(0, 'utf8'), {document, fetch: forbidden, setInterval() {}, performance});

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
