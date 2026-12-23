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
"""webui.assets.copy_asset_paths：资产树拖拽复制（Option/Ctrl+拖拽）规则测试。

覆盖：
- 同目录复制 → 扩展名前加「 副本」，原文件保留，内容一致；
- 再次复制 → 「 副本 2」递增；
- 跨目录复制 → 保留原名；跨目录同名冲突 → 退化为「 副本」不覆盖；
- 目录递归复制；目录名中的点不拆扩展名（v1.2 → v1.2 副本）；
- 禁止复制到自身子目录、禁止复制根目录；
- 批量复制与部分失败。
"""
from sources.webui.assets import copy_asset_paths, move_asset_paths

def _mkfile(root, rel, text="x"):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_same_dir_file_copy_adds_fuben(tmp_path):
    """同目录复制：a.md → a 副本.md，原文件保留且内容一致。"""
    root = tmp_path
    _mkfile(root, "a.md", "正文A")
    created, errors = copy_asset_paths(root, ["a.md"], "")
    assert errors == []
    assert created == ["a 副本.md"]
    assert (root / "a.md").read_text(encoding="utf-8") == "正文A"
    assert (root / "a 副本.md").read_text(encoding="utf-8") == "正文A"


def test_same_dir_copy_increments(tmp_path):
    """连续同目录复制：a 副本.md 已存在 → a 副本 2.md，再下一份 3。"""
    _mkfile(tmp_path, "a.md", "1")
    created1, e1 = copy_asset_paths(tmp_path, ["a.md"], "")
    created2, e2 = copy_asset_paths(tmp_path, ["a.md"], "")
    assert (created1, e1) == (["a 副本.md"], [])
    assert (created2, e2) == (["a 副本 2.md"], [])
    created3, e3 = copy_asset_paths(tmp_path, ["a 副本.md"], "")
    assert created3 == ["a 副本 副本.md"]
    assert e3 == []


def test_cross_dir_keeps_name(tmp_path):
    """跨目录复制：保留原名。"""
    _mkfile(tmp_path, "A/a.md", "跨目录")
    (tmp_path / "B").mkdir(exist_ok=True)
    created, errors = copy_asset_paths(tmp_path, ["A/a.md"], "B")
    assert errors == []
    assert created == ["B/a.md"]
    assert (tmp_path / "A/a.md").exists()  # 源保留
    assert (tmp_path / "B/a.md").read_text(encoding="utf-8") == "跨目录"


def test_cross_dir_name_collision_uses_fuben(tmp_path):
    """跨目录目标已有同名文件：不覆盖，退化为 b 副本.md。"""
    _mkfile(tmp_path, "A/b.md", "源版本")
    _mkfile(tmp_path, "B/b.md", "目标版本")
    created, errors = copy_asset_paths(tmp_path, ["A/b.md"], "B")
    assert errors == []
    assert created == ["B/b 副本.md"]
    assert (tmp_path / "B/b.md").read_text(encoding="utf-8") == "目标版本"
    assert (tmp_path / "B/b 副本.md").read_text(encoding="utf-8") == "源版本"


def test_copy_directory_same_dir_recursive(tmp_path):
    """同目录复制文件夹：d → d 副本，内容递归拷贝。"""
    _mkfile(tmp_path, "d/x.md", "x")
    _mkfile(tmp_path, "d/sub/y.md", "y")
    created, errors = copy_asset_paths(tmp_path, ["d"], "")
    assert errors == []
    assert created == ["d 副本"]
    assert (tmp_path / "d 副本/x.md").read_text(encoding="utf-8") == "x"
    assert (tmp_path / "d 副本/sub/y.md").read_text(encoding="utf-8") == "y"
    # 源目录完好
    assert (tmp_path / "d/x.md").exists()


def test_copy_directory_cross_dir(tmp_path):
    """跨目录复制文件夹：保留目录原名，递归拷贝。"""
    _mkfile(tmp_path, "src/x.md", "x")
    (tmp_path / "dst").mkdir()
    created, errors = copy_asset_paths(tmp_path, ["src"], "dst")
    assert errors == []
    assert created == ["dst/src"]
    assert (tmp_path / "dst/src/x.md").read_text(encoding="utf-8") == "x"


def test_dotted_directory_name_not_split(tmp_path):
    """目录名中的点不是扩展名：v1.2 → v1.2 副本（不能变成 v1 副本.2）。"""
    (tmp_path / "v1.2").mkdir()
    _mkfile(tmp_path, "v1.2/note.md", "n")
    created, errors = copy_asset_paths(tmp_path, ["v1.2"], "")
    assert errors == []
    assert created == ["v1.2 副本"]
    assert (tmp_path / "v1.2 副本/note.md").exists()


