# Personal AI Chess Coach

A local chess coach that plays you at a chosen strength, tells you when a move was a mistake and why, audits your real games from Lichess and Chess.com, and tracks your weak spots over time.

Stockfish does the calculating. Every mistake gets an instant plain-text note built from facts the engine and `python-chess` have verified. Press **Explain with AI** on a mistake and a local LLM (via [Ollama](https://ollama.com)) rewrites it in plain English, using only those verified facts so it can't invent tactics that aren't on the board. Ollama is optional: without it you still get the plain notes.

## Features

- **Play against Stockfish** as White or Black. The opponent plays about 150 Elo above the rating you enter (change `OPPONENT_BOOST` in `analyzer.py` to adjust). Below Stockfish's 1320 floor it mixes in random moves to play weaker; the strength ladder was calibrated by self-play.
- **Live feedback after every move.** Each move is scored by centipawn (cp) loss against the engine's best move (evaluations are clipped to ±1000 so a missed mate doesn't distort the numbers). Moves losing 60 cp or more get an instant coaching note that includes the opponent's best reply to your move and any forced mate against you.
- **Evaluation bar** showing who is ahead (White's point of view, flips when you play Black).
- **Board helpers:** legal-move dots, last-move and check highlights, hint, undo, promotion piece selector, move sounds.
- **Game audit:** pull your most recent games from Lichess or Chess.com, or load a `.pgn` file, and flag every move of yours that lost 120 cp or more.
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
- Internet only for one-time setup and for fetching games from Lichess/Chess.com (see [Offline use](#offline-use))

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

Install Ollama, start it with `ollama serve`, then download a model once (needs internet):

```bash
ollama pull gemma3:1b
```

`gemma3:1b` is about 815 MB and suits a computer with 4 GB of RAM. Bigger models write better explanations but need more memory and are slower on a CPU; set `OLLAMA_MODEL` to use one.

## Configuration

All settings are environment variables. Defaults are shown.

| Variable | Default | Purpose |
|---|---|---|
| `STOCKFISH_PATH` | `/usr/games/stockfish` | Path to the Stockfish binary |
| `OLLAMA_URL` | `http://localhost:11434/api/generate` | Ollama generate endpoint |
| `OLLAMA_MODEL` | `gemma3:1b` | Model used for AI explanations and study plans |
| `OLLAMA_TIMEOUT` | `180` | Seconds to wait for the model before giving up |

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

## Offline use

The coach runs on your machine. Once it's set up, almost everything works with no internet:

| Works offline | Needs internet |
|---|---|
| Playing, hints, undo, live feedback (Stockfish runs locally) | One-time installs: `pip install`, Stockfish, Ollama and its model |
| The board page (libraries and piece images are bundled in `static/`) | Fetching new games from Lichess or Chess.com |
| Coaching notes and study plans, if Ollama is installed (it runs locally) | |
| Auditing a `.pgn` file, and re-auditing games you've already fetched | |
| Mistake log and weakness stats (local SQLite) | |

**Hybrid behaviour:** when you import online, the games are saved to `pgn_cache/`. If your connection later drops, **Analyze Online Games** falls back to those saved games and tells you so. To audit games you've never fetched, download them while online from your Lichess or Chess.com game archive as a `.pgn` file and use **Analyze PGN file** at any time.

## Using the coach

1. **Play:** set your rating, pick a side and press **New Game**. Click or drag pieces. After each move you'll see either a "solid move" message or a coaching note on the mistake.
2. **Audit your games:** choose Lichess or Chess.com, enter your username and how many games (1-10), then press **Analyze Online Games**. Or choose a `.pgn` file and press **Analyze PGN file**. Mistakes are listed and saved.
3. **Review your weaknesses:** press **Refresh Stats** to see mistake counts and average cp loss by phase.
4. **Get a plan:** set your minutes per day and press **Generate Weekly Plan**.
5. **AI explanations (optional):** press **Explain with AI** under any mistake. If Ollama isn't running or the model isn't downloaded, the coach tells you what to do. The first answer after starting Ollama is the slowest because the model has to load.

## API

| Method | Endpoint | Body | Description |
|---|---|---|---|
| `GET` | `/` | | Web UI |
| `POST` | `/api/new_game` | `{rating, color}` | Reset the board; the engine moves first if you play Black |
| `POST` | `/api/move` | `{uci}` | Play a move, get feedback, the engine's reply and the new eval bar |
| `POST` | `/api/hint` | | Stockfish's best move for the current position |
| `POST` | `/api/undo` | | Take back your last move and the engine's reply |
| `POST` | `/api/import` | `{platform, username, rating, max_games}` | Fetch and audit games (`platform` is `lichess` or `chesscom`); uses saved games if offline |
| `POST` | `/api/import_pgn` | `{pgn_text, username, rating, max_games}` | Audit games from the text of a `.pgn` file (no internet needed) |
| `GET` | `/api/stats` | | Mistakes grouped by phase, plus the most recent mistakes |
| `POST` | `/api/plan` | `{rating, daily_minutes}` | Generate a 7-day training plan |

Interactive API docs are available at <http://127.0.0.1:8000/docs> while the server is running.

## Project structure

```
chess_coach/
├── app.py          FastAPI routes, eval bar maths, and the single-page UI (HTML/CSS/JS inline)
├── analyzer.py     Stockfish evaluation, refutation lines, opponent strength, phase detection, Ollama prompts
├── importers.py    Lichess / Chess.com fetching, PGN file parsing, game cache, per-move audit loop
├── db.py           SQLite schema and queries
├── static/vendor/  Bundled jQuery, chess.js, chessboard.js and piece images (for offline use)
├── pgn_cache/      Games saved from online imports (created automatically)
├── chess_coach.db  Local mistake log (created automatically on first run)
└── .vscode/
    └── launch.json Debug configuration
```

## Data model

One table, `mistakes`:

| Column | Description |
|---|---|
| `source` | `live_play`, `lichess`, `chesscom` or `pgn_file` |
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
- **AI explanations can be slow on a computer without a graphics card.** A small model may need up to a minute, which is why they're on demand and never block a move or an import.
- **Chess.com import reads only the latest monthly archive.** Use a `.pgn` file to audit older games.
- **Opponent strength is relative to Stockfish's own Elo scale, not Chess.com's.** Below 1320 it is estimated from self-play (about ±50 Elo), so raise or lower the rating box until games feel right.

## Tech stack

[FastAPI](https://fastapi.tiangolo.com) · [python-chess](https://python-chess.readthedocs.io) · [Stockfish](https://stockfishchess.org) · [Ollama](https://ollama.com) · SQLite · [chessboard.js](https://chessboardjs.com) · [chess.js](https://github.com/jhlywa/chess.js) · [jQuery](https://jquery.com) (all bundled; licences in `static/vendor/README.md`)