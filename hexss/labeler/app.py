import json
import os
import re
import subprocess
import threading
import time
import base64
from pathlib import Path
from pprint import pprint
from typing import Optional
import hexss

hexss.check_packages('opencv-python', 'Flask', auto_install=True)

import cv2
import numpy as np
from flask import Flask, Response, jsonify, render_template, request, send_file

import hexss.path
from hexss.labeler.runtime import (
    DEFAULT_LABELER_DIR,
    DEFAULT_MEDIA_DIR,
    DEFAULT_YOLO_DIR,
    USER_CONFIG_PATH,
    build_runtime_data_store,
    data_store as default_data_store,
    get_default_user_config_path,
    load_user_config,
)
from hexss.labeler.detect_predict import (
    MIN_PREDICT_CONF,
    STANDARD_CLS_MODELS,
    STANDARD_MODELS,
    clear_predictions,
    dismiss_prediction,
    list_available_models,
    normalize_model_key,
    predict_task,
    resolve_model_path,
)
from hexss.labeler.export_dataset import convert_to_detection_datasets
from hexss.labeler.media_dataset import (
    IMAGE_EXTENSIONS,
    METADATA_DIR_NAME,
    VIDEO_EXTENSIONS,
    MediaDataset,
    dir_has_images,
    get_media_list,
    natural_sort_key,
    resolve_workspace_config_path,
)
from hexss.labeler.augmentation import (
    apply_sampled_params,
    has_any_active_transform,
    sample_random_params,
    sanitize_aug_config,
)
from hexss.labeler.preprocessing import (
    compute_inference_windows,
    generate_detection_patches,
    get_export_task_type,
    is_isolate_objects_active,
    is_static_crop_active,
    is_tile_active,
    isolate_objects_from_frame,
    sanitize_preprocess_config,
)
from hexss.json import json_load, json_update

app = Flask(__name__)
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0
app.config['data'] = default_data_store


@app.after_request
def _disable_static_cache(resp: Response) -> Response:
    if request.path.startswith('/static/'):
        resp.headers['Cache-Control'] = 'no-cache'
    return resp


def _get_yolo_dir(data_store: dict) -> Path:
    return Path(data_store.get('yolo_dir', DEFAULT_YOLO_DIR)).resolve()


EXPORT_TASK_DIRS = ('detect', 'classify')


def _resolve_yolo_subpath(yolo_dir: Path, raw_subpath: str) -> tuple[str, Path]:
    """Validate a relative subpath inside yolo_dir, rejecting absolute paths and `..` traversal."""
    if not raw_subpath or not isinstance(raw_subpath, str):
        raise ValueError("Missing path name")
    cleaned = raw_subpath.strip().replace('\\', '/').strip('/')
    if not cleaned:
        raise ValueError("Missing path name")
    p = Path(cleaned)
    if p.is_absolute() or any(part in {'', '.', '..'} for part in p.parts):
        raise ValueError(f"Invalid path: {raw_subpath!r}")
    yolo_resolved = yolo_dir.resolve()
    target = (yolo_resolved / p).resolve()
    if not target.is_relative_to(yolo_resolved) or target == yolo_resolved:
        raise ValueError(f"Path escapes yolo directory: {raw_subpath!r}")
    return target.relative_to(yolo_resolved).as_posix(), target


def _safe_child_path(base_dir: Path, name: str) -> Path:
    """Resolve a single-level child name inside base_dir, rejecting traversal or empty names."""
    if not name or not isinstance(name, str):
        raise ValueError("Missing path name")
    cleaned = name.strip()
    if not cleaned or cleaned in {'.', '..'} or Path(cleaned).name != cleaned:
        raise ValueError(f"Invalid name: {name!r}")
    base_resolved = base_dir.resolve()
    target = (base_resolved / cleaned).resolve()
    if target.parent != base_resolved:
        raise ValueError(f"Path escapes base directory: {name!r}")
    return target


def _resolve_export_output_path(yolo_dir: Path, folder_name: str, task_type: str) -> tuple[str, Path]:
    """Resolve an export dataset path under `<yolo_dir>/<task>/<leaf>` safely."""
    task = 'classify' if task_type == 'classify' else 'detect'
    if not folder_name or not isinstance(folder_name, str):
        raise ValueError("Missing path name")
    cleaned = folder_name.strip().replace('\\', '/').strip('/')
    if not cleaned:
        raise ValueError("Missing path name")

    if '/' in cleaned:
        parts = cleaned.split('/')
        if len(parts) != 2 or parts[0] not in EXPORT_TASK_DIRS:
            raise ValueError(f"Invalid export folder name: {folder_name!r}")
        leaf = parts[1]
    else:
        leaf = cleaned

    target = _safe_child_path(yolo_dir.resolve() / task, leaf)
    return f"{task}/{target.name}", target


def _resolve_training_dataset_path(
        yolo_dir: Path,
        folder_name: str,
        preferred_task: Optional[str] = None,
) -> tuple[str, Path]:
    """Resolve a dataset folder (`<task>/<leaf>` or `<leaf>`) inside `<yolo_dir>`."""
    if not folder_name or not isinstance(folder_name, str):
        raise ValueError("Missing path name")
    cleaned = folder_name.strip().replace('\\', '/').strip('/')
    if not cleaned:
        raise ValueError("Missing path name")

    yolo_resolved = yolo_dir.resolve()
    if '/' in cleaned:
        parts = cleaned.split('/')
        if len(parts) != 2 or parts[0] not in EXPORT_TASK_DIRS:
            raise ValueError(f"Invalid dataset folder name: {folder_name!r}")
        task, leaf = parts[0], parts[1]
        target = _safe_child_path(yolo_resolved / task, leaf)
        return f"{task}/{target.name}", target

    _safe_child_path(yolo_resolved, cleaned)

    pref = preferred_task if preferred_task in EXPORT_TASK_DIRS else None
    candidates: list[tuple[str, Path]] = []
    for t in EXPORT_TASK_DIRS:
        cand = _safe_child_path(yolo_resolved / t, cleaned)
        if (cand / 'config.json').is_file() and (cand / 'datasets').is_dir():
            candidates.append((t, cand))

    if pref:
        for t, cand in candidates:
            if t == pref:
                return f"{t}/{cand.name}", cand
    if len(candidates) == 1:
        t, cand = candidates[0]
        return f"{t}/{cand.name}", cand
    if len(candidates) > 1:
        candidates.sort(key=lambda item: (item[1] / 'config.json').stat().st_mtime, reverse=True)
        t, cand = candidates[0]
        return f"{t}/{cand.name}", cand

    fallback_task = pref or 'detect'
    return f"{fallback_task}/{cleaned}", _safe_child_path(yolo_resolved / fallback_task, cleaned)


_MAX_CACHED_DATASETS = 8


def _invalidate_cached_dataset(data_store: dict, target_path: Path) -> None:
    """Release and remove any cached MediaDataset matching `target_path`."""
    resolved = target_path.resolve()
    active = data_store.get('media')
    if active is not None and active.source_path.resolve() == resolved:
        try:
            active.release()
        except Exception:
            pass
        data_store['media'] = None

    lock = data_store.setdefault('_datasets_lock', threading.RLock())
    cache = data_store.setdefault('_datasets', {})
    with lock:
        ds = cache.pop(str(resolved), None)
        if ds is not None:
            try:
                ds.release()
            except Exception:
                pass


def _get_dataset(data_store: dict, source: Optional[str] = None) -> Optional[MediaDataset]:
    """Return the requested MediaDataset (LRU-cached per source) or active data_store['media']."""
    if not source:
        return data_store.get('media')

    media_dir = Path(data_store['media_dir'])
    target_path = _safe_child_path(media_dir, source)

    active = data_store.get('media')
    if active is not None and active.source_path.resolve() == target_path:
        return active

    lock = data_store.setdefault('_datasets_lock', threading.RLock())
    cache = data_store.setdefault('_datasets', {})
    key = str(target_path)
    with lock:
        ds = cache.pop(key, None)
        if ds is None:
            ds = MediaDataset(target_path)
        cache[key] = ds
        while len(cache) > _MAX_CACHED_DATASETS:
            oldest_key = next(iter(cache))
            evicted = cache.pop(oldest_key, None)
            if evicted is not None:
                try:
                    evicted.release()
                except Exception:
                    pass
        return ds


_TRAIN_CFG_DEFAULTS = {
    '1': {'value': "detect", 'option': ["detect"]},
    '2': {'value': "train", 'option': ["train"]},
    'model': {
        'value': "yolo11m.pt",
        'option': ["yolo11n.pt", "yolo11s.pt", "yolo11m.pt", "yolo11l.pt", "yolo11x.pt"],
    },
    'epochs': {'value': 100},
    'imgsz': {'value': 640},
    'batch': {'value': 16},
    'patience': {'value': 50},
    'device': {'value': 'auto'},
    'workers': {'value': 2},
    'name': {'value': 'train'},
    'exist_ok': {'value': False},
}


def _load_training_config(yolo_dir: Path) -> dict:
    loaded = json_load(yolo_dir / 'config.json', {})
    merged = {}
    for k, default_entry in _TRAIN_CFG_DEFAULTS.items():
        cur = loaded.get(k)
        if isinstance(cur, dict) and 'value' in cur:
            merged[k] = {**default_entry, **cur}
        elif cur is not None and not isinstance(cur, dict):
            merged[k] = {**default_entry, 'value': cur}
        else:
            merged[k] = dict(default_entry)
    return merged


