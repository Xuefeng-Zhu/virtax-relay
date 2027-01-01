"""One private, two-worker Virtax move. Run 'observe' on the source host first.

The secondary needs only Python. A stationary guest tests inbound TCP over
a private Virtax network. Neither guest has credentials or a public port.
Both sides report monotonic times relative to their own observer, plus UTC.
For an independent witness, run the same observe command on a third private
host, repeating --peer for each allowed worker NAT address, then add
--witness WITNESS_IP on the controller. The five original streams still run.
Only the two additional streams use the witness on TCP 28741.
"""

import argparse
import inspect
import ipaddress
import json
import os
import secrets
import socket
import socketserver
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

PORT = 28741
WITNESS = ("witness_existing", "witness_new")


def send(sock, message):
    sock.sendall(json.dumps(message, separators=(",", ":")).encode() + b"\n")


def stream(address, bind, trial, marker, name, record):
    """Stop the original stream permanently on disconnect after the first ACK."""
    seq = ack = 0
    persistent = name.endswith("existing")
    while True:
        endpoint = dict(peer=address[0], peer_port=address[1]) if marker else {}
        try:
            with socket.create_connection(address, 1, source_address=bind) as sock:
                if marker:
                    endpoint["local_port"] = sock.getsockname()[1]
                sock.settimeout(8 if persistent else 1)
                with sock.makefile("rb") as reader:
                    while True:
                        seq += 1
                        start = time.monotonic_ns()
                        send(sock, [trial, name, seq, ack, marker])
                        received, seen, connection, *stage = json.loads(reader.readline(512))
                        if received != seq or (marker and marker != seen):
                            raise ValueError("invalid ACK")
                        ack = received
                        # The guest runs Linux. Also retain the actual TCP_INFO
                        # state sampled immediately after receiving the ACK.
                        if marker and hasattr(socket, "TCP_INFO"):
                            endpoint["tcp_state"] = sock.getsockopt(
                                socket.IPPROTO_TCP, socket.TCP_INFO, 1
                            )[0]
                        record(
                            name,
                            seq=seq,
                            ack=ack,
                            marker=seen,
                            connection=connection,
                            ack_stage=stage[0] if stage else None,
                            socket_state="established",
                            **endpoint,
                            rtt_ms=round((time.monotonic_ns() - start) / 1e6, 3),
                        )
                        if not persistent:
                            break
                        time.sleep(0.05)
        except (OSError, ValueError, TypeError) as error:
            record(name, seq=seq, ack=ack, error=type(error).__name__, socket_state="closed", **endpoint)
            if persistent and ack:
                return
        time.sleep(0.20)


def guest(trial, local, remote, witness=None):
    marker = secrets.token_hex(16)
    progress = {}
    witness_events = []
    lock = threading.Lock()
    start = time.monotonic_ns()
    # A fresh synthetic artifact on the OCI boot disk. This process never
    # rewrites it. Each status request independently opens and hashes the file.
    with open("/relay-move-fixture.bin", "xb") as fixture:
        fixture.write(secrets.token_bytes(65536))
    os.chmod("/relay-move-fixture.bin", 0o444)

    def record(name, **event):
        with lock:
            event.update(ms=round((time.monotonic_ns() - start) / 1e6, 3), utc_ns=time.time_ns())
            progress[name] = event
            if name.startswith("witness_"):
                witness_events.append(dict(stream=name, **event))

    class Reply(socketserver.StreamRequestHandler):
        def handle(self):
            self.request.settimeout(10)
            connection = secrets.token_hex(8)
            while line := self.rfile.readline(512):
                key, name, seq, _, _ = json.loads(line)
                if key != trial or name not in ("in_existing", "in_new"):
                    return
                send(self.request, [seq, marker, connection])

    server = socketserver.ThreadingTCPServer(("0.0.0.0", 8765), Reply)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    flows = [("out_existing", local), ("out_new_source", local), ("out_new_target", remote)]
    if witness:
        flows.extend([("witness_existing", witness), ("witness_new", witness)])
    for name, host in flows:
        threading.Thread(
            target=stream, args=((host, 28741), None, trial, marker, name, record), daemon=True
        ).start()
    tick = 0
    while True:
        tick += 1
        with lock:
            snapshot = dict(marker=marker, tick=tick, progress=progress.copy(), utc_ns=time.time_ns())
            if witness:
                snapshot["witness_events"] = witness_events.copy()
        with open("/tmp/probe.tmp", "w") as file:
            json.dump(snapshot, file)
        os.replace("/tmp/probe.tmp", "/tmp/probe.json")
        time.sleep(0.05)


