"""webui.api_misc — 索引重建 / 清空知识库等管理路由。"""

import contextlib
import json
import re
from io import StringIO

from sources.docproc import doc_deleter
from sources.docproc import doc_rebuilder
from sources.kb import pipeline


class MiscApiMixin:
    def _route_get_misc(self, path):
        """GET /api/rebuild/status + 其余未匹配路径 404"""
        if path == "/api/rebuild/status":
            self._send_json(doc_rebuilder.get_status())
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
