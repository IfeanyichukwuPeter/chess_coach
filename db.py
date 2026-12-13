import sqlite3
from pathlib import Path

DB_PATH = Path("chess_coach.db")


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


def log_mistake(source: str, game_id: str, phase: str, fen: str, played: str, best: str, cp_loss: int, facts: str, note: str):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            INSERT INTO mistakes (source, game_id, phase, fen, played_move, best_move, cp_loss, facts, coaching_note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (source, game_id, phase, fen, played, best, cp_loss, facts, note),
        )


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
            SELECT source, phase, played_move, best_move, cp_loss, coaching_note, fen
            FROM mistakes
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    return {
        "phases": [{"phase": r[0], "count": r[1], "avg_loss": r[2]} for r in phases],
        "recent": [
            {
                "source": r[0],
                "phase": r[1],
                "played": r[2],
                "best": r[3],
                "cp_loss": r[4],
                "note": r[5],
                "fen": r[6],
            }
            for r in recent
        ],
    }
