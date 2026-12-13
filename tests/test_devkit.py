"""Devkit commands on a hand-made module checkout, without network or terminal."""

from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

import pytest

from xfc_devkit import edit, github, scaffold
from xfc_devkit.edit import _insert_point, toml_value
from xfc_devkit.env import Checkout
from xfc_devkit.main import run
from xfc_devkit.scaffold import check_name

PYPROJECT = """\
[project]
name = "xfc-conv-demo"
version = "0.1.0"
description = "Demo converter"
requires-python = ">=3.13"
dependencies = []

[project.urls]
Repository = "https://github.com/someone/xfc-conv-demo"

# ---- manifest ----
[tool.xfc]
schema = 1
id = "conv.demo"
kind = "converter"
platforms = ["linux", "macos", "windows"]

[tool.xfc.requires]
"xfc.core" = ">=0.4,<1"

[tool.xfc.converter]
entry = "xfc_conv_demo.plugin:DemoConverter"

# ruff settings
[tool.ruff]
line-length = 100
"""


@pytest.fixture
def module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "xfc-conv-demo"
    (d / "src" / "xfc_conv_demo").mkdir(parents=True)
    (d / "src" / "xfc_conv_demo" / "__init__.py").write_text("")
    (d / "pyproject.toml").write_text(PYPROJECT)
    root = tmp_path / "root"
    (root / "state").mkdir(parents=True)
    (root / "state" / "installed.json").write_text(json.dumps({"schema": 1, "modules": {}}))
    monkeypatch.setenv("XFC_ROOT", str(root))
    monkeypatch.delenv("XFC_SNAPSHOT", raising=False)
    monkeypatch.setenv("XFC_DEVKIT_NONINTERACTIVE", "1")
    monkeypatch.setattr(edit, "_known_formats", lambda install: {})
    monkeypatch.chdir(d)
    return d


def xfc(module: Path) -> dict:
    return tomllib.loads((module / "pyproject.toml").read_text())["tool"]["xfc"]


def test_help() -> None:
    assert run([]) == 0


@pytest.mark.parametrize(
    ("kind", "name", "ok"),
    [
        ("converter", "pillow", True),
        ("converter", "image-magick", True),
        ("converter", "Pillow", False),
        ("converter", "a--b", False),
        ("entrypoint", "dev", False),
        ("converter", "dev", True),
    ],
)
def test_check_name(kind: str, name: str, ok: bool) -> None:
    assert (check_name(kind, name) is None) is ok


def test_toml_value() -> None:
    assert toml_value({"type": "int", "default": 90, "ok": True}) == (
        '{ type = "int", default = 90, ok = true }'
    )
    assert toml_value(['a"b', 1.5]) == '["a\\"b", 1.5]'


def test_insert_point_before_comment_of_next_table() -> None:
    at = _insert_point(PYPROJECT)
    assert PYPROJECT[at:].startswith("# ruff settings\n[tool.ruff]")


def test_add_format_conversion_setting(module: Path) -> None:
    assert (
        run(
            [
                "add",
                "format",
                "--id",
                "text/plain",
                "--label",
                "Text",
                "--category",
                "text",
                "--ext",
                "txt",
                "--magic",
                "0:efbbbf",
            ]
        )
        == 0
    )
    assert (
        run(
            [
                "add",
                "format",
                "--id",
                "text/x-shout",
                "--label",
                "Shout",
                "--category",
                "text",
                "--ext",
                "shout",
            ]
        )
        == 0
    )
    assert (
        run(
            [
                "add",
                "conversion",
                "--from",
                "text/plain",
                "--to",
                "text/x-shout",
                "--option",
                "exclaim:bool:true",
                "--cost",
                "2",
            ]
        )
        == 0
    )
    assert run(["add", "setting", "suffix", "--type", "str", "--default", "!"]) == 0
    assert run(["add", "setting", "times", "--type", "int", "--default", "2"]) == 0
    data = xfc(module)
    assert [f["id"] for f in data["formats"]] == ["text/plain", "text/x-shout"]
    assert data["formats"][0]["magic"] == [{"offset": 0, "hex": "efbbbf"}]
    conv = data["conversions"][0]
    assert conv["cost"] == 2 and conv["options"]["exclaim"]["default"] is True
    assert data["config"]["fields"]["suffix"]["default"] == "!"
    assert data["config"]["fields"]["times"]["default"] == 2
    assert (module / "pyproject.toml").read_text().rstrip().endswith("line-length = 100")


def test_internal_format_adds_requirement(module: Path) -> None:
    assert run(["add", "conversion", "--from", "xfc/raster", "--to", "image/x-demo"]) == 0
    assert xfc(module)["requires"]["fmt.raster"] == ">=1.0,<2"  # not installed in the test root


def test_invalid_edit_leaves_file_unchanged(module: Path) -> None:
    before = (module / "pyproject.toml").read_text()
    assert run(["add", "format", "--id", "xfc/demo", "--label", "x"]) == 1
    assert run(["add", "conversion", "--from", "not a format", "--to", "text/plain"]) == 1
    assert (module / "pyproject.toml").read_text() == before


def test_register_url(module: Path) -> None:
    url = github.register_url(Checkout(module))
    assert url.startswith("https://github.com/XFileConverter/xfc-registry/issues/new?")
    assert "id=conv.demo" in url and "repo=someone%2Fxfc-conv-demo" in url


