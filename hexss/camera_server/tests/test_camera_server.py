import copy
import json
import os
import threading
import time

import cv2
import pytest

from hexss.camera_server import app as app_mod
from hexss.camera_server import runtime
from hexss.camera_server.camera_manager import CameraManager
from hexss.camera_server.executor import execute_startup, get_execution_path, run_flow
from hexss.camera_server.profiles import (
    get_profile_path,
    migrate_profile,
    sanitize_profile_name,
    save_profile_file,
)
from hexss.camera_server.tests.fake_cap import FakeCap


SAMPLE_V1_GRAPH = {
    "id": "demo@0.1.0",
    "nodes": {
        "1": {
            "id": 1,
            "name": "Start",
            "data": {},
            "inputs": {},
            "outputs": {"trigger": {"connections": [{"node": 3, "input": "trigger_in", "data": {}}]}},
            "position": [0, 0],
        },
        "2": {
            "id": 2,
            "name": "Camera",
            "data": {"cam_id": 0, "cam_name": "USB2.0 HD UVC WebCam"},
            "inputs": {},
            "outputs": {
                "cam": {
                    "connections": [
                        {"node": 3, "input": "cam", "data": {}},
                        {"node": 6, "input": "cam", "data": {}},
                    ]
                }
            },
            "position": [0, 200],
        },
        "3": {
            "id": 3,
            "name": "Prop",
            "data": {"prop_name": "CAP_PROP_FRAME_WIDTH", "prop_val": 1920},
            "inputs": {
                "trigger_in": {"connections": [{"node": 1, "output": "trigger", "data": {}}]},
                "cam": {"connections": [{"node": 2, "output": "cam", "data": {}}]},
            },
            "outputs": {"trigger_out": {"connections": []}},
            "position": [300, 0],
        },
        "5": {
            "id": 5,
            "name": "Trigger",
            "data": {"trigger_name": "snap"},
            "inputs": {"trigger_in": {"connections": [{"node": 6, "output": "trigger_out", "data": {}}]}},
            "outputs": {"trigger_out": {"connections": [{"node": 6, "input": "trigger", "data": {}}]}},
            "position": [0, 400],
        },
        "6": {
            "id": 6,
            "name": "Read",
            "data": {"output_name": "img1"},
            "inputs": {
                "trigger": {"connections": [{"node": 5, "output": "trigger_out", "data": {}}]},
                "cam": {"connections": [{"node": 2, "output": "cam", "data": {}}]},
            },
            "outputs": {"trigger_out": {"connections": []}},
            "position": [300, 400],
        },
    },
}


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    profile_dir = tmp_path / "profiles"
    profile_dir.mkdir()
    monkeypatch.setattr(runtime, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(runtime, "PROFILE_DIR", profile_dir)
    monkeypatch.setattr(app_mod, "PROFILE_DIR", profile_dir)

    monkeypatch.setattr(cv2, "VideoCapture", FakeCap)
    FakeCap.races = 0

    mgr = CameraManager(event_bus=runtime.event_bus)
    monkeypatch.setattr(runtime, "cam_manager", mgr)
    monkeypatch.setattr(app_mod, "cam_manager", mgr)
    runtime.outputs.clear()
    runtime.clear_execution_logs()
    yield tmp_path, profile_dir, mgr
    for cid in list(mgr.active_caps.keys()):
        mgr.disconnect(cid)


def test_camera_manager_linux_mjpg_fresh_and_no_races(isolated_env):
    _, _, mgr = isolated_env
    mgr.os_name = "Linux"
    assert mgr.connect(0) is True
    # Idempotent connect
    assert mgr.connect(0) is True
    assert len(mgr.active_caps) == 1

    res = mgr.apply_settings(0, fourcc="MJPG", width=1920, height=1080)
    assert res["ok"] is True
    assert res["actual"]["width"] == 1920
    assert res["actual"]["height"] == 1080

    frame = mgr.read(0, fresh=True, timeout=2.0)
    assert frame is not None
    assert frame.shape[:2] == (1080, 1920)
    assert FakeCap.races == 0

    # set_prop unchanged skipped + warn on unsupported property mismatch
    skip = mgr.set_prop(0, "CAP_PROP_FRAME_WIDTH", 1920)
    assert skip["ok"] is True and skip["skipped"] is True

    bad_name = mgr.set_prop(0, "NOT_A_CAP_PROP", 1)
    assert bad_name["ok"] is False

    assert mgr.disconnect(0) is True
    assert 0 not in mgr.active_caps
    assert 0 not in mgr.threads


def test_camera_manager_warn_when_yuyv_caps_at_720p(isolated_env):
    _, _, mgr = isolated_env
    mgr.os_name = "Windows"
    assert mgr.connect(0) is True
    res = mgr.apply_settings(0, fourcc="YUYV", width=1920, height=1080)
    assert res["ok"] is False
    assert res["actual"]["width"] == 1280
    assert res["actual"]["height"] == 720
    assert len(res["mismatches"]) >= 1


def test_camera_manager_probe_restores_settings(isolated_env):
    _, _, mgr = isolated_env
    mgr.os_name = "Linux"
    assert mgr.connect(0, settings={"fourcc": "MJPG", "width": 1280, "height": 720})
    probe = mgr.probe_resolutions(0, resolutions=[(640, 480), (1920, 1080)], fourccs=["MJPG", "YUYV"])
    assert probe["ok"] is True
    supported_pairs = {
        (r["requested"]["fourcc"], r["requested"]["width"], r["requested"]["height"])
        for r in probe["results"]
        if r["supported"]
    }
    assert ("MJPG", 1920, 1080) in supported_pairs
    assert ("YUYV", 1920, 1080) not in supported_pairs

    restored_state = mgr.get_state(0)
    assert restored_state["width"] == 1280
    assert restored_state["height"] == 720
    assert restored_state["fourcc"] == "MJPG"


def test_profile_paths_thai_unicode_and_atomic_backup(isolated_env):
    _, profile_dir, _ = isolated_env
    assert os.path.basename(get_profile_path("", profile_dir)) == "default.json"
    assert os.path.dirname(get_profile_path("../../etc/passwd", profile_dir)) == str(profile_dir)
    # Thai tone marks preserved (F-09)
    assert sanitize_profile_name("กล้อง หน้า") == "กล้อง หน้า"
    assert os.path.basename(get_profile_path("กล้อง", profile_dir)) == "กล้อง.json"

    p = get_profile_path("test_prof", profile_dir)
    save_profile_file(p, {"v": 1})
    assert os.path.exists(p)
    assert not os.path.exists(f"{p}.tmp")
    assert not os.path.exists(f"{p}.bak")

    save_profile_file(p, {"v": 2})
    assert os.path.exists(f"{p}.bak")
    assert json.loads(open(f"{p}.bak", encoding="utf-8").read())["v"] == 1
    assert json.loads(open(p, encoding="utf-8").read())["v"] == 2


def test_migrate_profile_preserves_input_and_symmetry():
    original = copy.deepcopy(SAMPLE_V1_GRAPH)
    v2 = migrate_profile(original)
    # Input not mutated
    assert original == SAMPLE_V1_GRAPH
    assert v2["version"] == 2
    assert "0" in v2["cameras"]
    assert v2["cameras"]["0"]["auto_connect"] is False

    nodes = v2["flow"]["nodes"]
    assert "trigger_out" in nodes["1"]["outputs"]
    assert "trigger" not in nodes["1"]["outputs"]
    assert nodes["3"]["inputs"]["trigger_in"]["connections"][0]["output"] == "trigger_out"

    assert "trigger_in" in nodes["6"]["inputs"]
    assert "trigger" not in nodes["6"]["inputs"]
    assert nodes["5"]["outputs"]["trigger_out"]["connections"][0]["input"] == "trigger_in"
    assert nodes["5"]["data"]["repeat"] is True

    # Path equivalence before and after migration
    assert get_execution_path(SAMPLE_V1_GRAPH["nodes"], "1") == get_execution_path(nodes, "1")
    assert get_execution_path(SAMPLE_V1_GRAPH["nodes"], "5") == get_execution_path(nodes, "5")


def test_run_flow_v1_and_v2_and_error_stops(isolated_env):
    _, _, mgr = isolated_env
    mgr.os_name = "Linux"
    v2 = migrate_profile(SAMPLE_V1_GRAPH)
    steps, images, meta = run_flow(v2["flow"]["nodes"], "5", mgr, runtime.outputs)
    assert len(steps) == 1
    assert steps[0]["status"] == "ok"
    assert "img1" in images
    assert meta["img1"]["width"] == 640

    # V2 Set Resolution without Camera wire (uses cam_id directly)
    v2_nodes = {
        "10": {
            "id": 10,
            "name": "Trigger",
            "data": {"trigger_name": "hd", "run_on_startup": True},
            "inputs": {},
            "outputs": {"trigger_out": {"connections": [{"node": 11, "input": "trigger_in"}]}},
        },
        "11": {
            "id": 11,
            "name": "Set Resolution",
            "data": {"cam_id": 0, "width": 1920, "height": 1080, "fourcc": "MJPG"},
            "inputs": {"trigger_in": {"connections": [{"node": 10, "output": "trigger_out"}]}},
            "outputs": {"trigger_out": {"connections": [{"node": 12, "input": "trigger_in"}]}},
        },
        "12": {
            "id": 12,
            "name": "Read",
            "data": {"cam_id": 0, "output_name": "hd_img", "fresh": True},
            "inputs": {"trigger_in": {"connections": [{"node": 11, "output": "trigger_out"}]}},
            "outputs": {"trigger_out": {"connections": []}},
        },
    }
    steps2, images2, meta2 = run_flow(v2_nodes, "10", mgr, runtime.outputs)
    assert [s["status"] for s in steps2] == ["ok", "ok"]
    assert meta2["hd_img"]["width"] == 1920
    assert meta2["hd_img"]["height"] == 1080


def test_routes_trigger_output_export_import_and_shutdown_guard(isolated_env):
    _, profile_dir, mgr = isolated_env
    mgr.os_name = "Linux"
    save_profile_file(get_profile_path("demo", profile_dir), SAMPLE_V1_GRAPH)

    client = app_mod.app.test_client()

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert b"Camera Server Manager" in r_home.data

    # Load migrates in-memory without overwriting file
    r_get = client.get("/api/profile/demo")
    assert r_get.status_code == 200
    assert r_get.headers.get("X-Migrated-From-V1") == "1"
    assert r_get.get_json()["version"] == 2

    # Execute trigger + read full output
    r_trig = client.post("/api/execute_trigger/demo/snap")
    assert r_trig.status_code == 200
    body = r_trig.get_json()
    assert body["success"] is True
    assert body["has_error"] is False
    assert "img1" in body["images"]

    r_out = client.get("/api/output/img1")
    assert r_out.status_code == 200
    assert r_out.mimetype == "image/jpeg"

    # Missing trigger uses unified error schema
    r_missing = client.post("/api/execute_trigger/demo/nope")
    assert r_missing.status_code == 404
    err = r_missing.get_json()
    assert err["success"] is False and err["code"] == "TRIGGER_NOT_FOUND"

    # Export & Import
    r_exp = client.get("/api/profile/demo/export")
    assert r_exp.status_code == 200
    exported = json.loads(r_exp.data.decode("utf-8"))
    r_imp = client.post("/api/profile/import", json={"name": "imported_cam", "profile": exported})
    assert r_imp.status_code == 200
    assert r_imp.get_json()["profile"] == "imported_cam"

    # Shutdown blocked from non-loopback without token
    r_shut = client.post("/api/shutdown", environ_base={"REMOTE_ADDR": "192.168.1.50"})
    assert r_shut.status_code == 403
    assert r_shut.get_json()["code"] == "FORBIDDEN"


def test_video_stream_closes_on_disconnect(isolated_env):
    _, _, mgr = isolated_env
    mgr.connect(0)
    time.sleep(0.05)

    client = app_mod.app.test_client()
    resp = client.get("/api/video/0?w=320&fps=30")
    assert resp.status_code == 200
    chunk = next(resp.response)
    assert b"--frame" in chunk

    mgr.disconnect(0)
    # Generator should terminate cleanly after disconnect
    remaining = list(resp.response)
    assert isinstance(remaining, list)


def test_startup_auto_connect_and_trigger(isolated_env):
    _, profile_dir, mgr = isolated_env
    mgr.os_name = "Linux"
    v2_prof = {
        "version": 2,
        "cameras": {
            "0": {
                "device": {"index": 0, "name": "Fake", "path": ""},
                "auto_connect": True,
                "settings": {"fourcc": "MJPG", "width": 1920, "height": 1080},
                "props": {},
            }
        },
        "flow": {
            "id": "demo@0.1.0",
            "nodes": {
                "1": {
                    "id": 1,
                    "name": "Trigger",
                    "data": {"trigger_name": "boot", "run_on_startup": True},
                    "inputs": {},
                    "outputs": {"trigger_out": {"connections": [{"node": 2, "input": "trigger_in"}]}},
                },
                "2": {
                    "id": 2,
                    "name": "Read",
                    "data": {"cam_id": 0, "output_name": "boot_img", "fresh": True},
                    "inputs": {"trigger_in": {"connections": [{"node": 1, "output": "trigger_out"}]}},
                    "outputs": {"trigger_out": {"connections": []}},
                },
            },
        },
    }
    save_profile_file(get_profile_path("startup_prof", profile_dir), v2_prof)
    runs = execute_startup("startup_prof", mgr, runtime.outputs, runtime.run_lock, runtime.event_bus)
    assert len(runs) == 1
    assert runs[0]["has_error"] is False
    assert runs[0]["images_meta"]["boot_img"]["width"] == 1920
    assert runs[0]["images_meta"]["boot_img"]["height"] == 1080


def test_error_stops_flow_and_concurrent_triggers_serialized(isolated_env):
    _, profile_dir, mgr = isolated_env
    mgr.os_name = "Linux"
    nodes = {
        "1": {
            "id": 1,
            "name": "Trigger",
            "data": {"trigger_name": "errflow"},
            "inputs": {},
            "outputs": {"trigger_out": {"connections": [{"node": 2, "input": "trigger_in"}]}},
        },
        "2": {
            "id": 2,
            "name": "Prop",
            "data": {"cam_id": 0, "prop_name": "BAD_PROP", "prop_val": 1},
            "inputs": {"trigger_in": {"connections": [{"node": 1, "output": "trigger_out"}]}},
            "outputs": {"trigger_out": {"connections": [{"node": 3, "input": "trigger_in"}]}},
        },
        "3": {
            "id": 3,
            "name": "Read",
            "data": {"cam_id": 0, "output_name": "never_reached"},
            "inputs": {"trigger_in": {"connections": [{"node": 2, "output": "trigger_out"}]}},
            "outputs": {"trigger_out": {"connections": []}},
        },
    }
    steps, images, _ = run_flow(nodes, "1", mgr, runtime.outputs)
    assert len(steps) == 1
    assert steps[0]["status"] == "error"
    assert images == {}

    # Concurrent trigger calls serialized via runtime.run_lock
    delay_prof = {
        "version": 2,
        "cameras": {},
        "flow": {
            "id": "demo@0.1.0",
            "nodes": {
                "1": {
                    "id": 1,
                    "name": "Trigger",
                    "data": {"trigger_name": "par"},
                    "inputs": {},
                    "outputs": {"trigger_out": {"connections": [{"node": 2, "input": "trigger_in"}]}},
                },
                "2": {
                    "id": 2,
                    "name": "Delay",
                    "data": {"delay_ms": 50},
                    "inputs": {"trigger_in": {"connections": [{"node": 1, "output": "trigger_out"}]}},
                    "outputs": {"trigger_out": {"connections": [{"node": 3, "input": "trigger_in"}]}},
                },
                "3": {
                    "id": 3,
                    "name": "Read",
                    "data": {"cam_id": 0, "output_name": "par_img", "fresh": False},
                    "inputs": {"trigger_in": {"connections": [{"node": 2, "output": "trigger_out"}]}},
                    "outputs": {"trigger_out": {"connections": []}},
                },
            },
        },
    }
    save_profile_file(get_profile_path("par_prof", profile_dir), delay_prof)
    responses = []

    def call_once():
        c = app_mod.app.test_client()
        responses.append(c.post("/api/execute_trigger/par_prof/par").get_json())

    t1 = threading.Thread(target=call_once)
    t2 = threading.Thread(target=call_once)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert len(responses) == 2
    assert all(r["success"] and not r["has_error"] for r in responses)


def test_resolve_device_id_and_profile_crud(isolated_env):
    _, profile_dir, mgr = isolated_env
    mgr.available_cameras = [
        {"id": 0, "name": "FrontCam", "path": "/dev/v4l/by-id/front"},
        {"id": 2, "name": "SideCam", "path": "/dev/v4l/by-id/side"},
    ]
    assert mgr.resolve_device_id(0, {"index": 0, "name": "SideCam", "path": "/dev/v4l/by-id/side"}) == 2
    assert mgr.resolve_device_id(0, {"index": 0, "name": "SideCam", "path": ""}) == 2
    assert mgr.resolve_device_id(1, {"index": 1, "name": "Missing", "path": ""}) == 1

    client = app_mod.app.test_client()
    r_bad = client.post("/api/profile/p1", json={"bad": 1})
    assert r_bad.status_code == 400
    assert r_bad.get_json()["code"] == "INVALID_PROFILE"

    r_ok = client.post("/api/profile/p1", json=SAMPLE_V1_GRAPH)
    assert r_ok.status_code == 200
    assert client.post("/api/profile/p1/duplicate", json={"to": "p2"}).status_code == 200
    assert client.post("/api/profile/p2/rename", json={"to": "p3"}).status_code == 200
    assert client.delete("/api/profile/p3").status_code == 200
    assert os.path.exists(get_profile_path("p3", profile_dir) + ".bak")


def test_linux_get_available_cameras_filters_non_capture_nodes(monkeypatch):
    import hexss.camera_server.camera_manager as cm

    fake_nodes = [
        "/sys/class/video4linux/video0",
        "/sys/class/video4linux/video1",
        "/sys/class/video4linux/video2",
        "/sys/class/video4linux/video19",
        "/sys/class/video4linux/video20",
    ]
    caps_map = {
        "/dev/video0": (True, "HD video : HD video"),
        "/dev/video1": (False, "HD video : HD video"),
        "/dev/video2": (True, "Web Camera: Web Camera"),
        "/dev/video19": (False, "rpi-hevc-dec"),
        "/dev/video20": (False, "pispbe"),
    }

    def fake_glob(pattern):
        if pattern == "/dev/v4l/by-id/*":
            return []
        if pattern == "/sys/class/video4linux/video*":
            return fake_nodes
        return []

    monkeypatch.setattr(cm.glob, "glob", fake_glob)
    monkeypatch.setattr(cm, "_query_v4l2_capture", lambda p: caps_map[p])

    cams = cm.get_available_cameras("Linux")
    assert [c["id"] for c in cams] == [0, 2]
    assert cams[0]["name"] == "HD video : HD video"
    assert cams[1]["name"] == "Web Camera: Web Camera"


def test_progressive_streaming_emits_img1_before_delay_and_supports_stop(isolated_env):
    _, profile_dir, mgr = isolated_env
    mgr.os_name = "Linux"
    prof = {
        "version": 2,
        "cameras": {},
        "flow": {
            "id": "demo@0.1.0",
            "nodes": {
                "1": {
                    "id": 1,
                    "name": "Trigger",
                    "data": {"trigger_name": "seq"},
                    "inputs": {},
                    "outputs": {"trigger_out": {"connections": [{"node": 2, "input": "trigger_in"}]}},
                },
                "2": {
                    "id": 2,
                    "name": "Read",
                    "data": {"cam_id": 0, "output_name": "img1", "fresh": False},
                    "inputs": {"trigger_in": {"connections": [{"node": 1, "output": "trigger_out"}]}},
                    "outputs": {"trigger_out": {"connections": [{"node": 3, "input": "trigger_in"}]}},
                },
                "3": {
                    "id": 3,
                    "name": "Delay",
                    "data": {"delay_ms": 150},
                    "inputs": {"trigger_in": {"connections": [{"node": 2, "output": "trigger_out"}]}},
                    "outputs": {"trigger_out": {"connections": [{"node": 4, "input": "trigger_in"}]}},
                },
                "4": {
                    "id": 4,
                    "name": "Read",
                    "data": {"cam_id": 0, "output_name": "img2", "fresh": False},
                    "inputs": {"trigger_in": {"connections": [{"node": 3, "output": "trigger_out"}]}},
                    "outputs": {"trigger_out": {"connections": []}},
                },
            },
        },
    }
    save_profile_file(get_profile_path("seq_prof", profile_dir), prof)

    client = app_mod.app.test_client()
    resp = client.post("/api/execute_trigger/seq_prof/seq?stream=1&run_id=test_run_1")
    assert resp.status_code == 200
    assert resp.mimetype == "application/x-ndjson"

    events = []
    for raw in resp.response:
        for line in raw.decode("utf-8").splitlines():
            if line.strip():
                ev = json.loads(line)
                events.append(ev)
                if ev["event"] == "step_done" and ev["step"]["node_id"] == "2":
                    # img1 must already be saved in outputs before Delay starts
                    assert "img1" in runtime.outputs
                    assert "img2" not in runtime.outputs

    seq_summary = [(e["event"], e.get("node_id") or e.get("step", {}).get("node_id")) for e in events]
    assert seq_summary == [
        ("run_start", None),
        ("step_start", "2"),
        ("step_done", "2"),
        ("step_start", "3"),
        ("step_done", "3"),
        ("step_start", "4"),
        ("step_done", "4"),
        ("run_done", None),
    ]
    img1_done = next(e for e in events if e["event"] == "step_done" and e["step"]["node_id"] == "2")
    assert img1_done["output_name"] == "img1"
    assert img1_done["image"].startswith("data:image/jpeg;base64,")

    # Test cancelling mid-Delay via /api/stop_trigger/<run_id>
    prof["flow"]["nodes"]["3"]["data"]["delay_ms"] = 3000
    save_profile_file(get_profile_path("seq_prof", profile_dir), prof)

    cancel_events = []

    def run_stream():
        c = app_mod.app.test_client()
        r = c.post("/api/execute_trigger/seq_prof/seq?stream=1&run_id=cancel_run")
        for raw in r.response:
            for line in raw.decode("utf-8").splitlines():
                if line.strip():
                    cancel_events.append(json.loads(line))

    t = threading.Thread(target=run_stream)
    t.start()
    time.sleep(0.25)
    stop_res = client.post("/api/stop_trigger/cancel_run")
    assert stop_res.status_code == 200
    assert "cancel_run" in stop_res.get_json()["stopped"]
    t.join(timeout=2.0)

    final_ev = cancel_events[-1]
    assert final_ev["event"] == "run_done"
    assert final_ev["cancelled"] is True
    assert all(e.get("step", {}).get("node_id") != "4" for e in cancel_events)


def test_outputs_and_logs_persistence_endpoints(isolated_env):
    _, profile_dir, mgr = isolated_env
    mgr.os_name = "Linux"
    prof = {
        "version": 2,
        "cameras": {},
        "flow": {
            "id": "demo@0.1.0",
            "nodes": {
                "1": {
                    "id": 1,
                    "name": "Trigger",
                    "data": {"trigger_name": "snap"},
                    "inputs": {},
                    "outputs": {"trigger_out": {"connections": [{"node": 2, "input": "trigger_in"}]}},
                },
                "2": {
                    "id": 2,
                    "name": "Set Resolution",
                    "data": {"cam_id": 0, "width": 1920, "height": 1080, "fourcc": "MJPG"},
                    "inputs": {"trigger_in": {"connections": [{"node": 1, "output": "trigger_out"}]}},
                    "outputs": {"trigger_out": {"connections": [{"node": 3, "input": "trigger_in"}]}},
                },
                "3": {
                    "id": 3,
                    "name": "Read",
                    "data": {"cam_id": 0, "output_name": "img_hd", "fresh": True},
                    "inputs": {"trigger_in": {"connections": [{"node": 2, "output": "trigger_out"}]}},
                    "outputs": {"trigger_out": {"connections": []}},
                },
            },
        },
    }
    save_profile_file(get_profile_path("persist_prof", profile_dir), prof)
    client = app_mod.app.test_client()

    r = client.post("/api/execute_trigger/persist_prof/snap")
    assert r.status_code == 200

    # Outputs list & resized ?w=480 thumbnail
    outs = client.get("/api/outputs").get_json()
    assert "img_hd" in outs["outputs"]
    assert outs["outputs"]["img_hd"]["width"] == 1920

    r_thumb = client.get("/api/output/img_hd?w=320")
    assert r_thumb.status_code == 200
    assert r_thumb.mimetype == "image/jpeg"

    # Logs persisted in RAM across subsequent GET /api/logs
    logs_res = client.get("/api/logs").get_json()
    assert len(logs_res["logs"]) == 1
    assert logs_res["logs"][0]["profile"] == "persist_prof"
    assert logs_res["logs"][0]["trigger_executed"] == "snap"

    # Delete single output & clear all outputs / logs
    assert client.delete("/api/output/img_hd").status_code == 200
    assert client.get("/api/outputs").get_json()["outputs"] == {}

    assert client.post("/api/execute_trigger/persist_prof/snap").status_code == 200
    assert client.delete("/api/outputs").status_code == 200
    assert client.get("/api/outputs").get_json()["outputs"] == {}

    assert client.delete("/api/logs").status_code == 200
    assert client.get("/api/logs").get_json()["logs"] == []


def test_merge_mertens_wired_and_named_with_align(isolated_env):
    import numpy as np

    _, profile_dir, mgr = isolated_env
    mgr.os_name = "Linux"

    # Pre-populate outputs with distinct brightness frames so MergeMertens produces non-trivial output
    runtime.outputs["img1"] = {"type": "img", "value": np.full((120, 160, 3), 40, dtype=np.uint8), "time": 1.0, "width": 160, "height": 120}
    runtime.outputs["img2"] = {"type": "img", "value": np.full((120, 160, 3), 120, dtype=np.uint8), "time": 2.0, "width": 160, "height": 120}
    runtime.outputs["img3"] = {"type": "img", "value": np.full((120, 160, 3), 210, dtype=np.uint8), "time": 3.0, "width": 160, "height": 120}

    prof = {
        "version": 2,
        "cameras": {},
        "flow": {
            "id": "demo@0.1.0",
            "nodes": {
                "1": {
                    "id": 1,
                    "name": "Trigger",
                    "data": {"trigger_name": "hdr"},
                    "inputs": {},
                    "outputs": {"trigger_out": {"connections": [{"node": 5, "input": "trigger_in"}]}},
                },
                "2": {"id": 2, "name": "Read", "data": {"output_name": "img1"}, "inputs": {}, "outputs": {"img_out": {"connections": [{"node": 5, "input": "images"}]}}},
                "3": {"id": 3, "name": "Read", "data": {"output_name": "img2"}, "inputs": {}, "outputs": {"img_out": {"connections": [{"node": 5, "input": "images"}]}}},
                "5": {
                    "id": 5,
                    "name": "Merge Mertens",
                    "data": {"output_name": "merged1", "input_names": "img3", "align_images": True},
                    "inputs": {
                        "trigger_in": {"connections": [{"node": 1, "output": "trigger_out"}]},
                        "images": {"connections": [{"node": 2, "output": "img_out"}, {"node": 3, "output": "img_out"}]},
                    },
                    "outputs": {"trigger_out": {"connections": []}, "img_out": {"connections": []}},
                },
            },
        },
    }
    save_profile_file(get_profile_path("hdr_prof", profile_dir), prof)
    client = app_mod.app.test_client()

    res = client.post("/api/execute_trigger/hdr_prof/hdr")
    assert res.status_code == 200
    body = res.get_json()
    assert body["has_error"] is False
    assert body["steps"][0]["status"] == "ok"
    assert "3 imgs + align" in body["steps"][0]["message"]
    assert "merged1" in body["images"]
    assert runtime.outputs["merged1"]["value"].dtype == np.uint8
    assert runtime.outputs["merged1"]["width"] == 160

    r_jpg = client.get("/api/output/merged1")
    assert r_jpg.status_code == 200
    assert r_jpg.mimetype == "image/jpeg"

    # Error if fewer than 2 images are specified
    prof["flow"]["nodes"]["5"]["inputs"]["images"]["connections"] = []
    prof["flow"]["nodes"]["5"]["data"]["input_names"] = "img1"
    save_profile_file(get_profile_path("hdr_prof", profile_dir), prof)
    res_err = client.post("/api/execute_trigger/hdr_prof/hdr").get_json()
    assert res_err["has_error"] is True
    assert "at least 2" in res_err["steps"][0]["message"]


def test_reroute_nodes_transparent_for_trigger_camera_and_images(isolated_env):
    _, profile_dir, mgr = isolated_env
    mgr.os_name = "Linux"

    prof = {
        "version": 2,
        "cameras": {},
        "flow": {
            "id": "demo@0.1.0",
            "nodes": {
                "1": {
                    "id": 1,
                    "name": "Trigger",
                    "data": {"trigger_name": "rerouted"},
                    "inputs": {},
                    "outputs": {"trigger_out": {"connections": [{"node": 10, "input": "in"}]}},
                },
                "10": {
                    "id": 10,
                    "name": "Reroute",
                    "data": {"kind": "trigger"},
                    "inputs": {"in": {"connections": [{"node": 1, "output": "trigger_out"}]}},
                    "outputs": {"out": {"connections": [{"node": 2, "input": "trigger_in"}]}},
                },
                "20": {
                    "id": 20,
                    "name": "Camera",
                    "data": {"cam_id": 0, "cam_name": "Fake"},
                    "inputs": {},
                    "outputs": {"cam": {"connections": [{"node": 21, "input": "in"}]}},
                },
                "21": {
                    "id": 21,
                    "name": "Reroute",
                    "data": {"kind": "camera"},
                    "inputs": {"in": {"connections": [{"node": 20, "output": "cam"}]}},
                    "outputs": {
                        "out": {
                            "connections": [
                                {"node": 2, "input": "cam"},
                                {"node": 3, "input": "cam"},
                            ]
                        }
                    },
                },
                "2": {
                    "id": 2,
                    "name": "Read",
                    "data": {"output_name": "r1", "fresh": False},
                    "inputs": {
                        "trigger_in": {"connections": [{"node": 10, "output": "out"}]},
                        "cam": {"connections": [{"node": 21, "output": "out"}]},
                    },
                    "outputs": {
                        "trigger_out": {"connections": [{"node": 3, "input": "trigger_in"}]},
                        "img_out": {"connections": [{"node": 30, "input": "in"}]},
                    },
                },
                "3": {
                    "id": 3,
                    "name": "Read",
                    "data": {"output_name": "r2", "fresh": False},
                    "inputs": {
                        "trigger_in": {"connections": [{"node": 2, "output": "trigger_out"}]},
                        "cam": {"connections": [{"node": 21, "output": "out"}]},
                    },
                    "outputs": {
                        "trigger_out": {"connections": [{"node": 4, "input": "trigger_in"}]},
                        "img_out": {"connections": [{"node": 30, "input": "in"}]},
                    },
                },
                "30": {
                    "id": 30,
                    "name": "Reroute",
                    "data": {"kind": "image"},
                    "inputs": {
                        "in": {
                            "connections": [
                                {"node": 2, "output": "img_out"},
                                {"node": 3, "output": "img_out"},
                            ]
                        }
                    },
                    "outputs": {"out": {"connections": [{"node": 4, "input": "images"}]}},
                },
                "4": {
                    "id": 4,
                    "name": "Merge Mertens",
                    "data": {"output_name": "merged_rr", "input_names": "", "align_images": False},
                    "inputs": {
                        "trigger_in": {"connections": [{"node": 3, "output": "trigger_out"}]},
                        "images": {"connections": [{"node": 30, "output": "out"}]},
                    },
                    "outputs": {"trigger_out": {"connections": []}, "img_out": {"connections": []}},
                },
            },
        },
    }
    save_profile_file(get_profile_path("reroute_prof", profile_dir), prof)
    client = app_mod.app.test_client()
    res = client.post("/api/execute_trigger/reroute_prof/rerouted")
    assert res.status_code == 200
    body = res.get_json()
    assert body["has_error"] is False
    assert [s["type"] for s in body["steps"]] == ["Read", "Read", "Merge Mertens"]
    assert "merged_rr" in body["images"]
    assert "2 imgs" in body["steps"][2]["message"]


def test_crop_all_six_formats_clamping_and_flow(isolated_env):
    import numpy as np
    from hexss.camera_server.executor import compute_crop_rect

    # 1000 x 800 image
    assert compute_crop_rect("xyxy", "[100, 200, 500, 600]", 1000, 800) == (100, 200, 500, 600)
    assert compute_crop_rect("xywh", "[500, 400, 200, 100]", 1000, 800) == (400, 350, 600, 450)
    assert compute_crop_rect("x1y1wh", "10, 20, 300, 200", 1000, 800) == (10, 20, 310, 220)
    assert compute_crop_rect("xyxyn", [0.1, 0.25, 0.5, 0.75], 1000, 800) == (100, 200, 500, 600)
    # Example from user: xywhn [0.4, 0.6, 0.25, 0.25] -> cx=400, cy=480, w=250, h=200 -> (275, 380, 525, 580)
    assert compute_crop_rect("xywhn", "[0.4,0.6,0.25,0.25]", 1000, 800) == (275, 380, 525, 580)
    assert compute_crop_rect("x1y1whn", "[0.2, 0.5, 0.3, 0.25]", 1000, 800) == (200, 400, 500, 600)

    # Clamping near boundary
    assert compute_crop_rect("xywhn", "[0.05, 0.05, 0.2, 0.2]", 1000, 800) == (0, 0, 150, 120)

    # Empty/invalid crop raises ValueError
    with pytest.raises(ValueError):
        compute_crop_rect("xyxy", "[500, 500, 400, 600]", 1000, 800)

    _, profile_dir, mgr = isolated_env
    mgr.os_name = "Linux"
    runtime.outputs["src_img"] = {
        "type": "img",
        "value": np.zeros((800, 1000, 3), dtype=np.uint8),
        "time": 1.0,
        "width": 1000,
        "height": 800,
    }
    prof = {
        "version": 2,
        "cameras": {},
        "flow": {
            "id": "demo@0.1.0",
            "nodes": {
                "1": {
                    "id": 1,
                    "name": "Trigger",
                    "data": {"trigger_name": "crop_test"},
                    "inputs": {},
                    "outputs": {"trigger_out": {"connections": [{"node": 2, "input": "trigger_in"}]}},
                },
                "2": {
                    "id": 2,
                    "name": "Crop",
                    "data": {
                        "output_name": "crop1",
                        "input_name": "src_img",
                        "crop_format": "xywhn",
                        "crop_box": "[0.4, 0.6, 0.25, 0.25]",
                    },
                    "inputs": {"trigger_in": {"connections": [{"node": 1, "output": "trigger_out"}]}, "img_in": {"connections": []}},
                    "outputs": {"trigger_out": {"connections": []}, "img_out": {"connections": []}},
                },
            },
        },
    }
    save_profile_file(get_profile_path("crop_prof", profile_dir), prof)
    client = app_mod.app.test_client()
    res = client.post("/api/execute_trigger/crop_prof/crop_test")
    assert res.status_code == 200
    body = res.get_json()
    assert body["has_error"] is False
    assert body["images_meta"]["crop1"]["width"] == 250
    assert body["images_meta"]["crop1"]["height"] == 200
    r_out = client.get("/api/output/crop1")
    assert r_out.status_code == 200 and r_out.mimetype == "image/jpeg"


def test_multi_trigger_in_and_chained_trigger(isolated_env):
    _, profile_dir, mgr = isolated_env
    mgr.os_name = "Linux"
    prof = {
        "version": 2,
        "cameras": {},
        "flow": {
            "id": "demo@0.1.0",
            "nodes": {
                "1": {
                    "id": 1,
                    "name": "Trigger",
                    "data": {"trigger_name": "trig_a", "repeat": False},
                    "inputs": {"trigger_in": {"connections": []}},
                    "outputs": {"trigger_out": {"connections": [{"node": 3, "input": "trigger_in"}]}},
                },
                "2": {
                    "id": 2,
                    "name": "Trigger",
                    "data": {"trigger_name": "trig_b", "repeat": False},
                    "inputs": {"trigger_in": {"connections": []}},
                    "outputs": {"trigger_out": {"connections": [{"node": 3, "input": "trigger_in"}]}},
                },
                "3": {
                    "id": 3,
                    "name": "Trigger",
                    "data": {"trigger_name": "trig_c", "repeat": False},
                    "inputs": {
                        "trigger_in": {
                            "connections": [
                                {"node": 1, "output": "trigger_out"},
                                {"node": 2, "output": "trigger_out"},
                            ]
                        }
                    },
                    "outputs": {"trigger_out": {"connections": [{"node": 4, "input": "trigger_in"}]}},
                },
                "4": {
                    "id": 4,
                    "name": "Read",
                    "data": {"cam_id": 0, "output_name": "shared_img", "fresh": True},
                    "inputs": {"trigger_in": {"connections": [{"node": 3, "output": "trigger_out"}]}},
                    "outputs": {"trigger_out": {"connections": []}},
                },
            },
        },
    }
    migrated = migrate_profile(prof)
    assert migrated["flow"]["nodes"]["3"]["data"]["repeat"] is False
    assert get_execution_path(migrated["flow"]["nodes"], "1") == ["3", "4"]
    assert get_execution_path(migrated["flow"]["nodes"], "2") == ["3", "4"]
    assert get_execution_path(migrated["flow"]["nodes"], "3") == ["4"]

    save_profile_file(get_profile_path("chain_prof", profile_dir), prof)
    client = app_mod.app.test_client()
    for tname in ("trig_a", "trig_b", "trig_c"):
        res = client.post(f"/api/execute_trigger/chain_prof/{tname}")
        assert res.status_code == 200
        body = res.get_json()
        assert body["has_error"] is False
        assert "shared_img" in body["images"]


