# xfc-devkit

Developer kit: create, check, test, debug, publish and release XFileConverter modules

| | |
|---|---|
| Module id | `entry.devkit` |
| Kind | entrypoint |
| Manifest | [`pyproject.toml`](pyproject.toml) → `[tool.xfc]` |

Part of [XFileConverter](https://github.com/XFileConverter). See
[xfc-docs](https://github.com/XFileConverter/xfc-docs) for the architecture and conventions.

## Using it

The devkit is a program of your XFileConverter installation, so it works with the same core,
Python, uv and module manager your users have. Install it once:

```sh
xfc-cli modules install entry.devkit
xfc-devkit doctor            # checks git, GitHub CLI, uv and prints how to put xfc-devkit on PATH
```

| Command | What it does |
|---|---|
| `new [KIND] [NAME]` | create a module repository from the template (asks for anything not given) |
| `add format` / `add conversion` / `add setting` | write manifest entries into `pyproject.toml`, validated |
| `info` | what the module declares, and whether it is linked here |
| `test [-- PYTEST ARGS]` | build `.venv` for the installation's Python, run pytest (with the conformance suite) |
| `check [--fix]` | manifest, ruff, `uv.lock`, imports in the real runtime: what CI checks |
| `link` / `unlink` | use the checkout in the installation instead of a released version |
| `try FILE -t EXT` | convert through the installation, with the route and progress shown |
| `debug FILE -t EXT [--pdb]` | run the module's conversion in one process (`breakpoint()` works) |
| `publish` | create the GitHub repository (GitHub CLI) and push |
| `release VERSION` | set the version, commit, tag and push; CI publishes the release |
| `register` | open the registry request form, filled in |
| `update-template` | apply template changes (`copier update`) |

Step-by-step guide: [Making a module](https://xfileconverter.github.io/xfc-docs/making-modules/).

## Development

With the [devkit](https://xfileconverter.github.io/xfc-docs/making-modules/) in an
XFileConverter installation (`xfc-cli modules install entry.devkit`):

```sh
xfc-devkit check     # manifest, lint, lock file
xfc-devkit test      # pytest in the module's environment
xfc-devkit try photo.png -t webp       # convert with this checkout in your installation
xfc-devkit debug photo.png -t webp     # the same, in one process (breakpoint() and pdb work)
```

Or directly with uv:

```sh
uv sync          # creates .venv with the dev dependencies
uv run pytest    # tests
uvx ruff check . && uvx ruff format .
```

## Releasing

Set `project.version` in `pyproject.toml`, commit, then push a matching tag `vX.Y.Z`.
CI builds and publishes the release (`xfc-devkit release X.Y.Z` does all of it).
Pre-releases (`X.Y.Zrc1`, `a1`, `b1`) are published on the beta channel.
