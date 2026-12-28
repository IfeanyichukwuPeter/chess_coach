"""Puzzles made from your own mistakes. Open http://127.0.0.1:8000/puzzles"""

import sqlite3
import time
from collections import Counter

import chess
import chess.engine
from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from analyzer import STOCKFISH_PATH, evaluate_move
from tags import LABELS, _parse, load_mistakes

router = APIRouter()
WAIT_DAYS = [0, 1, 3, 7, 21]  # how long a puzzle rests after each correct answer


def progress_db():
    conn = sqlite3.connect("chess_coach.db")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS puzzle_progress (fen TEXT PRIMARY KEY, box INTEGER, due REAL)"
    )
    return conn


class Answer(BaseModel):
    fen: str
    uci: str


@router.get("/api/puzzle")
def next_puzzle():
    mistakes = load_mistakes(games=1000)
    common = Counter(m["tag"] for m in mistakes)
    with progress_db() as conn:
        due = dict(conn.execute("SELECT fen, due FROM puzzle_progress"))
    # Skip small or positional errors: they rarely have one clear answer.
    ready = [
        m
        for m in mistakes
        if m["tag"] not in ("inaccuracy", "other")
        and due.get(m["fen"], 0) <= time.time()
        and _parse(chess.Board(m["fen"]), m["best_move"])
    ]
    weak = [{"name": LABELS[t], "count": c} for t, c in common.most_common()]
    if not ready:
        return {"puzzle": None, "weak": weak}
    # Missed puzzles that are due come first, then your most frequent weakness.
    pick = max(ready, key=lambda m: (m["fen"] in due, common[m["tag"]], m["cp_loss"]))
    return {
        "puzzle": {
            "fen": pick["fen"],
            "tag": LABELS[pick["tag"]],
            "played": pick["played_move"],
        },
        "left": len({m["fen"] for m in ready}),
        "weak": weak,
    }


@router.post("/api/puzzle/answer")
def check(req: Answer):
    match = [m for m in load_mistakes(games=1000) if m["fen"] == req.fen]
    if not match:
        raise HTTPException(status_code=404, detail="Unknown puzzle")
    board = chess.Board(req.fen)
    move = chess.Move.from_uci(req.uci)
    if move not in board.legal_moves:
        raise HTTPException(status_code=400, detail="Illegal move")
    best = _parse(board, match[0]["best_move"])
    correct = move == best
    if not correct:  # another move can be just as good
        with chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH) as engine:
            correct = evaluate_move(board, move, engine, depth=13)["cp_loss"] <= 30
    with progress_db() as conn:
        row = conn.execute(
            "SELECT box FROM puzzle_progress WHERE fen = ?", (req.fen,)
        ).fetchone()
        box = min((row[0] if row else 0) + 1, len(WAIT_DAYS) - 1) if correct else 0
        # A miss comes back after 10 minutes.
        due = time.time() + (WAIT_DAYS[box] * 86400 if correct else 600)
        conn.execute(
            "INSERT OR REPLACE INTO puzzle_progress VALUES (?, ?, ?)",
            (req.fen, box, due),
        )
    return {"correct": correct, "best": board.san(best), "facts": match[0]["facts"]}


PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Your blunder puzzles</title>
<link rel="stylesheet" href="/static/vendor/chessboard-1.0.0.min.css">
<style>
body{font-family:system-ui,sans-serif;background:#121417;color:#e6edf3;max-width:440px;margin:auto;padding:16px}
button{background:#238636;color:#fff;border:0;border-radius:6px;padding:8px 14px}
a{color:#58a6ff}
</style></head><body>
<a href="/">&larr; Back to coach</a>
<h3>Your blunder puzzles</h3>
<p id="info">Loading...</p>
<div id="board" style="width:420px;max-width:100%"></div>
<p id="result"></p>
<button onclick="next()">Next puzzle</button>
<h4>Your weaknesses</h4><ul id="weak"></ul>
<script src="/static/vendor/jquery.min.js"></script>
<script src="/static/vendor/chess.js"></script>
<script src="/static/vendor/chessboard-1.0.0.min.js"></script>
<script>
const game = new Chess();
let fen = null, done = true;
const say = (id, t) => document.getElementById(id).innerText = t;
const board = Chessboard('board', {
  draggable: true,
  pieceTheme: '/static/vendor/img/chesspieces/wikipedia/{piece}.png',
  onDragStart: (s, piece) => !done && piece[0] === game.turn(),
  onDrop: (from, to) => {
    const move = game.move({from, to, promotion: 'q'});
    if (!move) return 'snapback';
    done = true;
    answer(from + to + (move.promotion || ''));
  },
  onSnapEnd: () => board.position(game.fen())
});
async function answer(uci) {
  say('result', 'Checking...');
  const res = await fetch('/api/puzzle/answer', {method: 'POST',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({fen, uci})});
  const d = await res.json();
  if (!res.ok) { say('result', d.detail); return; }
  say('result', d.correct ? 'Correct!' : 'Not this time. Best was ' + d.best + '. It will come back.');
}
async function next() {
  const d = await (await fetch('/api/puzzle')).json();
  document.getElementById('weak').innerHTML = d.weak.map(w => `<li>${w.name}: ${w.count}</li>`).join('');
  say('result', '');
  if (!d.puzzle) { done = true; say('info', 'No puzzles due. Well done.'); return; }
  fen = d.puzzle.fen;
  game.load(fen);
  done = false;
  board.orientation(game.turn() === 'w' ? 'white' : 'black');
  board.position(fen, false);
  say('info', `${game.turn() === 'w' ? 'White' : 'Black'} to move. You played ${d.puzzle.played}. Find better. (${d.puzzle.tag}, ${d.left} due)`);
}
next();
</script></body></html>"""


@router.get("/puzzles", response_class=HTMLResponse)
def page():
    return PAGE
