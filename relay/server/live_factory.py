"""One local operator, one reviewed public request, one private worker handoff.

A fresh, private directory is both the lifetime of the grant and the append-only
set of execution claims. No sample profile or browser-supplied host, commands,
paths, source text or model configuration. The separate approved worker consumes
job.json exactly once. This server has no provider provisioning code.
"""

import argparse
import hashlib
import json
import os
import secrets
import threading
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import live_proof as proof
from . import repo_agent
from .execution import next_live_stage, snapshot
from .live_ledger import Journal


def atomic(path, obj):
    temp = path.with_suffix(".writing")
    with temp.open("x", encoding="utf-8") as f:
        json.dump(obj, f, sort_keys=True, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    if path.name == "job.json":
        # The worker may already have seen the previous file, even on an I/O error.
        # Publish without overwriting an already-issued handoff.
        os.link(temp, path)
        temp.unlink()
    else:
        os.replace(temp, path)


def reconcile_only(folder):
    """Offline inspection never adopts a previous operator's access or releases work."""
    journal = Journal(folder, existing=True)
    try:
        d = journal.load()
        if d["stage"] in {"generating", "running"}:
            d["stage"] = "held"
            journal.append(
                d,
                dict(kind="held", at_ms=time.time_ns() // 1000000, reason="Operator session ended"),
            )
            with suppress(OSError):
                atomic(folder / "record.json", journal.load())
        return dict(run_id=d["run_id"], stage=d["stage"], operations=journal.operations())
    finally:
        journal.close()


def read(path, limit=262144):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("Invalid private handoff")
    return json.loads(path.read_bytes())


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: str
    digest: str
    action: Literal["approve", "generate", "dispatch", "select"]
    branch: Literal["A", "B"] | None = None
    sha256: str | None = None


class Lane:
    def __init__(self, folder, generate=repo_agent.generate):
        folder.mkdir(mode=0o700, exist_ok=False)
        self.root, self.generate = folder, generate
        self.journal = Journal(folder)
        self.lock = threading.RLock()
        self.expires = time.monotonic() + 1800
        self.data = dict(
            run_id="wr_" + uuid.uuid4().hex,
            digest=proof.DIGEST,
            spec=proof.SPEC,
            stage="review",
            candidates={},
            events=[],
            selected=None,
        )
        self.save("created")

    def save(self, kind, *, intent=None, finish=None, **fields):
        event = dict(kind=kind, at_ms=time.time_ns() // 1000000, **fields)
        try:
            self.journal.append(self.data, event, intent=intent, finish=finish)
        except Exception:
            # A failed commit cannot leave a grant or candidate usable in memory.
            self.expires = 0
            self.data = self.journal.load()
            raise
        self.data["events"].append(event)
        # Legacy inspection file only. Its contents never authorize execution.
        with suppress(OSError):
            atomic(self.root / "record.json", self.data)

    def current(self):
        if time.monotonic() >= self.expires or (self.root / "revoked").exists():
            raise HTTPException(409, "Operator grant expired or revoked. No automatic retry.")
        if self.data["digest"] != proof.DIGEST or proof._digest(self.data["spec"]) != proof.DIGEST:
            raise HTTPException(409, "The approved specification changed.")

    def job(self):
        return {k: self.data[k] for k in ("run_id", "digest", "candidates")}

    def propose(self):
        for name in "AB":
            try:
                with self.lock:
                    self.current()
                    if self.data["stage"] != "generating":
                        return
                    (self.root / ("reserved-" + name)).touch(exist_ok=False)
                    params = {"branch": name, "digest": self.data["digest"], "attempt": 1}
                    self.save("reserved", branch=name, intent=("model", "model:" + name, params))
                    self.current()  # recheck grant before model call
                candidate = self.generate(proof.body(name))
                proof.proposal(name, candidate)
                with self.lock:
                    self.current()
                    if self.data["stage"] != "generating":
                        raise HTTPException(409, "stage left generating")
                    self.data["candidates"][name] = candidate
                    self.save(
                        "generated", branch=name, sha256=candidate["sha256"],
                        finish=("model:" + name, "succeeded"),
                    )
            except Exception as exc:
                with self.lock:
                    self.hold(type(exc).__name__)
                return

        try:
            with self.lock:
                self.current()
                if self.data["stage"] != "generating":
                    return
                proof.check_job(self.job())
                self.current()
                self.data["stage"] = "prepared"
                self.save("pinned")
        except Exception as exc:
            with self.lock:
                self.hold(type(exc).__name__)

    def hold(self, reason):
        if self.data["stage"] == "held":
            return
        self.data["stage"] = "held"
        self.save("held", reason=reason)

    def reconcile(self):
        if self.data["stage"] == "generating":
            try:
                self.current()
            except HTTPException:
                self.hold("Model outcome unresolved")
            return
        if self.data["stage"] != "running":
            return
        path = self.root / "report.json"
        if (
            (self.root / "failed.json").exists()
            or time.monotonic() >= self.expires
            or (self.root / "revoked").exists()
        ):
            self.hold("Worker outcome unresolved")
            return
        if not path.exists():
            return
        try:
            self.current()
            report = read(path)
            proof.validate(self.job(), report)
            self.current()
            self.data["report"] = report
            self.data["stage"] = (
                "tested" if any(b["attempts"][-1]["passed"] for b in report["branches"]) else "blocked"
            )
            self.save("verified", point=report["point"], finish=("dispatch", "succeeded"))
        except Exception as exc:
            self.hold(type(exc).__name__)

    def status(self):
        with self.lock:
            self.reconcile()
            progress = []
            feed = self.root / "progress.jsonl"
            # Auxiliary files may be incomplete during a write. They cannot
            # block command responses (which schedule the generation task).
            with suppress(OSError):
                if not feed.is_symlink() and feed.is_file() and feed.stat().st_size < 131072:
                    for line in feed.read_bytes().split(b"\n")[:-1]:
                        with suppress(ValueError, RecursionError):
                            row = json.loads(line)
                            if not isinstance(row, dict) or not isinstance(row.get("label", ""), str):
                                continue
                            item = {k: row[k] for k in ("kind", "label", "elapsed_ms", "point") if k in row}
                            json.dumps(item, allow_nan=False, ensure_ascii=False).encode()
                            progress.append(item)
            clean = self.root / "clean.json"
            terminated = False
            with suppress(OSError, ValueError, RecursionError):
                marker = read(clean)
                terminated = isinstance(marker, dict) and marker.get("terminated") is True
            d = self.journal.load()
            return dict(
                d,
                execution=snapshot(
                    d["run_id"],
                    "live",
                    d["stage"],
                    spec={"number": 1, "digest": d["digest"]},
                    report=d.get("report"),
                    events=d["events"],
                    selected=d.get("selected"),
                    revision=d["spec"]["revision"],
                ),
                operations=self.journal.operations(),
                progress=progress,
                terminated=terminated,
            )

    def act(self, cmd, tasks):
        with self.lock:
            self.current()
            if cmd.run_id != self.data["run_id"] or cmd.digest != self.data["digest"]:
                raise HTTPException(409, "The reviewed job changed. Refresh.")
            try:
                after = next_live_stage(self.data["stage"], cmd.action)
            except ValueError:
                raise HTTPException(409, "Already claimed or out of order. Check current status.") from None
            if cmd.action != "select" and (cmd.branch is not None or cmd.sha256 is not None):
                raise HTTPException(422, "branch/sha256 only valid for select")

            intent = None
            if cmd.action == "select":
                cand = self.data["candidates"].get(cmd.branch)
                if not cand or not cand.get("passed") or cand.get("sha256") != cmd.sha256:
                    raise HTTPException(409, "Select a passing branch at its exact revision.")
                proof.bundle(self.job(), self.data["report"], cmd.branch)
                self.current()  # recheck grant before recording selection
                self.data["selected"] = {"branch": cmd.branch, "sha256": cmd.sha256}
            elif cmd.action == "dispatch":
                proof.check_job(self.job())
                self.current()  # recheck grant before reserving dispatch
                hashes = {n: it["sha256"] for n, it in self.data["candidates"].items()}
                intent = ("dispatch", "dispatch", {"digest": self.data["digest"], "hashes": hashes})

            if cmd.action in ("generate", "dispatch"):
                stem = "generation" if cmd.action == "generate" else "dispatch"
                try:
                    (self.root / (stem + ".claim")).touch(exist_ok=False)
                except FileExistsError:
                    raise HTTPException(409, "operation already claimed") from None

            self.data["stage"] = after
            self.save(
                cmd.action, digest=self.data["digest"], selection=self.data["selected"], intent=intent
            )

            if cmd.action == "generate":
                tasks.add_task(self.propose)
            elif cmd.action == "dispatch":
                try:
                    self.current()
                    atomic(self.root / "job.json", self.job())
                except Exception as exc:
                    self.hold(type(exc).__name__)
                    raise HTTPException(409, "Worker handoff unresolved. Check run history.") from None

    def export(self):
        with self.lock:
            self.current()
            d = self.data
            if d["stage"] != "selected":
                raise HTTPException(409, "Select a verified branch first.")
            data = proof.bundle(self.job(), d["report"], d["selected"]["branch"])
            self.current()
            self.save("draft_export", sha256=hashlib.sha256(data).hexdigest())
            return data


def create(lane, token):
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "testserver"])
    dist = Path(__file__).resolve().parents[1] / "web/dist"

    @app.middleware("http")
    async def private(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            if not secrets.compare_digest(
                request.headers.get("authorization", "").encode(), b"Bearer " + token.encode()
            ):
                return JSONResponse(
                    {"detail": "Open this workstream from the private operator session."}, 401
                )
            if (
                request.method != "GET"
                and request.headers.get("origin") != f"http://{request.url.netloc}"
            ):
                return JSONResponse({"detail": "Same-origin requests only."}, 403)
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
        )
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.get("/api/live")
    def status():
        return lane.status()

    @app.post("/api/live")
    def command(cmd: Command, tasks: BackgroundTasks):
        lane.act(cmd, tasks)
        return lane.status()

    @app.get("/api/live/draft")
    def draft():
        return Response(
            content=lane.export(),
            media_type="application/zip",
            headers={"Content-Disposition": "attachment; filename=relay-pr.zip"},
        )

    @app.get("/")
    def home():
        return HTMLResponse(
            (dist / "index.html")
            .read_text()
            .replace('<html lang="en"', '<html data-live-line="true" lang="en"')
            .replace("Virtax run console", "Software Factory")
        )

    app.mount("/", StaticFiles(directory=dist, check_dir=False))
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Private directory (new for each operator session)")
    parser.add_argument("--port", type=int, default=8748)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--confirm-vibe-pro-and-private-worker", action="store_true")
    mode.add_argument("--reconcile-only", action="store_true", help="Inspect a stopped session offline")
    args = parser.parse_args()
    os.umask(0o077)
    if args.reconcile_only:
        print(json.dumps(reconcile_only(args.folder), sort_keys=True))
        raise SystemExit
    lane = Lane(args.folder)
    session = args.folder / "session"
    token = secrets.token_urlsafe(32)
    session.write_text(token)
    try:
        uvicorn.run(
            create(lane, token), host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False
        )
    finally:
        session.unlink(missing_ok=True)
        lane.journal.close()
