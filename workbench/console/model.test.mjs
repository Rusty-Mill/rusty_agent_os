import assert from 'node:assert/strict';
import {existsSync} from 'node:fs';
import {createServer} from 'node:http';
import {once} from 'node:events';
import test from 'node:test';

const script = new URL('./model.mjs', import.meta.url);
const load = async () => {
  assert.ok(existsSync(script), 'the views need a shared event model');
  return import(script.href);
};
const wid = 'a'.repeat(32), run = 'b'.repeat(32), other = 'c'.repeat(32);
const event = (seq, fields = {}) => ({workspace: wid, seq: String(seq), ...fields});

test('version review shows only the selected Rust insertion, never usage evidence', async () => {
  const {versionReview, usageProof} = await load();
  const base = {changes: ['M src/main.rs'], independent: {checks: {}}};
  for (const flag of ['--version', '-V']) {
    const preview = {...base, flag};
    assert.equal(usageProof(preview), null);
    const review = versionReview(preview, 'edit-version');
    assert.match(review.label, /src\/main\.rs/);
    assert.ok(review.label.includes(flag));
    assert.equal(review.code, `    if op == "${flag}" && args.len() == 0 {
        println!("raosd {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
`);
    assert.match(review.status, /Unverified/);
    assert.throws(() => versionReview(preview, 'edit-usage'));
  }
  assert.equal(versionReview(base, 'edit-usage'), null);
  for (const flag of [undefined, '-v', '--version\n', '<script>']) {
    assert.throws(() => versionReview({...base, flag}, 'edit-version'));
  }
});

test('version proof binds selected and unchanged exits, never a usage test', async () => {
  const {versionProof, usageProof} = await load();
  for (const flag of ['--version', '-V']) {
    const checks = {before_build: 0, after_build: 0, before_usage: 1, after_usage: 1,
      before_selected: 1, after_selected: 0, before_other: 1, after_other: 1,
      before_extra: 1, after_extra: 1, before_matches: true, after_matches: true};
    const independent = {flag, verified: true, checks,
      baseline_sha256: 'a'.repeat(64), candidate_sha256: 'b'.repeat(64)};
    const preview = {parent_head: wid, target: wid, source_head: other, child_head: other,
      changes: ['M src/main.rs'], flag, independent};
    const text = versionProof(preview);
    assert.ok(text.includes(`${flag}: exit 1/0`));
    assert.match(text, /usage: exit 1\/1/);
    assert.doesNotMatch(text, /cargo test/);
    assert.equal(usageProof({...preview, flag: undefined}), null);
    for (const bad of [{parent_head: other}, {child_head: wid}, {rejected: true},
      {flag: flag === '-V' ? '--version' : '-V'}, {changes: ['M note']}]) {
      assert.equal(versionProof({...preview, ...bad}), null);
    }
    for (const bad of [{flag: undefined}, {verified: false}, {candidate_sha256: ''},
      {checks: {...checks, tests: 0}}, {checks: {...checks, after_selected: false}}]) {
      assert.equal(versionProof({...preview, independent: {...independent, ...bad}}), null);
    }
  }
});

test('pair review labels each untrusted addition and decides both together', async () => {
  const {pairReview, usageProof} = await load();
  const pair = {config: '// Workbench: Checks the root.', main: '// Workbench: Handles requests.'};
  const preview = {changes: ['M src/config.rs', 'M src/main.rs'], pair, independent: {}};
  assert.equal(usageProof(preview), null);
  const review = pairReview(preview);
  assert.deepEqual(review.lines, [
    ['src/config.rs · above pub fn validate_root · untrusted agent text', pair.config],
    ['src/main.rs · above fn main · untrusted agent text', pair.main],
  ]);
  assert.match(review.accept, /Accept.*both files/);
  assert.match(review.reject, /Reject.*both files/);
  assert.equal(pairReview({changes: ['M src/main.rs']}), null);
});

test('external usage proof is separate from events and only for a current preview', async () => {
  const {usageProof} = await load();
  const preview = {parent_head: wid, target: wid, source_head: other, child_head: other,
    changes: ['M src/main.rs'], independent: {diff: '-old\n+new', checks: {
      before_build: 0, after_build: 0, tests: 0, before_usage: 1, after_usage: 1,
      before_matches: true, after_matches: true}}};
  assert.match(usageProof(preview), /cargo test.*exit 0/);
  for (const change of [{parent_head: other}, {child_head: wid}, {rejected: true},
    {changes: ['M note']}, {added: '// Workbench: Handles commands.'}, {independent: undefined}]) {
    assert.equal(usageProof({...preview, ...change}), null);
  }
});

