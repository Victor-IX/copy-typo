"""Run the typo cases in cases.py through the Claude CLI and score the outputs."""

import argparse
import difflib
import json
import re
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from cases import CASES  # noqa: E402

from copy_typo.config import Config  # noqa: E402
from copy_typo.llm import _DRAFT_TAGS, _claude_exe  # noqa: E402

WORD = re.compile(r"\w+(?:['’]\w+)*")
PUNCT = re.compile(r"(\s*)[?!:;]")


def words(s: str) -> list[str]:
    """Return the lowercased words of `s`, with curly apostrophes made straight."""
    return [w.lower().replace("’", "'") for w in WORD.findall(s)]


def punct_spacing(s: str) -> list[str]:
    """Return the whitespace before each ? ! : ; (French typography adds a space there)."""
    return [m[1] for m in PUNCT.finditer(s)]


def diffs(result: str, expected: str, alts: dict[str, set[str]]) -> list[str]:
    """List how `result` differs from `expected`; empty when the run passes.

    Args:
        result: The model's correction.
        expected: The expected correction.
        alts: Accepted alternatives for each expected word.

    Returns:
        One readable entry per difference.
    """
    # Words are compared case-insensitively with punctuation ignored.
    got, want = words(result), words(expected)
    out = []
    if punct_spacing(result) != punct_spacing(expected):
        out.append("spacing before ?!:; changed")
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=want, b=got, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if op == "replace" and i2 - i1 == j2 - j1 and all(
            g in alts.get(w, ()) for w, g in zip(want[i1:i2], got[j1:j2])
        ):
            continue
        out.append(f"{' '.join(want[i1:i2]) or '∅'} -> {' '.join(got[j1:j2]) or '∅'}")
    return out


def run_one(text: str, prompt: str, model: str, extra: list[str]) -> tuple[str, float, float]:
    """Fix `text` once through the CLI; return the output, seconds taken and cost in USD."""
    # Same invocation as llm.fix_text, plus JSON output for the cost and any extra flags under test.
    cmd = [_claude_exe(Config()), "-p", "--model", model, "--safe-mode", "--tools", "",
           "--no-session-persistence", "--system-prompt", prompt, "--output-format", "json", *extra]
    timeout = Config().timeout_seconds
    start = time.perf_counter()
    try:
        proc = subprocess.run(cmd, input=f"<draft>\n{text}\n</draft>", capture_output=True,
                              encoding="utf-8", timeout=timeout, cwd=tempfile.gettempdir(),
                              creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return f"<<TIMEOUT after {timeout:g}s>>", timeout, 0.0
    elapsed = time.perf_counter() - start
    if proc.returncode:
        return f"<<ERROR {(proc.stderr or proc.stdout).strip()[-200:]}>>", elapsed, 0.0
    data = json.loads(proc.stdout)
    return _DRAFT_TAGS.sub("", data["result"]).strip("\r\n"), elapsed, data.get("total_cost_usd", 0.0)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # diff output uses non-cp1252 characters
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt", help="system prompt file (default: the built-in prompt)")
    parser.add_argument("--model", default=Config().model)
    parser.add_argument("--runs", type=int, default=3, help="runs per case")
    parser.add_argument("--jobs", type=int, default=8, help="parallel CLI calls; use 1 for honest timings")
    parser.add_argument("--extra", default="", help="extra CLI flags, e.g. \"--effort low\"")
    parser.add_argument("--only", default="", help="comma-separated case indexes")
    args = parser.parse_args()
    prompt = Path(args.prompt).read_text(encoding="utf-8") if args.prompt else Config().system_prompt
    extra = shlex.split(args.extra)
    indexes = [int(i) for i in args.only.split(",")] if args.only else range(len(CASES))
    jobs = [(i, r) for i in indexes for r in range(args.runs)]
    with ThreadPoolExecutor(args.jobs) as ex:
        results = list(ex.map(lambda j: run_one(CASES[j[0]][0], prompt, args.model, extra), jobs))

    per_case: dict[int, list[list[str]]] = {}
    for (i, _), (out, _, _) in zip(jobs, results):
        per_case.setdefault(i, []).append(diffs(out, CASES[i][1], CASES[i][2]))
    for i, runs in per_case.items():
        bad = [d for d in runs if d]
        mark = "OK " if not bad else f"{len(runs) - len(bad)}/{len(runs)}"
        print(f"[{i:2}] {mark}  {CASES[i][0][:60]!r}")
        for d in bad:
            print(f"       {'; '.join(d)}")
    times = [t for _, t, _ in results]
    # The API list price the CLI reports (total_cost_usd). Nothing is billed per call on a
    # subscription, but it shows how the models compare against the usage limits.
    cost = sum(c for _, _, c in results)
    passed = sum(not d for runs in per_case.values() for d in runs)
    print(f"\n{args.model} {args.extra}: pass {passed}/{len(jobs)} ({passed / len(jobs):.0%}), "
          f"median {statistics.median(times):.1f}s, max {max(times):.1f}s, "
          f"cost ${cost:.4f} (${cost / len(jobs) * 1000:.2f} per 1000 fixes)")


if __name__ == "__main__":
    main()
