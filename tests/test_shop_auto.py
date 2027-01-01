import json
import os

import pytest

from server import shop_auto, shop_patch
from server.catalog_source import digest

S = shop_auto.snapshot()


def _valid_spec():
    return {
        "blueprint": "github_app",
        "field_id": "shopAuto",
        "brief": S["request"],
        "snapshot": S,
        "pool_id": "linux",
        "repair": False,
        "examples": [],
        "source_ref": digest(S),
    }


@pytest.mark.parametrize(
    "bad",
    [
        123,
        None,
        ["x = 1"],
        "x = 1" * 600,
        "def f(:\n    return 1",
        "# comment\nreturn 1",
        "return len('abc')",
        "x = 1\nreturn x",
        "if True:\n    if True:\n        return 1\n    return 2",
        "x = 1",
        "return 01",
        "return 0x",
        "return 1__0",
    ],
)
def test_patch_rejects_bad(bad):
    with pytest.raises(ValueError):
        shop_patch.patch(S["text"], bad)


def test_validate_spec_accepts_valid():
    shop_auto.validate_spec(_valid_spec())


@pytest.mark.parametrize(
    "mutate",
    [
        lambda v: v.update(field_id="other"),
        lambda v: v.update(source_ref="0" * 64),
        lambda v: v.update(source_ref=digest({**S, "request": "tampered"})),
        lambda v: v.update(brief="changed brief"),
        lambda v: v.update(repair=True),
        lambda v: v.update(pool_id="other"),
        lambda v: v.update(blueprint="other"),
        lambda v: v.update(examples=["return 1"]),
    ],
)
def test_validate_spec_rejects(mutate):
    v = _valid_spec()
    mutate(v)
    with pytest.raises(ValueError):
        shop_auto.validate_spec(v)


_REPORT_PATH = os.environ.get("RELAY_REAL_SHOP_REPORT")


def _load_report():
    if not _REPORT_PATH:
        pytest.skip("RELAY_REAL_SHOP_REPORT not set")
    with open(_REPORT_PATH) as f:
        data = json.load(f)
    return data["v"], data["report"]


def test_validate_report_accepts_real():
    v, report = _load_report()
    assert shop_auto.validate_report(v, report) is True


def _mutated(mutate):
    v, report = _load_report()
    report = json.loads(json.dumps(report))
    mutate(report)
    return v, report


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r["after"][5].update(sha256="0" * 64),
        lambda r: r["turns"]["code"].update(raw="tampered"),
        lambda r: r["branches"][1]["attempts"][0].update(source="tampered"),
        lambda r: r["builds"][1].update(source_sha256="0" * 64),
        lambda r: r.update(after=r["after"][:-1]),
        lambda r: r["verdict"].update(**{"pass": not r["verdict"]["pass"]}),
    ],
)
def test_validate_report_rejects_mutations(mutate):
    v, report = _mutated(mutate)
    with pytest.raises(ValueError):
        shop_auto.validate_report(v, report)
