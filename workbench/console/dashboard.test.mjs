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
  const panel = dashboard.createDashboard(id => nodes.get(id), async (path, signal, method, body) => {
    calls.push(body ? [method, path, body] : [method, path]);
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
  let post;
  globalThis.confirm = () => true;
  t.after(() => { delete globalThis.confirm; });
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    if (path === '/api/dashboard/dispatch') post = options;
    else assert.equal(options.body, undefined);
    const value = {
      '/api/workspaces': {workspaces: [workspace, other]},
      '/api/dashboard': {...ready, recent: [binding]},
      '/api/dashboard/dispatch': {ok: true},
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
  prepare(key => $('dashboard-' + key), 'Edit');
  await $('dashboard-dispatch').click();
  assert.equal(post.method, 'POST');
  assert.equal(post.headers['Content-Type'], 'application/json');
  assert.ok(post.headers.Authorization);
  assert.deepEqual(JSON.parse(post.body), {nonce, provider: 'claude', name: 'Willow', workspace: id, head, task: 'Edit'});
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
const claude = {name: 'Willow', provider: 'claude'};
const nonce = 'd'.repeat(32);
const ready = {...registered, external: [target, claude],
  dispatch: {nonce, providers: ['claude'], provider: null, state: 'idle', run: null, workspace: null, name: null}};
function prepare(ui, text = '  Edit the note.\nReport.  ', name = claude.name) {
  ui('target').value = name;
  ui('target').change();
  ui('task').value = text;
  ui('prepare').click();
}

for (const label of ['Codex', 'Hermes']) {
  test(`${label} dispatch confirms the selected profile and mediated decision`, async () => {
    const {panel, ui, replies, calls, prompts} = setup();
    const provider = label.toLowerCase();
    const profile = {name: 'Oak', provider};
    const dispatch = {...ready.dispatch, providers: ['claude', provider], provider: 'claude'};
    replies.push({...ready, external: [claude, profile], dispatch}, {ok: true}, ready);
    await panel.refresh(workspace);
    prepare(ui, 'Edit', profile.name);
    assert.equal(ui('dispatch').disabled, false);
    assert.ok(ui('dispatch').textContent.includes(label));
    await ui('dispatch').click();
    assert.equal(calls.length, 1);
    for (const detail of [label, 'Oak', 'usage', 'local CLI', 'fixed decision', 'Workbench', 'Rusty MCP']) {
      assert.ok(prompts[0].includes(detail), detail);
    }
    assert.doesNotMatch(prompts[0], /Claude|receives the task, IDs/);
    assert.match(prompts[0], /task text only/);
    await ui('dispatch').click();
    assert.ok(ui('status').textContent.includes(label));
    assert.deepEqual(calls[1], ['POST', '/api/dashboard/dispatch',
      {nonce, provider, name: 'Oak', workspace: id, head, task: 'Edit'}]);
  });
}

test('disabled, missing and non-dispatch providers never authorize a manual draft', async () => {
  for (const providers of [undefined, [], 'claude', ['codex'], ['Claude'], ['mcp']]) {
    const {panel, ui, replies, prompts} = setup();
    const profile = providers?.[0] === 'mcp' ? {...claude, provider: 'mcp'} : claude;
    replies.push({...ready, external: [profile], dispatch: {...ready.dispatch, providers}}, ready);
    await panel.refresh(workspace);
    prepare(ui);
    assert.ok(ui('brief').value);
    assert.equal(ui('dispatch').disabled, true);
    await ui('dispatch').click();
    await panel.refresh(workspace);
    await ui('dispatch').click();
    assert.deepEqual(prompts, []);
  }
});

test('stale draft cannot follow a disabled provider or a rebound profile', async () => {
  const {panel, ui, replies, prompts} = setup();
  replies.push(ready, {...ready, dispatch: {...ready.dispatch, providers: ['codex']}}, ready,
    {...ready, external: [{...claude, provider: 'codex'}], dispatch: {...ready.dispatch, providers: ['codex']}});
  await panel.refresh(workspace);
  prepare(ui);
  await panel.refresh(workspace);
  assert.equal(ui('dispatch').disabled, true);
  assert.doesNotMatch(ui('hint').textContent, /sending to/);
  await panel.refresh(workspace);
  await ui('dispatch').click();
  prepare(ui);
  await panel.refresh(workspace);
  assert.equal(ui('target').value, '?');
  await ui('dispatch').click();
  assert.deepEqual(prompts, []);
});

test('unknown daemon outcome prevents a new dispatch even after preparation', async () => {
  const {panel, ui, replies} = setup();
  replies.push({...ready, dispatch: {...ready.dispatch, state: 'unknown'}});
  await panel.refresh(workspace);
  prepare(ui);
  assert.equal(ui('dispatch').disabled, true);
});

test('explicit confirmation sends one pinned task, not the brief or a local grant', async () => {
  const {panel, ui, calls, replies, prompts} = setup();
  replies.push(ready, {ok: true}, {...ready, dispatch: {...ready.dispatch, nonce: run, state: 'working', provider: 'claude'}});
  await panel.refresh(workspace);
  prepare(ui);
  assert.equal(ui('dispatch')?.disabled, false);
  await ui('dispatch').click(); // decline
  const task = ui('task').value.trim();
  for (const detail of [task, id, head, 'Willow', 'Claude', 'paid', 'one edit-note', '5000', 'metadata', 'no promotion']) {
    assert.ok(prompts[0].includes(detail), detail);
  }
  assert.equal(calls.length, 1);
  const pending = ui('dispatch').click();
  await ui('dispatch').click();
  await pending;
  assert.deepEqual(calls.slice(1), [['POST', '/api/dashboard/dispatch',
    {nonce, provider: 'claude', name: 'Willow', workspace: id, head, task}], ['GET', '/api/dashboard']]);
  assert.equal(ui('brief').value, '');
  assert.match(ui('dispatch-status').textContent, /working/i);
  prepare(ui);
  assert.equal(ui('dispatch').disabled, true);
});

test('only a current, URL-free Claude draft with a live nonce can reach confirmation', async () => {
  const {panel, ui, replies, prompts} = setup();
  replies.push({...ready, dispatch: undefined}, ready, {...ready, dispatch: {...ready.dispatch, nonce: run}}, ready);
  await panel.refresh(workspace);
  prepare(ui);
  assert.equal(ui('dispatch').hidden, true);
  await ui('dispatch').click();
  await panel.refresh(workspace);
  await ui('dispatch').click();
  prepare(ui, 'edit', target.name);
  await ui('dispatch').click();
  for (const text of ['see HTTPS://example.org', 'www.example.com', 'file:///tmp', 'a\x85b', id + head, 'x\t', 'x'.repeat(801)]) {
    prepare(ui, text);
    assert.equal(ui('dispatch').disabled, true, text);
    await ui('dispatch').click();
  }
  prepare(ui);
  ui('task').value = 'different';
  await ui('dispatch').click();
  prepare(ui);
  await panel.refresh(workspace);
  assert.equal(ui('brief').value, '');
  await ui('dispatch').click();
  prepare(ui);
  await panel.refresh({...workspace, head: run});
  await ui('dispatch').click();
  assert.deepEqual(prompts, []);
});

test('live and historical provider runs retain identity after forgetting a profile', async () => {
  const {panel, ui, calls, replies, opened} = setup();
  const binding = {name: 'Oak', provider: 'hermes', workspace: id, run};
  replies.push({...ready, dispatch: {nonce, state:'working', phase:'running', ...binding}},
    {...snapshot, provider_runs: [binding, {...target, run: head, workspace: id}]});
  await panel.refresh(workspace);
  assert.match(ui('dispatch-status').textContent, /Hermes.*Oak.*running/);
  assert.match(ui('dispatch-review').textContent, /Hermes/);
  ui('dispatch-review').click();
  await panel.refresh(workspace);
  assert.equal(ui('claude-history').hidden, false);
  assert.match(ui('claude-recent').dataset.options, /Hermes.*Oak.*Codex.*Maple/);
  ui('claude-open').click();
  assert.deepEqual(opened, [binding, binding]);
  assert.ok(calls.every(([method]) => method === 'GET'));
  panel.lock();
  assert.equal(ui('claude-history').hidden, true);
  assert.equal(ui('claude-recent').value, '');
});

test('dispatch review opens only its own binding, even without recent history, and wipes on lock', async () => {
  const {panel, ui, replies, opened} = setup();
  const binding = {...target, workspace: head, run};
  const result = state => ({...ready, dispatch: {nonce, providers: ['codex'], state, ...binding}});
  replies.push(result('review'), result('failed'), result('unknown'), result('review'));
  await panel.refresh(workspace);
  assert.match(ui('dispatch-status').textContent, /Codex.*review/i);
  assert.equal(ui('dispatch-review').hidden, false);
  ui('dispatch-review').click();
  for (const state of ['failed', 'unknown']) {
    await panel.refresh(workspace);
    assert.match(ui('dispatch-status').textContent, new RegExp(`Codex.*${state}.*timeline`, 'i'));
    assert.equal(ui('dispatch-review').hidden, true);
    ui('dispatch-review').click();
  }
  await panel.refresh(workspace);
  prepare(ui, 'Edit', target.name);
  panel.lock();
  assert.doesNotMatch(ui('dispatch-review').textContent + ui('dispatch').textContent, /Codex/);
  assert.equal(ui('dispatch-status').textContent, '');
  assert.equal(ui('dispatch-review').hidden, true);
  ui('dispatch-review').click();
  assert.deepEqual(opened, [binding]);
});

test('lost dispatch response never reuses a submitted nonce, even on stale refresh', async () => {
  const {panel, ui, calls, prompts, replies} = setup();
  replies.push(ready, () => { throw new Error('timeout'); }, ready, {...ready, dispatch: {...ready.dispatch, nonce: run}});
  await panel.refresh(workspace);
  prepare(ui);
  await ui('dispatch').click();
  await ui('dispatch').click();
  assert.equal(ui('brief').value, '');
  assert.match(ui('status').textContent, /unknown.*timeline/i);
  assert.doesNotMatch(ui('status').textContent, /retry|grant/i);
  await panel.refresh(workspace);
  await ui('refresh').click();
  prepare(ui);
  await ui('dispatch').click();
  assert.equal(prompts.length, 2);
  await panel.refresh(workspace);
  prepare(ui);
  assert.equal(ui('dispatch').disabled, false);
  assert.equal(calls.filter(([verb]) => verb === 'POST').length, 1);
});
