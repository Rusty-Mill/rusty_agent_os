import {createDashboard} from './dashboard.mjs';
import {applyPage, pairReview, usageProof, versionProof, versionReview, visibleRuns, visibleTimeline, withDeadline} from './model.mjs';
import {createMonitor} from './monitor.mjs';

const $ = id => document.getElementById(id);
const monitor = createMonitor($, (path, method) => withDeadline(new AbortController(), 12000,
  signal => get(path, session, signal, method, path.endsWith('/detach'))));
const dashboard = createDashboard($, (path, signal, method, body) =>
  get(path, session, signal, method, false, body),
  openBinding, () => lock('Browser authentication denied.', true));
let pendingRun;
const views = [...document.querySelectorAll('[data-view]')];
const newData = workspace => ({workspace, cursor: '0', events: []});
let session = null;
let activeView = 'graph';
let selectedRun = null;
let inventory = [];
let data = newData(null);
let timer;
let request;
const cancellations = new Map();
const decisionRequests = new Map();
let previewRequest;
let watchedHeads;

function checkPreviewHeads() {
  if (!watchedHeads || !inventory.some(w => watchedHeads.has(w.id) && watchedHeads.get(w.id) !== w.head)) return;
  // Latch the warning; polling must never replace or revalidate a preview.
  watchedHeads = null;
  const panel = $('review-details');
  document.querySelector('#review-details .owner-proof')?.remove();
  panel.querySelectorAll('button').forEach(button => { button.disabled = true; });
  panel.querySelector('p').textContent =
    'Stale: a different workspace head was observed. This does not check live edits.';
}

function canCancel(run) {
  return run && ['accepted', 'running'].includes(run.state);
}

function canPreview(run) {
  return run?.state === 'succeeded' && Boolean(run.output);
}

function clearPreview() {
  watchedHeads = null;
  previewRequest?.abort();
  previewRequest = null;
  $('preview-run').disabled = false;
  $('review-status').textContent = '';
  const panel = $('review-details');
  delete panel.dataset.run;
  panel.hidden = true;
  panel.replaceChildren();
}

function renderCancellation() {
  const action = cancellations.get(selectedRun);
  $('cancel-run').disabled = Boolean(action?.disabled);
  $('run-action').textContent = action?.message ?? '';
}

