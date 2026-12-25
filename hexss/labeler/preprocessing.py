from __future__ import annotations

import copy
import math
import random
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

# (class_id_or_label, [cx, cy, w, h]) where coordinates are normalized in [0.0, 1.0]
BoxItem = Tuple[Any, List[float]]

# Pixel crop window (x1, y1, x2, y2) relative to original full-frame (0..W, 0..H)
CropWindowPx = Tuple[int, int, int, int]


@dataclass(frozen=True)
class DetectionPatch:
    """One preprocessed detection image patch and its remapped boxes."""
    suffix: str
    image: np.ndarray
    boxes: List[BoxItem]
    window_px: CropWindowPx
    base_size_px: Tuple[int, int]  # (orig_w, orig_h)


@dataclass(frozen=True)
class IsolatedObjectSample:
    """One isolated object crop produced for classification datasets."""
    suffix: str
    image: np.ndarray
    label: Any
    window_px: CropWindowPx
    base_size_px: Tuple[int, int]  # (orig_w, orig_h)


DEFAULT_PREPROCESS_CONFIG: Dict[str, Any] = {
    'enabled': False,
    'min_visibility': 0.20,
    'min_box_px': 4.0,

    'static_crop': {
        'enabled': False,
        'horizontal_range': [0.0, 100.0],  # [x_min_pct, x_max_pct] in 0..100
        'vertical_range': [0.0, 100.0],    # [y_min_pct, y_max_pct] in 0..100
    },

    'tile': {
        'enabled': False,
        'rows': 2,                         # 1..8
        'cols': 2,                         # 1..8
        'overlap_percent': 10.0,           # 0..50% overlap relative to tile size
        'keep_empty_ratio': 0.0,           # 0.0..1.0 probability of keeping empty tiles
    },

    'isolate_objects': {
        'enabled': False,
        'padding_percent': 10.0,           # 0..100% context padding around box width/height
        'square_crop': False,              # expand shorter side to square around center within bounds
        'min_crop_px': 8,                  # skip degenerate tiny crops below this pixel size
    },
}


def _sanitize_pct_range(raw_range: Any, min_span: float = 5.0) -> List[float]:
    """Sanitize a [start_pct, end_pct] pair into [0.0, 100.0] with at least `min_span` width."""
    if not isinstance(raw_range, (list, tuple)) or len(raw_range) < 2:
        return [0.0, 100.0]
    try:
        a = float(raw_range[0])
        b = float(raw_range[1])
    except (TypeError, ValueError):
        return [0.0, 100.0]

    if not math.isfinite(a) or not math.isfinite(b):
        return [0.0, 100.0]

    lo = max(0.0, min(100.0, min(a, b)))
    hi = max(0.0, min(100.0, max(a, b)))
    if (hi - lo) < min_span:
        if lo + min_span <= 100.0:
            hi = lo + min_span
        else:
            hi = 100.0
            lo = max(0.0, 100.0 - min_span)
    return [round(lo, 3), round(hi, 3)]


def _safe_float(val: Any, default: float, lo: float, hi: Optional[float] = None) -> float:
    try:
        v = float(default if val is None else val)
    except (TypeError, ValueError):
        v = float(default)
    if not math.isfinite(v):
        v = float(default)
    v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def _safe_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        v = int(float(default if val is None else val))
    except (TypeError, ValueError, OverflowError):
        v = int(default)
    return max(lo, min(hi, v))


