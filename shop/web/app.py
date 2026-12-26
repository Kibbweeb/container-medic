"""A tiny shop website. It reads its settings once, at startup, like most real apps."""
import json
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg

with open("/app/settings.json") as file:
    settings = json.load(file)


def load_products():
    with psycopg.connect(
        host=settings["db_host"],
        port=settings["db_port"],
        dbname=settings["db_name"],
        user=settings["db_user"],
        password=settings["db_password"],
        connect_timeout=2,
    ) as db:
        return db.execute("SELECT name, price FROM products ORDER BY name").fetchall()


class Shop(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            items = "".join(f"<li>{escape(name)}: ${price}</li>" for name, price in load_products())
            self.reply(200, f"<h1>Shop is open</h1><ul>{items}</ul>")
        except psycopg.Error as error:
            print(f"ERROR cannot load products: {error}", flush=True)
            self.reply(503, "<h1>Shop is down</h1>")

    def reply(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        try:
            self.wfile.write(body.encode())
        except BrokenPipeError:
            pass  # the visitor or health check stopped waiting

    def log_message(self, *args):
        pass  # the health check calls every 5 seconds and would bury real errors


print("Shop website starting", flush=True)
ThreadingHTTPServer(("", 8000), Shop).serve_forever()
