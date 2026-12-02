import base64
import json
import math
import re
import time

import cv2
import numpy as np

from . import runtime
from .profiles import load_profile_data

CROP_FORMATS = ('xyxy', 'xywh', 'x1y1wh', 'xyxyn', 'xywhn', 'x1y1whn')


def parse_crop_box(raw_box) -> tuple[float, float, float, float]:
    """Parse 4 crop values from a list/tuple or string like '[0.4, 0.6, 0.25, 0.25]'."""
    vals = None
    if isinstance(raw_box, (list, tuple)):
        vals = list(raw_box)
    elif isinstance(raw_box, str):
        text = raw_box.strip()
        if text.startswith('[') and text.endswith(']'):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    vals = parsed
            except Exception:
                pass
        if vals is None:
            cleaned = text.strip('[]() ')
            parts = [p for p in re.split(r'[\s,;]+', cleaned) if p]
            vals = parts
    else:
        raise ValueError(f'invalid crop box: {raw_box!r}')

    if len(vals) != 4:
        raise ValueError(f'crop box must have 4 numbers, got {len(vals)}')
    nums = []
    for v in vals:
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            raise ValueError(f'invalid crop number: {v!r}')
        nums.append(f)
    return nums[0], nums[1], nums[2], nums[3]


def compute_crop_rect(fmt: str, raw_box, img_w: int, img_h: int) -> tuple[int, int, int, int]:
    """Convert xyxy/xywh/x1y1wh (pixel or normalized) into clamped integer (x1, y1, x2, y2)."""
    fmt = (fmt or 'xywhn').strip().lower()
    if fmt not in CROP_FORMATS:
        raise ValueError(f'unsupported crop format {fmt!r}; expected one of {CROP_FORMATS}')
    a, b, c, d = parse_crop_box(raw_box)

    if fmt == 'xyxy':
        x1, y1, x2, y2 = a, b, c, d
    elif fmt == 'xywh':
        x1, y1, x2, y2 = a - c / 2.0, b - d / 2.0, a + c / 2.0, b + d / 2.0
    elif fmt == 'x1y1wh':
        x1, y1, x2, y2 = a, b, a + c, b + d
    elif fmt == 'xyxyn':
        x1, y1, x2, y2 = a * img_w, b * img_h, c * img_w, d * img_h
    elif fmt == 'xywhn':
        x1 = (a - c / 2.0) * img_w
        y1 = (b - d / 2.0) * img_h
        x2 = (a + c / 2.0) * img_w
        y2 = (b + d / 2.0) * img_h
    else:  # x1y1whn
        x1, y1, x2, y2 = a * img_w, b * img_h, (a + c) * img_w, (b + d) * img_h

    ix1 = max(0, min(img_w, int(round(x1))))
    iy1 = max(0, min(img_h, int(round(y1))))
    ix2 = max(0, min(img_w, int(round(x2))))
    iy2 = max(0, min(img_h, int(round(y2))))
    if ix2 <= ix1 or iy2 <= iy1:
        raise ValueError(f'empty crop region ({ix1}, {iy1}, {ix2}, {iy2}) for {img_w}x{img_h}')
    return ix1, iy1, ix2, iy2


def encode_thumbnail(frame, max_width: int = 480, quality: int = 80) -> str | None:
    """Resize preserving aspect ratio and encode as JPEG data URL."""
    h, w = frame.shape[:2]
    if max_width and w > max_width:
        frame = cv2.resize(
            frame,
            (int(max_width), max(1, int(h * max_width / w))),
            interpolation=cv2.INTER_AREA,
        )
    ok, buf = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        return None
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.tobytes()).decode('ascii')


