"""Private, one-shot Hub API fixture with real PostgreSQL and no external provider."""

from pathlib import Path

import pytest

from scripts.hub_virtax_lab_api import controller


def test_real_hub_trial(tmp_path, capsys):
    directory = tmp_path / "trial"
    with controller(directory) as h:
        assert h.get("")["user"]["id"] == h.owner
        assert h.get("", h.dev)["user"]["id"] == h.user
        assert h.get("", "", 401)["error"]["code"] == "authentication"
        (project,) = h.get("", h.dev)["projects"]
        assert project["id"] == h.pid and project["role"] == "developer"
        assert project["dispatch_enabled"] is False
        (service,) = h.get(h.path + "/services")["items"]
        assert service["id"] == h.sid and service["status"] == "unconfigured"
        (env,) = h.get(h.path + "/environments")["items"]
        assert env["id"] == h.eid and env["kind"] == "production"
        with h.database.connect() as db:
            assert db.execute("SHOW listen_addresses").fetchone()["listen_addresses"] == ""
            assert db.execute("SELECT mode FROM hub_ledger").fetchone()["mode"] == "dedicated"
        with pytest.raises(FileExistsError), controller(directory):
            pytest.fail("Reused a live ledger")
        path = h.path + "/tasks"
        body = {"name": "Issue", "description": "private sample", "service_id": h.sid}
        task = h.post(path, body, h.dev, key="one")
        assert h.post(path, body, h.dev, key="one") == task
        h.member("revoked")
        h.post(path, body, h.dev, key="one", status=404)
        with pytest.raises(RuntimeError) as error:
            h.get(path, h.dev)
        assert str(error.value) == "Hub GET expected HTTP 200, received 404"
    assert h.client.is_closed
    assert not (directory / "ledger/pg/postmaster.pid").exists()
    assert (directory / "ledger/pg/PG_VERSION").is_file()
    with pytest.raises(FileExistsError), controller(directory):
        pytest.fail("Reused a stopped ledger")
    captured = capsys.readouterr()
    for secret in (h.dev, h.token, "private sample"):
        assert secret not in captured.out + captured.err + repr(h)


def test_rejects_non_private_directories_and_existing_ledger(tmp_path):
    with pytest.raises(ValueError), controller(Path("relative")):
        pytest.fail("Used relative directory")
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    linked = tmp_path / "linked"
    linked.symlink_to(private, target_is_directory=True)
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    for directory in (linked, shared):
        with pytest.raises(RuntimeError, match="private"), controller(directory):
            pytest.fail("Initialized an untrusted directory")
        assert not (directory / "ledger").exists()
    (private / "ledger").symlink_to(shared, target_is_directory=True)
    with pytest.raises(FileExistsError), controller(private):
        pytest.fail("Followed a ledger link")
    assert not list(shared.iterdir())
