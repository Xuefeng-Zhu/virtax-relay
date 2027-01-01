"""Synthetic Northwind orders. Private worker routes are not exposed by Web."""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

import psycopg
import redis

cache = redis.Redis(host="redis", password=os.environ["QUEUE_PASSWORD"], decode_responses=True)
db = psycopg.connect(host="pg", dbname="orders", user="orders", password=os.environ["PGPASSWORD"])
version = int(os.environ["API_VERSION"])


def respond(action, request):
    if action == "/orders":
        order = request["id"]
        if type(order) is not int or not 1 <= order < 1000000:
            return 400, {"error": "invalid order"}
        row = db.execute(
            "INSERT INTO orders (id, format) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING id",
            (order, 2 if version == 42 and request["shipping"] == "express" else 1),
        ).fetchone()
        return 200, {"id": order, "created": row is not None}
    if action == "/take":
        value = cache.lpop("dispatch")
        return 200, json.loads(value) if value else None
    if action == "/finish":
        order, state = request["id"], request["state"]
        if state not in ("shipped", "incompatible", "failed"):
            return 400, {"error": "unknown outcome"}
        changed = db.execute(
            "UPDATE orders SET state=%s WHERE id=%s AND state='queued' RETURNING id", (state, order)
        ).fetchone()
        if changed and state != "shipped":
            cache.rpush("dead", json.dumps(request["message"], sort_keys=True))
        if changed and state == "shipped":
            cache.hset("status", str(order), state)
        return 200, {"updated": bool(changed)}
    return 404, {}


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with db.transaction():
            code, result = respond(self.path, req)
        self.reply(code, result)

    def do_GET(self):
        if self.path != "/orders":
            return self.reply(404, {})
        with db.transaction():
            rows = db.execute("SELECT id, state FROM orders ORDER BY id").fetchall()
        self.reply(200, {"version": version, "orders": rows, "ticks": int(cache.get("ticks") or 0)})


if __name__ == "__main__":
    with db.transaction():
        db.execute("""CREATE TABLE IF NOT EXISTS orders (
            id integer PRIMARY KEY, format integer NOT NULL, state text NOT NULL DEFAULT 'ready'
        )""")
    HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
