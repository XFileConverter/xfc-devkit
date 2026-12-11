import importlib
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def manifest() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as f:
        return tomllib.load(f)


def test_identity() -> None:
    xfc = manifest()["tool"]["xfc"]
    assert xfc["id"] == "entry.devkit"
    assert xfc["kind"] == "entrypoint"


def test_package_imports() -> None:
    importlib.import_module("xfc_devkit")


def test_runs() -> None:
    from xfc_devkit.main import run

    assert run([]) == 0
