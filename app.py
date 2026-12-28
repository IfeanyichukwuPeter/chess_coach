import math
from pathlib import Path

import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import chess
import chess.engine

import time
from db import init_db, log_mistake, get_dashboard_stats
from progress import record_live
from analyzer import (
    STOCKFISH_PATH,
    evaluate_move,
    explain_with_ai,
    generate_coaching_note,
    ollama_generate,
    opponent_move,
)
from importers import (
    fetch_lichess_pgns,
    fetch_chesscom_pgns,
    audit_pgn_list,
    save_pgn_cache,
    load_cached_pgns,
    split_pgn_text,
    games_played_by,
)

app = FastAPI(title="Personal AI Chess Coach")
init_db()

# Board libraries and piece images are served from ./static so the page works with no internet.
app.mount(
    "/static",
    StaticFiles(directory=Path(__file__).resolve().parent / "static"),
    name="static",
)

SESSION = {
    "board": chess.Board(),
    "rating": 800,
    "user_color": chess.WHITE,
}


def get_eval_bar_data(
    board: chess.Board, engine: chess.engine.SimpleEngine, depth: int = 13
) -> dict:
    """Return White-POV centipawns, display label, and white fill percentage (5% to 95%)."""
    info = engine.analyse(board, chess.engine.Limit(depth=depth))
    pov_score = info["score"].pov(chess.WHITE)

    if pov_score.is_mate():
        mate_in = pov_score.mate()
        if mate_in is not None and mate_in > 0:
            return {"white_pct": 97.0, "label": f"M{mate_in}"}
        return {"white_pct": 3.0, "label": f"-M{abs(mate_in or 1)}"}

    cp = pov_score.score() or 0
    # Smooth sigmoid curve: +400 cp -> ~82%, 0 cp -> 50%, -400 cp -> ~18%
    white_pct = 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.0038 * cp)) - 1.0)
    white_pct = max(4.0, min(96.0, round(white_pct, 1)))
    pawns = cp / 100.0
    label = f"+{pawns:.1f}" if pawns > 0 else f"{pawns:.1f}"
    return {"white_pct": white_pct, "label": label}


class NewGameReq(BaseModel):
    rating: int = 800
    color: str = "white"


class MoveReq(BaseModel):
    uci: str


class ImportReq(BaseModel):
    platform: str
    username: str
    rating: int = 800
    max_games: int = 3


class ImportPgnReq(BaseModel):
    pgn_text: str
    username: str
    rating: int = 800
    max_games: int = 3


class ExplainReq(BaseModel):
    detail: dict
    rating: int = 800


class PlanReq(BaseModel):
    rating: int = 800
    daily_minutes: int = 45


@app.post("/api/new_game")
def new_game(req: NewGameReq):
    board = chess.Board()
    user_color = chess.BLACK if req.color.lower() == "black" else chess.WHITE
    SESSION["board"] = board
    SESSION["rating"] = req.rating
    SESSION["user_color"] = user_color
    SESSION["game_id"] = f"Coach {time.time_ns()}"
    SESSION["stats"] = {"moves": 0, "mistakes": 0, "material": 0}

    engine_move_san = None
    engine_move_uci = None

    with chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH) as engine:
        if user_color == chess.BLACK:
            reply = opponent_move(engine, board, req.rating)
            engine_move_san = board.san(reply)
            engine_move_uci = reply.uci()
            board.push(reply)

        engine.configure({"UCI_LimitStrength": False})
        eval_bar = get_eval_bar_data(board, engine, depth=13)

    return {
        "fen": board.fen(),
        "engine_move": engine_move_san,
        "engine_uci": engine_move_uci,
        "eval_bar": eval_bar,
    }


