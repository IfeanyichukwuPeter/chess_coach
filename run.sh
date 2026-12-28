#!/usr/bin/env bash
# Checks your setup, starts Ollama if it isn't running, and launches the chess coach.
# Usage (from the chess_coach folder):   bash run.sh
cd "$(dirname "$0")" || exit 1

ok()   { echo "  [ok]   $1"; }
warn() { echo "  [warn] $1"; }
bad()  { echo "  [FAIL] $1"; PROBLEM=1; }

echo "Checking your setup..."
[ -f .venv/bin/activate ] && source .venv/bin/activate

# --- Python packages ---
if python3 -c "import fastapi, uvicorn, chess, requests" 2>/dev/null; then
  ok "Python packages installed"
else
  bad "Missing Python packages. Run: pip install fastapi uvicorn python-chess requests"
fi

# --- Stockfish ---
if [ -z "$STOCKFISH_PATH" ]; then
  if [ -x /usr/games/stockfish ]; then export STOCKFISH_PATH=/usr/games/stockfish
  elif command -v stockfish >/dev/null 2>&1; then export STOCKFISH_PATH="$(command -v stockfish)"
  fi
fi
if [ -n "$STOCKFISH_PATH" ] && [ -x "$STOCKFISH_PATH" ]; then
  ok "Stockfish found ($STOCKFISH_PATH)"
else
  bad "Stockfish not found. Run: sudo apt install stockfish"
fi

# --- Are the project files the latest versions? ---
check_file() {
  if grep -q "$2" "$1" 2>/dev/null; then ok "$1 is up to date"
  else bad "$1 is missing or out of date. Replace it with the latest download."; fi
}
check_file app.py "explain_with_ai"
check_file analyzer.py "ollama_generate"
check_file importers.py "save_pgn_cache"
check_file db.py "Re-auditing"
if [ -f static/vendor/chess.js ]; then ok "static/ folder present (the board works offline)"
else bad "static/ folder missing. Run: python3 -m zipfile -e static.zip ."; fi

# --- Ollama (optional: only needed for 'Explain with AI') ---
up() { curl -s -m 2 http://localhost:11434 >/dev/null 2>&1; }
if command -v ollama >/dev/null 2>&1; then
  if up; then
    ok "Ollama is already running"
  else
    echo "  ...    starting Ollama in the background"
    ollama serve >/tmp/ollama.log 2>&1 &
    OLLAMA_PID=$!
    trap '[ -n "$OLLAMA_PID" ] && kill "$OLLAMA_PID" 2>/dev/null' EXIT
    for _ in 1 2 3 4 5 6 7 8 9 10; do up && break; sleep 1; done
    if up; then ok "Ollama started"
    else warn "Ollama didn't start (details in /tmp/ollama.log). The coach still works without it."; fi
  fi
  if [ -z "$OLLAMA_MODEL" ]; then
    FIRST_MODEL="$(ollama list 2>/dev/null | awk 'NR==2 {print $1}')"
    [ -n "$FIRST_MODEL" ] && export OLLAMA_MODEL="$FIRST_MODEL"
  fi
  if [ -n "$OLLAMA_MODEL" ] && ollama list 2>/dev/null | awk 'NR>1 {print $1}' | grep -qxE "$OLLAMA_MODEL|$OLLAMA_MODEL:latest"; then
    ok "AI model ready: $OLLAMA_MODEL"
  else
    warn "No AI model downloaded yet. Run: ollama pull gemma3:1b   (the coach still works without it)"
  fi
else
  warn "Ollama isn't installed. The coach works without it (plain notes only)."
fi

if [ -n "$PROBLEM" ]; then
  echo
  echo "Fix the [FAIL] items above, then run: bash run.sh"
  exit 1
fi

echo
echo "Starting the coach. Open http://127.0.0.1:8000 in your browser."
echo "Press Ctrl+C here to stop it."
python3 -m uvicorn app:app --reload