from __future__ import annotations
import argparse, asyncio, importlib, json, os, signal, struct, sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional


def _bootstrap_package() -> str:
    if __package__:
        return __package__
    here = Path(__file__).resolve().parent
    cur, parts, bad = here, [], {str(here)}
    while (cur / "__init__.py").exists():
        parts.append(cur.name)
        bad.add(str(cur))
        cur = cur.parent
    cleaned = []
    for x in sys.path:
        try:
            if str(Path(x).resolve()) in bad:
                continue
        except OSError:
            pass
        cleaned.append(x)
    sys.path[:] = cleaned
    if str(cur) not in sys.path:
        sys.path.insert(0, str(cur))
    return ".".join(reversed(parts))


_PKG_NAME = _bootstrap_package()

import hexss

hexss.check_packages("fastapi", "uvicorn", "websockets", auto_install=True)

from fastapi import FastAPI, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
import uvicorn

FrameHub = importlib.import_module(f"{_PKG_NAME}.store").FrameHub
_ui_mod = importlib.import_module(f"{_PKG_NAME}.ui")
render_index_html, render_viewer_html = _ui_mod.render_index_html, _ui_mod.render_viewer_html


def build_app(fps: float = 60.0) -> FastAPI:
    hub = FrameHub()
    min_interval = 0.0 if fps <= 0 else (1.0 / float(fps))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        hub.bind_loop(asyncio.get_running_loop())
        yield

    app = FastAPI(title="FramePublisher v2", lifespan=lifespan)
    app.state.hub = hub

    @app.get("/api/health")
    async def api_health():
        return JSONResponse({"ok": True, "version": 2, "pid": os.getpid()})

    @app.post("/api/shutdown")
    async def api_shutdown():
        asyncio.get_running_loop().call_later(0.1, lambda: os.kill(os.getpid(), signal.SIGTERM))
        return JSONResponse({"ok": True})

    @app.get("/api/names")
    async def api_names(alive: Optional[float] = Query(None)):
        return JSONResponse(hub.names(alive=alive))

    @app.get("/api/streams")
    async def api_streams(alive: Optional[float] = Query(None)):
        return JSONResponse(hub.summaries(alive=alive))

    @app.delete("/api/streams/{name}")
    async def api_delete_stream(name: str):
        return JSONResponse({"ok": True, "removed": hub.remove(name)})

    @app.delete("/api/streams")
    async def api_clear_stale(stale: float = Query(10.0)):
        return JSONResponse({"ok": True, "removed": hub.clear_stale(max_age=stale)})

    @app.get("/api/meta")
    async def api_meta(name: str = Query(...)):
        pkt = hub.latest(name)
        if not pkt:
            return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
        return JSONResponse(pkt.meta_dict())

    @app.get("/api/snapshot/{name}")
    async def api_snapshot(name: str):
        pkt = hub.latest(name)
        if not pkt:
            return Response(status_code=404)
        return Response(content=pkt.data, media_type=pkt.mime, headers={"Cache-Control": "no-store"})

    @app.get("/api/mjpeg/{name}")
    async def api_mjpeg(name: str):
        async def gen():
            last_seq = -1
            while True:
                pkt = await hub.wait_next_frame(name, last_seq, timeout=5.0)
                if pkt is None:
                    continue
                last_seq = pkt.seq
                hdr = (
                    f"--frame\r\nContent-Type: {pkt.mime}\r\n"
                    f"Content-Length: {len(pkt.data)}\r\n\r\n"
                ).encode("ascii")
                yield hdr + pkt.data + b"\r\n"
                if min_interval > 0:
                    await asyncio.sleep(min_interval * 0.25)

        return StreamingResponse(
            gen(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/sockets/names")
    async def api_sockets_names(
        alive: Optional[float] = Query(None),
        poll: float = Query(1.0),
    ):
        async def event_stream():
            last_ver = -1
            last_names_key = None
            while True:
                summaries = hub.summaries(alive=alive)
                names = [s["name"] for s in summaries]
                names_key = "|".join(names)
                yield f"event: streams\ndata: {json.dumps(summaries, ensure_ascii=False)}\n\n"
                if names_key != last_names_key:
                    last_names_key = names_key
                    yield f"event: names\ndata: {json.dumps(names, ensure_ascii=False)}\n\n"
                last_ver = await hub.wait_names_change(last_ver, timeout=max(0.2, float(poll)))

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
        )

    @app.post("/push")
    async def push(req: Request, name: str = Query(...)):
        body = await req.body()
        if not body:
            return JSONResponse({"ok": False, "error": "empty"}, status_code=400)
        ct = req.headers.get("content-type", "").split(";")[0].strip().lower()
        mime = ct if ct in ("image/jpeg", "image/webp", "image/png") else ""
        pkt = hub.put_encoded(name, body, mime=mime)
        return JSONResponse({"ok": True, "w": pkt.w, "h": pkt.h, "seq": pkt.seq})

    @app.websocket("/ws/push")
    async def ws_push_mux(ws: WebSocket):
        """Multiplexed binary push: [uint16_le name_len][utf8 name][encoded_image_bytes]."""
        await ws.accept()
        try:
            while True:
                msg = await ws.receive()
                raw = msg.get("bytes")
                if raw:
                    if len(raw) <= 2:
                        continue
                    nlen = struct.unpack_from("<H", raw, 0)[0]
                    if 0 < nlen and 2 + nlen < len(raw):
                        ch_name = raw[2 : 2 + nlen].decode("utf-8", errors="replace")
                        hub.put_encoded(ch_name, raw[2 + nlen :])
                elif msg.get("text"):
                    cmd = json.loads(msg["text"])
                    if cmd.get("op") == "remove" and cmd.get("name"):
                        hub.remove(str(cmd["name"]))
                elif msg.get("type") == "websocket.disconnect":
                    break
        except (WebSocketDisconnect, RuntimeError):
            pass

    @app.websocket("/ws/push/{name}")
    async def ws_push_named(ws: WebSocket, name: str):
        await ws.accept()
        try:
            while True:
                data = await ws.receive_bytes()
                if data:
                    hub.put_encoded(name, data)
        except (WebSocketDisconnect, RuntimeError):
            pass

    def _extract_ip(headers, client) -> str:
        xff = headers.get("x-forwarded-for", "").split(",")[0].strip()
        return xff or (client.host if client and client.host else "127.0.0.1")

    @app.get("/api/events")
    async def api_events(
        after: int = Query(-1), timeout: float = Query(0.0),
        names: str = Query(""), move: int = Query(0),
    ):
        if after < 0:
            return JSONResponse({"ok": True, "seq": hub.latest_event_seq, "events": []})
        allow = {s.strip() for s in names.split(",") if s.strip()} if names else None
        inc_move = bool(move)
        items, seq = await hub.wait_events_since(after, min(25.0, float(timeout))) if timeout > 0 else hub.events_since(after)
        out = [e for e in items if (inc_move or e.get("type") != "mousemove") and (not allow or e.get("name") in allow)]
        return JSONResponse({"ok": True, "seq": seq, "events": out})

    @app.websocket("/ws/events")
    async def ws_events(ws: WebSocket, names: str = Query(""), move: int = Query(0)):
        await ws.accept()
        allow = {s.strip() for s in names.split(",") if s.strip()} if names else None
        inc_move, q = bool(move), hub.subscribe_events()
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    await ws.send_text('{"op":"ping"}')
                    continue
                if (not inc_move and ev.get("type") == "mousemove") or (allow and ev.get("name") not in allow):
                    continue
                await ws.send_text(json.dumps(ev, ensure_ascii=False))
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass
        finally:
            hub.unsubscribe_events(q)

    @app.websocket("/ws/view/{name}")
    async def ws_view(ws: WebSocket, name: str):
        await ws.accept()
        client_ip = _extract_ip(ws.headers, ws.client)

        async def _tx() -> None:
            last_seq, cur = -1, hub.latest(name)
            if cur is not None:
                await ws.send_bytes(cur.wire_bytes)
                last_seq = cur.seq
            while True:
                pkt = await hub.wait_next_frame(name, last_seq, timeout=10.0)
                if pkt is not None:
                    await ws.send_bytes(pkt.wire_bytes)
                    last_seq = pkt.seq
                else:
                    await ws.send_bytes(b"PING")

        async def _rx() -> None:
            while True:
                msg = await ws.receive()
                if msg.get("text"):
                    try:
                        raw = json.loads(msg["text"])
                        if isinstance(raw, dict) and raw.get("type"):
                            hub.publish_event(raw, client_ip=client_ip, default_name=name)
                    except Exception:
                        pass
                elif msg.get("type") == "websocket.disconnect":
                    break

        t_tx, t_rx = asyncio.create_task(_tx()), asyncio.create_task(_rx())
        try:
            await asyncio.wait({t_tx, t_rx}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in (t_tx, t_rx):
                t.cancel()
            await asyncio.gather(t_tx, t_rx, return_exceptions=True)

    @app.get("/viewer")
    async def viewer(name: str = Query(...)):
        return HTMLResponse(render_viewer_html(name))

    @app.get("/")
    async def index(names: str = Query("", description="Comma-separated channel names")):
        init_list = [s.strip() for s in names.split(",") if s.strip()] if names else []
        return HTMLResponse(render_index_html(init_list))

    return app


def run(host: Optional[str] = None, port: Optional[int] = None, fps: Optional[float] = None) -> None:
    from hexss.config import load_config

    cfg = load_config("frame_publisher_server", {"ipv4": "0.0.0.0", "port": 2004, "fps": 60.0})
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("pos_port", nargs="?", type=int, default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--fps", type=float, default=None)
    ns, _ = parser.parse_known_args(sys.argv[1:])

    bind_host = host or ns.host or cfg.get("ipv4") or "0.0.0.0"
    bind_port = int(port or ns.port or ns.pos_port or cfg.get("port") or 2004)
    target_fps = float(fps if fps is not None else (ns.fps if ns.fps is not None else cfg.get("fps", 60.0)))

    app = build_app(fps=target_fps)
    uvicorn.run(app, host=bind_host, port=bind_port, ws_max_size=32 * 1024 * 1024, access_log=False)


if __name__ == "__main__":
    run()
