# devservices

Python CLI that manages Docker Compose and supervisor dependencies for Sentry services. User docs live in [README.md](README.md).

## Commands

Set up with `devenv sync`, or `mise run setup` where mise is installed. It runs `uv sync --locked` and installs the prek hooks. [mise.toml](mise.toml) pins uv. Without `mise activate`, prefix these commands with `mise exec --`.

- Test: `uv run --locked pytest -n4`. Tests marked `integration` call real GitHub.
- Lint, format, type check, and audit workflows: `uv run --locked prek run --all-files` (ruff, mypy, ty, shellcheck, workflow schemas, zizmor).

## Invariants

- `scripts/bump-version.sh` rewrites the version in `pyproject.toml` and the `devservices==<version>` line in [README.md](README.md). Keep that README line.
- `devenv/` is a copy of [getsentry/devenv `examples/mise/devenv/`](https://github.com/getsentry/devenv/tree/main/examples/mise/devenv), so devenv 1.40.0 and older also run `mise run setup`. Do not edit it. `pyproject.toml` excludes it from the package, because sentry-devenv installs its own `devenv/sync.py`.

## Where things live

- CLI entry point and subcommand registration: [devservices/main.py](devservices/main.py)
- One module per subcommand: [devservices/commands/](devservices/commands/)
- Config parsing and validation: [devservices/configs/service_config.py](devservices/configs/service_config.py)
- Paths, versions, and timeouts: [devservices/constants.py](devservices/constants.py)
- Release: the `Release` workflow in [.github/workflows/release.yml](.github/workflows/release.yml) runs craft with [.craft.yml](.craft.yml). [.github/workflows/build.yml](.github/workflows/build.yml) builds the wheel and sdist that craft publishes.
- Changes per version: [CHANGELOG.md](CHANGELOG.md)
