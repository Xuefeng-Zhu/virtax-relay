def fee(minutes: int) -> int:
    return min(125 * ((minutes + 14) // 30), 1000)
