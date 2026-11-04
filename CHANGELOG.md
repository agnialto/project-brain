# Changelog

## Unreleased

- **Windows desktop app.** `ProjectBrain.exe` (tray, window, add-project wizard, editor connection, health,
  settings) and a bundled `brain.exe` that editors launch over stdio. Installer (per-user) and portable zip,
  built by `scripts/build_app.py` and checked by `scripts/verify_app.py`. See `docs/APP.md`.
- **Add folder** to an existing project (`brain add-folder`, Projects tab) and **weekly local backups** with restore
  (`brain backup`, `brain backups`, `brain restore`, Settings tab).
- Core freeze-ready: `brain_command()` finds `brain.exe` when frozen, `brain.projects` shares create/link logic
  between the CLI and the app, LanceDB became the optional `lance` extra.

## 0.1.0

First complete build against the PRD, in eight phases.

- **P1 core.** Package and CLI, registry, project marker, per-project store (graph, vectors, markdown mirror),
  `brain rebuild`, token counter, secret redaction. The nine hard rules R1 to R9 have tests.
- **P2 MCP server.** Eleven tools over stdio with hard token caps, the response envelope, the onboarding and pause
  gates, and a no-op in untracked folders. All tool schemas together are about 1,100 tokens.
- **P3 init and onboarding.** Free scan, reading plan with a token cap, staging area, interview, review, commit with
  a baseline, `brain refresh`, `--adopt`.
- **P4 editor integrations.** `brain integrate` for Claude Code, Cursor, Antigravity and the Claude app; Claude Code
  hooks; `BRIEF.md`; conformance checklist (Claude Code passes all seven scenarios).
- **P5 worker.** Embeddings (local Ollama or a built-in embedder), incremental Leiden clustering, deduplication,
  decay, archive, stale and contradiction checks, `brain doctor`, `brain maintain`.
- **P6 viewer.** `brain view`: a local, token-protected graph viewer with Graph, Brief, Review and Doctor tabs.
- **P7 hardening.** `brain search`, `brain export`, `brain promote`; activity log; storage factory; trusted
  executable lookup; retrying atomic writes; crash-safety, memory and latency tests; packaging; CI; documentation.
  sqlite-vec is the default vector backend for new projects (LanceDB projects keep working), maintenance runs in its
  own process, and `brain integrate` passes a custom `BRAIN_HOME` to the server.

Known limits are listed in the README under "Status and known limits".
