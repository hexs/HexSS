from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple
import numpy as np

from hexss.box import Box


@dataclass
class TileRecord:
    tile_id: int
    window: Box
    kept_labels: List[Tuple[int, Box, float]] = field(default_factory=list)
    rejected_slivers: int = 0


def axis_positions(total: int, win: int, overlap: float) -> List[int]:
    '''Compute clamped sliding-window start offsets along one axis.'''
    if win >= total:
        return [0]
    stride = max(1, int(round(win * (1.0 - overlap))))
    offsets = list(range(0, total - win, stride))
    if not offsets or offsets[-1] != total - win:
        offsets.append(total - win)
    return offsets


def generate_tiles(
    image_size: Tuple[int, int],
    tile_wh: Tuple[int, int] = (640, 640),
    overlap: float = 0.20,
) -> List[Box]:
    W, H = image_size
    tw, th = min(tile_wh[0], W), min(tile_wh[1], H)
    xs = axis_positions(W, tw, overlap)
    ys = axis_positions(H, th, overlap)
    return [Box(size=image_size, x1y1wh=(x, y, tw, th)) for y in ys for x in xs]


def sutherland_hodgman_clip(
    pts: np.ndarray,
    rect: Tuple[float, float, float, float],
) -> Optional[np.ndarray]:
    '''Clip a 2D polygon against an axis-aligned rectangle (rx1, ry1, rx2, ry2).'''
    rx1, ry1, rx2, ry2 = rect
    poly: List[Tuple[float, float]] = [(float(p[0]), float(p[1])) for p in pts]

    planes = (
        (lambda p: p[0] >= rx1, lambda s, e: (rx1, s[1] + (rx1 - s[0]) * (e[1] - s[1]) / (e[0] - s[0]))),
        (lambda p: p[0] <= rx2, lambda s, e: (rx2, s[1] + (rx2 - s[0]) * (e[1] - s[1]) / (e[0] - s[0]))),
        (lambda p: p[1] >= ry1, lambda s, e: (s[0] + (ry1 - s[1]) * (e[0] - s[0]) / (e[1] - s[1]), ry1)),
        (lambda p: p[1] <= ry2, lambda s, e: (s[0] + (ry2 - s[1]) * (e[0] - s[0]) / (e[1] - s[1]), ry2)),
    )

    for inside_fn, intersect_fn in planes:
        if not poly:
            return None
        out: List[Tuple[float, float]] = []
        prev = poly[-1]
        prev_in = inside_fn(prev)
        for curr in poly:
            curr_in = inside_fn(curr)
            if curr_in:
                if not prev_in:
                    out.append(intersect_fn(prev, curr))
                out.append(curr)
            elif prev_in:
                out.append(intersect_fn(prev, curr))
            prev, prev_in = curr, curr_in
        poly = out

    cleaned: List[Tuple[float, float]] = []
    for pt in poly:
        if not cleaned or np.hypot(pt[0] - cleaned[-1][0], pt[1] - cleaned[-1][1]) > 1e-6:
            cleaned.append(pt)
    if len(cleaned) > 1 and np.hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) <= 1e-6:
        cleaned.pop()
    if len(cleaned) < 3:
        return None
    return np.asarray(cleaned, dtype=float)


def clip_to_tile(
    obj: Box,
    tile: Box,
    min_area_ratio: float = 0.20,
    min_side_px: float = 4.0,
) -> Tuple[Optional[Box], float]:
    '''Clip Box or Polygon to tile window and shift into local tile coordinates.'''
    tx1, ty1, tx2, ty2 = tile.xyxy
    ox1, oy1, ox2, oy2 = obj.xyxy
    if ox2 <= tx1 or ox1 >= tx2 or oy2 <= ty1 or oy1 >= ty2:
        return None, 0.0

    orig_area = obj.area
    if orig_area <= 0.0:
        return None, 0.0

    tw, th = int(round(tx2 - tx1)), int(round(ty2 - ty1))
    if obj.type == "box":
        ix1, iy1 = max(ox1, tx1), max(oy1, ty1)
        ix2, iy2 = min(ox2, tx2), min(oy2, ty2)
        if ix2 <= ix1 or iy2 <= iy1:
            return None, 0.0
        local = Box(xyxy=(ix1, iy1, ix2, iy2)).move(-tx1, -ty1, normalized=False).set_size((tw, th))
    else:
        clipped_pts = sutherland_hodgman_clip(obj.points, (tx1, ty1, tx2, ty2))
        if clipped_pts is None:
            return None, 0.0
        local = Box(points=clipped_pts).move(-tx1, -ty1, normalized=False).set_size((tw, th))

    ratio = local.area / orig_area
    w_loc, h_loc = local.wh
    if ratio < min_area_ratio or min(w_loc, h_loc) < min_side_px:
        return None, ratio
    return local, ratio


