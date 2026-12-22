import base64
import contextlib
import functools
import hmac
import ipaddress
import json
import logging
import math
import os
import platform
import re
import shutil
import sqlite3
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

import hexss
from hexss.pyconfig import Config
from hexss.constants import *
from hexss.network import get_local_ipv4_hosts, kill_process_on_port
from hexss.path import iterdir, list_drives, last_component, get_hexss_dir

hexss.check_packages('Flask', auto_install=True, venv_only=False)
sys.stdout.reconfigure(encoding='utf-8')

from flask import Flask, request, send_file, redirect, url_for, jsonify, abort, Response

app = Flask(__name__)

PAGE = Path(app.root_path) / 'templates' / 'file_manager.html'
MAX_EDIT_BYTES = 20 * 1024 * 1024

ACTIVE_MIMETYPES = {
    'text/html', 'application/xhtml+xml', 'image/svg+xml', 'text/xml', 'application/xml',
}

ALLOWED_NETS = []
PASSWORD = ''                 # ว่าง = ไม่ใช้รหัสผ่าน (ตั้งจาก config: password)
DELETE_MODE = 'trash'         # 'trash' = ส่งเข้าถังขยะ (กู้คืนได้) | 'permanent' = ลบถาวร
TRASH_KEEP_DAYS = 30          # เก็บของในถังขยะของโปรแกรมกี่วัน (<=0 = ไม่ลบอัตโนมัติ)
TRASH_DIRNAME = '.hexss_trash'
AUDIT_DIR = None              # None = ใช้ get_hexss_dir(); log อยู่ที่ <dir>/logs/file_manager_audit.log
MAX_DOWNLOAD_ITEMS = 500
DB_PAGE_MAX = 500             # แถวต่อหน้าสูงสุดของตารางในตัวดูฐานข้อมูล
DB_CELL_MAX = 2000            # ข้อความในเซลล์ยาวเกินนี้จะถูกตัด (ส่งความยาวจริงไปให้แสดง)
DB_QUERY_ROWS = 1000          # SQL console คืนผลสูงสุดกี่แถว
DB_QUERY_TIMEOUT = 8.0        # วินาที: คำสั่งใน SQL console ที่ช้ากว่านี้จะถูกตัด
DB_ROWS_TIMEOUT = 10.0
DB_COUNT_TIMEOUT = 3.0        # นับจำนวนแถวไม่ทันในเวลานี้ = ไม่รู้จำนวนรวม (ตารางใหญ่มาก)
AUTH_MAX_FAILS, AUTH_WINDOW = 5, 60   # ใส่รหัสผิดเกินกี่ครั้งใน 60 วินาที -> ล็อก IP นั้นชั่วคราว


def to_abs(p) -> str:
    """
    แปลง path ที่ client ส่งมา (เช่น 'C:/Users/x', 'D:', '//it/share', '/home/x')
    ให้เป็น absolute path ที่ใช้งานได้จริง
    ถ้า path ว่างหรือไม่ใช่ absolute จะ raise ValueError (-> 400) ไม่ปล่อยให้ตกไปเป็น cwd
    """
    p = (p or '').strip().replace('\\', '/')
    if not p:
        raise ValueError('path is required')
    if re.fullmatch(r'[A-Za-z]:', p):  # "D:" -> "D:/"
        p += '/'
    p = os.path.normpath(p)
    if not (os.path.isabs(p) or p.startswith(('\\\\', '//'))):
        raise ValueError('absolute path required')
    return p


def safe_join(base: str, rel: str) -> str:
    """ต่อ rel เข้ากับ base และกันไม่ให้หลุดออกนอก base (../, D:/x, absolute path)"""
    full = os.path.normpath(os.path.join(base, rel.replace('\\', '/').lstrip('/')))
    b = os.path.normcase(os.path.normpath(base))
    try:
        inside = os.path.commonpath([os.path.normcase(full), b]) == b
    except ValueError:
        inside = False
    if not inside:
        raise ValueError(f'invalid path: {rel}')
    return full


def is_root(p: str) -> bool:
    """True ถ้าเป็น root ของไดร์ฟ / UNC share / '/'"""
    return os.path.splitdrive(p)[1].strip('\\/') == ''


def error(msg, code=400, **extra):
    return jsonify(success=False, error=msg, **extra), code


def err_summary(errors, limit=3):
    """สรุป errors [{'path','error'}] เป็นข้อความสั้น ๆ (path แบบ Windows/POSIX ก็ได้)"""
    return '; '.join(
        '{}: {}'.format(re.split(r'[\\/]', e['path'].rstrip('/\\'))[-1], e['error']) for e in errors[:limit]
    )


# ---------------------------------------------------------------- audit log
_audit_logger = None


def _get_audit_logger():
    global _audit_logger
    if _audit_logger is None:
        lg = logging.getLogger('file_manager_audit')
        lg.setLevel(logging.INFO)
        lg.propagate = False
        try:
            log_dir = Path(AUDIT_DIR or get_hexss_dir()) / 'logs'
            log_dir.mkdir(parents=True, exist_ok=True)
            h = RotatingFileHandler(log_dir / 'file_manager_audit.log', maxBytes=5 * 1024 * 1024,
                                    backupCount=5, encoding='utf-8')
            h.setFormatter(logging.Formatter('%(asctime)s | %(message)s'))
            lg.addHandler(h)
        except Exception:
            lg.addHandler(logging.NullHandler())
        _audit_logger = lg
    return _audit_logger


def audit(action, **info):
    """บันทึกการแก้ไขข้อมูล: เวลา | IP | user | action | รายละเอียด(JSON) ; ห้ามทำให้ request พัง"""
    try:
        user = request.authorization.username if request.authorization else ''
        _get_audit_logger().info('%s | %s | %s | %s', request.remote_addr, user or '-', action,
                                 json.dumps(info, ensure_ascii=False, default=str))
    except Exception:
        pass


# ---------------------------------------------------------------- password (HTTP Basic)
_auth_fails = {}
_auth_lock = threading.Lock()


def check_password():
    """คืน None ถ้าผ่าน ; ไม่ผ่านคืน Response 401/429 (username อะไรก็ได้ ใช้แค่ลง audit log)"""
    ip = request.remote_addr or '?'
    now = time.time()
    with _auth_lock:
        recent = [x for x in _auth_fails.get(ip, []) if now - x < AUTH_WINDOW]
        _auth_fails[ip] = recent
        if len(recent) >= AUTH_MAX_FAILS:
            return Response('Too many failed attempts. Try again later.', 429, {'Retry-After': str(AUTH_WINDOW)})

    auth = request.authorization
    if auth and auth.password is not None and hmac.compare_digest(
            auth.password.encode('utf-8'), PASSWORD.encode('utf-8')):
        with _auth_lock:
            _auth_fails.pop(ip, None)
        return None

    if auth:  # ส่งรหัสมาแต่ผิด (ครั้งแรกที่เบราว์เซอร์ยังไม่ส่งอะไรไม่นับ)
        with _auth_lock:
            _auth_fails.setdefault(ip, []).append(now)
    return Response('Authentication required', 401,
                    {'WWW-Authenticate': 'Basic realm="File Manager", charset="UTF-8"'})


def serve_file(p, **kwargs):
    resp = send_file(p, **kwargs)
    if (resp.mimetype or '') in ACTIVE_MIMETYPES:
        resp.headers['Content-Security-Policy'] = 'sandbox'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


