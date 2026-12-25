import re
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

import hexss
from hexss.labeler import detect_predict
from hexss.labeler.app import app, switch_media_dir
from hexss.labeler.runtime import (
    DEFAULT_MEDIA_DIR,
    DEFAULT_YOLO_DIR,
    USER_CONFIG_PATH,
    build_runtime_data_store,
    get_default_user_config_path,
    load_user_config,
)
from hexss.labeler.export_dataset import convert_to_detection_datasets
from hexss.labeler.media_dataset import (
    MediaDataset,
    get_media_list,
    resolve_annotation_path,
    resolve_detection_dir,
    resolve_workspace_config_path,
)
from hexss.pyconfig import Config


def _write_test_image(path: Path, color=(0, 255, 0), size=(64, 48)) -> None:
    img = np.zeros((size[1], size[0], 3), dtype=np.uint8)
    img[:] = color
    ext = path.suffix if path.suffix else '.png'
    ok, buf = cv2.imencode(ext, img)
    assert ok, f"Failed to encode {path}"
    path.write_bytes(buf.tobytes())


def _write_test_video(path: Path, num_frames: int = 5, size=(64, 48)) -> None:
    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
    writer = cv2.VideoWriter(str(path), fourcc, 10.0, size)
    assert writer.isOpened(), "VideoWriter failed to open"
    try:
        for i in range(num_frames):
            frame = np.full((size[1], size[0], 3), i * 40, dtype=np.uint8)
            writer.write(frame)
    finally:
        writer.release()