def to_yolo_line(cls_id: int, box: Box, precision: int = 5) -> str:
    coords = box.pointsn.reshape(-1) if box.type == "polygon" else box.xywhn
    return f"{cls_id} " + " ".join(f"{float(v):.{precision}f}" for v in coords)


def render_overview(
    full_size: Tuple[int, int],
    annotations: List[Tuple[int, Box]],
    records: List[TileRecord],
) -> None:
    try:
        import cv2
    except ImportError:
        print("\n[INFO] OpenCV (cv2) is not installed; skipped PNG rendering.")
        return

    W, H = full_size
    canvas = np.full((H, W, 3), (24, 26, 32), dtype=np.uint8)
    palette = [(80, 200, 255), (120, 235, 140), (255, 170, 90), (230, 120, 255)]

    # Draw tile windows
    for rec in records:
        x1, y1, x2, y2 = rec.window.xyxy.astype(int)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), (65, 72, 88), 2)
        cv2.putText(
            canvas, f"Tile #{rec.tile_id} ({x1},{y1})", (x1 + 12, y1 + 28),
            cv2.FONT_HERSHEY_SIMPLEX, 0.65, (150, 160, 180), 2, cv2.LINE_AA,
        )

    # Draw global objects
    for cls_id, obj in annotations:
        col = palette[cls_id % len(palette)]
        if obj.type == "polygon":
            pts = obj.points.astype(np.int32)
            overlay = canvas.copy()
            cv2.fillPoly(overlay, [pts], col)
            cv2.addWeighted(overlay, 0.22, canvas, 0.78, 0, canvas)
            cv2.polylines(canvas, [pts], True, col, 3, cv2.LINE_AA)
        else:
            x1, y1, x2, y2 = obj.xyxy.astype(int)
            cv2.rectangle(canvas, (x1, y1), (x2, y2), col, 3)

    out_file = Path(__file__).resolve().parent / "outputs" / "ex3_tiling_overview.png"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_file), canvas)
    print(f"\n[SAVED] Tiling overview image -> {out_file}")


def main() -> None:
    full_size = (1920, 1080)
    annotations: List[Tuple[int, Box]] = [
        # 0: Cleanly inside Tile #0
        (0, Box(size=full_size, x1y1wh=(120, 140, 180, 120))),
        # 1: Box straddling Tile #0 and Tile #1 horizontally
        (1, Box(size=full_size, x1y1wh=(460, 180, 260, 160))),
        # 2: Pentagon straddling 4 tiles; bottom tiles get tiny <20% slivers (filtered out!)
        (2, Box(size=full_size, points=[(540, 380), (652, 360), (660, 452), (600, 472), (530, 435)])),
        # 3: Angled quad in bottom-right clamped Tile #7
        (3, Box(size=full_size, points=[(1620, 780), (1820, 760), (1860, 960), (1660, 1000)])),
    ]

    tiles = generate_tiles(full_size, tile_wh=(640, 640), overlap=0.20)
    records: List[TileRecord] = []

    print(f"=== Phase 3: Tiling {full_size[0]}x{full_size[1]} -> {len(tiles)} Tiles (640x640, 20% overlap) ===")
    for idx, win in enumerate(tiles):
        rec = TileRecord(tile_id=idx, window=win)
        for cls_id, obj in annotations:
            clipped, ratio = clip_to_tile(obj, win, min_area_ratio=0.20)
            if clipped is not None:
                rec.kept_labels.append((cls_id, clipped, ratio))
            elif ratio > 0.0:
                rec.rejected_slivers += 1
        records.append(rec)

        x1, y1, x2, y2 = win.xyxy.astype(int)
        print(
            f"\nTile #{idx} [{x1:4d}..{x2:4d}, {y1:4d}..{y2:4d}] "
            f"| kept={len(rec.kept_labels)} | rejected_slivers={rec.rejected_slivers}"
        )
        for cls_id, loc_box, ratio in rec.kept_labels:
            print(f"  - cls={cls_id} ({loc_box.type:<7}, keep={ratio * 100:5.1f}%) -> {to_yolo_line(cls_id, loc_box)}")

    render_overview(full_size, annotations, records)


if __name__ == "__main__":
    main()
