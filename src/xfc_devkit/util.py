"""Output, prompts and subprocesses shared by the devkit commands."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from xfc_core.errors import XfcError

PROG = "xfc-devkit"


class DevkitError(XfcError):
    """A problem the user has to fix; printed without a traceback."""


# ---- output ---------------------------------------------------------------------------------

_COLOR = (
    sys.stdout.isatty()
    and os.environ.get("NO_COLOR") is None
    and os.name != "nt"
    or bool(os.environ.get("FORCE_COLOR"))
)


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


def step(msg: str) -> None:
    print(_c("1", "==> ") + msg, flush=True)


def ok(msg: str) -> None:
    print(_c("32", "ok ") + msg, flush=True)


def warn(msg: str) -> None:
    print(_c("33", "warning: ") + msg, file=sys.stderr, flush=True)


def fail(msg: str) -> None:
    print(_c("31", "error: ") + msg, file=sys.stderr, flush=True)


def dim(msg: str) -> str:
    return _c("2", msg)


def table(rows: Sequence[Sequence[str]], indent: str = "") -> None:
    if not rows:
        return
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print(indent + "  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip())


# ---- prompts --------------------------------------------------------------------------------


def interactive() -> bool:
    return sys.stdin.isatty() and os.environ.get("XFC_DEVKIT_NONINTERACTIVE") is None


def ask(
    question: str,
    default: str | None = None,
    *,
    choices: Sequence[str] | None = None,
    check: Callable[[str], str | None] | None = None,
    allow_empty: bool = False,
) -> str:
    """Ask for a value. ``check`` returns an error message or None. Without a terminal the
    default is taken (and an error raised when there is none)."""
    hint = f" [{'/'.join(choices)}]" if choices else ""
    shown = f" ({default})" if default else ""
    while True:
        if not interactive():
            if default is None and not allow_empty:
                raise DevkitError(f"{question}: no value given (pass it as an option)")
            answer = default or ""
        else:
            try:
                answer = input(f"{question}{hint}{shown}: ").strip()
            except EOFError:
                raise DevkitError("input ended") from None
            if not answer:
                answer = default or ""
        problem = None
        if not answer and not allow_empty:
            problem = "a value is needed"
        elif answer and choices and answer not in choices:
            problem = f"choose one of: {', '.join(choices)}"
        elif answer and check is not None:
            problem = check(answer)
        if problem is None:
            return answer
        if not interactive():
            raise DevkitError(f"{question}: {problem}")
        print(f"  {problem}")


def confirm(question: str, default: bool = False, assume_yes: bool = False) -> bool:
    if assume_yes:
        return True
    if not interactive():
        return default
    suffix = " [Y/n] " if default else " [y/N] "
    try:
        answer = input(question + suffix).strip().lower()
    except EOFError:
        return default
    return default if not answer else answer in ("y", "yes")


def split_list(text: str) -> list[str]:
    return [p for p in re.split(r"[\s,]+", text.strip()) if p]


# ---- subprocesses ---------------------------------------------------------------------------


def clean_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment for tools run on a module checkout: without this installation's
    XFC_ROOT / XFC_SNAPSHOT (tests build their own roots) and without an outer venv."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("XFC_ROOT", "XFC_SNAPSHOT", "VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")
    }
    env.update(extra or {})
    return env


def run(
    cmd: Sequence[str | Path],
    cwd: Path | None = None,
    *,
    check: bool = True,
    capture: bool = False,
    env: Mapping[str, str] | None = None,
    quiet: bool = False,
) -> subprocess.CompletedProcess[str]:
    args = [str(c) for c in cmd]
    if not quiet and not capture:
        print(dim("$ " + " ".join(_short(a) for a in args)), flush=True)
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            env=dict(env) if env is not None else clean_env(),
            text=True,
            capture_output=capture,
            encoding="utf-8" if capture else None,
            errors="replace" if capture else None,
        )
    except FileNotFoundError:
        raise DevkitError(f"{args[0]} was not found") from None
    if check and proc.returncode != 0:
        detail = ""
        if capture:
            detail = "\n" + (proc.stderr or proc.stdout or "").strip()[-2000:]
        raise DevkitError(f"{Path(args[0]).name} {' '.join(args[1:3])} failed{detail}")
    return proc


def output(cmd: Sequence[str | Path], cwd: Path | None = None) -> str | None:
    """stdout of a command, or None if it fails or doesn't exist."""
    try:
        proc = run(cmd, cwd, check=False, capture=True)
    except DevkitError:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def which(tool: str) -> str | None:
    return shutil.which(tool)


def _short(arg: str) -> str:
    home = str(Path.home())
    if arg.startswith(home):
        arg = "~" + arg[len(home) :]
    return arg if not re.search(r"\s", arg) else repr(arg)
