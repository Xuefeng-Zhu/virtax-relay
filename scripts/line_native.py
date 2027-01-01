"""Optional operator-side replay of one reviewed local workstream on a dedicated host.
The sample Fleet never calls this module. Retains the SDK's raw journal unchanged.
"""

import argparse
import json
import os
import time
from pathlib import Path

from scripts.intermission_native_sdk import GIB, _require_local_address, check_host, host_counters
from scripts.resident_native import Native, deadline, poll, require
from server import line_runtime
from server.line_driver import Driver, cold_text
from server.provider import Pending


class PointDriver(Driver):
    mode = "virtax"

    def __init__(self, journal):
        super().__init__()
        self.journal = journal
        self.native = None
        self.ids = {}
        self.point_id = None

    def _timed(self, name, function):
        start = time.monotonic()
        result = function()
        self.journal(
            dict(kind="observed", step=name, elapsed_ms=round((time.monotonic() - start) * 1000, 3))
        )
        return result

    def _prepare(self, text):
        check_host()
        vm = self.native = Native(text, self.trial, self.journal)
        with deadline(12):
            c = vm.client
            require(
                not (
                    c.machine.list()
                    or c.disk.list(frozen=False)
                    or c.disk.list(frozen=True)
                    or c.point.list()
                ),
                "dedicated empty installation required",
            )
            (worker,) = [w for w in c.cluster.nodes().members if w.kind == "worker"]
            _require_local_address(worker.at)
            require(
                worker.health == "alive"
                and worker.membership == "serving"
                and worker.placement == "included"
                and not worker.held,
                "worker unavailable",
            )
            pool = c.cluster.pool()
            space = sum(v.size - v.used for v in pool.volumes) - pool.reserve
            available = host_counters()["MemAvailable"]
            require(
                worker.cpus >= 4
                and min(available, worker.memory_total - worker.memory_in_use) >= 5 * GIB
                and min(space, worker.disk - worker.disk_used) >= 6 * GIB,
                "insufficient host headroom",
            )
            self.journal(
                dict(
                    kind="capacity",
                    host_memory_available=available,
                    pool_available=space,
                    scope="one local pool; provider readiness only",
                )
            )
        a = self.ids["A"] = self._timed("launch", vm.launch)
        start = vm.read()
        require(start["seq"] == 0 and not start["nonce"] and not start["opening"], "not prepared")
        self.point_id = self._timed("capture", vm.capture)
        self._timed("hibernate", vm.hibernate)
        self.ids["B"] = self._timed("fork", vm.restore)
        require(vm.read() == start, "fork boundary mismatch")
        vm.select(a)
        self._timed("wake", vm.wake)
        require(vm.read() == start, "resume boundary mismatch")
        require(host_counters()["MemAvailable"] >= 3 * GIB, "insufficient cold control headroom")
        # Native.restart uses its source for the next FromOci command. Neither
        # running guest reads this new command. It cannot reseed a missing disk.
        vm.source = cold_text(start["sha256"])
        self.ids["cold"] = self._timed("disk_only_restart", vm.restart)
        disks = {vm.items[role]["disk_id"] for role in ("launch", "restore", "restart")}
        require(len(disks) == 3 and len(set(self.ids.values())) == 3, "non-distinct resources")

        def cold():
            fresh = vm.read()
            if fresh["marker"] == start["marker"]:
                raise Pending("waiting for independent boot")
            require(
                fresh["seq"] == 0 and not fresh["nonce"] and not fresh["opening"],
                "invalid cold boundary",
            )
            return fresh

        return start, poll(cold, 20)

    def _exchange(self, messages):
        vm = self.native
        for name, msg in messages.items():
            vm.select(self.ids[name])
            vm.deliver(msg)
        result = {}
        for name, msg in messages.items():
            vm.select(self.ids[name])

            def fresh(expected=msg["nonce"]):
                status = vm.read()
                if status.get("nonce") != expected:
                    raise Pending("waiting for new observation")
                return status

            result[name] = poll(fresh, 20)
        return result

    def close(self):
        if self.native is not None:
            self.native.close()


def run(archive, target, confirm):
    """A separate, read-only artifact comparison. Never imports a grant from the ZIP."""
    import hashlib

    from scripts.verify_workstream import decode_record, verify_record

    # A release operator pins one specific, reviewed archive, never uploads code.
    expected = (
        (Path(__file__).resolve().parents[1] / "examples/workstream/draft.sha256").read_text().strip()
    )
    if not archive.is_file() or archive.is_symlink() or archive.stat().st_size > 262144:
        raise ValueError("expected a small regular public trial archive")
    with archive.open("rb") as f:
        raw = f.read(262145)
    actual = hashlib.sha256(raw).hexdigest()
    require(actual == expected, "only the release sample can enter the benchmark")
    files, row = decode_record(raw)
    verify_record(files, row)
    v = row["version"]
    if not confirm:
        print("Offline input verified. No host contacted. Separate host approval required.")
        print("Spec", v["digest"], "selected", v["selection"]["sha256"])
        return
    require(confirm == v["digest"], "confirmation must equal the reviewed spec digest")
    # Only the already-pinned library is eligible. An archive does not grant host access.
    require(line_runtime.environment()["ready"], "local verifier dependencies unavailable")
    check_host()
    target.mkdir(mode=0o700, parents=False, exist_ok=False)
    with (target / "events.jsonl").open("x") as handle:

        def journal(event):
            handle.write(json.dumps(event, sort_keys=True, allow_nan=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

        reservations = []

        def reserve(name, n):
            i = len(reservations)
            allowed = [["A", 1], ["B", 1], ["B", 2]]
            require(i < 3 and [name, n] == allowed[i], "invalid evaluation reservation")
            journal(dict(kind="reserved", branch=name, number=n))
            reservations.append([name, n])

        driver = PointDriver(journal)
        journal(
            dict(
                kind="accepted",
                scope="operator benchmark only",
                digest=v["digest"],
                archive=actual,
                trial=driver.trial,
            )
        )
        report = line_runtime.execute(v, reserve, driver)
        line_runtime.validate_report(v, report)
        require(
            reservations == v["reservations"] and report["branches"] == v["report"]["branches"],
            "unexpected branch differences",
        )
        require(
            driver.point_id and len(driver.ids) == 3 and report["mode"] == "virtax",
            "missing native observations",
        )
        outcome = dict(
            scope="Single-node provider Point and live Python process. Local pool only. Node acceptance on controller.",
            trial=driver.trial,
            point=driver.point_id,
            machines=driver.ids,
            selected=v["selection"],
            report=report,
        )
        (target / "report.json").write_text(
            json.dumps(outcome, sort_keys=True, indent=2, allow_nan=False)
        )
        journal(dict(kind="verified", trial=driver.trial))
        print(
            "Verified branch readback against the pinned local result. Review events.jsonl for the independent cleanup event."
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path, default=Path("native-line"))
    parser.add_argument(
        "--approved-empty-host",
        metavar="SPEC_SHA256",
        help="requires separate authorization for the empty local test installation",
    )
    args = parser.parse_args()
    run(args.archive, args.output, args.approved_empty_host)