def _get_hardware_info() -> dict:
    info = {'cuda': False, 'device_count': 0, 'devices': [], 'recommended': 'cpu'}
    try:
        import torch
        if torch.cuda.is_available():
            cnt = torch.cuda.device_count()
            devs = []
            for idx in range(cnt):
                name = torch.cuda.get_device_name(idx)
                vram_gb = None
                try:
                    props = torch.cuda.get_device_properties(idx)
                    vram_gb = round(props.total_memory / (1024 ** 3), 1)
                except Exception:
                    pass
                devs.append({'id': str(idx), 'name': name, 'vram_gb': vram_gb})
            info = {
                'cuda': True,
                'device_count': cnt,
                'devices': devs,
                'recommended': '0',
            }
    except Exception:
        pass
    return info


def _count_classify_split_images(split_dir: Path) -> int:
    if not split_dir.is_dir():
        return 0
    total = 0
    for sub in split_dir.iterdir():
        if sub.is_dir() and sub.name not in {'images', 'labels'} and not sub.name.startswith('.'):
            total += sum(1 for p in sub.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS)
    return total


def _list_exported_datasets(yolo_dir: Path) -> list[dict]:
    items: list[dict] = []
    if not yolo_dir.exists() or not yolo_dir.is_dir():
        return items
    for task_dir_name in EXPORT_TASK_DIRS:
        task_dir = yolo_dir / task_dir_name
        if not task_dir.exists() or not task_dir.is_dir():
            continue
        for entry in sorted(task_dir.iterdir(), key=lambda p: natural_sort_key(p.name)):
            if not entry.is_dir() or entry.name.startswith('.'):
                continue
            cfg_file = entry.resolve() / 'config.json'
            ds_dir = entry.resolve() / 'datasets'
            ready = cfg_file.is_file() and ds_dir.is_dir()
            meta = json_load(cfg_file, {}) if cfg_file.is_file() else {}
            if not ready and not (entry / 'model').exists():
                continue
            task_type = str(meta.get('task') or task_dir_name) if isinstance(meta, dict) else task_dir_name
            if task_type == 'classify':
                train_cnt = _count_classify_split_images(ds_dir / 'train')
                val_cnt = _count_classify_split_images(ds_dir / 'valid')
            else:
                train_cnt = len(list((ds_dir / 'train' / 'images').glob('*'))) if (ds_dir / 'train' / 'images').is_dir() else 0
                val_cnt = len(list((ds_dir / 'valid' / 'images').glob('*'))) if (ds_dir / 'valid' / 'images').is_dir() else 0
            names = meta.get('names', []) if isinstance(meta, dict) else []
            items.append({
                'name': f"{task_dir_name}/{entry.name}",
                'leaf_name': entry.name,
                'ready': ready,
                'task': task_type,
                'names': names if isinstance(names, list) else [],
                'nc': len(names) if isinstance(names, list) else 0,
                'base_frames': int(meta.get('base_frames', 0) or 0),
                'augmented_frames': int(meta.get('augmented_frames', 0) or 0),
                'total_images': int(meta.get('total_images', 0) or (train_cnt + val_cnt)),
                'train_images': train_cnt,
                'valid_images': val_cnt,
                'valid_ratio': float(meta.get('valid_ratio', 0.2) if isinstance(meta, dict) else 0.2),
                'preprocessing': meta.get('preprocessing') if isinstance(meta, dict) else None,
            })
    return items


def export_task(data_store: dict) -> None:
    export_data = data_store['export_dataset']
    params = export_data['parameters']
    media_dir = Path(data_store['media_dir'])

    print('parameters')
    pprint(params)

    try:
        input_list = []
        if params.get('all', False):
            media_names = get_media_list(media_dir)
            input_list = [media_dir / name for name in media_names]
        else:
            p = params.get('input_path')
            if p:
                input_list = [_safe_child_path(media_dir, p)]

        if not input_list:
            raise ValueError("No media found for export.")

        convert_to_detection_datasets(
            input_list,
            output_path=params['output_path'],
            valid_ratio=params.get('valid_ratio', 0.2),
            workers=params.get('workers', 4),
            progress_data=export_data,
            augmentation=params.get('augmentation'),
            preprocessing=params.get('preprocessing'),
        )

    except Exception as e:
        print(f"Export Error: {e}")
        export_data['status'] = 'error'
        export_data['result']['message'] = str(e)
    finally:
        export_data['threading'] = None


def _write_yolo_yaml(yaml_path: Path, dataset_dir: Path, names: list[str]) -> None:
    payload = {
        'path': dataset_dir.as_posix(),
        'train': 'train/images',
        'val': 'valid/images',
        'nc': len(names),
        'names': names,
    }
    try:
        import yaml
        with open(yaml_path, 'w', encoding='utf-8') as f:
            yaml.safe_dump(payload, f, sort_keys=False, allow_unicode=True)
    except ImportError:
        lines = [
            f"path: {json.dumps(payload['path'])}",
            "train: train/images",
            "val: valid/images",
            f"nc: {len(names)}",
            f"names: {json.dumps(names, ensure_ascii=False)}",
        ]
        yaml_path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


_ANSI_ESCAPE_RE = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|[\x00-\x08\x0b\x0c\x0e-\x1f]')
_EPOCH_PROGRESS_RE = re.compile(
    r"^\s*(\d+)/(\d+)\s+\S+\s+([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s+\d+\s+\d+:\s+(\d+)%"
)
_EPOCH_CLS_PROGRESS_RE = re.compile(
    r"^\s*(\d+)/(\d+)\s+\S+\s+([0-9.]+)\s+\d+\s+\d+:\s+(\d+)%"
)
_EPOCH_GENERIC_RE = re.compile(r"(\d+)/(\d+)\s+.*?\s+(\d+)%")
_VAL_ALL_RE = re.compile(
    r"^\s*all\s+(\d+)\s+(\d+)\s+([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)"
)
_VAL_CLS_ALL_RE = re.compile(
    r"^\s*all\s+([0-9.]+)\s+([0-9.]+)\s*$"
)
_TRANSIENT_PROGRESS_RE = re.compile(r"\d+%\s*[─━▏▎▍▌▋▊▉█-]+|\b\d+\.\d+it/s\b|\bScanning\b.*\d+%")


def _default_train_metrics() -> dict:
    return {
        'box_loss': None,
        'cls_loss': None,
        'dfl_loss': None,
        'precision': None,
        'recall': None,
        'map50': None,
        'map50_95': None,
        'best_map50': None,
    }


def _clean_yolo_log_line(raw: str, base_dir: Optional[Path] = None) -> str:
    if not raw:
        return ''
    cleaned = _ANSI_ESCAPE_RE.sub('', raw).strip()
    if not cleaned:
        return ''
    if base_dir is not None:
        bslash = str(base_dir)
        fslash = base_dir.as_posix()
        cleaned = cleaned.replace(bslash + '\\', '').replace(bslash + '/', '')
        cleaned = cleaned.replace(fslash + '/', '')
    return cleaned


def _is_transient_progress_line(msg: str) -> bool:
    return bool(_TRANSIENT_PROGRESS_RE.search(msg))


def _append_train_log(
        training: dict,
        msg: str,
        *,
        is_cr: bool = False,
        base_dir: Optional[Path] = None,
) -> str:
    cleaned = _clean_yolo_log_line(msg, base_dir=base_dir)
    if not cleaned:
        return ''
    logs = training.setdefault('logs', [])
    stamp = time.strftime('%H:%M:%S')
    formatted = f"[{stamp}] {cleaned}"

    transient = is_cr or _is_transient_progress_line(cleaned)
    if logs and training.get('_last_transient', False) and transient:
        logs[-1] = formatted
    else:
        logs.append(formatted)
        training['log_seq'] = int(training.get('log_seq', 0)) + 1
    training['_last_transient'] = bool(transient and is_cr)

    if len(logs) > 800:
        del logs[:-800]
    return cleaned


def _iter_process_chunks(stream):
    buf = []
    while True:
        ch = stream.read(1)
        if not ch:
            if buf:
                yield ''.join(buf), False
            break
        if ch == '\r':
            yield ''.join(buf), True
            buf.clear()
        elif ch == '\n':
            if buf:
                yield ''.join(buf), False
                buf.clear()
            else:
                yield '', False
        else:
            buf.append(ch)


