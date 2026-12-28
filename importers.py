import io
import json
from pathlib import Path

import requests
import chess
import chess.engine
import chess.pgn
from analyzer import STOCKFISH_PATH, evaluate_move, generate_coaching_note
from db import log_mistake
from progress import record_game

CACHE_DIR = Path(__file__).resolve().parent / "pgn_cache"
CACHE_LIMIT = 200  # games remembered per account


def _cache_path(platform: str, username: str) -> Path:
    safe = "".join(c for c in username.lower() if c.isalnum() or c in "-_")
    return CACHE_DIR / f"{platform}_{safe}.json"


def load_cached_pgns(
    platform: str, username: str, limit: int | None = None
) -> list[str]:
    """Games saved by earlier online imports (newest first). Empty if there are none."""
    try:
        games = json.loads(_cache_path(platform, username).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return games[:limit] if limit else games


def save_pgn_cache(platform: str, username: str, pgns: list[str]) -> None:
    """Remember fetched games so they can still be audited with no internet."""
    if not pgns:
        return
    fresh = set(pgns)
    merged = list(pgns) + [
        g for g in load_cached_pgns(platform, username) if g not in fresh
    ]
    CACHE_DIR.mkdir(exist_ok=True)
    _cache_path(platform, username).write_text(
        json.dumps(merged[:CACHE_LIMIT]), encoding="utf-8"
    )


def player_color(game: chess.pgn.Game, username: str):
    """Side the user played (exact username, ignoring case), or None if they weren't in this game."""
    name = username.strip().casefold()
    if game.headers.get("White", "").strip().casefold() == name:
        return chess.WHITE
    if game.headers.get("Black", "").strip().casefold() == name:
        return chess.BLACK
    return None


def split_pgn_text(text: str, limit: int = 500) -> list[str]:
    """Split the contents of a .pgn file into individual games (skips empty ones)."""
    handle, games = io.StringIO(text), []
    while len(games) < limit:
        game = chess.pgn.read_game(handle)
        if game is None:
            break
        if game.next() is not None:
            games.append(str(game))
    return games


def games_played_by(pgns: list[str], username: str) -> list[str]:
    mine = []
    for pgn_text in pgns:
        game = chess.pgn.read_game(io.StringIO(pgn_text))
        if game and player_color(game, username) is not None:
            mine.append(pgn_text)
    return mine


def fetch_lichess_pgns(username: str, max_games: int = 5) -> list[str]:
    url = f"https://lichess.org/api/games/user/{username}"
    headers = {"Accept": "application/x-chess-pgn"}
    params = {"max": max_games, "moves": "true", "pgnInJson": "false"}
    r = requests.get(url, headers=headers, params=params, timeout=20)
    r.raise_for_status()
    return [g.strip() for g in r.text.strip().split("\n\n\n") if g.strip()]


def fetch_chesscom_pgns(username: str, max_games: int = 5) -> list[str]:
    headers = {"User-Agent": "PersonalAIChessCoach/2.0"}
    archives_resp = requests.get(
        f"https://api.chess.com/pub/player/{username}/games/archives",
        headers=headers,
        timeout=15,
    )
    archives_resp.raise_for_status()
    archives = archives_resp.json().get("archives", [])
    # Walk back month by month until there are enough games.
    pgns = []
    for url in reversed(archives):
        games = requests.get(url, headers=headers, timeout=15).json().get("games", [])
        pgns += [g["pgn"] for g in reversed(games) if "pgn" in g]
        if len(pgns) >= max_games:
            break
    return pgns[:max_games]


def audit_pgn_list(
    pgns: list[str], source: str, username: str, rating: int = 800, threshold: int = 120
) -> list[dict]:
    findings = []
    with chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH) as engine:
        for pgn_text in pgns:
            game = chess.pgn.read_game(io.StringIO(pgn_text))
            if not game:
                continue
            white = game.headers.get("White", "")
            black = game.headers.get("Black", "")
            game_label = f"{white} vs {black}"
            user_color = player_color(game, username)
            if user_color is None:
                continue

            first_finding = len(findings)
            board = game.board()
            for move in game.mainline_moves():
                if board.turn == user_color:
                    detail = evaluate_move(board, move, engine, depth=13)
                    if detail["cp_loss"] >= threshold:
                        note = generate_coaching_note(
                            detail, rating
                        )  # instant plain-text note; AI explanation is on demand
                        log_mistake(
                            source=source,
                            game_id=game_label,
                            phase=detail["phase"],
                            fen=detail["fen"],
                            played=detail["played_san"],
                            best=detail["best_san"],
                            cp_loss=detail["cp_loss"],
                            facts=detail["facts"],
                            note=note,
                        )
                        findings.append(
                            {
                                "game": game_label,
                                "move_num": board.fullmove_number,
                                **detail,
                                "note": note,
                            }
                        )
                board.push(move)
            record_game(game, user_color, findings[first_finding:])
    return findings
