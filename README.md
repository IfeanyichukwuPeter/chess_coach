# Personal AI Chess Coach

A local chess coach that plays you at a chosen strength, tells you when a move was a mistake and why, audits your real games from Lichess and Chess.com, and tracks your weak spots over time.

Stockfish does the calculating. A local LLM (via [Ollama](https://ollama.com)) only explains what the engine and `python-chess` have already verified, so it can't invent tactics that aren't on the board. If Ollama isn't running, the coach falls back to a plain built-in explanation.

## Features

- **Play against Stockfish** with its strength limited to your rating, as White or Black.
- **Live feedback after every move.** Each move is scored by centipawn (cp) loss against the engine's best move. Moves losing 60 cp or more get a coaching note.
- **Evaluation bar** showing who is ahead (White's point of view, flips when you play Black).
- **Board helpers:** legal-move dots, last-move and check highlights, hint, undo, promotion piece selector, move sounds.
- **Game audit:** pull your most recent games from Lichess or Chess.com and flag every move of yours that lost 120 cp or more.
- **Weakness profile:** every flagged mistake is saved to a local SQLite database and summarised by game phase (opening, middlegame, endgame).
- **7-day study plan** built from your logged mistakes and the time you have per day.

## How it works

```
Browser (chessboard.js + chess.js)
        |  fetch()
        v
FastAPI (app.py) ---- analyzer.py ----> Stockfish (UCI)  : evaluation, best move, engine opponent
        |                |
        |                +------------> Ollama (optional) : coaching notes, study plan
        +---- importers.py ----> Lichess / Chess.com APIs : fetch PGNs, audit each move
        +---- db.py ----------> chess_coach.db (SQLite)  : mistake log, weakness stats
```

For each move, the coach evaluates the position before and after the move, takes the difference as the cp loss, extracts simple board facts (captures, checks, hanging pieces), and passes those facts to the LLM with an instruction to use nothing else.

## Requirements

- **Python 3.10+**
- **Stockfish** installed locally
- **Ollama** with a model pulled (optional, for natural-language notes and plans)
- An internet connection (the front end loads its libraries from CDNs, and game import calls Lichess/Chess.com)

## Setup

```bash
git clone https://github.com/IfeanyichukwuPeter/chess_coach
cd chess_coach

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

pip install fastapi uvicorn python-chess requests
```

### Install Stockfish

| OS | Command |
|---|---|
| Ubuntu / Debian | `sudo apt install stockfish` (installs to `/usr/games/stockfish`, the default path) |
| macOS | `brew install stockfish` (then set `STOCKFISH_PATH=/opt/homebrew/bin/stockfish`) |
| Windows | Download from [stockfishchess.org](https://stockfishchess.org/download/) and set `STOCKFISH_PATH` to the `.exe` |

### Install Ollama (optional)

```bash
ollama pull qwen2.5:7b
```

## Configuration

All settings are environment variables. Defaults are shown.

| Variable | Default | Purpose |
|---|---|---|
| `STOCKFISH_PATH` | `/usr/games/stockfish` | Path to the Stockfish binary |
| `OLLAMA_URL` | `http://localhost:11434/api/generate` | Ollama generate endpoint |
| `OLLAMA_MODEL` | `qwen2.5:7b` | Model used for notes and study plans |

Example:

```bash
# macOS / Linux
export STOCKFISH_PATH=/opt/homebrew/bin/stockfish

# Windows PowerShell
$env:STOCKFISH_PATH = "C:\tools\stockfish\stockfish.exe"
```

## Run

Run from the repo root, because the database file is created relative to the working directory:

```bash
uvicorn app:app --reload
```

Then open <http://127.0.0.1:8000>.

In VS Code you can also use the **Run Chess Coach** launch configuration in `.vscode/launch.json`.

## Using the coach

1. **Play:** set your rating, pick a side and press **New Game**. Click or drag pieces. After each move you'll see either a "solid move" message or a coaching note on the mistake.
2. **Audit your online games:** choose Lichess or Chess.com, enter your username and how many games (1-10), then press **Analyze Games**. Mistakes are listed and saved.
3. **Review your weaknesses:** press **Refresh Stats** to see mistake counts and average cp loss by phase.
4. **Get a plan:** set your minutes per day and press **Generate Weekly Plan**.

## API

| Method | Endpoint | Body | Description |
|---|---|---|---|
| `GET` | `/` | | Web UI |
| `POST` | `/api/new_game` | `{rating, color}` | Reset the board; the engine moves first if you play Black |
| `POST` | `/api/move` | `{uci}` | Play a move, get feedback, the engine's reply and the new eval bar |
| `POST` | `/api/hint` | | Stockfish's best move for the current position |
| `POST` | `/api/undo` | | Take back your last move and the engine's reply |
| `POST` | `/api/import` | `{platform, username, rating, max_games}` | Fetch and audit games (`platform` is `lichess` or `chesscom`) |
| `GET` | `/api/stats` | | Mistakes grouped by phase, plus the most recent mistakes |
| `POST` | `/api/plan` | `{rating, daily_minutes}` | Generate a 7-day training plan |

Interactive API docs are available at <http://127.0.0.1:8000/docs> while the server is running.

## Project structure

```
chess_coach/
├── app.py          FastAPI routes, eval bar maths, and the single-page UI (HTML/CSS/JS inline)
├── analyzer.py     Stockfish evaluation, phase detection, board facts, Ollama prompts
├── importers.py    Lichess / Chess.com game fetching and the per-move audit loop
├── db.py           SQLite schema and queries
├── chess_coach.db  Local mistake log (created automatically on first run)
└── .vscode/
    └── launch.json Debug configuration
```

## Data model

One table, `mistakes`:

| Column | Description |
|---|---|
| `source` | `live_play`, `lichess` or `chesscom` |
| `game_id` | Game label (`White vs Black`) or `Live Session` |
| `phase` | `opening`, `middlegame` or `endgame` |
| `fen` | Position before the move |
| `played_move` / `best_move` | Your move and Stockfish's preferred move (SAN) |
| `cp_loss` | Centipawns lost versus the best move |
| `facts` | Verified board facts used to ground the note |
| `coaching_note` | Explanation shown to you |
| `created_at` | Timestamp |

## Known limitations

- **One game, one user.** Game state is held in a single in-memory session, so it resets when the server restarts and can't be shared between browser tabs or users.
- **Local LLM calls time out after 2 seconds.** On most machines a 7B model won't answer that fast, so the built-in plain-text explanation is used instead.
- **Re-importing the same games logs the same mistakes again**, which inflates the stats.
- **Chess.com import reads only the latest monthly archive.**
- **The engine opponent can't play below roughly 1320 Elo** (Stockfish's `UCI_Elo` floor).

## Tech stack

[FastAPI](https://fastapi.tiangolo.com) · [python-chess](https://python-chess.readthedocs.io) · [Stockfish](https://stockfishchess.org) · [Ollama](https://ollama.com) · SQLite · [chessboard.js](https://chessboardjs.com) · [chess.js](https://github.com/jhlywa/chess.js)