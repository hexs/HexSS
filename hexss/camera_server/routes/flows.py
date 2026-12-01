import json
import threading
import time
import uuid

import cv2
from flask import Blueprint, Response, jsonify, request, stream_with_context

from .. import runtime
from ..executor import execute_startup, iter_flow
from ..profiles import extract_flow_nodes, load_profile_data
from .common import error_response

bp = Blueprint('flows', __name__)


def _execute_events(profile_name, trigger_name, nodes, entry_id, cameras_cfg, thumb_width, run_id, cancel_event):
    t0 = time.monotonic()
    start_payload = {
        "run_id": run_id,
        "profile": profile_name,
        "trigger_executed": trigger_name,
    }
    runtime.event_bus.publish("run_start", start_payload)
    yield "run_start", start_payload

    summary = {'steps': [], 'images': {}, 'images_meta': {}, 'cancelled': False}
    with runtime.run_lock:
        for ev_type, payload in iter_flow(
            nodes,
            entry_id,
            runtime.cam_manager,
            runtime.outputs,
            cameras_cfg=cameras_cfg,
            thumb_width=thumb_width,
            cancel_event=cancel_event,
        ):
            if ev_type == 'flow_summary':
                summary = payload
            else:
                ev_payload = {
                    "run_id": run_id,
                    "profile": profile_name,
                    "trigger_executed": trigger_name,
                    **payload,
                }
                runtime.event_bus.publish(ev_type, ev_payload)
                yield ev_type, ev_payload

    steps = summary['steps']
    duration_ms = int((time.monotonic() - t0) * 1000)
    has_error = any(s['status'] == 'error' for s in steps)
    cancelled = summary.get('cancelled', False)

    log_record = runtime.append_execution_log({
        "run_id": run_id,
        "profile": profile_name,
        "trigger_executed": trigger_name,
        "has_error": has_error,
        "cancelled": cancelled,
        "duration_ms": duration_ms,
        "steps": steps,
    })

    final_payload = {
        "success": True,
        "run_id": run_id,
        "profile": profile_name,
        "trigger_executed": trigger_name,
        "has_error": has_error,
        "cancelled": cancelled,
        "duration_ms": duration_ms,
        "time": log_record["time"],
        "steps": steps,
        "images": summary['images'],
        "images_meta": summary['images_meta'],
    }
    runtime.event_bus.publish("flow_executed", {
        "run_id": run_id,
        "profile": profile_name,
        "trigger_executed": trigger_name,
        "has_error": has_error,
        "cancelled": cancelled,
        "duration_ms": duration_ms,
        "time": log_record["time"],
        "steps": steps,
    })
    yield "run_done", final_payload


@bp.route('/api/execute_trigger/<profile_name>/<trigger_name>', methods=['POST', 'GET'])
def execute_trigger(profile_name, trigger_name):
    profile_data, _ = load_profile_data(profile_name)
    if profile_data is None:
        return error_response('PROFILE_NOT_FOUND', f"profile not found: {profile_name}", 404)

    nodes = extract_flow_nodes(profile_data)
    entry_id = next(
        (
            nid for nid, n in nodes.items()
            if n.get('name') == 'Trigger'
            and n.get('data', {}).get('trigger_name', 'trigger1') == trigger_name
        ),
        None,
    )
    if entry_id is None:
        return error_response('TRIGGER_NOT_FOUND', f"trigger not found: {trigger_name}", 404)

    thumb_width = request.args.get('thumb', default=480, type=int)
    stream_mode = request.args.get('stream') in ('1', 'true', 'yes')
    run_id = (request.args.get('run_id') or uuid.uuid4().hex[:12]).strip()
    cameras_cfg = profile_data.get('cameras', {})

    cancel_event = threading.Event()
    with runtime.active_runs_lock:
        runtime.active_runs[run_id] = cancel_event

    if stream_mode:
        def generate():
            try:
                for ev_type, payload in _execute_events(
                    profile_name, trigger_name, nodes, entry_id, cameras_cfg, thumb_width, run_id, cancel_event
                ):
                    yield json.dumps({"event": ev_type, **payload}, ensure_ascii=False) + "\n"
            finally:
                with runtime.active_runs_lock:
                    runtime.active_runs.pop(run_id, None)

        return Response(
            stream_with_context(generate()),
            mimetype='application/x-ndjson',
            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
        )

    final_payload = None
    try:
        for ev_type, payload in _execute_events(
            profile_name, trigger_name, nodes, entry_id, cameras_cfg, thumb_width, run_id, cancel_event
        ):
            if ev_type == 'run_done':
                final_payload = payload
    finally:
        with runtime.active_runs_lock:
            runtime.active_runs.pop(run_id, None)

    return jsonify(final_payload)


