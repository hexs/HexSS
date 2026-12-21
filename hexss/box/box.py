from __future__ import annotations
from typing import Iterable, Optional, Tuple, Sequence, List, Union
import numpy as np

Number2 = Tuple[float, float]
Number4 = Tuple[float, float, float, float]
Size = Tuple[int, int]
PointSeq = Sequence[Tuple[float, float]]
AnchorWHInput = Union[Iterable[float], Tuple[Iterable[float], Iterable[float]]]
Array2 = np.ndarray


class Box:  # Box and Polygon
    """
    Canonical storage:
      - Box (absolute):   _a = (cx, cy, w, h)
      - Box (normalized): _n = (cxn, cyn, wn, hn)  in [0..1] w.r.t. .size
      - Polygon: _points (absolute) or _pointsn (normalized)

    Base forms (mutually exclusive at construction):
      - Standard: xywh, xyxy, xywhn, xyxyn, points, pointsn
      - Anchor+size:
          Absolute:   x1y1wh, x1y2wh, x2y1wh, x2y2wh, x1ywh, x2ywh, xy1wh, xy2wh
          Normalized: x1y1whn, x1y2whn, x2y1whn, x2y2whn, x1ywhn, x2ywhn, xy1whn, xy2whn

    Convenience:
      - Absolute:   xy, wh, anchors x1y1, x1y2, x2y1, x2y2, x1y, x2y, xy1, xy2
      - Normalized: xyn, whn, anchors x1y1n, x1y2n, x2y1n, x2y2n, x1yn, x2yn, xy1n, xy2n
    """

    __slots__ = ("_mode", "_a", "_n", "_size", "_kind", "_points", "_pointsn")

    _ANCHOR_WH_FORMS = (
        "x1y1whn", "x1y2whn", "x2y1whn", "x2y2whn",
        "x1ywhn", "x2ywhn", "xy1whn", "xy2whn",
        "x1y1wh", "x1y2wh", "x2y1wh", "x2y2wh",
        "x1ywh", "x2ywh", "xy1wh", "xy2wh",
    )
    _BASE_FORMS = (
        "xywhn", "xyxyn", "xywh", "xyxy", "pointsn", "points",
        *_ANCHOR_WH_FORMS,
    )
    _KW_ORDER = (
        "size",
        # base forms (at most one)
        *_BASE_FORMS,
        # simple components (size before position/anchors so anchors keep intended w/h)
        "wh", "xy", "whn", "xyn",
        # anchor points (setters move geometry keeping current w/h)
        "x1y1n", "x1y2n", "x2y1n", "x2y2n", "x1yn", "x2yn", "xy1n", "xy2n",
        "x1y1", "x1y2", "x2y1", "x2y2", "x1y", "x2y", "xy1", "xy2",
    )

    # --------------------- init ---------------------
    def __init__(
            self,
            *,
            xywhn: Optional[Iterable[float]] = None,
            xyxyn: Optional[Iterable[float]] = None,
            xywh: Optional[Iterable[float]] = None,
            xyxy: Optional[Iterable[float]] = None,
            pointsn: Optional[PointSeq] = None,
            points: Optional[PointSeq] = None,
            size: Optional[Size] = None,
            **kw
    ):
        self._mode: Optional[str] = None  # "a" or "n" (for boxes only)
        self._a: Optional[Number4] = None
        self._n: Optional[Number4] = None
        self._size: Optional[Size] = None
        self._kind: Optional[str] = None  # "box" or "polygon"
        self._points: Optional[np.ndarray] = None
        self._pointsn: Optional[np.ndarray] = None

        # fold explicit args into kw so one path handles everything
        if size is not None: kw.setdefault("size", size)
        if xywhn is not None: kw.setdefault("xywhn", xywhn)
        if xyxyn is not None: kw.setdefault("xyxyn", xyxyn)
        if xywh is not None: kw.setdefault("xywh", xywh)
        if xyxy is not None: kw.setdefault("xyxy", xyxy)
        if pointsn is not None: kw.setdefault("pointsn", pointsn)
        if points is not None: kw.setdefault("points", points)

        self._apply_kwargs(**kw)

    # --------------------- utils ---------------------
    @staticmethod
    def _np2(vals: Sequence[float]) -> np.ndarray:
        return np.array(vals, dtype=float)

    @staticmethod
    def _np4(vals: Sequence[float]) -> np.ndarray:
        return np.array(vals, dtype=float)

    @staticmethod
    def _unpack_anchor_wh(vals: AnchorWHInput) -> Tuple[float, float, float, float]:
        """Accept either flat (x, y, w, h) or nested ((x, y), (w, h))."""
        arr = np.asarray(vals, dtype=float).reshape(-1)
        if arr.size != 4:
            raise ValueError(
                f"Expected 4 values as (x, y, w, h) or ((x, y), (w, h)), got shape {np.shape(vals)}."
            )
        return float(arr[0]), float(arr[1]), float(arr[2]), float(arr[3])

    @staticmethod
    def _anchor_wh_to_xywh(
            name: str, x: float, y: float, w: float, h: float
    ) -> Tuple[float, float, float, float]:
        w, h = abs(float(w)), abs(float(h))
        if name == "x1y1":
            cx, cy = x + w * 0.5, y + h * 0.5
        elif name == "x1y2":
            cx, cy = x + w * 0.5, y - h * 0.5
        elif name == "x2y1":
            cx, cy = x - w * 0.5, y + h * 0.5
        elif name == "x2y2":
            cx, cy = x - w * 0.5, y - h * 0.5
        elif name == "x1y":
            cx, cy = x + w * 0.5, y
        elif name == "x2y":
            cx, cy = x - w * 0.5, y
        elif name == "xy1":
            cx, cy = x, y + h * 0.5
        elif name == "xy2":
            cx, cy = x, y - h * 0.5
        else:
            raise ValueError(f"Unknown anchor name: {name!r}")
        return cx, cy, w, h

    def _need_size(self) -> Size:
        if self._size is None:
            raise ValueError("Image size is required (set .size = (W, H)).")
        return self._size

    def _ensure_not_empty(self):
        if self._kind is None and self._mode is None:
            raise ValueError("Box is empty.")

    def _is_norm_storage(self) -> bool:
        if self._kind == "polygon":
            return self._pointsn is not None and self._points is None
        return self._mode == "n"

    def _apply_kwargs(self, **kw):
        if not kw:
            return
        allowed = set(self._KW_ORDER)
        unknown = [k for k in kw if k not in allowed]
        if unknown:
            raise TypeError(f"Unknown init keyword(s): {unknown}. Allowed: {sorted(allowed)}")

        # at most one base form
        base_in_kw = [k for k in self._BASE_FORMS if k in kw and kw[k] is not None]
        if len(base_in_kw) > 1:
            raise ValueError(f"Provide at most one base form, got {base_in_kw}.")

        for k in self._KW_ORDER:
            if k in kw and kw[k] is not None:
                setattr(self, k, kw[k])

    # --------------------- helpers ---------------------
    def _poly_bbox_abs(self) -> Tuple[float, float, float, float]:
        """Polygon AABB in absolute coords."""
        if self._points is not None:
            pts = self._points
        elif self._pointsn is not None:
            W, H = self._need_size()
            pts = self._pointsn * np.array([W, H], dtype=float)
        else:
            raise ValueError("No polygon points available.")
        x1, y1 = pts.min(axis=0)
        x2, y2 = pts.max(axis=0)
        return float(x1), float(y1), float(x2), float(y2)

    def _poly_bbox_norm(self) -> Tuple[float, float, float, float]:
        """Polygon AABB in normalized coords."""
        if self._pointsn is not None:
            ptsn = self._pointsn
        elif self._points is not None:
            W, H = self._need_size()
            ptsn = self._points / np.array([W, H], dtype=float)
        else:
            raise ValueError("No polygon points available.")
        x1, y1 = ptsn.min(axis=0)
        x2, y2 = ptsn.max(axis=0)
        return float(x1), float(y1), float(x2), float(y2)

    def _abs_xywh_box(self) -> Tuple[float, float, float, float]:
        self._ensure_not_empty()
        if self._mode == "a":
            cx, cy, w, h = self._a  # type: ignore[misc]
            return float(cx), float(cy), float(w), float(h)
        if self._mode == "n":
            W, H = self._need_size()
            cxn, cyn, wn, hn = self._n  # type: ignore[misc]
            return float(cxn * W), float(cyn * H), float(wn * W), float(hn * H)
        # polygon -> bbox
        x1, y1, x2, y2 = self._poly_bbox_abs()
        w, h = x2 - x1, y2 - y1
        return (x1 + w * 0.5, y1 + h * 0.5, w, h)

    def _norm_xywh_box(self) -> Tuple[float, float, float, float]:
        self._ensure_not_empty()
        if self._mode == "n":
            cxn, cyn, wn, hn = self._n  # type: ignore[misc]
            return float(cxn), float(cyn), float(wn), float(hn)
        if self._mode == "a":
            W, H = self._need_size()
            cx, cy, w, h = self._a  # type: ignore[misc]
            return float(cx / W), float(cy / H), float(w / W), float(h / H)
        # polygon -> bbox
        x1n, y1n, x2n, y2n = self._poly_bbox_norm()
        wn, hn = x2n - x1n, y2n - y1n
        return (x1n + wn * 0.5, y1n + hn * 0.5, wn, hn)

    # --------------------- size ---------------------
    @property
    def size(self) -> Optional[Size]:
        return self._size

    @size.setter
    def size(self, wh: Size):
        W, H = wh
        if not (W > 0 and H > 0):
            raise ValueError("size must be positive integers (W, H).")
        self._size = (int(W), int(H))

    def set_size(self, wh: Size) -> "Box":
        self.size = wh
        return self

    # --------------------- polygon properties ---------------------
    @property
    def points(self) -> np.ndarray:
        if self._points is not None:
            return self._points.copy()
        if self._pointsn is not None:
            W, H = self._need_size()
            return self._pointsn * np.array([W, H], dtype=float)
        # derive from bbox (rectangle) if we're a box
        x1, y1, x2, y2 = self.xyxy
        return np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], dtype=float)

    @points.setter
    def points(self, pts: PointSeq):
        arr = np.array(pts, dtype=float, copy=True)
        if arr.ndim != 2 or arr.shape[1] != 2 or arr.shape[0] < 1:
            raise ValueError("points must have shape (N, 2) with N >= 1.")
        self._points = arr
        self._pointsn = None
        self._a = None
        self._n = None
        self._mode = None
        self._kind = "polygon"

    @property
    def pointsn(self) -> np.ndarray:
        if self._pointsn is not None:
            return self._pointsn.copy()
        if self._points is not None:
            W, H = self._need_size()
            return self._points / np.array([W, H], dtype=float)
        # derive from bbox in normalized space
        x1n, y1n, x2n, y2n = self.xyxyn
        return np.array([[x1n, y1n], [x2n, y1n], [x2n, y2n], [x1n, y2n]], dtype=float)

    @pointsn.setter
    def pointsn(self, ptsn: PointSeq):
        arr = np.array(ptsn, dtype=float, copy=True)
        if arr.ndim != 2 or arr.shape[1] != 2 or arr.shape[0] < 1:
            raise ValueError("pointsn must have shape (N, 2) with N >= 1.")
        self._pointsn = arr
        self._points = None
        self._a = None
        self._n = None
        self._mode = None
        self._kind = "polygon"

    # --------------------- base forms ---------------------
    @property
    def xywh(self) -> np.ndarray:
        cx, cy, w, h = self._abs_xywh_box()
        return self._np4((cx, cy, w, h))

    @xywh.setter
    def xywh(self, vals: Iterable[float]):
        cx, cy, w, h = map(float, vals)
        self._a = (cx, cy, abs(w), abs(h))
        self._n = None
        self._mode = "a"
        self._kind = "box"
        self._points = None
        self._pointsn = None

    @property
    def xywhn(self) -> np.ndarray:
        cxn, cyn, wn, hn = self._norm_xywh_box()
        return self._np4((cxn, cyn, wn, hn))

    @xywhn.setter
    def xywhn(self, vals: Iterable[float]):
        cxn, cyn, wn, hn = map(float, vals)
        self._n = (cxn, cyn, abs(wn), abs(hn))
        self._a = None
        self._mode = "n"
        self._kind = "box"
        self._points = None
        self._pointsn = None

    @property
    def xyxy(self) -> np.ndarray:
        cx, cy, w, h = self._abs_xywh_box()
        return self._np4((cx - w * 0.5, cy - h * 0.5, cx + w * 0.5, cy + h * 0.5))

    @xyxy.setter
    def xyxy(self, vals: Iterable[float]):
        x1, y1, x2, y2 = map(float, vals)
        x1, x2 = (x1, x2) if x1 <= x2 else (x2, x1)
        y1, y2 = (y1, y2) if y1 <= y2 else (y2, y1)
        self.xywh = ((x1 + x2) * 0.5, (y1 + y2) * 0.5, (x2 - x1), (y2 - y1))

    @property
    def xyxyn(self) -> np.ndarray:
        cxn, cyn, wn, hn = self._norm_xywh_box()
        return self._np4((cxn - wn * 0.5, cyn - hn * 0.5, cxn + wn * 0.5, cyn + hn * 0.5))

    @xyxyn.setter
    def xyxyn(self, vals: Iterable[float]):
        x1n, y1n, x2n, y2n = map(float, vals)
        x1n, x2n = (x1n, x2n) if x1n <= x2n else (x2n, x1n)
        y1n, y2n = (y1n, y2n) if y1n <= y2n else (y2n, y1n)
        self.xywhn = ((x1n + x2n) * 0.5, (y1n + y2n) * 0.5, (x2n - x1n), (y2n - y1n))

    # --------------------- simple components ---------------------
    @property
    def xy(self) -> np.ndarray:
        cx, cy, _, _ = self.xywh
        return self._np2((cx, cy))

    @xy.setter
    def xy(self, vals: Iterable[float]):
        x, y = map(float, vals)
        if self._kind == "polygon":
            cx0, cy0, _, _ = self._abs_xywh_box()
            self.move(x - cx0, y - cy0, normalized=False)
            return
        if self._mode == "a":
            _, _, w, h = self._a  # type: ignore[misc]
            self._a = (x, y, w, h)
        elif self._mode == "n":
            W, H = self._need_size()
            _, _, wn, hn = self._n  # type: ignore[misc]
            self._n = (x / W, y / H, wn, hn)
        else:
            self._a = (x, y, 0.0, 0.0)
            self._mode = "a"
            self._kind = "box"

    @property
    def wh(self) -> np.ndarray:
        _, _, w, h = self.xywh
        return self._np2((w, h))

    @wh.setter
    def wh(self, vals: Iterable[float]):
        w, h = map(lambda v: abs(float(v)), vals)
        if self._kind == "polygon":
            cx, cy, w0, h0 = self._abs_xywh_box()
            sx = 0.0 if w0 == 0 else (w / w0)
            sy = 0.0 if h0 == 0 else (h / h0)
            self.scale(sx, sy, normalized=False)
            self.xy = (cx, cy)
            return
        if self._mode == "a":
            cx, cy, _, _ = self._a  # type: ignore[misc]
            self._a = (cx, cy, w, h)
        elif self._mode == "n":
            W, H = self._need_size()
            cxn, cyn, _, _ = self._n  # type: ignore[misc]
            self._n = (cxn, cyn, w / W, h / H)
        else:
            self._a = (0.0, 0.0, w, h)
            self._mode = "a"
            self._kind = "box"

    @property
    def xyn(self) -> np.ndarray:
        cxn, cyn, _, _ = self.xywhn
        return self._np2((cxn, cyn))

    @xyn.setter
    def xyn(self, vals: Iterable[float]):
        cxn, cyn = map(float, vals)
        if self._kind == "polygon":
            cxn0, cyn0, _, _ = self._norm_xywh_box()
            self.move(cxn - cxn0, cyn - cyn0, normalized=True)
            return
        if self._mode == "n":
            _, _, wn, hn = self._n  # type: ignore[misc]
            self._n = (cxn, cyn, wn, hn)
        elif self._mode == "a":
            W, H = self._need_size()
            _, _, w, h = self._a  # type: ignore[misc]
            self._a = (cxn * W, cyn * H, w, h)
        else:
            self._n = (cxn, cyn, 0.0, 0.0)
            self._mode = "n"
            self._kind = "box"

    @property
    def whn(self) -> np.ndarray:
        _, _, wn, hn = self.xywhn
        return self._np2((wn, hn))

    @whn.setter
    def whn(self, vals: Iterable[float]):
        wn, hn = map(lambda v: abs(float(v)), vals)
        if self._kind == "polygon":
            cxn, cyn, wn0, hn0 = self._norm_xywh_box()
            sx = 0.0 if wn0 == 0 else (wn / wn0)
            sy = 0.0 if hn0 == 0 else (hn / hn0)
            self.scale(sx, sy, normalized=True)
            self.xyn = (cxn, cyn)
            return
        if self._mode == "n":
            cxn, cyn, _, _ = self._n  # type: ignore[misc]
            self._n = (cxn, cyn, wn, hn)
        elif self._mode == "a":
            W, H = self._need_size()
            cx, cy, _, _ = self._a  # type: ignore[misc]
            self._a = (cx, cy, wn * W, hn * H)
        else:
            self._n = (0.0, 0.0, wn, hn)
            self._mode = "n"
            self._kind = "box"

    # --------------------- anchor points (get/set) ---------------------
    def _get_anchor_abs(self, name: str) -> np.ndarray:
        x1, y1, x2, y2 = self.xyxy
        cx, cy, _, _ = self.xywh
        if name == "x1y1": return self._np2((x1, y1))
        if name == "x1y2": return self._np2((x1, y2))
        if name == "x2y1": return self._np2((x2, y1))
        if name == "x2y2": return self._np2((x2, y2))
        if name == "x1y":  return self._np2((x1, cy))
        if name == "x2y":  return self._np2((x2, cy))
        if name == "xy1":  return self._np2((cx, y1))
        if name == "xy2":  return self._np2((cx, y2))
        raise ValueError(f"Unknown anchor name: {name!r}")

    def _get_anchor_norm(self, name: str) -> np.ndarray:
        cxn, cyn, wn, hn = self.xywhn  # uses polygon bbox if needed
        half_w, half_h = wn * 0.5, hn * 0.5
        if name == "x1y1": return self._np2((cxn - half_w, cyn - half_h))
        if name == "x1y2": return self._np2((cxn - half_w, cyn + half_h))
        if name == "x2y1": return self._np2((cxn + half_w, cyn - half_h))
        if name == "x2y2": return self._np2((cxn + half_w, cyn + half_h))
        if name == "x1y":  return self._np2((cxn - half_w, cyn))
        if name == "x2y":  return self._np2((cxn + half_w, cyn))
        if name == "xy1":  return self._np2((cxn, cyn - half_h))
        if name == "xy2":  return self._np2((cxn, cyn + half_h))
        raise ValueError(f"Unknown anchor name: {name!r}")

    def _set_anchor_abs(self, name: str, p: Iterable[float]):
        x, y = map(float, p)
        if self._kind is None and self._mode is None:
            self._a = (x, y, 0.0, 0.0)
            self._mode = "a"
            self._kind = "box"
            return
        cx0, cy0, w, h = self._abs_xywh_box()
        cx, cy, _, _ = self._anchor_wh_to_xywh(name, x, y, w, h)
        self.move(cx - cx0, cy - cy0, normalized=False)

    def _set_anchor_norm(self, name: str, pn: Iterable[float]):
        xn, yn = map(float, pn)
        if self._kind is None and self._mode is None:
            self._n = (xn, yn, 0.0, 0.0)
            self._mode = "n"
            self._kind = "box"
            return
        if self._is_norm_storage():
            cxn0, cyn0, wn, hn = self._norm_xywh_box()
            cxn, cyn, _, _ = self._anchor_wh_to_xywh(name, xn, yn, wn, hn)
            self.move(cxn - cxn0, cyn - cyn0, normalized=True)
        else:
            W, H = self._need_size()
            self._set_anchor_abs(name, (xn * W, yn * H))

    # absolute anchor properties
    @property
    def x1y1(self) -> np.ndarray:
        return self._get_anchor_abs("x1y1")

    @x1y1.setter
    def x1y1(self, p: Iterable[float]):
        self._set_anchor_abs("x1y1", p)

    @property
    def x1y2(self) -> np.ndarray:
        return self._get_anchor_abs("x1y2")

    @x1y2.setter
    def x1y2(self, p: Iterable[float]):
        self._set_anchor_abs("x1y2", p)

    @property
    def x2y1(self) -> np.ndarray:
        return self._get_anchor_abs("x2y1")

    @x2y1.setter
    def x2y1(self, p: Iterable[float]):
        self._set_anchor_abs("x2y1", p)

    @property
    def x2y2(self) -> np.ndarray:
        return self._get_anchor_abs("x2y2")

    @x2y2.setter
    def x2y2(self, p: Iterable[float]):
        self._set_anchor_abs("x2y2", p)

    @property
    def x1y(self) -> np.ndarray:
        return self._get_anchor_abs("x1y")

    @x1y.setter
    def x1y(self, p: Iterable[float]):
        self._set_anchor_abs("x1y", p)

    @property
    def x2y(self) -> np.ndarray:
        return self._get_anchor_abs("x2y")

    @x2y.setter
    def x2y(self, p: Iterable[float]):
        self._set_anchor_abs("x2y", p)

    @property
    def xy1(self) -> np.ndarray:
        return self._get_anchor_abs("xy1")

    @xy1.setter
    def xy1(self, p: Iterable[float]):
        self._set_anchor_abs("xy1", p)

    @property
    def xy2(self) -> np.ndarray:
        return self._get_anchor_abs("xy2")

    @xy2.setter
    def xy2(self, p: Iterable[float]):
        self._set_anchor_abs("xy2", p)

    # normalized anchor properties
    @property
    def x1y1n(self) -> np.ndarray:
        return self._get_anchor_norm("x1y1")

    @x1y1n.setter
    def x1y1n(self, pn: Iterable[float]):
        self._set_anchor_norm("x1y1", pn)

    @property
    def x1y2n(self) -> np.ndarray:
        return self._get_anchor_norm("x1y2")

    @x1y2n.setter
    def x1y2n(self, pn: Iterable[float]):
        self._set_anchor_norm("x1y2", pn)

    @property
    def x2y1n(self) -> np.ndarray:
        return self._get_anchor_norm("x2y1")

    @x2y1n.setter
    def x2y1n(self, pn: Iterable[float]):
        self._set_anchor_norm("x2y1", pn)

    @property
    def x2y2n(self) -> np.ndarray:
        return self._get_anchor_norm("x2y2")

    @x2y2n.setter
    def x2y2n(self, pn: Iterable[float]):
        self._set_anchor_norm("x2y2", pn)

    @property
    def x1yn(self) -> np.ndarray:
        return self._get_anchor_norm("x1y")

    @x1yn.setter
    def x1yn(self, pn: Iterable[float]):
        self._set_anchor_norm("x1y", pn)

    @property
    def x2yn(self) -> np.ndarray:
        return self._get_anchor_norm("x2y")

    @x2yn.setter
    def x2yn(self, pn: Iterable[float]):
        self._set_anchor_norm("x2y", pn)

    @property
    def xy1n(self) -> np.ndarray:
        return self._get_anchor_norm("xy1")

    @xy1n.setter
    def xy1n(self, pn: Iterable[float]):
        self._set_anchor_norm("xy1", pn)

    @property
    def xy2n(self) -> np.ndarray:
        return self._get_anchor_norm("xy2")

    @xy2n.setter
    def xy2n(self, pn: Iterable[float]):
        self._set_anchor_norm("xy2", pn)

    # --------------------- anchor + size (read/write) ---------------------
    def _anchor_abs_get_pair(self, name: str) -> np.ndarray:
        ax, ay = self._get_anchor_abs(name)
        w, h = self.wh
        return self._np4((float(ax), float(ay), float(w), float(h)))

    def _anchor_abs_set_pair(self, name: str, vals: AnchorWHInput):
        ax, ay, w, h = self._unpack_anchor_wh(vals)
        self.xywh = self._anchor_wh_to_xywh(name, ax, ay, w, h)

    def _anchor_norm_get_pair(self, name: str) -> np.ndarray:
        axn, ayn = self._get_anchor_norm(name)
        wn, hn = self.whn
        return self._np4((float(axn), float(ayn), float(wn), float(hn)))

    def _anchor_norm_set_pair(self, name: str, vals: AnchorWHInput):
        axn, ayn, wn, hn = self._unpack_anchor_wh(vals)
        self.xywhn = self._anchor_wh_to_xywh(name, axn, ayn, wn, hn)

    # absolute anchors + absolute wh
    @property
    def x1y1wh(self) -> np.ndarray:
        return self._anchor_abs_get_pair("x1y1")

    @x1y1wh.setter
    def x1y1wh(self, vals: AnchorWHInput):
        self._anchor_abs_set_pair("x1y1", vals)

    @property
    def x1y2wh(self) -> np.ndarray:
        return self._anchor_abs_get_pair("x1y2")

    @x1y2wh.setter
    def x1y2wh(self, vals: AnchorWHInput):
        self._anchor_abs_set_pair("x1y2", vals)

    @property
    def x2y1wh(self) -> np.ndarray:
        return self._anchor_abs_get_pair("x2y1")

    @x2y1wh.setter
    def x2y1wh(self, vals: AnchorWHInput):
        self._anchor_abs_set_pair("x2y1", vals)

    @property
    def x2y2wh(self) -> np.ndarray:
        return self._anchor_abs_get_pair("x2y2")

    @x2y2wh.setter
    def x2y2wh(self, vals: AnchorWHInput):
        self._anchor_abs_set_pair("x2y2", vals)

    @property
    def x1ywh(self) -> np.ndarray:
        return self._anchor_abs_get_pair("x1y")

    @x1ywh.setter
    def x1ywh(self, vals: AnchorWHInput):
        self._anchor_abs_set_pair("x1y", vals)

    @property
    def x2ywh(self) -> np.ndarray:
        return self._anchor_abs_get_pair("x2y")

    @x2ywh.setter
    def x2ywh(self, vals: AnchorWHInput):
        self._anchor_abs_set_pair("x2y", vals)

    @property
    def xy1wh(self) -> np.ndarray:
        return self._anchor_abs_get_pair("xy1")

    @xy1wh.setter
    def xy1wh(self, vals: AnchorWHInput):
        self._anchor_abs_set_pair("xy1", vals)

    @property
    def xy2wh(self) -> np.ndarray:
        return self._anchor_abs_get_pair("xy2")

    @xy2wh.setter
    def xy2wh(self, vals: AnchorWHInput):
        self._anchor_abs_set_pair("xy2", vals)

    # normalized anchors + normalized whn
    @property
    def x1y1whn(self) -> np.ndarray:
        return self._anchor_norm_get_pair("x1y1")

    @x1y1whn.setter
    def x1y1whn(self, vals: AnchorWHInput):
        self._anchor_norm_set_pair("x1y1", vals)

    @property
    def x1y2whn(self) -> np.ndarray:
        return self._anchor_norm_get_pair("x1y2")

    @x1y2whn.setter
    def x1y2whn(self, vals: AnchorWHInput):
        self._anchor_norm_set_pair("x1y2", vals)

    @property
    def x2y1whn(self) -> np.ndarray:
        return self._anchor_norm_get_pair("x2y1")

    @x2y1whn.setter
    def x2y1whn(self, vals: AnchorWHInput):
        self._anchor_norm_set_pair("x2y1", vals)

    @property
    def x2y2whn(self) -> np.ndarray:
        return self._anchor_norm_get_pair("x2y2")

    @x2y2whn.setter
    def x2y2whn(self, vals: AnchorWHInput):
        self._anchor_norm_set_pair("x2y2", vals)

    @property
    def x1ywhn(self) -> np.ndarray:
        return self._anchor_norm_get_pair("x1y")

    @x1ywhn.setter
    def x1ywhn(self, vals: AnchorWHInput):
        self._anchor_norm_set_pair("x1y", vals)

    @property
    def x2ywhn(self) -> np.ndarray:
        return self._anchor_norm_get_pair("x2y")

    @x2ywhn.setter
    def x2ywhn(self, vals: AnchorWHInput):
        self._anchor_norm_set_pair("x2y", vals)

    @property
    def xy1whn(self) -> np.ndarray:
        return self._anchor_norm_get_pair("xy1")

    @xy1whn.setter
    def xy1whn(self, vals: AnchorWHInput):
        self._anchor_norm_set_pair("xy1", vals)

    @property
    def xy2whn(self) -> np.ndarray:
        return self._anchor_norm_get_pair("xy2")

    @xy2whn.setter
    def xy2whn(self, vals: AnchorWHInput):
        self._anchor_norm_set_pair("xy2", vals)

    # --------------------- ops & stats ---------------------
    def move(self, dx: float, dy: float, *, normalized: Optional[bool] = None) -> "Box":
        """Translate geometry while preserving current storage mode.
        If normalized is None, infer unit from current storage.
        """
        self._ensure_not_empty()
        dx, dy = float(dx), float(dy)
        is_norm_store = self._is_norm_storage()
        if normalized is None:
            normalized = is_norm_store

        if self._kind == "polygon":
            if is_norm_store:
                if normalized:
                    delta = np.array([dx, dy], dtype=float)
                else:
                    W, H = self._need_size()
                    delta = np.array([dx / W, dy / H], dtype=float)
                self._pointsn = self._pointsn + delta  # type: ignore[operator]
            else:
                if normalized:
                    W, H = self._need_size()
                    delta = np.array([dx * W, dy * H], dtype=float)
                else:
                    delta = np.array([dx, dy], dtype=float)
                self._points = self._points + delta  # type: ignore[operator]
            return self

        # box
        if self._mode == "a":
            cx, cy, w, h = self._a  # type: ignore[misc]
            if normalized:
                W, H = self._need_size()
                self._a = (cx + dx * W, cy + dy * H, w, h)
            else:
                self._a = (cx + dx, cy + dy, w, h)
        elif self._mode == "n":
            cxn, cyn, wn, hn = self._n  # type: ignore[misc]
            if normalized:
                self._n = (cxn + dx, cyn + dy, wn, hn)
            else:
                W, H = self._need_size()
                self._n = (cxn + dx / W, cyn + dy / H, wn, hn)
        return self

    def scale(
            self,
            fx: float,
            fy: Optional[float] = None,
            *,
            normalized: Optional[bool] = None,
            about_bbox_center: bool = True,
    ) -> "Box":
        """Scale about bbox center (default) or polygon vertex centroid while preserving storage mode."""
        self._ensure_not_empty()
        if fy is None:
            fy = fx
        fx, fy = float(fx), float(fy)

        if self._kind == "polygon":
            if self._pointsn is not None and self._points is None:
                pts = self._pointsn
                if about_bbox_center:
                    c = 0.5 * (pts.min(axis=0, keepdims=True) + pts.max(axis=0, keepdims=True))
                else:
                    c = pts.mean(axis=0, keepdims=True)
                self._pointsn = (pts - c) * np.array([fx, fy], dtype=float) + c
            else:
                pts = self._points  # type: ignore[assignment]
                if about_bbox_center:
                    c = 0.5 * (pts.min(axis=0, keepdims=True) + pts.max(axis=0, keepdims=True))
                else:
                    c = pts.mean(axis=0, keepdims=True)
                self._points = (pts - c) * np.array([fx, fy], dtype=float) + c
            return self

        # box
        if self._mode == "a":
            cx, cy, w, h = self._a  # type: ignore[misc]
            self._a = (cx, cy, abs(w * fx), abs(h * fy))
        elif self._mode == "n":
            cxn, cyn, wn, hn = self._n  # type: ignore[misc]
            self._n = (cxn, cyn, abs(wn * fx), abs(hn * fy))
        return self

    @property
    def bbox_area(self) -> float:
        """Axis-aligned bounding box area in absolute pixels."""
        _, _, w, h = self.xywh
        return float(w * h)

    @property
    def area(self) -> float:
        """True polygon area (Shoelace formula) for polygons, or w * h for boxes."""
        if self._kind == "polygon":
            pts = self.points
            if len(pts) < 3:
                return 0.0
            x, y = pts[:, 0], pts[:, 1]
            return float(0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))
        return self.bbox_area

    @property
    def aspect(self) -> float:
        _, _, w, h = self.xywh
        return float(w / h) if h != 0 else float("inf")

    @property
    def type(self) -> Optional[str]:
        return self._kind if self._kind else ("box" if self._mode in ("a", "n") else None)

    def copy(self) -> "Box":
        b = Box()
        b._mode = self._mode
        b._a = self._a
        b._n = self._n
        b._size = self._size
        b._kind = self._kind
        b._points = None if self._points is None else self._points.copy()
        b._pointsn = None if self._pointsn is None else self._pointsn.copy()
        return b

    # --------------------- repr ---------------------
    def __repr__(self) -> str:
        try:
            if self._kind == "polygon":
                if self._points is not None:
                    return f"Box(polygon_abs={self._points.shape}, size={self._size})"
                if self._pointsn is not None:
                    return f"Box(polygon_norm={self._pointsn.shape}, size={self._size})"
            if self._mode == "a":
                return f"Box(xywh={self._np4(self._a)}, size={self._size})"  # type: ignore[arg-type]
            if self._mode == "n":
                return f"Box(xywhn={self._np4(self._n)}, size={self._size})"  # type: ignore[arg-type]
            return "Box(<empty>)"
        except Exception:
            return "Box(<unavailable>)"