function el(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

function setStatus(message) {
  if ($('connection').textContent !== message) $('connection').textContent = message;
}

function action(title, subtitle, key, pressed, callback) {
  const button = el('button', title);
  button.type = 'button';
  button.dataset.focus = key;
  button.setAttribute('aria-pressed', String(pressed));
  button.append(el('small', subtitle));
  button.addEventListener('click', callback);
  return button;
}

function workspaceButton(w, label = w.source) {
  return action(label, w.id, 'workspace-' + w.id, w.id === data.workspace && !selectedRun,
    () => select(w.id));
}

function runButton(r) {
  return action(`Run · ${r.state}`, r.id, 'run-' + r.id, r.id === selectedRun, () => {
    pendingRun = null;
    selectedRun = r.id === selectedRun ? null : r.id;
    render();
  });
}

function render() {
  const focus = document.activeElement?.dataset.focus;
  const body = $('view');
  const detail = $('detail');
  // Keep the native select intact when refreshing the same workspace set.
  const selectNode = $('workspaces');
  const optionKey = JSON.stringify(inventory.map(w => [w.id, w.source]));
  if (selectNode.dataset.options !== optionKey) {
    selectNode.replaceChildren(...inventory.map(w => {
      const option = el('option', `${w.source} · ${w.id}`);
      option.value = w.id;
      return option;
    }));
    selectNode.dataset.options = optionKey;
  }
  selectNode.disabled = !inventory.length;
  selectNode.value = data.workspace ?? '';
  const w = inventory.find(item => item.id === data.workspace);
  const runs = visibleRuns(data);
  const run = runs.find(item => item.id === selectedRun);
  selectedRun = run?.id ?? null;
  monitor.select(data.workspace, selectedRun);
  const destination = $('dashboard-selection');
  destination.hidden = !run || $('dashboard-panel').hidden;
  destination.textContent = destination.hidden ? '' : `Run ${run.id} · ${run.state}`;
  $('cancel-run').hidden = !canCancel(run);
  // A successful POST can precede the terminal event by a poll or more.
  for (const item of runs) {
    if (['succeeded', 'failed', 'cancelled', 'timed_out', 'denied'].includes(item.state)) {
      cancellations.get(item.id)?.controller.abort();
      cancellations.delete(item.id);
    }
  }
  renderCancellation();
  $('preview-run').hidden = !canPreview(run);
  if (!canPreview(run) || $('review-details').dataset.run !== run?.id) clearPreview();
  const title = {graph: 'Relationship graph', inventory: 'Inventory', timeline: 'Timeline'};
  body.replaceChildren(el('h2', title[activeView]));
  detail.replaceChildren(el('h2', 'Selection'));
  if (!w) {
    body.append(el('p', 'No managed workspaces. Import an approved source with the Workbench CLI.'));
    return;
  }

  const noRuns = data.loaded ? 'No run events in the loaded workspace history.' : 'Loading workspace history…';
  if (activeView === 'graph') {
    const graph = el('ul');
    graph.className = 'graph';
    const root = el('li');
    root.append(workspaceButton(w));
    const children = el('ul');
    const parent = inventory.find(item => item.id === data.parent);
    if (parent) {
      const link = el('li');
      link.append(workspaceButton(parent, 'Branched from · ' + parent.source));
      children.append(link);
    }
    for (const r of runs) {
      const node = el('li');
      node.append(runButton(r));
      children.append(node);
    }
    if (children.childElementCount) root.append(children);
    graph.append(root);
    body.append(graph);
    if (!runs.length) body.append(el('p', noRuns));
  } else if (activeView === 'inventory') {
    const list = el('ul');
    list.className = 'rows';
    for (const item of inventory) {
      const li = el('li');
      li.append(workspaceButton(item));
      list.append(li);
    }
    body.append(el('h3', 'Workspaces'), list, el('h3', 'Runs in selected workspace'));
    const runList = el('ul');
    runList.className = 'rows';
    for (const r of runs) {
      const li = el('li');
      li.append(runButton(r));
      runList.append(li);
    }
    body.append(runs.length ? runList : el('p', noRuns));
  } else {
    if (run) body.append(action('Show all workspace events', 'Clear run filter', 'all', false, () => {
      selectedRun = null;
      render();
      body.querySelector('h2').setAttribute('tabindex', '-1');
      body.querySelector('h2').focus();
    }));
    const rows = visibleTimeline(data, selectedRun);
    const list = el('ol');
    list.className = 'events';
    for (const row of rows) {
      const item = el('li');
      const time = new Date(Number(row.time_ms));
      const timestamp = Number.isNaN(time.getTime()) ? 'Time unavailable' : time.toISOString();
      item.append(el('strong', `#${row.seq} · ${row.op} · ${row.result}`),
        el('small', `${timestamp} · ${row.subject} · request ${row.request_id}`));
      const linkedRun = row.run ?? row.job_id ?? row.review_run;
      if (linkedRun) item.append(el('small', 'Run ' + linkedRun));
      if (row.kind === 'output') {
        item.append(el('small', `${row.stream}: ${row.bytes} bytes recorded · redacted${row.truncated === 'true' ? ' · truncated' : ''}`));
      }
      list.append(item);
    }
    body.append(rows.length ? list : el('p', data.loaded ? 'No events for this selection.' : 'Loading workspace history…'));
  }

  const fields = el('dl');
  for (const [label, value] of Object.entries({
    Workspace: w.id, Source: w.source, 'Current head': w.head,
    ...(run && {Run: run.id, State: run.state, Principal: run.subject, Grant: run.grant,
      Tool: run.tool, 'Input revision': run.revision, 'Output revision': run.output,
      ...(['edit-usage', 'edit-version'].includes(run.tool) && !run.verification && !run.verifier
        ? {'Daemon verification': 'No verification event loaded. See preview for independent checks.'}
        : {Verification: run.verification, Verifier: run.verifier})}),
  })) {
    fields.append(el('dt', label), el('dd', value ?? 'Not in loaded events'));
  }
  detail.append(fields);
  if (focus) body.querySelectorAll('[data-focus]').forEach(button => {
    if (button.dataset.focus === focus) button.focus({preventScroll: true});
  });
}

async function get(path, token, signal, method = 'GET', keepalive = false, payload) {
  const headers = {Authorization: 'Bearer ' + token};
  let body;
  if (payload !== undefined) {
    if (method !== 'POST' || path !== '/api/dashboard/dispatch') throw new Error('invalid_request');
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(payload);
  }
  const response = await fetch(path, {
    headers, body, cache: 'no-store', credentials: 'omit',
    mode: 'same-origin', redirect: 'error', signal, method, keepalive,
    // Keep same-origin POST Origin non-null despite the document's no-referrer default.
    referrerPolicy: method === 'POST' ? 'same-origin' : 'no-referrer',
  });
  if (!response.ok) {
    const body = await response.json();
    throw Object.assign(new Error(body.error), {status: response.status});
  }
  return response.json();
}

function cancelRefresh() {
  clearTimeout(timer);
  request?.abort();
  request = null;
}

function lock(message, focus = false) {
  dashboard.lock();
  pendingRun = null;
  $('dashboard-selection').textContent = '';
  monitor.select(null, null);
  cancelRefresh();
  for (const action of cancellations.values()) action.controller.abort();
  cancellations.clear();
  for (const controller of decisionRequests.values()) controller.abort();
  decisionRequests.clear();
  clearPreview();
  $('run-action').textContent = '';
  session = null;
  selectedRun = null;
  data = newData(null);
  inventory = [];
  $('console').hidden = true;
  $('view').replaceChildren();
  $('detail').replaceChildren();
  $('workspaces').replaceChildren();
  delete $('workspaces').dataset.options;
  $('lock').hidden = true;
  $('login').hidden = false;
  $('code').value = '';
  setStatus(message);
  if (focus) $('code').focus();
}

function openBinding(item) {
  if (!inventory.some(w => w.id === item.workspace)) {
    $('dashboard-status').textContent = 'Workspace unavailable. Check Inventory.';
    return;
  }
  pendingRun = item;
  $('dashboard-status').textContent = 'Loading run history…';
  cancelRefresh();
  if (item.workspace !== data.workspace) data = newData(item.workspace);
  selectedRun = null;
  render();
  dashboard.refresh(inventory.find(w => w.id === data.workspace));
  refresh();
}

function select(wid) {
  pendingRun = null;
  if (wid === data.workspace) {
    selectedRun = null;
    render();
    return;
  }
  cancelRefresh();
  data = newData(wid);
  selectedRun = null;
  render();
  dashboard.refresh(inventory.find(w => w.id === wid));
  setStatus('Loading the selected workspace…');
  refresh();
}

async function refresh() {
  if (!session) return;
  const controller = new AbortController();
  request = controller;
  let delay = 2000;
  try {
    const token = session;
    const current = data;
    const {workspaces, wid, next, added} = await withDeadline(controller, 12000, async signal => {
      const {workspaces} = await get('/api/workspaces', token, signal);
      const wid = workspaces.some(w => w.id === current.workspace) ? current.workspace : (workspaces[0]?.id ?? null);
      const next = wid === current.workspace ? current : newData(wid);
      if (!wid) return {workspaces, wid, next, added: 0};
      const page = await get(`/api/events/${wid}/${next.cursor}`, token, signal);
      return {workspaces, wid, next: applyPage(next, page), added: page.events.length};
    });
    if (request !== controller) return;
    if (wid !== data.workspace) selectedRun = null;
    const redraw = $('console').hidden || added || wid !== data.workspace || next.loaded !== data.loaded ||
      JSON.stringify(inventory) !== JSON.stringify(workspaces);
    inventory = workspaces;
    data = next;
    // Wait for the final page: older runs can fall out of the retained window.
    if (pendingRun && added < 64) {
      const {workspace, run} = pendingRun;
      pendingRun = null;
      selectedRun = wid === workspace && visibleRuns(data).some(r => r.id === run) ? run : null;
      render();
      $('dashboard-status').textContent = selectedRun ? 'Run selected below.'
        : 'Run not found in the latest 256 events. Check the workspace timeline or CLI.';
      if (selectedRun) $('dashboard-selection').focus();
    } else if (redraw) render();
    checkPreviewHeads();
    const first = !$('login').hidden;
    $('login').hidden = true;
    $('lock').hidden = false;
    $('console').hidden = false;
    if (added < 64 || wid !== current.workspace) dashboard.refresh(inventory.find(w => w.id === wid));
    if (first) $('workspaces').focus({preventScroll: true});
    setStatus(added === 64 ? 'Connected · loading more history' : 'Connected');
    if (added === 64) delay = 100;
  } catch (error) {
    if (request !== controller) return;
    if (error.message === 'unauthenticated') {
      lock('Browser authentication denied. Check the code from this console instance.', true);
      return;
    }
    $('console').hidden = true;
    monitor.select(null, null);
    clearPreview();
    if (error.message === 'forbidden' || error.message === 'service_denied') {
      setStatus('Access denied. Verify the local service and owner authorization. Retrying…');
    } else if (error.message === 'invalid_request') {
      // Store changed underneath the console. Do not display an old cursor as current.
      data = newData(data.workspace);
      selectedRun = null;
      setStatus('Timeline cursor rejected. Reloading authorized history…');
    } else {
      setStatus('Service unavailable. Retrying; the previous view is hidden.');
    }
  } finally {
    if (request === controller) {
      request = null;
      timer = setTimeout(refresh, delay);
    }
  }
}

$('login').addEventListener('submit', event => {
  event.preventDefault();
  const code = $('code').value;
  $('code').value = '';
  if (!/^[0-9a-f]{64}$/.test(code)) {
    lock('Invalid browser code. Use the 64 characters shown in your terminal.', true);
    return;
  }
  cancelRefresh();
  session = code;
  $('lock').hidden = false;
  setStatus('Connecting to the local Workbench service…');
  refresh();
});
$('lock').addEventListener('click', () => lock('Locked. Enter your browser code to reconnect.', true));

function decisionButton(preview, decision, pair) {
  const accepting = decision === 'accept';
  const label = pair?.[decision] ?? (accepting ? 'Accept and promote saved result' : 'Reject saved result');
  const button = el('button', label);
  button.type = 'button';
  button.id = `${decision}-run`;
  const {run, parent, target, output} = preview;
  button.addEventListener('click', async () => {
    if (!session || $('console').hidden || button.disabled || !button.isConnected || selectedRun !== run ||
        data.workspace !== parent || decisionRequests.has(run)) return;
    const binding = `run ${run}, saved output ${output}\nWorkspace ${parent}, target revision ${target}.`;
    const prompt = pair ? `${label} (src/config.rs and src/main.rs)?\n${binding}`
      : `${accepting ? 'Accept and promote' : 'Reject'} ${binding}`;
    if (!confirm(accepting ? prompt : `${prompt}\nNo workspace will be changed.`)) return;
    const token = session;
    const controller = new AbortController();
    decisionRequests.set(run, controller);
    button.parentElement.querySelectorAll('button').forEach(item => { item.disabled = true; });
    $('preview-run').disabled = true;
    $('review-status').textContent = 'Submitting this exact saved result…';
    let message;
    try {
      const result = await withDeadline(controller, 12000, signal =>
        get(`/api/runs/${run}/${decision}/${target}/${output}`, token, signal, 'POST'));
      if (decisionRequests.get(run) !== controller) return;
      if (result.run !== run || result.state !== (accepting ? 'accepted' : 'rejected') ||
          (accepting && (result.parent !== parent || !/^[a-f0-9]{32}$/.test(result.head) ||
            result.head === target))) throw new Error('unavailable');
      if (button.isConnected) {
        watchedHeads = null;
        $('review-details').querySelector('p').textContent = accepting
          ? 'This preview shows the saved result before promotion.'
          : 'This exact saved result was rejected.';
      }
      message = accepting ? `Accepted. Promoted as parent revision ${result.head}.`
        : 'Rejected. No workspace changed.';
    } catch (error) {
      if (decisionRequests.get(run) !== controller) return;
      if (button.isConnected) document.querySelector('#review-details .owner-proof')?.remove();
      if (error.message === 'unauthenticated') {
        lock('Browser authentication denied.', true);
        return;
      }
      message = {
        stale_revision: 'Decision refused: the result or workspace is stale. Open a fresh preview.',
        forbidden: 'Decision denied.',
        busy: 'Workbench is busy; no decision was applied. Open a fresh preview when idle.',
      }[error.message] ?? 'Decision outcome unknown. Check the timeline or CLI before retrying.';
    } finally {
      if (decisionRequests.get(run) === controller) decisionRequests.delete(run);
    }
    if (session === token && selectedRun === run && data.workspace === parent) {
      $('preview-run').disabled = false;
      $('review-status').textContent = message;
    }
  });
  return button;
}

$('preview-run').addEventListener('click', async () => {
  const run = visibleRuns(data).find(item => item.id === selectedRun);
  if (!session || previewRequest || $('console').hidden || !canPreview(run) || decisionRequests.has(run.id)) return;
  clearPreview();
  const controller = new AbortController();
  const parent = data.workspace;
  previewRequest = controller;
  const panel = $('review-details');
  panel.dataset.run = run.id;
  $('preview-run').disabled = true;
  $('review-status').textContent = 'Loading saved result…';
  try {
    const result = await withDeadline(controller, 12000, signal =>
      get(`/api/runs/${run.id}/preview`, session, signal));
    if (previewRequest !== controller) return;
    if (result.run !== run.id || result.parent !== parent || result.output !== run.output) {
      throw new Error('unavailable');
    }
    const fields = el('dl');
    for (const [label, value] of Object.entries({
      'Target workspace': result.parent, 'Target revision': result.target,
      'Parent head at preview': result.parent_head, 'Baseline checkpoint': result.checkpoint,
      'Child workspace': result.child, 'Saved output revision': result.output,
      'Saved child head': result.source_head, 'Child head at preview': result.child_head,
    })) fields.append(el('dt', label), el('dd', value));
    const changes = el('ul');
    for (const row of result.changes) changes.append(el('li', row));
    const version = versionReview(result, run.tool);
    const stale = result.parent_head !== result.target || result.child_head !== result.source_head;
    panel.replaceChildren(el('h2', 'Saved result preview'), fields,
      el('p', stale ? 'Stale: a workspace head differed when previewed.'
        : 'Workspace heads matched when previewed. This does not check live edits.'),
      el('h3', 'Changed paths'), changes);
    const pair = pairReview(result);
    const summary = version ? versionProof(result) : usageProof(result);
    if (version) {
      panel.append(el('h3', version.label), el('pre', version.code));
      if (!summary) panel.append(el('p', version.status));
    } else if (pair) {
      for (const [label, line] of pair.lines) panel.append(el('h3', label), el('pre', line));
      panel.append(el('p', 'One decision covers both files. No build or test evidence for these comments.'));
    } else if (result.added) {
      panel.append(el('h3', 'Added above fn main() · agent text'), el('pre', result.added),
        el('p', 'No build or test evidence for this comment.'));
    }
    if (result.rejected) {
      panel.append(el('p', 'This exact saved result was previously rejected.'));
    } else if (!stale) {
      if (summary) {
        const proof = el('section');
        proof.id = version ? 'version-proof' : 'usage-proof';
        proof.className = 'owner-proof';
        proof.append(el('h3', 'Independent owner verification · passed'),
          el('p', `Run ${result.run} · External verifier, not a daemon attestation.`),
          el('p', summary),
          ...(version ? [] : [el('pre', result.independent.diff)]),
          el('p', `Candidate SHA-256: ${result.independent.candidate_sha256}`));
        panel.append(proof);
      }
      const actions = el('div');
      actions.append(decisionButton(result, 'accept', pair), decisionButton(result, 'reject', pair));
      panel.append(actions);
      panel.querySelector('p').setAttribute('role', 'status');
      watchedHeads = new Map([[result.parent, result.target], [result.child, result.source_head]]);
    }
    panel.hidden = false;
    $('review-status').textContent = 'Saved result loaded.';
    checkPreviewHeads();
  } catch (error) {
    if (previewRequest !== controller) return;
    if (error.message === 'unauthenticated') {
      lock('Browser authentication denied.', true);
      return;
    }
    $('review-status').textContent = error.message === 'forbidden' ? 'Saved result denied.' : 'Saved result unavailable.';
  } finally {
    if (previewRequest === controller) {
      previewRequest = null;
      $('preview-run').disabled = false;
    }
  }
});
$('cancel-run').addEventListener('click', async () => {
  const run = visibleRuns(data).find(item => item.id === selectedRun);
  if (!session || $('console').hidden || !canCancel(run) || cancellations.get(run.id)?.disabled) return;
  if (!confirm(`Request cancellation of run ${run.id}?`)) return;
  const controller = new AbortController();
  const action = {controller, disabled: true, message: `Requesting cancellation of ${run.id}…`};
  cancellations.set(run.id, action);
  renderCancellation();
  try {
    const result = await withDeadline(controller, 12000, signal =>
      get(`/api/runs/${run.id}/cancel`, session, signal, 'POST'));
    if (cancellations.get(run.id) !== action) return;
    if (result.run !== run.id || !['stopping', 'completed', 'failed', 'cancelled',
      'timed_out', 'denied'].includes(result.state)) throw new Error('unavailable');
    action.message = result.state === 'stopping'
      ? `Stop requested for ${run.id}. Check the timeline for the final outcome.`
      : `Run ${run.id} is already ${result.state}. No result was undone.`;
  } catch (error) {
    if (cancellations.get(run.id) !== action) return;
    if (error.message === 'unauthenticated') {
      lock('Browser authentication denied.', true);
      return;
    }
    action.disabled = false;
    action.message = error.message === 'forbidden' || error.message === 'service_denied'
      ? `Cancellation denied for ${run.id}.`
      : `Cancellation outcome for ${run.id} is unavailable. Check the timeline or CLI before retrying.`;
  }
  if (selectedRun === run.id) renderCancellation();
});
$('workspaces').addEventListener('change', event => select(event.target.value));
for (const tab of views) tab.addEventListener('click', () => {
  activeView = tab.dataset.view;
  for (const other of views) other.setAttribute('aria-pressed', String(other === tab));
  render();
});
addEventListener('pagehide', () => lock('Locked. Enter your browser code to reconnect.'));
