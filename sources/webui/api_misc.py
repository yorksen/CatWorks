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
"""webui.api_misc — 索引重建 / 清空知识库 / 系统 reveal 等管理路由。"""

import contextlib
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from io import StringIO
from urllib.parse import parse_qs, urlparse

from sources.core.asset_paths import session_temp_root
from sources.docproc import doc_deleter
from sources.docproc import doc_rebuilder
from sources.imggen import progress as image_progress
from sources.kb import pipeline
from sources.video import progress

from .assets import _assets_root, _safe_assets_path
from .sessions import session_exists


class MiscApiMixin:
    def _route_get_misc(self, path):
        """GET /api/rebuild/status + 其余未匹配路径 404"""
        if path == "/api/rebuild/status":
            self._send_json(doc_rebuilder.get_status())
        elif path == "/api/video/progress":
            # 视频进度：按 key（缺省为 sid）读取进程内注册表；无任务返回 {"active": false}
            # 资产面板合并用 "<sid>#assets" 独立命名空间，避免覆盖聊天里正在跑的
            # 生成/调色/截取任务
            qs = parse_qs(urlparse(self.path).query)
            key = qs.get("key", [""])[0] or qs.get("sid", [""])[0]
            self._send_json(progress.snapshot(key))
        elif path == "/api/image/progress":
            # 图像生成进度：与视频注册表隔离（key 为 <sid>#image）
            sid = parse_qs(urlparse(self.path).query).get("sid", [""])[0]
            self._send_json(image_progress.snapshot(sid))
        else:
            self.send_response(404)
            self.end_headers()
        return True
    def _route_post_misc(self, path, body):
        """POST /api/rebuild | /api/rebuild/stop | /api/knowledge_base/clean + 404"""
        if path == "/api/rebuild":
            try:
                data = json.loads(body.decode("utf-8"))
                files = data.get("files", [])
            except Exception:
                files = []
            try:
                ok, msg = doc_rebuilder.start_rebuild(files)
            except Exception as e:
                print(f"[重建] start_rebuild 异常：{type(e).__name__}: {e}", flush=True)
                import traceback
                traceback.print_exc()
                ok, msg = False, f"启动重建失败：{type(e).__name__}"
            print(f"[重建] {msg}")
            self._send_json({"ok": ok, "message": msg}, 200 if ok else 409)
        elif path == "/api/rebuild/stop":
            try:
                data = json.loads(body.decode("utf-8"))
                files = data.get("files")  # None / [] / [name, ...]
            except Exception:
                files = None
            try:
                resp = doc_rebuilder.request_stop(files)
            except Exception as e:
                # 停止请求本身不应抛异常；万一抛了也要返回 JSON 而非断开连接
                # （否则前端 fetch 会收到 "Failed to fetch"）
                print(f"[重建] request_stop 异常：{type(e).__name__}: {e}", flush=True)
                import traceback
                traceback.print_exc()
                resp = {"stopped": [], "not_found": []}
            stopped = resp.get("stopped", [])
            if stopped:
                print(f"[重建] 收到停止请求，目标: {stopped}")
            self._send_json({"ok": True, "stopped": stopped,
                             "not_found": resp.get("not_found", [])})
        elif path == "/api/system/reveal":
            self._handle_system_reveal(body)
        elif path == "/api/system/open_session_dir":
            self._handle_open_session_dir(body)
        elif path == "/api/knowledge_base/clean":
            # 清空知识库：进程内调用 pipeline.clean_wiki，删除 Raw 之外的全部派生产物
            # （source/entity/concept md、index.md、SQLite 索引、FAISS 向量库、
            # Word 解析图片与临时文件）。二次确认由前端弹框完成，assume_yes 免交互。
            # 采用进程内调用而非子进程：打包后 sys.executable 是 app 本体、
            # pipeline.py 也不是松散脚本文件，子进程方式无法工作。
            # 重建进行中拒绝：避免清理与并行重建交错产生脏数据
            if doc_rebuilder.get_status()["running_count"] > 0:
                self._send_json(
                    {"ok": False, "error": "重建任务进行中，请等待完成或先停止"}, 409)
                return True
            try:
                # 与删除/重建阶段B互斥，保证跨存储状态一致；
                # 捕获 clean_wiki 的 stdout 以解析删除文件数
                buf = StringIO()
                with doc_deleter._delete_lock, contextlib.redirect_stdout(buf):
                    ok = pipeline.clean_wiki(assume_yes=True)
                output = buf.getvalue()
            except Exception as e:
                print(f"[清空知识库] clean_wiki 异常：{type(e).__name__}: {e}")
                self._send_json(
                    {"ok": False, "error": f"清理失败：{type(e).__name__}: {e}"}, 500)
                return True
            if not ok:
                self._send_json({"ok": False, "error": "清理未完成"}, 500)
                return True
            m = re.search(r"已删除\s*(\d+)\s*个文件", output)
            deleted = int(m.group(1)) if m else 0
            # 失效问答进程内缓存的旧向量库/BM25，下一次请求重新从磁盘加载
            doc_deleter._invalidate_runtime_caches()
            print(f"[清空知识库] 完成，删除 {deleted} 个文件（Raw 目录保留）")
            self._send_json({
                "ok": True,
                "deleted": deleted,
                "message": f"已清空知识库，删除 {deleted} 个文件（Raw 原始文件保留）",
            })
        else:
            self.send_response(404)
            self.end_headers()

    def _handle_system_reveal(self, body):
        """POST /api/system/reveal — 在系统文件管理器中 reveal 选中的资产路径。

        解析会话 ID + 相对路径列表 → 路径安全校验 → 按父目录分组去重 →
        按平台调用系统 reveal 命令（macOS open -R / Windows explorer /select,）。
        前端仅在 pywebview 封装环境下展示此入口；后端不做环境检测，路径安全
        已由 _safe_assets_path 严格兜住。
        """
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            self._send_json({"ok": False, "error": "请求体格式错误"}, 400)
            return

        sid = data.get("sid", "")
        paths = data.get("paths", [])

        if not sid or not isinstance(paths, list) or not paths:
            self._send_json({"ok": False, "error": "参数不完整"}, 400)
            return

        root = _assets_root(sid)
        if root is None:
            self._send_json({"ok": False, "error": "会话不存在"}, 404)
            return

        # 1. 路径安全校验 + 存在性校验 + 去重
        valid = set()
        for rel in paths:
            if not isinstance(rel, str):
                continue
            # 空字符串 "" 代表根目录，允许 reveal；非空但纯空白则跳过
            if rel != "" and not rel.strip():
                continue
            resolved = _safe_assets_path(root, rel)
            if resolved is None:
                continue  # 越界或非法路径，静默跳过
            if not resolved.exists():
                continue  # 不存在，静默跳过
            valid.add(resolved.resolve())

        if not valid:
            self._send_json({"ok": False, "error": "无有效路径"}, 400)
            return

        # 2. 按父目录分组（Path.parent，root 下的项目录即 root 本身）
        grouped: dict[str, list] = defaultdict(list)
        for abs_path in valid:
            parent_key = str(abs_path.parent)
            grouped[parent_key].append(abs_path)

        # 每组内排序，保证 Windows 下 /select, 选中的是组内首个（文件名序）
        for parent_key in grouped:
            grouped[parent_key].sort(key=lambda p: str(p))

        # 3. 按平台调用系统命令
        try:
            if sys.platform == "darwin":
                self._reveal_macos(grouped)
            elif sys.platform.startswith("win"):
                self._reveal_windows(grouped)
            else:
                self._send_json({"ok": False, "error": "当前平台不支持"}, 400)
                return
        except Exception as e:
            self._send_json({"ok": False, "error": f"reveal 命令执行失败：{type(e).__name__}: {e}"}, 500)
            return

        self._send_json({"ok": True, "groups": len(grouped)})

    def _handle_open_session_dir(self, body):
        """POST /api/system/open_session_dir — 用系统文件管理器打开会话临时目录。

        目录固定为 Workspace/SessionFiles/<sid>（session_temp_root 自动创建）；
        macOS 用 open 打开目录本身，Windows 用 explorer 打开目录。
        前端仅在 pywebview 封装环境下展示入口，后端仍校验会话存在性。
        """
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            self._send_json({"ok": False, "error": "请求体格式错误"}, 400)
            return

        sid = str(data.get("sid") or "").strip()
        if not sid:
            self._send_json({"ok": False, "error": "参数不完整"}, 400)
            return
        if not session_exists(sid):
            self._send_json({"ok": False, "error": "会话不存在"}, 404)
            return

        root, err = session_temp_root(sid)
        if root is None:
            self._send_json({"ok": False, "error": err or "临时目录不可用"}, 400)
            return

        try:
            if sys.platform == "darwin":
                subprocess.run(["open", str(root)], check=False)
            elif sys.platform.startswith("win"):
                # explorer 需要 shell=True（与 reveal 的处理保持一致）
                subprocess.run(["explorer", str(root)], check=False, shell=True)
            else:
                self._send_json({"ok": False, "error": "当前平台不支持"}, 400)
                return
        except Exception as e:
            self._send_json(
                {"ok": False, "error": f"打开目录失败：{type(e).__name__}: {e}"}, 500)
            return

        self._send_json({"ok": True})

    @staticmethod
    def _reveal_macos(grouped: dict[str, list]) -> None:
        """macOS：open -R，同一父目录内多目标 Finder 同时高亮选中。"""
        for _parent_str, children in grouped.items():
            subprocess.run(
                ["open", "-R"] + [str(c) for c in children],
                check=False,
            )

    @staticmethod
    def _reveal_windows(grouped: dict[str, list]) -> None:
        """Windows：explorer /select,<path>，同一父目录只开一次窗口，组内仅首个高亮。"""
        for _parent_str, children in grouped.items():
            subprocess.run(
                ["explorer", "/select," + str(children[0])],
                check=False,
                shell=True,  # Windows 下 explorer 需 shell=True 或 win32api
            )