def train_task(data_store: dict) -> None:
    training = data_store['training']
    training.setdefault('logs', [])
    training['_last_transient'] = False
    training['metrics'] = _default_train_metrics()
    parameters = training['parameters']
    training['result'] = {
        'current_epoch': 0,
        'total_epochs': 0,
        'epoch_percent': 0,
        'remaining': {'hours': 0, 'minutes': 0, 'seconds': 0},
        'percent': 0,
        'message': '...'
    }

    try:
        base_dir = _get_yolo_dir(data_store)
        base_dir.mkdir(parents=True, exist_ok=True)
        raw_folder_name = parameters.get('folder_name') or 'export_result'
        preferred_task = parameters.get('preferred_task')
        folder_name, export_dir = _resolve_training_dataset_path(
            base_dir, raw_folder_name, preferred_task=preferred_task
        )
        dataset_dir = export_dir / 'datasets'
        config_path = export_dir / 'config.json'
        yaml_path = base_dir / 'temp_data.yaml'

        if not config_path.exists() or not dataset_dir.exists():
            raise FileNotFoundError(
                f"Exported dataset '{folder_name}' not found. Please export dataset first."
            )

        export_meta = json_load(config_path, {})
        names = export_meta.get('names', []) if isinstance(export_meta, dict) else []
        if not names:
            raise ValueError(f"No classes found in {config_path}.")

        task_type = str(export_meta.get('task') or 'detect') if isinstance(export_meta, dict) else 'detect'
        if task_type != 'classify':
            task_type = 'detect'
            _write_yolo_yaml(yaml_path, dataset_dir, names)

        print('parameters')
        pprint(parameters)

        raw_model = str(parameters.get('model') or 'yolo11m.pt').strip()
        if task_type == 'classify' and raw_model in STANDARD_MODELS:
            raw_model = raw_model[:-3] + '-cls.pt'
        elif task_type == 'detect' and raw_model in STANDARD_CLS_MODELS:
            raw_model = raw_model.replace('-cls.pt', '.pt')

        resolved_model = resolve_model_path(raw_model, base_dir)
        model_arg = Path(resolved_model).as_posix() if Path(resolved_model).is_absolute() else resolved_model

        epochs = max(1, int(parameters.get('epochs', 100)))
        imgsz = max(32, int(parameters.get('imgsz', 224 if task_type == 'classify' else 640)))
        batch = int(parameters.get('batch', 16))
        patience = max(0, int(parameters.get('patience', 50)))
        workers = max(0, min(16, int(parameters.get('workers', 2))))
        device_raw = str(parameters.get('device') or 'auto').strip()
        run_name = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(parameters.get('name') or 'train').strip()).strip('._') or 'train'
        exist_ok = bool(parameters.get('exist_ok', False))
        raw_project = parameters.get('project') or f"{folder_name}/model"
        project, project_dir = _resolve_yolo_subpath(base_dir, raw_project)

        data_arg = dataset_dir.as_posix() if task_type == 'classify' else yaml_path.name
        cmd = [
            'yolo', task_type, 'train',
            f'model={model_arg}',
            f'data={data_arg}',
            f'epochs={epochs}',
            f'imgsz={imgsz}',
            f'batch={batch}',
            f'patience={patience}',
            f'workers={workers}',
            f'project={project_dir.as_posix()}',
            f'name={run_name}',
        ]
        if device_raw and device_raw.lower() != 'auto':
            cmd.append(f'device={device_raw}')
        if exist_ok:
            cmd.append('exist_ok=True')

        env = os.environ.copy()
        env['NO_COLOR'] = '1'
        env['TERM'] = 'dumb'

        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            encoding='utf-8',
            errors='replace',
            cwd=str(base_dir),
            env=env,
        )
        training['process'] = process
        training['status'] = 'running'
        training['result']['message'] = 'Training started...'
        sub_run = str(parameters.get('name') or 'train').strip() or 'train'
        training['save_dir'] = f"{project}/{sub_run}"

        start_time = time.time()
        metrics = training.setdefault('metrics', _default_train_metrics())

        if process.stdout is not None:
            for raw_chunk, is_cr in _iter_process_chunks(process.stdout):
                if training['status'] == 'stopped':
                    break
                if not raw_chunk and not is_cr:
                    training['_last_transient'] = False
                    continue

                cleaned = _append_train_log(training, raw_chunk, is_cr=is_cr, base_dir=base_dir)
                if not cleaned:
                    continue
                if not is_cr:
                    print(cleaned)

                training['result']['message'] = cleaned

                ep_match = _EPOCH_PROGRESS_RE.match(cleaned)
                cls_ep_match = None if ep_match else _EPOCH_CLS_PROGRESS_RE.match(cleaned)
                gen_match = ep_match or cls_ep_match or _EPOCH_GENERIC_RE.search(cleaned)
                if ep_match:
                    metrics['box_loss'] = round(float(ep_match.group(3)), 4)
                    metrics['cls_loss'] = round(float(ep_match.group(4)), 4)
                    metrics['dfl_loss'] = round(float(ep_match.group(5)), 4)
                elif cls_ep_match:
                    metrics['cls_loss'] = round(float(cls_ep_match.group(3)), 4)

                if gen_match:
                    current_epoch = int(gen_match.group(1))
                    total_epochs = max(1, int(gen_match.group(2)))
                    if ep_match:
                        epoch_percent = int(ep_match.group(6))
                    elif cls_ep_match:
                        epoch_percent = int(cls_ep_match.group(4))
                    else:
                        epoch_percent = int(gen_match.group(3))

                    total_progress_ratio = (current_epoch - 1 + (epoch_percent / 100.0)) / total_epochs
                    elapsed_time = time.time() - start_time
                    h, m, s = 0, 0, 0
                    if total_progress_ratio > 0.001:
                        estimated_total = elapsed_time / total_progress_ratio
                        remaining = max(0.0, estimated_total - elapsed_time)
                        m, s = divmod(remaining, 60)
                        h, m = divmod(m, 60)

                    training['result']['current_epoch'] = current_epoch
                    training['result']['total_epochs'] = total_epochs
                    training['result']['epoch_percent'] = epoch_percent
                    training['result']['remaining'] = {'hours': int(h), 'minutes': int(m), 'seconds': int(s)}
                    training['result']['percent'] = min(100, int(total_progress_ratio * 100))
                    continue

                val_match = _VAL_ALL_RE.match(cleaned)
                cls_val_match = None if val_match else _VAL_CLS_ALL_RE.match(cleaned)
                if val_match:
                    metrics['precision'] = round(float(val_match.group(3)), 4)
                    metrics['recall'] = round(float(val_match.group(4)), 4)
                    map50 = round(float(val_match.group(5)), 4)
                    map95 = round(float(val_match.group(6)), 4)
                    metrics['map50'] = map50
                    metrics['map50_95'] = map95
                    prev_best = metrics.get('best_map50')
                    if prev_best is None or map50 > prev_best:
                        metrics['best_map50'] = map50
                elif cls_val_match:
                    top1 = round(float(cls_val_match.group(1)), 4)
                    top5 = round(float(cls_val_match.group(2)), 4)
                    metrics['map50'] = top1
                    metrics['map50_95'] = top5
                    prev_best = metrics.get('best_map50')
                    if prev_best is None or top1 > prev_best:
                        metrics['best_map50'] = top1
                elif 'Results saved to ' in cleaned:
                    training['result']['percent'] = 100
                    saved_part = cleaned.split('Results saved to ', 1)[1].strip().strip("'\"")
                    cand = (base_dir / saved_part).resolve()
                    if cand.is_dir() and cand.is_relative_to(base_dir):
                        training['save_dir'] = cand.relative_to(base_dir).as_posix()

        return_code = process.wait()
        if training['status'] == 'stopped':
            training['result']['message'] = 'Training stopped by user'
        elif return_code == 0:
            training['status'] = 'completed'
            training['result']['percent'] = 100
            if not training['result']['message']:
                training['result']['message'] = 'Training completed successfully'
        else:
            training['status'] = 'error'
            training['result'][
                'message'] = f"Training failed (exit code {return_code}): {training['result']['message']}"

    except Exception as e:
        print(f"Training Error: {e}")
        training['status'] = 'error'
        training['result']['message'] = str(e)
        _append_train_log(training, f"Error: {e}")
    finally:
        training['process'] = None
        training['threading'] = None


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/get_media_list')
def api_get_media_list():
    data: dict = app.config['data']
    media_dir = Path(data['media_dir'])
    return jsonify(get_media_list(media_dir))


@app.route('/api/set_media')
def api_set_media():
    data: dict = app.config['data']
    source = request.args.get('source')
    if not source:
        return jsonify({'status': 'error', 'message': 'Missing source parameter'}), 400

    try:
        ds = _get_dataset(data, source)
        data['media'] = ds
        meta = ds.get_metadata()
        return jsonify({
            'status': 'success',
            **meta,
            'frame_keys': ds.get_frame_keys(),
            'annotated_keys': ds.get_annotated_frame_keys(),
        })
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400
    except FileNotFoundError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 404
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400


@app.route('/api/get_frame_keys')
def api_get_frame_keys():
    data: dict = app.config['data']
    source = request.args.get('source')
    try:
        media = _get_dataset(data, source)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    if media is None:
        return jsonify({
            'source': None,
            'media_type': None,
            'frame_keys': [],
            'annotated_keys': [],
            'fps': 0.0,
            'width': 0,
            'height': 0,
        })

    meta = media.get_metadata()
    return jsonify({
        **meta,
        'frame_keys': media.get_frame_keys(),
        'annotated_keys': media.get_annotated_frame_keys(),
    })


@app.route('/api/update_frame')
def api_update_frame():
    """
    /api/update_frame?frame_key=${frameKey}&source=${source}
    """
    data: dict = app.config['data']
    source = request.args.get('source')
    frame_key = request.args.get('frame_key')
    active_model = request.args.get('model') or None

    if not frame_key:
        return jsonify({'status': 'error', 'message': 'Missing frame_key'}), 400

    try:
        media = _get_dataset(data, source)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    if media is None:
        return jsonify({
            'status': 'error',
            'message': 'Media not initialized or server restarted'
        }), 400

    try:
        annotation = media.get_annotation(frame_key, active_model=active_model)
        return jsonify({
            'status': 'success',
            'source': media.source_path.name,
            'media_type': media.media_type,
            'frame_key': frame_key,
            'annotation': annotation
        })
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400
    except Exception as e:
        print(f"Frame Read Error: {e}")
        return jsonify({'status': 'error', 'message': str(e)}), 500