def get_execution_path(nodes: dict, start_node_id) -> list[str]:
    """DFS walk along trigger_out (or legacy trigger) connections while guarding against cycles."""
    path: list[str] = []
    visited: set[str] = {str(start_node_id)}

    def walk(node_id):
        current = nodes.get(str(node_id))
        if not current:
            return
        node_outputs = current.get('outputs', {})
        connections = []
        if 'trigger_out' in node_outputs:
            connections = node_outputs['trigger_out'].get('connections', [])
        elif 'trigger' in node_outputs:
            connections = node_outputs['trigger'].get('connections', [])
        elif current.get('name') == 'Reroute' and 'out' in node_outputs:
            connections = node_outputs['out'].get('connections', [])

        for conn in connections:
            next_id = str(conn['node'])
            if next_id in visited or next_id not in nodes:
                continue
            visited.add(next_id)
            path.append(next_id)
            walk(next_id)

    walk(start_node_id)
    return path


def _trace_camera_node(nodes: dict, start_id: str) -> dict | None:
    """Follow upstream connections through any Reroute nodes to find the source Camera node."""
    visited: set[str] = set()
    curr_id = str(start_id)
    while curr_id and curr_id not in visited:
        visited.add(curr_id)
        curr = nodes.get(curr_id)
        if not curr:
            return None
        if curr.get('name') != 'Reroute':
            return curr
        in_conns = curr.get('inputs', {}).get('in', {}).get('connections', [])
        if not in_conns:
            return None
        curr_id = str(in_conns[0].get('node'))
    return None


def resolve_camera(nodes: dict, node: dict, cam_manager=None, cameras_cfg: dict | None = None) -> tuple[int, dict | None]:
    """Resolve camera ID from legacy 'cam' wire first (including via Reroute), otherwise node's cam_id."""
    conns = node.get('inputs', {}).get('cam', {}).get('connections', [])
    if conns:
        cam_node = _trace_camera_node(nodes, str(conns[0]['node']))
        if cam_node:
            cid = int(cam_node.get('data', {}).get('cam_id', 0))
            cam_cfg = (cameras_cfg or {}).get(str(cid))
            if cam_manager is not None and cam_cfg:
                cid = cam_manager.resolve_device_id(cid, cam_cfg.get('device'))
            return cid, cam_cfg

    cam_id = node.get('data', {}).get('cam_id')
    if cam_id not in (None, ''):
        cid = int(cam_id)
        cam_cfg = (cameras_cfg or {}).get(str(cid))
        if cam_manager is not None and cam_cfg:
            cid = cam_manager.resolve_device_id(cid, cam_cfg.get('device'))
        return cid, cam_cfg
    raise RuntimeError('node has no camera')


def _sleep_interruptible(seconds: float, cancel_event=None) -> bool:
    """Sleep in short slices; return False if cancelled before completion."""
    if seconds <= 0:
        return not (cancel_event and cancel_event.is_set())
    deadline = time.monotonic() + seconds
    while True:
        if cancel_event and cancel_event.is_set():
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(0.05, remaining))


def _resolve_merge_image_names(nodes: dict, node: dict) -> list[str]:
    """Collect ordered unique output names from wired 'images' connections (tracing Reroutes) and 'input_names'."""
    names: list[str] = []
    seen: set[str] = set()
    visited_reroutes: set[str] = set()

    def add_name(val: str):
        n = (val or '').strip()
        if n and n not in seen:
            seen.add(n)
            names.append(n)

    def walk_source(src_id: str):
        src = nodes.get(str(src_id))
        if not src:
            return
        if src.get('name') == 'Reroute':
            sid = str(src_id)
            if sid in visited_reroutes:
                return
            visited_reroutes.add(sid)
            for c in src.get('inputs', {}).get('in', {}).get('connections', []):
                walk_source(str(c.get('node')))
            return
        src_data = src.get('data', {})
        default_prefix = 'merged' if src.get('name') == 'Merge Mertens' else 'img'
        add_name(src_data.get('output_name') or f"{default_prefix}_{src.get('id', src_id)}")

    conns = node.get('inputs', {}).get('images', {}).get('connections', [])
    for conn in conns:
        walk_source(str(conn.get('node')))

    raw_list = node.get('data', {}).get('input_names', '')
    if isinstance(raw_list, list):
        for item in raw_list:
            add_name(str(item))
    elif isinstance(raw_list, str):
        for part in raw_list.split(','):
            add_name(part)
    return names