def test_file_extension_insert_before_suffix(tmp_path):
    """文件副本标识插在扩展名前；无扩展名文件直接追加。"""
    _mkfile(tmp_path, "迪士尼适合老人游玩项目.docx", "w")
    created, _ = copy_asset_paths(tmp_path, ["迪士尼适合老人游玩项目.docx"], "")
    assert created == ["迪士尼适合老人游玩项目 副本.docx"]

    _mkfile(tmp_path, "README", "r")
    created, _ = copy_asset_paths(tmp_path, ["README"], "")
    assert created == ["README 副本"]


def test_copy_dir_into_own_subtree_rejected(tmp_path):
    """禁止把目录复制到自身子目录。"""
    _mkfile(tmp_path, "d/x.md", "x")
    (tmp_path / "d/sub").mkdir(parents=True, exist_ok=True)
    created, errors = copy_asset_paths(tmp_path, ["d"], "d/sub")
    assert created == []
    assert errors and "不能复制到自身子目录" in errors[0]
    # 没有产生任何部分副本
    assert not (tmp_path / "d/sub/d").exists()


def test_copy_root_rejected(tmp_path):
    """不能复制资产根本身。"""
    _mkfile(tmp_path, "a.md", "a")
    created, errors = copy_asset_paths(tmp_path, [""], "")
    assert created == []
    assert errors and "不能复制根目录" in errors[0]


def test_missing_target_dir(tmp_path):
    """目标目录不存在：整体失败。"""
    _mkfile(tmp_path, "a.md", "a")
    created, errors = copy_asset_paths(tmp_path, ["a.md"], "不存在")
    assert created == []
    assert errors == ["目标目录不存在"]


def test_batch_copy_multi_files(tmp_path):
    """批量同目录复制多个文件，各自生成副本。"""
    _mkfile(tmp_path, "a.md", "a")
    _mkfile(tmp_path, "b.md", "b")
    created, errors = copy_asset_paths(tmp_path, ["a.md", "b.md"], "")
    assert errors == []
    assert set(created) == {"a 副本.md", "b 副本.md"}


def test_batch_partial_failure(tmp_path):
    """批量中某项不存在：其余成功，错误收集返回。"""
    _mkfile(tmp_path, "a.md", "a")
    created, errors = copy_asset_paths(tmp_path, ["a.md", "missing.md"], "")
    assert created == ["a 副本.md"]
    assert len(errors) == 1 and "missing.md" in errors[0]


# ------------------------------------------------------- move_asset_paths

def test_move_file_cross_dir(tmp_path):
    """跨目录移动：原名保留，源位置消失。"""
    _mkfile(tmp_path, "A/a.md", "m")
    (tmp_path / "B").mkdir()
    moved, errors = move_asset_paths(tmp_path, ["A/a.md"], "B")
    assert errors == []
    assert moved == ["B/a.md"]
    assert not (tmp_path / "A/a.md").exists()
    assert (tmp_path / "B/a.md").read_text(encoding="utf-8") == "m"


def test_move_file_to_root(tmp_path):
    """子目录文件移动到根目录。"""
    _mkfile(tmp_path, "A/a.md", "m")
    moved, errors = move_asset_paths(tmp_path, ["A/a.md"], "")
    assert errors == [] and moved == ["a.md"]
    assert (tmp_path / "a.md").exists()


def test_move_same_dir_rejected(tmp_path):
    """移动到文件当前所在目录：报错，文件不动。"""
    _mkfile(tmp_path, "A/a.md", "m")
    moved, errors = move_asset_paths(tmp_path, ["A/a.md"], "A")
    assert moved == []
    assert errors and "已在目标目录中" in errors[0]
    assert (tmp_path / "A/a.md").exists()


def test_move_name_collision_rejected(tmp_path):
    """目标已有同名项：拒绝，不覆盖、源保留。"""
    _mkfile(tmp_path, "A/x.md", "源")
    _mkfile(tmp_path, "B/x.md", "目标")
    moved, errors = move_asset_paths(tmp_path, ["A/x.md"], "B")
    assert moved == []
    assert errors and "目标已存在同名项" in errors[0]
    assert (tmp_path / "A/x.md").read_text(encoding="utf-8") == "源"
    assert (tmp_path / "B/x.md").read_text(encoding="utf-8") == "目标"