def sanitize_preprocess_config(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate, clamp, and merge user-provided preprocessing config with defaults."""
    cfg = copy.deepcopy(DEFAULT_PREPROCESS_CONFIG)
    if not isinstance(raw, dict):
        return cfg

    cfg['enabled'] = bool(raw.get('enabled', False))
    cfg['min_visibility'] = _safe_float(raw.get('min_visibility'), 0.20, 0.01, 1.0)
    cfg['min_box_px'] = _safe_float(raw.get('min_box_px'), 4.0, 1.0, 10000.0)

    sc = raw.get('static_crop')
    if isinstance(sc, dict):
        cfg['static_crop']['enabled'] = bool(sc.get('enabled', False))
        cfg['static_crop']['horizontal_range'] = _sanitize_pct_range(sc.get('horizontal_range', [0.0, 100.0]))
        cfg['static_crop']['vertical_range'] = _sanitize_pct_range(sc.get('vertical_range', [0.0, 100.0]))

    tile = raw.get('tile')
    if isinstance(tile, dict):
        cfg['tile']['enabled'] = bool(tile.get('enabled', False))
        cfg['tile']['rows'] = _safe_int(tile.get('rows'), 2, 1, 8)
        cfg['tile']['cols'] = _safe_int(tile.get('cols'), 2, 1, 8)
        cfg['tile']['overlap_percent'] = _safe_float(tile.get('overlap_percent'), 10.0, 0.0, 50.0)
        cfg['tile']['keep_empty_ratio'] = _safe_float(tile.get('keep_empty_ratio'), 0.0, 0.0, 1.0)

    iso = raw.get('isolate_objects')
    if isinstance(iso, dict):
        cfg['isolate_objects']['enabled'] = bool(iso.get('enabled', False))
        cfg['isolate_objects']['padding_percent'] = _safe_float(iso.get('padding_percent'), 10.0, 0.0, 100.0)
        cfg['isolate_objects']['square_crop'] = bool(iso.get('square_crop', False))
        cfg['isolate_objects']['min_crop_px'] = _safe_int(iso.get('min_crop_px'), 8, 2, 512)

    # Isolate Objects converts dataset into Classification -> mutually exclusive with Tile grid
    if cfg['isolate_objects']['enabled']:
        cfg['tile']['enabled'] = False

    return cfg


def is_static_crop_active(cfg: Dict[str, Any]) -> bool:
    if not cfg.get('enabled', False):
        return False
    sc = cfg.get('static_crop', {})
    if not sc.get('enabled', False):
        return False
    hr = sc.get('horizontal_range', [0.0, 100.0])
    vr = sc.get('vertical_range', [0.0, 100.0])
    return not (hr[0] <= 0.001 and hr[1] >= 99.999 and vr[0] <= 0.001 and vr[1] >= 99.999)


def is_tile_active(cfg: Dict[str, Any]) -> bool:
    if not cfg.get('enabled', False):
        return False
    if cfg.get('isolate_objects', {}).get('enabled', False):
        return False
    t = cfg.get('tile', {})
    if not t.get('enabled', False):
        return False
    return int(t.get('rows', 1)) > 1 or int(t.get('cols', 1)) > 1


def is_isolate_objects_active(cfg: Dict[str, Any]) -> bool:
    if not cfg.get('enabled', False):
        return False
    return bool(cfg.get('isolate_objects', {}).get('enabled', False))


def has_any_active_preprocess(cfg: Dict[str, Any]) -> bool:
    """Return True if preprocessing is enabled and at least one step changes the output."""
    return is_static_crop_active(cfg) or is_tile_active(cfg) or is_isolate_objects_active(cfg)


def get_export_task_type(cfg: Optional[Dict[str, Any]]) -> str:
    """Return 'classify' when Isolate Objects is active, otherwise 'detect'."""
    clean = sanitize_preprocess_config(cfg)
    return 'classify' if is_isolate_objects_active(clean) else 'detect'


def _clamp_xywhn(cx: float, cy: float, w: float, h: float) -> List[float]:
    w = max(0.0, min(1.0, float(w)))
    h = max(0.0, min(1.0, float(h)))
    cx = max(w / 2.0, min(1.0 - w / 2.0, float(cx)))
    cy = max(h / 2.0, min(1.0 - h / 2.0, float(cy)))
    return [cx, cy, w, h]


# =====================================================================
# 1. Window Computation & Box Projection / Unprojection
# =====================================================================

def compute_static_crop_window(
    width: int,
    height: int,
    horizontal_range: Sequence[float] = (0.0, 100.0),
    vertical_range: Sequence[float] = (0.0, 100.0),
) -> CropWindowPx:
    """Convert percentage ranges [0..100] into a valid integer pixel window (x1, y1, x2, y2)."""
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid image dimensions: {width}x{height}")

    hr = _sanitize_pct_range(horizontal_range)
    vr = _sanitize_pct_range(vertical_range)

    x1 = int(math.floor((hr[0] / 100.0) * width))
    x2 = int(math.ceil((hr[1] / 100.0) * width))
    y1 = int(math.floor((vr[0] / 100.0) * height))
    y2 = int(math.ceil((vr[1] / 100.0) * height))

    x1 = max(0, min(width - 1, x1))
    y1 = max(0, min(height - 1, y1))
    x2 = max(x1 + 1, min(width, x2))
    y2 = max(y1 + 1, min(height, y2))
    return (x1, y1, x2, y2)


def _compute_axis_tile_spans(length: int, count: int, overlap_ratio: float) -> List[Tuple[int, int]]:
    """
    Compute `count` evenly spaced [start, end] pixel intervals across `length`
    with `overlap_ratio` (0.0..0.5) relative to tile size.
    Every tile covers the exact full axis [0, length] without out-of-bounds padding.
    """
    if count <= 1 or length <= 1:
        return [(0, max(1, length))]

    overlap_ratio = max(0.0, min(0.5, float(overlap_ratio)))
    denom = count - (count - 1) * overlap_ratio
    tile_len = max(2, min(length, int(math.ceil(length / denom))))

    if tile_len >= length:
        return [(0, length)]

    spans: List[Tuple[int, int]] = []
    max_start = length - tile_len
    for i in range(count):
        start = int(round((i * max_start) / (count - 1)))
        end = min(length, start + tile_len)
        start = max(0, end - tile_len)
        spans.append((start, end))
    return spans


def compute_tile_windows(
    width: int,
    height: int,
    rows: int = 2,
    cols: int = 2,
    overlap_percent: float = 10.0,
    parent_offset: Tuple[int, int] = (0, 0),
) -> List[Tuple[int, int, CropWindowPx]]:
    """
    Return [(row_idx, col_idx, (x1, y1, x2, y2)), ...] in parent full-frame coordinates.
    `width` and `height` are the dimensions of the region being tiled, offset by `parent_offset`.
    """
    rows = max(1, min(8, int(rows)))
    cols = max(1, min(8, int(cols)))
    ov = max(0.0, min(50.0, float(overlap_percent))) / 100.0
    ox, oy = int(parent_offset[0]), int(parent_offset[1])

    x_spans = _compute_axis_tile_spans(width, cols, ov)
    y_spans = _compute_axis_tile_spans(height, rows, ov)

    windows: List[Tuple[int, int, CropWindowPx]] = []
    for r_idx, (ys, ye) in enumerate(y_spans):
        for c_idx, (xs, xe) in enumerate(x_spans):
            windows.append((r_idx, c_idx, (ox + xs, oy + ys, ox + xe, oy + ye)))
    return windows


def crop_image_and_boxes(
    img: np.ndarray,
    boxes: Sequence[BoxItem],
    window_px: CropWindowPx,
    min_visibility: float = 0.20,
    min_box_px: float = 4.0,
) -> Tuple[np.ndarray, List[BoxItem]]:
    """
    Slice `img` to `window_px = (wx1, wy1, wx2, wy2)` (relative to `img`) and
    project normalized `boxes` into the cropped coordinate frame, filtering clipped slivers.
    """
    h_img, w_img = img.shape[:2]
    wx1, wy1, wx2, wy2 = window_px
    wx1 = max(0, min(w_img - 1, int(wx1)))
    wy1 = max(0, min(h_img - 1, int(wy1)))
    wx2 = max(wx1 + 1, min(w_img, int(wx2)))
    wy2 = max(wy1 + 1, min(h_img, int(wy2)))

    crop_w = wx2 - wx1
    crop_h = wy2 - wy1
    cropped_img = np.ascontiguousarray(img[wy1:wy2, wx1:wx2])

    out_boxes: List[BoxItem] = []
    for cls_id, (ncx, ncy, nw, nh) in boxes:
        bw = float(nw) * w_img
        bh = float(nh) * h_img
        if bw <= 0.0 or bh <= 0.0:
            continue

        bx1 = (float(ncx) * w_img) - (bw / 2.0)
        by1 = (float(ncy) * h_img) - (bh / 2.0)
        bx2 = bx1 + bw
        by2 = by1 + bh
        orig_area = max(1e-6, bw * bh)

        ix1 = max(float(wx1), bx1)
        iy1 = max(float(wy1), by1)
        ix2 = min(float(wx2), bx2)
        iy2 = min(float(wy2), by2)

        iw = ix2 - ix1
        ih = iy2 - iy1
        if iw < min_box_px or ih < min_box_px:
            continue

        vis_ratio = (iw * ih) / orig_area
        if vis_ratio < min_visibility:
            continue

        new_ncx = (((ix1 + ix2) / 2.0) - wx1) / crop_w
        new_ncy = (((iy1 + iy2) / 2.0) - wy1) / crop_h
        new_nw = iw / crop_w
        new_nh = ih / crop_h
        out_boxes.append((cls_id, _clamp_xywhn(new_ncx, new_ncy, new_nw, new_nh)))

    return cropped_img, out_boxes


def unproject_xywhn_from_window(
    xywhn: Sequence[float],
    window_px: CropWindowPx,
    full_width: int,
    full_height: int,
) -> List[float]:
    """
    Map a normalized `[cx, cy, w, h]` predicted inside `window_px = (wx1, wy1, wx2, wy2)`
    back to normalized `[cx, cy, w, h]` on the full `(full_width, full_height)` frame.
    """
    if full_width <= 0 or full_height <= 0:
        raise ValueError(f"Invalid full frame dimensions: {full_width}x{full_height}")

    wx1, wy1, wx2, wy2 = window_px
    win_w = max(1.0, float(wx2 - wx1))
    win_h = max(1.0, float(wy2 - wy1))

    ncx, ncy, nw, nh = [float(v) for v in xywhn]
    abs_cx = wx1 + ncx * win_w
    abs_cy = wy1 + ncy * win_h
    abs_w = nw * win_w
    abs_h = nh * win_h

    x1 = max(0.0, min(float(full_width), abs_cx - abs_w / 2.0))
    y1 = max(0.0, min(float(full_height), abs_cy - abs_h / 2.0))
    x2 = max(x1, min(float(full_width), abs_cx + abs_w / 2.0))
    y2 = max(y1, min(float(full_height), abs_cy + abs_h / 2.0))

    full_ncx = ((x1 + x2) / 2.0) / full_width
    full_ncy = ((y1 + y2) / 2.0) / full_height
    full_nw = (x2 - x1) / full_width
    full_nh = (y2 - y1) / full_height
    return _clamp_xywhn(full_ncx, full_ncy, full_nw, full_nh)


def compute_inference_windows(
    full_width: int,
    full_height: int,
    preprocess_config: Optional[Dict[str, Any]],
) -> List[CropWindowPx]:
    """
    Compute the exact list of pixel windows `(x1, y1, x2, y2)` in full-frame coordinates
    that an image should be sliced into during Preprocess-Aware Auto-Predict.
    """
    cfg = sanitize_preprocess_config(preprocess_config)
    if not cfg.get('enabled', False) or is_isolate_objects_active(cfg):
        return [(0, 0, full_width, full_height)]

    if is_static_crop_active(cfg):
        sc = cfg['static_crop']
        bx1, by1, bx2, by2 = compute_static_crop_window(
            full_width,
            full_height,
            horizontal_range=sc['horizontal_range'],
            vertical_range=sc['vertical_range'],
        )
    else:
        bx1, by1, bx2, by2 = (0, 0, full_width, full_height)

    if is_tile_active(cfg):
        t = cfg['tile']
        tiled = compute_tile_windows(
            bx2 - bx1,
            by2 - by1,
            rows=t['rows'],
            cols=t['cols'],
            overlap_percent=t['overlap_percent'],
            parent_offset=(bx1, by1),
        )
        return [win for _, _, win in tiled]

    return [(bx1, by1, bx2, by2)]


# =====================================================================
# 2. High-Level Preprocessing Pipelines (Detection & Isolate Objects)
# =====================================================================

def generate_detection_patches(
    img: np.ndarray,
    boxes: Sequence[BoxItem],
    preprocess_config: Optional[Dict[str, Any]] = None,
    rng: Optional[random.Random] = None,
    keep_all_for_preview: bool = False,
) -> List[DetectionPatch]:
    """
    Execute Detection Preprocessing (Static Crop -> Tile) on a single frame.
    Returns a list of `DetectionPatch` items ready to be saved or passed into Augmentation.
    """
    cfg = sanitize_preprocess_config(preprocess_config)
    h_orig, w_orig = img.shape[:2]
    r = rng or random

    cur_img = img
    cur_boxes: List[BoxItem] = [(cls_id, list(xywhn)) for cls_id, xywhn in boxes]
    base_win: CropWindowPx = (0, 0, w_orig, h_orig)
    crop_suffix = ''

    # Step 1: Static Crop
    if is_static_crop_active(cfg):
        sc = cfg['static_crop']
        base_win = compute_static_crop_window(
            w_orig,
            h_orig,
            horizontal_range=sc['horizontal_range'],
            vertical_range=sc['vertical_range'],
        )
        cur_img, cur_boxes = crop_image_and_boxes(
            img,
            cur_boxes,
            base_win,
            min_visibility=cfg['min_visibility'],
            min_box_px=cfg['min_box_px'],
        )
        crop_suffix = '_crop'

    # Step 2: Tile (Grid Slicing)
    if is_tile_active(cfg):
        t = cfg['tile']
        cur_h, cur_w = cur_img.shape[:2]
        local_tiles = compute_tile_windows(
            cur_w,
            cur_h,
            rows=t['rows'],
            cols=t['cols'],
            overlap_percent=t['overlap_percent'],
            parent_offset=(0, 0),
        )
        keep_empty = float(t['keep_empty_ratio'])
        patches: List[DetectionPatch] = []

        for r_idx, c_idx, local_win in local_tiles:
            tile_img, tile_boxes = crop_image_and_boxes(
                cur_img,
                cur_boxes,
                local_win,
                min_visibility=cfg['min_visibility'],
                min_box_px=cfg['min_box_px'],
            )
            if not tile_boxes and not keep_all_for_preview:
                if keep_empty <= 0.0 or r.random() >= keep_empty:
                    continue

            lx1, ly1, lx2, ly2 = local_win
            global_win: CropWindowPx = (
                base_win[0] + lx1,
                base_win[1] + ly1,
                base_win[0] + lx2,
                base_win[1] + ly2,
            )
            patches.append(DetectionPatch(
                suffix=f"_r{r_idx}c{c_idx}",
                image=tile_img,
                boxes=tile_boxes,
                window_px=global_win,
                base_size_px=(w_orig, h_orig),
            ))
        return patches

    # Non-tiled output (Original or Static Crop)
    if not cur_boxes and not keep_all_for_preview:
        return []

    return [DetectionPatch(
        suffix=crop_suffix,
        image=cur_img,
        boxes=cur_boxes,
        window_px=base_win,
        base_size_px=(w_orig, h_orig),
    )]


def isolate_objects_from_frame(
    img: np.ndarray,
    boxes: Sequence[BoxItem],
    preprocess_config: Optional[Dict[str, Any]] = None,
) -> List[IsolatedObjectSample]:
    """
    Execute Isolate Objects preprocessing (Detection -> Classification crops).
    If Static Crop is also enabled, applies Static Crop first so objects outside the ROI are ignored.
    """
    cfg = sanitize_preprocess_config(preprocess_config)
    h_orig, w_orig = img.shape[:2]

    cur_img = img
    cur_boxes: List[BoxItem] = [(cls_id, list(xywhn)) for cls_id, xywhn in boxes]
    ox, oy = 0, 0

    if is_static_crop_active(cfg):
        sc = cfg['static_crop']
        win = compute_static_crop_window(
            w_orig,
            h_orig,
            horizontal_range=sc['horizontal_range'],
            vertical_range=sc['vertical_range'],
        )
        cur_img, cur_boxes = crop_image_and_boxes(
            img,
            cur_boxes,
            win,
            min_visibility=cfg['min_visibility'],
            min_box_px=cfg['min_box_px'],
        )
        ox, oy = win[0], win[1]

    iso = cfg['isolate_objects']
    pad_ratio = float(iso['padding_percent']) / 100.0
    square_crop = bool(iso['square_crop'])
    min_crop_px = int(iso['min_crop_px'])

    cur_h, cur_w = cur_img.shape[:2]
    samples: List[IsolatedObjectSample] = []

    for idx, (label, (ncx, ncy, nw, nh)) in enumerate(cur_boxes, start=1):
        bw = float(nw) * cur_w
        bh = float(nh) * cur_h
        if bw <= 0.0 or bh <= 0.0:
            continue

        cx_px = float(ncx) * cur_w
        cy_px = float(ncy) * cur_h

        target_w = bw * (1.0 + 2.0 * pad_ratio)
        target_h = bh * (1.0 + 2.0 * pad_ratio)
        if square_crop:
            side = max(target_w, target_h)
            target_w = side
            target_h = side

        x1 = int(math.floor(cx_px - target_w / 2.0))
        y1 = int(math.floor(cy_px - target_h / 2.0))
        x2 = int(math.ceil(cx_px + target_w / 2.0))
        y2 = int(math.ceil(cy_px + target_h / 2.0))

        # Clamp within cur_img bounds
        x1 = max(0, min(cur_w - 1, x1))
        y1 = max(0, min(cur_h - 1, y1))
        x2 = max(x1 + 1, min(cur_w, x2))
        y2 = max(y1 + 1, min(cur_h, y2))

        if (x2 - x1) < min_crop_px or (y2 - y1) < min_crop_px:
            continue

        crop = np.ascontiguousarray(cur_img[y1:y2, x1:x2])
        samples.append(IsolatedObjectSample(
            suffix=f"_obj{idx}",
            image=crop,
            label=label,
            window_px=(ox + x1, oy + y1, ox + x2, oy + y2),
            base_size_px=(w_orig, h_orig),
        ))

    return samples
