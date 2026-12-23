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
"""webui.api_files — Raw 原始文件路由：列表 / 预览 / 上传 / 批量删除。"""

import json
import mimetypes
import re

from email.utils import formatdate
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from sources.core import fs_atomic
from sources.core.fs_atomic import (atomic_write_bytes, atomic_write_text,
                                    is_disk_full)
from sources.docproc import doc_deleter
from sources.docproc import doc_rebuilder
from sources.docproc import txt_to_md
from sources.imggen import image_io
from sources.media import media_io

from .assets import _assets_root, _index_status_map, _safe_assets_path
from .sessions import (is_session_ext_key_referenced,
                       is_temp_media_key_referenced,
                       remove_messages_referencing_temp_keys)
from .multipart import parse_multipart_files
from .uploads import (UPLOAD_EXTENSIONS,
                      delete_session_ext_file,
                      encode_md_image_url,
                      load_session_ext_by_name, load_session_ext_file,
                      load_session_ext_image, load_session_ext_media,
                      load_session_ext_rel_image,
                      raw_images_dir, rewrite_md_image_refs,
                      safe_print, sanitize_upload_name_for_os,
                      scan_md_local_image_refs)


class FilesApiMixin:
    def _serve_media_file(self, p, name, download=False):
        """输出媒体文件：支持单段 Range（播放器拖动/断点续传），可选附件下载。

        非法/越界 Range 回退整文件 200；文件读取异常不抛栈，直接 404。
        """
        try:
            size = p.stat().st_size
            fh = open(p, "rb")
        except OSError:
            self._send_json({"error": "媒体读取失败"}, 404)
            return
        mime = media_io.media_mime(name)
        try:
            rng = self.headers.get("Range", "")
            start, end, partial = 0, size - 1, False
            if rng.startswith("bytes=") and "," not in rng:
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                if m:
                    a, b = m.group(1), m.group(2)
                    if a:
                        start = int(a)
                        end = min(int(b), size - 1) if b else size - 1
                    elif b:
                        # bytes=-N：末尾 N 字节
                        start = max(0, size - int(b))
                    if 0 <= start <= end < size:
                        partial = True
            length = end - start + 1
            self.send_response(206 if partial else 200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, max-age=3600")
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            if download:
                fname = Path(name).name
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename*=UTF-8''" + quote(fname, safe=""))
            self.end_headers()
            fh.seek(start)
            remain = length
            while remain > 0:
                chunk = fh.read(min(1024 * 1024, remain))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remain -= len(chunk)
        finally:
            fh.close()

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
            # download=1：按原文件下载（.txt 保留原扩展名），供临时附件另存到本地
            if qs.get("download", [""])[0] == "1":
                fname = (name or matched_key or key or "download.txt").split("/")[-1]
                self._send_download(text.encode("utf-8"), fname,
                                    "text/plain; charset=utf-8")
                return True
            self._send_json({"ok": True, "name": matched_key or key, "text": text,
                             "ambiguous": ambiguous})
        elif path == "/api/session_ext_image":
            # 外部参考图片回读（跨启动）：直接输出图片字节，MIME 按真实魔数决定。
            # key 两种形态：
            #  - 平铺（聊天粘贴图）：SessionFiles/<sid>/<key>；
            #  - 嵌套（富解析内嵌图）：images/<子目录>/<文件>，按相对路径校验后回读。
            # 兜底：SessionFiles 临时目录的图片可能已被清理，此时尝试从该会话的
            # 资产目录 images/ 子目录下查找（search_images 复制到资产目录的备份），
            # 仅对平铺 key 生效（嵌套 key 的资产备份无对应布局，直接 404）。
            qs = parse_qs(urlparse(self.path).query)
            sid = unquote(qs.get("sid", [""])[0])
            key = unquote(qs.get("key", [""])[0])
            p = load_session_ext_image(sid, key)
            if p is None and key.startswith("images/"):
                p = load_session_ext_rel_image(sid, key)
            if p is None and sid and key and not key.startswith("images/"):
                # SessionFiles 找不到 → 资产目录 images/<key> 下找备份
                try:
                    root = _assets_root(sid)
                    if root is not None:
                        cand = root / "images" / key
                        if cand.is_file() and _safe_assets_path(root, "images/" + key):
                            p = cand
                except Exception:
                    p = None
            if p is None:
                self._send_json({"error": "图片不存在或已过期"}, 404)
                return True
            # 临时图片可被外部工具/重新生成覆盖：用 mtime+size 生成 ETag 并声明
            # no-cache，客户端每次使用前复验，文件未变回 304、变了立即取新内容。
            try:
                stat = p.stat()
                data = p.read_bytes()
            except OSError:
                self._send_json({"error": "图片读取失败"}, 404)
                return True
            etag = '"%x-%x"' % (stat.st_mtime_ns, stat.st_size)
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return True
            self.send_response(200)
            self.send_header("Content-Type", image_io.image_mime(image_io.sniff_image(data)))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("ETag", etag)
            self.send_header("Last-Modified", formatdate(stat.st_mtime, usegmt=True))
            self.end_headers()
            self.wfile.write(data)
        elif path == "/api/session_ext_media":
            # 会话临时音频/视频回读：支持 Range（播放器拖动/断点续传）与下载。
            # key 两种形态：平铺附件 key，或 videos/视频-….mp4 这样的嵌套 key。
            qs = parse_qs(urlparse(self.path).query)
            sid = unquote(qs.get("sid", [""])[0])
            key = unquote(qs.get("key", [""])[0])
            download = qs.get("download", [""])[0] == "1"
            p = load_session_ext_media(sid, key)
            if p is None:
                self._send_json({"error": "音频/视频不存在或已过期"}, 404)
                return True
            self._serve_media_file(p, key, download)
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
                # 优先显示解析后的 source（含术语链接、图片描述），与 .doc/.docx/.pdf 行为一致；
                # source 不存在（未重建）时回退 Raw 原文，图片引用走 /raw_images/ 路由
                src = doc_rebuilder.SOURCE_DIR / name
                if src.is_file():
                    md = src.read_text(encoding="utf-8", errors="replace")
                    md = md.replace("](../images/", "](/wiki_images/")
                    self._send_json({
                        "ok": True, "name": name, "type": "source", "md": md,
                    })
                else:
                    md = raw.read_text(encoding="utf-8", errors="replace")
                    # Raw 内图片引用为 images/<stem>/<file>，转换为静态路由 /raw_images/<stem>/<file>
                    md = md.replace("](images/", "](/raw_images/")
                    self._send_json({
                        "ok": True, "name": name, "type": "md", "md": md,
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
    def _route_post_files(self, path, body, staged_files=None, fields=None):
        """POST /api/raw_files/upload | /api/raw_files/delete_batch
        | /api/session_ext_file/unlink"""
        if path == "/api/session_ext_file/unlink":
            # 输入框外部附件点 x：仅当无任何已发送历史消息引用该 key 时删盘，
            # 保证历史气泡双击回读不受影响（引用计数＝会话库中消息附件的引用索引）。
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
        if path == "/api/session_ext_files/delete":
            # 删除聊天气泡时清理其生成结果的临时文件（图片/视频）：
            # 先移除引用这些 key 的 assistant 持久化消息，避免重开会话出现失效卡片；
            # 再删除已无任何消息引用的文件（仍被引用的保留，返回 kept）。
            try:
                data = json.loads(body.decode("utf-8"))
                sid = str(data.get("sid", "")).strip()
                raw_keys = data.get("keys") or []
            except Exception:
                sid, raw_keys = "", []
            if not sid or not isinstance(raw_keys, list):
                self._send_json({"ok": False, "error": "缺少 sid 或 keys"}, 400)
                return True
            allowed = set(image_io.IMAGE_OUTPUT_SUFFIXES) | {".mp4", ".m4v"}
            keys = []
            for k in raw_keys[:50]:
                k = str(k or "").strip()
                if k and Path(k).suffix.lower() in allowed and k not in keys:
                    keys.append(k)
            removed = remove_messages_referencing_temp_keys(sid, keys)
            deleted, kept = [], []
            for k in keys:
                if is_temp_media_key_referenced(sid, k):
                    kept.append(k)
                    continue
                if delete_session_ext_file(sid, k):
                    deleted.append(k)
                else:
                    kept.append(k)
            self._send_json({"ok": True, "deleted": deleted,
                             "kept": kept, "removed_messages": removed})
            return True
        if path == "/api/raw_files/upload":
            # 浏览器真实上传（multipart/form-data），保存到 Raw 目录；
            # 支持跨网络访问（文件经 HTTP 传输，而非服务器本地拷贝）
            #
            # 两阶段处理：
            #   阶段一：文档（.md/.txt/.doc/.docx/.pdf）落盘到 Raw（.txt 转为 .md），图片暂存内存；
            #   阶段二：对每个已落盘的 .md 扫描本地图片引用，从同批次图片中匹配，
            #           复制到 Raw/images/<stem>/ 并改写引用；
            #   阶段三：触发重建。
            ctype = self.headers.get("Content-Type", "")
            if not ctype.startswith("multipart/form-data"):
                self._send_json({"ok": False, "error": "需要 multipart/form-data"}, 400)
                return True
            saved, skipped = [], []
            # 已保存文件 → 其上传时的相对路径（webkitRelativePath），
            # 用于按「该文档所在目录」精确匹配图片引用（多目录同时上传时
            # 避免不同目录的同名图片被基名兜底匹配串到别的文档上）
            saved_rel = {}
            # 已有文件按小写名建索引（macOS APFS 默认大小写不敏感），用于冲突判断；
            # batch_seen 检查同批次内的重名
            existing = {p.name.lower() for p in doc_rebuilder.RAW_DIR.glob("*") if p.is_file()}
            batch_seen = set()
            # 图片暂存：{相对路径(正斜杠): bytes}，同时建基名索引用于兜底匹配
            image_pool = {}
            image_basename_map = {}
            # 先分流：文档落盘，图片暂存
            if staged_files is not None:
                upload_pairs = staged_files
            else:
                upload_pairs = [(name, None, data)
                                for name, data in parse_multipart_files(body, ctype)]
            # 空间预检（尽力而为）：不足时整批拒绝，Raw 目录零改动
            need_bytes = 0
            for _fname, _staged, _inline in upload_pairs:
                if _staged is not None:
                    # 流式：_staged 是暂存路径，_inline 是文件大小(int)
                    if isinstance(_inline, int):
                        need_bytes += _inline
                    else:
                        try:
                            need_bytes += _staged.stat().st_size
                        except OSError:
                            pass
                elif _inline is not None:
                    # 非流式：_inline 是文件内容(bytes)
                    need_bytes += len(_inline)
            try:
                fs_atomic.ensure_free_space(doc_rebuilder.RAW_DIR, need_bytes)
            except fs_atomic.DiskFull as exc:
                self._send_json({
                    "ok": False, "code": "disk_full",
                    "error": f"磁盘空间不足，未上传任何文件（{exc}）"}, 507)
                return True
            for fname, staged, inline in upload_pairs:
                payload = staged.read_bytes() if staged is not None else inline
                # 统一用正斜杠，保留可能的相对路径（webkitRelativePath）
                rel = str(fname).replace("\\", "/")
                safe = sanitize_upload_name_for_os(Path(rel).name)
                if not safe or safe.startswith(("~$", ".")):
                    skipped.append({"file": fname, "reason": "不合法的文件名"})
                    continue
                suffix = Path(safe).suffix.lower()
                if suffix == ".txt":
                    # 纯文本先转换为 .md 再入库：无图片/表格，后续走 md 解译链路。
                    # 产物名带 _txt 标记（a.txt → a_txt.md），避免与已有的 a.md
                    # 同名冲突；重复上传同一份 .txt 时按同名冲突跳过（与其他格式一致）
                    if not payload:
                        skipped.append({"file": safe, "reason": "空文件"})
                        continue
                    md_name = sanitize_upload_name_for_os(Path(safe).stem + "_txt.md")
                    low = md_name.lower()
                    if low in existing or low in batch_seen:
                        skipped.append({"file": safe, "reason": "同名文件已存在"})
                        continue
                    try:
                        atomic_write_text(
                            doc_rebuilder.RAW_DIR / md_name,
                            txt_to_md.convert_txt_to_md(payload))
                    except (OSError, UnicodeError) as e:
                        reason = "磁盘空间不足" if is_disk_full(e) else f"写入失败：{e}"
                        skipped.append({"file": safe, "reason": reason})
                        continue
                    saved.append(md_name)
                    saved_rel[md_name] = rel
                    batch_seen.add(low)
                    safe_print(f"[上传] {safe} → {md_name}（{len(payload)} 字节）")
                elif suffix in UPLOAD_EXTENSIONS:
                    # 文档：落盘到 Raw
                    if not payload:
                        skipped.append({"file": safe, "reason": "空文件"})
                        continue
                    low = safe.lower()
                    if low in existing or low in batch_seen:
                        skipped.append({"file": safe, "reason": "同名文件已存在"})
                        continue
                    try:
                        atomic_write_bytes(doc_rebuilder.RAW_DIR / safe, payload)
                    except OSError as e:
                        reason = ("磁盘空间不足" if is_disk_full(e)
                                  else f"写入失败：{e.strerror or e}")
                        skipped.append({"file": safe, "reason": reason})
                        continue
                    saved.append(safe)
                    saved_rel[safe] = rel
                    batch_seen.add(low)
                    safe_print(f"[上传] {safe}（{len(payload)} 字节）")
                elif suffix in {".png", ".jpg", ".jpeg", ".gif", ".bmp",
                                ".webp", ".tif", ".tiff", ".svg"}:
                    # 图片：暂存，待 .md 引用匹配后再落盘
                    image_pool[rel] = payload
                    image_basename_map.setdefault(Path(rel).name.lower(), rel)
                else:
                    skipped.append({"file": safe,
                                    "reason": "不支持的扩展名（仅 .md/.txt/.doc/.docx/.pdf 及图片）"})
            # 阶段二：对每个已落盘的 .md 收集并复制引用图片
            missing_images = []  # 记录引用了但未随批次上传的图片
            for name in saved:
                if Path(name).suffix.lower() != ".md":
                    continue
                md_path = doc_rebuilder.RAW_DIR / name
                try:
                    md_text = md_path.read_text(encoding="utf-8")
                except OSError:
                    continue
                refs = scan_md_local_image_refs(md_text)
                if not refs:
                    continue
                stem = Path(name).stem
                img_dir = raw_images_dir(doc_rebuilder.RAW_DIR, stem)
                # 该 md 在上传批次中的相对目录前缀（如 "目录A/"），
                # 用于把 md 内的相对图片引用换算成批次内的相对路径
                rel_parent = str(Path(saved_rel.get(name, name)).parent).replace("\\", "/")
                rel_prefix = "" if rel_parent in ("", ".") else rel_parent + "/"
                rewrite_map = {}
                for src in refs:
                    # 匹配顺序：md 所在目录下的相对路径精确匹配 → 全批次相对路径
                    # 精确匹配 → 基名兜底
                    matched_rel = f"{rel_prefix}{src}" if f"{rel_prefix}{src}" in image_pool else None
                    if matched_rel is None and src in image_pool:
                        matched_rel = src
                    if matched_rel is None:
                        base = Path(src).name.lower()
                        matched_rel = image_basename_map.get(base)
                    if matched_rel is None:
                        # 引用图片不在上传批次中，原样保留
                        missing_images.append({"file": name, "src": src})
                        continue
                    data = image_pool[matched_rel]
                    # 落盘用原始文件名（保留空格），引用 URL 按规范编码空格/括号
                    target = img_dir / Path(src).name
                    try:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        atomic_write_bytes(target, data)
                    except OSError:
                        continue
                    rewrite_map[src] = encode_md_image_url(
                        f"images/{stem}/{Path(src).name}")
                if rewrite_map:
                    new_text = rewrite_md_image_refs(md_text, rewrite_map)
                    try:
                        atomic_write_text(md_path, new_text)
                    except OSError:
                        pass
                    safe_print(f"[上传] {name} 收集图片 {len(rewrite_map)} 张")
            # 重建由前端统一调用 /api/rebuild 触发，保持与原有上传流程一致
            self._send_json({"ok": True, "saved": saved, "skipped": skipped,
                             "missing_images": missing_images})
        elif path == "/api/raw_files/import_asset":
            # 资产库 Markdown 拖入知识库：复制 .md 及其引用图片到 Raw，触发重建
            try:
                data = json.loads(body.decode("utf-8"))
                session_id = str(data.get("session_id", "")).strip()
                paths = data.get("paths", []) or []
            except Exception:
                session_id, paths = "", []
            if not session_id:
                self._send_json({"ok": False, "error": "缺少 session_id"}, 400)
                return True
            root = _assets_root(session_id)
            if root is None:
                self._send_json({"ok": False, "error": "会话不存在或无资产目录"}, 404)
                return True
            saved, skipped = [], []
            existing = {p.name.lower() for p in doc_rebuilder.RAW_DIR.glob("*") if p.is_file()}
            batch_seen = set()
            # 收集所有待处理的 .md 绝对路径（拖入目录时递归展开）
            md_files = []
            for rel in paths:
                target = _safe_assets_path(root, rel)
                if target is None:
                    skipped.append({"file": rel, "reason": "路径越界或不合法"})
                    continue
                if target.is_dir():
                    for p in sorted(target.rglob("*.md")):
                        if p.is_file():
                            md_files.append(p)
                elif target.is_file() and target.suffix.lower() == ".md":
                    md_files.append(target)
                else:
                    skipped.append({"file": rel, "reason": "非 .md 文件"})
            # 逐个导入 .md 及其引用图片
            for src_path in md_files:
                safe = sanitize_upload_name_for_os(src_path.name)
                if not safe or safe.startswith(("~$", ".")):
                    skipped.append({"file": src_path.name, "reason": "不合法的文件名"})
                    continue
                low = safe.lower()
                if low in existing or low in batch_seen:
                    skipped.append({"file": safe, "reason": "同名文件已存在"})
                    continue
                try:
                    md_text = src_path.read_text(encoding="utf-8")
                except OSError as e:
                    skipped.append({"file": safe, "reason": f"读取失败：{e}"})
                    continue
                # 复制 .md 到 Raw
                try:
                    (doc_rebuilder.RAW_DIR / safe).write_text(md_text, encoding="utf-8")
                except OSError as e:
                    skipped.append({"file": safe, "reason": f"写入失败：{e}"})
                    continue
                # 收集引用图片：相对路径以 .md 所在目录为基准
                refs = scan_md_local_image_refs(md_text)
                stem = Path(safe).stem
                img_dir = raw_images_dir(doc_rebuilder.RAW_DIR, stem)
                rewrite_map = {}
                for src in refs:
                    # 图片路径相对于 .md 所在目录解析
                    img_path = (src_path.parent / src).resolve()
                    try:
                        img_path.relative_to(root.resolve())
                    except ValueError:
                        # 越界：拒绝
                        continue
                    if not img_path.is_file():
                        continue
                    if img_path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".gif",
                                                        ".bmp", ".webp", ".tif", ".tiff", ".svg"}:
                        continue
                    target = img_dir / Path(src).name
                    try:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(img_path.read_bytes())
                    except OSError:
                        continue
                    rewrite_map[src] = encode_md_image_url(
                        f"images/{stem}/{Path(src).name}")
                if rewrite_map:
                    new_text = rewrite_md_image_refs(md_text, rewrite_map)
                    try:
                        (doc_rebuilder.RAW_DIR / safe).write_text(new_text, encoding="utf-8")
                    except OSError:
                        pass
                saved.append(safe)
                batch_seen.add(low)
                safe_print(f"[资产导入] {safe}（图片 {len(rewrite_map)} 张）")
            # 重建由前端统一调用 /api/rebuild 触发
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
