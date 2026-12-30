"""A mail server and a webhook receiver on free loopback ports, for check-delivery.sh.

Usage: receiver.py DIRECTORY   (cert.pem and key.pem in it are used for HTTPS)
Every request is appended to received.jsonl. The file `mode` decides the answer:
ok, refuse, or once (refuse the first mail and the first webhook only).
"""
import base64
import email
import email.policy
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socketserver
import ssl
import sys
import threading
import time

ROOT = Path(sys.argv[1])
SECRET = "whsec_" + base64.b64encode(b"disposable-check-secret-key").decode()
lock = threading.Lock()
seen = set()


def accept(channel, record):
    with lock:
        mode = (ROOT / "mode").read_text().strip()
        ok = mode == "ok" or (mode == "once" and channel in seen)
        seen.add(channel)
        with (ROOT / "received.jsonl").open("a") as log:
            log.write(json.dumps({"channel": channel, "ok": ok, **record}, ensure_ascii=False) + "\n")
        return ok


class Mail(socketserver.StreamRequestHandler):
    def say(self, text):
        self.wfile.write(text.encode() + b"\r\n")

    def handle(self):
        self.say("220 check ready")
        sender, to = "", []
        while line := self.rfile.readline():
            text = line.decode().strip()
            word = text.upper()
            if word.startswith("EHLO"):
                self.wfile.write(b"250-check\r\n250 8BITMIME\r\n")
            elif word.startswith("MAIL FROM:"):
                sender = text[10:].split()[0].strip("<>")
                self.say("250 ok")
            elif word.startswith("RCPT TO:"):
                to.append(text[8:].split()[0].strip("<>"))
                self.say("250 ok")
            elif word == "DATA":
                self.say("354 go on")
                data = b""
                while (part := self.rfile.readline()) != b".\r\n":
                    data += part[1:] if part.startswith(b".") else part
                message = email.message_from_bytes(data, policy=email.policy.default)
                ok = accept("email", {
                    "id": message["message-id"], "from": sender, "to": to, "header_to": str(message["to"]),
                    "header_from": str(message["from"]), "subject": str(message["subject"]), "date": str(message["date"]),
                    "body": message.get_body().get_content().replace("\r\n", "\n").rstrip("\n"),
                })
                self.say("250 stored" if ok else "451 try again later")
            elif word == "QUIT":
                self.say("221 bye")
                return
            else:
                self.say("250 ok")


class Hook(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"]))
        name, at = self.headers["webhook-id"], self.headers["webhook-timestamp"]
        key = base64.b64decode(SECRET.removeprefix("whsec_"))
        tag = hmac.new(key, f"{name}.{at}.".encode() + body, hashlib.sha256).digest()
        signed = self.headers["webhook-signature"] == "v1," + base64.b64encode(tag).decode()
        ok = accept("webhook", {
            "id": name, "path": self.path, "signed": signed, "recent": abs(time.time() - int(at)) < 60,
            "type": self.headers["content-type"], "secure": isinstance(self.connection, ssl.SSLSocket), "event": json.loads(body),
        })
        # A redirect must not be followed, and a long answer must not matter.
        self.send_response(200 if ok else 307)
        if not ok:
            self.send_header("location", "/moved")
        self.send_header("content-length", "300000" if ok else "0")
        self.end_headers()
        if ok:
            try:
                self.wfile.write(b"x" * 300000)
            except OSError:
                pass

    def log_message(self, *_):
        pass


class Mails(socketserver.ThreadingTCPServer):
    daemon_threads = True


mails = Mails(("127.0.0.1", 0), Mail)
plain = ThreadingHTTPServer(("127.0.0.1", 0), Hook)
secure = ThreadingHTTPServer(("127.0.0.1", 0), Hook)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(ROOT / "cert.pem", ROOT / "key.pem")
secure.socket = context.wrap_socket(secure.socket, server_side=True, do_handshake_on_connect=False)
for server in (mails, plain, secure):
    threading.Thread(target=server.serve_forever, daemon=True).start()

ports = {"smtp": mails.server_address[1], "http": plain.server_address[1], "https": secure.server_address[1]}
address = {name: f"127.0.0.1:{port}" for name, port in ports.items()}
der = list(ssl.PEM_cert_to_DER_cert((ROOT / "cert.pem").read_text()))
policy = json.loads((ROOT / "database.json").read_text())
policy |= {
    "clock": True,
    "dns": ["localhost"],
    "network": list(address.values()),
    "tls": [{"name": "localhost", "address": address["https"], "ca_der": der}],
    "smtp": [{"name": "localhost", "address": address["smtp"], "security": "none", "senders": ["desk@example.com"]}],
    "environment": ["DESK_SMTP_ADDRESS", "DESK_WEBHOOK_URL", "DESK_WEBHOOK_SECRET"],
}
(ROOT / "policy.json").write_text(json.dumps(policy))
(ROOT / "env").write_text(
    f"export DESK_SMTP_ADDRESS={address['smtp']} DESK_WEBHOOK_SECRET={SECRET}\n"
    f"plain=http://{address['http']}/hook\nsecure='https://localhost:{ports['https']}/hook?team=1'\n"
)
print("ready", flush=True)
threading.Event().wait()
