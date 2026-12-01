import copy
import json
import os
import shutil
import unicodedata
from pathlib import Path

from . import runtime

FLOW_ID = 'demo@0.1.0'

SOCKET_RENAMES = {
    ('Start', 'outputs', 'trigger'): 'trigger_out',
    ('Read', 'inputs', 'trigger'): 'trigger_in',
}

SETTINGS_PROP_MAP = {
    'CAP_PROP_FRAME_WIDTH': 'width',
    'CAP_PROP_FRAME_HEIGHT': 'height',
    'CAP_PROP_FOURCC': 'fourcc',
    'CAP_PROP_FPS': 'fps',
}


def sanitize_profile_name(profile_name: str | None) -> str:
    """Keep Unicode letters/marks/numbers plus '_', '-', and internal spaces; prevent traversal."""
    raw = (profile_name or '').strip()
    filtered = ''.join(
        c for c in raw
        if unicodedata.category(c)[0] in ('L', 'M', 'N') or c in ('_', '-', ' ')
    )
    cleaned = ' '.join(filtered.split())
    return cleaned or 'default'


def get_profile_path(profile_name: str | None, profile_dir: Path | str | None = None) -> str:
    base_dir = os.path.abspath(str(profile_dir if profile_dir is not None else runtime.PROFILE_DIR))
    safe_name = sanitize_profile_name(profile_name)
    candidate = os.path.abspath(os.path.join(base_dir, f"{safe_name}.json"))
    if not candidate.startswith(base_dir + os.sep):
        return os.path.join(base_dir, "default.json")
    return candidate


def list_profiles(profile_dir: Path | str | None = None) -> list[str]:
    target = profile_dir if profile_dir is not None else runtime.PROFILE_DIR
    if not os.path.exists(target):
        return ['default']
    profiles = sorted(f[:-5] for f in os.listdir(target) if f.endswith('.json'))
    return profiles or ['default']


def save_profile_file(path: str, data: dict) -> None:
    """Write atomically via temp file + fsync + replace, backing up previous version to .bak."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=4)
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(path):
        shutil.copy2(path, f"{path}.bak")
    os.replace(tmp, path)


def _rename_sockets(flow: dict) -> None:
    nodes = flow.get('nodes', {})
    for nid, node in nodes.items():
        for (ntype, side, old), new in SOCKET_RENAMES.items():
            if node.get('name') != ntype or old not in node.get(side, {}):
                continue
            node[side][new] = node[side].pop(old)
            for conn in node[side][new].get('connections', []):
                other = nodes.get(str(conn['node']))
                if not other:
                    continue
                if side == 'outputs':
                    other_port = other.get('inputs', {}).get(conn['input'])
                    back_field = 'output'
                else:
                    other_port = other.get('outputs', {}).get(conn['output'])
                    back_field = 'input'
                if not other_port:
                    continue
                for back in other_port.get('connections', []):
                    if str(back['node']) == str(nid) and back.get(back_field) == old:
                        back[back_field] = new


def migrate_profile(data: dict | None) -> dict:
    """Convert v1 Rete graph or partial payload into schema v2 without mutating input."""
    if not data:
        return {
            'version': 2,
            'cameras': {},
            'flow': {'id': FLOW_ID, 'nodes': {}},
        }

    if data.get('version') == 2:
        out = copy.deepcopy(data)
        out.setdefault('cameras', {})
        flow = out.setdefault('flow', {'id': FLOW_ID, 'nodes': {}})
        flow.setdefault('id', FLOW_ID)
        flow.setdefault('nodes', {})
        return out

    flow = copy.deepcopy(data)
    flow.setdefault('id', FLOW_ID)
    flow.setdefault('nodes', {})
    _rename_sockets(flow)

    cameras: dict[str, dict] = {}
    for node in flow.get('nodes', {}).values():
        ntype = node.get('name')
        ndata = node.setdefault('data', {})
        if ntype == 'Camera':
            idx = int(ndata.get('cam_id', 0))
            cameras.setdefault(str(idx), {
                'device': {
                    'index': idx,
                    'name': ndata.get('cam_name', f'Camera {idx}'),
                    'path': '',
                },
                'auto_connect': False,
                'settings': {},
                'props': {},
            })
        elif ntype == 'Trigger':
            # Convert legacy self-loop wire into repeat flag.
            loop_conns = node.get('inputs', {}).get('trigger_in', {}).get('connections', [])
            if loop_conns and not ndata.get('repeat'):
                ndata['repeat'] = True

    return {
        'version': 2,
        'cameras': cameras,
        'flow': flow,
    }


def extract_flow_nodes(profile_data: dict | None) -> dict:
    if not profile_data:
        return {}
    if profile_data.get('version') == 2 or 'flow' in profile_data:
        return profile_data.get('flow', {}).get('nodes', {})
    return profile_data.get('nodes', {})


def load_profile_data(profile_name: str, profile_dir: Path | str | None = None) -> tuple[dict, bool] | tuple[None, bool]:
    """Load profile from disk and return (migrated_v2_data, was_v1). Returns (None, False) if missing."""
    path = get_profile_path(profile_name, profile_dir)
    if not os.path.exists(path):
        return None, False
    with open(path, 'r', encoding='utf-8') as f:
        raw = json.load(f)
    was_v1 = raw.get('version') != 2 and 'nodes' in raw
    return migrate_profile(raw), was_v1


def validate_profile_payload(payload: dict) -> tuple[bool, str, dict | None]:
    """Validate and normalize an incoming v1 or v2 profile payload."""
    if not isinstance(payload, dict):
        return False, 'profile payload must be a JSON object', None
    if payload.get('version') == 2 or 'flow' in payload:
        flow = payload.get('flow')
        if not isinstance(flow, dict) or not isinstance(flow.get('nodes', {}), dict):
            return False, 'v2 profile must contain flow.nodes object', None
        flow_id = flow.get('id', FLOW_ID)
        if flow_id != FLOW_ID:
            return False, f'unsupported flow id: {flow_id!r}', None
        return True, '', migrate_profile(payload)
    if 'nodes' in payload:
        if not isinstance(payload.get('nodes'), dict):
            return False, 'v1 profile nodes must be an object', None
        flow_id = payload.get('id', FLOW_ID)
        if flow_id != FLOW_ID:
            return False, f'unsupported flow id: {flow_id!r}', None
        return True, '', migrate_profile(payload)
    return False, 'missing flow or nodes in profile payload', None


def _state_file(config_dir: Path | str | None = None) -> Path:
    return Path(config_dir if config_dir is not None else runtime.CONFIG_DIR) / 'server_state.json'


def load_server_state(config_dir: Path | str | None = None) -> dict:
    sf = _state_file(config_dir)
    if sf.exists():
        try:
            return json.loads(sf.read_text(encoding='utf-8'))
        except Exception:
            pass
    return {'last_profile': 'default', 'startup_profile': 'default'}


def save_server_state(updates: dict, config_dir: Path | str | None = None) -> dict:
    state = load_server_state(config_dir)
    state.update({k: v for k, v in updates.items() if v is not None})
    sf = _state_file(config_dir)
    os.makedirs(sf.parent, exist_ok=True)
    tmp = f"{sf}.tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, sf)
    return state
