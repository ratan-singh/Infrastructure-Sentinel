#!/usr/bin/env bash
# Sentinel core quality gate: dependencies match the lockfile, lint, format, strict typing, tests.
# Usage: core/scripts/check.sh   (set UV_OFFLINE=1 to use only the local uv cache)
# ruff and mypy are pinned standalone tools (see README "Tooling"); mypy checks against this project's .venv.
set -euo pipefail
cd "$(dirname "$0")/.."

RUFF="ruff@0.16.6"
MYPY="mypy==2.3.1"
LUPA="lupa==2.8"  # Lua 5.4 for the board app's runtime tests (not a project dependency, like ruff and mypy)

echo "== uv sync --locked"
uv sync --locked --quiet
# The board deploy tool (../deploy) is checked with this project's settings too.
echo "== ruff check"
uvx "$RUFF" check --config pyproject.toml src tests ../deploy
echo "== ruff format --check"
uvx "$RUFF" format --check --config pyproject.toml src tests ../deploy
echo "== mypy --strict (src, ../deploy)"
uvx --from "$MYPY" mypy --python-executable .venv/bin/python
# The Node Agent runs on monitored hosts with Python 3.9+: linted as 3.9 (tests/test_agent.py also parses it with the 3.9
# grammar); mypy 2.x cannot target 3.9, so it is type-checked as 3.10, the oldest mypy supports.
echo "== ruff check + format --check (../agent, as Python 3.9)"
uvx "$RUFF" check --config pyproject.toml --target-version py39 ../agent
uvx "$RUFF" format --check --config pyproject.toml --target-version py39 ../agent
echo "== mypy --strict (../agent, as Python 3.10)"
uvx --from "$MYPY" mypy --strict --python-version 3.10 ../agent/sentinel_agent.py
echo "== pytest"
uv run --locked pytest
echo "== board app runtime (main.lua + net.lua under Lua 5.4, against the real API)"
# `python -m pytest`, not the `pytest` script: the script's interpreter is the project's own, without lupa.
uv run --locked --with "$LUPA" python -m pytest -q tests/test_board_runtime.py
