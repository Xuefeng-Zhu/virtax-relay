"""One-victim admission rule, shared by Fleet and the disposable native trial."""

from dataclasses import dataclass

MAX_INTERRUPTS = 1
AGING_MS = 10_000


@dataclass(frozen=True)
class Resources:
    cpu: int
    mib: int

    def __post_init__(self):
        if min(self.cpu, self.mib) < 0:
            raise ValueError("Resource observations cannot be negative")


@dataclass(frozen=True)
class Candidate:
    run_id: str
    size: Resources
    remaining_ms: int
    sleep_ms: int
    wake_ms: int
    lost_ms: int = 0
    interruptions: int = 0

    @property
    def cost(self):
        return self.sleep_ms + self.wake_ms + self.lost_ms


def choose_victim(needed: Resources, free: Resources, candidates: list[Candidate], *, slack_ms: int):
    """Inputs are eligible lower-priority owners. Never combine partial victims.

    Slack is time until the incoming job's target start. Waiting for any
    sufficient owner to finish is an alternative to interrupting the cheapest.
    """
    cpu = max(0, needed.cpu - free.cpu)
    mib = max(0, needed.mib - free.mib)
    if not (cpu or mib):
        return None
    fitting = [c for c in candidates if c.size.cpu >= cpu and c.size.mib >= mib]
    if not fitting or any(
        min(c.remaining_ms, c.sleep_ms, c.wake_ms, c.lost_ms, c.interruptions) < 0 for c in fitting
    ):
        return None
    wait = min(c.remaining_ms for c in fitting)
    if wait <= max(0, slack_ms):
        return None
    eligible = [c for c in fitting if c.interruptions < MAX_INTERRUPTS and c.cost < wait]
    return min(
        eligible, key=lambda c: (c.cost, c.size.mib - mib, c.size.cpu - cpu, c.run_id), default=None
    )
