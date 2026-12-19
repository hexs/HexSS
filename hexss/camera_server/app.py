import json
import os
import platform
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Optional

import hexss
from hexss.constants import *
from hexss.path import get_hexss_dir
from hexss.pyconfig import Config
from hexss.network import get_local_ipv4_hosts

hexss.check_packages('numpy', 'opencv-python', 'Flask', auto_install=True, venv_only=False)
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

from flask import Flask, Response, jsonify, render_template, request

from . import runtime
from .executor import execute_startup
from .profiles import load_server_state
from .routes import register_blueprints
from .routes.common import error_response

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, 'templates'),
    static_folder=os.path.join(BASE_DIR, 'static'),
)
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0
register_blueprints(app)


@app.after_request
def _disable_static_cache(response):
    if request.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
    return response

# Re-export key globals for backward compatibility with external callers/tests.
cam_manager = runtime.cam_manager
outputs = runtime.outputs
PROFILE_DIR = runtime.PROFILE_DIR


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/status', methods=['GET'])
def server_status():
    return jsonify({
        "success": True,
        "status": "running",
        "message": "Camera server is active",
    })


@app.route('/api/events', methods=['GET'])
def sse_events():
    """Server-Sent Events stream for camera state updates and flow execution logs."""
    sub_queue = runtime.event_bus.subscribe()

    def stream():
        try:
            yield f"event: ready\ndata: {json.dumps({'cameras': runtime.cam_manager.get_list()})}\n\n"
            while True:
                try:
                    msg = sub_queue.get(timeout=15.0)
                    yield f"event: {msg['type']}\ndata: {json.dumps(msg['data'])}\n\n"
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            runtime.event_bus.unsubscribe(sub_queue)

    return Response(stream(), mimetype='text/event-stream', headers={'Cache-Control': 'no-cache'})


def delayed_shutdown():
    time.sleep(1)
    os._exit(0)


def _is_loopback(remote_addr: Optional[str]) -> bool:
    return remote_addr in ('127.0.0.1', '::1', '::ffff:127.0.0.1')


@app.route('/api/shutdown', methods=['POST'])
def shutdown_server():
    token = request.headers.get('X-Shutdown-Token') or request.args.get('token') or ''
    if not _is_loopback(request.remote_addr) and token != runtime.shutdown_token:
        return error_response(
            'FORBIDDEN',
            'shutdown is restricted to localhost unless a valid X-Shutdown-Token is provided',
            403,
        )

    print("[*] Shutdown signal received. Releasing cameras...")
    for cam_id in list(runtime.cam_manager.active_caps.keys()):
        runtime.cam_manager.disconnect(cam_id)
    threading.Thread(target=delayed_shutdown, daemon=True).start()
    return jsonify({"success": True, "message": "Server is shutting down..."})


def is_server_running(port: int) -> bool:
    try:
        url = f"http://127.0.0.1:{port}/api/status"
        req = urllib.request.Request(url, method='GET')
        with urllib.request.urlopen(req, timeout=1) as response:
            return response.status == 200
    except Exception:
        return False


def run(host: Optional[str] = None, port: Optional[int] = None, background: bool = False, profile_name: Optional[str] = None):
    c = Config(get_hexss_dir() / 'config/camera_server/cfg.py')
    c.host = c.host or '0.0.0.0'
    c.port = c.port or 2002
    host = host or c.host
    port = port or c.port

    if profile_name is None:
        profile_name = load_server_state().get('startup_profile', 'default')

    if is_server_running(port):
        print(f"[*] Camera Server is already running on background at http://127.0.0.1:{port}")
        print("[*] Skipped creating a new process.")
        return

    txt = ''
    if host != '0.0.0.0':
        txt += f'🌐 {CYAN}Camera server started at: http://{host}:{port}{END}\n'
    else:
        txt += f'🌐 {CYAN}Camera server started at:{END}\n'
        for _host in get_local_ipv4_hosts():
            txt += f'http://{_host}:{port}\n'

    if background:
        script = (
            f"from hexss import camera_server; "
            f"camera_server.run(host={host!r}, port={port}, background=False, profile_name={profile_name!r})"
        )
        cmd = [sys.executable, "-c", script]
        if platform.system() == 'Windows':
            CREATE_NO_WINDOW = 0x08000000
            subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(end=txt)
        return

    print(end=txt)
    print(f"[*] Remote shutdown token: {runtime.shutdown_token}")
    execute_startup(
        profile_name,
        runtime.cam_manager,
        runtime.outputs,
        runtime.run_lock,
        event_bus=runtime.event_bus,
    )
    app.run(host=host, port=port, debug=False, use_reloader=False)