@app.post("/api/move")
def make_move(req: MoveReq):
    board: chess.Board = SESSION["board"]
    if board.is_game_over():
        return {"fen": board.fen(), "game_over": True, "result": board.result()}

    try:
        move = chess.Move.from_uci(req.uci)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid move format")

    if move not in board.legal_moves:
        promo_move = chess.Move.from_uci(req.uci[:4] + "q")
        if promo_move in board.legal_moves:
            move = promo_move
        else:
            raise HTTPException(status_code=400, detail="Illegal move")

    coaching = None
    engine_move_san = None
    engine_move_uci = None

    with chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH) as engine:
        engine.configure({"UCI_LimitStrength": False})
        detail = evaluate_move(board, move, engine, depth=15)
        board.push(move)

        if detail["cp_loss"] >= 60:
            note = generate_coaching_note(detail, SESSION["rating"])
            coaching = {
                "played": detail["played_san"],
                "best": detail["best_san"],
                "cp_loss": detail["cp_loss"],
                "note": note,
                "detail": detail,
            }
            log_mistake(
                source="live_play",
                game_id=SESSION.get("game_id", "Live Session"),
                phase=detail["phase"],
                fen=detail["fen"],
                played=detail["played_san"],
                best=detail["best_san"],
                cp_loss=detail["cp_loss"],
                facts=detail["facts"],
                note=note,
            )

        record_live(SESSION, detail)

        if not board.is_game_over():
            reply = opponent_move(engine, board, SESSION["rating"])
            engine_move_san = board.san(reply)
            engine_move_uci = reply.uci()
            board.push(reply)

        engine.configure({"UCI_LimitStrength": False})
        eval_bar = get_eval_bar_data(board, engine, depth=13)

    return {
        "fen": board.fen(),
        "coaching": coaching,
        "engine_move": engine_move_san,
        "engine_uci": engine_move_uci,
        "cp_loss": detail["cp_loss"],
        "best_move": detail["best_san"],
        "eval_bar": eval_bar,
        "in_check": board.is_check(),
        "game_over": board.is_game_over(),
        "result": board.result() if board.is_game_over() else None,
    }


@app.post("/api/hint")
def get_hint():
    board: chess.Board = SESSION["board"]
    with chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH) as engine:
        engine.configure({"UCI_LimitStrength": False})
        info = engine.analyse(board, chess.engine.Limit(depth=15))
        best = info["pv"][0]
        return {
            "hint": f"Stockfish suggests considering {board.san(best)}.",
            "uci": best.uci(),
        }


@app.post("/api/undo")
def undo_turn():
    board: chess.Board = SESSION["board"]
    if len(board.move_stack) >= 2:
        board.pop()
        board.pop()
    with chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH) as engine:
        engine.configure({"UCI_LimitStrength": False})
        eval_bar = get_eval_bar_data(board, engine, depth=13)
    return {"fen": board.fen(), "eval_bar": eval_bar}


