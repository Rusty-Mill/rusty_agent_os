const validId = value => typeof value === 'string' && /^[0-9a-f]{32}$/.test(value);

export function createMonitor($, request, clock = globalThis) {
  const node = name => $('monitor-' + name);
  const panel = node('panel');
  const attach = node('attach');
  const lines = node('lines');
  const mode = node('mode');
  const now = () => clock.Date.now();
  const grant = node('grant');
  const commands = node('commands');
  const actions = ['grant', 'revoke', 'status', 'history'];
  const focused = () => panel.ownerDocument.activeElement;
  let current, connection;

  function busy(value) {
    for (const name of actions) node(name).ariaDisabled = String(value);
  }

  function showAccess(seconds) {
    const previous = focused();
    grant.hidden = seconds > 0;
    commands.hidden = !seconds;
    node('remaining').textContent = seconds ? `${seconds}s left` : '';
    if (!seconds) {
      node('snapshot').textContent = node('label').textContent = '';
      node('result').hidden = true;
      if (['status', 'history', 'revoke', 'snapshot'].some(name => node(name) === previous)) {
        grant.focus();
      }
    } else if (previous === grant) node('status').focus();
  }

  function countdown(link) {
    const seconds = Math.max(0, Math.ceil((link.until - now()) / 1000));
    const label = seconds ? 'Commands granted' : 'Read-only';
    if (mode.textContent !== label) mode.textContent = label;
    showAccess(seconds);
    return seconds;
  }

  function disconnect(message = '') {
    const previous = focused();
    const old = connection;
    connection = null;
    if (old) clock.clearInterval(old.timer);
    if (old?.client) request(`${old.path}/${old.client}/detach`, 'POST').catch(() => {});
    showAccess(0);
    node('access').hidden = true;
    lines.textContent = '';
    node('state').textContent = '';
    node('terminal').hidden = node('detach').hidden = true;
    mode.textContent = message;
    attach.hidden = false;
    attach.textContent = message ? 'Reconnect read-only' : 'Attach read-only';
    if (message && [...actions, 'detach', 'lines', 'snapshot'].some(name => node(name) === previous)) attach.focus();
  }

  function renderFrame(link, action, started, result) {
    if (!validId(result.client) || !validId(result.block) ||
        (link.client && (link.client !== result.client || link.block !== result.block)) ||
        typeof result.state !== 'string' || !Array.isArray(result.lines) ||
        !result.lines.every(line => typeof line === 'string')) throw new Error('invalid');
    link.client = result.client;
    link.block = result.block;
    node('terminal').hidden = false;
    const {seconds, leased} = result;
    if (!Number.isInteger(seconds) || seconds < 0 || seconds > 30 || leased !== (seconds > 0) ||
        (leased && ['attach', 'revoke'].includes(action))) throw new Error('invalid');
    // Polls can shorten a lease, never extend or establish one.
    const deadline = started + seconds * 1000;
    link.until = action === 'grant' ? deadline : Math.min(link.until, deadline);
    node('access').hidden = false;
    const remaining = countdown(link);
    if (action === 'revoke') return; // No daemon snapshot in a revoke reply.
    if (node('state').textContent !== result.state) node('state').textContent = result.state;
    if (action === 'history' || action === 'status') {
      if (remaining) {
        node('result').hidden = false;
        node('label').textContent = action === 'history' ? 'History snapshot' : 'Status snapshot';
        node('snapshot').textContent = result.lines.join('\n') || 'No events.';
      }
      return;
    }
    const text = result.lines.join('\n') || 'Waiting for events…';
    if (text !== lines.textContent) {
      const follow = lines.scrollHeight - lines.clientHeight <= lines.scrollTop + 2;
      lines.textContent = text;
      if (follow) lines.scrollTop = lines.scrollHeight;
    }
    link.next = now() + 2000;
  }

  async function send(action) {
    const link = connection;
    if (!link || link.busy) return;
    const started = now();
    if (['history', 'status', 'revoke'].includes(action) && link.until <= started) return;
    if (action === 'grant' && link.until > started) return;
    link.busy = true;
    busy(true);
    if (action === 'revoke') {
      link.until = 0;
      countdown(link);
    }
    try {
      const prefix = link.client ? `${link.path}/${link.client}` : link.path;
      const result = await request(`${prefix}/${action}`, 'POST');
      if (link !== connection) return;
      renderFrame(link, action, started, result);
      if (action === 'attach') link.timer = clock.setInterval(() => {
        if (connection !== link) return;
        countdown(link);
        if (now() >= link.next) return send('poll');
      }, 1000);
    } catch (error) {
      if (link === connection) disconnect(error?.status === 409
        ? 'Session expired or request denied.' : 'Monitor unavailable.');
    } finally {
      link.busy = false;
      if (link === connection) busy(false);
    }
  }

  attach.addEventListener('click', () => {
    if (panel.hidden || connection) return;
    const moveFocus = focused() === attach;
    attach.hidden = true;
    mode.textContent = 'Connecting…';
    node('detach').hidden = false;
    if (moveFocus) node('detach').focus();
    connection = {path: current.path, until: 0};
    return send('attach');
  });
  for (const action of actions) {
    node(action).addEventListener('click', () => send(action));
  }
  node('detach').addEventListener('click', () => disconnect('Detached.'));

  async function select(workspace, run) {
    const path = validId(workspace) && validId(run) ? `/api/monitor/${workspace}/${run}` : null;
    if (current?.path === path) return;
    disconnect();
    panel.hidden = true;
    node('run').textContent = '';
    const selection = current = {path};
    if (!path) return;
    try {
      const result = await request('/api/monitor', 'GET');
      if (selection === current && result.enabled === true) {
        node('run').textContent = run;
        panel.hidden = false;
      }
    } catch {
      // Retry discovery on a later render, never replay an attachment.
      if (selection === current) current = null;
    }
  }
  return {select};
}