import base64
import binascii
import re
import struct
import zlib

_UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def valid_id(value):
    return isinstance(value, str) and _UUID4.fullmatch(value) is not None


ALLOWED_PATHS = {"/", "/completed/"}
FRAME_KEYS = {"op", "path", "rows", "store", "links", "controls", "issue", "png"}
SHOT_OPS = {"inspect", "open", "reload", "home"} | {"reopen:0", "reopen:1", "reopen:2"}
MAX_PNG = 350000


def _valid_png(data: bytes) -> bool:
    if len(data) > MAX_PNG or len(data) < 8:
        return False
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    pos = 8
    seen_ihdr = seen_iend = False
    while pos + 12 <= len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        ctype = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > len(data):
            return False
        (crc,) = struct.unpack(">I", data[end - 4 : end])
        if zlib.crc32(data[pos + 4 : end - 4]) & 0xFFFFFFFF != crc:
            return False
        if ctype == b"IHDR":
            if seen_ihdr or pos != 8 or length != 13:
                return False
            seen_ihdr = True
        elif ctype == b"IEND":
            if length != 0 or end != len(data):
                return False
            seen_iend = True
            break
        pos = end
    return seen_ihdr and seen_iend


def validate_frame(frame) -> None:
    if not isinstance(frame, dict) or set(frame) != FRAME_KEYS:
        raise ValueError("frame must be a dict with exactly the contract keys")
    op, path, rows = frame["op"], frame["path"], frame["rows"]
    store, links, controls = frame["store"], frame["links"], frame["controls"]
    issue, png = frame["issue"], frame["png"]
    if not isinstance(op, str) or not op:
        raise ValueError("op must be a non-empty string")
    if path not in ALLOWED_PATHS:
        raise ValueError("path must be '/' or '/completed/'")
    if not isinstance(rows, list):
        raise ValueError("rows must be a list")
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) != 2
            or not isinstance(row[0], str)
            or not isinstance(row[1], bool)
        ):
            raise ValueError("each row must be [title:str, done:bool]")
    if not isinstance(store, list):
        raise ValueError("store must be a list")
    for entry in store:
        if (
            not isinstance(entry, list)
            or len(entry) != 4
            or not valid_id(entry[0])
            or not isinstance(entry[1], str)
            or not isinstance(entry[2], bool)
            or not (isinstance(entry[3], (int, float)) and not isinstance(entry[3], bool))
        ):
            raise ValueError(
                "store entries must be [id:uuid, title:str, completed:bool, createdAt:number]"
            )
    if not isinstance(links, list):
        raise ValueError("links must be a list")
    for link in links:
        if (
            not isinstance(link, dict)
            or set(link) != {"label", "href"}
            or not isinstance(link["label"], str)
            or not isinstance(link["href"], str)
        ):
            raise ValueError("each link must be {label:str, href:str}")
    if not isinstance(controls, list) or any(not isinstance(c, str) for c in controls):
        raise ValueError("controls must be a list of strings")
    if not isinstance(issue, str):
        raise ValueError("issue must be a string")
    if not isinstance(png, str):
        raise ValueError("png must be a base64 string")
    needs_shot = op in SHOT_OPS or op.startswith("reopen:") or issue != ""
    if needs_shot and png == "":
        raise ValueError("missing screenshot for op requiring one")
    if png != "":
        try:
            raw = base64.b64decode(png, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("png is not valid base64")
        if not _valid_png(raw):
            raise ValueError("png failed signature/CRC/length validation")


HOME = "/"
ARCHIVE = "/completed/"


def _res(index, step, passed, expected="", actual=""):
    return {"input": step, "passed": passed, "expected": expected, "actual": actual, "index": index}


def checks(v, probe, steps, frames):
    titles = list(probe["titles"])
    newest = bool(v["examples"][0]["expected"])
    if not frames or len(frames) > len(steps) + 1:
        raise ValueError("frame count must be len(steps)+1 unless an issue stops the run")
    for f in frames:
        validate_frame(f)
    if any(f["issue"] for f in frames[:-1]):
        raise ValueError("no frames may follow an issue frame")
    if len(frames) < len(steps) + 1 and not frames[-1]["issue"]:
        raise ValueError("run stopped early without a recorded issue")
    results, added, completed, id_of = [], [], set(), {}
    path, visited = HOME, False
    for idx, frame in enumerate(frames):
        step = "inspect" if idx == 0 else steps[idx - 1]
        op, issue = frame["op"], frame["issue"]
        if op != step:
            raise ValueError(f"frame {idx}: op {op!r} != step {step!r}")
        if frame["path"] not in (HOME, ARCHIVE):
            raise ValueError(f"frame {idx}: disallowed path {frame['path']!r}")
        if (op in SHOT_OPS or op.startswith("reopen") or issue) and not frame["png"]:
            raise ValueError(f"frame {idx}: missing required screenshot")
        if frame["png"] and op not in SHOT_OPS and not op.startswith("reopen") and not issue:
            raise ValueError(f"frame {idx}: unexpected screenshot for op {op!r}")
        if issue:
            results.append(
                _res(
                    idx,
                    step,
                    False,
                    f"'{step}' should succeed for tasks {titles}",
                    f"run stopped: {issue}",
                )
            )
            continue
        if step.startswith("add:"):
            i = int(step[4:])
            if not 0 <= i < len(titles):
                raise ValueError(f"unknown task index in {step!r}")
            added.append(i)
        elif step.startswith("done:"):
            completed.add(int(step[5:]))
        elif step.startswith("reopen:"):
            row, prev = int(step[7:]), frames[idx - 1]["rows"]
            if 0 <= row < len(prev) and prev[row][0] in titles:
                completed.discard(titles.index(prev[row][0]))
        elif step == "open":
            path, visited = ARCHIVE, True
        elif step == "home":
            path = HOME
        exp, problems = [titles[i] for i in added], []
        if frame["path"] != path:
            problems.append(f"path: expected {path}, got {frame['path']}")
        store = frame["store"]
        if sorted(r[1] for r in store) != sorted(exp):
            problems.append(f"store titles: expected {sorted(exp)}, got {[r[1] for r in store]}")
        seen = set()
        for rid, title, comp, created in store:
            if rid in seen:
                problems.append(f"duplicate store id {rid!r}")
            seen.add(rid)
            if title in exp:
                ti = titles.index(title)
                if comp != (ti in completed):
                    problems.append(f"store completed wrong for {title!r}")
                if title in id_of and id_of[title] != (rid, created):
                    problems.append(f"unstable id/createdAt for {title!r}")
                id_of.setdefault(title, (rid, created))
        if frame["path"] == path:
            rows = [[r[0], r[1]] for r in frame["rows"]]
            if path == HOME:
                want = sorted((titles[i], i in completed) for i in added)
                if sorted(map(tuple, rows)) != want:
                    problems.append(f"home rows: expected {want}, got {rows}")
            else:
                order = [i for i in (reversed(added) if newest else added) if i in completed]
                want = [[titles[i], True] for i in order]
                if rows != want:
                    problems.append(f"archive rows: expected {want}, got {rows}")
            hrefs = {link["href"] for link in frame["links"]}
            if path == ARCHIVE and HOME not in hrefs:
                problems.append("archive page missing link back to /")
            if path == HOME and visited and ARCHIVE not in hrefs:
                problems.append("home page missing link to /completed/")
        if problems:
            results.append(
                _res(idx, step, False, f"'{step}' on {path} showing tasks {exp}", "; ".join(problems))
            )
        else:
            results.append(_res(idx, step, True))
    return results
