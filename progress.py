"""Track mistakes per game over time. Run: python progress.py"""

import hashlib
import sqlite3
import time
from datetime import date, timedelta

from tags import tag_mistake

MATERIAL_TAGS = {"hanging_piece", "lost_pawn", "lost_later"}


def _connect():
    conn = sqlite3.connect("chess_coach.db")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS games (key TEXT PRIMARY KEY, played_on TEXT, "
        "moves INTEGER, mistakes INTEGER, material INTEGER)"
    )
    return conn


def record_game(game, color, findings):
    """Save one audited game, clean or not. Auditing it again replaces the old row."""
    moves = list(game.mainline_moves())
    my_moves = sum(1 for i in range(len(moves)) if ((i % 2 == 0) == color))
    raw = game.headers.get("UTCDate") or game.headers.get("Date", "")
    try:
        played_on = date.fromisoformat(raw.replace(".", "-")).isoformat()
    except ValueError:
        played_on = None
    identity = "|".join(
        [
            game.headers.get(h, "")
            for h in ("White", "Black", "UTCDate", "UTCTime", "Date")
        ]
        + [m.uci() for m in moves]
    )
    material = sum(
        tag_mistake(f["fen"], f["played_san"], f["best_san"], f["facts"], f["cp_loss"])
        in MATERIAL_TAGS
        for f in findings
    )
    with _connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO games VALUES (?, ?, ?, ?, ?)",
            (
                hashlib.sha1(identity.encode()).hexdigest(),
                played_on,
                my_moves,
                len(findings),
                material,
            ),
        )


def record_live(session, detail):
    """Update the row for the game being played against the coach, after each of your moves."""
    key = session.setdefault("game_id", f"Coach {time.time_ns()}")
    stats = session.setdefault("stats", {"moves": 0, "mistakes": 0, "material": 0})
    stats["moves"] += 1
    if detail["cp_loss"] >= 120:  # same bar as imported games, so the numbers compare
        stats["mistakes"] += 1
        tag = tag_mistake(
            detail["fen"],
            detail["played_san"],
            detail["best_san"],
            detail["facts"],
            detail["cp_loss"],
        )
        stats["material"] += tag in MATERIAL_TAGS
    with _connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO games VALUES (?, ?, ?, ?, ?)",
            (
                key,
                date.today().isoformat(),
                stats["moves"],
                stats["mistakes"],
                stats["material"],
            ),
        )


def report():
    with _connect() as conn:
        rows = conn.execute(
            "SELECT played_on, moves, mistakes, material FROM games WHERE played_on IS NOT NULL"
        ).fetchall()
    if not rows:
        print("No games recorded yet. Analyze some games first.")
        return
    weeks = {}
    for played_on, moves, mistakes, material in rows:
        day = date.fromisoformat(played_on)
        total = weeks.setdefault(day - timedelta(days=day.weekday()), [0, 0, 0, 0])
        for i, value in enumerate((1, moves, mistakes, material)):
            total[i] += value
    print("Week of      Games  Mistakes/game  Material/game  Mistakes per 100 moves")
    for week, (games, moves, mistakes, material) in sorted(weeks.items()):
        print(
            f"{week}  {games:>5}  {mistakes / games:>13.1f}  {material / games:>13.1f}  "
            f"{100 * mistakes / max(moves, 1):>22.1f}"
        )


if __name__ == "__main__":
    report()
