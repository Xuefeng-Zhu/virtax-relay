"""Bind a reproduced, synthetic Northwind failure to one investigation and one repository."""

import re

from scripts.hub_virtax_development import INPUTS, services
from scripts.hub_virtax_install import COMMITTED_CRON
from scripts.hub_virtax_refund_build import CASE_TREES
from server.hub.identity import digest
from server.hub_build import authorize_source, revision, source_for
from server.hub_virtax import require

PLAN = (
    "Repair API v42 express orders for Worker v17 and test express, standard and duplicate submissions."
)
CASE = digest(
    dict(
        api=42,
        worker=17,
        orders=[
            dict(id=7101, shipping="express"),
            dict(id=7102, shipping="standard"),
            dict(id=7101, shipping="express"),
        ],
    )
)
REVISION = digest(dict(INPUTS, cron=COMMITTED_CRON))


def incident_version(project_id):
    """Match the project-scoped revision registered by the private diagnosis driver."""
    return "rev_" + digest([project_id, digest(revision(services()))])


def check_run(receipt, *, fixed, tree, image):
    """Check the complete business outcome against the independently pinned build."""
    require(
        type(fixed) is bool
        and tree == CASE_TREES["fixed" if fixed else "original"]
        and isinstance(image, str)
        and re.fullmatch("sha256:[0-9a-f]{64}", image),
        "Unknown Northwind build",
    )
    expected = dict(
        tree=tree,
        image=image,
        created=[True, True, False],
        postgres=[[7101, 1, "shipped"] if fixed else [7101, 2, "incompatible"], [7102, 1, "shipped"]],
        redis={"7101": "shipped" if fixed else "pending", "7102": "shipped"},
        dead=[] if fixed else [dict(format=2, shipment_id=7101)],
        queue=0,
        carrier={"7102": [503, 200]},
        page=True,
    )
    if fixed:
        expected["carrier"]["7101"] = [503, 200]
    # Python equates 1 with True. JSON alone can turn numeric keys into strings.
    fingerprint = digest(expected)
    require(receipt == expected and digest(receipt) == fingerprint, "Unverified Northwind outcome")
    return fingerprint


def prepare(
    read,
    *,
    project_id,
    incident_id,
    service_id,
    version,
    evidence_digest,
    authorization,
    receipt,
    tree,
    image,
    budget=2,
):
    """Accept an independently verified Base/main checkout and its isolated reproduction."""
    require(
        all(isinstance(v, str) and v for v in (project_id, incident_id, service_id, evidence_digest))
        and re.fullmatch("[0-9a-f]{64}", evidence_digest)
        and version == incident_version(project_id)
        and type(budget) is int,
        "Unexpected Northwind incident scope",
    )
    check_run(receipt, fixed=False, tree=tree, image=image)
    scope = dict(
        id=incident_id, service_id=service_id, incident_version=version, evidence_digest=evidence_digest
    )
    source = source_for("api", project_id, 1, 1)

    def policy(pid, case):
        if pid != project_id or case != scope:
            return None
        bound = authorize_source(authorization["source"], authorization, repair=True)
        require(bound == source, "Unexpected Northwind repository")
        summary = read("summary")
        require(
            summary.get("evidence_digest") == evidence_digest
            and summary.get("revision_digest") == REVISION
            and type(summary.get("pending_count")) is int
            and summary["pending_count"] == 1
            and digest(read("queue")) == digest(dict(pending=1, disagreements=1))
            and read("order", order_id=1105) == dict(postgres="incompatible", redis="pending"),
            "Investigation does not match the reproduction",
        )
        return dict(
            incident_id=incident_id,
            service_id=service_id,
            version=version,
            evidence_digest=evidence_digest,
            authorized_repo=source["repo"],
            reproduced=True,
            already_fixed=False,
            budget=budget,
            sanitized_case=CASE,
            plan_digest=digest(PLAN),
        )

    return policy
