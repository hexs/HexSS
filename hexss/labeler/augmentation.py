from __future__ import annotations

import copy
import math
import random
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

# (class_id_or_label, [cx, cy, w, h]) where coordinates are normalized in [0.0, 1.0]
BoxItem = Tuple[Any, List[float]]

DEFAULT_AUG_CONFIG: Dict[str, Any] = {
    'enabled': False,
    'outputs_per_example': 2,          # จำนวนภาพสุ่มเพิ่มต่อ 1 ภาพต้นฉบับในชุด train
    'border_value': [114, 114, 114],   # สีพื้นหลังขอบภาพเวลาหมุน/เฉือน (BGR เทามาตรฐาน YOLO)
    'min_visibility': 0.20,            # สัดส่วนพื้นที่กรอบขั้นต่ำที่ต้องเหลืออยู่ในภาพหลังตัดขอบ
    'min_box_px': 4.0,                 # ขนาดกว้าง/สูงขั้นต่ำของกรอบ (พิกเซล) หลังตัดขอบ

    'flip': {
        'horizontal': False,
        'vertical': False,
    },
    'rotate90': {
        'clockwise': False,
        'counter_clockwise': False,
        'upside_down': False,
    },
    'rotation': {
        'deg': 0.0,         # 0° - 45° (สุ่มในช่วง [-deg, +deg])
    },
    'shear': {
        'horizontal': 0.0,  # 0° - 45° (สุ่มในช่วง [-horizontal, +horizontal])
        'vertical': 0.0,    # 0° - 45° (สุ่มในช่วง [-vertical, +vertical])
    },
    'saturation': {
        'percent': 0.0,     # 0% - 99%
    },
    'exposure': {
        'percent': 0.0,     # 0% - 99%
    },
    'brightness': {
        'percent': 0.0,     # 0% - 99%
        'brighten': True,
        'darken': True,
    },
    'hue': {
        'deg': 0.0,         # 0° - 180° (สุ่มในช่วง [-deg, +deg])
    },
}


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


