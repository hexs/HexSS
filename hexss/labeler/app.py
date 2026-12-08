import json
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
from flask import Flask, Response, jsonify, render_template, request

import hexss.path
from hexss.labeler.config import (
    DEFAULT_LABELER_DIR,
    DEFAULT_MEDIA_DIR,
    DEFAULT_YOLO_DIR,
    build_runtime_data_store,
    data_store as default_data_store,
)
from hexss.labeler.detect_predict import (
    clear_predictions,
    dismiss_prediction,
    list_available_models,
    predict_task,
    resolve_model_path,
)
from hexss.labeler.export_dataset import convert_to_detection_datasets
from hexss.labeler.media_dataset import (
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    MediaDataset,
    dir_has_images,
    get_media_list,
    natural_sort_key,
)
from hexss.labeler.augmentation import (
    apply_sampled_params,
    sample_random_params,
    sanitize_aug_config,
)
from hexss.json import json_load, json_update

app = Flask(__name__)
app.config['data'] = default_data_store


def _get_yolo_dir(data_store: dict) -> Path:
    return Path(data_store.get('yolo_dir', Path('YOLO_detect'))).resolve()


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


def _get_dataset(data_store: dict, source: Optional[str] = None) -> Optional[MediaDataset]:
    """Return the requested MediaDataset (cached per source) or active data_store['media']."""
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
        ds = cache.get(key)
        if ds is None:
            ds = MediaDataset(target_path)
            cache[key] = ds
        return ds


def _load_training_config(yolo_dir: Path) -> dict:
    return json_load(yolo_dir / 'config.json', {
        '1': {'value': "detect", 'option': ["detect"]},
        '2': {'value': "train", 'option': ["train"]},
        'model': {'value': "yolo11m.pt",
                  'option': ["yolo11n.pt", "yolo11m.pt", "yolo11l.pt", "yolo11x.pt"]},
        'epochs': {'value': 100},
        'imgsz': {'value': 640}
    })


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


def train_task(data_store: dict) -> None:
    training = data_store['training']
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
        folder_name = parameters.get('folder_name') or 'export_result'
        export_dir = _safe_child_path(base_dir, folder_name)
        dataset_dir = export_dir / 'datasets'
        config_path = export_dir / 'config.json'
        yaml_path = base_dir / 'temp_data.yaml'

        if not config_path.exists() or not dataset_dir.exists():
            raise FileNotFoundError(
                f"Exported dataset '{folder_name}' not found. Please export dataset first."
            )

        names = json_load(config_path).get('names', [])
        if not names:
            raise ValueError(f"No classes found in {config_path}.")

        _write_yolo_yaml(yaml_path, dataset_dir, names)

        print('parameters')
        pprint(parameters)

        model = parameters.get('model', 'yolo11m.pt')
        epochs = int(parameters.get('epochs', 100))
        imgsz = int(parameters.get('imgsz', 640))
        project = parameters.get('project', 'runs')

        cmd = [
            'yolo', 'detect', 'train',
            f'model={model}',
            f'data={yaml_path.name}',
            f'epochs={epochs}',
            f'imgsz={imgsz}',
            f'project={(base_dir / project).as_posix()}',
        ]

        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            encoding='utf-8',
            errors='replace',
            cwd=str(base_dir)
        )
        training['process'] = process
        training['status'] = 'running'
        training['result']['message'] = 'Training started...'

        progress_pattern = re.compile(r"(\d+)/(\d+)\s+.*?\s+(\d+)%")
        start_time = time.time()

        if process.stdout is not None:
            for line in iter(process.stdout.readline, ''):
                if not line:
                    break
                stripped = line.strip()
                print(stripped)
                if training['status'] == 'stopped':
                    break

                training['result']['message'] = stripped

                match = progress_pattern.search(line)
                if match:
                    current_epoch = int(match.group(1))
                    total_epochs = max(1, int(match.group(2)))
                    epoch_percent = int(match.group(3))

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
                elif 'Results saved to ' in line:
                    training['result']['percent'] = 100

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
        return jsonify({
            'status': 'success',
            'source': media.source_path.name,
            'media_type': media.media_type,
            'frame_key': frame_key,
            'annotation': media.get_annotation(frame_key)
        })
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
    config_path = media_dir / 'config.json'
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


