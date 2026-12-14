# Contributing to tracefold

Thank you for your interest in contributing to **tracefold**!

## Development Setup

1. Fork and clone the repository:
   ```bash
   git clone https://github.com/PC-LHC1222/tracefold.git
   cd tracefold
   ```
2. Create a virtual environment (Python 3.11+):
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # macOS / Linux:
   source .venv/bin/activate
   ```
3. Install development dependencies:
   ```bash
   pip install -e ".[dev]"
   ```

## Design Principles

- **Zero runtime dependencies**: `tracefold` must remain pure Python standard library (`dependencies = []` in `pyproject.toml`).
- **Strict typing**: All code in `src/tracefold/` must pass `mypy src` in strict mode.
- **Cross-platform support**: Handle Linux, macOS, and Windows paths, line endings, and non-UTF-8 terminal encodings gracefully.
- **Deterministic output**: Fingerprints, cluster ordering, and JSON output must remain deterministic across runs.

## Verification Checklist

Before opening a pull request, ensure all checks pass locally:

```bash
ruff check src tests
ruff format --check src tests
mypy src
pytest --cov=tracefold --cov-report=term-missing
python -m build
```

## Submitting Pull Requests

1. Create a descriptive branch from `main` (e.g., `feat/syslog-rfc5424` or `fix/traceback-chaining`).
2. Add or update tests covering your changes.
3. Follow [Conventional Commits](https://www.conventionalcommits.org/) for commit messages (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`).
4. Open a pull request filling out the PR template.