def peer(trial, address):
    # This second guest stays on the original worker. Its clock is independent
    # of the moving guest. Only this private network is reachable.
    start = time.monotonic_ns()
    events = []

    def record(name, **data):
        stage = "before"
        if os.path.exists("/tmp/stage"):
            with open("/tmp/stage") as source:
                stage = source.read()
        events.append(
            dict(
                stream=name,
                stage=stage,
                ms=round((time.monotonic_ns() - start) / 1e6, 3),
                utc_ns=time.time_ns(),
                **data,
            )
        )

    for name in ["in_existing", "in_new"]:
        threading.Thread(
            target=stream, args=((address, 8765), None, trial, "", name, record), daemon=True
        ).start()
    while True:
        with open("/tmp/probe.tmp", "w") as file:
            json.dump(events.copy(), file)
        os.replace("/tmp/probe.tmp", "/tmp/probe.json")
        time.sleep(0.10)


def guest_code(role=guest):
    return (
        "import json, os, secrets, socket, socketserver, sys, threading, time\n"
        + "\n".join(inspect.getsource(f) for f in (send, stream, role))
        + f"\n{role.__name__}(*sys.argv[1:])\n"
    )


def private(text):
    ip = ipaddress.IPv4Address(text)
    if not any(ip in ipaddress.ip_network(s) for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise argparse.ArgumentTypeError("requires a private IPv4 address")
    return str(ip)


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def new_log(path):
    # Never overwrite an existing trial.
    with path.open("x") as f:
        f.write("{}\n")
    path.chmod(0o600)


def save(path, data):
    tmp = path.with_name(path.name + "." + secrets.token_hex(4))
    with tmp.open("x") as out:
        tmp.chmod(0o600)
        json.dump(data, out, indent=2)
        out.write("\n")
    tmp.replace(path)


class Observer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, args, control, peers):
        self.args, self.control, self.peers = args, control, peers
        self.rejected = set()
        self.trial = None
        self.stage = "before"
        self.events = []
        self.witness = False
        self.final = None
        self.ended = threading.Event()
        self.start = time.monotonic_ns()
        super().__init__((args.listener, PORT), Handler)

    def record(self, name, stage, **data):
        self.events.append(
            dict(
                stream=name,
                stage=stage,
                ms=round((time.monotonic_ns() - self.start) / 1e6, 3),
                utc_ns=time.time_ns(),
                **data,
            )
        )

    def verify_request(self, request, client_address):
        if client_address[0] not in self.peers:
            self.rejected.add(client_address[0])
            return False
        return True

    def snapshot(self):
        return dict(
            trial=self.trial,
            listener=self.args.listener,
            events=self.events.copy(),
            rejected=sorted(self.rejected),
        )


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        host = self.server
        self.request.settimeout(12)
        peer = self.client_address[0]
        conn = secrets.token_hex(8)
        try:
            while line := self.rfile.readline(512):
                item = json.loads(line)
                if isinstance(item, dict):
                    if peer != host.control or not host.control:
                        return
                    action, trial = item["action"], item["trial"]
                    if action == "ping" and not host.trial:
                        send(self.request, {"trial": trial})
                        return
                    if action == "start" and not host.trial:
                        if len(trial) != 32 or not trial.isalnum():
                            return
                        host.witness = item.get("witness", False)
                        host.trial = trial
                    if host.trial != trial:
                        return
                    if action in ("moving", "after"):
                        host.stage = action
                    if action == "stop":
                        # Persist exactly what the controller receives, even as
                        # background senders finish their final exchange.
                        host.final = host.snapshot()
                        send(self.request, host.final)
                        host.ended.set()
                    else:
                        send(self.request, {"trial": trial})
                    return
                trial, name, seq, ack, marker = item
                allowed = (
                    WITNESS if host.witness else ("out_existing", "out_new_target", "out_new_source")
                )
                if (
                    not host.trial
                    or trial != host.trial
                    or name not in allowed
                    or host.final is not None
                ):
                    return
                stage = host.stage
                send(self.request, [seq, marker, conn, stage])
                host.record(
                    name,
                    stage,
                    seq=seq,
                    previous_ack=ack,
                    marker=marker,
                    peer=peer,
                    peer_port=self.client_address[1],
                    connection=conn,
                )
        except (OSError, ValueError, KeyError, TypeError):
            return


