"""Small loopback-only orders API for release and recovery exercises."""

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

VERSION = (Path(__file__).parent / "VERSION").read_text().strip()


class Orders(BaseHTTPRequestHandler):
    def do_GET(self):
        payload = json.dumps({"version": VERSION, "service": "orders"}).encode()
        if self.path == "/ready" and VERSION == "1.5.1":
            self.send_response(503)
        elif self.path in ("/ready", "/version", "/"):
            self.send_response(200)
        else:
            self.send_response(404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", int(sys.argv[1])), Orders) as http:
        print("orders", VERSION, "ready on", http.server_address, flush=True)
        http.serve_forever()
