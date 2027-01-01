# Rusty Agent OS

## Before implementation

Start from the owner's stated use case. The initial repository contains only a title. A machine image, a service on an existing Linux host, and a fleet controller are alternatives, not requirements. Clarify the deployment target and whether agents share a trust boundary before choosing a runtime or adding dependencies. Treat prior t3os research as candidate requirements only.

For the first feature, write down the user action, expected result, failure case and a repeatable acceptance check. Record approved architectural decisions with their rationale and rejected alternatives in `docs/decisions/`. Keep private planning links and credentials out of the repository.

## Working agreement

- Start at the repository root. Check `git status -sb` and `git worktree list` before editing. Preserve unrelated changes.
- Use one short-lived branch per change from updated `main`. For parallel work, use a separate worktree per branch, e.g. `git worktree add -b feat/<topic> ../rusty_agent_os-<topic> origin/main` (replace both placeholders).
- When available, look up `rusty_agent_os` in MillBoard for task scope and Remind-Me for prior decisions. Distinguish proposals from approvals. Include the relevant card in the PR.
- Keep changes focused. Follow existing formatting and naming. Add a failing behavioral test before implementing a feature or fixing a defect.
- Run experiments that change host settings in a disposable environment, not on the development host.

## Verification

For documentation, run `git diff --check origin/main` and inspect `git status --short` for untracked files. Stage new files explicitly before checking the final diff. For Linux Workbench 0.8, provision the offline Rust, Python, Node and QEMU inputs in [the qualification guide](docs/workbench/qualification.md) and run `bash tests/qualification/run.sh "$PRIVATE_PARENT/q08"` from a clean checkout. Host-only results are not guest qualification.

Before requesting review, summarize the behavior change, commands run and results, and any untested assumptions. Do not push directly to `main`.
