"""Generate docs/CLI.md from the real argparse parser, so the reference cannot drift from the code.

    python scripts/gen_cli_docs.py           # rewrite docs/CLI.md
    python scripts/gen_cli_docs.py --check   # exit 1 if it is out of date (used by the tests and CI)
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
TARGET = ROOT / "docs" / "CLI.md"


def _describe(action: argparse.Action) -> str:
    flags = ", ".join(action.option_strings) if action.option_strings else f"<{action.dest}>"
    if action.option_strings and action.nargs != 0:
        flags += f" {action.metavar or action.dest.upper()}"
    notes = []
    if action.choices and not isinstance(action, argparse._SubParsersAction):
        notes.append("one of " + ", ".join(str(c) for c in action.choices))
    if action.default not in (None, False, argparse.SUPPRESS) and action.option_strings:
        notes.append(f"default {action.default}")
    if action.nargs == "?" and not action.option_strings:
        notes.append("optional")
    text = action.help or ""
    return f"- `{flags}`" + (f": {text}" if text else "") + (f" ({'; '.join(notes)})" if notes else "")


def render() -> str:
    sys.path.insert(0, str(ROOT / "src"))
    from brain.cli import build_parser

    parser = build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    helps = {c.dest: c.help for c in sub._choices_actions}
    out = [
        "# Command reference", "",
        "Generated from the parser by `python scripts/gen_cli_docs.py`. Do not edit by hand.", "",
        "Exit codes: `0` success, `1` user error (including a mistyped command), `2` refused by a hard rule.",
        "Read commands accept `--json` where it makes sense. Only the human, at a terminal or in `brain view`, can "
        "create or forget a project or approve notes; no MCP tool can.", "",
        "| Command | What it does |", "| --- | --- |",
    ]
    out += [f"| `brain {name}` | {helps.get(name, '')} |" for name in sub.choices]
    for name, p in sub.choices.items():
        out += ["", f"## brain {name}", "", helps.get(name, "")]
        actions = [a for a in p._actions if not isinstance(a, argparse._HelpAction) and a.help != argparse.SUPPRESS]
        if actions:
            out += [""] + [_describe(a) for a in actions]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    text = render()
    if "--check" in sys.argv:
        current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if current != text:
            print("docs/CLI.md is out of date: run python scripts/gen_cli_docs.py", file=sys.stderr)
            sys.exit(1)
        print("docs/CLI.md is up to date")
    else:
        TARGET.parent.mkdir(exist_ok=True)
        TARGET.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {TARGET}")
