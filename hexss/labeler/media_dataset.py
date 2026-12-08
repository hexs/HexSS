import random
import re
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


def get_media_list(data_dir: Path) -> List[str]:
    """List valid image directories and video files in data_dir using natural sort."""
    data_dir = Path(data_dir)
    items: List[str] = []
    if not data_dir.exists() or not data_dir.is_dir():
        return items

    for path in data_dir.iterdir():
        if path.name.startswith('.'):
            continue
        if path.is_dir():
            if '_detections' in path.name:
                continue
            if dir_has_images(path):
                items.append(path.name)
        elif path.is_file():
            if path.suffix.lower() in VIDEO_EXTENSIONS:
                items.append(path.name)

    return sorted(items, key=natural_sort_key)


def resolve_annotation_path(source_path: Path) -> Path:
    """Resolve the annotation JSON path for an image directory or video file."""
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
        self.annotation_path = resolve_annotation_path(self.source_path)
        self.annotations: Dict[str, Any] = json_load(self.annotation_path, default={})
        self.detection_dir = self.source_path.parent / (self.source_path.name + "_detections")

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

    def get_annotation(self, frame_key: str) -> Dict[str, Any]:
        """Return annotation data and optional AI detections for frame_key."""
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

        det_file = self.detection_dir / f"{frame_key}.json"
        if det_file.exists():
            try:
                data['detections'] = json_load(det_file)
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
