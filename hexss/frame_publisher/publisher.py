from __future__ import annotations
import atexit, http.client, importlib, json, os, platform, struct, subprocess, sys, tempfile, threading, time, webbrowser
from collections import deque
from pathlib import Path
from typing import Deque, Dict, Iterable, Iterator, List, Optional, Set, Tuple, Union
from urllib import parse as urlparse, request as urlreq


def _resolve_pkg_root() -> Tuple[Path, str]:
    here = Path(__file__).resolve().parent
    cur, parts, bad = here, [], {str(here)}
    while (cur / "__init__.py").exists():
        parts.append(cur.name)
        bad.add(str(cur))
        cur = cur.parent
    if not __package__:
        sys.path[:] = [x for x in sys.path if str(Path(x).resolve()) not in bad]
        if str(cur) not in sys.path:
            sys.path.insert(0, str(cur))
    return cur, (__package__ or ".".join(reversed(parts)))


_IMPORT_ROOT, _PKG_NAME = _resolve_pkg_root()

import hexss

hexss.check_packages("numpy", "opencv-python", "Pillow", "websockets", auto_install=True)
import numpy as np

_enc_mod = importlib.import_module(f"{_PKG_NAME}.encoder")
SourceType, encode_frame = _enc_mod.SourceType, _enc_mod.encode_frame
_ev_mod = importlib.import_module(f"{_PKG_NAME}.events")
ViewerEvent, KeyInfo = _ev_mod.ViewerEvent, _ev_mod.KeyInfo

try:
    from websockets.sync.client import connect as _ws_connect
except Exception:
    _ws_connect = None


