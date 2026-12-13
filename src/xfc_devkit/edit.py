"""``add format | conversion | setting`` (write manifest entries) and ``info``.

Entries are inserted as text, so comments and layout of pyproject.toml stay as they are. After
every edit the manifest is validated with the installation's core; on errors the file is put
back.
"""

from __future__ import annotations

import argparse
import math
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from xfc_core.errors import VersionError
from xfc_core.manifest import (
    EXT_RE,
    FIELD_NAME_RE,
    INTERNAL_RE,
    MAGIC_RE,
    MIME_RE,
    format_module_id,
    validate,
)
from xfc_core.versions import SpecifierSet, Version

from .env import Checkout, Install
from .util import DevkitError, ask, confirm, dim, interactive, ok, split_list, table, warn

SECRET_CORE = "0.5"  # ModuleContext.secret() appeared in core 0.5
FIELD_TYPES = ("str", "int", "float", "bool", "enum", "path")
CATEGORIES = ("image", "audio", "video", "document", "archive", "data", "text", "font", "other")


def add_parsers(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    p = sub.add_parser(
        "add",
        help="add a format, conversion or setting to pyproject.toml",
        description="Adds an entry to the manifest ([tool.xfc] in pyproject.toml), asking for "
        "anything not given as an option, then validates it.",
    )
    p.add_argument("--path", help="module checkout (default: the current directory)")
    what = p.add_subparsers(dest="what", metavar="WHAT", required=True)

    f = what.add_parser("format", help="declare a file format ([[tool.xfc.formats]])")
    f.add_argument("--id", help="MIME type, e.g. image/png (or xfc/<name> in a format module)")
    f.add_argument("--label", help="human name, e.g. 'PNG image'")
    f.add_argument("--category", help=f"one of {', '.join(CATEGORIES)}")
    f.add_argument("--ext", action="append", help="file extension without dot (repeatable)")
    f.add_argument(
        "--magic",
        action="append",
        metavar="OFFSET:HEX",
        help="signature, e.g. 0:89504e47 ('??' = any byte; repeatable: alternatives)",
    )
    f.add_argument("--alias", action="append", help="other MIME types for it (repeatable)")

    c = what.add_parser("conversion", help="declare a conversion ([[tool.xfc.conversions]])")
    c.add_argument("--from", dest="sources", action="append", help="source format (repeatable)")
    c.add_argument("--to", dest="targets", action="append", help="target format (repeatable)")
    c.add_argument("--cost", type=float, help="relative cost, > 0 (default 1)")
    c.add_argument(
        "--option",
        action="append",
        metavar="NAME:TYPE[:DEFAULT]",
        help="per-job option, e.g. quality:int:90 (repeatable)",
    )

    s = what.add_parser("setting", help="declare a persistent setting ([tool.xfc.config])")
    s.add_argument("name", nargs="?", help="snake_case name")
    s.add_argument("--type", choices=FIELD_TYPES)
    s.add_argument("--default")
    s.add_argument("--label")
    s.add_argument("--help-text", dest="help_text")
    s.add_argument("--secret", action="store_true", help="a token: stored via secret:NAME")

    i = sub.add_parser("info", help="what this module declares, and its state here")
    i.add_argument("--path", help="module checkout (default: the current directory)")


# ---- TOML text ------------------------------------------------------------------------------


def toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise DevkitError("numbers must be finite")
        return repr(v)
    if isinstance(v, str):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    if isinstance(v, Mapping):
        return "{ " + ", ".join(f"{toml_key(k)} = {toml_value(x)}" for k, x in v.items()) + " }"
    raise DevkitError(f"can't write {type(v).__name__} to TOML")


def toml_key(k: str) -> str:
    return k if re.match(r"^[A-Za-z0-9_-]+$", k) else toml_value(k)


def _insert_point(text: str) -> int:
    """Where new [tool.xfc…] tables go: before the first table after the manifest (usually
    [tool.ruff]), else at the end."""
    lines = text.splitlines(keepends=True)
    seen_xfc = False
    pos = 0
    for line in lines:
        header = re.match(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?", line)
        if header:
            name = header.group(1).strip('"')
            if name == "tool.xfc" or name.startswith("tool.xfc."):
                seen_xfc = True
            elif seen_xfc:
                # put it before the comment block that introduces this table, if any
                back = pos
                while back > 0:
                    prev_start = text.rfind("\n", 0, back - 1) + 1
                    prev = text[prev_start : back - 1] if back > 0 else ""
                    if prev.startswith("#"):
                        back = prev_start
                    else:
                        break
                return back
        pos += len(line)
    return len(text)


class ManifestEditor:
    def __init__(self, checkout: Checkout) -> None:
        self.checkout = checkout
        self.path = checkout.pyproject
        self.original = self.path.read_text(encoding="utf-8")
        self.text = self.original

    def append_tables(self, block: str) -> None:
        at = _insert_point(self.text)
        before, after = self.text[:at], self.text[at:]
        if before and not before.endswith("\n"):
            before += "\n"
        sep = "" if before.endswith("\n\n") or not before else "\n"
        self.text = before + sep + block.rstrip("\n") + "\n" + ("\n" + after if after else "")

    def add_requirement(self, module_id: str, spec: str) -> bool:
        data = self.checkout.data()
        if module_id in data.get("tool", {}).get("xfc", {}).get("requires", {}):
            return False
        line = f'"{module_id}" = "{spec}"\n'
        m = re.search(r"(?m)^\[tool\.xfc\.requires\][^\n]*\n", self.text)
        if m:
            end = m.end()
            # after the last key line of that table
            while True:
                nxt = re.match(r'[ \t]*"?[A-Za-z0-9_.-]+"?\s*=[^\n]*\n', self.text[end:])
                if not nxt:
                    break
                end += nxt.end()
            self.text = self.text[:end] + line + self.text[end:]
        else:
            self.append_tables("[tool.xfc.requires]\n" + line)
        return True

    def insert_in_table(self, header: str, line: str) -> bool:
        """Add ``line`` at the end of the existing table ``[header]``; False if there is none."""
        m = re.search(rf"(?m)^\[{re.escape(header)}\][^\n]*\n", self.text)
        if not m:
            return False
        end = m.end()
        while True:
            nxt = re.match(r"[ \t]*(?:[A-Za-z0-9_\"-][^\n]*=|#)[^\n]*\n", self.text[end:])
            if not nxt:
                break
            end += nxt.end()
        self.text = self.text[:end] + line + "\n" + self.text[end:]
        return True

    def raise_core_floor(self, floor: str) -> str | None:
        """Make the xfc.core requirement exclude versions below ``floor`` (MAJOR.MINOR); keeps
        its other clauses. Returns the new specifier, or None if it already did."""
        requires = self.checkout.xfc.get("requires", {})
        spec = str(requires.get("xfc.core", ""))
        low = Version.parse(f"{floor}.0")
        clauses = [c.strip() for c in spec.split(",") if c.strip()]
        kept, has_floor = [], False
        for c in clauses:
            m = re.match(r"^(>=|>|~=|==)\s*([0-9.]+)(?:\.\*)?$", c)
            if m:
                parts = (m.group(2).split(".") + ["0", "0"])[:3]
                try:
                    bound = Version.parse(".".join(str(int(x)) for x in parts))
                except (VersionError, ValueError):
                    bound = None
                if bound is not None and bound >= low:
                    has_floor = True
                elif m.group(1) in (">=", ">"):
                    continue  # a lower floor: replaced below
            kept.append(c)
        if has_floor:
            return None
        new_spec = ",".join([f">={floor}", *(c for c in kept if not c.startswith(("==", "~=")))])
        from xfc_core import __version__ as core_version

        if not SpecifierSet(new_spec).contains(core_version, prereleases=True):
            raise DevkitError(
                f'the module needs core {floor} or later, but "xfc.core" = "{spec}" excludes it '
                f"(this installation has core {core_version}): widen it first"
            )
        line = f'"xfc.core" = {toml_value(new_spec)}'
        self.text, n = re.subn(
            r'(?m)^[ \t]*"?xfc\.core"?[ \t]*=[^\n]*$', lambda _m: line, self.text, count=1
        )
        if n == 0 and not self.add_requirement("xfc.core", new_spec):
            return None
        return new_spec

    def save(self) -> None:
        self.path.write_text(self.text, encoding="utf-8")
        problems = validate(self.checkout.dir)
        errors = [p for p in problems if p.level == "error"]
        if errors:
            self.path.write_text(self.original, encoding="utf-8")
            raise DevkitError(
                "the change would make the manifest invalid; pyproject.toml is unchanged:\n"
                + "\n".join(f"  {p}" for p in errors)
            )
        for p in problems:
            print(f"  {p}")


# ---- add format ----------------------------------------------------------------------------


def _known_formats(install: Install) -> dict[str, dict[str, Any]]:
    """Formats known in this installation and in the registry: {id: {label, extensions…}}."""
    known: dict[str, dict[str, Any]] = {}
    try:
        from xfc_core.modules import ModuleSet
        from xfc_core.state import Snapshot

        for f in ModuleSet.load(Snapshot.from_installed(install.root)).catalog:
            known[f.id] = {"label": f.label, "extensions": list(f.extensions)}
    except Exception:  # noqa: BLE001 - suggestions only
        pass
    try:
        for fid, f in install.manager().catalog().formats.items():
            known.setdefault(fid, {"label": f.get("label"), "extensions": f.get("extensions", [])})
    except Exception:  # noqa: BLE001 - offline: suggestions only
        pass
    return known


def _check_mime(kind: str, module_id: str):  # type: ignore[no-untyped-def]
    def check(v: str) -> str | None:
        if INTERNAL_RE.match(v):
            if kind != "format":
                return "internal formats (xfc/…) are declared by format modules"
            own = "xfc/" + module_id.split(".", 1)[1]
            if v != own:
                return f"this format module defines {own}"
            return None
        if not MIME_RE.match(v):
            return "use a lowercase MIME type like image/png or application/x-foo"
        return None

    return check


def cmd_add_format(install: Install, checkout: Checkout, args: argparse.Namespace) -> int:
    kind, module_id = checkout.kind, checkout.module_id
    known = _known_formats(install)
    by_ext: dict[str, str] = {}
    for fid, f in known.items():
        for e in f.get("extensions") or []:
            by_ext.setdefault(e, fid)
    fid = args.id
    if fid is None:
        hint = "MIME type, e.g. image/png; or just an extension to look it up"
        fid = ask(f"Format id ({hint})")
        if "/" not in fid and fid.lstrip(".").lower() in by_ext:
            found = by_ext[fid.lstrip(".").lower()]
            print(f"  {fid} is {found} ({known[found].get('label') or 'no label'})")
            fid = found
    fid = fid.strip().lower()
    problem = _check_mime(kind, module_id)(fid)
    if problem:
        raise DevkitError(f"{fid}: {problem}")
    existing = {f.id for f in checkout.manifest().formats}
    if fid in existing:
        raise DevkitError(f"{fid} is already declared in this module")
    internal = bool(INTERNAL_RE.match(fid))
    if fid in known and not internal:
        print(
            dim(
                f"  {fid} is already declared elsewhere; declarations are merged, so repeat only "
                "what you know (extensions, signature)."
            )
        )
    entry: dict[str, Any] = {"id": fid}
    default_label = (known.get(fid) or {}).get("label") or ""
    entry["label"] = args.label or ask("Label", default_label or None)
    if internal:
        entry["internal"] = True
        entry["version"] = 1
        package = checkout.manifest().package
        cls = "".join(p.capitalize() for p in module_id.split(".", 1)[1].split("-"))
        entry["api"] = ask("API class (package.module:Class)", f"{package}.api:{cls}")
    else:
        category = args.category or ask("Category", "other", choices=CATEGORIES, allow_empty=False)
        entry["category"] = category
        exts = args.ext
        if exts is None:
            default_ext = ",".join((known.get(fid) or {}).get("extensions") or []) or None
            exts = split_list(ask("Extensions (comma-separated, no dots)", default_ext))
        exts = [e.lstrip(".").lower() for e in exts]
        bad = [e for e in exts if not EXT_RE.match(e)]
        if bad:
            raise DevkitError(f"not valid extensions: {', '.join(bad)}")
        entry["extensions"] = exts
        magic = args.magic
        if magic is None and interactive():
            print(
                dim(
                    "  A signature lets XFileConverter recognize files by content: the bytes at "
                    "an offset, in hex ('??' = any byte). Leave empty if the format has none."
                )
            )
            magic = split_list(ask("Signature(s) OFFSET:HEX, e.g. 0:89504e47", allow_empty=True))
        sigs = []
        for m in magic or []:
            off, sep, hexs = m.partition(":")
            if not sep or not off.isdigit() or not MAGIC_RE.match(hexs):
                raise DevkitError(f"{m!r}: use OFFSET:HEX, e.g. 0:89504e47")
            sigs.append({"offset": int(off), "hex": hexs.lower()})
        if sigs:
            entry["magic"] = sigs
        if args.alias:
            entry["aliases"] = [a.lower() for a in args.alias]

    editor = ManifestEditor(checkout)
    editor.append_tables(
        "[[tool.xfc.formats]]\n" + "".join(f"{k} = {toml_value(v)}\n" for k, v in entry.items())
    )
    editor.save()
    ok(f"declared {fid}")
    if internal:
        print(f"Now write {entry['api']} (see the docs: Reference → Format modules).")
    return 0


# ---- add conversion ------------------------------------------------------------------------


def _parse_option(text: str) -> tuple[str, dict[str, Any]]:
    name, _, rest = text.partition(":")
    typ, _, default = rest.partition(":")
    typ = typ or "str"
    if not FIELD_NAME_RE.match(name):
        raise DevkitError(f"option name {name!r}: use snake_case")
    if typ not in FIELD_TYPES:
        raise DevkitError(f"option type {typ!r}: one of {', '.join(FIELD_TYPES)}")
    spec: dict[str, Any] = {"type": typ}
    if default:
        spec["default"] = _typed(typ, default)
    spec["label"] = name.replace("_", " ").capitalize()
    return name, spec


def _typed(typ: str, text: str) -> Any:
    try:
        if typ == "int":
            return int(text)
        if typ == "float":
            return float(text)
        if typ == "bool":
            if text.lower() not in ("true", "false", "yes", "no", "1", "0"):
                raise ValueError(text)
            return text.lower() in ("true", "yes", "1")
    except ValueError:
        raise DevkitError(f"{text!r} is not a valid {typ}") from None
    return text


def _ask_field(name: str | None = None, *, setting: bool = False) -> tuple[str, dict[str, Any]]:
    what = "Setting" if setting else "Option"
    name = name or ask(
        f"{what} name (snake_case)",
        check=lambda v: None if FIELD_NAME_RE.match(v) else "use snake_case, e.g. quality",
    )
    typ = ask("Type", "str", choices=FIELD_TYPES)
    spec: dict[str, Any] = {"type": typ}
    if typ == "enum":
        spec["choices"] = split_list(ask("Choices (comma-separated)"))
    default = ask("Default", spec.get("choices", [None])[0] if typ == "enum" else None)
    spec["default"] = _typed(typ, default)
    if typ in ("int", "float"):
        lo = ask("Minimum (empty: none)", allow_empty=True)
        hi = ask("Maximum (empty: none)", allow_empty=True)
        if lo:
            spec["min"] = _typed(typ, lo)
        if hi:
            spec["max"] = _typed(typ, hi)
    label = ask("Label shown to users", name.replace("_", " ").capitalize())
    spec["label"] = label
    help_text = ask("Help text (empty: none)", allow_empty=True)
    if help_text:
        spec["help"] = help_text
    return name, spec


def _check_cost(text: str) -> str | None:
    try:
        cost = float(text)
    except ValueError:
        return "enter a number, e.g. 1 or 2.5"
    if not math.isfinite(cost) or cost <= 0:
        return "the cost must be a number > 0"
    return None


def requirement_for(install: Install, module_id: str) -> str:
    """The range to require a shared module with: from the installed version's minor up to the
    next major version (``>=1.2,<2``); ``>=1.0,<2`` when it isn't installed."""
    rec = install.installed().get(module_id)
    try:
        v = Version.parse(rec.version) if rec is not None else None
    except VersionError:
        v = None
    if v is None:
        return ">=1.0,<2"
    return f">={v.major}.{v.minor},<{v.major + 1}"


def cmd_add_conversion(install: Install, checkout: Checkout, args: argparse.Namespace) -> int:
    if checkout.kind != "converter":
        raise DevkitError("only converter modules declare conversions")
    manifest = checkout.manifest()
    own = [f.id for f in manifest.formats]
    if own and interactive() and not (args.sources and args.targets):
        print("Formats declared here: " + ", ".join(own))
    sources = args.sources or split_list(ask("From format(s) (comma-separated ids)"))
    targets = args.targets or split_list(ask("To format(s) (comma-separated ids)"))
    for fid in [*sources, *targets]:
        if not (MIME_RE.match(fid) or INTERNAL_RE.match(fid)):
            raise DevkitError(f"{fid!r} is not a format id (MIME type or xfc/<name>)")
    entry: dict[str, Any] = {"from": sources, "to": targets}
    cost = args.cost
    if cost is None and interactive():
        cost = float(ask("Cost (relative effort/quality loss; > 0)", "1", check=_check_cost))
    if cost is not None and cost != 1:
        if cost <= 0:
            raise DevkitError("cost must be > 0")
        entry["cost"] = int(cost) if float(cost).is_integer() else cost
    options: dict[str, dict[str, Any]] = {}
    for text in args.option or []:
        name, spec = _parse_option(text)
        options[name] = spec
    if args.option is None and interactive():
        while confirm("Add a per-job option (like quality)?"):
            name, spec = _ask_field()
            options[name] = spec

    editor = ManifestEditor(checkout)
    added: dict[str, str] = {}
    for fid in [*sources, *targets]:
        mid = format_module_id(fid) if INTERNAL_RE.match(fid) else None
        spec = requirement_for(install, mid) if mid else ""
        if mid and editor.add_requirement(mid, spec):
            added[mid] = spec
    block = "[[tool.xfc.conversions]]\n" + "".join(
        f"{k} = {toml_value(v)}\n" for k, v in entry.items()
    )
    if options:
        block += "[tool.xfc.conversions.options]\n" + "".join(
            f"{k} = {toml_value(v)}\n" for k, v in options.items()
        )
    editor.append_tables(block)
    editor.save()
    ok(f"declared {', '.join(sources)} → {', '.join(targets)}")
    for mid, spec in added.items():
        ok(f"required {mid} ({spec}) in [tool.xfc.requires]")
    encoded = [f for f in sources if INTERNAL_RE.match(f)]
    if encoded and any(not INTERNAL_RE.match(t) for t in targets):
        print(
            dim(
                "  To test it, give the conformance suite input objects: "
                f"conformance_tests(objects={{{encoded[0]!r}: factory}}) in "
                "tests/test_conformance.py (see Reference → Testing)."
            )
        )
    undeclared = [
        f for f in [*sources, *targets] if f not in own and f not in _known_formats(install)
    ]
    if undeclared:
        warn(f"not declared by any module yet: {', '.join(undeclared)} (xfc-devkit add format)")
    return 0


# ---- add setting ---------------------------------------------------------------------------


def cmd_add_setting(install: Install, checkout: Checkout, args: argparse.Namespace) -> int:
    if args.name and args.type:
        name = args.name
        if not FIELD_NAME_RE.match(name):
            raise DevkitError(f"{name!r}: use snake_case")
        spec: dict[str, Any] = {"type": args.type}
        if args.default is not None:
            spec["default"] = _typed(args.type, args.default)
        spec["label"] = args.label or name.replace("_", " ").capitalize()
        if args.help_text:
            spec["help"] = args.help_text
    else:
        name, spec = _ask_field(args.name, setting=True)
    if args.secret:
        spec["secret"] = True
    config = checkout.xfc.get("config") or {}
    if name in (config.get("fields") or {}):
        raise DevkitError(f"setting {name!r} already exists")
    editor = ManifestEditor(checkout)
    line = f"{name} = {toml_value(spec)}"
    if not editor.insert_in_table("tool.xfc.config.fields", line):
        if config:
            editor.append_tables(f"[tool.xfc.config.fields]\n{line}\n")
        else:
            editor.append_tables(
                f"[tool.xfc.config]\nschema-version = 1\n\n[tool.xfc.config.fields]\n{line}\n"
            )
    raised = editor.raise_core_floor(SECRET_CORE) if spec.get("secret") else None
    editor.save()
    if raised:
        ok(f'required "xfc.core" = "{raised}" (ctx.secret needs core {SECRET_CORE} or later)')
    if spec.get("secret"):
        ok(f"added secret setting {name}; read it as self.ctx.secret({name!r})")
        print(dim("  Users store a reference, e.g. secret:NAME (xfc-cli modules secret set NAME)"))
    else:
        ok(f"added setting {name}; read it as self.ctx.config[{name!r}]")
    print(dim(f"  Users change it with: xfc-cli config set {checkout.module_id} {name} VALUE"))
    return 0


def cmd_add(install: Install, args: argparse.Namespace) -> int:
    checkout = Checkout.find(args.path)
    return {
        "format": cmd_add_format,
        "conversion": cmd_add_conversion,
        "setting": cmd_add_setting,
    }[args.what](install, checkout, args)


# ---- info ----------------------------------------------------------------------------------


def cmd_info(install: Install, args: argparse.Namespace) -> int:
    checkout = Checkout.find(args.path)
    m = checkout.manifest()
    print(f"{m.id} {m.version} ({m.kind}) — {checkout.dir}")
    rows = [("repository", checkout.github_repo() or "(not on GitHub yet)")]
    rows.append(("requires", ", ".join(f"{k} {v}" for k, v in m.requires.items()) or "-"))
    rows.append(("platforms", ", ".join(m.platforms)))
    if m.dependencies:
        rows.append(("python deps", ", ".join(m.dependencies)))
    if m.converter_entry:
        rows.append(("converter", m.converter_entry))
    if m.entrypoint is not None:
        rows.append(("launcher", f"{m.entrypoint.launcher} → {m.entrypoint.target}"))
    rec = install.installed().get(m.id)
    if rec is None:
        state = "not installed (xfc-devkit link)"
    elif rec.is_link:
        linked = rec.dir
        same = linked.resolve() == checkout.dir.resolve()
        state = f"linked to {'this checkout' if same else linked}"
    else:
        state = f"version {rec.version} installed (xfc-devkit link uses this checkout instead)"
    rows.append(("in this install", state))
    table([(k + ":", v) for k, v in rows])
    if m.formats:
        print("\nFormats:")
        table(
            [
                (
                    f.id,
                    f.label or "",
                    ",".join(f.extensions) or ("internal" if f.internal else ""),
                )
                for f in m.formats
            ],
            "  ",
        )
    if m.conversions:
        print("\nConversions:")
        for c in m.conversions:
            opts = ", ".join(c.options.fields) if c.options.fields else ""
            line = f"  {', '.join(c.sources)} → {', '.join(c.targets)}  cost {c.cost:g}"
            print(line + (f"  options: {opts}" if opts else ""))
    if m.config is not None and m.config.fields:
        print("\nSettings:")
        for name, fld in m.config.fields.fields.items():
            print(f"  {name} ({fld.type}) default {fld.default!r}")
    return 0


def relative(p: Path) -> str:
    try:
        return str(p.relative_to(Path.cwd()))
    except ValueError:
        return str(p)
