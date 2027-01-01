"""R02 persistent queue promotion for a private, disposable two-node Redis trial."""

from scripts.hub_orders import REDIS
from scripts.hub_protection import wait
from scripts.hub_protection_redis import Redis
from server.hub.data_fence import RedisFence
from server.hub_protection import redis_gap, require

PREFIX = [(101, 1, "a"), (103, 1, "a")]
HELD = dict(channel="queue", generation=1, old_host="a", target="b", blocked=True)
PROBE = "acknowledged-after-replica-disconnect"


class ProtectedQueue(Redis):
    """Use only master and replica. Keep local observations possible during a link cut."""

    def __init__(self, lab, scope_key):
        self.lab = lab
        self.scope = tuple(scope_key.split("|"))
        self.diagnostic = "relay:r02:{" + scope_key + "}:operator-gap-probe"
        self.proof = {}

    def call(self, name, *args, local=True, raw=False):
        return super().call(name, *args, local=True, raw=raw)

    def _queue(self, name):
        # RedisFence reads use only HMGET and LRANGE, including on the read-only replica.
        def read(command, *args):
            require(command == "EVAL", "Unexpected queue inspection")
            return self.call(name, "EVAL_RO", *args)

        return RedisFence(read, self.scope)

    def _aof(self, name, *, empty=False):
        config = self.call(name, "CONFIG", "GET", "appendonly", "appendfsync")
        require(config == {"appendonly": "yes", "appendfsync": "always"}, "Unsafe queue policy")

        def ready():
            status = self.info(name, "persistence")
            require(
                status["aof_enabled"] == "1" and status["aof_last_write_status"] == "ok",
                "Queue persistence unavailable",
            )
            size = int(status["aof_current_size"])
            if (size or empty) and status["aof_rewrite_in_progress"] == status[
                "aof_rewrite_scheduled"
            ] == "0":
                return status

        return int(wait(ready, "settled queue AOF")["aof_current_size"])

    def boot(self):
        for name in ("master", "replica"):
            self.lab.start(name, REDIS)
            super().boot(name, follow=name == "replica")
        wait(lambda: self.info("replica")["master_link_status"] == "up", "Redis replication")
        for name in ("master", "replica"):
            require(self.call(name, "DBSIZE") == 0, "Expected an empty private queue")
            self._aof(name, empty=True)

    def _held(self, name):
        queue = self._queue(name)
        orders = queue.orders()
        witness = queue.witness()
        require(orders == PREFIX, "Incomplete queue prefix")
        require(queue.writer() is None and witness == HELD, "Missing replicated queue halt")
        keys = {"fence": witness}
        if (value := self.call(name, "GET", self.diagnostic)) is not None:
            keys[self.diagnostic] = value
        return {"keys": keys, "queue": [str(row[0]) for row in orders]}

    def promote(self):
        prefix = self._held("master")
        require(self.diagnostic not in prefix["keys"], "Dirty diagnostic key")
        stable = self.progress("master")
        wait(lambda: self.progress("replica")["offset"] >= stable["offset"], "replicated halt")
        self.proof["replica_aof_bytes"] = self._aof("replica")
        require(self._held("replica") == prefix, "Replicated queue mismatch")
        self.lab.disconnect(self)
        wait(
            lambda: (
                self.info("master")["connected_slaves"] == "0"
                and self.info("replica")["master_link_status"] == "down"
            ),
            "Redis replica link cut",
        )
        peer = self.progress("replica")
        require(peer["id"] == stable["id"] and peer["offset"] >= stable["offset"], "Foreign replica")
        # The operator writes a separate diagnostic key. No client order bypasses the held fence.
        require(self.call("master", "SET", self.diagnostic, PROBE, "NX") == "OK", "Missing probe ACK")
        before = self._held("master")
        source = self.progress("master")
        require(before["keys"].get(self.diagnostic) == PROBE, "Probe readback failed")
        require(self._held("replica") == prefix, "Queue changed during partition")
        self.proof["primary_stop"] = self.lab.crash("master")
        require(self.call("replica", "REPLICAOF", "NO", "ONE") == "OK", "Redis promotion failed")
        self.lab.reconnect()
        require(self.info("replica")["role"] == "master", "Unexpected promoted role")
        require(self._held("replica") == prefix, "Promotion lost the queue fence")
        run_id = self.info("replica", "server")["run_id"]
        self.proof["successor_stop"] = self.lab.crash("replica")
        self.lab.restart("replica")
        super().boot("replica")
        require(self.info("replica", "server")["run_id"] != run_id, "Redis did not restart")
        self.proof["reloaded_aof_bytes"] = self._aof("replica")
        after = self._held("replica")
        require(after == prefix, "AOF lost the held queue")
        observation = dict(
            source=source, replica=peer, before=before, after=after, consumed=[], uncertain=[]
        )
        report = redis_gap(**observation)
        require(
            report["observed_gap_bytes"] > 0
            and report["missing_keys"] == [self.diagnostic]
            and not report["missing_queue_items"]
            and not report["stale_keys"],
            "Unexpected Redis loss",
        )
        self.proof.update(replicated_through=stable, held=after, diagnostic_loss=report)
        return {"mode": "persistent", "observation": observation}

    def check_after(self):
        require("diagnostic_loss" in self.proof, "Missing promotion evidence")
        require(self.info("replica")["role"] == "master", "Lost Redis authority")
        queue = self._queue("replica")
        orders, writer = queue.orders(), queue.writer()
        require(writer == (2, "b") and queue.witness() == HELD, "Missing writer transition")
        require(orders == PREFIX + [(106, 2, "b"), (109, 2, "b")], "Unexpected queue effects")
        require(self.call("replica", "GET", self.diagnostic) is None, "Lost probe reappeared")
        return dict(self.proof, orders=orders, writer=writer, aof_bytes=self._aof("replica"))