@app.route('/api/get_image')
def api_get_image():
    """Return image bytes for the requested source + frame_key (or active frame fallback)."""
    data: dict = app.config['data']
    source = request.args.get('source')
    frame_key = request.args.get('frame_key')

    try:
        media = _get_dataset(data, source)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    if media is None:
        blank = np.zeros((100, 100, 3), np.uint8)
        _, buffer = cv2.imencode('.jpg', blank)
        resp = Response(buffer.tobytes(), mimetype='image/jpeg')
        resp.headers['Cache-Control'] = 'no-store'
        return resp

    try:
        if frame_key:
            img_bytes, mimetype = media.get_image_bytes(frame_key)
        elif media.frame is not None:
            _, buffer = cv2.imencode('.jpg', media.frame)
            img_bytes, mimetype = buffer.tobytes(), 'image/jpeg'
        else:
            blank = np.zeros((100, 100, 3), np.uint8)
            _, buffer = cv2.imencode('.jpg', blank)
            img_bytes, mimetype = buffer.tobytes(), 'image/jpeg'
    except (FileNotFoundError, IndexError, ValueError) as e:
        return jsonify({'status': 'error', 'message': str(e)}), 404
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500

    resp = Response(img_bytes, mimetype=mimetype)
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/update_box', methods=['POST'])
def api_update_box():
    data_store: dict = app.config['data']
    req = request.get_json(silent=True) or {}
    frame_key = req.get('frame_key')
    box_id = req.get('box_id')
    xywhn = req.get('xywhn')
    detection_label = req.get('detection_label')
    source = req.get('source')

    if not all([frame_key, box_id, xywhn]):
        return jsonify({'error': 'Missing parameters'}), 400

    try:
        media = _get_dataset(data_store, source)
        if media is None:
            return jsonify({'error': 'No media loaded'}), 400
        clamped = media.update_box(frame_key, str(box_id), xywhn, detection_label=detection_label)

        return jsonify({
            'status': 'success',
            'box_id': str(box_id),
            'xywhn': clamped,
            'detection_label': detection_label
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/set_frame_boxes', methods=['POST'])
def api_set_frame_boxes():
    """Atomically replace all bounding boxes for a frame (copy from prev / undo / redo)."""
    data_store: dict = app.config['data']
    req = request.get_json(silent=True) or {}
    frame_key = req.get('frame_key')
    boxes = req.get('boxes', {})
    source = req.get('source')

    if not frame_key or not isinstance(boxes, dict):
        return jsonify({'error': 'Missing or invalid parameters'}), 400

    try:
        media = _get_dataset(data_store, source)
        if media is None:
            return jsonify({'error': 'No media loaded'}), 400
        saved = media.set_frame_boxes(frame_key, boxes)
        return jsonify({
            'status': 'success',
            'frame_key': frame_key,
            'boxes': saved
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/rename_box', methods=['POST'])
def api_rename_box():
    data_store: dict = app.config['data']
    req = request.get_json(silent=True) or {}
    frame_key = req.get('frame_key')
    box_id = req.get('box_id')
    new_box_id = req.get('new_box_id')
    source = req.get('source')

    if not all([frame_key, box_id, new_box_id]):
        return jsonify({'error': 'Missing parameters'}), 400

    try:
        media = _get_dataset(data_store, source)
        if media is None:
            return jsonify({'error': 'No media loaded'}), 400
        media.rename_box(frame_key, str(box_id), str(new_box_id))
        return jsonify({
            'status': 'success',
            'frame_key': frame_key,
            'box_id': str(box_id),
            'new_box_id': str(new_box_id)
        })
    except KeyError as e:
        return jsonify({'error': str(e)}), 404
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/remove_box', methods=['POST'])
def api_remove_box():
    data_store: dict = app.config['data']
    req = request.get_json(silent=True) or {}
    frame_key = req.get('frame_key')
    box_id = req.get('box_id')
    source = req.get('source')

    if not all([frame_key, box_id]):
        return jsonify({'error': 'Missing parameters'}), 400

    try:
        media = _get_dataset(data_store, source)
        if media is None:
            return jsonify({'error': 'No media loaded'}), 400
        media.remove_box(frame_key, str(box_id))
        return jsonify({
            'status': 'success',
            'frame_key': frame_key,
            'box_id': str(box_id)
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/load_detection_label', methods=['GET', 'POST'])
def api_load_detection_label():
    data_store: dict = app.config['data']
    media_dir = Path(data_store['media_dir'])
    config_path = resolve_workspace_config_path(media_dir, migrate=True)
    config = json_load(config_path, {'detection': {'names': []}}, True)
    names = config.setdefault('detection', {}).setdefault('names', [])

    if request.method == 'POST':
        req = request.get_json(silent=True) or {}
        action = req.get('action', 'add')
        label = (req.get('label') or '').strip()
        if label:
            if action == 'add' and label not in names:
                names.append(label)
                json_update(config_path, config)
            elif action == 'delete' and label in names:
                names.remove(label)
                json_update(config_path, config)
    else:
        new_label = request.args.get('new_label', None)
        if new_label is not None:
            cleaned = new_label.strip()
            if cleaned and cleaned not in names:
                names.append(cleaned)
                json_update(config_path, config)

    return jsonify({
        'status': 'success',
        'names': names,
    })


def _normalize_job_status(job_dict: dict) -> str:
    """Reconcile stale 'running' status if worker thread is no longer alive."""
    status = job_dict.get('status', 'idle')
    if status == 'running':
        t = job_dict.get('threading')
        if t is not None and not t.is_alive():
            status = 'idle'
            job_dict['status'] = 'idle'
    return status


@app.route('/api/jobs/status')
def api_jobs_status():
    """Return live snapshot of export, training, and predict background jobs for page reload sync."""
    data_store = app.config['data']

    exp = data_store.get('export_dataset') or {}
    exp_params = exp.get('parameters') or {}
    exp_res = exp.get('result') or {}

    trn = data_store.get('training') or {}
    trn_params = trn.get('parameters') or {}
    trn_res = trn.get('result') or {}

    prd = _ensure_predict_state(data_store)
    prd_params = prd.get('parameters') or {}
    prd_res = prd.get('result') or {}

    return jsonify({
        'status': 'success',
        'export_dataset': {
            'status': _normalize_job_status(exp),
            'folder_name': exp_params.get('folder_name', 'export_result'),
            'progress': exp_res.get('percent', 0),
            'message': exp_res.get('message', ''),
        },
        'training': {
            'status': _normalize_job_status(trn),
            'folder_name': trn_params.get('folder_name', 'export_result'),
            'model': trn_params.get('model', 'yolo11m.pt'),
            'progress': trn_res.get('percent', 0),
            'epoch': trn_res.get('current_epoch', 0),
            'total_epochs': trn_res.get('total_epochs', 0),
            'remaining': trn_res.get('remaining', {}),
            'message': trn_res.get('message', ''),
            'logs': list(trn.get('logs') or []),
            'metrics': dict(trn.get('metrics') or {}),
            'save_dir': trn.get('save_dir', ''),
        },
        'predict': {
            'status': _normalize_job_status(prd),
            'source': prd_params.get('source', ''),
            'model': prd_params.get('model', 'yolo11m.pt'),
            'mode': prd_params.get('mode', 'frame'),
            'progress': prd_res.get('percent', 0),
            'processed': prd_res.get('processed', 0),
            'total': prd_res.get('total', 0),
            'message': prd_res.get('message', ''),
        },
    })


##################### export_dataset ############################
@app.route('/api/detect/export_dataset/start', methods=['POST'])
def api_detect_export_dataset_start():
    data_store = app.config['data']
    export_dataset = data_store['export_dataset']
    media: Optional[MediaDataset] = data_store.get('media')

    req = request.get_json(silent=True) or {}
    folder_name = req.get('folder_name') or req.get('output_path') or 'export_result'
    is_all = bool(req.get('all', False))
    source = req.get('source') or (media.source_path.name if media else None)

    pre_cfg = sanitize_preprocess_config(req.get('preprocessing'))
    aug_cfg = sanitize_aug_config(req.get('augmentation'))
    task_type = get_export_task_type(pre_cfg)

    try:
        yolo_dir = _get_yolo_dir(data_store)
        rel_folder, output_path = _resolve_export_output_path(yolo_dir, folder_name, task_type)
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    default_val_ratio = float(data_store.get('default_valid_ratio', 0.2))
    default_workers = int(data_store.get('export_workers', 4))
    raw_val_ratio = req.get('valid_ratio')
    raw_workers = req.get('workers')

    valid_ratio = max(0.0, min(0.95, float(default_val_ratio if raw_val_ratio is None else raw_val_ratio)))

    jobs_lock = data_store.setdefault('_jobs_lock', threading.RLock())
    with jobs_lock:
        if export_dataset['status'] == 'running':
            if export_dataset['threading'] and export_dataset['threading'].is_alive():
                return jsonify({'status': 'error', 'message': 'Export in progress'})
        export_dataset['status'] = 'running'
    export_dataset['result'] = {
        'percent': 0,
        'message': 'Initializing...'
    }
    export_dataset['parameters'] = {
        'folder_name': rel_folder,
        'output_path': output_path,
        'all': is_all,
        'input_path': source,
        'valid_ratio': valid_ratio,
        'workers': max(1, int(default_workers if raw_workers is None else raw_workers)),
        'preprocessing': pre_cfg,
        'augmentation': aug_cfg,
    }
    t = threading.Thread(target=export_task, args=(data_store,), daemon=True)
    export_dataset['threading'] = t
    t.start()
    return jsonify({'status': 'success', 'message': 'Export started'})


@app.route('/api/detect/export_dataset/preview', methods=['POST'])
def api_detect_export_dataset_preview():
    """Generate a single live preview of augmentation + recomputed boxes on a frame."""
    data_store = app.config['data']
    req = request.get_json(silent=True) or {}
    source = req.get('source')
    frame_key = req.get('frame_key')

    try:
        media = _get_dataset(data_store, source)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    if media is None:
        return jsonify({'status': 'error', 'message': 'No media loaded'}), 400

    keys = media.get_frame_keys()
    if not keys:
        return jsonify({'status': 'error', 'message': 'No frames available'}), 400
    if not frame_key or frame_key not in keys:
        annotated = media.get_annotated_frame_keys()
        frame_key = annotated[0] if annotated else keys[0]

    frame = media.read_frame(frame_key)
    if frame is None:
        return jsonify({'status': 'error', 'message': f'Unable to read frame: {frame_key}'}), 404

    ann = media.get_annotation(frame_key)
    raw_boxes = ann.get('boxes', {})
    box_items = []
    for box_id, info in raw_boxes.items():
        xywhn = info.get('xywhn')
        label = info.get('detection', {}).get('label') or str(box_id)
        if xywhn and len(xywhn) == 4:
            box_items.append((label, [float(v) for v in xywhn]))

    orig_h, orig_w = frame.shape[:2]
    pre_cfg = sanitize_preprocess_config(req.get('preprocessing'))
    task_type = get_export_task_type(pre_cfg)
    raw_aug = req.get('augmentation')
    aug_cfg = sanitize_aug_config(raw_aug)
    do_aug = bool(aug_cfg.get('enabled', False)) and has_any_active_transform(aug_cfg)
    sampled = sample_random_params(aug_cfg) if do_aug else {
        'hflip': False, 'vflip': False, 'rot90_mode': 'none',
        'angle_deg': 0.0, 'shear_x_deg': 0.0, 'shear_y_deg': 0.0,
        'sat_scale': 1.0, 'exposure_stops': 0.0, 'brightness_delta': 0.0, 'hue_shift_deg': 0.0,
    }

    preview_mode = str(req.get('preview_mode') or 'sample').strip().lower()
    patch_count = 1
    chosen_suffix = ''
    chosen_label = ''

    if preview_mode == 'overview' and not is_isolate_objects_active(pre_cfg):
        vis = frame.copy()
        if is_static_crop_active(pre_cfg) or is_tile_active(pre_cfg):
            dark = (vis.astype(np.float32) * 0.42).astype(np.uint8)
            wins = compute_inference_windows(orig_w, orig_h, pre_cfg)
            patch_count = len(wins)
            for wx1, wy1, wx2, wy2 in wins:
                dark[wy1:wy2, wx1:wx2] = vis[wy1:wy2, wx1:wx2]
            vis = dark
            thickness_grid = max(2, int(round(min(orig_h, orig_w) / 320)))
            for idx_w, (wx1, wy1, wx2, wy2) in enumerate(wins):
                cv2.rectangle(vis, (wx1, wy1), (wx2 - 1, wy2 - 1), (255, 196, 0), thickness_grid)
                if len(wins) > 1:
                    cv2.putText(
                        vis, f"T{idx_w + 1}", (wx1 + 6, wy1 + 22),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 196, 0), max(1, thickness_grid - 1), cv2.LINE_AA
                    )
        aug_boxes = box_items
        thickness = max(2, int(round(min(orig_h, orig_w) / 240)))
        for label, (ncx, ncy, nw, nh) in aug_boxes:
            bw, bh = nw * orig_w, nh * orig_h
            x1 = int(round(ncx * orig_w - bw / 2.0))
            y1 = int(round(ncy * orig_h - bh / 2.0))
            x2 = int(round(x1 + bw))
            y2 = int(round(y1 + bh))
            cv2.rectangle(vis, (x1, y1), (x2, y2), (46, 204, 113), thickness)
        out_h, out_w = vis.shape[:2]
    elif task_type == 'classify':
        iso_samples = isolate_objects_from_frame(frame, box_items, pre_cfg)
        patch_count = len(iso_samples)
        if iso_samples:
            req_idx = req.get('tile_index')
            pick_idx = int(req_idx) % len(iso_samples) if isinstance(req_idx, int) else int(time.time() * 1000) % len(iso_samples)
            picked = iso_samples[pick_idx]
            chosen_suffix = picked.suffix
            chosen_label = str(picked.label)
            base_img = picked.image
            if do_aug:
                base_img, _ = apply_sampled_params(
                    base_img,
                    [(chosen_label, [0.5, 0.5, 1.0, 1.0])],
                    sampled,
                    border_value=aug_cfg['border_value'],
                    min_visibility=0.01,
                    min_box_px=1.0,
                )
            vis = base_img.copy()
            aug_boxes = [(chosen_label, [0.5, 0.5, 1.0, 1.0])]
        else:
            vis = frame.copy()
            aug_boxes = []
        out_h, out_w = vis.shape[:2]
    else:
        patches = generate_detection_patches(
            frame,
            box_items,
            pre_cfg,
            keep_all_for_preview=True,
        )
        patch_count = len(patches)
        non_empty = [p for p in patches if p.boxes]
        pool = non_empty if non_empty else patches
        if pool:
            req_idx = req.get('tile_index')
            pick_idx = int(req_idx) % len(pool) if isinstance(req_idx, int) else int(time.time() * 1000) % len(pool)
            picked = pool[pick_idx]
            chosen_suffix = picked.suffix
            base_img, base_boxes = picked.image, picked.boxes
        else:
            base_img, base_boxes = frame, box_items

        if do_aug:
            aug_img, aug_boxes = apply_sampled_params(
                base_img,
                base_boxes,
                sampled,
                border_value=aug_cfg['border_value'],
                min_visibility=aug_cfg['min_visibility'],
                min_box_px=aug_cfg['min_box_px'],
            )
        else:
            aug_img, aug_boxes = base_img, base_boxes

        vis = aug_img.copy()
        out_h, out_w = vis.shape[:2]
        thickness = max(2, int(round(min(out_h, out_w) / 220)))
        for label, (ncx, ncy, nw, nh) in aug_boxes:
            bw, bh = nw * out_w, nh * out_h
            x1 = int(round(ncx * out_w - bw / 2.0))
            y1 = int(round(ncy * out_h - bh / 2.0))
            x2 = int(round(x1 + bw))
            y2 = int(round(y1 + bh))
            cv2.rectangle(vis, (x1, y1), (x2, y2), (46, 204, 113), thickness)
            cv2.putText(
                vis, str(label), (x1, max(16, y1 - 5)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (46, 204, 113), max(1, thickness - 1), cv2.LINE_AA
            )

    ok, buf = cv2.imencode('.jpg', vis, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    if not ok:
        return jsonify({'status': 'error', 'message': 'Failed to encode preview'}), 500

    b64 = base64.b64encode(buf.tobytes()).decode('ascii')
    return jsonify({
        'status': 'success',
        'frame_key': frame_key,
        'task': task_type,
        'image': f"data:image/jpeg;base64,{b64}",
        'box_count': len(aug_boxes),
        'orig_size': [orig_w, orig_h],
        'output_size': [out_w, out_h],
        'patch_count': patch_count,
        'patch_suffix': chosen_suffix,
        'class_label': chosen_label,
        'sampled': sampled,
    })


@app.route('/api/detect/export_dataset/stop', methods=['POST'])
def api_detect_export_dataset_stop():
    data_store = app.config['data']
    export_dataset = data_store['export_dataset']

    if export_dataset['status'] == 'running':
        export_dataset['status'] = 'stopped'
        export_dataset['result']['message'] = 'Stopping...'
        return jsonify({'status': 'success', 'message': 'Stop signal sent'})

    return jsonify({'status': 'idle', 'message': 'Not running'})


@app.route('/api/detect/export_dataset/stream')
def api_detect_export_dataset_stream():
    data_store = app.config['data']
    export_dataset = data_store['export_dataset']

    def generate():
        last_dump = None
        while True:
            current_status = export_dataset['status']
            current_result = export_dataset['result']

            payload = {
                'status': current_status,
                'progress': current_result.get('percent', 0),
                'message': current_result.get('message', '')
            }

            current_dump = json.dumps(payload)

            if current_dump != last_dump:
                yield f"data: {current_dump}\n\n"
                last_dump = current_dump

            if current_status in ['completed', 'error', 'stopped']:
                break

            time.sleep(0.5)

    return Response(generate(), mimetype='text/event-stream')


##################### training ############################
@app.route('/api/detect/training/start', methods=['POST'])
def api_detect_training_start():
    data_store = app.config['data']
    training = data_store['training']

    if training['status'] == 'running':
        if training['threading'] and training['threading'].is_alive():
            return jsonify({'status': 'error', 'message': 'Training is already in progress'})

    req = request.get_json(silent=True) or {}
    raw_folder_name = (req.get('folder_name') or 'export_result').strip()
    preferred_task = (req.get('task') or '').strip().lower() or None
    yolo_dir = _get_yolo_dir(data_store)
    try:
        folder_name, _ = _resolve_training_dataset_path(
            yolo_dir, raw_folder_name, preferred_task=preferred_task
        )
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    cfg = _load_training_config(yolo_dir)
    chosen_model = (req.get('model') or cfg.get('model', {}).get('value', 'yolo11m.pt')).strip()
    try:
        resolve_model_path(chosen_model, yolo_dir)
    except (ValueError, FileNotFoundError) as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    def _pick_int(key: str, default_val: int) -> int:
        v = req.get(key)
        if v is None or v == '':
            v = cfg.get(key, {}).get('value', default_val)
        return int(v)

    raw_dev = req.get('device')
    if raw_dev is None or raw_dev == '':
        raw_dev = cfg.get('device', {}).get('value', 'auto')

    raw_name = req.get('name')
    if raw_name is None or str(raw_name).strip() == '':
        raw_name = cfg.get('name', {}).get('value', 'train')
    clean_run_name = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(raw_name).strip()).strip('._') or 'train'

    raw_exist_ok = req.get('exist_ok')
    if raw_exist_ok is None:
        raw_exist_ok = cfg.get('exist_ok', {}).get('value', False)

    try:
        raw_project = req.get('project') or f"{folder_name}/model"
        project_rel, _ = _resolve_yolo_subpath(yolo_dir, raw_project)
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    training['parameters'] = {
        'folder_name': folder_name,
        'preferred_task': preferred_task,
        'model': chosen_model,
        'epochs': max(1, _pick_int('epochs', 100)),
        'imgsz': max(32, _pick_int('imgsz', 640)),
        'batch': _pick_int('batch', 16),
        'patience': max(0, _pick_int('patience', 50)),
        'workers': max(0, min(16, _pick_int('workers', 2))),
        'device': str(raw_dev).strip() or 'auto',
        'name': clean_run_name,
        'exist_ok': bool(raw_exist_ok),
        'project': project_rel,
    }

    training['status'] = 'running'
    training['process'] = None
    training['_last_transient'] = False
    training['save_dir'] = f"{project_rel}/{training['parameters'].get('name', 'train')}"
    training['metrics'] = _default_train_metrics()
    training['logs'] = [f"[{time.strftime('%H:%M:%S')}] Initializing training sequence..."]
    training['log_seq'] = 1
    training['result'] = {
        'current_epoch': 0,
        'total_epochs': 0,
        'epoch_percent': 0,
        'remaining': {'hours': 0, 'minutes': 0, 'seconds': 0},
        'percent': 0,
        'message': 'Initializing training...'
    }

    try:
        t = threading.Thread(target=train_task, args=(data_store,), daemon=True)
        training['threading'] = t
        t.start()
        return jsonify({'status': 'success', 'message': 'Training started successfully'})
    except Exception as e:
        training['status'] = 'error'
        training['result']['message'] = str(e)
        return jsonify({'status': 'error', 'message': f'Failed to start training: {e}'}), 500


@app.route('/api/detect/training/stop', methods=['POST'])
def api_detect_training_stop():
    data_store = app.config['data']
    training = data_store['training']

    if training['status'] == 'running':
        training['status'] = 'stopped'

        proc = training.get('process')
        if proc and proc.poll() is None:
            try:
                if os.name == 'nt':
                    subprocess.run(
                        ['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                else:
                    proc.terminate()
            except Exception as e:
                print(f"Error terminating process: {e}")

        training['result']['message'] = 'Training stopped by user'
        return jsonify({'status': 'success', 'message': 'Stop signal sent'})

    return jsonify({'status': 'idle', 'message': 'Training is not running'})


@app.route('/api/detect/training/stream')
def api_detect_training_stream():
    data_store = app.config['data']
    training = data_store['training']

    def generate():
        last_sig = None
        sent_seq = 0
        last_tail = ''
        while True:
            current_status = training.get('status', 'idle')
            current_result = training.get('result', {})
            logs_snapshot = list(training.get('logs') or [])
            total_logs = len(logs_snapshot)
            total_seq = int(training.get('log_seq', total_logs))

            reset_logs = False
            if total_seq < sent_seq:
                sent_seq = 0
                reset_logs = True

            delta = total_seq - sent_seq
            if delta > total_logs:
                reset_logs = True
                new_lines = logs_snapshot
            elif delta > 0:
                new_lines = logs_snapshot[-delta:]
            else:
                new_lines = []

            replace_last = False
            if not new_lines and total_logs > 0 and logs_snapshot[-1] != last_tail:
                replace_last = True
                new_lines = [logs_snapshot[-1]]

            sent_seq = total_seq
            last_tail = logs_snapshot[-1] if total_logs > 0 else ''

            payload = {
                'status': current_status,
                'progress': current_result.get('percent', 0),
                'epoch': current_result.get('current_epoch', 0),
                'total_epochs': current_result.get('total_epochs', 0),
                'epoch_percent': current_result.get('epoch_percent', 0),
                'remaining': current_result.get('remaining', {}),
                'message': current_result.get('message', ''),
                'metrics': dict(training.get('metrics') or {}),
                'save_dir': training.get('save_dir', ''),
                'reset_logs': reset_logs,
                'replace_last': replace_last,
                'new_logs': new_lines,
            }

            sig = (
                current_status,
                payload['progress'],
                payload['epoch'],
                payload['epoch_percent'],
                payload['message'],
                total_seq,
                last_tail,
            )

            if sig != last_sig or new_lines:
                yield f"data: {json.dumps(payload)}\n\n"
                last_sig = sig

            if current_status in ['completed', 'error', 'stopped']:
                break

            time.sleep(0.35)

    return Response(generate(), mimetype='text/event-stream')


@app.route('/api/detect/training/logs/clear', methods=['POST'])
def api_detect_training_logs_clear():
    data_store = app.config['data']
    training = data_store['training']
    training['logs'] = []
    training['_last_transient'] = False
    return jsonify({'status': 'success'})


def _resolve_latest_train_run_dir(yolo_dir: Path, save_dir_hint: str = '', folder_hint: str = '') -> Optional[Path]:
    yolo_resolved = yolo_dir.resolve()
    if save_dir_hint:
        cand = (yolo_resolved / save_dir_hint).resolve()
        if cand.is_dir() and cand.is_relative_to(yolo_resolved):
            return cand

    search_roots = []
    if folder_hint:
        try:
            _, resolved_folder = _resolve_training_dataset_path(yolo_resolved, folder_hint)
            f_dir = resolved_folder / 'model'
            if f_dir.is_dir():
                search_roots.append(f_dir)
        except ValueError:
            pass
    if yolo_resolved.is_dir():
        for pattern in ('*/*/model', '*/model'):
            for p in yolo_resolved.glob(pattern):
                if p.is_dir() and p not in search_roots:
                    search_roots.append(p)

    candidates = []
    for root in search_roots:
        for sub in root.iterdir():
            if sub.is_dir():
                candidates.append(sub)
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


@app.route('/api/detect/training/artifacts')
def api_detect_training_artifacts():
    data_store = app.config['data']
    yolo_dir = _get_yolo_dir(data_store).resolve()
    training = data_store.get('training') or {}
    folder = (request.args.get('folder') or training.get('parameters', {}).get('folder_name') or '').strip()
    save_dir = (request.args.get('save_dir') or training.get('save_dir') or '').strip()

    run_dir = _resolve_latest_train_run_dir(yolo_dir, save_dir_hint=save_dir, folder_hint=folder)
    if run_dir is None or not run_dir.is_dir():
        return jsonify({'status': 'success', 'run_dir': '', 'charts': []})

    chart_names = [
        ('results.png', 'Training Curves (Loss & mAP)'),
        ('confusion_matrix_normalized.png', 'Confusion Matrix (Normalized)'),
        ('confusion_matrix.png', 'Confusion Matrix'),
        ('PR_curve.png', 'Precision-Recall Curve'),
        ('F1_curve.png', 'F1-Confidence Curve'),
        ('labels.jpg', 'Dataset Labels Distribution'),
        ('val_batch0_pred.jpg', 'Validation Predictions Sample'),
    ]
    charts = []
    rel_run = run_dir.relative_to(yolo_dir).as_posix()
    for fname, title in chart_names:
        fpath = run_dir / fname
        if fpath.is_file():
            charts.append({
                'name': fname,
                'title': title,
                'rel_path': f"{rel_run}/{fname}",
                'mtime': int(fpath.stat().st_mtime),
            })
    return jsonify({'status': 'success', 'run_dir': rel_run, 'charts': charts})


@app.route('/api/detect/training/artifact_image')
def api_detect_training_artifact_image():
    data_store = app.config['data']
    yolo_dir = _get_yolo_dir(data_store).resolve()
    rel = (request.args.get('path') or '').strip()
    if not rel:
        return jsonify({'status': 'error', 'message': 'Missing path'}), 400
    target = (yolo_dir / rel).resolve()
    if not target.is_relative_to(yolo_dir) or not target.is_file():
        return jsonify({'status': 'error', 'message': 'Artifact not found'}), 404
    if target.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp'}:
        return jsonify({'status': 'error', 'message': 'Unsupported file type'}), 400
    resp = send_file(str(target))
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


@app.route('/api/detect/config', methods=['GET', 'POST'])
def api_detect_config():
    data_store = app.config['data']
    yolo_dir = _get_yolo_dir(data_store)
    config_path = yolo_dir / 'config.json'

    if request.method == 'POST':
        req_data = request.get_json(silent=True) or {}
        new = {}
        model = req_data.get('model')
        if model:
            cleaned_model = str(model).strip()
            try:
                resolve_model_path(cleaned_model, yolo_dir)
            except (ValueError, FileNotFoundError) as e:
                return jsonify({'status': 'error', 'message': str(e)}), 400
            new['model/value'] = cleaned_model

        if req_data.get('epochs') is not None:
            new['epochs/value'] = max(1, int(req_data['epochs']))
        if req_data.get('imgsz') is not None:
            new['imgsz/value'] = max(32, int(req_data['imgsz']))
        if req_data.get('batch') is not None:
            b_val = int(req_data['batch'])
            new['batch/value'] = -1 if b_val < 1 else b_val
        if req_data.get('patience') is not None:
            new['patience/value'] = max(0, int(req_data['patience']))
        if req_data.get('workers') is not None:
            new['workers/value'] = max(0, min(16, int(req_data['workers'])))
        if req_data.get('device') is not None:
            new['device/value'] = str(req_data['device']).strip() or 'auto'
        if req_data.get('name') is not None:
            clean_name = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(req_data['name']).strip()).strip('._') or 'train'
            new['name/value'] = clean_name
        if req_data.get('exist_ok') is not None:
            new['exist_ok/value'] = bool(req_data['exist_ok'])

        if new:
            yolo_dir.mkdir(parents=True, exist_ok=True)
            json_update(config_path, new, deep='/')

    config = _load_training_config(yolo_dir)
    return jsonify({
        'status': 'success',
        'config': config,
        'models': list_available_models(yolo_dir),
        'datasets': _list_exported_datasets(yolo_dir),
        'hardware': _get_hardware_info(),
    })


##################### auto-predict ############################
def _ensure_predict_state(data_store: dict) -> dict:
    p = data_store.setdefault('predict', {})
    p.setdefault('status', 'idle')
    p.setdefault('threading', None)
    p.setdefault('parameters', {})
    if not isinstance(p.get('result'), dict):
        p['result'] = {'percent': 0, 'processed': 0, 'total': 0, 'message': ''}
    return p


@app.route('/api/detect/predict/models')
def api_detect_predict_models():
    data_store = app.config['data']
    yolo_dir = _get_yolo_dir(data_store)
    return jsonify({
        'status': 'success',
        'models': list_available_models(yolo_dir),
    })


@app.route('/api/detect/predict/start', methods=['POST'])
def api_detect_predict_start():
    data_store = app.config['data']
    predict_state = _ensure_predict_state(data_store)

    req = request.get_json(silent=True) or {}
    source = req.get('source')
    try:
        media = _get_dataset(data_store, source)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    if media is None:
        return jsonify({'status': 'error', 'message': 'No media loaded'}), 400

    yolo_dir = _get_yolo_dir(data_store)
    default_pred_model = str(data_store.get('default_predict_model') or 'yolo11m.pt')
    default_pred_imgsz = int(data_store.get('default_predict_imgsz', 640))

    raw_model_name = req.get('model') or default_pred_model
    try:
        model_path = resolve_model_path(raw_model_name, yolo_dir)
    except (ValueError, FileNotFoundError) as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400
    model_name = normalize_model_key(raw_model_name)

    mode = req.get('mode', 'frame')
    if mode not in ('frame', 'all'):
        return jsonify({'status': 'error', 'message': f"Invalid predict mode: {mode!r}"}), 400

    raw_imgsz = req.get('imgsz')
    conf = MIN_PREDICT_CONF
    imgsz = max(32, int(default_pred_imgsz if raw_imgsz is None else raw_imgsz))
    frame_key = req.get('frame_key')
    overwrite = bool(req.get('overwrite', mode == 'frame'))

    jobs_lock = data_store.setdefault('_jobs_lock', threading.RLock())
    with jobs_lock:
        if predict_state.get('status') == 'running':
            t = predict_state.get('threading')
            if t and t.is_alive():
                return jsonify({'status': 'error', 'message': 'Prediction is already running'})
        predict_state['status'] = 'running'
    predict_state['result'] = {
        'percent': 0,
        'processed': 0,
        'total': 0,
        'message': 'Initializing prediction...',
    }
    predict_state['parameters'] = {
        'source': media.source_path.name,
        'source_path': str(media.source_path),
        'model': model_name,
        'model_path': model_path,
        'conf': conf,
        'imgsz': imgsz,
        'mode': mode,
        'frame_key': frame_key,
        'overwrite': overwrite,
    }

    t = threading.Thread(target=predict_task, args=(data_store,), daemon=True)
    predict_state['threading'] = t
    t.start()
    return jsonify({'status': 'success', 'message': 'Prediction started'})


@app.route('/api/detect/predict/stop', methods=['POST'])
def api_detect_predict_stop():
    data_store = app.config['data']
    predict_state = _ensure_predict_state(data_store)

    if predict_state.get('status') == 'running':
        predict_state['status'] = 'stopped'
        predict_state['result']['message'] = 'Stopping...'
        return jsonify({'status': 'success', 'message': 'Stop signal sent'})

    return jsonify({'status': 'idle', 'message': 'Prediction is not running'})


@app.route('/api/detect/predict/stream')
def api_detect_predict_stream():
    data_store = app.config['data']
    predict_state = _ensure_predict_state(data_store)

    def generate():
        last_dump = None
        while True:
            current_status = predict_state.get('status', 'idle')
            current_result = predict_state.get('result', {})

            payload = {
                'status': current_status,
                'progress': current_result.get('percent', 0),
                'processed': current_result.get('processed', 0),
                'total': current_result.get('total', 0),
                'message': current_result.get('message', ''),
            }

            current_dump = json.dumps(payload)
            if current_dump != last_dump:
                yield f"data: {current_dump}\n\n"
                last_dump = current_dump

            if current_status in ['completed', 'error', 'stopped']:
                break

            time.sleep(0.3)

    return Response(generate(), mimetype='text/event-stream')


@app.route('/api/detect/predict/clear', methods=['POST'])
def api_detect_predict_clear():
    data_store = app.config['data']
    req = request.get_json(silent=True) or {}
    source = req.get('source')
    frame_key = req.get('frame_key')
    raw_model = req.get('model')
    all_models = bool(req.get('all_models', False))
    target_model = None if all_models or not raw_model else normalize_model_key(raw_model)

    try:
        media = _get_dataset(data_store, source)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    if media is None:
        return jsonify({'status': 'error', 'message': 'No media loaded'}), 400

    try:
        removed = clear_predictions(media.detection_dir, frame_key=frame_key, model_name=target_model)
        detections = (
            media.get_annotation(frame_key, active_model=raw_model).get('detections')
            if frame_key else None
        )
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400
    return jsonify({
        'status': 'success',
        'removed': removed,
        'detections': detections,
    })


@app.route('/api/detect/predict/dismiss', methods=['POST'])
def api_detect_predict_dismiss():
    data_store = app.config['data']
    req = request.get_json(silent=True) or {}
    source = req.get('source')
    frame_key = req.get('frame_key')
    index = req.get('index', None)
    raw_model = req.get('model')

    if not frame_key:
        return jsonify({'status': 'error', 'message': 'Missing frame_key'}), 400

    try:
        media = _get_dataset(data_store, source)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    if media is None:
        return jsonify({'status': 'error', 'message': 'No media loaded'}), 400

    try:
        updated_det = dismiss_prediction(
            media.detection_dir,
            frame_key,
            int(index) if index is not None else None,
            model_name=raw_model,
        )
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400
    remaining_boxes = updated_det.get('result', {}).get('boxes', [])
    return jsonify({
        'status': 'success',
        'remaining': remaining_boxes,
        'detections': updated_det,
    })


##################### workspace & upload ############################
_WIN_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED_NAMES = {
    'CON', 'PRN', 'AUX', 'NUL',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
}


def _sanitize_upload_name(raw_name: str) -> str:
    """Sanitize a filename or single folder name while preserving Unicode characters."""
    if not raw_name or not isinstance(raw_name, str):
        raise ValueError("Empty name")
    base = Path(raw_name.replace('\\', '/')).name.strip()
    cleaned = _WIN_INVALID_CHARS.sub('_', base).strip('. ')
    if not cleaned or cleaned in {'.', '..'} or cleaned.lower() == METADATA_DIR_NAME.lower():
        raise ValueError(f"Invalid filename: {raw_name!r}")
    stem = cleaned.split('.')[0].upper()
    if stem in _WIN_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def _resolve_conflict_path(dest: Path, conflict_mode: str) -> Optional[Path]:
    """Resolve an upload destination according to conflict_mode ('rename' | 'overwrite' | 'skip')."""
    if not dest.exists() or conflict_mode == 'overwrite':
        return dest
    if conflict_mode == 'skip':
        return None
    stem = dest.stem
    suffix = dest.suffix
    idx = 1
    while True:
        candidate = dest.with_name(f"{stem}_{idx}{suffix}")
        if not candidate.exists():
            return candidate
        idx += 1


def _can_change_workspace(data_store: dict) -> bool:
    if data_store.get('allow_remote_dir_change', False):
        return True
    fwd = request.headers.get('X-Forwarded-For')
    if fwd:
        client_ip = fwd.split(',')[0].strip()
        if client_ip not in {'127.0.0.1', '::1', 'localhost'}:
            return False
    return request.remote_addr in {'127.0.0.1', '::1', 'localhost', None}


def _any_background_job_running(data_store: dict) -> Optional[str]:
    for job_key, label in (
            ('export_dataset', 'Export'),
            ('training', 'Training'),
            ('predict', 'Auto-Predict'),
    ):
        state = data_store.get(job_key) or {}
        if state.get('status') == 'running':
            t = state.get('threading')
            if t is None or t.is_alive():
                return label
    return None


def _release_all_datasets(data_store: dict) -> None:
    lock = data_store.setdefault('_datasets_lock', threading.RLock())
    with lock:
        active = data_store.get('media')
        if active is not None:
            try:
                active.release()
            except Exception as e:
                print(f"Error releasing active media: {e}")
        data_store['media'] = None

        cache = data_store.get('_datasets') or {}
        for ds in list(cache.values()):
            try:
                ds.release()
            except Exception as e:
                print(f"Error releasing cached media: {e}")
        cache.clear()


def switch_media_dir(data_store: dict, new_dir: Path | str, create_if_missing: bool = True) -> Path:
    """Switch active media_dir cleanly, release cached datasets, and persist to Config if attached."""
    if not new_dir or not str(new_dir).strip():
        raise ValueError("media_dir path cannot be empty")
    target = Path(str(new_dir).strip()).expanduser().resolve()
    if target.exists() and not target.is_dir():
        raise ValueError(f"Path is not a directory: {target}")
    if not target.exists():
        if create_if_missing:
            target.mkdir(parents=True, exist_ok=True)
        else:
            raise FileNotFoundError(f"Directory does not exist: {target}")

    _release_all_datasets(data_store)
    data_store['media_dir'] = target

    recents = [str(target)]
    for p in data_store.get('recent_media_dirs', []):
        s = str(p).strip()
        if s and s not in recents:
            recents.append(s)
    data_store['recent_media_dirs'] = recents[:15]

    cfg = data_store.get('_cfg')
    if cfg is not None:
        try:
            cfg.media_dir = str(target)
            cfg.recent_media_dirs = list(data_store['recent_media_dirs'])
        except Exception as e:
            print(f"Warning: failed to persist config.py: {e}")

    return target


@app.route('/api/workspace/info')
def api_workspace_info():
    data_store = app.config['data']
    media_dir = Path(data_store['media_dir']).resolve()
    yolo_dir = _get_yolo_dir(data_store)
    cfg_file = data_store.get('config_path') or get_default_user_config_path()
    return jsonify({
        'status': 'success',
        'config_path': str(cfg_file),
        'media_dir': str(media_dir),
        'yolo_dir': str(yolo_dir),
        'recent_media_dirs': list(data_store.get('recent_media_dirs', [str(media_dir)])),
        'can_change_dir': _can_change_workspace(data_store),
        'media_list': get_media_list(media_dir),
    })


@app.route('/api/workspace/set_media_dir', methods=['POST'])
def api_workspace_set_media_dir():
    data_store = app.config['data']
    if not _can_change_workspace(data_store):
        return jsonify({
            'status': 'error',
            'message': 'Changing media_source directory from a remote client is disabled.'
        }), 403

    running_job = _any_background_job_running(data_store)
    if running_job:
        return jsonify({
            'status': 'error',
            'message': f'Cannot switch media_source while {running_job} is running.'
        }), 409

    req = request.get_json(silent=True) or {}
    new_dir = req.get('media_dir')
    create_if_missing = bool(req.get('create_if_missing', True))

    try:
        target = switch_media_dir(data_store, new_dir, create_if_missing=create_if_missing)
        return jsonify({
            'status': 'success',
            'media_dir': str(target),
            'recent_media_dirs': list(data_store.get('recent_media_dirs', [])),
            'media_list': get_media_list(target),
        })
    except FileNotFoundError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 404
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@app.route('/api/workspace/browse')
def api_workspace_browse():
    data_store = app.config['data']
    if not _can_change_workspace(data_store):
        return jsonify({
            'status': 'error',
            'message': 'Directory browsing from a remote client is disabled.'
        }), 403

    raw_path = (request.args.get('path') or '').strip()
    drives = hexss.path.list_drives()
    quick_paths = [
        {'label': 'Default Labeler Media', 'path': str(DEFAULT_MEDIA_DIR)},
        {'label': 'Current media_source', 'path': str(Path(data_store['media_dir']).resolve())},
        {'label': 'Home', 'path': str(Path.home())},
    ]

    if not raw_path:
        return jsonify({
            'status': 'success',
            'current_path': '',
            'parent_path': '',
            'drives': drives,
            'quick_paths': quick_paths,
            'dirs': [],
        })

    target = Path(raw_path).expanduser().resolve()
    if not target.exists() or not target.is_dir():
        return jsonify({'status': 'error', 'message': f'Directory not found: {raw_path}'}), 404

    dirs = []
    try:
        entries = sorted(
            (p for p in target.iterdir() if p.is_dir() and not p.name.startswith('.')),
            key=lambda p: natural_sort_key(p.name),
        )
        for entry in entries:
            dirs.append({
                'name': entry.name,
                'path': str(entry),
                'has_images': dir_has_images(entry),
            })
    except PermissionError:
        return jsonify({'status': 'error', 'message': f'Permission denied: {target}'}), 403

    parent_path = str(target.parent) if target.parent != target else ''
    return jsonify({
        'status': 'success',
        'current_path': str(target),
        'parent_path': parent_path,
        'drives': drives,
        'quick_paths': quick_paths,
        'dirs': dirs,
    })


@app.route('/api/media/create_dir', methods=['POST'])
def api_media_create_dir():
    data_store = app.config['data']
    media_dir = Path(data_store['media_dir']).resolve()
    req = request.get_json(silent=True) or {}
    raw_name = req.get('name') or ''

    try:
        folder_name = _sanitize_upload_name(raw_name)
        target = _safe_child_path(media_dir, folder_name)
        target.mkdir(parents=True, exist_ok=True)
        return jsonify({
            'status': 'success',
            'folder_name': folder_name,
            'media_list': get_media_list(media_dir),
        })
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@app.route('/api/media/upload', methods=['POST'])
def api_media_upload():
    data_store = app.config['data']
    media_dir = Path(data_store['media_dir']).resolve()
    media_dir.mkdir(parents=True, exist_ok=True)

    files = request.files.getlist('files')
    if not files:
        return jsonify({'status': 'error', 'message': 'No files provided'}), 400

    mode = (request.form.get('mode') or 'auto').strip().lower()
    raw_target_dir = (request.form.get('target_dir') or '').strip()
    conflict_mode = (request.form.get('conflict') or 'rename').strip().lower()
    if conflict_mode not in {'rename', 'overwrite', 'skip'}:
        conflict_mode = 'rename'

    safe_target_dir = None
    if raw_target_dir:
        try:
            safe_target_dir = _sanitize_upload_name(raw_target_dir)
        except ValueError as e:
            return jsonify({'status': 'error', 'message': str(e)}), 400

    saved: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []
    suggested_source: Optional[str] = None

    for f in files:
        orig_name = f.filename or ''
        if not orig_name:
            continue
        try:
            clean_name = _sanitize_upload_name(orig_name)
        except ValueError as e:
            errors.append(f"{orig_name}: {e}")
            continue

        ext = Path(clean_name).suffix.lower()
        is_image = ext in IMAGE_EXTENSIONS
        is_video = ext in VIDEO_EXTENSIONS

        if not is_image and not is_video:
            errors.append(f"{clean_name}: Unsupported file extension")
            continue
        if mode == 'images' and not is_image:
            errors.append(f"{clean_name}: Expected an image file")
            continue
        if mode == 'video' and not is_video:
            errors.append(f"{clean_name}: Expected a video file")
            continue

        if is_image:
            if not safe_target_dir:
                errors.append(f"{clean_name}: Image uploads require a target folder name")
                continue
            dest_dir = _safe_child_path(media_dir, safe_target_dir)
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_path = _resolve_conflict_path(dest_dir / clean_name, conflict_mode)
            if dest_path is None:
                skipped.append(f"{safe_target_dir}/{clean_name}")
                continue
            if conflict_mode == 'overwrite':
                _invalidate_cached_dataset(data_store, dest_dir)
            f.save(str(dest_path))
            saved.append(f"{safe_target_dir}/{dest_path.name}")
            suggested_source = safe_target_dir
        else:
            dest_path = _resolve_conflict_path(media_dir / clean_name, conflict_mode)
            if dest_path is None:
                skipped.append(clean_name)
                continue
            if conflict_mode == 'overwrite':
                _invalidate_cached_dataset(data_store, media_dir / clean_name)
            f.save(str(dest_path))
            saved.append(dest_path.name)
            suggested_source = suggested_source or dest_path.name

    if not saved and not skipped:
        return jsonify({
            'status': 'error',
            'message': '; '.join(errors) if errors else 'No valid media files uploaded',
            'errors': errors,
        }), 400

    return jsonify({
        'status': 'success',
        'saved': saved,
        'skipped': skipped,
        'errors': errors,
        'suggested_source': suggested_source,
        'media_list': get_media_list(media_dir),
    })


def run(
        host: Optional[str] = None,
        port: Optional[int] = None,
        debug: Optional[bool] = None,
        config_path: Optional[Path | str] = None,
):
    resolved_cfg_path = Path(config_path) if config_path is not None else get_default_user_config_path()
    cfg = load_user_config(resolved_cfg_path)
    print(cfg)
    runtime_data = build_runtime_data_store(cfg=cfg, config_path=resolved_cfg_path)

    host = host or cfg.ipv4 or '0.0.0.0'
    port = int(port or cfg.port or 2003)
    use_debug = bool(cfg.debug) if debug is None else bool(debug)
    max_upload_mb = int(runtime_data.get('max_upload_mb', 2048) or 2048)

    if cfg.open_browser is True:
        from hexss.network import open_url
        url = '127.0.0.1' if host == '0.0.0.0' else host
        open_url(f'http://{url}:{port}')

    runtime_data['media_dir'].mkdir(parents=True, exist_ok=True)
    runtime_data['yolo_dir'].mkdir(parents=True, exist_ok=True)
    if max_upload_mb > 0:
        app.config['MAX_CONTENT_LENGTH'] = max_upload_mb * 1024 * 1024
    app.config['data'] = runtime_data

    pprint({
        'config_path': str(resolved_cfg_path),
        'media_dir': str(runtime_data['media_dir']),
        'yolo_dir': str(runtime_data['yolo_dir']),
        'host': host,
        'port': port,
        'debug': use_debug,
    })
    app.run(host=host, port=port, debug=use_debug, use_reloader=False, threaded=True)


if __name__ == '__main__':
    run()