##################### export_dataset ############################
@app.route('/api/detect/export_dataset/start', methods=['POST'])
def api_detect_export_dataset_start():
    data_store = app.config['data']
    export_dataset = data_store['export_dataset']
    media: Optional[MediaDataset] = data_store.get('media')

    if export_dataset['status'] == 'running':
        if export_dataset['threading'] and export_dataset['threading'].is_alive():
            return jsonify({'status': 'error', 'message': 'Export in progress'})

    req = request.get_json(silent=True) or {}
    folder_name = req.get('folder_name') or req.get('output_path') or 'export_result'
    is_all = bool(req.get('all', False))
    source = req.get('source') or (media.source_path.name if media else None)

    try:
        yolo_dir = _get_yolo_dir(data_store)
        output_path = _safe_child_path(yolo_dir, folder_name)
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    valid_ratio = max(0.0, min(0.95, float(req.get('valid_ratio', 0.2))))
    aug_cfg = sanitize_aug_config(req.get('augmentation'))

    export_dataset['status'] = 'running'
    export_dataset['result'] = {
        'percent': 0,
        'message': 'Initializing...'
    }
    export_dataset['parameters'] = {
        'folder_name': output_path.name,
        'output_path': output_path,
        'all': is_all,
        'input_path': source,
        'valid_ratio': valid_ratio,
        'workers': int(req.get('workers', 4)),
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

    aug_cfg = sanitize_aug_config(req.get('augmentation'))
    sampled = sample_random_params(aug_cfg)
    aug_img, aug_boxes = apply_sampled_params(
        frame,
        box_items,
        sampled,
        border_value=aug_cfg['border_value'],
        min_visibility=aug_cfg['min_visibility'],
        min_box_px=aug_cfg['min_box_px'],
    )

    # Draw recomputed axis-aligned boxes onto preview image
    vis = aug_img.copy()
    h_vis, w_vis = vis.shape[:2]
    thickness = max(2, int(round(min(h_vis, w_vis) / 220)))
    for label, (ncx, ncy, nw, nh) in aug_boxes:
        bw, bh = nw * w_vis, nh * h_vis
        x1 = int(round(ncx * w_vis - bw / 2.0))
        y1 = int(round(ncy * h_vis - bh / 2.0))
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
        'image': f"data:image/jpeg;base64,{b64}",
        'box_count': len(aug_boxes),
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
                yield f"data: {current_dump}\n\n"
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
    folder_name = (req.get('folder_name') or 'export_result').strip()
    yolo_dir = _get_yolo_dir(data_store)
    try:
        _safe_child_path(yolo_dir, folder_name)
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    cfg = _load_training_config(yolo_dir)
    training['parameters'] = {
        'folder_name': folder_name,
        'model': req.get('model') or cfg.get('model', {}).get('value', 'yolo11m.pt'),
        'epochs': int(req.get('epochs') or cfg.get('epochs', {}).get('value', 100)),
        'imgsz': int(req.get('imgsz') or cfg.get('imgsz', {}).get('value', 640)),
        'project': req.get('project') or f"{folder_name}/model",
    }

    training['status'] = 'running'
    training['process'] = None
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
        last_dump = None
        while True:
            current_status = training.get('status', 'idle')
            current_result = training.get('result', {})

            payload = {
                'status': current_status,
                'progress': current_result.get('percent', 0),
                'epoch': current_result.get('current_epoch', 0),
                'total_epochs': current_result.get('total_epochs', 0),
                'remaining': current_result.get('remaining', {}),
                'message': current_result.get('message', '')
            }

            current_dump = json.dumps(payload)

            if current_dump != last_dump:
                yield f"data: {current_dump}\n\n"
                last_dump = current_dump

            if current_status in ['completed', 'error', 'stopped']:
                yield f"data: {current_dump}\n\n"
                break

            time.sleep(0.5)

    return Response(generate(), mimetype='text/event-stream')


@app.route('/api/detect/config', methods=['GET', 'POST'])
def api_detect_config():
    data_store = app.config['data']
    yolo_dir = _get_yolo_dir(data_store)
    config_path = yolo_dir / 'config.json'

    if request.method == 'POST':
        req_data = request.get_json(silent=True) or {}
        new = {}
        model = req_data.get('model')
        epochs = req_data.get('epochs')
        imgsz = req_data.get('imgsz')

        if model:
            new['model/value'] = model
        if epochs:
            new['epochs/value'] = int(epochs)
        if imgsz:
            new['imgsz/value'] = int(imgsz)

        if new:
            yolo_dir.mkdir(parents=True, exist_ok=True)
            json_update(config_path, new, deep='/')

    config = _load_training_config(yolo_dir)
    return jsonify({'status': 'success', 'config': config})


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

    if predict_state.get('status') == 'running':
        t = predict_state.get('threading')
        if t and t.is_alive():
            return jsonify({'status': 'error', 'message': 'Prediction is already running'})

    req = request.get_json(silent=True) or {}
    source = req.get('source')
    try:
        media = _get_dataset(data_store, source)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    if media is None:
        return jsonify({'status': 'error', 'message': 'No media loaded'}), 400

    yolo_dir = _get_yolo_dir(data_store)
    model_name = req.get('model') or 'yolo11m.pt'
    try:
        model_path = resolve_model_path(model_name, yolo_dir)
    except (ValueError, FileNotFoundError) as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    mode = req.get('mode', 'frame')
    if mode not in ('frame', 'all'):
        return jsonify({'status': 'error', 'message': f"Invalid predict mode: {mode!r}"}), 400

    conf = max(0.01, min(1.0, float(req.get('conf', 0.5))))
    imgsz = max(32, int(req.get('imgsz', 640)))
    frame_key = req.get('frame_key')
    overwrite = bool(req.get('overwrite', mode == 'frame'))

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
                yield f"data: {current_dump}\n\n"
                break

            time.sleep(0.3)

    return Response(generate(), mimetype='text/event-stream')


@app.route('/api/detect/predict/clear', methods=['POST'])
def api_detect_predict_clear():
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

    removed = clear_predictions(media.detection_dir, frame_key=frame_key)
    return jsonify({'status': 'success', 'removed': removed})


@app.route('/api/detect/predict/dismiss', methods=['POST'])
def api_detect_predict_dismiss():
    data_store = app.config['data']
    req = request.get_json(silent=True) or {}
    source = req.get('source')
    frame_key = req.get('frame_key')
    index = req.get('index', None)

    if not frame_key:
        return jsonify({'status': 'error', 'message': 'Missing frame_key'}), 400

    try:
        media = _get_dataset(data_store, source)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

    if media is None:
        return jsonify({'status': 'error', 'message': 'No media loaded'}), 400

    remaining = dismiss_prediction(
        media.detection_dir,
        frame_key,
        int(index) if index is not None else None,
    )
    return jsonify({'status': 'success', 'remaining': remaining})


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
    if not cleaned or cleaned in {'.', '..'}:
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
    return jsonify({
        'status': 'success',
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
        if '_detections' in folder_name:
            raise ValueError("Folder name cannot contain '_detections'")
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
            if '_detections' in safe_target_dir:
                raise ValueError("Target folder name cannot contain '_detections'")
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
            f.save(str(dest_path))
            saved.append(f"{safe_target_dir}/{dest_path.name}")
            suggested_source = safe_target_dir
        else:
            dest_path = _resolve_conflict_path(media_dir / clean_name, conflict_mode)
            if dest_path is None:
                skipped.append(clean_name)
                continue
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


def run(host: Optional[str] = None, port: Optional[int] = None):
    from hexss.pyconfig import Config

    default_media_str = str(DEFAULT_MEDIA_DIR)
    default_yolo_str = str(DEFAULT_YOLO_DIR)

    cfg = Config(hexss.hexss_dir / 'labeler/config.py', f'''
ipv4 = '0.0.0.0'
port = 2003
open_browser = True
media_dir = {default_media_str!r}
yolo_dir = {default_yolo_str!r}
recent_media_dirs = [{default_media_str!r}]
allow_remote_dir_change = False
max_upload_mb = 2048
''')

    legacy_ds = cfg.data_store if isinstance(cfg.data_store, dict) else {}
    raw_media_dir = getattr(cfg, 'media_dir', None) or legacy_ds.get('media_dir') or default_media_str
    raw_yolo_dir = getattr(cfg, 'yolo_dir', None) or legacy_ds.get('yolo_dir') or default_yolo_str
    recent_dirs = getattr(cfg, 'recent_media_dirs', None) or [str(raw_media_dir)]
    allow_remote = bool(getattr(cfg, 'allow_remote_dir_change', False))
    max_upload_mb = int(getattr(cfg, 'max_upload_mb', 2048) or 2048)

    runtime_data = build_runtime_data_store(
        media_dir=raw_media_dir,
        yolo_dir=raw_yolo_dir,
        recent_media_dirs=recent_dirs,
        allow_remote_dir_change=allow_remote,
        max_upload_mb=max_upload_mb,
        cfg=cfg,
    )

    host = host or cfg.ipv4 or '0.0.0.0'
    port = int(port or cfg.port or 2003)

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
        'media_dir': str(runtime_data['media_dir']),
        'yolo_dir': str(runtime_data['yolo_dir']),
        'host': host,
        'port': port,
    })
    app.run(host=host, port=port, debug=True, use_reloader=False, threaded=True)


if __name__ == '__main__':
    run()
