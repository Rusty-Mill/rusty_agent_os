"""Static owner report. Render only validated coding_history records."""
from datetime import datetime, timezone
from html import escape
from pathlib import Path


_LABELS = (('run', 'Run ID'), ('workspace', 'Workspace'), ('target', 'Target revision'),
           ('candidate', 'Candidate · SHA-256'), ('proposal_sha256', 'Proposal · SHA-256'))


def _row(record):
    provider = escape(record['provider'].title())
    state = escape(record['state'].title())
    action = escape(record['action'].title())
    note = ''
    origin = 'Interrupted' if record.get('interrupted') else 'Completed'
    changed = ' changed' if record.get('current') is False else ''
    if record.get('interrupted') or 'current' in record:
        if 'current' in record:
            if record['current']:
                state += '<em class="pass">Current</em>'
                note = 'The promoted revision and workspace files matched at export.'
            else:
                state += '<em class="blocked">Changed</em>'
                note = 'The workspace revision or files changed after promotion.'
        else:
            state = '<span class="blocked">Unresolved</span>'
            note = 'No unique commit matched the recorded intent. Do not retry.'
        note = f'<p class="note">{note}</p>'
    check = ('<span class="pass">✓ Passed</span>' if record['observed'] else
             '<span class="blocked">× Blocked</span>')
    fields = ''.join(f'<dt>{label}</dt><dd>{escape(record[key])}</dd>' for key, label in _LABELS)
    if 'checkpoint' in record:
        fields += (f'<dt>Prior checkpoint</dt><dd>{escape(record["checkpoint"])}</dd>'
                   f'<dt>Promoted revision</dt><dd>{escape(record["promoted_head"])}</dd>')
    return f"""<details><summary>
      <strong class="{origin.lower()}{changed}">{provider}<em>{origin}</em></strong><code>{escape(record['run'][:10])}</code>
      <span class="vm"><small>VM check</small>{check}</span>
      <span class="outcome"><small>Outcome</small>{state}</span>
    </summary><section><h2>Recorded action: {action}</h2>{note}<dl>{fields}</dl></section></details>"""


def render(records, fixtures):
    css = (Path(__file__).parent / 'ui/history.css').read_text(encoding='utf-8')
    stamp = datetime.now(timezone.utc).strftime('%d %b %Y · %H:%M UTC')
    count = len(records)
    passed = sum(record['observed'] for record in records)
    label = 'Offline fixtures · Recording stand-ins' if fixtures else 'Saved sessions'
    interrupted = sum(bool(record.get('interrupted')) for record in records)
    proof = 'Evidence verified at export'
    description = ('Rusty Attest matched the proposal, build record, decision and outcome for every run. '
                   'This snapshot does not verify live provider use or current workspace state.')
    if interrupted or any('current' in record for record in records):
        proof = 'Promotion checks at export'
        description = ('Accepted records the owner decision. Committed confirms a promotion after an interruption. '
                       'Current and Changed compare the workspace with that promotion at export.')
        if any(record['state'] == 'unresolved' for record in records):
            description += ' Unresolved means no unique commit was confirmed. Do not retry.'
    filters = ''
    if count > 1:
        groups = [('all', 'All', count), ('completed', 'Completed', count - interrupted),
                  ('interrupted', 'Interrupted', interrupted),
                  ('changed', 'Changed', sum(r.get('current') is False for r in records))]
        options = []
        for key, title, total in groups:
            if key != 'all' and total in (0, count):
                continue
            checked = ' checked' if key == 'all' else ''
            options.append(f'<label><input type="radio" name="view" id="{key}"{checked}>'
                           f'{title} ({total})</label>')
        if len(options) > 1:
            filters = '<fieldset><legend>Show runs</legend>' + ''.join(options) + '</fieldset>'
    rows = ''.join(map(_row, records))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Coding history · Rusty Agent OS</title><style>{css}</style></head>
<body><main><header><b>Rusty Agent OS</b> / Workbench 0.8 <span>Read-only</span></header>
<h1>Coding history</h1><p>{label}</p>
<div class="proof"><b>{proof}</b><time>{stamp}</time></div>
<p>{description}</p>
<div class="totals"><b>{count} {'run' if count == 1 else 'runs'}</b>
<span class="pass">VM passed: {passed}</span><span class="blocked">Blocked: {count - passed}</span></div>
{filters}
<div class="head"><span>Route</span><span>Run ID</span><span>VM check</span><span>Outcome</span></div>
{rows}
<footer>Expand a run to inspect identifiers and hashes. Passed means the VM reported a successful
build and tests. Blocked means failure or incomplete evidence. Neither result grants approval.</footer>
</main></body></html>"""
