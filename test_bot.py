"""Offline tests: no network or keys needed. Run: python -m unittest"""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import bot
import channels


REAL_GEMINI = bot.gemini


class Fake:
    def __init__(self):
        self.inbox, self.sent, self.fail_after = [], [], None

    def poll(self, state, seconds):
        texts, self.inbox = self.inbox, []
        return texts

    def send(self, state, text):
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            raise bot.ApiError(503, "down")
        self.sent.append(text)

    def typing(self, state):
        pass


class BotTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = datetime(2026, 12, 1, 11, 0).timestamp()
        self.reply, self.prompts = "haan bol", []
        for target, name, value in [
            (bot, "STATE_FILE", Path(folder.name) / "s.json"), (bot, "ZONE", None),
            (bot, "gemini", self.gemini), (bot, "NUDGES", "30-60,240-420"),
            (bot, "BOT_NAME", "Joseph"),
            (bot, "CHECKINS", "breakfast=09:00,lunch=13:15,evening=17:45,dinner=20:45"),
            (bot.time, "time", lambda: self.now), (bot.time, "sleep", lambda s: None),
        ]:
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.ch, self.state = Fake(), {**bot.new_state(), "owner": 1}

    def gemini(self, system, contents):
        self.prompts.append(contents)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def go(self, seconds=0):
        self.now += seconds
        bot.step(self.ch, self.state)

    def say(self, *texts):
        self.ch.inbox = list(texts)
        self.go()

    def at(self, hour, minute=0):
        self.now = datetime(2026, 12, 1, hour, minute).timestamp()

    def run_for(self, seconds):
        for _ in range(seconds // 5):
            self.go(5)

    def test_burst_gets_one_reply(self):
        self.say("hey")
        self.say("wassup")
        self.go(10)
        self.assertEqual(self.ch.sent, ["haan bol"])
        self.assertEqual(len(self.prompts), 1)

    def test_whole_day_sends_four_checkins_once_each(self):
        self.at(6)
        with patch.object(bot, "NUDGES", ""):
            for _ in range(17 * 60):
                self.go(60)
        self.assertEqual(len(self.ch.sent), 4)
        self.assertEqual(set(self.state["done"]), {"breakfast", "lunch", "evening", "dinner"})

    def test_nudge_30_to_60s_then_once_more_then_silence(self):
        self.at(13, 45)
        self.go()
        self.run_for(25)
        self.assertEqual(len(self.ch.sent), 1)
        self.run_for(45)
        self.assertEqual(len(self.ch.sent), 2)
        self.run_for(1800)
        self.assertEqual(len(self.ch.sent), 3)

    def test_reply_stops_nudges(self):
        self.at(13, 45)
        self.go()
        self.say("haan kha liya")
        self.run_for(1800)
        self.assertEqual(len(self.ch.sent), 2)  # check-in and one answer

    def test_chat_question_is_followed_up_but_statement_is_not(self):
        self.say("hi")
        self.run_for(300)
        self.assertEqual(len(self.ch.sent), 1)
        self.reply = "kya hua?"
        self.say("sad")
        self.run_for(80)
        self.assertEqual(len(self.ch.sent), 3)

    def test_pause_tag_hidden_and_blocks_checkins(self):
        self.at(12, 50)
        self.reply = "ok later?\n[pause:120]"
        self.say("in a meeting")
        self.run_for(3600)
        self.assertEqual(self.ch.sent, ["ok later?"])

    def test_no_interrupting_live_chat_and_missed_ones_are_skipped(self):
        self.at(13, 45)
        bot.remember(self.state, "user", "x")
        self.assertIsNone(bot.due_checkin(self.state, self.now))
        self.at(16)
        self.assertIsNone(bot.due_checkin(self.state, self.now))

    def test_ignored_checkins_stop_nudging(self):
        self.state["ignored"] = bot.IGNORED_LIMIT
        self.at(13, 45)
        self.go()
        self.run_for(1800)
        self.assertEqual(len(self.ch.sent), 1)

    def test_old_nudge_after_restart_is_dropped(self):
        self.state["nudge_due"] = self.now - 5000
        self.go()
        self.assertEqual((self.ch.sent, self.state["nudge_due"]), ([], 0))

    def test_failed_reply_retries_silently(self):
        self.reply = bot.ApiError(429, "limit")
        self.say("hi")
        self.go(10)
        self.assertEqual(self.ch.sent, [])
        self.reply = "yo"
        self.run_for(70)
        self.assertEqual(self.ch.sent, ["yo"])

    def test_partial_delivery_is_not_resent(self):
        self.reply, self.ch.fail_after = "one\ntwo", 1
        self.say("hi")
        self.run_for(300)
        self.assertEqual(self.ch.sent, ["one"])
        self.assertEqual(self.state["history"][-1]["text"], "one")

    def test_bubbles_look_human(self):
        self.assertEqual(bot.to_bubbles("Joseph: **arre** wow.\n- acha — nice...\n[pause:9999]"),
                         (["arre wow", "acha, nice..."], 720))
        self.assertEqual(len(bot.to_bubbles("a / b\nc\nd\ne")[0]), 3)

    def test_struggling_model_is_tried_last(self):
        calls = []

        def post(url, *args, **kwargs):
            calls.append(url.split("models/")[1].split(":")[0])
            if calls[-1] == "main":
                raise bot.ApiError(503, "busy")
            return {"candidates": [{"content": {"parts": [
                {"text": "secret", "thought": True}, {"text": "yo"}]}}]}

        with patch.object(bot, "post_json", post), patch.object(bot, "MODELS", ["main", "backup"]), \
                patch.object(bot, "resting", {}):
            self.assertEqual(REAL_GEMINI("s", []), "yo")
            self.assertEqual(REAL_GEMINI("s", []), "yo")
            self.assertEqual(calls, ["main", "backup", "backup"])
            self.now += 601
            REAL_GEMINI("s", [])
        self.assertEqual(calls[3:], ["main", "backup"])

    def test_commands_and_state_saved(self):
        self.say("/quiet")
        self.at(13, 45)
        self.assertIsNone(bot.due_checkin(self.state, self.now))
        self.say("/resume")
        self.say("/ping")
        self.assertEqual(self.ch.sent[-1], "haan bol")
        self.say("/forget")
        self.assertEqual(bot.load_state(), self.state)
        self.assertEqual(self.state["history"], [])

    def test_old_version_state_loads(self):
        bot.STATE_FILE.write_text('{"owner": 5, "next_ping": 1, "unanswered": 0, "history": []}')
        self.assertEqual(bot.load_state()["owner"], 5)

    def test_telegram_only_listens_to_owner(self):
        with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "t"}):
            tg = channels.Telegram()

        def msg(who, text):
            return [{"update_id": 1, "message": {
                "chat": {"id": who, "type": "private"}, "text": text}}]

        state = bot.new_state()
        for who, text, expected in [(2, "/start bad", []), (1, f"/start {tg.code}", ["hi"]),
                                    (2, "hey", []), (1, "yo", ["yo"])]:
            with patch.object(tg, "call", return_value=msg(who, text)):
                self.assertEqual(tg.poll(state, 0), expected)


if __name__ == "__main__":
    unittest.main()
