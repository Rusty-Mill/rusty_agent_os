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

export function usageProof(preview) {
  const proof = preview.independent;
  if (!proof || preview.flag !== undefined || preview.added !== undefined || preview.rejected || preview.parent_head !== preview.target ||
      preview.child_head !== preview.source_head || preview.changes.length !== 1 ||
      preview.changes[0] !== 'M src/main.rs') return null;
  const c = proof.checks;
  return `Offline cargo build (before/after): exit ${c.before_build}/${c.after_build}. ` +
    `Usage matched (expected exit 1): ${c.before_usage}/${c.after_usage}. ` +
    `Offline cargo test: exit ${c.tests}.`;
}
