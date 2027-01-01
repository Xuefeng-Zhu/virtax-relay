"""Worker v17. Only v1 shipping messages reach the local simulated carrier."""

import json
import time
from urllib.error import HTTPError
from urllib.request import urlopen


def post(address, message):
    with urlopen(address, data=json.dumps(message, sort_keys=True).encode(), timeout=4) as response:
        return json.load(response)


while True:
    job = post("http://api:8000/take", {})
    if job is None:
        time.sleep(0.1)
        continue
    if job["format"] != 1:
        order = job["shipment_id"]
        state = "incompatible"
    else:
        order = job["order_id"]
        state = "failed"
        for attempt in range(2):
            try:
                receipt = post("http://observer:8081/dispatch", {"id": order, "key": f"ship-{order}"})
                if receipt["id"] == order:
                    state = "shipped"
                    break
            except HTTPError as exc:
                if exc.code != 503:
                    raise
                time.sleep(0.1)
    post("http://api:8000/finish", {"id": order, "state": state, "message": job})
