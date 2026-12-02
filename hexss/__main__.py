import argparse
import ast
import importlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import hexss
from hexss.constants.terminal_color import *
from hexss import hexss_dir, json_load, json_update
from hexss.config import list_config_files
from hexss.network import get_local_ipv4_hosts, is_port_listening, kill_process_on_port, open_url
from hexss.pyconfig import Config

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')


def _read_key():
    """Return 'up', 'down', 'left', 'right', 'home', 'end', 'enter', 'esc', 'backspace' or key char."""
    if os.name == 'nt':
        import msvcrt
        ch = msvcrt.getwch()
        if ch in ('\x00', '\xe0'):
            return {
                'H': 'up',
                'P': 'down',
                'K': 'left',
                'M': 'right',
                'G': 'home',
                'O': 'end',
            }.get(msvcrt.getwch(), '')
        if ch in ('\r', '\n'):
            return 'enter'
        if ch == '\x1b':
            return 'esc'
        if ch in ('\x08', '\x7f'):
            return 'backspace'
        if ch == '\x03':
            raise KeyboardInterrupt
        return ch

    import select
    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = os.read(fd, 1).decode('utf-8', errors='ignore')
        if ch == '\x1b':
            seq = ''
            while select.select([fd], [], [], 0.05)[0]:
                seq += os.read(fd, 1).decode('utf-8', errors='ignore')
                if (len(seq) >= 2 and seq[-1].isalpha()) or seq[-1:] == '~':
                    break
            if not seq:
                return 'esc'
            return {
                '[A': 'up', 'OA': 'up',
                '[B': 'down', 'OB': 'down',
                '[D': 'left', 'OD': 'left',
                '[C': 'right', 'OC': 'right',
                '[H': 'home', 'OH': 'home', '[1~': 'home', '[7~': 'home',
                '[F': 'end', 'OF': 'end', '[4~': 'end', '[8~': 'end',
            }.get(seq, '')
        if ch in ('\r', '\n'):
            return 'enter'
        if ch in ('\x08', '\x7f'):
            return 'backspace'
        if ch == '\x03':
            raise KeyboardInterrupt
        return ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _numeric_menu(options, title, display_map=None):
    """Fallback menu: type a number (used when stdin is not a real terminal)."""
    if not options:
        return None
    strip = not sys.stdout.isatty()
    print(_ANSI_RE.sub('', title) if strip else title)
    width = len(str(len(options)))
    for i, option in enumerate(options, 1):
        label = display_map.get(option, str(option)) if display_map else str(option)
        if strip:
            label = _ANSI_RE.sub('', label)
        print(f"({i:{width}}) {label}")
    try:
        raw = input(">> ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if not raw or raw.lower() in ('q', 'quit', 'exit', 'back'):
        return None
    try:
        choice = int(raw)
    except ValueError:
        return None
    if 1 <= choice <= len(options):
        return options[choice - 1]
    return None


def select_menu(options, title='Choose an option:', display_map=None, allow_back=False, clear_on_exit=True):
    """Arrow-key menu. Returns the selected option key, or None if cancelled/back."""
    if not options:
        return None
    if not sys.stdin.isatty():
        return _numeric_menu(options, title, display_map=display_map)

    os.system('')  # enable ANSI escape codes on Windows terminals
    index = 0
    hint = '↑/↓ move, Enter select, Esc/← back' if allow_back else '↑/↓ move, Enter select, Esc/q quit'
    term_w = max(24, shutil.get_terminal_size((80, 24)).columns)

    def _fit(text, max_len):
        return text if len(text) <= max_len else text[:max(0, max_len - 1)] + '…'

    def _vis_rows(s, cols):
        n = len(_ANSI_RE.sub('', s))
        return max(1, (n - 1) // cols + 1)

    full_title = f'{title}  ({hint})'
    if len(_ANSI_RE.sub('', full_title)) >= term_w:
        full_title = title
    title_rows = _vis_rows(full_title, term_w)
    sys.stdout.write(f'\r\x1b[2K{full_title}\n')
    sys.stdout.write('\x1b[?25l')  # hide cursor
    prev_opt_rows = len(options)

    def draw(first=False):
        nonlocal prev_opt_rows
        cur_w = max(24, shutil.get_terminal_size((80, 24)).columns)
        if not first:
            sys.stdout.write(f'\x1b[{prev_opt_rows}A')
        drawn_rows = 0
        for i, opt in enumerate(options):
            raw_label = display_map.get(opt, str(opt)) if display_map else str(opt)
            # Only truncate when there are no ANSI escapes embedded, to avoid cutting off reset codes
            text = raw_label if '\x1b[' in raw_label else _fit(raw_label, cur_w - 4)
            line = f'{CYAN}> {text}{END}' if i == index else f'  {text}'
            sys.stdout.write('\r\x1b[2K' + line + '\n')
            drawn_rows += _vis_rows(f'  {text}', cur_w)
        if not first and drawn_rows < prev_opt_rows:
            sys.stdout.write('\x1b[J')
        prev_opt_rows = drawn_rows
        sys.stdout.flush()

    try:
        draw(first=True)
        while True:
            key = _read_key()
            if key in ('up', 'k', 'K'):
                index = (index - 1) % len(options)
            elif key in ('down', 'j', 'J'):
                index = (index + 1) % len(options)
            elif key == 'home':
                index = 0
            elif key == 'end':
                index = len(options) - 1
            elif key in ('enter', 'right'):
                return options[index]
            elif key in ('esc', 'q', 'Q') or (allow_back and key in ('left', 'backspace')):
                return None
            elif len(options) <= 9 and len(key) == 1 and '1' <= key <= str(len(options)):
                return options[int(key) - 1]
            else:
                continue
            draw()
    except KeyboardInterrupt:
        return None
    finally:
        if clear_on_exit:
            sys.stdout.write(f'\x1b[{title_rows + prev_opt_rows}A\r\x1b[J')
        sys.stdout.write('\x1b[?25h')  # show cursor again
        sys.stdout.flush()


def _parse_cli_value(raw_value):
    """Safely parse CLI config value as Python/JSON literal, falling back to string."""
    if not isinstance(raw_value, str):
        return raw_value
    stripped = raw_value.strip()
    lowered = stripped.lower()
    if lowered == 'true':
        return True
    if lowered == 'false':
        return False
    if lowered in ('null', 'none'):
        return None
    try:
        return ast.literal_eval(stripped)
    except Exception:
        try:
            return json.loads(stripped)
        except Exception:
            return raw_value


def _safe_list_config_files():
    cfg_dir = hexss_dir / 'config'
    if not cfg_dir.is_dir():
        return []
    return sorted(list_config_files())


def show_config(data, keys):
    """Display configuration values based on the keys provided."""
    try:
        for key in keys:
            if key == '':
                continue
            if isinstance(data, dict) and key in data:
                data = data[key]
            else:
                print(f"Key '{'.'.join(keys)}' not found in configuration.")
                return

        if isinstance(data, dict):
            max_key_length = min(max((len(k) for k in data.keys()), default=0) + 1, 20)
            for k, v in data.items():
                if isinstance(v, (int, float)):
                    color = BLUE
                elif isinstance(v, (list, dict)):
                    color = CYAN
                else:
                    color = DARK_GREEN

                value_str = f"'{v}'" if isinstance(v, str) else v
                print(f"{k:{max_key_length}}: {color}{value_str}{END}")
        else:
            print(data)
    except Exception as e:
        print(f"Error while displaying configuration: {e}")


def update_config(file_name, keys, new_value):
    """Update a JSON configuration file with a new value for the given keys."""
    if not keys or keys == ['']:
        print("Specify a key to update, e.g. 'proxies.http'.")
        return
    try:
        file_path = hexss_dir / 'config' / f'{file_name}.json'
        config_data = json_load(file_path, {})
        data = config_data.get(file_name, config_data)
        if not isinstance(data, dict):
            data = {}

        current = data
        for key in keys[:-1]:
            if key not in current or not isinstance(current[key], dict):
                current[key] = {}
            current = current[key]

        current[keys[-1]] = new_value
        json_update(file_path, {file_name: data})

        if new_value is None:
            val_color = ORANGE
        elif isinstance(new_value, (int, float)):
            val_color = BLUE
        elif isinstance(new_value, (list, dict)):
            val_color = CYAN
        else:
            val_color = DARK_GREEN

        disp_val = new_value if isinstance(new_value, (int, float, type(None))) else f"'{new_value}'"
        print(f"Updated {'.'.join(keys)} to {val_color}{disp_val}{END}")
    except Exception as e:
        print(f"Error while updating configuration: {e}")


def run_config(args):
    """Handler for the 'config' sub-command."""
    key_parts = [p for p in (args.key or '').split('.') if p] if args.key else []
    if not key_parts:
        list_config = _safe_list_config_files()
        if not list_config:
            print('No configuration file found.')
            return True

        file_name = select_menu(list_config, 'Choose a configuration file:', allow_back=True)
        if file_name is None:
            return False
        keys = []
    else:
        file_name, *keys = key_parts

    cfg_path = hexss_dir / 'config' / f'{file_name}.json'
    try:
        raw = json_load(cfg_path)
        cfg = raw.get(file_name, raw) if isinstance(raw, dict) else raw
    except FileNotFoundError:
        print(f"Configuration file for '{file_name}' not found.")
        return True

    if args.value is None:
        show_config(cfg, keys)
    else:
        new_val = args.value if args.text else _parse_cli_value(args.value)
        update_config(file_name, keys, new_val)
    return True


def print_env():
    """Print all environment variables."""
    for k, v in sorted(os.environ.items()):
        print(f'{k:25}: {v}')


def get_details():
    print('--general--')
    print('hostname         :', hexss.hostname)
    print('username         :', hexss.username)
    print('system           :', hexss.system)
    print('is_64bits        :', hexss.is_64bits)
    print('machine          :', hexss.machine)
    print('architecture     :', hexss.architecture)
    print('processor        :', hexss.processor)
    print('proxies          :', hexss.proxies)
    print()
    print('--path--')
    print('hexss dir        :', hexss_dir)
    print('venv             :', hexss.path.get_venv_dir())
    print('python exec      :', hexss.path.get_python_path())
    print('main python exec :', hexss.path.get_main_python_path())
    print('working dir      :', hexss.path.get_current_working_dir())
    print('script dir       :', hexss.path.get_script_dir())


# --------------------------------------------------------------------------- #
# Server management & sub-menus
# --------------------------------------------------------------------------- #
def _load_pyconfig_host_port(path, default_host, default_port, host_attr='host', create_if_missing=False):
    path = Path(path)
    if not path.exists() and not create_if_missing:
        return default_host, default_port
    c = Config(path)
    host = getattr(c, host_attr, None) or getattr(c, 'host', None) or default_host
    port = getattr(c, 'port', None) or default_port
    return str(host), int(port)


def _camera_addr():
    return _load_pyconfig_host_port(
        hexss_dir / 'config/camera_server/cfg.py', '0.0.0.0', 2002, create_if_missing=False
    )


def _file_manager_addr():
    return _load_pyconfig_host_port(
        hexss_dir / 'config/file_manager_server.py', '0.0.0.0', 2001, create_if_missing=False
    )


def _labeler_addr():
    return _load_pyconfig_host_port(
        Path.cwd() / 'config.py', '0.0.0.0', 2003, host_attr='ipv4', create_if_missing=False
    )


def _frame_publisher_addr():
    cfg_path = hexss_dir / 'config/frame_publisher_server.json'
    if not cfg_path.exists():
        return '0.0.0.0', 2004
    raw = json_load(cfg_path, {})
    data = raw.get('frame_publisher_server', raw) if isinstance(raw, dict) else {}
    host = data.get('ipv4') or data.get('host') or '0.0.0.0'
    port = int(data.get('port') or 2004)
    return str(host), port


def _http_status_ok(port, path, timeout=0.25):
    try:
        req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', method='GET')
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            return 200 <= resp.status < 400
    except Exception:
        return False


def _probe_server_state(spec, timeout=0.2):
    host, port = spec['addr_fn']()
    if _http_status_ok(port, spec['status_path'], timeout=timeout):
        return 'running', host, port
    if is_port_listening('127.0.0.1', port, timeout=timeout):
        return 'in_use', host, port
    return 'stopped', host, port


def _print_started_urls(label, host, port, log_path=None):
    if host != '0.0.0.0':
        print(f'🌐 {CYAN}{label} started at: http://{host}:{port}{END}')
    else:
        print(f'🌐 {CYAN}{label} started at:{END}')
        for h in get_local_ipv4_hosts():
            print(f'http://{h}:{port}')
    if log_path:
        print(f'📝 Log: {log_path}')


def _spawn_background_server(label, py_code, log_name, host, port, status_path='/'):
    log_dir = Path(hexss_dir) / 'logs'
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / log_name

    env = os.environ.copy()
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    pkg_parent = str(Path(hexss.__file__).resolve().parent.parent)
    existing_pp = env.get('PYTHONPATH', '')
    if pkg_parent not in existing_pp.split(os.pathsep):
        env['PYTHONPATH'] = f"{pkg_parent}{os.pathsep}{existing_pp}" if existing_pp else pkg_parent

    cmd = [sys.executable, '-u', '-c', py_code]
    kwargs = {'env': env}
    if platform.system() == 'Windows':
        kwargs['creationflags'] = 0x08000000 | 0x00000200
    else:
        kwargs['start_new_session'] = True

    with open(log_path, 'ab') as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **kwargs)

    deadline = time.monotonic() + 2.5
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            print(f'{RED}❌ {label} exited immediately (code {proc.returncode}). See log: {log_path}{END}')
            return False
        if is_port_listening('127.0.0.1', port, timeout=0.15) or _http_status_ok(port, status_path, timeout=0.15):
            break
        time.sleep(0.15)

    _print_started_urls(label, host, port, log_path=log_path)
    return True


def _wait_port_free(port, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not is_port_listening('127.0.0.1', port, timeout=0.15):
            return True
        time.sleep(0.1)
    return False


def _stop_via_shutdown_api(port, status_path='/api/status', timeout=3.0):
    try:
        req = urllib.request.Request(f'http://127.0.0.1:{port}/api/shutdown', data=b'', method='POST')
        with _NO_PROXY_OPENER.open(req, timeout=2.0):
            pass
    except Exception:
        pass
    if _wait_port_free(port, timeout=timeout):
        return True
    try:
        return bool(kill_process_on_port(port)) and _wait_port_free(port, timeout=2.0)
    except Exception:
        return not _http_status_ok(port, status_path, timeout=0.2)


def _stop_camera_server(port):
    return _stop_via_shutdown_api(port, status_path='/api/status')


def _stop_file_manager_server(port):
    fm = importlib.import_module('hexss.file_manager_server.app')
    return fm.stop_server(port)


def _stop_by_port(port):
    try:
        pids = kill_process_on_port(port)
        return bool(pids) and _wait_port_free(port, timeout=2.0)
    except Exception as e:
        print(f'{RED}Error stopping process on port {port}: {e}{END}')
        return False


def _start_camera_server(background=False, kill=False, host=None, port=None, profile=None):
    def_host, def_port = _camera_addr()
    host = host or def_host
    port = int(port or def_port)
    if kill:
        kill_process_on_port(port, host)
        _wait_port_free(port, timeout=2.0)

    if background:
        if _http_status_ok(port, '/api/status'):
            print(f"[*] Camera Server is already running at http://127.0.0.1:{port}")
            return
        code = (
            f"from hexss.camera_server.app import run; "
            f"run(host={host!r}, port={port}, background=False, profile_name={profile!r})"
        )
        _spawn_background_server('Camera server', code, 'camera_server.log', host, port, '/api/status')
        return

    cs = importlib.import_module('hexss.camera_server.app')
    cs.run(host=host, port=port, background=False, profile_name=profile)


def _start_file_manager_server(background=False, kill=False, host=None, port=None):
    fm = importlib.import_module('hexss.file_manager_server.app')
    fm.run(host=host, port=port, background=background, kill_port_process=kill or None)


def _start_labeler_server(background=False, kill=False, host=None, port=None):
    def_host, def_port = _labeler_addr()
    host = host or def_host
    port = int(port or def_port)
    if kill:
        kill_process_on_port(port, host)
        _wait_port_free(port, timeout=2.0)

    if background:
        if is_port_listening('127.0.0.1', port, timeout=0.2):
            print(f"[*] Labeler Server is already listening on port {port}")
            return
        code = "from hexss.draw_app2.app import run; run()"
        _spawn_background_server('Labeler server', code, 'labeler_server.log', host, port, '/')
        return

    mod = importlib.import_module('hexss.draw_app2.app')
    mod.run()


def _start_frame_publisher_server(background=False, kill=False, host=None, port=None):
    def_host, def_port = _frame_publisher_addr()
    host = host or def_host
    port = int(port or def_port)
    if kill:
        kill_process_on_port(port, host)
        _wait_port_free(port, timeout=2.0)

    if background:
        if _http_status_ok(port, '/api/health'):
            print(f"[*] Frame Publisher Server is already running at http://127.0.0.1:{port}")
            return
        code = "from hexss.frame_publisher.server import run; run()"
        _spawn_background_server('Frame publisher server', code, 'frame_publisher_server.log', host, port,
                                 '/api/health')
        return

    mod = importlib.import_module('hexss.frame_publisher.server')
    mod.run()


SERVERS = {
    'camera_server': {
        'label': 'Camera server',
        'addr_fn': _camera_addr,
        'status_path': '/api/status',
        'start_fn': _start_camera_server,
        'stop_fn': _stop_camera_server,
        'default_bg': False,
    },
    'file_manager_server': {
        'label': 'File manager server',
        'addr_fn': _file_manager_addr,
        'status_path': '/api/status',
        'start_fn': _start_file_manager_server,
        'stop_fn': _stop_file_manager_server,
        'default_bg': True,
    },
    'labeler_server': {
        'label': 'Labeler server',
        'addr_fn': _labeler_addr,
        'status_path': '/',
        'start_fn': _start_labeler_server,
        'stop_fn': _stop_by_port,
        'default_bg': False,
    },
    'frame_publisher_server': {
        'label': 'Frame publisher server',
        'addr_fn': _frame_publisher_addr,
        'status_path': '/api/health',
        'start_fn': _start_frame_publisher_server,
        'stop_fn': _stop_by_port,
        'default_bg': False,
    },
}


def _autostart_script_path(server_key):
    return Path(hexss_dir) / 'autostart' / f'{server_key}.py'


def _windows_startup_vbs(server_key):
    appdata = Path(os.environ.get('APPDATA') or (Path.home() / 'AppData' / 'Roaming'))
    return appdata / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'Startup' / f'hexss_{server_key}.vbs'


def _systemd_user_unit_path(server_key):
    xdg = Path(os.environ.get('XDG_CONFIG_HOME') or (Path.home() / '.config'))
    return xdg / 'systemd' / 'user' / f'hexss-{server_key}.service'


def _cron_tag(server_key):
    return f'# hexss-autostart:{server_key}'


def _read_crontab():
    if not shutil.which('crontab'):
        return None
    res = subprocess.run(['crontab', '-l'], capture_output=True, text=True)
    if res.returncode == 0:
        return res.stdout
    if 'no crontab' in (res.stderr or '').lower():
        return ''
    return None


def _write_crontab(text):
    proc = subprocess.run(['crontab', '-'], input=text, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or 'crontab update failed').strip())


def _atomic_write_text(path, text):
    """Write text atomically and fsync file + parent directory so sudden reboot never leaves 0-byte files."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    if not hexss.is_windows:
        try:
            dir_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass


def _nonempty_file(path):
    try:
        p = Path(path)
        if not p.exists() or os.path.realpath(p) == '/dev/null':
            return False
        return p.stat().st_size > 0
    except OSError:
        return False


def _write_autostart_launcher(server_key):
    launcher = _autostart_script_path(server_key)
    log_path = Path(hexss_dir) / 'logs' / f'{server_key}.log'
    pkg_root = str(Path(hexss.__file__).resolve().parent.parent)
    cwd = str(Path.cwd())
    code = (
        "import os\n"
        "import sys\n"
        "from pathlib import Path\n\n"
        "os.environ['PYTHONIOENCODING'] = 'utf-8'\n"
        "os.environ['PYTHONUTF8'] = '1'\n"
        f"pkg_root = {pkg_root!r}\n"
        "if pkg_root not in sys.path:\n"
        "    sys.path.insert(0, pkg_root)\n"
        f"try:\n    os.chdir({cwd!r})\nexcept OSError:\n    pass\n\n"
        f"log_path = Path({str(log_path)!r})\n"
        "log_path.parent.mkdir(parents=True, exist_ok=True)\n"
        "log_f = open(log_path, 'a', encoding='utf-8', errors='replace', buffering=1)\n"
        "sys.stdout = log_f\n"
        "sys.stderr = log_f\n"
        "try:\n"
        "    if sys.stdin is None:\n"
        "        sys.stdin = open(os.devnull, 'r', encoding='utf-8')\n"
        "    os.dup2(log_f.fileno(), 1)\n"
        "    os.dup2(log_f.fileno(), 2)\n"
        "except OSError:\n"
        "    pass\n\n"
        "from hexss.__main__ import SERVERS\n"
        f"SERVERS[{server_key!r}]['start_fn'](background=False, kill=False)\n"
    )
    _atomic_write_text(launcher, code)
    return launcher


def _autostart_python_exe():
    """Prefer pythonw.exe on Windows so auto-started servers never allocate or flash a console window."""
    exe = Path(sys.executable)
    if hexss.is_windows and exe.name.lower() == 'python.exe':
        pythonw = exe.with_name('pythonw.exe')
        if pythonw.exists():
            return str(pythonw)
    return str(exe)


def _is_autostart_enabled(server_key):
    launcher = _autostart_script_path(server_key)
    if hexss.is_windows:
        return _nonempty_file(_windows_startup_vbs(server_key)) and _nonempty_file(launcher)

    if not _nonempty_file(launcher):
        return False

    unit = _systemd_user_unit_path(server_key)
    if _nonempty_file(unit):
        if shutil.which('systemctl'):
            res = subprocess.run(
                ['systemctl', '--user', 'is-enabled', unit.name],
                capture_output=True, text=True,
            )
            if res.returncode == 0 and res.stdout.strip() != 'masked':
                return True
        wants = unit.parent / 'default.target.wants' / unit.name
        if wants.exists():
            return True

    cron_text = _read_crontab()
    if cron_text and _cron_tag(server_key) in cron_text:
        return True
    return False


def _set_autostart(server_key, enable):
    label = SERVERS[server_key]['label']
    if hexss.is_windows:
        vbs_path = _windows_startup_vbs(server_key)
        launcher = _autostart_script_path(server_key)
        if enable:
            try:
                launcher = _write_autostart_launcher(server_key)
                py_q = _autostart_python_exe().replace('"', '""')
                script_q = str(launcher).replace('"', '""')
                vbs = (
                    'Set WshShell = CreateObject("WScript.Shell")\n'
                    f'WshShell.Run """{py_q}"" ""{script_q}""", 0, False\n'
                )
                _atomic_write_text(vbs_path, vbs)
                print(f'{GREEN}Enabled background auto start for {label}.{END}')
                print(f'{DARKGRAY}Startup file: {vbs_path}{END}')
                return True
            except Exception as e:
                print(f'{RED}Failed to enable auto start: {e}{END}')
                return False
        else:
            for p in (vbs_path, launcher):
                try:
                    if p.exists():
                        p.unlink()
                except OSError as e:
                    print(f'{RED}Failed to remove {p}: {e}{END}')
                    return False
            print(f'{YELLOW}Disabled user auto start for {label}.{END}')
            return True

    unit = _systemd_user_unit_path(server_key)
    launcher = _autostart_script_path(server_key)
    tag = _cron_tag(server_key)

    if enable:
        try:
            launcher = _write_autostart_launcher(server_key)
            if shutil.which('systemctl'):
                if unit.is_symlink():
                    unit.unlink()
                py_cmd = f'"{sys.executable}"' if ' ' in sys.executable else sys.executable
                launcher_arg = f'"{launcher}"' if ' ' in str(launcher) else str(launcher)
                unit_text = (
                    "[Unit]\n"
                    f"Description=HexSS {label}\n"
                    "After=network.target\n\n"
                    "[Service]\n"
                    "Type=simple\n"
                    f"ExecStart={py_cmd} -u {launcher_arg}\n"
                    "Restart=on-failure\n"
                    "RestartSec=3\n\n"
                    "[Install]\n"
                    "WantedBy=default.target\n"
                )
                _atomic_write_text(unit, unit_text)
                subprocess.run(['systemctl', '--user', 'unmask', unit.name], capture_output=True, text=True)
                subprocess.run(['systemctl', '--user', 'daemon-reload'], capture_output=True, text=True)
                en = subprocess.run(
                    ['systemctl', '--user', 'enable', unit.name],
                    capture_output=True, text=True,
                )
                if en.returncode == 0:
                    if shutil.which('loginctl'):
                        lg = subprocess.run(
                            ['loginctl', 'enable-linger', hexss.username],
                            capture_output=True, text=True,
                        )
                        if lg.returncode != 0:
                            print(f'{YELLOW}Note: enable-linger needs sudo if you want boot without login:{END}')
                            print(f'  sudo loginctl enable-linger {hexss.username}')
                    print(f'{GREEN}Enabled user auto start for {label} (systemd --user).{END}')
                    print(f'{DARKGRAY}Service: {unit}{END}')
                    return True
                try:
                    unit.unlink()
                except OSError:
                    pass

            cron_text = _read_crontab()
            if cron_text is None:
                raise RuntimeError('Neither systemctl --user nor crontab is available')
            lines = [ln for ln in cron_text.splitlines() if tag not in ln]
            lines.append(f'@reboot "{sys.executable}" -u "{launcher}" {tag}')
            _write_crontab('\n'.join(lines) + '\n')
            print(f'{GREEN}Enabled user auto start for {label} (crontab @reboot).{END}')
            return True
        except Exception as e:
            print(f'{RED}Failed to enable auto start: {e}{END}')
            return False

    try:
        if unit.exists():
            if shutil.which('systemctl'):
                subprocess.run(['systemctl', '--user', 'disable', unit.name], capture_output=True, text=True)
            unit.unlink()
        cron_text = _read_crontab()
        if cron_text and tag in cron_text:
            lines = [ln for ln in cron_text.splitlines() if tag not in ln]
            _write_crontab(('\n'.join(lines) + '\n') if lines else '')
        if launcher.exists():
            launcher.unlink()
        print(f'{YELLOW}Disabled user auto start for {label}.{END}')
        return True
    except Exception as e:
        print(f'{RED}Failed to disable auto start: {e}{END}')
        return False


def _server_menu(server_key):
    """Sub-menu for managing a server (start/background/stop/restart/open/autostart/kill port)."""
    spec = SERVERS[server_key]
    label = spec['label']

    while True:
        state, _host, port = _probe_server_state(spec)
        autostart_on = _is_autostart_enabled(server_key)

        def stop_action():
            if spec['stop_fn'](port):
                print(f'{GREEN}Stopped {label} on port {port}.{END}')
                return True
            print(f'{RED}Could not stop {label} on port {port}.{END}')
            return False

        def restart_action():
            if stop_action():
                spec['start_fn'](background=True, kill=False)

        def open_action():
            url = f'http://127.0.0.1:{port}'
            print(f'Opening {url} ...')
            open_url(url)

        def toggle_autostart():
            _set_autostart(server_key, not autostart_on)

        if state == 'running':
            status = f'{GREEN}running on port {port}{END}'
            actions = {
                'open in browser': open_action,
                'stop server': stop_action,
                'restart (background)': restart_action,
                'auto start on boot': toggle_autostart,
                '← back': None,
            }
            fg_choices = set()
        elif state == 'in_use':
            status = f'{YELLOW}port {port} is used by another process{END}'
            actions = {
                'run + kill port process': lambda: spec['start_fn'](background=False, kill=True),
                'run in background + kill port process': lambda: spec['start_fn'](background=True, kill=True),
                'kill port process': lambda: print(
                    f'{GREEN}Cleared port {port}.{END}' if _stop_by_port(port)
                    else f'{YELLOW}No removable process found on port {port}.{END}'
                ),
                'auto start on boot': toggle_autostart,
                '← back': None,
            }
            fg_choices = {'run + kill port process'}
        else:
            status = f'{DARKGRAY}not running, port {port}{END}'
            actions = {
                'run': lambda: spec['start_fn'](background=False, kill=False),
                'run in background': lambda: spec['start_fn'](background=True, kill=False),
                'auto start on boot': toggle_autostart,
                '← back': None,
            }
            fg_choices = {'run'}

        autostart_badge = f'{GREEN}[ON]{END}' if autostart_on else f'{DARKGRAY}[OFF]{END}'
        display_map = {
            k: (f'auto start (background)   {autostart_badge}' if k == 'auto start on boot' else k)
            for k in actions
        }

        choice = select_menu(list(actions), f'{server_key} ({status}):', display_map=display_map, allow_back=True)
        if choice is None or choice == '← back':
            return

        actions[choice]()
        if choice in fg_choices or not sys.stdin.isatty():
            return
        print()


def file_manager_menu():
    """Sub-menu for file_manager_server. Kept for backwards compatibility."""
    _server_menu('file_manager_server')


def _handle_server_cli(server_key, args):
    spec = SERVERS[server_key]
    _host, def_port = spec['addr_fn']()
    port = getattr(args, 'port', None) or def_port
    host = getattr(args, 'host', None)

    autostart_arg = getattr(args, 'autostart', None)
    if autostart_arg is not None:
        _set_autostart(server_key, autostart_arg == 'on')
        return

    if getattr(args, 'stop', False):
        ok = spec['stop_fn'](port)
        print('Stopped.' if ok else f'Could not stop the server on port {port}.')
        return

    if spec['default_bg']:
        bg = not getattr(args, 'foreground', False)
    else:
        bg = bool(getattr(args, 'background', False))

    kill = bool(getattr(args, 'kill_port_process', False))
    extra = {}
    if server_key == 'camera_server' and getattr(args, 'profile', None) is not None:
        extra['profile'] = args.profile
    spec['start_fn'](background=bg, kill=kill, host=host, port=port, **extra)


def _prompt_line(prompt_text):
    try:
        return input(prompt_text).strip()
    except (EOFError, KeyboardInterrupt):
        return None


def _pause_for_menu():
    if not sys.stdin.isatty():
        return
    print(f'\n{DARKGRAY}Press Enter or Esc to return to menu...{END}', end='', flush=True)
    try:
        _read_key()
    except KeyboardInterrupt:
        pass
    sys.stdout.write('\r\x1b[2K\x1b[1A\r\x1b[2K')
    sys.stdout.flush()
    print()


def _build_main_display_map(options):
    states = {}
    server_keys = [k for k in options if k in SERVERS]
    if server_keys:
        with ThreadPoolExecutor(max_workers=len(server_keys)) as pool:
            futs = {k: pool.submit(_probe_server_state, SERVERS[k], 0.15) for k in server_keys}
            for k, fut in futs.items():
                try:
                    states[k] = fut.result()
                except Exception:
                    host, port = SERVERS[k]['addr_fn']()
                    states[k] = ('stopped', host, port)

    pad = max(len(k) for k in options) + 2
    display = {}
    for k in options:
        if k in states:
            st, _host, port = states[k]
            if st == 'running':
                tag = f'{GREEN}[running :{port}]{END}'
            elif st == 'in_use':
                tag = f'{YELLOW}[in use :{port}]{END}'
            else:
                tag = f'{DARKGRAY}[stopped :{port}]{END}'
            display[k] = f'{k:{pad}}{tag}'
        elif k == 'exit':
            display[k] = f'{DARKGRAY}exit{END}'
        else:
            display[k] = k
    return display


def show_menu():
    options = [
        'file_manager_server',
        'camera_server',
        'labeler_server',
        'frame_publisher_server',

        'config',
        'details',
        'exit'
    ]

    while True:
        display_map = _build_main_display_map(options)
        action = select_menu(options, f'hexss {hexss.__version__} - Choose an option:', display_map=display_map)
        if action is None or action == 'exit':
            print("Exiting.")
            return

        if action in SERVERS:
            _server_menu(action)
            if not sys.stdin.isatty():
                return
            continue

        if action == 'config':
            if not run_config(argparse.Namespace(key=None, value=None, text=False)):
                continue

        elif action == 'details':
            get_details()

        if not sys.stdin.isatty():
            return
        _pause_for_menu()


def main():
    parser = argparse.ArgumentParser(
        prog='hexss',
        description='HexSS command line & interactive manager',
    )
    parser.add_argument(
        '-v', '-V', '--version',
        action='version',
        version=f'%(prog)s {hexss.__version__}, {hexss.path.get_main_python_path()} {hexss.python_version}',
    )
    parser.add_argument(
        '-u', '-U', '--upgrade',
        action='store_true',
        help='upgrade hexss (same as: hexss upgrade)'
    )

    subparsers = parser.add_subparsers(
        title='commands',
        dest='action',
        required=False,
        metavar='<command>',
    )

    # config
    cfg = subparsers.add_parser('config', help='set or show configuration')
    cfg.add_argument('key', nargs='?', help="Config key, e.g. 'proxies' or 'proxies.http'")
    cfg.add_argument('value', nargs='?', help='New value for the key')
    cfg.add_argument('-T', '--text', action='store_true', help='Interpret value as text')
    cfg.set_defaults(func=run_config)

    # camera_server
    cs = subparsers.add_parser(
        'camera_server',
        aliases=['camera-server'],
        help='run or manage the camera server',
    )
    cs.add_argument('--host', help='host address to bind')
    cs.add_argument('--port', type=int, help='port number')
    cs.add_argument('--profile', help='startup profile name')
    cs.add_argument('-b', '--background', action='store_true', help='run in the background')
    cs.add_argument('-k', '--kill-port-process', action='store_true', help='kill the process using the port first')
    cs.add_argument('--stop', action='store_true', help='stop the running server')
    cs.add_argument('--autostart', choices=['on', 'off'], help='enable or disable user auto start on boot')
    cs.set_defaults(func=lambda a: _handle_server_cli('camera_server', a))

    # file_manager_server
    fm = subparsers.add_parser(
        'file_manager_server',
        aliases=['file-manager-server'],
        help='run or manage the file manager server',
    )
    fm.add_argument('--host', help='host address to bind')
    fm.add_argument('--port', type=int, help='port number')
    fm.add_argument('-f', '--foreground', action='store_true', help='run in the foreground (default: background)')
    fm.add_argument('-k', '--kill-port-process', action='store_true', help='kill the process using the port first')
    fm.add_argument('--stop', action='store_true', help='stop the running server')
    fm.add_argument('--autostart', choices=['on', 'off'], help='enable or disable user auto start on boot')
    fm.set_defaults(func=lambda a: _handle_server_cli('file_manager_server', a))

    # labeler_server
    lb = subparsers.add_parser(
        'labeler_server',
        aliases=['labeler-server'],
        help='run or manage the labeler server',
    )
    lb.add_argument('-b', '--background', action='store_true', help='run in the background')
    lb.add_argument('-k', '--kill-port-process', action='store_true', help='kill the process using the port first')
    lb.add_argument('--stop', action='store_true', help='stop the running server')
    lb.add_argument('--autostart', choices=['on', 'off'], help='enable or disable user auto start on boot')
    lb.set_defaults(func=lambda a: _handle_server_cli('labeler_server', a))

    # frame_publisher_server
    fp = subparsers.add_parser(
        'frame_publisher_server',
        aliases=['frame-publisher-server'],
        help='run or manage the frame publisher server',
    )
    fp.add_argument('-b', '--background', action='store_true', help='run in the background')
    fp.add_argument('-k', '--kill-port-process', action='store_true', help='kill the process using the port first')
    fp.add_argument('--stop', action='store_true', help='stop the running server')
    fp.add_argument('--autostart', choices=['on', 'off'], help='enable or disable user auto start on boot')
    fp.set_defaults(func=lambda a: _handle_server_cli('frame_publisher_server', a))

    # environ
    env_p = subparsers.add_parser('environ', aliases=['env'], help='show environment variables')
    env_p.set_defaults(func=lambda args: print_env())

    # hostname
    hn = subparsers.add_parser('hostname', help='get hostname')
    hn.set_defaults(func=lambda args: print(hexss.hostname))

    # username
    un = subparsers.add_parser('username', help='get username')
    un.set_defaults(func=lambda args: print(hexss.username))

    # proxy
    pr = subparsers.add_parser('proxy', help='get proxy settings')
    pr.set_defaults(func=lambda args: print(hexss.proxies))

    # system
    sy = subparsers.add_parser('system', help='get system')
    sy.set_defaults(func=lambda args: print(hexss.system))

    # details
    gc = subparsers.add_parser('details', help='print hexss details')
    gc.set_defaults(func=lambda args: get_details())

    args = parser.parse_args()

    if args.upgrade and args.action is None:
        importlib.import_module('hexss.python').upgrade('hexss')
        return

    if args.action is None:
        show_menu()
    else:
        args.func(args)


if __name__ == '__main__':
    main()
