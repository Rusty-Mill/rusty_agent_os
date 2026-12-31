import assert from 'node:assert/strict';
import {existsSync, readFileSync} from 'node:fs';
import test from 'node:test';

const wid = 'a'.repeat(32), run = 'b'.repeat(32), client = 'c'.repeat(32);
const base = `/api/monitor/${wid}/${run}`;
const frame = {client, block: 'd'.repeat(32), leased: false, seconds: 0,
  state: 'running', lines: ['#1 started', '<redacted>']};

async function setup(enabled = true) {
  const script = new URL('./monitor.mjs', import.meta.url);
  assert.ok(existsSync(script), 'run selection needs a monitor');
  const {createMonitor} = await import(script.href);
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  const nodes = new Map();
  const ownerDocument = {};
  for (const [, tag, id] of html.matchAll(/(<[^>]* id="monitor-([^"]+)"[^>]*>)/g)) {
    nodes.set(id, {hidden: tag.includes(' hidden'), textContent: '', ownerDocument,
      focus() { ownerDocument.activeElement = this; },
      addEventListener(type, fn) { this[type] = fn; }});
  }
  const ui = id => nodes.get(id);
  const calls = [], replies = [{enabled}, frame];
  const clock = {Date: {now: () => clock.ms}, ms: 0,
    setInterval(fn) { clock.tick = fn; }, clearInterval() { clock.tick = null; }};
  const monitor = createMonitor(id => ui(id.slice('monitor-'.length)), async (path, method) => {
    calls.push(`${method} ${path}`);
    return replies.shift();
  }, clock);
  assert.equal(ui('panel').hidden, true);
  await monitor.select(wid, run);
  return {ui, monitor, calls, replies, clock};
}

test('discovery can recover on a later render without attaching', async () => {
  const {monitor, replies, calls, ui} = await setup();
  const next = 'f'.repeat(32);
  replies.splice(0, 1, Promise.reject(new Error('offline')), {enabled: true});
  await monitor.select(wid, next);
  assert.equal(ui('panel').hidden, true);
  await monitor.select(wid, next);
  assert.equal(ui('panel').hidden, false);
  assert.equal(calls.filter(x => x.startsWith('POST')).length, 0);
});
test('only an enabled selection offers attach, with no automatic POST', async () => {
  assert.equal((await setup(false)).ui('panel').hidden, true);
  const {monitor, ui, calls} = await setup();
  await monitor.select(wid, run);
  assert.equal(ui('panel').hidden, false);
  assert.equal(ui('attach').hidden, false);
  assert.deepEqual(calls, ['GET /api/monitor']);
});
test('attach shows literal live lines, polls the returned client and wipes on switch', async () => {
  const {ui, calls, replies, monitor, clock} = await setup();
  await ui('attach').click();
  assert.equal(ui('lines').textContent, '#1 started\n<redacted>');
  assert.match(ui('mode').textContent, /Read-only/);
  replies.push({...frame, state: 'completed', lines: ['#2 done']});
  clock.ms = 2000;
  await clock.tick();
  assert.equal(ui('lines').textContent, '#2 done');
  assert.match(ui('state').textContent, /completed/);
  await monitor.select(null, null);
  assert.equal(ui('panel').hidden, true);
  assert.equal(ui('lines').textContent, '');
  assert.equal(ui('state').textContent, '');
  assert.equal(clock.tick, null);
  assert.deepEqual(calls.slice(1), [`POST ${base}/attach`, `POST ${base}/${client}/poll`,
    `POST ${base}/${client}/detach`]);
});
const leased = {...frame, leased: true, seconds: 30};

test('only an explicit grant enables snapshots; polls never renew it', async () => {
  const {ui, calls, replies, clock} = await setup();
  await ui('attach').click();
  assert.equal(ui('commands').hidden, true);
  await ui('status').click();
  assert.equal(calls.length, 2);
  replies.push(leased, {...leased, lines: ['running']}, {...leased, lines: ['first', 'last']}, leased);
  await ui('grant').click();
  assert.equal(ui('commands').hidden, false);
  assert.match(ui('remaining').textContent, /30s/);
  await ui('status').click();
  assert.equal(ui('snapshot').textContent, 'running');
  await ui('history').click();
  clock.ms = 2000;
  await clock.tick();
  assert.equal(ui('snapshot').textContent, 'first\nlast');
  assert.match(ui('remaining').textContent, /28s/);
  clock.ms = 30000;
  replies.push(frame);
  await clock.tick();
  assert.equal(ui('commands').hidden, true);
  assert.equal(ui('snapshot').textContent, '');
  assert.match(ui('mode').textContent, /Read-only/);
  assert.deepEqual(calls.slice(2).map(path => path.split('/').pop()), ['grant', 'status', 'history', 'poll', 'poll']);
});
test('a denied grant hides controls until a fresh read-only attach', async () => {
  const {ui, replies, calls} = await setup();
  await ui('attach').click();
  replies.push(Promise.reject(Object.assign(new Error('private'), {status: 409})), {detached: true},
    {...frame, client: 'e'.repeat(32)});
  await ui('grant').click();
  assert.match(ui('mode').textContent, /denied/i);
  assert.equal(ui('access').hidden, true);
  assert.equal(ui('lines').textContent, '');
  assert.equal(ui('attach').hidden, false);
  await ui('attach').click();
  assert.equal(calls.at(-1), `POST ${base}/attach`);
  assert.match(ui('mode').textContent, /Read-only/);
  assert.equal(ui('commands').hidden, true);
});
test('revoke immediately clears snapshots; stale responses cannot restore controls', async () => {
  const {ui, replies, monitor} = await setup();
  let finish;
  replies.push(leased, leased, new Promise(resolve => { finish = resolve; }));
  await ui('attach').click();
  await ui('grant').click();
  await ui('history').click();
  const revoking = ui('revoke').click();
  assert.equal(ui('snapshot').textContent, '');
  assert.equal(ui('commands').hidden, true);
  await monitor.select(null, null);
  finish(frame);
  await revoking;
  assert.equal(ui('lines').textContent, '');
  assert.equal(ui('access').hidden, true);
});
test('keyboard focus follows replaced controls and commands indicate pending requests', async () => {
  const {ui, replies} = await setup();
  const focused = () => ui('panel').ownerDocument.activeElement;
  ui('attach').focus();
  await ui('attach').click();
  assert.equal(focused(), ui('detach'));
  ui('grant').focus();
  replies.push(leased, frame);
  const pending = ui('grant').click();
  assert.equal(ui('grant').ariaDisabled, 'true');
  await pending;
  assert.equal(focused(), ui('status'));
  assert.equal(ui('status').ariaDisabled, 'false');
  ui('revoke').focus();
  await ui('revoke').click();
  assert.equal(focused(), ui('grant'));
  ui('detach').focus();
  await ui('detach').click();
  assert.equal(focused(), ui('attach'));
});
test('the monitor identifies the selected run and clears it before checking a new selection', async () => {
  const {ui, monitor} = await setup();
  assert.equal(ui('run').textContent, run);
  await monitor.select(wid, null);
  assert.equal(ui('run').textContent, '');
});
test('revoke has no daemon snapshot and does not replace the live feed', async () => {
  const {ui, replies} = await setup();
  replies.push(leased, {...frame, state: 'unknown', lines: []});
  await ui('attach').click();
  await ui('grant').click();
  await ui('revoke').click();
  assert.equal(ui('state').textContent, frame.state);
  assert.equal(ui('lines').textContent, frame.lines.join('\n'));
  assert.equal(ui('commands').hidden, true);
});
