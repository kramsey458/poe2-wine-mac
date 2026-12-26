#!/usr/bin/env python3
"""Exercise actual macOS curl with a disposable HTTPS server on loopback only."""
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import assemble

DATA = bytes(range(256)) * 4096
SHA = sha256(DATA).hexdigest()
HALF = len(DATA) // 2


class Source(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        offset = int(self.headers.get("Range", "bytes=0-")[6:-1])
        test = self.server.test
        test.offsets.append(offset)
        action = test.plan.pop(0) if test.plan else "ok"
        if isinstance(action, int):
            self.send_error(action)
            return
        if action == "redirect":
            self.send_response(302)
            self.send_header("Location", "/redirected")
            self.end_headers()
            return
        if action == "stall":
            time.sleep(2.5)
            return
        if action == "ignore":
            offset = 0
        self.send_response(206 if offset else 200)
        if offset:
            self.send_header("Content-Range", f"bytes {offset}-{len(DATA) - 1}/{len(DATA)}")
        payload = DATA[offset:]
        if action == "big":
            payload += b"x"
        if action == "chunked":
            self.send_header("Transfer-Encoding", "chunked")
            payload = b"%x\r\n" % (len(payload) + 1) + payload + b"x\r\n0\r\n\r\n"
        else:
            self.send_header("Content-Length", str(len(payload) + int(action == "last")))
        self.end_headers()
        if action in ("drop", "bad-drop"):
            payload = payload[:HALF]
        if action in ("bad", "bad-drop"):
            payload = b"?" + payload[1:]
        try:
            for n in range(0, len(payload), 65536):
                if action == "slow":
                    time.sleep(.10)
                self.wfile.write(payload[n:n + 65536])
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            pass


class DownloadCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        files = tempfile.TemporaryDirectory()
        cls.addClassCleanup(files.cleanup)
        root = Path(files.name)
        cls.cert = root / "cert.pem"
        key = root / "key.pem"
        config = root / "tls.conf"
        config.write_text("[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=ext\n"
                          "[dn]\nCN=127.0.0.1\n[ext]\nsubjectAltName=IP:127.0.0.1\nbasicConstraints=CA:TRUE\n")
        subprocess.run(["/usr/bin/openssl", "req", "-newkey", "rsa:2048", "-nodes", "-x509", "-days", "1",
                        "-config", config, "-keyout", key, "-out", cls.cert], check=True, stderr=subprocess.PIPE)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Source)
        cls.addClassCleanup(cls.server.server_close)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cls.cert, key)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.url = "https://127.0.0.1:%s/data" % cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.offsets, self.plan, self.downloaded = [], [], 0
        self.server.test = self
        self.run_curl = subprocess.run
        for p in [patch.object(assemble.subprocess, "run", self.curl),
                  patch.object(assemble, "DOWNLOAD_SECONDS", 12), patch.object(assemble, "STALL_SECONDS", 3)]:
            p.start()
            self.addCleanup(p.stop)

    def curl(self, cmd, **kwargs):
        self.assertEqual(cmd[:4], ["/usr/bin/curl", "-q", "--proto", "=https"])
        self.assertEqual(cmd[-1], self.url)
        cmd = list(cmd)
        prefix = ["--noproxy", "*", "--cacert", self.cert]
        i = cmd.index("-w") + 1
        cmd[i] += ":%{size_download}"
        result = self.run_curl(cmd[:2] + prefix + cmd[2:], stderr=subprocess.PIPE, **kwargs)
        result.stdout, size = result.stdout.split(b":")
        self.downloaded += int(size)
        return result

    def fetch(self):
        path = assemble.fetch(self.cache, "data", self.url, SHA)
        self.assertEqual(path.read_bytes(), DATA)
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_resume(self):
        self.plan = ["drop"]
        self.fetch()
        self.assertEqual(self.offsets, [0, HALF])
        self.assertEqual(self.downloaded, len(DATA))
        self.fetch()
        self.assertEqual(len(self.offsets), 2)

    def test_mismatch_then_drop(self):
        self.plan = ["bad-drop", "ok", "drop"]
        self.fetch()
        self.assertEqual(self.offsets, [0, HALF, 0, HALF])

    def test_ranges(self):
        for response in [416, "ignore"]:
            with self.subTest(response=response):
                self.plan, self.offsets = ["drop", response], []
                with patch.object(assemble, "MAX_BYTES", len(DATA) if response == "ignore" else 2 * len(DATA)):
                    self.fetch()
                self.assertEqual(self.offsets, [0, HALF, 0])
                (self.cache / SHA / "data").unlink()

    def test_reset_after_idle_errors(self):
        self.plan = ["drop", 408, 429, 503, "ignore"]
        with patch.object(assemble, "time", wraps=time) as clock:
            clock.sleep.return_value = None
            self.fetch()
        self.assertEqual(self.offsets, [0, HALF, HALF, HALF, HALF, 0])

    def test_redirect_then_stall(self):
        self.plan = ["redirect", "stall"]
        with patch.object(assemble, "STALL_SECONDS", 1):
            self.fetch()
        self.assertEqual(self.offsets, [0, 0, 0])

    def test_last_byte(self):
        self.plan = ["last", 416]
        self.fetch()
        self.assertEqual(self.offsets, [0, len(DATA)])

    def test_refusal_and_cleanup(self):
        for action in ["bad", 404, "big", "chunked"]:
            self.plan, self.offsets = [action], []
            with patch.object(assemble, "MAX_BYTES", len(DATA)), self.assertRaises((SystemExit, subprocess.CalledProcessError)):
                self.fetch()
            self.assertEqual(self.offsets, [0])
            self.assertFalse(list((self.cache / SHA).iterdir()))
        with self.assertRaises(SystemExit):
            assemble.fetch(self.cache, "data", self.url, SHA, offline=True)
        self.assertEqual(self.offsets, [0])

    def test_slow_and_deadline(self):
        self.plan = ["slow"]
        with patch.object(assemble, "DOWNLOAD_SECONDS", .35), self.assertRaisesRegex(SystemExit, "timed out"):
            self.fetch()
        self.assertFalse(list((self.cache / SHA).iterdir()))
        self.plan = ["slow"]
        self.fetch()
        self.assertEqual(self.offsets, [0, 0])


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main()
