"""Run the partition, promotion and successor writes against one fresh set of databases."""

from server.hub_recovery import verify_takeover

from .hub_fence_pg import ProtectedOrders
from .hub_fence_redis import ProtectedQueue
from .hub_orders import PG, REDIS, require, write
from .hub_protection import Lab


class Protection(Lab):
    """The parent trial owns the network, credentials and exactly these new containers."""

    def __init__(self, trial):
        self.trial, self.output = trial, trial.output
        self.network, self.ids = trial.networks["backend"], trial.ids
        scope = trial.name + "|production"
        self.pg = ProtectedOrders(self, scope)
        self.queue = ProtectedQueue(self, scope)

    def start(self, alias, image):
        require(alias not in self.ids and image in (PG, REDIS), "Unknown backing service")
        env = (
            dict(PGPASSWORD=self.trial.private["PG_PASS"])
            if image == PG
            else dict(REDISCLI_AUTH=self.trial.private["REDIS_PASS"])
        )
        self.trial.start(alias, image, "backend", env, "1800", flags=("--entrypoint", "sleep"))

    def boot(self):
        self.pg.boot()
        self.queue.boot()
        self.trial.log("protected", sync_peer="standby", queue_peer="replica")

    def promote(self):
        evidence = self.pg.promote()
        self.trial.log("database-promoted", original="source", successor="standby", receiver="resync")
        evidence["redis"] = self.queue.promote()
        report = verify_takeover(evidence)
        write(self.output / "takeover.json", evidence)
        self.trial.log("verified", **report)
        return evidence

    def check_after(self):
        self.trial.log("successor", postgres=self.pg.check_after(), redis=self.queue.check_after())
