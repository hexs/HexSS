import time

import cv2
from flask import Blueprint, Response, jsonify, request

from .. import runtime
from .common import error_response

bp = Blueprint('cameras', __name__)

DEFAULT_PROP_NAMES = [
    'CAP_PROP_FRAME_WIDTH',
    'CAP_PROP_FRAME_HEIGHT',
    'CAP_PROP_FOURCC',
    'CAP_PROP_FPS',
    'CAP_PROP_AUTO_EXPOSURE',
    'CAP_PROP_EXPOSURE',
    'CAP_PROP_BRIGHTNESS',
    'CAP_PROP_CONTRAST',
    'CAP_PROP_SATURATION',
    'CAP_PROP_GAIN',
    'CAP_PROP_AUTOFOCUS',
    'CAP_PROP_FOCUS',
    'CAP_PROP_ZOOM',
    'CAP_PROP_AUTO_WB',
    'CAP_PROP_WB_TEMPERATURE',
    'CAP_PROP_BUFFERSIZE',
]


@bp.route('/api/cameras', methods=['GET'])
def list_cameras():
    if request.args.get('refresh') in ('1', 'true', 'yes'):
        cams = runtime.cam_manager.rescan()
    else:
        cams = runtime.cam_manager.get_list()
    return jsonify({"success": True, "os": runtime.cam_manager.os_name, "cameras": cams})


@bp.route('/api/connect/<int:cam_id>', methods=['POST'])
def connect_camera(cam_id):
    body = request.get_json(silent=True) or {}
    settings = body.get('settings')
    props = body.get('props')
    ok = runtime.cam_manager.connect(cam_id, settings=settings, props=props)
    if not ok:
        return jsonify({"success": False, "code": "CONNECT_FAILED", "message": f"cannot open camera {cam_id}", "state": None})
    return jsonify({"success": True, "state": runtime.cam_manager.get_state(cam_id)})


@bp.route('/api/disconnect/<int:cam_id>', methods=['POST'])
def disconnect_camera(cam_id):
    ok = runtime.cam_manager.disconnect(cam_id)
    if not ok:
        return jsonify({"success": False, "code": "NOT_CONNECTED", "message": f"camera {cam_id} is not connected"})
    return jsonify({"success": True})


@bp.route('/api/camera/<int:cam_id>/state', methods=['GET'])
def camera_state(cam_id):
    state = runtime.cam_manager.get_state(cam_id)
    if state is None:
        return jsonify({"connected": False})
    return jsonify(state)


@bp.route('/api/camera/<int:cam_id>/settings', methods=['POST'])
def camera_settings(cam_id):
    body = request.get_json(silent=True) or {}
    reconnect = bool(body.get('reconnect', False))
    settings = {
        'fourcc': body.get('fourcc'),
        'width': body.get('width'),
        'height': body.get('height'),
        'fps': body.get('fps'),
    }

    if reconnect and cam_id in runtime.cam_manager.active_caps:
        runtime.cam_manager.disconnect(cam_id)

    if cam_id not in runtime.cam_manager.active_caps:
        if not runtime.cam_manager.connect(cam_id, settings=settings):
            return error_response('CONNECT_FAILED', f"cannot open camera {cam_id}", 500)
        actual = runtime.cam_manager.get_state(cam_id)
        mismatches = actual.get('mismatches', []) if actual else []
        return jsonify({
            "success": True,
            "ok": len(mismatches) == 0,
            "requested": {k: v for k, v in settings.items() if v not in (None, '')},
            "actual": actual,
            "mismatches": mismatches,
            "message": '; '.join(mismatches) if mismatches else 'applied on connect',
        })

    result = runtime.cam_manager.apply_settings(cam_id, **settings)
    return jsonify({"success": True, **result})


