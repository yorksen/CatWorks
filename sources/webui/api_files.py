"""webui.api_files — Raw 原始文件路由：列表 / 预览 / 上传 / 批量删除。"""

import json
import mimetypes
import re

from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from sources.docproc import doc_deleter
from sources.docproc import doc_rebuilder
from sources.imggen import image_io

from .assets import _index_status_map
from .sessions import is_session_ext_key_referenced
from .multipart import parse_multipart_files
from .uploads import (UPLOAD_EXTENSIONS,
                      delete_session_ext_file,
                      load_session_ext_by_name, load_session_ext_file,
                      load_session_ext_image,
                      safe_print, sanitize_upload_name_for_os)


class FilesApiMixin:
    def _route_get_files(self, path):
        """GET /api/raw_files | /api/raw_file/content（文档查看）"""
        if path == "/api/raw_files":
            files = doc_deleter.list_raw_files()
            # 附带每个文件的字节大小，供前端附件卡片显示「类型 · 大小」元信息
            sizes = {}
            for n in files:
                try:
                    sizes[n] = (doc_rebuilder.RAW_DIR / n).stat().st_size
                except OSError:
                    pass
            self._send_json({"files": files, "count": len(files),
                             "sizes": sizes,
                             "indexed": _index_status_map(files)})
        elif path == "/api/session_ext_file":
            # 会话外部临时附件回读（跨启动）：优先按 sid+key 精确取解析文本，
            # 供双击气泡/输入框附件卡片预览与重新引用；
            # 无 key（修复前产生的历史引用卡片）时用 name 兜底扫描：
            # 唯一匹配或同名多份（取最新修改的那一份，不再硬 409）都正常返回；无匹配 404
            qs = parse_qs(urlparse(self.path).query)
            sid = unquote(qs.get("sid", [""])[0])
            key = unquote(qs.get("key", [""])[0])
            name = unquote(qs.get("name", [""])[0])
            text = load_session_ext_file(sid, key) if key else None
            matched_key = key if text is not None else ""
            ambiguous = False
            if text is None and name:
                text, matched_key, ambiguous = load_session_ext_by_name(sid, name)
            if text is None:
                self._send_json({"error": "文件不存在或已过期"}, 404)
                return True
            self._send_json({"ok": True, "name": matched_key or key, "text": text,
                             "ambiguous": ambiguous})
        elif path == "/api/session_ext_image":
            # 外部参考图片回读（跨启动）：直接输出图片字节，MIME 按真实魔数决定
            qs = parse_qs(urlparse(self.path).query)
            sid = unquote(qs.get("sid", [""])[0])
            key = unquote(qs.get("key", [""])[0])
            p = load_session_ext_image(sid, key)
            if p is None:
                self._send_json({"error": "图片不存在或已过期"}, 404)
                return True
            try:
                data = p.read_bytes()
            except OSError:
                self._send_json({"error": "图片读取失败"}, 404)
                return True
            self.send_response(200)
            self.send_header("Content-Type", image_io.image_mime(image_io.sniff_image(data)))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=3600")
            self.end_headers()
            self.wfile.write(data)
        elif path == "/api/raw_file/content":
            # 文档查看。两种来源：
            #  - src=1（召回文档双击）：文件名是 .doc/.docx/.pdf 转换分页后入向量库的
            #    source md（如「必玩项目_page_001.md」），直接在 SOURCE_DIR 读取；
            #  - 默认（知识库文件列表双击）：.md 显示 Raw 原文；.doc/.docx/.pdf 显示其
            #    转换后的分页 source md 拼接。
            qs = parse_qs(urlparse(self.path).query)
            name = unquote(qs.get("name", [""])[0])
            try:
                doc_deleter._validate_raw_name(name)
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
                return True
            if qs.get("src", [""])[0] == "1":
                src = doc_rebuilder.SOURCE_DIR / name
                if not src.is_file():
                    self._send_json({"error": f"Source 文件不存在: {name}"}, 404)
                    return True
                md = src.read_text(encoding="utf-8", errors="replace")
                md = md.replace("](../images/", "](/wiki_images/")
                self._send_json({"ok": True, "name": name, "type": "source", "md": md})
                return True
            raw = doc_rebuilder.RAW_DIR / name
            suffix = raw.suffix.lower()
            if not raw.is_file():
                # 方案 C：.doc/.docx/.pdf 分支之前也要先检查 Raw 是否存在，
                # 避免"后缀决定分支、Raw 已被删除"时还能读回 source 残留
                if suffix in doc_deleter.PAGED_SUFFIXES:
                    # source 残留不再对外暴露——让它跟 Raw 一起消失
                    self._send_json({"error": f"文件已删除: {name}"}, 404)
                    return True
                self._send_json({"error": f"Raw 文件不存在: {name}"}, 404)
                return True
            if suffix == ".md":
                self._send_json({
                    "ok": True, "name": name, "type": "md",
                    "md": raw.read_text(encoding="utf-8", errors="replace"),
                })
            elif suffix in doc_deleter.PAGED_SUFFIXES:
                # 方案 A：读 source 时持 _delete_lock，与 clear_derived / delete_raw_file
                # 用同一把锁，避免读到半删/半重建的分页
                with doc_deleter._delete_lock:
                    pages = doc_deleter._derive_source_files(name, doc_rebuilder.SOURCE_DIR)
                    if not pages:
                        self._send_json({
                            "ok": True, "name": name, "type": "docx", "md": "", "empty": True,
                        })
                        return True
                    # 按页码数字排序（文件名 page_ 前缀相同，直接字典序在补零宽度一致时也正确）
                    def _page_no(p):
                        m = re.search(r"page_(\d+)", p.name)
                        return int(m.group(1)) if m else 0
                    md = "\n\n".join(
                        p.read_text(encoding="utf-8", errors="replace")
                        for p in sorted(pages, key=_page_no)
                    )
                # 转换 md 中图片相对路径 ../images/... → 静态路由 /wiki_images/...
                md = md.replace("](../images/", "](/wiki_images/")
                self._send_json({"ok": True, "name": name, "type": "docx", "md": md})
            else:
                self._send_json({"error": f"不支持的预览类型: {suffix}"}, 400)
        else:
            return False
        return True
    def _route_post_files(self, path, body):
        """POST /api/raw_files/upload | /api/raw_files/delete_batch
        | /api/session_ext_file/unlink"""
        if path == "/api/session_ext_file/unlink":
            # 输入框外部附件点 x：仅当无任何已发送历史消息引用该 key 时删盘，
            # 保证历史气泡双击回读不受影响（引用计数＝sessions.json 消息附件）。
            # 被引用/文件缺失都返回 deleted:false，前端无需区分，静默处理即可。
            try:
                data = json.loads(body.decode("utf-8"))
                sid = str(data.get("sid", "")).strip()
                key = str(data.get("key", "")).strip()
            except Exception:
                sid = key = ""
            if not sid or not key:
                self._send_json({"ok": False, "error": "缺少 sid 或 key"}, 400)
                return True
            if is_session_ext_key_referenced(sid, key):
                self._send_json({"ok": True, "deleted": False, "reason": "referenced"})
                return True
            deleted = delete_session_ext_file(sid, key)
            self._send_json({"ok": deleted, "deleted": deleted})
            return True
        if path == "/api/raw_files/upload":
            # 浏览器真实上传（multipart/form-data），保存到 Raw 目录；
            # 支持跨网络访问（文件经 HTTP 传输，而非服务器本地拷贝）
            ctype = self.headers.get("Content-Type", "")
            if not ctype.startswith("multipart/form-data"):
                self._send_json({"ok": False, "error": "需要 multipart/form-data"}, 400)
                return True
            saved, skipped = [], []
            # 已有文件按小写名建索引（macOS APFS 默认大小写不敏感），用于冲突判断；
            # batch_seen 检查同批次内的重名
            existing = {p.name.lower() for p in doc_rebuilder.RAW_DIR.glob("*") if p.is_file()}
            batch_seen = set()
            for fname, payload in parse_multipart_files(body, ctype):
                # 只取基名防路径穿越；再按目标 OS 净化文件名——Windows 下 NTFS 非法
                # 字符（< > : " / \ | ? *）直接写盘会抛 OSError 崩溃 handler 线程，
                # 前端表现为 Failed to fetch。mac 侧为恒等返回，行为不变。
                safe = sanitize_upload_name_for_os(Path(fname).name)
                if not safe or safe.startswith(("~$", ".")):
                    skipped.append({"file": fname, "reason": "不合法的文件名"})
                    continue
                if Path(safe).suffix.lower() not in UPLOAD_EXTENSIONS:
                    skipped.append({"file": fname,
                                    "reason": "不支持的扩展名（仅 .md/.doc/.docx/.pdf）"})
                    continue
                if not payload:
                    skipped.append({"file": safe, "reason": "空文件"})
                    continue
                low = safe.lower()
                if low in existing or low in batch_seen:
                    # 冲突：跳过，不覆盖已有文件，继续处理其他文件
                    skipped.append({"file": safe, "reason": "同名文件已存在"})
                    continue
                try:
                    (doc_rebuilder.RAW_DIR / safe).write_bytes(payload)
                except OSError as e:
                    # 兜底：净化后仍写盘失败（磁盘满/权限/超长路径等）记入 skipped，
                    # 不让异常冒泡崩溃 handler 线程
                    skipped.append({"file": safe,
                                    "reason": f"写入失败：{e.strerror or e}"})
                    continue
                saved.append(safe)
                batch_seen.add(low)
                safe_print(f"[上传] {safe}（{len(payload)} 字节）")
            self._send_json({"ok": True, "saved": saved, "skipped": skipped})
        elif path == "/api/raw_files/delete_batch":
            # 批量删除选中的 Raw 文件（逐个级联清理，单文件失败不影响其余）
            # 重建进行中只放行"已处理结束"的文件（失败/停止跳过/不在本批次内）；
            # 其余返回逐文件原因，避免删除与并行重建交错产生脏数据
            try:
                data = json.loads(body.decode("utf-8"))
                files = data.get("files", [])
            except Exception:
                files = []
            results = []
            for name in files:
                resp = doc_rebuilder.delete_file(name)
                if resp["ok"]:
                    stats = resp.get("stats") or {}
                    results.append({"file": name, "ok": True, "stats": stats})
                    safe_print(f"[批量删除] {name} 完成")
                else:
                    results.append({"file": name, "ok": False, "error": resp.get("error")})
            self._send_json({
                "ok": True,
                "results": results,
                "succeeded": sum(1 for r in results if r["ok"]),
                "failed": sum(1 for r in results if not r["ok"]),
            })
        else:
            return False
        return True
    def _route_delete_files(self, path):
        """DELETE /api/raw_files/<name>：删除单个 Raw 文件（级联清理）"""
        if path.startswith("/api/raw_files/"):
            name = unquote(path[len("/api/raw_files/"):])
            resp = doc_rebuilder.delete_file(name)
            if not resp["ok"]:
                err = resp.get("error", "删除失败")
                status = 404 if "不存在" in err else 400
                self._send_json({"error": err}, status)
                return True
            stats = resp.get("stats") or {}
            safe_print(
                f"[删除] {name}：派生源文档 {len(stats.get('source_files_removed', []))} 个，"
                f"独占术语 {len(stats.get('terms_removed', []))} 个，"
                f"保留共享术语 {len(stats.get('terms_kept', []))} 个，"
                f"关联记录 {stats.get('term_document_links_removed', 0)} 条，"
                f"向量切片 {stats.get('vectors_removed', 0)} 个"
            )
            self._send_json({"ok": True, **stats})
        else:
            return False
        return True