@app.post("/api/import")
def import_games(req: ImportReq):
    note = None
    try:
        fetch = fetch_lichess_pgns if req.platform == "lichess" else fetch_chesscom_pgns
        try:
            pgns = fetch(req.username, req.max_games)
            save_pgn_cache(req.platform, req.username, pgns)
        except (requests.ConnectionError, requests.Timeout):
            pgns = load_cached_pgns(req.platform, req.username, req.max_games)
            if not pgns:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Can't reach the internet and no games are saved for this username yet. "
                        "Connect once to download them, or use 'Analyze PGN file' with a file you already have."
                    ),
                )
            note = f"No internet connection, so I used {len(pgns)} game(s) saved from your last online import."
        findings = audit_pgn_list(pgns, req.platform, req.username, req.rating)
        return {
            "imported_games": len(pgns),
            "mistakes_found": len(findings),
            "findings": findings,
            "note": note,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/import_pgn")
def import_pgn(req: ImportPgnReq):
    """Audit games from a .pgn file. Needs no internet."""
    try:
        games = split_pgn_text(req.pgn_text)
        if not games:
            raise HTTPException(
                status_code=400,
                detail="No games found in that file. Is it a PGN export?",
            )
        mine = games_played_by(games, req.username)
        if not mine:
            raise HTTPException(
                status_code=400,
                detail=f"'{req.username}' isn't a player in any of the {len(games)} game(s) in that file. "
                "Type your username exactly as it appears in the PGN.",
            )
        chosen = mine[: req.max_games]
        findings = audit_pgn_list(chosen, "pgn_file", req.username, req.rating)
        note = f"Found {len(games)} game(s) in the file, {len(mine)} with you in them. Audited the first {len(chosen)}."
        return {
            "imported_games": len(chosen),
            "mistakes_found": len(findings),
            "findings": findings,
            "note": note,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/stats")
def stats():
    return get_dashboard_stats()


@app.post("/api/explain")
def explain(req: ExplainReq):
    """Ask the local AI model to explain one mistake in plain English."""
    needed = {"phase", "played_san", "cp_loss", "facts", "best_san", "pv_san"}
    if not needed.issubset(req.detail):
        raise HTTPException(status_code=400, detail="Missing mistake details.")
    text, problem = explain_with_ai(req.detail, req.rating)
    if problem:
        raise HTTPException(status_code=503, detail=problem)
    return {"note": text}


@app.post("/api/plan")
def study_plan(req: PlanReq):
    data = get_dashboard_stats(limit=20)
    phase_txt = (
        "\n".join(
            f"- {p['phase']}: {p['count']} mistakes (avg -{p['avg_loss']} cp)"
            for p in data["phases"]
        )
        or "None recorded yet."
    )
    notes_txt = (
        "\n".join(
            f"- [{m['phase']}] {m['played']} -> {m['best']}: {m['note']}"
            for m in data["recent"][:8]
        )
        or "None yet."
    )

    prompt = (
        f"Build a practical 7-day chess training plan for a ~{req.rating} Elo player with {req.daily_minutes} mins/day.\n"
        f"Phase weakness stats:\n{phase_txt}\n\nRecent game mistakes:\n{notes_txt}\n"
        "Include daily time blocks, specific puzzle motifs to drill, and clear game-review habits."
    )
    plan, problem = ollama_generate(prompt, num_predict=700)
    if not plan:
        plan = (
            f"7-Day Routine ({req.daily_minutes} mins/day for ~{req.rating} Elo):\n"
            f"1. Daily Tactics ({int(req.daily_minutes * 0.4)} min): Focus on checks, captures, and undefended pieces.\n"
            f"2. Rapid Game ({int(req.daily_minutes * 0.4)} min): Play 15+10 rapid; pause before every move to check opponent threats.\n"
            f"3. Review ({int(req.daily_minutes * 0.2)} min): Audit your biggest centipawn drops from your weakness stats:\n{phase_txt}\n\n"
            f"(This is the built-in plan. The AI plan wasn't available: {problem})"
        )
    return {"plan": plan}


@app.get("/", response_class=HTMLResponse)
def index():
    return """<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Personal AI Chess Coach</title>
  <link rel="stylesheet" href="/static/vendor/chessboard-1.0.0.min.css" />
  <style>
    body { font-family: system-ui, sans-serif; background: #121417; color: #e6edf3; margin: 0; padding: 24px; }
    .grid { display: grid; grid-template-columns: 495px 1fr; gap: 24px; max-width: 1250px; margin: auto; }
    .card { background: #1b1f24; border: 1px solid #30363d; border-radius: 10px; padding: 16px; margin-bottom: 16px; }
    button, select, input { background: #21262d; color: #e6edf3; border: 1px solid #30363d; padding: 8px 12px; border-radius: 6px; margin: 4px 2px; }
    button { background: #238636; border-color: #2ea043; cursor: pointer; font-weight: 600; }
    button.secondary { background: #30363d; border-color: #484f58; }
    .alert { background: #2d1b1e; border-left: 4px solid #f85149; padding: 12px; border-radius: 6px; margin-top: 10px; }
    .ok { background: #16261e; border-left: 4px solid #3fb950; padding: 12px; border-radius: 6px; margin-top: 10px; }
    pre { white-space: pre-wrap; font-family: inherit; line-height: 1.5; }

    /* Board + Vertical Eval Bar layout */
    .board-row { display: flex; align-items: stretch; gap: 10px; }
    .eval-wrap {
      width: 30px;
      height: 416px;
      background: #2b3038;
      border: 1px solid #484f58;
      border-radius: 6px;
      position: relative;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      justify-content: flex-end;
      flex-shrink: 0;
    }
    .eval-wrap.flipped { justify-content: flex-start; }
    .eval-white-fill {
      width: 100%;
      height: 50%;
      background: #f0f3f6;
      transition: height 0.35s ease;
    }
    .eval-midline {
      position: absolute;
      top: 50%;
      left: 0;
      right: 0;
      height: 1px;
      background: rgba(248, 81, 73, 0.75);
      pointer-events: none;
    }
    .eval-label {
      position: absolute;
      left: 0;
      right: 0;
      text-align: center;
      font-size: 10px;
      font-weight: 700;
      padding: 4px 1px;
      pointer-events: none;
      user-select: none;
    }
    .eval-label.bottom { bottom: 2px; color: #121417; }
    .eval-label.top { top: 2px; color: #f0f3f6; }

    /* Chessboard square highlights */
    .sq-selected { box-shadow: inset 0 0 0 3px #58a6ff !important; }
    .sq-last-move { background-color: rgba(245, 215, 66, 0.42) !important; }
    .sq-hint { box-shadow: inset 0 0 0 4px #3fb950 !important; }
    .sq-check { background: radial-gradient(circle, rgba(248,81,73,0.85) 20%, rgba(248,81,73,0.15) 75%) !important; }
    .sq-legal-dot::after {
      content: "";
      display: block;
      width: 14px;
      height: 14px;
      border-radius: 50%;
      background: rgba(35, 134, 54, 0.72);
      margin: 18px auto;
      pointer-events: none;
    }
    .sq-legal-capture {
      box-shadow: inset 0 0 0 4px rgba(248, 81, 73, 0.8) !important;
    }
  </style>
</head>
<body>
  <div class="grid">
    <div>
      <div class="card">
        <div class="board-row">
          <div id="evalWrap" class="eval-wrap" title="Stockfish Evaluation (White POV)">
            <div id="evalFill" class="eval-white-fill"></div>
            <div class="eval-midline"></div>
            <div id="evalLabel" class="eval-label bottom">0.0</div>
          </div>
          <div id="board" style="width: 420px"></div>
        </div>
        <div style="margin-top: 12px;">
          <input id="rating" type="number" value="800" style="width: 75px;" title="Your Elo" />
          <select id="side"><option value="white">Play White</option><option value="black">Play Black</option></select>
          <select id="promo" title="Promotion Piece">
            <option value="q">Promote: Queen</option>
            <option value="r">Promote: Rook</option>
            <option value="b">Promote: Bishop</option>
            <option value="n">Promote: Knight</option>
          </select>
          <br/>
          <button onclick="startGame()">New Game</button>
          <button class="secondary" onclick="getHint()">Hint</button>
          <button class="secondary" onclick="undoMove()">Undo</button>
        </div>
        <div id="liveFeedback" class="ok">Click or drag a piece to see legal moves.</div>
      </div>
    </div>

    <div>
      <div class="card">
        <h3>Import & Audit Games <span id="netStatus" style="font-size: 12px; font-weight: normal;"></span></h3>
        <select id="platform"><option value="lichess">Lichess</option><option value="chesscom">Chess.com</option></select>
        <input id="username" placeholder="Username" />
        <input id="maxGames" type="number" value="3" min="1" max="10" style="width: 60px;" />
        <button onclick="importGames()">Analyze Online Games</button>
        <div style="margin-top: 10px;">
          <input id="pgnFile" type="file" accept=".pgn,.txt" />
          <button class="secondary" onclick="importPgnFile()">Analyze PGN file (works offline)</button>
        </div>
        <div id="importOut" style="margin-top: 10px;"></div>
      </div>

      <div class="card">
        <h3>Weakness Profile & 7-Day Study Plan</h3>
        <input id="dailyMins" type="number" value="45" style="width: 70px;" /> mins/day
        <button onclick="loadStats()">Refresh Stats</button>
        <button class="secondary" onclick="buildPlan()">Generate Weekly Plan</button>
        <div id="statsOut" style="margin-top: 10px;"></div>
        <pre id="planOut"></pre>
      </div>
    </div>
  </div>

  <script src="/static/vendor/jquery.min.js"></script>
  <script src="/static/vendor/chess.js"></script>
  <script src="/static/vendor/chessboard-1.0.0.min.js"></script>
  <script>
    let game = new Chess();
    let selectedSquare = null;
    let lastMoveUci = null;
    let busy = false;

    const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    function playTone(freq, duration = 0.08, type = 'sine') {
      try {
        if (audioCtx.state === 'suspended') audioCtx.resume();
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = type;
        osc.frequency.value = freq;
        gain.gain.setValueAtTime(0.12, audioCtx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + duration);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start();
        osc.stop(audioCtx.currentTime + duration);
      } catch (e) {}
    }

    function updateEvalBar(evalBar) {
      if (!evalBar) return;
      const fill = document.getElementById('evalFill');
      const label = document.getElementById('evalLabel');
      const isFlipped = document.getElementById('evalWrap').classList.contains('flipped');
      fill.style.height = evalBar.white_pct + '%';
      label.innerText = evalBar.label;

      const whiteAhead = evalBar.white_pct >= 50;
      if (isFlipped) {
        label.className = 'eval-label ' + (whiteAhead ? 'top' : 'bottom');
      } else {
        label.className = 'eval-label ' + (whiteAhead ? 'bottom' : 'top');
      }
    }

    function clearMoveGuides() {
      $('#board .square-55d63').removeClass('sq-selected sq-legal-dot sq-legal-capture sq-hint');
    }

    function renderBoardDecorations() {
      $('#board .square-55d63').removeClass('sq-last-move sq-check');
      if (lastMoveUci && lastMoveUci.length >= 4) {
        $('#board .square-' + lastMoveUci.slice(0, 2)).addClass('sq-last-move');
        $('#board .square-' + lastMoveUci.slice(2, 4)).addClass('sq-last-move');
      }
      if (game.in_check()) {
        const turnColor = game.turn();
        const b = game.board();
        const files = 'abcdefgh';
        for (let r = 0; r < 8; r++) {
          for (let c = 0; c < 8; c++) {
            const p = b[r][c];
            if (p && p.type === 'k' && p.color === turnColor) {
              const sq = files[c] + (8 - r);
              $('#board .square-' + sq).addClass('sq-check');
            }
          }
        }
      }
    }

    function showLegalMoves(square) {
      clearMoveGuides();
      const moves = game.moves({ square: square, verbose: true });
      if (moves.length === 0) return false;
      $('#board .square-' + square).addClass('sq-selected');
      moves.forEach(m => {
        const sqEl = $('#board .square-' + m.to);
        if (m.captured) {
          sqEl.addClass('sq-legal-capture');
        } else {
          sqEl.addClass('sq-legal-dot');
        }
      });
      return true;
    }

    async function executeMove(source, target) {
      if (busy) return false;
      const promo = document.getElementById('promo').value;
      const move = game.move({ from: source, to: target, promotion: promo });
      if (!move) return false;

      busy = true;
      selectedSquare = null;
      clearMoveGuides();
      board.position(game.fen(), false);
      lastMoveUci = source + target;
      renderBoardDecorations();
      playTone(move.captured ? 220 : 340, 0.07, 'triangle');

      const box = document.getElementById('liveFeedback');
      box.className = 'ok';
      box.innerHTML = 'Analyzing move with Stockfish...';

      const res = await fetch('/api/move', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ uci: source + target + (move.promotion ? move.promotion : '') })
      });
      const data = await res.json();
      game.load(data.fen);
      board.position(data.fen);
      if (data.engine_uci) lastMoveUci = data.engine_uci;
      if (data.eval_bar) updateEvalBar(data.eval_bar);
      renderBoardDecorations();

      if (data.in_check) playTone(520, 0.14, 'sawtooth');
      else if (data.engine_move) playTone(290, 0.07, 'sine');

      if (data.coaching) {
        box.className = 'alert';
        lastCoachingDetail = data.coaching.detail;
        box.innerHTML = `<b>Mistake (-${data.coaching.cp_loss} cp):</b> Played <b>${data.coaching.played}</b>, best was <b>${data.coaching.best}</b>.<br>${data.coaching.note}` +
          `<br><button class="secondary" id="liveAiBtn" onclick="explainLive()">Explain with AI</button><div id="liveAi" style="margin-top: 8px;"></div>`;
      } else {
        box.className = 'ok';
        box.innerHTML = data.game_over ? `Game over: ${data.result}` : `Solid move! (-${data.cp_loss} cp, best: ${data.best_move}) Coach replied: <b>${data.engine_move || ''}</b>`;
      }
      busy = false;
      return true;
    }

    let board = Chessboard('board', {
      draggable: true,
      position: 'start',
      pieceTheme: '/static/vendor/img/chesspieces/wikipedia/{piece}.png',
      onDragStart: (source, piece) => {
        if (busy || game.game_over()) return false;
        if ((game.turn() === 'w' && piece.search(/^b/) !== -1) ||
            (game.turn() === 'b' && piece.search(/^w/) !== -1)) {
          return false;
        }
        selectedSquare = source;
        showLegalMoves(source);
      },
      onDrop: (source, target) => {
        if (source === target) return;
        const legal = game.moves({ square: source, verbose: true }).some(m => m.to === target);
        if (!legal) {
          clearMoveGuides();
          selectedSquare = null;
          return 'snapback';
        }
        executeMove(source, target);
      },
      onSnapEnd: () => {
        board.position(game.fen());
        renderBoardDecorations();
      }
    });

    $('#board').on('click', '.square-55d63', async function () {
      if (busy || game.game_over()) return;
      const sq = $(this).attr('data-square');
      if (!sq) return;

      if (selectedSquare && selectedSquare !== sq) {
        const moved = await executeMove(selectedSquare, sq);
        if (moved) return;
      }

      const piece = game.get(sq);
      if (piece && piece.color === game.turn()) {
        selectedSquare = sq;
        showLegalMoves(sq);
      } else {
        selectedSquare = null;
        clearMoveGuides();
      }
    });

    async function startGame() {
      const rating = parseInt(document.getElementById('rating').value || '800');
      const color = document.getElementById('side').value;
      const evalWrap = document.getElementById('evalWrap');
      if (color === 'black') evalWrap.classList.add('flipped');
      else evalWrap.classList.remove('flipped');

      const res = await fetch('/api/new_game', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ rating, color })
      });
      const data = await res.json();
      game.load(data.fen);
      selectedSquare = null;
      lastMoveUci = data.engine_uci || null;
      clearMoveGuides();
      board.orientation(color);
      board.position(data.fen);
      if (data.eval_bar) updateEvalBar(data.eval_bar);
      renderBoardDecorations();
      document.getElementById('liveFeedback').className = 'ok';
      document.getElementById('liveFeedback').innerText = 'Game started! Click or drag a piece to see legal moves.';
    }

    async function getHint() {
      const res = await fetch('/api/hint', { method: 'POST' });
      const data = await res.json();
      clearMoveGuides();
      if (data.uci && data.uci.length >= 4) {
        $('#board .square-' + data.uci.slice(0, 2)).addClass('sq-hint');
        $('#board .square-' + data.uci.slice(2, 4)).addClass('sq-hint');
      }
      document.getElementById('liveFeedback').innerText = data.hint;
    }

    async function undoMove() {
      const res = await fetch('/api/undo', { method: 'POST' });
      const data = await res.json();
      game.load(data.fen);
      selectedSquare = null;
      lastMoveUci = null;
      clearMoveGuides();
      board.position(data.fen);
      if (data.eval_bar) updateEvalBar(data.eval_bar);
      renderBoardDecorations();
    }

    function esc(t) {
      return String(t).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }

    function updateNetStatus() {
      const el = document.getElementById('netStatus');
      el.innerText = navigator.onLine ? '(online)' : '(offline: use a PGN file or saved games)';
    }
    window.addEventListener('online', updateNetStatus);
    window.addEventListener('offline', updateNetStatus);
    updateNetStatus();

    let lastCoachingDetail = null;
    let lastFindings = [];

    async function requestExplanation(detail, outEl, btn) {
      const label = btn.innerText;
      btn.disabled = true;
      btn.innerText = 'Asking the AI... (can take a minute on a slow computer)';
      outEl.innerText = '';
      try {
        const res = await fetch('/api/explain', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ detail: detail, rating: parseInt(document.getElementById('rating').value || '800') })
        });
        const data = await res.json();
        outEl.innerHTML = res.ok ? `<b>AI coach:</b> ${esc(data.note)}` : `<i>${esc(data.detail)}</i>`;
      } catch (err) {
        outEl.innerText = 'Could not reach the coach server. Is it still running?';
      }
      btn.disabled = false;
      btn.innerText = label;
    }

    function explainLive() {
      requestExplanation(lastCoachingDetail, document.getElementById('liveAi'), document.getElementById('liveAiBtn'));
    }

    function explainFinding(i) {
      requestExplanation(lastFindings[i], document.getElementById('ai' + i), document.getElementById('aiBtn' + i));
    }

    function showImportResult(data, out) {
      lastFindings = data.findings;
      out.innerHTML = (data.note ? `<i>${esc(data.note)}</i><br>` : '') +
        `Audited <b>${data.imported_games}</b> games, found <b>${data.mistakes_found}</b> key mistakes:<br>` +
        data.findings.map((f, i) => `<div class="alert"><b>${esc(f.game)} (Move ${f.move_num}):</b> ${esc(f.played_san)} → best <b>${esc(f.best_san)}</b> (-${f.cp_loss} cp)<br>${esc(f.note)}<br><button class="secondary" id="aiBtn${i}" onclick="explainFinding(${i})">Explain with AI</button><div id="ai${i}" style="margin-top: 8px;"></div></div>`).join('');
      loadStats();
    }

    async function importGames() {
      const out = document.getElementById('importOut');
      out.innerText = 'Fetching and auditing games with Stockfish...';
      let res;
      try {
        res = await fetch('/api/import', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            platform: document.getElementById('platform').value,
            username: document.getElementById('username').value,
            rating: parseInt(document.getElementById('rating').value || '800'),
            max_games: parseInt(document.getElementById('maxGames').value || '3')
          })
        });
      } catch (err) {
        out.innerText = 'Could not reach the coach server. Is it still running?';
        return;
      }
      const data = await res.json();
      if (!res.ok) { out.innerText = 'Error: ' + data.detail; return; }
      showImportResult(data, out);
    }

    async function importPgnFile() {
      const out = document.getElementById('importOut');
      const file = document.getElementById('pgnFile').files[0];
      const username = document.getElementById('username').value.trim();
      if (!file) { out.innerText = 'Choose a .pgn file first.'; return; }
      if (!username) { out.innerText = 'Enter your username exactly as it appears in the PGN.'; return; }
      out.innerText = 'Reading the file and auditing games with Stockfish...';
      let res;
      try {
        res = await fetch('/api/import_pgn', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            pgn_text: await file.text(),
            username: username,
            rating: parseInt(document.getElementById('rating').value || '800'),
            max_games: parseInt(document.getElementById('maxGames').value || '3')
          })
        });
      } catch (err) {
        out.innerText = 'Could not reach the coach server. Is it still running?';
        return;
      }
      const data = await res.json();
      if (!res.ok) { out.innerText = 'Error: ' + data.detail; return; }
      showImportResult(data, out);
    }

    async function loadStats() {
      const res = await fetch('/api/stats');
      const data = await res.json();
      document.getElementById('statsOut').innerHTML = '<b>Mistakes by Phase:</b> ' +
        (data.phases.map(p => `${p.phase}: ${p.count} (avg -${p.avg_loss} cp)`).join(' | ') || 'No data yet.');
    }

    async function buildPlan() {
      document.getElementById('planOut').innerText = 'Generating your training plan... (the AI can take a minute on a slow computer)';
      const res = await fetch('/api/plan', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          rating: parseInt(document.getElementById('rating').value || '800'),
          daily_minutes: parseInt(document.getElementById('dailyMins').value || '45')
        })
      });
      const data = await res.json();
      document.getElementById('planOut').innerText = data.plan;
    }
    loadStats();
  </script>
</body>
</html>"""

from puzzles import router as puzzle_router
app.include_router(puzzle_router)
