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
"""webui.api_config — 配置读取 / 保存（含监听地址热切换）路由。"""

import json

from urllib.parse import parse_qs, unquote, urlsplit

from sources.core import app_config
from sources.core import app_core
from sources.agents import react_agent
from sources.mediaops import color

from .network import _lan_ip, _schedule_rebind
from .version import APP_VERSION

# 模板转换工具的临时缓存：图片 / 视频各保留一份上传的 ComfyUI 工作流，
# 互相隔离；进程退出即丢失
_COMFY_CONVERT_PENDING = {"image": {}, "video": {}}


def _pending_bucket(is_video):
    """返回对应媒体的待转换缓存字典。"""
    return _COMFY_CONVERT_PENDING["video" if is_video else "image"]


class ConfigApiMixin:
    def _route_get_config(self, path):
        """GET /api/config：当前配置 + 选项列表 + 版本 + 局域网 IP"""
        if path == "/api/oss/endpoints":
            from sources.osshost import client as oss_client
            # 静态公开 Region 列表，无需鉴权、无需网络请求
            self._send_json({
                "ok": True,
                "regions": oss_client.region_choices(),  # [(endpoint, label), ...]
            })
            return True
        if path in ("/api/image/comfy_templates", "/api/video/comfy_templates"):
            from sources.imggen import comfy_templates
            qs = parse_qs(urlsplit(self.path).query)
            media = (qs.get("media") or [""])[0] or None
            task = (qs.get("task") or [""])[0] or None
            if path.startswith("/api/video/"):
                media = "video"
            elif path.startswith("/api/image/"):
                media = "image"
            if not comfy_templates.ensure_builtin_templates():
                self._send_json({
                    "ok": False,
                    "message": "无法写入 Workspace/comfy_templates，请检查目录权限",
                    "templates": [],
                }, 500)
                return True
            self._send_json({
                "ok": True,
                "templates": comfy_templates.list_templates(media=media, task=task),
            })
            return True
        if path in ("/api/image/comfy_template_weights", "/api/video/comfy_template_weights"):
            from sources.imggen import comfy_templates
            qs = parse_qs(urlsplit(self.path).query)
            tid = (qs.get("id") or [""])[0]
            media = "video" if path.startswith("/api/video/") else "image"
            data, err = comfy_templates.get_template_weights(tid, media=media)
            if data is None:
                status = 404 if err == "模板不存在" else 500
                self._send_json({"ok": False, "message": err}, status)
            else:
                self._send_json({"ok": True, **data})
            return True
        if path in ("/api/image/comfy_template", "/api/video/comfy_template"):
            from sources.imggen import comfy_templates
            qs = parse_qs(urlsplit(self.path).query)
            tid = (qs.get("id") or [""])[0]
            tpl = comfy_templates.get_template(tid)
            if tpl is None:
                self._send_json({"ok": False, "message": "模板不存在"}, 404)
            elif path.startswith("/api/video/") and tpl.get("media") != "video":
                self._send_json({"ok": False, "message": "模板不存在"}, 404)
            else:
                self._send_json({"ok": True, "template": tpl})
            return True
        if path == "/api/config":
            cfg = app_config.load_config(force=True)
            # 模型下拉候选：优先用刷新保存的 DashScope 实测列表，无缓存时回退内置默认
            ml = app_core.load_model_lists()
            self._send_json({
                "config": {
                    "llm_dashscope_api_key": cfg.get("llm_dashscope_api_key", ""),
                    "embedding_dashscope_api_key": cfg.get("embedding_dashscope_api_key", ""),
                    "vision_dashscope_api_key": cfg.get("vision_dashscope_api_key", ""),
                    "image_dashscope_api_key": cfg.get("image_dashscope_api_key", ""),
                    "video_dashscope_api_key": cfg.get("video_dashscope_api_key", ""),
                    "tts_dashscope_api_key": cfg.get("tts_dashscope_api_key", ""),
                    "tts_engine": cfg.get("tts_engine", "edge"),
                    "tts_voice": cfg.get("tts_voice", ""),
                    "tts_rate": cfg.get("tts_rate", 0),
                    "tts_volume": cfg.get("tts_volume", 100),
                    "tavily_api_key": cfg.get("tavily_api_key", ""),
                    "chunk_size": cfg.get("chunk_size", 500),
                    "chunk_overlap_ratio": cfg.get("chunk_overlap_ratio", 0.1),
                    "llm_model": cfg.get("llm_model", ""),
                    "llm_model_dashscope": cfg.get("llm_model_dashscope", ""),
                    "llm_model_local": cfg.get("llm_model_local", ""),
                    "embedding_model": cfg.get("embedding_model", ""),
                    "embedding_model_dashscope": cfg.get("embedding_model_dashscope", ""),
                    "embedding_model_local": cfg.get("embedding_model_local", ""),
                    "rebuild_max_workers": cfg.get("rebuild_max_workers", 8),
                    "agent_max_turns": cfg.get("agent_max_turns", 50),
                    "agent_compaction_timeout_min":
                        cfg.get("agent_compaction_timeout_min", 5),
                    "llm_max_tokens": cfg.get("llm_max_tokens", 8192),
                    "llm_provider": cfg.get("llm_provider", "dashscope"),
                    "llm_local_base_url": cfg.get("llm_local_base_url", ""),
                    "llm_local_api_key": cfg.get("llm_local_api_key", ""),
                    "embedding_provider": cfg.get("embedding_provider", "dashscope"),
                    "embedding_local_base_url": cfg.get("embedding_local_base_url", ""),
                    "embedding_local_api_key": cfg.get("embedding_local_api_key", ""),
                    "vision_provider": cfg.get("vision_provider", "dashscope"),
                    "vision_model": cfg.get("vision_model", ""),
                    "vision_model_dashscope": cfg.get("vision_model_dashscope", ""),
                    "vision_model_local": cfg.get("vision_model_local", ""),
                    "vision_local_base_url": cfg.get("vision_local_base_url", ""),
                    "vision_local_api_key": cfg.get("vision_local_api_key", ""),
                    "image_provider": cfg.get("image_provider", "dashscope"),
                    "image_model": cfg.get("image_model", ""),
                    "image_edit_model": cfg.get("image_edit_model", ""),
                    "image_gen_timeout": cfg.get("image_gen_timeout", 300),
                    "image_edit_timeout": cfg.get("image_edit_timeout", 300),
                    "image_comfy_base_url": cfg.get("image_comfy_base_url", ""),
                    "image_comfy_template_t2i": cfg.get("image_comfy_template_t2i", ""),
                    "image_comfy_template_i2i": cfg.get("image_comfy_template_i2i", ""),
                    "image_comfy_enable_pe": bool(cfg.get("image_comfy_enable_pe", False)),
                    "image_comfy_gen_timeout": cfg.get("image_comfy_gen_timeout", 300),
                    "image_comfy_edit_timeout": cfg.get("image_comfy_edit_timeout", 300),
                    "video_provider": cfg.get("video_provider", "dashscope"),
                    "video_model": cfg.get("video_model", ""),
                    "video_gen_timeout": cfg.get("video_gen_timeout", 1800),
                    "video_submit_timeout": cfg.get("video_submit_timeout", 600),
                    "video_comfy_base_url": cfg.get("video_comfy_base_url", ""),
                    "video_comfy_template_t2v": cfg.get("video_comfy_template_t2v", ""),
                    "video_comfy_template_fl2v": cfg.get("video_comfy_template_fl2v", ""),
                    "video_comfy_template_ref2v": cfg.get("video_comfy_template_ref2v", ""),
                    "video_comfy_gen_timeout": cfg.get("video_comfy_gen_timeout", 1800),
                    "video_comfy_submit_timeout": cfg.get("video_comfy_submit_timeout", 60),
                    "video_comfy_template_upscale":
                        cfg.get("video_comfy_template_upscale", ""),
                    "video_upscale_gen_timeout":
                        cfg.get("video_upscale_gen_timeout", 3600),
                    "video_upscale_submit_timeout":
                        cfg.get("video_upscale_submit_timeout", 60),
                    "audio_split_seconds": cfg.get("audio_split_seconds", 0),
                    "video_upscale_chunk_720p": cfg.get("video_upscale_chunk_720p", 109),
                    "video_upscale_chunk_1080p": cfg.get("video_upscale_chunk_1080p", 73),
                    "image_color_style": cfg.get("image_color_style", "natural"),
                    "video_color_style": cfg.get("video_color_style", "natural"),
                    "oss_access_key_id": cfg.get("oss_access_key_id", ""),
                    "oss_access_key_secret": cfg.get("oss_access_key_secret", ""),
                    "oss_bucket": cfg.get("oss_bucket", ""),
                    "oss_endpoint": cfg.get("oss_endpoint", ""),
                    "system_prompt": cfg.get("system_prompt", ""),
                    "agents_md_enabled": bool(cfg.get("agents_md_enabled", False)),
                    "memory_enabled": bool(cfg.get("memory_enabled", False)),
                    "memory_auto_enabled": bool(cfg.get("memory_auto_enabled", False)),
                    "memory_idle_delay": cfg.get("memory_idle_delay", 30),
                    "memory_min_interval": cfg.get("memory_min_interval", 120),
                    "expose_network": bool(cfg.get("expose_network", False)),
                    "retrieval_threshold": cfg.get("retrieval_threshold", 0.3),
                    "hybrid_bm25_weight": cfg.get("hybrid_bm25_weight", 0.5),
                    "llm_temperature": cfg.get("llm_temperature", 0.1),
                    "vision_temperature": cfg.get("vision_temperature", 0.2),
                },
                "version": APP_VERSION,
                "lan_ip": _lan_ip(),
                "chunk_size_choices": list(app_config.CHUNK_SIZE_CHOICES),
                "overlap_choices": list(app_config.CHUNK_OVERLAP_RATIO_CHOICES),
                "llm_model_choices": ml.get("llm") or list(app_config.LLM_MODEL_CHOICES),
                "embedding_model_choices": ml.get("embedding") or list(app_config.EMBEDDING_MODEL_CHOICES),
                "vision_model_choices": ml.get("vision") or list(app_config.VISION_MODEL_CHOICES),
                "image_model_choices": ml.get("image") or list(app_config.IMAGE_MODEL_CHOICES),
                "video_model_choices": ml.get("video") or list(app_config.VIDEO_MODEL_CHOICES),
                "image_timeout_choices": list(app_config.IMAGE_TIMEOUT_CHOICES),
                "video_timeout_choices": list(app_config.VIDEO_TIMEOUT_CHOICES),
                "video_submit_timeout_choices": list(app_config.VIDEO_SUBMIT_TIMEOUT_CHOICES),
                "video_comfy_gen_timeout_choices": list(app_config.VIDEO_TIMEOUT_CHOICES),
                "video_comfy_submit_timeout_choices": list(
                    app_config.VIDEO_COMFY_SUBMIT_TIMEOUT_CHOICES),
                "video_upscale_gen_timeout_choices": list(
                    app_config.VIDEO_TIMEOUT_CHOICES),
                "video_upscale_submit_timeout_choices": list(
                    app_config.VIDEO_COMFY_SUBMIT_TIMEOUT_CHOICES),
                "audio_split_seconds_choices": list(app_config.AUDIO_SPLIT_SECONDS_CHOICES),
                "upscale_chunk_choices": list(app_config.UPSCALE_CHUNK_CHOICES),
                # 调色风格：id / label / description 三字段由后端统一下发，
                # 设置页下拉框、选中提示行与生成指南共用同一份定义
                "color_style_choices": color.style_choices(),
                "rebuild_worker_choices": list(app_config.REBUILD_WORKER_CHOICES),
                "agent_max_turns_choices": list(app_config.AGENT_MAX_TURNS_CHOICES),
                "agent_compaction_timeout_choices": list(
                    app_config.AGENT_COMPACTION_TIMEOUT_CHOICES),
                "llm_max_tokens_choices": list(app_config.LLM_MAX_TOKENS_CHOICES),
            })
        else:
            return False
        return True

    def _route_delete_config(self, path):
        """DELETE /api/image|video/comfy_template?id=：删除用户模板（内置模板拒绝）。"""
        if path not in ("/api/image/comfy_template", "/api/video/comfy_template"):
            return False
        from sources.imggen import comfy_templates
        qs = parse_qs(urlsplit(self.path).query)
        tid = (qs.get("id") or [""])[0]
        tpl = comfy_templates.get_template(tid)
        if path.startswith("/api/video/") and (tpl or {}).get("media") != "video":
            self._send_json({"ok": False, "message": "视频模板不存在"}, 404)
            return True
        ok, msg = comfy_templates.delete_template(tid)
        self._send_json({"ok": ok, "message": msg}, 200 if ok else 400)
        return True

    def _route_post_config(self, path, body):
        """POST /api/config：保存设置并立即生效（必要时热切换监听地址）"""
        if path == "/api/config/apply_api_key":
            # DashScope Key 失焦即生效：把 key 保存到五个 DashScope key 字段、
            # 重建运行时客户端，并自动从 DashScope 刷新全部五类模型列表，
            # 解决「不点应用无法刷新模型列表、不刷新又选不了模型」的死锁。
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                payload = {}
            key = str(payload.get("api_key") or "").strip() if isinstance(payload, dict) else ""
            if not key:
                self._send_json({"ok": False, "message": "API Key 为空"}, 400)
                return True
            app_config.save_config({
                "llm_dashscope_api_key": key,
                "embedding_dashscope_api_key": key,
                "vision_dashscope_api_key": key,
                "image_dashscope_api_key": key,
                "video_dashscope_api_key": key,
                "tts_dashscope_api_key": key,
            })
            try:
                react_agent.refresh_clients()
            except Exception as e:
                print(f"[配置] Key 生效失败：{type(e).__name__}: {e}")
            ok, msg, lists, updated = app_core.refresh_model_lists(None)
            self._send_json({
                # ok 表示「Key 已保存并生效」；refreshed 单独表示模型列表刷新结果
                "ok": True,
                "refreshed": bool(ok),
                "message": msg,
                "updated": updated,
                "llm_model_choices": lists.get("llm", []),
                "embedding_model_choices": lists.get("embedding", []),
                "vision_model_choices": lists.get("vision", []),
                "image_model_choices": lists.get("image", []),
                "video_model_choices": lists.get("video", []),
            })
            return True
        if path == "/api/models/refresh":
            # 从 DashScope 拉取最新可用模型列表并保存（无 Key 时清空对应范围）
            # body 可选 {"category": "llm"|"embedding"|"vision"|"image"|"video"}，
            # 缺省五类一起刷新
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                payload = {}
            category = payload.get("category") if isinstance(payload, dict) else None
            ok, msg, lists, updated = app_core.refresh_model_lists(
                category if isinstance(category, str) else None)
            self._send_json({
                "ok": ok,
                "message": msg,
                # 列表是否发生了实际变化（成功=新列表；无 Key=清空；网络失败=保留原值 False）
                "updated": updated,
                "llm_model_choices": lists.get("llm", []),
                "embedding_model_choices": lists.get("embedding", []),
                "vision_model_choices": lists.get("vision", []),
                "image_model_choices": lists.get("image", []),
                "video_model_choices": lists.get("video", []),
            })
            return True
        if path in ("/api/oss/test", "/api/oss/create"):
            # test：仅验证 Endpoint 是否可达；create：仅创建 Bucket（已存在则提示）
            from sources.osshost import client as oss_client
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            cfg = oss_client.load_oss_config()
            # 允许用界面当前值直接验证（未保存也能立即生效）
            for key, src in (("access_key_id", "oss_access_key_id"),
                             ("access_key_secret", "oss_access_key_secret"),
                             ("bucket", "oss_bucket"),
                             ("endpoint", "oss_endpoint")):
                if payload.get(src):
                    cfg[key] = oss_client.normalize_endpoint(payload[src]) \
                        if key == "endpoint" else str(payload[src]).strip()
            if path == "/api/oss/test":
                ok, msg = oss_client.test_connection(cfg)
            else:
                ok, msg, _existed = oss_client.create_bucket(cfg)
            self._send_json({"ok": ok, "message": msg})
            return True
        if path in ("/api/image/comfy_test", "/api/video/comfy_test"):
            from sources.imggen import comfy_client
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                payload = {}
            url = str((payload or {}).get("base_url") or "").strip()
            if not url:
                url = app_config.get("video_comfy_base_url"
                                     if path.startswith("/api/video/")
                                     else "image_comfy_base_url")
            ok, msg = comfy_client.test_connection(url)
            self._send_json({"ok": ok, "message": msg})
            return True
        if path in ("/api/image/comfy_convert/clear", "/api/video/comfy_convert/clear"):
            _pending_bucket(path.startswith("/api/video/")).clear()
            self._send_json({"ok": True})
            return True
        if path in ("/api/image/comfy_convert/upload",
                    "/api/image/comfy_convert/export",
                    "/api/video/comfy_convert/upload",
                    "/api/video/comfy_convert/export"):
            from sources.imggen import comfy_templates
            is_video = path.startswith("/api/video/")
            pending = _pending_bucket(is_video)
            if path.endswith("/export"):
                if not pending:
                    self._send_json({"ok": False, "message": "请先上传 ComfyUI 工作流"}, 400)
                    return True
                try:
                    payload = json.loads(body.decode("utf-8")) if body else {}
                except Exception:
                    payload = {}
                task = str((payload or {}).get("task") or "").strip()
                tpl = dict(pending)
                allowed = (("t2v", "fl2v", "ref2v", "upscale")
                           if is_video else ("t2i", "i2i"))
                if task in allowed:
                    tpl["task"] = task
                elif is_video:
                    self._send_json({"ok": False, "message": "请选择视频任务类型"}, 400)
                    return True
                if is_video and task == "upscale" and "upscale" not in tpl:
                    self._send_json({
                        "ok": False,
                        "message": "当前工作流不是视频超分工作流（缺少 LoadVideo / SaveVideo），请重新上传"
                    }, 400)
                    return True
                self._send_json({"ok": True, "template": tpl})
                return True
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            tpl, err = comfy_templates.convert_api_graph(
                payload.get("data"), payload.get("filename"),
                media="video" if is_video else "image")
            if err:
                self._send_json({"ok": False, "message": err}, 400)
            else:
                pending.clear()
                pending.update(tpl)
                self._send_json({"ok": True, "name": tpl["name"], "task": tpl["task"],
                                 "nodes": len(tpl["graph"])})
            return True
        if path in ("/api/image/comfy_templates/import",
                    "/api/image/comfy_templates/reset",
                    "/api/video/comfy_templates/import",
                    "/api/video/comfy_templates/reset"):
            from sources.imggen import comfy_templates
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            is_video = path.startswith("/api/video/")
            if is_video and path.endswith("/import") and payload.get("media") != "video":
                self._send_json({"ok": False,
                                 "message": '视频模板的 media 字段必须为 "video"'}, 400)
                return True
            if is_video and path.endswith("/reset"):
                cur = comfy_templates.get_template(payload.get("id"))
                if cur is None or cur.get("media") != "video":
                    self._send_json({"ok": False, "message": "模板不存在"}, 404)
                    return True
            if path.endswith("/import"):
                tpl, err = comfy_templates.import_template(payload)
            else:
                tpl, err = comfy_templates.reset_builtin_template(payload.get("id"))
            if err:
                self._send_json({"ok": False, "message": err}, 400)
            else:
                self._send_json({"ok": True, "template": tpl})
            return True
        if path == "/api/config":
            # 保存设置并立即生效（重建 LLM/Tavily 客户端、清向量库缓存）
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            old_cfg = app_config.load_config()

            def _pick(key, fallback):
                """部分更新语义：请求未包含该键时沿用旧配置，避免误清空其他字段。

                想清空某个字段时显式传空串即可（键存在即覆盖）。
                """
                return payload[key] if key in payload else old_cfg.get(key, fallback)

            # expose_network 缺省时沿用当前值（兼容旧前端）
            expose_network = (
                _pick("expose_network", old_cfg.get("expose_network", False))
                if isinstance(payload, dict) else False
            )
            # 语音阅读：qwen 引擎必须配置 TTS 专用 Key，缺省时拦截保存
            tts_engine = _pick("tts_engine", old_cfg.get("tts_engine", app_config.DEFAULTS["tts_engine"]))
            tts_key = str(_pick("tts_dashscope_api_key", "") or "").strip()
            if tts_engine == "qwen" and not tts_key:
                self._send_json({"ok": False, "message": "请填写 DashScope API Key"}, 400)
                return True
            saved = app_config.save_config({
                "llm_dashscope_api_key": _pick("llm_dashscope_api_key", ""),
                "embedding_dashscope_api_key": _pick("embedding_dashscope_api_key", ""),
                "vision_dashscope_api_key": _pick("vision_dashscope_api_key", ""),
                "image_dashscope_api_key": _pick("image_dashscope_api_key", ""),
                "video_dashscope_api_key": _pick("video_dashscope_api_key", ""),
                "tts_dashscope_api_key": _pick("tts_dashscope_api_key", ""),
                "tts_engine": tts_engine,
                "tts_voice": _pick("tts_voice", old_cfg.get("tts_voice", app_config.DEFAULTS["tts_voice"])),
                "tts_rate": _pick("tts_rate", old_cfg.get("tts_rate", app_config.DEFAULTS["tts_rate"])),
                "tts_volume": _pick("tts_volume", old_cfg.get("tts_volume", app_config.DEFAULTS["tts_volume"])),
                "tavily_api_key": _pick("tavily_api_key", ""),
                "chunk_size": _pick("chunk_size", 500),
                "chunk_overlap_ratio": _pick("chunk_overlap_ratio", 0.1),
                "llm_model": _pick("llm_model", ""),
                "llm_model_dashscope": _pick("llm_model_dashscope", ""),
                "llm_model_local": _pick("llm_model_local", ""),
                "embedding_model": _pick("embedding_model", ""),
                "embedding_model_dashscope": _pick("embedding_model_dashscope", ""),
                "embedding_model_local": _pick("embedding_model_local", ""),
                "rebuild_max_workers": _pick("rebuild_max_workers", 8),
                "agent_max_turns": _pick("agent_max_turns", 50),
                "agent_compaction_timeout_min": _pick(
                    "agent_compaction_timeout_min", 5),
                "llm_max_tokens": _pick("llm_max_tokens", 8192),
                "llm_provider": _pick("llm_provider", "dashscope"),
                "llm_local_base_url": _pick("llm_local_base_url", ""),
                "llm_local_api_key": _pick("llm_local_api_key", ""),
                "embedding_provider": _pick("embedding_provider", "dashscope"),
                "embedding_local_base_url": _pick("embedding_local_base_url", ""),
                "embedding_local_api_key": _pick("embedding_local_api_key", ""),
                "vision_provider": _pick("vision_provider", "dashscope"),
                "vision_model": _pick("vision_model", ""),
                "vision_model_dashscope": _pick("vision_model_dashscope", ""),
                "vision_model_local": _pick("vision_model_local", ""),
                "vision_local_base_url": _pick("vision_local_base_url", ""),
                "vision_local_api_key": _pick("vision_local_api_key", ""),
                "image_provider": _pick("image_provider", "dashscope"),
                "image_model": _pick("image_model", ""),
                "image_edit_model": _pick("image_edit_model", ""),
                "image_gen_timeout": _pick("image_gen_timeout", 300),
                "image_edit_timeout": _pick("image_edit_timeout", 300),
                "image_comfy_base_url": _pick(
                    "image_comfy_base_url",
                    app_config.DEFAULTS["image_comfy_base_url"]),
                "image_comfy_template_t2i": _pick(
                    "image_comfy_template_t2i",
                    app_config.DEFAULTS["image_comfy_template_t2i"]),
                "image_comfy_template_i2i": _pick(
                    "image_comfy_template_i2i",
                    app_config.DEFAULTS["image_comfy_template_i2i"]),
                "image_comfy_enable_pe": _pick(
                    "image_comfy_enable_pe",
                    app_config.DEFAULTS["image_comfy_enable_pe"]),
                "image_comfy_gen_timeout": _pick(
                    "image_comfy_gen_timeout",
                    app_config.DEFAULTS["image_comfy_gen_timeout"]),
                "image_comfy_edit_timeout": _pick(
                    "image_comfy_edit_timeout",
                    app_config.DEFAULTS["image_comfy_edit_timeout"]),
                "video_provider": _pick("video_provider",
                                        app_config.DEFAULTS["video_provider"]),
                "video_model": _pick("video_model", app_config.DEFAULTS["video_model"]),
                "video_gen_timeout": _pick("video_gen_timeout",
                                           app_config.DEFAULTS["video_gen_timeout"]),
                "video_submit_timeout": _pick("video_submit_timeout",
                                              app_config.DEFAULTS["video_submit_timeout"]),
                "video_comfy_base_url": _pick(
                    "video_comfy_base_url",
                    app_config.DEFAULTS["video_comfy_base_url"]),
                "video_comfy_template_t2v": _pick(
                    "video_comfy_template_t2v",
                    app_config.DEFAULTS["video_comfy_template_t2v"]),
                "video_comfy_template_fl2v": _pick(
                    "video_comfy_template_fl2v",
                    app_config.DEFAULTS["video_comfy_template_fl2v"]),
                "video_comfy_template_ref2v": _pick(
                    "video_comfy_template_ref2v",
                    app_config.DEFAULTS["video_comfy_template_ref2v"]),
                "video_comfy_gen_timeout": _pick(
                    "video_comfy_gen_timeout",
                    app_config.DEFAULTS["video_comfy_gen_timeout"]),
                "video_comfy_submit_timeout": _pick(
                    "video_comfy_submit_timeout",
                    app_config.DEFAULTS["video_comfy_submit_timeout"]),
                "video_comfy_template_upscale": _pick(
                    "video_comfy_template_upscale",
                    app_config.DEFAULTS["video_comfy_template_upscale"]),
                "video_upscale_gen_timeout": _pick(
                    "video_upscale_gen_timeout",
                    app_config.DEFAULTS["video_upscale_gen_timeout"]),
                "video_upscale_submit_timeout": _pick(
                    "video_upscale_submit_timeout",
                    app_config.DEFAULTS["video_upscale_submit_timeout"]),
                "audio_split_seconds": _pick("audio_split_seconds",
                                             app_config.DEFAULTS["audio_split_seconds"]),
                "video_upscale_chunk_720p": _pick(
                    "video_upscale_chunk_720p",
                    app_config.DEFAULTS["video_upscale_chunk_720p"]),
                "video_upscale_chunk_1080p": _pick(
                    "video_upscale_chunk_1080p",
                    app_config.DEFAULTS["video_upscale_chunk_1080p"]),
                "image_color_style": _pick(
                    "image_color_style", app_config.DEFAULTS["image_color_style"]),
                "video_color_style": _pick(
                    "video_color_style", app_config.DEFAULTS["video_color_style"]),
                "oss_access_key_id": _pick("oss_access_key_id", ""),
                "oss_access_key_secret": _pick("oss_access_key_secret", ""),
                "oss_bucket": _pick("oss_bucket", ""),
                "oss_endpoint": _pick("oss_endpoint", ""),
                "system_prompt": _pick("system_prompt", ""),
                "agents_md_enabled": bool(_pick(
                    "agents_md_enabled",
                    old_cfg.get("agents_md_enabled", False))),
                "memory_enabled": bool(_pick(
                    "memory_enabled", old_cfg.get("memory_enabled", False))),
                "memory_auto_enabled": bool(_pick(
                    "memory_auto_enabled", old_cfg.get("memory_auto_enabled", False))),
                "memory_idle_delay": _pick(
                    "memory_idle_delay", old_cfg.get("memory_idle_delay", 30)),
                "memory_min_interval": _pick(
                    "memory_min_interval", old_cfg.get("memory_min_interval", 120)),
                "expose_network": bool(expose_network),
                "retrieval_threshold": _pick("retrieval_threshold", 0.3),
                "hybrid_bm25_weight": _pick("hybrid_bm25_weight", 0.5),
                "llm_temperature": _pick("llm_temperature", 0.1),
                "vision_temperature": _pick("vision_temperature", 0.2),
            })
            # 监听地址是否需要热切换（延迟到响应送达后执行）
            rebind_needed = bool(saved["expose_network"]) != bool(old_cfg.get("expose_network", False))
            rebind_host = "0.0.0.0" if saved["expose_network"] else "127.0.0.1"
            # 向量库与（提供方、模型、本地地址）绑定，任一变化都需重建
            embedding_changed = (
                saved["embedding_model"] != old_cfg.get("embedding_model")
                or saved["embedding_provider"] != old_cfg.get("embedding_provider")
                or saved["embedding_local_base_url"] != old_cfg.get("embedding_local_base_url")
            )
            try:
                react_agent.refresh_clients()
                applied = True
            except Exception as e:
                applied = False
                print(f"[配置] 应用到运行时失败：{type(e).__name__}: {e}")
            # OSS：四项配置本次有变化且 AK/SK 齐全时自动创建 Bucket，
            # 避免用户填了 Bucket 名称却忘记点「创建」导致首次上传才报错；
            # 已存在时 create_bucket 返回「已存在」，建桶失败也不影响配置保存
            oss_result = None
            _oss_fields = ("oss_access_key_id", "oss_access_key_secret",
                           "oss_bucket", "oss_endpoint")
            if any(saved[k] != old_cfg.get(k, "") for k in _oss_fields):
                if saved["oss_access_key_id"] and saved["oss_access_key_secret"]:
                    from sources.osshost import client as oss_client
                    try:
                        oss_ok, oss_msg, oss_existed = oss_client.create_bucket({
                            "access_key_id": saved["oss_access_key_id"],
                            "access_key_secret": saved["oss_access_key_secret"],
                            "bucket": saved["oss_bucket"],
                            "endpoint": oss_client.normalize_endpoint(saved["oss_endpoint"]),
                        })
                        # 自动创建：已存在则静默，只有真正新建或失败才反馈
                        if not oss_existed:
                            oss_result = {"ok": oss_ok, "message": oss_msg}
                    except Exception as e:
                        oss_result = {"ok": False,
                                      "message": f"自动创建 Bucket 失败：{type(e).__name__}: {e}"}
            self._send_json({"ok": True, "applied": applied, "embedding_changed": embedding_changed,
                "rebind": rebind_needed, "rebind_host": rebind_host,
                "expose_network": bool(saved["expose_network"]),
                "oss": oss_result,
                "config": {
                "llm_dashscope_api_key": saved["llm_dashscope_api_key"],
                "embedding_dashscope_api_key": saved["embedding_dashscope_api_key"],
                "vision_dashscope_api_key": saved["vision_dashscope_api_key"],
                "image_dashscope_api_key": saved["image_dashscope_api_key"],
                "video_dashscope_api_key": saved["video_dashscope_api_key"],
                "tts_dashscope_api_key": saved["tts_dashscope_api_key"],
                "tts_engine": saved["tts_engine"],
                "tts_voice": saved["tts_voice"],
                "tts_rate": saved["tts_rate"],
                "tts_volume": saved["tts_volume"],
                "tavily_api_key": saved["tavily_api_key"],
                "chunk_size": saved["chunk_size"],
                "chunk_overlap_ratio": saved["chunk_overlap_ratio"],
                "llm_model": saved["llm_model"],
                "llm_model_dashscope": saved["llm_model_dashscope"],
                "llm_model_local": saved["llm_model_local"],
                "embedding_model": saved["embedding_model"],
                "embedding_model_dashscope": saved["embedding_model_dashscope"],
                "embedding_model_local": saved["embedding_model_local"],
                "rebuild_max_workers": saved["rebuild_max_workers"],
                "agent_max_turns": saved["agent_max_turns"],
                "agent_compaction_timeout_min": saved["agent_compaction_timeout_min"],
                "llm_max_tokens": saved["llm_max_tokens"],
                "llm_provider": saved["llm_provider"],
                "llm_local_base_url": saved["llm_local_base_url"],
                "llm_local_api_key": saved["llm_local_api_key"],
                "embedding_provider": saved["embedding_provider"],
                "embedding_local_base_url": saved["embedding_local_base_url"],
                "embedding_local_api_key": saved["embedding_local_api_key"],
                "vision_provider": saved["vision_provider"],
                "vision_model": saved["vision_model"],
                "vision_model_dashscope": saved["vision_model_dashscope"],
                "vision_model_local": saved["vision_model_local"],
                "vision_local_base_url": saved["vision_local_base_url"],
                "vision_local_api_key": saved["vision_local_api_key"],
                "image_provider": saved["image_provider"],
                "image_model": saved["image_model"],
                "image_edit_model": saved["image_edit_model"],
                "image_gen_timeout": saved["image_gen_timeout"],
                "image_edit_timeout": saved["image_edit_timeout"],
                "image_comfy_base_url": saved["image_comfy_base_url"],
                "image_comfy_template_t2i": saved["image_comfy_template_t2i"],
                "image_comfy_template_i2i": saved["image_comfy_template_i2i"],
                "image_comfy_enable_pe": bool(saved["image_comfy_enable_pe"]),
                "image_comfy_gen_timeout": saved["image_comfy_gen_timeout"],
                "image_comfy_edit_timeout": saved["image_comfy_edit_timeout"],
                "video_provider": saved["video_provider"],
                "video_model": saved["video_model"],
                "video_gen_timeout": saved["video_gen_timeout"],
                "video_submit_timeout": saved["video_submit_timeout"],
                "video_comfy_base_url": saved["video_comfy_base_url"],
                "video_comfy_template_t2v": saved["video_comfy_template_t2v"],
                "video_comfy_template_fl2v": saved["video_comfy_template_fl2v"],
                "video_comfy_template_ref2v": saved["video_comfy_template_ref2v"],
                "video_comfy_gen_timeout": saved["video_comfy_gen_timeout"],
                "video_comfy_submit_timeout": saved["video_comfy_submit_timeout"],
                "video_upscale_chunk_720p": saved["video_upscale_chunk_720p"],
                "video_upscale_chunk_1080p": saved["video_upscale_chunk_1080p"],
                "image_color_style": saved["image_color_style"],
                "video_color_style": saved["video_color_style"],
                "agents_md_enabled": bool(saved["agents_md_enabled"]),
                "memory_enabled": bool(saved["memory_enabled"]),
                "memory_auto_enabled": bool(saved["memory_auto_enabled"]),
                "memory_idle_delay": int(saved["memory_idle_delay"]),
                "memory_min_interval": int(saved["memory_min_interval"]),
                "expose_network": bool(saved["expose_network"]),
                "retrieval_threshold": saved["retrieval_threshold"],
                "hybrid_bm25_weight": saved["hybrid_bm25_weight"],
                "llm_temperature": saved["llm_temperature"],
                "vision_temperature": saved["vision_temperature"],
            }})
            if rebind_needed:
                # 响应已写入发送缓冲，延迟关闭/重绑监听 socket，避免中断本次响应
                _schedule_rebind(rebind_host)
        else:
            return False
        return True
