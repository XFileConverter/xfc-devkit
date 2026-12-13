"""``new``: create a module repository from xfc-module-template; ``update-template``."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from .env import ORG, Checkout, Install, module_id_for, repo_for
from .util import DevkitError, ask, confirm, dim, interactive, ok, output, run, step, warn, which

TEMPLATE = f"gh:{ORG}/xfc-module-template"
KINDS = ("converter", "format", "entrypoint", "library")
KIND_HELP = {
    "converter": "converts files between formats (most modules are converters)",
    "format": "defines an internal format xfc/<name> that converters pass between them",
    "entrypoint": "a program users start, like the CLI",
    "library": "shared Python code for other modules",
}
LICENSES = ("MIT", "Apache-2.0", "MPL-2.0", "LGPL-3.0-or-later", "GPL-3.0-or-later")
NAME_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
RESERVED_ENTRY_NAMES = {
    "core",
    "manager",
    "dev",
    "docs",
    "registry",
    "module-template",
    "launcher-stub",
    "distribution",
    "conv",
    "format",
    "lib",
}
# xfc-<name> of an entry point must not look like xfc-conv-…, xfc-format-…, xfc-lib-…
RESERVED_ENTRY_PREFIXES = ("conv-", "format-", "lib-")


def add_parsers(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    p = sub.add_parser(
        "new",
        help="create a new module repository (asks what it needs)",
        description="Create a module repository from xfc-module-template: renders it, "
        "makes the first git commit and builds its environment. Asks for anything not given.",
    )
    p.add_argument("kind", nargs="?", choices=KINDS, help="what kind of module")
    p.add_argument("name", nargs="?", help="short name, e.g. 'pillow' → conv.pillow")
    p.add_argument("-d", "--description", help="one line, shown in the registry")
    p.add_argument("--license", choices=LICENSES, help="default MIT")
    p.add_argument("--author", help="copyright holder (default: your git user.name)")
    p.add_argument("--owner", help="GitHub user or organization for the repository")
    p.add_argument("--dir", type=Path, help="where to create it (default: ./<repo name>)")
    p.add_argument("--template", default=TEMPLATE, help="template location (default: %(default)s)")
    p.add_argument("--template-ref", help="template git ref (default: its latest tag or HEAD)")
    p.add_argument("--no-git", action="store_true", help="don't create a git repository")
    p.add_argument("--no-sync", action="store_true", help="don't build the .venv now")

    p = sub.add_parser(
        "update-template",
        help="apply the latest xfc-module-template changes to this module",
        description="Runs `copier update` with the answers stored in .copier-answers.yml. "
        "The repository must have no uncommitted changes; review `git diff` afterwards.",
    )
    p.add_argument("--path", help="module checkout (default: the current directory)")
    p.add_argument("--template-ref", help="template git ref (default: its latest tag or HEAD)")


def cmd_new(install: Install, args: argparse.Namespace) -> int:
    if not which("git"):
        raise DevkitError(
            "git is needed to fetch the template and to version the module: "
            "install it from https://git-scm.com/downloads"
        )
    kind = args.kind
    if kind is None:
        if interactive():
            print("What kind of module?")
            for k in KINDS:
                print(f"  {k:<11} {dim(KIND_HELP[k])}")
        kind = ask("Kind", "converter", choices=KINDS)
    name = args.name or ask(
        f"Short name (the {kind} will be {module_id_for(kind, '<name>')})",
        check=lambda v: check_name(kind, v),
    )
    problem = check_name(kind, name)
    if problem:
        raise DevkitError(problem)
    module_id, repo = module_id_for(kind, name), repo_for(kind, name)
    description = args.description or ask(
        "One-line description (shown in the registry)",
        check=lambda v: None if len(v) <= 200 else "keep it under 200 characters",
    )
    license_ = args.license or ask("License", "MIT", choices=LICENSES)
    author = args.author or ask(
        "Author / copyright holder",
        output(["git", "config", "user.name"]) or "XFileConverter contributors",
    )
    owner = args.owner or ask(
        "GitHub owner (your user name, or an organization you can create repositories in)",
        _gh_login() or ORG,
        check=lambda v: None if OWNER_RE.match(v) else "not a GitHub user or organization name",
    )
    dest = (args.dir or Path.cwd() / repo).absolute()
    if dest.exists() and any(p.name != ".git" for p in dest.iterdir()):
        raise DevkitError(f"{dest} already exists and is not empty")

    step(f"create {repo} ({module_id}) in {dest}")
    try:
        from copier import run_copy
    except ImportError:
        raise DevkitError("copier is missing from the devkit's environment") from None
    data = {
        "kind": kind,
        "name": name,
        "description": description,
        "license": license_,
        "author": author,
        "github_owner": owner,
        "core_requirement": core_requirement(),
    }
    try:
        run_copy(
            args.template,
            str(dest),
            data=data,
            defaults=True,
            quiet=True,
            vcs_ref=args.template_ref,
        )
    except Exception as e:  # noqa: BLE001 - copier raises many kinds of errors
        raise DevkitError(f"rendering the template failed: {type(e).__name__}: {e}") from None
    ok("rendered from the template")

    checkout = Checkout(dest)
    step("lock the development dependencies")
    lock = run(install.uv_cmd("lock", "--python", install.python), dest, check=False)
    if lock.returncode != 0:
        warn("uv lock failed; run `xfc-devkit test` later to retry")
    elif not args.no_sync:
        step("build the module's environment (.venv)")
        run(install.uv_cmd("sync", "--python", install.python), dest, check=False)
    if not args.no_git:
        if not checkout.is_git():
            checkout.git("init", "-q", "-b", "main")
        checkout.git("add", "-A")
        commit = run(
            ["git", "commit", "-q", "-m", "Initial scaffold from xfc-module-template"],
            dest,
            check=False,
        )
        if commit.returncode == 0:
            ok("first commit made")
        else:
            warn(
                "git commit failed (set your identity: git config --global user.name/user.email),"
                " then commit yourself"
            )

    print()
    print(f"Created {module_id} in {dest}. Next steps:")
    print(f"  cd {dest}")
    if kind == "converter":
        print("  xfc-devkit add format          # declare the formats it reads and writes")
        print("  xfc-devkit add conversion      # declare what it converts")
        print(f"  # write the converter in src/{repo.replace('-', '_')}/plugin.py")
        print("  # put small sample files into tests/samples/")
        print("  xfc-devkit test                # conformance suite + your tests")
        print("  xfc-devkit try SAMPLE -t EXT   # convert with it in this installation")
    elif kind == "format":
        print(f"  # write the class for xfc/{name} and set its `api` in pyproject.toml")
        print("  xfc-devkit test")
    elif kind == "entrypoint":
        print(f"  # write the program in src/{repo.replace('-', '_')}/main.py")
        print("  xfc-devkit test")
        print("  xfc-devkit link                # then start it like any installed program")
    else:
        print("  xfc-devkit test")
    print("  xfc-devkit check               # before you publish")
    print("  xfc-devkit publish             # create the GitHub repository and push")
    print("Guide: https://xfileconverter.github.io/xfc-docs/making-modules/")
    return 0


def core_requirement() -> str:
    """The xfc.core range for a new module: from this installation's core minor version (the
    API the author develops against) up to the next major version."""
    from xfc_core import __version__ as core_version
    from xfc_core.errors import VersionError
    from xfc_core.versions import Version

    try:
        v = Version.parse(core_version)
    except VersionError:  # e.g. "0+unknown" outside an installation
        return ">=1.0,<2"
    return f">={v.major}.{v.minor},<{v.major + 1}"


def check_name(kind: str, name: str) -> str | None:
    if not NAME_RE.match(name):
        return "use lowercase letters and digits, separated by single dashes (e.g. 'pillow')"
    if kind == "entrypoint" and name in RESERVED_ENTRY_NAMES:
        return f"'{name}' collides with an XFileConverter infrastructure repository name"
    if kind == "entrypoint" and name.startswith(RESERVED_ENTRY_PREFIXES):
        prefix = next(p for p in RESERVED_ENTRY_PREFIXES if name.startswith(p))
        return (
            f"entry point names can't start with '{prefix}': xfc-{name} would look like the "
            "repository of another kind of module"
        )
    if len(name) > 40:
        return "keep the name under 40 characters"
    return None


def _gh_login() -> str | None:
    if not which("gh"):
        return None
    return output(["gh", "api", "user", "--jq", ".login"])


def cmd_update_template(install: Install, args: argparse.Namespace) -> int:
    checkout = Checkout.find(args.path)
    if not (checkout.dir / ".copier-answers.yml").is_file():
        raise DevkitError("no .copier-answers.yml: this module wasn't made from the template")
    if checkout.is_git() and output(["git", "status", "--porcelain"], checkout.dir):
        raise DevkitError("commit or stash your changes first (copier update needs a clean tree)")
    from copier import run_update

    step("copier update")
    try:
        run_update(
            str(checkout.dir),
            defaults=True,
            overwrite=True,
            quiet=True,
            vcs_ref=args.template_ref,
        )
    except Exception as e:  # noqa: BLE001
        raise DevkitError(f"copier update failed: {type(e).__name__}: {e}") from None
    if checkout.is_git():
        changed = output(["git", "status", "--porcelain"], checkout.dir)
        if not changed:
            ok("already up to date with the template")
            return 0
        run(["git", "diff", "--stat"], checkout.dir, check=False)
        print("Review the changes (git diff), fix conflicts (*.rej files), then commit.")
        if confirm("Re-lock the dependencies now?", default=True):
            run(install.uv_cmd("lock", "--python", install.python), checkout.dir, check=False)
    return 0
