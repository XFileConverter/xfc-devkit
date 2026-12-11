# xfc-devkit

Developer kit: create, check, test, debug, publish and release XFileConverter modules

| | |
|---|---|
| Module id | `entry.devkit` |
| Kind | entrypoint |
| Manifest | [`pyproject.toml`](pyproject.toml) → `[tool.xfc]` |

Part of [XFileConverter](https://github.com/XFileConverter). See
[xfc-docs](https://github.com/XFileConverter/xfc-docs) for the architecture and conventions.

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