def observe(args):
    control = args.control
    with Observer(args, control, {control, *args.peer}) as host:
        threading.Thread(target=host.serve_forever, daemon=True).start()
        print("Observer ready", flush=True)
        try:
            host.ended.wait(args.duration)
        finally:
            host.shutdown()
            save(args.output, host.final or host.snapshot())
    return 0 if host.ended.is_set() else 2


def remote(args, trial, action, witness=False):
    address = args.witness if witness else args.remote_listener
    with socket.create_connection(
        (address, PORT), 5, source_address=(os.environ["VIRTAX_API"], 0)
    ) as sock:
        send(sock, dict(trial=trial, action=action, witness=witness))
        with sock.makefile("rb") as reader:
            reply = json.loads(reader.readline(8_000_000))
            require(reply["trial"] == trial, "unexpected observer trial")
            if action == "stop":
                require(reply["listener"] == address, "unexpected observer address")
            return reply


def wait_until(read, ready, seconds):
    end = time.monotonic() + seconds
    while True:
        result = read()
        if ready(result):
            return result
        require(time.monotonic() < end, "observation deadline exceeded")
        time.sleep(0.10)


def guest_status(client, machine, stage=None):
    import virtax

    data = bytearray()
    command = """import hashlib, json, pathlib
report = json.loads(pathlib.Path('/tmp/probe.json').read_text())
if isinstance(report, dict):
    artifact = pathlib.Path('/relay-move-fixture.bin').read_bytes()
    report['file_bytes'] = len(artifact)
    report['file_sha256'] = hashlib.sha256(artifact).hexdigest()
print(json.dumps(report))
"""
    if stage in ("moving", "after"):
        command = (
            f"import os; open('/tmp/stage.tmp','w').write({stage!r}); "
            "os.replace('/tmp/stage.tmp','/tmp/stage'); print('true')"
        )
    with client.inside.exec(
        machine,
        ["/usr/local/bin/python", "-c", command],
        timeout=timedelta(seconds=5),
    ) as cmd:
        cmd.end()
        for event in cmd:
            if isinstance(event, virtax.Output):
                data.extend(event.bytes)
                require(len(data) < 2_000_000, "oversized guest status")
            elif isinstance(event, virtax.Exited) and event.code == 0:
                return json.loads(data)
    return None


def owned(obj, labels):
    require(all(obj.labels.get(k) == v for k, v in labels.items()), "resource label mismatch")
    return obj


def cleanup(client, log):
    import virtax

    ids = log["ids"]
    labels = log["labels"]
    removed = log["removed"]
    for kind in ("peer", "machine", "peer_disk", "disk", "network"):
        if kind not in ids:
            continue
        key = {"peer": "machine", "peer_disk": "disk"}.get(kind, kind)
        api = getattr(client, key)
        obj = owned(api.get(ids[kind]), labels)
        require(obj.id == ids[kind], "unexpected resource")
        if key == "machine":
            require(not obj.moving and not obj.arriving, "machine still moving")
            disks = [d.disk for d in obj.shape.devices if isinstance(d, virtax.BlockDevice)]
            require(
                disks == [ids["disk" if kind == "machine" else "peer_disk"]], "unexpected disk layout"
            )
            if obj.phase != "stopped":
                api.stop(obj, force=True)
                wait_until(lambda: owned(api.get(obj.id), labels), lambda m: m.phase == "stopped", 30)
            require(api.remove(obj).left == tuple(disks), "unexpected detached disk")
        else:
            if key == "disk":
                require(not obj.frozen, "unexpected frozen disk")
            api.remove(obj)
        removed.append(ids[kind])


def summarize(events, marker, witness=False):
    result = {}
    names = ("in_existing", "in_new", "out_existing", "out_new_source", "out_new_target")
    for name in names + (WITNESS if witness else ()):
        rows = [e for e in events if e["stream"] == name]
        good = [e for e in rows if e.get("marker") == marker and not e.get("error")]
        gaps = [round(b["ms"] - a["ms"], 3) for a, b in zip(good, good[1:])]
        result[name] = dict(
            samples={s: sum(e["stage"] == s for e in good) for s in ("before", "moving", "after")},
            errors=sum("error" in e for e in rows),
            connections=len({e["connection"] for e in good}),
            peers=sorted({e["peer"] for e in good if "peer" in e}),
            max_gap_ms=max(gaps, default=None),
            sequence_breaks=sum(b["seq"] != a["seq"] + 1 for a, b in zip(good, good[1:])),
            ack_mismatches=sum(e.get("previous_ack", e["seq"] - 1) != e["seq"] - 1 for e in good),
        )
    return result


