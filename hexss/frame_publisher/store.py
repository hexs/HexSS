from __future__ import annotations
import asyncio, struct, threading
from collections import deque
from dataclasses import dataclass
from time import time
from typing import Deque, Dict, List, Optional, Set, Tuple
from .encoder import parse_image_info
from .events import normalize_raw_event

# 24-byte header (<4sIHHHBBd): magic="FPv2", seq, w, h, fps_x10, mime_id, flags, ts
WIRE_HEADER = struct.Struct("<4sIHHHBBd")
MIME_TO_ID = {"image/jpeg": 1, "image/webp": 2, "image/png": 3}


@dataclass(slots=True)
class FramePacket:
    name: str; data: bytes; w: int; h: int; mime: str; seq: int; ts: float; fps: float; wire_bytes: bytes

    def meta_dict(self, now: Optional[float] = None) -> dict:
        t = time() if now is None else now
        return {
            "ok": True, "name": self.name, "w": self.w, "h": self.h, "mime": self.mime,
            "seq": self.seq, "ts": self.ts, "age": round(max(0.0, t - self.ts), 3),
            "fps": round(self.fps, 1), "size": len(self.data),
        }


class _Channel:
    __slots__ = ("name", "latest", "seq", "ts_win", "event")
    def __init__(self, name: str) -> None:
        self.name, self.latest, self.seq = name, None, 0
        self.ts_win: Deque[float] = deque(maxlen=30)
        self.event: Optional[asyncio.Event] = None


