import sqlite3
from pathlib import Path

from tags import tag_mistake

DB_PATH = Path("chess_coach.db")


def _safe_tag(fen, played, best, facts):
    """A tagging problem should never stop a mistake from being saved."""
    try:
        return tag_mistake(fen, played, best, facts)
    except Exception:
        return "other"


def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS mistakes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT,
                game_id TEXT,
                phase TEXT,
                fen TEXT,
                played_move TEXT,
                best_move TEXT,
                cp_loss INTEGER,
                facts TEXT,
                coaching_note TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Older databases don't have the tag column yet: add it and label old rows.
        columns = [r[1] for r in conn.execute("PRAGMA table_info(mistakes)")]
        if "tag" not in columns:
            conn.execute("ALTER TABLE mistakes ADD COLUMN tag TEXT")
        untagged = conn.execute(
            "SELECT id, fen, played_move, best_move, facts FROM mistakes WHERE tag IS NULL"
        ).fetchall()
        for row_id, *details in untagged:
            conn.execute(
                "UPDATE mistakes SET tag = ? WHERE id = ?",
                (_safe_tag(*details), row_id),
            )


def log_mistake(
    source: str,
    game_id: str,
    phase: str,
    fen: str,
    played: str,
    best: str,
    cp_loss: int,
    facts: str,
    note: str,
) -> bool:
    """Save a mistake. Re-auditing the same imported game does not add it twice (live play always saves)."""
    with sqlite3.connect(DB_PATH) as conn:
        if source != "live_play":
            seen = conn.execute(
                "SELECT 1 FROM mistakes WHERE game_id = ? AND fen = ? AND played_move = ? AND source != 'live_play' LIMIT 1",
                (game_id, fen, played),
            ).fetchone()
            if seen:
                return False
        conn.execute(
            """
            INSERT INTO mistakes (source, game_id, phase, fen, played_move, best_move, cp_loss, facts, coaching_note, tag)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source,
                game_id,
                phase,
                fen,
                played,
                best,
                cp_loss,
                facts,
                note,
                _safe_tag(fen, played, best, facts),
            ),
        )
    return True


def get_weaknesses(games: int = 20):
    """(tag, count) pairs over the most recent games that have saved mistakes."""
    with sqlite3.connect(DB_PATH) as conn:
        return conn.execute(
            """
            SELECT tag, COUNT(*) AS cnt FROM mistakes
            WHERE game_id IN (
                SELECT game_id FROM mistakes
                GROUP BY game_id ORDER BY MAX(id) DESC LIMIT ?
            )
            GROUP BY tag ORDER BY cnt DESC
            """,
            (games,),
        ).fetchall()


def get_dashboard_stats(limit: int = 15):
    with sqlite3.connect(DB_PATH) as conn:
        phases = conn.execute("""
            SELECT phase, COUNT(*) as cnt, ROUND(AVG(cp_loss), 1) as avg_loss
            FROM mistakes
            GROUP BY phase
            ORDER BY cnt DESC
        """).fetchall()

        recent = conn.execute(
            """
            SELECT source, phase, played_move, best_move, cp_loss, coaching_note, fen, tag
            FROM mistakes
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    return {
        "phases": [{"phase": r[0], "count": r[1], "avg_loss": r[2]} for r in phases],
        "weaknesses": [{"tag": t, "count": c} for t, c in get_weaknesses()],
        "recent": [
            {
                "source": r[0],
                "phase": r[1],
                "played": r[2],
                "best": r[3],
                "cp_loss": r[4],
                "note": r[5],
                "fen": r[6],
                "tag": r[7],
            }
            for r in recent
        ],
    }
