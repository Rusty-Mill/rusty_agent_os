import {withDeadline} from './model.mjs';

const base = '/api/dashboard';
const validId = id => typeof id === 'string' && /^[a-f0-9]{32}$/.test(id);
const validName = name => typeof name === 'string' && /^[A-Za-z][A-Za-z0-9_-]{0,23}$/.test(name);
const labels = {claude: 'Claude', codex: 'Codex', hermes: 'Hermes'};
const validExternal = agent => validName(agent?.name) && typeof agent.provider === 'string' &&
  (agent.provider === 'mcp' || Object.hasOwn(labels, agent.provider));

export function makeBrief(workspace, task, recipient) {
  if (recipient !== undefined && !validExternal(recipient)) return '';
  if (!validId(workspace?.id) || !validId(workspace.head) || typeof task !== 'string' ||
      !task.trim() || task.length > 800 || /[\x00-\x09\x0b-\x1f\x7f]|[a-f0-9]{64}/i.test(task)) return '';
  return `Workbench task · workspace ${workspace.id}\nExpected revision ${workspace.head}\n` +
    (recipient ? `External profile: ${recipient.name} (${recipient.provider})\n` : '') +
    'Check MCP scope first. Stop on mismatch, missing authority or unsupported work. Use only scoped Workbench tools. ' +
    'Do not promote or retry an uncertain result. Return the run ID and changed paths for owner review.\n\n' + task.trim();
}

export function actionPath(action, agent, workspace) {
  const root = `${base}/${action}`;
  if (action === 'sync') return validId(workspace?.id) ? `${root}/${workspace.id}` : null;
  if (action === 'external' || action === 'forget') {
    return validExternal(agent) ? `${root}/${agent.provider}/${agent.name}` : null;
  }
  if (!validName(agent?.name)) return null;
  if (action === 'register') return `${root}/${agent.name}`;
  if (!validId(workspace?.id)) return null;
  const path = `${root}/${agent.name}/${workspace.id}`;
  if (action === 'grant' && agent.workspace === null) return path;
  if (agent.workspace !== workspace.id) return null;
  if (action === 'revoke') return path;
  if (action === 'run' && agent.seconds > 0 && validId(workspace.head)) return `${path}/${workspace.head}`;
  return null;
}

function options(select, rows, preferred) {
  const key = JSON.stringify(rows);
  const previous = preferred ?? select.value;
  if (select.dataset.options !== key) {
    select.replaceChildren(...rows.map(([value, label]) => {
      const option = select.ownerDocument.createElement('option');
      option.value = value;
      option.textContent = label;
      return option;
    }));
    select.dataset.options = key;
  }
  if (previous !== select.value && rows.some(([value]) => value === previous)) select.value = previous;
}

