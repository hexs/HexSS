import argparse
import sys
import pytest

import hexss
from hexss import __main__ as cli


def test_parse_cli_value_safe():
    assert cli._parse_cli_value("true") is True
    assert cli._parse_cli_value("False") is False
    assert cli._parse_cli_value("null") is None
    assert cli._parse_cli_value("none") is None
    assert cli._parse_cli_value("123") == 123
    assert cli._parse_cli_value("[1, 2]") == [1, 2]
    assert cli._parse_cli_value("{'a': 1}") == {"a": 1}
    # Must NOT execute arbitrary expressions like eval() would
    expr = "__import__('os').getpid()"
    assert cli._parse_cli_value(expr) == expr


def test_safe_list_config_files_handles_missing_dir(tmp_path, monkeypatch):
    missing = tmp_path / "nope"
    monkeypatch.setattr(cli, "hexss_dir", missing)
    assert cli._safe_list_config_files() == []

    cfg_dir = tmp_path / "with_cfg" / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "b.json").write_text("{}", encoding="utf-8")
    (cfg_dir / "a.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cli, "hexss_dir", tmp_path / "with_cfg")
    monkeypatch.setattr(cli, "list_config_files", lambda: ["b", "a"])
    assert cli._safe_list_config_files() == ["a", "b"]


def test_numeric_and_select_menu_non_tty(monkeypatch, capsys):
    assert cli.select_menu([]) is None

    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr("builtins.input", lambda _: "2")
    choice = cli.select_menu(
        ["camera_server", "file_manager_server"],
        title="Pick:",
        display_map={"camera_server": "\x1b[92mcam\x1b[0m", "file_manager_server": "fm"},
    )
    assert choice == "file_manager_server"
    out = capsys.readouterr().out
    assert "\x1b[" not in out

    monkeypatch.setattr("builtins.input", lambda _: "q")
    assert cli.select_menu(["camera_server"]) is None


@pytest.mark.parametrize("state,expected_first,pick", [
    ("stopped", ["run", "run in background", "auto start on boot", "← back"], "run in background"),
    ("running", ["open in browser", "stop server", "restart (background)", "auto start on boot", "← back"], "stop server"),
    ("in_use", ["run + kill port process", "run in background + kill port process", "kill port process", "auto start on boot", "← back"], "run + kill port process"),
])
def test_server_menu_for_all_servers(monkeypatch, state, expected_first, pick):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    for key in ("camera_server", "file_manager_server", "labeler_server", "frame_publisher_server"):
        seen_options = []
        started = []
        stopped = []

        orig = dict(cli.SERVERS[key])
        patched = dict(orig)
        patched["start_fn"] = lambda background=False, kill=False, **kw: started.append((background, kill))
        patched["stop_fn"] = lambda port: (stopped.append(port) or True)
        monkeypatch.setitem(cli.SERVERS, key, patched)
        monkeypatch.setattr(cli, "_probe_server_state", lambda spec, timeout=0.2, s=state: (s, "0.0.0.0", 2999))
        monkeypatch.setattr(cli, "_is_autostart_enabled", lambda k: False)

        def fake_select(opts, title="", display_map=None, allow_back=False):
            seen_options.append(list(opts))
            return pick

        monkeypatch.setattr(cli, "select_menu", fake_select)
        cli._server_menu(key)
        assert seen_options == [expected_first]
        if pick == "run in background":
            assert started == [(True, False)]
        elif pick == "stop server":
            assert stopped == [2999]
        elif pick == "run + kill port process":
            assert started == [(False, True)]


def test_windows_user_autostart_toggle_and_cli(tmp_path, monkeypatch):
    import ast
    monkeypatch.setattr(cli, "hexss_dir", tmp_path / "hexss_cfg")
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setattr(hexss, "is_windows", True)

    fake_bin = tmp_path / "venv" / "Scripts"
    fake_bin.mkdir(parents=True)
    (fake_bin / "python.exe").write_text("", encoding="utf-8")
    (fake_bin / "pythonw.exe").write_text("", encoding="utf-8")
    monkeypatch.setattr(cli.sys, "executable", str(fake_bin / "python.exe"))

    assert cli._is_autostart_enabled("camera_server") is False
    assert cli._set_autostart("camera_server", True) is True
    assert cli._is_autostart_enabled("camera_server") is True

    vbs = cli._windows_startup_vbs("camera_server")
    launcher = cli._autostart_script_path("camera_server")
    assert vbs.exists()
    assert launcher.exists()
    vbs_text = vbs.read_text(encoding="utf-8")
    assert "WScript.Shell" in vbs_text
    assert "pythonw.exe" in vbs_text
    assert str(launcher) in vbs_text
    ast.parse(launcher.read_text(encoding="utf-8"))

    # CLI --autostart off removes both startup file and launcher
    monkeypatch.setattr(sys, "argv", ["hexss", "camera_server", "--autostart", "off"])
    cli.main()
    assert cli._is_autostart_enabled("camera_server") is False
    assert not vbs.exists()
    assert not launcher.exists()


def test_posix_autostart_rejects_zero_byte_unit_and_writes_atomically(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "hexss_dir", tmp_path / "hexss_cfg")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(hexss, "is_windows", False)
    monkeypatch.setattr(cli, "_read_crontab", lambda: "")

    unit = cli._systemd_user_unit_path("camera_server")
    launcher = cli._autostart_script_path("camera_server")
    wants_dir = unit.parent / "default.target.wants"
    wants_dir.mkdir(parents=True, exist_ok=True)
    # Simulate 0-byte corrupted files after sudden Raspberry Pi power-off + wants file
    unit.write_text("", encoding="utf-8")
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text("", encoding="utf-8")
    (wants_dir / unit.name).write_text("stale", encoding="utf-8")

    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    assert cli._is_autostart_enabled("camera_server") is False

    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[:3] == ["systemctl", "--user", "is-enabled"]:
            return argparse.Namespace(returncode=0, stdout="enabled\n", stderr="")
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/bin/{name}" if name in ("systemctl", "loginctl") else None)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    assert cli._set_autostart("camera_server", True) is True
    assert unit.stat().st_size > 0
    assert launcher.stat().st_size > 0
    assert not (unit.parent / f".{unit.name}.tmp").exists()
    assert "ExecStart=" in unit.read_text(encoding="utf-8")
    assert cli._is_autostart_enabled("camera_server") is True


def test_file_manager_menu_alias(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "_server_menu", lambda k: called.append(k))
    cli.file_manager_menu()
    assert called == ["file_manager_server"]


def test_select_menu_tty_clears_previous_menu(monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.os, "system", lambda *_: 0)
    keys = iter(["down", "enter"])
    monkeypatch.setattr(cli, "_read_key", lambda: next(keys))

    choice = cli.select_menu(["a", "b", "c"], title="Menu:")
    assert choice == "b"
    out = capsys.readouterr().out
    # 1 title row + 3 option rows = 4 rows erased cleanly before returning
    assert "\x1b[4A\r\x1b[J" in out
    assert "\x1b[?25h" in out


def test_main_cli_server_flags(monkeypatch):
    calls = []
    for key in ("camera_server", "file_manager_server", "labeler_server", "frame_publisher_server"):
        patched = dict(cli.SERVERS[key])
        patched["addr_fn"] = lambda: ("0.0.0.0", 2123)
        patched["start_fn"] = lambda background=False, kill=False, k=key, **kw: calls.append(("start", k, background, kill, kw))
        patched["stop_fn"] = lambda port, k=key: (calls.append(("stop", k, port)) or True)
        monkeypatch.setitem(cli.SERVERS, key, patched)

    monkeypatch.setattr(sys, "argv", ["hexss", "camera_server", "-b", "-k", "--port", "2500", "--profile", "p1"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["hexss", "camera_server", "--stop", "--port", "2500"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["hexss", "file_manager_server"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["hexss", "file_manager_server", "-b", "--host", "127.0.0.1", "--port", "2501"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["hexss", "file_manager_server", "-f"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["hexss", "labeler_server", "-b", "--host", "127.0.0.1", "--port", "2503"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["hexss", "frame_publisher_server", "--host", "127.0.0.1", "--port", "2504"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["hexss", "frame_publisher_server", "--stop"])
    cli.main()

    assert calls == [
        ("start", "camera_server", True, True, {"host": None, "port": 2500, "profile": "p1"}),
        ("stop", "camera_server", 2500),
        ("start", "file_manager_server", False, False, {"host": None, "port": 2123}),
        ("start", "file_manager_server", True, False, {"host": "127.0.0.1", "port": 2501}),
        ("start", "file_manager_server", False, False, {"host": None, "port": 2123}),
        ("start", "labeler_server", True, False, {"host": "127.0.0.1", "port": 2503}),
        ("start", "frame_publisher_server", False, False, {"host": "127.0.0.1", "port": 2504}),
        ("stop", "frame_publisher_server", 2123),
    ]

    # -b and -f are mutually exclusive across all servers
    for key in ("camera_server", "file_manager_server", "labeler_server", "frame_publisher_server"):
        monkeypatch.setattr(sys, "argv", ["hexss", key, "-b", "-f"])
        with pytest.raises(SystemExit):
            cli.main()


def test_start_labeler_and_frame_publisher_forward_host_port(monkeypatch):
    fg_calls = []
    bg_calls = []

    class FakeModule:
        def __init__(self, name):
            self.name = name

        def run(self, host=None, port=None):
            fg_calls.append((self.name, host, port))

    monkeypatch.setattr(cli.importlib, "import_module", lambda name: FakeModule(name))
    monkeypatch.setattr(cli, "is_port_listening", lambda *a, **kw: False)
    monkeypatch.setattr(cli, "_http_status_ok", lambda *a, **kw: False)
    monkeypatch.setattr(
        cli,
        "_spawn_background_server",
        lambda label, code, log_name, host, port, status_path: bg_calls.append((label, code, host, port)) or True,
    )

    cli._start_labeler_server(background=False, host="127.0.0.1", port=2603)
    cli._start_labeler_server(background=True, host="127.0.0.1", port=2603)
    cli._start_frame_publisher_server(background=False, host="127.0.0.1", port=2604)
    cli._start_frame_publisher_server(background=True, host="127.0.0.1", port=2604)

    assert fg_calls == [
        ("hexss.draw_app2.app", "127.0.0.1", 2603),
        ("hexss.frame_publisher.server", "127.0.0.1", 2604),
    ]
    assert bg_calls == [
        ("Labeler server", "from hexss.draw_app2.app import run; run(host='127.0.0.1', port=2603)", "127.0.0.1", 2603),
        ("Frame publisher server", "from hexss.frame_publisher.server import run; run(host='127.0.0.1', port=2604)", "127.0.0.1", 2604),
    ]


def test_spawn_background_server_sets_utf8_and_pythonpath(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "hexss_dir", tmp_path)
    monkeypatch.setattr(cli, "is_port_listening", lambda *a, **kw: True)
    captured = {}

    class FakeProc:
        returncode = None

        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(cli.subprocess, "Popen", fake_popen)
    ok = cli._spawn_background_server("Camera server", "print('hi')", "camera_server.log", "127.0.0.1", 2002, "/api/status")
    assert ok is True
    env = captured["kwargs"]["env"]
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUTF8"] == "1"
    assert str(cli.Path(hexss.__file__).resolve().parent.parent) in env["PYTHONPATH"].split(cli.os.pathsep)

