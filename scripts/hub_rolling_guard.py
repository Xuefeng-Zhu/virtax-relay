"""Latency veto for a synthetic 60s, 5 GET/s trial. Not production admission."""

from scripts.hub_capture_health import request_pressure
from server.hub.pressure import latency_mode


def _snapshot(rows, count):
    """Copy and validate the first count rows; raise ValueError if unusable."""
    if not isinstance(rows, (list, tuple)):
        raise ValueError("rows must be a list or tuple")
    prefix = [dict(row) if isinstance(row, dict) else None for row in rows[:count]]
    if len(prefix) != count:
        raise ValueError(f"short prefix: need {count}, got {len(prefix)}")
    for index, row in enumerate(prefix):
        if row is None:
            raise ValueError(f"row {index} is not a dict")
        sent, reply = row.get("sent_ms"), row.get("reply_ms", -1)
        valid = (
            row.get("id") == f"r{index}"
            and row.get("route") == "GET /orders"
            and type(row.get("attempt")) is int
            and row["attempt"] == 1
            and row.get("dataset_ok") is True
            and type(row.get("scheduled_ms")) is int
            and row["scheduled_ms"] == index * 200
            and type(sent) is int
            and index * 200 <= sent < 60_000
            and (reply is None or type(reply) is int and reply >= sent)
            and row.get("timeout") is (reply is None or reply - sent >= 3000)
        )
        if not valid:
            raise ValueError(f"bad or mismatched row {index}")
    return prefix


class RollingGuard:
    def __init__(self, baseline):
        if not isinstance(baseline, (list, tuple)) or len(baseline) != 300:
            raise ValueError("baseline must contain exactly 300 rows")
        self._baseline = _snapshot(baseline, 300)
        if any(r["timeout"] for r in self._baseline):
            raise ValueError("Unhealthy baseline")
        self._refusal = None
        self.decisions = []

    def check(self, slot, rows):
        """Return None to allow the slot, otherwise the latched refusal reason."""
        valid_slot = type(slot) is int and 0 <= slot <= 5
        # Allow two periods for the observer to drain completed futures. The
        # full run still counts every request, including both trailing sends.
        planned = max(0, slot * 50 - 2) if valid_slot else 0
        reason, metrics = self._refusal, None
        if reason is None:
            try:
                if not valid_slot:
                    raise ValueError("slot must be an integer from 0 to 5")
                if slot:
                    metrics = request_pressure(
                        {
                            "duration_ms": slot * 10000,
                            "planned_first": planned,
                            "timeout_ms": 3000,
                            "baseline": [dict(row) for row in self._baseline[:planned]],
                            "current": _snapshot(rows, planned),
                        }
                    )
                    _, reason = latency_mode(metrics)
            except (KeyError, TypeError, ValueError, OverflowError):
                reason = "invalid_observation"
            self._refusal = reason
        self.decisions.append(
            {
                "slot": slot if type(slot) is int else None,
                "planned": planned,
                "reason": reason,
                "metrics": metrics,
            }
        )
        return reason
