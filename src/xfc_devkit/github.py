"""GitHub: ``publish`` (create the repository and push), ``release`` and ``register``."""

from __future__ import annotations

import argparse
import re
import urllib.parse
import webbrowser

from xfc_core.errors import VersionError
from xfc_core.manifest import validate
from xfc_core.versions import Version

from .env import ORG, REGISTRY_REPO, Checkout, Install
from .util import DevkitError, confirm, dim, ok, output, run, step, warn, which

VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:(a|b|rc)(0|[1-9]\d*))?$")


def add_parsers(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    p = sub.add_parser(
        "publish",
        help="create the GitHub repository and push (needs gh)",
        description="Creates the public repository named in [project.urls] Repository with the "
        "GitHub CLI, pushes main and adds the topics the registry tools look for.",
    )
    p.add_argument("--path", help="module checkout (default: the current directory)")
    p.add_argument("-y", "--yes", action="store_true", help="don't ask")

    p = sub.add_parser(
        "release",
        help="set the version, commit, tag vVERSION and push (CI publishes the release)",
        description="Checks that main is clean and up to date, sets project.version, re-locks, "
        "validates, commits 'Release vX', makes an annotated tag and, after asking, pushes both. "
        "The module's release workflow then tests, builds and publishes the GitHub release; the "
        "registry picks it up within the hour (minutes for XFileConverter repositories).",
    )
    p.add_argument("version", help="MAJOR.MINOR.PATCH, optionally with a1/b1/rc1 (beta channel)")
    p.add_argument("--path", help="module checkout (default: the current directory)")
    p.add_argument("--no-push", action="store_true", help="only commit and tag locally")
    p.add_argument("-y", "--yes", action="store_true", help="push without asking")

    p = sub.add_parser(
        "register",
        help="open the registry request form, filled in for this module",
        description="Registered modules can be installed by everyone with `xfc-cli modules "
        "install`. The form opens a pull request in xfc-registry; a maintainer merges it.",
    )
    p.add_argument("--path", help="module checkout (default: the current directory)")
    p.add_argument("--no-browser", action="store_true", help="only print the link")


def _require_gh() -> str:
    if not which("gh"):
        raise DevkitError("the GitHub CLI is needed: https://cli.github.com, then `gh auth login`")
    login = output(["gh", "api", "user", "--jq", ".login"])
    if not login:
        raise DevkitError("the GitHub CLI is not logged in: gh auth login")
    return login


def cmd_publish(install: Install, args: argparse.Namespace) -> int:
    checkout = Checkout.find(args.path)
    if not checkout.is_git():
        raise DevkitError("not a git repository (git init -b main, then commit)")
    login = _require_gh()
    repo = checkout.github_repo()
    if repo is None:
        raise DevkitError('set [project.urls] Repository = "https://github.com/OWNER/NAME"')
    owner, name = repo.split("/")
    if name != checkout.project_name:
        warn(f"the repository name {name} differs from project.name {checkout.project_name}")
    if output(["git", "status", "--porcelain"], checkout.dir):
        raise DevkitError("commit your changes first")
    if not output(["git", "rev-parse", "--verify", "HEAD"], checkout.dir):
        raise DevkitError("make a first commit first")
    errors = [p for p in validate(checkout.dir) if p.level == "error"]
    if errors:
        raise DevkitError("the manifest has errors (xfc-devkit check)")

    exists = output(["gh", "repo", "view", repo, "--json", "name"]) is not None
    if exists:
        print(f"{repo} exists; pushing to it.")
    elif not confirm(f"Create the public repository {repo} as {login} and push?", True, args.yes):
        return 1
    description = checkout.manifest().description
    if not exists:
        step(f"create {repo}")
        run(
            [
                "gh",
                "repo",
                "create",
                repo,
                "--public",
                "--source",
                ".",
                "--description",
                description,
            ],
            checkout.dir,
        )
    if not output(["git", "remote", "get-url", "origin"], checkout.dir):
        checkout.git("remote", "add", "origin", f"https://github.com/{repo}.git")
    step("push main")
    checkout.git("push", "-u", "origin", "main")
    topics = ["xfc-module", f"xfc-{checkout.kind}"]
    run(
        ["gh", "repo", "edit", repo, *(a for t in topics for a in ("--add-topic", t))],
        checkout.dir,
        check=False,
    )
    ok(f"https://github.com/{repo}")
    print("CI runs on every push (Actions tab). Next:")
    print("  xfc-devkit release 0.1.0       # first release")
    print("  xfc-devkit register            # make it installable for everyone")
    if owner == ORG:
        print(dim("  XFileConverter admins: ./xfc-dev/xfcdev.py apply-settings " + name))
    return 0


def cmd_release(install: Install, args: argparse.Namespace) -> int:
    checkout = Checkout.find(args.path)
    version = args.version.removeprefix("v")
    if not VERSION_RE.match(version):
        raise DevkitError("VERSION must be MAJOR.MINOR.PATCH, optionally with a1/b1/rc1")
    tag = f"v{version}"
    if not checkout.is_git():
        raise DevkitError("not a git repository")
    if output(["git", "status", "--porcelain"], checkout.dir):
        raise DevkitError("commit or stash your changes first")
    if output(["git", "branch", "--show-current"], checkout.dir) != "main":
        raise DevkitError("switch to main first")
    has_remote = bool(output(["git", "remote", "get-url", "origin"], checkout.dir))
    if has_remote:
        checkout.git("fetch", "-q", "--tags", "origin")
        behind = output(["git", "rev-list", "--count", "HEAD..@{u}"], checkout.dir)
        if behind not in (None, "0"):
            raise DevkitError("main is behind origin/main: git pull first")
    elif not args.no_push:
        raise DevkitError("no git remote yet: xfc-devkit publish first")
    if output(["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}"], checkout.dir):
        raise DevkitError(f"tag {tag} already exists")

    check_new_version(checkout, version)
    errors = [p for p in validate(checkout.dir) if p.level == "error"]
    if errors:
        raise DevkitError("manifest errors:\n" + "\n".join(f"  {p}" for p in errors))

    text = checkout.pyproject.read_text(encoding="utf-8")
    new_text, n = re.subn(r'(?m)^version = "[^"]*"', f'version = "{version}"', text, count=1)
    if n != 1:
        raise DevkitError('no `version = "…"` line in pyproject.toml')
    lock_path = checkout.dir / "uv.lock"
    lock_before = lock_path.read_bytes() if lock_path.is_file() else None
    checkout.pyproject.write_text(new_text, encoding="utf-8")
    step("lock and validate")
    try:
        if lock_before is not None:
            run(install.uv_cmd("lock", "-q", "--python", install.python), checkout.dir)
        errors = [p for p in validate(checkout.dir) if p.level == "error"]
        if errors:
            raise DevkitError("manifest errors:\n" + "\n".join(f"  {p}" for p in errors))
    except BaseException:  # DevkitError, KeyboardInterrupt…: put the files back as they were
        checkout.pyproject.write_text(text, encoding="utf-8")
        if lock_before is not None:
            lock_path.write_bytes(lock_before)
        raise
    lock = ["uv.lock"] if (checkout.dir / "uv.lock").exists() else []
    checkout.git("add", "pyproject.toml", *lock)
    if output(["git", "status", "--porcelain"], checkout.dir):
        checkout.git("commit", "-q", "-m", f"Release {tag}")
    else:
        print(f"version is already {version}: tagging the current commit")
    checkout.git("tag", "-a", tag, "-m", f"Release {tag}")
    ok(f"tagged {tag}")
    push = ["git", "push", "--atomic", "origin", "main", tag]
    if args.no_push:
        print("push with: " + " ".join(push))
        return 0
    if not confirm(f"Push main and {tag} (this publishes the release)?", False, args.yes):
        print("not pushed; push with: " + " ".join(push))
        return 0
    run(push, checkout.dir)
    repo = checkout.github_repo()
    if repo:
        ok(f"pushed; follow the release at https://github.com/{repo}/actions")
    return 0


def check_new_version(checkout: Checkout, version: str) -> None:
    """Refuse a version lower than the current one or not higher than an existing release tag;
    warn about 1.0.0 and later (XFileConverter's own modules stay below 1.0.0)."""
    new = Version.parse(version)
    current = checkout.version
    try:
        cur = Version.parse(current)
    except VersionError:
        warn(f"the current version {current!r} is not a version like 0.1.0; not comparing")
    else:
        if new < cur:
            raise DevkitError(f"{version} is lower than the current version {current}")
    tags = output(["git", "tag", "--list", "v*"], checkout.dir) or ""
    released = []
    for t in tags.split():
        try:
            released.append(Version.parse(t.removeprefix("v")))
        except VersionError:
            pass
    if released and new <= max(released):
        raise DevkitError(f"{version} is not higher than the latest release v{max(released)}")
    if new.major >= 1:
        warn(
            f"{version} is 1.0.0 or later: that promises a stable module (a major version "
            "change for every incompatible change)"
        )


def register_url(checkout: Checkout) -> str:
    repo = checkout.github_repo()
    if repo is None:
        raise DevkitError("the module has no GitHub repository yet (xfc-devkit publish)")
    m = checkout.manifest()
    params = {
        "template": "register-module.yml",
        "title": f"Registry: {m.id}",
        "id": m.id,
        "kind": m.kind,
        "repo": repo,
        "description": m.description,
    }
    return f"https://github.com/{REGISTRY_REPO}/issues/new?" + urllib.parse.urlencode(params)


def cmd_register(install: Install, args: argparse.Namespace) -> int:
    checkout = Checkout.find(args.path)
    module_id = checkout.module_id
    try:
        entry = install.manager().catalog().get(module_id)
    except Exception:  # noqa: BLE001 - offline: just open the form
        entry = None
    if entry is not None:
        ok(f"{module_id} is already registered; new releases appear in the registry by themselves")
        print("  To change its entry (description, tags…), use the form anyway:")
    repo = checkout.github_repo()
    if repo and not output(["git", "ls-remote", "--tags", f"https://github.com/{repo}", "v*"]):
        warn("the repository has no release yet; register after `xfc-devkit release 0.1.0`")
    url = register_url(checkout)
    print(url)
    print(dim("  Tick the platforms, check the fields and submit: that opens a pull request."))
    if not args.no_browser:
        webbrowser.open(url)
    return 0
