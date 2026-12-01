from collections import deque
import os
import queue
import secrets
import threading
import time
from pathlib import Path

from hexss.path import get_hexss_dir

from .camera_manager import CameraManager


class EventBus:
    """Lightweight thread-safe pub/sub bus for SSE notifications."""

    def __init__(self, max_queue_size: int = 100):
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue] = []
        self._max_queue_size = max_queue_size

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=self._max_queue_size)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def publish(self, event_type: str, payload: dict) -> None:
        msg = {"type": event_type, "data": payload}
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(msg)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(msg)
                except queue.Empty:
                    pass


CONFIG_DIR = Path(os.environ.get('HEXSS_CAMERA_SERVER_CONFIG_DIR') or (get_hexss_dir() / 'config' / 'camera_server'))
PROFILE_DIR = CONFIG_DIR / 'profiles'
try:
    PROFILE_DIR.mkdir(exist_ok=True, parents=True)
except OSError:
    pass

outputs: dict = {}
outputs_lock = threading.Lock()
run_lock = threading.Lock()
active_runs_lock = threading.Lock()
active_runs: dict[str, threading.Event] = {}
logs_lock = threading.Lock()
execution_logs: deque = deque(maxlen=50)
event_bus = EventBus()
cam_manager = CameraManager(event_bus=event_bus)
shutdown_token: str = secrets.token_urlsafe(24)


def append_execution_log(entry: dict) -> dict:
    record = {"time": time.time(), **entry}
    with logs_lock:
        execution_logs.appendleft(record)
    return record


def get_execution_logs() -> list[dict]:
    with logs_lock:
        return list(execution_logs)


def clear_execution_logs() -> None:
    with logs_lock:
        execution_logs.clear()
