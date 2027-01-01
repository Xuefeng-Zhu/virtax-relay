import base64
import copy
import json
import os

import pytest

from server.shop_auto import shop_event
from server.shop_seal import check_png, reconcile


def _load_real_report():
    path = os.environ.get("RELAY_REAL_SHOP_REPORT")
    if not path:
        pytest.skip("RELAY_REAL_SHOP_REPORT not set")
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data["v"], data["report"]


@pytest.fixture()
def real_report():
    return _load_real_report()


def test_reconcile_accepts_original(real_report):
    v, report = real_report
    reconcile(v, report, shop_event)


def _mutate_shop_result_answer(v):
    for event in v["events"]:
        if isinstance(event, dict) and event.get("kind") == "shop_result":
            event["answer"] = "tampered-answer"
            return
    raise AssertionError("no shop_result event found")


def _delete_shop_intent(v):
    v["events"] = [
        event
        for event in v["events"]
        if not (isinstance(event, dict) and event.get("kind") == "shop_intent")
    ]


def _change_shop_phase_report_sha256(v):
    for event in v["events"]:
        if isinstance(event, dict) and event.get("kind") == "shop_phase":
            if event.get("tag") == "verify":
                event["report_sha256"] = "0" * 64
                return
    raise AssertionError("no shop_phase verify event found")


def _swap_before_entries(report):
    report["before"][0], report["before"][1] = (
        report["before"][1],
        report["before"][0],
    )


def _change_pick_prompt(report):
    report["turns"]["pick"]["prompt"] = "tampered prompt"


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(_mutate_shop_result_answer, id="shop_result-answer"),
        pytest.param(_delete_shop_intent, id="delete-shop_intent"),
        pytest.param(_change_shop_phase_report_sha256, id="shop_phase-verify-sha"),
        pytest.param(_swap_before_entries, id="swap-before"),
        pytest.param(_change_pick_prompt, id="pick-prompt"),
    ],
)
def test_reconcile_rejects_tampering(real_report, mutate):
    v, report = real_report
    v = copy.deepcopy(v)
    report = copy.deepcopy(report)
    if mutate in (_swap_before_entries, _change_pick_prompt):
        mutate(report)
    else:
        mutate(v)
    with pytest.raises(ValueError):
        reconcile(v, report, shop_event)


def test_check_png_accepts_real_png(real_report):
    _, report = real_report
    png_bytes = base64.b64decode(report["after"][0]["png"])
    check_png(png_bytes)


def test_check_png_rejects_truncated(real_report):
    _, report = real_report
    png_bytes = base64.b64decode(report["after"][0]["png"])
    with pytest.raises(ValueError):
        check_png(png_bytes[: len(png_bytes) // 2])
