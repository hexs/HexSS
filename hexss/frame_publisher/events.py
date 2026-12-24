from __future__ import annotations
import json
from dataclasses import dataclass, field
from time import time
from typing import Any, Dict, List, Optional, Tuple

ColorTuple = Tuple[int, int, int]


def _clamp_rgb(val: Any) -> Optional[ColorTuple]:
    if isinstance(val, (list, tuple)) and len(val) >= 3:
        try:
            return tuple(max(0, min(255, int(val[i]))) for i in range(3))  # type: ignore[return-value]
        except (TypeError, ValueError):
            return None
    return None


@dataclass(slots=True)
class ClientInfo:
    ip: str = "127.0.0.1"
    id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"ip": self.ip, "id": self.id}

    @classmethod
    def from_dict(cls, d: Any) -> ClientInfo:
        return cls(ip=str(d.get("ip") or "127.0.0.1"), id=str(d.get("id") or "")) if isinstance(d, dict) else cls()


@dataclass(slots=True)
class MouseInfo:
    x: int = 0
    y: int = 0
    pos: Tuple[int, int] = (0, 0)
    norm: Tuple[float, float] = (0.0, 0.0)
    rgb: Optional[ColorTuple] = None
    bgr: Optional[ColorTuple] = None
    button: str = "none"
    buttons: int = 0
    delta: float = 0.0
    inside: bool = True
    ctrl: bool = False
    shift: bool = False
    alt: bool = False
    points: List[Tuple[int, int]] = field(default_factory=list)

    @property
    def color(self) -> Optional[ColorTuple]:
        """OpenCV-friendly BGR color tuple at cursor (alias for .bgr)."""
        return self.bgr

    def to_dict(self) -> Dict[str, Any]:
        return {
            "x": self.x, "y": self.y, "norm": [self.norm[0], self.norm[1]],
            "rgb": list(self.rgb) if self.rgb else None,
            "bgr": list(self.bgr) if self.bgr else None,
            "button": self.button, "buttons": self.buttons, "delta": self.delta,
            "inside": self.inside, "ctrl": self.ctrl, "shift": self.shift, "alt": self.alt,
            "points": [[px, py] for px, py in self.points] if len(self.points) > 1 else None,
        }

    @classmethod
    def from_dict(cls, d: Any) -> Optional[MouseInfo]:
        if not isinstance(d, dict):
            return None
        x, y = int(d.get("x", 0)), int(d.get("y", 0))
        rn = d.get("norm")
        nx, ny = (round(float(rn[0]), 5), round(float(rn[1]), 5)) if isinstance(rn, (list, tuple)) and len(rn) >= 2 else (0.0, 0.0)
        rgb, bgr = _clamp_rgb(d.get("rgb")), _clamp_rgb(d.get("bgr"))
        if rgb and not bgr:
            bgr = (rgb[2], rgb[1], rgb[0])
        elif bgr and not rgb:
            rgb = (bgr[2], bgr[1], bgr[0])
        raw_pts = d.get("points")
        pts = [(int(p[0]), int(p[1])) for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2] if isinstance(raw_pts, list) else []
        if not pts:
            pts.append((x, y))
        return cls(
            x=x, y=y, pos=(x, y), norm=(nx, ny), rgb=rgb, bgr=bgr,
            button=str(d.get("button") or "none"), buttons=int(d.get("buttons", 0)),
            delta=float(d.get("delta", 0.0)), inside=bool(d.get("inside", True)),
            ctrl=bool(d.get("ctrl", False)), shift=bool(d.get("shift", False)), alt=bool(d.get("alt", False)),
            points=pts,
        )


@dataclass(slots=True)
class KeyInfo:
    name: str = ""
    code: str = ""
    repeat: bool = False
    ctrl: bool = False
    shift: bool = False
    alt: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "code": self.code, "repeat": self.repeat, "ctrl": self.ctrl, "shift": self.shift, "alt": self.alt}

    @classmethod
    def from_dict(cls, d: Any) -> Optional[KeyInfo]:
        if not isinstance(d, dict):
            return None
        return cls(
            name=str(d.get("name") or ""), code=str(d.get("code") or ""),
            repeat=bool(d.get("repeat", False)), ctrl=bool(d.get("ctrl", False)),
            shift=bool(d.get("shift", False)), alt=bool(d.get("alt", False)),
        )


@dataclass(slots=True)
class ViewerEvent:
    type: str
    name: str
    ts: float
    client: ClientInfo
    mouse: Optional[MouseInfo] = None
    key: Optional[KeyInfo] = None
    seq: int = 0

    @property
    def keyboard(self) -> Optional[KeyInfo]:
        return self.key

    def to_dict(self) -> Dict[str, Any]:
        return {
            "op": "event", "seq": self.seq, "type": self.type, "name": self.name, "ts": self.ts,
            "client": self.client.to_dict(),
            "mouse": self.mouse.to_dict() if self.mouse else None,
            "key": self.key.to_dict() if self.key else None,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> ViewerEvent:
        return cls(
            seq=int(d.get("seq", 0)), type=str(d.get("type") or "unknown"),
            name=str(d.get("name") or ""), ts=float(d.get("ts") or time()),
            client=ClientInfo.from_dict(d.get("client")),
            mouse=MouseInfo.from_dict(d.get("mouse")),
            key=KeyInfo.from_dict(d.get("key")),
        )

    @classmethod
    def from_json(cls, raw: str | bytes) -> ViewerEvent:
        return cls.from_dict(json.loads(raw))


def normalize_raw_event(raw: Dict[str, Any], *, seq: int, client_ip: str, default_name: str = "") -> Dict[str, Any]:
    cin = raw.get("client") if isinstance(raw.get("client"), dict) else {}
    return ViewerEvent(
        seq=seq, type=str(raw.get("type") or "unknown"), name=str(raw.get("name") or default_name),
        ts=time(), client=ClientInfo(ip=client_ip or "127.0.0.1", id=str(cin.get("id") or "")[:32]),
        mouse=MouseInfo.from_dict(raw.get("mouse")), key=KeyInfo.from_dict(raw.get("key")),
    ).to_dict()
