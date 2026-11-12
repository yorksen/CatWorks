"""OSS 媒体托管客户端测试：配置归一、缺项提示、未配置错误、上传签名 URL。

不访问真实 OSS：Bucket/Auth 均用替身，只验证本地参数校验与错误归一逻辑。
"""

import pytest

from sources.osshost import client as oss


def test_normalize_endpoint_strips_scheme_and_slash():
    assert oss.normalize_endpoint("https://oss-cn-beijing.aliyuncs.com/") == \
        "oss-cn-beijing.aliyuncs.com"
    assert oss.normalize_endpoint(" http://x.aliyuncs.com ") == "x.aliyuncs.com"
    assert oss.normalize_endpoint(None) == ""


def test_missing_fields_and_not_configured():
    cfg = {"access_key_id": "", "access_key_secret": "", "bucket": "", "endpoint": ""}
    assert oss.missing_fields(cfg) == ["AccessKey ID", "AccessKey Secret",
                                       "Bucket", "Endpoint"]
    ok, msg, _ = oss.create_bucket(cfg)
    assert ok is False and "AccessKey ID" in msg


def test_test_connection_requires_endpoint():
    ok, msg = oss.test_connection({"endpoint": ""})
    assert ok is False and "Endpoint" in msg


def test_test_connection_reachable_when_anonymous_rejected(monkeypatch):
    import urllib.error

    def fake_urlopen(req, timeout=0, **_):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", None, None)

    monkeypatch.setattr(oss.urllib.request, "urlopen", fake_urlopen)
    ok, msg = oss.test_connection({"endpoint": "https://oss-cn-beijing.aliyuncs.com"})
    assert ok is True and "可达" in msg


def test_test_connection_network_error(monkeypatch):
    import urllib.error

    def fake_urlopen(req, timeout=0, **_):
        raise urllib.error.URLError("getaddrinfo failed")

    monkeypatch.setattr(oss.urllib.request, "urlopen", fake_urlopen)
    ok, msg = oss.test_connection({"endpoint": "bad.example.com"})
    assert ok is False and "无法连接" in msg


def test_create_bucket_reports_existing(monkeypatch):
    cfg = {"access_key_id": "ak", "access_key_secret": "sk",
           "bucket": "b", "endpoint": "e"}

    class FakeBucket:
        def get_bucket_info(self):
            return object()

    monkeypatch.setattr(oss, "_auth_bucket", lambda c: FakeBucket())
    ok, msg, _ = oss.create_bucket(cfg)
    assert ok is True and "已存在" in msg


def test_upload_missing_local_file_returns_error():
    url, key, err = oss.upload_local("no-such-file.wav")
    assert url is None and key is None and "不存在" in err


def test_delete_empty_key_is_noop():
    assert oss.delete_object("") == (True, None)


def test_upload_local_signs_https(monkeypatch, tmp_path):
    f = tmp_path / "a.wav"
    f.write_bytes(b"RIFF")
    monkeypatch.setattr(oss, "load_oss_config", lambda: {
        "access_key_id": "ak", "access_key_secret": "sk",
        "bucket": "b", "endpoint": "e"})

    class FakeBucket:
        def put_object(self, key, fh):
            self.key = key

        def sign_url(self, method, key, expires):
            return "http://b.e/" + key

    monkeypatch.setattr(oss, "_auth_bucket", lambda cfg: FakeBucket())
    url, key, err = oss.upload_local(f, sid="s1")
    assert err is None
    assert key.startswith("audio/s1/") and key.endswith(".wav")
    assert url.startswith("https://b.e/audio/s1/")
