#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PATH="$HOME/.local/bin:$PATH"

if [[ -f "$SCRIPT_DIR/.env" ]]; then
    # shellcheck disable=SC1091
    set -a
    source "$SCRIPT_DIR/.env"
    set +a
fi

TMUX_SESSION="${TMUX_SESSION:-agy-bot}"
AGY_MODEL="${AGY_MODEL:-gemini-4-hydrogen-medium}"
SANDBOX_DIR="/tmp/agy-sandbox"

mkdir -p "$SANDBOX_DIR"
if [[ -d "$SCRIPT_DIR/context" ]]; then
    mkdir -p "$SANDBOX_DIR/context"
    cp -r "$SCRIPT_DIR/context/." "$SANDBOX_DIR/context/"
fi

if tmux has-session -t "$TMUX_SESSION" 2>/dev/null; then
    echo "Attaching to existing tmux session '$TMUX_SESSION'..."
    exec tmux attach-session -t "$TMUX_SESSION"
fi

echo "Starting tmux session '$TMUX_SESSION' in $SANDBOX_DIR with model '$AGY_MODEL'..."
tmux new-session -d -s "$TMUX_SESSION" -c "$SANDBOX_DIR" agy --model "$AGY_MODEL"
echo "Calibrate agy inside this session, then detach with Ctrl-b followed by d."
exec tmux attach-session -t "$TMUX_SESSION"
