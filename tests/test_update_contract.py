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


def test_install_entry_revalidates_tampered_asset_list() -> None:
    updater = read("desktop/src-tauri/src/updater.rs")
    production = updater.split("#[cfg(test)]", 1)[0]
    assert "fn validate_assets(version: &str, assets: &[UpdateAsset]) -> Result<()>" in production
    assert 'asset.url.starts_with("https://")' in production
    assert "validate_assets(&info.version, &info.assets)" in production
    assert "资产集含未知文件" in production
    assert "数据分卷断号" in production
    assert "资产集必须且只能有唯一完整安装包" in production
    assert "资产集必须且只能有唯一 {SUMS_NAME}" in production


def test_ci_workflow_uses_full_installer_and_app_pid() -> None:
    workflow = read(".github/workflows/verify-relaunch.yml")
    assert "DocScan-Swift-Setup-v$ver.exe" in workflow
    assert "SHA256SUMS" in workflow
    assert "'/S','/RELAUNCH'" in workflow
    assert "$appPid" in workflow
    assert "$pid =" not in workflow


def test_rust_resolves_full_asset_set_with_volumes_and_sums() -> None:
    updater = read("desktop/src-tauri/src/updater.rs")
    assert 'const DATA_PREFIX: &str = "DocScan-Swift-Data.7z.";' in updater
    assert "volume_number" in updater
    assert "断号" in updater
    assert "parse_sums" in updater
    assert "verify_downloads" in updater


def test_rust_downloads_all_assets_into_version_dir_with_atomic_rename() -> None:
    updater = read("desktop/src-tauri/src/updater.rs")
    assert '.join("updates")' in updater
    assert "version_dir" in updater
    assert '"updates"' in updater
    assert '.push(".part")' in updater
    assert "finalize_download" in updater
    assert "std::fs::rename" in updater
    # 大分卷不允许整体读进内存：只允许流式下载 + 读小型 SHA256SUMS 文本。
    production = updater.split("#[cfg(test)]", 1)[0]
    assert "read_to_end" not in production
    assert "std::fs::read(&" not in production
    assert "std::fs::read_to_string" in production


def test_ci_workflow_downloads_and_verifies_every_volume() -> None:
    workflow = read(".github/workflows/verify-relaunch.yml")
    assert '"DocScan-Swift-Data.7z.*"' in workflow
    assert "DocScan-Swift-Data.7z.001" in workflow
    assert "分卷断号" in workflow
    assert "Get-FileHash" in workflow
    assert "SHA256SUMS 缺少" in workflow
    assert "缺少资产" in workflow
    assert "Wait-Process -Timeout 1800" in workflow
