import hashlib
import random
import re
import shutil
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import cv2
import numpy as np

from hexss.labeler.augmentation import (
    BoxItem,
    DEFAULT_AUG_CONFIG,
    generate_augmented_samples,
    has_any_active_transform,
    sanitize_aug_config,
)
from hexss.labeler.media_dataset import MediaDataset, get_media_list
from hexss.json import json_update

# --- Configuration ---
DEFAULT_SOURCE_DIR = Path('media_source')
_UNSAFE_STEM_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _sanitize_stem_token(text: str) -> str:
    cleaned = _UNSAFE_STEM_CHARS.sub('_', str(text)).strip('. ')
    return cleaned or 'item'


def _build_source_export_prefix(src_path: Path, is_dir: bool) -> str:
    """Build a collision-free source prefix using media type + short name hash."""
    kind = 'dir' if is_dir else 'vid'
    raw_id = f"{kind}:{src_path.name}"
    short_hash = hashlib.sha1(raw_id.encode('utf-8')).hexdigest()[:6]
    safe_name = _sanitize_stem_token(src_path.name)
    return f"{safe_name}__{short_hash}"


def _build_export_stem(prefix: str, frame_key: str, is_dir: bool, duplicate_stems: set[str]) -> str:
    """Create a collision-free file stem without duplicating extensions like .png.png."""
    if not is_dir:
        return f"{prefix}__{_sanitize_stem_token(frame_key)}"
    key_path = Path(frame_key)
    stem = _sanitize_stem_token(key_path.stem)
    if key_path.stem in duplicate_stems:
        ext = _sanitize_stem_token(key_path.suffix.lstrip('.'))
        return f"{prefix}__{stem}_{ext}" if ext else f"{prefix}__{stem}"
    return f"{prefix}__{stem}"


def _format_yolo_lines(box_items: Sequence[BoxItem]) -> str:
    """Format [(cls_idx, [cx, cy, w, h]), ...] into YOLO detection label lines."""
    lines = []
    for cls_idx, xywhn in box_items:
        coords_str = ' '.join(f"{float(v):.6f}" for v in xywhn)
        lines.append(f"{cls_idx} {coords_str}")
    return '\n'.join(lines)


def _write_sample(img_dir: Path, lbl_dir: Path, stem: str, img: np.ndarray, box_items: Sequence[BoxItem]) -> bool:
    """Encode image to PNG and write paired image + YOLO label files."""
    ok, buf = cv2.imencode('.png', img)
    if not ok:
        return False
    (img_dir / f"{stem}.png").write_bytes(buf.tobytes())
    (lbl_dir / f"{stem}.txt").write_text(_format_yolo_lines(box_items), encoding='utf-8')
    return True


