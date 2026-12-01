import glob
import math
import os
import platform
import threading
import time
from pathlib import Path

import cv2

SETTLE_FRAMES = 3

DEFAULT_PROBE_RESOLUTIONS = [
    (320, 240),
    (640, 480),
    (1280, 720),
    (1920, 1080),
    (2560, 1440),
    (3840, 2160),
]


def fourcc_to_str(value) -> str:
    """Convert an OpenCV numeric FOURCC value into a 4-char string."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return ''
    if v <= 0:
        return ''
    chars = [chr((v >> (8 * i)) & 0xFF) for i in range(4)]
    return ''.join(c if 32 <= ord(c) < 127 else '' for c in chars).strip()


def get_backend_api(os_name: str):
    if os_name == 'Windows':
        return cv2.CAP_DSHOW
    if os_name == 'Linux':
        return cv2.CAP_V4L2
    if os_name == 'Darwin':
        return cv2.CAP_AVFOUNDATION
    return cv2.CAP_ANY


def _query_v4l2_capture(dev_path: str) -> tuple[bool, str | None]:
    """Query Linux V4L2 VIDIOC_QUERYCAP to check V4L2_CAP_VIDEO_CAPTURE and card name."""
    import fcntl
    import struct

    VIDIOC_QUERYCAP = 0x80685600
    V4L2_CAP_VIDEO_CAPTURE = 0x00000001
    V4L2_CAP_DEVICE_CAPS = 0x80000000

    with open(dev_path, 'rb') as fd:
        buf = bytearray(104)
        fcntl.ioctl(fd, VIDIOC_QUERYCAP, buf)
    _driver, card, _bus, _ver, caps, dev_caps = struct.unpack('16s32s32sIII', buf[:92])
    eff_caps = dev_caps if (caps & V4L2_CAP_DEVICE_CAPS) else caps
    card_name = card.split(b'\x00', 1)[0].decode('utf-8', errors='replace').strip()
    return bool(eff_caps & V4L2_CAP_VIDEO_CAPTURE), card_name or None


def get_available_cameras(os_name: str) -> list[dict]:
    """Enumerate available camera devices with OS-specific metadata."""
    cameras: list[dict] = []
    if os_name == 'Windows':
        try:
            from pygrabber.dshow_graph import FilterGraph
            names = FilterGraph().get_input_devices()
            cameras = [{"id": i, "name": n, "path": ""} for i, n in enumerate(names)]
        except Exception:
            cameras = [
                {"id": 0, "name": "test 0", "path": ""},
                {"id": 1, "name": "test 1", "path": ""},
            ]
    elif os_name == 'Linux':
        by_id_map: dict[str, str] = {}
        for link in glob.glob('/dev/v4l/by-id/*'):
            try:
                by_id_map[os.path.realpath(link)] = link
            except OSError:
                pass

        sys_nodes = sorted(
            glob.glob('/sys/class/video4linux/video*'),
            key=lambda p: int(os.path.basename(p).replace('video', ''))
            if os.path.basename(p).replace('video', '').isdigit() else 9999,
        )
        for node_dir in sys_nodes:
            base = os.path.basename(node_dir)
            idx_str = base.replace('video', '')
            if not idx_str.isdigit():
                continue
            dev_idx = int(idx_str)
            dev_path = f"/dev/{base}"
            card_name = None
            try:
                is_capture, card_name = _query_v4l2_capture(dev_path)
                if not is_capture:
                    continue
            except OSError:
                # Fallback when device cannot be queried via ioctl: check sysfs index == 0
                index_file = os.path.join(node_dir, 'index')
                if os.path.exists(index_file):
                    try:
                        if Path(index_file).read_text(encoding='utf-8').strip() != '0':
                            continue
                    except OSError:
                        pass

            name = card_name or f"Camera {dev_idx}"
            if not card_name:
                name_file = os.path.join(node_dir, 'name')
                if os.path.exists(name_file):
                    try:
                        name = Path(name_file).read_text(encoding='utf-8').strip() or name
                    except OSError:
                        pass
            cameras.append({
                "id": dev_idx,
                "name": name,
                "path": by_id_map.get(dev_path, dev_path),
            })

        if not cameras:
            cameras = [
                {"id": 0, "name": "Camera 0", "path": "/dev/video0"},
                {"id": 1, "name": "Camera 1", "path": "/dev/video1"},
            ]
    else:
        cameras = [
            {"id": 0, "name": "Camera 0", "path": ""},
            {"id": 1, "name": "Camera 1", "path": ""},
        ]
    return cameras


class CameraManager:
    """Thread-safe OpenCV VideoCapture manager with atomic settings and frame-sequence tracking."""

    def __init__(self, event_bus=None):
        self.os_name = platform.system()
        self.api_pref = get_backend_api(self.os_name)
        self.available_cameras = get_available_cameras(self.os_name)
        self.active_caps: dict[int, cv2.VideoCapture] = {}
        self.latest_frames: dict[int, object] = {}
        self.threads: dict[int, threading.Thread] = {}
        self.running: dict[int, bool] = {}
        self.locks: dict[int, threading.RLock] = {}
        self.frame_seq: dict[int, int] = {}
        self.min_seq: dict[int, int] = {}
        self.requested_settings: dict[int, dict] = {}
        self._conn_lock = threading.Lock()
        self._event_bus = event_bus

    def _emit_state(self, cam_id: int) -> None:
        if self._event_bus is not None:
            state = self.get_state(cam_id) or {"connected": False}
            self._event_bus.publish("camera_state", {"cam_id": cam_id, **state})

    def rescan(self) -> list[dict]:
        self.available_cameras = get_available_cameras(self.os_name)
        return self.get_list()

    def resolve_device_id(self, cam_id=None, device_desc: dict | None = None) -> int:
        """Resolve camera index preferring stable path/name before falling back to index."""
        if device_desc:
            target_path = (device_desc.get('path') or '').strip()
            target_name = (device_desc.get('name') or '').strip()
            if target_path:
                for cam in self.available_cameras:
                    if cam.get('path') == target_path:
                        return int(cam['id'])
            if target_name:
                matches = [int(cam['id']) for cam in self.available_cameras if cam.get('name') == target_name]
                if len(matches) == 1:
                    return matches[0]
            if device_desc.get('index') not in (None, ''):
                return int(device_desc['index'])
        if cam_id not in (None, ''):
            return int(cam_id)
        raise RuntimeError('camera id not specified')

    def get_list(self) -> list[dict]:
        result = []
        seen_ids = set()
        for cam in self.available_cameras:
            cid = int(cam['id'])
            seen_ids.add(cid)
            connected = cid in self.active_caps
            result.append({
                "id": cid,
                "name": cam['name'],
                "path": cam.get('path', ''),
                "connected": connected,
                "state": self.get_state(cid) if connected else None,
            })
        for cid in sorted(self.active_caps.keys()):
            if cid not in seen_ids:
                result.append({
                    "id": cid,
                    "name": f"Camera {cid}",
                    "path": "",
                    "connected": True,
                    "state": self.get_state(cid),
                })
        return result

    def connect(self, cam_id: int, settings: dict | None = None, props: dict | None = None) -> bool:
        """Open camera idempotently; apply settings and props before starting reader thread."""
        cam_id = int(cam_id)
        with self._conn_lock:
            if cam_id in self.active_caps:
                if settings:
                    self.apply_settings(cam_id, **settings)
                if props:
                    for pname, pval in props.items():
                        self.set_prop(cam_id, pname, pval)
                return True

            cap = cv2.VideoCapture(cam_id, self.api_pref)
            if not cap.isOpened():
                cap.release()
                return False

            if self.os_name == 'Linux':
                # V4L2: request MJPG early so USB 2.0 cameras can negotiate 1080p.
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))

            self.active_caps[cam_id] = cap
            self.locks[cam_id] = threading.RLock()
            self.frame_seq[cam_id] = 0
            self.min_seq[cam_id] = 0
            self.latest_frames[cam_id] = None
            self.requested_settings[cam_id] = {}

            if settings:
                self.apply_settings(
                    cam_id,
                    fourcc=settings.get('fourcc'),
                    width=settings.get('width'),
                    height=settings.get('height'),
                    fps=settings.get('fps'),
                )
            if props:
                for pname, pval in props.items():
                    self.set_prop(cam_id, pname, pval)

            self.running[cam_id] = True
            thread = threading.Thread(target=self._update_frame, args=(cam_id, cap), daemon=True)
            self.threads[cam_id] = thread
            thread.start()

        self._emit_state(cam_id)
        return True

    def _update_frame(self, cam_id: int, cap) -> None:
        lock = self.locks.get(cam_id)
        while self.running.get(cam_id, False) and self.active_caps.get(cam_id) is cap:
            with lock:
                ret, frame = cap.read()
            if ret:
                self.latest_frames[cam_id] = frame
                self.frame_seq[cam_id] = self.frame_seq.get(cam_id, 0) + 1
            else:
                time.sleep(0.01)
            time.sleep(0.001)

    def disconnect(self, cam_id: int) -> bool:
        cam_id = int(cam_id)
        with self._conn_lock:
            cap = self.active_caps.get(cam_id)
            if cap is None:
                return False
            self.running[cam_id] = False
            thread = self.threads.pop(cam_id, None)
            if thread:
                thread.join(timeout=2.0)
            lock = self.locks.get(cam_id)
            got_lock = lock.acquire(timeout=3.0) if lock else False
            try:
                cap.release()
            finally:
                if got_lock and lock:
                    lock.release()
            for table in (
                self.active_caps,
                self.latest_frames,
                self.locks,
                self.frame_seq,
                self.min_seq,
                self.running,
                self.requested_settings,
            ):
                table.pop(cam_id, None)

        self._emit_state(cam_id)
        return True

    def get_state(self, cam_id: int) -> dict | None:
        cam_id = int(cam_id)
        cap = self.active_caps.get(cam_id)
        lock = self.locks.get(cam_id)
        if cap is None or lock is None:
            return None
        with lock:
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            fps = round(float(cap.get(cv2.CAP_PROP_FPS)), 2)
            fourcc = fourcc_to_str(cap.get(cv2.CAP_PROP_FOURCC))
        req = dict(self.requested_settings.get(cam_id, {}))
        mismatches = []
        if req.get('width') and width != int(req['width']):
            mismatches.append(f"width {req['width']}->{width}")
        if req.get('height') and height != int(req['height']):
            mismatches.append(f"height {req['height']}->{height}")
        if req.get('fourcc') and fourcc and fourcc.upper() != str(req['fourcc']).upper():
            mismatches.append(f"fourcc {req['fourcc']}->{fourcc}")
        return {
            'connected': True,
            'width': width,
            'height': height,
            'fps': fps,
            'fourcc': fourcc,
            'frame_seq': self.frame_seq.get(cam_id, 0),
            'requested': req,
            'mismatches': mismatches,
        }

    def get_props(self, cam_id: int, prop_names: list[str]) -> dict:
        cam_id = int(cam_id)
        cap = self.active_caps.get(cam_id)
        lock = self.locks.get(cam_id)
        if cap is None or lock is None:
            return {}
        values = {}
        with lock:
            for pname in prop_names:
                if not str(pname).startswith('CAP_PROP_'):
                    continue
                prop_id = getattr(cv2, pname, None)
                if prop_id is None:
                    continue
                val = cap.get(prop_id)
                if pname == 'CAP_PROP_FOURCC':
                    values[pname] = fourcc_to_str(val)
                else:
                    values[pname] = round(float(val), 4) if isinstance(val, (int, float)) else val
        return values

    def apply_settings(self, cam_id: int, fourcc=None, width=None, height=None, fps=None) -> dict:
        """Apply FOURCC -> WIDTH -> HEIGHT -> FPS atomically under lock and return requested vs actual."""
        cam_id = int(cam_id)
        cap = self.active_caps.get(cam_id)
        lock = self.locks.get(cam_id)
        if cap is None or lock is None:
            return {'ok': False, 'message': 'camera not connected'}

        req: dict = {}
        try:
            if fourcc not in (None, ''):
                code = str(fourcc).strip()
                if len(code) != 4:
                    return {'ok': False, 'message': f'FOURCC must be 4 chars, got {fourcc!r}'}
                req['fourcc'] = code
            if width not in (None, ''):
                w_val = int(float(width))
                if w_val <= 0:
                    return {'ok': False, 'message': f'invalid width: {width!r}'}
                req['width'] = w_val
            if height not in (None, ''):
                h_val = int(float(height))
                if h_val <= 0:
                    return {'ok': False, 'message': f'invalid height: {height!r}'}
                req['height'] = h_val
            if fps not in (None, ''):
                fps_val = float(fps)
                if math.isnan(fps_val) or fps_val <= 0:
                    return {'ok': False, 'message': f'invalid fps: {fps!r}'}
                req['fps'] = fps_val
        except (TypeError, ValueError) as e:
            return {'ok': False, 'message': f'invalid settings: {e}'}

        with lock:
            if 'fourcc' in req:
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*req['fourcc']))
            if 'width' in req:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(req['width']))
            if 'height' in req:
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(req['height']))
            if 'fps' in req:
                cap.set(cv2.CAP_PROP_FPS, float(req['fps']))
            self.requested_settings.setdefault(cam_id, {}).update(req)
            self.min_seq[cam_id] = self.frame_seq.get(cam_id, 0) + SETTLE_FRAMES + 1
            actual = self.get_state(cam_id)

        mismatches = []
        if 'width' in req and actual['width'] != req['width']:
            mismatches.append(f"width req {req['width']}, actual {actual['width']}")
        if 'height' in req and actual['height'] != req['height']:
            mismatches.append(f"height req {req['height']}, actual {actual['height']}")
        if 'fourcc' in req and actual['fourcc'] and actual['fourcc'].upper() != req['fourcc'].upper():
            mismatches.append(f"fourcc req {req['fourcc']}, actual {actual['fourcc']}")
        if 'fps' in req and actual['fps'] > 0 and not math.isclose(actual['fps'], req['fps'], rel_tol=0.05, abs_tol=1.0):
            mismatches.append(f"fps req {req['fps']:g}, actual {actual['fps']:g}")

        ok = len(mismatches) == 0
        msg = (
            f"applied {actual['width']}x{actual['height']} @ {actual['fps']} ({actual['fourcc'] or '-'})"
            if ok else '; '.join(mismatches)
        )
        self._emit_state(cam_id)
        return {
            'ok': ok,
            'requested': req,
            'actual': actual,
            'mismatches': mismatches,
            'message': msg,
        }

    def set_prop(self, cam_id: int, prop_name: str, prop_val) -> dict:
        cam_id = int(cam_id)
        cap = self.active_caps.get(cam_id)
        lock = self.locks.get(cam_id)
        if cap is None or lock is None:
            return {'ok': False, 'message': 'camera not connected'}

        prop_name = str(prop_name or '')
        prop_id = getattr(cv2, prop_name, None) if prop_name.startswith('CAP_PROP_') else None
        if prop_id is None:
            return {'ok': False, 'message': f'unknown property {prop_name!r}'}

        raw_fourcc = None
        if prop_name == 'CAP_PROP_FOURCC' and isinstance(prop_val, str):
            code = prop_val.strip()
            if len(code) != 4:
                return {'ok': False, 'message': f'FOURCC must be 4 characters, got {prop_val!r}'}
            raw_fourcc = code
            prop_val = cv2.VideoWriter_fourcc(*code)

        try:
            requested = float(prop_val)
            if math.isnan(requested) or math.isinf(requested):
                raise ValueError('NaN/Inf')
        except (TypeError, ValueError):
            return {'ok': False, 'message': f'invalid value {prop_val!r}'}

        with lock:
            current = cap.get(prop_id)
            if math.isclose(current, requested, rel_tol=1e-3, abs_tol=1e-6):
                return {
                    'ok': True,
                    'skipped': True,
                    'requested': raw_fourcc or requested,
                    'actual': fourcc_to_str(current) if prop_name == 'CAP_PROP_FOURCC' else current,
                    'message': 'unchanged, skipped',
                }
            accepted = cap.set(prop_id, requested)
            actual = cap.get(prop_id)
            self.min_seq[cam_id] = self.frame_seq.get(cam_id, 0) + SETTLE_FRAMES + 1

            req_store = self.requested_settings.setdefault(cam_id, {})
            if prop_name == 'CAP_PROP_FRAME_WIDTH':
                req_store['width'] = int(requested)
            elif prop_name == 'CAP_PROP_FRAME_HEIGHT':
                req_store['height'] = int(requested)
            elif prop_name == 'CAP_PROP_FPS':
                req_store['fps'] = requested
            elif prop_name == 'CAP_PROP_FOURCC':
                req_store['fourcc'] = raw_fourcc or fourcc_to_str(requested)

        matched = math.isclose(actual, requested, rel_tol=1e-3, abs_tol=1e-6)
        disp_req = raw_fourcc or requested
        disp_act = fourcc_to_str(actual) if prop_name == 'CAP_PROP_FOURCC' else actual
        self._emit_state(cam_id)
        return {
            'ok': bool(accepted) and matched,
            'skipped': False,
            'requested': disp_req,
            'actual': disp_act,
            'message': 'applied' if matched else f'requested {disp_req}, actual {disp_act}',
        }

    def probe_resolutions(
        self,
        cam_id: int,
        resolutions: list[tuple[int, int]] | None = None,
        fourccs: list[str] | None = None,
    ) -> dict:
        """Probe candidate resolutions/formats and restore original camera settings afterwards."""
        cam_id = int(cam_id)
        was_connected = cam_id in self.active_caps
        if not was_connected and not self.connect(cam_id):
            return {'ok': False, 'message': f'cannot open camera {cam_id}', 'results': []}

        original = self.get_state(cam_id)
        candidates = resolutions or DEFAULT_PROBE_RESOLUTIONS
        formats = fourccs or (['MJPG', 'YUYV'] if self.os_name == 'Linux' else [original.get('fourcc') or 'MJPG'])
        results = []

        try:
            for fmt in formats:
                for w, h in candidates:
                    res = self.apply_settings(cam_id, fourcc=fmt or None, width=int(w), height=int(h))
                    actual = res.get('actual') or {}
                    supported = (
                        actual.get('width') == int(w)
                        and actual.get('height') == int(h)
                        and (not fmt or not actual.get('fourcc') or actual.get('fourcc', '').upper() == fmt.upper())
                    )
                    results.append({
                        'requested': {'fourcc': fmt, 'width': int(w), 'height': int(h)},
                        'actual': {
                            'fourcc': actual.get('fourcc', ''),
                            'width': actual.get('width'),
                            'height': actual.get('height'),
                            'fps': actual.get('fps'),
                        },
                        'supported': bool(supported),
                    })
        finally:
            if original:
                self.apply_settings(
                    cam_id,
                    fourcc=original.get('fourcc') or None,
                    width=original.get('width'),
                    height=original.get('height'),
                    fps=original.get('fps') if (original.get('fps') or 0) > 0 else None,
                )
            if not was_connected:
                self.disconnect(cam_id)

        return {
            'ok': True,
            'restored': original if was_connected else None,
            'results': results,
        }

    def read(self, cam_id: int, fresh: bool = False, timeout: float = 2.0):
        """Return latest frame; when fresh=True, wait until a frame captured after last config change arrives."""
        cam_id = int(cam_id)
        if fresh:
            deadline = time.monotonic() + float(timeout)
            while (
                self.frame_seq.get(cam_id, 0) < self.min_seq.get(cam_id, 0)
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)
        return self.latest_frames.get(cam_id)
