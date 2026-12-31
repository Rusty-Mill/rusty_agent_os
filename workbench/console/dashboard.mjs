import {withDeadline} from './model.mjs';

const base = '/api/dashboard';
const validId = id => typeof id === 'string' && /^[a-f0-9]{32}$/.test(id);
const validName = name => typeof name === 'string' && /^[A-Za-z][A-Za-z0-9_-]{0,23}$/.test(name);

export function makeBrief(workspace, task) {
  if (!validId(workspace?.id) || !validId(workspace.head) || typeof task !== 'string' ||
      !task.trim() || task.length > 800 || /[\x00-\x09\x0b-\x1f\x7f]|[a-f0-9]{64}/i.test(task)) return '';
  return `Workbench task · workspace ${workspace.id}\nExpected revision ${workspace.head}\n` +
    'Check MCP scope first. Stop on mismatch, missing authority or unsupported work. Use only scoped Workbench tools. ' +
    'Do not promote or retry an uncertain result. Return the run ID and changed paths for owner review.\n\n' + task.trim();
}

export function actionPath(action, agent, workspace) {
  const root = `${base}/${action}`;
  if (action === 'sync') return validId(workspace?.id) ? `${root}/${workspace.id}` : null;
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
  let snapshot, workspace, reading, writing, disabled, blocked;
  const selected = () => snapshot?.agents.find(agent => agent.name === profile.value);
  const task = ui('task'), brief = ui('brief');
  function clearBrief() {
    brief.value = ui('hint').textContent = '';
    brief.hidden = true;
  }
  task.addEventListener('input', clearBrief);
  ui('prepare').addEventListener('click', () => {
    brief.value = snapshot && !blocked ? makeBrief(workspace, task.value) : '';
    brief.hidden = !brief.value;
    ui('hint').textContent = brief.value ? 'Review and copy manually. Nothing sent or granted.'
      : 'Select a workspace and enter 1–800 characters without keys or control characters.';
  });

  function render() {
    const agent = selected();
    const busy = !snapshot || Boolean(writing);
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
      snapshot = value;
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
    const agent = action === 'register' ? {name: name.value} : selected();
    const path = actionPath(action, agent, workspace);
    if (!snapshot || writing || !path) return;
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
      if (action === 'register') name.value = '';
      ui('status').textContent = {
        register: `Registered ${agent?.name}.`,
        grant: `Granted ${agent?.name} access for up to 5 minutes.`,
        revoke: `Revoked access for ${agent?.name}.`,
        run: `Submitted ${result.run}. Open run to check the outcome.`,
        sync: 'Export complete. Check the ledger status above.',
      }[action];
      // Never re-enable actions against pre-mutation permissions.
      writing = snapshot = null;
      await refresh(workspace, agent?.name, result.run);
    } catch (error) {
      if (writing !== controller) return;
      if (error?.message === 'unauthenticated') return denied();
      writing = snapshot = null;
      blocked = true;
      render();
      ui('status').textContent = error?.status === 409
        ? 'Request refused. Refresh and check the name, grant and workspace head.'
        : 'Outcome unknown. Check the timeline before retrying. A daemon grant may remain for up to 5 minutes.';
    }
  }

  ui('form').addEventListener('submit', event => {
    event.preventDefault();
    return submit('register');
  });
  for (const action of ['grant', 'run', 'revoke', 'sync']) {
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
