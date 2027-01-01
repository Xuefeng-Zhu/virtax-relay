"""Offline branch observations using the GitHub App REST test transport."""

import pytest
from test_hub_github import BASE, grant
from test_hub_github import api as api

from server.hub_build import BuildError
from server.hub_delivery import DeliveryError
from server.hub_github import BranchTip


def reader(auth):
    def source(pid, sid):
        assert (pid, sid) == ("p", "service-id")
        return auth["source"]

    return BranchTip(source, lambda pid, sid: auth, lambda: "offline-jwt")


def test_reads_only_pinned_ref_and_refreshes_tip(api):
    auth = grant()
    del auth["write_repo_id"]
    name = "release/production"
    auth["source"]["branch"] = auth["repositories"][0]["branch"] = name
    tip = reader(auth)
    for revision in (BASE, "b" * 40):
        api.refs[name] = revision
        assert tip("p", "service-id") == revision
    assert api.token_scopes == [{"contents": "read"}] * 2
    assert [call for call in api.calls if call[1].startswith(api.prefix)] == [
        ("GET", api.prefix + "/git/ref/heads/" + name)
    ] * 2
    assert not api.writes


@pytest.mark.parametrize("case", ["project", "installation", "revoked", "branch"])
def test_invalid_binding_rejected_before_token(api, case):
    auth = grant("other" if case == "project" else "p")
    if case == "installation":
        auth["installation_id"] += 1
    elif case == "revoked":
        auth["active"] = False
    elif case == "branch":
        auth["source"]["branch"] = "other"
    with pytest.raises((DeliveryError, BuildError)):
        reader(auth)("p", "service-id")
    assert not api.calls


@pytest.mark.parametrize("case", ["permissions", "public", "scope", "missing", "sha", "ref"])
def test_wrong_provider_response_is_not_a_tip(api, case):
    if case == "permissions":
        api.bad_permissions = {"contents": "write"}
    elif case == "public":
        api.repo["private"] = False
    elif case == "scope":
        api.installation["total_count"] = 2
    elif case == "missing":
        api.refs.clear()
    elif case == "sha":
        api.refs["main"] = "not-a-commit"
    else:
        api.read = lambda *_: dict(ref="refs/heads/other", object=dict(type="commit", sha=BASE))
    with pytest.raises(DeliveryError):
        reader(grant())("p", "service-id")
    assert not api.writes


@pytest.mark.parametrize("case", ["revoked", "rebound", "transferred"])
def test_tip_discarded_if_binding_changes_during_read(api, case):
    auth = grant()

    def hook(method, path):
        if path.endswith("/git/ref/heads/main"):
            if case == "revoked":
                auth["active"] = False
            elif case == "rebound":
                auth["source"]["generation"] = auth["generation"] = 2
            else:
                api.repo["full_name"] = "new-owner/repo"

    api.hook = hook
    with pytest.raises((DeliveryError, BuildError)):
        reader(auth)("p", "service-id")
    assert not api.writes


def test_revocation_during_exchange_stops_before_inspection(api):
    auth = grant()

    def revoke(method, path):
        if path.endswith("/access_tokens"):
            auth["active"] = False

    api.hook = revoke
    with pytest.raises(BuildError):
        reader(auth)("p", "service-id")
    assert len(api.calls) == 1 and api.calls[0][1].endswith("/access_tokens")
