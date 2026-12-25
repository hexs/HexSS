import random
import re
import shutil
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from hexss.box import Box
from hexss.json import json_dump, json_load, json_update

IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff'}
VIDEO_EXTENSIONS = {'.mp4', '.avi', '.mkv', '.mov', '.wmv', '.m4v'}

_MIME_BY_EXT = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
}


def natural_sort_key(text: str) -> List[Any]:
    """Return a sort key that orders embedded numbers numerically."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r'(\d+)', str(text))]


def dir_has_images(directory: Path) -> bool:
    """Return True if directory contains at least one supported image file."""
    try:
        for entry in directory.iterdir():
            if entry.is_file() and entry.suffix.lower() in IMAGE_EXTENSIONS:
                return True
    except OSError:
        return False
    return False


METADATA_DIR_NAME = '.labeler'
WORKSPACE_CONFIG_NAME = 'workspace_config.json'
_MIGRATION_LOCK = threading.RLock()


def get_metadata_root(media_dir: Path) -> Path:
    """Return hidden `.labeler` metadata directory inside media_dir."""
    return Path(media_dir) / METADATA_DIR_NAME


def make_source_storage_key(source_name: str, is_dir: bool) -> str:
    """Build a collision-free storage key preserving full source name and media kind."""
    prefix = 'dir' if is_dir else 'video'
    return f"{prefix}__{source_name}"


def _resolve_legacy_annotation_path(source_path: Path) -> Path:
    """Return legacy flat annotation JSON path in media_source (pre-.labeler layout)."""
    if source_path.is_dir():
        default_json = source_path.parent / f"{source_path.name}.json"
        has_sibling_video = any(
            p.is_file() and p.stem == source_path.name and p.suffix.lower() in VIDEO_EXTENSIONS
            for p in source_path.parent.iterdir()
        ) if source_path.parent.exists() else False
        if has_sibling_video:
            return source_path.parent / f"{source_path.name}_dir.json"
        return default_json
    return source_path.with_suffix('.json')


def resolve_annotation_path(source_path: Path, is_dir: Optional[bool] = None) -> Path:
    """Resolve the collision-free annotation JSON path inside `<media_dir>/.labeler/annotations/`."""
    source_path = Path(source_path)
    dir_flag = source_path.is_dir() if is_dir is None else bool(is_dir)
    key = make_source_storage_key(source_path.name, dir_flag)
    return get_metadata_root(source_path.parent) / 'annotations' / f"{key}.json"


def resolve_detection_dir(source_path: Path, is_dir: Optional[bool] = None) -> Path:
    """Resolve the collision-free detection cache directory inside `<media_dir>/.labeler/detections/`."""
    source_path = Path(source_path)
    dir_flag = source_path.is_dir() if is_dir is None else bool(is_dir)
    key = make_source_storage_key(source_path.name, dir_flag)
    return get_metadata_root(source_path.parent) / 'detections' / key


def resolve_workspace_config_path(media_dir: Path, migrate: bool = True) -> Path:
    """Resolve `<media_dir>/.labeler/workspace_config.json`, migrating legacy `config.json` if present."""
    media_dir = Path(media_dir)
    new_cfg = get_metadata_root(media_dir) / WORKSPACE_CONFIG_NAME
    legacy_cfg = media_dir / 'config.json'
    if migrate and legacy_cfg.is_file():
        with _MIGRATION_LOCK:
            if legacy_cfg.is_file():
                try:
                    raw_legacy = json_load(legacy_cfg, default=None)
                    if isinstance(raw_legacy, dict) and (
                            'detection' in raw_legacy or 'classification' in raw_legacy or not raw_legacy
                    ):
                        new_cfg.parent.mkdir(parents=True, exist_ok=True)
                        if not new_cfg.exists():
                            shutil.move(str(legacy_cfg), str(new_cfg))
                        else:
                            cur = json_load(new_cfg, default={'detection': {'names': []}})
                            cur_names = cur.setdefault('detection', {}).setdefault('names', [])
                            for n in raw_legacy.get('detection', {}).get('names', []):
                                if n not in cur_names:
                                    cur_names.append(n)
                            json_dump(new_cfg, cur)
                            legacy_cfg.unlink(missing_ok=True)
                except OSError as e:
                    print(f"Warning: failed to migrate legacy workspace config {legacy_cfg}: {e}")
    return new_cfg


def _is_legacy_detection_cache_dir(path: Path) -> bool:
    """
    Identify legacy `<source>_detections` cache folders without hiding normal image folders
    whose names happen to contain '_detections' (unless paired with a sibling source or JSONs).
    """
    if not path.name.endswith('_detections'):
        return False
    base_name = path.name[:-len('_detections')]
    if base_name and (path.parent / base_name).exists():
        return True
    try:
        entries = [p for p in path.iterdir() if not p.name.startswith('.')]
    except OSError:
        return True
    if not entries:
        return True
    has_json = any(p.is_file() and p.suffix.lower() == '.json' for p in entries)
    has_img = any(p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS for p in entries)
    if has_json and not has_img:
        return True
    return False


def migrate_source_metadata(source_path: Path) -> Tuple[Path, Path]:
    """
    Ensure legacy annotation JSON and `<source>_detections` directory for `source_path`
    are safely migrated into `<media_dir>/.labeler/`. Safe to call repeatedly.
    """
    source_path = Path(source_path)
    if not source_path.exists():
        return resolve_annotation_path(source_path), resolve_detection_dir(source_path)

    is_dir = source_path.is_dir()
    new_ann = resolve_annotation_path(source_path, is_dir=is_dir)
    new_det = resolve_detection_dir(source_path, is_dir=is_dir)

    with _MIGRATION_LOCK:
        # 1. Migrate legacy annotation JSON (avoiding collision when two videos share a stem)
        legacy_ann = _resolve_legacy_annotation_path(source_path)
        if not is_dir:
            same_stem_videos = sorted(
                (
                    p for p in source_path.parent.iterdir()
                    if p.is_file() and p.stem == source_path.stem and p.suffix.lower() in VIDEO_EXTENSIONS
                ),
                key=lambda p: natural_sort_key(p.name),
            ) if source_path.parent.exists() else [source_path]
        else:
            same_stem_videos = []

        # Don't mistake workspace `config.json` for a folder named `config`
        is_workspace_cfg = False
        if legacy_ann.name == 'config.json' and legacy_ann.is_file():
            peek = json_load(legacy_ann, default={})
            if isinstance(peek, dict) and 'detection' in peek and not any(
                    isinstance(v, dict) and 'boxes' in v for v in peek.values()
            ):
                is_workspace_cfg = True

        if legacy_ann.is_file() and not is_workspace_cfg:
            try:
                new_ann.parent.mkdir(parents=True, exist_ok=True)
                keep_legacy_for_sibling = len(same_stem_videos) > 1 and source_path != same_stem_videos[-1]
                if not new_ann.exists():
                    if keep_legacy_for_sibling:
                        shutil.copy2(str(legacy_ann), str(new_ann))
                    else:
                        shutil.move(str(legacy_ann), str(new_ann))
                else:
                    old_data = json_load(legacy_ann, default={})
                    cur_data = json_load(new_ann, default={})
                    if isinstance(old_data, dict) and isinstance(cur_data, dict):
                        changed = False
                        for fk, fval in old_data.items():
                            if fk not in cur_data:
                                cur_data[fk] = fval
                                changed = True
                        if changed:
                            json_dump(new_ann, cur_data)
                    if not keep_legacy_for_sibling:
                        legacy_ann.unlink(missing_ok=True)
            except OSError as e:
                print(f"Warning: failed to migrate annotation {legacy_ann} -> {new_ann}: {e}")

        # 2. Migrate legacy `<source_name>_detections/` directory
        legacy_det = source_path.parent / f"{source_path.name}_detections"
        if legacy_det.is_dir():
            try:
                if not new_det.exists():
                    new_det.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(legacy_det), str(new_det))
                else:
                    new_det.mkdir(parents=True, exist_ok=True)
                    for item in legacy_det.iterdir():
                        dest_item = new_det / item.name
                        if not dest_item.exists():
                            shutil.move(str(item), str(dest_item))
                        elif item.is_file() and item.suffix.lower() == '.json':
                            item.unlink(missing_ok=True)
                    try:
                        next(legacy_det.iterdir())
                    except StopIteration:
                        legacy_det.rmdir()
            except OSError as e:
                print(f"Warning: failed to migrate detections {legacy_det} -> {new_det}: {e}")

    return new_ann, new_det


def migrate_workspace_metadata(data_dir: Path) -> None:
    """Migrate workspace config and all valid media sources inside `data_dir` into `.labeler/`."""
    data_dir = Path(data_dir)
    if not data_dir.exists() or not data_dir.is_dir():
        return
    resolve_workspace_config_path(data_dir, migrate=True)
    for path in list(data_dir.iterdir()):
        if path.name.startswith('.'):
            continue
        if path.is_dir():
            if _is_legacy_detection_cache_dir(path):
                continue
            if dir_has_images(path):
                migrate_source_metadata(path)
        elif path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS:
            migrate_source_metadata(path)


def get_media_list(data_dir: Path) -> List[str]:
    """List valid image directories and video files in data_dir using natural sort."""
    data_dir = Path(data_dir)
    items: List[str] = []
    if not data_dir.exists() or not data_dir.is_dir():
        return items

    migrate_workspace_metadata(data_dir)

    for path in data_dir.iterdir():
        if path.name.startswith('.'):
            continue
        if path.is_dir():
            if _is_legacy_detection_cache_dir(path):
                continue
            if dir_has_images(path):
                items.append(path.name)
        elif path.is_file():
            if path.suffix.lower() in VIDEO_EXTENSIONS:
                items.append(path.name)

    return sorted(items, key=natural_sort_key)


def _clamp_xywhn(xywhn: list | tuple) -> List[float]:
    """Clamp normalized [cx, cy, w, h] coordinates to [0.0, 1.0]."""
    if len(xywhn) != 4:
        raise ValueError(f"Expected 4 coordinates for xywhn, got {len(xywhn)}")
    cx, cy, w, h = [float(v) for v in xywhn]
    w = max(0.0, min(1.0, w))
    h = max(0.0, min(1.0, h))
    cx = max(w / 2.0, min(1.0 - w / 2.0, cx))
    cy = max(h / 2.0, min(1.0 - h / 2.0, cy))
    return [cx, cy, w, h]


class MediaDataset:
    """Unified dataset abstraction for both image directories and video files."""

    def __init__(self, source_path: Path | str) -> None:
        self.source_path = Path(source_path)
        self.lock = threading.RLock()

        if not self.source_path.exists():
            raise FileNotFoundError(f"Path does not exist: {self.source_path}")

        self.is_dir = self.source_path.is_dir()
        self.media_type = 'dir' if self.is_dir else 'video'
        self.storage_key = make_source_storage_key(self.source_path.name, self.is_dir)
        self.annotation_path, self.detection_dir = migrate_source_metadata(self.source_path)
        self.annotations: Dict[str, Any] = json_load(self.annotation_path, default={})

        self.cap: Optional[cv2.VideoCapture] = None
        self.fps: float = 0.0
        self.frame_count: int = 0
        self.width: int = 0
        self.height: int = 0
        self._next_video_idx: int = 0
        self._cached_key: Optional[str] = None
        self._cached_frame: Optional[np.ndarray] = None

        if not self.is_dir:
            self.cap = cv2.VideoCapture(str(self.source_path))
            if hasattr(cv2, 'CAP_PROP_THREAD_COUNT'):
                self.cap.set(cv2.CAP_PROP_THREAD_COUNT, 0)
            if not self.cap.isOpened():
                raise ValueError(f"Failed to open video file: {self.source_path}")
            self.fps = float(self.cap.get(cv2.CAP_PROP_FPS) or 0.0)
            self.frame_count = max(0, int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0))
            self.width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            self.height = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        else:
            keys = self.get_frame_keys()
            self.frame_count = len(keys)

        self.frame: Optional[np.ndarray] = None

    def get_frame_keys(self) -> List[str]:
        """Return ordered frame keys (filenames for directory, '0'..'N-1' for video)."""
        if self.is_dir:
            keys = [
                p.name
                for p in self.source_path.iterdir()
                if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
            ]
            sorted_keys = sorted(keys, key=natural_sort_key)
            self.frame_count = len(sorted_keys)
            return sorted_keys

        with self.lock:
            if self.cap is None:
                return []
            if self.frame_count <= 0:
                self.frame_count = max(0, int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0))
            return [str(i) for i in range(self.frame_count)]

    def _resolve_dir_image_path(self, frame_key: str) -> Path:
        """Validate and resolve a single image filename inside an image directory."""
        if not frame_key or Path(frame_key).name != frame_key or frame_key in {'.', '..'}:
            raise ValueError(f"Invalid frame key: {frame_key!r}")
        img_path = (self.source_path / frame_key).resolve()
        root_resolved = self.source_path.resolve()
        if img_path.parent != root_resolved or not img_path.is_file():
            raise FileNotFoundError(f"Image frame not found: {frame_key}")
        if img_path.suffix.lower() not in IMAGE_EXTENSIONS:
            raise ValueError(f"Unsupported image extension: {img_path.suffix}")
        return img_path

    def read_frame(self, frame_key: str) -> Optional[np.ndarray]:
        """Read and return a BGR frame for the given frame_key."""
        if self.is_dir:
            img_path = self._resolve_dir_image_path(frame_key)
            raw = np.fromfile(str(img_path), dtype=np.uint8)
            frame = cv2.imdecode(raw, cv2.IMREAD_COLOR) if raw.size > 0 else None
            if frame is None:
                raise ValueError(f"Failed to decode image: {img_path}")
            with self.lock:
                self.frame = frame
                self.height, self.width = frame.shape[:2]
                self._cached_key = frame_key
                self._cached_frame = frame
            return frame

        with self.lock:
            if self.cap is None:
                raise RuntimeError("Video capture is not initialized")
            if not self.cap.isOpened():
                return None

            frame_idx = int(frame_key)
            if frame_idx < 0 or (self.frame_count > 0 and frame_idx >= self.frame_count):
                raise IndexError(f"Frame index out of range: {frame_idx}")

            if self._cached_key == frame_key and self._cached_frame is not None:
                self.frame = self._cached_frame
                return self._cached_frame

            if frame_idx != self._next_video_idx:
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)

            ret, frame = self.cap.read()
            if not ret or frame is None:
                self._next_video_idx = -1
                return None

            self._next_video_idx = frame_idx + 1
            self.frame = frame
            self._cached_key = frame_key
            self._cached_frame = frame
            return frame

    def get_image_bytes(self, frame_key: str) -> Tuple[bytes, str]:
        """Return encoded image bytes and MIME type for frame_key without shared state races."""
        if self.is_dir:
            img_path = self._resolve_dir_image_path(frame_key)
            ext = img_path.suffix.lower()
            if ext in _MIME_BY_EXT:
                return img_path.read_bytes(), _MIME_BY_EXT[ext]

        frame = self.read_frame(frame_key)
        if frame is None:
            raise FileNotFoundError(f"Unable to read frame: {frame_key}")
        ok, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            raise RuntimeError(f"Failed to encode frame: {frame_key}")
        return buffer.tobytes(), 'image/jpeg'

    def get_metadata(self) -> Dict[str, Any]:
        """Return dataset summary metadata for API responses."""
        return {
            'source': self.source_path.name,
            'media_type': self.media_type,
            'frame_count': len(self.get_frame_keys()),
            'fps': round(self.fps, 3) if self.fps else 0.0,
            'width': self.width,
            'height': self.height,
        }

    def get_annotated_frame_keys(self) -> List[str]:
        """Return frame keys that currently contain at least one bounding box."""
        with self.lock:
            return [
                key
                for key, val in self.annotations.items()
                if isinstance(val, dict) and isinstance(val.get('boxes'), dict) and len(val['boxes']) > 0
            ]

    def get_annotation(self, frame_key: str, active_model: Optional[str] = None) -> Dict[str, Any]:
        """Return annotation data and normalized multi-model AI detections for frame_key."""
        with self.lock:
            raw = self.annotations.get(frame_key, {})
            data = {
                k: (dict(v) if isinstance(v, dict) else v)
                for k, v in raw.items()
            }
            if 'boxes' in data and isinstance(data['boxes'], dict):
                data['boxes'] = {
                    bid: (dict(bval) if isinstance(bval, dict) else bval)
                    for bid, bval in data['boxes'].items()
                }

        det_dir = self.detection_dir.resolve()
        cleaned_fk = str(frame_key or '').strip()
        if not cleaned_fk or cleaned_fk in {'.', '..'} or Path(cleaned_fk).name != cleaned_fk:
            raise ValueError(f"Invalid frame_key: {frame_key!r}")
        det_file = (det_dir / f"{cleaned_fk}.json").resolve()
        if det_file.parent != det_dir:
            raise ValueError(f"Invalid frame_key: {frame_key!r}")
        if det_file.exists():
            try:
                from hexss.labeler.detect_predict import normalize_detection_payload
                raw_det = json_load(det_file)
                data['detections'] = normalize_detection_payload(
                    raw_det,
                    frame_key=frame_key,
                    active_model=active_model,
                )
            except Exception as e:
                print(f"Error loading detection for {frame_key}: {e}")
        return data

    def _save_annotations_locked(self) -> None:
        json_dump(self.annotation_path, self.annotations)

    def set(self, k: str, v: Any) -> None:
        with self.lock:
            self.annotations = json_update(self.annotation_path, {k: v}, deep="/")

    def update_box(self, frame_key: str, box_id: str, xywhn: list | tuple,
                   detection_label: Optional[str] = None,
                   classification_label: Optional[str] = None) -> List[float]:
        """Create or update a bounding box for frame_key and persist to JSON."""
        clamped = _clamp_xywhn(xywhn)
        with self.lock:
            frame_entry = self.annotations.setdefault(frame_key, {})
            boxes = frame_entry.setdefault('boxes', {})
            box_entry = boxes.setdefault(box_id, {})
            box_entry['xywhn'] = clamped
            if detection_label:
                box_entry.setdefault('detection', {})['label'] = detection_label
            if classification_label:
                box_entry.setdefault('classification', {})['label'] = classification_label
            self._save_annotations_locked()
        return clamped

    def set_frame_boxes(self, frame_key: str, boxes: Dict[str, Any]) -> Dict[str, Any]:
        """Atomically replace all boxes for frame_key (used by copy/undo/redo)."""
        sanitized: Dict[str, Any] = {}
        for box_id, box_info in (boxes or {}).items():
            if not isinstance(box_info, dict) or 'xywhn' not in box_info:
                continue
            entry: Dict[str, Any] = {'xywhn': _clamp_xywhn(box_info['xywhn'])}
            det_label = box_info.get('detection', {}).get('label') if isinstance(box_info.get('detection'), dict) else None
            if det_label:
                entry['detection'] = {'label': str(det_label)}
            cls_label = box_info.get('classification', {}).get('label') if isinstance(box_info.get('classification'), dict) else None
            if cls_label:
                entry['classification'] = {'label': str(cls_label)}
            sanitized[str(box_id)] = entry

        with self.lock:
            if sanitized:
                frame_entry = self.annotations.setdefault(frame_key, {})
                frame_entry['boxes'] = sanitized
            else:
                frame_entry = self.annotations.get(frame_key)
                if isinstance(frame_entry, dict):
                    frame_entry.pop('boxes', None)
                    if not frame_entry:
                        self.annotations.pop(frame_key, None)
            self._save_annotations_locked()
        return sanitized

    def set_classification_label(self, frame_key: str, box_id: str, label: str) -> None:
        with self.lock:
            box_entry = self.annotations.setdefault(frame_key, {}).setdefault('boxes', {}).setdefault(box_id, {})
            box_entry.setdefault('classification', {})['label'] = label
            self._save_annotations_locked()

    def set_detection_label(self, frame_key: str, box_id: str, label: str) -> None:
        with self.lock:
            box_entry = self.annotations.setdefault(frame_key, {}).setdefault('boxes', {}).setdefault(box_id, {})
            box_entry.setdefault('detection', {})['label'] = label
            self._save_annotations_locked()

    def rename_box(self, frame_key: str, box_id: str, new_box_id: str) -> None:
        """Rename a box_id inside frame_key safely without splitting on special characters."""
        if not new_box_id:
            raise ValueError("new_box_id cannot be empty")
        with self.lock:
            boxes = self.annotations.get(frame_key, {}).get('boxes', {})
            if box_id not in boxes:
                raise KeyError(f"Box ID not found: {box_id}")
            if new_box_id != box_id and new_box_id in boxes:
                raise ValueError(f"Box ID already exists: {new_box_id}")
            if new_box_id != box_id:
                boxes[new_box_id] = boxes.pop(box_id)
                self._save_annotations_locked()

    def remove_box(self, frame_key: str, box_id: str) -> None:
        """Remove a bounding box from frame_key and clean up empty containers."""
        with self.lock:
            frame_entry = self.annotations.get(frame_key)
            if isinstance(frame_entry, dict) and isinstance(frame_entry.get('boxes'), dict):
                frame_entry['boxes'].pop(box_id, None)
                if not frame_entry['boxes']:
                    frame_entry.pop('boxes', None)
                if not frame_entry:
                    self.annotations.pop(frame_key, None)
                self._save_annotations_locked()

    def release(self) -> None:
        with self.lock:
            if self.cap is not None:
                if self.cap.isOpened():
                    self.cap.release()
                self.cap = None

    def convert_to_detection_dataset(self, output_path: Path | str, valid: float = 0.2,
                                     progress_callback=None) -> None:
        """Export this single dataset into YOLO detection format."""
        from hexss.labeler.export_dataset import convert_to_detection_datasets
        output_path = Path(output_path)
        progress_data = {
            'status': 'running',
            'result': {'percent': 0, 'message': ''}
        }

        def on_progress(done: int, total: int) -> None:
            if progress_callback:
                progress_callback(done, total)

        convert_to_detection_datasets(
            [self.source_path],
            output_path=output_path,
            valid_ratio=valid,
            workers=1,
            progress_data=progress_data,
            on_progress=on_progress,
        )

    def __del__(self) -> None:
        self.release()
