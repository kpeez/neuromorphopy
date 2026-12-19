# neuromorphopy

CLI and Python library for downloading neuron morphologies from NeuroMorpho.org, published to PyPI. Do not create a `CLAUDE.md` file.

## Checks and CI

- Run `just check`, `just test`, and `just docs-test` before opening or updating a PR.
- `just check` is non-mutating (`ruff format --check`, `ruff check .`, `ty check .`). Run `just fix` to apply Ruff formatting and autofixes.
- Run `uv run prek run --all-files --show-diff-on-failure` to match the CI check job, which also runs file hygiene and `validate-pyproject` hooks alongside `ty check`.
- Run `just install` in a fresh clone to sync locked dependencies (`uv sync --all-extras --locked --python=3.13`) and install `prek` hooks from `.pre-commit-config.yaml`.
- Expect `just update` to enable new Ruff rules because `pyproject.toml` sets no `select` filter. Prefer real fixes over `# noqa` comments.
- CI (`.github/workflows/main.yaml`) runs on pushes to `main` and non-draft PRs, covering `prek`, `ty`, `pytest` on Python 3.11 through 3.13, and `mkdocs build --strict`.

## Library and API invariants

- Treat `__all__` in `neuromorphopy/__init__.py` as the stable public API. Keep internal helpers private.
- Log from application code through `get_logger()`, never through `logging.*`. Root-logger calls bypass `--verbose`, `--quiet`, and `--log-to-file` (guarded by `tests/test_logging.py`).
- Keep local timezone `.astimezone()` formatting for log filenames (`neuromorphopy/utils/logging.py`) and SWC download directories (`neuromorphopy/io/swc.py`). Switching them to UTC renames existing output paths.
- Verify TLS certificates by default. NeuroMorpho.org passed default httpx certificate verification on 2026-12-18. `get_neuromorpho_ssl_context()` in `neuromorphopy/utils/api_utils.py` builds the legacy context (no certificate or hostname checks, `DEFAULT:@SECLEVEL=1`), used only on opt-in (an explicit `insecure=True` argument on each request path, or the CLI `--insecure` flag). Never add a process-wide TLS switch: it outlives the command that sets it (guarded by `tests/test_tls.py`). Keep it until live evidence shows the fallback is no longer needed.

## Tests, releases, and data boundaries

- Put tests in `tests/test_*.py` and mock every network call with `pytest-mock` (`tests/conftest.py` mocks the query-fields endpoint automatically). Never hit NeuroMorpho.org in tests.
- Add a test that fails before the fix for every behavior change.
- Keep release tagging and PyPI publishing in the single `.github/workflows/release.yaml` workflow (see `docs/development/releasing.md`). GitHub does not start downstream workflow runs from `GITHUB_TOKEN` tag pushes.
- Never commit `data/`, `notebooks/`, `dist/`, `site/`, `*.csv`, or `*.log`.
- Preserve the gitignored `.agents/docs` llmOS symlink when present (absent in fresh clones), and never turn it into a real tracked directory. Write permanent reports and analyses to `~/artifacts/neuromorphopy/<YYYY-MM-DD>-<slug>/` (also linked at `artifacts` when present).
