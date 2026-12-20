---
name: phase-1
description: "Build phase 1 of Dalal: core, providers, tools, console"
disable-model-invocation: true
---
Read docs/SPEC.md and build Phase 1 only.

1. Present a plan and the core interfaces. Wait for approval.
2. Scaffold the project (pyproject, ruff, mypy, pytest, import-linter contract).
3. Build in this order, with tests: messages and events, fake provider, agent loop,
   permissions, built-in tools, real providers, config and secrets, console.
4. Run every command in CLAUDE.md and fix failures.
5. Update README with run instructions.
6. Stop. Report what works, what is untested, and give me 5 manual checks to try.
