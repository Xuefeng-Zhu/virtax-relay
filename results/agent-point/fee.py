def fee(minutes: int) -> int:
    return min(1000,max(0,(minutes+14)//30)*125)
