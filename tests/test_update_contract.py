"""U：单一完整包更新路线的静态契约（Rust ↔ NSIS ↔ 前端 ↔ CI 三处成对存在）。"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8-sig")


def test_rust_passes_silent_and_relaunch_args() -> None:
    updater = read("desktop/src-tauri/src/updater.rs")
    assert 'vec!["/S", "/RELAUNCH"]' in updater
    assert 'const ASSET_TEMPLATE: &str = "DocScan-Swift-Setup-v{version}.exe";' in updater
    assert "update-installing" in updater
    assert "SHA256SUMS" in updater


def test_no_second_update_route_or_delta_fallback() -> None:
    cargo = read("desktop/src-tauri/Cargo.toml")
    updater = read("desktop/src-tauri/src/updater.rs")
    assert "tauri-plugin-updater" not in cargo
    assert "shell-update" not in updater
    asset_line = next(line for line in updater.splitlines() if "ASSET_TEMPLATE" in line)
    assert ".zip" not in asset_line
    assert "fallback" not in asset_line.lower()


def test_nsis_detects_relaunch_and_execs_app() -> None:
    nsi = read("scripts/installer/setup.nsi")
    assert '/RELAUNCH' in nsi
    assert "$CMDLINE" in nsi
    assert 'Exec \'"$INSTDIR\\${APP_EXE}"\'' in nsi
    assert "${StrStrAdv}" in nsi
    assert "WriteUninstaller" in nsi


def test_frontend_and_tauri_commands_are_wired() -> None:
    bridge = read("desktop/src/desktop-bridge.js")
    html = read("desktop/src/index.html")
    main_rs = read("desktop/src-tauri/src/main.rs")
    capabilities = read("desktop/src-tauri/capabilities/main.json")
    assert 'listen("update-installing"' in bridge
    assert 'check_update' in main_rs
    assert 'download_and_install' in main_rs
    assert '"allow-check-update"' in capabilities
    assert '"allow-download-and-install"' in capabilities
    assert 'bridge.invoke("check_update")' in html
    assert 'bridge.invoke("download_and_install", { info: updateInfo })' in html


def test_ci_workflow_uses_full_installer_and_app_pid() -> None:
    workflow = read(".github/workflows/verify-relaunch.yml")
    assert "DocScan-Swift-Setup-v$ver.exe" in workflow
    assert "SHA256SUMS" in workflow
    assert "'/S','/RELAUNCH'" in workflow
    assert "$appPid" in workflow
    assert "$pid =" not in workflow
