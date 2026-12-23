"""DM 進捗パネルの「更新」ボタン (DMProgressView.refresh) のテスト。

本物の discord.py を使って View を作り、interaction の defer() が
404 Unknown interaction (10062) で失敗する実サーバーの挙動を再現する。
10062 は defer() の前に 3 秒が過ぎたとき (Bot のイベントループが詰まった等) に
Discord が返すもので、修正前は bot.py:383 の defer() で例外になり
"discord.ui.view: Ignoring exception" が ERROR ログに出ていた。
修正後は defer() の失敗を握りつぶし、パネル自体は interaction の
トークンを使わず直接編集するため、クリックは必ずパネル更新につながる。
"""
import asyncio
import os
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

import bot as bot_module


def _not_found_10062():
    """Discord が返す本物の 10062 エラー (Unknown interaction)。"""
    resp = Mock()
    resp.status = 404
    resp.reason = "Not Found"
    err = discord.errors.NotFound(
        resp, {"message": "Unknown interaction", "code": 10062})
    assert err.code == 10062
    return err


class _FakeResponse:
    def __init__(self, fail_defer=False, fail_send=False):
        self.fail_defer = fail_defer
        self.fail_send = fail_send
        self.deferred = False
        self.sent = []

    async def defer(self):
        if self.fail_defer:
            raise _not_found_10062()
        self.deferred = True

    async def send_message(self, content, ephemeral=False):
        if self.fail_send:
            raise _not_found_10062()
        self.sent.append((content, ephemeral))


class _FakeMessage:
    def __init__(self):
        self.edits = []

    async def edit(self, content=None, view=None):
        self.edits.append((content, view))


class _FakeUser:
    def __init__(self, uid):
        self.id = uid


class _FakeInteraction:
    def __init__(self, user_id, response, message):
        self.user = _FakeUser(user_id)
        self.response = response
        self.message = message


def _make_view(owner_id=123):
    return bot_module.DMProgressView(
        owner_id=owner_id,
        render=lambda: "進捗テスト",
        is_done=lambda: False)


class TestDMProgressRefresh(unittest.TestCase):
    def _run(self, coro):
        loop = asyncio.get_event_loop_policy().new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    def test_refresh_expired_interaction_still_edits_panel(self):
        """defer() が 10062 で失敗しても、例外は出ずパネルが直接編集される。"""
        view = _make_view()
        response = _FakeResponse(fail_defer=True)
        message = _FakeMessage()
        interaction = _FakeInteraction(123, response, message)
        # 本物の View のボタン callback を呼ぶ (discord.py の実コード経由)。
        button = view.children[0]
        self._run(button.callback(interaction))
        self.assertFalse(response.deferred)
        self.assertEqual(len(message.edits), 1)
        self.assertEqual(message.edits[0][0], "進捗テスト")

    def test_refresh_normal_path(self):
        """通常時: defer() してパネルを編集する。"""
        view = _make_view()
        response = _FakeResponse()
        message = _FakeMessage()
        interaction = _FakeInteraction(123, response, message)
        button = view.children[0]
        self._run(button.callback(interaction))
        self.assertTrue(response.deferred)
        self.assertEqual(len(message.edits), 1)
        self.assertEqual(message.edits[0][0], "進捗テスト")

    def test_refresh_non_owner(self):
        """DM の持ち主以外はパネルを編集せず、ephemeral で断る。"""
        view = _make_view(owner_id=123)
        response = _FakeResponse()
        message = _FakeMessage()
        interaction = _FakeInteraction(999, response, message)
        button = view.children[0]
        self._run(button.callback(interaction))
        self.assertEqual(len(message.edits), 0)
        self.assertEqual(len(response.sent), 1)
        self.assertTrue(response.sent[0][1])  # ephemeral

    def test_refresh_non_owner_expired_interaction(self):
        """持ち主以外 + interaction 失効でも例外は出ない。"""
        view = _make_view(owner_id=123)
        response = _FakeResponse(fail_send=True)
        message = _FakeMessage()
        interaction = _FakeInteraction(999, response, message)
        button = view.children[0]
        self._run(button.callback(interaction))
        self.assertEqual(len(message.edits), 0)


if __name__ == "__main__":
    unittest.main()