@bp.route('/api/camera/<int:cam_id>/prop', methods=['POST'])
def camera_prop(cam_id):
    body = request.get_json(silent=True) or {}
    prop_name = body.get('prop_name', '')
    prop_val = body.get('prop_val')
    if cam_id not in runtime.cam_manager.active_caps:
        if not runtime.cam_manager.connect(cam_id):
            return error_response('CONNECT_FAILED', f"cannot open camera {cam_id}", 500)
    result = runtime.cam_manager.set_prop(cam_id, prop_name, prop_val)
    return jsonify({"success": True, **result, "state": runtime.cam_manager.get_state(cam_id)})


@bp.route('/api/camera/<int:cam_id>/props', methods=['GET'])
def camera_props_get(cam_id):
    if cam_id not in runtime.cam_manager.active_caps:
        return error_response('NOT_CONNECTED', f"camera {cam_id} is not connected", 404)
    names_raw = request.args.get('names', '')
    names = [n.strip() for n in names_raw.split(',') if n.strip()] if names_raw else DEFAULT_PROP_NAMES
    values = runtime.cam_manager.get_props(cam_id, names)
    return jsonify({"success": True, "props": values, "state": runtime.cam_manager.get_state(cam_id)})


@bp.route('/api/camera/<int:cam_id>/probe', methods=['POST'])
def camera_probe(cam_id):
    body = request.get_json(silent=True) or {}
    resolutions = body.get('resolutions')
    fourccs = body.get('fourccs')
    parsed_res = None
    if isinstance(resolutions, list):
        try:
            parsed_res = [(int(item[0]), int(item[1])) for item in resolutions]
        except (TypeError, ValueError, IndexError):
            return error_response('INVALID_RESOLUTIONS', 'resolutions must be a list of [width, height] pairs', 400)
    result = runtime.cam_manager.probe_resolutions(cam_id, resolutions=parsed_res, fourccs=fourccs)
    if not result.get('ok'):
        return error_response('PROBE_FAILED', result.get('message', 'probe failed'), 500)
    return jsonify({"success": True, **result})


@bp.route('/api/image/<int:cam_id>', methods=['GET'])
def get_camera_image(cam_id):
    quality = max(1, min(100, request.args.get('quality', default=95, type=int)))
    frame = runtime.cam_manager.read(cam_id)
    if frame is None:
        return error_response('NO_IMAGE', "no image found or camera not connected", 404)

    ok, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        return error_response('ENCODE_FAILED', "image encoding failed", 500)
    return Response(buffer.tobytes(), mimetype='image/jpeg')


def generate_frames(cam_id: int, max_width=None, fps: float = 30.0, quality: int = 80):
    """MJPEG stream generator: exits cleanly when camera disconnects and skips duplicate frames."""
    interval = 1.0 / max(1.0, min(float(fps), 60.0))
    params = [int(cv2.IMWRITE_JPEG_QUALITY), max(1, min(100, int(quality)))]
    last_seq = -1
    while cam_id in runtime.cam_manager.active_caps:
        seq = runtime.cam_manager.frame_seq.get(cam_id, 0)
        frame = runtime.cam_manager.read(cam_id)
        if frame is None or seq == last_seq:
            time.sleep(0.01)
            continue
        last_seq = seq
        if max_width and frame.shape[1] > max_width:
            h, w = frame.shape[:2]
            frame = cv2.resize(
                frame,
                (int(max_width), max(1, int(h * max_width / w))),
                interpolation=cv2.INTER_AREA,
            )
        ok, buf = cv2.imencode('.jpg', frame, params)
        if ok:
            yield (
                b'--frame\r\n'
                b'Content-Type: image/jpeg\r\n\r\n' + buf.tobytes() + b'\r\n'
            )
        time.sleep(interval)


@bp.route('/api/video/<int:cam_id>', methods=['GET'])
def video_feed(cam_id):
    if cam_id not in runtime.cam_manager.active_caps:
        return error_response('NOT_CONNECTED', "camera not connected", 404)
    w = request.args.get('w', type=int)
    fps = request.args.get('fps', default=15.0, type=float)
    quality = request.args.get('quality', default=80, type=int)
    return Response(
        generate_frames(cam_id, max_width=w, fps=fps, quality=quality),
        mimetype='multipart/x-mixed-replace; boundary=frame',
    )
