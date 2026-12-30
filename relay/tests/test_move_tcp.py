"""Exercise the measured wire protocol without a VM or a migration claim."""

import json
import socket
import threading
from queue import Queue
from types import SimpleNamespace

from scripts import move


def test_existing_witness_socket_survives_stage_changes_but_never_reconnects():
    address, trial, marker = "127.0.0.1", "a" * 32, "b" * 32
    received, replies, advance = Queue(), Queue(), Queue()

    class Loopback(move.Observer):
        def server_bind(self):
            self.server_address = (address, 0)
            super().server_bind()

        def record(self, *args, **kwargs):
            super().record(*args, **kwargs)
            received.put(self.events[-1])

    def record(name, **event):
        replies.put(event)
        if "error" not in event:
            advance.get(timeout=5)  # One request per stage, independent of scheduling.

    with Loopback(SimpleNamespace(listener=address), address, {address}) as host:

        def control(action):
            with socket.create_connection(host.server_address, timeout=3) as sock:
                move.send(sock, dict(action=action, trial=trial, witness=True))
                with sock.makefile("rb") as reader:
                    return json.loads(reader.readline())

        server = threading.Thread(target=host.serve_forever, args=(0.02,), daemon=True)
        sender = threading.Thread(
            target=move.stream,
            args=(host.server_address, None, trial, marker, "witness_existing", record),
            daemon=True,
        )
        server.start()
        try:
            assert control("start") == {"trial": trial}
            sender.start()
            for seq, stage in enumerate(("before", "moving", "after"), 1):
                if seq > 1:
                    assert control(stage) == {"trial": trial}
                    advance.put(None)
                row, ack = received.get(timeout=3), replies.get(timeout=3)
                assert row["stage"] == ack["ack_stage"] == stage
                assert row["seq"] == ack["seq"] == ack["ack"] == seq
                assert row["previous_ack"] == seq - 1
                assert row["marker"] == ack["marker"] == marker
                assert row["connection"] == ack["connection"] == host.events[0]["connection"]
                assert row["peer_port"] == ack["local_port"] == host.events[0]["peer_port"]

            # The server remains reachable, but its handler now closes the data socket.
            assert control("stop")["events"] == host.events
            advance.put(None)
            failure = replies.get(timeout=3)
            assert failure["error"] and failure["socket_state"] == "closed"
            assert (failure["seq"], failure["ack"]) == (4, 3)
            sender.join(timeout=2)
            assert not sender.is_alive() and replies.empty()
        finally:
            host.shutdown()
            server.join(timeout=2)
