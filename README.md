# agent-panel

A small always-there panel for **Windows** that shows your projects and, for each one, how urgent it
is, whether a [Claude Code](https://docs.claude.com/en/docs/claude-code/overview) agent is working on
it, and whether it needs you. One click takes you to that agent's window, a chat link or the folder.

Works with Claude Code in a terminal, in the Claude desktop app (Code tab) and in VS Code.

> Unofficial community tool. Not affiliated with or endorsed by Anthropic.

![normal mode](docs/panel.png) ![mini mode](docs/mini.png)

- **amber, blinking**: an agent is waiting for your input or approval
- **cyan**: an agent finished; check the result
- **green dot**: working
- **left bar**: urgency from the deadline (red ≤ 1 day, or ≤ 3 days if importance is high; yellow ≤ 7 days;
  dark green when you've marked it done)

A badge clears as soon as you open that agent and only comes back with a new event.

## Using it

- **Order**: cards are sorted by urgency until you drag one (grab it by its name). From then on your
  order is kept; **⚙ → order** switches back to sorting by urgency.
- **Urgency by hand**: right-click a card → **Urgency** → auto / high / medium / low / **done**. Use it
  when the deadline no longer tells the truth (everything handed in, or a date that's only nominal).
  "done" drops the "overdue" text and sorts the card last.
- **⚙ settings**: order, mini mode, notifications, status folder. Changes apply right away.
- **Mini mode** (▭ mini): a small always-on-top list. In settings you can set
  - **background** opacity (default 50 %; the text stays solid),
  - **let clicks go through**: the rows ignore the mouse, so the window underneath gets the click. Only
    the `≡ agents` strip on top takes the mouse: drag it to move the list, **⤢** opens the big panel.
    With this on, badges and rows in mini mode can't be clicked; untick it to get them back,
  - **projects**: how many rows to show, from the top of the order. Hidden projects that need you are
    counted under the last row (`+3 more · 1 needs you`).

## Requirements

- Windows 10/11
- Python 3.12 (`uv` or the python.org installer)
- Claude Code (any of CLI, desktop app, VS Code extension)
- Windows Terminal is optional (used to resume closed sessions, one window per project)

## Setup

```powershell
git clone https://github.com/EmirC356/agent-panel
cd agent-panel
powershell -ExecutionPolicy Bypass -File .\setup.ps1            # add -Startup to launch with Windows
```

`setup.ps1` creates `.venv`, installs PySide6/psutil/pywin32, adds the hooks to
`%USERPROFILE%\.claude\settings.json` (it writes a backup first and keeps your other hooks) and makes
Start-menu and folder shortcuts. Restart running Claude Code sessions afterwards so they pick up the hooks.

Start it from the Start menu, the `agent-panel.lnk` shortcut, or `python -m agent_panel`. It detaches
from the terminal it was started in, so closing that terminal doesn't close the panel
(`--attached` keeps it in the console for debugging; crashes go to `%USERPROFILE%\.agent-panel\panel.log`).

Uninstall the hooks: `.venv\Scripts\python.exe scripts\install_hooks.py --uninstall`.

## Adding projects

An agent belongs to a project when its working folder is inside one of the project's folders.

- **[+ add project]** → pick any folder of the project (code repo, course folder, a worktree...). The
  rest is filled in: name, the git root, folders with the same name you've used Claude Code in,
  claude.ai links found in `CLAUDE.md` / `README.md`, and a matching status report (see below). If the
  folder obviously belongs to an existing project, it's added there instead.
- **[edit] → discover** lists every folder you've run Claude Code in (from `~/.claude/projects`) that no
  project covers yet. Tick and add.
- **(other folders)**: agents outside every project show up here. The **+** next to one adds its
  folder to a project or makes a new one.
- **ask Claude** (in the project form) runs a short read-only `claude -p --model haiku` in the folder
  to guess name, deadline and importance (~30 s, uses your Claude Code login). It never shows up on
  the panel itself.
- Right-click a card: edit, open folder, hide.

![edit dialog](docs/edit.png)

Chat links: one per line, optional label first (`literature review https://claude.ai/chat/...`).

## Optional: status reports

If you keep one markdown status file per project, point **[edit] → settings → status folder** at a
folder laid out as `<status folder>\<Area>\<project>.md`. Every report becomes a project you can tick,
its card shows Now / Next / Blocked, and its earliest open due date is used when the project has no
deadline set. The panel only reads these files. Expected format:

```markdown
---
area: Machine learning course
updated: 2026-11-28
---
| Item | Due | Status | Next action |
|------|-----|--------|-------------|
| Final report | 2026-12-05 23:59 | drafting | Open Overleaf and list missing sections |
| Exam | 2027-01-10 | not started | Find past exams |

Blocked / waiting on: TA reply about the dataset
```

Columns are found by header name (`Item`, `Due`, `Status`, `Next...`); extra columns are ignored. Rows
whose item or status says ✅ / done / submitted / finished count as closed.

## How it works

| piece | what it does |
|---|---|
| `hooks/report.py` | Claude Code hook. Writes `%USERPROFILE%\.agent-panel\state\sessions\<id>.json`. Never prints, always exits 0, stays fast. |
| `agent_panel/model.py` | urgency, project matching, status aggregation, liveness |
| `agent_panel/autofill.py` | fill a project in from a folder; discover folders from Claude Code history |
| `agent_panel/statusfile.py` | reads status reports (read-only) |
| `agent_panel/app.py` | polls the state folder every 1 s, removes sessions whose process died every 5 s, tray notifications |
| `config/projects.json` | your projects and settings (created on first run, git-ignored; see `projects.example.json`) |
| `%USERPROFILE%\.agent-panel\state\panel.json` | mode, window positions, expanded cards, badge acks, recently closed sessions |

Hook events → state: `SessionStart` idle · `UserPromptSubmit` / `PostToolUse` working · `Stop` done ·
`Notification` waiting · `SessionEnd` removes the session.

Where a session runs comes from `CLAUDE_CODE_ENTRYPOINT` (`term`, `app`, `vscode`). The first prompt is
kept as the session's title so several agents in one folder can be told apart.

Design notes:

- "Claude is waiting for your input" notifications (sent ~60 s after an agent stops) are ignored, so a
  cleared "done" badge doesn't come back as "waiting".
- Recently closed sessions (last 14 days) are listed on the card with **[Resume]**, which runs
  `wt -w agent-panel-<project> new-tab -d <cwd> cmd /k claude --resume <id>`: one Windows Terminal
  window per project.
- State lives in `%USERPROFILE%\.agent-panel`, not `%LOCALAPPDATA%`: the Claude desktop app is a Store
  (MSIX) app, and Windows redirects `AppData` writes made by its child processes into a private copy,
  so hooks in desktop-app sessions and a panel started from the Start menu would see different folders.
- The state folder is polled instead of watched: the files are tiny, and polling never misses an
  in-place replace.
- Removing a project that came from a status report remembers it, so a rescan doesn't bring it back.
- Hook commands use forward slashes because Claude Code on Windows runs them through Git Bash.

## Known limits

- **Desktop app sessions**: [Open] brings the Claude app forward but can't select the session inside
  it; the card shows the session's title so you know which one to click.
- **claude.ai chats** have no hooks or local state, so they can't show working/waiting. They're links.
- **Windows Terminal tabs** share a window: [Open] brings the window forward, not the tab.
- **Parallel tool calls**: if one waits for approval while another finishes, the project turns green early.
- **Terminal lookup** walks up the process tree to the first visible window. With Windows' "default
  terminal" handoff the tree is broken, so it falls back to the foreground window at session start.
  `hwnd_how` in a session's state file says which was used.
- Sessions running before the hooks were installed appear at their next event.
- It relies on Claude Code details that aren't a stable API (`CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_PID`, the
  folder naming in `~/.claude/projects`). A Claude Code update can break session labels or discover.

## Development

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest tests
$env:QT_QPA_PLATFORM="offscreen"; $env:QT_QPA_FONTDIR="C:/Windows/Fonts"; .venv\Scripts\python.exe tests\smoke_ui.py out
```

The smoke test builds the panel from fake data, operates the dialogs and saves screenshots to `out\`.

Manual checks on a real machine:

1. `claude` in a project folder, send a prompt → the card shows working within 2 s.
2. Ask for something that needs approval → amber; approve → green.
3. Let it finish → cyan plus a notification.
4. [Open] (or click the badge) → that window comes forward and the badge clears.
5. Close the terminal → the session is gone within 10 s and listed as closed, with [Resume].
6. Toggle mini mode, drag it by the `≡ agents` strip, restart the panel → mode and position are kept.
   With click-through on, a click on a mini row lands in the window underneath; with it off, double-click
   a row → the big panel opens on that project.
7. Drag a card below another → the order sticks after a restart. Right-click → Urgency → done → "✓ done".

## License

[MIT](LICENSE)