def verify_witness(log):
    """Join independently collected receiver rows to actual guest ACKs.

    Stage travels back on each ACK. It changes only on a controller signal
    after observed placement, avoiding comparisons of unrelated host clocks.
    """
    before, after, witness = log["before"], log["after"], log["witness"]
    marker = before["marker"]
    first, final = before["witness_events"], after["witness_events"]
    stages = ("before", "moving", "after")
    checks = log["witness_checks"] = {
        "trial_identity": witness["trial"] == log["trial"]
        and witness["listener"] == log["witness_address"]
        and bool(marker)
        and marker == after["marker"],
        "guest_history": bool(first) and final[: len(first)] == first,
        "observation_window": log["observation_ms"] > 8000,
    }
    counts = log["witness_acknowledged"] = {}
    for name in WITNESS:
        existing = name == "witness_existing"
        rows = [r for r in witness["events"] if r["stream"] == name]
        events = [e for e in final if e["stream"] == name]
        good = [e for e in events if not e.get("error")]
        counts[name] = {stage: sum(e["ack_stage"] == stage for e in good) for stage in stages}
        index = {r["seq"]: r for r in rows}
        chain = len(index) == len(rows) and bool(rows) and bool(good)
        for source, stage in ((rows, "stage"), (good, "ack_stage")):
            chain &= all(e["marker"] == marker and e[stage] in stages for e in source)
            chain = chain and all(
                a["ms"] <= b["ms"]
                and a["seq"] < b["seq"]
                and stages.index(a[stage]) <= stages.index(b[stage])
                for a, b in zip(source, source[1:])
            )
        ack = seq = 0
        for event in events:
            if event.get("error"):
                chain &= not existing and event["ack"] == ack and event["seq"] in (seq, seq + 1)
                seq = event["seq"]
                continue
            row = index.get(event["seq"])
            chain &= bool(
                row
                and event["seq"] == event["ack"] == seq + 1
                and row["previous_ack"] == ack
                and row["connection"] == event["connection"]
                and row["stage"] == event["ack_stage"]
                and event["peer"] == witness["listener"]
                and event["peer_port"] == PORT
                and event["socket_state"] == "established"
            )
            ack = seq = event["ack"]
        for snapshot in (before, after):
            history = [e for e in snapshot["witness_events"] if e["stream"] == name]
            checks["guest_history"] &= bool(history) and history[-1] == dict(
                stream=name, **snapshot["progress"][name]
            )
        confirmed = [e for e in good if e["ack_stage"] == "after"]
        fresh = bool(
            counts[name]["before"]
            and confirmed
            and confirmed[-1]["ack"] > before["progress"][name]["ack"] > 0
        )
        if existing:
            checks["same_socket"] = (
                len({(r["connection"], r["peer"], r["peer_port"]) for r in rows}) == 1
                and len({(e["connection"], e["local_port"]) for e in good}) == 1
            )
            checks["ack_chain"] = chain and all(
                r["seq"] == i and r["previous_ack"] == i - 1 for i, r in enumerate(rows, 1)
            )
            checks["post_move_ack"] = (
                checks["ack_chain"]
                and fresh
                and confirmed[-1]["ms"] - confirmed[0]["ms"] > 8000
                and index[confirmed[-1]["seq"]]["ms"] - index[confirmed[0]["seq"]]["ms"] > 8000
            )
        else:
            checks["new_connections"] = chain and len({r["connection"] for r in rows}) == len(rows)
            checks["new_post_move_ack"] = fresh
    log["witness_verified"] = all(checks.values())
    return log["witness_verified"]


