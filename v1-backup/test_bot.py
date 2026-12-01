"""Offline tests: no network or keys needed. Run: python -m unittest"""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import bot


class BotTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sent, self.calls, self.updates, self.fail = [], [], [], None
        for name, value in {
            "STATE_FILE": Path(folder.name) / "data.json", "post_json": self.fake,
            "WAKE_HOUR": 9, "SLEEP_HOUR": 23, "MIN_HOURS": 2, "MAX_HOURS": 5,
            "MODELS": ["main", "backup"],
        }.items():
            p = patch.object(bot, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.state = bot.new_state()

    def fake(self, url, body, headers=None, timeout=60):
        if "generateContent" in url:
            self.calls.append((url, body))
            if self.fail and self.fail(url):
                raise bot.ApiError(429, "limit")
            return {"candidates": [{"content": {"parts": [
                {"text": "secret", "thought": True}, {"text": "hello"}]}}]}
        if url.endswith("getUpdates"):
            result, self.updates = self.updates, []
            return {"result": result}
        if url.endswith("sendMessage"):
            self.sent.append((body["chat_id"], body["text"]))
        return {"result": True}

    def say(self, text, who=1):
        self.updates = [{"update_id": 7, "message": {
            "chat": {"id": who, "type": "private"}, "text": text}}]
        bot.step(self.state, "code")

    def pair(self):
        self.say("/start code")
        self.sent.clear()

    def test_pairing_and_strangers(self):
        self.say("/start wrong")
        self.assertIsNone(self.state["owner"])
        self.pair()
        self.assertEqual(self.state["owner"], 1)
        self.say("hi", who=2)
        self.assertEqual(self.sent, [])

    def test_reply_hides_thoughts_and_persists(self):
        self.pair()
        self.say("hi")
        self.assertEqual(self.sent, [(1, "hello")])
        self.assertEqual(self.calls[0][1]["contents"][0]["role"], "user")
        self.assertEqual(bot.load_state(), self.state)

    def test_backup_model_and_total_failure(self):
        self.pair()
        self.fail = lambda url: "main" in url
        self.say("hi")
        self.assertEqual(self.sent[-1][1], "hello")
        self.fail = lambda url: True
        self.say("hi")
        self.assertIn("glitched", self.sent[-1][1])

    def test_texts_first_then_stops_until_reply(self):
        self.pair()
        with patch.object(bot, "awake", return_value=True):
            for _ in range(6):
                self.state["next_ping"] = 0
                bot.step(self.state, "code")
            self.assertEqual(len(self.sent), 3)
            self.say("sorry, busy")
            self.assertEqual(self.state["unanswered"], 0)

    def test_failed_ping_is_retried(self):
        self.pair()
        self.state["next_ping"] = 0
        self.fail = lambda url: True
        with patch.object(bot, "awake", return_value=True):
            bot.step(self.state, "code")
        self.assertEqual((self.sent, self.state["unanswered"]), ([], 0))
        self.assertGreater(self.state["next_ping"], 0)

    def test_never_schedules_during_sleep(self):
        for hours in [(9, 23), (14, 2)]:
            with patch.object(bot, "WAKE_HOUR", hours[0]), patch.object(bot, "SLEEP_HOUR", hours[1]):
                for hour in range(24):
                    for _ in range(50):
                        now = datetime(2026, 12, 1, hour, 30).timestamp()
                        bot.schedule_ping(self.state, now)
                        self.assertTrue(bot.awake(self.state["next_ping"]))
                        self.assertGreater(self.state["next_ping"], now)

    def test_commands(self):
        self.pair()
        self.say("/quiet")
        self.state["next_ping"] = 0
        self.assertFalse(bot.ping_due(self.state, datetime(2026, 12, 1, 12).timestamp()))
        self.say("/resume")
        self.assertFalse(self.state["quiet"])
        self.say("/ping")
        self.assertEqual(self.sent[-1][1], "hello")
        self.say("/forget")
        self.assertEqual(self.state["history"], [])

    def test_memory_compaction(self):
        for i in range(61):
            bot.remember(self.state, "user", str(i))
        self.fail = lambda url: True
        bot.compact(self.state)
        self.assertEqual(len(self.state["history"]), 61)  # nothing lost on failure
        self.fail = None
        bot.compact(self.state)
        self.assertEqual((len(self.state["history"]), self.state["memory"]), (30, "hello"))


if __name__ == "__main__":
    unittest.main()
