#!/usr/bin/env bash
# The agent gets writable files, not writable target Git metadata.
# The implement runner remains untrusted; publication validates on a fresh runner.
set -euo pipefail
: "${GITHUB_WORKSPACE:?}" "${RUNNER_TEMP:?}" "${TRUSTED_SCRIPTS:?}" "${BASE_SHA:?}" "${BRANCH:?}" "${SPEC_FILE:?}" "${INSTRUCTIONS_FILE:?}"
command -v bwrap >/dev/null || { echo "::error::Required snapshot sandbox missing"; exit 1; }
[ "$(git -C "$GITHUB_WORKSPACE" symbolic-ref --short HEAD)" = "$BRANCH" ]
. "$(dirname "$0")/lib.sh"
patch_base="$(snapshot_patch_base "$GITHUB_WORKSPACE")"
git -C "$GITHUB_WORKSPACE" merge-base --is-ancestor "$patch_base" HEAD
[ "$patch_base" = "$BASE_SHA" ] || [ "$(git -C "$GITHUB_WORKSPACE" rev-parse HEAD)" = "$patch_base" ]
[ -z "$(git -C "$GITHUB_WORKSPACE" remote)" ]
[ -d "$GITHUB_WORKSPACE/.git" ] && [ ! -L "$GITHUB_WORKSPACE/.git" ]
# Permit toolchain caches and scratch output; protect the target Git directory,
# trusted scripts and input specification even within the writable mounts.
# No repository token is supplied. Network egress is not filtered here.
graphify_mount=()
if [ "${CENTRAL_GRAPHIFY_ENABLED:-false}" = true ] && [ -d "$RUNNER_TEMP/central-graphify" ] && [ ! -L "$RUNNER_TEMP/central-graphify" ]; then
  graphify_mount=(--ro-bind "$RUNNER_TEMP/central-graphify" "$RUNNER_TEMP/central-graphify")
fi
metrics_mount=()
if [ -d "$RUNNER_TEMP/central-trusted-metrics" ] && [ ! -L "$RUNNER_TEMP/central-trusted-metrics" ]; then
  # The trusted observer writes outside the sandbox; the agent sees the sink
  # read-only even though the rest of RUNNER_TEMP is writable for scratch work.
  metrics_mount=(--ro-bind "$RUNNER_TEMP/central-trusted-metrics" "$RUNNER_TEMP/central-trusted-metrics")
fi
exec bwrap --die-with-parent --new-session --unshare-pid --unshare-ipc \
  --ro-bind / / --proc /proc --dev /dev --tmpfs /dev/shm --tmpfs /tmp \
  --bind "$HOME" "$HOME" \
  --bind "$GITHUB_WORKSPACE" "$GITHUB_WORKSPACE" \
  --bind "$RUNNER_TEMP" "$RUNNER_TEMP" \
  --ro-bind "$GITHUB_WORKSPACE/.git" "$GITHUB_WORKSPACE/.git" \
  --ro-bind "$TRUSTED_SCRIPTS" "$TRUSTED_SCRIPTS" \
  --ro-bind "$SPEC_FILE" "$SPEC_FILE" \
  --ro-bind "$INSTRUCTIONS_FILE" "$INSTRUCTIONS_FILE" \
  "${graphify_mount[@]}" "${metrics_mount[@]}" \
  --unsetenv GH_TOKEN --unsetenv GITHUB_TOKEN \
  --unsetenv GITHUB_ENV --unsetenv GITHUB_OUTPUT --unsetenv GITHUB_PATH \
  --setenv CENTRAL_AI_WORKFLOW true \
  --setenv AI_TASK_MODE "${TASK_MODE:-implementation}" \
  --setenv GIT_OPTIONAL_LOCKS 0 \
  --chdir "$GITHUB_WORKSPACE" \
  "$(command -v opencode)" "$@"
