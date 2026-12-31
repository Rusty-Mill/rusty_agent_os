import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
import test from 'node:test';
import * as dashboard from './dashboard.mjs';

const id = 'a'.repeat(32), head = 'b'.repeat(32), run = 'c'.repeat(32);
const workspace = {id, head, source: 'starter'};
const agent = {name: 'Scout', workspace: id, seconds: 35};

test('external brief pins the selected revision without a grant or submission', async () => {
  const {panel, ui, calls, replies} = setup();
  replies.push(snapshot, snapshot);
  await panel.refresh(workspace);
  ui('task').value = 'Run the bounded edit and summarize it.';
  ui('prepare').click();
  const text = ui('brief').value;
  assert.ok(text.includes(id) && text.includes(head) && text.includes(ui('task').value));
  assert.equal(calls.length, 1);
  await panel.refresh({...workspace, head: run});
  assert.equal(ui('brief').value, '');
  assert.equal(ui('task').value, '');
  ui('task').value = 'another task';
  ui('prepare').click();
  panel.lock();
  assert.equal(ui('brief').value + ui('task').value, '');
});

test('reject empty, oversized, control text, key-shaped strings and missing workspace', () => {
  for (const task of ['', '  ', 'a'.repeat(801), 'x\x00', 'secret: '+id+id]) {
    assert.equal(dashboard.makeBrief(workspace, task), '');
  }
  assert.equal(dashboard.makeBrief(null, 'edit'), '');
});

test('only allow a bounded run against the granted workspace and exact head', () => {
  const path = dashboard.actionPath;
  assert.equal(path('run', agent, workspace), `/api/dashboard/run/Scout/${id}/${head}`);
  assert.equal(path('run', agent, {...workspace, id: head}), null);
  assert.equal(path('run', {...agent, seconds: 0}, workspace), null);
  assert.equal(path('run', agent, {...workspace, head: '../'}), null);
  assert.equal(path('grant', agent, workspace), null);
  assert.equal(path('grant', {...agent, workspace: null}, workspace), `/api/dashboard/grant/Scout/${id}`);
  assert.equal(path('revoke', agent, workspace), `/api/dashboard/revoke/Scout/${id}`);
  assert.equal(path('register', {name: 'evil/name'}), null);
  assert.equal(path('register', {name: 'Scout_2'}), '/api/dashboard/register/Scout_2');
  assert.equal(path('sync', null, workspace), `/api/dashboard/sync/${id}`);
});

const snapshot = {enabled: true, agents: [], evidence: {state: 'empty', records: 0}, recent: []};
function setup() {
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  const nodes = new Map();
  for (const [tag, id] of html.matchAll(/<[^>]* id="(dashboard[^"]*)"[^>]*>/g)) {
    nodes.set(id, {hidden: tag.includes(' hidden'), value: '', textContent: '', dataset: {},
      replaceChildren(...options) { this.value = options[0]?.value ?? ''; },
      ownerDocument: {createElement: () => ({})},
      addEventListener(type, fn) { this[type] = fn; }});
  }
  const ui = key => nodes.get('dashboard-' + key);
  const calls = [], replies = [], prompts = [], opened = [];
  const panel = dashboard.createDashboard(id => nodes.get(id), async (path, signal, method) => {
    calls.push([method, path]);
    const reply = replies.shift();
    return typeof reply === 'function' ? reply() : reply;
  }, item => opened.push(item), () => assert.fail('unexpected lock'), text => prompts.push(text) > 1);
  return {panel, ui, calls, replies, prompts, opened};
}

const target = {name: 'Maple', provider: 'codex'};
const registered = {...snapshot, agents: [agent], external: [target]};
const event = {preventDefault() {}};

test('external registration uses a fixed provider and a unique name, without touching local controls', async () => {
  const {panel, ui, calls, replies} = setup();
  replies.push({...registered, external: []}, {ok: true}, registered);
  await panel.refresh(workspace);
  for (const [name, provider] of [['Scout', 'codex'], ['bad/name', 'mcp'], ['Maple', 'other'], ['Maple', 'codex'], ['Maple', 'claude']]) {
    ui('external-name').value = name;
    ui('provider').value = provider;
    await ui('external-form').submit(event);
  }
  ui('name').value = 'Maple';
  await ui('form').submit(event);
  assert.deepEqual(calls, [['GET', '/api/dashboard'], ['POST', '/api/dashboard/external/codex/Maple'], ['GET', '/api/dashboard']]);
  assert.equal(ui('agent').value, 'Scout');
  assert.equal(ui('target').value, '');
  assert.match(ui('target').dataset.options, /Maple.*codex/);
  panel.lock();
  assert.equal(ui('external-name').value + ui('provider').value + ui('target').value, '');
  assert.equal(ui('target').dataset.options, '[]');
});

