const el = id => document.getElementById(id);
const fields = ["workspace", "target", "run", "candidate"];
const states = {
  pending: ["Pending · Review the changes and VM output before deciding.", "wait"],
  accepted: ["Accepted · Candidate promoted to the managed workspace.", "ok"],
  rejected: ["Rejected · Workspace unchanged.", "risk"],
  stale: ["Stale · The review is no longer valid. No decision available.", "risk"],
  unknown: ["Unknown outcome · Check owner records. Do not retry.", "risk"],
};
let token, current, timer;
let generation = 0;

async function post(path, body) {
  const response = await fetch(path, {
    method: "POST", mode: "same-origin", credentials: "omit", redirect: "error",
    headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
    signal: AbortSignal.timeout(15000), keepalive: path === "/lock",
  });
  if (!response.ok) throw new Error("Request failed");
  return response.json();
}

function status(message, tone = "") {
  el("status").textContent = message;
  el("status").className = tone;
}

function disarm() {
  clearTimeout(timer);
  current = null;
  el("accept").disabled = el("reject").disabled = el("actions").hidden = true;
}

function lock(message = "Locked. Enter the browser code to resume.", tone = "") {
  ++generation;
  disarm();
  if (token) post("/lock", {token}).catch(() => {});
  token = null;
  el("panel").hidden = el("lock").hidden = true;
  for (const id of [...fields, "diff", "diagnostics", "files", "checks"]) el(id).replaceChildren();
  el("code").value = "";
  el("login").hidden = el("unlock").disabled = false;
  status(message, tone);
}

// Reveal directional overrides and non-printing controls rather than interpreting them.
function visible(text) {
  return text.replace(/(?![\n\t])[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu,
    c => `\\u{${c.codePointAt(0).toString(16)}}`);
}

function show({review, ticket}) {
  if (ticket && ticket === current?.ticket) return;
  disarm();
  status(...states[review.state]);
  for (const key of fields) el(key).textContent = review[key];
  el("files").replaceChildren();
  for (const path of review.files) {
    const li = document.createElement("li");
    li.textContent = visible(path);
    el("files").append(li);
  }
  const diff = visible(review.diff);
  const lines = diff.split("\n");
  const block = document.createDocumentFragment();
  if (lines.length > 5000) {
    block.textContent = diff;
  } else {
    lines.forEach((line, index) => {
      const span = document.createElement("span");
      if (line.startsWith("+")) span.className = "plus";
      if (line.startsWith("-")) span.className = "minus";
      span.textContent = line + (index + 1 < lines.length ? "\n" : "");
      block.append(span);
    });
  }
  el("diff").replaceChildren(block);
  el("diagnostics").textContent = visible(review.diagnostics) || "No output captured.";
  el("checks").textContent = review.observed ? "Build and test success observed · Not attested"
    : "Acceptance blocked · Build or tests failed or evidence is incomplete.";
  el("checks").className = review.observed ? "ok" : "risk";
  if (ticket && review.state === "pending") {
    current = {ticket, review};
    el("actions").hidden = el("reject").disabled = false;
    el("accept").disabled = !review.observed;
  }
  el("panel").hidden = false;
}

async function poll(epoch) {
  try {
    const result = await post("/preview", {token});
    if (epoch !== generation) return;
    show(result);
    if (current) timer = setTimeout(() => poll(epoch), 3000);
  } catch {
    if (epoch === generation) lock("Review unavailable or changed. Console locked.", "risk");
  }
}

async function decide(action) {
  if (!current || el(action).disabled) return;
  const {ticket, review} = current;
  const {workspace, run, target, candidate} = review;
  const question = action === "accept" ? "Accept and promote to this managed workspace?"
    : "Reject this candidate and leave the workspace unchanged?";
  if (!window.confirm(`${question}\n\nRun: ${run}\nWorkspace: ${workspace}\nTarget: ${target}\nCandidate: ${candidate}`)) return;
  const epoch = ++generation;
  disarm();
  status("Submitting owner decision…", "wait");
  try {
    const result = await post("/decide", {token, ticket, action, workspace, run, target, candidate});
    if (epoch === generation) show(result);
  } catch {
    if (epoch === generation) lock("Decision not confirmed. Check owner records. Do not retry.", "risk");
  }
}

el("login").addEventListener("submit", async event => {
  event.preventDefault();
  if (el("unlock").disabled) return;
  const epoch = ++generation;
  const code = el("code").value;
  el("code").value = "";
  el("unlock").disabled = true;
  try {
    const auth = await post("/unlock", {code});
    if (epoch !== generation) return;
    token = auth.token;
    el("login").hidden = true;
    el("lock").hidden = false;
    status("Loading review…");
    poll(epoch);
  } catch {
    if (epoch === generation) lock("Could not unlock. Check the browser code and connection.", "risk");
  }
});
el("accept").onclick = () => decide("accept");
el("reject").onclick = () => decide("reject");
el("lock").onclick = () => lock();
window.addEventListener("pagehide", () => lock());
