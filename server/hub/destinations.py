"""Coordinate writer changes at all four destinations behind a draining route."""

from ..hub_recovery import CHANNELS, RecoveryError, require
from .data_fence import PostgresFence


class Ingress(PostgresFence):
    channel = "route"


class DeliverySink(PostgresFence):
    channel = "external"


class Destinations:
    """Old ingress closes first. New ingress opens only after every write fence moves."""

    def __init__(self, scope, source, target, channels, *, reservation, health, notify):
        require(
            source != target
            and set(channels) == set(CHANNELS)
            and all(dest.channel == name and dest.scope == scope for name, dest in channels.items()),
            "Mismatched recovery destinations",
        )
        self.scope, self.source, self.target = scope, source, target
        self.channels = dict(channels)
        self.capacity, self.healthy, self.notify = reservation, health, notify

    def _scope(self, op):
        require((op.project_id, op.environment_id) == self.scope, "Mismatched recovery scope")

    def writer(self):
        writers = [dest.writer() for dest in self.channels.values()]
        require(all(value == writers[0] for value in writers), "Partial writer transition")
        return writers[0]

    def halt(self, op):
        self._scope(op)
        # Even if one destination is unavailable, attempt all the other stops.
        missing = []
        for name in ("route", "external", "queue", "storage"):
            try:
                self.channels[name].halt(op.generation, self.source, self.target)
            except (OSError, RecoveryError):
                missing.append(name)
        if missing:
            raise OSError("Destination halt not confirmed")

    def block(self, op, channel, target):
        self._scope(op)
        require(target == self.target and channel in CHANNELS, "Wrong isolation target")
        self.channels[channel].halt(op.generation, self.source, target)

    def witness(self, channel):
        return self.channels[channel].witness()

    def activate(self, op, target, revision):
        self._scope(op)
        require(
            target == self.target
            and self.writer() is None
            and self.capacity(target) is True
            and self.healthy(revision) is True,
            "Unverified writer reservation",
        )
        for channel in CHANNELS:
            require(
                self.witness(channel)
                == dict(
                    channel=channel,
                    generation=op.generation,
                    old_host=self.source,
                    target=target,
                    blocked=True,
                ),
                "Expired destination witness",
            )
        for channel in ("storage", "queue", "external"):
            self.channels[channel].promote(op.generation, self.source, target)
        require(
            all(
                self.channels[channel].writer() == (op.generation + 1, target)
                for channel in ("storage", "queue", "external")
            )
            and self.capacity(target) is True
            and self.healthy(revision) is True,
            "Successor not ready",
        )
        self.channels["route"].promote(op.generation, self.source, target)