class FramePublisher:
    """Non-blocking frame publisher using a drop-oldest queue + persistent WebSocket / Keep-Alive HTTP."""

    def __init__(
        self,
        host: Optional[str] = None,
        port: Optional[int] = None,
        *,
        autostart: bool = True,
        wait_ready: float = 8.0,
        jpeg_quality: int = 80,
        fmt: str = "jpeg",
        open_browser: bool = False,
        async_send: bool = True,
        copy_frame: bool = True,
        show_console: bool = False,
    ) -> None:
        if host is None or port is None:
            from hexss.config import load_config
            cfg = load_config("frame_publisher_server", {"ipv4": "0.0.0.0", "port": 2004})
            host = host or cfg.get("ipv4") or "0.0.0.0"
            port = port or cfg.get("port") or 2004

        self.host, self.port = str(host), int(port)
        self.jpeg_quality = int(max(1, min(100, jpeg_quality)))
        self.fmt = fmt.lower().lstrip(".")
        self.async_send, self.copy_frame = bool(async_send), bool(copy_frame)
        self.connect_host = "127.0.0.1" if self.host in ("0.0.0.0", "::", "localhost", "127.0.0.1") else self.host
        self.base_url = f"http://{self.connect_host}:{self.port}"
        self.ws_url = f"ws://{self.connect_host}:{self.port}/ws/push"

        self._ws = None
        self._http: Optional[http.client.HTTPConnection] = None
        self._io_lock = threading.Lock()
        self._cond = threading.Condition()
        self._pending: Dict[str, Tuple[SourceType, int, str]] = {}
        self._order: list[str] = []
        self._busy_work = False
        self._closed = False
        self._ev_cond = threading.Condition()
        self._ev_q: Deque[ViewerEvent] = deque(maxlen=256)
        self._ev_started = False
        self._ev_move = False
        self._ev_ws = None

        self._server_proc: Optional[subprocess.Popen] = None
        self._log_path = Path(tempfile.gettempdir()) / f"frame_publisher_{self.port}.log"

        up = self._is_up()
        if autostart and not up:
            self._spawn_server(show_console=show_console)
            up = self._wait_until_up(timeout=wait_ready)
            if not up:
                self._report_startup_error()

        if open_browser and up:
            try:
                webbrowser.open(self.base_url)
            except Exception:
                pass

        if self.async_send:
            threading.Thread(target=self._worker_loop, name="FramePublisherWorker", daemon=True).start()
            atexit.register(self.close)

    def show(
        self,
        name: str,
        source: SourceType,
        *,
        quality: Optional[int] = None,
        fmt: Optional[str] = None,
        blocking: Optional[bool] = None,
        timeout: float = 1.5,
    ) -> bool:
        if source is None or not name or self._closed:
            return False
        q = self.jpeg_quality if quality is None else int(max(1, min(100, quality)))
        f = self.fmt if fmt is None else fmt.lower().lstrip(".")
        if (not self.async_send) if blocking is None else bool(blocking):
            try:
                data, _, _, mime = encode_frame(source, quality=q, fmt=f)
                return self._send_encoded(name, data, mime, timeout=timeout)
            except Exception:
                return False

        ref = source.copy() if (self.copy_frame and isinstance(source, np.ndarray)) else source
        with self._cond:
            if name not in self._pending:
                self._order.append(name)
            self._pending[name] = (ref, q, f)
            self._cond.notify()
        return True

    def publish(self, name: str, source: SourceType, *, timeout: float = 1.5) -> bool:
        return self.show(name, source, timeout=timeout)

    def remove(self, name: str) -> bool:
        with self._cond:
            self._pending.pop(name, None)
        with self._io_lock:
            if self._ws is not None:
                try:
                    self._ws.send(json.dumps({"op": "remove", "name": name}))
                    return True
                except Exception:
                    self._close_transports()
        try:
            req = urlreq.Request(f"{self.base_url}/api/streams/{urlparse.quote(name)}", method="DELETE")
            with urlreq.urlopen(req, timeout=1.0):
                return True
        except Exception:
            return False

    def flush(self, timeout: float = 2.0) -> None:
        if not self.async_send:
            return
        deadline = time.monotonic() + max(0.05, timeout)
        with self._cond:
            while (self._pending or self._busy_work) and not self._closed:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._cond.wait(timeout=min(0.05, rem))

    def close(self) -> None:
        self.flush(timeout=1.5)
        with self._cond:
            self._closed = True
            self._pending.clear()
            self._order.clear()
            self._cond.notify_all()
        with self._ev_cond:
            self._ev_cond.notify_all()
        if self._ev_ws is not None:
            try:
                self._ev_ws.close()
            except Exception:
                pass
            self._ev_ws = None
        with self._io_lock:
            self._close_transports()

    @staticmethod
    def _norm_names(name: Optional[Union[str, Iterable[str]]]) -> Optional[Set[str]]:
        if name is None:
            return None
        if isinstance(name, str):
            return {name} if name else None
        out = {str(x) for x in name if x}
        return out or None

    def _ensure_event_listener(self, include_move: bool = False) -> None:
        reconnect = False
        with self._ev_cond:
            if include_move and not self._ev_move:
                self._ev_move, reconnect = True, True
            if not self._ev_started and not self._closed:
                self._ev_started = True
                threading.Thread(target=self._event_rx_loop, name="FramePublisherEvents", daemon=True).start()
                return
        if reconnect and self._ev_ws is not None:
            try:
                self._ev_ws.close()
            except Exception:
                pass

    def _event_rx_loop(self) -> None:
        http_seq = -1
        while not self._closed:
            mv = 1 if self._ev_move else 0
            if _ws_connect is not None:
                try:
                    ws = _ws_connect(f"ws://{self.connect_host}:{self.port}/ws/events?move={mv}", open_timeout=2.0, close_timeout=0.3)
                    self._ev_ws = ws
                    try:
                        while not self._closed:
                            raw = ws.recv()
                            if not isinstance(raw, str):
                                continue
                            d = json.loads(raw)
                            if d.get("op") == "ping" or not d.get("type"):
                                continue
                            ev = ViewerEvent.from_dict(d)
                            http_seq = max(http_seq, ev.seq)
                            with self._ev_cond:
                                self._ev_q.append(ev)
                                self._ev_cond.notify_all()
                    finally:
                        self._ev_ws = None
                        try:
                            ws.close()
                        except Exception:
                            pass
                    continue
                except Exception:
                    if self._closed:
                        return
            try:
                with urlreq.urlopen(f"{self.base_url}/api/events?after={http_seq}&timeout=5&move={mv}", timeout=7.0) as r:
                    res = json.loads(r.read().decode("utf-8"))
                if res.get("ok"):
                    http_seq = int(res.get("seq", http_seq))
                    items = res.get("events") or []
                    if items:
                        with self._ev_cond:
                            for d in items:
                                self._ev_q.append(ViewerEvent.from_dict(d))
                            self._ev_cond.notify_all()
                    continue
            except Exception:
                pass
            time.sleep(0.4)

    def poll_events(
        self, name: Optional[Union[str, Iterable[str]]] = None, *, include_move: bool = False, max_events: int = 64
    ) -> List[ViewerEvent]:
        """Non-blocking drain of queued browser events (ideal inside camera/AI loops)."""
        self._ensure_event_listener(include_move=include_move)
        allow, out = self._norm_names(name), []
        with self._ev_cond:
            if not self._ev_q:
                return out
            kept: Deque[ViewerEvent] = deque(maxlen=self._ev_q.maxlen)
            while self._ev_q:
                ev = self._ev_q.popleft()
                if not include_move and ev.type == "mousemove":
                    continue
                if allow is not None and ev.name not in allow:
                    kept.append(ev)
                elif len(out) < max_events:
                    out.append(ev)
                else:
                    kept.append(ev)
            self._ev_q = kept
        return out

    def events(
        self, name: Optional[Union[str, Iterable[str]]] = None, *, include_move: bool = False, timeout: Optional[float] = None
    ) -> Iterator[ViewerEvent]:
        """Blocking generator yielding ViewerEvent objects as users interact in the browser."""
        self._ensure_event_listener(include_move=include_move)
        allow = self._norm_names(name)
        deadline = None if timeout is None else (time.monotonic() + max(0.0, float(timeout)))
        while not self._closed:
            item = self.poll_events(allow, include_move=include_move, max_events=1)
            if item:
                yield item[0]
                if deadline is not None:
                    deadline = time.monotonic() + max(0.0, float(timeout))  # type: ignore[arg-type]
                continue
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return
                wait_s = min(0.2, rem)
            else:
                wait_s = 0.2
            with self._ev_cond:
                has_match = any(
                    (include_move or e.type != "mousemove") and (allow is None or e.name in allow)
                    for e in self._ev_q
                )
                if not has_match and not self._closed:
                    self._ev_cond.wait(timeout=wait_s)

    def wait_key(self, timeout: Optional[float] = None, *, name: Optional[Union[str, Iterable[str]]] = None) -> Optional[KeyInfo]:
        """Wait for a browser keydown event (timeout=0 checks non-blocking like cv2.waitKey(1))."""
        self._ensure_event_listener(include_move=False)
        allow = self._norm_names(name)
        deadline = None if timeout is None else (time.monotonic() + max(0.0, float(timeout)))
        while not self._closed:
            with self._ev_cond:
                kept: Deque[ViewerEvent] = deque(maxlen=self._ev_q.maxlen)
                found: Optional[KeyInfo] = None
                while self._ev_q:
                    ev = self._ev_q.popleft()
                    if found is None and ev.type == "keydown" and ev.key is not None and (allow is None or ev.name in allow):
                        found = ev.key
                    else:
                        kept.append(ev)
                self._ev_q = kept
                if found is not None:
                    return found
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return None
                    self._ev_cond.wait(timeout=min(0.2, rem))
                else:
                    self._ev_cond.wait(timeout=0.2)
        return None

    def clear_events(self, name: Optional[Union[str, Iterable[str]]] = None) -> int:
        allow = self._norm_names(name)
        with self._ev_cond:
            if allow is None:
                n = len(self._ev_q)
                self._ev_q.clear()
                return n
            before = len(self._ev_q)
            self._ev_q = deque((e for e in self._ev_q if e.name not in allow), maxlen=self._ev_q.maxlen)
            return before - len(self._ev_q)

    def _worker_loop(self) -> None:
        while True:
            with self._cond:
                while not self._pending and not self._closed:
                    self._cond.wait()
                if self._closed:
                    return
                ch_name = self._order.pop(0)
                item = self._pending.pop(ch_name, None)
                if item is None:
                    continue
                self._busy_work = True
            try:
                data, _, _, mime = encode_frame(item[0], quality=item[1], fmt=item[2])
                self._send_encoded(ch_name, data, mime, timeout=1.5)
            except Exception:
                pass
            finally:
                with self._cond:
                    self._busy_work = False
                    if not self._pending:
                        self._cond.notify_all()

    def _send_encoded(self, name: str, data: bytes, mime: str, timeout: float = 1.5) -> bool:
        nb = name.encode("utf-8")
        mux = struct.pack("<H", len(nb)) + nb + data
        with self._io_lock:
            if _ws_connect is not None:
                for _ in range(2):
                    try:
                        if self._ws is None:
                            self._ws = _ws_connect(self.ws_url, open_timeout=timeout, close_timeout=0.5, max_size=32 * 1024 * 1024)
                        self._ws.send(mux)
                        return True
                    except Exception:
                        self._close_ws()

            path = f"/push?name={urlparse.quote(name)}"
            hdrs = {"Content-Type": mime, "Content-Length": str(len(data)), "Connection": "keep-alive"}
            for _ in range(2):
                try:
                    if self._http is None:
                        self._http = http.client.HTTPConnection(self.connect_host, self.port, timeout=timeout)
                    self._http.request("POST", path, body=data, headers=hdrs)
                    resp = self._http.getresponse()
                    resp.read()
                    return 200 <= resp.status < 300
                except Exception:
                    self._close_http()
        return False

    def _close_ws(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None

    def _close_http(self) -> None:
        if self._http is not None:
            try:
                self._http.close()
            except Exception:
                pass
            self._http = None

    def _close_transports(self) -> None:
        self._close_ws()
        self._close_http()

    def _is_up(self) -> bool:
        try:
            with urlreq.urlopen(self.base_url + "/api/health", timeout=0.4):
                return True
        except Exception:
            return False

    def stop_server(self) -> bool:
        try:
            req = urlreq.Request(self.base_url + "/api/shutdown", data=b"", method="POST")
            with urlreq.urlopen(req, timeout=1.0):
                return True
        except Exception:
            return False

    def _spawn_server(self, show_console: bool = False) -> None:
        cmd = [sys.executable, "-m", f"{_PKG_NAME}.server", "--host", self.host, "--port", str(self.port)]
        env, root_str = os.environ.copy(), str(_IMPORT_ROOT)
        prev_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{root_str}{os.pathsep}{prev_pp}" if prev_pp else root_str
        log_fh = None
        if not show_console:
            try:
                log_fh = open(self._log_path, "w", encoding="utf-8")
            except Exception:
                log_fh = None
        out = None if show_console else (log_fh or subprocess.DEVNULL)
        try:
            if platform.system() == "Windows":
                # Do NOT combine DETACHED_PROCESS with CREATE_NO_WINDOW (Win32 ignores CREATE_NO_WINDOW if DETACHED_PROCESS is set)
                flags = subprocess.CREATE_NEW_CONSOLE if show_console else (
                    getattr(subprocess, "CREATE_NO_WINDOW", 0) | subprocess.CREATE_NEW_PROCESS_GROUP
                )
                self._server_proc = subprocess.Popen(
                    cmd, cwd=root_str, env=env, creationflags=flags,
                    stdin=None if show_console else subprocess.DEVNULL, stdout=out, stderr=out, close_fds=(not show_console),
                )
            else:
                self._server_proc = subprocess.Popen(
                    cmd, cwd=root_str, env=env, start_new_session=True,
                    stdin=None if show_console else subprocess.DEVNULL, stdout=out, stderr=out, close_fds=True,
                )
        finally:
            if log_fh is not None:
                log_fh.close()

    def _wait_until_up(self, timeout: float) -> bool:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if self._is_up():
                return True
            if self._server_proc is not None and self._server_proc.poll() is not None:
                return False
            time.sleep(0.1)
        return self._is_up()

    def _report_startup_error(self) -> None:
        tail = ""
        try:
            if self._log_path.exists():
                tail = self._log_path.read_text(encoding="utf-8", errors="replace").strip()[-1500:]
        except Exception:
            pass
        msg = f"[FramePublisher] Server failed to start on {self.base_url}."
        if tail:
            msg += f"\n--- Server Log ({self._log_path}) ---\n{tail}\n-----------------------------------"
        print(msg, file=sys.stderr)
