"""Using a checkout in this installation: ``link``, ``unlink``, ``try`` and ``debug``."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path
from typing import Any

from xfc_core.errors import XfcError

from .checks import sync
from .env import SHARED_KINDS, Checkout, Install
from .util import DevkitError, confirm, dim, ok, warn


def add_parsers(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    p = sub.add_parser(
        "link",
        help="use this checkout in the installation instead of a released version",
        description="Builds the module's .venv and links the checkout into this installation: "
        "every program of the installation (xfc-cli, …) then uses your code. Undo with unlink.",
    )
    p.add_argument("--path", help="module checkout (default: the current directory)")
    p.add_argument("--no-sync", action="store_true", help="don't rebuild .venv")

    p = sub.add_parser("unlink", help="stop using the checkout (the released version returns)")
    p.add_argument("--path", help="module checkout (default: the current directory)")
    p.add_argument("module", nargs="?", help="module id (default: the checkout's)")

    for name, text in (
        ("try", "convert a file through the installation with this checkout linked"),
        ("debug", "run this module's conversion in one process (breakpoint() and pdb work)"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("input", type=Path, help="file to convert")
        p.add_argument("-t", "--to", required=True, help="target format: extension or MIME type")
        p.add_argument("-o", "--output", type=Path, help="output file or directory")
        p.add_argument("-f", "--from", dest="source", help="source format, if detection fails")
        p.add_argument(
            "-O",
            "--option",
            action="append",
            default=[],
            metavar="KEY=VALUE",
            help="conversion option (repeatable)",
        )
        p.add_argument("--overwrite", action="store_true", help="replace an existing output")
        p.add_argument("--path", help="module checkout (default: the current directory)")
        if name == "try":
            p.add_argument(
                "--only", action="store_true", help="use no other converter module on the route"
            )
            p.add_argument("-v", "--verbose", action="store_true", help="show the workers' log")
        else:
            p.add_argument(
                "--pdb", action="store_true", help="open the debugger where an exception happens"
            )


# ---- link ----------------------------------------------------------------------------------


def is_linked(install: Install, checkout: Checkout) -> bool:
    rec = install.installed().get(checkout.module_id)
    return bool(rec and rec.is_link and rec.dir.resolve() == checkout.dir.resolve())


def ensure_requirements(install: Install, checkout: Checkout) -> None:
    """Install the modules the checkout requires but the installation lacks."""
    installed = install.installed()
    missing = [m for m in checkout.manifest().requires if m not in installed]
    if not missing:
        return
    warn(f"this installation lacks {', '.join(missing)}, which the module requires")
    if confirm(f"Install {', '.join(missing)} from the registry?", default=True):
        install.manager().install(missing)
        ok(f"installed {', '.join(missing)}")
    else:
        raise DevkitError("the module can't run without its requirements")


def needs_venv(checkout: Checkout) -> bool:
    """Converters and entry points always run in their own .venv; format and library modules
    only need one for Python dependencies of their own (core puts it on the path of the
    modules that require them)."""
    deps = checkout.data().get("project", {}).get("dependencies")
    return checkout.kind not in SHARED_KINDS or bool(deps)


def link(install: Install, checkout: Checkout, *, no_sync: bool = False) -> None:
    if checkout.kind in ("core", "manager"):
        raise DevkitError("core and manager checkouts are linked with xfc-dev's dev root")
    ensure_requirements(install, checkout)
    if not no_sync and needs_venv(checkout):
        sync(install, checkout)
    rec = install.installed().get(checkout.module_id)
    ref = install.manager().link(checkout.dir)
    ok(f"linked {ref} → {checkout.dir}")
    if rec is not None and not rec.is_link:
        print(dim(f"  (version {rec.version} comes back with: xfc-devkit unlink)"))
    from .checks import import_check

    if not import_check(install, checkout):
        warn("its declared code doesn't import yet (see above)")


def cmd_link(install: Install, args: argparse.Namespace) -> int:
    link(install, Checkout.find(args.path), no_sync=args.no_sync)
    return 0


def cmd_unlink(install: Install, args: argparse.Namespace) -> int:
    module_id = args.module or Checkout.find(args.path).module_id
    restored = install.manager().unlink(module_id)
    ok(f"unlinked {module_id}" + (f"; version {restored} is active again" if restored else ""))
    return 0


def _ensure_linked(install: Install, checkout: Checkout) -> None:
    if is_linked(install, checkout):
        return
    print(dim(f"linking {checkout.module_id} to this checkout first (undo: xfc-devkit unlink)"))
    link(install, checkout)


def _parse_options(items: list[str]) -> dict[str, str]:
    out = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise DevkitError(f"option {item!r} is not KEY=VALUE")
        out[key.strip()] = value
    return out


# ---- try -----------------------------------------------------------------------------------


def cmd_try(install: Install, args: argparse.Namespace) -> int:
    from xfc_core.engine import Engine, ProgressEvent
    from xfc_core.state import Snapshot

    checkout = Checkout.find(args.path)
    _ensure_linked(install, checkout)
    if args.verbose:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter(dim("%(levelname)s %(name)s: %(message)s")))
        logging.getLogger().addHandler(handler)
        logging.getLogger().setLevel(logging.DEBUG)

    def progress(e: ProgressEvent) -> None:
        pct = f"{e.fraction * 100:5.1f}%" if e.fraction is not None else "  ... "
        print(dim(f"  step {e.step + 1}/{e.steps} {pct} [{e.module}] {e.message or ''}"))

    # the installed state now, not the snapshot taken when the devkit started
    with Engine(install.root, Snapshot.from_installed(install.root)) as engine:
        src = args.input.absolute()
        detection = engine.detect(src, args.source)
        print(f"input   {src} ({detection.format})")
        target = engine.catalog.find(args.to).id
        exclude: list[str] = []
        if args.only:
            exclude = [
                m.id
                for m in engine.modules
                if m.manifest.kind == "converter" and m.id != checkout.module_id
            ]
        route = engine.plan(detection.format, target, exclude=exclude)
        print(f"route   {route}")
        if checkout.module_id not in route.modules:
            warn(f"{checkout.module_id} is not on this route (--only forces it)")
        started = time.monotonic()
        try:
            report = engine.convert(
                src,
                target,
                args.output,
                source=args.source,
                options=_parse_options(args.option),
                overwrite=args.overwrite,
                exclude=exclude,
                on_progress=progress,
            )
        except XfcError as e:
            log = install.root.logs_dir / "entry.devkit.log"
            raise DevkitError(f"{e}\n  worker output: {log} (or run again with -v)") from None
    for w in report.warnings:
        warn(w)
    for out in report.outputs:
        ok(f"{out} ({out.stat().st_size:,} bytes)")
    print(dim(f"  {time.monotonic() - started:.2f} s"))
    return 0


# ---- debug ---------------------------------------------------------------------------------


class _PrintChannel:
    """Stands in for the worker's protocol channel: prints progress messages."""

    def send(self, msg: dict[str, Any]) -> None:
        if msg.get("type") == "progress":
            f = msg.get("fraction")
            pct = f"{f * 100:5.1f}%" if f is not None else "  ... "
            print(dim(f"  step {msg.get('step', 0) + 1} {pct} {msg.get('message') or ''}"))


