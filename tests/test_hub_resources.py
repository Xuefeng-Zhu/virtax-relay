"""The lab preflight compares synthetic offline receipts. No worker is contacted."""

import hashlib
import json

import pytest

from scripts import check_hub_resources as lab

INVENTORY = lab.read_json(lab.INVENTORY)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def receipt(kind):
    # Separate channels may use a single external machine. The standby has additional replica slots.
    subjects = {role: group for group, roles in INVENTORY["physical"].items() for role in roles}
    subjects.update({asset: asset for asset in INVENTORY["assets"]})
    data = {
        "kind": kind,
        "trial_id": "trial",
        "scope": INVENTORY["scope"],
        "issued_at": 100,
        "valid_until": 200,
        "source_sha256": digest(kind),
        "resources": {
            role: {"subject_sha256": digest(subject), "slots": 2 if role == "dev" else 1}
            for role, subject in subjects.items()
        },
    }
    if kind == "observation":
        for role in INVENTORY["physical"]["observation"]:
            data["resources"][role]["sample_sha256"] = digest(role)
    return data


def compare(observation):
    return lab.compare(INVENTORY, receipt("allocation"), observation, "trial", 100)


def test_inventory_and_current_machine_never_count_as_lab_evidence(capsys):
    assert lab.main([]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["offline_only"] and report["local_only"]["os"]
    assert report["local_only"]["source_file_present"].keys() == INVENTORY["local_only"].keys()
    assert all(row["status"] == "unverified" for row in report["resources"].values())
    assert all(row["status"] == "unverified" for row in report["checks"].values())
    assert lab.main(["--require", "P01"]) == 1
    assert lab.main(["--require", "unknown"]) == 2


def test_every_role_is_scoped_and_consumed_by_a_rehearsal():
    roles = [role for group in INVENTORY["physical"].values() for role in group]
    roles.extend(INVENTORY["assets"])
    assert len(roles) == len(set(roles))
    checks = INVENTORY["checks"]
    for needs in checks.values():
        assert needs and all(type(n) is int and n > 0 for n in needs.values())
    assert set(roles) == set().union(*checks.values())
    assert all(row["status"] == "matched" for row in compare(receipt("observation"))["checks"].values())


@pytest.mark.parametrize(
    "first,second,task",
    [
        ("primary", "dev", "V02"),
        ("primary", "sync", "P01"),
        ("primary", "redis", "P03"),
        ("takeover", "resync", "P02"),
        ("dev", "egress", "V03"),
        ("primary", "client", "P02"),
        ("sync", "replication", "P01"),
        ("github-web", "github-api", "Q03"),
    ],
)
def test_matching_documents_cannot_override_physical_or_asset_conflicts(first, second, task):
    plan, seen = receipt("allocation"), receipt("observation")
    for data in (plan, seen):
        rows = data["resources"]
        rows[first]["subject_sha256"] = rows[second]["subject_sha256"]
    report = lab.compare(INVENTORY, plan, seen, "trial", 130)
    assert f"shared_with_{second}" in report["resources"][first]["reasons"]
    assert report["checks"][task]["status"] == "unverified"
    assert report["checks"]["B02"]["status"] == "matched"


def test_insufficient_slots_and_missing_stream_limit_only_related_checks():
    seen = receipt("observation")
    seen["resources"]["dev"]["slots"] = 1
    seen["resources"]["resync"]["slots"] = 0
    del seen["resources"]["registry"]
    checks = compare(seen)["checks"]
    assert checks["V03"]["status"] == checks["P01"]["status"] == "matched"
    assert checks["V04"]["required_slots_unmet"] == {"dev": 2}
    assert checks["P02"]["required_slots_unmet"] == {"resync": 1}
    assert checks["B02"]["required_slots_unmet"] == {"registry": 1}


def test_current_identity_and_independent_sources_are_required():
    seen = receipt("observation")
    seen["resources"]["primary"]["subject_sha256"] = digest("different-host")
    assert compare(seen)["resources"]["primary"]["reasons"] == ["identity_mismatch"]
    assert compare(None)["resources"]["sync"]["reasons"] == ["missing_observation"]
    for issue in ({"valid_until": 100, "issued_at": 99}, {"issued_at": 101}):
        assert compare(seen | issue)["resources"]["sync"]["reasons"] == ["out_of_window_observation"]
    invalid = [{"scope": "production"}, {"trial_id": "prior"}, {"source_sha256": digest("allocation")}]
    for issue in invalid:
        with pytest.raises(ValueError):
            compare(seen | issue)


def test_distinct_observer_channels_must_supply_their_own_sample():
    seen = receipt("observation")
    channels = seen["resources"]
    channels["sink"]["sample_sha256"] = channels["egress"]["sample_sha256"]
    del channels["writes"]["sample_sha256"]
    report = compare(seen)
    assert report["resources"]["writes"]["reasons"] == ["missing_channel_sample"]
    for channel in ("sink", "egress"):
        assert report["resources"][channel]["reasons"] == ["reused_channel_sample"]
    assert report["checks"]["P01"]["status"] == "matched"
    assert report["checks"]["V03"]["status"] == "unverified"


def test_cli_compares_both_files_without_disclosing_input(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(lab.time, "time", lambda: 120)
    args = ["--trial-id", "trial", "--require", "P01"]
    for kind in ("allocation", "observation"):
        path = tmp_path / kind
        row = receipt(kind)
        del row["resources"]["domain"]
        path.write_text(json.dumps(row))
        args.extend([f"--{kind}", str(path)])
    assert lab.main(args) == 0
    assert lab.main([*args, "--require", "H02"]) == 1
    assert lab.main(args[2:]) == 2
    assert digest("simulated-primary") not in capsys.readouterr().out
    duplicate = '{"trial_id":"private-value",' + json.dumps(row)[1:]
    row["resources"]["dev"]["slots"] = True
    for data in (json.dumps(row), duplicate, "private-value"):
        path.write_text(data)
        assert lab.main(args) == 2
        output = capsys.readouterr()
        assert output.out == "" and "private-value" not in output.err
