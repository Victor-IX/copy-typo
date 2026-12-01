# copy-typo

Select text anywhere on Windows, press **Ctrl+Alt+Space**, and the selection is replaced with a typo-fixed version from Claude (Sonnet via the Claude Code CLI).

Built for fast, low-friction proofreading while writing messages: no copy, switch window, paste, copy back, paste again.

## Requirements

- Windows 10/11
- [uv](https://docs.astral.sh/uv/)
- [Claude Code](https://claude.com/claude-code) installed and logged in (`claude` on `PATH`)

## Run

```powershell
uv sync
uv run copy-typo-gui          # tray app, no console window
```

Or launch `.venv\Scripts\copy-typo-gui.exe` directly. To start it with Windows, put a shortcut to that exe in `shell:startup`.

Try the prompt without the tray app:

```powershell
uv run copy-typo --fix "i dont knwo waht to do"
```

The tray icon turns orange while a fix is running, and a small animated terminal appears in the bottom-right corner of the screen while Claude is working. It is click-through and never takes the focus. Right-click the tray icon to turn the overlay or the notifications for when text is sent to Claude and when the fix is done on or off (saved to the config right away, no restart needed), to open the config folder, or to quit.

## How it works

1. The hotkey fires; copy-typo waits for you to release the modifier keys.
2. It snapshots the clipboard, sends **Ctrl+C**, and reads the copied text.
3. The text goes to `claude -p --model sonnet` with tools, CLAUDE.md, hooks and MCP servers disabled.
4. The result is put on the clipboard and pasted with **Ctrl+V** over the still-selected text.
5. The original clipboard is restored.

### Clipboard history (Win+V)

copy-typo keeps your clipboard history clean:

- Everything it writes (the corrected text and the restored clipboard) is tagged with `CanIncludeInClipboardHistory = 0` and `ExcludeClipboardContentFromMonitorProcessing`, so Windows history, cloud clipboard and most clipboard managers ignore it.
- The entry the target app creates on Ctrl+C can't be prevented, so copy-typo deletes it from history right afterwards through the WinRT clipboard history API.

## Config

`%APPDATA%\copy-typo\config.json` is created on first run. Restart the app after editing it.

| Key | Default | Meaning |
| --- | --- | --- |
| `hotkey` | `ctrl+alt+space` | Modifiers (`ctrl`, `alt`, `shift`, `win`) + a key (letter, digit, `f1`–`f24`, `space`, …) |
| `model` | `sonnet` | Any model alias or ID the Claude CLI accepts |
| `claude_path` | `""` | Full path to `claude.exe`; empty means look it up on `PATH` |
| `timeout_seconds` | `30` | Give up on the CLI after this long |
| `remove_copy_from_history` | `true` | Delete the Ctrl+C entry from Win+V history |
| `notify_when_unchanged` | `true` | Show a notification when no typos were found |
| `notify_on_send` | `false` | Show a notification when the selection is sent to Claude |
| `notify_on_done` | `false` | Show a notification when the fix is done (pasted, or no typos found) |
| `show_overlay` | `true` | Show an animated terminal in the bottom-right corner while Claude is working |
| `restore_delay_ms` | `400` | Time the target app gets to read the clipboard before it is restored |
| `system_prompt` | built-in | Add this key to replace the proofreading prompt |

Logs are written to `%APPDATA%\copy-typo\copy-typo.log` (lengths and timings only, never your text).

## Benchmark

`bench/cases.py` holds typo cases with their expected corrections. `bench/bench.py` runs them through the CLI and reports what each run got wrong:

```powershell
uv run python bench/bench.py                       # built-in prompt, configured model
uv run python bench/bench.py --model haiku --runs 5
uv run python bench/bench.py --prompt draft.txt --extra "--effort low"
uv run python bench/bench.py --only 0 --jobs 1     # sequential, for real timings
```

Results that shaped the defaults (42 cases incl. grammar slips, 3 runs each, current prompt):

| Model | Pass rate | Typical time (sequential) | Cost per fix, cached prompt | Cost per fix, cold |
| --- | --- | --- | --- | --- |
| Haiku | 90% | ~1.5s | $0.00002 | $0.0003 |
| **Sonnet** | **100%** | **~1.7s** (occasional 4–6s) | **$0.0003** | **$0.006** |

Costs are the API list prices the CLI reports. The system prompt is cached for an hour, so only the first fix after a pause pays the "cold" price. On a Claude subscription nothing is billed per call; it counts toward your usage limits instead.

Haiku keeps leaving heavily scrambled words that look almost real (`tesxty` -> `texty`, `tthest`), skips grammar fixes (`typo` -> `typos`), confuses `its`/`it's` and `their`/`they're`, and once translated `bild` as German. `--effort low`/`high` didn't change its speed or results noticeably. Sonnet fixed every case.

## Limitations

- The paste is plain text: bold, links or mentions inside the selection in rich editors (Outlook, Word, Confluence) lose their formatting. Undo with Ctrl+Z.
- Apps running as administrator can't receive simulated keys from a non-elevated app.
- In editors that copy the whole line when nothing is selected (VS Code), pressing the hotkey with no selection fixes and re-pastes that line.
- If you switch windows while Claude is working, nothing is pasted; the corrected text is left on the clipboard instead.
