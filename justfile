# Recipes run under sh on Linux and macOS and under PowerShell on Windows, so
# each line is a plain command that both shells accept. Every tool runs through
# `uv run --locked`, which fails on a stale uv.lock instead of rewriting it.

set windows-shell := ["powershell.exe", "-NoLogo", "-NoProfile", "-Command"]

# List the recipes
default:
    @just --list

# Rewrite files: sort imports, then format
fmt:
    uv run --locked ruff check --select I --fix
    uv run --locked ruff format

# Check lint and formatting without changing tracked files
lint:
    uv run --locked ruff check
    uv run --locked ruff format --check

# Type-check in strict mode
typecheck:
    uv run --locked pyright

# Run the tests with a coverage report
test:
    uv run --locked pytest

# Run lint, typecheck and test; changes no tracked files
check: lint typecheck test
