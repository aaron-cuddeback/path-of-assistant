#!/usr/bin/env bash
# One-command Linux installer for Path of Assistant:
#   curl -fsSL https://raw.githubusercontent.com/aaron-cuddeback/path-of-assistant/main/installer/install-linux.sh | bash
#
# Safe to re-run for updates: never overwrites backend/.env, backend/data/sessions.db,
# backend/data/app_settings.json, backend/data/pob_builds/, or backend/.venv/.
set -euo pipefail

REPO="aaron-cuddeback/path-of-assistant"
INSTALL_DIR="${POA_INSTALL_DIR:-$HOME/.local/share/PathOfAssistant}"
ASSET_NAME="PathOfAssistant-linux.tar.gz"
VERSION=""
SETUP_ARGS=()

while [ $# -gt 0 ]; do
    case "$1" in
        --dir)
            INSTALL_DIR="$2"
            shift 2
            ;;
        --version)
            VERSION="$2"
            shift 2
            ;;
        *)
            SETUP_ARGS+=("$1")
            shift
            ;;
    esac
done

if [ -n "$VERSION" ]; then
    TAG="v${VERSION#v}"
    DOWNLOAD_URL="https://github.com/${REPO}/releases/download/${TAG}/${ASSET_NAME}"
else
    DOWNLOAD_URL="https://github.com/${REPO}/releases/latest/download/${ASSET_NAME}"
fi

echo "=================================================="
echo "  Path of Assistant - Linux Installer"
echo "=================================================="
echo "  Target folder: ${INSTALL_DIR}"

if ! command -v tar >/dev/null 2>&1; then
    echo "Error: 'tar' is required." >&2
    exit 1
fi

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/poa-install.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

ARCHIVE="${TMP_DIR}/${ASSET_NAME}"
echo "  Downloading ${DOWNLOAD_URL}..."
if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 2 "$DOWNLOAD_URL" -o "$ARCHIVE"
elif command -v wget >/dev/null 2>&1; then
    wget -qO "$ARCHIVE" "$DOWNLOAD_URL"
else
    echo "Error: 'curl' or 'wget' is required." >&2
    exit 1
fi

# Stop any running instance before replacing files
if [ -x "${INSTALL_DIR}/stop_app.sh" ]; then
    "${INSTALL_DIR}/stop_app.sh" >/dev/null 2>&1 || true
fi

EXTRACT_DIR="${TMP_DIR}/extract"
mkdir -p "$EXTRACT_DIR"
tar -xzf "$ARCHIVE" -C "$EXTRACT_DIR"

SRC_DIR="${EXTRACT_DIR}/PathOfAssistant"
if [ ! -f "${SRC_DIR}/backend/app/main.py" ]; then
    echo "Error: Downloaded archive does not look like Path of Assistant." >&2
    exit 1
fi

mkdir -p "$INSTALL_DIR"

# Replace stale prebuilt frontend chunks cleanly while preserving all personal data
if [ -d "${SRC_DIR}/frontend/out" ] && [ -d "${INSTALL_DIR}/frontend/out" ]; then
    rm -rf "${INSTALL_DIR}/frontend/out"
fi

# Copy app files without touching protected user data (.env, .venv, sessions.db, settings, tokens, agent files)
if command -v rsync >/dev/null 2>&1; then
    rsync -a \
        --exclude='.env' \
        --exclude='backend/.env' \
        --exclude='frontend/.env' \
        --exclude='frontend/.env.local' \
        --exclude='.quarantine' \
        --exclude='.agents' \
        --exclude='.claude' \
        --exclude='CLAUDE.md' \
        --exclude='AGENTS.md' \
        --exclude='backend/.venv' \
        --exclude='backend/data/sessions.db*' \
        --exclude='backend/data/app_settings.json*' \
        --exclude='backend/data/.app_settings.json.*' \
        --exclude='backend/data/server_token*' \
        --exclude='backend/data/.server_token.*' \
        --exclude='backend/data/gemini_key*' \
        --exclude='backend/data/.gemini_key.*' \
        --exclude='backend/data/pob_builds' \
        --exclude='backend/data/tmp_uploads' \
        --exclude='backend/data/*.log' \
        --exclude='backend/data/trade_price_state.*' \
        "${SRC_DIR}/" "${INSTALL_DIR}/"
else
    # Pure POSIX fallback when rsync is not installed
    (
        cd "$SRC_DIR"
        find . -type f | while IFS= read -r rel; do
            clean="${rel#./}"
            case "$clean" in
                .env|backend/.env|frontend/.env|frontend/.env.local) continue ;;
                .quarantine|.quarantine/*|.agents|.agents/*|.claude|.claude/*|CLAUDE.md|AGENTS.md) continue ;;
                backend/.venv/*|backend/data/sessions.db*|backend/data/app_settings.json*|backend/data/.app_settings.json.*) continue ;;
                backend/data/server_token*|backend/data/.server_token.*|backend/data/gemini_key*|backend/data/.gemini_key.*) continue ;;
                backend/data/pob_builds/*|backend/data/tmp_uploads/*|backend/data/*.log|backend/data/trade_price_state.*) continue ;;
            esac
            mkdir -p "${INSTALL_DIR}/$(dirname "$clean")"
            cp -p "$clean" "${INSTALL_DIR}/${clean}"
        done
    )
fi

chmod +x "${INSTALL_DIR}/launch_app.sh" "${INSTALL_DIR}/stop_app.sh" "${INSTALL_DIR}/installer/setup.sh"

# Re-attach stdin to /dev/tty when piped through `curl ... | bash` so interactive login works
if [ ! -t 0 ] && [ -r /dev/tty ]; then
    exec "${INSTALL_DIR}/installer/setup.sh" ${SETUP_ARGS[@]+"${SETUP_ARGS[@]}"} </dev/tty
else
    exec "${INSTALL_DIR}/installer/setup.sh" ${SETUP_ARGS[@]+"${SETUP_ARGS[@]}"}
fi
