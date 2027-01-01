"""No network: simulate branch movement across the actual workspace and import APIs."""

from unittest.mock import Mock

import pytest
import test_cloud
from test_catalog_flow import PIN, post
from test_repository import get

from server import github_account, github_public

directory = test_cloud.directory
cloud = test_cloud.cloud
COMPLETE = dict(consent=True, repo=PIN["repo"], branch="main", revision=PIN["revision"])
BROWSE = dict(consent=True, page=1)
PREFIX = "/github/"


@pytest.fixture
def linked(cloud, monkeypatch):
    cloud.query("TRUNCATE github_pins,catalog_sources,repo_runs")
    monkeypatch.setenv("RELAY_PUBLIC_IMPORT", "1")
    monkeypatch.setenv("RELAY_GITHUB_ACCOUNT", "atlas:fixture")
    monkeypatch.delenv("RELAY_PUBLIC_AGENT", raising=False)
    owned = Mock(return_value=dict(login="fixture", repos=[PIN["repo"]], more=False))
    head = Mock(return_value=(PIN["revision"], "b" * 40))
    monkeypatch.setattr(github_account, "list_owned", owned)
    monkeypatch.setattr(github_public, "branch_head", head)
    monkeypatch.setattr(github_public, "_get", Mock(side_effect=AssertionError))
    return cloud, owned, head


def test_account_opt_in_and_workspace_scoping(linked, monkeypatch):
    q, owned, _ = linked
    assert get(q, "/imports").json()["github_account"] is True
    for role in ("read", "red", "other", "blue", "observer"):
        assert get(q, "/imports", role=role).json()["github_account"] is False
        post(q, BROWSE, PREFIX + "owned", role=role, expected=(403,))
    post(q, BROWSE, PREFIX + "owned", key="not-scoped", expected=(403,))
    for bad in [
        dict(consent=False),
        dict(consent=1),
        dict(page=0),
        dict(page=True),
        dict(login="other"),
    ]:
        post(q, BROWSE | bad, PREFIX + "owned", expected=(422,))
    owned.assert_not_called()
    assert post(q, BROWSE, PREFIX + "owned") == owned.return_value
    owned.assert_called_once_with(1, "fixture")
    monkeypatch.delenv("RELAY_GITHUB_ACCOUNT")
    post(q, BROWSE, PREFIX + "owned", expected=(403,))
    monkeypatch.delenv("RELAY_PUBLIC_IMPORT")
    post(q, COMPLETE, PREFIX + "pin", expected=(403,))
    post(q, dict(repo="fixture/editor", consent=True), PREFIX + "inspect", expected=(403,))
    owned.assert_called_once()


def test_pin_recheck_isolation_retention_and_removal(linked):
    q, _, head = linked
    for role in ("red", "read"):
        post(q, COMPLETE, PREFIX + "pin", role=role, expected=(403,))
    head.assert_not_called()
    head.return_value = ("d" * 40, "e" * 40)
    post(q, COMPLETE, PREFIX + "pin", expected=(409,))
    assert get(q, "/imports").json()["pins"] == []
    pin = {k: v for k, v in COMPLETE.items() if k != "consent"}
    head.return_value = (PIN["revision"], "b" * 40)
    for _ in range(2):
        assert post(q, COMPLETE, PREFIX + "pin")["pins"] == [pin]
    assert get(q, "/imports", role="read").json()["pins"] == [pin]
    assert get(q, "/imports", role="other").json()["pins"] == []
    head.reset_mock()
    post(q, COMPLETE, PREFIX + "unpin", role="other")
    state = get(q, "/imports").json()
    assert state["pins"] == [pin] and state["sources"] == []
    assert post(q, COMPLETE, PREFIX + "unpin")["pins"] == []
    head.assert_not_called()


def test_explicit_read_and_discovery_do_not_import_or_run(linked, monkeypatch):
    q, owned, _ = linked
    inspect = Mock(
        return_value={"repo": "fixture/editor", "branches": ["main"], "default_branch": "main"}
    )
    files = Mock(return_value={"paths": ["en.json"], "truncated": False, "revision": "a" * 40})
    monkeypatch.setattr(github_public, "inspect_repo", inspect)
    monkeypatch.setattr(github_public, "discover", files)
    request = dict(repo=PIN["repo"], consent=True)
    post(q, request, PREFIX + "inspect", role="red", expected=(403,))
    post(q, request | dict(branch="main", consent=False), PREFIX + "files", expected=(422,))
    inspect.assert_not_called()
    files.assert_not_called()
    assert post(q, request, PREFIX + "inspect") == inspect.return_value
    assert post(q, request | dict(branch="main"), PREFIX + "files") == files.return_value
    owned.assert_not_called()
    assert get(q, "/imports").json()["sources"] == []
    assert not get(q).json()["runs"]
    files.side_effect = ValueError("GitHub redirects are not supported.")
    post(q, request | dict(branch="main"), PREFIX + "files", expected=(422,))
