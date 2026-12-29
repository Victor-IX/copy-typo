# copy-typo

Select text anywhere on Windows, press **Ctrl+Alt+Space**, and the selection is replaced with a typo-fixed version from Claude (Sonnet via the Claude Code CLI).

Built for fast, low-friction proofreading while writing messages: no copy, switch window, paste, copy back, paste again.

## Requirements

- Windows 10/11
- [Claude Code](https://claude.com/claude-code) installed and logged in (`claude` on `PATH`)
- [uv](https://docs.astral.sh/uv/), only to run from source

## Install

Download `copy-typo-windows-x64.zip` from the [latest release](https://github.com/Victor-IX/copy-typo/releases/latest), extract it where you want to keep it, and run `copy-typo-gui.exe`. The exe is not signed, so Windows SmartScreen may warn on the first start: choose **More info**, then **Run anyway**.

The first start adds copy-typo to the Start menu, so you can find it in Windows search. To start it with Windows, tick **Start with Windows** in the tray menu.

The app runs from the folder you extracted it to. You can move that folder: quit the app, move it, then run `copy-typo-gui.exe` once from the new place. That start updates the Start menu shortcut and, if it is on, **Start with Windows**. The same goes for a new version extracted to another folder.

To uninstall, untick **Start with Windows**, quit the app, then delete its folder, `%APPDATA%\Microsoft\Windows\Start Menu\Programs\copy-typo.lnk` and `%APPDATA%\copy-typo` (config and log).

## Run from source

```powershell
uv sync
uv run copy-typo-gui          # tray app, no console window
```

Or launch `.venv\Scripts\copy-typo-gui.exe` directly. To start it with Windows, tick **Start with Windows** in the tray menu (it adds a `copy-typo` entry under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, pointing at that exe; untick to remove it). When running from source, no Start menu shortcut is added, and if you move the project folder the entry shows as off until you tick it again.

Try the prompt without the tray app:

```powershell
uv run copy-typo --fix "i dont knwo waht to do"
```

The tray icon turns orange while a fix is running, and a small animated terminal appears in the bottom-right corner of the screen while Claude is working. It is click-through and never takes the focus. Right-click the tray icon to turn formatting preservation, the overlay or the notifications for when text is sent to Claude and when the fix is done on or off (saved to the config right away, no restart needed), to start it with Windows, to open the config folder, or to quit.

## How it works

1. The hotkey fires; copy-typo waits for you to release the modifier keys.
2. It snapshots the clipboard, sends **Ctrl+C**, and reads the copied text.
3. The text goes to `claude -p --model sonnet` with tools, CLAUDE.md, hooks and MCP servers disabled.
4. The result is put on the clipboard and pasted with **Ctrl+V** over the still-selected text.
5. The original clipboard is restored.

### Formatting, emoji and mentions

When the app copies the selection as HTML too (Teams, Outlook, browsers, Confluence…), copy-typo works on that copy instead of the plain text, so nothing but typos changes:

- Only the visible text goes to Claude, never the markup. Teams emoji are sent as the real emoji (😅) rather than the name Teams puts in its plain text.
- Claude's corrections are diffed against that text and patched into the original HTML text nodes. Tags, styles, emoji images, links and bold/italic stay exactly as they were.
- Mentions, inline code, code blocks and other non-editable widgets are shown to Claude for context but never changed; a correction touching them is skipped.
- Both the patched HTML and a matching plain-text version are pasted, so apps that don't take HTML still get the corrected text.

If the HTML can't be parsed or doesn't contain the same words as the plain copy, copy-typo falls back to plain text.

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
| `keep_formatting` | `true` | Fix the HTML copy so emoji, mentions, links and formatting survive (see above) |
| `show_overlay` | `true` | Show an animated terminal in the bottom-right corner while Claude is working |
| `restore_delay_ms` | `400` | Time the target app gets to finish reading the clipboard after it starts the paste, before the old clipboard is restored |
| `log_text` | `false` | Debug: write the text sent to Claude, its raw answer, and the copied and pasted HTML to the log (also a tray toggle) |
| `system_prompt` | built-in | Add this key to replace the proofreading prompt |

Logs are written to `%APPDATA%\copy-typo\copy-typo.log` (lengths and timings only; your text only when `log_text` is on).

## Benchmark

`bench/cases.py` holds typo cases with their expected corrections. `bench/bench.py` runs them through the CLI and reports what each run got wrong:

```powershell
uv run python bench/bench.py                       # built-in prompt, configured model
uv run python bench/bench.py --model haiku --runs 5
uv run python bench/bench.py --prompt draft.txt --extra "--effort low"
uv run python bench/bench.py --only 0 --jobs 1     # sequential, for real timings
```

Results that shaped the defaults (43 cases incl. grammar slips, 3 runs each, current prompt):

| Model | Pass rate | Typical time (sequential) | Cost per fix, cached prompt | Cost per fix, cold |
| --- | --- | --- | --- | --- |
| Haiku | 90% | ~1.5s | $0.00002 | $0.0003 |
| **Sonnet** | **100%** | **~1.7s** (occasional 4–6s) | **$0.0003** | **$0.006** |

Costs are the API list prices the CLI reports. The system prompt is cached for an hour, so only the first fix after a pause pays the "cold" price. On a Claude subscription nothing is billed per call; it counts toward your usage limits instead.

Haiku keeps leaving heavily scrambled words that look almost real (`tesxty` -> `texty`, `tthest`), skips grammar fixes (`typo` -> `typos`), confuses `its`/`it's` and `their`/`they're`, and once translated `bild` as German. `--effort low`/`high` didn't change its speed or results noticeably. Sonnet fixed every case.

## Release

Pushing a `v*` tag runs `.github/workflows/release.yml`, which builds the exes with PyInstaller and publishes the zip as a GitHub release. The tag must match the version in `pyproject.toml`:

```powershell
uv version --bump patch --no-sync  # or minor, major
git commit -am "Release v0.1.1"
git tag v0.1.1
git push origin master v0.1.1
```

To test the build without releasing, start the workflow by hand from the Actions tab: the zip is attached to the run. To build locally, quit the tray app first if it runs from `.venv`, then:

```powershell
uv run --group build pyinstaller --noconfirm copy-typo.spec
```

## Limitations

- Apps that copy without HTML (Notepad, terminals, most native text boxes) get a plain-text paste. Word and Outlook paste the patched HTML, so very Word-specific formatting can be simplified; undo with Ctrl+Z.
- A typo fix that straddles a formatting boundary (`<b>hel</b>lo`) is applied, but the inserted letters take the formatting of the part where the edit starts.
- Apps running as administrator can't receive simulated keys from a non-elevated app.
- In editors that copy the whole line when nothing is selected (VS Code), pressing the hotkey with no selection fixes and re-pastes that line.
- If you switch windows while Claude is working, nothing is pasted; the corrected text is left on the clipboard instead.

## License

[MIT](LICENSE)
