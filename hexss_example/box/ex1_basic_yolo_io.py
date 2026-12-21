from __future__ import annotations
from typing import Optional, Tuple
import numpy as np

from hexss.box import Box


def parse_yolo_line(line: str, size: Optional[Tuple[int, int]] = None) -> Tuple[int, Box]:
    '''Parse a YOLO detection (5 tokens) or segmentation (>=7 odd tokens) line.'''
    parts = line.strip().split()
    if len(parts) < 5:
        raise ValueError(f"Invalid YOLO line (expected >= 5 tokens): {line!r}")

    cls_id = int(parts[0])
    vals = [float(v) for v in parts[1:]]

    if len(vals) == 4:
        b = Box(xywhn=vals, size=size)
    elif len(vals) >= 6 and len(vals) % 2 == 0:
        pts = np.asarray(vals, dtype=float).reshape(-1, 2)
        b = Box(pointsn=pts, size=size)
    else:
        raise ValueError(f"Invalid coordinate count ({len(vals)}) in line: {line!r}")
    return cls_id, b


def to_yolo_line(cls_id: int, box: Box, precision: int = 6) -> str:
    '''Serialize a Box or Polygon back into a normalized YOLO label line.'''
    if box.type == "polygon":
        coords = box.pointsn.reshape(-1)
    elif box.type == "box":
        coords = box.xywhn
    else:
        raise ValueError("Cannot serialize an empty Box.")
    coord_str = " ".join(f"{float(v):.{precision}f}" for v in coords)
    return f"{cls_id} {coord_str}"


def demo_1_parse_and_convert() -> None:
    print("=== 1. Read YOLO Labels & Bind Image Size (1920x1080) ===")
    raw_labels = [
        # class 0: bounding box (cx, cy, w, h)
        "0 0.500000 0.500000 0.250000 0.400000",
        # class 1: right triangle polygon (true area = 0.5 * bbox_area)
        "1 0.100000 0.200000 0.300000 0.200000 0.100000 0.500000",
    ]
    img_size = (1920, 1080)

    header = f"{'Cls':<4} {'Type':<8} {'xywh (px)':<28} {'True Area':>11} {'BBox Area':>11} {'Aspect':>7}"
    print(header)
    print("-" * len(header))

    for line in raw_labels:
        cls_id, b = parse_yolo_line(line)
        # Normalized properties work immediately without image size
        _ = b.xywhn
        # Bind resolution later to unlock pixel coordinates & area metrics
        b.set_size(img_size)
        cx, cy, w, h = b.xywh
        xywh_str = f"({cx:6.1f}, {cy:5.1f}, {w:5.1f}, {h:5.1f})"
        print(f"{cls_id:<4} {b.type:<8} {xywh_str:<28} {b.area:11.1f} {b.bbox_area:11.1f} {b.aspect:7.2f}")
        print(f"     -> Round-trip YOLO: {to_yolo_line(cls_id, b, precision=4)}")


def demo_2_mouse_drag_autosort() -> None:
    print("\n=== 2. Reverse Mouse Drag Auto-Sort (Bottom-Right -> Top-Left) ===")
    img_size = (1920, 1080)
    drag_start = (1500, 850)  # dragged from bottom-right
    drag_end = (1140, 490)    # released at top-left

    b = Box(size=img_size, xyxy=(drag_start[0], drag_start[1], drag_end[0], drag_end[1]))
    print(f"Raw drag input  : start={drag_start}, end={drag_end}")
    print(f"Auto-sorted x1y1: {b.x1y1.tolist()} | x2y2: {b.x2y2.tolist()} | wh: {b.wh.tolist()}")
    print(f"Exported YOLO   : {to_yolo_line(cls_id=2, box=b, precision=6)}")


def demo_3_pixel_polygon_to_yolo() -> None:
    print("\n=== 3. Pixel Polygon Annotation -> Normalized YOLO Segmentation ===")
    img_size = (1280, 720)
    hex_pts = [(320, 180), (480, 180), (560, 360), (480, 540), (320, 540), (240, 360)]
    poly = Box(size=img_size, points=hex_pts)

    print(f"Polygon vertices: {len(poly.points)} pts | BBox xyxy (px): {poly.xyxy.tolist()}")
    print(f"Polygon area    : {poly.area:.1f} px^2 (vs BBox area: {poly.bbox_area:.1f} px^2)")
    print(f"Exported YOLO   : {to_yolo_line(cls_id=3, box=poly, precision=4)}")


if __name__ == "__main__":
    demo_1_parse_and_convert()
    demo_2_mouse_drag_autosort()
    demo_3_pixel_polygon_to_yolo()
