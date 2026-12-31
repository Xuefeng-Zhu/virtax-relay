from .form_patch import parse_json
from .shop_patch import RejectedEdit, coding_prompt, patch

INITIAL_TAG = "code"
CORRECT_TAG = "correct"
CORRECT_KIND = "coding"

FEEDBACK_CAP = 500
FEEDBACK_EXPLANATION = (
    "limit format must be: max <maximum>, <available> remaining. "
    "Put the number BEFORE remaining. "
    "Reject the entire request only when combined > maximum."
)


def _body(answer):
    """Body string of a parsed answer dict, or None when absent."""
    if isinstance(answer, dict):
        return answer.get("body")
    return None


def _feedback(body):
    """Rejected body capped at 500 chars plus a fixed actionable explanation.

    Never includes stderr or raw validator output.
    """
    text = body if isinstance(body, str) else ""
    return text[:FEEDBACK_CAP] + "\n" + FEEDBACK_EXPLANATION


def implement(base, issue, change, ask, phase):
    """Validate one candidate edit, requesting at most one correction."""
    body = _body(change)
    try:
        return patch(base, body)
    except RejectedEdit:
        feedback = _feedback(body)
    raw = ask(CORRECT_TAG, CORRECT_KIND, coding_prompt(base, issue, previous=feedback))
    corrected = parse_json(raw)
    phase("recheck")
    return patch(base, _body(corrected))


def reproduce(base, issue, answers, turns):
    """Recompute b from recorded evidence, enforcing turns and prompts."""
    if not isinstance(answers, dict) or not isinstance(turns, dict):
        raise ValueError("evidence must be mappings keyed by tag")
    if INITIAL_TAG not in answers:
        raise ValueError("missing initial response")
    body = _body(answers[INITIAL_TAG])
    try:
        b = patch(base, body)
        rejected = False
        feedback = None
    except RejectedEdit:
        rejected = True
        feedback = _feedback(body)
    expected_answers = {INITIAL_TAG}
    expected_turns = {INITIAL_TAG}
    if rejected:
        expected_answers.add(CORRECT_TAG)
        expected_turns.add(CORRECT_TAG)
    if set(answers).intersection({INITIAL_TAG, CORRECT_TAG}) != expected_answers:
        raise ValueError("missing or extraneous responses")
    if set(turns).intersection({INITIAL_TAG, CORRECT_TAG}) != expected_turns:
        raise ValueError("missing or extraneous turns")
    if rejected:
        turn = turns[CORRECT_TAG]
        prompt = turn.get("prompt") if isinstance(turn, dict) else None
        if prompt != coding_prompt(base, issue, previous=feedback):
            raise ValueError("correct turn prompt mismatch")
        b = patch(base, _body(answers[CORRECT_TAG]))
    return b