def run(args, adapter, log, host):
    import virtax

    from server.native import IMAGE, PYTHON

    c = adapter.client
    adapter._verify_topology("move", dict(worker_id=args.target))
    nodes = c.cluster.nodes()
    workers = {w.name: w for w in nodes.members if w.kind == "worker"}
    require(args.source != args.target, "identical workers")
    for name in (args.source, args.target):
        w = workers[name]
        require(
            w.health == "alive" and w.membership == "serving" and w.placement == "included",
            "worker unavailable",
        )
    trial = host.trial
    labels = log["labels"]
    remote(args, trial, "ping")
    destinations = [args.listener, args.remote_listener]
    if args.witness:
        require(
            args.witness
            not in {
                *destinations,
                args.observer,
                *args.source_alias,
                os.environ["VIRTAX_API"],
                *(w.at for w in workers.values()),
            },
            "witness must be a separate private host",
        )
        destinations.append(args.witness)
        remote(args, trial, "ping", witness=True)

    def allocate(key, create):
        log["pending"] = key
        save(args.output, log)
        obj = owned(create(), labels)
        log["ids"][key] = obj.id
        log.pop("pending")
        save(args.output, log)
        print(key, obj.id, flush=True)
        return obj

    network = allocate("network", lambda: c.network.create(labels=labels))
    disk = allocate("disk", lambda: c.disk.from_image(IMAGE, labels=labels))

    def ready(d):
        require(not d.failed and not d.doubtful, "disk failed")
        return d.ready

    wait_until(lambda: c.disk.get(disk.id), ready, 120)
    # Arm both observers before any guest sends a sequence number.
    remote(args, trial, "start")
    log["observer_started"] = True
    if args.witness:
        remote(args, trial, "start", witness=True)
        log["witness_started"] = True
    egress = tuple(
        virtax.Rule(action="allow", to=ip + "/32", protocol="tcp", ports=(PORT,)) for ip in destinations
    ) + (virtax.Rule(action="deny", to="0.0.0.0/0"),)
    net = virtax.NetDevice(network=network.id, name="eth0", egress=egress)
    vm = allocate(
        "machine",
        lambda: c.machine.create(
            virtax.FromOci(disk=disk.id),
            on=args.source,
            command=[PYTHON],
            args=["-c", guest_code(), trial, *destinations],
            devices=[net],
            labels=labels,
            when_it_ends="stop",
        ),
    )

    def placement():
        seen = owned(c.machine.get(vm.id), labels)
        log["placement"].append(
            dict(
                utc_ns=time.time_ns(),
                worker=seen.on,
                phase=seen.phase,
                moving=seen.moving,
                arriving=bool(seen.arriving),
                called_off=seen.called_off.doing if seen.called_off else None,
            )
        )
        require(not seen.called_off, "transition called off")
        return seen

    def settled(vm, worker):
        return vm.on == worker and vm.phase == "running" and not vm.moving and not vm.arriving

    source_vm = wait_until(placement, lambda m: settled(m, args.source), 90)
    address = next(d.address for d in source_vm.shape.devices if isinstance(d, virtax.NetDevice))
    require(address and ipaddress.IPv4Address(address), "unknown guest IP")
    log["guest_ip"] = address
    log["inbound_path"] = "stationary peer on same private Virtax network"
    peer_disk = allocate("peer_disk", lambda: c.disk.from_image(IMAGE, labels=labels))
    wait_until(lambda: c.disk.get(peer_disk.id), ready, 120)
    peer_vm = allocate(
        "peer",
        lambda: c.machine.create(
            virtax.FromOci(disk=peer_disk.id),
            on=args.source,
            command=[PYTHON],
            args=["-c", guest_code(peer), trial, address],
            when_it_ends="stop",
            devices=[virtax.NetDevice(network=network.id, name="eth0", egress=False)],
            labels=labels,
        ),
    )
    wait_until(lambda: c.machine.get(peer_vm.id), lambda m: settled(m, args.source), 90)
    time.sleep(3)
    before = log["before"] = wait_until(lambda: guest_status(c, vm), bool, 10)
    require(settled(placement(), args.source), "source changed")
    require(
        all(before["progress"].get(k, {}).get("ack", 0) > 0 for k in ("out_existing", "out_new_source")),
        "No outbound baseline ACKs. Check listener access and source NAT.",
    )
    save(args.output, log)
    if args.witness:
        require(
            all(before["progress"].get(name, {}).get("ack", 0) > 0 for name in WITNESS),
            "No witness baseline. Check witness access and source NAT.",
        )
        remote(args, trial, "moving", witness=True)
    remote(args, trial, "moving")
    require(guest_status(c, peer_vm, "moving"), "peer unavailable")
    host.stage = "moving"
    log["move_requested_ns"] = time.time_ns()
    t = time.monotonic_ns()
    log["move_pending"] = True
    save(args.output, log)
    c.machine.move(vm, to=args.target)
    wait_until(placement, lambda m: settled(m, args.target), 90)
    log["move_pending"] = False
    log["move_observed_ns"] = time.time_ns()
    log["move_observed_ms"] = round((time.monotonic_ns() - t) / 1e6, 3)
    require(guest_status(c, peer_vm, "after"), "peer unavailable")
    host.stage = "after"
    remote(args, trial, "after")
    if args.witness:
        remote(args, trial, "after", witness=True)
    print("Placement observed on", args.target, flush=True)
    watching = time.monotonic_ns()
    time.sleep(15 if args.witness else 10)
    after = log["after"] = wait_until(lambda: guest_status(c, vm), bool, 10)
    log["observation_ms"] = round((time.monotonic_ns() - watching) / 1e6, 3)
    log["inbound"] = wait_until(lambda: guest_status(c, peer_vm), bool, 10)
    require(settled(c.machine.get(peer_vm.id), args.source), "peer moved")
    require(settled(placement(), args.target), "destination changed")
    log["continuity_checks"] = {
        "memory_marker": before["marker"] == after["marker"],
        "guest_progress": before["tick"] < after["tick"],
        "boot_file_sha256": before["file_sha256"] == after["file_sha256"]
        and before["file_bytes"] == after["file_bytes"] == 65536,
    }
    log["continuity"] = all(log["continuity_checks"].values())


