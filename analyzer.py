import os
import requests
import chess
import chess.engine

STOCKFISH_PATH = os.getenv("STOCKFISH_PATH", "/usr/games/stockfish")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434/api/generate")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")

PIECE_VALUES = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
}


def pov_cp(info, color, clip=1000):
    """Eval in centipawns from `color`'s side, with mates and huge swings capped at +/-1000."""
    s = info["score"].pov(color).score(mate_score=clip)
    return max(-clip, min(clip, s))


def detect_phase(board: chess.Board) -> str:
    non_pawn = sum(
        len(board.pieces(pt, c)) * val
        for pt, val in [
            (chess.QUEEN, 9),
            (chess.ROOK, 5),
            (chess.BISHOP, 3),
            (chess.KNIGHT, 3),
        ]
        for c in (chess.WHITE, chess.BLACK)
    )
    if board.fullmove_number <= 10 and non_pawn >= 54:
        return "opening"
    if non_pawn <= 24:
        return "endgame"
    return "middlegame"


def extract_board_facts(
    board_before: chess.Board, played_move: chess.Move, best_move: chess.Move | None
) -> str:
    facts = []
    user_color = board_before.turn
    opp_color = not user_color

    board_after = board_before.copy()
    is_capture = board_before.is_capture(played_move)
    gives_check = board_before.gives_check(played_move)
    board_after.push(played_move)

    if is_capture:
        facts.append("Your move captured a piece.")
    if gives_check:
        facts.append("Your move gave check.")
    if board_after.is_checkmate():
        facts.append("Your move delivered checkmate.")

    hanging = []
    for sq, piece in board_after.piece_map().items():
        if piece.color == user_color and piece.piece_type != chess.KING:
            attackers = board_after.attackers(opp_color, sq)
            defenders = board_after.attackers(user_color, sq)
            if attackers and not defenders:
                hanging.append(
                    f"undefended {chess.piece_name(piece.piece_type)} on {chess.square_name(sq)}"
                )
            elif attackers:
                min_att = min(
                    PIECE_VALUES.get(board_after.piece_type_at(a), 10)
                    for a in attackers
                )
                own_val = PIECE_VALUES.get(piece.piece_type, 0)
                if min_att < own_val:
                    hanging.append(
                        f"{chess.piece_name(piece.piece_type)} on {chess.square_name(sq)} attacked by lesser piece"
                    )

    if hanging:
        facts.append("Leaves vulnerable: " + ", ".join(hanging[:3]) + ".")

    if best_move:
        if board_before.is_capture(best_move):
            facts.append(
                f"Engine choice {board_before.san(best_move)} captures material."
            )
        if board_before.gives_check(best_move):
            facts.append(f"Engine choice {board_before.san(best_move)} gives check.")

    return (
        " ".join(facts)
        if facts
        else "Positional or tempo concession with no immediate hanging piece."
    )


def evaluate_move(
    board_before: chess.Board,
    move: chess.Move,
    engine: chess.engine.SimpleEngine,
    depth: int = 15,
) -> dict:
    user_color = board_before.turn

    info_before = engine.analyse(board_before, chess.engine.Limit(depth=depth))
    score_before = pov_cp(info_before, user_color)

    board_after = board_before.copy()
    board_after.push(move)
    info_after = engine.analyse(board_after, chess.engine.Limit(depth=depth))
    score_after = pov_cp(info_after, user_color)

    cp_loss = max(0, score_before - score_after)
    pv = info_before.get("pv", [])
    best_move = pv[0] if pv else None

    temp = board_before.copy()
    pv_san = []
    for m in pv[:5]:
        if m in temp.legal_moves:
            pv_san.append(temp.san(m))
            temp.push(m)
        else:
            break

    facts = extract_board_facts(board_before, move, best_move)

    return {
        "phase": detect_phase(board_before),
        "fen": board_before.fen(),
        "played_san": board_before.san(move),
        "best_san": board_before.san(best_move) if best_move else "N/A",
        "cp_loss": cp_loss,
        "pv_san": " ".join(pv_san),
        "facts": facts,
    }


def query_ollama(prompt: str) -> str | None:
    try:
        resp = requests.post(
            OLLAMA_URL,
            json={
                "model": OLLAMA_MODEL,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0.2},
            },
            timeout=2,
        )
        resp.raise_for_status()
        return resp.json().get("response", "").strip()
    except Exception:
        return None


def generate_coaching_note(detail: dict, rating: int = 1200) -> str:
    deterministic_summary = (
        f"{detail['played_san']} loses ~{detail['cp_loss']} centipawns. "
        f"{detail['facts']} "
        f"Best was {detail['best_san']} (line: {detail['pv_san']})."
    )

    prompt = (
        f"You are a concise chess coach helping a ~{rating} Elo player.\n"
        f"Use ONLY the verified engine facts below. Do not invent tactics or pins not listed.\n"
        f"Phase: {detail['phase']}\n"
        f"Played: {detail['played_san']} (-{detail['cp_loss']} cp)\n"
        f"Verified board facts: {detail['facts']}\n"
        f"Best move: {detail['best_san']} | Engine line: {detail['pv_san']}\n"
        "In 3 short sentences: (1) explain why the played move loses ground, "
        "(2) explain what the best move accomplishes, and (3) state one practical takeaway."
    )
    llm_reply = query_ollama(prompt)
    return llm_reply if llm_reply else deterministic_summary
