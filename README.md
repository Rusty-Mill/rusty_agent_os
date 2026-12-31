# rusty_agent_os

A portable, headless Rust operating system for resident and external agents.
The kernel protects resources. Userspace understands agents.

**Planning stage.** The first product is **Rusty Agent OS Workbench**, a
headless Rust service for Linux with a CLI, MCP and a browser console.
The native kernel is a parallel track, not a prerequisite for Workbench.
No runnable release or build command exists yet.

| Start here | Question |
| --- | --- |
| [Vision and principles](docs/vision.md) | What should an owner be able to do? |
| [System architecture](docs/architecture.md) | Where does a request run, and who can stop it? |
| [Decision register](docs/decisions/README.md) | What did we agree on, and why? |
| [Ecosystem and reuse](docs/ecosystem.md) | What can we adapt instead of rebuilding? |
| [Engineering roadmap](docs/roadmap.md) | What ships in each release, and how do we test it? |