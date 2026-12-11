# Contributing to agy-bridge

Thank you for your interest in contributing to `agy-bridge`!

## Getting Started

1. Fork the repository and create a feature branch from `main`:
   ```bash
   git checkout -b feat/your-feature-name
   ```
2. Set up a local virtual environment and install dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt pytest httpx
   ```
3. Run the test suite to make sure everything passes before making changes:
   ```bash
   python -m pytest -v
   ```

## Guidelines

- Keep changes focused and well-tested. Add or update unit tests in `tests/` for any behavioral change.
- Never commit secrets, `.env` files, personal domains, or server IP addresses.
- Follow clear, conventional commit messages (e.g., `feat: ...`, `fix: ...`, `docs: ...`).
- Open a pull request against `main` and ensure CI passes.
