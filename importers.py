import io
import requests
import chess
import chess.engine
import chess.pgn
from analyzer import STOCKFISH_PATH, evaluate_move, generate_coaching_note
from db import log_mistake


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
    if not archives:
        return []
    latest_games = requests.get(archives[-1], headers=headers, timeout=15).json().get("games", [])
    return [g["pgn"] for g in latest_games[-max_games:] if "pgn" in g]


def audit_pgn_list(pgns: list[str], source: str, username: str, rating: int = 1200, threshold: int = 120) -> list[dict]:
    findings = []
    with chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH) as engine:
        for pgn_text in pgns:
            game = chess.pgn.read_game(io.StringIO(pgn_text))
            if not game:
                continue
            white = game.headers.get("White", "")
            black = game.headers.get("Black", "")
            game_label = f"{white} vs {black}"
            user_color = chess.WHITE if username.lower() in white.lower() else chess.BLACK

            board = game.board()
            for move in game.mainline_moves():
                if board.turn == user_color:
                    detail = evaluate_move(board, move, engine, depth=13)
                    if detail["cp_loss"] >= threshold:
                        note = generate_coaching_note(detail, rating)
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
                        findings.append({
                            "game": game_label,
                            "move_num": board.fullmove_number,
                            **detail,
                            "note": note,
                        })
                board.push(move)
    return findings
