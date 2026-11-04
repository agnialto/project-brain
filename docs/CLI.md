# Command reference

Generated from the parser by `python scripts/gen_cli_docs.py`. Do not edit by hand.

Exit codes: `0` success, `1` user error (including a mistyped command), `2` refused by a hard rule.
Read commands accept `--json` where it makes sense. Only the human, at a terminal or in `brain view`, can create or forget a project or approve notes; no MCP tool can.

| Command | What it does |
| --- | --- |
| `brain init` | start tracking the current folder |
| `brain plan` | (re)write the onboarding reading plan |
| `brain stage` | stage agent-proposed notes during onboarding |
| `brain interview` | the onboarding questions |
| `brain review` | approve, edit or reject the draft or pending notes |
| `brain refresh` | rescan changes since the baseline |
| `brain maintain` | run background maintenance now: embed, cluster, merge, decay, archive |
| `brain doctor` | report stale notes, contradictions, orphans and token-cap violations |
| `brain brief` | print the L0 briefing and its token count |
| `brain search` | run the same search an agent would run, with the same caps |
| `brain export` | write a portable copy of this project |
| `brain promote` | copy one node into your personal lessons space |
| `brain list` | all registered projects |
| `brain status` | state and counts of this folder's project |
| `brain pause` | stop recording |
| `brain resume` | restart recording |
| `brain mode` | choose whether agent notes wait for approval |
| `brain ignore` | never track or suggest this folder |
| `brain rebuild` | rebuild graph and vectors from the markdown mirror |
| `brain forget` | delete a project's store and marker |
| `brain view` | start the local graph viewer |
| `brain use` | set the project for editors with no folder (Claude app) |
| `brain mcp` | run the MCP server on stdio |
| `brain hook` | internal entry point for editor hooks |
| `brain integrate` | write per-project editor config and instructions |
| `brain add-folder` | add another folder to this project |
| `brain backup` | back up all projects to a zip in ~/.brain/backups |
| `brain backups` | list backups |
| `brain restore` | restore projects from a backup (a file, a name, or 'latest') |
| `brain connect` | connect every editor found on this computer, in one step |

## brain init

start tracking the current folder

- `--name NAME`
- `--yes`
- `--link`: link to the matching existing project
- `--new`: create a new project even if one matches
- `--cap CAP`: token cap for the reading plan (default 60000)
- `--adopt NOTES`: also pull inferred notes from this .md/.txt file (repeatable)

## brain plan

(re)write the onboarding reading plan

- `--cap CAP` (default 60000)
- `--yes`: trim to the cap without asking

## brain stage

stage agent-proposed notes during onboarding

- `--file FILE`: JSON list of notes, or - for stdin

## brain interview

the onboarding questions

- `--json`: print the questions
- `--answers FILE`: JSON object of answers

## brain review

approve, edit or reject the draft or pending notes

- `--list`
- `--json`
- `--approve-all`
- `--approve ID`: approve one item (repeatable)
- `--reject ID`: reject one item (repeatable)
- `--commit`: commit when everything is decided
- `--yes`

## brain refresh

rescan changes since the baseline

## brain maintain

run background maintenance now: embed, cluster, merge, decay, archive

- `--json`

## brain doctor

report stale notes, contradictions, orphans and token-cap violations

- `--json`

## brain brief

print the L0 briefing and its token count

- `--json`

## brain search

run the same search an agent would run, with the same caps

- `<query>`
- `--kind KIND`: only this node type, e.g. Failure
- `-k K`: how many results (1 to 10) (default 5)
- `--history`: include superseded notes
- `--json`

## brain export

write a portable copy of this project

- `--format FORMAT` (one of md, json; default md)
- `--out OUT`: file (json) or folder (md); default: ./<name>-export[.json]
- `--force`: replace an existing file, or a previous Brain export folder

## brain promote

copy one node into your personal lessons space

- `<node_id>` (optional)
- `--list`: list personal lessons
- `--pull LESSON_ID`: queue a personal lesson in this project for review
- `--json`

## brain list

all registered projects

- `--json`

## brain status

state and counts of this folder's project

- `--json`

## brain pause

stop recording

## brain resume

restart recording

## brain mode

choose whether agent notes wait for approval

- `<mode>` (one of confirm, auto)

## brain ignore

never track or suggest this folder

## brain rebuild

rebuild graph and vectors from the markdown mirror

- `--vector-store VECTOR_STORE`: also switch this project's vector backend (one of lance, sqlite-vec)

## brain forget

delete a project's store and marker

- `<project>`
- `--yes`

## brain view

start the local graph viewer

- `--port PORT`: port on 127.0.0.1 (default: any free port)
- `--open`: open the address in your default browser

## brain use

set the project for editors with no folder (Claude app)

- `<name>`

## brain mcp

run the MCP server on stdio

- `--project PROJECT`: serve this project instead of resolving it from the working directory
- `--active`: serve the project set by 'brain use' (folderless editors)
- `--source SOURCE`: which editor is writing, recorded on new notes (one of claude-code, cursor, antigravity, claude-app; default claude-code)

## brain hook

internal entry point for editor hooks

- `<event>` (one of session-start, pre-edit, pre-compact, session-end)
- `<path>` (optional)
- `--format FORMAT`: how to hand text back to the editor (one of claude, cursor; default claude)
- `--source SOURCE` (one of claude-code, cursor, antigravity, claude-app; default claude-code)

## brain integrate

write per-project editor config and instructions

- `<editor>` (one of claude-code, cursor, antigravity, claude-app)
- `--yes`: apply without asking
- `--with-hooks`: cursor: also add the sessionStart hook
- `--global`: claude-app: write the app's global config
- `--config-path CONFIG_PATH`: claude-app: use this config file instead of the default location

## brain add-folder

add another folder to this project

- `<folder>`
- `--no-scan`: link the folder without scanning it for notes

## brain backup

back up all projects to a zip in ~/.brain/backups

- `--if-due`: only if the last backup is a week old or more

## brain backups

list backups

## brain restore

restore projects from a backup (a file, a name, or 'latest')

- `<backup>`
- `--project PROJECT`: restore only this project id (repeatable)
- `--replace`: overwrite projects that already exist (they are backed up first)

## brain connect

connect every editor found on this computer, in one step

- `--editor EDITOR`: connect only this editor (repeatable) instead of detecting (one of claude-code, cursor, antigravity, claude-app)
- `--yes`: apply without asking
