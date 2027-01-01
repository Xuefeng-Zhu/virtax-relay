"""Exercise the private WAL bridge without a listener, pg_receivewal or a cloud client."""

import socket
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import MagicMock, Mock

import pytest

from scripts import hub_virtax_receiver as receiver
from server.provider import ReviewRequired


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PGPASSWORD", "unused")
    root = tmp_path / ("batch-" + "x" * 110)
    root.mkdir(mode=0o700)
    observer = Obj(peer_id="fresh", source="10.110.1.2", peer="10.110.1.3")
    client = Mock()
    trial = Obj(docker=True, observer=observer, client=client)
    proc = Mock()
    proc.poll.return_value = None
    spawn = Mock(return_value=proc)
    monkeypatch.setattr(receiver.subprocess, "Popen", spawn)
    server = MagicMock()
    server.__enter__.return_value = server
    listener = Mock(return_value=server)
    monkeypatch.setattr(receiver.socket, "socket", listener)
    conn = MagicMock()
    server.accept.return_value = (conn, None)
    channel = MagicMock()
    channel.__enter__.return_value = channel
    client.inside.tunnel.return_value = channel
    sent, received = threading.Event(), threading.Event()
    stopped, closed = threading.Event(), threading.Event()
    workers = []

    def requests():
        workers.append(threading.current_thread())
        yield b"request"
        assert stopped.wait(5)
        yield b""

    def responses():
        workers.append(threading.current_thread())
        yield Obj(bytes=b"response")
        assert closed.wait(5)

    conn.recv.side_effect = requests()
    conn.shutdown.side_effect = lambda *_: stopped.set()
    conn.sendall.side_effect = lambda *_: received.set()
    channel.send.side_effect = lambda *_: sent.set()
    channel.__iter__.side_effect = responses
    channel.__exit__.side_effect = lambda *_: closed.set()
    return Obj(
        trial=trial,
        root=root,
        proc=proc,
        spawn=spawn,
        listener=listener,
        server=server,
        conn=conn,
        channel=channel,
        workers=workers,
        sent=sent,
        received=received,
        closed=closed,
    )


def test_private_receiver_bridges_both_directions_and_drains(lab):
    def shutdown(timeout):
        assert timeout == 20 and not lab.closed.is_set()
        lab.conn.shutdown.assert_not_called()
        lab.proc.poll.return_value = 0
        return 0

    lab.proc.wait.side_effect = shutdown
    Path("wal").mkdir()
    Path("wal/existing").write_bytes(b"retained")
    Path("stop-receiver").touch()
    Path("lan.json").write_text("not this trial")
    with receiver.protected_receiver(lab.trial, lab.root) as check_alive:
        assert lab.sent.wait(2) and lab.received.wait(2)
        check_alive()
        lab.trial.client.inside.tunnel.assert_called_once_with("fresh", address="10.110.1.2", port=5432)
        assert lab.channel.send.call_args.args[0].bytes == b"request"
        lab.conn.sendall.assert_called_once_with(b"response")
        lab.listener.assert_called_once_with(socket.AF_UNIX, socket.SOCK_STREAM)
        path = Path(lab.server.bind.call_args.args[0])
        assert path.name == ".s.PGSQL.55434" and path.parent.parent == Path("/tmp")
        assert path.parent.stat().st_mode & 0o777 == 0o700
        assert (lab.root / "wal").stat().st_mode & 0o777 == 0o700
        lab.spawn.assert_called_once_with(
            [
                "/usr/bin/pg_receivewal",
                "--synchronous",
                "--no-loop",
                "--directory",
                str(lab.root / "wal"),
                "--dbname",
                f"host={path.parent} port=55434 application_name=relaywal user=relaywal sslmode=disable gssencmode=disable",
            ],
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
        )
    assert not path.parent.exists()
    assert Path("wal/existing").read_bytes() == b"retained" and Path("stop-receiver").exists()
    assert lab.closed.is_set() and all(not worker.is_alive() for worker in lab.workers)
    lab.conn.shutdown.assert_called_once_with(socket.SHUT_RDWR)
    lab.proc.send_signal.assert_called_once_with(receiver.signal.SIGINT)
    lab.proc.terminate.assert_not_called()
    lab.proc.wait.assert_called_once_with(timeout=20)


