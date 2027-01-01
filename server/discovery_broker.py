"""Owner-only, local verification of already completed controlled browser sessions."""

from . import catalog_source, discovery_review
from .access import Access
from .form_broker import FormGate


def attach_review(service, pair, snapshot):
    discovery_review.verify(snapshot)
    if not pair.check() or pair.public() != snapshot["agents"]:
        raise ValueError("unverified pair")
    gate = FormGate(service)
    gate.agents = pair
    gate.shop = snapshot
    service.app_gate = gate
    return gate


def authorize_review(service, stream_id, digest, confirmation):
    access = Access("atlas", "owner", fleet=True)
    v = service.get(access, stream_id)["versions"][-1]
    if v.get("field_id") != "shopReview" or v.get("stage") != "approved":
        raise ValueError("not an approved shopReview")
    if v.get("digest") != digest:
        raise ValueError("digest mismatch")
    discovery_review.validate_spec(v)
    if v.get("source_ref") != catalog_source.digest(service.app_gate.shop):
        raise ValueError("source_ref mismatch")
    if confirmation != "VERIFY LOCAL EVIDENCE":
        raise ValueError("bad confirmation")
    return service.app_gate.authorize(stream_id, digest)
