import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from hexss.labeler.media_dataset import MediaDataset
from hexss.json import json_dump, json_load

STANDARD_MODELS = [
    'yolo11n.pt',
    'yolo11s.pt',
    'yolo11m.pt',
    'yolo11l.pt',
    'yolo11x.pt',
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
    if cleaned in STANDARD_MODELS:
        return cleaned

    yolo_resolved = Path(yolo_dir).resolve()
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


def format_yolo_result(frame_key: str, result: Any, img_shape: tuple) -> Dict[str, Any]:
    """Convert a single Ultralytics Results object to the labeler detection JSON format."""
    h, w = img_shape[:2]
    boxes_data = []
    names_map = getattr(result, 'names', {}) or {}

    for box in getattr(result, 'boxes', []):
        xywhn = box.xywhn.cpu().numpy()[0].tolist()
        conf = float(box.conf.cpu().numpy()[0])
        cls_id = int(box.cls.cpu().numpy()[0])
        label = names_map.get(cls_id, str(cls_id))
        boxes_data.append({
            'xywhn': [float(v) for v in xywhn],
            'conf': round(conf, 4),
            'cls': cls_id,
            'label': str(label),
        })

    return {
        'frame_id': str(frame_key),
        'size': [int(h), int(w)],
        'names': list(names_map.values()) if isinstance(names_map, dict) else list(names_map),
        'result': {
            'boxes': boxes_data,
        },
    }


def save_detection_json(detection_dir: Path, frame_key: str, payload: Dict[str, Any]) -> Path:
    """Atomically save a frame's detection JSON into detection_dir."""
    detection_dir.mkdir(parents=True, exist_ok=True)
    out_path = detection_dir / f"{frame_key}.json"
    json_dump(out_path, payload)
    return out_path


def clear_predictions(detection_dir: Path, frame_key: Optional[str] = None) -> int:
    """Remove detection JSON file(s) for one frame or all frames in detection_dir."""
    if not detection_dir.exists():
        return 0
    removed = 0
    if frame_key:
        target = detection_dir / f"{frame_key}.json"
        if target.is_file():
            target.unlink()
            removed = 1
    else:
        for f in detection_dir.glob('*.json'):
            if f.is_file():
                f.unlink()
                removed += 1
    return removed


def dismiss_prediction(detection_dir: Path, frame_key: str, index: Optional[int] = None) -> List[Dict[str, Any]]:
    """Remove one predicted box by index (or all boxes if index is None) from a frame's cache."""
    target = detection_dir / f"{frame_key}.json"
    if not target.is_file():
        return []
    if index is None:
        target.unlink()
        return []

    data = json_load(target, default={})
    boxes = data.get('result', {}).get('boxes', [])
    if isinstance(boxes, list) and 0 <= index < len(boxes):
        boxes.pop(index)
        if boxes:
            data.setdefault('result', {})['boxes'] = boxes
            json_dump(target, data)
        else:
            target.unlink()
        return boxes
    return boxes if isinstance(boxes, list) else []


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
        model_path = params['model_path']
        conf = float(params.get('conf', 0.5))
        imgsz = int(params.get('imgsz', 640))
        mode = params.get('mode', 'frame')
        start_frame_key = params.get('frame_key')
        overwrite = bool(params.get('overwrite', mode == 'frame'))

        update_status("Loading model...", 0, "running", 0, 1)
        model_cache = data_store.setdefault('_predict_models', {})
        model_lock = data_store.setdefault('_predict_lock', threading.Lock())
        model = load_yolo_model(model_path, cache=model_cache, lock=model_lock)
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
        update_status(f"Predicting 0/{total}...", 0, "running", 0, total)

        for i, fk in enumerate(target_keys, start=1):
            if predict_state['status'] == 'stopped':
                update_status("Prediction stopped by user", None, "stopped")
                return

            det_file = ds.detection_dir / f"{fk}.json"
            if not overwrite and det_file.exists():
                update_status(f"Cached {i}/{total}: {fk}", (i / total) * 100, processed=i, total=total)
                continue

            frame = ds.read_frame(fk)
            if frame is None:
                update_status(f"Skipped unreadable frame {fk}", (i / total) * 100, processed=i, total=total)
                continue

            results = model.predict(frame, conf=conf, imgsz=imgsz, verbose=False, device=device)
            payload = format_yolo_result(fk, results[0], frame.shape)
            save_detection_json(ds.detection_dir, fk, payload)
            update_status(f"Predicted {i}/{total}: {fk}", (i / total) * 100, processed=i, total=total)

        update_status(f"Prediction completed ({total} frames)", 100, "completed", total, total)
    except Exception as e:
        print(f"Predict Error: {e}")
        update_status(str(e), None, "error")
    finally:
        if ds is not None:
            ds.release()
        predict_state['threading'] = None
