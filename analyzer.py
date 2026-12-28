import os
import random
import requests
import chess
import chess.engine

STOCKFISH_PATH = os.getenv("STOCKFISH_PATH", "/usr/games/stockfish")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434/api/generate")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "gemma3:1b")
# Seconds to wait for the model. A small model on a CPU can take a while, especially on the first answer.
OLLAMA_TIMEOUT = float(os.getenv("OLLAMA_TIMEOUT", "180"))

PIECE_VALUES = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
}


# --- Sparring partner strength -------------------------------------------------
# Stockfish can't be set weaker than 1320 Elo (UCI_Elo / Skill Level 0 is its floor).
# Below that we keep the floor engine but replace some of its moves with a random legal
# move. How much that costs was measured by self-play against the 1320 setting
# (100-300 games per step, depth-1 search; accurate to roughly +/-50 Elo):
#   random-move rate -> Elo below the floor
ENGINE_FLOOR_ELO = 1320
OPPONENT_BOOST = 150  # the opponent plays this many Elo above the rating you enter
_WEAKNESS_TABLE = [
    (0.00, 0),
    (0.05, 90),
    (0.10, 190),
    (0.20, 265),
    (0.30, 380),
    (0.40, 490),
    (0.50, 590),
    (0.65, 720),
    (0.80, 830),
]


def random_move_probability(target_elo: float) -> float:
    """Chance that the opponent plays a random legal move instead of the floor engine's move."""
    gap = ENGINE_FLOOR_ELO - target_elo
    if gap <= 0:
        return 0.0
    if gap >= _WEAKNESS_TABLE[-1][1]:
        return _WEAKNESS_TABLE[-1][0]
    for (p0, g0), (p1, g1) in zip(_WEAKNESS_TABLE, _WEAKNESS_TABLE[1:]):
        if g0 <= gap <= g1:
            return p0 + (p1 - p0) * (gap - g0) / (g1 - g0)
    return 0.0


def opponent_move(
    engine: chess.engine.SimpleEngine, board: chess.Board, player_rating: int
) -> chess.Move:
    """Pick the engine opponent's move, a little stronger than the player's rating."""
    target = player_rating + OPPONENT_BOOST
    try:
        if target >= ENGINE_FLOOR_ELO:
            engine.configure(
                {"UCI_LimitStrength": True, "UCI_Elo": min(2800, int(target))}
            )
            return engine.play(board, chess.engine.Limit(time=0.35)).move
        engine.configure({"UCI_LimitStrength": True, "UCI_Elo": ENGINE_FLOOR_ELO})
        if random.random() < random_move_probability(target):
            return random.choice(list(board.legal_moves))
        return engine.play(board, chess.engine.Limit(depth=1)).move
    finally:
        engine.configure({"UCI_LimitStrength": False})  # keep analysis at full strength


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

    return " ".join(facts) if facts else NO_FACTS


NO_FACTS = "Positional or tempo concession with no immediate hanging piece."


def material(board: chess.Board, color: bool) -> int:
    return sum(val * len(board.pieces(pt, color)) for pt, val in PIECE_VALUES.items())


def describe_refutation(
    board_after: chess.Board, pv: list, score_pov, user_color: bool, max_plies: int = 4
):
    """What can the opponent do right after the user's move?

    `board_after` is the position after the user's move (opponent to move), `pv` is the
    engine's best line from there, and `score_pov` is the engine score from the user's side.
    Returns (line_san, facts_text); both are empty strings when there is nothing to report.
    """
    opp_color = not user_color
    line, temp, san_moves = [], board_after.copy(), []
    for m in pv[:max_plies]:
        if m not in temp.legal_moves:
            break
        san_moves.append(temp.san(m))
        temp.push(m)
        line.append(m)
    if not line:
        return "", ""

    facts = []
    first, reply_san = line[0], san_moves[0]

    if board_after.is_capture(first):
        if board_after.is_en_passant(first):
            facts.append(
                f"The opponent's best reply {reply_san} captures your pawn en passant."
            )
        else:
            victim = chess.piece_name(board_after.piece_type_at(first.to_square))
            facts.append(
                f"The opponent's best reply {reply_san} captures your {victim} on {chess.square_name(first.to_square)}."
            )
    elif board_after.gives_check(first):
        facts.append(f"The opponent's best reply {reply_san} gives check.")

    # Net material swing over complete exchanges (an even number of half-moves),
    # so a capture that is recaptured on the next move isn't counted as a win.
    n = len(line) - (len(line) % 2)
    if n:
        after_line = board_after.copy()
        for m in line[:n]:
            after_line.push(m)
        swing = (
            material(board_after, user_color) - material(after_line, user_color)
        ) - (material(board_after, opp_color) - material(after_line, opp_color))
        if swing >= 1:
            facts.append(
                f"In the engine's line (next {n} half-moves) you end up {swing} point(s) down in material "
                f"(pawn=1, knight/bishop=3, rook=5, queen=9)."
            )

    if score_pov is not None and score_pov.is_mate() and score_pov.mate() < 0:
        facts.append(
            f"The engine sees a forced checkmate against you in {abs(score_pov.mate())}."
        )

    return " ".join(san_moves), " ".join(facts)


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
    refutation_san, refutation_facts = describe_refutation(
        board_after,
        info_after.get("pv", []),
        info_after["score"].pov(user_color),
        user_color,
    )
    if refutation_facts:
        facts = refutation_facts if facts == NO_FACTS else f"{facts} {refutation_facts}"

    return {
        "phase": detect_phase(board_before),
        "fen": board_before.fen(),
        "played_san": board_before.san(move),
        "best_san": board_before.san(best_move) if best_move else "N/A",
        "cp_loss": cp_loss,
        "pv_san": " ".join(pv_san),
        "refutation_san": refutation_san,
        "facts": facts,
    }


