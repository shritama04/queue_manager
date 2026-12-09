"""Local HTTP web server and JSON API for the Service Centre Queue Manager."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any, Dict, Optional
from urllib.parse import unquote, urlparse

from .manager import QueueManager
from .models import (
    CounterBusyError,
    CounterNotFoundError,
    DuplicateTokenError,
    InvalidTokenStateError,
    NoCounterAvailableError,
    Priority,
    QueueManagerError,
    Token,
    UnknownServiceError,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _serialize_token(token: Token) -> Dict[str, Any]:
    return {
        "token_id": token.token_id,
        "service_code": token.service_code,
        "priority": token.priority.name,
        "priority_value": int(token.priority),
        "visitor_name": token.visitor_name,
        "arrival_time": token.arrival_time.isoformat(),
        "called_time": token.called_time.isoformat() if token.called_time else None,
        "completed_time": token.completed_time.isoformat() if token.completed_time else None,
        "status": token.status.value,
        "assigned_counter_id": token.assigned_counter_id,
        "wait_seconds": token.wait_seconds,
        "service_seconds": token.service_seconds,
    }


def build_default_manager() -> QueueManager:
    """Create a QueueManager preconfigured with standard public services and counters."""
    manager = QueueManager()
    manager.register_service("PASS", "Passport & ID", prefix="PAS")
    manager.register_service("LIC", "Driver Licensing", prefix="LIC")
    manager.register_service("TAX", "Tax & Permits", prefix="TAX")
    manager.register_service("BEN", "Benefits Desk", prefix="BEN")  # No counter initially

    manager.add_counter("C1", "Counter 1", ["PASS"])
    manager.add_counter("C2", "Counter 2", ["LIC", "TAX"])
    manager.add_counter("C3", "Express Counter", ["PASS", "LIC", "TAX"])
    return manager


def seed_sample_scenario(manager: QueueManager) -> None:
    """Populate realistic walk-in traffic to showcase queues, priorities, and metrics."""
    now = datetime.now(timezone.utc)
    t1 = manager.issue_token(
        "PASS", Priority.STANDARD, "Alice Meyer", arrival_time=now - timedelta(minutes=8)
    )
    manager.issue_token(
        "PASS", Priority.STANDARD, "Bob Silva", arrival_time=now - timedelta(minutes=5)
    )
    manager.issue_token(
        "PASS", Priority.PRIORITY, "Dr. Asha Rao", arrival_time=now - timedelta(minutes=2)
    )
    manager.issue_token(
        "LIC", Priority.STANDARD, "Liam Chen", arrival_time=now - timedelta(minutes=6)
    )
    manager.issue_token(
        "LIC", Priority.SENIOR_OR_DISABLED, "Elena Novak", arrival_time=now - timedelta(minutes=3)
    )
    manager.issue_token(
        "TAX", Priority.STANDARD, "Omar Farooq", arrival_time=now - timedelta(minutes=4)
    )
    # Serve and complete one token so average wait & service time metrics are immediately visible
    called = manager.call_next("C1", now=now - timedelta(minutes=4))
    if called:
        manager.complete_service(counter_id="C1", now=now - timedelta(minutes=1))
    # Leave C1 actively serving the next token
    manager.call_next("C1", now=now - timedelta(seconds=45))


class QueueWebState:
    """Thread-safe container holding the active QueueManager instance."""

    def __init__(self, manager: Optional[QueueManager] = None) -> None:
        self.lock = threading.Lock()
        self.manager = manager or build_default_manager()

    def serialize(self) -> Dict[str, Any]:
        with self.lock:
            now = datetime.now(timezone.utc)
            reports = self.manager.report_by_service(now=now)
            services_data = []
            for svc in self.manager.list_services():
                rep = reports[svc.code]
                waiting = self.manager.get_queue(svc.code, now=now)
                services_data.append(
                    {
                        "code": svc.code,
                        "name": svc.name,
                        "prefix": svc.prefix,
                        "aging_seconds": svc.aging_seconds,
                        "queue": [_serialize_token(t) for t in waiting],
                        "report": {
                            "queue_length": rep.queue_length,
                            "waiting_by_priority": {
                                p.name: cnt for p, cnt in rep.waiting_by_priority.items()
                            },
                            "in_service_count": rep.in_service_count,
                            "completed_count": rep.completed_count,
                            "called_count": rep.called_count,
                            "active_counters": rep.active_counters,
                            "average_wait_seconds": rep.average_wait_seconds,
                            "average_service_seconds": rep.average_service_seconds,
                            "current_max_wait_seconds": rep.current_max_wait_seconds,
                        },
                    }
                )

            counters_data = []
            for counter in self.manager.list_counters():
                current_tok = (
                    _serialize_token(self.manager.get_token(counter.current_token_id))
                    if counter.current_token_id
                    else None
                )
                counters_data.append(
                    {
                        "counter_id": counter.counter_id,
                        "name": counter.name,
                        "supported_services": sorted(counter.supported_services),
                        "is_open": counter.is_open,
                        "current_token": current_tok,
                    }
                )

            all_tokens = sorted(
                self.manager._tokens.values(),
                key=lambda t: t.sequence_number,
                reverse=True,
            )[:25]

            return {
                "timestamp": now.isoformat(),
                "services": services_data,
                "counters": counters_data,
                "summary": self.manager.overall_summary(now=now),
                "recent_tokens": [_serialize_token(t) for t in all_tokens],
                "priorities": [
                    {"name": p.name, "value": int(p)} for p in Priority
                ],
            }


def _parse_priority(raw: Any) -> Priority:
    if isinstance(raw, int):
        return Priority(raw)
    if isinstance(raw, str):
        normalized = raw.strip().upper()
        if normalized.isdigit():
            return Priority(int(normalized))
        if normalized in Priority.__members__:
            return Priority[normalized]
    raise ValueError(f"Invalid priority '{raw}'.")


def make_handler(state: QueueWebState):
    """Create a request handler class bound to the shared QueueWebState."""

    class QueueRequestHandler(BaseHTTPRequestHandler):
        server_version = "ServiceCentreQueue/1.0"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep stdout tidy during tests; override if needed
            return

        def _send_json(self, status: HTTPStatus, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_static(self, rel_path: str) -> None:
            safe_path = (STATIC_DIR / rel_path).resolve()
            if not str(safe_path).startswith(str(STATIC_DIR.resolve())) or not safe_path.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
                return
            ext_map = {
                ".html": "text/html; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".svg": "image/svg+xml",
            }
            content_type = ext_map.get(safe_path.suffix.lower(), "application/octet-stream")
            data = safe_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError("Invalid JSON request body.") from exc
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object.")
            return parsed

        def _handle_error(self, exc: Exception) -> None:
            if isinstance(exc, (DuplicateTokenError, CounterBusyError, InvalidTokenStateError)):
                status = HTTPStatus.CONFLICT
            elif isinstance(exc, (CounterNotFoundError, KeyError)):
                status = HTTPStatus.NOT_FOUND
            elif isinstance(
                exc, (NoCounterAvailableError, UnknownServiceError, QueueManagerError, ValueError)
            ):
                status = HTTPStatus.BAD_REQUEST
            else:
                status = HTTPStatus.INTERNAL_SERVER_ERROR
            self._send_json(
                status,
                {"error": str(exc), "error_type": type(exc).__name__},
            )

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/" or path == "/index.html":
                self._send_static("index.html")
            elif path.startswith("/static/"):
                rel = unquote(path[len("/static/") :])
                self._send_static(rel)
            elif path == "/api/state":
                self._send_json(HTTPStatus.OK, state.serialize())
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/")
            try:
                body = self._read_json_body()

                if path == "/api/tokens":
                    service_code = str(body.get("service_code", ""))
                    priority = _parse_priority(body.get("priority", "STANDARD"))
                    visitor_name = body.get("visitor_name") or None
                    custom_token_id = body.get("custom_token_id") or None
                    with state.lock:
                        token = state.manager.issue_token(
                            service_code=service_code,
                            priority=priority,
                            visitor_name=visitor_name,
                            custom_token_id=custom_token_id,
                        )
                    self._send_json(
                        HTTPStatus.CREATED,
                        {
                            "message": f"Issued token {token.token_id} for {token.service_code}.",
                            "token": _serialize_token(token),
                            "state": state.serialize(),
                        },
                    )
                    return

                if path == "/api/services":
                    code = str(body.get("code", ""))
                    name = str(body.get("name", ""))
                    prefix = body.get("prefix") or None
                    aging = body.get("aging_seconds")
                    aging_val = float(aging) if aging not in (None, "") else None
                    with state.lock:
                        svc = state.manager.register_service(
                            code=code,
                            name=name,
                            prefix=prefix,
                            aging_seconds=aging_val,
                        )
                    self._send_json(
                        HTTPStatus.CREATED,
                        {
                            "message": f"Registered service {svc.code} ({svc.name}).",
                            "state": state.serialize(),
                        },
                    )
                    return

                if path == "/api/counters":
                    counter_id = str(body.get("counter_id", ""))
                    name = str(body.get("name", ""))
                    services = body.get("supported_services", [])
                    if not isinstance(services, list):
                        raise ValueError("supported_services must be a list.")
                    with state.lock:
                        counter = state.manager.add_counter(
                            counter_id=counter_id,
                            name=name,
                            supported_services=[str(s) for s in services],
                        )
                    self._send_json(
                        HTTPStatus.CREATED,
                        {
                            "message": f"Added counter {counter.counter_id} ({counter.name}).",
                            "state": state.serialize(),
                        },
                    )
                    return

                if path == "/api/demo/seed":
                    with state.lock:
                        state.manager = build_default_manager()
                        seed_sample_scenario(state.manager)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "message": "Loaded sample queue scenario.",
                            "state": state.serialize(),
                        },
                    )
                    return

                if path == "/api/reset":
                    with state.lock:
                        state.manager = build_default_manager()
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "message": "Reset queue manager to clean default configuration.",
                            "state": state.serialize(),
                        },
                    )
                    return

                parts = [unquote(p) for p in path.split("/") if p]
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "counters":
                    counter_id, action = parts[2], parts[3]
                    if action == "call":
                        with state.lock:
                            token = state.manager.call_next(counter_id)
                        msg = (
                            f"Counter {counter_id.upper()} calling {token.token_id}."
                            if token
                            else f"No waiting visitors for counter {counter_id.upper()}."
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "message": msg,
                                "token": _serialize_token(token) if token else None,
                                "state": state.serialize(),
                            },
                        )
                        return
                    if action == "complete":
                        with state.lock:
                            token = state.manager.complete_service(counter_id=counter_id)
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "message": f"Completed service for {token.token_id} at {counter_id.upper()}.",
                                "token": _serialize_token(token),
                                "state": state.serialize(),
                            },
                        )
                        return
                    if action == "toggle":
                        is_open = body.get("is_open")
                        with state.lock:
                            current_counter = state.manager._get_counter(counter_id)
                            target_state = (
                                bool(is_open)
                                if is_open is not None
                                else not current_counter.is_open
                            )
                            updated = state.manager.set_counter_open(counter_id, target_state)
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "message": f"Counter {updated.counter_id} is now {'OPEN' if updated.is_open else 'CLOSED'}.",
                                "state": state.serialize(),
                            },
                        )
                        return

                if len(parts) == 4 and parts[0] == "api" and parts[1] == "tokens" and parts[3] == "cancel":
                    token_id = parts[2]
                    with state.lock:
                        token = state.manager.cancel_token(token_id)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "message": f"Cancelled token {token.token_id}.",
                            "token": _serialize_token(token),
                            "state": state.serialize(),
                        },
                    )
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})
            except Exception as exc:  # noqa: BLE001
                self._handle_error(exc)

    return QueueRequestHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    seed_demo: bool = True,
) -> ThreadingHTTPServer:
    """Create and return a configured ThreadingHTTPServer."""
    manager = build_default_manager()
    if seed_demo:
        seed_sample_scenario(manager)
    state = QueueWebState(manager=manager)
    return ThreadingHTTPServer((host, port), make_handler(state))


def main() -> None:
    parser = argparse.ArgumentParser(description="Service Centre Queue Manager Web UI")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default 8765)")
    parser.add_argument(
        "--empty",
        action="store_true",
        help="Start with empty queues instead of pre-seeded sample visitors",
    )
    args = parser.parse_args()

    server = create_server(host=args.host, port=args.port, seed_demo=not args.empty)
    actual_host, actual_port = server.server_address
    print(f"Service Centre Queue Manager web app running at http://{actual_host}:{actual_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down web server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
