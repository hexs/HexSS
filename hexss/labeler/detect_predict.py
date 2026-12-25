import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from hexss.labeler.media_dataset import MediaDataset
import numpy as np
from typing import Sequence, Tuple
from hexss.labeler.preprocessing import (
    compute_inference_windows,
    sanitize_preprocess_config,
    unproject_xywhn_from_window,
)
from hexss.json import json_dump, json_load

DETECTION_SCHEMA_VERSION = 2
LEGACY_MODEL_KEY = 'legacy/unknown'
MIN_PREDICT_CONF = 0.05
_DETECTION_FILE_LOCK = threading.RLock()

STANDARD_MODELS = [
    'yolo11n.pt',
    'yolo11s.pt',
    'yolo11m.pt',
    'yolo11l.pt',
    'yolo11x.pt',
]

STANDARD_CLS_MODELS = [
    'yolo11n-cls.pt',
    'yolo11s-cls.pt',
    'yolo11m-cls.pt',
    'yolo11l-cls.pt',
    'yolo11x-cls.pt',
]


def get_predict_device():
    """Return GPU index 0 when CUDA is available, otherwise 'cpu'."""
    try:
        import torch
        if torch.cuda.is_available():
            return 0
    except Exception:
        pass
    return 'cpu'


def list_available_models(yolo_dir: Path) -> List[str]:
    """List trained .pt weights under yolo_dir followed by standard YOLO11 models."""
    yolo_dir = Path(yolo_dir)
    trained: List[str] = []
    if yolo_dir.exists():
        resolved_root = yolo_dir.resolve()
        for pt in sorted(yolo_dir.glob('**/weights/*.pt')):
            if pt.is_file():
                try:
                    trained.append(pt.resolve().relative_to(resolved_root).as_posix())
                except ValueError:
                    continue
        # Prioritize best.pt before last.pt
        trained.sort(key=lambda p: (0 if p.endswith('best.pt') else 1, p))

    models = list(trained)
    for m in STANDARD_MODELS:
        if m not in models:
            models.append(m)
    return models


def resolve_model_path(model_name: str, yolo_dir: Path) -> str:
    """Validate and resolve a model name to either a standard weight or a .pt inside yolo_dir."""
    if not model_name or not isinstance(model_name, str):
        raise ValueError("Model name is required")
    cleaned = model_name.strip()
    yolo_resolved = Path(yolo_dir).resolve()
    if cleaned in STANDARD_MODELS or cleaned in STANDARD_CLS_MODELS:
        yolo_resolved.mkdir(parents=True, exist_ok=True)
        return str(yolo_resolved / cleaned)

    candidate = (yolo_resolved / cleaned).resolve()
    if not candidate.is_relative_to(yolo_resolved):
        raise ValueError(f"Invalid model path: {model_name!r}")
    if candidate.suffix.lower() != '.pt' or not candidate.is_file():
        raise FileNotFoundError(f"Model file not found: {model_name}")
    return str(candidate)


def load_yolo_model(model_path: str, cache: Optional[dict] = None, lock: Optional[threading.Lock] = None):
    """Load and optionally cache a YOLO model instance by resolved path."""
    from ultralytics import YOLO

    if cache is not None and lock is not None:
        with lock:
            if model_path in cache:
                return cache[model_path]
            model = YOLO(model_path)
            cache[model_path] = model
            return model
    return YOLO(model_path)


def normalize_model_key(model_name: Optional[str]) -> str:
    """Normalize a model identifier into a consistent forward-slash dictionary key."""
    if not model_name or not isinstance(model_name, str):
        return LEGACY_MODEL_KEY
    cleaned = model_name.strip().replace('\\', '/')
    return cleaned or LEGACY_MODEL_KEY


