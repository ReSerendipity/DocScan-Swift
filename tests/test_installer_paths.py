"""安装器 PATH 增删算法的等价语言模拟（Windows 工具禁止直接调 cmd.exe）。

与 scripts/installer/setup.nsi 的 AddToUserPath / un.RemoveFromUserPath 一一对应：
- 追加前用大小写不敏感的 StrStrAdv 判定条目已存在；
- 追加时处理空值与尾部分隔符；
- 卸载时按 ";entry" / "entry;" / "entry" 精确清理并折叠重复分号。
"""

from __future__ import annotations

ENTRY = r"C:\Users\Doro\AppData\Local\Programs\DocScan-Swift"


def add_to_user_path(path: str, entry: str = ENTRY) -> str:
    if entry.casefold() in path.casefold():
        return path
    if not path:
        return entry
    return path + ("" if path.endswith(";") else ";") + entry


def remove_from_user_path(path: str, entry: str = ENTRY) -> str:
    if entry.casefold() not in path.casefold():
        return path
    parts = [part for part in path.split(";") if part.casefold() != entry.casefold()]
    cleaned = ";".join(parts)
    while ";;" in cleaned:
        cleaned = cleaned.replace(";;", ";")
    return cleaned.strip(";")


def test_append_to_empty_path() -> None:
    assert add_to_user_path("") == ENTRY


def test_append_without_trailing_separator() -> None:
    assert add_to_user_path(r"C:\Tools") == r"C:\Tools;" + ENTRY


def test_append_with_trailing_separator() -> None:
    assert add_to_user_path(r"C:\Tools;") == r"C:\Tools;" + ENTRY


def test_duplicate_append_is_idempotent() -> None:
    once = add_to_user_path(r"C:\Tools")
    assert add_to_user_path(once) == once


def test_case_insensitive_duplicate_is_idempotent() -> None:
    lower = ENTRY.lower()
    assert add_to_user_path(r"C:\Tools;" + lower) == r"C:\Tools;" + lower


def test_uninstall_removes_middle_entry() -> None:
    path = r"C:\Tools;" + ENTRY + r";C:\Other"
    assert remove_from_user_path(path) == r"C:\Tools;C:\Other"


def test_uninstall_removes_trailing_entry_and_folds_separators() -> None:
    path = r"C:\Tools;;" + ENTRY + ";"
    assert remove_from_user_path(path) == r"C:\Tools"


def test_uninstall_absent_entry_and_empty_path_are_noops() -> None:
    assert remove_from_user_path("") == ""
    assert remove_from_user_path(r"C:\Tools;C:\Other") == r"C:\Tools;C:\Other"


def test_roundtrip_preserves_unrelated_entries_case_insensitively() -> None:
    original = r"C:\Tools;C:\Other"
    assert remove_from_user_path(add_to_user_path(original).lower()).casefold() == original.casefold()
