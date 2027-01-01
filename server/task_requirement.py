"""Review text shared by the local task API and the offline draft verifiers."""


def validate_requirement(text: str) -> str:
    if (
        not isinstance(text, str)
        or not 1 <= len(text) <= 500
        or text != text.strip()
        or "\x00" in text
    ):
        raise ValueError("Task requirement must contain 1 to 500 characters.")
    return text
