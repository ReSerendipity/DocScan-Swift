from __future__ import annotations

import json
import re
from pathlib import Path

from docscan_swift import __version__

ROOT = Path(__file__).resolve().parent.parent


def _json_version(path: Path) -> str:
    return json.loads(path.read_text(encoding="utf-8"))["version"]


def _cargo_version(path: Path) -> str:
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', path.read_text(encoding="utf-8"))
    assert match is not None, f"Cargo.toml 缺少 version：{path}"
    return match.group(1)


def test_desktop_version_triplet_matches_package_version():
    package_json = ROOT / "desktop" / "package.json"
    tauri_conf = ROOT / "desktop" / "src-tauri" / "tauri.conf.json"
    cargo_toml = ROOT / "desktop" / "src-tauri" / "Cargo.toml"
    for path in (package_json, tauri_conf, cargo_toml):
        assert path.is_file(), f"缺少桌面壳版本文件：{path}"

    assert _json_version(package_json) == __version__
    assert _json_version(tauri_conf) == __version__
    assert _cargo_version(cargo_toml) == __version__


def test_desktop_manifest_and_capabilities_cover_all_commands():
    main_rs = (ROOT / "desktop" / "src-tauri" / "src" / "main.rs").read_text(encoding="utf-8")
    build_rs = (ROOT / "desktop" / "src-tauri" / "build.rs").read_text(encoding="utf-8")
    capabilities = json.loads(
        (ROOT / "desktop" / "src-tauri" / "capabilities" / "main.json").read_text(encoding="utf-8")
    )

    commands = re.findall(r"#\[tauri::command\]\s*\nfn\s+(\w+)", main_rs)
    assert commands, "main.rs 未声明任何 tauri 命令"
    for command in commands:
        assert f'"{command}"' in build_rs, f"build.rs AppManifest 缺少命令：{command}"
        assert f"allow-{command.replace('_', '-')}" in capabilities["permissions"], (
            f"capabilities 缺少 allow-{command.replace('_', '-')}"
        )


def test_desktop_frontend_assets_exist():
    assert (ROOT / "desktop" / "src" / "index.html").is_file()
    assert (ROOT / "desktop" / "src" / "desktop-bridge.js").is_file()
    assert (ROOT / "desktop" / "src-tauri" / "icons" / "icon.ico").is_file()


def test_desktop_notready_banner_and_guide_are_wired():
    bridge = (ROOT / "desktop" / "src" / "desktop-bridge.js").read_text(encoding="utf-8")
    for needle in ("NOT_READY · 模型未就绪", "/api/models", "open_model_guide", "open_models_dir"):
        assert needle in bridge, f"desktop-bridge.js 缺少 {needle}"

    index = (ROOT / "desktop" / "src" / "index.html").read_text(encoding="utf-8")
    for element in ('id="openGuide"', 'id="openModels"', 'id="retry"', 'id="modelChips"'):
        assert element in index, f"加载页缺少 {element}"

