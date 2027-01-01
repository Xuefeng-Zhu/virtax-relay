import hashlib, json, sqlite3
from contextlib import closing
from pathlib import Path
from fastapi import HTTPException

class DemoWire:
    def __init__(self, path: Path, revision: str, original: str):
        self.path, self.revision, self.original = path, revision, original
        self.mode, self.repo, self.repo_id = "simulation", "sample/durations", 4101
        self.installation, self.lose_reply = 7701, False
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS pulls(number INTEGER PRIMARY KEY, head TEXT UNIQUE, plan TEXT, source TEXT, sha TEXT)")
            db.execute("INSERT OR IGNORE INTO kv(k,v) VALUES(?,?)", ("main", revision))

    def inspect(self) -> dict:
        return {"mode": self.mode, "repo": self.repo, "repo_id": self.repo_id, "installation": self.installation, "default_branch": "main"}

    def issue(self, number: int) -> dict:
        if number == 1:
            return {"title": "Support ftn as a 14-day duration", "body": "Preserve existing units.", "number": 1, "issue_id": 4198}
        raise HTTPException(status_code=404, detail="not found")

    def head(self, base: str) -> str | None:
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("SELECT v FROM kv WHERE k=?" if base == "main" else "SELECT sha FROM pulls WHERE head=?", (base,)).fetchone()
        return row[0] if row else None

    def content(self, path: str, sha: str) -> str:
        if path != "index.js":
            raise HTTPException(status_code=404, detail="not found")
        if sha == self.revision:
            return self.original
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("SELECT source FROM pulls WHERE sha=?", (sha,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="not found")
        return row[0]

    def write(self, plan: dict, source: str) -> dict | None:
        expected = {"repo_id": self.repo_id, "repo": self.repo, "base": "main", "revision": self.revision, "path": "index.js", "installation": self.installation, "sha256": hashlib.sha256(source.encode()).hexdigest()}
        if not isinstance(plan, dict) or any(plan.get(k) != v for k, v in expected.items()) or not isinstance(plan.get("head"), str) or not plan["head"]:
            raise HTTPException(status_code=409, detail="conflict")
        canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"))
        sha = hashlib.sha1(canonical.encode()).hexdigest()
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT v FROM kv WHERE k='main'").fetchone()
                if row is None or row[0] != plan["revision"]:
                    raise HTTPException(status_code=409, detail="conflict")
                db.execute("INSERT INTO pulls(head,plan,source,sha) VALUES(?,?,?,?)", (plan["head"], canonical, source, sha))
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="conflict") from exc
        if self.lose_reply:
            self.lose_reply = False
            raise TimeoutError("simulated timeout")
        return self.lookup(plan)

    def lookup(self, plan: dict) -> dict | None:
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("SELECT number,plan,source,sha FROM pulls WHERE head=?", (plan.get("head"),)).fetchone()
        if row is None:
            return None
        number, stored_plan, stored_source, stored_sha = row
        canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"))
        if stored_plan != canonical or stored_sha != hashlib.sha1(canonical.encode()).hexdigest() or hashlib.sha256(stored_source.encode()).hexdigest() != plan.get("sha256"):
            raise HTTPException(status_code=409, detail="conflict")
        return {"number": int(number), "url": None, "commit": stored_sha, "state": "open"}

    def count(self) -> int:
        with closing(sqlite3.connect(self.path)) as db, db:
            return int(db.execute("SELECT COUNT(*) FROM pulls").fetchone()[0])

    def change_base(self, sha: str) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE kv SET v=? WHERE k='main'", (sha,))