def convert_to_detection_datasets(
    input_paths: Sequence[Path | str],
    output_path: Path | str,
    valid_ratio: float = 0.2,
    workers: int = 4,
    progress_data: Optional[dict] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
    augmentation: Optional[Dict[str, Any]] = None,
    clean_existing: bool = True,
) -> None:
    """
    Export one or more MediaDataset sources into a YOLO detection dataset directory.
    - `valid` subset receives ONLY original unaugmented frames (prevents data leakage).
    - `train` subset receives original frames + optional augmented variants (`_aug1`, `_aug2`, ...).
    """
    output_path = Path(output_path)
    valid_ratio = max(0.0, min(0.95, float(valid_ratio)))
    aug_cfg = sanitize_aug_config(augmentation)
    do_augment = has_any_active_transform(aug_cfg)

    global_names: list[str] = []
    names_lock = threading.Lock()
    cnt_lock = threading.Lock()
    exported_base_frames = 0
    exported_aug_frames = 0

    def update_status(msg=None, percent=None, status=None):
        if progress_data is not None:
            if msg is not None:
                progress_data['result']['message'] = msg
            if percent is not None:
                progress_data['result']['percent'] = round(percent, 2)
            if status is not None:
                progress_data['status'] = status

    def is_stopped() -> bool:
        return bool(progress_data and progress_data.get('status') == 'stopped')

    update_status("Scanning sources...", 0, "running")
    sources = []
    total_frames = 0

    for p in input_paths:
        if is_stopped():
            return

        p = Path(p)
        if not p.exists():
            print(f"Warning: Source not found {p}")
            continue
        try:
            ds = MediaDataset(p)
            all_keys = ds.get_frame_keys()
            ann_set = set(ds.get_annotated_frame_keys())
            annotated_keys = [k for k in all_keys if k in ann_set]
            if annotated_keys:
                sources.append((p, annotated_keys, all_keys if ds.is_dir else [], ds.is_dir))
                total_frames += len(annotated_keys)
            ds.release()
        except Exception as e:
            print(f"Error scanning {p}: {e}")

    if total_frames == 0:
        if not is_stopped():
            update_status("No annotated boxes found to export.", 0, "error")
        return

    datasets_root = output_path / 'datasets'
    if clean_existing and datasets_root.exists():
        shutil.rmtree(datasets_root, ignore_errors=True)

    for sub in ('train', 'valid'):
        (datasets_root / sub / 'images').mkdir(parents=True, exist_ok=True)
        (datasets_root / sub / 'labels').mkdir(parents=True, exist_ok=True)

    # Deterministic-count shuffled split across all annotated frames
    all_frame_refs = [
        (src_idx, fk)
        for src_idx, (_, keys, _, _) in enumerate(sources)
        for fk in keys
    ]
    if valid_ratio <= 0.0 or total_frames <= 1:
        valid_count = 0
    else:
        valid_count = max(1, min(total_frames - 1, int(round(total_frames * valid_ratio))))
    split_rng = random.Random()
    shuffled_refs = list(all_frame_refs)
    split_rng.shuffle(shuffled_refs)
    valid_set = set(shuffled_refs[:valid_count])

    update_status(f"Processing {total_frames} frames...", 0)
    processed_count = 0

    def process_source(src_idx, source_info):
        nonlocal processed_count, exported_base_frames, exported_aug_frames
        src_path, keys, all_dir_keys, is_dir = source_info

        if is_stopped():
            return

        ds = MediaDataset(src_path)
        prefix = _build_source_export_prefix(src_path, is_dir)
        stem_counts = Counter(Path(k).stem for k in (all_dir_keys or keys)) if is_dir else Counter()
        duplicate_stems = {s for s, c in stem_counts.items() if c > 1}
        local_rng = random.Random()

        try:
            for frame_key in keys:
                if is_stopped():
                    break

                try:
                    frame_data = ds.get_annotation(frame_key)
                    boxes = frame_data.get('boxes', {})
                    if boxes:
                        box_items: List[BoxItem] = []
                        for _, box_info in boxes.items():
                            label = box_info.get('detection', {}).get('label')
                            xywhn = box_info.get('xywhn')
                            if label and xywhn and len(xywhn) == 4:
                                with names_lock:
                                    if label not in global_names:
                                        global_names.append(label)
                                    cls_idx = global_names.index(label)
                                box_items.append((cls_idx, [float(v) for v in xywhn]))

                        if box_items:
                            img = ds.read_frame(frame_key)
                            if img is not None:
                                subset = 'valid' if (src_idx, frame_key) in valid_set else 'train'
                                fname = _build_export_stem(prefix, frame_key, is_dir, duplicate_stems)

                                img_dir = datasets_root / subset / 'images'
                                lbl_dir = datasets_root / subset / 'labels'

                                if _write_sample(img_dir, lbl_dir, fname, img, box_items):
                                    added_aug = 0
                                    if subset == 'train' and do_augment:
                                        variants = generate_augmented_samples(
                                            img,
                                            box_items,
                                            aug_cfg,
                                            rng=local_rng,
                                        )
                                        for aug_idx, (aug_img, aug_boxes) in enumerate(variants, start=1):
                                            if is_stopped():
                                                break
                                            aug_stem = f"{fname}_aug{aug_idx}"
                                            if _write_sample(img_dir, lbl_dir, aug_stem, aug_img, aug_boxes):
                                                added_aug += 1

                                    with cnt_lock:
                                        exported_base_frames += 1
                                        exported_aug_frames += added_aug

                except Exception as e:
                    print(f"Frame error {frame_key}: {e}")
                finally:
                    with cnt_lock:
                        processed_count += 1
                        pct = (processed_count / total_frames) * 100
                        update_status(None, pct)
                        if on_progress:
                            on_progress(processed_count, total_frames)
        finally:
            ds.release()

    try:
        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as executor:
            futures = [executor.submit(process_source, idx, s) for idx, s in enumerate(sources)]
            for f in futures:
                if is_stopped():
                    break
                f.result()
    except Exception as e:
        update_status(f"Error during processing: {e}", None, "error")
        return

    if is_stopped():
        update_status("Export Stopped by User", None, "stopped")
        return

    if exported_base_frames == 0:
        update_status("No annotated boxes found to export.", 0, "error")
        return

    # Guarantee at least 1 unaugmented validation image when valid_ratio > 0
    val_img_dir = datasets_root / 'valid' / 'images'
    train_img_dir = datasets_root / 'train' / 'images'
    if valid_ratio > 0 and not any(val_img_dir.iterdir()):
        base_candidates = [p for p in sorted(train_img_dir.glob('*.png')) if '_aug' not in p.stem]
        if base_candidates:
            pick = base_candidates[0]
            lbl_src = datasets_root / 'train' / 'labels' / f"{pick.stem}.txt"
            shutil.copy2(pick, val_img_dir / pick.name)
            if lbl_src.exists():
                shutil.copy2(lbl_src, datasets_root / 'valid' / 'labels' / lbl_src.name)

    update_status("Saving config...", 99)
    output_path.mkdir(parents=True, exist_ok=True)
    json_update(output_path / 'config.json', {
        "names": global_names,
        "base_frames": exported_base_frames,
        "augmented_frames": exported_aug_frames,
        "total_images": exported_base_frames + exported_aug_frames,
        "valid_ratio": valid_ratio,
        "augmentation": aug_cfg,
    })

    total_imgs = exported_base_frames + exported_aug_frames
    if exported_aug_frames > 0:
        summary = (
            f"Exported {total_imgs} images "
            f"({exported_base_frames} base + {exported_aug_frames} augmented, {len(global_names)} classes)"
        )
    else:
        summary = f"Exported {exported_base_frames} frames ({len(global_names)} classes)"
    update_status(summary, 100, "completed")


