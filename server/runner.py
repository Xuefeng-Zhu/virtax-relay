"""Keep an unresponsive SDK transport from monopolizing the reconciler."""

import multiprocessing
import threading
import time

from .native import NativeProvider, configuration
from .provider import Pending, ReviewRequired


def _execute(pipe, endpoint, kind, oid, args, recover):
    # A clean process owns each gRPC client. Only allowlisted results and
    # diagnostic categories cross back to the controller.
    def record(data):
        pipe.send(("allocation", data))
        if pipe.recv() != "committed":
            raise ReviewRequired("Allocation not recorded")

    def notify(kind, data):
        try:
            pipe.send((kind, data))
        except (BrokenPipeError, ConnectionError, EOFError):
            # Parent rejected the allocation or stopped waiting.
            pass

    provider = None
    try:
        try:
            provider = NativeProvider()
        except ValueError:
            raise ReviewRequired("Native endpoint configuration no longer valid") from None
        if provider.endpoint != endpoint:
            raise ReviewRequired("Native endpoint no longer matches the ledger")
        result = provider.apply(kind, oid, args, recover=recover, record=record)
        notify("result", result)
    except ReviewRequired as error:
        notify("review", str(error))
    except Pending as error:
        notify("pending", str(error))
    except Exception as error:
        notify("pending", f"{type(error).__name__} · checking outcome")
    finally:
        pipe.close()
        if provider:
            provider.close()


class NativeRunner:
    """Bound the local wait only. A timeout says nothing about remote success."""

    def __init__(self):
        self.endpoint = configuration()
        self._stop = threading.Event()

    def interrupt(self):
        self._stop.set()

    def apply(self, kind, op_id, args, *, recover, record=None):
        timeout = 155 if kind in ("start", "fork", "restore") and not recover else 35
        return self._run(_execute, (self.endpoint, kind, op_id, args, recover), record, timeout)

    def _run(self, target, args, record, timeout):
        if self._stop.is_set():
            raise Pending("Controller stopping")
        context = multiprocessing.get_context("spawn")
        reader, writer = context.Pipe()
        process = context.Process(target=target, args=(writer, *args), daemon=True)
        deadline = time.monotonic() + timeout
        with reader, writer:
            process.start()
            writer.close()
            try:
                while not self._stop.is_set() and time.monotonic() < deadline:
                    if not reader.poll(0.2):
                        continue
                    kind, data = reader.recv()
                    if kind == "allocation" and record:
                        record(data)
                        reader.send("committed")
                    elif kind == "result":
                        return data
                    elif kind == "review":
                        raise ReviewRequired(data)
                    elif kind == "pending":
                        raise Pending(data)
                    else:
                        raise ReviewRequired("Unexpected SDK response")
                raise Pending("SDK wait interrupted. Checking outcome.")
            except (EOFError, ConnectionError):
                raise Pending("SDK worker exited. Checking outcome.") from None
            finally:
                reader.close()
                process.join(0.6)
                if process.is_alive():
                    process.kill()
                    process.join()
                process.close()
