import asyncio
import concurrent.futures
import locale
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from textwrap import dedent
from xml.sax.saxutils import escape as xml_escape

WINRT_PACKAGES = (
    "winrt-runtime",
    "winrt-Windows.Foundation",
    "winrt-Windows.Foundation.Collections",
    "winrt-Windows.Devices.Radios",
    "winrt-Windows.Networking.Connectivity",
)

try:
    from winrt.windows.devices.radios import (
        Radio,
        RadioAccessStatus,
        RadioKind,
        RadioState,
    )
    from winrt.windows.networking.connectivity import (
        NetworkConnectivityLevel,
        NetworkInformation,
    )
except ImportError:
    import hexss

    hexss.check_packages(*WINRT_PACKAGES, auto_install=True)

    from winrt.windows.devices.radios import (
        Radio,
        RadioAccessStatus,
        RadioKind,
        RadioState,
    )
    from winrt.windows.networking.connectivity import (
        NetworkConnectivityLevel,
        NetworkInformation,
    )

_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_SYSTEM_ENCODING = locale.getpreferredencoding(False) or "utf-8"


def run(cmd: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess[str]:
    """Run a subprocess without flashing console windows and safely decode localized output."""
    res = subprocess.run(
        cmd,
        capture_output=True,
        shell=False,
        timeout=timeout,
        creationflags=_SUBPROCESS_FLAGS,
    )

    def _decode(raw: bytes) -> str:
        if not raw:
            return ""
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode(_SYSTEM_ENCODING, errors="replace")

    return subprocess.CompletedProcess(
        args=res.args,
        returncode=res.returncode,
        stdout=_decode(res.stdout),
        stderr=_decode(res.stderr),
    )


def _is_service_running(output: str) -> bool:
    return bool(re.search(r"\bRUNNING\b|STATE\s*:\s*(?:0x0*)?4\b", output, flags=re.I))


def start_wlan_service_if_needed(timeout_sec: float = 10.0) -> bool:
    q = run(["sc", "query", "WlanSvc"])
    if _is_service_running((q.stdout or "") + (q.stderr or "")):
        return True

    run(["sc", "start", "WlanSvc"])
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        time.sleep(0.4)
        q = run(["sc", "query", "WlanSvc"])
        if _is_service_running((q.stdout or "") + (q.stderr or "")):
            return True
    return False


def build_wlan_profile_xml(ssid: str, password: str | None = None) -> str:
    """
    Build a WLANProfile XML for netsh. If password is None/empty -> open network.
    Includes <hex> SSID encoding to support non-ASCII/Thai characters and spaces reliably.
    """
    xml_quotes = {'"': "&quot;", "'": "&apos;"}
    ssid_esc = xml_escape(ssid, xml_quotes)
    ssid_hex = ssid.encode("utf-8").hex().upper()

    if not password:
        return dedent(f"""\
            <?xml version="1.0"?>
            <WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
              <name>{ssid_esc}</name>
              <SSIDConfig>
                <SSID>
                  <hex>{ssid_hex}</hex>
                  <name>{ssid_esc}</name>
                </SSID>
              </SSIDConfig>
              <connectionType>ESS</connectionType>
              <connectionMode>auto</connectionMode>
              <MSM>
                <security>
                  <authEncryption>
                    <authentication>open</authentication>
                    <encryption>none</encryption>
                    <useOneX>false</useOneX>
                  </authEncryption>
                </security>
              </MSM>
            </WLANProfile>
        """)

    pwd_esc = xml_escape(password, xml_quotes)
    return dedent(f"""\
        <?xml version="1.0"?>
        <WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
          <name>{ssid_esc}</name>
          <SSIDConfig>
            <SSID>
              <hex>{ssid_hex}</hex>
              <name>{ssid_esc}</name>
            </SSID>
          </SSIDConfig>
          <connectionType>ESS</connectionType>
          <connectionMode>auto</connectionMode>
          <MSM>
            <security>
              <authEncryption>
                <authentication>WPA2PSK</authentication>
                <encryption>AES</encryption>
                <useOneX>false</useOneX>
              </authEncryption>
              <sharedKey>
                <keyType>passPhrase</keyType>
                <protected>false</protected>
                <keyMaterial>{pwd_esc}</keyMaterial>
              </sharedKey>
            </security>
          </MSM>
        </WLANProfile>
    """)


def profile_exists(ssid: str) -> bool:
    out = run(["netsh", "wlan", "show", "profiles"]).stdout
    return bool(re.search(rf":\s*{re.escape(ssid)}[ \t]*\r?$", out, flags=re.M))


def add_profile(ssid: str, password: str | None = None) -> bool:
    ssid_bytes = ssid.encode("utf-8")
    if not (1 <= len(ssid_bytes) <= 32):
        print("[WiFi] Invalid SSID: must be 1–32 UTF-8 bytes.")
        return False
    if password and not (8 <= len(password) <= 63):
        print("[WiFi] Invalid password: WPA2 passphrase must be 8–63 characters.")
        return False

    xml = build_wlan_profile_xml(ssid, password)
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "wlan.xml"
        p.write_text(xml, encoding="utf-8")
        res = run(["netsh", "wlan", "add", "profile", f"filename={p}", "user=current"])
        return res.returncode == 0


def is_connected_to_ssid(ssid: str) -> bool:
    """Check active Wi-Fi connection via WinRT (language-independent) with netsh fallback."""
    try:
        for prof in NetworkInformation.get_connection_profiles():
            if prof.is_wlan_connection_profile and prof.wlan_connection_profile_details:
                connected_ssid = prof.wlan_connection_profile_details.get_connected_ssid()
                if (
                    connected_ssid == ssid
                    and prof.get_network_connectivity_level() != NetworkConnectivityLevel.NONE
                ):
                    return True
    except Exception:
        pass

    ifc = run(["netsh", "wlan", "show", "interfaces"]).stdout
    for block in re.split(r"\r?\n\s*\r?\n", ifc):
        ssid_m = re.search(r"^\s*SSID\s*:\s*(.+?)[ \t]*\r?$", block, flags=re.M)
        bssid_m = re.search(r"^\s*(?:AP\s+)?BSSID\s*:\s*([0-9a-fA-F:]{17})", block, flags=re.M)
        state_bad = re.search(r":\s*(?:disconnected|ตัดการเชื่อมต่อ)", block, flags=re.I)
        if ssid_m and bssid_m and not state_bad and ssid_m.group(1) == ssid:
            return True
    return False


def connect_wifi(ssid: str, password: str | None = None, timeout_sec: float = 15.0) -> bool:
    # Skip reconnecting if already connected and no new password is being applied
    if password is None and is_connected_to_ssid(ssid):
        print(f"[WiFi] Already connected to '{ssid}'.")
        return True

    # Create profile if missing, or overwrite if password was explicitly supplied
    if password is not None or not profile_exists(ssid):
        if not add_profile(ssid, password):
            print(f"[WiFi] Failed to add/update profile for '{ssid}'.")
            return False

    res = run(["netsh", "wlan", "connect", f"name={ssid}", f"ssid={ssid}"])
    if res.returncode != 0:
        detail = (res.stdout or res.stderr).strip()
        print(f"[WiFi] netsh connect failed for '{ssid}'" + (f": {detail}" if detail else "."))
        return False

    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        time.sleep(0.5)
        if is_connected_to_ssid(ssid):
            print(f"[WiFi] Connected to '{ssid}'.")
            return True

    print(f"[WiFi] Timed out waiting to connect to '{ssid}'.")
    return False


async def _toggle_wifi_radio_async(enable: bool) -> tuple[bool, bool]:
    """
    Use Windows.Devices.Radios to set Wi-Fi radio state.
    Returns (all_succeeded, any_state_changed).
    """
    try:
        access = await Radio.request_access_async()
        if access != RadioAccessStatus.ALLOWED:
            print(f"[WiFi] Radio access denied ({access.name}).")
            return False, False
    except Exception:
        pass

    radios = await Radio.get_radios_async()
    wifi_radios = [r for r in radios if r.kind == RadioKind.WI_FI]

    if not wifi_radios:
        print("[WiFi] No Wi-Fi radio found.")
        return False, False

    target = RadioState.ON if enable else RadioState.OFF
    all_ok = True
    changed = False

    for r in wifi_radios:
        if r.state == target:
            print(f"[WiFi] '{r.name}' already {r.state.name}.")
            continue
        print(f"[WiFi] Setting '{r.name}' -> {target.name} ...")
        status = await r.set_state_async(target)
        print(f"[WiFi]   Result: {status.name}")
        if status == RadioAccessStatus.ALLOWED:
            changed = True
        else:
            all_ok = False
            print("       (If denied: check Airplane mode, hardware switch, or policies.)")

    return all_ok, changed


def _wait_wifi_interface_ready(timeout_sec: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        res = run(["netsh", "wlan", "show", "interfaces"])
        if res.returncode == 0 and "Software Off" not in res.stdout:
            return
        time.sleep(0.4)


def set_wifi(
    enable: bool,
    ssid: str | None = None,
    password: str | None = None,
    timeout_sec: float = 15.0,
) -> bool:
    """
    - enable=False: turn Wi-Fi radio OFF
    - enable=True:  turn Wi-Fi radio ON; if ssid provided, connect to it (open or WPA2-PSK)
    Returns True if the requested operation succeeded.
    """
    if enable and not start_wlan_service_if_needed():
        print("[WiFi] Warning: WlanSvc is not running (Administrator privileges may be required to start it).")

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        radio_ok, radio_changed = asyncio.run(_toggle_wifi_radio_async(enable))
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            radio_ok, radio_changed = pool.submit(
                asyncio.run, _toggle_wifi_radio_async(enable)
            ).result()

    if not radio_ok:
        return False

    if enable and ssid:
        if radio_changed:
            _wait_wifi_interface_ready()
        return connect_wifi(ssid, password, timeout_sec=timeout_sec)

    return True


if __name__ == "__main__":
    set_wifi(True)
    # set_wifi(False)
    # set_wifi(True, "SSID")
    # set_wifi(True, "SSID", "password")
