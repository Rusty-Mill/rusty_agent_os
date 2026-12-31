# Vision and principles

[Documentation index](../README.md) · [Decisions](decisions/README.md)

Give an owner a small computer that agents can operate within explicit limits. The owner should be able to disconnect, return, see what changed and recover the workspace without trusting an agent's account of its own work.

## First usable product

An owner uses Workbench on a dedicated Linux VM to give an existing coding agent a managed copy of this project. The owner watches the work in a browser, compares the result with its baseline, then accepts it inside the workspace or restores the baseline. Neither choice edits the source checkout or updates the running service. The service also supports existing Linux hosts. This is the first delivery of the agent environment, not a change to the native OS target.

## A day in the system

**Illustrative target, not a shipping feature.** An owner boots a headless worker and authorizes a build. A resident agent and a remote reviewer can inspect the same input snapshot. Only the builder can write to its branch. If it needs another OS instance to compile the code, the owner can see exactly what would leave the local workspace. A refusal leaves the data local. An approved transfer does not grant access to future revisions.

After a failed build, the owner can compare revisions, restore the workspace and inspect the original evidence. Restoration does not erase history or undo a remote action. None of these controls should require a model to be online.

## Principles

1. **Agents are users, not the kernel.** Keep the kernel small. Put identity, policy, tool selection and intelligence in replaceable Rust services.
2. **Identity travels; authority does not.** Two executions of one agent may have different rights. An owner can revoke one without deleting the agent.
3. **Local operation comes first.** The OS can boot alone. A remote resource remains subject to its provider's policy, even inside a federation.
4. **Trust outcomes, not claims.** Preserve inputs, observations, verification and dissent. Delivery, completion and verification are distinct events.
5. **Make change recoverable.** Separate immutable images, replaceable modules and persistent data. Make the effect of a restore visible before applying it.

## Scope

The target is an independently bootable Rust OS, not a Linux distribution, an agent framework or a mandatory fleet controller. Start on virtual x86-64 hardware; physical machines are a future target. The owner need not install a desktop, model, registry or external orchestration suite to run a worker.

The [architecture](architecture.md) describes the target. The [roadmap](roadmap.md) proposes a much narrower first test. Earlier t3os research is input, not an approved feature checklist.