def normalize_detection_payload(
        raw: Any,
        frame_key: str = '',
        active_model: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Normalize either a legacy v1 detection JSON or a v2 multi-model detection JSON
    into a unified v2 payload while keeping `result.boxes` populated for compatibility.
    """
    if not isinstance(raw, dict):
        return {
            'version': DETECTION_SCHEMA_VERSION,
            'frame_id': str(frame_key),
            'size': [0, 0],
            'latest_model': normalize_model_key(active_model) if active_model else None,
            'models': {},
            'names': [],
            'result': {'boxes': []},
        }

    frame_id = str(raw.get('frame_id') or frame_key or '')
    raw_size = raw.get('size')
    size = (
        [int(raw_size[0]), int(raw_size[1])]
        if isinstance(raw_size, (list, tuple)) and len(raw_size) >= 2
        else [0, 0]
    )

    models_out: Dict[str, Dict[str, Any]] = {}
    raw_models = raw.get('models')

    if isinstance(raw_models, dict):
        for m_key, entry in raw_models.items():
            if not isinstance(entry, dict):
                continue
            norm_key = normalize_model_key(entry.get('model') or str(m_key))
            raw_boxes = entry.get('boxes')
            if raw_boxes is None and isinstance(entry.get('result'), dict):
                raw_boxes = entry['result'].get('boxes', [])
            clean_boxes: List[Dict[str, Any]] = []
            for b in (raw_boxes or []):
                if not isinstance(b, dict) or 'xywhn' not in b:
                    continue
                b_copy = dict(b)
                b_copy['model'] = norm_key
                clean_boxes.append(b_copy)
            raw_names = entry.get('names', [])
            names_list = list(raw_names.values()) if isinstance(raw_names, dict) else list(raw_names or [])
            models_out[norm_key] = {
                'model': norm_key,
                'imgsz': int(entry.get('imgsz', 640)),
                'updated_at': str(entry.get('updated_at') or ''),
                'names': names_list,
                'boxes': clean_boxes,
            }
    elif isinstance(raw.get('result'), dict) or 'boxes' in raw:
        # Legacy v1 single-model format
        legacy_key = normalize_model_key(raw.get('model') or LEGACY_MODEL_KEY)
        raw_boxes = (
            raw['result'].get('boxes', [])
            if isinstance(raw.get('result'), dict)
            else raw.get('boxes', [])
        )
        clean_boxes = []
        for b in (raw_boxes or []):
            if not isinstance(b, dict) or 'xywhn' not in b:
                continue
            b_copy = dict(b)
            b_copy['model'] = legacy_key
            clean_boxes.append(b_copy)
        raw_names = raw.get('names', [])
        names_list = list(raw_names.values()) if isinstance(raw_names, dict) else list(raw_names or [])
        models_out[legacy_key] = {
            'model': legacy_key,
            'imgsz': int(raw.get('imgsz', 640)),
            'updated_at': str(raw.get('updated_at') or ''),
            'names': names_list,
            'boxes': clean_boxes,
        }

    chosen_model: Optional[str] = None
    if active_model:
        chosen_model = normalize_model_key(active_model)
    else:
        raw_latest = raw.get('latest_model') or raw.get('active_model')
        if raw_latest and normalize_model_key(raw_latest) in models_out:
            chosen_model = normalize_model_key(raw_latest)
        elif models_out:
            chosen_model = next(reversed(models_out.keys()))

    chosen_entry = models_out.get(chosen_model or '', {})
    compat_boxes = list(chosen_entry.get('boxes', []))
    compat_names = list(chosen_entry.get('names', []))

    return {
        'version': DETECTION_SCHEMA_VERSION,
        'frame_id': frame_id,
        'size': size,
        'latest_model': chosen_model,
        'models': models_out,
        'names': compat_names,
        'result': {
            'boxes': compat_boxes,
        },
    }


def _build_storage_dict(normalized: Dict[str, Any], latest_model: Optional[str] = None) -> Dict[str, Any]:
    """Build clean on-disk JSON dictionary without duplicating `names`/`result` or `version`."""
    models_map = normalized.get('models', {})
    latest = normalize_model_key(latest_model) if latest_model else normalized.get('latest_model')
    if latest not in models_map:
        latest = next(reversed(models_map.keys()), None)
    return {
        'frame_id': normalized.get('frame_id', ''),
        'size': normalized.get('size', [0, 0]),
        'latest_model': latest,
        'models': models_map,
    }


def resolve_model_export_metadata(model_path: str) -> Dict[str, Any]:
    """
    Inspect parent directories of a trained `.pt` checkpoint (up to 5 levels)
    to locate the exported dataset `config.json` (containing `task` and `preprocessing`).
    """
    p = Path(str(model_path))
    if not p.is_absolute():
        if not p.exists():
            return {}
        p = p.resolve()
    cur = p.parent
    for _ in range(5):
        cfg_file = cur / 'config.json'
        ds_dir = cur / 'datasets'
        if cfg_file.is_file() and ds_dir.is_dir():
            data = json_load(cfg_file, default={})
            return data if isinstance(data, dict) else {}
        if cur.parent == cur:
            break
        cur = cur.parent
    return {}


def _resolve_model_run_task(model_path: str) -> Optional[str]:
    """Read the trained task (`detect`, `classify`, etc.) from the run's `args.yaml` if present."""
    p = Path(str(model_path))
    if not p.is_absolute() and not p.exists():
        return None
    for candidate_dir in (p.parent.parent, p.parent):
        args_file = candidate_dir / 'args.yaml'
        if not args_file.is_file():
            continue
        try:
            import yaml
            data = yaml.safe_load(args_file.read_text(encoding='utf-8'))
            if isinstance(data, dict) and data.get('task'):
                return str(data['task']).strip().lower()
        except Exception:
            try:
                for line in args_file.read_text(encoding='utf-8').splitlines():
                    if line.startswith('task:'):
                        val = line.split(':', 1)[1].strip().strip('\'"')
                        if val:
                            return val.lower()
            except Exception:
                pass
    return None


def _box_iou_and_ios(a_xywhn: Sequence[float], b_xywhn: Sequence[float]) -> Tuple[float, float]:
    """Return (IoU, IoMinArea) between two normalized `[cx, cy, w, h]` boxes."""
    acx, acy, aw, ah = [float(v) for v in a_xywhn]
    bcx, bcy, bw, bh = [float(v) for v in b_xywhn]
    ax1, ay1, ax2, ay2 = acx - aw / 2.0, acy - ah / 2.0, acx + aw / 2.0, acy + ah / 2.0
    bx1, by1, bx2, by2 = bcx - bw / 2.0, bcy - bh / 2.0, bcx + bw / 2.0, bcy + bh / 2.0

    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0, 0.0

    area_a = max(1e-9, aw * ah)
    area_b = max(1e-9, bw * bh)
    union = max(1e-9, area_a + area_b - inter)
    return inter / union, inter / min(area_a, area_b)


def class_aware_nms(
    boxes: Sequence[Dict[str, Any]],
    iou_threshold: float = 0.45,
    contain_threshold: float = 0.80,
) -> List[Dict[str, Any]]:
    """
    Deduplicate overlapping multi-tile predictions of the same class:
    suppresses duplicates exceeding `iou_threshold` OR nested boundary fragments
    exceeding `contain_threshold` (Intersection-over-Smaller-Area).
    """
    if len(boxes) <= 1:
        return list(boxes)

    ordered = sorted(boxes, key=lambda b: float(b.get('conf', 0.0)), reverse=True)
    kept: List[Dict[str, Any]] = []

    for cand in ordered:
        c_label = cand.get('label', cand.get('cls'))
        c_xywhn = cand.get('xywhn', [0, 0, 0, 0])
        suppress = False
        for k in kept:
            if k.get('label', k.get('cls')) != c_label:
                continue
            iou, ios = _box_iou_and_ios(c_xywhn, k.get('xywhn', [0, 0, 0, 0]))
            if iou >= iou_threshold or ios >= contain_threshold:
                suppress = True
                break
        if not suppress:
            kept.append(cand)
    return kept


def _extract_raw_result_boxes(result: Any, norm_model: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    names_map = getattr(result, 'names', {}) or {}
    names_list = list(names_map.values()) if isinstance(names_map, dict) else list(names_map)
    boxes_data: List[Dict[str, Any]] = []

    for box in getattr(result, 'boxes', []) or []:
        xywhn = box.xywhn.cpu().numpy()[0].tolist()
        conf = float(box.conf.cpu().numpy()[0])
        cls_id = int(box.cls.cpu().numpy()[0])
        label = names_map.get(cls_id, str(cls_id))
        boxes_data.append({
            'xywhn': [float(v) for v in xywhn],
            'conf': round(conf, 4),
            'cls': cls_id,
            'label': str(label),
            'model': norm_model,
        })
    return boxes_data, names_list


def _build_detection_payload_from_boxes(
    frame_key: str,
    img_shape: tuple,
    boxes_data: List[Dict[str, Any]],
    names_list: List[str],
    model_name: str = 'yolo11m.pt',
    conf_threshold: float = 0.5,
    imgsz: int = 640,
) -> Dict[str, Any]:
    h, w = img_shape[:2]
    norm_model = normalize_model_key(model_name)
    now_iso = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    model_entry = {
        'model': norm_model,
        'imgsz': int(imgsz),
        'updated_at': now_iso,
        'names': names_list,
        'boxes': boxes_data,
    }

    return {
        'version': DETECTION_SCHEMA_VERSION,
        'frame_id': str(frame_key),
        'size': [int(h), int(w)],
        'latest_model': norm_model,
        'models': {
            norm_model: model_entry,
        },
        'names': names_list,
        'result': {
            'boxes': boxes_data,
        },
    }


def format_yolo_result(
    frame_key: str,
    result: Any,
    img_shape: tuple,
    model_name: str = 'yolo11m.pt',
    conf_threshold: float = 0.5,
    imgsz: int = 640,
) -> Dict[str, Any]:
    """Convert a single Ultralytics Results object to a model entry + v2 wrapper metadata."""
    norm_model = normalize_model_key(model_name)
    boxes_data, names_list = _extract_raw_result_boxes(result, norm_model)
    return _build_detection_payload_from_boxes(
        frame_key,
        img_shape,
        boxes_data,
        names_list,
        model_name=norm_model,
        conf_threshold=conf_threshold,
        imgsz=imgsz,
    )


def run_preprocess_aware_predict(
    model: Any,
    frame: np.ndarray,
    frame_key: str,
    *,
    model_name: str,
    conf: float,
    imgsz: int,
    device: Any,
    preprocess_config: Optional[Dict[str, Any]] = None,
    nms_iou: float = 0.45,
) -> Dict[str, Any]:
    """
    Run YOLO inference on `frame` honoring the exported `preprocess_config`:
    - Full frame when preprocessing is disabled.
    - Cropped ROI when Static Crop is active, unprojecting boxes back to full frame.
    - Multi-tile crops when Tile is active, unprojecting all boxes back to full frame
      and merging duplicate overlap detections via `class_aware_nms`.
    """
    full_h, full_w = frame.shape[:2]
    norm_model = normalize_model_key(model_name)
    pre_cfg = sanitize_preprocess_config(preprocess_config)
    windows = compute_inference_windows(full_w, full_h, pre_cfg)

    is_full_single = (
        len(windows) == 1 and windows[0] == (0, 0, full_w, full_h)
    )
    if is_full_single:
        results = model.predict(frame, conf=conf, imgsz=imgsz, verbose=False, device=device)
        return format_yolo_result(
            frame_key,
            results[0],
            frame.shape,
            model_name=norm_model,
            conf_threshold=conf,
            imgsz=imgsz,
        )

    merged_boxes: List[Dict[str, Any]] = []
    names_list: List[str] = []

    for win in windows:
        wx1, wy1, wx2, wy2 = win
        patch = np.ascontiguousarray(frame[wy1:wy2, wx1:wx2])
        if patch.size == 0:
            continue
        results = model.predict(patch, conf=conf, imgsz=imgsz, verbose=False, device=device)
        raw_boxes, r_names = _extract_raw_result_boxes(results[0], norm_model)
        if r_names and not names_list:
            names_list = r_names
        for b in raw_boxes:
            full_xywhn = unproject_xywhn_from_window(b['xywhn'], win, full_w, full_h)
            b_mapped = dict(b)
            b_mapped['xywhn'] = [round(float(v), 6) for v in full_xywhn]
            merged_boxes.append(b_mapped)

    if len(windows) > 1 and merged_boxes:
        merged_boxes = class_aware_nms(merged_boxes, iou_threshold=nms_iou)

    return _build_detection_payload_from_boxes(
        frame_key,
        frame.shape,
        merged_boxes,
        names_list,
        model_name=norm_model,
        conf_threshold=conf,
        imgsz=imgsz,
    )


def _safe_detection_file(detection_dir: Path, frame_key: str) -> Path:
    """Resolve `<detection_dir>/<frame_key>.json` safely, rejecting traversal."""
    if not frame_key or not isinstance(frame_key, str):
        raise ValueError("Invalid frame_key")
    cleaned = frame_key.strip()
    if not cleaned or cleaned in {'.', '..'} or Path(cleaned).name != cleaned:
        raise ValueError(f"Invalid frame_key: {frame_key!r}")
    det_dir = detection_dir.resolve()
    target = (det_dir / f"{cleaned}.json").resolve()
    if target.parent != det_dir:
        raise ValueError(f"Invalid frame_key: {frame_key!r}")
    return target


def has_model_prediction(detection_dir: Path, frame_key: str, model_name: str) -> bool:
    """Return True if `frame_key.json` already contains cached predictions for `model_name`."""
    det_file = _safe_detection_file(detection_dir, frame_key)
    if not det_file.is_file():
        return False
    norm_model = normalize_model_key(model_name)
    with _DETECTION_FILE_LOCK:
        raw = json_load(det_file, default={})
    normalized = normalize_detection_payload(raw, frame_key=frame_key)
    return norm_model in normalized.get('models', {})


def save_detection_json(
        detection_dir: Path,
        frame_key: str,
        payload: Dict[str, Any],
        model_name: Optional[str] = None,
) -> Path:
    """
    Atomically merge/update a model's detection entry inside `<detection_dir>/<frame_key>.json`
    without overwriting predictions produced by other models.
    """
    detection_dir.mkdir(parents=True, exist_ok=True)
    out_path = detection_dir / f"{frame_key}.json"

    with _DETECTION_FILE_LOCK:
        existing_raw = json_load(out_path, default={}) if out_path.is_file() else {}
        merged = normalize_detection_payload(existing_raw, frame_key=frame_key)
        incoming = normalize_detection_payload(payload, frame_key=frame_key, active_model=model_name)

        if incoming.get('size') and incoming['size'] != [0, 0]:
            merged['size'] = incoming['size']
        merged['frame_id'] = str(frame_key)

        for m_key, m_entry in incoming.get('models', {}).items():
            merged.setdefault('models', {})[m_key] = m_entry

        latest = normalize_model_key(model_name) if model_name else incoming.get('latest_model')
        to_write = _build_storage_dict(merged, latest_model=latest)
        json_dump(out_path, to_write)

    return out_path


def clear_predictions(
        detection_dir: Path,
        frame_key: Optional[str] = None,
        model_name: Optional[str] = None,
) -> int:
    """
    Clear cached predictions in `detection_dir`:
    - If `model_name` is None: remove entire JSON file(s) for `frame_key` or all frames.
    - If `model_name` is provided: remove only that model's entry from target frame(s),
      unlinking the JSON file only if no other model entries remain.
    """
    if not detection_dir.exists():
        return 0

    targets: List[Path] = []
    if frame_key:
        t = _safe_detection_file(detection_dir, frame_key)
        if t.is_file():
            targets.append(t)
    else:
        targets = [f for f in detection_dir.glob('*.json') if f.is_file()]

    if not targets:
        return 0

    removed = 0
    with _DETECTION_FILE_LOCK:
        if not model_name:
            for f in targets:
                try:
                    f.unlink()
                    removed += 1
                except OSError:
                    pass
            return removed

        norm_model = normalize_model_key(model_name)
        for f in targets:
            fk = f.stem
            raw = json_load(f, default={})
            normalized = normalize_detection_payload(raw, frame_key=fk)
            models_map = normalized.get('models', {})
            if norm_model not in models_map:
                continue
            models_map.pop(norm_model, None)
            removed += 1
            if models_map:
                json_dump(f, _build_storage_dict(normalized))
            else:
                try:
                    f.unlink(missing_ok=True)
                except OSError:
                    pass
    return removed


def dismiss_prediction(
        detection_dir: Path,
        frame_key: str,
        index: Optional[int] = None,
        model_name: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Remove one predicted box by `index` (or all boxes of that model when `index` is None)
    from `frame_key.json`. Preserves other models' entries in the same frame file.
    Returns normalized detection payload after modification.
    """
    target = _safe_detection_file(detection_dir, frame_key)
    if not target.is_file():
        return normalize_detection_payload({}, frame_key=frame_key, active_model=model_name)

    with _DETECTION_FILE_LOCK:
        raw = json_load(target, default={})
        normalized = normalize_detection_payload(raw, frame_key=frame_key, active_model=model_name)
        models_map = normalized.get('models', {})

        target_model: Optional[str] = None
        if model_name:
            cand = normalize_model_key(model_name)
            if cand in models_map:
                target_model = cand
            elif len(models_map) == 1 and LEGACY_MODEL_KEY in models_map:
                target_model = LEGACY_MODEL_KEY
        else:
            target_model = normalized.get('latest_model')

        if not target_model or target_model not in models_map:
            return normalize_detection_payload(normalized, frame_key=frame_key, active_model=model_name)

        if index is None:
            models_map.pop(target_model, None)
        else:
            boxes = models_map[target_model].get('boxes', [])
            if isinstance(boxes, list) and 0 <= index < len(boxes):
                boxes.pop(index)
                models_map[target_model]['boxes'] = boxes

        if target_model in models_map and index is not None and len(models_map[target_model].get('boxes', [])) == 0:
            models_map.pop(target_model, None)

        if models_map:
            saved_dict = _build_storage_dict(normalized)
            json_dump(target, saved_dict)
            return normalize_detection_payload(saved_dict, frame_key=frame_key, active_model=model_name)
        else:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            return normalize_detection_payload({}, frame_key=frame_key, active_model=model_name)


def predict_task(data_store: dict) -> None:
    """Background worker that runs YOLO inference for a single frame or an entire media source."""
    predict_state = data_store['predict']
    params = predict_state['parameters']

    def update_status(msg=None, percent=None, status=None, processed=None, total=None):
        if msg is not None:
            predict_state['result']['message'] = msg
        if percent is not None:
            predict_state['result']['percent'] = round(float(percent), 2)
        if status is not None:
            predict_state['status'] = status
        if processed is not None:
            predict_state['result']['processed'] = int(processed)
        if total is not None:
            predict_state['result']['total'] = int(total)

    ds: Optional[MediaDataset] = None
    try:
        source_path = Path(params['source_path'])
        model_name = normalize_model_key(params.get('model') or 'yolo11m.pt')
        model_path = params['model_path']
        conf = max(MIN_PREDICT_CONF, min(1.0, float(params.get('conf', MIN_PREDICT_CONF))))
        imgsz = int(params.get('imgsz', 640))
        mode = params.get('mode', 'frame')
        start_frame_key = params.get('frame_key')
        overwrite = bool(params.get('overwrite', mode == 'frame'))

        export_meta = resolve_model_export_metadata(model_path)
        run_task = _resolve_model_run_task(model_path)
        inferred_task = run_task or str(export_meta.get('task') or 'detect').strip().lower()
        if model_name.endswith('-cls.pt') or inferred_task == 'classify':
            raise ValueError(
                f"Model {model_name!r} is a Classification model (trained with Isolate Objects) "
                "and cannot predict bounding boxes directly."
            )
        model_pre_cfg = params.get('preprocessing') or export_meta.get('preprocessing')

        update_status(f"Loading {model_name}...", 0, "running", 0, 1)
        model_cache = data_store.setdefault('_predict_models', {})
        model_lock = data_store.setdefault('_predict_lock', threading.Lock())
        model = load_yolo_model(model_path, cache=model_cache, lock=model_lock)
        if str(getattr(model, 'task', '') or '').strip().lower() == 'classify':
            raise ValueError(
                f"Model {model_name!r} is a Classification model (trained with Isolate Objects) "
                "and cannot predict bounding boxes directly."
            )
        device = get_predict_device()

        ds = MediaDataset(source_path)
        all_keys = ds.get_frame_keys()
        if not all_keys:
            raise ValueError("No frames found in media source")

        if mode == 'frame':
            if not start_frame_key:
                start_frame_key = all_keys[0]
            if start_frame_key not in all_keys:
                raise FileNotFoundError(f"Frame key not found: {start_frame_key}")
            target_keys = [start_frame_key]
        else:
            # Prioritize starting from the currently viewed frame and wrap around
            if start_frame_key in all_keys:
                idx = all_keys.index(start_frame_key)
                target_keys = all_keys[idx:] + all_keys[:idx]
            else:
                target_keys = list(all_keys)

        total = len(target_keys)
        update_status(f"Predicting 0/{total} ({model_name})...", 0, "running", 0, total)

        for i, fk in enumerate(target_keys, start=1):
            if predict_state['status'] == 'stopped':
                update_status("Prediction stopped by user", None, "stopped")
                return

            if not overwrite and has_model_prediction(ds.detection_dir, fk, model_name):
                update_status(f"Cached {i}/{total}: {fk}", (i / total) * 100, processed=i, total=total)
                continue

            frame = ds.read_frame(fk)
            if frame is None:
                update_status(f"Skipped unreadable frame {fk}", (i / total) * 100, processed=i, total=total)
                continue

            payload = run_preprocess_aware_predict(
                model,
                frame,
                fk,
                model_name=model_name,
                conf=conf,
                imgsz=imgsz,
                device=device,
                preprocess_config=model_pre_cfg,
            )
            save_detection_json(ds.detection_dir, fk, payload, model_name=model_name)
            update_status(f"Predicted {i}/{total}: {fk}", (i / total) * 100, processed=i, total=total)

        update_status(f"Prediction completed ({total} frames)", 100, "completed", total, total)
    except Exception as e:
        print(f"Predict Error: {e}")
        update_status(str(e), None, "error")
    finally:
        if ds is not None:
            ds.release()
        predict_state['threading'] = None
