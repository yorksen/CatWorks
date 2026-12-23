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
"""语音阅读设置页（AC-1 ~ AC-6）结构与接线测试。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
SETTINGS_JS = (ROOT / "static" / "settings.js").read_text(encoding="utf-8")


def test_tts_tab_between_media_and_external():
    media = HTML.index('data-settings-tab="media"')
    tts = HTML.index('data-settings-tab="tts"')
    external = HTML.index('data-settings-tab="external"')
    assert media < tts < external
    assert ">语音阅读</button>" in HTML


def test_tts_pane_has_rows_in_order():
    pane = HTML.index('data-settings-pane="tts"')
    for cid in ("cfgTtsEngine", "cfgTtsVoice", "cfgTtsRate", "cfgTtsVolume", "cfgTtsDashKey"):
        assert HTML.index('id="' + cid + '"') > pane
    engine = HTML.index('id="cfgTtsEngine"')
    voice = HTML.index('id="cfgTtsVoice"')
    rate = HTML.index('id="cfgTtsRate"')
    volume = HTML.index('id="cfgTtsVolume"')
    key = HTML.index('id="cfgTtsDashKey"')
    assert engine < voice < rate < volume < key


def test_engine_options_and_defaults():
    assert '<option value="edge">Edge 在线语音</option>' in HTML
    assert '<option value="qwen">阿里云 qwen3-tts-flash</option>' in HTML
    assert '<option value="system">系统内置语音</option>' in HTML
    assert 'id="cfgTtsRate" min="-50" max="100" step="10" value="0"' in HTML
    assert 'id="cfgTtsVolume" min="0" max="100" step="5" value="100"' in HTML
    assert 'id="ttsDashKeyRow" hidden' in HTML


def test_engine_switch_syncs_key_row_rate_and_voices():
    assert "if (keyRow) keyRow.hidden = engine !== 'qwen';" in SETTINGS_JS
    assert "const rateRow = document.getElementById('cfgTtsRateRow');" in SETTINGS_JS
    assert "if (rateRow) rateRow.hidden = engine === 'qwen';" in SETTINGS_JS
    assert 'id="cfgTtsRateRow"' in HTML
    # qwen3-tts-flash 不支持语速参数：语速整行隐藏，不再使用禁用态与提示文案
    assert "cfgTtsRateHint" not in HTML
    assert "当前引擎不支持语速调节" not in HTML
    assert "'/api/tts/voices?engine=' + encodeURIComponent(engine)" in SETTINGS_JS
    assert "function ttsDefaultVoice(engine)" in SETTINGS_JS
    assert "return 'Cherry';" in SETTINGS_JS
    assert "'Tingting' : 'Microsoft Huihui Desktop'" in SETTINGS_JS


def test_tts_key_joined_into_dashscope_sync_group():
    assert "'cfgVideoDashKey',\n   'cfgTtsDashKey'" in SETTINGS_JS
    assert "tts_dashscope_api_key" in SETTINGS_JS


def test_apply_payload_and_qwen_key_validation():
    assert "tts_engine: ttsEngine," in SETTINGS_JS
    assert "tts_voice: document.getElementById('cfgTtsVoice').value," in SETTINGS_JS
    assert "tts_rate: Number(document.getElementById('cfgTtsRate').value) || 0," in SETTINGS_JS
    assert "tts_volume: Number(document.getElementById('cfgTtsVolume').value)," in SETTINGS_JS
    assert "tts_dashscope_api_key: ttsKey," in SETTINGS_JS
    assert "if (ttsEngine === 'qwen' && !ttsKey) {" in SETTINGS_JS
    assert "showToast('请填写 DashScope API Key', true);" in SETTINGS_JS


def test_reset_restores_tts_defaults():
    assert "tts_engine: 'edge'," in SETTINGS_JS
    assert "tts_voice: 'zh-CN-XiaoxiaoNeural'," in SETTINGS_JS
    assert "tts_rate: 0," in SETTINGS_JS
    assert "tts_volume: 100," in SETTINGS_JS
    assert "tts_dashscope_api_key: ''," in SETTINGS_JS
    assert "await fillTtsVoices(d.tts_engine, d.tts_voice);" in SETTINGS_JS


def test_saving_settings_stops_playback():
    assert "if (window.ttsStopAll) window.ttsStopAll();" in SETTINGS_JS
    assert "if (j.config && window.ttsUpdateConfig) window.ttsUpdateConfig(j.config);" in SETTINGS_JS


def test_preview_button_reads_fixed_text_with_current_settings():
    """试听按钮：用页面上当前控件值朗读固定测试文字，无需先应用。"""
    assert 'id="btnTtsTest"' in HTML
    assert ">试听</span>" in HTML
    assert "const TTS_TEST_TEXT = '你好，我是语音阅读测试。" in SETTINGS_JS
    assert "window.ttsTogglePreview(document.getElementById('btnTtsTest'), cfg, TTS_TEST_TEXT);" in SETTINGS_JS
    assert "tts_engine: document.getElementById('cfgTtsEngine').value," in SETTINGS_JS
    assert "tts_voice: document.getElementById('cfgTtsVoice').value," in SETTINGS_JS
    # 离开设置页、切换页签时停止试听，避免离屏继续播放
    assert "function hideSettingsView() {\n  if (window.ttsStopAll) window.ttsStopAll();" in SETTINGS_JS
    assert "// 切换页签时停止正在进行的试听/朗读，避免离屏继续播放" in SETTINGS_JS
