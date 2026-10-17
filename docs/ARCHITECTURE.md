# Architecture

Every editor talks to one local server that opens exactly one project store. The server caps what it returns, and a
background worker keeps the store tidy. The CLI is the only way to create or delete a project.

```
editors ──stdio──> brain mcp ──> budget gate ──> project store ── markdown mirror (source of truth)
hooks   ──> brain hook                             ├── graph (SQLite behind GraphStore)
                                                   └── vectors (LanceDB behind VectorStore)
human ──> brain CLI / brain view ──> review, approve, forget
worker (brain maintain, idle timer) ──> embed, cluster, merge, decay, archive, doctor
```

## Modules

| Area | Modules |
| --- | --- |
| Model and storage | `models`, `mirror`, `graph`, `vectors`, `stores` (the factory), `project`, `registry`, `marker`, `paths` |
| Safety | `redact`, `envelope` (token gate), `tokens`, `fsutil` (atomic writes), `activity` |
| Server | `server` (router, idle timer), `tools` (the eleven tools), `brief` (L0), `search` (ranking) |
| Onboarding | `scan`, `draft`, `staging`, `interview`, `adopt`, `onboarding`, `baseline`, `refresh` |
| Human decisions | `review` (one place used by the CLI and the viewer), `pending`, `lessons`, `exports` |
| Worker | `worker`, `cluster`, `checks`, `ollama` |
| Interfaces | `cli`, `hooks`, `integrate`, `viewer` and `viewer_static/` |

## The hard rules and where they are enforced

| Rule | Enforced by | Tested in |
| --- | --- | --- |
| R1 opt-in only | every entry point looks for the marker first and does nothing without it | `test_rules`, `test_mcp`, `test_integrate`, `test_p7` |
| R2 only the human creates a project | no tool or endpoint exists for it | `test_mcp`, `test_viewer` |
| R3 hard isolation | one store per `Project`; no cross-project query; personal lessons never read by a tool | `test_rules`, `test_mcp`, `test_viewer`, `test_p7` |
| R4 token budget | `envelope.fit` on every answer | `test_mcp` (100, 1,000 and 10,000 nodes) |
| R5 local-first | `ollama.py` is loopback-only; the viewer binds 127.0.0.1; nothing else opens a socket | `test_rules`, `test_worker`, `test_viewer` |
| R6 never guess | statuses; inferred nodes never reach L0; a human approval is what confirms | `test_rules`, `test_mcp`, `test_onboarding` |
| R7 typed notes only | `Node.validate` allows only typed fields, short text and pointers | `test_rules` |
| R8 markdown is the source | `brain rebuild` restores identical counts | `test_rules`, `test_p7` (kill the process mid-write) |
| R9 onboarding gate | write tools are rejected until the draft is approved | `test_rules`, `test_mcp`, `test_onboarding` |

## Decisions worth knowing

- SQLite is the graph store because LadybugDB had no wheel for the development Python; the interface is unchanged.
- New projects keep vectors in SQLite (sqlite-vec) rather than LanceDB: the MCP server then idles at about 90 MB instead
  of about 150 MB. Both sit behind `VectorStore`, share one contract test, and a project switches with
  `brain rebuild --vector-store`.
- Maintenance runs in its own process (`brain maintain`), started by the server's idle timer, so numpy, igraph and the
  clustering code never occupy the server's memory.
- Stores are emptied in place on rebuild rather than deleted: Windows cannot delete a file another process (the
  editor's server) holds open.
- Approval is what turns a guess into a fact: an `inferred` note becomes `confirmed` only when a human approves it.
- Claude Code's `PreCompact` hook cannot add context, so the briefing is re-added on `SessionStart` with source `compact`.
- Clustering is incremental: a content fingerprint per node decides which clusters to recompute.
- Merging never deletes: the duplicate gets `valid_until`, and a rebuild reproduces the same state.
