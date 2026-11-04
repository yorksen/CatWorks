"""webui.api_config — 配置读取 / 保存（含监听地址热切换）路由。"""

import json

from urllib.parse import unquote

from sources.core import app_config
from sources.core import app_core
from sources.agents import react_agent

from .network import _lan_ip, _schedule_rebind
from .version import APP_VERSION


class ConfigApiMixin:
    def _route_get_config(self, path):
        """GET /api/config：当前配置 + 选项列表 + 版本 + 局域网 IP"""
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
                    "tavily_api_key": cfg.get("tavily_api_key", ""),
                    "chunk_size": cfg.get("chunk_size", 500),
                    "chunk_overlap_ratio": cfg.get("chunk_overlap_ratio", 0.1),
                    "llm_model": cfg.get("llm_model", ""),
                    "embedding_model": cfg.get("embedding_model", ""),
                    "rebuild_max_workers": cfg.get("rebuild_max_workers", 8),
                    "agent_max_rounds": cfg.get("agent_max_rounds", 30),
                    "llm_max_tokens": cfg.get("llm_max_tokens", 8192),
                    "llm_provider": cfg.get("llm_provider", "dashscope"),
                    "llm_local_base_url": cfg.get("llm_local_base_url", ""),
                    "llm_local_api_key": cfg.get("llm_local_api_key", ""),
                    "embedding_provider": cfg.get("embedding_provider", "dashscope"),
                    "embedding_local_base_url": cfg.get("embedding_local_base_url", ""),
                    "embedding_local_api_key": cfg.get("embedding_local_api_key", ""),
                    "vision_provider": cfg.get("vision_provider", "dashscope"),
                    "vision_model": cfg.get("vision_model", ""),
                    "vision_local_base_url": cfg.get("vision_local_base_url", ""),
                    "vision_local_api_key": cfg.get("vision_local_api_key", ""),
                    "image_provider": "dashscope",
                    "image_model": cfg.get("image_model", ""),
                    "image_edit_model": cfg.get("image_edit_model", ""),
                    "image_gen_timeout": cfg.get("image_gen_timeout", 300),
                    "image_edit_timeout": cfg.get("image_edit_timeout", 300),
                    "video_provider": "dashscope",
                    "video_model": cfg.get("video_model", ""),
                    "video_gen_timeout": cfg.get("video_gen_timeout", 1800),
                    "system_prompt": cfg.get("system_prompt", ""),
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
                "rebuild_worker_choices": list(app_config.REBUILD_WORKER_CHOICES),
                "agent_max_rounds_choices": list(app_config.AGENT_MAX_ROUNDS_CHOICES),
                "llm_max_tokens_choices": list(app_config.LLM_MAX_TOKENS_CHOICES),
            })
        else:
            return False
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
        if path == "/api/config":
            # 保存设置并立即生效（重建 LLM/Tavily 客户端、清向量库缓存）
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            old_cfg = app_config.load_config()
            # expose_network 缺省时沿用当前值（兼容旧前端）
            expose_network = (
                payload.get("expose_network", old_cfg.get("expose_network", False))
                if isinstance(payload, dict) else False
            )
            saved = app_config.save_config({
                "llm_dashscope_api_key": payload.get("llm_dashscope_api_key", ""),
                "embedding_dashscope_api_key": payload.get("embedding_dashscope_api_key", ""),
                "vision_dashscope_api_key": payload.get("vision_dashscope_api_key", ""),
                "image_dashscope_api_key": payload.get("image_dashscope_api_key", ""),
                "video_dashscope_api_key": payload.get("video_dashscope_api_key", ""),
                "tavily_api_key": payload.get("tavily_api_key", ""),
                "chunk_size": payload.get("chunk_size", 500),
                "chunk_overlap_ratio": payload.get("chunk_overlap_ratio", 0.1),
                "llm_model": payload.get("llm_model", ""),
                "embedding_model": payload.get("embedding_model", ""),
                "rebuild_max_workers": payload.get("rebuild_max_workers", 8),
                "agent_max_rounds": payload.get("agent_max_rounds", 30),
                "llm_max_tokens": payload.get("llm_max_tokens", 8192),
                "llm_provider": payload.get("llm_provider", "dashscope"),
                "llm_local_base_url": payload.get("llm_local_base_url", ""),
                "llm_local_api_key": payload.get("llm_local_api_key", ""),
                "embedding_provider": payload.get("embedding_provider", "dashscope"),
                "embedding_local_base_url": payload.get("embedding_local_base_url", ""),
                "embedding_local_api_key": payload.get("embedding_local_api_key", ""),
                "vision_provider": payload.get("vision_provider", "dashscope"),
                "vision_model": payload.get("vision_model", ""),
                "vision_local_base_url": payload.get("vision_local_base_url", ""),
                "vision_local_api_key": payload.get("vision_local_api_key", ""),
                "image_provider": payload.get("image_provider", "dashscope"),
                "image_model": payload.get("image_model", ""),
                "image_edit_model": payload.get("image_edit_model", ""),
                "image_gen_timeout": payload.get("image_gen_timeout", 300),
                "image_edit_timeout": payload.get("image_edit_timeout", 300),
                "video_provider": "dashscope",
                "video_model": payload.get("video_model", app_config.DEFAULTS["video_model"]),
                "video_gen_timeout": payload.get("video_gen_timeout",
                                                  app_config.DEFAULTS["video_gen_timeout"]),
                "system_prompt": payload.get("system_prompt", ""),
                "expose_network": bool(expose_network),
                "retrieval_threshold": payload.get("retrieval_threshold", 0.3),
                "hybrid_bm25_weight": payload.get("hybrid_bm25_weight", 0.5),
                "llm_temperature": payload.get("llm_temperature", 0.1),
                "vision_temperature": payload.get("vision_temperature", 0.2),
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
            self._send_json({"ok": True, "applied": applied, "embedding_changed": embedding_changed,
                "rebind": rebind_needed, "rebind_host": rebind_host,
                "expose_network": bool(saved["expose_network"]),
                "config": {
                "llm_dashscope_api_key": saved["llm_dashscope_api_key"],
                "embedding_dashscope_api_key": saved["embedding_dashscope_api_key"],
                "vision_dashscope_api_key": saved["vision_dashscope_api_key"],
                "image_dashscope_api_key": saved["image_dashscope_api_key"],
                "video_dashscope_api_key": saved["video_dashscope_api_key"],
                "tavily_api_key": saved["tavily_api_key"],
                "chunk_size": saved["chunk_size"],
                "chunk_overlap_ratio": saved["chunk_overlap_ratio"],
                "llm_model": saved["llm_model"],
                "embedding_model": saved["embedding_model"],
                "rebuild_max_workers": saved["rebuild_max_workers"],
                "agent_max_rounds": saved["agent_max_rounds"],
                "llm_max_tokens": saved["llm_max_tokens"],
                "llm_provider": saved["llm_provider"],
                "llm_local_base_url": saved["llm_local_base_url"],
                "llm_local_api_key": saved["llm_local_api_key"],
                "embedding_provider": saved["embedding_provider"],
                "embedding_local_base_url": saved["embedding_local_base_url"],
                "embedding_local_api_key": saved["embedding_local_api_key"],
                "vision_provider": saved["vision_provider"],
                "vision_model": saved["vision_model"],
                "vision_local_base_url": saved["vision_local_base_url"],
                "vision_local_api_key": saved["vision_local_api_key"],
                "image_provider": saved["image_provider"],
                "image_model": saved["image_model"],
                "image_edit_model": saved["image_edit_model"],
                "image_gen_timeout": saved["image_gen_timeout"],
                "image_edit_timeout": saved["image_edit_timeout"],
                "video_provider": saved["video_provider"],
                "video_model": saved["video_model"],
                "video_gen_timeout": saved["video_gen_timeout"],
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
