"""Label each mistake with one type. Run `python tags.py` to see your weaknesses."""

import re
import sqlite3
from collections import Counter

import chess

VALUES = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 100,
}

LABELS = {
    "allowed_mate": "Allowed checkmate",
    "missed_mate": "Missed mate in 1",
    "hanging_piece": "Hung a piece",
    "allowed_fork": "Allowed a fork",
    "missed_capture": "Missed a winning capture",
    "missed_fork": "Missed a fork",
    "lost_pawn": "Lost a pawn",
    "lost_later": "Lost material in 2-4 moves",
    "inaccuracy": "Small inaccuracy",
    "other": "Bigger positional error",
}


def _parse(board, text):
    for parse in (board.parse_san, board.parse_uci):
        try:
            return parse(text)
        except ValueError:
            pass
    return None


def _captured_value(board, move):
    if board.is_en_passant(move):
        return 1
    piece = board.piece_type_at(move.to_square)
    return VALUES[piece] if board.is_capture(move) else 0


def _exchange(board, square):
    """Material the side to move can win by capturing on `square`."""
    captures = [
        m for m in board.legal_moves if m.to_square == square and board.is_capture(m)
    ]
    if not captures:
        return 0
    move = min(captures, key=lambda m: VALUES[board.piece_type_at(m.from_square)])
    victim = VALUES[board.piece_type_at(square)]
    board.push(move)
    gain = max(0, victim - _exchange(board, square))
    board.pop()
    return gain


def _is_fork(board, move):
    """Does `move` land safely and attack two or more worthwhile targets?"""
    after = board.copy()
    after.push(move)
    square = move.to_square
    if _exchange(after, square) > 0:
        return False
    mover = after.piece_at(square)
    targets = 0
    for target in after.attacks(square):
        piece = after.piece_at(target)
        if not piece or piece.color == mover.color or piece.piece_type == chess.PAWN:
            continue
        undefended = not after.attackers(piece.color, target)
        if VALUES[piece.piece_type] > VALUES[mover.piece_type] or undefended:
            targets += 1
    return targets >= 2


def tag_mistake(fen, played_text, best_text, facts="", cp_loss=None):
    board = chess.Board(fen)
    played = _parse(board, played_text)
    best = _parse(board, best_text)
    if played is None:
        return "other"

    taken = _captured_value(board, played)
    after = board.copy()
    after.push(played)
    replies = list(after.legal_moves)

    def mates(move):
        test = after.copy()
        test.push(move)
        return test.is_checkmate()

    if "forced checkmate against you" in (facts or "") or any(map(mates, replies)):
        return "allowed_mate"

    if best:
        test = board.copy()
        test.push(best)
        if test.is_checkmate() and best != played:
            return "missed_mate"

    loss = (
        max(
            (
                _exchange(after, m.to_square)
                for m in replies
                if after.is_capture(m) and not after.is_en_passant(m)
            ),
            default=0,
        )
        - taken
    )
    if loss >= 2:
        return "hanging_piece"
    if best and best != played:
        gain = _captured_value(board, best)
        if gain:
            test = board.copy()
            test.push(best)
            if gain - _exchange(test, best.to_square) > max(0, taken):
                return "missed_capture"
    if any(_is_fork(after, m) for m in replies):
        return "allowed_fork"

    if best and best != played:
        if _is_fork(board, best):
            return "missed_fork"

    down = re.search(r"end up (\d+) point", facts or "")
    if down and int(down.group(1)) >= 2:
        return "lost_later"
    if loss == 1 or down:
        return "lost_pawn"
    return "inaccuracy" if cp_loss is not None and cp_loss < 150 else "other"


def load_mistakes(games=20):
    """Saved mistakes from the latest games, each with its tag (read-only)."""
    conn = sqlite3.connect("file:chess_coach.db?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT fen, played_move, best_move, facts, cp_loss FROM mistakes
        WHERE game_id IN (
            SELECT game_id FROM mistakes
            GROUP BY game_id ORDER BY MAX(id) DESC LIMIT ?
        )
        """,
        (games,),
    ).fetchall()
    conn.close()
    return [
        dict(
            r,
            tag=tag_mistake(
                r["fen"], r["played_move"], r["best_move"], r["facts"], r["cp_loss"]
            ),
        )
        for r in rows
    ]


def report(games=20):
    rows = load_mistakes(games)
    if not rows:
        print("No saved mistakes yet. Analyze some games first.")
        return
    print(f"Your mistakes over your last {games} games ({len(rows)} total):\n")
    for tag, count in Counter(r["tag"] for r in rows).most_common():
        print(f"  {LABELS[tag]:<28} {count:>3}  ({100 * count // len(rows)}%)")


if __name__ == "__main__":
    report()
