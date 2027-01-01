import csv
import hashlib
import io
import zipfile

import pytest
import test_workstreams as w

directory = w.directory
cloud = w.cloud
line = w.line

KW = dict(blueprint="orders", scope="matching", examples=[], repair=False)


def test_invalid(line):
    w.post(line, "", w.SPEC | KW | {"repair": True}, expect=(422,))
    w.post(line, "", w.SPEC | KW | {"scope": "invalid"}, expect=(422,))

    path, ref = w.create(line, **KW)

    w.post(line, path + "/revise", w.SPEC | ref, expect=(409,))
    w.get(line, path, role="other", expect=404)


@pytest.mark.parametrize("scope,winner", [("page", "A"), ("matching", "B")])
def test_qa(line, scope, winner):
    path, ref = w.approved(line, **(KW | {"scope": scope}))
    stream = w.evaluate(line, path, ref)

    v = stream["versions"][-1]
    assert v["stage"] == "tested"
    branches = v["report"]["branches"]
    assert isinstance(branches, list)
    for b in branches:
        assert isinstance(b, dict) and "name" in b
        attempts = b["attempts"]
        assert isinstance(attempts, list) and len(attempts) == 1
        a = attempts[0]
        assert isinstance(a, dict)
        for key in ("sha256", "passed", "checks", "samples"):
            assert key in a

    by_name = {b["name"]: b for b in branches}
    for name, b in by_name.items():
        assert b["attempts"][0]["passed"] is (name == winner)

    winner_attempt = by_name[winner]["attempts"][0]
    loser = "A" if winner == "B" else "B"
    loser_attempt = by_name[loser]["attempts"][0]

    url = path + "/orders?version=1&branch=A&persona=viewer&status=shipped&page=1&action=export"
    w.get(line, url, expect=403)
    resp = w.get(line, url.replace("persona=viewer", "persona=admin"), expect=200)
    shipped_csv = resp.json()["csv"]
    assert shipped_csv == by_name["A"]["attempts"][0]["samples"]["shipped"]
    rows = list(csv.reader(io.StringIO(shipped_csv)))
    assert rows and all(isinstance(r, list) for r in rows)
    w.get(line, url, role="other", expect=404)

    w.post(
        line, path + "/select", ref | dict(branch=loser, sha256=loser_attempt["sha256"]), expect=(409,)
    )
    w.post(line, path + "/select", ref | dict(branch=winner, sha256="0" * 64), expect=(409,))

    w.post(line, path + "/select", ref | dict(branch=winner, sha256=winner_attempt["sha256"]))

    zipped = w.get(line, path + "/draft?version=1").content
    with zipfile.ZipFile(io.BytesIO(zipped)) as zf:
        exporter_sha = hashlib.sha256(zf.read("exporter.py")).hexdigest()
        shipped = zf.read("samples/shipped.csv")
    assert exporter_sha == winner_attempt["sha256"]
    assert shipped.decode() == winner_attempt["samples"]["shipped"]
