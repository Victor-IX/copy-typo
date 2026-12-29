# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Windows-only tray app (Python 3.13, managed with `uv`): select text anywhere, press the hotkey (default Ctrl+Alt+Space), and the selection is replaced in place with a typo-fixed version from `claude -p`. It shells out to the Claude Code CLI; it does not use the Anthropic API or SDK.

## Commands

```powershell
uv sync
uv run copy-typo-gui                           # tray app, no console
uv run copy-typo --fix "i dont knwo waht to do" # one-shot prompt test, no tray/hotkey
uv run python bench/bench.py                   # score the prompt/model on bench/cases.py
uv run python bench/bench.py --only 0,5 --jobs 1 --model haiku --runs 5 --prompt draft.txt --extra "--effort low"
```

There is no test suite, linter or formatter configured. `bench/bench.py` is the quality check for prompt or model changes; it calls the real CLI (uses quota), and timings are only meaningful with `--jobs 1`.

Only one tray instance can run (named mutex `Local\copy-typo`); a second launch exits silently, so quit the running one before testing changes. Runtime config is `%APPDATA%\copy-typo\config.json` and the log is `%APPDATA%\copy-typo\copy-typo.log`.

Releases: pushing a `v*` tag matching the `pyproject.toml` version runs `.github/workflows/release.yml` (PyInstaller, `copy-typo.spec`). `uv sync` and `uv run` cannot replace the launchers in `.venv` while the tray app runs from there; set `UV_PROJECT_ENVIRONMENT` to another folder to build meanwhile.

## Architecture

Flow on hotkey (`app.py` -> `fixer.fix_selection`): wait for modifiers to be released -> snapshot every clipboard format -> send Ctrl+C and wait for the clipboard sequence number to change -> if `keep_formatting` and the copy has CF_HTML matching the text, parse it with `rich.Document` and use its visible text -> strip edge whitespace, send the core to `llm.fix_text` -> (HTML route) `Document.apply` patches the result back into the original HTML -> put text (+ HTML) on the clipboard -> (HTML route) Delete, so Teams does not link the selection the paste replaces -> Ctrl+V only if the foreground window is still the original one -> sleep `restore_delay_ms` -> restore the snapshot.

Threads: pystray owns the main thread; `HotkeyListener` runs `RegisterHotKey` plus its own Win32 message loop on a dedicated thread; each fix runs on a new thread guarded by a non-blocking lock (presses during a fix are dropped, not queued); the Win+V history cleanup (`history.remove_new_entry`) runs on yet another thread because the history service records entries asynchronously and must be polled.

Module roles worth knowing before editing:
- `win32.py` — all ctypes declarations, via `_fn(dll, name, restype, *argtypes)`. Add new Win32 calls here rather than inline.
- `clipboard.py` — every write (`set_text`, `restore`) tags the clipboard with the privacy formats so it stays out of Win+V history/cloud clipboard. Any new clipboard write must go through `_opened()` and `_mark_private()`. `snapshot()` skips GDI-handle formats and the private range, which can't be copied as bytes.
- `history.py` — WinRT clipboard history API; deletes the one entry the target app's Ctrl+C creates (which can't be prevented up front).
- `rich.py` — HTML route. Tokenizes the CF_HTML fragment, builds the reader-visible text with every character mapped to the source markup it came from (`_Unit`), diffs the model output against it with `difflib`, and splices edits into the original text nodes. Characters with no owner (block separators, emoji, mentions, code: see `_protection`) are never edited; diff ops touching them are dropped and counted in `Patch.dropped`.
- `llm.py` — builds the `claude -p` command (`--safe-mode`, `--tools ""`, `--no-session-persistence`, `--system-prompt`), wraps input in `<draft>` tags and strips them if echoed back. Runs from the temp dir with `CREATE_NO_WINDOW`.
- `start_menu.py` / `autostart.py` — Start menu shortcut and `Run` entry. The released exe (`sys.frozen`) rewrites the shortcut and repairs an existing `Run` entry on every start, so running a local `dist` build points both at `dist`.
- `config.py` — `Config` dataclass is the single source of defaults and holds `DEFAULT_SYSTEM_PROMPT`. Unknown keys in the file are ignored with a warning. `set_option` is used by tray toggles to persist a single key.

## Conventions and gotchas

- `bench/bench.py:run_one` duplicates the CLI invocation from `llm.fix_text` (plus `--output-format json`). Keep the two in sync when changing flags.
- The config file written on first run deliberately omits `system_prompt`, so prompt improvements reach existing users; only an explicit `system_prompt` key overrides it. Don't add it to `_defaults_for_file`.
- Bench cases and prompt examples are invented. Never copy file names, people's names or technical terms from the user's own messages (logs, chats, projects) into them: when a real message shows a failure, write a new generic sentence with the same kind of mistake.
- Bench case 0 is the reference sentence from `test-text.txt`; keep its words out of the prompt's examples so the bench isn't contaminated.
- The HTML route sends exactly the same kind of input to the model as the plain route (text only, never markup), so the bench stays representative. Keep it that way.
- Never log the user's text — logs record lengths and timings only. The one exception is the opt-in `log_text` debug option (`llm._run` and the HTML in `fixer`, off by default).
- Line endings: text is normalized to `\n` before sending to the model and comparing, and converted to `\r\n` when written to the clipboard.
- The README documents config keys and benchmark results; update its config table when adding a `Config` field.

## Coding style

The code is the source of truth: keep it plain, and keep docstrings and comments short so they point at the code instead of repeating it.

- **Simplicity**: no dead code, unused imports or commented-out code. No needless indirection, one-use helpers or clever one-liners that read worse than the plain version. No defensive scaffolding: try/except that only re-raises, `None` guards on values that are never `None`, `.get(k, default)` on keys that are always there. Keep a fallback only when it handles a real, reachable state (missing file, optional arg).
- **Imports**: common standard-library modules that are usually used with their prefix are imported whole (`import sys`, `os`, `time`, `re`, `json`, `logging`, `subprocess`, `threading`, `ctypes`, `difflib`, `html`...), as is `pystray`. Use `from module import name` for packages and submodules whose names are imported on their own (`from collections.abc import Callable`, `from pathlib import Path`, `from dataclasses import dataclass`, `from contextlib import contextmanager`, `from typing import Any`, `from ctypes import wintypes`, `from PIL import Image`). Local modules are imported as `from . import win32` and used with their prefix. Never `from module import *`. Alias only by established convention (`import numpy as np`). Order: standard library, third-party, local, with a blank line between groups.
- **Type hints**: on every argument and every return, including `-> None`.
- **Docstrings**: Google style, short. One line saying what the function/class/module is for, not how it works. `Args:`/`Returns:`/`Raises:` only when the name and hint don't already say it, one short line each. No algorithm walkthroughs, rationale paragraphs or `Examples:`. Skip docstrings on private (`_`) and trivially obvious functions. Plain ASCII only (no em dashes, arrows, smart quotes, emoji); backticks for names are fine.
- **Strings and logging**: f-strings everywhere, log messages included (`log.info(f"Fixed {n} chars")`). Still never log the user's text.
- **Naming**: module-level constants `UPPER_SNAKE_CASE`, functions and variables `snake_case`, classes `PascalCase`.
- **Comments and formatting**: no top-of-file banner comment (use a module docstring if needed). Comment only what the code can't say itself. Modern PEP 8.
- Keep public names and signatures stable unless the change asks otherwise.

## Git

- Commit automatically after each completed change, without asking first.
- Keep commit messages short and to the point: one line, imperative mood (e.g. `Add notify_on_done toggle to tray menu`).