def main(args):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from server.native import NativeProvider, _require_local_address

    _require_local_address(args.listener)
    trial = secrets.token_hex(16)
    log = dict(
        trial=trial,
        labels={"relay-move": trial},
        ids={},
        removed=[],
        public_ports_created=0,
        placement=[],
        safe_to_drain=False,
        source=args.source,
        target=args.target,
        observer=args.observer,
    )
    if args.witness:
        log.update(witness_verified=False, witness_address=args.witness)
    adapter = NativeProvider()
    try:
        require(adapter.endpoint.startswith("cluster:"), "requires local multi-worker control")
        with Observer(args, None, {args.observer, args.remote_listener, *args.source_alias}) as host:
            host.trial = trial
            threading.Thread(target=host.serve_forever, daemon=True).start()
            try:
                run(args, adapter, log, host)
            except Exception as exc:
                log["error"] = str(exc) if type(exc) is RuntimeError else type(exc).__name__
            finally:
                if log.get("witness_started"):
                    try:
                        log["witness"] = remote(args, trial, "stop", witness=True)
                    except Exception as exc:
                        log["witness_error"] = type(exc).__name__
                if log.get("observer_started"):
                    try:
                        log["remote"] = remote(args, trial, "stop")
                    except Exception as exc:
                        log["observer_error"] = type(exc).__name__
                host.shutdown()
                log["local"] = host.snapshot()
                try:
                    if "inbound" in log and "remote" in log:
                        events = log["local"]["events"] + log["remote"]["events"] + log["inbound"]
                        if args.witness:
                            events += log["witness"]["events"]
                        log["streams"] = summarize(events, log["before"]["marker"], bool(args.witness))
                        if args.witness:
                            verify_witness(log)
                except Exception as exc:
                    log["verification_error"] = type(exc).__name__
                save(args.output, log)
                try:
                    if log.get("pending") or log.get("move_pending"):
                        raise RuntimeError("unresolved transition; inspect trial labels before cleanup")
                    cleanup(adapter.client, log)
                except Exception as exc:
                    log["cleanup_error"] = str(exc) if type(exc) is RuntimeError else type(exc).__name__
                log["passed"] = bool(
                    log.get("continuity")
                    and "streams" in log
                    and not any(k == "error" or k.endswith("_error") for k in log)
                    and (not args.witness or log["witness_verified"])
                )
                save(args.output, log)
    finally:
        adapter.close()
    print(
        json.dumps(
            {
                k: v
                for k, v in log.items()
                if k not in ("local", "remote", "witness", "placement", "inbound", "before", "after")
            },
            indent=2,
        )
    )
    return 0 if log["passed"] else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    observer = sys.argv[1:2] == ["observe"]
    parser.add_argument("--listener", type=private, required=True)
    parser.add_argument("--output", type=Path, required=True)
    if observer:
        parser.add_argument("--control", type=private, required=True)
        parser.add_argument(
            "--peer",
            type=private,
            action="append",
            default=[],
            help="allow a guest NAT address (repeatable)",
        )
        parser.add_argument("--duration", type=int, default=300)
    else:
        parser.add_argument("--observer", type=private, required=True)
        parser.add_argument("--witness", type=private, help="independent private observer on TCP 28741")
        parser.add_argument("--source-alias", type=private, action="append", default=[])
        parser.add_argument("--remote-listener", type=private, required=True)
        parser.add_argument("--source", required=True)
        parser.add_argument("--target", required=True)
    args = parser.parse_args(sys.argv[2:] if observer else sys.argv[1:])
    new_log(args.output)
    sys.exit(observe(args) if observer else main(args))
