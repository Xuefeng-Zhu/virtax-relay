"""Periodic queue producer. One instance per disposable lab environment."""

import json
import time

from api import cache, db

while True:
    with db.transaction():
        rows = db.execute(
            "UPDATE orders SET state='queued' WHERE state='ready' RETURNING id, format"
        ).fetchall()
        with cache.pipeline() as queue:
            queue.incr("ticks")
            for order, fmt in sorted(rows):
                # Keep the pre-dispatch value when the old worker rejects a new message.
                queue.hset("status", str(order), "pending")
                key = "order_id" if fmt == 1 else "shipment_id"
                queue.rpush("dispatch", json.dumps({"format": fmt, key: order}))
            queue.execute()
    time.sleep(0.25)
