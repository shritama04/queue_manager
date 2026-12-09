"""Unit tests for the Service Centre Queue Manager HTTP API and static UI."""

from http import HTTPStatus
import io
import json
from typing import Optional
import unittest

from queue_manager.web import QueueWebState, build_default_manager, make_handler


class _FakeSocket:
    """In-memory socket-like object for testing BaseHTTPRequestHandler without TCP."""

    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
        if "r" in mode:
            return self._rfile
        return self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        return

    @property
    def raw_response(self) -> bytes:
        return self._wfile.getvalue()


class TestWebAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.state = QueueWebState(manager=build_default_manager())
        self.handler_cls = make_handler(self.state)

    def _request(self, method: str, path: str, body: Optional[dict] = None):
        payload = json.dumps(body).encode("utf-8") if body is not None else b""
        headers = [
            f"{method} {path} HTTP/1.1",
            "Host: localhost",
            "Content-Type: application/json",
            f"Content-Length: {len(payload)}",
            "Connection: close",
            "",
            "",
        ]
        raw_req = "\r\n".join(headers).encode("utf-8") + payload
        sock = _FakeSocket(raw_req)
        self.handler_cls(sock, ("127.0.0.1", 0), None)
        raw_resp = sock.raw_response
        head_bytes, _, body_bytes = raw_resp.partition(b"\r\n\r\n")
        status_line = head_bytes.decode("utf-8").splitlines()[0]
        status_code = int(status_line.split(" ", 2)[1])
        return status_code, body_bytes.decode("utf-8")

    def test_index_and_static_assets_served(self) -> None:
        status, html = self._request("GET", "/")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn("Public Service Centre", html)

        status_css, css = self._request("GET", "/static/styles.css")
        self.assertEqual(status_css, HTTPStatus.OK)
        self.assertIn(".counter-card", css)

        status_js, js = self._request("GET", "/static/app.js")
        self.assertEqual(status_js, HTTPStatus.OK)
        self.assertIn("/api/state", js)

    def test_token_lifecycle_and_edge_cases_over_http(self) -> None:
        # 1. Service with no counter (BEN) returns 400
        st, raw = self._request(
            "POST", "/api/tokens", {"service_code": "BEN", "priority": "STANDARD"}
        )
        self.assertEqual(st, HTTPStatus.BAD_REQUEST)
        self.assertEqual(json.loads(raw)["error_type"], "NoCounterAvailableError")

        # 2. Issue standard then priority token -> priority jumps ahead
        st1, raw1 = self._request(
            "POST",
            "/api/tokens",
            {"service_code": "PASS", "priority": "STANDARD", "visitor_name": "Alice"},
        )
        self.assertEqual(st1, HTTPStatus.CREATED)
        t1_id = json.loads(raw1)["token"]["token_id"]

        st2, raw2 = self._request(
            "POST",
            "/api/tokens",
            {"service_code": "PASS", "priority": "PRIORITY", "visitor_name": "Dr. Rao"},
        )
        self.assertEqual(st2, HTTPStatus.CREATED)
        t2_id = json.loads(raw2)["token"]["token_id"]

        # 3. Duplicate custom token returns 409 Conflict
        st_dup, raw_dup = self._request(
            "POST",
            "/api/tokens",
            {"service_code": "PASS", "custom_token_id": t1_id},
        )
        self.assertEqual(st_dup, HTTPStatus.CONFLICT)
        self.assertEqual(json.loads(raw_dup)["error_type"], "DuplicateTokenError")

        # 4. Call next on C1 -> should call priority token t2_id first
        st_call, raw_call = self._request("POST", "/api/counters/C1/call", {})
        self.assertEqual(st_call, HTTPStatus.OK)
        self.assertEqual(json.loads(raw_call)["token"]["token_id"], t2_id)

        # 5. Complete service at C1
        st_done, raw_done = self._request("POST", "/api/counters/C1/complete", {})
        self.assertEqual(st_done, HTTPStatus.OK)
        self.assertEqual(json.loads(raw_done)["token"]["status"], "COMPLETED")

        # 6. Call C2 when LIC/TAX queues are empty -> returns token: null
        st_empty, raw_empty = self._request("POST", "/api/counters/C2/call", {})
        self.assertEqual(st_empty, HTTPStatus.OK)
        self.assertIsNone(json.loads(raw_empty)["token"])

    def test_seed_and_reset_endpoints(self) -> None:
        st, raw = self._request("POST", "/api/demo/seed", {})
        self.assertEqual(st, HTTPStatus.OK)
        data = json.loads(raw)["state"]
        self.assertGreater(data["summary"]["total_tokens_issued"], 0)

        st_reset, raw_reset = self._request("POST", "/api/reset", {})
        self.assertEqual(st_reset, HTTPStatus.OK)
        reset_data = json.loads(raw_reset)["state"]
        self.assertEqual(reset_data["summary"]["total_tokens_issued"], 0)


if __name__ == "__main__":
    unittest.main()
