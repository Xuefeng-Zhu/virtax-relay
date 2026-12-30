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


def atomic(path, obj):
    temp = path.with_suffix(".writing")
    with temp.open("x", encoding="utf-8") as f:
        json.dump(obj, f, sort_keys=True, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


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

    def save(self, kind, **fields):
        self.data["events"].append(dict(kind=kind, at_ms=time.time_ns() // 1000000, **fields))
        atomic(self.root / "record.json", self.data)

    def current(self):
        if time.monotonic() >= self.expires or (self.root / "revoked").exists():
            raise HTTPException(409, "Operator grant expired or revoked. No automatic retry.")
        if self.data["digest"] != proof.DIGEST:
            raise HTTPException(409, "The approved specification changed.")

    def job(self):
        return {k: self.data[k] for k in ("run_id", "digest", "candidates")}

    def propose(self):
        try:
            for branch in "AB":
                with self.lock:
                    self.current()
                    if self.data["stage"] != "generating":
                        return
                    (self.root / ("reserved-" + branch)).touch(exist_ok=False)
                    self.save("reserved", branch=branch)
                candidate = self.generate(proof.body(branch))
                proof.proposal(branch, candidate)
                with self.lock:
                    self.data["candidates"][branch] = candidate
                    self.save("generated", branch=branch, sha256=candidate["sha256"])
            with self.lock:
                self.current()
                proof.check_job(self.job())
                self.data["stage"] = "prepared"
                self.save("pinned")
        except Exception as exc:
            with self.lock:
                self.hold(type(exc).__name__)

    def hold(self, reason):
        self.data["stage"] = "held"
        self.save("held", reason=reason)

    def reconcile(self):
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
            self.data["report"] = report
            self.data["stage"] = (
                "tested" if any(b["attempts"][-1]["passed"] for b in report["branches"]) else "blocked"
            )
            self.save("verified", point=report["point"])
        except Exception as exc:
            self.hold(type(exc).__name__)

    def status(self):
        with self.lock:
            self.reconcile()
            progress = []
            feed = self.root / "progress.jsonl"
            if feed.is_file() and feed.stat().st_size < 131072:
                for line in feed.read_bytes().split(b"\n")[:-1]:
                    try:
                        row = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if not isinstance(row, dict) or not isinstance(row.get("label", ""), str):
                        continue
                    progress.append(
                        {k: row[k] for k in ("kind", "label", "elapsed_ms", "point") if k in row}
                    )
            clean = self.root / "clean.json"
            # Return a snapshot. Never serialize a dict concurrent with generation.
            return dict(
                read(self.root / "record.json", 524288),
                progress=progress,
                terminated=clean.exists() and read(clean).get("terminated") is True,
            )

    def act(self, cmd, tasks):
        with self.lock:
            self.current()
            d = self.data
            if cmd.run_id != d["run_id"] or cmd.digest != d["digest"]:
                raise HTTPException(409, "The reviewed job changed. Refresh.")
            transition = {
                "approve": ("review", "approved"),
                "generate": ("approved", "generating"),
                "dispatch": ("prepared", "running"),
                "select": ("tested", "selected"),
            }
            before, after = transition[cmd.action]
            if d["stage"] != before:
                raise HTTPException(409, "Already claimed or out of order. Check current status.")
            if cmd.action == "select":
                branch = cmd.branch
                item = d["candidates"].get(branch)
                if not item or item["sha256"] != cmd.sha256 or not item["passed"]:
                    raise HTTPException(409, "Select a passing branch at its exact revision.")
                proof.bundle(self.job(), d["report"], branch)
                d["selected"] = dict(branch=branch, sha256=cmd.sha256)
            elif cmd.branch is not None or cmd.sha256 is not None:
                raise HTTPException(422, "Unexpected selection.")
            if cmd.action == "generate":
                (self.root / "generation.claim").touch(exist_ok=False)
                tasks.add_task(self.propose)
            if cmd.action == "dispatch":
                proof.check_job(self.job())
                (self.root / "dispatch.claim").touch(exist_ok=False)
            d["stage"] = after
            self.save(cmd.action, digest=d["digest"], selection=d["selected"])
            if cmd.action == "dispatch":
                atomic(self.root / "job.json", self.job())

    def export(self):
        with self.lock:
            self.current()
            d = self.data
            if d["stage"] != "selected":
                raise HTTPException(409, "Select a verified branch first.")
            data = proof.bundle(self.job(), d["report"], d["selected"]["branch"])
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
    parser.add_argument("folder", type=Path, help="New private handoff directory (never reused)")
    parser.add_argument("--port", type=int, default=8748)
    parser.add_argument("--confirm-vibe-pro-and-private-worker", action="store_true", required=True)
    args = parser.parse_args()
    os.umask(0o077)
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
