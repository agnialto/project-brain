# Try Project Brain on one small project

This is an early, open-source release from Agnialto (Apache-2.0). We are looking for three Claude Code users to test installation and whether a remembered decision is useful in a fresh session. There is no payment, testimonial requirement or need to share a private repository.

[Watch/download the 43-second demo](https://raw.githubusercontent.com/agnialto/project-brain/main/docs/media/project-brain-short.mp4). It uses fictional data and an edited replay of a real Claude Code session. The agent already planned the correct date format: the recording shows retrieval and review, not proof that Brain prevents bugs. AI tools assisted development, the recorded session and these docs.

## 1. Install from source

Follow [Install in the README](../README.md#install). The package-registry command is not the current installation path. Keep the cloned repository and its virtual environment in place.

The commands below use `brain` as shorthand. Replace it with the full path to the installed executable when it is not on your PATH:

- PowerShell: `C:\path\to\project-brain\.venv\Scripts\brain.exe` (quote the path and prefix `&` if it contains spaces).
- macOS/Linux: `/path/to/project-brain/.venv/bin/brain`.

## 2. Start with a disposable folder

Create a new empty folder called `brain-first-try` outside the Brain checkout and open a terminal there. Avoid a folder already tracked by Brain. Use fictional data for the first run.

```text
brain init
brain interview
brain review
```

Accept project creation only after checking the displayed folder. In the interview, use a simple goal such as "Test whether a fresh coding session remembers a CSV import decision." Add one constraint or previous mistake you would like the next session to know.

Review the proposed notes. Approve only the ones you want, then commit the draft using `brain review --commit` (it may ask for confirmation). Before approval, the project remains in onboarding and agents cannot write memory.

```text
brain status
brain brief
brain view
```

Expected: status reports `active`, the briefing includes your goal or constraint, and `view` opens a local graph/review page. Keep its tokenized address private.

## 3. Connect Claude Code and start fresh

Inside that disposable project:

```text
brain integrate claude-code
```

Read the proposed configuration changes before approving them. This writes project-local MCP configuration, hooks and instructions. Start or restart Claude Code in this folder and approve the Brain MCP server when prompted. Claude Code has its own account/access requirements; Brain does not supply a subscription.

Ask: "Read the project briefing. What goal and constraints should guide this session?" Compare the answer with `brain brief`. Ask it to check a proposed edit against recorded failures before editing. If you have not recorded a failure, no warning is expected. Agent-proposed notes should wait for your review in the default confirm mode.

This checks retrieval and review. It does not establish that the tool prevents mistakes or replaces tests. You can stop here, or try it on one small project you control after reviewing what will be scanned.

## 4. Tell us where it breaks down

[Open a tester-feedback issue](https://github.com/agnialto/project-brain/issues/new?template=tester-feedback.yml) or reply in the community thread where you found this guide. Help is available through public issue replies; no screen-sharing or credentials needed.

Please share:

- Operating system, Python version and editor version.
- The step reached: install / activate project / briefing / editor connection / fresh session.
- What you expected and what actually happened.
- Whether the recalled context was useful enough to use again, and why.

Share only a short sanitized error. Remove API keys, tokens, private source, personal paths and tokenized viewer URLs. Screenshots and logs are optional. "I stopped because this was confusing" is useful feedback too.

## If something goes wrong

- `brain` not found: use the full executable path above; activation is optional.
- Installation fails: include the Python version and the first relevant sanitized dependency error.
- Status is `onboarding`: finish reviewing the draft and commit it.
- MCP server pending: approve it in Claude Code, then restart the session if needed.
- No project found: run from the folder created in step 2.
- No recorded-failure warning: check whether a failure was actually recorded and linked to the proposed file. An empty result is expected otherwise.
- Private data concern: stop before approving notes and report the behavior without sharing the data.

Memory is local and Markdown-backed. Close the viewer with Ctrl+C. `brain pause` stops recording for the current project. Do not delete the installation environment while an editor still points to it.
