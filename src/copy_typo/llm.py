"""Typo fixing through the Claude Code CLI in print mode."""

import logging
import re
import shutil
import subprocess
import tempfile

from .config import Config

log = logging.getLogger(__name__)

# The model sometimes echoes the wrapper tags back; drop them if it does.
_DRAFT_TAGS = re.compile(r"^\s*<draft>\n?|\n?</draft>\s*$")


class LLMError(RuntimeError):
    """A Claude call failed; the message is shown to the user."""


def _claude_exe(cfg: Config) -> str:
    exe = cfg.claude_path or shutil.which("claude")
    if not exe:
        raise LLMError("Claude CLI not found. Install Claude Code or set claude_path in the config.")
    return exe


def fix_text(text: str, cfg: Config) -> str:
    """Return `text` with its typos fixed by Claude."""
    text = text.replace("\r\n", "\n")
    result = _run(text, cfg)
    # A correction never adds line breaks. More lines means the model appended notes or a
    # self-corrected second copy ("Wait, I must output only..."): ask once more, then give up.
    if result.count("\n") > text.count("\n"):
        log.info("answer had extra lines, retrying")
        result = _run(text, cfg)
        if result.count("\n") > text.count("\n"):
            raise LLMError("Claude added extra text to the correction, so nothing was replaced.")
    return result


def _run(text: str, cfg: Config) -> str:
    cmd = [
        _claude_exe(cfg), "-p",
        "--model", cfg.model,
        # No CLAUDE.md, hooks, plugins or MCP servers: faster, and nothing but the prompt.
        "--safe-mode",
        # No tools at all: the text is only ever data to correct.
        "--tools", "",
        "--no-session-persistence",
        "--system-prompt", cfg.system_prompt,
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=f"<draft>\n{text}\n</draft>",
            capture_output=True,
            encoding="utf-8",
            timeout=cfg.timeout_seconds,
            cwd=tempfile.gettempdir(),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as e:
        raise LLMError(f"Claude took longer than {cfg.timeout_seconds:g}s.") from e
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        raise LLMError(f"Claude CLI failed: {detail[-1] if detail else f'exit code {proc.returncode}'}")
    if cfg.log_text:
        log.info(f"debug input: {text!r}")
        log.info(f"debug output: {proc.stdout!r}")
    result = _DRAFT_TAGS.sub("", proc.stdout).strip("\r\n")
    if not result.strip():
        raise LLMError("Claude returned an empty answer.")
    return result
