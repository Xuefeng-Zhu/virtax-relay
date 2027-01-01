"""Offline prompt boundaries and pinned public source validation."""

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from server import catalog_source
from server.catalog_agent import _build_prompt

PIN = dict(repo="fixture/editor", revision="a" * 40, path="locale/en.json")
TEXT = '{"title":"Edit settings","other":"Café"}\n'.encode()
MIT = (Path(__file__).resolve().parents[1] / "fixtures/ms/license.md").read_bytes()
FIELD = (Path("proposal.json"), "title", "Edit settings", "Describe the editor in concise English.")
RULES = dict(required="preferences", forbidden="advanced", limit=47)
FAIL = dict(name="required", passed=False, detail="Missing preferences.")
PASS = dict(name="changed", passed=True, detail="Successful comparison.")


def test_initial_prompt_is_independent_of_rules_and_checks():
    prompt = _build_prompt(*FIELD, None, [FAIL, PASS], RULES)
    assert prompt == _build_prompt(*FIELD, None, [], {})
    assert all(json.dumps(value) in prompt for value in FIELD[1:])
    assert all(value not in prompt for value in ("preferences", "advanced", "47", "comparison"))


def test_repair_prompt_exposes_only_previous_proposal_rules_and_failed_checks():
    previous = dict(
        proposal="Change the options.", source="Unrelated source", agent={"version": "9.9.9"}
    )
    prompt = _build_prompt(*FIELD, previous, [PASS, FAIL], RULES)
    assert json.dumps(previous["proposal"]) in prompt
    assert json.dumps(RULES, sort_keys=True) in prompt
    assert json.dumps([FAIL]) in prompt
    assert all(value not in prompt for value in (PASS["detail"], previous["source"], "9.9.9"))


@pytest.fixture(autouse=True)
def https(monkeypatch):
    # An unexpected request cannot reach the network, even in the validation tests.
    connect = Mock(side_effect=[])
    monkeypatch.setattr(catalog_source.http.client, "HTTPSConnection", connect)
    return connect


def reply(status=200, body=b"", length=None):
    connection = Mock()
    response = connection.getresponse.return_value
    response.status = status
    response.getheader.return_value = length
    response.read.side_effect = lambda n: body[:n]
    return connection


def test_exact_pinned_requests_fallback_on_404_and_offline_integrity(https):
    requests = [reply(body=TEXT), reply(404), reply(404), reply(body=MIT)]
    https.side_effect = requests
    source = catalog_source.fetch_source(**PIN)
    assert https.call_args_list == [call("raw.githubusercontent.com", timeout=6)] * 4
    paths = [PIN["path"], "LICENSE", "LICENSE.md", "LICENSE.txt"]
    for connection, path in zip(requests, paths, strict=True):
        connection.request.assert_called_once_with("GET", f"/{PIN['repo']}/{PIN['revision']}/{path}")
        connection.close.assert_called_once()
    assert source == PIN | dict(
        text=TEXT.decode(),
        sha256=hashlib.sha256(TEXT).hexdigest(),
        license=MIT.decode(),
        license_path="LICENSE.txt",
    )
    assert catalog_source.validate_source(source) == json.loads(TEXT)
    with pytest.raises(ValueError):
        catalog_source.validate_source(source | dict(text=source["text"].replace("Edit", "Reset")))


@pytest.mark.parametrize(
    "change",
    [
        dict(repo="editor"),
        dict(repo="fixture/editor/subproject"),
        dict(revision="main"),
        dict(revision="a" * 39),
        dict(revision="G" * 40),
        dict(path="/en.json"),
        dict(path="locale/../en.json"),
        dict(path=".internal/en.json"),
        dict(path="index.js"),
    ],
)
def test_invalid_location_never_connects(https, change):
    with pytest.raises(ValueError):
        catalog_source.fetch_source(**(PIN | change))
    https.assert_not_called()


@pytest.mark.parametrize(
    "raw",
    [
        b'{"k":"first","k":"second"}\n',
        b'{"k":{"nested":"value"}}\n',
        b'{"k":["value"]}\n',
        b'["value"]\n',
        b'{"k":null}\n',
        b'{"k":1}\n',
        b'{"k":"two\\nlines"}\n',
        b'{"k":"\xff"}\n',
        b'{"k":"value"}',
        b'{"k":"' + b"x" * 1201 + b'"}\n',
    ],
)
def test_bad_catalog_rejected_before_license_request(https, raw):
    https.side_effect = [reply(body=raw)]
    with pytest.raises(ValueError):
        catalog_source.fetch_source(**PIN)
    assert https.call_count == 1


@pytest.mark.parametrize("license_file", [False, True])
@pytest.mark.parametrize("declared", [False, True])
def test_bound_both_advertised_and_streamed_bytes(https, license_file, declared):
    limit = 4096 if license_file else 32768
    big = reply(body=b"x" * (limit + 1), length=str(limit + 1) if declared else None)
    https.side_effect = [reply(body=TEXT), big] if license_file else [big]
    with pytest.raises(ValueError, match="too large"):
        catalog_source.fetch_source(**PIN)
    read = big.getresponse.return_value.read
    if declared:
        read.assert_not_called()
    else:
        read.assert_called_once_with(limit + 1)
    big.close.assert_called_once()


@pytest.mark.parametrize(
    "source_status,license_status",
    [
        (301, None),
        (307, None),
        (404, None),
        (200, 302),
        (200, 503),
        (200, 200),
    ],
)
def test_no_redirects_or_fallback_from_invalid_license(https, source_status, license_status):
    requests = [reply(source_status, TEXT)]
    if license_status:
        requests.append(reply(license_status, b"Copyright Example. All rights reserved."))
    https.side_effect = requests
    with pytest.raises(ValueError):
        catalog_source.fetch_source(**PIN)
    assert https.call_count == len(requests)


def test_rejects_truncated_even_if_prefix_is_json(https):
    https.side_effect = [reply(body=TEXT, length=str(len(TEXT) + 1))]
    with pytest.raises(ValueError, match="length mismatch"):
        catalog_source.fetch_source(**PIN)
    assert https.call_count == 1


def test_bare_cr_in_source_would_break_line_based_replay(https):
    https.side_effect = [reply(body=b'{\r"title":"Help"}\n')]
    with pytest.raises(ValueError, match="bare CR"):
        catalog_source.fetch_source(**PIN)
