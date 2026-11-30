from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

from flask import Flask, Response, jsonify, send_file, stream_with_context

from .controller import IOController
from .devices import DigitalOutput

_DASHBOARD_PATH = Path(__file__).resolve().parent / "dashboard.html"
_ALLOWED_ACTIONS = frozenset({"on", "off", "toggle", "high", "low", "cancel"})


def create_app(
        controller: IOController,
        *,
        title: str = "Raspberry Pi IO Controller",
        pending_refresh_interval: float = 0.1,
        heartbeat_interval: float = 15.0,
) -> Flask:
    """Create a Flask + SSE dashboard backed strictly by IOController."""
    app = Flask(__name__)
    app.config["IO_TITLE"] = title

    @app.get("/")
    def index() -> Response:
        return send_file(_DASHBOARD_PATH)

    @app.get("/api/snapshot")
    def api_snapshot() -> Response:
        snap = controller.snapshot()
        snap["title"] = app.config["IO_TITLE"]
        return jsonify(snap)

    @app.post("/api/output/<path:name>/<action>")
    def api_output_action(name: str, action: str) -> Any:
        if action not in _ALLOWED_ACTIONS:
            return jsonify({"ok": False, "error": f"Unknown action {action!r}"}), 400

        try:
            device = controller.get(name)
        except KeyError:
            return jsonify({"ok": False, "error": f"Unknown device {name!r}"}), 404

        if not isinstance(device, DigitalOutput):
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"Device {name!r} is an input and cannot be controlled",
                    }
                ),
                400,
            )

        if action == "on":
            device.on()
        elif action == "off":
            device.off()
        elif action == "toggle":
            device.toggle()
        elif action == "high":
            device.high()
        elif action == "low":
            device.low()
        elif action == "cancel":
            controller.cancel(name)

        snap = controller.snapshot()
        snap["title"] = app.config["IO_TITLE"]
        return jsonify({"ok": True, "snapshot": snap})

    @app.get("/api/events")
    def api_events() -> Response:
        def generate() -> Iterator[str]:
            last_version = -1
            try:
                while True:
                    snap = controller.snapshot()
                    snap["title"] = app.config["IO_TITLE"]
                    last_version = snap["version"]
                    payload = json.dumps(snap, separators=(",", ":"))
                    yield f"event: snapshot\ndata: {payload}\n\n"

                    # Tick smoothly while any output is WAITING; otherwise block on Condition.
                    wait_timeout = (
                        pending_refresh_interval
                        if snap.get("has_pending")
                        else heartbeat_interval
                    )
                    new_version = controller.wait_for_change(
                        last_version, timeout=wait_timeout
                    )
                    if new_version == last_version and not snap.get("has_pending"):
                        yield ": keep-alive\n\n"
            except GeneratorExit:
                logger.debug("SSE client disconnected")

        return Response(
            stream_with_context(generate()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    return app


def run(
        controller: IOController,
        *,
        host: str = "0.0.0.0",
        port: int = 5000,
        title: str = "Raspberry Pi IO Controller",
        debug: bool = False,
) -> None:
    """Run the event-driven Flask + SSE dashboard server."""
    app = create_app(controller, title=title)
    app.run(host=host, port=port, debug=debug, threaded=True, use_reloader=False)
