"""Capture de diagnostic : reçoit les envois Weather Underground de la console et les journalise.

Outil de phase 0 (vérification de l'interception), pas le futur station-collector.
Usage : sudo python3 tools/capture_wu.py [fichier_journal]
"""
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qsl, urlencode, urlsplit

LOG = sys.argv[1] if len(sys.argv) > 1 else "capture-wu.log"


def mask(path):
    parts = urlsplit(path)
    query = [(k, "***" if k.upper() in ("PASSWORD", "PASSKEY", "KEY") else v)
             for k, v in parse_qsl(parts.query, keep_blank_values=True)]
    return parts.path + ("?" + urlencode(query) if query else "")


class Handler(BaseHTTPRequestHandler):
    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode(errors="replace") if length else ""
        line = (f"{datetime.now(timezone.utc).isoformat()} {self.client_address[0]} "
                f"{self.command} host={self.headers.get('Host')} {mask(self.path)}"
                + (f" body={body}" if body else ""))
        print(line, flush=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        reply = b"success\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    do_GET = do_POST = _handle

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"Écoute sur le port 80, journal : {LOG}", flush=True)
    HTTPServer(("0.0.0.0", 80), Handler).serve_forever()
