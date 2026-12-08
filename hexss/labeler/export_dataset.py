import random
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional, Sequence

import cv2

from hexss.labeler.media_dataset import MediaDataset, get_media_list
from hexss.json import json_update

# --- Configuration ---
DEFAULT_SOURCE_DIR = Path('media_source')


def _build_export_stem(prefix: str, frame_key: str, is_dir: bool, duplicate_stems: set[str]) -> str:
    """Create a collision-free file stem without duplicating extensions like .png.png."""
    if not is_dir:
        return f"{prefix}_{frame_key}"
    key_path = Path(frame_key)
    stem = key_path.stem
    if stem in duplicate_stems:
        ext = key_path.suffix.lstrip('.')
        return f"{prefix}_{stem}_{ext}" if ext else f"{prefix}_{stem}"
    return f"{prefix}_{stem}"


def convert_to_detection_datasets(
    input_paths: Sequence[Path | str],
    output_path: Path | str,
    valid_ratio: float = 0.2,
    workers: int = 4,
    progress_data: Optional[dict] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> None:
    """Export one or more MediaDataset sources into a YOLO detection dataset directory."""
    output_path = Path(output_path)
    global_names: list[str] = []
    names_lock = threading.Lock()
    cnt_lock = threading.Lock()
    exported_frames = 0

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
            keys = ds.get_frame_keys()
            if keys:
                sources.append((p, keys, ds.is_dir))
                total_frames += len(keys)
            ds.release()
        except Exception as e:
            print(f"Error scanning {p}: {e}")

    if total_frames == 0:
        if not is_stopped():
            update_status("No frames found", 0, "error")
        return

    update_status(f"Processing {total_frames} frames...", 0)
    processed_count = 0

    def process_source(source_info):
        nonlocal processed_count, exported_frames
        src_path, keys, is_dir = source_info

        if is_stopped():
            return

        ds = MediaDataset(src_path)
        prefix = "_".join(src_path.parts[-2:])
        stem_counts = Counter(Path(k).stem for k in keys) if is_dir else Counter()
        duplicate_stems = {s for s, c in stem_counts.items() if c > 1}

        try:
            for frame_key in keys:
                if is_stopped():
                    break

                try:
                    frame_data = ds.get_annotation(frame_key)
                    boxes = frame_data.get('boxes', {})
                    if boxes:
                        valid_entries = []
                        for _, box_info in boxes.items():
                            label = box_info.get('detection', {}).get('label')
                            xywhn = box_info.get('xywhn')
                            if label and xywhn and len(xywhn) == 4:
                                with names_lock:
                                    if label not in global_names:
                                        global_names.append(label)
                                    cls_idx = global_names.index(label)
                                valid_entries.append(f"{cls_idx} {' '.join(map(str, xywhn))}")

                        if valid_entries:
                            img = ds.read_frame(frame_key)
                            if img is not None:
                                subset = 'valid' if random.random() <= valid_ratio else 'train'
                                fname = _build_export_stem(prefix, frame_key, is_dir, duplicate_stems)

                                img_dir = output_path / 'datasets' / subset / 'images'
                                lbl_dir = output_path / 'datasets' / subset / 'labels'

                                img_dir.mkdir(parents=True, exist_ok=True)
                                lbl_dir.mkdir(parents=True, exist_ok=True)

                                ok, buf = cv2.imencode('.png', img)
                                if ok:
                                    (img_dir / f"{fname}.png").write_bytes(buf.tobytes())
                                    (lbl_dir / f"{fname}.txt").write_text(
                                        '\n'.join(valid_entries),
                                        encoding='utf-8'
                                    )
                                    with cnt_lock:
                                        exported_frames += 1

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
            futures = [executor.submit(process_source, s) for s in sources]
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

    if exported_frames == 0:
        update_status("No annotated boxes found to export.", 0, "error")
        return

    update_status("Saving config...", 99)
    output_path.mkdir(parents=True, exist_ok=True)
    json_update(output_path / 'config.json', {"names": global_names})
    update_status(f"Exported {exported_frames} frames ({len(global_names)} classes)", 100, "completed")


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
                'workers': 8
            },
            'result': {
                'percent': 0,
                'message': 'Waiting to start'
            }
        }
    }

    start(data)
    show(data)
