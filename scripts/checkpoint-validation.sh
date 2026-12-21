#!/usr/bin/env bash
# Thin entry point for the checkpoint validation engine. It must be invoked
# from the same unprivileged sandbox as the implementation agent; it never
# uses publication credentials and validates the checkpoint in a disposable
# Git worktree. See docs/checkpoint-validation.md.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "${here}/checkpoint-validation.py" "$@"
