#!/usr/bin/env bash
# Source in the trusted launcher. Only the selected credential reaches OpenCode.
prepare_provider() {
  local selected="$1" helper_dir base_config
  helper_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  case "$selected" in
    openrouter/*)
      [ -n "${OPENROUTER_API_KEY:-}" ] || { echo '::error::Missing OPENROUTER_API_KEY' >&2; return 1; }
      case "$selected" in
        openrouter/@preset/*)
          case "$selected" in
            openrouter/@preset/central|openrouter/@preset/central#*) ;;
            *) echo '::error::Unapproved model provider' >&2; return 1 ;;
          esac
          ;;
      esac
      case "$selected" in
        openrouter/@preset/central|openrouter/@preset/central#*)
          export OPENCODE_CONFIG_CONTENT
          base_config="${OPENCODE_CONFIG_CONTENT:-}"
          [ -n "$base_config" ] || base_config='{}'
          OPENCODE_CONFIG_CONTENT="$(printf '%s' "$base_config" | python3 "$helper_dir/provider-config.py")" || return 1
          ;;
      esac
      unset OPENCODE_API_KEY OPENAI_API_KEY
      export OPENROUTER_API_KEY
      ;;
    openai/*)
      [ -n "${OPENAI_API_KEY:-}" ] || { echo '::error::Missing OPENAI_API_KEY' >&2; return 1; }
      unset OPENCODE_API_KEY OPENROUTER_API_KEY
      export OPENAI_API_KEY
      ;;
    opencode/*|opencode-go/*)
      [ -n "${OPENCODE_API_KEY:-}" ] || { echo '::error::Missing OPENCODE_GO_API_KEY' >&2; return 1; }
      unset OPENAI_API_KEY OPENROUTER_API_KEY
      export OPENCODE_API_KEY
      ;;
    *) echo '::error::Unapproved model provider' >&2; return 1 ;;
  esac
}

# The reviewer invokes this trusted wrapper inside its clean environment for
# each attempt, including a fallback that may use a different provider.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  set -euo pipefail
  selected="${1:?model reference is required}"
  shift
  prepare_provider "$selected"
  exec opencode "$@"
fi