test('brief follows an explicit profile across polls but never follows a reassigned name', async () => {
  const {panel, ui, calls, replies} = setup();
  const extra = {name: 'Oak', provider: 'hermes'};
  replies.push(registered, {...registered, external: [extra, target]},
    {...registered, external: [extra, {...target, provider: 'claude'}]});
  await panel.refresh(workspace);
  ui('task').value = 'review';
  ui('prepare').click();
  assert.equal(ui('brief').value, dashboard.makeBrief(workspace, 'review'));
  ui('target').value = 'Maple';
  ui('target').change();
  assert.equal(ui('brief').value, '');
  ui('prepare').click();
  await panel.refresh(workspace);
  assert.equal(ui('target').value, 'Maple');
  assert.match(ui('brief').value, /Maple.*codex/);
  await panel.refresh(workspace);
  assert.equal(ui('task').value, 'review');
  assert.equal(ui('brief').value, '');
  assert.equal(ui('prepare').disabled, true);
  ui('prepare').click();
  assert.equal(ui('brief').value, '');
  ui('target').value = '';
  ui('target').change();
  ui('prepare').click();
  assert.equal(ui('brief').value, dashboard.makeBrief(workspace, 'review'));
  assert.ok(calls.every(([method]) => method === 'GET'));
});

test('forget confirms the exact profile and clears the draft without selecting another profile', async () => {
  const {panel, ui, calls, replies, prompts} = setup();
  replies.push(registered, {ok: true}, {...registered, external: [{name: 'Oak', provider: 'mcp'}]});
  await panel.refresh(workspace);
  assert.equal(ui('forget').disabled, true);
  ui('target').value = 'Maple';
  ui('target').change();
  ui('task').value = 'review';
  ui('prepare').click();
  await ui('forget').click();
  assert.match(prompts[0], /Maple.*codex/);
  assert.match(ui('brief').value, /Maple/);
  assert.equal(calls.length, 1);
  await ui('forget').click();
  assert.deepEqual(calls[1], ['POST', '/api/dashboard/forget/codex/Maple']);
  assert.equal(ui('brief').value, '');
  assert.equal(ui('forget').disabled, true);
  assert.equal(ui('prepare').disabled, true);
  assert.equal(ui('agent').value, 'Scout');
});

test('unknown or refused external changes require manual refresh; no replay', async () => {
  for (const result of [null, {ok: false}, () => { throw Object.assign(new Error(), {status: 409}); }]) {
    const {panel, ui, calls, replies} = setup();
    replies.push(registered, result, registered);
    await panel.refresh(workspace);
    ui('external-name').value = 'Oak';
    ui('provider').value = 'mcp';
    await ui('external-form').submit(event);
    await panel.refresh(workspace);
    await ui('external-form').submit(event);
    assert.equal(calls.length, 2);
    assert.match(ui('status').textContent, /unknown|refused/);
    assert.doesNotMatch(ui('status').textContent, /grant/);
    await ui('refresh').click();
    assert.equal(ui('external-register').disabled, false);
    assert.deepEqual(calls[2], ['GET', '/api/dashboard']);
  }
});

test('only an omitted recipient permits an untargeted brief', () => {
  for (const invalid of [null, false, {...target, name: '../'}, {...target, provider: 'Codex'}]) {
    assert.equal(dashboard.makeBrief(workspace, 'review', invalid), '');
  }
});

test('discovery stays read-only; registration persists a name, not a grant; lock clears it', async () => {
  const {panel, ui, calls, replies} = setup();
  replies.push({enabled: false}, snapshot, {ok: true}, {...snapshot, agents: [{...agent, workspace: null, seconds: 0}]});
  await panel.refresh(workspace);
  assert.equal(ui('panel').hidden, true);
  panel.lock();
  await panel.refresh(workspace);
  assert.equal(ui('panel').hidden, false);
  assert.equal(ui('run').disabled, true);
  ui('name').value = 'Scout';
  await ui('form').submit({preventDefault() {}});
  assert.deepEqual(calls.filter(([method]) => method === 'POST'), [['POST', '/api/dashboard/register/Scout']]);
  assert.equal(ui('agent').value, 'Scout');
  assert.equal(ui('grant').disabled, false);
  assert.equal(ui('run').disabled, true);
  panel.lock();
  assert.equal(ui('panel').hidden, true);
  assert.equal(ui('agent').value, '');
  assert.equal(ui('name').value, '');
});

