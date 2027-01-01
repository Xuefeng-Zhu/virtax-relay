"""The local provider simulates snapshots by copying JSON. It has no VM or network."""

from psycopg.types.json import Jsonb

from . import workload
from .db import uid


class Pending(Exception):
    """Observe the existing intent again later."""


class ReviewRequired(Exception):
    """Indeterminate. Do not repeat the write."""


class Emulator:
    def __init__(self, database):
        self.database = database

    def apply(self, kind, op_id, args, *, recover):
        with self.database.connect() as db, db.transaction():
            if kind == "worker_loss":
                from .recovery import replace

                return replace(db, op_id, args)
            prior = db.execute(
                "SELECT result FROM fake_calls WHERE operation_id=%s", (op_id,)
            ).fetchone()
            if prior:
                return prior["result"]
            if recover:
                raise ReviewRequired(
                    "No matching emulator record. Inspect the operation before proceeding."
                )

            def read(key):
                obj = db.execute("SELECT data FROM fake_objects WHERE id=%s", (args[key],)).fetchone()
                if not obj or obj["data"]["run_id"] != args["run_id"]:
                    raise ReviewRequired("Resource missing or outside this run")
                return obj["data"]

            def put(key, data):
                db.execute(
                    """INSERT INTO fake_objects VALUES (%s,%s)
                              ON CONFLICT (id) DO UPDATE SET data=excluded.data""",
                    (key, Jsonb(dict(data, run_id=args["run_id"]))),
                )

            if kind in ("start", "fork", "restore"):
                initial = workload.INITIAL_FEE if args.get("task") == "fee" else "baseline"
                state = workload.execute(initial) if kind == "start" else read("point_id")["state"]
                result = dict(machine_id=uid("sim_vm"), worker_id="local-01", state=state)
                put(result["machine_id"], result)
            elif kind == "checkpoint":
                result = {"point_id": uid("sim_pt"), "shared_ready": True, "simulated": True}
                vm = read("machine_id")
                if not vm["worker_id"]:
                    raise ReviewRequired("Machine is hibernated")
                put(result["point_id"], dict(vm, shared_ready=True, point_owner=op_id))
            elif kind in ("hibernate", "wake"):
                vm = read("machine_id")
                if kind == "hibernate":
                    if not vm["worker_id"]:
                        raise ReviewRequired("Machine is already hibernated")
                    vm["worker_id"] = None
                    result = dict(machine_id=vm["machine_id"], phase="hibernated", worker_id=None)
                else:
                    if vm["worker_id"]:
                        raise ReviewRequired("Machine is already running")
                    vm["worker_id"] = "local-01"
                    result = dict(
                        machine_id=vm["machine_id"],
                        phase="running",
                        worker_id=vm["worker_id"],
                        state=vm["state"],
                    )
                put(args["machine_id"], vm)
            elif kind in ("mutate", "move", "inspect"):
                vm = read("machine_id")
                if not vm["worker_id"]:
                    raise ReviewRequired("Machine is hibernated")
                if kind == "mutate":
                    vm["state"] = workload.execute(args["strategy"], vm["state"])
                if kind == "move":
                    vm["worker_id"] = args["worker_id"]
                if kind != "inspect":
                    put(args["machine_id"], vm)
                result = {"state": vm["state"], "worker_id": vm["worker_id"]}
                if kind == "move":
                    result.update(machine_id=vm["machine_id"], safe_to_drain=False)
            elif kind == "destroy":
                key = "machine_id" if "machine_id" in args else "point_id"
                read(key)
                db.execute("DELETE FROM fake_objects WHERE id=%s", (args[key],))
                result = {}
            else:
                raise ValueError(kind)
            db.execute("INSERT INTO fake_calls VALUES (%s,%s)", (op_id, Jsonb(result)))
            return result
