# PALACH — local coding agent

<img src="https://github.com/dwb-create/palach-local-coding-agent/raw/main/assets/palach-mascot.png" alt="PALACH mascot" width="140">

A terminal coding agent that runs entirely on your own computer. It talks to a
local [Ollama](https://ollama.com) model, reads and edits project files, runs
commands, and keeps notes about the project in a memory file. No cloud APIs,
no telemetry, no API keys.

The interface is Russian by default in the main repository; this copy ships
with English as the default language. Both languages are fully supported and
can be switched at any time (menu item 7 or the `/lang` chat command).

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

The menu lets you pick a project folder, choose or download a model, adjust
settings, undo the agent's last edit, switch language and clear the screen.
After each menu action the screen is cleaned and you return to the menu.

## Chat

Type a task in plain language. The agent can list files, read files, search,
edit and create files, create folders, and run commands. Every file edit is
backed up locally before it is applied, and the diff is shown in the terminal.

If you ask to create or change a file and the model answers with a code block
instead of calling a tool, the agent notices and asks the model to apply the
change with `write_file` or `edit_file`, so the file really lands on disk.

Commands inside the chat:

```
/help     list commands          /status   show current settings
/menu     back to the menu       /clear    start a new conversation
/redraw   refresh the screen     /undo     revert the last agent edit
/model    change model           /project  change project folder
/lang     change language        /auto     toggle auto-approval
/memory   show saved notes       /remember <text>  save a note
/forget   delete all notes       /exit     leave the chat
/reason   reasoning window
```

The chat shows only the agent's final words. Its internal narration — the
per-step drafts and raw tool calls — is appended to
`.agent-reasoning/<project>.log`, and `/reason` opens that file in a separate
console window that follows new lines live.

How much the agent prints while it works is a setting (menu item 5, then 7):
**full** shows every diff, result and thinking step; **progress** (the default)
shows one "Thinking..." line, a short `. tool` label per call and errors only;
**quiet** shows just the final answer plus confirmations. Errors are always
visible, and the reasoning window always gets everything.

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
sandbox image, how long the model stays in memory, chat verbosity, and the
language. It is also gitignored because it contains your local paths.

## Safety

- File edits and command runs require confirmation unless auto-approval is on.
- Without Docker, commands without confirmation are refused.
- Every write creates a backup in `.agent-backups` and can be reverted with
  `/undo` or menu item 6.
- Only local Ollama models in GGUF format are accepted.

## Tests

```
python -m unittest test_agent
```

The suite covers tools, backups, sandboxing, settings, both languages, the
terminal interface and the memory layer. It never calls a real model.