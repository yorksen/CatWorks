"""webui.api_assets — 会话文件资产 CRUD 路由（/api/assets/*）。"""

import json
import mimetypes
import os
import shutil
import tempfile
import zipfile

from hashlib import md5
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from sources.docproc import doc_to_md
from sources.docproc import pdf_to_md
from sources.core import editor_state
from sources.docproc import md_to_word

from .assets import (
    _assets_root,
    _build_tree,
    _safe_assets_path,
    copy_asset_paths,
    move_asset_paths,
)
from .multipart import parse_multipart
from .uploads import (
    _extract_context_file_text,
    _process_zip_upload,
    _safe_upload_rel_path,
    _unique_path,
)


def _read_asset_content(path, suffix):
    """读取会话资产文件的文本内容。

    支持：.md 直接读；.docx/.doc 用 doc_to_md 转 md；.pdf 用 pdf_to_md 抽文本。
    其它后缀（.txt、.json 等可读纯文本）回退到 read_text；完全不可读的二进制则抛异常。
    该接口不写盘，纯读取转换结果返回。
    """
    if suffix == ".md":
        return path.read_text(encoding="utf-8", errors="replace")

    if suffix == ".docx":
        return doc_to_md.convert_docx_to_md(path)

    if suffix == ".doc":
        # 真 OLE .doc：LibreOffice 转 docx → convert_docx_to_md；失败时 olefile 抽纯文本兜底
        fmt = doc_to_md.sniff_word_format(path)
        if fmt == "docx":
            return doc_to_md.convert_docx_to_md(path)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                import subprocess
                out = Path(tmp) / (path.stem + ".docx")
                subprocess.run(
                    ["soffice", "--headless", "--convert-to", "docx", "--outdir", tmp, str(path)],
                    check=True, capture_output=True, timeout=120,
                )
                if out.is_file():
                    return doc_to_md.convert_docx_to_md(out)
        except Exception:
            pass
        return doc_to_md.extract_ole_doc_text(path)

    if suffix == ".pdf":
        # 复用 pdf_to_md 的统一解析入口（魔数校验 + 明确错误提示）
        return pdf_to_md.extract_pdf_text(path)

    # 其他纯文本类（.txt / .json / .yaml / .csv 等）——用 mimetype + 后缀简单兜底
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        raise RuntimeError(f"该类型文件 {suffix} 暂不支持文本读取: {e}")