def sanitize_aug_config(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate, clamp, and merge user-provided augmentation config with defaults."""
    cfg = copy.deepcopy(DEFAULT_AUG_CONFIG)
    if not isinstance(raw, dict):
        return cfg

    cfg['enabled'] = bool(raw.get('enabled', False))
    cfg['outputs_per_example'] = _safe_int(raw.get('outputs_per_example'), 2, 0, 20)
    cfg['min_visibility'] = _safe_float(raw.get('min_visibility'), 0.20, 0.01, 1.0)
    cfg['min_box_px'] = _safe_float(raw.get('min_box_px'), 4.0, 1.0, 10000.0)

    bv = raw.get('border_value')
    if isinstance(bv, (list, tuple)) and len(bv) == 3:
        cfg['border_value'] = [_safe_int(c, 114, 0, 255) for c in bv]

    flip = raw.get('flip')
    if isinstance(flip, dict):
        cfg['flip']['horizontal'] = bool(flip.get('horizontal', False))
        cfg['flip']['vertical'] = bool(flip.get('vertical', False))

    r90 = raw.get('rotate90')
    if isinstance(r90, dict):
        cfg['rotate90']['clockwise'] = bool(r90.get('clockwise', False))
        cfg['rotate90']['counter_clockwise'] = bool(r90.get('counter_clockwise', False))
        cfg['rotate90']['upside_down'] = bool(r90.get('upside_down', False))

    rot = raw.get('rotation')
    if isinstance(rot, dict):
        cfg['rotation']['deg'] = _safe_float(rot.get('deg'), 0.0, 0.0, 45.0)
    elif isinstance(rot, (int, float)):
        cfg['rotation']['deg'] = _safe_float(rot, 0.0, 0.0, 45.0)

    shear = raw.get('shear')
    if isinstance(shear, dict):
        cfg['shear']['horizontal'] = _safe_float(shear.get('horizontal'), 0.0, 0.0, 45.0)
        cfg['shear']['vertical'] = _safe_float(shear.get('vertical'), 0.0, 0.0, 45.0)

    sat = raw.get('saturation')
    if isinstance(sat, dict):
        cfg['saturation']['percent'] = _safe_float(sat.get('percent'), 0.0, 0.0, 99.0)
    elif isinstance(sat, (int, float)):
        cfg['saturation']['percent'] = _safe_float(sat, 0.0, 0.0, 99.0)

    exp = raw.get('exposure')
    if isinstance(exp, dict):
        cfg['exposure']['percent'] = _safe_float(exp.get('percent'), 0.0, 0.0, 99.0)
    elif isinstance(exp, (int, float)):
        cfg['exposure']['percent'] = _safe_float(exp, 0.0, 0.0, 99.0)

    bri = raw.get('brightness')
    if isinstance(bri, dict):
        cfg['brightness']['percent'] = _safe_float(bri.get('percent'), 0.0, 0.0, 99.0)
        cfg['brightness']['brighten'] = bool(bri.get('brighten', True))
        cfg['brightness']['darken'] = bool(bri.get('darken', True))
    elif isinstance(bri, (int, float)):
        cfg['brightness']['percent'] = _safe_float(bri, 0.0, 0.0, 99.0)

    hue = raw.get('hue')
    if isinstance(hue, dict):
        cfg['hue']['deg'] = _safe_float(hue.get('deg'), 0.0, 0.0, 180.0)
    elif isinstance(hue, (int, float)):
        cfg['hue']['deg'] = _safe_float(hue, 0.0, 0.0, 180.0)

    return cfg


def has_any_active_transform(cfg: Dict[str, Any]) -> bool:
    """Return True if augmentation is enabled and at least one transform has an active range/option."""
    if not cfg.get('enabled', False) or cfg.get('outputs_per_example', 0) <= 0:
        return False
    if cfg['flip']['horizontal'] or cfg['flip']['vertical']:
        return True
    if any(cfg['rotate90'].values()):
        return True
    if cfg['rotation']['deg'] > 0:
        return True
    if cfg['shear']['horizontal'] > 0 or cfg['shear']['vertical'] > 0:
        return True
    if cfg['saturation']['percent'] > 0 or cfg['exposure']['percent'] > 0 or cfg['hue']['deg'] > 0:
        return True
    if cfg['brightness']['percent'] > 0 and (cfg['brightness']['brighten'] or cfg['brightness']['darken']):
        return True
    return False


def _clamp_xywhn(cx: float, cy: float, w: float, h: float) -> List[float]:
    w = max(0.0, min(1.0, float(w)))
    h = max(0.0, min(1.0, float(h)))
    cx = max(w / 2.0, min(1.0 - w / 2.0, float(cx)))
    cy = max(h / 2.0, min(1.0 - h / 2.0, float(cy)))
    return [cx, cy, w, h]


# =====================================================================
# 1. Discrete Lossless Geometry (Flip & 90° Rotate)
# =====================================================================

def apply_flip(
    img: np.ndarray,
    boxes: Sequence[BoxItem],
    hflip: bool = False,
    vflip: bool = False,
) -> Tuple[np.ndarray, List[BoxItem]]:
    """Apply lossless horizontal and/or vertical flip to image and normalized boxes."""
    if not hflip and not vflip:
        return img, [(cls_id, list(xywhn)) for cls_id, xywhn in boxes]

    if hflip and vflip:
        out_img = cv2.flip(img, -1)
    elif hflip:
        out_img = cv2.flip(img, 1)
    else:
        out_img = cv2.flip(img, 0)

    out_boxes: List[BoxItem] = []
    for cls_id, (cx, cy, w, h) in boxes:
        if hflip:
            cx = 1.0 - cx
        if vflip:
            cy = 1.0 - cy
        out_boxes.append((cls_id, _clamp_xywhn(cx, cy, w, h)))

    return out_img, out_boxes


def apply_rotate90(
    img: np.ndarray,
    boxes: Sequence[BoxItem],
    mode: Optional[str],
) -> Tuple[np.ndarray, List[BoxItem]]:
    """
    Apply lossless 90-degree rotation to image and normalized boxes.
    mode: None | 'none' | 'cw' | 'ccw' | '180'
    """
    if not mode or mode == 'none':
        return img, [(cls_id, list(xywhn)) for cls_id, xywhn in boxes]

    out_boxes: List[BoxItem] = []
    if mode == 'cw':
        out_img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
        for cls_id, (cx, cy, w, h) in boxes:
            out_boxes.append((cls_id, _clamp_xywhn(1.0 - cy, cx, h, w)))
    elif mode == 'ccw':
        out_img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
        for cls_id, (cx, cy, w, h) in boxes:
            out_boxes.append((cls_id, _clamp_xywhn(cy, 1.0 - cx, h, w)))
    elif mode in ('180', 'upside_down'):
        out_img = cv2.rotate(img, cv2.ROTATE_180)
        for cls_id, (cx, cy, w, h) in boxes:
            out_boxes.append((cls_id, _clamp_xywhn(1.0 - cx, 1.0 - cy, w, h)))
    else:
        raise ValueError(f"Unsupported rotate90 mode: {mode!r}")

    return out_img, out_boxes


# =====================================================================
# 2. Continuous Affine Geometry (Combined Rotation + Shear)
# =====================================================================

def build_centered_affine_matrix(
    width: int,
    height: int,
    angle_deg: float = 0.0,
    shear_x_deg: float = 0.0,
    shear_y_deg: float = 0.0,
) -> np.ndarray:
    """
    Build a single 2x3 affine matrix combining centered rotation and centered shear.
    Performing a single warpAffine avoids double interpolation blur and double border clipping.
    """
    cx = (width - 1) / 2.0
    cy = (height - 1) / 2.0

    t_to_origin = np.array([
        [1.0, 0.0, -cx],
        [0.0, 1.0, -cy],
        [0.0, 0.0, 1.0],
    ], dtype=np.float64)

    sx = math.tan(math.radians(shear_x_deg))
    sy = math.tan(math.radians(shear_y_deg))
    shear_mat = np.array([
        [1.0, sx, 0.0],
        [sy, 1.0, 0.0],
        [0.0, 0.0, 1.0],
    ], dtype=np.float64)

    # Matches cv2.getRotationMatrix2D convention (positive angle = counter-clockwise)
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    rot_mat = np.array([
        [cos_a, sin_a, 0.0],
        [-sin_a, cos_a, 0.0],
        [0.0, 0.0, 1.0],
    ], dtype=np.float64)

    t_back = np.array([
        [1.0, 0.0, cx],
        [0.0, 1.0, cy],
        [0.0, 0.0, 1.0],
    ], dtype=np.float64)

    combined_3x3 = t_back @ rot_mat @ shear_mat @ t_to_origin
    return combined_3x3[:2, :]


def apply_affine_and_boxes(
    img: np.ndarray,
    boxes: Sequence[BoxItem],
    angle_deg: float = 0.0,
    shear_x_deg: float = 0.0,
    shear_y_deg: float = 0.0,
    border_value: Tuple[int, int, int] = (114, 114, 114),
    min_visibility: float = 0.20,
    min_box_px: float = 4.0,
) -> Tuple[np.ndarray, List[BoxItem]]:
    """
    Warp image with combined rotation + shear and recompute axis-aligned enclosing boxes
    from the 4 transformed corners of each original box, clipping to image bounds.
    """
    if abs(angle_deg) < 1e-6 and abs(shear_x_deg) < 1e-6 and abs(shear_y_deg) < 1e-6:
        return img, [(cls_id, list(xywhn)) for cls_id, xywhn in boxes]

    h_img, w_img = img.shape[:2]
    mat_2x3 = build_centered_affine_matrix(
        w_img, h_img,
        angle_deg=angle_deg,
        shear_x_deg=shear_x_deg,
        shear_y_deg=shear_y_deg,
    )

    warped = cv2.warpAffine(
        img,
        mat_2x3,
        (w_img, h_img),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(int(border_value[0]), int(border_value[1]), int(border_value[2])),
    )

    out_boxes: List[BoxItem] = []
    for cls_id, (ncx, ncy, nw, nh) in boxes:
        bw = nw * w_img
        bh = nh * h_img
        if bw <= 0.0 or bh <= 0.0:
            continue

        x1 = (ncx * w_img) - (bw / 2.0)
        y1 = (ncy * h_img) - (bh / 2.0)
        x2 = x1 + bw
        y2 = y1 + bh

        # Transform all 4 corners: shape (4, 3) @ (3, 2) -> (4, 2)
        corners = np.array([
            [x1, y1, 1.0],
            [x2, y1, 1.0],
            [x2, y2, 1.0],
            [x1, y2, 1.0],
        ], dtype=np.float64)
        transformed = corners @ mat_2x3.T

        raw_xmin = float(transformed[:, 0].min())
        raw_xmax = float(transformed[:, 0].max())
        raw_ymin = float(transformed[:, 1].min())
        raw_ymax = float(transformed[:, 1].max())
        unclipped_area = max(1e-6, (raw_xmax - raw_xmin) * (raw_ymax - raw_ymin))

        xmin = max(0.0, min(float(w_img), raw_xmin))
        xmax = max(0.0, min(float(w_img), raw_xmax))
        ymin = max(0.0, min(float(h_img), raw_ymin))
        ymax = max(0.0, min(float(h_img), raw_ymax))

        new_w_px = xmax - xmin
        new_h_px = ymax - ymin
        if new_w_px < min_box_px or new_h_px < min_box_px:
            continue

        clipped_area = new_w_px * new_h_px
        if (clipped_area / unclipped_area) < min_visibility:
            continue

        new_ncx = ((xmin + xmax) / 2.0) / w_img
        new_ncy = ((ymin + ymax) / 2.0) / h_img
        new_nw = new_w_px / w_img
        new_nh = new_h_px / h_img
        out_boxes.append((cls_id, _clamp_xywhn(new_ncx, new_ncy, new_nw, new_nh)))

    return warped, out_boxes


# =====================================================================
# 3. Photometric / Color Adjustments (Boxes Unchanged)
# =====================================================================

def apply_photometric(
    img: np.ndarray,
    hue_shift_deg: float = 0.0,
    sat_scale: float = 1.0,
    exposure_stops: float = 0.0,
    brightness_delta: float = 0.0,
) -> np.ndarray:
    """
    Apply Hue, Saturation, Exposure, and Brightness adjustments to a BGR uint8 image.
    - hue_shift_deg: shift in standard degrees [-180, +180]
    - sat_scale: saturation multiplier (e.g. 0.01 to 1.99)
    - exposure_stops: EV stops; scales pixel intensity multiplicatively by 2**exposure_stops
    - brightness_delta: additive offset in [-255, +255]
    """
    out = img

    if abs(hue_shift_deg) > 1e-6 or abs(sat_scale - 1.0) > 1e-6:
        hsv = cv2.cvtColor(out, cv2.COLOR_BGR2HSV).astype(np.float32)
        if abs(hue_shift_deg) > 1e-6:
            # OpenCV uint8 Hue is in [0, 180), where 1 unit = 2 degrees
            hsv[:, :, 0] = (hsv[:, :, 0] + (hue_shift_deg / 2.0)) % 180.0
        if abs(sat_scale - 1.0) > 1e-6:
            hsv[:, :, 1] = np.clip(hsv[:, :, 1] * sat_scale, 0.0, 255.0)
        out = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    if abs(exposure_stops) > 1e-6 or abs(brightness_delta) > 1e-6:
        gain = math.pow(2.0, exposure_stops) if abs(exposure_stops) > 1e-6 else 1.0
        out = np.clip(out.astype(np.float32) * gain + brightness_delta, 0.0, 255.0).astype(np.uint8)

    return out


# =====================================================================
# 4. Random Sampling & End-to-End Variant Generation
# =====================================================================

def sample_random_params(cfg: Dict[str, Any], rng: Optional[random.Random] = None) -> Dict[str, Any]:
    """Sample one concrete set of transformation parameters from a sanitized config."""
    r = rng or random

    hflip = bool(cfg['flip']['horizontal'] and r.random() < 0.5)
    vflip = bool(cfg['flip']['vertical'] and r.random() < 0.5)

    rot90_choices = ['none']
    if cfg['rotate90']['clockwise']:
        rot90_choices.append('cw')
    if cfg['rotate90']['counter_clockwise']:
        rot90_choices.append('ccw')
    if cfg['rotate90']['upside_down']:
        rot90_choices.append('180')
    rot90_mode = r.choice(rot90_choices)

    max_rot = cfg['rotation']['deg']
    angle_deg = r.uniform(-max_rot, max_rot) if max_rot > 0 else 0.0

    max_shx = cfg['shear']['horizontal']
    max_shy = cfg['shear']['vertical']
    shear_x_deg = r.uniform(-max_shx, max_shx) if max_shx > 0 else 0.0
    shear_y_deg = r.uniform(-max_shy, max_shy) if max_shy > 0 else 0.0

    sat_pct = cfg['saturation']['percent'] / 100.0
    sat_scale = r.uniform(1.0 - sat_pct, 1.0 + sat_pct) if sat_pct > 0 else 1.0

    exp_pct = cfg['exposure']['percent'] / 100.0
    max_ev = exp_pct * 1.5  # At 99%, ~[-1.485, +1.485] EV (~0.36x to ~2.80x gain)
    exposure_stops = r.uniform(-max_ev, max_ev) if exp_pct > 0 else 0.0

    bri_pct = cfg['brightness']['percent'] / 100.0
    brighten = cfg['brightness']['brighten']
    darken = cfg['brightness']['darken']
    brightness_delta = 0.0
    if bri_pct > 0 and (brighten or darken):
        max_delta = bri_pct * 255.0
        if brighten and darken:
            brightness_delta = r.uniform(-max_delta, max_delta)
        elif brighten:
            brightness_delta = r.uniform(0.0, max_delta)
        elif darken:
            brightness_delta = r.uniform(-max_delta, 0.0)

    max_hue = cfg['hue']['deg']
    hue_shift_deg = r.uniform(-max_hue, max_hue) if max_hue > 0 else 0.0

    return {
        'hflip': hflip,
        'vflip': vflip,
        'rot90_mode': rot90_mode,
        'angle_deg': angle_deg,
        'shear_x_deg': shear_x_deg,
        'shear_y_deg': shear_y_deg,
        'sat_scale': sat_scale,
        'exposure_stops': exposure_stops,
        'brightness_delta': brightness_delta,
        'hue_shift_deg': hue_shift_deg,
    }


def apply_sampled_params(
    img: np.ndarray,
    boxes: Sequence[BoxItem],
    sampled: Dict[str, Any],
    border_value: Sequence[int] = (114, 114, 114),
    min_visibility: float = 0.20,
    min_box_px: float = 4.0,
) -> Tuple[np.ndarray, List[BoxItem]]:
    """Execute the 3-stage augmentation pipeline for one sampled parameter set."""
    # Stage 1: Discrete Geometry
    cur_img, cur_boxes = apply_flip(
        img, boxes,
        hflip=sampled.get('hflip', False),
        vflip=sampled.get('vflip', False),
    )
    cur_img, cur_boxes = apply_rotate90(
        cur_img, cur_boxes,
        mode=sampled.get('rot90_mode', 'none'),
    )

    # Stage 2: Combined Continuous Affine Geometry
    cur_img, cur_boxes = apply_affine_and_boxes(
        cur_img,
        cur_boxes,
        angle_deg=sampled.get('angle_deg', 0.0),
        shear_x_deg=sampled.get('shear_x_deg', 0.0),
        shear_y_deg=sampled.get('shear_y_deg', 0.0),
        border_value=(int(border_value[0]), int(border_value[1]), int(border_value[2])),
        min_visibility=min_visibility,
        min_box_px=min_box_px,
    )

    # Stage 3: Photometric Adjustments (boxes unaffected)
    cur_img = apply_photometric(
        cur_img,
        hue_shift_deg=sampled.get('hue_shift_deg', 0.0),
        sat_scale=sampled.get('sat_scale', 1.0),
        exposure_stops=sampled.get('exposure_stops', 0.0),
        brightness_delta=sampled.get('brightness_delta', 0.0),
    )

    return cur_img, cur_boxes


def generate_augmented_samples(
    img: np.ndarray,
    boxes: Sequence[BoxItem],
    aug_config: Optional[Dict[str, Any]],
    rng: Optional[random.Random] = None,
    require_boxes: bool = True,
) -> List[Tuple[np.ndarray, List[BoxItem]]]:
    """
    Generate `outputs_per_example` augmented (image, boxes) variants from an original frame.
    Automatically skips any variant whose boxes were all clipped out of frame when `require_boxes=True`.
    """
    cfg = sanitize_aug_config(aug_config)
    if not has_any_active_transform(cfg):
        return []

    r = rng or random
    count = cfg['outputs_per_example']
    results: List[Tuple[np.ndarray, List[BoxItem]]] = []

    for _ in range(count):
        sampled = sample_random_params(cfg, rng=r)
        aug_img, aug_boxes = apply_sampled_params(
            img,
            boxes,
            sampled,
            border_value=cfg['border_value'],
            min_visibility=cfg['min_visibility'],
            min_box_px=cfg['min_box_px'],
        )
        if aug_boxes or not require_boxes:
            results.append((aug_img, aug_boxes))

    return results