def export(data):
    export_dataset = data['export_dataset']
    params = export_dataset['parameters']
    source_dir = Path(data.get('media_dir', DEFAULT_SOURCE_DIR))

    input_list = []
    if params.get('all', False):
        media_names = get_media_list(source_dir)
        input_list = [source_dir / name for name in media_names]
    else:
        p = params.get('input_path')
        if p:
            input_list = [source_dir / p]

    if not input_list:
        export_dataset['status'] = 'error'
        export_dataset['result']['message'] = 'No input paths found'
        return

    try:
        convert_to_detection_datasets(
            input_list,
            output_path=params['output_path'],
            valid_ratio=params.get('valid_ratio', 0.2),
            workers=params.get('workers', 4),
            progress_data=export_dataset,
            augmentation=params.get('augmentation'),
        )
    except Exception as e:
        export_dataset['status'] = 'error'
        export_dataset['result']['message'] = str(e)


def start(data):
    if data['export_dataset']['status'] == 'running':
        print("Job already running.")
        return

    data['export_dataset']['status'] = 'idle'
    data['export_dataset']['result']['percent'] = 0
    data['export_dataset']['result']['message'] = 'Starting...'

    t = threading.Thread(target=export, args=(data,))
    data['export_dataset']['threading'] = t
    t.start()


def stop(data):
    if data['export_dataset']['status'] == 'running':
        data['export_dataset']['status'] = 'stopped'
        print("\nStopping command sent...")


def show(data):
    try:
        while True:
            time.sleep(0.5)
            status = data['export_dataset']['status']
            result = data['export_dataset']['result']

            bar_len = 20
            filled = int(result['percent'] / 100 * bar_len)
            bar = '█' * filled + '-' * (bar_len - filled)

            print(f"\r[{bar}] {result['percent']:5.1f}% | Status: {status:10s} | {result['message']}", end='')

            if status in ['completed', 'error', 'stopped']:
                print(f"\nProcess finished with status: {status}")
                break
    except KeyboardInterrupt:
        stop(data)


if __name__ == '__main__':
    data = {
        'media_dir': DEFAULT_SOURCE_DIR,
        'export_dataset': {
            'status': 'idle',
            'threading': None,
            'parameters': {
                'output_path': 'YOLO_detect/export_result',
                'all': True,
                'input_path': '',
                'valid_ratio': 0.2,
                'workers': 8,
                'augmentation': dict(DEFAULT_AUG_CONFIG),
            },
            'result': {
                'percent': 0,
                'message': 'Waiting to start'
            }
        }
    }

    start(data)
    show(data)
