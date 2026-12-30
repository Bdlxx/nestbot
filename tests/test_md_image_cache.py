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


if __name__ == "__main__":
    unittest.main()