def cmd_debug(install: Install, args: argparse.Namespace) -> int:
    """Run the module's own steps in this process, the way a worker would, so breakpoints,
    pdb and print() work. Only routes that this module handles alone can be debugged here."""
    from xfc_core import boot
    from xfc_core.context import ModuleContext
    from xfc_core.detect import detect
    from xfc_core.modules import ModuleSet
    from xfc_core.state import Snapshot
    from xfc_core.worker import Worker

    checkout = Checkout.find(args.path)
    if checkout.kind != "converter":
        raise DevkitError("debug runs converters; link other kinds and start a program instead")
    _ensure_linked(install, checkout)
    modules = ModuleSet.load(Snapshot.from_installed(install.root))
    module = modules.get(checkout.module_id)
    manifest = module.manifest
    catalog = modules.catalog
    src = args.input.absolute()
    detection = detect(src, catalog, args.source)
    target = catalog.find(args.to)
    if target.internal:
        raise DevkitError(f"{target.id} is internal; convert to a file format")
    others = [m.id for m in modules if m.manifest.kind == "converter" and m.id != manifest.id]
    route = modules.graph.plan(detection.format, target.id, exclude=others)
    print(f"input   {src} ({detection.format})")
    print(f"route   {route}")

    dest = args.output
    ext = target.extensions[0] if target.extensions else "out"
    if dest is None or dest.is_dir():
        dest = (dest or src.parent) / f"{src.stem}.{ext}"
    dest = dest.resolve()
    if dest.exists() and not args.overwrite:
        raise DevkitError(f"{dest} exists (use --overwrite)")
    options = _parse_options(args.option)
    steps = []
    for i, s in enumerate(route.steps):
        parsed = {k: s.options.parse(k, v) for k, v in options.items() if k in s.options}
        last = i == len(route.steps) - 1
        steps.append(
            {
                "source": s.source,
                "target": s.target,
                "conversion": s.conversion,
                "options": parsed,
                "output": str(dest) if last else None,
            }
        )
    unused = [k for k in options if not any(k in s.options for s in route.steps)]
    if unused:
        raise DevkitError(f"no step accepts option(s): {', '.join(unused)}")

    boot.setup_paths(module, modules)
    ctx = ModuleContext(install.root, manifest, boot._migrate_hook(manifest.package))
    format_api = {f.id: f.api for f in catalog if f.internal and f.api}
    worker = Worker(ctx, manifest, _PrintChannel(), format_api)  # type: ignore[arg-type]
    work = install.root.cache_dir("entry.devkit") / "debug"
    msg = {
        "id": "debug",
        "steps": steps,
        "input": {"path": str(src)},
        "output_dir": str(dest.parent),
        "workdir": str(work / "work"),
        "object_dir": str(work / "object"),
        "transport": "file",
    }
    logging.basicConfig(level=logging.DEBUG, stream=sys.stderr, force=True)
    availability = worker.converter().probe()
    if not availability.ok:
        warn(f"probe() says the module is unavailable: {availability.reason}")
    started = time.monotonic()
    try:
        reply = worker._execute(msg)
    except Exception:
        if args.pdb:
            import pdb

            pdb.post_mortem(sys.exc_info()[2])
        raise
    for w in reply.get("warnings", []):
        warn(w)
    for out in reply.get("outputs", []):
        p = Path(out)
        ok(f"{p} ({p.stat().st_size:,} bytes)")
    print(dim(f"  {time.monotonic() - started:.2f} s"))
    return 0
