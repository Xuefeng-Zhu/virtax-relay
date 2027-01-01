"""Canonical exception binding for the two synthetic revisions. No account or payment."""

import json
from http.client import HTTPException

from . import invoice
from .actions import Denied
from .provider import ReviewRequired

KEY = "po/exception"


def record(doc):
    return {"document": doc, "result": invoice.calculate(doc)}


def binding(doc):
    return invoice.revision(record(doc))


def check_state(state):
    if not isinstance(state, dict):
        raise ReviewRequired("Missing reconciliation")
    doc = state.get("document")
    if (
        not isinstance(doc, dict)
        or type(doc.get("version")) is not int
        or doc not in [invoice.document(1), invoice.document(2)]
    ):
        raise ReviewRequired("Unexpected synthetic record")
    if (
        invoice.revision(doc) != invoice.revision(invoice.document(doc["version"]))
        or state.get("revision") != invoice.revision(doc)
        or state.get("sha256") != binding(doc)
        or invoice.revision(state.get("result")) != invoice.revision(invoice.calculate(doc))
    ):
        raise ReviewRequired("Unverified reconciliation result")


def authorize(db, rid, params):
    row = db.execute(
        "SELECT state FROM branches WHERE run_id=%s AND id=%s AND generation=%s",
        (rid, params["branch_id"], params["generation"]),
    ).fetchone()
    if not row:
        raise Denied("Missing reconciliation branch")
    state = row["state"]
    check_state(state)
    if params["base_revision"] != state["revision"] or params["artifact_sha256"] != state["sha256"]:
        raise Denied("Approval does not match the current purchase order and exception")


def read(folder, rid):
    from .receiver import request

    code, data = request(folder, "GET", "/documents/" + rid)
    if code == 200 and isinstance(data, dict):
        for version in (1, 2):
            doc = invoice.document(version)
            if (
                data == {"document": doc, "revision": invoice.revision(doc)}
                and invoice.revision(data["document"]) == data["revision"]
            ):
                return doc
    raise ReviewRequired("Purchase order unavailable or changed outside this simulation")


def stored(db, rid):
    row = db.execute("SELECT document FROM po_changes WHERE run_id=?", (rid,)).fetchone()
    return json.loads(row[0]) if row else invoice.document(1)


def change(db, rid, body):
    if not isinstance(body, dict) or set(body) != {"base_revision"}:
        return 400, {}
    with db:
        db.execute("BEGIN IMMEDIATE")
        doc = stored(db, rid)
        if doc["version"] != 1 or body["base_revision"] != invoice.revision(doc):
            return 409, {}
        updated = invoice.document(2)
        db.execute("INSERT INTO po_changes VALUES(?,?)", (rid, json.dumps(updated)))
    return 201, {"revision": invoice.revision(updated)}


def accept(db, payload):
    """Called under the same BEGIN IMMEDIATE as the acceptance receipt."""
    rid = payload["run_id"]
    doc = stored(db, rid)
    if payload["base_revision"] != invoice.revision(doc) or payload["artifact_sha256"] != binding(doc):
        return False
    db.execute(
        "INSERT INTO po_exceptions VALUES (?,?,?)", (rid, payload["effect_id"], json.dumps(record(doc)))
    )
    return True


class Residents:
    """Live only within this controller. Never replace a lost context from disk."""

    def __init__(self, folder):
        self.folder = folder
        self.children = {}

    def alive(self, rid):
        child = self.children.get(rid)
        return child is not None and child.alive()

    def close(self):
        for child in self.children.values():
            child.close()
        self.children.clear()

    def drop(self, rid):
        child = self.children.pop(rid, None)
        if child:
            child.close()

    def snapshot(self, rid):
        try:
            doc = read(self.folder, rid)
        except (HTTPException, OSError, RuntimeError, ReviewRequired, ValueError):
            doc = None
        return dict(document=doc, revision=invoice.revision(doc) if doc else None, alive=self.alive(rid))

    def apply(self, op, recover):
        from .receiver import request

        rid, kind = op["run_id"], op["kind"]
        if kind == "destroy":
            self.drop(rid)
            return {}
        if kind == "advance":
            # A single fixed independent edit. On any uncertain reply inspect
            # the external document and never dispatch a second writer.
            if not recover:
                try:
                    status, _ = request(
                        self.folder,
                        "POST",
                        "/documents/" + rid,
                        dict(base_revision=op["params"]["base_revision"]),
                    )
                    if status == 409:
                        raise Denied("Purchase order already changed")
                except (HTTPException, OSError, ValueError):
                    pass
            doc = read(self.folder, rid)
            if doc["version"] != 2:
                raise ReviewRequired("The independent revision could not be verified")
            return dict(revision=invoice.revision(doc), document=doc)
        if recover:
            self.drop(rid)
            raise ReviewRequired("Uncertain resident transition. Inspect the run before starting again.")
        try:
            if kind == "start":
                if rid in self.children:
                    raise RuntimeError("Unexpected prior resident")
                doc = read(self.folder, rid)
                child = self.children[rid] = invoice.Resident()
                reply = child.inspect(doc)
            elif self.alive(rid) and kind == "hibernate":
                reply = self.children[rid].pause()
                doc = next(
                    d
                    for d in (invoice.document(1), invoice.document(2))
                    if invoice.revision(d) == reply["revision"]
                )
            elif self.alive(rid) and kind == "wake":
                doc = read(self.folder, rid)
                reply = self.children[rid].resume(doc)
            else:
                raise RuntimeError("No active resident")
        except (OSError, RuntimeError, ValueError, StopIteration, HTTPException):
            self.drop(rid)
            raise ReviewRequired(
                "Resident context unavailable. Cancel and review a fresh run."
            ) from None
        result = reply.pop("result")
        revision = reply.pop("revision")
        state = dict(document=doc, result=result, revision=revision, sha256=binding(doc), witness=reply)
        try:
            check_state(state)
        except ReviewRequired:
            self.drop(rid)
            raise
        paused = kind == "hibernate"
        return dict(
            machine_id="resident_" + rid,
            worker_id=None if paused else "local-process",
            phase="hibernated" if paused else "running",
            state=state,
        )