@app.before_request
def guard():
    # 1) จำกัด IP (ถ้าตั้ง allowed_networks)
    if ALLOWED_NETS:
        try:
            ip = ipaddress.ip_address(request.remote_addr)
        except ValueError:
            abort(403)
        if not any(ip in net for net in ALLOWED_NETS):
            return error('Forbidden: your IP is not allowed', 403)

    # 1.5) รหัสผ่าน (ถ้าตั้ง password) ; /api/status เปิดไว้ให้ตัวเช็ก "server รันอยู่ไหม" ใช้ได้
    if PASSWORD and request.path != '/api/status':
        denied = check_password()
        if denied is not None:
            return denied

    # 2) กัน CSRF: เว็บอื่นยิง POST ข้าม origin มาไม่ได้ เพราะตั้ง header นี้ไม่ได้
    #    (jQuery ใส่ให้เองกับ request ที่ยิงมาที่ origin เดียวกัน)
    if request.method == 'POST' and request.headers.get('X-Requested-With') != 'XMLHttpRequest':
        return error('Forbidden: missing X-Requested-With header', 403)


@app.errorhandler(ValueError)
def handle_value_error(e):
    return error(str(e), 400)


@app.route('/')
def root():
    return send_file(PAGE)


@app.route('/file')
def raw_file():
    p = to_abs(request.args.get('p', ''))
    if not os.path.isfile(p):
        abort(404, description="File does not exist")
    return serve_file(p)


@app.route('/path/')
@app.route('/path/<path:subpath>')
def path(subpath=''):
    if subpath == '':
        return redirect(url_for('root'))
    if os.name != 'nt' and not subpath.startswith('/'):
        subpath = '/' + subpath
    current = to_abs(subpath)
    if not os.path.exists(current):
        abort(404, description="Path does not exist")
    if os.path.isfile(current):
        return serve_file(current)
    return redirect(url_for('root', p=Path(current).as_posix()))


# ---------------------------------------------------------------- APIs
@app.route('/api/status', methods=['GET'])
def server_status():
    return jsonify({"success": True, "status": "running", "message": "..."})


@app.route('/api/get_list_dir')
def listdir():
    try:
        path_ = Path(to_abs(request.args.get('path', default='', type=str)))
        result = {'path': str(path_), 'folder': [], 'file': []}
        for name in os.listdir(path_):
            (result['folder'] if (path_ / name).is_dir() else result['file']).append(name)
        return jsonify({'success': True, 'listdir': result})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})


QUICK_ACCESS_NAMES = ('Desktop', 'Documents', 'Downloads', 'Music', 'Pictures', 'Videos')


def _keep_linux_drive(entry: dict) -> bool:
    """กรอง mount ระบบบน Linux ออก เหลือเฉพาะ /, network/removable/CD-DVD และ mount ใต้ /mnt, /media, /run/media"""
    mount = (entry.get('path') or '').replace('\\', '/')
    dtype = entry.get('type') or ''
    if mount == '/' or dtype in ('Network', 'Removable', 'CD/DVD'):
        return True
    return mount.startswith(('/mnt/', '/media/', '/run/media/')) or mount in ('/mnt', '/media')


def _home_sections():
    """คืนข้อมูลหน้า Home แบ่งเป็น Drives และ Quick Access (รองรับทั้ง Windows และ Linux)"""
    drives = []
    try:
        raw_drives = list_drives()
    except OSError:
        raw_drives = []

    for entry in raw_drives:
        if os.name != 'nt' and not _keep_linux_drive(entry):
            continue
        p = Path(entry['path'])
        name = last_component(p) if os.name == 'nt' else entry['path']
        drives.append({
            'path': p.as_posix(),
            'name': name,
            'type': 'dir',
            'drive_type': entry.get('type') or 'Unknown',
            'size': None,
            'mtime': None,
        })

    quick_access = []
    try:
        home = Path.home()
    except Exception:
        home = None
    if home is not None and home.is_dir():
        quick_access.append({
            'path': home.as_posix(),
            'name': 'Home',
            'type': 'dir',
            'size': None,
            'mtime': None,
        })
        for folder_name in QUICK_ACCESS_NAMES:
            target = home / folder_name
            try:
                exists = target.is_dir()
            except OSError:
                exists = False
            if exists:
                quick_access.append({
                    'path': target.as_posix(),
                    'name': folder_name,
                    'type': 'dir',
                    'size': None,
                    'mtime': None,
                })

    sections = []
    if drives:
        sections.append({'id': 'drives', 'title': 'Drives', 'items': drives})
    if quick_access:
        sections.append({'id': 'quick_access', 'title': 'Quick Access', 'items': quick_access})
    return sections


@app.route('/api/iterdir')
def api_path():
    """
    /api/iterdir?p=          # หน้า Home: Drives + Quick Access (ทั้ง Windows และ Linux)
    /api/iterdir?p=/         # Linux root
    /api/iterdir?p=//it      # UNC host root
    /api/iterdir?p=//it/s    # UNC share root
    /api/iterdir?p=C:/       # Local drive
    """
    p = request.args.get('p', default='', type=str).strip()
    response = {'success': True, 'path': p, 'children': []}

    if p == '':
        sections = _home_sections()
        response['home'] = True
        response['sections'] = sections
        response['children'] = [it for sec in sections for it in sec['items']]
        return jsonify(response)

    try:
        children = []
        for child in iterdir(Path(to_abs(p))):
            try:
                st = child.stat()
                is_dir = stat.S_ISDIR(st.st_mode)
                size = None if is_dir else st.st_size
                mtime = st.st_mtime
            except OSError:
                is_dir, size, mtime = True, None, None
            children.append({
                'path': child.as_posix(),
                'name': last_component(child),
                'type': 'dir' if is_dir else 'file',
                'size': size,
                'mtime': mtime,
            })
        response['path'] = p
        response['children'] = children
    except Exception as e:
        response['success'] = False
        response['error'] = str(e)

    return jsonify(response)


@app.route('/create_folder', methods=['POST'])
def create_folder():
    folder_path = to_abs(request.form['path'])
    try:
        os.makedirs(folder_path, exist_ok=True)
        audit('create_folder', path=folder_path)
        return jsonify(success=True)
    except Exception as e:
        return error(str(e), 500)


@app.route('/upload', methods=['POST'])
def upload_file():
    if 'file' not in request.files:
        return error("No files provided")

    files = request.files.getlist('file')
    paths = request.form.getlist('paths')
    base = to_abs(request.form.get('current_path', ''))
    overwrite = request.form.get('overwrite') == '1'

    try:
        targets = []
        for i, file in enumerate(files):
            if file.filename == '':
                continue
            rel_path = paths[i] if i < len(paths) and paths[i] else file.filename
            targets.append((file, safe_join(base, rel_path)))

        exists = [os.path.relpath(t, base).replace('\\', '/') for _, t in targets if os.path.exists(t)]
        if exists and not overwrite:
            return error('Some files already exist', 409, exists=exists[:20], total=len(exists))

        for file, full_path in targets:
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            file.save(full_path)
        audit('upload', dest=base, count=len(targets), overwrite=overwrite)
        return jsonify(success=True)
    except ValueError as e:
        return error(str(e), 400)
    except Exception as e:
        return error(str(e), 500)


def _force_rmtree(path):
    """rmtree ที่ปลด read-only ให้ (Windows ลบไฟล์ read-only ไม่ได้ถ้าไม่ปลด)"""

    def fix(func, p, *_):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=fix)
    else:
        shutil.rmtree(path, onerror=fix)


def delete_permanently(path):
    if os.path.islink(path):
        if os.name == 'nt' and os.path.isdir(path):
            os.rmdir(path)
        else:
            os.unlink(path)
    elif os.path.isdir(path):
        _force_rmtree(path)
    else:
        try:
            os.remove(path)
        except PermissionError:
            os.chmod(path, stat.S_IWRITE)
            os.remove(path)


def trash_dir_for(path: str) -> str:
    """Windows: .hexss_trash ที่ root ของไดร์ฟ/share เดียวกัน (rename ทันที ไม่ต้อง copy) ; อื่น ๆ: ใน hexss dir"""
    if os.name == 'nt':
        anchor = os.path.splitdrive(path)[0]
        return os.path.join(anchor + os.sep, TRASH_DIRNAME)
    return os.path.join(str(get_hexss_dir()), TRASH_DIRNAME)