def test_info(module: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["info"]) == 0
    out = capsys.readouterr().out
    assert "conv.demo 0.1.0 (converter)" in out and "not installed" in out


def test_outside_a_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XFC_ROOT", str(tmp_path))
    assert run(["info"]) == 1


@pytest.mark.parametrize("name", ["conv-pillow", "format-raster", "lib-image"])
def test_entry_names_that_look_like_other_kinds(name: str) -> None:
    assert check_name("entrypoint", name) is not None
    assert check_name("converter", name) is None


def test_core_requirement_follows_installed_core(monkeypatch: pytest.MonkeyPatch) -> None:
    import xfc_core

    monkeypatch.setattr(xfc_core, "__version__", "0.5.2")
    assert scaffold.core_requirement() == ">=0.5,<1"
    monkeypatch.setattr(xfc_core, "__version__", "1.2.0")
    assert scaffold.core_requirement() == ">=1.2,<2"
    monkeypatch.setattr(xfc_core, "__version__", "0+unknown")
    assert scaffold.core_requirement() == ">=1.0,<2"


def test_secret_setting_raises_core_floor(module: Path) -> None:
    assert run(["add", "setting", "token", "--type", "str", "--default", "", "--secret"]) == 0
    data = xfc(module)
    assert data["requires"]["xfc.core"] == ">=0.5,<1"
    assert data["config"]["fields"]["token"]["secret"] is True
    # already high enough: unchanged
    assert run(["add", "setting", "other", "--type", "str", "--default", "", "--secret"]) == 0
    assert xfc(module)["requires"]["xfc.core"] == ">=0.5,<1"


def test_secret_setting_keeps_higher_floor(module: Path) -> None:
    pyproject = module / "pyproject.toml"
    pyproject.write_text(pyproject.read_text().replace(">=0.4,<1", ">=0.6,<1"))
    assert run(["add", "setting", "token", "--type", "str", "--default", "", "--secret"]) == 0
    assert xfc(module)["requires"]["xfc.core"] == ">=0.6,<1"


def test_check_cost() -> None:
    assert edit._check_cost("2.5") is None
    assert edit._check_cost("abc") is not None
    assert edit._check_cost("0") is not None
    assert edit._check_cost("nan") is not None


def git(module: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=module, check=True, capture_output=True)


@pytest.fixture
def repo(module: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for who in ("AUTHOR", "COMMITTER"):  # CI runners have no git identity
        monkeypatch.setenv(f"GIT_{who}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "test@example.invalid")
    git(module, "init", "-q", "-b", "main")
    git(module, "add", "-A")
    git(module, "commit", "-q", "-m", "init")
    return module


@pytest.mark.parametrize("version", ["0.0.9", "0.1.0rc1"])
def test_release_refuses_lower_version(repo: Path, version: str) -> None:
    before = (repo / "pyproject.toml").read_text()
    assert run(["release", version, "--no-push"]) == 1
    assert (repo / "pyproject.toml").read_text() == before


def test_release_refuses_version_not_above_latest_tag(repo: Path) -> None:
    git(repo, "tag", "v0.3.0")
    assert run(["release", "0.2.0", "--no-push"]) == 1
    assert run(["release", "0.3.0", "--no-push"]) == 1


def test_release_rolls_back_untracked_lock(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # uv.lock exists but isn't tracked: `git checkout -- uv.lock` would fail; files must still
    # be restored
    (repo / "uv.lock").write_text("lock before\n")
    before = (repo / "pyproject.toml").read_text()

    def failing_run(cmd, cwd=None, **kw):  # type: ignore[no-untyped-def]
        (repo / "uv.lock").write_text("changed\n")
        raise github.DevkitError("uv lock failed")

    monkeypatch.setattr(github, "run", failing_run)
    monkeypatch.setattr(github.Install, "uv", "uv", raising=False)
    monkeypatch.setattr(github.Install, "python", Path("python"), raising=False)
    assert run(["release", "0.2.0", "--no-push"]) == 1
    assert (repo / "pyproject.toml").read_text() == before
    assert (repo / "uv.lock").read_text() == "lock before\n"


def test_release_rolls_back_on_interrupt(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = (repo / "pyproject.toml").read_text()

    def validate(module_dir: Path) -> list:
        if _read(repo) != before:  # the check after the version was written
            raise KeyboardInterrupt
        return []

    monkeypatch.setattr(github, "validate", validate)
    assert run(["release", "0.2.0", "--no-push"]) == 130
    assert (repo / "pyproject.toml").read_text() == before


def test_release_1_0(repo: Path) -> None:
    assert run(["release", "1.0.0", "--no-push"]) == 0
    assert tomllib.loads(_read(repo))["project"]["version"] == "1.0.0"


def _read(repo: Path) -> str:
    return (repo / "pyproject.toml").read_text()


def test_shared_modules_with_dependencies_get_a_venv(module: Path) -> None:
    from xfc_devkit.local import needs_venv

    pyproject = module / "pyproject.toml"
    assert needs_venv(Checkout(module))  # converter
    text = (
        pyproject.read_text().replace('"conv.demo"', '"lib.demo"').replace("converter", "library")
    )
    pyproject.write_text(text)
    assert not needs_venv(Checkout(module))
    pyproject.write_text(text.replace("dependencies = []", 'dependencies = ["pillow>=11"]'))
    assert needs_venv(Checkout(module))