def ollama_generate(prompt: str, timeout: float | None = None, num_predict: int = 200):
    """Ask the local Ollama model. Returns (text, None) on success or (None, explanation) on failure."""
    wait = timeout or OLLAMA_TIMEOUT
    try:
        resp = requests.post(
            OLLAMA_URL,
            json={
                "model": OLLAMA_MODEL,
                "prompt": prompt,
                "stream": False,
                "keep_alive": "10m",  # keep the model in memory between questions
                "options": {"temperature": 0.2, "num_predict": num_predict},
            },
            timeout=(
                3,
                wait,
            ),  # (connect, read): fail fast if Ollama isn't running, wait patiently if it is
        )
    except requests.exceptions.ConnectionError:
        return (
            None,
            "Ollama isn't running. Start it in a separate terminal with: ollama serve",
        )
    except requests.exceptions.Timeout:
        return None, (
            f"The model didn't finish within {int(wait)} seconds. The first answer after starting is the slowest "
            "because the model has to load, so try again. If it keeps happening, use a smaller model or raise OLLAMA_TIMEOUT."
        )
    except requests.exceptions.RequestException as exc:
        return None, f"Couldn't reach Ollama: {exc}"

    if resp.status_code == 404:
        return (
            None,
            f"The model '{OLLAMA_MODEL}' isn't downloaded yet. Run: ollama pull {OLLAMA_MODEL}",
        )
    if not resp.ok:
        try:
            problem = resp.json().get("error") or resp.text
        except ValueError:
            problem = resp.text
        return None, f"Ollama error: {str(problem)[:300]}"

    text = (resp.json().get("response") or "").strip()
    return (
        (text, None)
        if text
        else (None, "The model returned an empty answer. Try again.")
    )


def query_ollama(prompt: str, timeout: float | None = None) -> str | None:
    text, _ = ollama_generate(prompt, timeout)
    return text


def deterministic_note(detail: dict) -> str:
    """Instant, plain-text note built only from verified engine facts. Needs no model."""
    return (
        f"{detail['played_san']} loses ~{detail['cp_loss']} centipawns. "
        f"{detail['facts']} "
        + (
            f"Opponent's best reply line: {detail['refutation_san']}. "
            if detail.get("refutation_san")
            else ""
        )
        + f"Best was {detail['best_san']} (line: {detail['pv_san']})."
    )


def coach_prompt(detail: dict, rating: int) -> str:
    return (
        f"You are a concise chess coach helping a ~{rating} Elo player.\n"
        f"Use ONLY the verified engine facts below. Do not invent tactics or pins not listed.\n"
        f"Phase: {detail['phase']}\n"
        f"Played: {detail['played_san']} (-{detail['cp_loss']} cp)\n"
        f"Verified board facts: {detail['facts']}\n"
        f"Best move: {detail['best_san']} | Engine line: {detail['pv_san']}\n"
        f"Opponent's best reply after the played move: {detail.get('refutation_san') or 'none found'}\n"
        "In 3 short sentences: (1) explain why the played move loses ground, using the opponent's best reply, "
        "(2) explain what the best move accomplishes, and (3) state one practical takeaway.\n"
        "Write plain English for a beginner: no markdown, no bullet points, and do not mention centipawns or engine scores."
    )


def explain_with_ai(detail: dict, rating: int = 800):
    """On-demand AI explanation. Returns (text, None) or (None, reason it failed)."""
    return ollama_generate(coach_prompt(detail, rating))


def generate_coaching_note(
    detail: dict, rating: int = 800, use_llm: bool = False
) -> str:
    """Plain-text note by default. Pass use_llm=True to wait for the local model instead."""
    if use_llm:
        text, _ = ollama_generate(coach_prompt(detail, rating))
        if text:
            return text
    return deterministic_note(detail)
