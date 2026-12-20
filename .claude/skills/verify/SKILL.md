---
name: verify
description: "Check the Dalal code against the spec and report gaps"
disable-model-invocation: true
---
Run every command in CLAUDE.md. Then compare the code with docs/SPEC.md for the phases
built so far. Check core isolation, permission modes, cancel handling, path escapes,
secret leakage and Windows compatibility. Report findings by severity with file and line.
Do not edit any file.
