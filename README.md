# rusty_agent_os

A portable, headless Rust operating system for resident and external agents.
The kernel protects resources. Userspace understands agents.

**Planning stage.** The first product is **Rusty Agent OS Workbench**, a
headless Rust service for Linux with a CLI, MCP and a browser console.
The native kernel is a parallel track, not a prerequisite for Workbench.
The platform contracts and host harness are testable; neither is a runnable OS release.

## Foundation checks

From the repository root on Linux with Python 3.11+:

```sh
python3 -B -m unittest discover -s fixtures/workbench -v
python3 -B -m unittest discover -s tests -v
```

See the [Workbench admission contract](docs/workbench/contracts.md) and
[K0 boot contract and harness instructions](docs/k0.md). Fixture results do not
prove live Linux enforcement or a guest boot.

For a real [freestanding serial boot](docs/k0.md#boot-the-freestanding-kernel-2046),
use disposable x86-64 Linux with Rust (`x86_64-unknown-none`), GNU binutils,
xorriso, QEMU and SeaBIOS. `python3 -B tests/boot.py "$(mktemp -d)/boots"`
builds and checks both images. The userspace Worker gate must still fail.

| Start here | Question |
| --- | --- |
| [Vision and principles](docs/vision.md) | What should an owner be able to do? |
| [System architecture](docs/architecture.md) | Where does a request run, and who can stop it? |
| [Decision register](docs/decisions/README.md) | What did we agree on, and why? |
| [Ecosystem and reuse](docs/ecosystem.md) | What can we adapt instead of rebuilding? |
| [Engineering roadmap](docs/roadmap.md) | What ships in each release, and how do we test it? |