test('cancel sends nothing; confirmed run selects its binding for monitor and review', async () => {
  const {panel, ui, calls, replies, prompts, opened} = setup();
  const binding = {name: agent.name, workspace: id, run};
  const active = {...snapshot, agents: [agent]};
  replies.push(active, {ok: true, run}, {...active, recent: [binding]});
  await panel.refresh(workspace);
  await ui('run').click();
  assert.equal(calls.length, 1);
  assert.ok(prompts[0].includes(head) && prompts[0].includes(id));
  await ui('run').click();
  assert.deepEqual(calls[1], ['POST', `/api/dashboard/run/Scout/${id}/${head}`]);
  ui('open').click();
  assert.deepEqual(opened, [binding]);
});

test('grant, revoke and manual ledger sync are separate explicit actions', async () => {
  const {panel, ui, calls, replies} = setup();
  const idle = {...snapshot, agents: [{...agent, workspace: null, seconds: 0}]};
  replies.push(idle, {ok: true}, {...snapshot, agents: [agent]}, {ok: true}, idle,
    {ok: true}, {...idle, evidence: {state: 'verified', records: 12}});
  await panel.refresh(workspace);
  await ui('grant').click();
  assert.equal(ui('run').disabled, false);
  await ui('revoke').click();
  assert.equal(ui('run').disabled, true);
  await ui('sync').click();
  assert.match(ui('evidence').textContent, /Verified.*12/);
  assert.deepEqual(calls.filter(([verb]) => verb === 'POST').map(([, path]) => path),
    [`/api/dashboard/grant/Scout/${id}`, `/api/dashboard/revoke/Scout/${id}`, `/api/dashboard/sync/${id}`]);
});

test('unknown outcome blocks replay until manual refresh; late response cannot unlock', async () => {
  const {panel, ui, calls, replies} = setup();
  replies.push(snapshot, null, snapshot);
  await panel.refresh(workspace);
  await ui('sync').click();
  await panel.refresh(workspace);
  assert.equal(calls.length, 2);
  assert.equal(ui('sync').disabled, true);
  assert.match(ui('status').textContent, /unknown/);
  await ui('refresh').click();
  assert.equal(ui('sync').disabled, false);
  const late = ui('sync').click();
  panel.lock();
  await late;
  assert.equal(ui('status').textContent, '');
  assert.equal(ui('panel').hidden, true);
});

test('open a binding in another workspace after history loads, then wipe on lock', async t => {
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  const nodes = new Map();
  const element = () => ({dataset: {}, textContent: '', value: '', ownerDocument: document,
    append() {}, replaceChildren(...options) { this.value = options[0]?.value ?? ''; }, setAttribute() {}, focus() {}, querySelectorAll: () => [],
    addEventListener(type, fn) { this[type] = fn; }});
  const tab = {dataset: {view: 'graph'}, focus() {}, addEventListener() {}};
  const $ = id => nodes.get(id);
  globalThis.document = {getElementById: $, createElement: element, querySelectorAll: () => [tab]};
  globalThis.addEventListener = () => {};
  for (const [tag, key] of html.matchAll(/<[^>]* id="([^"]*)"[^>]*>/g)) {
    nodes.set(key, {...element(), hidden: tag.includes(' hidden')});
  }
  const other = {...workspace, id: head};
  const binding = {name: agent.name, workspace: head, run};
  t.mock.method(globalThis, 'fetch', async path => {
    const value = {
      '/api/workspaces': {workspaces: [workspace, other]},
      '/api/dashboard': {...snapshot, recent: [binding]},
      '/api/monitor': {enabled: true},
      [`/api/events/${id}/0`]: {next: '0', events: []},
      [`/api/events/${head}/0`]: {next: '1', events: [{seq: '1', workspace: head,
        run, kind: 'exit', result: 'succeeded', output_revision: id}]},
    }[path];
    return {ok: true, json: async () => value};
  });
  t.after(() => {
    $('lock').click();
    delete globalThis.document;
    delete globalThis.addEventListener;
  });
  await import('./console.mjs');
  $('code').value = id.repeat(2);
  $('login').submit({preventDefault() {}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal($('dashboard-panel').hidden, false);
  $('dashboard-open').click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal($('workspaces').value, head);
  assert.equal($('monitor-run').textContent, run);
  assert.equal($('preview-run').hidden, false);
  $('lock').click();
  assert.equal($('dashboard-recent').value, '');
});

test('revoke keeps old run rights disabled while the new snapshot is in flight', async () => {
  const {panel, ui, replies} = setup();
  let release;
  replies.push({...snapshot, agents: [agent]}, {ok: true}, new Promise(resolve => { release = resolve; }));
  await panel.refresh(workspace);
  const pending = ui('revoke').click();
  await new Promise(resolve => setImmediate(resolve));
  const disabled = ui('run').disabled;
  release(snapshot);
  assert.equal(disabled, true);
  await pending;
});