def test_move_directory_cross_dir(tmp_path):
    """跨目录移动文件夹（含内容）。"""
    _mkfile(tmp_path, "src/d/x.md", "x")
    (tmp_path / "dst").mkdir()
    moved, errors = move_asset_paths(tmp_path, ["src/d"], "dst")
    assert errors == [] and moved == ["dst/d"]
    assert not (tmp_path / "src/d").exists()
    assert (tmp_path / "dst/d/x.md").read_text(encoding="utf-8") == "x"


def test_move_dir_into_own_subtree_rejected(tmp_path):
    """禁止移入自身子目录。"""
    _mkfile(tmp_path, "d/x.md", "x")
    (tmp_path / "d/sub").mkdir(parents=True, exist_ok=True)
    moved, errors = move_asset_paths(tmp_path, ["d"], "d/sub")
    assert moved == []
    assert errors and "不能移入自身子目录" in errors[0]
    assert (tmp_path / "d/x.md").exists()


def test_move_root_rejected(tmp_path):
    """不能移动资产根。"""
    moved, errors = move_asset_paths(tmp_path, [""], "")
    assert moved == []
    assert errors and "不能移动根目录" in errors[0]


def test_move_missing_target_dir(tmp_path):
    _mkfile(tmp_path, "a.md", "a")
    moved, errors = move_asset_paths(tmp_path, ["a.md"], "nope")
    assert moved == [] and errors == ["目标目录不存在"]


def test_move_batch_partial(tmp_path):
    """批量移动：同名冲突项跳过，其余成功。"""
    _mkfile(tmp_path, "A/a.md", "a")
    _mkfile(tmp_path, "A/b.md", "b")
    _mkfile(tmp_path, "B/b.md", "已有")
    (tmp_path / "B").mkdir(exist_ok=True)
    moved, errors = move_asset_paths(tmp_path, ["A/a.md", "A/b.md"], "B")
    assert moved == ["B/a.md"]
    assert len(errors) == 1 and "b.md" in errors[0]


def test_move_route_still_works(route_env):
    """路由 move 分支复用助手后契约不变。"""
    root, Handler = route_env
    _mkfile(root, "A/a.md", "x")
    (root / "B").mkdir()
    import json as _json
    h = Handler()
    h.path = "/api/assets/s1/move"
    body = _json.dumps({"paths": ["A/a.md"], "target_dir": "B"}).encode("utf-8")
    assert h._route_post_assets("/api/assets/s1/move", body) is True
    obj, status = h.responses[-1]
    assert status == 200 and obj["ok"] is True and obj["moved"] == 1
    assert (root / "B/a.md").exists() and not (root / "A/a.md").exists()


# ---------------------------------------------------------- 路由契约

import json  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture()
def route_env(monkeypatch, tmp_path):
    """用最小 Handler 替身驱动 AssetsApiMixin._route_post_assets 的 copy 分支。"""
    import sources.webui.api_assets as mod

    root = tmp_path / "assets"
    root.mkdir()

    def fake_assets_root(sid):
        return root if sid == "s1" else None

    monkeypatch.setattr(mod, "_assets_root", fake_assets_root)

    class Handler(mod.AssetsApiMixin):
        def __init__(self):
            self.path = "/api/assets/s1/copy"
            self.responses = []

        def _send_json(self, obj, status=200):
            self.responses.append((obj, status))

    return root, Handler


def _post_copy(h, payload):
    body = json.dumps(payload).encode("utf-8")
    assert h._route_post_assets("/api/assets/s1/copy", body) is True
    return h.responses[-1]


def test_route_copy_ok_returns_tree_and_created(route_env):
    root, Handler = route_env
    _mkfile(root, "a.md", "hello")
    obj, status = _post_copy(Handler(), {"paths": ["a.md"], "target_dir": ""})
    assert status == 200 and obj["ok"] is True
    assert obj["copied"] == 1
    assert obj["created"] == ["a 副本.md"]
    assert obj["errors"] == []
    # tree 同时包含原文件与副本
    names = {n["name"] for n in obj["tree"]}
    assert {"a.md", "a 副本.md"} <= names


def test_route_copy_empty_paths_400(route_env):
    _root, Handler = route_env
    obj, status = _post_copy(Handler(), {"paths": [], "target_dir": ""})
    assert status == 400 and obj["ok"] is False


def test_route_copy_unknown_session_404(route_env):
    _root, Handler = route_env
    h = Handler()
    body = json.dumps({"paths": ["a.md"]}).encode("utf-8")
    h._route_post_assets("/api/assets/zzz/copy", body)
    obj, status = h.responses[-1]
    assert status == 404 and obj["ok"] is False