def _resolve_single_image_name(nodes: dict, node: dict) -> str:
    """Resolve input image name from wired 'img_in' (tracing Reroutes) first, else node's input_name."""
    conns = node.get('inputs', {}).get('img_in', {}).get('connections', [])
    if conns:
        src = _trace_camera_node(nodes, str(conns[0].get('node')))
        if src:
            src_data = src.get('data', {})
            prefix = 'merged' if src.get('name') == 'Merge Mertens' else ('crop' if src.get('name') == 'Crop' else 'img')
            return (src_data.get('output_name') or f"{prefix}_{src.get('id', conns[0].get('node'))}").strip()
    name = (node.get('data', {}).get('input_name') or '').strip()
    if not name:
        raise RuntimeError('Crop node has no input image')
    return name


def iter_flow(
    nodes: dict,
    entry_id: str,
    cam_manager,
    outputs: dict,
    cameras_cfg: dict | None = None,
    thumb_width: int = 480,
    cancel_event=None,
):
    """Yield progressive events ('step_start', 'step_done', 'flow_summary') while executing a flow."""
    steps: list[dict] = []
    images: dict[str, str] = {}
    images_meta: dict[str, dict] = {}
    cancelled = False

    for node_id in get_execution_path(nodes, entry_id):
        if cancel_event and cancel_event.is_set():
            cancelled = True
            break

        node = nodes[node_id]
        ntype = node.get('name')
        if ntype not in ('Prop', 'Set Resolution', 'Read', 'Delay', 'Merge Mertens', 'Crop'):
            continue

        yield 'step_start', {
            'node_id': node_id,
            'type': ntype,
            'data': node.get('data', {}),
        }

        step: dict = {'node_id': node_id, 'type': ntype, 'status': 'ok', 'message': ''}
        step_image = None
        step_image_name = None
        step_image_meta = None
        t0 = time.monotonic()
        try:
            if ntype == 'Delay':
                ms = float(node.get('data', {}).get('delay_ms', 100))
                if math.isnan(ms) or ms < 0:
                    raise ValueError(f'invalid delay_ms: {ms}')
                completed = _sleep_interruptible(ms / 1000.0, cancel_event=cancel_event)
                if not completed:
                    cancelled = True
                    step.update(status='warn', message='cancelled')
                else:
                    step['message'] = f'delay {ms:g} ms'

            elif ntype == 'Merge Mertens':
                d = node.get('data', {})
                out_name = (d.get('output_name') or f'merged_{node_id}').strip()
                align_images = bool(d.get('align_images', False))
                in_names = _resolve_merge_image_names(nodes, node)
                if len(in_names) < 2:
                    raise RuntimeError('Merge Mertens requires at least 2 input images')

                src_frames = []
                missing = []
                for in_name in in_names:
                    item = outputs.get(in_name)
                    if not item or item.get('type') != 'img' or item.get('value') is None:
                        missing.append(in_name)
                    else:
                        src_frames.append(item['value'])
                if missing:
                    raise RuntimeError(f"missing input image(s): {', '.join(missing)}")

                shapes = {f.shape[:2] for f in src_frames}
                if len(shapes) > 1:
                    raise RuntimeError(f"input image dimensions do not match: {sorted(shapes)}")

                imgs_to_merge = src_frames
                if align_images:
                    align_mtb = cv2.createAlignMTB()
                    aligned = [img.copy() for img in src_frames]
                    align_mtb.process(src_frames, aligned)
                    imgs_to_merge = aligned

                merge_mertens = cv2.createMergeMertens()
                fusion = merge_mertens.process(imgs_to_merge)
                fusion_u8 = np.clip(fusion * 255.0, 0, 255).astype(np.uint8)

                h, w = fusion_u8.shape[:2]
                ts = time.time()
                outputs[out_name] = {
                    'type': 'img',
                    'value': fusion_u8,
                    'time': ts,
                    'width': w,
                    'height': h,
                }
                thumb = encode_thumbnail(fusion_u8, max_width=thumb_width)
                if thumb:
                    images[out_name] = thumb
                    step_image = thumb
                meta = {'width': w, 'height': h, 'time': ts}
                images_meta[out_name] = meta
                step_image_name = out_name
                step_image_meta = meta
                align_txt = ' + align' if align_images else ''
                step['message'] = f"{out_name}: {w}x{h} ({len(src_frames)} imgs{align_txt})"

            elif ntype == 'Crop':
                d = node.get('data', {})
                in_name = _resolve_single_image_name(nodes, node)
                item = outputs.get(in_name)
                if not item or item.get('type') != 'img' or item.get('value') is None:
                    raise RuntimeError(f'missing input image: {in_name}')

                src_frame = item['value']
                src_h, src_w = src_frame.shape[:2]
                fmt = d.get('crop_format', 'xywhn')
                raw_box = d.get('crop_box', '[0.5, 0.5, 0.5, 0.5]')
                x1, y1, x2, y2 = compute_crop_rect(fmt, raw_box, src_w, src_h)
                cropped = src_frame[y1:y2, x1:x2].copy()

                out_name = (d.get('output_name') or f'crop_{node_id}').strip()
                h, w = cropped.shape[:2]
                ts = time.time()
                outputs[out_name] = {
                    'type': 'img',
                    'value': cropped,
                    'time': ts,
                    'width': w,
                    'height': h,
                }
                thumb = encode_thumbnail(cropped, max_width=thumb_width)
                if thumb:
                    images[out_name] = thumb
                    step_image = thumb
                meta = {'width': w, 'height': h, 'time': ts}
                images_meta[out_name] = meta
                step_image_name = out_name
                step_image_meta = meta
                step['message'] = f"{out_name}: {w}x{h} ({fmt} [{x1},{y1},{x2},{y2}])"

            else:
                cam_id, cam_cfg = resolve_camera(nodes, node, cam_manager=cam_manager, cameras_cfg=cameras_cfg)
                if cam_id not in cam_manager.active_caps:
                    settings = (cam_cfg or {}).get('settings')
                    props = (cam_cfg or {}).get('props')
                    if not cam_manager.connect(cam_id, settings=settings, props=props):
                        raise RuntimeError(f'cannot open camera {cam_id}')

                if ntype == 'Prop':
                    prop_name = node.get('data', {}).get('prop_name', '')
                    prop_val = node.get('data', {}).get('prop_val', 0)
                    r = cam_manager.set_prop(cam_id, prop_name, prop_val)
                    step.update(
                        requested=r.get('requested'),
                        actual=r.get('actual'),
                        skipped=r.get('skipped', False),
                        message=f"{prop_name}: {r['message']}",
                    )
                    if r['ok']:
                        step['status'] = 'ok'
                    elif 'actual' in r:
                        step['status'] = 'warn'
                    else:
                        step['status'] = 'error'

                elif ntype == 'Set Resolution':
                    d = node.get('data', {})
                    r = cam_manager.apply_settings(
                        cam_id,
                        fourcc=d.get('fourcc'),
                        width=d.get('width'),
                        height=d.get('height'),
                        fps=d.get('fps'),
                    )
                    step.update(
                        requested=r.get('requested'),
                        actual=r.get('actual'),
                        message=r.get('message', ''),
                    )
                    if r.get('ok'):
                        step['status'] = 'ok'
                    elif 'actual' in r:
                        step['status'] = 'warn'
                    else:
                        step['status'] = 'error'

                elif ntype == 'Read':
                    d = node.get('data', {})
                    name = (d.get('output_name') or f'img_{node_id}').strip()
                    fresh = bool(d.get('fresh', True))
                    timeout_s = max(0.1, float(d.get('timeout_ms', 2000)) / 1000.0)
                    frame = cam_manager.read(cam_id, fresh=fresh, timeout=timeout_s)
                    if frame is None:
                        raise RuntimeError('no frame received')
                    h, w = frame.shape[:2]
                    ts = time.time()
                    outputs[name] = {
                        'type': 'img',
                        'value': frame,
                        'time': ts,
                        'width': w,
                        'height': h,
                    }
                    thumb = encode_thumbnail(frame, max_width=thumb_width)
                    if thumb:
                        images[name] = thumb
                        step_image = thumb
                    meta = {'width': w, 'height': h, 'time': ts}
                    images_meta[name] = meta
                    step_image_name = name
                    step_image_meta = meta
                    step['message'] = f'{name}: {w}x{h}'

        except Exception as e:
            step.update(status='error', message=str(e))

        step['ms'] = int((time.monotonic() - t0) * 1000)
        steps.append(step)

        done_payload = {'step': step}
        if step_image_name:
            done_payload['output_name'] = step_image_name
            done_payload['image'] = step_image
            done_payload['image_meta'] = step_image_meta
        yield 'step_done', done_payload

        if cancelled or step['status'] == 'error':
            break

    yield 'flow_summary', {
        'steps': steps,
        'images': images,
        'images_meta': images_meta,
        'cancelled': cancelled,
    }