class AssetsApiMixin:
    def _route_get_assets(self, path):
        """GET /api/assets/<sid>/{tree,checksum,content}"""
        if path.startswith("/api/assets/") and path.endswith("/tree"):
            # 文件资产：列出当前会话的资产目录树
            sid = unquote(path[len("/api/assets/"):-len("/tree")])
            root = _assets_root(sid)
            if root is None:
                self._send_json({"ok": False, "error": "会话不存在"}, 404)
            else:
                self._send_json({"ok": True, "tree": _build_tree(root), "root": root.name})
        elif path.startswith("/api/assets/") and path.endswith("/checksum"):
            # 文件资产：轻量变更检测 — 递归遍历资产目录，用文件相对路径+mtime+size
            # 的 md5 作为指纹。若为空目录则直接返回空字符串。
            sid = unquote(path[len("/api/assets/"):-len("/checksum")])
            root = _assets_root(sid)
            if root is None or not root.exists():
                self._send_json({"ok": True, "checksum": ""})
            else:
                h = md5()
                for p in sorted(root.rglob("*")):
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    key = p.relative_to(root).as_posix().encode()
                    if p.is_file():
                        h.update(b"F")
                        h.update(key)
                        h.update(f":{st.st_mtime_ns}:{st.st_size}".encode())
                    elif p.is_dir():
                        h.update(b"D")
                        h.update(key)
                self._send_json({"ok": True, "checksum": h.hexdigest()})
        elif path.startswith("/api/assets/") and path.endswith("/content"):
            # 文件资产：读取指定文件内容，或递归列出目录下所有文件内容（供拖拽到聊天时取上下文）
            sid = unquote(path[len("/api/assets/"):-len("/content")])
            root = _assets_root(sid)
            qs = parse_qs(urlparse(self.path).query)
            rel = unquote(qs.get("path", [""])[0]).strip().strip('/')
            if root is None:
                self._send_json({"ok": False, "error": "会话不存在"}, 404)
            else:
                target = _safe_assets_path(root, rel) if rel else root
                if target is None or not target.exists():
                    self._send_json({"ok": False, "error": "路径不存在或越界"}, 400)
                elif target.is_file():
                    suffix = target.suffix.lower()
                    try:
                        md_text = _read_asset_content(target, suffix)
                        self._send_json({"ok": True, "name": target.name,
                                         "type": "md", "md": md_text})
                    except Exception as e:
                        self._send_json({"ok": False, "error": f"读取失败: {e}"}, 500)
                else:
                    # 目录：递归收集所有文件内容（.doc/.docx/.pdf 自动转 md）
                    files = []
                    for p in sorted(target.rglob("*")):
                        if p.is_file():
                            try:
                                files.append({"name": p.relative_to(root).as_posix(),
                                              "md": _read_asset_content(p, p.suffix.lower())})
                            except Exception:
                                pass
                    self._send_json({"ok": True, "type": "dir", "name": target.name, "files": files})
        else:
            return False
        return True
    def _route_post_assets(self, path, body):
        """POST /api/assets/<sid>/{create,rename,delete,save,move,download,upload}"""
        if path.startswith("/api/assets/"):
            # ===== 文件资产 CRUD =====
            rest = path[len("/api/assets/"):]
            parts = rest.split("/", 1)
            sid = unquote(parts[0])
            action = parts[1] if len(parts) > 1 else "tree"
            root = _assets_root(sid)
            if root is None:
                self._send_json({"ok": False, "error": "会话不存在"}, 404)
            elif action == "create":
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                rel = (data.get("path") or "").strip().strip('/')
                is_dir = bool(data.get("is_dir", False))
                target = _safe_assets_path(root, rel)
                if target is None:
                    self._send_json({"ok": False, "error": "路径不合法"}, 400)
                elif is_dir:
                    try:
                        target.mkdir(parents=True, exist_ok=False)
                        self._send_json({"ok": True, "tree": _build_tree(root)})
                    except FileExistsError:
                        self._send_json({"ok": False, "error": "已存在"}, 409)
                    except Exception as e:
                        self._send_json({"ok": False, "error": str(e)}, 500)
                elif target.exists():
                    self._send_json({"ok": False, "error": "文件已存在"}, 409)
                else:
                    try:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.touch()
                        self._send_json({"ok": True, "tree": _build_tree(root)})
                    except Exception as e:
                        self._send_json({"ok": False, "error": str(e)}, 500)
            elif action == "rename":
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                old_rel = (data.get("path") or "").strip().strip('/')
                new_name = (data.get("new_name") or "").strip()
                if not old_rel or not new_name:
                    self._send_json({"ok": False, "error": "路径和名称不能为空"}, 400)
                elif '/' in new_name or '\\' in new_name or new_name in ('.', '..'):
                    self._send_json({"ok": False, "error": "名称不合法"}, 400)
                else:
                    old_path = _safe_assets_path(root, old_rel)
                    if old_path is None or not old_path.exists():
                        self._send_json({"ok": False, "error": "原文件不存在"}, 404)
                    else:
                        new_path = old_path.parent / new_name
                        if new_path.exists():
                            self._send_json({"ok": False, "error": "目标名称已存在"}, 409)
                        else:
                            try:
                                old_path.rename(new_path)
                                self._send_json({"ok": True, "tree": _build_tree(root)})
                            except Exception as e:
                                self._send_json({"ok": False, "error": str(e)}, 500)
            elif action == "delete":
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                rel = (data.get("path") or "").strip().strip('/')
                target = _safe_assets_path(root, rel)
                if target is None or not target.exists():
                    self._send_json({"ok": False, "error": "路径不存在"}, 404)
                elif target == root:
                    self._send_json({"ok": False, "error": "不能删除根目录"}, 400)
                else:
                    try:
                        is_dir = target.is_dir()
                        if is_dir:
                            shutil.rmtree(target, ignore_errors=False)
                        else:
                            target.unlink()
                        # 被删文件/目录若处于打开（浏览或编辑）状态：通知前端关闭面板，
                        # 并清除其未保存内容缓存（避免内存泄漏）
                        editor_state.on_deleted(sid, rel, is_dir)
                        self._send_json({"ok": True, "tree": _build_tree(root)})
                    except Exception as e:
                        self._send_json({"ok": False, "error": str(e)}, 500)
            elif action == "save":
                # 保存资产 .md 文件的编辑内容（仅允许已存在的 .md 文件）
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                rel = (data.get("path") or "").strip().strip('/')
                content = data.get("content")
                target = _safe_assets_path(root, rel) if rel else None
                if target is None:
                    self._send_json({"ok": False, "error": "路径不合法"}, 400)
                elif target.suffix.lower() != ".md":
                    self._send_json({"ok": False, "error": "仅支持编辑 .md 文件"}, 400)
                elif not target.exists() or not target.is_file():
                    self._send_json({"ok": False, "error": "文件不存在"}, 404)
                elif not isinstance(content, str):
                    self._send_json({"ok": False, "error": "内容不合法"}, 400)
                else:
                    try:
                        target.write_text(content, encoding="utf-8")
                        self._send_json({"ok": True})
                    except Exception as e:
                        self._send_json({"ok": False, "error": str(e)}, 500)
            elif action == "move":
                # 批量移动文件/目录到目标目录（移动不自动改名，同名冲突报错）
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                paths = data.get("paths", [])
                target_rel = (data.get("target_dir") or "").strip().strip('/')
                if not paths:
                    self._send_json({"ok": False, "error": "未指定移动项"}, 400)
                else:
                    moved, errors = move_asset_paths(root, paths, target_rel)
                    if moved:
                        self._send_json({"ok": True, "moved": len(moved),
                                         "errors": errors,
                                         "tree": _build_tree(root)})
                    else:
                        self._send_json(
                            {"ok": False, "error": "; ".join(errors) or "无有效移动"}, 400)
            elif action == "copy":
                # 批量复制文件/目录到目标目录（Option/Ctrl+拖拽触发）：
                # 同目录复制自动加「 副本」；跨目录保留原名，同名退化「 副本」
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                paths = data.get("paths", [])
                target_rel = (data.get("target_dir") or "").strip().strip('/')
                if not paths:
                    self._send_json({"ok": False, "error": "未指定复制项"}, 400)
                else:
                    created, errors = copy_asset_paths(root, paths, target_rel)
                    if created:
                        self._send_json({"ok": True, "copied": len(created),
                                         "created": created, "errors": errors,
                                         "tree": _build_tree(root)})
                    else:
                        self._send_json(
                            {"ok": False, "error": "; ".join(errors) or "无有效复制"}, 400)
            elif action == "download":
                # 资产下载（远程部署时通过 HTTP 网络传输）：
                #   支持选择文件与/或目录；目录递归收集其下所有子目录与文件。
                #   format=md   原样打包全部文件（含子目录结构）；单文件直接下载 .md
                #   format=docx .md 文件转 .docx，其他文件原样保留；单 .md 直接下载 .docx
                #   output_dir  用户指定的压缩包文件名：ZIP 内所有内容放入该目录下
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception:
                    data = {}
                rel_paths = data.get("paths") or []
                fmt = (data.get("format") or "md").strip().lower()
                output_dir = (data.get("output_dir") or "").strip().strip('/')
                # docx 导出时前端预渲染的 md 文本（rel_path → 注入 Mermaid PNG
                # 标记后的 md 内容）；未提供的文件回退为读取磁盘原文件
                md_texts = data.get("md_texts") or {}
                if not isinstance(md_texts, dict):
                    md_texts = {}
                # output_dir 只允许单级目录名，防路径穿越
                if output_dir and (
                    '/' in output_dir or '\\' in output_dir
                    or output_dir in ('.', '..')
                ):
                    self._send_json({"ok": False, "error": "压缩包文件名不合法"}, 400)
                    return True

                if fmt not in ("md", "docx"):
                    self._send_json({"ok": False, "error": "不支持的下载格式"}, 400)
                elif not isinstance(rel_paths, list) or not rel_paths:
                    self._send_json({"ok": False, "error": "未选择下载项"}, 400)
                else:
                    # 资产根目录名：用于根目录下载时作为 ZIP 内顶层文件夹名
                    root_name = (root.name or "").strip() or "全部资产"
                    # 收集条目：每个选中项展开为若干文件
                    # (top_name, inner_rel, target)
                    #   top_name  = 选中项相对于资产根的路径（用于拼出 ZIP 内完整路径，
                    #               保留目录结构以免不同目录下同名文件冲突）
                    #   inner_rel = 该文件在选中项内部的相对路径（文件为空串）
                    items, seen, errors = [], set(), []
                    has_dir = False
                    for p in rel_paths:
                        if not isinstance(p, str):
                            continue
                        rel = p.strip().strip('/')
                        if not rel:  # 根节点：下载整个资产目录
                            target = root
                        else:
                            target = _safe_assets_path(root, rel)
                            if target is None:
                                errors.append(f"{p}: 路径越界")
                                continue
                            if not target.exists():
                                errors.append(f"{p}: 不存在")
                                continue
                        if target.is_file():
                            key = str(target.resolve())
                            if key in seen:
                                continue
                            seen.add(key)
                            # 用完整相对路径作为 arcname，保留目录结构
                            items.append((rel, "", target))
                        else:  # 目录（含根目录）：递归收集其下所有文件
                            has_dir = True
                            for fp in sorted(target.rglob("*")):
                                if not fp.is_file():
                                    continue
                                key = str(fp.resolve())
                                if key in seen:
                                    continue
                                seen.add(key)
                                inner = fp.relative_to(target).as_posix()
                                # 根目录且未指定 output_dir 时，用资产目录名作为
                                # ZIP 内顶层文件夹，保证压缩包包含根目录本身
                                top = rel
                                if not rel and not output_dir:
                                    top = root_name
                                items.append((top, inner, fp))
                    if errors:
                        self._send_json({"ok": False, "error": "；".join(errors)}, 400)
                    elif not items:
                        self._send_json({"ok": False, "error": "未找到可下载的文件"}, 400)
                    else:
                        # 计算默认压缩包名（未指定 output_dir 时使用）：
                        #   单选目录 → 目录名；根目录 → 资产目录名；多选 → 资产文件
                        if len(rel_paths) == 1:
                            only = rel_paths[0].strip().strip('/')
                            default_zip_name = root_name if not only \
                                else Path(only).name
                        else:
                            default_zip_name = "资产文件"

                        # 计算每个文件在 ZIP 中的最终路径（保留目录结构）
                        def final_arc(top_name, inner_rel):
                            if top_name and inner_rel:
                                rel = f"{top_name}/{inner_rel}"
                            elif top_name:
                                rel = top_name
                            else:
                                rel = inner_rel
                            return f"{output_dir}/{rel}" if output_dir else rel

                        # 单文件且无目录、无 output_dir → 直接下载，不打包
                        single_direct = (len(items) == 1 and not has_dir
                                         and not output_dir)
                        try:
                            if fmt == "md":
                                if single_direct:
                                    top_name, _inner, target = items[0]
                                    payload = target.read_bytes()
                                    dl_name = target.name
                                    ctype = mimetypes.guess_type(target.name)[0] \
                                        or "application/octet-stream"
                                else:
                                    buf = BytesIO()
                                    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                                        for top_name, inner_rel, target in items:
                                            zf.writestr(
                                                final_arc(top_name, inner_rel),
                                                target.read_bytes())
                                    payload = buf.getvalue()
                                    dl_name = (output_dir if output_dir
                                               else default_zip_name) + ".zip"
                                    ctype = "application/zip"
                            else:  # docx
                                docx_ctype = (
                                    "application/vnd.openxmlformats-officedocument."
                                    "wordprocessingml.document"
                                )
                                # 先转换：.md → .docx 字节；其他文件原样
                                converted = []  # (final_arc, bytes, is_docx)
                                for top_name, inner_rel, target in items:
                                    arc = final_arc(top_name, inner_rel)
                                    if target.suffix.lower() == ".md":
                                        rel_key = target.relative_to(root).as_posix()
                                        override = md_texts.get(rel_key)
                                        text = (
                                            override
                                            if isinstance(override, str) and override
                                            else target.read_text(encoding="utf-8",
                                                                  errors="replace")
                                        )
                                        out_buf = BytesIO()
                                        md_to_word.convert_md_text(
                                            text, out_buf, source_dir=target.parent)
                                        arc = str(Path(arc).with_suffix(".docx"))
                                        converted.append((arc, out_buf.getvalue(),
                                                          True))
                                    else:
                                        converted.append((arc, target.read_bytes(),
                                                          False))
                                if single_direct and converted[0][2]:
                                    # 单个 .md 文件：直接下载转换后的 .docx
                                    _arc, payload, _ok = converted[0]
                                    dl_name = Path(items[0][0]).stem + ".docx"
                                    ctype = docx_ctype
                                else:
                                    buf = BytesIO()
                                    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                                        for arc, data, _ok in converted:
                                            zf.writestr(arc, data)
                                    payload = buf.getvalue()
                                    dl_name = (output_dir if output_dir
                                               else default_zip_name) + ".zip"
                                    ctype = "application/zip"
                            self._send_download(payload, dl_name, ctype)
                        except Exception as e:
                            self._send_json(
                                {"ok": False,
                                 "error": f"下载失败：{type(e).__name__}: {e}"}, 500)
            elif action == "upload":
                # 资产上传：multipart/form-data，字段 target_dir（目标相对目录，空=根）
                # 支持 .md（直存）、.doc/.docx/.pdf（转 .md）、.zip（递归解压+转换）；
                # 不支持的文件收集到 skipped，最后一并告知用户。
                ctype = self.headers.get("Content-Type", "")
                if not ctype.startswith("multipart/form-data"):
                    self._send_json({"ok": False, "error": "需要 multipart/form-data"}, 400)
                    return True
                files, fields = parse_multipart(body, ctype)
                target_rel = (fields.get("target_dir") or "").strip().strip('/')
                if target_rel:
                    target_dir = _safe_assets_path(root, target_rel)
                    if target_dir is None:
                        self._send_json({"ok": False, "error": "目标路径不合法"}, 400)
                        return True
                    if not target_dir.is_dir():
                        self._send_json({"ok": False, "error": "目标不是目录"}, 400)
                        return True
                else:
                    target_dir = root
                uploaded = []
                skipped = []
                for fname, data in files:
                    # 文件名可能含相对目录（拖拽上传目录时），安全解析并保留结构
                    target, rel = _safe_upload_rel_path(fname, target_dir)
                    if target is None:
                        skipped.append({"name": fname, "reason": "文件路径不合法"})
                        continue
                    suffix = target.suffix.lower()
                    if suffix == ".md":
                        target.parent.mkdir(parents=True, exist_ok=True)
                        out = _unique_path(target.parent, target.name)
                        out.write_bytes(data)
                        uploaded.append(out.relative_to(root).as_posix())
                    elif suffix in pdf_to_md.SUPPORTED_EXTENSIONS:
                        # 轻量解析为同名 .md（按物理页解析后拼接，不落盘图片、不调用模型）
                        target.parent.mkdir(parents=True, exist_ok=True)
                        out = _unique_path(target.parent, target.stem + ".md")
                        try:
                            with tempfile.TemporaryDirectory(prefix="wiki_pdf_") as tmp:
                                md_text = _extract_context_file_text(
                                    target.name, data, Path(tmp))
                            out.write_text(md_text, encoding="utf-8")
                        except Exception as e:
                            skipped.append({"name": fname,
                                            "reason": f"转换失败：{type(e).__name__}: {e}"})
                            continue
                        uploaded.append(out.relative_to(root).as_posix())
                    elif suffix in (".doc", ".docx"):
                        # 转换为同名 .md，保留在原子目录内
                        target.parent.mkdir(parents=True, exist_ok=True)
                        out = _unique_path(target.parent, target.stem + ".md")
                        tmp_path = None
                        try:
                            # 无论 .doc 还是 .docx，都先落盘到临时文件再转换
                            with tempfile.NamedTemporaryFile(
                                    suffix=suffix, delete=False) as tmp:
                                tmp.write(data)
                                tmp_path = tmp.name
                            if suffix == ".docx":
                                md_text = doc_to_md.convert_docx_to_md(tmp_path)
                                out.write_text(md_text, encoding="utf-8")
                            else:
                                doc_to_md.convert_doc_to_md(tmp_path, out)
                        except Exception as e:
                            skipped.append({"name": fname,
                                            "reason": f"转换失败：{type(e).__name__}: {e}"})
                            continue
                        finally:
                            if tmp_path:
                                try:
                                    os.unlink(tmp_path)
                                except Exception:
                                    pass
                        uploaded.append(out.relative_to(root).as_posix())
                    elif suffix == ".zip":
                        # 解压到以 zip 名（去后缀）命名、与该 zip 同级的子目录，
                        # 内部目录结构 / 嵌套 zip / doc 转换由 _process_zip_upload 处理
                        zip_stem = target.stem or "解压文件"
                        sub_dir = target.parent / zip_stem
                        sub_dir.mkdir(parents=True, exist_ok=True)
                        _process_zip_upload(data, sub_dir, skipped)
                        # 统计该 zip 解压出的文件（相对资产根）
                        for p in sub_dir.rglob("*"):
                            if p.is_file():
                                uploaded.append(p.relative_to(root).as_posix())
                    else:
                        skipped.append({"name": fname, "reason": "不支持的文件类型"})
                self._send_json({
                    "ok": True,
                    "uploaded": uploaded,
                    "skipped": skipped,
                    "tree": _build_tree(root),
                })
            else:
                self._send_json({"ok": False, "error": "不支持的操作"}, 404)
        else:
            return False
        return True
