#!/usr/bin/env bash
set -uo pipefail

DEFAULT_PORT=8765
MAX_PORT=8775
PORT=$DEFAULT_PORT
NO_BROWSER=0

for arg in "$@"; do
    case "$arg" in
        --no-browser) NO_BROWSER=1 ;;
    esac
done

# Resolve symlinks (e.g. ~/.local/bin/path-of-assistant -> $INSTALL_DIR/launch_app.sh)
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
    DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
    SOURCE="$(readlink "$SOURCE")"
    [[ "$SOURCE" != /* ]] && SOURCE="$DIR/$SOURCE"
done
ROOT_DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
BACKEND_DIR="${ROOT_DIR}/backend"
DATA_DIR="${BACKEND_DIR}/data"
PYTHON_BIN="${BACKEND_DIR}/.venv/bin/python"
PID_FILE="${DATA_DIR}/server.pid"
PORT_FILE="${DATA_DIR}/server_port.txt"
LOG_FILE="${DATA_DIR}/server.log"
UPDATE_FLAG="${DATA_DIR}/update_pending.txt"

mkdir -p "$DATA_DIR"

# GUI desktop launchers often omit ~/.local/bin and Homebrew from PATH; include common CLI paths.
for extra in "$HOME/.local/bin" "$HOME/.antigravity/bin" "$HOME/.opencode/bin" "$HOME/.cargo/bin" "/opt/homebrew/bin" "/opt/homebrew/sbin" "/usr/local/bin"; do
    if [ -d "$extra" ] && [[ ":$PATH:" != *":$extra:"* ]]; then
        PATH="${extra}:${PATH}"
    fi
done
export PATH

if [ ! -x "$PYTHON_BIN" ]; then
    echo "Path of Assistant environment not found at ${PYTHON_BIN}." >&2
    echo "Run ${ROOT_DIR}/installer/setup.sh first." >&2
    exit 1
fi

is_server_ready() {
    local check_port="${1:-$PORT}"
    local check_url="http://127.0.0.1:${check_port}/api/health"
    "$PYTHON_BIN" -c '
import json, sys, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1], timeout=2) as r:
        data = json.loads(r.read().decode("utf-8"))
        sys.exit(0 if r.status == 200 and data.get("status") == "ok" else 1)
except Exception:
    sys.exit(1)
' "$check_url" >/dev/null 2>&1
}

find_running_port() {
    local candidates=""
    if [ -f "$PORT_FILE" ]; then
        local saved
        saved="$(tr -d '[:space:]' < "$PORT_FILE" 2>/dev/null || true)"
        case "$saved" in
            ''|*[!0-9]*) ;;
            *) candidates="$saved" ;;
        esac
    fi
    local p
    for p in $candidates $(seq "$DEFAULT_PORT" "$MAX_PORT"); do
        if is_server_ready "$p"; then
            echo "$p"
            return 0
        fi
    done
    return 1
}

find_free_port() {
    "$PYTHON_BIN" -c '
import socket, sys
for port in range(int(sys.argv[1]), int(sys.argv[2]) + 1):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        print(port)
        sys.exit(0)
    except OSError:
        pass
    finally:
        s.close()
print(sys.argv[1])
' "$DEFAULT_PORT" "$MAX_PORT"
}

# Give the server a moment to finish sending the restart response before stopping it.
if [ "$NO_BROWSER" -eq 1 ]; then
    sleep 0.8
fi

RUNNING_PORT="$(find_running_port || true)"

# Auto-updates are disabled on this hardened fork; remove any stale flag without running pip.
if [ -f "$UPDATE_FLAG" ]; then
    rm -f "$UPDATE_FLAG"
fi

if [ -n "$RUNNING_PORT" ]; then
    PORT="$RUNNING_PORT"
else
    PORT="$(find_free_port)"
    printf '%s' "$PORT" > "$PORT_FILE"
    (
        cd "$BACKEND_DIR"
        nohup "$PYTHON_BIN" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" \
            >>"$LOG_FILE" 2>&1 </dev/null &
        echo $! > "$PID_FILE"
    )

    for _ in $(seq 1 30); do
        sleep 0.4
        if is_server_ready "$PORT"; then
            break
        fi
    done
fi

URL="http://127.0.0.1:${PORT}"
TOKEN_FILE="${DATA_DIR}/server_token"
if [ -f "$TOKEN_FILE" ]; then
    SERVER_TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE" 2>/dev/null || true)"
    if [ -n "$SERVER_TOKEN" ]; then
        URL="${URL}/#token=${SERVER_TOKEN}"
    fi
fi

if [ "$NO_BROWSER" -eq 1 ]; then
    exit 0
fi

# Respect "Open in standalone window" from backend/data/app_settings.json (default true)
OPEN_IN_APP_WINDOW="true"
SETTINGS_FILE="${DATA_DIR}/app_settings.json"
if [ -f "$SETTINGS_FILE" ]; then
    OPEN_IN_APP_WINDOW="$("$PYTHON_BIN" -c '
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
    print("false" if data.get("open_in_app_window") is False else "true")
except Exception:
    print("true")
' "$SETTINGS_FILE" 2>/dev/null || echo "true")"
fi

if [ "$OPEN_IN_APP_WINDOW" = "true" ]; then
    if [ "$(uname -s)" = "Darwin" ]; then
        for app_bin in \
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser" \
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge" \
            "/Applications/Chromium.app/Contents/MacOS/Chromium" \
            "/Applications/Vivaldi.app/Contents/MacOS/Vivaldi"; do
            if [ -x "$app_bin" ]; then
                nohup "$app_bin" "--app=${URL}" "--window-size=1180,820" >/dev/null 2>&1 </dev/null &
                exit 0
            fi
        done
    else
        for candidate in \
            google-chrome google-chrome-stable \
            chromium chromium-browser \
            brave-browser brave \
            microsoft-edge microsoft-edge-stable \
            vivaldi vivaldi-stable; do
            if command -v "$candidate" >/dev/null 2>&1; then
                nohup "$candidate" "--app=${URL}" "--window-size=1180,820" >/dev/null 2>&1 </dev/null &
                exit 0
            fi
        done
    fi
fi

if command -v xdg-open >/dev/null 2>&1; then
    nohup xdg-open "$URL" >/dev/null 2>&1 </dev/null &
elif command -v open >/dev/null 2>&1; then
    open "$URL"
else
    echo "Path of Assistant is running at ${URL}"
fi
