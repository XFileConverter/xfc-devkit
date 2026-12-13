"""``check`` (manifest, lint, lock file, imports), ``test`` (pytest) and ``doctor``."""

from __future__ import annotations

import argparse
import os
import shutil
import sys

from xfc_core.manifest import expected_names, kind_of_id, load_manifest, validate

from .env import SHARED_KINDS, Checkout, Install
from .util import (
    DevkitError,
    clean_env,
    confirm,
    dim,
    fail,
    ok,
    output,
    run,
    step,
    warn,
    which,
)


def add_parsers(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    p = sub.add_parser(
        "check",
        help="validate the manifest, lint, check the lock file and imports",
        description="Everything CI checks before the tests: the manifest (with this "
        "installation's core), ruff lint and format, uv.lock being current; and, when the "
        "module is linked here, that its declared code imports in the real runtime.",
    )
    p.add_argument("--path", help="module checkout (default: the current directory)")
    p.add_argument("--fix", action="store_true", help="let ruff fix and format the code")

    p = sub.add_parser(
        "test",
        help="run the module's tests (pytest) in its environment",
        description="Builds the module's .venv for this installation's Python, makes the "
        "format/library modules it requires available to the conformance suite (from this "
        "installation when there are no sibling checkouts) and runs pytest. Arguments after "
        "-- go to pytest.",
    )
    p.add_argument("--path", help="module checkout (default: the current directory)")
    p.add_argument("pytest_args", nargs=argparse.REMAINDER, help="-- then pytest arguments")

    p = sub.add_parser("doctor", help="check the tools and this installation for module work")
    p.add_argument("--path", help="module checkout (default: the current directory, if any)")


# ---- check ---------------------------------------------------------------------------------


def cmd_check(install: Install, args: argparse.Namespace) -> int:
    checkout = Checkout.find(args.path)
    failed = []

    step("manifest")
    repo_name = checkout.dir.name if _named_like_repo(checkout) else None
    problems = validate(checkout.dir, repo_name=repo_name)
    for p in problems:
        (fail if p.level == "error" else warn)(str(p))
    if any(p.level == "error" for p in problems):
        failed.append("manifest")
    else:
        ok(f"{checkout.module_id} {checkout.version}: valid")

    step("ruff")
    ruff = install.uv_cmd("tool", "run", "ruff")
    if args.fix:
        run([*ruff, "check", "--fix", "."], checkout.dir, check=False)
        run([*ruff, "format", "."], checkout.dir, check=False)
    lint = run([*ruff, "check", "."], checkout.dir, check=False)
    fmt = run([*ruff, "format", "--check", "."], checkout.dir, check=False)
    if lint.returncode or fmt.returncode:
        failed.append("ruff")
        print(dim("  fix with: xfc-devkit check --fix"))

    step("lock file")
    if (checkout.dir / "uv.lock").is_file():
        cmd = install.uv_cmd("lock", "--check", "--python", install.python)
        lock = run(cmd, checkout.dir, check=False)
        if lock.returncode:
            failed.append("uv.lock")
            print(dim("  update it with: uv lock (or xfc-devkit test, which re-locks)"))
        else:
            ok("uv.lock is current")
    else:
        warn("no uv.lock: CI and releases expect one (xfc-devkit test creates it)")
        failed.append("uv.lock")

    rec = install.installed().get(checkout.module_id)
    if rec is not None and rec.is_link and rec.dir.resolve() == checkout.dir.resolve():
        step("imports in the installation's runtime")
        if import_check(install, checkout):
            ok("everything the manifest declares imports")
        else:
            failed.append("imports")
    else:
        print(dim("(link the module to also check its imports: xfc-devkit link)"))

    print()
    if failed:
        fail(f"failed: {', '.join(failed)}")
        return 1
    ok("all checks passed")
    return 0


def _named_like_repo(checkout: Checkout) -> bool:
    return checkout.dir.name == checkout.project_name


def import_check(install: Install, checkout: Checkout) -> bool:
    """Run core's ``check`` boot mode on the linked module (imports its declared objects)."""
    from xfc_core import boot

    cmd = boot.command(install.python, "check", f"{checkout.module_id}@{checkout.version}")
    env = clean_env({"XFC_ROOT": str(install.root.path)})
    return run(cmd, checkout.dir, check=False, env=env, quiet=True).returncode == 0


# ---- test ----------------------------------------------------------------------------------


def sync(install: Install, checkout: Checkout) -> None:
    """Lock (if needed) and build .venv for the installation's Python."""
    step("environment (.venv)")
    run(install.uv_cmd("sync", "--python", install.python), checkout.dir)


def required_shared(checkout: Checkout) -> list[str]:
    """The format/library modules the module needs, transitively, as far as checkouts or the
    installation can tell."""
    return [mid for mid in checkout.manifest().requires if kind_of_id(mid) in SHARED_KINDS]


def provide_requirements(install: Install, checkout: Checkout) -> str | None:
    """A directory for ``XFC_MODULE_DIRS`` holding copies of the required format/library
    modules from this installation, for the ones that aren't sibling checkouts. Offers to
    install missing ones."""
    from xfc_core.testing import find_requirements

    manifest = checkout.manifest()
    _, missing = find_requirements(manifest, checkout.dir)
    if not missing:
        return None
    installed = install.installed()
    absent = [m for m in missing if m not in installed]
    if absent:
        warn(f"required, but neither checked out nor installed: {', '.join(absent)}")
        if confirm(f"Install {', '.join(absent)} into this XFileConverter folder?", default=True):
            install.manager().install(absent)
            installed = install.installed()
    target = install.root.cache_dir("entry.devkit") / "module-dirs"
    todo = [m for m in missing if m in installed]
    done: set[str] = set()
    while todo:
        mid = todo.pop()
        if mid in done:
            continue
        done.add(mid)
        rec = installed[mid]
        names = expected_names(kind_of_id(mid) or "", mid)
        if names is None:
            continue
        dest = target / names[0]
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(
            rec.dir, dest, ignore=shutil.ignore_patterns(".venv", ".git", "__pycache__")
        )
        if (rec.dir / ".venv").is_dir():
            # its Python dependencies: core puts this venv on the path of modules requiring it
            shutil.copytree(
                rec.dir / ".venv",
                dest / ".venv",
                symlinks=True,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        for req in load_manifest(dest).requires:
            if kind_of_id(req) in SHARED_KINDS and req in installed:
                todo.append(req)
    print(dim(f"  using {', '.join(sorted(done))} from this installation"))
    return str(target)


def cmd_test(install: Install, args: argparse.Namespace) -> int:
    checkout = Checkout.find(args.path)
    sync(install, checkout)
    extra = {}
    dirs = provide_requirements(install, checkout)
    if dirs:
        existing = os.environ.get("XFC_MODULE_DIRS")
        extra["XFC_MODULE_DIRS"] = dirs + (os.pathsep + existing if existing else "")
    pytest_args = args.pytest_args[1:] if args.pytest_args[:1] == ["--"] else args.pytest_args
    step("pytest")
    cmd = install.uv_cmd("run", "--python", install.python, "pytest", *pytest_args)
    return run(cmd, checkout.dir, check=False, env=clean_env(extra)).returncode


# ---- doctor --------------------------------------------------------------------------------


def cmd_doctor(install: Install, args: argparse.Namespace) -> int:
    problems = 0

    def good(label: str, text: str) -> None:
        print(f"  {label:<22} {text}")

    def bad(label: str, text: str, fix: str | None = None) -> None:
        nonlocal problems
        problems += 1
        print(f"  {label:<22} {_yellow(text)}")
        if fix:
            print(f"  {'':<22} {dim('→ ' + fix)}")

    from xfc_core import __version__ as core_version

    print("Installation")
    good("folder", str(install.root.path))
    good("core", core_version)
    try:
        py = install.python
        ver = output([py, "-c", "import sys;print('%d.%d.%d' % sys.version_info[:3])"])
        good("python", f"{ver} ({py})")
    except Exception as e:  # noqa: BLE001
        bad("python", str(e))
    try:
        good("uv", (output([install.uv, "--version"]) or "?") + f" ({install.uv})")
    except DevkitError as e:
        bad("uv", str(e))
    launcher = "xfc-devkit.exe" if os.name == "nt" else "xfc-devkit"
    on_path = which("xfc-devkit")
    if on_path:
        good("xfc-devkit on PATH", on_path)
    else:
        fix = (
            f"ln -s '{install.root.path / launcher}' ~/.local/bin/xfc-devkit"
            if os.name != "nt"
            else "the installer adds the folder to Path; open a new terminal"
        )
        bad("xfc-devkit on PATH", "no", fix)

    print("\nTools")
    git = which("git")
    if git:
        good("git", output(["git", "--version"]) or git)
        if not output(["git", "config", "user.email"]):
            bad("git identity", "not set", 'git config --global user.name "…" / user.email "…"')
    else:
        bad("git", "missing", "https://git-scm.com/downloads (needed for new/publish/release)")
    if which("gh"):
        login = output(["gh", "api", "user", "--jq", ".login"])
        if login:
            good("GitHub CLI", f"logged in as {login}")
        else:
            bad("GitHub CLI", "not logged in", "gh auth login")
    else:
        bad("GitHub CLI", "missing (optional)", "https://cli.github.com (used by publish)")

    try:
        checkout = Checkout.find(args.path)
    except DevkitError:
        checkout = None
    if checkout is not None:
        print(f"\nModule {checkout.module_id} ({checkout.dir})")
        errs = [p for p in validate(checkout.dir) if p.level == "error"]
        if errs:
            bad("manifest", f"{len(errs)} error(s)", "xfc-devkit check")
        else:
            good("manifest", "valid")
        if (checkout.dir / "uv.lock").is_file():
            good("uv.lock", "present")
        else:
            bad("uv.lock", "missing", "xfc-devkit test")
        venv = checkout.dir / ".venv"
        if venv.is_dir():
            cfg_file = venv / "pyvenv.cfg"
            cfg = cfg_file.read_text(encoding="utf-8") if cfg_file.is_file() else ""
            want = _py_minor(install)
            if want and f"version_info = {want}" not in cfg and f"version = {want}" not in cfg:
                bad(".venv", f"not built for Python {want}", "xfc-devkit test (rebuilds it)")
            else:
                good(".venv", "present")
        else:
            bad(".venv", "missing", "xfc-devkit test")
        rec = install.installed().get(checkout.module_id)
        if rec is not None and rec.is_link and rec.dir.resolve() == checkout.dir.resolve():
            good("linked here", "yes")
        else:
            good("linked here", "no (xfc-devkit link to use it in this installation)")
        if checkout.is_git():
            remote = output(["git", "remote", "get-url", "origin"], checkout.dir)
            good("git remote", remote or "none yet (xfc-devkit publish)")
        else:
            bad("git", "not a git repository", "git init -b main")

    print()
    if problems:
        print(f"{problems} thing(s) to look at.")
        return 1
    ok("ready")
    return 0


def _yellow(text: str) -> str:
    return f"\033[33m{text}\033[0m" if sys.stdout.isatty() else text


def _py_minor(install: Install) -> str:
    return output([install.python, "-c", "import sys;print('%d.%d' % sys.version_info[:2])"]) or ""
