"""The installation the devkit runs in: its root, uv, Python, manager; and the module checkout
the user is working on."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from xfc_core.errors import ManifestError
from xfc_core.manifest import Manifest, load_manifest
from xfc_core.root import Root
from xfc_core.testing import find_module_dir

from .util import DevkitError, output, run, which

ORG = "XFileConverter"
REGISTRY_REPO = f"{ORG}/xfc-registry"
KIND_PREFIX = {"entrypoint": "entry", "converter": "conv", "format": "fmt", "library": "lib"}
REPO_PREFIX = {
    "entrypoint": "xfc-",
    "converter": "xfc-conv-",
    "format": "xfc-format-",
    "library": "xfc-lib-",
}
SHARED_KINDS = ("format", "library")


class Install:
    """The XFileConverter folder this devkit belongs to."""

    def __init__(self, root: Root | None = None) -> None:
        self.root = root or Root.from_env()

    @cached_property
    def uv(self) -> str:
        """uv of the installation (runtime/uv), else XFC_UV or uv on the PATH."""
        try:
            from xfc_manager.envs import find_uv

            return str(find_uv(self.root))
        except Exception:  # noqa: BLE001 - no manager or no uv there: try the PATH
            found = which("uv")
            if found is None:
                raise DevkitError(
                    "uv was not found (it is part of every XFileConverter installation; "
                    "install it from https://docs.astral.sh/uv/ or set XFC_UV)"
                ) from None
            return found

    @cached_property
    def python(self) -> Path:
        """The installation's Python: module environments are built for it."""
        return self.root.runtime_python()

    def manager(self):  # type: ignore[no-untyped-def]
        try:
            from xfc_manager.manager import Manager
        except ImportError:
            raise DevkitError("the module manager (xfc.manager) is not installed here") from None
        return Manager(self.root)

    def installed(self) -> dict[str, Any]:
        """{module id: ModuleRecord} of the current installed state (not this process's
        snapshot, which was taken when the devkit started)."""
        from xfc_core.state import Snapshot

        return dict(Snapshot.from_installed(self.root).modules)

    def uv_cmd(self, *args: str | Path) -> list[str | Path]:
        return [self.uv, *args]


@dataclass
class Checkout:
    """A module repository checkout."""

    dir: Path

    @classmethod
    def find(cls, path: Path | str | None = None) -> Checkout:
        try:
            return cls(find_module_dir(Path(path) if path else None))
        except ManifestError as e:
            hint = "(run this inside a module repository, or pass --path)"
            raise DevkitError(f"{e}\n{hint}") from None

    @property
    def pyproject(self) -> Path:
        return self.dir / "pyproject.toml"

    def data(self) -> dict[str, Any]:
        try:
            return tomllib.loads(self.pyproject.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise DevkitError(f"{self.pyproject}: invalid TOML: {e}") from None

    def manifest(self) -> Manifest:
        try:
            return load_manifest(self.dir)
        except ManifestError as e:
            raise DevkitError(f"{self.pyproject}: {e}") from None

    @property
    def xfc(self) -> dict[str, Any]:
        return self.data().get("tool", {}).get("xfc", {})

    @property
    def module_id(self) -> str:
        return str(self.xfc.get("id", ""))

    @property
    def kind(self) -> str:
        return str(self.xfc.get("kind", ""))

    @property
    def version(self) -> str:
        return str(self.data().get("project", {}).get("version", ""))

    @property
    def project_name(self) -> str:
        return str(self.data().get("project", {}).get("name", self.dir.name))

    def github_repo(self) -> str | None:
        """owner/name from [project.urls] Repository, else from the git remote."""
        urls = self.data().get("project", {}).get("urls", {})
        for key in ("Repository", "repository", "Source", "Homepage"):
            m = _GITHUB_RE.search(str(urls.get(key, "")))
            if m:
                return f"{m['owner']}/{m['name']}"
        remote = output(["git", "remote", "get-url", "origin"], self.dir)
        m = _GITHUB_RE.search(remote or "")
        return f"{m['owner']}/{m['name']}" if m else None

    def git(self, *args: str, check: bool = True, capture: bool = False):  # type: ignore[no-untyped-def]
        return run(["git", *args], self.dir, check=check, capture=capture)

    def is_git(self) -> bool:
        return (self.dir / ".git").exists()


_GITHUB_RE = re.compile(
    r"github\.com[/:](?P<owner>[A-Za-z0-9-]+)/(?P<name>[A-Za-z0-9._-]+?)(?:\.git)?/?$"
)


def module_id_for(kind: str, name: str) -> str:
    return f"{KIND_PREFIX[kind]}.{name}"


def repo_for(kind: str, name: str) -> str:
    return REPO_PREFIX[kind] + name