def test_unclean_receiver_shutdown_is_not_success(lab):
    lab.proc.wait.return_value = 1
    with pytest.raises(ReviewRequired, match="shutdown failed"):
        with receiver.protected_receiver(lab.trial, lab.root):
            assert lab.sent.wait(2)
    assert lab.closed.is_set()


def test_caller_exception_drains_and_kills_stuck_child(lab):
    lab.proc.wait.side_effect = [subprocess.TimeoutExpired("pg_receivewal", 20), -9]
    with pytest.raises(ValueError, match="caller"):
        with receiver.protected_receiver(lab.trial, lab.root):
            assert lab.sent.wait(2) and lab.received.wait(2)
            raise ValueError("caller")
    assert lab.closed.is_set() and all(not worker.is_alive() for worker in lab.workers)
    lab.proc.terminate.assert_called_once()
    lab.proc.kill.assert_called_once()
    assert lab.proc.wait.call_count == 2


def test_child_exit_fails_even_if_caller_skips_last_check(lab):
    with pytest.raises(ReviewRequired, match="receiver exited"):
        with receiver.protected_receiver(lab.trial, lab.root) as check_alive:
            check_alive()
            lab.proc.poll.return_value = 0
    lab.proc.terminate.assert_not_called()
    lab.proc.send_signal.assert_not_called()
    assert lab.closed.is_set()


def test_witness_eof_is_unhealthy_while_process_is_still_running(lab):
    with pytest.raises(ReviewRequired, match="tunnel stopped"):
        with receiver.protected_receiver(lab.trial, lab.root) as check_alive:
            assert lab.received.wait(2)
            lab.closed.set()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                check_alive()
                time.sleep(0.001)
            pytest.fail("undetected tunnel EOF")
    lab.proc.terminate.assert_called_once()


def test_accept_timeout_stops_receiver(lab):
    lab.server.accept.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        with receiver.protected_receiver(lab.trial, lab.root):
            pytest.fail("accepted")
    lab.proc.terminate.assert_called_once()
    lab.proc.wait.assert_called_once()
    lab.trial.client.inside.tunnel.assert_not_called()


def test_refuses_reuse_shared_storage_and_invalid_witness(lab):
    with pytest.raises(ReviewRequired, match="fresh WAL batch"):
        receiver.receive(lab.trial)
    assert not Path("wal").exists()
    Path("alias").symlink_to(lab.root, target_is_directory=True)
    with pytest.raises(ReviewRequired, match="private"), receiver.protected_receiver(lab.trial, "alias"):
        pytest.fail("symlink")
    (lab.root / "wal").mkdir()
    with pytest.raises(FileExistsError), receiver.protected_receiver(lab.trial, lab.root):
        pytest.fail("reused")
    lab.root.chmod(0o755)
    with (
        pytest.raises(ReviewRequired, match="private"),
        receiver.protected_receiver(lab.trial, lab.root),
    ):
        pytest.fail("shared")
    lab.trial.observer.peer = "10.110.2.3"
    with pytest.raises(ValueError, match="pair"):
        receiver.tunnel(lab.trial, 8080)
    del lab.trial.observer
    with (
        pytest.raises(ReviewRequired, match="witness"),
        receiver.protected_receiver(lab.trial, lab.root),
    ):
        pytest.fail("legacy")
    lab.spawn.assert_not_called()
    lab.trial.client.inside.tunnel.assert_not_called()


def test_legacy_tunnel_still_reads_original_pair(lab, monkeypatch):
    del lab.trial.observer
    monkeypatch.setattr(receiver, "read", lambda key: "old-" + key)
    Path("lan.json").write_text('{"source":"10.111.8.2"}')
    receiver.tunnel(lab.trial, 8080)
    lab.trial.client.inside.tunnel.assert_called_once_with("old-peer", address="10.111.8.2", port=8080)