def run_flow(
    nodes: dict,
    entry_id: str,
    cam_manager,
    outputs: dict,
    cameras_cfg: dict | None = None,
    thumb_width: int = 480,
    cancel_event=None,
) -> tuple[list[dict], dict, dict]:
    """Execute a flow starting at entry_id and return (steps, images, images_meta)."""
    summary = {'steps': [], 'images': {}, 'images_meta': {}}
    for ev_type, payload in iter_flow(
        nodes,
        entry_id,
        cam_manager,
        outputs,
        cameras_cfg=cameras_cfg,
        thumb_width=thumb_width,
        cancel_event=cancel_event,
    ):
        if ev_type == 'flow_summary':
            summary = payload
    return summary['steps'], summary['images'], summary['images_meta']


def execute_startup(profile_name: str, cam_manager, outputs: dict, run_lock, event_bus=None) -> list[dict]:
    """Connect auto_connect cameras with saved settings and run Start / run_on_startup Trigger flows."""
    profile_data, _ = load_profile_data(profile_name)
    if not profile_data:
        return []

    results = []
    cameras_cfg = profile_data.get('cameras', {})
    for key, cam_cfg in cameras_cfg.items():
        if cam_cfg.get('auto_connect'):
            try:
                cid = cam_manager.resolve_device_id(key, cam_cfg.get('device'))
                ok = cam_manager.connect(
                    cid,
                    settings=cam_cfg.get('settings'),
                    props=cam_cfg.get('props'),
                )
                print(f"[*] Startup auto-connect camera {cid}: {'ok' if ok else 'failed'}")
            except Exception as e:
                print(f"[!] Startup auto-connect error for camera {key}: {e}")

    nodes = profile_data.get('flow', {}).get('nodes', {})
    entry_ids = [
        nid for nid, n in nodes.items()
        if n.get('name') == 'Start'
        or (n.get('name') == 'Trigger' and n.get('data', {}).get('run_on_startup'))
    ]
    if not entry_ids:
        return results

    print(f"[*] Found {len(entry_ids)} startup flow(s) in '{profile_name}' profile. Executing...")
    with run_lock:
        for eid in entry_ids:
            t0 = time.monotonic()
            steps, images, images_meta = run_flow(
                nodes, eid, cam_manager, outputs, cameras_cfg=cameras_cfg
            )
            dur = int((time.monotonic() - t0) * 1000)
            trigger_label = nodes[eid].get('data', {}).get('trigger_name') or nodes[eid].get('name', 'Start')
            summary = {
                'profile': profile_name,
                'trigger_executed': f'{trigger_label} (startup)',
                'has_error': any(s['status'] == 'error' for s in steps),
                'cancelled': False,
                'duration_ms': dur,
                'steps': steps,
                'images': images,
                'images_meta': images_meta,
            }
            results.append(summary)
            runtime.append_execution_log({
                'profile': profile_name,
                'trigger_executed': summary['trigger_executed'],
                'has_error': summary['has_error'],
                'cancelled': False,
                'duration_ms': dur,
                'steps': steps,
            })
            for s in steps:
                print(f"[*] Startup node {s['node_id']} ({s['type']}): [{s['status']}] {s['message']}")
            if event_bus is not None:
                event_bus.publish('flow_executed', summary)
    return results
