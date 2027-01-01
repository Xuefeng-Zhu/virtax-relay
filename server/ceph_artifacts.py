"""Application checkpoint bytes in Ceph. PostgreSQL retains the content receipt."""

import hashlib
import re
from contextlib import contextmanager

from durable import UnknownOutcome

NAMESPACE = "relay-checkpoints"
LIMIT = 8 << 20


class CephArtifacts:
    """Use a trusted Rados client factory and a pool dedicated to one installation."""

    def __init__(self, client, pool="relay"):
        self.client = client
        self.pool = pool

    @contextmanager
    def _objects(self):
        cluster = self.client()
        try:
            cluster.connect()
            with cluster.open_ioctx(self.pool) as objects:
                objects.set_namespace(NAMESPACE)
                yield objects
        finally:
            cluster.shutdown()

    @staticmethod
    def _name(run_id, digest):
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise UnknownOutcome("Invalid artifact digest")
        return hashlib.sha256(run_id.encode()).hexdigest() + "-" + digest

    def put(self, run_id, data):
        """An old attempt cannot overwrite a newer attempt's different bytes."""
        if not isinstance(data, bytes) or len(data) > LIMIT:
            raise ValueError("Checkpoint expects up to 8 MiB of bytes")
        digest = hashlib.sha256(data).hexdigest()
        receipt = dict(object=self._name(run_id, digest), digest=digest)
        with self._objects() as objects:
            objects.write_full(receipt["object"], data)
            if objects.read(receipt["object"], length=LIMIT + 1) != data:
                raise UnknownOutcome("Shared checkpoint write could not be verified")
        return receipt

    def read(self, run_id, receipt):
        if (
            not isinstance(receipt, dict)
            or not isinstance(receipt.get("digest"), str)
            or receipt.get("object") != self._name(run_id, receipt["digest"])
        ):
            raise UnknownOutcome("Checkpoint is not bound to this run")
        with self._objects() as objects:
            data = objects.read(receipt["object"], length=LIMIT + 1)
        if len(data) > LIMIT or hashlib.sha256(data).hexdigest() != receipt["digest"]:
            raise UnknownOutcome("Shared checkpoint content changed")
        return data
