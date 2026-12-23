# 猫工坊（MaoGongFang）
# Copyright (C) 2026 yorksen, yangsu, 不屑猫
#
# 本文件依据 GNU Affero 通用公共许可证第 3 版（AGPL-3.0）发布：
# 可自由使用、修改与再分发，但衍生作品须同样以 AGPL-3.0 开放对应源码；
# 若通过网络向用户提供服务，须向这些用户提供完整对应源码。
# 商业闭源使用需另行取得商业许可，详见项目根目录 COMMERCIAL-LICENSE.md。
#
# 作者：yorksen, yangsu, 不屑猫
# 日期：2026-12-23
# SPDX-License-Identifier: AGPL-3.0-only
"""launcher 原生目录上传的单元用例。

Windows 桌面端「上传目录」改由原生目录选择框 + 原生侧 multipart 投递实现，
规避 WebView2 对 webkitdirectory 强制的「是否将 N 个文件上传到此站点」确认框；
macOS 与浏览器端保持原有 webkitdirectory 实现。
覆盖 specs/done/知识库文件管理.md 与 specs/done/会话资产管理.md 的对应验收标准。
"""

from sources.entry import launcher
from sources.webui.multipart import parse_multipart


def test_iter_dir_files_skips_hidden_and_temp(tmp_path):
    root = tmp_path / "资料"
    (root / "sub").mkdir(parents=True)
    (root / ".hidden").write_text("x", encoding="utf-8")
    (root / "~$临时.docx").write_text("x", encoding="utf-8")
    (root / "a.pdf").write_text("x", encoding="utf-8")
    (root / "sub" / "b.md").write_text("x", encoding="utf-8")
    (root / "sub" / "c.exe").write_text("x", encoding="utf-8")

    rels = [rel for rel, _ in
            launcher.iter_dir_upload_files(root, launcher._KB_UPLOAD_SUFFIXES)]
    # 相对路径带所选目录名前缀（对齐 webkitRelativePath），跳过隐藏/临时/不支持类型
    assert rels == ["资料/a.pdf", "资料/sub/b.md"]


def test_iter_dir_files_without_suffix_filter(tmp_path):
    root = tmp_path / "任意"
    root.mkdir()
    (root / "a.exe").write_text("x", encoding="utf-8")
    (root / "b.md").write_text("x", encoding="utf-8")

    rels = [rel for rel, _ in launcher.iter_dir_upload_files(root)]
    assert rels == ["任意/a.exe", "任意/b.md"]


def test_iter_dir_dirs_includes_root_and_empty_children(tmp_path):
    """目录清单包含所选目录本身与空子目录（跳过隐藏目录），供空目录上传使用。"""
    root = tmp_path / "资料"
    (root / "空目录" / "空子目录").mkdir(parents=True)
    (root / ".hidden").mkdir()
    (root / "有文件").mkdir()
    (root / "有文件" / "a.md").write_text("x", encoding="utf-8")

    dirs = list(launcher.iter_dir_upload_dirs(root))
    assert dirs == ["资料", "资料/有文件", "资料/空目录", "资料/空目录/空子目录"]


def test_build_multipart_roundtrip():
    body, ctype = launcher.build_multipart(
        {"target_dir": "子目录", "enhance": "true"},
        [("files", "资料/a.md", b"hello"), ("files", "资料/中文.md", b"world")])
    assert ctype.startswith("multipart/form-data; boundary=")

    files, fields = parse_multipart(body, ctype)
    assert fields == {"target_dir": "子目录", "enhance": "true"}
    assert files == [("资料/a.md", b"hello"), ("资料/中文.md", b"world")]
