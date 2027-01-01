import {withDeadline} from './model.mjs';

const base = '/api/dashboard';
const validId = id => typeof id === 'string' && /^[a-f0-9]{32}$/.test(id);
const validName = name => typeof name === 'string' && /^[A-Za-z][A-Za-z0-9_-]{0,23}$/.test(name);
const validExternal = agent => validName(agent?.name) && ['claude', 'codex', 'hermes', 'mcp'].includes(agent.provider);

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
  function clearBrief() {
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
    ui('hint').textContent = brief.value ? 'Review and copy manually. Nothing sent or granted.'
      : 'Select a workspace and enter 1–800 characters without keys or control characters.';
  });

  function render() {
    const agent = selected();
    const busy = !snapshot || Boolean(writing);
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
    ui('external').open = false;
    task.value = '';
    clearBrief();
    ui('panel').open = true;
    name.value = '';
    externalName.value = provider.value = '';
    recipient = undefined;
    options(target, []);
    options(profile, []);
    options(recent, []);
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
      snapshot = {...value, external};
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
    const path = actionPath(action, agent, workspace);
    if (!snapshot || writing || !path) return;
    if ((action === 'register' || action === 'external') &&
        [...snapshot.agents, ...snapshot.external].some(a => a.name === agent.name)) {
      ui('status').textContent = 'That name is already registered. Choose a different name.';
      return;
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
        signal => request(path, signal, 'POST'));
      if (writing !== controller) return;
      if (result.ok !== true || (action === 'run' && !validId(result.run))) throw new Error();
      if (action === 'external') externalName.value = '';
      if (action === 'register') name.value = '';
      ui('status').textContent = {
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
      await refresh(workspace, externalAction ? profile.value : agent?.name, result.run);
    } catch (error) {
      if (writing !== controller) return;
      if (error?.message === 'unauthenticated') return denied();
      writing = snapshot = null;
      blocked = true;
      render();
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
  for (const action of ['grant', 'run', 'revoke', 'sync', 'forget']) {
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
