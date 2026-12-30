import re

_MS = {'h': 3600000, 'm': 60000, 's': 1000, 'ms': 1}


def duration_ms(text: str) -> int:
    token = re.compile(r"([0-9]+)(h|ms|m|s)")
    position = total = 0
    while position < len(text):
        match = token.match(text, position)
        if not match:
            raise ValueError("invalid duration")
        number, unit = match.groups()
        total += int(number) * _MS[unit]
        position = match.end()
    if position == 0:
        raise ValueError("invalid duration")
    return total
