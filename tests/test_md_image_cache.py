"""官方 markdown 图片素材缓存 90 天 TTL 与 40035007 配额告警回归。"""

import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from platforms.qq_official import QqApiError, QQOfficialRuntime  # noqa: E402


class FakeApi:
    def __init__(self, result="qqbot-media://image/v1/new", error=None):
        self.result = result
        self.error = error
        self.calls = 0

    def upload_markdown_image(self, data):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


class MdImageCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="md-img-test-")
        os.makedirs(os.path.join(self.tmp.name, "data"), exist_ok=True)
        self.rt = QQOfficialRuntime(self.tmp.name)
        self.path = self.rt._md_images_path()
        self.data = b"fake-avatar-image"
        self.md5 = hashlib.md5(self.data).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, obj, mtime=None):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        if mtime is not None:
            os.utime(self.path, (mtime, mtime))

    def test_fresh_entry_is_reused(self):
        self._write({self.md5: {"ref": "qqbot-media://image/v1/ok", "ts": time.time()}})
        api = FakeApi()
        self.rt.api = api
        self.assertEqual(self.rt.upload_markdown_image(self.data), "qqbot-media://image/v1/ok")
        self.assertEqual(api.calls, 0)

    def test_legacy_string_entry_expires_by_file_mtime(self):
        old = time.time() - 91 * 86400
        self._write({"legacy": "qqbot-media://image/v1/old"}, mtime=old)
        api = FakeApi()
        self.rt.api = api
        self.assertEqual(self.rt.upload_markdown_image(self.data), "qqbot-media://image/v1/new")
        self.assertEqual(api.calls, 1)
        with open(self.path, encoding="utf-8") as f:
            cache = json.load(f)
        self.assertNotIn("legacy", cache)
        self.assertEqual(cache[self.md5]["ref"], "qqbot-media://image/v1/new")
        self.assertIn("ts", cache[self.md5])

    def test_expired_dict_entry_reuploads(self):
        self._write({self.md5: {"ref": "qqbot-media://image/v1/old",
                                "ts": time.time() - 91 * 86400}})
        api = FakeApi()
        self.rt.api = api
        self.assertEqual(self.rt.upload_markdown_image(self.data), "qqbot-media://image/v1/new")
        self.assertEqual(api.calls, 1)

    def test_quota_exceeded_warns_and_reraises(self):
        err = QqApiError("POST /v2/media-images/prepare 失败: HTTP 400 "
                         "code=40035007 markdown image quota exceeded")
        self.rt.api = FakeApi(error=err)
        logs = []
        with mock.patch("platforms.qq_official._log", side_effect=logs.append):
            with self.assertRaises(QqApiError):
                self.rt.upload_markdown_image(self.data)
        self.assertTrue(any("40035007" in str(x) and "90 天" in str(x) for x in logs), logs)

    def test_utils_api_wrapper_logs_failure(self):
        from utils import api as uapi
        from utils.account import use_account, current_account_optional
        # 不依赖真实账号上下文：直接注入 __default__ 状态
        old = uapi._st().image_uploader
        uapi.set_image_uploader(lambda data: (_ for _ in ()).throw(
            QqApiError("40035007 markdown image quota exceeded")))
        try:
            with mock.patch("builtins.print") as p:
                out = uapi.upload_markdown_image(self.data)
            self.assertEqual(out, "")
            self.assertTrue(any("40035007" in str(c) for c in p.call_args_list))
        finally:
            uapi.set_image_uploader(old)

    def test_img_host_upload_bearer_and_sha256_url(self):
        from utils import img_host
        cfg = {"token": "KEY123", "api_base": "https://api.example.com",
               "public_base": "https://img.example.com"}
        sha = hashlib.sha256(self.data).hexdigest()
        with mock.patch.object(img_host.requests, "post") as post:
            post.return_value = type("R", (), {"status_code": 200, "text": "{}",
                                               "json": lambda self: {"code": 0}})()
            url = img_host.img_host_put(self.data, config=cfg)
        self.assertEqual(url, f"https://img.example.com/{sha}.jpg")
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://api.example.com/v1/img/upload")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer KEY123")
        self.assertEqual(kwargs["files"]["file"][0], f"{sha}.jpg")
        self.assertEqual(kwargs["files"]["file"][1], self.data)

    def test_img_host_http_and_api_errors(self):
        from utils import img_host
        cfg = {"token": "KEY123", "api_base": "https://api.example.com",
               "public_base": "https://img.example.com"}
        with mock.patch.object(img_host.requests, "post") as post:
            post.return_value = type("R", (), {"status_code": 401, "text": "missing_key"})()
            with self.assertRaises(RuntimeError) as cm:
                img_host.img_host_put(self.data, config=cfg)
            self.assertIn("401", str(cm.exception))
            self.assertNotIn("missing_key", str(cm.exception))
        with mock.patch.object(img_host.requests, "post") as post:
            post.return_value = type("R", (), {"status_code": 200, "text": "{}",
                                                "json": lambda self: {"code": 403, "msg": "forbidden"}})()
            with self.assertRaises(RuntimeError) as cm:
                img_host.img_host_put(self.data, config=cfg)
            self.assertIn("403", str(cm.exception))
            self.assertNotIn("forbidden", str(cm.exception))

    def test_load_img_host_config_incomplete(self):
        from utils import img_host
        p = os.path.join(self.tmp.name, "img_host.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"api_base": "https://api.bdlxx.com"}, f)
        with mock.patch.dict(os.environ, {"BDLXX_IMG_TOKEN": ""}):
            self.assertEqual(img_host.load_img_host_config(p), {})

    def test_img_host_defaults_empty_and_requires_all_three_fields(self):
        """N-3：默认不硬编码作者域名，且 api_base/public_base/token 必须显式齐全。"""
        from utils import img_host
        self.assertEqual(img_host.DEFAULT_API_BASE, "")
        self.assertEqual(img_host.DEFAULT_PUBLIC_BASE, "")
        p = os.path.join(self.tmp.name, "img_host.json")
        cases = [
            {"token": "KEY", "api_base": "https://api.example.com"},
            {"token": "KEY", "public_base": "https://img.example.com"},
            {"api_base": "https://api.example.com", "public_base": "https://img.example.com"},
        ]
        with mock.patch.dict(os.environ, {"BDLXX_IMG_TOKEN": ""}):
            for raw in cases:
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(raw, f)
                self.assertEqual(img_host.load_img_host_config(p), {}, raw)
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"token": "KEY", "api_base": "https://api.example.com",
                           "public_base": "https://img.example.com"}, f)
            self.assertEqual(img_host.load_img_host_config(p), {
                "token": "KEY", "api_base": "https://api.example.com",
                "public_base": "https://img.example.com"})

    def test_img_host_rejects_invalid_urls(self):
        """N-3：非 https / userinfo / query / fragment / 非法主机一律拒绝，Bearer Key 不外发。"""
        from utils import img_host
        bad_urls = [
            "http://api.example.com",
            "https://user:pass@api.example.com",
            "https://api.example.com?token=1",
            "https://api.example.com/#frag",
            "https://api.example.com@evil.com",
            "https://bad host/",
            "not-a-url",
        ]
        p = os.path.join(self.tmp.name, "img_host.json")
        for bad in bad_urls:
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"token": "KEY123", "api_base": bad,
                           "public_base": "https://img.example.com"}, f)
            with mock.patch.dict(os.environ, {"BDLXX_IMG_TOKEN": ""}):
                self.assertEqual(img_host.load_img_host_config(p), {}, bad)
            with mock.patch.object(img_host.requests, "post") as post:
                with self.assertRaises(RuntimeError, msg=bad):
                    img_host.img_host_put(self.data, config={
                        "token": "KEY123", "api_base": bad,
                        "public_base": "https://img.example.com"})
                post.assert_not_called()
        # public_base 同样校验
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"token": "KEY123", "api_base": "https://api.example.com",
                       "public_base": "http://img.example.com"}, f)
        with mock.patch.dict(os.environ, {"BDLXX_IMG_TOKEN": ""}):
            self.assertEqual(img_host.load_img_host_config(p), {})

    def test_img_host_uses_https_url_from_response_without_public_base(self):
        """N-3 兼容性：public_base 缺失但响应 JSON 给了合法 https url，仍可直接使用。"""
        from utils import img_host
        cfg = {"token": "KEY123", "api_base": "https://api.example.com"}
        url = "https://cdn.example.net/abc.jpg"
        with mock.patch.object(img_host.requests, "post") as post:
            post.return_value = type("R", (), {"status_code": 200, "text": "{}",
                                               "json": lambda self: {"code": 0, "url": url}})()
            self.assertEqual(img_host.img_host_put(self.data, config=cfg), url)
        # 非 https 的返回 url 不可信
        with mock.patch.object(img_host.requests, "post") as post:
            post.return_value = type("R", (), {"status_code": 200, "text": "{}",
                                               "json": lambda self: {"code": 0, "url": "http://evil.test/x"}})()
            with self.assertRaises(RuntimeError):
                img_host.img_host_put(self.data, config=cfg)

    def test_img_host_allowed_hosts_whitelist(self):
        from utils import img_host
        cfg = {"token": "KEY123", "api_base": "https://api.example.com",
               "public_base": "https://img.example.com"}
        with mock.patch.object(img_host.requests, "post") as post:
            with self.assertRaises(RuntimeError):
                img_host.img_host_put(self.data, config=cfg, allowed_hosts=("api.trusted.com",))
            post.assert_not_called()
        p = os.path.join(self.tmp.name, "img_host.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        with mock.patch.dict(os.environ, {"BDLXX_IMG_TOKEN": ""}):
            self.assertEqual(img_host.load_img_host_config(p, allowed_hosts=("api.trusted.com",)), {})
            self.assertEqual(img_host.load_img_host_config(
                p, allowed_hosts=("api.example.com", "img.example.com")), cfg)

    def test_runtime_prefers_img_host_and_never_expires_permanent_cache(self):
        from utils import img_host
        api = FakeApi()
        self.rt.api = api
        cfg = {"token": "KEY123", "api_base": "https://api.example.com",
               "public_base": "https://img.example.com"}
        url = f"https://img.example.com/{hashlib.sha256(self.data).hexdigest()}.jpg"
        with mock.patch.object(img_host, "load_img_host_config", return_value=cfg), \
             mock.patch.object(img_host, "img_host_put", return_value=url) as put:
            ref = self.rt.upload_markdown_image(self.data)
            self.assertEqual(ref, url)
            put.assert_called_once()
        self.assertEqual(api.calls, 0)  # 未消耗官方素材配额
        with open(self.path, encoding="utf-8") as f:
            cache = json.load(f)
        self.assertTrue(cache[self.md5].get("permanent"))
        # 把自建图床缓存条目标成 91 天，不应被 90 天 TTL 清掉
        cache[self.md5]["ts"] = time.time() - 91 * 86400
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        self.assertEqual(self.rt.upload_markdown_image(self.data), url)
        self.assertEqual(api.calls, 0)


if __name__ == "__main__":
    unittest.main()
