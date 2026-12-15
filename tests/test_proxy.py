"""Every request goes through HTTPS_PROXY / HTTP_PROXY when one is set: a CONNECT tunnel, kept alive."""
import base64
import json
import os
import pathlib
import socket
import socketserver
import ssl
import sys
import threading
import unittest
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import rail  # noqa: E402


class Proxy(socketserver.ThreadingTCPServer):
    """A CONNECT proxy that also plays the far end, in plain text (the test drops TLS)."""
    daemon_threads = True

    def __init__(self):
        self.connects, self.requests, self.refuse = [], [], False
        super().__init__(("127.0.0.1", 0), Tunnel)


class Tunnel(socketserver.StreamRequestHandler):
    def head(self):
        lines = []
        while True:
            line = self.rfile.readline().decode().rstrip("\r\n")
            if not line:
                return lines
            lines.append(line)

    def handle(self):
        connect = self.head()
        self.server.connects.append(connect)
        if self.server.refuse:
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            return
        self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        while True:
            lines = self.head()
            if not lines:
                return
            length = next((int(x.split(":")[1]) for x in lines if x.lower().startswith("content-length")), 0)
            self.rfile.read(length)
            self.server.requests.append(lines[0])
            body = json.dumps({"result": len(self.server.requests)}).encode()
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))


class Plain:
    # Read by http.client.HTTPSConnection on Python 3.11 and older.
    verify_mode = ssl.CERT_NONE
    check_hostname = False

    def wrap_socket(self, sock, server_hostname=None):
        self.server_hostname = server_hostname
        return sock


class ThroughTheProxy(unittest.TestCase):
    def setUp(self):
        self.proxy = Proxy()
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()
        self.addCleanup(self.proxy.server_close)
        self.addCleanup(self.proxy.shutdown)
        self.tls = Plain()
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        real = socket.create_connection

        def local_only(address, *a, **kw):
            self.assertEqual(address[0], "127.0.0.1", "a direct connection past the proxy")
            return real(address, *a, **kw)
        for p in (mock.patch.dict(os.environ, env, clear=True), mock.patch.dict(rail._IDLE, clear=True),
                  mock.patch("ssl.create_default_context", lambda: self.tls),
                  mock.patch("socket.create_connection", local_only)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: [conn.close() for idle in rail._IDLE.values() for conn, _ in idle])
        self.url = "127.0.0.1:%d" % self.proxy.server_address[1]

    def call(self):
        return rail.http_json(rail.DERIVE_API + "/public/get_ticker", {"instrument_name": "X"})["result"]

    def test_https_proxy_tunnels_and_the_tunnel_is_reused(self):
        os.environ["HTTPS_PROXY"] = "http://user:pw@" + self.url
        self.assertEqual((self.call(), self.call()), (1, 2))
        [connect] = self.proxy.connects
        self.assertTrue(connect[0].startswith("CONNECT api.derive.xyz:443 "), connect)
        self.assertIn("Proxy-Authorization: Basic " + base64.b64encode(b"user:pw").decode(), connect)
        self.assertEqual(self.proxy.requests, ["POST /v3/public/get_ticker HTTP/1.1"] * 2)
        self.assertEqual(self.tls.server_hostname, "api.derive.xyz")

    def test_http_proxy_alone_is_used_and_a_refused_host_is_a_failed_read_never_direct(self):
        os.environ["HTTP_PROXY"] = self.url
        self.proxy.refuse = True
        with self.assertRaises(rail.Unreadable):
            self.call()
        self.assertEqual(len(self.proxy.connects), 1)
        self.assertEqual(self.proxy.requests, [])


if __name__ == "__main__":
    unittest.main()
