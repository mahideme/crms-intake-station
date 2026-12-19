"""T1-9: the certificate from make_cert.py works, and the client insists on HTTPS off the host PC."""

import http.server
import ssl
import sys
import threading
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from make_cert import make_cert  # noqa: E402

from crms_service_client import CRMSServiceClient  # noqa: E402


class _Ok(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = b'{"status": "ok"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def https_server(tmp_path):
    crt, key = make_cert(["localhost", "127.0.0.1"], tmp_path)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    server = http.server.HTTPServer(("127.0.0.1", 0), _Ok)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"https://127.0.0.1:{server.server_address[1]}", str(crt)
    server.shutdown()


def test_client_trusts_the_made_certificate_only_when_given_it(https_server):
    url, crt = https_server
    client = CRMSServiceClient(url, verify=crt)
    assert client._client.get("/health").json() == {"status": "ok"}
    with pytest.raises(httpx.ConnectError):
        CRMSServiceClient(url)._client.get("/health")


def test_client_refuses_plain_http_to_another_pc():
    with pytest.raises(ValueError):
        CRMSServiceClient("http://192.168.1.20:8000")
    CRMSServiceClient("http://127.0.0.1:8000")
    CRMSServiceClient("http://localhost:8000")
