# -*- coding: utf-8 -*-
"""sekai_client.py のモックテスト (実サーバーに接続しない)。

実行: PYTHONPATH=~/workspace/.deps python3 -m pytest tests/test_client_mock.py -v
      (pytest が無ければ python3 -m unittest tests.test_client_mock -v)
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_crypt import encrypt, decrypt  # noqa: E402
from sekai_client import (  # noqa: E402
    SekaiClient, SekaiApiError, gen_inherit_password,
    _cookie_header_from_set_cookie,
)


class FakeResp:
    """requests.Response の代用。"""

    def __init__(self, status_code=200, content=b"", headers=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}


def enc_body(obj):
    return encrypt(obj)


class TestHelpers(unittest.TestCase):
    def test_gen_inherit_password(self):
        for _ in range(20):
            pw = gen_inherit_password()
            self.assertEqual(len(pw), 8)
            self.assertTrue(any(c.isdigit() for c in pw))
            self.assertTrue(any(c.isalpha() for c in pw))
            self.assertTrue(pw.isalnum())

    def test_cookie_header_parsing(self):
        set_cookie = (
            "CloudFront-Policy=AAA; Expires=Wed, 21 Oct 2026 07:28:00 GMT; Path=/, "
            "CloudFront-Signature=BBB; Path=/, "
            "CloudFront-Key-Pair-Id=CCC; Path=/"
        )
        got = _cookie_header_from_set_cookie(set_cookie)
        self.assertIn("CloudFront-Policy=AAA", got)
        self.assertIn("CloudFront-Signature=BBB", got)
        self.assertIn("CloudFront-Key-Pair-Id=CCC", got)
        self.assertNotIn("Expires", got)
        self.assertNotIn("Path=", got)


class TestRegister(unittest.TestCase):
    def test_register_sets_account_fields(self):
        client = SekaiClient()
        sent = {}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            sent["method"] = method
            sent["url"] = url
            sent["payload"] = decrypt(data)
            sent["headers"] = headers
            body = {
                "userRegistration": {
                    "userId": 111, "signature": "sig",
                    "platform": "Android", "deviceModel": "Pixel 8",
                    "operatingSystem": "Android 14", "registeredAt": 1,
                },
                "credential": "cred",
                "updatedResources": {},
            }
            return FakeResp(200, enc_body(body))

        with patch.object(client.session, "request", side_effect=fake_request):
            resp = client.register()
        self.assertEqual(sent["method"], "POST")
        self.assertTrue(sent["url"].endswith("/api/user"))
        self.assertEqual(sent["payload"], {
            "platform": "Android", "deviceModel": "Pixel 8",
            "operatingSystem": "Android 14"})
        self.assertEqual(client.user_id, 111)
        self.assertEqual(client.signature, "sig")
        self.assertEqual(client.credential, "cred")
        self.assertEqual(resp["credential"], "cred")
        # X-Request-Id / X-Install-Id が付いていること
        self.assertIn("X-Request-Id", sent["headers"])
        self.assertIn("X-Install-Id", sent["headers"])
        self.assertEqual(sent["headers"]["X-App-Version"], "7.1.1")

    def test_register_empty_200_is_api_error_not_attribute_error(self):
        # v2.3.24: 200 なのにボディが空だと _decode_response が None を
        # 返し、register が AttributeError になっていた (MWS 実機)。
        # 理由つき SekaiApiError になること。
        client = SekaiClient()

        def fake_request(method, url, data=None, headers=None,
                         timeout=None):
            return FakeResp(200, b"", headers={"Server": "CloudFront"})

        with patch.object(client.session, "request",
                          side_effect=fake_request):
            with self.assertRaises(SekaiApiError) as ctx:
                client.register()
        self.assertIn("レスポンスが空", str(ctx.exception))


class TestLoginAndCookie(unittest.TestCase):
    def _login_client(self):
        client = SekaiClient()
        client.user_id = 111
        client.credential = "cred"
        return client

    def test_login_sets_session_token_and_split(self):
        client = self._login_client()
        sent = {}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            sent["method"] = method
            sent["url"] = url
            sent["payload"] = decrypt(data)
            body = {"sessionToken": "tok123",
                    "suiteMasterSplitPath": ["suitemasterfile/7.1.0.95/00_abc"],
                    "appVersion": "7.1.0"}
            return FakeResp(200, enc_body(body))

        with patch.object(client.session, "request", side_effect=fake_request):
            resp = client.login()
        self.assertEqual(sent["method"], "PUT")
        self.assertIn("/user/111/auth?refreshUpdatedResources=False", sent["url"])
        self.assertEqual(sent["payload"],
                         {"credential": "cred", "authTriggerType": "normal"})
        self.assertEqual(client.session_token, "tok123")
        self.assertEqual(client.suite_master_split_path,
                         ["suitemasterfile/7.1.0.95/00_abc"])
        self.assertEqual(resp["sessionToken"], "tok123")

    def test_get_signed_cookie(self):
        client = self._login_client()
        client.session_token = "tok123"

        def fake_request(method, url, data=None, headers=None, timeout=None):
            self.assertEqual(method, "POST")
            self.assertEqual(url, "https://issue.sekai.colorfulpalette.org/api/signature")
            self.assertEqual(decrypt(data), {})
            self.assertEqual(headers.get("X-Session-Token"), "tok123")
            return FakeResp(200, enc_body({}), headers={
                "Set-Cookie": "CloudFront-Policy=P; Path=/, CloudFront-Signature=S; Path=/, "
                              "CloudFront-Key-Pair-Id=K; Path=/"})

        with patch.object(client.session, "request", side_effect=fake_request):
            cookie = client.get_signed_cookie()
        self.assertIn("CloudFront-Policy=P", cookie)
        self.assertIn("CloudFront-Signature=S", cookie)
        self.assertIn("CloudFront-Key-Pair-Id=K", cookie)
        self.assertEqual(client.cookie, cookie)


class TestDataMethods(unittest.TestCase):
    def _authed_client(self):
        client = SekaiClient()
        client.user_id = 111
        client.credential = "cred"
        client.session_token = "tok123"
        client.cookie = "CloudFront-Policy=P"
        client.suite_master_split_path = [
            "suitemasterfile/7.1.0.95/00_aaa",
            "suitemasterfile/7.1.0.95/01_bbb",
        ]
        return client

    def test_get_master_merges_parts(self):
        client = self._authed_client()
        calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            calls.append(url)
            self.assertEqual(method, "GET")
            self.assertEqual(headers.get("X-Session-Token"), "tok123")
            self.assertIn("CloudFront-Policy=P", headers.get("Cookie", ""))
            if url.endswith("00_aaa"):
                return FakeResp(200, enc_body({"musics": [1, 2], "cards": [1]}))
            return FakeResp(200, enc_body({"events": [1], "gachas": [1, 2, 3]}))

        with patch.object(client.session, "request", side_effect=fake_request):
            merged = client.get_master()
        self.assertEqual(merged, {"musics": [1, 2], "cards": [1],
                                  "events": [1], "gachas": [1, 2, 3]})
        self.assertEqual(len(calls), 2)
        self.assertTrue(all("/suitemasterfile/7.1.0.95/" in u for u in calls))

    def test_get_master_overlap_raises(self):
        client = self._authed_client()

        def fake_request(method, url, data=None, headers=None, timeout=None):
            return FakeResp(200, enc_body({"musics": [1]}))

        with patch.object(client.session, "request", side_effect=fake_request):
            with self.assertRaises(SekaiApiError):
                client.get_master()

    def test_get_user(self):
        client = self._authed_client()

        def fake_request(method, url, data=None, headers=None, timeout=None):
            self.assertEqual(method, "GET")
            self.assertTrue(url.endswith("/suite/user/111"))
            return FakeResp(200, enc_body({"userGamedata": {"rank": 1},
                                           "userTutorial": {"tutorialStatus": "start"}}))

        with patch.object(client.session, "request", side_effect=fake_request):
            data = client.get_user()
        self.assertEqual(data["userGamedata"]["rank"], 1)

    def test_setup_inherit_uses_put(self):
        client = self._authed_client()
        sent = {}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            sent["method"] = method
            sent["url"] = url
            sent["payload"] = decrypt(data)
            return FakeResp(200, enc_body({"userInherit": {"inheritId": "Ab12Cd34Ef56Gh78"},
                                           "updatedResources": {}}))

        with patch.object(client.session, "request", side_effect=fake_request):
            out = client.setup_inherit(password="a1b2c3d4")
        self.assertEqual(sent["method"], "PUT")  # POST ではなく PUT (405 になるため)
        self.assertTrue(sent["url"].endswith("/user/111/inherit"))
        self.assertEqual(sent["payload"], {"password": "a1b2c3d4"})
        self.assertEqual(out["inheritId"], "Ab12Cd34Ef56Gh78")
        self.assertEqual(out["password"], "a1b2c3d4")

    def test_app_404_raises(self):
        client = self._authed_client()

        def fake_request(method, url, data=None, headers=None, timeout=None):
            return FakeResp(200, enc_body({"httpStatus": 404, "errorCode": "",
                                           "errorMessage": ""}))

        with patch.object(client.session, "request", side_effect=fake_request):
            with self.assertRaises(SekaiApiError) as cm:
                client.get_user()
        self.assertEqual(cm.exception.status, 404)


class TestSessionRecovery(unittest.TestCase):
    def test_cloudfront_403_refetches_cookie_once(self):
        client = SekaiClient()
        client.user_id = 111
        client.credential = "cred"
        client.session_token = "tok123"
        client.cookie = "old-cookie"
        client.suite_master_split_path = []
        cookie_calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            if url.endswith("/suite/user/111"):
                if headers.get("Cookie") == "old-cookie":
                    return FakeResp(403, b"<?xml version=\"1.0\"?><Error><Code>MissingKey</Code></Error>")
                return FakeResp(200, enc_body({"userGamedata": {"rank": 5}}))
            raise AssertionError(f"unexpected url {url}")

        def fake_cookie():
            cookie_calls.append(1)
            client.cookie = "new-cookie"
            return "new-cookie"

        with patch.object(client.session, "request", side_effect=fake_request), \
             patch.object(client, "get_signed_cookie", side_effect=fake_cookie):
            data = client.get_user()
        self.assertEqual(data["userGamedata"]["rank"], 5)
        self.assertEqual(len(cookie_calls), 1)
        self.assertEqual(client.cookie, "new-cookie")


class TestTutorialAndLive(unittest.TestCase):
    def _authed_client(self):
        client = SekaiClient()
        client.user_id = 111
        client.credential = "cred"
        client.session_token = "tok123"
        client.cookie = "CloudFront-Policy=P"
        return client

    def test_tutorial_patch_sends_status_dict(self):
        client = self._authed_client()
        sent = {}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            sent["method"] = method
            sent["url"] = url
            sent["payload"] = decrypt(data)
            return FakeResp(200, enc_body({"updatedResources": {"userTutorial": {"tutorialStatus": "opening_1"}}}))

        with patch.object(client.session, "request", side_effect=fake_request):
            resp = client.tutorial_patch("opening_1")
        self.assertEqual(sent["method"], "PATCH")
        self.assertTrue(sent["url"].endswith("/user/111/tutorial"))
        # プローブと同じ dict 形式のボディ (文字列そのものではない)。
        self.assertEqual(sent["payload"], {"tutorialStatus": "opening_1"})
        self.assertEqual(resp["updatedResources"]["userTutorial"]["tutorialStatus"], "opening_1")

    def test_live_start_uses_image_without_custom_score(self):
        client = self._authed_client()
        sent = {}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            sent["method"] = method
            sent["url"] = url
            sent["payload"] = decrypt(data)
            return FakeResp(200, enc_body({"userLiveId": "live-uuid-1", "skills": []}))

        with patch.object(client.session, "request", side_effect=fake_request):
            resp = client.live_start()
        self.assertEqual(sent["method"], "POST")
        self.assertTrue(sent["url"].endswith("/user/111/live"))
        self.assertEqual(sent["payload"]["musicCategoryName"], "image")
        self.assertNotIn("customMusicScoreId", sent["payload"])
        self.assertFalse(sent["payload"]["isAuto"])
        self.assertEqual(resp["userLiveId"], "live-uuid-1")

    def test_live_start_without_user_live_id_raises(self):
        client = self._authed_client()

        def fake_request(method, url, data=None, headers=None, timeout=None):
            return FakeResp(200, enc_body({"updatedResources": {}}))

        with patch.object(client.session, "request", side_effect=fake_request):
            with self.assertRaises(SekaiApiError):
                client.live_start()

    def test_live_clear_payload(self):
        client = self._authed_client()
        sent = {}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            sent["method"] = method
            sent["url"] = url
            sent["payload"] = decrypt(data)
            return FakeResp(200, enc_body({"score": 80000, "beforeEventPoint": 503,
                                           "afterEventPoint": 1006}))

        with patch.object(client.session, "request", side_effect=fake_request):
            resp = client.live_clear("live-uuid-1")
        self.assertEqual(sent["method"], "PUT")
        self.assertTrue(sent["url"].endswith("/user/111/live/live-uuid-1"))
        self.assertEqual(sent["payload"]["score"], 80000)
        self.assertEqual(sent["payload"]["perfectCount"], 220)
        self.assertEqual(sent["payload"]["maxCombo"], 220)
        self.assertEqual(sent["payload"]["musicCategoryName"], "image")
        self.assertEqual(resp["score"], 80000)

    def test_run_live_once_waits_60s_before_clear(self):
        import time as time_module

        client = self._authed_client()
        calls = []

        def fake_start(**kwargs):
            calls.append("start")
            return {"userLiveId": "live-uuid-1"}

        def fake_clear(user_live_id, score=80000, **kwargs):
            calls.append("clear")
            calls.append(("clear_kwargs", kwargs))
            return {"beforeEventPoint": 0, "afterEventPoint": 503,
                    "userExpResult": {"beforeTotalExp": 0, "afterTotalExp": 200}}

        slept = []
        with patch.object(client, "live_start", side_effect=fake_start), \
             patch.object(client, "live_clear", side_effect=fake_clear), \
             patch.object(time_module, "sleep", side_effect=lambda s: slept.append(s)):
            out = client.run_live_once()
        self.assertEqual(calls[0], "start")
        self.assertEqual(calls[1], "clear")
        # クリア時に総ノーツ数 (Tell Your World easy = 220) を渡すこと。
        self.assertEqual(calls[2][1], {"perfect_count": 220, "max_combo": 220,
                                        "tap_count": 220})
        # 待機が 1 回呼ばれること (開始とクリアの間)。
        # 実サーバーで 60 秒待機のクリアが 200 になることを確認済み (2026-11-29)。
        # v2.3.12 から待機は 60〜63 秒のランダム (ユーザー指定の許容範囲)。
        self.assertEqual(len(slept), 1)
        self.assertGreaterEqual(slept[0], 60)
        self.assertLessEqual(slept[0], 63)
        self.assertEqual(out["userLiveId"], "live-uuid-1")
        self.assertEqual(out["eventPointGain"], 503)


class TestReadStory(unittest.TestCase):
    def _client(self):
        client = SekaiClient()
        client.user_id = 111
        return client

    def test_read_200(self):
        client = self._client()
        body = {"updatedResources": {},
                "obtainedResources": [{"resourceType": "jewel", "quantity": 50}]}
        with patch.object(client, "_request", return_value=body) as m:
            out = client.read_story("unit_story", 50001)
        self.assertEqual(out["result"], "read")
        self.assertEqual(out["response"], body)
        m.assert_called_once()
        args = m.call_args[0]
        self.assertEqual(args[0], "POST")
        self.assertTrue(args[1].endswith("/user/111/story/unit_story/episode/50001"))

    def test_read_204_already_read(self):
        client = self._client()
        with patch.object(client, "_request",
                          side_effect=SekaiApiError("HTTP 204", status=204, body=None)):
            out = client.read_story("unit_story", 50001)
        self.assertEqual(out["result"], "already_read")

    def test_read_409_before_unread(self):
        client = self._client()
        err_body = {"httpStatus": 409, "errorCode": "", "errorMessage": ""}
        with patch.object(client, "_request",
                          side_effect=SekaiApiError("HTTP 409", status=409, body=err_body)):
            out = client.read_story("unit_story", 4)
        self.assertEqual(out["result"], "before_unread")
        self.assertEqual(out["response"], err_body)

    def test_read_403_not_ready(self):
        client = self._client()
        err_body = {"httpStatus": 403, "errorCode": "", "errorMessage": ""}
        with patch.object(client, "_request",
                          side_effect=SekaiApiError("HTTP 403", status=403, body=err_body)):
            out = client.read_story("event_story", 1000002)
        self.assertEqual(out["result"], "not_ready")

    def test_read_403_session_error_reraises(self):
        client = self._client()
        err_body = {"httpStatus": 403, "errorCode": "session_error", "errorMessage": ""}
        with patch.object(client, "_request",
                          side_effect=SekaiApiError("HTTP 403", status=403, body=err_body)):
            with self.assertRaises(SekaiApiError):
                client.read_story("unit_story", 50001)


class TestPresentsMissions(unittest.TestCase):
    def _client(self):
        client = SekaiClient()
        client.user_id = 111
        return client

    def test_receive_presents_payload(self):
        client = self._client()
        sent = {}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            sent["method"] = method
            sent["url"] = url
            sent["payload"] = decrypt(data)
            return FakeResp(200, enc_body({"receivedUserPresents": [{"presentId": "a"}]}))

        client.session_token = "tok123"
        client.cookie = "CloudFront-Policy=P"
        client.credential = "cred"
        with patch.object(client.session, "request", side_effect=fake_request):
            resp = client.receive_presents(["a", "b"])
        self.assertEqual(sent["method"], "POST")
        self.assertTrue(sent["url"].endswith("/user/111/present"))
        self.assertEqual(sent["payload"], {"presentIds": ["a", "b"]})
        self.assertEqual(len(resp["receivedUserPresents"]), 1)

    def test_receive_missions_payload(self):
        client = self._client()
        sent = {}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            sent["method"] = method
            sent["url"] = url
            sent["payload"] = decrypt(data)
            return FakeResp(200, enc_body({"obtainedRewards": [{"resourceType": "jewel", "quantity": 100}]}))

        client.session_token = "tok123"
        client.cookie = "CloudFront-Policy=P"
        client.credential = "cred"
        with patch.object(client.session, "request", side_effect=fake_request):
            resp = client.receive_missions("beginner_mission_v2", [16, 17])
        self.assertEqual(sent["method"], "PUT")
        self.assertTrue(sent["url"].endswith("/user/111/mission/beginner_mission_v2"))
        self.assertEqual(sent["payload"]["missionIds"], [16, 17])
        self.assertEqual(sent["payload"]["eventMissionSelectableRewardId"], 0)
        self.assertFalse(sent["payload"]["isClosedEventMissionSelectableReward"])
        self.assertEqual(resp["obtainedRewards"][0]["quantity"], 100)


class TestSessionErrorRetry(unittest.TestCase):
    def test_session_error_reauths_and_retries_once(self):
        client = SekaiClient()
        client.user_id = 111
        client.credential = "cred"
        client.session_token = "tok-old"
        client.cookie = "old-cookie"
        calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            calls.append((method, url, (headers or {}).get("X-Session-Token")))
            if url.endswith("/user/111/auth?refreshUpdatedResources=False"):
                return FakeResp(200, enc_body({"sessionToken": "tok-new",
                                               "suiteMasterSplitPath": []}))
            if url == "https://issue.sekai.colorfulpalette.org/api/signature":
                return FakeResp(200, enc_body({}), headers={
                    "Set-Cookie": "CloudFront-Policy=NEW; Path=/, CloudFront-Signature=S; Path=/, "
                                  "CloudFront-Key-Pair-Id=K; Path=/"})
            if url.endswith("/suite/user/111"):
                if (headers or {}).get("X-Session-Token") == "tok-old":
                    return FakeResp(200, enc_body({"httpStatus": 403, "errorCode": "session_error",
                                                   "errorMessage": ""}))
                return FakeResp(200, enc_body({"userGamedata": {"rank": 2}}))
            raise AssertionError(f"unexpected url {url}")

        with patch.object(client.session, "request", side_effect=fake_request):
            data = client.get_user()
        self.assertEqual(data["userGamedata"]["rank"], 2)
        self.assertEqual(client.session_token, "tok-new")
        self.assertIn("CloudFront-Policy=NEW", client.cookie)
        # auth と Cookie 取得がそれぞれ 1 回ずつ呼ばれたこと。
        self.assertEqual(sum(1 for c in calls if c[1].endswith("/auth?refreshUpdatedResources=False")), 1)
        self.assertEqual(sum(1 for c in calls if c[1].endswith("/api/signature")), 1)

    def test_session_error_twice_raises(self):
        client = SekaiClient()
        client.user_id = 111
        client.credential = "cred"
        client.session_token = "tok-old"
        client.cookie = "old-cookie"

        def fake_request(method, url, data=None, headers=None, timeout=None):
            if url.endswith("/auth?refreshUpdatedResources=False"):
                return FakeResp(200, enc_body({"sessionToken": "tok-new",
                                               "suiteMasterSplitPath": []}))
            if url.endswith("/api/signature"):
                return FakeResp(200, enc_body({}), headers={
                    "Set-Cookie": "CloudFront-Policy=NEW; Path=/, CloudFront-Signature=S; Path=/, "
                                  "CloudFront-Key-Pair-Id=K; Path=/"})
            return FakeResp(200, enc_body({"httpStatus": 403, "errorCode": "session_error",
                                           "errorMessage": ""}))

        with patch.object(client.session, "request", side_effect=fake_request):
            with self.assertRaises(SekaiApiError) as cm:
                client.get_user()
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(cm.exception.body.get("errorCode"), "session_error")

    def test_cloudfront_403_body_not_treated_as_session_error(self):
        # 復号できない 403 は CloudFront 扱いで、Cookie 再取得のリトライになる。
        client = SekaiClient()
        client.user_id = 111
        client.credential = "cred"
        client.session_token = "tok123"
        client.cookie = "old-cookie"
        cookie_calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            if url.endswith("/suite/user/111"):
                if headers.get("Cookie") == "old-cookie":
                    return FakeResp(403, b"<?xml version=\"1.0\"?><Error><Code>MissingKey</Code></Error>")
                return FakeResp(200, enc_body({"userGamedata": {"rank": 5}}))
            raise AssertionError(f"unexpected url {url}")

        def fake_cookie():
            cookie_calls.append(1)
            client.cookie = "new-cookie"
            return "new-cookie"

        with patch.object(client.session, "request", side_effect=fake_request), \
             patch.object(client, "get_signed_cookie", side_effect=fake_cookie):
            data = client.get_user()
        self.assertEqual(data["userGamedata"]["rank"], 5)
        self.assertEqual(len(cookie_calls), 1)


class TestReadAllStories(unittest.TestCase):
    def test_progress_counts_mixed_statuses(self):
        client = SekaiClient()
        client.user_id = 111
        master = {
            "unitStories": [{"chapters": [{"episodes": [{"id": 1}, {"id": 2}]}]}],
            "specialStories": [{"episodes": [{"id": 10}]}],
            "eventStories": [{"eventStoryEpisodes": [{"id": 100, "episodeNo": 1},
                                                     {"id": 101, "episodeNo": 2}]}],
        }
        jewel50 = {"updatedResources": {},
                   "obtainedResources": [{"resourceType": "jewel", "quantity": 50}]}
        # 列挙は unit 1,2 / special 10 / event 100 の 4 話
        # (event 101 は episodeNo=2 なので first_only では来ない)。
        results = [
            {"result": "read", "response": jewel50},       # unit 1
            {"result": "already_read", "response": None},   # unit 2
            {"result": "before_unread", "response": {}},    # special 10 (2 回目で読める)
            {"result": "not_ready", "response": {}},        # event 100
        ]
        records = []
        calls = {"n": 0}

        def fake_read(story_type, episode_id, user_id=None):
            calls["n"] += 1
            if calls["n"] == 5:
                # 2 回目 (special 10 のリトライ) は読了。
                return {"result": "read", "response": jewel50}
            return results[calls["n"] - 1]

        with patch.object(client, "read_story", side_effect=fake_read):
            out = client.read_all_stories(
                master, record_callback=lambda r: records.append(r))
        progress = out["progress"]
        self.assertEqual(progress["read"], 2)        # unit 1 + special 10 (リトライ)
        self.assertEqual(progress["skipped"], 1)     # unit 2 (204)
        self.assertEqual(progress["not_ready"], 1)   # event 100 (403)
        self.assertEqual(progress["error"], 0)
        self.assertEqual(progress["by_type"]["unit_story"]["read"], 1)
        self.assertEqual(progress["by_type"]["special_story"]["read"], 1)
        self.assertEqual(progress["by_type"]["event_story"]["not_ready"], 1)
        self.assertEqual(out["crystals"], 100)
        # 記録は 4 話 (1 回目) + リトライ 1 件。
        self.assertEqual(len(records), 5)
        self.assertEqual(records[-1]["pass"], 2)
        self.assertEqual(records[-1]["result"], "read")

    def test_progress_total_is_first_only_count(self):
        # 進捗イベントの total はフローが読む話数 (first_only)。
        # 全話 2071 ではなく unit + special + event 第1話の件数。
        client = SekaiClient()
        client.user_id = 111
        master = {
            "unitStories": [{"chapters": [{"episodes": [{"id": 1}, {"id": 2}]}]}],
            "specialStories": [{"episodes": [{"id": 10}]}],
            "eventStories": [{"eventStoryEpisodes": [{"id": 100, "episodeNo": 1},
                                                     {"id": 101, "episodeNo": 2}]}],
        }
        seen = []

        def fake_read(story_type, episode_id, user_id=None):
            return {"result": "read",
                    "response": {"obtainedResources": [
                        {"resourceType": "jewel", "quantity": 50}]}}

        with patch.object(client, "read_story", side_effect=fake_read):
            out = client.read_all_stories(
                master, progress_callback=lambda info: seen.append(info))
        expected = len(list(SekaiClient.iter_story_episodes(master, "first_only")))
        self.assertEqual(expected, 4)
        totals = {info["total"] for info in seen if info.get("stage") == "story"}
        self.assertEqual(totals, {4})
        self.assertEqual(out["crystals"], 200)

    def test_restart_deferred_type_not_counted_in_pass1(self):
        # 再開の再現: unit 全話が skip 済みで、deferred に unit の話だけが残る。
        # 旧コードは by_type["unit_story"] の直書きで KeyError になった
        # (2026-11-29 の全話検証が pass 2 の最初で落ちた原因)。
        client = SekaiClient()
        client.user_id = 111
        master = {
            "unitStories": [{"chapters": [{"episodes": [{"id": 1}, {"id": 2}]}]}],
            "specialStories": [],
            "eventStories": [{"eventStoryEpisodes": [{"id": 100, "episodeNo": 1}]}],
        }
        jewel50 = {"updatedResources": {},
                   "obtainedResources": [{"resourceType": "jewel", "quantity": 50}]}

        def fake_read(story_type, episode_id, user_id=None):
            if (story_type, episode_id) == ("event_story", 100):
                return {"result": "not_ready", "response": {}}
            # deferred の unit 1 は 2 回目で読める。
            return {"result": "read", "response": jewel50}

        records = []
        with patch.object(client, "read_story", side_effect=fake_read):
            out = client.read_all_stories(
                master, record_callback=lambda r: records.append(r),
                skip={("unit_story", 1), ("unit_story", 2)},
                deferred=[("unit_story", 1)])
        progress = out["progress"]
        self.assertEqual(progress["read"], 1)
        self.assertEqual(progress["not_ready"], 1)  # event 100
        self.assertEqual(progress["by_type"]["unit_story"]["read"], 1)
        self.assertEqual(progress["by_type"]["event_story"]["not_ready"], 1)
        self.assertEqual(out["crystals"], 50)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[-1]["pass"], 2)
        self.assertEqual(records[-1]["result"], "read")

    def test_restart_deferred_still_unread_counts_not_ready(self):
        # 再開で pass 1 を飛ばした話が 2 回目でも未読のままなら、
        # not_ready として数える (pass 1 で数えていない分)。
        client = SekaiClient()
        client.user_id = 111
        master = {
            "unitStories": [{"chapters": [{"episodes": [{"id": 1}]}]}],
            "specialStories": [],
            "eventStories": [],
        }

        def fake_read(story_type, episode_id, user_id=None):
            return {"result": "before_unread", "response": {}}

        with patch.object(client, "read_story", side_effect=fake_read):
            out = client.read_all_stories(
                master, skip={("unit_story", 1)},
                deferred=[("unit_story", 1)])
        progress = out["progress"]
        self.assertEqual(progress["not_ready"], 1)
        self.assertEqual(progress["by_type"]["unit_story"]["not_ready"], 1)

    def test_iter_event_episodes_first_only_vs_all(self):
        master = {"unitStories": [], "specialStories": [],
                  "eventStories": [{"eventStoryEpisodes": [{"id": 100, "episodeNo": 1},
                                                           {"id": 101, "episodeNo": 2}]}]}
        first = list(SekaiClient.iter_story_episodes(master, "first_only"))
        all_eps = list(SekaiClient.iter_story_episodes(master, "all"))
        self.assertEqual(first, [("event_story", 100)])
        self.assertEqual(all_eps, [("event_story", 100), ("event_story", 101)])


class TestRunStoneFlow(unittest.TestCase):
    def test_flow_aggregates_progress_and_crystals(self):
        client = SekaiClient()
        client.user_id = 111
        master = {
            "unitStories": [{"chapters": [{"episodes": [{"id": 1}]}]}],
            "specialStories": [],
            "eventStories": [{"eventStoryEpisodes": [{"id": 100, "episodeNo": 1}]}],
        }
        user0 = {"userTutorial": {"tutorialStatus": "start"},
                 "userChargedCurrency": {"free": 0, "paid": 0}}
        user_presents = {"userPresents": [{"presentId": "p1"}, {"presentId": "p2"}]}
        user_missions = {"userMissionStatuses": [
            {"missionType": "beginner_mission_v2", "missionId": 16, "missionStatus": "achieved"},
            {"missionType": "live_mission", "missionId": 16207, "missionStatus": "received"},
        ]}
        user1 = {"userChargedCurrency": {"free": 5000, "paid": 0}}
        # 楽曲購入用 (buy_all_music が get_user を 1 回呼ぶ)。
        user_music = {"userMusics": [], "userMaterials": []}
        get_user_calls = {"n": 0}

        def fake_get_user(user_id=None):
            get_user_calls["n"] += 1
            return [user0, user_presents, user_missions, user_music, user1][get_user_calls["n"] - 1]

        jewel50 = {"obtainedResources": [{"resourceType": "jewel", "quantity": 50}]}
        story_results = iter([
            {"result": "read", "response": jewel50},
            {"result": "read", "response": jewel50},
        ])
        with patch.object(client, "get_user", side_effect=fake_get_user), \
             patch.object(client, "tutorial_patch", return_value={}), \
             patch.object(client, "run_live_once", return_value={"eventPointGain": 503}), \
             patch.object(client, "read_story", side_effect=lambda *a, **k: next(story_results)), \
             patch.object(client, "receive_presents",
                          return_value={"receivedUserPresents": [{"presentId": "p1"}, {"presentId": "p2"}]}), \
             patch.object(client, "receive_missions", return_value={}):
            out = client.run_stone_flow(master=master)
        self.assertEqual(out["crystals"], 5000)
        self.assertEqual(out["crystalsBefore"], 0)
        self.assertEqual(out["crystalsGained"], 5000)
        self.assertEqual(out["presentsReceived"], 2)
        self.assertEqual(out["missionsReceived"], {"beginner_mission_v2": 1})
        self.assertEqual(out["progress"]["read"], 2)
        self.assertEqual(out["live"]["eventPointGain"], 503)


class TestStoreMaster(unittest.TestCase):
    def test_find_master_and_set_master(self):
        import tempfile
        from store import AccountStore

        with tempfile.TemporaryDirectory() as tmp:
            store = AccountStore(key_path=f"{tmp}/key.bin",
                                 store_path=f"{tmp}/accounts.json.enc")
            self.assertIsNone(store.find_master())
            store.add({"userId": 1})
            store.add({"userId": 2, "role": "other"})
            self.assertIsNone(store.find_master())
            kept, old = store.set_master({"userId": 3})
            self.assertIsNone(old)
            self.assertEqual(store.find_master()["userId"], 3)
            self.assertEqual(len(kept), 3)
            kept, old = store.set_master({"userId": 4})
            self.assertEqual(old["userId"], 3)
            self.assertEqual(store.find_master()["userId"], 4)
            self.assertEqual(len(store.load()), 3)


class TestBotLog(unittest.TestCase):
    def test_format_event(self):
        import botlog

        line = botlog.format_event(123, "ライブ", "失敗", cause="boom",
                                   status=409, error_code="invalid_live",
                                   note="メモ")
        self.assertIn("userId=123", line)
        self.assertIn("stage=ライブ", line)
        self.assertIn("result=失敗", line)
        self.assertIn("cause=boom", line)
        self.assertIn("status=409", line)
        self.assertIn("errorCode=invalid_live", line)
        self.assertIn("note=メモ", line)

    def test_log_event_writes_file(self):
        import tempfile
        import botlog

        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/bot.log"
            line = botlog.log_event(111, "登録", "成功", log_path=path)
            line2 = botlog.log_event(111, "ライブ", "失敗", cause="x",
                                     status=500, log_path=path)
            with open(path, encoding="utf-8") as f:
                content = f.read()
            self.assertIn(line, content)
            self.assertIn(line2, content)
            self.assertEqual(len(content.strip().split("\n")), 2)

    def test_log_error_extracts_status_and_code(self):
        import tempfile
        import botlog

        err_body = {"httpStatus": 403, "errorCode": "session_error", "errorMessage": ""}
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/bot.log"
            line = botlog.log_error(111, "ライブ",
                                    SekaiApiError("HTTP 403", status=403, body=err_body),
                                    log_path=path)
            self.assertIn("status=403", line)
            self.assertIn("errorCode=session_error", line)
            self.assertIn("stage=ライブ", line)
            self.assertIn("result=失敗", line)

    def test_build_stone_summary_text(self):
        import datetime
        import botlog

        now = datetime.datetime(2026, 11, 29, 15, 0,
                                tzinfo=datetime.timezone(datetime.timedelta(hours=9)))
        made = [{"userId": 111, "inheritId": "Ab12Cd34Ef56Gh78",
                 "password": "a1b2c3d4", "crystals": 21000},
                {"userId": 222, "inheritId": "Xy98Wv76Ut54Rs32",
                 "password": "e5f6g7h8", "crystals": 20000}]
        stopped = [{"userId": 333, "stage": "ライブ",
                    "cause": "HTTP 500 (status=500)"}]
        text, filename = botlog.build_stone_summary_text(made, stopped, now=now)
        self.assertEqual(filename, "石20000垢3個.txt")
        self.assertIn("userId: 111", text)
        self.assertIn("クリスタル: 21000", text)
        self.assertIn("[3] (停止)", text)
        self.assertIn("userId: 333", text)
        self.assertIn("止まった工程: ライブ", text)
        self.assertIn("原因: HTTP 500 (status=500)", text)

    def test_build_stone_summary_text_no_success(self):
        import botlog

        text, filename = botlog.build_stone_summary_text(
            [], [{"userId": None, "stage": "登録", "cause": "通信エラー"}])
        self.assertEqual(filename, "石0垢1個.txt")
        self.assertIn("不明 (登録前に失敗)", text)


class TestStoneFlowLogging(unittest.TestCase):
    def _client_with_mocks(self, live_side_effect=None, tutorial_side_effect=None):
        client = SekaiClient()
        client.user_id = 111
        master = {
            "unitStories": [{"chapters": [{"episodes": [{"id": 1}]}]}],
            "specialStories": [],
            "eventStories": [],
        }
        user0 = {"userTutorial": {"tutorialStatus": "start"},
                 "userChargedCurrency": {"free": 0, "paid": 0}}
        user_presents = {"userPresents": []}
        user_missions = {"userMissionStatuses": []}
        user1 = {"userChargedCurrency": {"free": 100, "paid": 0}}
        # 楽曲購入用 (buy_all_music が get_user を 1 回呼ぶ)。
        user_music = {"userMusics": [], "userMaterials": []}
        get_user_calls = {"n": 0}

        def fake_get_user(user_id=None):
            get_user_calls["n"] += 1
            return [user0, user_presents, user_missions, user_music, user1][get_user_calls["n"] - 1]

        patches = [
            patch.object(client, "get_user", side_effect=fake_get_user),
            patch.object(client, "tutorial_patch",
                         side_effect=tutorial_side_effect),
            patch.object(client, "run_live_once",
                         side_effect=live_side_effect),
            patch.object(client, "read_story",
                         return_value={"result": "read",
                                       "response": {"obtainedResources": []}}),
            patch.object(client, "receive_presents",
                         return_value={"receivedUserPresents": []}),
            patch.object(client, "receive_missions", return_value={}),
        ]
        return client, master, patches

    def test_flow_emits_log_events(self):
        client, master, patches = self._client_with_mocks(
            live_side_effect=lambda **k: {"eventPointGain": 503},
            tutorial_side_effect=lambda status, **k: {})
        events = []
        for p in patches:
            p.start()
        try:
            out = client.run_stone_flow(master=master, log_callback=events.append)
        finally:
            for p in patches:
                p.stop()
        stages = [(e["stage"], e["result"]) for e in events]
        self.assertIn(("チュートリアル", "成功"), stages)
        self.assertIn(("ライブ", "成功"), stages)
        self.assertIn(("ストーリー", "完了"), stages)
        self.assertTrue(all(e.get("userId") == 111 for e in events))
        self.assertEqual(out["crystals"], 100)

    def test_live_failure_logs_and_raises(self):
        client, master, patches = self._client_with_mocks(
            live_side_effect=SekaiApiError("HTTP 500", status=500, body=None),
            tutorial_side_effect=lambda status, **k: {})
        events = []
        for p in patches:
            p.start()
        try:
            with self.assertRaises(SekaiApiError):
                client.run_stone_flow(master=master, log_callback=events.append)
        finally:
            for p in patches:
                p.stop()
        live_failures = [e for e in events
                         if e["stage"] == "ライブ" and e["result"] == "失敗"]
        self.assertEqual(len(live_failures), 1)
        self.assertEqual(live_failures[0]["status"], 500)
        self.assertIn("中断", live_failures[0]["note"])

    def test_tutorial_409_logs_skip_and_continues(self):
        calls = {"n": 0}

        def fake_tutorial(status, **kwargs):
            calls["n"] += 1
            if status == "opening_1":
                raise SekaiApiError("HTTP 409", status=409, body=None)
            return {}

        client, master, patches = self._client_with_mocks(
            live_side_effect=lambda **k: {"eventPointGain": 503},
            tutorial_side_effect=fake_tutorial)
        events = []
        for p in patches:
            p.start()
        try:
            out = client.run_stone_flow(master=master, log_callback=events.append)
        finally:
            for p in patches:
                p.stop()
        skips = [e for e in events
                 if e["stage"] == "チュートリアル" and e["result"] == "スキップ"]
        self.assertEqual(len(skips), 1)
        self.assertEqual(skips[0]["status"], 409)
        self.assertEqual(out["crystals"], 100)


if __name__ == "__main__":
    unittest.main()
