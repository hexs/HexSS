import asyncio
import concurrent.futures
from typing import Optional

try:
    from winrt.windows.networking.connectivity import NetworkInformation
    from winrt.windows.networking.networkoperators import (
        NetworkOperatorTetheringManager,
        TetheringOperationalState,
        TetheringOperationStatus,
        TetheringWiFiBand,
    )
    from winrt.windows.foundation.metadata import ApiInformation
except ImportError:
    import hexss

    hexss.check_packages(
        "winrt-runtime",
        "winrt-Windows.Foundation",
        "winrt-Windows.Foundation.Collections",
        "winrt-Windows.Foundation.Metadata",
        "winrt-Windows.Networking.Connectivity",
        "winrt-Windows.Networking.NetworkOperators",
        auto_install=True
    )

    from winrt.windows.networking.connectivity import NetworkInformation
    from winrt.windows.networking.networkoperators import (
        NetworkOperatorTetheringManager,
        TetheringOperationalState,
        TetheringOperationStatus,
        TetheringWiFiBand,
    )
    from winrt.windows.foundation.metadata import ApiInformation


def _norm_band(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    key = text.strip().lower()
    if key in {"2.4", "2.4ghz", "2.4 ghz", "2g", "2"}:
        return "2.4 GHz"
    if key in {"5", "5ghz", "5 ghz", "5g"}:
        return "5 GHz"
    if key in {"6", "6ghz", "6 ghz", "6g"}:
        return "6 GHz"
    if key in {"any", "any available", "auto", "automatic", "default"}:
        return "Any available"
    return "Any available"


def _validate_inputs(ssid: Optional[str], pw: Optional[str]) -> Optional[str]:
    if ssid is not None:
        ssid_bytes = ssid.encode("utf-8")
        if len(ssid_bytes) == 0 or len(ssid_bytes) > 32:
            return "Error: SSID must be 1–32 bytes."
    if pw is not None:
        if len(pw) < 8 or len(pw) > 63:
            return "Error: passphrase must be 8–63 characters."
    return None


async def set_hotspot_async(
        enable: bool,
        ssid: Optional[str] = None,
        passphrase: Optional[str] = None,
        band: Optional[str] = None,  # "2.4 GHz" | "5 GHz" | "6 GHz" | "Any available" | "auto" | None
) -> str:
    """
    Async version: Start/stop Windows Mobile Hotspot, optionally setting SSID/passphrase/band.
    Uses PyWinRT (winrt-* packages) compatible with Python 3.14+.
    """
    msg = _validate_inputs(ssid, passphrase)
    if msg:
        return msg

    profile = NetworkInformation.get_internet_connection_profile()
    if profile is None:
        # Fallback: ดึง Profile เครือข่ายอื่นในเครื่องกรณีไม่ได้ต่ออินเทอร์เน็ต (เช่น เปิด Local Hotspot)
        profiles = NetworkInformation.get_connection_profiles()
        profile = next(iter(profiles), None) if profiles else None
        if profile is None:
            return "Error: No connection profile found."

    try:
        tm = NetworkOperatorTetheringManager.create_from_connection_profile(profile)
    except Exception as e:
        return f"Error: Failed to create NetworkOperatorTetheringManager ({e})."

    if tm is None:
        return "Error: Failed to create NetworkOperatorTetheringManager."

    band_text = _norm_band(band)
    band_note = ""

    # ตรวจสอบและอัปเดตค่า Config เฉพาะเมื่อมีการเปลี่ยนแปลงจริง
    apply_cfg = False
    cfg = tm.get_current_access_point_configuration()

    if ssid is not None and cfg.ssid != ssid:
        cfg.ssid = ssid
        apply_cfg = True
    if passphrase is not None and cfg.passphrase != passphrase:
        cfg.passphrase = passphrase
        apply_cfg = True

    if band_text is not None:
        band_type_str = "Windows.Networking.NetworkOperators.TetheringWiFiBand"
        band_prop_ok = ApiInformation.is_property_present(
            "Windows.Networking.NetworkOperators.NetworkOperatorTetheringAccessPointConfiguration",
            "Band",
        )
        if band_prop_ok and ApiInformation.is_type_present(band_type_str):
            target_band = TetheringWiFiBand.AUTO
            if band_text == "2.4 GHz":
                target_band = TetheringWiFiBand.TWO_POINT_FOUR_GIGAHERTZ
                band_note = " (band=2.4 GHz)"
            elif band_text == "5 GHz":
                target_band = TetheringWiFiBand.FIVE_GIGAHERTZ
                band_note = " (band=5 GHz)"
            elif band_text == "6 GHz" and hasattr(TetheringWiFiBand, "SIX_GIGAHERTZ"):
                target_band = TetheringWiFiBand.SIX_GIGAHERTZ
                band_note = " (band=6 GHz)"
            else:
                target_band = TetheringWiFiBand.AUTO
                band_note = " (band=auto)"

            try:
                if not hasattr(tm, "is_band_supported") or tm.is_band_supported(target_band):
                    if cfg.band != target_band:
                        cfg.band = target_band
                        apply_cfg = True
                else:
                    band_note = f" (band {band_text} not supported by adapter; ignored)"
            except Exception:
                if cfg.band != target_band:
                    cfg.band = target_band
                    apply_cfg = True
        else:
            if band_text != "Any available":
                band_note = " (band not supported on this Windows build/driver; ignored)"

    if apply_cfg:
        try:
            await tm.configure_access_point_async(cfg)
        except Exception as e:
            return f"Error: Failed to configure access point ({e})."

    # รอให้พ้นสถานะกำลังสลับโหมด (IN_TRANSITION) หากมีคำสั่งก่อนหน้าค้างอยู่
    for _ in range(10):
        if tm.tethering_operational_state != TetheringOperationalState.IN_TRANSITION:
            break
        await asyncio.sleep(0.3)

    state = tm.tethering_operational_state
    if enable:
        if state == TetheringOperationalState.ON:
            cfg_note = " (config updated)" if apply_cfg else ""
            return f"Hotspot already on.{cfg_note}{band_note}"
        result = await tm.start_tethering_async()
        if result.status != TetheringOperationStatus.SUCCESS:
            err_detail = getattr(result, "additional_error_message", "")
            suffix = f" - {err_detail}" if err_detail else ""
            return f"Error: Start failed ({result.status.name}{suffix})."
        return f"Hotspot turned on.{band_note}"
    else:
        if state == TetheringOperationalState.OFF:
            cfg_note = " (config updated)" if apply_cfg else ""
            return f"Hotspot already off.{cfg_note}"
        result = await tm.stop_tethering_async()
        if result.status != TetheringOperationStatus.SUCCESS:
            err_detail = getattr(result, "additional_error_message", "")
            suffix = f" - {err_detail}" if err_detail else ""
            return f"Error: Stop failed ({result.status.name}{suffix})."
        return "Hotspot turned off."


def set_hotspot(
        enable: bool,
        ssid: Optional[str] = None,
        passphrase: Optional[str] = None,
        band: Optional[str] = None,  # "2.4 GHz" | "5 GHz" | "6 GHz" | "Any available" | "auto" | None
) -> str:
    """
    Start/stop Windows Mobile Hotspot, optionally setting SSID/passphrase/band.
    Safe to call from both synchronous scripts, Flask threads, and running asyncio event loops.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(set_hotspot_async(enable, ssid, passphrase, band))
    else:
        # ป้องกัน Deadlock กรณีถูกเรียกจากภายใน Thread ที่มี Event Loop รันอยู่แล้ว
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(
                asyncio.run, set_hotspot_async(enable, ssid, passphrase, band)
            ).result()


if __name__ == '__main__':
    print(set_hotspot(True))  # ON
    # print(set_hotspot(True, ssid="MyHotspot", passphrase="Str0ngPassw0rd!", band="2.4 GHz"))
    # print(set_hotspot(True, band="5 GHz"))
    # print(set_hotspot(False))  # OFF