class FrameHub:
    """Zero-decode thread-safe & asyncio event-driven hub for broadcasting frames."""
    def __init__(self) -> None:
        self._chs: Dict[str, _Channel] = {}
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._ver = 0
        self._names_ev: Optional[asyncio.Event] = None
        self._ev_seq = 0
        self._ev_ring: Deque[dict] = deque(maxlen=512)
        self._ev_subs: Set[asyncio.Queue] = set()
        self._ev_wake: Optional[asyncio.Event] = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        if self._names_ev is None:
            self._names_ev = asyncio.Event()

    def _wake(self, ch: Optional[_Channel], names_changed: bool) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        def _trig() -> None:
            if ch is not None and ch.event is not None:
                ch.event.set()
            if names_changed and self._names_ev is not None:
                self._names_ev.set()
        try:
            loop.call_soon_threadsafe(_trig)
        except RuntimeError:
            pass

    def put_encoded(self, name: str, data: bytes, w: int = 0, h: int = 0, mime: str = "") -> FramePacket:
        if not w or not h or not mime:
            pw, ph, pm = parse_image_info(data)
            w, h, mime = w or pw, h or ph, mime or pm
        now = time()
        with self._lock:
            is_new = name not in self._chs
            ch = self._chs.setdefault(name, _Channel(name))
            if is_new:
                self._ver += 1
            ch.seq = (ch.seq + 1) & 0xFFFFFFFF
            ch.ts_win.append(now)
            dt = (ch.ts_win[-1] - ch.ts_win[0]) if len(ch.ts_win) >= 2 else 0.0
            fps = ((len(ch.ts_win) - 1) / dt) if dt > 1e-6 else 0.0
            hdr = WIRE_HEADER.pack(
                b"FPv2", ch.seq, min(65535, max(0, w)), min(65535, max(0, h)),
                min(65535, int(round(fps * 10.0))), MIME_TO_ID.get(mime, 1), 0, now,
            )
            pkt = FramePacket(name, data, w, h, mime, ch.seq, now, fps, hdr + data)
            ch.latest = pkt
        self._wake(ch, is_new)
        return pkt

    def latest(self, name: str) -> Optional[FramePacket]:
        with self._lock:
            ch = self._chs.get(name)
            return ch.latest if ch else None

    def names(self, alive: Optional[float] = None) -> List[str]:
        now = time()
        with self._lock:
            return sorted(n for n, ch in self._chs.items() if ch.latest and (alive is None or (now - ch.latest.ts) <= alive))

    def summaries(self, alive: Optional[float] = None) -> List[dict]:
        now = time()
        with self._lock:
            return [
                ch.latest.meta_dict(now) for _, ch in sorted(self._chs.items())
                if ch.latest and (alive is None or (now - ch.latest.ts) <= alive)
            ]

    def remove(self, name: str) -> bool:
        with self._lock:
            ok = self._chs.pop(name, None) is not None
            if ok:
                self._ver += 1
        if ok:
            self._wake(None, True)
        return ok

    def clear_stale(self, max_age: float = 60.0) -> int:
        now = time()
        with self._lock:
            stale = [n for n, ch in self._chs.items() if not ch.latest or (now - ch.latest.ts) > max_age]
            for n in stale:
                del self._chs[n]
            if stale:
                self._ver += 1
        if stale:
            self._wake(None, True)
        return len(stale)

    async def _wait_ev(self, ev: asyncio.Event, timeout: float) -> None:
        try:
            await asyncio.wait_for(ev.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass

    async def wait_next_frame(self, name: str, last_seq: int, timeout: float = 5.0) -> Optional[FramePacket]:
        if self._loop is None:
            self.bind_loop(asyncio.get_running_loop())
        with self._lock:
            ch = self._chs.setdefault(name, _Channel(name))
            if ch.latest and ch.latest.seq != last_seq:
                return ch.latest
            if ch.event is None:
                ch.event = asyncio.Event()
            ev = ch.event
            ev.clear()
        await self._wait_ev(ev, timeout)
        with self._lock:
            ch2 = self._chs.get(name)
            return ch2.latest if (ch2 and ch2.latest and ch2.latest.seq != last_seq) else None

    async def wait_names_change(self, last_ver: int, timeout: float = 10.0) -> int:
        if self._loop is None:
            self.bind_loop(asyncio.get_running_loop())
        with self._lock:
            if self._ver != last_ver:
                return self._ver
            if self._names_ev is None:
                self._names_ev = asyncio.Event()
            ev = self._names_ev
            ev.clear()
        await self._wait_ev(ev, timeout)
        with self._lock:
            return self._ver

    def subscribe_events(self, maxsize: int = 256) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        with self._lock:
            self._ev_subs.add(q)
        return q

    def unsubscribe_events(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._ev_subs.discard(q)

    @property
    def latest_event_seq(self) -> int:
        with self._lock:
            return self._ev_seq

    def publish_event(self, raw: dict, client_ip: str, default_name: str = "") -> dict:
        with self._lock:
            self._ev_seq += 1
            pkt = normalize_raw_event(raw, seq=self._ev_seq, client_ip=client_ip, default_name=default_name)
            self._ev_ring.append(pkt)
            subs = list(self._ev_subs)
            wake_ev = self._ev_wake
        loop = self._loop
        if loop is not None and not loop.is_closed():
            def _push() -> None:
                for q in subs:
                    if q.full():
                        try:
                            q.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    try:
                        q.put_nowait(pkt)
                    except asyncio.QueueFull:
                        pass
                if wake_ev is not None:
                    wake_ev.set()
            try:
                loop.call_soon_threadsafe(_push)
            except RuntimeError:
                pass
        return pkt

    def events_since(self, after_seq: int) -> Tuple[List[dict], int]:
        with self._lock:
            return [e for e in self._ev_ring if e["seq"] > after_seq], self._ev_seq

    async def wait_events_since(self, after_seq: int, timeout: float = 10.0) -> Tuple[List[dict], int]:
        if self._loop is None:
            self.bind_loop(asyncio.get_running_loop())
        with self._lock:
            items = [e for e in self._ev_ring if e["seq"] > after_seq]
            if items:
                return items, self._ev_seq
            if self._ev_wake is None:
                self._ev_wake = asyncio.Event()
            ev = self._ev_wake
            ev.clear()
        await self._wait_ev(ev, timeout)
        return self.events_since(after_seq)