def in_trash(path: str) -> bool:
    return TRASH_DIRNAME in os.path.normpath(path).split(os.sep)


_purge_checked = {}


def purge_old_trash(tdir: str):
    """ลบของในถังขยะของโปรแกรมที่เก่าเกิน TRASH_KEEP_DAYS (เช็กไม่เกินชั่วโมงละครั้งต่อโฟลเดอร์)"""
    now = time.time()
    if TRASH_KEEP_DAYS <= 0 or now - _purge_checked.get(tdir, 0) < 3600:
        return
    _purge_checked[tdir] = now
    cutoff = now - TRASH_KEEP_DAYS * 86400
    try:
        for name in os.listdir(tdir):
            try:
                ts = time.mktime(time.strptime(name[:15], '%Y%m%d-%H%M%S'))
            except ValueError:
                continue  # ไม่ใช่ชื่อที่เราตั้ง -> ไม่แตะ
            if ts < cutoff:
                try:
                    delete_permanently(os.path.join(tdir, name))
                except OSError:
                    pass
    except OSError:
        pass


def move_to_trash(path: str) -> str:
    """
    ส่งเข้าถังขยะ: ถ้าติดตั้ง send2trash จะเข้า Recycle Bin ของ OS ; ไม่มี/ใช้ไม่ได้ (เช่น network share)
    ก็ย้ายเข้า .hexss_trash (ชื่อ = เวลาที่ลบ_ชื่อเดิม) ถ้าทำไม่ได้ raise OSError
    """
    try:
        from send2trash import send2trash
    except ImportError:
        send2trash = None
    if send2trash is not None:
        try:
            send2trash(path)
            return 'recycle bin'
        except Exception:
            pass

    tdir = trash_dir_for(path)
    os.makedirs(tdir, exist_ok=True)
    purge_old_trash(tdir)
    name = time.strftime('%Y%m%d-%H%M%S') + '_' + os.path.basename(path)
    target, n = os.path.join(tdir, name), 1
    while os.path.lexists(target):
        n += 1
        target = os.path.join(tdir, '{}.{}'.format(name, n))
    os.rename(path, target)  # ต้องอยู่ volume เดียวกัน ไม่งั้น raise -> ให้ผู้ใช้เลือกลบถาวรเอง
    return 'trash'


@app.route('/delete', methods=['POST'])
def delete_item():
    """
    POST /delete   path=<path> (ซ้ำได้หลายตัว), permanent=1 (ข้ามถังขยะ)
    ปกติส่งเข้าถังขยะ ; ถ้าส่งเข้าถังไม่ได้ จะไม่ลบ แต่ใส่ใน needs_permanent ให้ client ถามผู้ใช้ก่อน
    ผลลัพธ์รายรายการ: 200 ผ่านหมด / 207 ผ่านบางส่วน / 409 ต้องยืนยันลบถาวร / 400 ไม่ผ่านเลย
    """
    paths = [p for p in request.form.getlist('path') if p.strip()]
    if not paths:
        return error('path is required')
    mode = 'permanent' if (request.form.get('permanent') == '1' or DELETE_MODE == 'permanent') else 'trash'

    deleted, errors, needs_permanent, trash_error = [], [], [], ''
    for orig in paths:
        try:
            item = to_abs(orig)
        except ValueError as e:
            errors.append({'path': orig, 'error': str(e)})
            continue
        if is_root(item):
            errors.append({'path': orig, 'error': 'Refusing to delete a drive root'})
            continue
        if not os.path.lexists(item):
            errors.append({'path': orig, 'error': 'Item not found'})
            continue
        try:
            if mode == 'permanent' or in_trash(item):  # ลบของที่อยู่ในถังขยะ = ลบจริง
                delete_permanently(item)
            else:
                try:
                    move_to_trash(item)
                except OSError as e:
                    needs_permanent.append(orig)
                    trash_error = trash_error or (e.strerror or str(e))
                    continue
            deleted.append(orig)
        except Exception as e:
            errors.append({'path': orig, 'error': str(e)})

    audit('delete', mode=mode, paths=deleted, failed=len(errors) + len(needs_permanent))

    body = dict(mode=mode, deleted=deleted, errors=errors, needs_permanent=needs_permanent, trash_error=trash_error)
    if not errors and not needs_permanent:
        return jsonify(success=True, **body)
    body['error'] = err_summary(errors) if errors else 'Cannot move to trash: {}'.format(trash_error)
    if deleted:
        code = 207
    elif errors:
        code = 400
    else:
        code = 409
    return jsonify(success=False, **body), code


@app.route('/rename', methods=['POST'])
def rename_item():
    old_path = to_abs(request.form['old_path'])
    new_path = to_abs(request.form['new_path'])
    if is_root(old_path):
        return error('Refusing to rename a drive root', 403)
    if not os.path.exists(old_path):
        return error('Item not found', 404)
    if os.path.exists(new_path) and not os.path.samefile(old_path, new_path):
        return error('A file or folder with that name already exists', 409)
    try:
        os.rename(old_path, new_path)
        audit('rename', old=old_path, new=new_path)
        return jsonify(success=True)
    except Exception as e:
        return error(str(e), 500)


def is_inside(child: str, parent: str) -> bool:
    """True ถ้า child คือ parent เอง หรืออยู่ใต้ parent (ไม่สนตัวพิมพ์บน Windows)"""
    c = os.path.normcase(os.path.normpath(child))
    p = os.path.normcase(os.path.normpath(parent))
    try:
        return os.path.commonpath([c, p]) == p
    except ValueError:  # คนละไดร์ฟ
        return False


@app.route('/move', methods=['POST'])
def move_items():
    """
    POST /move
      src       : path ของรายการที่จะย้าย (ส่งซ้ำได้หลายตัว)
      dest_dir  : โฟลเดอร์ปลายทาง
      overwrite : '1' = ยอมทับ "ไฟล์" ที่ชื่อซ้ำ (โฟลเดอร์ชื่อซ้ำจะไม่ถูก merge/ทับ)

    ตรวจทุกรายการก่อนเริ่มย้าย ถ้ามีชื่อซ้ำและยังไม่ได้อนุญาตให้ทับ -> 409 (ยังไม่ย้ายอะไรเลย)
    ผลลัพธ์รายรายการ: 200 ผ่านหมด / 207 ผ่านบางส่วน / 400 ไม่ผ่านเลย
    """
    srcs = [s for s in request.form.getlist('src') if s.strip()]
    dest_dir = to_abs(request.form.get('dest_dir', ''))
    overwrite = request.form.get('overwrite') == '1'

    if not srcs:
        return error('No items to move')
    if not os.path.isdir(dest_dir):
        return error('Destination is not a folder', 404)
    dest_norm = os.path.normcase(os.path.normpath(dest_dir))

    plan, skipped, errors = [], [], []  # plan: (path ที่ client ส่งมา, src จริง, target)
    for orig in srcs:
        try:
            src = to_abs(orig)
        except ValueError as e:
            errors.append({'path': orig, 'error': str(e)})
            continue
        if is_root(src):
            errors.append({'path': orig, 'error': 'Refusing to move a drive root'})
        elif not os.path.lexists(src):
            errors.append({'path': orig, 'error': 'Item not found'})
        elif os.path.normcase(os.path.dirname(src)) == dest_norm:
            skipped.append(orig)  # อยู่ในโฟลเดอร์นี้อยู่แล้ว
        elif os.path.isdir(src) and is_inside(dest_dir, src):
            errors.append({'path': orig, 'error': 'Cannot move a folder into itself'})
        else:
            plan.append((orig, src, os.path.join(dest_dir, os.path.basename(src))))

    conflicts = [os.path.basename(t) for _, _, t in plan if os.path.lexists(t)]
    if conflicts and not overwrite:
        return error('Some items already exist in the destination', 409,
                     exists=conflicts[:20], total=len(conflicts))

    moved = []
    for orig, src, target in plan:
        try:
            if os.path.lexists(target):
                # ทับได้เฉพาะ ไฟล์ -> ไฟล์ ; ไม่ merge โฟลเดอร์ และไม่ทับข้ามชนิด
                if not (os.path.isfile(src) and os.path.isfile(target)):
                    errors.append({'path': orig, 'error': 'A folder with that name already exists (cannot overwrite)'})
                    continue
                try:
                    os.replace(src, target)  # atomic เมื่ออยู่ไดร์ฟเดียวกัน
                except OSError:  # คนละไดร์ฟ
                    shutil.copy2(src, target)
                    os.remove(src)
            else:
                shutil.move(src, target)  # คนละไดร์ฟ = copy แล้วลบ (โฟลเดอร์ใหญ่จะช้า)
            moved.append(target)
        except Exception as e:
            errors.append({'path': orig, 'error': str(e)})

    audit('move', dest=dest_dir, moved=moved, failed=len(errors))
    if errors:
        return jsonify(success=False, error=err_summary(errors), moved=moved, skipped=skipped,
                       errors=errors), (207 if moved else 400)
    return jsonify(success=True, moved=moved, skipped=skipped, errors=[])