@bp.route('/api/stop_trigger', methods=['POST'])
@bp.route('/api/stop_trigger/<run_id>', methods=['POST'])
def stop_trigger(run_id=None):
    stopped = []
    with runtime.active_runs_lock:
        if run_id:
            ev = runtime.active_runs.get(run_id)
            if ev is not None:
                ev.set()
                stopped.append(run_id)
        else:
            for rid, ev in runtime.active_runs.items():
                ev.set()
                stopped.append(rid)
    return jsonify({"success": True, "stopped": stopped})


@bp.route('/api/execute_startup/<profile_name>', methods=['POST'])
def run_startup_now(profile_name):
    profile_data, _ = load_profile_data(profile_name)
    if profile_data is None:
        return error_response('PROFILE_NOT_FOUND', f"profile not found: {profile_name}", 404)
    results = execute_startup(
        profile_name,
        runtime.cam_manager,
        runtime.outputs,
        runtime.run_lock,
        event_bus=runtime.event_bus,
    )
    return jsonify({"success": True, "runs": results})


@bp.route('/api/outputs', methods=['GET'])
def list_outputs():
    with runtime.outputs_lock:
        items = {
            name: {
                "width": item.get("width"),
                "height": item.get("height"),
                "time": item.get("time"),
            }
            for name, item in runtime.outputs.items()
            if item.get("type") == "img"
        }
    return jsonify({"success": True, "outputs": items})


@bp.route('/api/outputs', methods=['DELETE'])
def clear_outputs():
    with runtime.outputs_lock:
        runtime.outputs.clear()
    runtime.event_bus.publish("outputs_cleared", {})
    return jsonify({"success": True})


@bp.route('/api/output/<output_name>', methods=['GET'])
def get_output_image(output_name):
    item = runtime.outputs.get(output_name)
    if not item or item.get('type') != 'img' or item.get('value') is None:
        return error_response('OUTPUT_NOT_FOUND', f"output not found: {output_name}", 404)

    frame = item['value']
    max_width = request.args.get('w', type=int)
    if max_width and max_width > 0 and frame.shape[1] > max_width:
        h, w = frame.shape[:2]
        frame = cv2.resize(
            frame,
            (int(max_width), max(1, int(h * max_width / w))),
            interpolation=cv2.INTER_AREA,
        )

    quality = max(1, min(100, request.args.get('quality', default=95, type=int)))
    ok, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        return error_response('ENCODE_FAILED', "image encoding failed", 500)
    return Response(buffer.tobytes(), mimetype='image/jpeg')


@bp.route('/api/output/<output_name>', methods=['DELETE'])
def delete_output_image(output_name):
    with runtime.outputs_lock:
        existed = runtime.outputs.pop(output_name, None) is not None
    if not existed:
        return error_response('OUTPUT_NOT_FOUND', f"output not found: {output_name}", 404)
    runtime.event_bus.publish("output_deleted", {"name": output_name})
    return jsonify({"success": True})


@bp.route('/api/logs', methods=['GET'])
def list_logs():
    return jsonify({"success": True, "logs": runtime.get_execution_logs()})


@bp.route('/api/logs', methods=['DELETE'])
def clear_logs():
    runtime.clear_execution_logs()
    runtime.event_bus.publish("logs_cleared", {})
    return jsonify({"success": True})
