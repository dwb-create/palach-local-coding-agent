# PALACH — local coding agent

<img src="https://github.com/dwb-create/palach-local-coding-agent/raw/main/assets/palach-mascot.png" alt="PALACH mascot" width="140">

A terminal coding agent that runs entirely on your own computer. It talks to a
local [Ollama](https://ollama.com) model, reads and edits project files, runs
commands, and keeps notes about the project in a memory file. No cloud APIs,
no telemetry, no API keys.

The interface is Russian by default in the main repository; this copy ships
with English as the default language. Both languages are fully supported and
can be switched at any time (menu item 7 or the `/lang` chat command).

## Fixed in 2.0.1

- Context compression no longer summarizes its own summary. When a pass stops freeing real
  space, the remaining steps of that turn skip it — a small context window used to spend a
  model call on compression at every step.
- Console output drops characters the Windows text codec cannot represent instead of
  raising, so piping `palach.exe` into a file or another program survives any file content.
- The Russian "file moved" answer uses a plain `->` arrow, like every other line.

## New in 2.0.0

- Chats are saved per project and resume on the next start; `/clear` wipes them.
- Old turns are summarized automatically when the context fills up.
- New tools: `append_file`, `delete_file`, `move_file` — all undoable.
- New commands: `/diff`, `/retry`, `/resume`, `/prompt`, `/tray`.
- Your own text can be added to the system prompt (`/prompt`).
- The window can be minimized to the system tray while the model stays loaded.
- A step counter shows how far the agent is into its per-task budget.
- Recent project folders are offered when you pick a project.

## What it looks like

```
> make a snake game in a game folder

. create_dir game
. write_file game/snake.py
+ import pygame
+ ...
File created: game/snake.py. Backup saved.

Snake lives in game/snake.py — run it with: python game/snake.py
```

Every write shows a diff and asks before applying (unless auto-approval is
on), keeps a backup, and can be reverted with `/undo`. The model itself runs
on your machine through Ollama — a 3B coder model is enough.

## Requirements

- Windows with Python 3.10 or newer
- [Ollama](https://ollama.com) installed and running
- At least one local model, for example `qwen2.5-coder:3b`
  (`ollama pull qwen2.5-coder:3b`)

Optional: Docker, for running commands inside a sandbox. Without Docker,
confirmed commands run directly on your computer.

## Windows executable

The Releases page ships `palach-windows.zip`: a self-contained `palach.exe`
that needs no Python install, plus this README. [Ollama](https://ollama.com)
is still required. Unpack the archive into its own folder and double-click
`palach.exe` — `settings.json`, `.agent-memory` and `.agent-backups` are
created next to the exe, so keep the folder writable. Because the build is
unsigned, Windows SmartScreen may warn on first run: press "More info", then
"Run anyway". Antivirus heuristics can also flag PyInstaller archives; an
on-demand scan of the folder clears this if it happens.

## Start

Double-click `start.bat`, or run:

```
python agent.py
```

The menu lets you pick a project folder (recent folders are offered first),
choose or download a model, adjust settings, undo the agent's last edit, switch
language, clear the screen and hide the window in the system tray (item 9).
After each menu action the screen is cleaned and you return to the menu.

## Chat

Type a task in plain language. The agent can list files, read files, search,
edit, create and append files, create folders, move or rename files, delete
files, and run commands. Every change is backed up locally before it is
applied, and the diff is shown in the terminal.

If you ask to create or change a file and the model answers with a code block
instead of calling a tool, the agent notices and asks the model to apply the
change with `write_file` or `edit_file`, so the file really lands on disk.

Commands inside the chat:

```
/help     list commands          /status   show current settings
/menu     back to the menu       /clear    start a new conversation
/redraw   refresh the screen     /undo     revert the last agent edit
/diff     last change as a diff  /retry    repeat your last request
/resume   reload the saved chat  /prompt   edit your own prompt text
/model    change model           /project  change project folder
/lang     change language        /auto     toggle auto-approval
/tray     hide the window in the system tray
/memory   show saved notes       /remember <text>  save a note
/forget   delete all notes       /exit     leave the chat
/reason   reasoning window
```

## Conversation memory

Each project folder keeps its own chat transcript in
`.agent-sessions/<hash>.json` (gitignored, together with its contents). The
dialog is saved after every turn and resumes automatically when you start
PALACH again, so an accidental close does not lose the context. `/clear` wipes
both the screen and the saved transcript.

Long conversations are compressed instead of cut off: when the dialog passes
about three quarters of the configured context, the agent asks the model to
summarize the oldest turns and keeps the last eight messages verbatim. The
summary is marked as such in the transcript, and the full detail always stays
in the reasoning log. `/status` shows how much of the context is used.

`/prompt` (or menu item 5, then 8) stores your own extra instructions — for
example "answer in short sentences" or "use 4 spaces" — which are appended to
the system prompt for every request.

The chat shows only the agent's final words. Its internal narration — the
per-step drafts and raw tool calls — is appended to
`.agent-reasoning/<project>.log`, and `/reason` opens that file in a separate
console window that follows new lines live.

How much the agent prints while it works is a setting (menu item 5, then 7):
**full** shows every diff, result and thinking step; **progress** (the default)
shows a `Step 3/12` counter, a short `. tool` label per call and errors only;
**quiet** shows just the final answer plus confirmations. Errors are always
visible, and the reasoning window always gets everything.

## System tray

`/tray` (or menu item 9) hides the console window and puts the PALACH icon into
the Windows system tray, so the agent keeps its loaded model while it is out of
the way. Double-click the icon to bring the window back; right-click gives
"Show window" and "Quit PALACH". Nothing is written to disk when the window is
hidden — finish the current turn first if you want it saved.

While the model works, a short "Thinking..." line is shown. The first answer
after a cold start can take one to three minutes while the model loads into
memory. If the server stops sending data, the agent aborts the request with a
clear error instead of hanging. For diagnostics, start the agent with the
environment variable `PALACH_DEBUG=1`; a timeline is then appended to
`.agent-debug.log`, which is gitignored.

## Memory

The agent saves short notes about the project in `.agent-memory/<hash>.json`,
one file per project folder. Up to 200 notes are kept, and the newest ones are
added to the system prompt of every new conversation. The folder is listed in
`.gitignore` so notes never leave your machine.

## Settings

`settings.json` is created next to `agent.py` on first run and stores the
project path, model, context size, step limit, temperature, auto-approval,
sandbox image, how long the model stays in memory, chat verbosity, your own
prompt text, the list of recent project folders, and the language. It is also
gitignored because it contains your local paths.

## Safety

- File edits and command runs require confirmation unless auto-approval is on.
- Without Docker, commands without confirmation are refused.
- Every write, append, delete and move creates a backup in `.agent-backups` and
  can be reverted with `/undo` or menu item 6, even after the file is gone.
- Deleting and moving are single-file operations: folders are never removed, and
  a move will not overwrite an existing file.
- Only local Ollama models in GGUF format are accepted.

## Tests

```
python -m unittest test_agent
```

The suite covers tools, backups, sandboxing, settings, both languages, the
terminal interface, the memory layer, saved dialogs, context compression, the new
file tools and console encoding. It never calls a real model.