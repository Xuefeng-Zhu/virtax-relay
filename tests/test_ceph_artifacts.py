from unittest.mock import MagicMock

import pytest

from durable import UnknownOutcome
from server.ceph_artifacts import LIMIT, NAMESPACE, CephArtifacts


def test_checkpoint_roundtrip_is_bound_to_content_and_run():
    factory = MagicMock()
    store = CephArtifacts(factory)
    objects = factory.return_value.open_ioctx.return_value.__enter__.return_value
    blobs = {}
    objects.write_full.side_effect = blobs.__setitem__
    objects.read.side_effect = lambda key, length: blobs[key][:length]
    original = store.put("demo", b"first")
    assert store.put("demo", b"first") == original
    second = store.put("demo", b"second")
    assert original != second
    assert store.read("demo", original) == b"first"
    assert store.read("demo", second) == b"second"
    assert factory.return_value.shutdown.call_count == 5
    objects.set_namespace.assert_called_with(NAMESPACE)
    for receipt in [None, {}, {"digest": "wrong"}, original | {"object": second["object"]}]:
        with pytest.raises(UnknownOutcome):
            store.read("demo", receipt)
    with pytest.raises(UnknownOutcome):
        store.read("other", original)
    assert objects.read.call_count == 5
    blobs[original["object"]] = b"modified"
    with pytest.raises(UnknownOutcome, match="content changed"):
        store.read("demo", original)


def test_unverified_upload_never_returns_a_receipt():
    client = MagicMock()
    store = CephArtifacts(client)
    with pytest.raises(ValueError):
        store.put("demo", b"x" * (LIMIT + 1))
    client.assert_not_called()
    with pytest.raises(UnknownOutcome):
        store.put("demo", b"payload")
    client.return_value.shutdown.assert_called_once()