class TestDrawApp2(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.media_dir = self.root / 'media_source'
        self.yolo_dir = self.root / 'yolo'
        self.media_dir.mkdir(parents=True)

        # Valid image dir with mixed extensions and numeric names
        self.img_dir = self.media_dir / 'cam.v2'
        self.img_dir.mkdir()
        _write_test_image(self.img_dir / 'frame_10.PNG', color=(10, 20, 30))
        _write_test_image(self.img_dir / 'frame_2.jpg', color=(40, 50, 60))
        _write_test_image(self.img_dir / 'frame_1.webp', color=(70, 80, 90))

        # Empty dir and *_detections dir (should be ignored)
        (self.media_dir / 'empty_dir').mkdir()
        det_dir = self.media_dir / 'cam.v2_detections'
        det_dir.mkdir()
        _write_test_image(det_dir / 'ignored.png')

        # Video + colliding directory name
        self.video_path = self.media_dir / 'clip.mp4'
        _write_test_video(self.video_path, num_frames=4)
        self.colliding_dir = self.media_dir / 'clip'
        self.colliding_dir.mkdir()
        _write_test_image(self.colliding_dir / 'a.png')

    def tearDown(self):
        self.tmp.cleanup()

    def test_get_media_list_filters_and_sorts(self):
        items = get_media_list(self.media_dir)
        self.assertEqual(items, ['cam.v2', 'clip', 'clip.mp4'])

    def test_resolve_annotation_path_avoids_collisions(self):
        ann_root = self.media_dir / '.labeler' / 'annotations'
        self.assertEqual(resolve_annotation_path(self.img_dir), ann_root / 'dir__cam.v2.json')
        self.assertEqual(resolve_annotation_path(self.video_path), ann_root / 'video__clip.mp4.json')
        self.assertEqual(resolve_annotation_path(self.colliding_dir), ann_root / 'dir__clip.json')

        # Even two videos sharing the same stem (.mp4 vs .avi) and a folder named `config` never collide
        avi_path = self.media_dir / 'clip.avi'
        cfg_dir = self.media_dir / 'config'
        cfg_dir.mkdir()
        self.assertNotEqual(
            resolve_annotation_path(self.video_path, is_dir=False),
            resolve_annotation_path(avi_path, is_dir=False),
        )
        self.assertEqual(resolve_annotation_path(cfg_dir), ann_root / 'dir__config.json')
        self.assertEqual(
            resolve_workspace_config_path(self.media_dir, migrate=False),
            self.media_dir / '.labeler' / 'workspace_config.json',
        )

    def test_legacy_metadata_auto_migration_and_special_names(self):
        # 1. Legacy workspace config.json + folder named `config` with images
        (self.media_dir / 'config.json').write_text(
            json.dumps({'detection': {'names': ['th', 'us']}}),
            encoding='utf-8',
        )
        cfg_img_dir = self.media_dir / 'config'
        cfg_img_dir.mkdir()
        _write_test_image(cfg_img_dir / 'Screenshot 2026-12-09 142042.png')

        # 2. Legacy flat video JSON + `<video>_detections` directory
        (self.media_dir / 'clip.json').write_text(
            json.dumps({'0': {'boxes': {'b1': {'xywhn': [0.5, 0.5, 0.2, 0.2], 'detection': {'label': 'th'}}}}}),
            encoding='utf-8',
        )
        legacy_vid_det = self.media_dir / 'clip.mp4_detections'
        legacy_vid_det.mkdir()
        (legacy_vid_det / '0.json').write_text(
            json.dumps({'frame_id': '0', 'size': [48, 64], 'names': ['th'], 'result': {'boxes': []}}),
            encoding='utf-8',
        )

        # 3. Normal image folder whose name contains `_detections` in the middle should NOT be hidden
        custom_det_named_dir = self.media_dir / 'my_detections_set1'
        custom_det_named_dir.mkdir()
        _write_test_image(custom_det_named_dir / 'img 01.png')

        items = get_media_list(self.media_dir)
        self.assertIn('config', items)
        self.assertIn('my_detections_set1', items)

        # Legacy files should have migrated cleanly into `.labeler/`
        ws_cfg_path = resolve_workspace_config_path(self.media_dir)
        self.assertTrue(ws_cfg_path.is_file())
        self.assertFalse((self.media_dir / 'config.json').exists())
        self.assertEqual(json.loads(ws_cfg_path.read_text(encoding='utf-8'))['detection']['names'], ['th', 'us'])

        vid_ds = MediaDataset(self.video_path)
        self.assertEqual(vid_ds.get_annotated_frame_keys(), ['0'])
        self.assertFalse((self.media_dir / 'clip.json').exists())
        self.assertFalse(legacy_vid_det.exists())
        self.assertTrue((resolve_detection_dir(self.video_path) / '0.json').is_file())
        vid_ds.release()

        cfg_ds = MediaDataset(cfg_img_dir)
        self.assertEqual(cfg_ds.get_annotated_frame_keys(), [])
        cfg_ds.release()

    def test_image_dir_dataset_operations_and_concurrency(self):
        ds = MediaDataset(self.img_dir)
        self.assertEqual(ds.media_type, 'dir')
        self.assertEqual(ds.get_frame_keys(), ['frame_1.webp', 'frame_2.jpg', 'frame_10.PNG'])

        raw, mime = ds.get_image_bytes('frame_2.jpg')
        self.assertEqual(mime, 'image/jpeg')
        self.assertGreater(len(raw), 0)

        # Clamping & CRUD
        clamped = ds.update_box('frame_1.webp', 'box.1', [1.2, -0.1, 0.5, 0.5], detection_label='car')
        self.assertGreaterEqual(clamped[0], 0.0)
        self.assertLessEqual(clamped[0], 1.0)
        self.assertGreaterEqual(clamped[1], 0.0)

        ds.rename_box('frame_1.webp', 'box.1', 'box.1/renamed')
        ann = ds.get_annotation('frame_1.webp')
        self.assertIn('box.1/renamed', ann['boxes'])
        self.assertEqual(ann['boxes']['box.1/renamed']['detection']['label'], 'car')

        ds.remove_box('frame_1.webp', 'box.1/renamed')
        self.assertEqual(ds.get_annotated_frame_keys(), [])

        # Concurrent writes
        def worker(idx):
            ds.update_box('frame_2.jpg', f'b_{idx}', [0.5, 0.5, 0.2, 0.2], detection_label='person')

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        saved = json.loads(ds.annotation_path.read_text(encoding='utf-8'))
        self.assertEqual(len(saved['frame_2.jpg']['boxes']), 10)
        ds.release()

    def test_video_dataset_read_and_seek(self):
        ds = MediaDataset(self.video_path)
        self.assertEqual(ds.media_type, 'video')
        keys = ds.get_frame_keys()
        self.assertEqual(keys, ['0', '1', '2', '3'])

        # Out-of-order seek then sequential read
        f2 = ds.read_frame('2')
        self.assertIsNotNone(f2)
        f3 = ds.read_frame('3')
        self.assertIsNotNone(f3)
        raw, mime = ds.get_image_bytes('0')
        self.assertEqual(mime, 'image/jpeg')
        self.assertGreater(len(raw), 0)
        ds.release()

    def test_export_dataset_no_double_extension(self):
        ds = MediaDataset(self.img_dir)
        ds.update_box('frame_1.webp', 'b1', [0.5, 0.5, 0.2, 0.2], detection_label='obj')
        ds.release()

        out_dir = self.yolo_dir / 'my_export'
        progress = {'status': 'idle', 'result': {'percent': 0, 'message': ''}}
        convert_to_detection_datasets([self.img_dir], out_dir, valid_ratio=0.0, workers=2, progress_data=progress)

        self.assertEqual(progress['status'], 'completed')
        imgs = list((out_dir / 'datasets' / 'train' / 'images').glob('*.png'))
        lbls = list((out_dir / 'datasets' / 'train' / 'labels').glob('*.txt'))
        self.assertEqual(len(imgs), 1)
        self.assertEqual(len(lbls), 1)
        self.assertFalse(imgs[0].name.endswith('.webp.png'))
        self.assertEqual(imgs[0].stem, lbls[0].stem)
        cfg = json.loads((out_dir / 'config.json').read_text(encoding='utf-8'))
        self.assertEqual(cfg['names'], ['obj'])

        # Ensure `a_b/c.png` and `a/b_c.png` do not overwrite each other during multi-source export
        dir_ab = self.media_dir / 'a_b'
        dir_a = self.media_dir / 'a'
        dir_ab.mkdir()
        dir_a.mkdir()
        _write_test_image(dir_ab / 'c.png')
        _write_test_image(dir_a / 'b_c.png')
        ds_ab = MediaDataset(dir_ab)
        ds_ab.update_box('c.png', 'b1', [0.5, 0.5, 0.2, 0.2], detection_label='obj')
        ds_ab.release()
        ds_a = MediaDataset(dir_a)
        ds_a.update_box('b_c.png', 'b1', [0.5, 0.5, 0.2, 0.2], detection_label='obj')
        ds_a.release()

        out_dir2 = self.yolo_dir / 'collision_export'
        prog2 = {'status': 'idle', 'result': {'percent': 0, 'message': ''}}
        convert_to_detection_datasets([dir_ab, dir_a], out_dir2, valid_ratio=0.0, workers=2, progress_data=prog2)
        self.assertEqual(prog2['status'], 'completed')
        exported_pngs = list((out_dir2 / 'datasets' / 'train' / 'images').glob('*.png'))
        self.assertEqual(len(exported_pngs), 2)

    def test_flask_api_endpoints(self):
        app.config['data'] = {
            'media_dir': self.media_dir,
            'yolo_dir': self.yolo_dir,
            'media': None,
            'export_dataset': {
                'status': 'idle',
                'threading': None,
                'parameters': {},
                'result': {'percent': 0, 'message': ''}
            },
            'training': {
                'status': 'idle',
                'threading': None,
                'process': None, 'parameters': {},
                'result': {'percent': 0, 'message': ''}
            },
        }
        client = app.test_client()

        res = client.get('/')
        self.assertEqual(res.status_code, 200)

        res = client.get('/api/get_media_list')
        self.assertEqual(res.get_json(), ['cam.v2', 'clip', 'clip.mp4'])

        # Traversal rejection
        res = client.get('/api/set_media?source=../secret')
        self.assertEqual(res.status_code, 400)

        res = client.get('/api/set_media?source=cam.v2')
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body['media_type'], 'dir')
        self.assertEqual(body['frame_keys'], ['frame_1.webp', 'frame_2.jpg', 'frame_10.PNG'])

        # Stateless image fetch
        img_res = client.get('/api/get_image?source=cam.v2&frame_key=frame_1.webp')
        self.assertEqual(img_res.status_code, 200)
        self.assertEqual(img_res.mimetype, 'image/webp')

        # Box CRUD + batch set
        res = client.post('/api/update_box', json={
            'source': 'cam.v2',
            'frame_key': 'frame_1.webp',
            'box_id': 'b1',
            'xywhn': [0.5, 0.5, 0.3, 0.3],
            'detection_label': 'widget'
        })
        self.assertEqual(res.status_code, 200)

        res = client.post('/api/set_frame_boxes', json={
            'source': 'cam.v2',
            'frame_key': 'frame_2.jpg',
            'boxes': {'b2': {'xywhn': [0.4, 0.4, 0.2, 0.2], 'detection': {'label': 'widget'}}}
        })
        self.assertEqual(res.status_code, 200)

        # Export using folder_name -> yolo/detect/exp_test
        res = client.post('/api/detect/export_dataset/start', json={
            'folder_name': 'exp_test',
            'all': False,
            'source': 'cam.v2'
        })
        self.assertEqual(res.status_code, 200)
        for _ in range(40):
            if app.config['data']['export_dataset']['status'] in ('completed', 'error'):
                break
            time.sleep(0.05)
        self.assertEqual(app.config['data']['export_dataset']['status'], 'completed')
        self.assertEqual(app.config['data']['export_dataset']['parameters']['folder_name'], 'detect/exp_test')
        self.assertTrue((self.yolo_dir / 'detect' / 'exp_test' / 'config.json').exists())

        # Export same folder_name with Isolate Objects -> yolo/classify/exp_test (does not overwrite detect)
        res = client.post('/api/detect/export_dataset/start', json={
            'folder_name': 'exp_test',
            'all': False,
            'source': 'cam.v2',
            'preprocessing': {'enabled': True, 'isolate_objects': {'enabled': True, 'padding_percent': 10}},
        })
        self.assertEqual(res.status_code, 200)
        for _ in range(40):
            if app.config['data']['export_dataset']['status'] in ('completed', 'error'):
                break
            time.sleep(0.05)
        self.assertEqual(app.config['data']['export_dataset']['status'], 'completed')
        self.assertEqual(app.config['data']['export_dataset']['parameters']['folder_name'], 'classify/exp_test')
        self.assertTrue((self.yolo_dir / 'detect' / 'exp_test' / 'config.json').exists())
        self.assertTrue((self.yolo_dir / 'classify' / 'exp_test' / 'config.json').exists())

        cfg_res = client.get('/api/detect/config')
        self.assertEqual(cfg_res.status_code, 200)
        ds_names = {d['name']: d['task'] for d in cfg_res.get_json()['datasets']}
        self.assertEqual(ds_names.get('detect/exp_test'), 'detect')
        self.assertEqual(ds_names.get('classify/exp_test'), 'classify')

        # Reject invalid/traversal export folder names
        bad_exp = client.post('/api/detect/export_dataset/start', json={'folder_name': 'other/exp_test'})
        self.assertEqual(bad_exp.status_code, 400)

        # Training resolves detect vs classify task directories & passes expected yolo CLI args
        recorded_cmds = []

        class _FakeProc:
            def __init__(self):
                self.stdout = io.StringIO('')
                self.pid = 12345

            def wait(self):
                return 0

            def poll(self):
                return 0

        def _fake_popen(cmd, *args, **kwargs):
            recorded_cmds.append(cmd)
            return _FakeProc()

        with patch('hexss.labeler.app.subprocess.Popen', side_effect=_fake_popen):
            t_cls = client.post('/api/detect/training/start', json={'folder_name': 'exp_test', 'task': 'classify'})
            self.assertEqual(t_cls.status_code, 200)
            for _ in range(40):
                if app.config['data']['training']['status'] in ('completed', 'error'):
                    break
                time.sleep(0.05)
            self.assertEqual(app.config['data']['training']['status'], 'completed')

            t_det = client.post('/api/detect/training/start', json={'folder_name': 'detect/exp_test'})
            self.assertEqual(t_det.status_code, 200)
            for _ in range(40):
                if app.config['data']['training']['status'] in ('completed', 'error'):
                    break
                time.sleep(0.05)
            self.assertEqual(app.config['data']['training']['status'], 'completed')

        self.assertEqual(len(recorded_cmds), 2)
        self.assertEqual(recorded_cmds[0][:3], ['yolo', 'classify', 'train'])
        self.assertIn(f"model={(self.yolo_dir / 'yolo11m-cls.pt').resolve().as_posix()}", recorded_cmds[0])
        self.assertTrue(any(arg.endswith('/classify/exp_test/datasets') for arg in recorded_cmds[0]))
        self.assertTrue(any(arg.endswith('/classify/exp_test/model') for arg in recorded_cmds[0]))
        self.assertEqual(recorded_cmds[1][:3], ['yolo', 'detect', 'train'])
        self.assertTrue(any(arg.endswith('/detect/exp_test/model') for arg in recorded_cmds[1]))

        # Training error on missing dataset sets training['status'] == 'error'
        res = client.post('/api/detect/training/start', json={'folder_name': 'does_not_exist'})
        self.assertEqual(res.status_code, 200)
        for _ in range(40):
            if app.config['data']['training']['status'] in ('error', 'completed'):
                break
            time.sleep(0.05)
        self.assertEqual(app.config['data']['training']['status'], 'error')

    def test_predict_models_resolution_and_api(self):
        weights_dir = self.yolo_dir / 'exp_test' / 'model' / 'train' / 'weights'
        weights_dir.mkdir(parents=True)
        best_pt = weights_dir / 'best.pt'
        last_pt = weights_dir / 'last.pt'
        best_pt.write_bytes(b'fake-weights')
        last_pt.write_bytes(b'fake-weights')

        models = detect_predict.list_available_models(self.yolo_dir)
        self.assertEqual(models[0], 'exp_test/model/train/weights/best.pt')
        self.assertIn('yolo11m.pt', models)

        self.assertEqual(
            Path(detect_predict.resolve_model_path('yolo11n.pt', self.yolo_dir)),
            (self.yolo_dir / 'yolo11n.pt').resolve(),
        )
        self.assertEqual(
            Path(detect_predict.resolve_model_path('exp_test/model/train/weights/best.pt', self.yolo_dir)),
            best_pt.resolve(),
        )
        with self.assertRaises(ValueError):
            detect_predict.resolve_model_path('../outside.pt', self.yolo_dir)

        class _FakeTensor:
            def __init__(self, arr):
                self._arr = np.array(arr, dtype=np.float32)

            def cpu(self):
                return self

            def numpy(self):
                return self._arr

        class _FakeBox:
            def __init__(self):
                self.xywhn = _FakeTensor([[0.5, 0.5, 0.25, 0.3]])
                self.conf = _FakeTensor([0.88])
                self.cls = _FakeTensor([0])

        class _FakeResult:
            names = {0: 'car'}
            boxes = [_FakeBox()]

        recorded_confs = []

        class _FakeYOLO:
            def predict(self, *args, **kwargs):
                recorded_confs.append(kwargs.get('conf'))
                return [_FakeResult()]

        app.config['data'] = {
            'media_dir': self.media_dir,
            'yolo_dir': self.yolo_dir,
            'media': None,
            'export_dataset': {
                'status': 'idle', 'threading': None,
                'parameters': {},
                'result': {'percent': 0, 'message': ''}
            },
            'training': {
                'status': 'idle',
                'threading': None,
                'process': None,
                'parameters': {},
                'result': {'percent': 0, 'message': ''}
            },
            'predict': {
                'status': 'idle',
                'threading': None,
                'parameters': {},
                'result': {'percent': 0, 'processed': 0, 'total': 0, 'message': ''}
            },
        }
        client = app.test_client()

        res = client.get('/api/detect/predict/models')
        self.assertEqual(res.status_code, 200)
        self.assertIn('exp_test/model/train/weights/best.pt', res.get_json()['models'])

        with patch.object(detect_predict, 'load_yolo_model', return_value=_FakeYOLO()):
            res = client.post('/api/detect/predict/start', json={
                'source': 'cam.v2',
                'model': 'exp_test/model/train/weights/best.pt',
                'conf': 0.4,
                'mode': 'all',
                'frame_key': 'frame_2.jpg',
                'overwrite': True,
            })
            self.assertEqual(res.status_code, 200)
            for _ in range(40):
                if app.config['data']['predict']['status'] in ('completed', 'error'):
                    break
                time.sleep(0.05)
            self.assertEqual(app.config['data']['predict']['status'], 'completed')
        self.assertTrue(all(c == 0.05 for c in recorded_confs))
        upd_check = client.get(
            '/api/update_frame?source=cam.v2&frame_key=frame_2.jpg'
            '&model=exp_test/model/train/weights/best.pt'
        ).get_json()
        best_entry = upd_check['annotation']['detections']['models']['exp_test/model/train/weights/best.pt']
        self.assertNotIn('conf_threshold', best_entry)

        det_disk = json.loads(
            (self.media_dir / '.labeler' / 'detections' / 'dir__cam.v2' / 'frame_2.jpg.json').read_text(encoding='utf-8')
        )
        self.assertEqual(set(det_disk.keys()), {'frame_id', 'size', 'latest_model', 'models'})
        self.assertNotIn('version', det_disk)
        self.assertNotIn('names', det_disk)
        self.assertNotIn('result', det_disk)

        # Predict a second model (`last.pt`) on `frame_2.jpg` — must coexist with `best.pt`!
        class _FakeBox2:
            def __init__(self):
                self.xywhn = _FakeTensor([[0.3, 0.3, 0.2, 0.2]])
                self.conf = _FakeTensor([0.95])
                self.cls = _FakeTensor([0])

        class _FakeResult2:
            names = {0: 'th'}
            boxes = [_FakeBox2()]

        class _FakeYOLO2:
            def predict(self, *args, **kwargs):
                return [_FakeResult2()]

        with patch.object(detect_predict, 'load_yolo_model', return_value=_FakeYOLO2()):
            res = client.post('/api/detect/predict/start', json={
                'source': 'cam.v2',
                'model': 'exp_test/model/train/weights/last.pt',
                'conf': 0.5,
                'mode': 'frame',
                'frame_key': 'frame_2.jpg',
                'overwrite': True,
            })
            self.assertEqual(res.status_code, 200)
            for _ in range(40):
                if app.config['data']['predict']['status'] in ('completed', 'error'):
                    break
                time.sleep(0.05)
            self.assertEqual(app.config['data']['predict']['status'], 'completed')
        self.assertTrue(all(c == 0.05 for c in recorded_confs))
        upd_check = client.get(
            '/api/update_frame?source=cam.v2&frame_key=frame_2.jpg'
            '&model=exp_test/model/train/weights/best.pt'
        ).get_json()
        best_entry = upd_check['annotation']['detections']['models']['exp_test/model/train/weights/best.pt']
        self.assertNotIn('conf_threshold', best_entry)

        det_disk = json.loads(
            (self.media_dir / '.labeler' / 'detections' / 'dir__cam.v2' / 'frame_2.jpg.json').read_text(encoding='utf-8')
        )
        self.assertEqual(set(det_disk.keys()), {'frame_id', 'size', 'latest_model', 'models'})
        self.assertNotIn('version', det_disk)
        self.assertNotIn('names', det_disk)
        self.assertNotIn('result', det_disk)

        # Frame update should include BOTH models in `detections.models`
        res = client.get(
            '/api/update_frame?source=cam.v2&frame_key=frame_2.jpg'
            '&model=exp_test/model/train/weights/best.pt'
        )
        self.assertEqual(res.status_code, 200)
        det_payload = res.get_json()['annotation']['detections']
        self.assertEqual(det_payload['version'], 2)
        self.assertIn('exp_test/model/train/weights/best.pt', det_payload['models'])
        self.assertIn('exp_test/model/train/weights/last.pt', det_payload['models'])
        self.assertEqual(det_payload['result']['boxes'][0]['label'], 'car')

        # Requesting an unpredicted model (e.g. yolo11n.pt) returns empty `result.boxes` while keeping `models`
        res_unpred = client.get('/api/update_frame?source=cam.v2&frame_key=frame_2.jpg&model=yolo11n.pt')
        det_unpred = res_unpred.get_json()['annotation']['detections']
        self.assertEqual(det_unpred['result']['boxes'], [])
        self.assertEqual(len(det_unpred['models']), 2)

        # Dismiss single box from `best.pt` on `frame_2.jpg` -> `last.pt` must remain intact!
        res = client.post('/api/detect/predict/dismiss', json={
            'source': 'cam.v2',
            'frame_key': 'frame_2.jpg',
            'model': 'exp_test/model/train/weights/best.pt',
            'index': 0,
        })
        self.assertEqual(res.status_code, 200)
        dismiss_body = res.get_json()
        self.assertEqual(dismiss_body['remaining'], [])
        self.assertNotIn('exp_test/model/train/weights/best.pt', dismiss_body['detections']['models'])
        self.assertIn('exp_test/model/train/weights/last.pt', dismiss_body['detections']['models'])

        # Clear only `last.pt` across source (removes 1 entry on frame_2.jpg; `best.pt` still on 2 other frames)
        res = client.post('/api/detect/predict/clear', json={
            'source': 'cam.v2',
            'model': 'exp_test/model/train/weights/last.pt',
        })
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()['removed'], 1)

        # Clear all remaining predictions across source (2 frames left from `best.pt`)
        res = client.post('/api/detect/predict/clear', json={'source': 'cam.v2', 'all_models': True})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()['removed'], 2)

    def test_workspace_switch_config_persistence_and_upload(self):
        self.assertEqual(DEFAULT_MEDIA_DIR, Path(hexss.hexss_dir) / 'labeler' / 'media_source')
        self.assertEqual(DEFAULT_YOLO_DIR, Path(hexss.hexss_dir) / 'labeler' / 'yolo')

        cfg_path = self.root / 'labeler' / 'config.py'
        cfg = Config(cfg_path)
        if cfg.ipv4 is None: cfg.ipv4 = '0.0.0.0'
        if cfg.port is None: cfg.port = 2003
        if cfg.open_browser is None: cfg.open_browser = False
        if cfg.media_dir is None: cfg.media_dir = str(self.media_dir)
        if cfg.yolo_dir is None: cfg.yolo_dir = str(self.yolo_dir)
        if cfg.recent_media_dirs is None: cfg.recent_media_dirs = [str(self.media_dir)]
        if cfg.allow_remote_dir_change is None: cfg.allow_remote_dir_change = False
        if cfg.max_upload_mb is None: cfg.max_upload_mb = 2048
        runtime = build_runtime_data_store(
            media_dir=self.media_dir,
            yolo_dir=self.yolo_dir,
            recent_media_dirs=cfg.recent_media_dirs,
            allow_remote_dir_change=False,
            cfg=cfg,
        )
        app.config['data'] = runtime
        client = app.test_client()

        # Load a media source first so cache is populated
        res = client.get('/api/set_media?source=cam.v2')
        self.assertEqual(res.status_code, 200)
        self.assertIsNotNone(runtime['media'])

        # Remote client should be blocked from switching media_dir or browsing
        res = client.post(
            '/api/workspace/set_media_dir',
            json={'media_dir': str(self.root / 'other_media')},
            environ_base={'REMOTE_ADDR': '192.168.1.55'},
        )
        self.assertEqual(res.status_code, 403)
        res = client.get('/api/workspace/browse', environ_base={'REMOTE_ADDR': '192.168.1.55'})
        self.assertEqual(res.status_code, 403)

        # Busy background job should block switching with 409
        runtime['export_dataset']['status'] = 'running'
        res = client.post('/api/workspace/set_media_dir', json={'media_dir': str(self.root / 'other_media')})
        self.assertEqual(res.status_code, 409)
        runtime['export_dataset']['status'] = 'idle'

        # Local switch succeeds, releases old media, and persists to Config
        new_media_dir = self.root / 'other_media'
        res = client.post('/api/workspace/set_media_dir', json={'media_dir': str(new_media_dir)})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(Path(body['media_dir']), new_media_dir.resolve())
        self.assertIsNone(runtime['media'])
        self.assertEqual(Path(cfg.media_dir), new_media_dir.resolve())
        self.assertIn(str(new_media_dir.resolve()), cfg.recent_media_dirs)

        # Browse endpoint lists drives & directories
        res = client.get(f'/api/workspace/browse?path={self.root}')
        self.assertEqual(res.status_code, 200)
        dir_names = [d['name'] for d in res.get_json()['dirs']]
        self.assertIn('other_media', dir_names)

        # Image upload without target_dir should fail
        tmp_img = self.root / 'seed.png'
        _write_test_image(tmp_img)
        img_bytes = tmp_img.read_bytes()

        res = client.post(
            '/api/media/upload',
            data={'files': (io.BytesIO(img_bytes), 'pic.png'), 'mode': 'auto'},
            content_type='multipart/form-data',
        )
        self.assertEqual(res.status_code, 400)

        # Image upload with Unicode filename into a target_dir + conflict rename
        res = client.post(
            '/api/media/upload',
            data={
                'files': [
                    (io.BytesIO(img_bytes), '../../ทดสอบ_01.png'),
                    (io.BytesIO(img_bytes), 'ทดสอบ_01.png'),
                ],
                'mode': 'images',
                'target_dir': 'ชุดภาพ_01',
                'conflict': 'rename',
            },
            content_type='multipart/form-data',
        )
        self.assertEqual(res.status_code, 200)
        up = res.get_json()
        self.assertEqual(up['suggested_source'], 'ชุดภาพ_01')
        self.assertEqual(up['saved'], ['ชุดภาพ_01/ทดสอบ_01.png', 'ชุดภาพ_01/ทดสอบ_01_1.png'])
        self.assertIn('ชุดภาพ_01', up['media_list'])

        # Video upload directly into media_dir
        vid_tmp = self.root / 'upload_clip.mp4'
        _write_test_video(vid_tmp, num_frames=3)
        res = client.post(
            '/api/media/upload',
            data={'files': (io.BytesIO(vid_tmp.read_bytes()), 'upload_clip.mp4'), 'mode': 'video'},
            content_type='multipart/form-data',
        )
        self.assertEqual(res.status_code, 200)
        v_up = res.get_json()
        self.assertEqual(v_up['suggested_source'], 'upload_clip.mp4')
        self.assertIn('upload_clip.mp4', v_up['media_list'])
        self.assertTrue((new_media_dir / 'upload_clip.mp4').is_file())

        # Unsupported extension rejected
        res = client.post(
            '/api/media/upload',
            data={'files': (io.BytesIO(b'hello'), 'script.exe'), 'mode': 'auto'},
            content_type='multipart/form-data',
        )
        self.assertEqual(res.status_code, 400)

        # Switch back so cleanup releases everything cleanly
        switch_media_dir(runtime, self.media_dir)

    def test_user_pyconfig_in_hexss_dir_migration_and_defaults(self):
        # Ensure legacy `hexss/labeler/config.py` is no longer kept inside source tree
        pkg_dir = Path(detect_predict.__file__).resolve().parent
        self.assertFalse((pkg_dir / 'config.py').exists())
        self.assertEqual(USER_CONFIG_PATH, Path(hexss.hexss_dir) / 'labeler' / 'config.py')

        fake_hexss_dir = self.root / 'appdata_hexss'
        with patch.object(hexss, 'hexss_dir', fake_hexss_dir):
            expected_cfg_path = fake_hexss_dir / 'labeler' / 'config.py'
            self.assertEqual(get_default_user_config_path(), expected_cfg_path)

            # 1. Fresh config generation in `hexss.hexss_dir / 'labeler/config.py'`
            cfg = load_user_config()
            self.assertTrue(expected_cfg_path.is_file())
            self.assertEqual(cfg.ipv4, '0.0.0.0')
            self.assertEqual(cfg.port, 2003)
            self.assertIs(cfg.open_browser, True)
            self.assertIs(cfg.debug, True)
            self.assertEqual(cfg.export_workers, 4)
            self.assertAlmostEqual(float(cfg.default_valid_ratio), 0.2)
            self.assertEqual(cfg.default_predict_model, 'yolo11m.pt')

            # User edits persist across reloads
            cfg.port = 2099
            cfg.export_workers = 6
            cfg.default_predict_model = 'yolo11n.pt'
            cfg.default_predict_conf = 0.35
            cfg.default_predict_imgsz = 512

            reloaded = load_user_config()
            self.assertEqual(reloaded.port, 2099)
            self.assertEqual(reloaded.export_workers, 6)
            self.assertEqual(reloaded.default_predict_model, 'yolo11n.pt')

            runtime = build_runtime_data_store(cfg=reloaded)
            self.assertEqual(runtime['export_workers'], 6)
            self.assertEqual(runtime['export_dataset']['parameters']['workers'], 6)
            self.assertEqual(runtime['default_predict_model'], 'yolo11n.pt')
            self.assertAlmostEqual(runtime['default_predict_conf'], 0.35)
            self.assertEqual(runtime['default_predict_imgsz'], 512)
            self.assertEqual(runtime['predict']['parameters']['model'], 'yolo11n.pt')

            app.config['data'] = runtime
            client = app.test_client()
            ws_info = client.get('/api/workspace/info').get_json()
            self.assertEqual(ws_info['status'], 'success')
            self.assertEqual(Path(ws_info['config_path']), expected_cfg_path)

            # 2. Legacy partial config.py preserves user values & migrates legacy `data_store`
            legacy_cfg_path = self.root / 'legacy_hexss' / 'labeler' / 'config.py'
            legacy_cfg_path.parent.mkdir(parents=True, exist_ok=True)
            legacy_media = self.root / 'legacy_media_src'
            legacy_cfg_path.write_text(
                f"ipv4 = '127.0.0.1'\n"
                f"port = 2055\n"
                f"open_browser = False\n"
                f"data_store = {{'media_dir': {str(legacy_media)!r}}}\n",
                encoding='utf-8',
            )
            migrated_cfg = load_user_config(legacy_cfg_path)
            self.assertEqual(migrated_cfg.ipv4, '127.0.0.1')
            self.assertEqual(migrated_cfg.port, 2055)
            self.assertIs(migrated_cfg.open_browser, False)
            migrated_rt = build_runtime_data_store(cfg=migrated_cfg)
            self.assertEqual(migrated_rt['media_dir'], legacy_media)
            self.assertEqual(migrated_rt['export_workers'], 4)

            # 3. Old default `YOLO_detect` path upgrades automatically to `yolo`
            old_default_yolo = fake_hexss_dir / 'labeler' / 'YOLO_detect'
            cfg.yolo_dir = str(old_default_yolo)
            upgraded_cfg = load_user_config()
            self.assertEqual(Path(upgraded_cfg.yolo_dir), fake_hexss_dir / 'labeler' / 'yolo')

    def test_augmentation_exact_and_affine_math(self):
        from hexss.labeler import augmentation as aug

        # Non-square image (W=120, H=80) with a pure red target rectangle
        w, h = 120, 80
        img = np.zeros((h, w, 3), dtype=np.uint8)
        x1, x2, y1, y2 = 24, 60, 16, 52
        img[y1:y2, x1:x2] = (0, 0, 255)
        orig_boxes = [(0, [(x1 + x2) / 2 / w, (y1 + y2) / 2 / h, (x2 - x1) / w, (y2 - y1) / h])]

        def red_bbox(bgr):
            ih, iw = bgr.shape[:2]
            ys, xs = np.where((bgr[:, :, 2] > 200) & (bgr[:, :, 0] < 50))
            xmin, xmax = float(xs.min()), float(xs.max() + 1)
            ymin, ymax = float(ys.min()), float(ys.max() + 1)
            return [(xmin + xmax) / 2 / iw, (ymin + ymax) / 2 / ih, (xmax - xmin) / iw, (ymax - ymin) / ih]

        # Lossless Flip & 90° Rotate must match exact transformed red pixels
        for hf in (False, True):
            for vf in (False, True):
                im_f, bx_f = aug.apply_flip(img, orig_boxes, hflip=hf, vflip=vf)
                np.testing.assert_allclose(bx_f[0][1], red_bbox(im_f), atol=1e-6)

        for mode in ('cw', 'ccw', '180'):
            im_r, bx_r = aug.apply_rotate90(img, orig_boxes, mode)
            np.testing.assert_allclose(bx_r[0][1], red_bbox(im_r), atol=1e-6)

        # Combined Rotation + Shear must stay within [0, 1] and enclose the warped target
        im_aff, bx_aff = aug.apply_affine_and_boxes(img, orig_boxes, angle_deg=25.0, shear_x_deg=12.0, shear_y_deg=-8.0)
        self.assertEqual(im_aff.shape, img.shape)
        self.assertEqual(len(bx_aff), 1)
        for v in bx_aff[0][1]:
            self.assertGreaterEqual(v, 0.0)
            self.assertLessEqual(v, 1.0)

        # Brightness direction flags
        base_gray = np.full((32, 32, 3), 120, dtype=np.uint8)
        self.assertGreater(aug.apply_photometric(base_gray, brightness_delta=40).mean(), base_gray.mean())
        self.assertLess(aug.apply_photometric(base_gray, brightness_delta=-40).mean(), base_gray.mean())

    def test_export_dataset_with_augmentation_no_valid_leakage(self):
        ds = MediaDataset(self.img_dir)
        for fk in ds.get_frame_keys():
            ds.update_box(fk, 'b1', [0.5, 0.5, 0.3, 0.3], detection_label='obj')
        ds.release()

        out_dir = self.yolo_dir / 'aug_export'
        progress = {'status': 'idle', 'result': {'percent': 0, 'message': ''}}
        aug_cfg = {
            'enabled': True,
            'outputs_per_example': 3,
            'flip': {'horizontal': True, 'vertical': True},
            'rotate90': {'clockwise': True, 'counter_clockwise': True, 'upside_down': True},
            'rotation': {'deg': 20},
            'shear': {'horizontal': 10, 'vertical': 10},
            'saturation': {'percent': 40},
            'exposure': {'percent': 30},
            'brightness': {'percent': 25, 'brighten': True, 'darken': True},
            'hue': {'deg': 30},
        }
        convert_to_detection_datasets(
            [self.img_dir],
            out_dir,
            valid_ratio=0.34,
            workers=2,
            progress_data=progress,
            augmentation=aug_cfg,
        )
        self.assertEqual(progress['status'], 'completed')

        val_imgs = list((out_dir / 'datasets' / 'valid' / 'images').glob('*.png'))
        train_imgs = list((out_dir / 'datasets' / 'train' / 'images').glob('*.png'))
        self.assertGreaterEqual(len(val_imgs), 1)
        # Valid set must never contain `_aug` files
        for p in val_imgs:
            self.assertNotIn('_aug', p.stem)

        train_aug = [p for p in train_imgs if '_aug' in p.stem]
        self.assertGreater(len(train_aug), 0)

    def test_export_preview_endpoint(self):
        runtime = build_runtime_data_store(media_dir=self.media_dir, yolo_dir=self.yolo_dir)
        app.config['data'] = runtime
        client = app.test_client()

        client.post('/api/update_box', json={
            'source': 'cam.v2',
            'frame_key': 'frame_1.webp',
            'box_id': 'b1',
            'xywhn': [0.5, 0.5, 0.4, 0.4],
            'detection_label': 'part',
        })
        res = client.post('/api/detect/export_dataset/preview', json={
            'source': 'cam.v2',
            'frame_key': 'frame_1.webp',
            'augmentation': {
                'enabled': True,
                'rotation': {'deg': 25},
                'hue': {'deg': 45},
            },
        })
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body['status'], 'success')
        self.assertTrue(body['image'].startswith('data:image/jpeg;base64,'))
        self.assertEqual(body['box_count'], 1)

    def test_jobs_status_endpoint_for_reload_sync(self):
        runtime = build_runtime_data_store(media_dir=self.media_dir, yolo_dir=self.yolo_dir)
        runtime['training']['status'] = 'completed'
        runtime['training']['result']['percent'] = 100
        runtime['training']['logs'] = ['[12:00:00] Epoch 1/10']
        app.config['data'] = runtime
        client = app.test_client()

        res = client.get('/api/jobs/status')
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body['status'], 'success')
        self.assertEqual(body['training']['status'], 'completed')
        self.assertEqual(body['training']['logs'], ['[12:00:00] Epoch 1/10'])
        self.assertIn('export_dataset', body)
        self.assertIn('predict', body)

    def test_preprocessing_static_crop_tile_and_unproject_math(self):
        from hexss.labeler import preprocessing as pre

        # Simulate high-res 1920x1080 frame with tiny target [0.613, 0.490, 0.011, 0.025]
        img = np.zeros((1080, 1920, 3), dtype=np.uint8)
        orig_box = [0.613, 0.490, 0.011, 0.025]
        boxes = [('th', orig_box)]

        # 1. Static Crop (Center ROI) + Unproject roundtrip
        cfg_crop = pre.sanitize_preprocess_config({
            'enabled': True,
            'static_crop': {
                'enabled': True,
                'horizontal_range': [20, 80],
                'vertical_range': [10, 90],
            },
        })
        patches_crop = pre.generate_detection_patches(img, boxes, cfg_crop)
        self.assertEqual(len(patches_crop), 1)
        p_crop = patches_crop[0]
        self.assertEqual(p_crop.image.shape, (864, 1152, 3))
        self.assertGreater(p_crop.boxes[0][1][2], orig_box[2] * 1.5)
        unproj_crop = pre.unproject_xywhn_from_window(p_crop.boxes[0][1], p_crop.window_px, 1920, 1080)
        np.testing.assert_allclose(unproj_crop, orig_box, atol=1e-5)

        # 2. Tile 3x3 with 15% overlap + Unproject roundtrip
        cfg_tile = pre.sanitize_preprocess_config({
            'enabled': True,
            'tile': {
                'enabled': True,
                'rows': 3,
                'cols': 3,
                'overlap_percent': 15.0,
                'keep_empty_ratio': 0.0,
            },
        })
        patches_tile = pre.generate_detection_patches(img, boxes, cfg_tile)
        self.assertGreaterEqual(len(patches_tile), 1)
        self.assertLess(len(patches_tile), 9)
        for pt in patches_tile:
            self.assertEqual(len(pt.boxes), 1)
            self.assertGreater(pt.boxes[0][1][2], orig_box[2] * 2.5)
            unproj_t = pre.unproject_xywhn_from_window(pt.boxes[0][1], pt.window_px, 1920, 1080)
            np.testing.assert_allclose(unproj_t, orig_box, atol=1e-5)

    def test_export_with_tile_and_isolate_objects_no_leakage(self):
        tile_src = self.media_dir / 'hi_res_set'
        tile_src.mkdir()
        for i in range(4):
            _write_test_image(tile_src / f'f_{i}.png', color=(20, 40, 60), size=(240, 180))

        ds = MediaDataset(tile_src)
        for fk in ds.get_frame_keys():
            ds.update_box(fk, 'b1', [0.5, 0.5, 0.12, 0.15], detection_label='th')
            ds.update_box(fk, 'b2', [0.22, 0.28, 0.10, 0.12], detection_label='us')
        ds.release()

        # A) Export with Static Crop + Tile 2x2 (Detection) — zero source-frame leakage
        out_tile = self.yolo_dir / 'tile_export'
        prog_tile = {'status': 'idle', 'result': {'percent': 0, 'message': ''}}
        convert_to_detection_datasets(
            [tile_src],
            out_tile,
            valid_ratio=0.25,
            workers=2,
            progress_data=prog_tile,
            preprocessing={
                'enabled': True,
                'static_crop': {'enabled': True, 'horizontal_range': [10, 90], 'vertical_range': [10, 90]},
                'tile': {'enabled': True, 'rows': 2, 'cols': 2, 'overlap_percent': 20, 'keep_empty_ratio': 0.0},
            },
            augmentation={'enabled': True, 'outputs_per_example': 2, 'flip': {'horizontal': True}},
        )
        self.assertEqual(prog_tile['status'], 'completed')
        tile_meta = json.loads((out_tile / 'config.json').read_text(encoding='utf-8'))
        self.assertEqual(tile_meta['task'], 'detect')
        self.assertTrue(tile_meta['preprocessing']['tile']['enabled'])

        val_stems = [p.stem for p in (out_tile / 'datasets' / 'valid' / 'images').glob('*.png')]
        train_stems = [p.stem for p in (out_tile / 'datasets' / 'train' / 'images').glob('*.png')]
        self.assertGreater(len(val_stems), 0)
        self.assertGreater(len(train_stems), 0)

        def base_frame_id(stem: str) -> str:
            s = re.sub(r'_aug[0-9]+$', '', stem)
            s = re.sub(r'_r[0-9]+c[0-9]+$', '', s)
            return re.sub(r'_crop$', '', s)

        val_frames = {base_frame_id(s) for s in val_stems}
        train_frames = {base_frame_id(s) for s in train_stems}
        self.assertTrue(val_frames.isdisjoint(train_frames))
        for s in val_stems:
            self.assertNotIn('_aug', s)

        # B) Export with Isolate Objects -> YOLO Classification folder layout
        out_iso = self.yolo_dir / 'iso_export'
        prog_iso = {'status': 'idle', 'result': {'percent': 0, 'message': ''}}
        convert_to_detection_datasets(
            [tile_src],
            out_iso,
            valid_ratio=0.25,
            workers=2,
            progress_data=prog_iso,
            preprocessing={
                'enabled': True,
                'isolate_objects': {'enabled': True, 'padding_percent': 15, 'square_crop': True},
            },
            augmentation={'enabled': True, 'outputs_per_example': 1, 'flip': {'horizontal': True}},
        )
        self.assertEqual(prog_iso['status'], 'completed')
        iso_meta = json.loads((out_iso / 'config.json').read_text(encoding='utf-8'))
        self.assertEqual(iso_meta['task'], 'classify')
        self.assertEqual(sorted(iso_meta['names']), ['th', 'us'])
        self.assertTrue((out_iso / 'datasets' / 'train' / 'th').is_dir())
        self.assertTrue((out_iso / 'datasets' / 'valid' / 'us').is_dir())
        self.assertGreater(len(list((out_iso / 'datasets' / 'train' / 'th').glob('*.png'))), 0)

        # Preview API in both overview & classify modes
        runtime = build_runtime_data_store(media_dir=self.media_dir, yolo_dir=self.yolo_dir)
        app.config['data'] = runtime
        client = app.test_client()

        res_ov = client.post('/api/detect/export_dataset/preview', json={
            'source': 'hi_res_set',
            'frame_key': 'f_0.png',
            'preview_mode': 'overview',
            'preprocessing': {'enabled': True, 'tile': {'enabled': True, 'rows': 2, 'cols': 2}},
        })
        self.assertEqual(res_ov.status_code, 200)
        self.assertEqual(res_ov.get_json()['patch_count'], 4)

        res_cls = client.post('/api/detect/export_dataset/preview', json={
            'source': 'hi_res_set',
            'frame_key': 'f_0.png',
            'preprocessing': {'enabled': True, 'isolate_objects': {'enabled': True, 'padding_percent': 10}},
        })
        self.assertEqual(res_cls.status_code, 200)
        self.assertEqual(res_cls.get_json()['task'], 'classify')

    def test_preprocess_aware_tiled_predict_and_nms(self):
        exp_dir = self.yolo_dir / 'tiled_exp'
        (exp_dir / 'datasets').mkdir(parents=True)
        weights_dir = exp_dir / 'model' / 'train' / 'weights'
        weights_dir.mkdir(parents=True)
        best_pt = weights_dir / 'best.pt'
        best_pt.write_bytes(b'fake-tiled-weights')

        (exp_dir / 'config.json').write_text(json.dumps({
            'task': 'detect',
            'names': ['th'],
            'preprocessing': {
                'enabled': True,
                'static_crop': {'enabled': False, 'horizontal_range': [0, 100], 'vertical_range': [0, 100]},
                'tile': {'enabled': True, 'rows': 2, 'cols': 2, 'overlap_percent': 25.0, 'keep_empty_ratio': 0.0},
            },
        }), encoding='utf-8')

        pred_src = self.media_dir / 'overlap_scene'
        pred_src.mkdir()
        scene = np.zeros((100, 200, 3), dtype=np.uint8)
        scene[44:56, 94:106] = (0, 255, 0)
        ok, buf = cv2.imencode('.png', scene)
        assert ok
        (pred_src / 'scene.png').write_bytes(buf.tobytes())

        class _FakeTensor:
            def __init__(self, arr):
                self._arr = np.array(arr, dtype=np.float32)

            def cpu(self):
                return self

            def numpy(self):
                return self._arr

        class _FakeBox:
            def __init__(self, xywhn, conf=0.91):
                self.xywhn = _FakeTensor([xywhn])
                self.conf = _FakeTensor([conf])
                self.cls = _FakeTensor([0])

        class _FakeResult:
            def __init__(self, boxes):
                self.names = {0: 'th'}
                self.boxes = boxes

        class _TileDetectorYOLO:
            def __init__(self):
                self.calls = 0

            def predict(self, patch, *args, **kwargs):
                self.calls += 1
                ph, pw = patch.shape[:2]
                ys, xs = np.where(patch[:, :, 1] > 200)
                if xs.size == 0:
                    return [_FakeResult([])]
                x1, x2 = float(xs.min()), float(xs.max() + 1)
                y1, y2 = float(ys.min()), float(ys.max() + 1)
                xywhn = [(x1 + x2) / 2.0 / pw, (y1 + y2) / 2.0 / ph, (x2 - x1) / pw, (y2 - y1) / ph]
                return [_FakeResult([_FakeBox(xywhn, conf=0.90 + 0.01 * self.calls)])]

        fake_yolo = _TileDetectorYOLO()
        runtime = build_runtime_data_store(media_dir=self.media_dir, yolo_dir=self.yolo_dir)
        app.config['data'] = runtime
        client = app.test_client()

        with patch.object(detect_predict, 'load_yolo_model', return_value=fake_yolo):
            res = client.post('/api/detect/predict/start', json={
                'source': 'overlap_scene',
                'model': 'tiled_exp/model/train/weights/best.pt',
                'conf': 0.4,
                'mode': 'frame',
                'frame_key': 'scene.png',
                'overwrite': True,
            })
            self.assertEqual(res.status_code, 200)
            for _ in range(40):
                if runtime['predict']['status'] in ('completed', 'error'):
                    break
                time.sleep(0.05)
            self.assertEqual(runtime['predict']['status'], 'completed')

        self.assertEqual(fake_yolo.calls, 4)
        upd = client.get(
            '/api/update_frame?source=overlap_scene&frame_key=scene.png'
            '&model=tiled_exp/model/train/weights/best.pt'
        ).get_json()
        pred_boxes = upd['annotation']['detections']['result']['boxes']
        self.assertEqual(len(pred_boxes), 1)
        np.testing.assert_allclose(pred_boxes[0]['xywhn'], [0.5, 0.5, 12.0 / 200.0, 12.0 / 100.0], atol=1e-4)

    def test_detect_model_with_classify_export_config_still_predicts(self):
        exp_dir = self.yolo_dir / 'detect' / 'export_result'
        (exp_dir / 'datasets').mkdir(parents=True)
        (exp_dir / 'config.json').write_text(json.dumps({
            'task': 'classify',
            'names': ['a', 'b'],
            'preprocessing': {'enabled': True, 'isolate_objects': {'enabled': True}},
        }), encoding='utf-8')

        run_dir = exp_dir / 'model' / 'train-6'
        (run_dir / 'weights').mkdir(parents=True)
        (run_dir / 'weights' / 'best.pt').write_bytes(b'fake-detect-weights')
        (run_dir / 'args.yaml').write_text("task: detect\nmode: train\n", encoding='utf-8')

        class _DetectYOLO:
            task = 'detect'

            def predict(self, *args, **kwargs):
                class _R:
                    names = {0: 'a'}
                    boxes = []
                return [_R()]

        runtime = build_runtime_data_store(media_dir=self.media_dir, yolo_dir=self.yolo_dir)
        app.config['data'] = runtime
        client = app.test_client()

        with patch.object(detect_predict, 'load_yolo_model', return_value=_DetectYOLO()):
            res = client.post('/api/detect/predict/start', json={
                'source': 'cam.v2',
                'model': 'detect/export_result/model/train-6/weights/best.pt',
                'mode': 'frame',
                'overwrite': True,
            })
            self.assertEqual(res.status_code, 200)
            for _ in range(40):
                if runtime['predict']['status'] in ('completed', 'error'):
                    break
                time.sleep(0.05)
            self.assertEqual(runtime['predict']['status'], 'completed')

    def test_classify_model_rejected_even_if_export_config_missing_or_detect(self):
        exp_dir = self.yolo_dir / 'detect' / 'mixed_exp'
        (exp_dir / 'datasets').mkdir(parents=True)
        (exp_dir / 'config.json').write_text(json.dumps({
            'task': 'detect',
            'names': ['a', 'b'],
        }), encoding='utf-8')

        run_dir = exp_dir / 'model' / 'train-cls'
        (run_dir / 'weights').mkdir(parents=True)
        (run_dir / 'weights' / 'best.pt').write_bytes(b'fake-cls-weights')

        class _ClassifyYOLO:
            task = 'classify'

        runtime = build_runtime_data_store(media_dir=self.media_dir, yolo_dir=self.yolo_dir)
        app.config['data'] = runtime
        client = app.test_client()

        with patch.object(detect_predict, 'load_yolo_model', return_value=_ClassifyYOLO()):
            res = client.post('/api/detect/predict/start', json={
                'source': 'cam.v2',
                'model': 'detect/mixed_exp/model/train-cls/weights/best.pt',
                'mode': 'frame',
                'frame_key': 'frame_0.jpg',
                'overwrite': True,
            })
            self.assertEqual(res.status_code, 200)
            for _ in range(40):
                if runtime['predict']['status'] in ('completed', 'error'):
                    break
                time.sleep(0.05)
            self.assertEqual(runtime['predict']['status'], 'error')
            self.assertIn('Classification model', runtime['predict']['result']['message'])

    def test_security_darkening_export_collisions_and_log_seq(self):
        from hexss.labeler import app as app_mod
        from hexss.labeler import augmentation as aug_mod
        from hexss.labeler import export_dataset as exp_mod

        # 1. Darkening must not invert black pixels via abs()
        black = np.zeros((16, 16, 3), dtype=np.uint8)
        darkened = aug_mod.apply_photometric(black, brightness_delta=-100.0)
        self.assertEqual(int(darkened.max()), 0)

        # 2. Export prefix & case-insensitive stem collisions
        p1 = exp_mod._build_source_export_prefix(self.root / 'a' / 'cam1', True)
        p2 = exp_mod._build_source_export_prefix(self.root / 'b' / 'cam1', True)
        self.assertNotEqual(p1, p2)
        s1 = exp_mod._build_export_stem(p1, 'img_a.jpg', True, {'img_a'})
        s2 = exp_mod._build_export_stem(p1, 'img_A.png', True, {'img_a'})
        self.assertNotEqual(s1.lower(), s2.lower())

        # 3. Training log_seq keeps advancing after >800 lines
        training_state = {'logs': [], '_last_transient': False, 'log_seq': 0}
        for i in range(850):
            app_mod._append_train_log(training_state, f"line {i}")
        self.assertEqual(len(training_state['logs']), 800)
        self.assertEqual(training_state['log_seq'], 850)

        # 4. Path traversal rejected on training project and frame_key endpoints
        runtime = build_runtime_data_store(media_dir=self.media_dir, yolo_dir=self.yolo_dir)
        app.config['data'] = runtime
        client = app.test_client()

        res_proj = client.post('/api/detect/training/start', json={
            'folder_name': 'detect/exp_test',
            'project': '../outside',
        })
        self.assertEqual(res_proj.status_code, 400)

        res_upd = client.get('/api/update_frame?source=cam.v2&frame_key=../secret')
        self.assertEqual(res_upd.status_code, 400)

        res_clr = client.post('/api/detect/predict/clear', json={
            'source': 'cam.v2',
            'frame_key': '../secret',
        })
        self.assertEqual(res_clr.status_code, 400)

        res_dsm = client.post('/api/detect/predict/dismiss', json={
            'source': 'cam.v2',
            'frame_key': '../secret',
        })
        self.assertEqual(res_dsm.status_code, 400)

    def test_sanitizers_classify_aug_relative_meta_and_lru_cache(self):
        from hexss.labeler import app as app_mod
        from hexss.labeler import augmentation as aug_mod
        from hexss.labeler import preprocessing as pre_mod

        # 1. Sanitizers handle None, non-numeric, NaN, inf safely
        p_cfg = pre_mod.sanitize_preprocess_config({
            'enabled': True,
            'min_visibility': None,
            'min_box_px': float('inf'),
            'tile': {'enabled': True, 'rows': 'bad', 'overlap_percent': float('nan')},
        })
        self.assertEqual(p_cfg['min_visibility'], 0.20)
        self.assertEqual(p_cfg['min_box_px'], 4.0)
        self.assertEqual(p_cfg['tile']['rows'], 2)
        self.assertEqual(p_cfg['tile']['overlap_percent'], 10.0)

        a_cfg = aug_mod.sanitize_aug_config({
            'enabled': True,
            'outputs_per_example': None,
            'min_box_px': float('nan'),
            'rotation': {'deg': 'not-a-num'},
        })
        self.assertEqual(a_cfg['outputs_per_example'], 2)
        self.assertEqual(a_cfg['min_box_px'], 4.0)
        self.assertEqual(a_cfg['rotation']['deg'], 0.0)

        # 2. Classification augmentation with require_boxes=False keeps variants even with boxes=[]
        crop = np.full((32, 32, 3), 128, dtype=np.uint8)
        variants = aug_mod.generate_augmented_samples(
            crop,
            [],
            {'enabled': True, 'outputs_per_example': 3, 'rotation': {'deg': 35.0}},
            require_boxes=False,
        )
        self.assertEqual(len(variants), 3)

        # 3. Relative existing model_path resolves parent config.json
        rel_exp = self.yolo_dir / 'rel_exp'
        (rel_exp / 'datasets').mkdir(parents=True)
        (rel_exp / 'config.json').write_text(json.dumps({'task': 'detect', 'names': ['x']}), encoding='utf-8')
        w_dir = rel_exp / 'model' / 'train' / 'weights'
        w_dir.mkdir(parents=True)
        pt = w_dir / 'best.pt'
        pt.write_bytes(b'fake')
        import os
        prev_cwd = os.getcwd()
        try:
            os.chdir(w_dir)
            meta = detect_predict.resolve_model_export_metadata('best.pt')
            self.assertEqual(meta.get('task'), 'detect')
        finally:
            os.chdir(prev_cwd)

        # 4. _get_dataset bounds cache size to _MAX_CACHED_DATASETS
        runtime = build_runtime_data_store(media_dir=self.media_dir, yolo_dir=self.yolo_dir)
        for i in range(12):
            d = self.media_dir / f"src_{i:02d}"
            d.mkdir(exist_ok=True)
            app_mod._get_dataset(runtime, f"src_{i:02d}")
        self.assertLessEqual(len(runtime['_datasets']), app_mod._MAX_CACHED_DATASETS)


if __name__ == '__main__':
    unittest.main()
