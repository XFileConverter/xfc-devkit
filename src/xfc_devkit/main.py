"""xfc-devkit: create, check, test, debug, publish and release XFileConverter modules.

Entry point, declared in pyproject.toml under [tool.xfc.entrypoint]. It runs inside an
XFileConverter installation (``XFC_ROOT``), so it uses that installation's core, Python, uv and
module manager: what you test is what users run.
"""

from __future__ import annotations

import argparse
import sys
import traceback
from collections.abc import Sequence

from xfc_core.errors import XfcError

from . import checks, edit, github, local, scaffold
from .env import Install
from .util import PROG, DevkitError, fail

EPILOG = """\
typical flow:
  xfc-devkit new converter NAME     create the repository
  xfc-devkit add format             declare formats, then: add conversion
  xfc-devkit test                   tests + conformance suite
  xfc-devkit try FILE -t EXT        convert through this installation
  xfc-devkit check                  what CI checks
  xfc-devkit publish                create the GitHub repository
  xfc-devkit release 0.1.0          tag a release (CI publishes it)
  xfc-devkit register               make it installable for everyone

guide: https://xfileconverter.github.io/xfc-docs/making-modules/
"""

COMMANDS = {
    "new": scaffold.cmd_new,
    "update-template": scaffold.cmd_update_template,
    "add": edit.cmd_add,
    "info": edit.cmd_info,
    "check": checks.cmd_check,
    "test": checks.cmd_test,
    "doctor": checks.cmd_doctor,
    "link": local.cmd_link,
    "unlink": local.cmd_unlink,
    "try": local.cmd_try,
    "debug": local.cmd_debug,
    "publish": github.cmd_publish,
    "release": github.cmd_release,
    "register": github.cmd_register,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Create, check, test, debug, publish and release XFileConverter modules.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    scaffold.add_parsers(sub)
    edit.add_parsers(sub)
    checks.add_parsers(sub)
    local.add_parsers(sub)
    github.add_parsers(sub)
    return parser


def run(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    try:
        return COMMANDS[args.command](Install(), args)
    except DevkitError as e:
        fail(str(e))
        return 1
    except XfcError as e:
        fail(str(e))
        return 1
    except KeyboardInterrupt:
        print(f"{PROG}: interrupted", file=sys.stderr)
        return 130
    except Exception:
        if args.command != "debug":
            raise
        # an exception from the module being debugged: show it, it's not a devkit crash
        traceback.print_exc()
        return 1