def _zip_dir(zf, root, prefix, skipped):
    """ใส่โฟลเดอร์ root ลง zip ; prefix = ชื่อโฟลเดอร์นำหน้าใน zip ('' = ใส่เนื้อในตรง ๆ)"""
    for root_, dirs, files in os.walk(root, onerror=lambda e: skipped.append(f'{e.filename}: {e.strerror}')):
        rel_root = os.path.relpath(root_, root)
        if not dirs and not files:  # เก็บโฟลเดอร์ว่างด้วย
            if rel_root != '.':
                zf.writestr(prefix + rel_root.replace(os.sep, '/') + '/', '')
            elif prefix:
                zf.writestr(prefix, '')
        for file in files:
            file_path = os.path.join(root_, file)
            try:
                zf.write(file_path, prefix + os.path.relpath(file_path, root).replace(os.sep, '/'))
            except OSError as e:
                skipped.append(f'{file_path}: {e.strerror or e}')


def _zip_response(items, name):
    multi = len(items) > 1
    tmp = tempfile.TemporaryFile()
    skipped = []
    with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as zf:
        for item in items:
            if os.path.isdir(item):
                _zip_dir(zf, item, (os.path.basename(item) + '/') if multi else '', skipped)
            else:
                try:
                    zf.write(item, os.path.basename(item))
                except OSError as e:
                    skipped.append(f'{item}: {e.strerror or e}')
        if skipped:
            zf.writestr('_skipped_files.txt', '\n'.join(skipped))
    tmp.seek(0)
    name = re.sub(r'[\\/:*?"<>|]', '_', name) or 'archive'
    return send_file(tmp, mimetype='application/zip', as_attachment=True, download_name=name + '.zip')


@app.route('/download', methods=['GET'])
def download_item():
    """GET /download?path=<p>  (ส่ง path ซ้ำได้หลายตัว -> zip รวม)"""
    paths = [p for p in request.args.getlist('path') if p.strip()]
    if not paths:
        return error('path is required')
    if len(paths) > MAX_DOWNLOAD_ITEMS:
        return error(f'Too many items (limit {MAX_DOWNLOAD_ITEMS})')
    items = [to_abs(p) for p in paths]
    if any(not os.path.lexists(i) for i in items):
        return error('Item not found', 404)

    if len(items) == 1:
        if os.path.isfile(items[0]):
            return serve_file(items[0], as_attachment=True)
        return _zip_response(items, os.path.basename(items[0].rstrip('\\/')))
    return _zip_response(items, os.path.basename(os.path.dirname(items[0]).rstrip('\\/')) or 'download')


def write_atomic(path, data: bytes):
    """เขียนทับไฟล์เดิมแบบ atomic (เขียนไฟล์ชั่วคราวในโฟลเดอร์เดียวกันแล้ว replace) กันไฟล์พังถ้าดับกลางทาง"""
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(data)
        return
    real = os.path.realpath(path)  # symlink -> เขียนทะลุไปที่ไฟล์จริง ไม่ทับตัว link
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(real), prefix='.fm_', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        shutil.copymode(real, tmp)
        os.replace(tmp, real)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


@app.route('/edit', methods=['GET', 'POST'])
def edit_file():
    file_path = to_abs(request.args.get('path'))

    if request.method == 'POST':
        content = request.form.get('content', '')
        newline = request.form.get('newline', '')       # 'crlf' | 'lf' | '' (ไฟล์ใหม่ -> ตามระบบ)
        expected_mtime = request.form.get('mtime', '')  # mtime ตอนเปิดไฟล์ ไว้เช็กว่ามีคนแก้ไฟล์ซ้อน
        is_new = request.form.get('mode') == 'new'
        overwrite = request.form.get('overwrite') == '1'
        exists = os.path.exists(file_path)

        # mode=new: ไฟล์ใหม่ / Save As -> ห้ามทับไฟล์เดิมเงียบ ๆ (ต้องส่ง overwrite=1)
        if is_new and exists and not overwrite:
            return error('File already exists', 409)
        if os.path.isdir(file_path):
            return error('Target is a directory')
        if exists and not is_new and expected_mtime and not overwrite:
            if str(os.stat(file_path).st_mtime_ns) != expected_mtime:
                return error('File was modified on disk after you opened it', 409, changed=True)
        try:
            data = content.replace('\r\n', '\n')
            if newline == 'crlf' or (newline != 'lf' and os.linesep == '\r\n'):
                data = data.replace('\n', '\r\n')
            write_atomic(file_path, data.encode('utf-8'))
            audit('edit', path=file_path, chars=len(content), new=is_new)
            return jsonify(success=True, mtime=str(os.stat(file_path).st_mtime_ns))
        except Exception as e:
            return error(str(e), 500)

    # GET
    if not os.path.isfile(file_path):
        return jsonify(success=True, content='', newline='', mtime='')
    try:
        st = os.stat(file_path)
        if st.st_size > MAX_EDIT_BYTES:
            return error(f'File is too large to edit here (limit {MAX_EDIT_BYTES // 1024 // 1024} MB)', 413)
        with open(file_path, 'rb') as f:
            raw = f.read()
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        return error('Not a UTF-8 text file', 415)
    except Exception as e:
        return error(str(e), 500)

    crlf = raw.count(b'\r\n')
    lf = raw.count(b'\n') - crlf
    newline = '' if crlf + lf == 0 else ('crlf' if crlf > lf else 'lf')   # ไว้เขียนกลับให้ตรงของเดิม
    return jsonify(success=True, content=text.replace('\r\n', '\n'), newline=newline, mtime=str(st.st_mtime_ns))


# ---------------------------------------------------------------- SQLite viewer (read-only)
SQLITE_MAGIC = b'SQLite format 3\x00'


class DbError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


def qident(name: str) -> str:
    """ใส่เครื่องหมายคำพูดให้ชื่อตาราง/คอลัมน์ (ใช้หลังตรวจว่าชื่อมีอยู่จริงใน schema แล้วเท่านั้น)"""
    return '"' + name.replace('"', '""') + '"'


def db_msg(e) -> str:
    s = str(e)
    low = s.lower()
    if 'locked' in low or 'busy' in low:
        return 'Database is locked by another program. Try again in a moment.'
    if 'interrupt' in low:
        return 'The query took too long and was stopped.'
    if 'unable to open' in low:
        return 'Cannot open the database (is it in use, or is the folder read-protected?).'
    return s


