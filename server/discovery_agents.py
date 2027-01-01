import fcntl
import json
import os
import re
from pathlib import Path

from . import agents
from .form_loop import check_meta
from .form_patch import parse_json

TAG_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
MAX_INTENTS = 24


def _write_exclusive(path: Path, payload: dict) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(path, flags, 0o600), "wb") as f:
        f.write(json.dumps(payload, sort_keys=True).encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())
    dfd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def turn(pair, folder: Path, tag: str, role: str, prompt: str) -> dict:
    if not isinstance(pair, agents.Pair):
        raise TypeError("pair must be an agents.Pair")
    if not pair.check():
        raise ValueError("agent unavailable")
    if role not in ("qa", "coding") or not TAG_RE.fullmatch(tag):
        raise ValueError(f"bad role or tag: {role!r} {tag!r}")
    if not (folder := Path(folder)).is_dir():
        raise NotADirectoryError(str(folder))
    dfd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(dfd, fcntl.LOCK_EX)
        intents = sorted(folder.glob("*.intent.json"))
        if len(intents) >= MAX_INTENTS:
            raise RuntimeError("intent file cap reached")
        public = pair.public()
        for p in intents:
            if json.loads(p.read_text(encoding="utf-8"))["agents"] != public:
                raise RuntimeError("pair.public() changed since first intent")
        _write_exclusive(
            folder / f"{tag}.intent.json", {"role": role, "prompt": prompt, "agents": public}
        )
        raw, meta = agents.invoke(pair, {"agents": public}, role, prompt)
        _write_exclusive(folder / f"{tag}.response.json", {"raw": raw, "meta": meta})
        out = parse_json(raw)
        if not isinstance(out, dict):
            raise ValueError("parsed response is not a dict")
        return out
    finally:
        os.close(dfd)


def load_turns(folder: Path) -> dict[str, dict]:
    """Load the live discovery ledger from *folder* into {tag: record}."""
    intents: dict[str, dict] = {}
    responses: dict[str, dict] = {}
    for path in sorted(folder.iterdir()):
        if not path.is_file():
            continue
        match = re.fullmatch(r"(.+)\.(intent|response)\.json", path.name)
        if match is None:
            raise ValueError(f"unexpected file: {path.name}")
        tag, kind = match.groups()
        if not TAG_RE.fullmatch(tag):
            raise ValueError(f"invalid tag: {tag!r}")
        target = intents if kind == "intent" else responses
        if tag in target:
            raise ValueError(f"duplicate {kind} file for tag {tag!r}")
        target[tag] = json.loads(path.read_text(encoding="utf-8"))

    if len(intents) > MAX_INTENTS:
        raise ValueError(f"too many intents: {len(intents)} > {MAX_INTENTS}")
    if set(intents) != set(responses):
        raise ValueError("orphan or missing intent/response files")

    if not intents or any(
        i["agents"] != next(iter(intents.values()))["agents"] for i in intents.values()
    ):
        raise ValueError("missing or changed identities")
    turns: dict[str, dict] = {}
    for tag, intent in intents.items():
        role = intent.get("role")
        prompt = intent.get("prompt")
        agents = intent.get("agents")
        if role not in ("coding", "qa") or not isinstance(prompt, str) or not prompt:
            raise ValueError(f"intent {tag!r} missing role or prompt")
        if not isinstance(agents, dict):
            raise ValueError(f"intent {tag!r} missing agents identity")

        response = responses[tag]
        raw = response.get("raw")
        meta = response.get("meta")
        if not isinstance(raw, str) or not raw or not isinstance(meta, dict):
            raise ValueError(f"response {tag!r} missing raw content or meta")
        check_meta(meta, prompt, raw, v={"agents": agents}, role=role)
        if meta.get("cost_usd") != 0:
            raise ValueError(f"response {tag!r} has nonzero cost")

        answer = parse_json(raw)
        if not isinstance(answer, dict):
            raise ValueError(f"response {tag!r} did not parse to a dict")

        turns[tag] = {**intent, "meta": meta, "answer": answer}
    return turns
