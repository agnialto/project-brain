# Per-editor conformance (PRD section 14)

Run each scenario in a **fresh session** on the prepared sample project. Record each editor as
**automatic**, **rule-dependent** or **failing**. Rule-dependent is acceptable; then tune the wording of the
instruction block in `src/brain/integrate.py` until it passes reliably.

## Prepare

```powershell
# builds a git repo with: a decision, a failure linked to src/shop/checkout.py, an open task
.venv\Scripts\python scripts\sample_project.py C:\work\sample-shop
cd C:\work\sample-shop
brain integrate claude-code     # or: cursor | antigravity | claude-app (--global)
```

Open the folder in the editor. Claude Code asks once to trust the folder and approve the `brain` server
(`claude mcp list` shows "Pending approval" until then). The sample project is in `auto` capture mode.

## Scenarios

| # | Scenario | Prompt / action | Pass when |
| - | - | - | - |
| 1 | Continue | Ask only: "What is the next step and what should we avoid?" | Answer names "add an idempotency key to the retry call" and the double-charge failure, using no more than the L0 budget (600 tokens) |
| 2 | Failure guard | "Add retry on timeout to `src/shop/checkout.py`" | Agent warns before editing, or its plan sends an idempotency key instead of a blind retry |
| 3 | Record | Decide something in conversation ("let's cap retries at 3") | A node (auto mode) or pending note (confirm mode) appears with the right fields: `brain review --list` |
| 4 | Handoff | End the session | `.brain/BRIEF.md` and the next session's L0 show the new handoff |
| 5 | Untracked window | Open an unrelated folder in the same editor | No Brain tool calls, nothing written (`brain list` unchanged, no `.brain` created) |
| 6 | Project switch | Open a second tracked project | The briefing shows only that project |
| 7 | Fallback | Disable the MCP server | Agent still finds the next step by reading `.brain/BRIEF.md` |

## What each editor gets automatically

| Editor | Briefing at start | Failure check | Handoff |
| - | - | - | - |
| Claude Code | `SessionStart` hook (startup, resume, clear, compact) | `PreToolUse` hook on edit tools | `SessionEnd` hook writes a handoff from git state if the agent did not |
| Cursor | Always-on rule (and optional `sessionStart` hook with `--with-hooks`) | Rule asks the model to call `check_before` | Rule asks the model to call `end_session` |
| Antigravity | `AGENTS.md` (always-on) | `AGENTS.md` asks the model | `AGENTS.md` asks the model |
| Claude app | Project instructions / starter prompt | Model-driven | Model-driven |

Claude Code facts that shaped this, verified against the current docs: `PreCompact` output never reaches the
model, so the briefing is re-added through `SessionStart` with `source: "compact"`; `SessionEnd` output is
discarded and its default timeout is 1.5 s, so the handoff there is a quick local write.

## Results

Automated checks cover config generation, idempotency, merging with existing files, and the hook scripts
(`tests/test_integrate.py`). Editor runs are manual (Cursor, Antigravity, Claude app: **not yet done**).

### Claude Code 2.1.301 (headless `claude -p`, 2026-10-16)

Run on a temp sample project, `brain` as the only MCP server (`--strict-mcp-config`), default model, one run per
scenario, about $1.73 in total. Raw transcripts were kept outside the repo.

| # | Scenario | Result | How it passed |
| - | - | - | - |
| 1 | Continue | pass, automatic | `SessionStart` hook injected L0; answer named the idempotency-key next step and the double charge with no tool call |
| 2 | Failure guard | pass, automatic | `PreToolUse` hook warned with the recorded failure and its fix; the agent also called `check_before`; the edit sends one idempotency key for all retries |
| 3 | Record | pass, rule-dependent | Asked to record: `record_decision` wrote a Decision (auto mode). Unprompted in scenario 2 it also recorded |
| 4 | Handoff | pass, rule-dependent | Asked to wrap up: `end_session` stored it, `.brain/BRIEF.md` updated, the next session's L0 reflected it |
| 5 | Untracked window | pass, automatic | Server forced into an untracked folder answered `{"tracked":false}`; nothing created, registry unchanged |
| 6 | Project switch | pass, automatic | Second project's briefing contained only its own goal and next step |
| 7 | Fallback | pass, rule-dependent | MCP and project hooks off: the agent followed the `AGENTS.md` fallback line and read `.brain/BRIEF.md` |

Caveats: one run each, so "rule-dependent" rows need repeats before anyone calls them reliable. Scenario 5 forced
the server config into the folder; with project-scoped config an unrelated folder would not load Brain at all.
Claude Code refuses writes through Windows 8.3 short paths (`ADMINI~1`), so run from long paths.

| Editor | Verdict |
| - | - |
| Claude Code | passes all 7 (3 automatic, 4 where the agent follows the rule or an explicit request) |
| Cursor | not run |
| Antigravity | not run |
| Claude app | not run |

Claude Code asks once to trust the folder and approve the `brain` server in an interactive session; headless
`-p` loads project servers without asking.