def db_route(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except DbError as e:
            return error(str(e), e.code)
        except (sqlite3.Error, sqlite3.Warning) as e:
            msg = db_msg(e)
            return error(msg, 503 if 'locked' in msg.lower() else 400)

    return wrapper


def db_path_from(value) -> str:
    """path -> ไฟล์ SQLite จริง (ตรวจจาก 16 ไบต์แรก ไม่ใช่นามสกุล: Thumbs.db ของ Windows ก็ลงท้าย .db)"""
    path = to_abs(value)
    if not os.path.isfile(path):
        raise DbError('File not found', 404)
    try:
        with open(path, 'rb') as f:
            head = f.read(16)
    except OSError as e:
        raise DbError(e.strerror or str(e), 403)
    if head != SQLITE_MAGIC:
        raise DbError('Not a SQLite database', 415)
    return path


@contextlib.contextmanager
def db_connect(path):
    """เปิดแบบอ่านอย่างเดียว (mode=ro + query_only) ใหม่ทุก request ไม่ถือ connection ค้างไว้"""
    try:
        conn = sqlite3.connect('file:' + urllib.request.pathname2url(path) + '?mode=ro', uri=True, timeout=3.0)
        conn.text_factory = lambda b: b.decode('utf-8', 'replace')  # ข้อความที่ไม่ใช่ UTF-8 ต้องไม่ทำให้พัง
        conn.execute('PRAGMA query_only = ON')
    except sqlite3.Error as e:
        raise DbError(db_msg(e), 503 if 'locked' in str(e).lower() else 400)
    try:
        yield conn
    finally:
        conn.close()


@contextlib.contextmanager
def db_connect_rw(path):
    """เปิดแบบอ่าน-เขียน (mode=rw) พร้อมตั้ง busy_timeout และ foreign_keys"""
    if not os.access(path, os.W_OK):
        raise DbError('Database file is read-only on disk', 403)
    try:
        conn = sqlite3.connect('file:' + urllib.request.pathname2url(path) + '?mode=rw', uri=True, timeout=5.0)
        conn.text_factory = lambda b: b.decode('utf-8', 'replace')
        conn.execute('PRAGMA busy_timeout = 5000')
        conn.execute('PRAGMA foreign_keys = ON')
    except sqlite3.Error as e:
        low = str(e).lower()
        code = 503 if ('locked' in low or 'busy' in low) else (403 if 'readonly' in low else 400)
        raise DbError(db_msg(e), code)
    try:
        yield conn
    finally:
        conn.close()


def db_deadline(conn, seconds):
    end = time.monotonic() + seconds
    conn.set_progress_handler(lambda: 1 if time.monotonic() > end else 0, 10000)  # คืน 1 = ตัดคำสั่ง


def db_objects(conn):
    return [{'name': n, 'type': t} for n, t in conn.execute(
        "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
        "ORDER BY type, name COLLATE NOCASE")]


def db_columns(conn, table):
    """ชื่อคอลัมน์ตามลำดับที่ SELECT * คืนจริง (รวม generated column) + ชนิด/PK/notnull ถ้ามี"""
    qt = qident(table)
    names = [d[0] for d in conn.execute(f'SELECT * FROM {qt} LIMIT 0').description]
    meta = {}
    try:
        for _cid, name, typ, notnull, dflt, pk, hidden in conn.execute(f'PRAGMA table_xinfo({qt})'):
            meta[name] = (typ, notnull, dflt, pk, int(hidden or 0))
    except sqlite3.Error:  # SQLite เก่า (<3.26) ไม่มี table_xinfo
        for _cid, name, typ, notnull, dflt, pk in conn.execute(f'PRAGMA table_info({qt})'):
            meta[name] = (typ, notnull, dflt, pk, 0)
    out = []
    for n in names:
        typ, notnull, dflt, pk, hidden = meta.get(n, ('', 0, None, 0, 0))
        out.append({'name': n, 'type': typ or '', 'notnull': bool(notnull), 'default': dflt,
                    'pk': int(pk or 0), 'generated': hidden in (2, 3)})
    return out


def db_row_locator(conn, table, kind, cols):
    """หาวิธีอ้างอิงแถวสำหรับแก้ไข/ลบ: คืน (mode, key_info) ; mode = 'rowid' | 'pk' | None"""
    if kind != 'table':
        return None, None
    qt = qident(table)
    col_lower = {c['name'].lower() for c in cols}
    for alias in ('_rowid_', 'rowid', 'oid'):
        if alias not in col_lower:
            try:
                conn.execute(f'SELECT {alias} FROM {qt} LIMIT 0')
                return 'rowid', alias
            except sqlite3.Error:
                pass
    pks = [c['name'] for c in sorted((c for c in cols if c['pk'] > 0), key=lambda x: x['pk'])]
    return ('pk', pks) if pks else (None, None)


def _rk_where(mode, key_info, rk):
    if mode == 'rowid':
        if isinstance(rk, (bool, dict, list)) or rk is None:
            raise DbError('Invalid row key')
        try:
            return f'{key_info} = ?', [int(rk)]
        except (ValueError, TypeError):
            raise DbError('Invalid rowid')
    if mode == 'pk':
        vals = rk if isinstance(rk, list) else [rk]
        if len(vals) != len(key_info):
            raise DbError('Primary key mismatch')
        parts, params = [], []
        for col, val in zip(key_info, vals):
            if val is None:
                parts.append(f'{qident(col)} IS NULL')
            else:
                parts.append(f'{qident(col)} = ?')
                params.append(val)
        return '(' + ' AND '.join(parts) + ')', params
    raise DbError('Table is not editable (no rowid or primary key)')


def _coerce_db_val(raw, col_type: str):
    if raw is None:
        return None
    s = str(raw)
    t = (col_type or '').upper()
    if s == '' or 'CHAR' in t or 'CLOB' in t or 'TEXT' in t:
        return s
    if 'INT' in t:
        try:
            return int(s)
        except ValueError:
            return s
    if any(k in t for k in ('REAL', 'FLOA', 'DOUB', 'NUM', 'DEC')):
        try:
            return int(s)
        except ValueError:
            try:
                f = float(s)
                return f if math.isfinite(f) else s
            except ValueError:
                return s
    return s


def db_val(v):
    """ค่าในเซลล์ -> JSON: BLOB = {'b': ขนาด}, ข้อความยาว = {'t': ส่วนต้น, 'n': ความยาวจริง}, int ใหญ่เกิน JS = string"""
    if v is None:
        return None
    if isinstance(v, int):
        return v if -2 ** 53 < v < 2 ** 53 else str(v)
    if isinstance(v, float):
        return v if math.isfinite(v) else str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {'b': len(v)}
    s = str(v)
    return {'t': s[:DB_CELL_MAX], 'n': len(s)} if len(s) > DB_CELL_MAX else s


# PRAGMA ที่อนุญาตใน SQL console (อ่านข้อมูลโครงสร้างเท่านั้น); ตัวหลังห้ามมีค่า (= ห้ามใช้เป็นคำสั่งตั้งค่า)
_DB_PRAGMA_ARG = {'table_info', 'table_xinfo', 'index_list', 'index_info', 'index_xinfo', 'foreign_key_list'}
_DB_PRAGMA_NOARG = {'table_list', 'database_list', 'collation_list', 'compile_options', 'page_count', 'page_size',
                    'journal_mode', 'user_version', 'schema_version', 'encoding'}


def _db_authorizer(action, arg1, arg2, dbname, source):
    # รหัส action ของ SQLite: 21 SELECT, 20 READ, 31 FUNCTION, 33 RECURSIVE, 19 PRAGMA ; อย่างอื่น (INSERT/ATTACH/...) ปฏิเสธหมด
    if action in (21, 20, 31, 33):
        return sqlite3.SQLITE_OK
    if action == 19:
        name = (arg1 or '').lower()
        if name in _DB_PRAGMA_ARG or (name in _DB_PRAGMA_NOARG and arg2 is None):
            return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


_DB_WRITE_SAFE_PRAGMAS = _DB_PRAGMA_ARG | _DB_PRAGMA_NOARG | {'foreign_keys', 'defer_foreign_keys', 'busy_timeout'}


def _db_write_authorizer(action, arg1, arg2, dbname, source):
    if action in (24, 25):  # บล็อก ATTACH / DETACH เสมอ กันทะลุไปแก้ไฟล์อื่นนอกพาร์ท
        return sqlite3.SQLITE_DENY
    if action == 19 and (arg1 or '').lower() not in _DB_WRITE_SAFE_PRAGMAS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _like(s: str) -> str:
    return '%' + s.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'


_LIKE_SQL = " LIKE ? ESCAPE '\\'"


@app.route('/api/db/info')
@db_route
def db_info():
    path = db_path_from(request.args.get('p'))
    with db_connect(path) as conn:
        tables = db_objects(conn)
        journal = conn.execute('PRAGMA journal_mode').fetchone()[0]
    return jsonify(success=True, tables=tables, size=os.path.getsize(path), journal_mode=journal,
                   sqlite_version=sqlite3.sqlite_version, writable=bool(os.access(path, os.W_OK)))


@app.route('/api/db/schema')
@db_route
def db_schema():
    path = db_path_from(request.args.get('p'))
    table = request.args.get('table', '')
    with db_connect(path) as conn:
        kinds = {o['name']: o['type'] for o in db_objects(conn)}
        if table not in kinds:
            raise DbError('Table not found', 404)
        cols = db_columns(conn, table)
        loc_mode, _ = db_row_locator(conn, table, kinds[table], cols)
        row = conn.execute("SELECT sql FROM sqlite_master WHERE name = ? AND type IN ('table', 'view')",
                           (table,)).fetchone()
        indexes = []
        if kinds[table] == 'table':
            for r in conn.execute(f'PRAGMA index_list({qident(table)})'):   # seq, name, unique, origin, partial
                icols = [x[2] for x in conn.execute(f'PRAGMA index_info({qident(r[1])})') if x[2] is not None]
                indexes.append({'name': r[1], 'unique': bool(r[2]), 'columns': icols})
    return jsonify(success=True, kind=kinds[table], columns=cols, create_sql=(row[0] if row else '') or '',
                   indexes=indexes, editable=(loc_mode is not None), row_key_mode=loc_mode)


@app.route('/api/db/rows', methods=['POST'])
@db_route
def db_rows():
    """
    ดึงแถวทีละหน้า (ให้ Tabulator แบบ remote)
      p, table, page (เริ่ม 1), size, sort=[{field,dir}], filter=[{field,value}] (ประกอบด้วยข้อความ), q (ค้นทุกคอลัมน์)
    ชื่อตาราง/คอลัมน์ทุกตัวถูกตรวจกับ schema จริงก่อนนำไปประกอบ SQL ; ค่าที่ผู้ใช้พิมพ์ส่งเป็น parameter เสมอ
    """
    path = db_path_from(request.form.get('p'))
    table = request.form.get('table', '')
    try:
        page = max(1, int(request.form.get('page', 1)))
        size = min(DB_PAGE_MAX, max(1, int(request.form.get('size', 50))))
        sorts = json.loads(request.form.get('sort') or '[]')
        filters = json.loads(request.form.get('filter') or '[]')
    except (ValueError, TypeError):
        return error('Bad parameters')
    if not isinstance(sorts, list) or not isinstance(filters, list):
        return error('Bad parameters')
    q = (request.form.get('q') or '').strip()

    with db_connect(path) as conn:
        kinds = {o['name']: o['type'] for o in db_objects(conn)}
        if table not in kinds:
            raise DbError('Table not found', 404)
        col_meta = db_columns(conn, table)
        cols = [c['name'] for c in col_meta]
        loc_mode, loc_info = db_row_locator(conn, table, kinds[table], col_meta)
        known = set(cols)
        where, args = [], []
        for f in filters:
            if isinstance(f, dict) and isinstance(f.get('field'), str) and f['field'] in known \
                    and str(f.get('value', '')) != '':
                where.append('CAST({} AS TEXT){}'.format(qident(f['field']), _LIKE_SQL))
                args.append(_like(str(f['value'])))
        if q and cols:
            where.append('(' + ' OR '.join('CAST({} AS TEXT){}'.format(qident(c), _LIKE_SQL) for c in cols) + ')')
            args.extend([_like(q)] * len(cols))
        order = []
        for s in sorts[:3]:
            if isinstance(s, dict) and isinstance(s.get('field'), str) and s['field'] in known \
                    and str(s.get('dir', '')).lower() in ('asc', 'desc'):
                order.append('{} {}'.format(qident(s['field']), s['dir'].upper()))
        w = (' WHERE ' + ' AND '.join(where)) if where else ''
        o = (' ORDER BY ' + ', '.join(order)) if order else ''
        qt = qident(table)

        total = None
        db_deadline(conn, DB_COUNT_TIMEOUT)
        try:
            total = conn.execute(f'SELECT COUNT(*) FROM {qt}{w}', args).fetchone()[0]
        except sqlite3.OperationalError as e:
            if 'interrupt' not in str(e).lower():
                raise                      # ตารางใหญ่มากนับไม่ทัน -> ไม่รู้จำนวนรวม แต่ยังแสดงหน้าได้
        db_deadline(conn, DB_ROWS_TIMEOUT)
        sel = f'{loc_info}, {qt}.*' if loc_mode == 'rowid' else '*'
        raw_rows = conn.execute(f'SELECT {sel} FROM {qt}{w}{o} LIMIT ? OFFSET ?',
                                args + [size + 1, (page - 1) * size]).fetchall()

    has_more = len(raw_rows) > size
    raw_rows = raw_rows[:size]
    if loc_mode == 'rowid':
        row_keys = [db_val(r[0]) for r in raw_rows]
        rows = [r[1:] for r in raw_rows]
    elif loc_mode == 'pk':
        pk_idx = [cols.index(k) for k in loc_info]
        row_keys = [(None if any(isinstance(r[i], (bytes, bytearray, memoryview)) for i in pk_idx)
                     else [db_val(r[i]) for i in pk_idx]) for r in raw_rows]
        rows = raw_rows
    else:
        row_keys, rows = [], raw_rows

    last_page = max(1, -(-total // size)) if total is not None else page + (1 if has_more else 0)
    return jsonify(success=True, rows=[[db_val(v) for v in r] for r in rows], row_keys=row_keys,
                   editable=(loc_mode is not None), total=total, last_page=last_page, has_more=has_more)


def _require_editable_table(conn, table):
    kinds = {o['name']: o['type'] for o in db_objects(conn)}
    if table not in kinds:
        raise DbError('Table not found', 404)
    if kinds[table] != 'table':
        raise DbError('Views cannot be modified directly', 400)
    col_meta = db_columns(conn, table)
    loc_mode, loc_info = db_row_locator(conn, table, 'table', col_meta)
    if loc_mode is None:
        raise DbError('Table has no rowid or primary key and cannot be edited safely', 400)
    return col_meta, loc_mode, loc_info


@app.route('/api/db/cell', methods=['GET', 'POST'])
@db_route
def db_cell():
    """GET: ดึงค่าเต็มของเซลล์ (กรณีข้อความยาวเกิน DB_CELL_MAX) ; POST: แก้ไขค่าในเซลล์ (รองรับ NULL)"""
    src = request.args if request.method == 'GET' else request.form
    path = db_path_from(src.get('p'))
    table, col_name = src.get('table', ''), src.get('column', '')
    try:
        rk = json.loads(src.get('row_key') or 'null')
    except (ValueError, TypeError):
        raise DbError('Invalid row_key')
    if rk is None:
        raise DbError('row_key is required')

    if request.method == 'GET':
        with db_connect(path) as conn:
            col_meta, loc_mode, loc_info = _require_editable_table(conn, table)
            if col_name not in {c['name'] for c in col_meta}:
                raise DbError('Column not found', 404)
            w_sql, w_args = _rk_where(loc_mode, loc_info, rk)
            row = conn.execute(f'SELECT {qident(col_name)} FROM {qident(table)} WHERE {w_sql}', w_args).fetchone()
            if row is None:
                raise DbError('Row not found', 404)
            v = row[0]
            if isinstance(v, (bytes, bytearray, memoryview)):
                return jsonify(success=True, is_blob=True, size=len(v), value=None, is_null=False)
            return jsonify(success=True, is_blob=False, is_null=(v is None), value=None if v is None else str(v))

    is_null = request.form.get('is_null') == '1'
    raw_val = request.form.get('value', '')
    with db_connect_rw(path) as conn:
        col_meta, loc_mode, loc_info = _require_editable_table(conn, table)
        by_name = {c['name']: c for c in col_meta}
        if col_name not in by_name:
            raise DbError('Column not found', 404)
        cinfo = by_name[col_name]
        if cinfo.get('generated'):
            raise DbError('Generated columns cannot be modified', 400)
        w_sql, w_args = _rk_where(loc_mode, loc_info, rk)
        qt, qc = qident(table), qident(col_name)
        cur_row = conn.execute(f'SELECT {qc} FROM {qt} WHERE {w_sql}', w_args).fetchone()
        if cur_row is None:
            raise DbError('Row not found (it may have been deleted or modified)', 404)
        if isinstance(cur_row[0], (bytes, bytearray, memoryview)) and not is_null:
            raise DbError('BLOB values cannot be edited as text (you can only set them to NULL)', 400)

        new_val = None if is_null else _coerce_db_val(raw_val, cinfo['type'])
        with conn:
            cur = conn.execute(f'UPDATE {qt} SET {qc} = ? WHERE {w_sql}', [new_val] + w_args)
            if cur.rowcount == 0:
                raise DbError('No row was updated', 404)

        cols = [c['name'] for c in col_meta]
        if loc_mode == 'rowid':
            new_rk = rk
            if cinfo['pk'] == 1 and cinfo['type'].upper() == 'INTEGER' and new_val is not None:
                try:
                    new_rk = db_val(int(new_val))
                except (ValueError, TypeError):
                    pass
            w2_sql, w2_args = _rk_where(loc_mode, loc_info, new_rk)
        else:
            vals = list(rk) if isinstance(rk, list) else [rk]
            if col_name in loc_info:
                vals[loc_info.index(col_name)] = new_val
            new_rk = [db_val(v) for v in vals]
            w2_sql, w2_args = _rk_where(loc_mode, loc_info, vals)
        updated = conn.execute(f'SELECT * FROM {qt} WHERE {w2_sql}', w2_args).fetchone()

    audit('db_update_cell', path=path, table=table, column=col_name, is_null=is_null)
    return jsonify(success=True, value=db_val(updated[cols.index(col_name)]) if updated else db_val(new_val),
                   row=[db_val(v) for v in updated] if updated else None, row_key=new_rk)


@app.route('/api/db/row/insert', methods=['POST'])
@db_route
def db_row_insert():
    """POST /api/db/row/insert  p, table, values=JSON({col: {'is_null': bool, 'use_default': bool, 'value': str}})"""
    path = db_path_from(request.form.get('p'))
    table = request.form.get('table', '')
    try:
        values = json.loads(request.form.get('values') or '{}')
    except (ValueError, TypeError):
        raise DbError('Invalid values payload')
    if not isinstance(values, dict):
        raise DbError('Invalid values payload')

    with db_connect_rw(path) as conn:
        col_meta, _, _ = _require_editable_table(conn, table)
        by_name = {c['name']: c for c in col_meta if not c.get('generated')}
        ins_cols, ins_vals = [], []
        for cname, spec in values.items():
            if cname not in by_name or not isinstance(spec, dict) or spec.get('use_default'):
                continue
            ins_cols.append(qident(cname))
            ins_vals.append(None if spec.get('is_null') else _coerce_db_val(spec.get('value', ''), by_name[cname]['type']))
        qt = qident(table)
        with conn:
            if ins_cols:
                ph = ', '.join(['?'] * len(ins_cols))
                cur = conn.execute(f'INSERT INTO {qt} ({", ".join(ins_cols)}) VALUES ({ph})', ins_vals)
            else:
                cur = conn.execute(f'INSERT INTO {qt} DEFAULT VALUES')
            last_id = cur.lastrowid

    audit('db_insert_row', path=path, table=table, columns=len(ins_cols))
    return jsonify(success=True, lastrowid=db_val(last_id))


@app.route('/api/db/row/delete', methods=['POST'])
@db_route
def db_row_delete():
    """POST /api/db/row/delete  p, table, row_keys=JSON([rk1, rk2, ...])"""
    path = db_path_from(request.form.get('p'))
    table = request.form.get('table', '')
    try:
        row_keys = json.loads(request.form.get('row_keys') or '[]')
    except (ValueError, TypeError):
        raise DbError('Invalid row_keys payload')
    if not isinstance(row_keys, list) or not row_keys:
        raise DbError('No rows selected to delete')
    if len(row_keys) > DB_PAGE_MAX:
        raise DbError(f'Too many rows selected (limit {DB_PAGE_MAX})')

    deleted = 0
    with db_connect_rw(path) as conn:
        _, loc_mode, loc_info = _require_editable_table(conn, table)
        qt = qident(table)
        with conn:
            for rk in row_keys:
                w_sql, w_args = _rk_where(loc_mode, loc_info, rk)
                cur = conn.execute(f'DELETE FROM {qt} WHERE {w_sql}', w_args)
                deleted += max(0, cur.rowcount)

    audit('db_delete_rows', path=path, table=table, deleted=deleted)
    return jsonify(success=True, deleted=deleted)


@app.route('/api/db/query', methods=['POST'])
@db_route
def db_query():
    """SQL console: ปกติอ่านอย่างเดียว ; เมื่อส่ง write=1 อนุญาต DML/DDL แต่ยังบล็อก ATTACH/DETACH"""
    path = db_path_from(request.form.get('p'))
    sql = (request.form.get('sql') or '').strip()
    allow_write = request.form.get('write') == '1'
    if not sql:
        return error('SQL is empty')
    if len(sql) > 20000:
        return error('SQL is too long')
    audit('db_query_write' if allow_write else 'db_query', path=path, sql=sql[:300])

    ctx = db_connect_rw(path) if allow_write else db_connect(path)
    with ctx as conn:
        conn.set_authorizer(_db_write_authorizer if allow_write else _db_authorizer)
        db_deadline(conn, DB_QUERY_TIMEOUT)
        t0 = time.monotonic()
        try:
            cur = conn.execute(sql)  # ใส่ได้ทีละคำสั่งเท่านั้น (sqlite3 ปฏิเสธหลายคำสั่ง)
            columns = [d[0] for d in cur.description] if cur.description else []
            rows = cur.fetchmany(DB_QUERY_ROWS + 1) if columns else []
            rowcount = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else None
            if allow_write and conn.in_transaction:
                conn.commit()
            tables = db_objects(conn) if allow_write else None
        except (sqlite3.Error, sqlite3.Warning) as e:
            if allow_write and conn.in_transaction:
                conn.rollback()
            msg = str(e)
            if 'not authorized' in msg.lower() or 'authoriz' in msg.lower():
                msg = ('ATTACH/DETACH and unsafe PRAGMAs are not allowed here.' if allow_write else
                       'Only read-only queries (SELECT, and PRAGMA table_info etc.) are allowed here.')
            else:
                msg = db_msg(e)
            return error(msg)
    truncated = len(rows) > DB_QUERY_ROWS
    resp = dict(success=True, columns=columns, rows=[[db_val(v) for v in r] for r in rows[:DB_QUERY_ROWS]],
                truncated=truncated, rowcount=rowcount, ms=int((time.monotonic() - t0) * 1000))
    if tables is not None:
        resp['tables'] = tables
        resp['size'] = os.path.getsize(path)
    return jsonify(**resp)


@app.route('/extract_file', methods=['POST'])
def extract_file():
    zip_path = to_abs(request.form['path'])
    folder_name = (request.form.get('folder_name') or 'extracted_files').strip()
    overwrite = request.form.get('overwrite') == '1'

    if not zipfile.is_zipfile(zip_path):
        return error('Not a valid zip file')
    extract_path = safe_join(os.path.dirname(zip_path), folder_name)

    if os.path.isdir(extract_path) and os.listdir(extract_path) and not overwrite:
        return error('Folder already exists and is not empty', 409)

    try:
        os.makedirs(extract_path, exist_ok=True)
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            zip_ref.extractall(extract_path)
        audit('extract', zip=zip_path, dest=extract_path)
        return jsonify(success=True)
    except Exception as e:
        return error(str(e), 500)


@app.route('/api/shutdown', methods=['POST'])
def shutdown_server():
    audit('shutdown')
    threading.Timer(0.3, lambda: os._exit(0)).start()
    return jsonify(success=True)


def is_server_running(port):
    try:
        url = f"http://127.0.0.1:{port}/api/status"
        req = urllib.request.Request(url, method='GET')
        with urllib.request.urlopen(req, timeout=1) as response:
            if response.status == 200:
                return True
    except Exception:
        return False
    return False


def load_config():
    c = Config(get_hexss_dir() / 'config/file_manager_server.py')
    c.host = c.host or '0.0.0.0'
    c.port = c.port or 2001
    if c.kill_port_process is None:
        c.kill_port_process = False
    c.allowed_networks = c.allowed_networks or []  # เช่น ["127.0.0.1/32", "192.168.1.0/24"]; ว่าง = ทุก IP'
    c.password = c.password or ''  # ตั้งแล้วต้องใส่รหัสก่อนใช้ (HTTP Basic: username อะไรก็ได้)
    c.delete_mode = c.delete_mode or 'trash'  # 'trash' (กู้คืนได้) | 'permanent'
    c.trash_keep_days = 30 if c.trash_keep_days is None else c.trash_keep_days
    c.use_waitress = True if c.use_waitress is None else c.use_waitress  # ใช้ waitress ถ้าติดตั้งไว้
    return c


def is_port_in_use(port, host='127.0.0.1'):
    """True if something is already listening on the port (any program)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def stop_server(port, timeout=3.0):
    """Ask the running file manager server to shut down. Returns True when it is gone."""
    headers = {'X-Requested-With': 'XMLHttpRequest'}  # required by guard()
    try:
        pw = load_config().password or ''
    except Exception:
        pw = ''
    if pw:  # server ตั้งรหัสผ่านไว้ -> ต้องแนบ Basic auth ด้วยถึงจะสั่งปิดได้
        headers['Authorization'] = 'Basic ' + base64.b64encode(f'fm:{pw}'.encode('utf-8')).decode('ascii')
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/shutdown",
            data=b'', method='POST',
            headers=headers,
        )
        urllib.request.urlopen(req, timeout=2).close()
    except Exception:
        pass  # the server may drop the connection while exiting

    deadline = time.time() + timeout
    while time.time() < deadline:
        if not is_server_running(port):
            return True
        time.sleep(0.1)
    return False


def run(
        host: Optional[str] = None, port: Optional[int] = None,
        background=False,
        kill_port_process: Optional[bool] = None
):
    global ALLOWED_NETS, PASSWORD, DELETE_MODE, TRASH_KEEP_DAYS

    c = load_config()

    host = host or c.host
    port = port or c.port
    kill_port_process = kill_port_process or c.kill_port_process

    txt = ''
    if host != '0.0.0.0':
        txt += f'🌐 {CYAN}File manager server started at: http://{host}:{port}{END}\n'
    else:
        txt += f'🌐 {CYAN}File manager server started at:{END}\n'
        for _host in get_local_ipv4_hosts():
            txt += f'http://{_host}:{port}\n'

    if background:
        log_dir = Path(get_hexss_dir()) / 'logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / 'file_manager_server.log'

        script = (
            f"from hexss.file_manager_server.app import run; "
            f"run(host={host!r}, port={port}, background=False, kill_port_process={bool(kill_port_process)!r})"
        )
        cmd = [sys.executable, '-u', '-c', script]
        env = os.environ.copy()
        env['PYTHONIOENCODING'] = 'utf-8'
        env['PYTHONUTF8'] = '1'
        pkg_parent = str(Path(hexss.__file__).resolve().parent.parent)
        existing_pp = env.get('PYTHONPATH', '')
        if pkg_parent not in existing_pp.split(os.pathsep):
            env['PYTHONPATH'] = f"{pkg_parent}{os.pathsep}{existing_pp}" if existing_pp else pkg_parent
        kwargs = {'env': env}
        if platform.system() == 'Windows':
            # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
            kwargs['creationflags'] = 0x08000000 | 0x00000200
        else:
            kwargs['start_new_session'] = True

        with open(log_path, 'ab') as log:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **kwargs)

        time.sleep(1.0)
        if proc.poll() is not None:
            print(f'❌ File manager server exited immediately (code {proc.returncode}). See log: {log_path}')
            return
        print(end=txt)
        return

    ALLOWED_NETS = [ipaddress.ip_network(n, strict=False) for n in c.allowed_networks]
    PASSWORD = str(c.password or '')
    DELETE_MODE = 'permanent' if str(c.delete_mode).lower() == 'permanent' else 'trash'
    TRASH_KEEP_DAYS = int(c.trash_keep_days)

    if kill_port_process:
        kill_process_on_port(port, host)
    elif is_server_running(port):
        print(f"[*] File manager server is already running on background at http://127.0.0.1:{port}")
        print("[*] Skipped creating a new process.")
        return

    print(end=txt)

    if not ALLOWED_NETS and not PASSWORD and host not in ('127.0.0.1', 'localhost'):
        print("WARNING: no authentication. Anyone who can reach this port can read/write/delete every file. "
              "Set 'password' and/or 'allowed_networks' in the config to restrict access.")
    elif PASSWORD and host not in ('127.0.0.1', 'localhost'):
        print("[*] Password is set (HTTP Basic over plain HTTP: stops casual access, not network sniffing).")

    if c.use_waitress:
        try:
            from waitress import serve
        except ImportError:
            serve = None
        if serve is not None:
            print('[*] Serving with waitress')
            serve(app, host=host, port=port, threads=8,
                  max_request_body_size=100 * 1024 ** 3,  # ค่าเริ่มต้นของ waitress คือ 1 GB จะอัปโหลดไฟล์ใหญ่ไม่ได้
                  channel_timeout=3600)                   # zip โฟลเดอร์ใหญ่ ๆ ใช้เวลานานก่อนเริ่มส่ง
            return

    app.run(host, port, debug=False, use_reloader=False)


if __name__ == '__main__':
    import argparse

    ap = argparse.ArgumentParser(description='File manager server')
    ap.add_argument('--host')
    ap.add_argument('--port', type=int)
    ap.add_argument('--background', action='store_true')
    ap.add_argument('--kill-port-process', action='store_true')
    args = ap.parse_args()
    run(host=args.host, port=args.port, background=args.background, kill_port_process=args.kill_port_process or None)