export function createDashboard($, request, openRun, denied, ask = text => confirm(text)) {
  const ui = key => $('dashboard-' + key);
  const profile = ui('agent'), recent = ui('recent'), name = ui('name');
  const externalName = ui('external-name'), provider = ui('provider'), target = ui('target');
  let snapshot, workspace, reading, writing, disabled, blocked;
  const selected = () => snapshot?.agents.find(agent => agent.name === profile.value);
  const task = ui('task'), brief = ui('brief');
  const send = ui('dispatch'), progress = ui('dispatch-status');
  const review = ui('dispatch-review');
  let preparedNonce, submittedNonce;
  function enabledRecipient(dispatch = snapshot?.dispatch) {
    const providers = dispatch?.providers;
    return recipient && Object.hasOwn(labels, recipient.provider) && Array.isArray(providers) &&
      providers.includes(recipient.provider) && target.value === recipient.name;
  }
  function clearBrief() {
    preparedNonce = undefined;
    send.disabled = true;
    brief.value = ui('hint').textContent = '';
    brief.hidden = true;
  }
  // undefined is an untargeted draft; null requires an explicit new choice.
  let recipient;
  function renderTargets() {
    const rows = [['', 'No target'], ...snapshot.external.map(a => [a.name, `${a.name} · ${a.provider}`])];
    if (recipient === null) rows.unshift(['?', 'Target unavailable — choose again']);
    options(target, rows, recipient === null ? '?' : recipient?.name ?? '');
  }
  target.addEventListener('change', () => {
    if (!snapshot || writing) return;
    recipient = target.value ? snapshot.external.find(a => a.name === target.value) ?? null : undefined;
    clearBrief();
    renderTargets();
    render();
  });
  task.addEventListener('input', clearBrief);
  ui('prepare').addEventListener('click', () => {
    if (!snapshot || writing || recipient === null) return;
    brief.value = makeBrief(workspace, task.value, recipient);
    brief.hidden = !brief.value;
    preparedNonce = snapshot.dispatch?.nonce;
    render();
    ui('hint').textContent = brief.value ? 'Review and copy manually. Nothing sent or granted.'
      : 'Select a workspace and enter 1–800 characters without keys or control characters.';
    if (!send.disabled) ui('hint').textContent = `Review the task before sending to ${labels[recipient.provider]}. Nothing sent yet.`;
    if (preparedNonce && enabledRecipient() && brief.value && unsafeTask()) {
      ui('hint').textContent = 'Manual handoff only. Remove URLs and control characters before sending.';
    }
  });

  function unsafeTask() {
    return /[\x80-\x9f]|:\/\/|\b(?:www\.|https?:|data:|mailto:|file:)/i.test(task.value);
  }

  function dispatchBody() {
    const dispatch = snapshot?.dispatch;
    if (!validId(dispatch?.nonce) || dispatch.nonce !== preparedNonce || dispatch.nonce === submittedNonce ||
        !['idle', 'review', 'failed'].includes(dispatch.state) ||
        unsafeTask() || !enabledRecipient() || !brief.value ||
        brief.value !== makeBrief(workspace, task.value, recipient)) return null;
    return {nonce: preparedNonce, provider: recipient.provider, name: recipient.name, workspace: workspace.id, head: workspace.head,
      task: task.value.trim()};
  }

  function reviewBinding() {
    const item = snapshot?.dispatch;
    if (!['working', 'review'].includes(item?.state) || !validName(item.name) || !validId(item.workspace) || !validId(item.run)) return null;
    return {name: item.name, provider: item.provider, workspace: item.workspace, run: item.run};
  }
  review.addEventListener('click', () => {
    const binding = reviewBinding();
    if (!writing && binding) openRun(binding);
  });

  const history = ui('claude-recent');
  ui('claude-open').addEventListener('click', () => {
    const row = snapshot?.provider_runs?.find(r => r.run === history.value);
    if (!writing && row && validId(row.workspace) && validId(row.run)) openRun(row);
  });

  function render() {
    const agent = selected();
    const busy = !snapshot || Boolean(writing);
    send.hidden = progress.hidden = !snapshot?.dispatch;
    send.textContent = enabledRecipient() ? `Send to ${labels[recipient.provider]}…` : 'Send to provider…';
    send.disabled = busy || !dispatchBody();
    review.hidden = !reviewBinding();
    review.disabled = busy;
    const state = snapshot?.dispatch?.state;
    const label = labels[snapshot?.dispatch?.provider] ?? 'Provider';
    review.textContent = `${state === 'working' ? 'Monitor' : 'Review'} ${label} run`;
    ui('claude-open').disabled = busy || !history.value;
    progress.textContent = !state || state === 'idle' ? ''
      : state === 'working' && !review.hidden && snapshot.dispatch.phase
        ? `${label} · ${snapshot.dispatch.name} · worker ${snapshot.dispatch.phase} · awaiting provider exit`
      : state === 'working' ? `${label} is working…`
      : !review.hidden ? `${label} run ready for manual review.`
      : state === 'failed' ? `${label} dispatch failed. Check the timeline.`
      : `${label} outcome unknown. Check the timeline before restarting Workbench.`;
    if (state && state !== 'idle' && ui('status').textContent.startsWith('Queued for ')) ui('status').textContent = '';
    ui('forget').disabled = busy || !recipient;
    ui('prepare').disabled = busy || recipient === null;
    ui('external-register').disabled = externalName.disabled = provider.disabled = target.disabled = busy;
    ui('register').disabled = name.disabled = busy;
    recent.disabled = ui('open').disabled = busy || !recent.value;
    const evidence = snapshot?.evidence;
    ui('evidence').textContent = !evidence ? 'Unavailable' : evidence.state === 'verified'
      ? `Verified · ${evidence.records} records` : evidence.state === 'empty' ? 'Not exported' : 'Verification failed';
    ui('evidence').dataset.state = evidence?.state ?? '';
    ui('history').textContent = !snapshot ? 'Refresh to load runs.'
      : recent.value ? 'Open a run to monitor it or preview its saved result.'
      : 'Your last 20 runs across workspaces will appear here.';
    profile.disabled = busy || !agent;
    for (const key of ['grant', 'run', 'revoke', 'sync']) {
      ui(key).disabled = busy || !actionPath(key, agent, workspace);
    }
    ui('refresh').disabled = Boolean(writing);
    ui('guide').textContent = !snapshot ? 'Refresh to check permissions.'
      : !agent ? 'Register a name for the bundled edit-note agent. This grants no access.'
      : !workspace ? 'Select a workspace above.'
      : !agent.workspace ? `Grant access to ${workspace.source} before running an edit.`
      : agent.workspace !== workspace.id ? `Select workspace ${agent.workspace} above to run or revoke.`
      : 'Run one edit (5 s limit), then open the run to review the saved result.';
    ui('access').textContent = !agent ? '' : !agent.workspace ? 'No local grant'
      : agent.workspace !== workspace?.id ? 'Other workspace' : `${agent.seconds}s left`;
    const active = snapshot?.agents.filter(item => item.workspace).length;
    ui('summary').textContent = snapshot ? `${active} active grant${active === 1 ? '' : 's'}` : 'Unavailable';
  }

  function lock() {
    reading?.abort();
    writing?.abort();
    reading = writing = snapshot = workspace = null;
    blocked = disabled = false;
    delete ui('evidence').dataset.state;
    ui('panel').hidden = true;
    send.hidden = progress.hidden = review.hidden = true;
    send.textContent = review.textContent = progress.textContent = '';
    ui('external').open = false;
    submittedNonce = undefined;
    task.value = '';
    clearBrief();
    ui('panel').open = true;
    name.value = '';
    externalName.value = provider.value = '';
    recipient = undefined;
    options(target, []);
    options(profile, []);
    options(recent, []);
    options(history, []);
    ui('claude-history').hidden = true;
    for (const key of ['status', 'summary', 'guide', 'access', 'history', 'evidence']) ui(key).textContent = '';
  }

  async function refresh(current, preferred, run) {
    if (workspace?.id !== current?.id || workspace?.head !== current?.head) {
      task.value = '';
      clearBrief();
    }
    workspace = current;
    if (snapshot) render();
    if (disabled || blocked || reading || writing) return;
    const controller = reading = new AbortController();
    try {
      const value = await withDeadline(controller, 12000, signal => request(base, signal, 'GET'));
      if (reading !== controller) return;
      if (value.enabled === false) {
        lock();
        disabled = true;
        return;
      }
      const external = value.external === undefined ? [] : value.external;
      const names = new Set(value.agents.map(a => a.name));
      for (const item of external) {
        if (!validExternal(item) || names.has(item.name)) throw new Error();
        names.add(item.name);
      }
      if (brief.value && (preparedNonce !== value.dispatch?.nonce ||
          enabledRecipient() !== enabledRecipient(value.dispatch))) clearBrief();
      snapshot = {...value, external};
      const runs = value.provider_runs ?? [];
      options(history, runs.map(r => [r.run, `${labels[r.provider]} · ${r.name} · ${r.run.slice(0, 10)} · ${r.workspace.slice(0, 8)}`]));
      ui('claude-history').hidden = !runs.length;
      if (recipient && !external.some(a => a.name === recipient.name && a.provider === recipient.provider)) {
        recipient = null;
        clearBrief();
      }
      renderTargets();
      options(recent, value.recent.map(item => [item.run,
        `${item.name} · ${item.run.slice(0, 10)} · ${item.workspace.slice(0, 8)}`]), run);
      options(profile, value.agents.map(a => [a.name, a.workspace ? `${a.name} · granted` : a.name]), preferred);
      ui('panel').hidden = false;
      render();
    } catch (error) {
      if (reading !== controller) return;
      if (error?.message === 'unauthenticated') return denied();
      const currentWorkspace = workspace;
      lock();
      workspace = currentWorkspace;
      blocked = true;
      ui('panel').hidden = false;
      render();
      ui('status').textContent = 'Dashboard unavailable. Refresh to check access and recent runs.';
    } finally {
      if (reading === controller) reading = null;
    }
  }

  async function submit(action) {
    const externalAction = action === 'external' || action === 'forget';
    const agent = action === 'forget' ? recipient
      : action === 'external' ? {name: externalName.value, provider: provider.value}
      : action === 'register' ? {name: name.value} : selected();
    const body = action === 'dispatch' ? dispatchBody() : undefined;
    if (action === 'dispatch' && !body) return;
    const path = body ? `${base}/dispatch` : actionPath(action, agent, workspace);
    if (!snapshot || writing || !path) return;
    if ((action === 'register' || action === 'external') &&
        [...snapshot.agents, ...snapshot.external].some(a => a.name === agent.name)) {
      ui('status').textContent = 'That name is already registered. Choose a different name.';
      return;
    }
    if (body) {
      const label = labels[body.provider];
      const route = ['codex', 'hermes'].includes(body.provider)
        ? `${label} returns a fixed decision to Workbench, which calls Rusty MCP. ` : '';
      if (!ask(`Send to ${label} as ${body.name}? This may incur paid ${label} usage.\n` +
          `Workspace ${body.workspace}\nHead ${body.head}\n` +
          (route ? `Workbench sends ${label} the task text only, without workspace IDs. `
                 : `${label} receives the task, IDs and metadata. `) +
          'Your local CLI instructions and policies may apply. ' +
          route + 'Allow one edit-note (5000 ms worker limit), ' +
          `manual review, no promotion.\n\nTask:\n${body.task}`)) return;
      submittedNonce = body.nonce;
      clearBrief();
    }
    if (action === 'forget') {
      if (!ask(`Forget external profile ${agent.name} (${agent.provider})? This does not revoke MCP access.`)) return;
      clearBrief();
    }
    if (action === 'run' && !ask(`Run edit-note once as ${agent.name} (5 s limit)?\n` +
        `Workspace ${workspace.id}\nHead ${workspace.head}\nReview the saved result before promotion.`)) return;
    reading?.abort();
    reading = null;
    const controller = writing = new AbortController();
    render();
    ui('status').textContent = 'Waiting for Workbench…';
    try {
      const result = await withDeadline(controller, action === 'sync' ? 35000 : 12000,
        signal => request(path, signal, 'POST', body));
      if (writing !== controller) return;
      if (result.ok !== true || (action === 'run' && !validId(result.run))) throw new Error();
      if (action === 'external') externalName.value = '';
      if (action === 'register') name.value = '';
      ui('status').textContent = {
        dispatch: body && `Queued for ${labels[body.provider]}.`,
        forget: `Forgot ${agent?.name} (${agent?.provider}).`,
        external: `Registered ${agent?.name} (${agent?.provider}). No access granted.`,
        register: `Registered ${agent?.name}.`,
        grant: `Granted ${agent?.name} access for up to 5 minutes.`,
        revoke: `Revoked access for ${agent?.name}.`,
        run: `Submitted ${result.run}. Open run to check the outcome.`,
        sync: 'Export complete. Check the ledger status above.',
      }[action];
      // Never re-enable actions against pre-mutation permissions.
      writing = snapshot = null;
      if (action === 'forget') recipient = null;
      await refresh(workspace, externalAction || body ? profile.value : agent?.name, body ? undefined : result.run);
    } catch (error) {
      if (writing !== controller) return;
      if (error?.message === 'unauthenticated') return denied();
      writing = snapshot = null;
      blocked = true;
      render();
      if (body) {
        ui('status').textContent = error?.status === 409
          ? 'Dispatch refused. Refresh and check the profile and workspace head.'
          : `${labels[body.provider]} outcome unknown. Check the timeline and refresh the dashboard.`;
        return;
      }
      if (externalAction) {
        ui('status').textContent = error?.status === 409
          ? 'Request refused. Refresh and check the profile name and provider.'
          : 'Outcome unknown. Refresh and check registered profiles before retrying.';
        return;
      }
      ui('status').textContent = error?.status === 409
        ? 'Request refused. Refresh and check the name, grant and workspace head.'
        : 'Outcome unknown. Check the timeline before retrying. A daemon grant may remain for up to 5 minutes.';
    }
  }

  ui('external-form').addEventListener('submit', event => {
    event.preventDefault();
    return submit('external');
  });
  ui('form').addEventListener('submit', event => {
    event.preventDefault();
    return submit('register');
  });
  for (const action of ['grant', 'run', 'revoke', 'sync', 'forget', 'dispatch']) {
    ui(action).addEventListener('click', () => submit(action));
  }
  ui('open').addEventListener('click', () => {
    const item = snapshot?.recent.find(row => row.run === recent.value);
    if (item && validId(item.workspace) && validId(item.run)) openRun(item);
  });
  profile.addEventListener('change', render);
  ui('refresh').addEventListener('click', () => {
    blocked = false;
    ui('status').textContent = '';
    return refresh(workspace);
  });
  return {refresh, lock};
}
