#!/usr/bin/env bash
# Development-workstation support for the security suite.
#
# Ubuntu CI is authoritative. These helpers only let the same assertions run
# locally where GNU tools are absent (notably macOS), without weakening any
# test. A missing Linux sandbox is skipped explicitly, never silently passed.

ensure_timeout() {
  # Provide a GNU-timeout-compatible shim in $1 when the host lacks timeout.
  local bin="${1:?a bin directory is required}"
  command -v timeout >/dev/null 2>&1 && return 0
  mkdir -p "${bin}"
  cat >"${bin}/timeout" <<'SHIM'
#!/usr/bin/env bash
exec python3 - "$@" <<'PY'
import os
import signal
import subprocess
import sys

args = sys.argv[1:]
while args and args[0].startswith("--"):
    option, _, value = args[0].partition("=")
    if option == "--kill-after" or option in ("-k", "--signal"):
        pass
    else:
        sys.exit(125)
    args = args[1:]
if len(args) < 2:
    sys.exit(125)
duration, command = args[0], args[1:]
unit = duration[-1] if duration[-1:] in ("s", "m") else ""
seconds = float(duration[:-1] if unit else duration) * (60 if unit == "m" else 1)
process = subprocess.Popen(command, start_new_session=True)
try:
    code = process.wait(timeout=seconds)
except subprocess.TimeoutExpired:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=2)
        sys.exit(124)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()
    sys.exit(137)
sys.exit(code if code >= 0 else 128 - code)
PY
SHIM
  chmod +x "${bin}/timeout"
}

require_bwrap() {
  # The snapshot sandbox is deliberately Linux-only. CI installs bubblewrap.
  if ! command -v bwrap >/dev/null 2>&1; then
    echo "SKIP: ${1:-this test} requires the bubblewrap sandbox available on Linux CI"
    exit 0
  fi
}
