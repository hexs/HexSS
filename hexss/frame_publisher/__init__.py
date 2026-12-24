from __future__ import annotations
import threading
from typing import Iterable, Iterator, List, Optional, Union

from .encoder import SourceType, encode_frame
from .events import ClientInfo, KeyInfo, MouseInfo, ViewerEvent
from .publisher import FramePublisher
from .store import FrameHub

_lock = threading.Lock()
_pub: Optional[FramePublisher] = None


def get_publisher(**kwargs) -> FramePublisher:
    """Get or lazily create the shared default FramePublisher instance."""
    global _pub
    with _lock:
        if _pub is None or _pub._closed:
            _pub = FramePublisher(**kwargs)
        return _pub


def imshow(name: str, source: SourceType, *, quality: Optional[int] = None, fmt: Optional[str] = None, open_browser: bool = False) -> bool:
    """Drop-in browser replacement for cv2.imshow(name, frame)."""
    return get_publisher(open_browser=open_browser).show(name, source, quality=quality, fmt=fmt)


def events(name: Optional[Union[str, Iterable[str]]] = None, *, include_move: bool = False, timeout: Optional[float] = None) -> Iterator[ViewerEvent]:
    return get_publisher().events(name=name, include_move=include_move, timeout=timeout)


def poll_events(name: Optional[Union[str, Iterable[str]]] = None, *, include_move: bool = False, max_events: int = 64) -> List[ViewerEvent]:
    return get_publisher().poll_events(name=name, include_move=include_move, max_events=max_events)


def wait_key(timeout: Optional[float] = None, *, name: Optional[Union[str, Iterable[str]]] = None) -> Optional[KeyInfo]:
    return get_publisher().wait_key(timeout=timeout, name=name)


def clear_events(name: Optional[Union[str, Iterable[str]]] = None) -> int:
    return get_publisher().clear_events(name=name)


def destroyWindow(name: str) -> bool:
    with _lock:
        return _pub.remove(name) if _pub is not None else False


__all__ = [
    "FramePublisher", "FrameHub", "SourceType",
    "ViewerEvent", "ClientInfo", "MouseInfo", "KeyInfo",
    "encode_frame", "get_publisher", "imshow",
    "events", "poll_events", "wait_key", "clear_events", "destroyWindow",
]