// Explicit offline fixture: these events are not a live job or stored by the console.
test('one run identity joins inventory and timeline without treating output as state', async () => {
  const {applyPage, visibleRuns, visibleTimeline} = await load();
  const initial = {workspace: wid, cursor: '0', events: []};
  const data = applyPage(initial, {next: '4', events: [
    event(1, {kind: 'publication', result: 'committed'}),
    event(2, {run, kind: 'decision', result: 'accepted', subject: 'agent-a', grant: 'g', tool: 'edit'}),
    event(3, {run, kind: 'lifecycle', result: 'running'}),
    event(4, {run, kind: 'output', result: 'captured', stream: 'stdout', redacted: 'true'}),
  ]});
  assert.equal(data.cursor, '4');
  assert.deepEqual(visibleRuns(data).map(r => [r.id, r.state, r.subject, r.grant, r.tool]),
    [[run, 'running', 'agent-a', 'g', 'edit']]);
  assert.deepEqual(visibleTimeline(data, run).map(row => row.seq), ['4', '3', '2']);
  assert.equal(visibleTimeline(data, null).length, 4);
});

test('cancel acceptance does not roll back lifecycle or replace the start grant', async () => {
  const {applyPage, visibleRuns} = await load();
  const initial = {workspace: wid, cursor: '0', events: []};
  const data = applyPage(initial, {next: '4', events: [
    event(1, {run, kind: 'decision', op: 'start', result: 'accepted', grant: 'start', revision: 'input'}),
    event(2, {run, kind: 'lifecycle', op: 'start', result: 'running'}),
    // Defensive fixture for a separate cancel decision. The base daemon emits
    // lifecycle/stopping for cancellation, not decision/accepted.
    event(3, {run, kind: 'decision', op: 'cancel', result: 'accepted', grant: 'cancel'}),
    event(4, {run, kind: 'publication', result: 'committed', revision: 'new-head'}),
  ]});
  const [r] = visibleRuns(data);
  assert.deepEqual([r.state, r.grant, r.revision], ['running', 'start', 'input']);
  const ended = applyPage(data, {next: '6', events: [
    event(5, {run, kind: 'lifecycle', op: 'cancel', result: 'stopping'}),
    event(6, {run, kind: 'lifecycle', result: 'cancelled'}),
  ]});
  assert.equal(visibleRuns(ended)[0].state, 'cancelled');
});

test('job-linked publications and owner promotion appear in the matching run timeline without inventing a run', async () => {
  const {applyPage, visibleRuns, visibleTimeline} = await load();
  const data = applyPage({workspace: wid, cursor: '0', events: []}, {next: '4', events: [
    event(1, {job_id: run, kind: 'publication', op: 'snapshot', result: 'committed'}),
    event(2, {run, kind: 'lifecycle', result: 'succeeded'}),
    event(3, {job_id: other, kind: 'publication', op: 'branch', result: 'committed'}),
    event(4, {review_run: run, kind: 'publication', op: 'promote', result: 'committed'}),
  ]});
  assert.deepEqual(visibleTimeline(data, run).map(row => row.seq), ['4', '2', '1']);
  assert.deepEqual(visibleRuns(data).map(row => row.id), [run]);
});

test('reconnect accepts only the next complete page for the same workspace', async () => {
  const {applyPage} = await load();
  const state = {workspace: wid, cursor: '9007199254740992', events: []};
  const next = '9007199254740993';
  for (const page of [
    {next, events: [event(next, {workspace: other})]},
    {next, events: [event(state.cursor)]},
    {next, events: []},
  ]) assert.throws(() => applyPage(state, page));
  assert.equal(state.cursor, '9007199254740992');
  const accepted = applyPage(state, {next, events: [event(next)]});
  assert.deepEqual(applyPage(accepted, {next, events: []}), accepted);
});

test('refresh deadline aborts a loopback request whose response never finishes', async () => {
  const {withDeadline} = await load();
  const server = createServer((_request, response) => {
    response.writeHead(200, {'Content-Type': 'application/json'});
    response.write('{');
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  try {
    const controller = new AbortController();
    await assert.rejects(withDeadline(controller, 250, async signal => {
      const response = await fetch(`http://127.0.0.1:${server.address().port}`, {signal});
      return response.json();
    }), {message: 'unavailable'});
    assert.equal(controller.signal.aborted, true);
  } finally {
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
});

test('verification describes a completed run separately from its lifecycle', async () => {
  const {applyPage, visibleRuns} = await load();
  for (const result of ['verified', 'not_verified']) {
    const data = applyPage({workspace: wid, cursor: '0', events: []}, {next: '3', events: [
      event(1, {run, kind: 'exit', result: 'exited', status: '0'}),
      event(2, {run, kind: 'lifecycle', result: 'succeeded', output_revision: other}),
      event(3, {run, kind: 'verification', result, verifier: 'peer', output_revision: other}),
    ]});
    const [r] = visibleRuns(data);
    assert.deepEqual([r.state, r.output, r.verification, r.verifier], ['succeeded', other, result, 'peer']);
  }
});

test('retention is bounded without rewinding the resume cursor', async () => {
  const {applyPage, visibleTimeline} = await load();
  let state = {workspace: wid, cursor: '0', events: []};
  for (let i = 0; i < 6; i++) {
    const events = Array.from({length: 64}, (_, j) => event(i * 64 + j + 1));
    state = applyPage(state, {next: String((i + 1) * 64), events});
  }
  assert.equal(state.cursor, '384');
  assert.equal(visibleTimeline(state, null).length, 256);
  assert.equal(visibleTimeline(state, null)[0].seq, '384');
});
