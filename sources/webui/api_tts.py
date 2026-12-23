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
"""webui.api_tts — 语音阅读接口：音色列表与语音合成。"""

import json
from urllib.parse import parse_qs, urlparse

from sources.tts import TtsError
from sources.tts import service as tts_service


class TtsApiMixin:
    def _route_get_tts(self, path):
        """GET /api/tts/voices?engine=edge|qwen|system"""
        if path != "/api/tts/voices":
            return False
        engine = (parse_qs(urlparse(self.path).query).get("engine") or ["edge"])[0]
        try:
            voices = tts_service.list_voices(engine)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return True
        self._send_json({"ok": True, "voices": voices})
        return True

    def _route_post_tts(self, path, body):
        """POST /api/tts/synthesize：成功直接返回音频二进制。"""
        if path != "/api/tts/synthesize":
            return False
        try:
            payload = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        try:
            data, content_type = tts_service.synthesize(
                str(payload.get("engine") or ""),
                payload.get("text") or "",
                str(payload.get("voice") or ""),
                payload.get("rate", 0),
            )
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return True
        except TtsError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 500)
            return True
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)
        return True
