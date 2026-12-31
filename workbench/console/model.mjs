const sequence = /^(0|[1-9][0-9]{0,19})$/;
const max = 18446744073709551615n;
export const retention = 256;

export function applyPage(data, page) {
  if (!sequence.test(page.next) || !Array.isArray(page.events) || page.events.length > 64) {
    throw new Error('Invalid event page');
  }
  let cursor = BigInt(data.cursor);
  let parent = data.parent;
  for (const row of page.events) {
    cursor += 1n;
    if (row.workspace !== data.workspace || row.seq !== String(cursor)) {
      throw new Error('Event scope or order changed');
    }
    if (row.kind === 'publication' && row.op === 'branch' && row.result === 'committed') {
      parent = row.parent;
    }
  }
  if (cursor > max || page.next !== String(cursor)) throw new Error('Invalid event cursor');
  return {...data, parent, loaded: true, cursor: page.next, events: data.events.concat(page.events).slice(-retention)};
}

export function visibleRuns(data) {
  const runs = new Map();
  for (const e of data.events) {
    if (!e.run) continue;
    const run = runs.get(e.run) ?? {id: e.run, state: 'not in recent history'};
    for (const field of ['subject', 'tool', 'revision', 'grant']) {
      if (e.op !== 'cancel' && e.kind !== 'publication' && e[field]) run[field] = e[field];
    }
    if ((e.kind === 'decision' && e.op !== 'cancel') || ['lifecycle', 'exit'].includes(e.kind)) {
      run.state = e.result;
    }
    if (e.output_revision) run.output = e.output_revision;
    if (e.kind === 'verification') {
      run.verification = e.result;
      run.verifier = e.verifier;
    }
    runs.delete(e.run);
    runs.set(e.run, run);
  }
  return [...runs.values()].reverse();
}

export async function withDeadline(controller, ms, operation) {
  let timeout;
  try {
    const deadline = new Promise((_, reject) => {
      timeout = setTimeout(() => {
        reject(new Error('unavailable'));
        controller.abort();
      }, ms);
    });
    return await Promise.race([deadline, operation(controller.signal)]);
  } finally {
    clearTimeout(timeout);
  }
}

export function visibleTimeline(data, run) {
  return data.events.filter(e => !run || (e.run ?? e.job_id ?? e.review_run) === run).reverse();
}

export function pairReview({pair}) {
  if (!pair) return null;
  return {
    lines: [
      ['src/config.rs · above pub fn validate_root · untrusted agent text', pair.config],
      ['src/main.rs · above fn main · untrusted agent text', pair.main],
    ],
    accept: 'Accept and promote both files',
    reject: 'Reject both files',
  };
}

export function versionReview({flag}, tool) {
  if (flag === undefined && tool !== 'edit-version') return null;
  if ((tool && tool !== 'edit-version') || !['--version', '-V'].includes(flag)) {
    throw new Error('Invalid version preview');
  }
  return {
    label: `src/main.rs · insert after reading op · ${flag}`,
    code: `    if op == "${flag}" && args.len() == 0 {
        println!("raosd {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
`,
    status: 'Unverified. No independent build or test evidence for this version change.',
  };
}

function currentProof(preview) {
  if (preview.added !== undefined || preview.pair !== undefined || preview.rejected ||
      !preview.target || !preview.source_head || preview.parent_head !== preview.target ||
      preview.child_head !== preview.source_head || preview.changes?.length !== 1 ||
      preview.changes[0] !== 'M src/main.rs') return null;
  return preview.independent;
}

export function versionProof(preview) {
  const proof = currentProof(preview);
  const {flag} = preview;
  if (!['--version', '-V'].includes(flag) || proof?.flag !== flag || proof.verified !== true ||
      proof.diff !== undefined || !/^[a-f0-9]{64}$/.test(proof.baseline_sha256) ||
      !/^[a-f0-9]{64}$/.test(proof.candidate_sha256)) return null;
  const c = proof.checks;
  const expected = {before_build: 0, after_build: 0, before_usage: 1, after_usage: 1,
    before_selected: 1, after_selected: 0, before_other: 1, after_other: 1,
    before_extra: 1, after_extra: 1, before_matches: true, after_matches: true};
  if (!c || Object.keys(c).length !== Object.keys(expected).length ||
      Object.entries(expected).some(([key, value]) => c[key] !== value)) return null;
  const other = flag === '-V' ? '--version' : '-V';
  return `Before/after · offline cargo build: exit ${c.before_build}/${c.after_build}. ` +
    `${flag}: exit ${c.before_selected}/${c.after_selected}. ` +
    `${other}: exit ${c.before_other}/${c.after_other}. ` +
    `${flag} with extra argument: exit ${c.before_extra}/${c.after_extra}. ` +
    `No-argument usage: exit ${c.before_usage}/${c.after_usage}. Output matched.`;
}

export function usageProof(preview) {
  const proof = currentProof(preview);
  if (!proof || preview.flag !== undefined || proof.flag !== undefined ||
      typeof proof.diff !== 'string' || proof.checks?.tests !== 0) return null;
  const c = proof.checks;
  return `Offline cargo build (before/after): exit ${c.before_build}/${c.after_build}. ` +
    `Usage matched (expected exit 1): ${c.before_usage}/${c.after_usage}. ` +
    `Offline cargo test: exit ${c.tests}.`;
}
