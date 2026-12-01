import json
import os
import shutil

from flask import Blueprint, Response, jsonify, request

from .. import runtime
from ..profiles import (
    get_profile_path,
    list_profiles,
    load_profile_data,
    load_server_state,
    sanitize_profile_name,
    save_profile_file,
    save_server_state,
    validate_profile_payload,
)
from .common import error_response

bp = Blueprint('profiles', __name__)


@bp.route('/api/system_info', methods=['GET'])
def system_info():
    state = load_server_state()
    return jsonify({
        "os": runtime.cam_manager.os_name,
        "cameras": runtime.cam_manager.get_list(),
        "profiles": list_profiles(),
        "last_profile": state.get('last_profile', 'default'),
        "startup_profile": state.get('startup_profile', 'default'),
    })


@bp.route('/api/profile/<profile_name>', methods=['GET'])
def load_profile(profile_name):
    data, was_v1 = load_profile_data(profile_name)
    if data is None:
        return jsonify({})
    save_server_state({'last_profile': sanitize_profile_name(profile_name)})
    resp = jsonify(data)
    if was_v1:
        resp.headers['X-Migrated-From-V1'] = '1'
    return resp


@bp.route('/api/profile/<profile_name>', methods=['POST'])
def save_profile(profile_name):
    safe_name = sanitize_profile_name(profile_name)
    payload = request.get_json(silent=True)
    ok, err, normalized = validate_profile_payload(payload)
    if not ok:
        return error_response('INVALID_PROFILE', err, 400)
    path = get_profile_path(safe_name)
    save_profile_file(path, normalized)
    save_server_state({'last_profile': safe_name})
    return jsonify({"success": True, "profile": safe_name})


@bp.route('/api/profile/<profile_name>/rename', methods=['POST'])
def rename_profile(profile_name):
    body = request.get_json(silent=True) or {}
    new_name = sanitize_profile_name(body.get('to', ''))
    src = get_profile_path(profile_name)
    dst = get_profile_path(new_name)
    if not os.path.exists(src):
        return error_response('PROFILE_NOT_FOUND', "profile not found", 404)
    if os.path.exists(dst) and os.path.abspath(src) != os.path.abspath(dst):
        return error_response('PROFILE_EXISTS', f"profile '{new_name}' already exists", 409)
    os.replace(src, dst)
    state = load_server_state()
    old_safe = sanitize_profile_name(profile_name)
    updates = {'last_profile': new_name}
    if state.get('startup_profile') == old_safe:
        updates['startup_profile'] = new_name
    save_server_state(updates)
    return jsonify({"success": True, "profile": new_name})


@bp.route('/api/profile/<profile_name>/duplicate', methods=['POST'])
def duplicate_profile(profile_name):
    body = request.get_json(silent=True) or {}
    new_name = sanitize_profile_name(body.get('to', f'{profile_name}_copy'))
    src = get_profile_path(profile_name)
    dst = get_profile_path(new_name)
    if not os.path.exists(src):
        return error_response('PROFILE_NOT_FOUND', "profile not found", 404)
    if os.path.exists(dst):
        return error_response('PROFILE_EXISTS', f"profile '{new_name}' already exists", 409)
    shutil.copy2(src, dst)
    return jsonify({"success": True, "profile": new_name})


@bp.route('/api/profile/<profile_name>', methods=['DELETE'])
def delete_profile(profile_name):
    path = get_profile_path(profile_name)
    if not os.path.exists(path):
        return error_response('PROFILE_NOT_FOUND', "profile not found", 404)
    os.replace(path, f"{path}.bak")
    return jsonify({"success": True})


@bp.route('/api/profile/<profile_name>/export', methods=['GET'])
def export_profile(profile_name):
    data, _ = load_profile_data(profile_name)
    if data is None:
        return error_response('PROFILE_NOT_FOUND', "profile not found", 404)
    safe_name = sanitize_profile_name(profile_name)
    body = json.dumps(data, ensure_ascii=False, indent=4)
    return Response(
        body,
        mimetype='application/json',
        headers={'Content-Disposition': f'attachment; filename="{safe_name}.json"'},
    )


@bp.route('/api/profile/import', methods=['POST'])
def import_profile():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return error_response('INVALID_JSON', 'request body must be valid JSON', 400)

    if 'profile' in body and isinstance(body['profile'], dict):
        raw_name = body.get('name') or request.args.get('name') or 'imported'
        payload = body['profile']
    else:
        raw_name = request.args.get('name') or body.get('name') or 'imported'
        payload = body

    ok, err, normalized = validate_profile_payload(payload)
    if not ok:
        return error_response('INVALID_PROFILE', err, 400)

    safe_name = sanitize_profile_name(raw_name)
    path = get_profile_path(safe_name)
    save_profile_file(path, normalized)
    save_server_state({'last_profile': safe_name})
    return jsonify({"success": True, "profile": safe_name, "data": normalized})


@bp.route('/api/config/startup', methods=['POST'])
def set_startup_config():
    body = request.get_json(silent=True) or {}
    updates = {}
    if 'startup_profile' in body:
        updates['startup_profile'] = sanitize_profile_name(body['startup_profile'])
    if 'last_profile' in body:
        updates['last_profile'] = sanitize_profile_name(body['last_profile'])
    state = save_server_state(updates)
    return jsonify({"success": True, **state})
