"""Where messages travel: WhatsApp (through the bridge) or Telegram.

Each channel has poll(state, seconds) -> list of texts, send(state, text), typing(state).
"""
import http.client
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request


class ApiError(Exception):
    def __init__(self, code, message):
        super().__init__(f"HTTP {code}: {message}")
        self.code = code


def post_json(url, body, headers=None, timeout=60):
    request = urllib.request.Request(
        url, json.dumps(body).encode(),
        {"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read().decode(errors="replace")[:300]) from None
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise ApiError(0, str(e)) from None


class WhatsApp:
    """The bridge only passes on messages from OWNER_NUMBER."""

    def __init__(self):
        self.url = os.getenv("BRIDGE_URL", "http://127.0.0.1:8099")

    def start(self, state):
        state["owner"] = "whatsapp"
        print("Using WhatsApp through", self.url)

    def call(self, path, **body):
        return post_json(f"{self.url}/{path}", body, timeout=40)

    def poll(self, state, seconds):
        messages = self.call("inbox", after=state["offset"], wait=seconds)["messages"]
        if messages:
            state["offset"] = messages[-1]["id"]
        return [m["text"] for m in messages]

    def send(self, state, text):
        self.call("send", text=text)

    def typing(self, state):
        self.call("typing")


class Telegram:
    def __init__(self):
        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.code = secrets.token_urlsafe(12)
        if not self.token:
            sys.exit("Fill in TELEGRAM_BOT_TOKEN in .env first.")

    def call(self, method, **params):
        return post_json(f"https://api.telegram.org/bot{self.token}/{method}", params)["result"]

    def start(self, state):
        while True:
            try:
                name = self.call("getMe")["username"]
                break
            except ApiError as e:
                if e.code in (401, 404):
                    sys.exit("Telegram rejected the bot token. Check .env.")
                print("Waiting for internet...", e)
                time.sleep(15)
        print(f"Using Telegram as @{name}")
        if state["owner"] is None:
            print(f"To pair, open @{name}, press Start, then send:\n  /start {self.code}")

    def poll(self, state, seconds):
        texts = []
        updates = self.call("getUpdates", offset=state["offset"], timeout=seconds,
                            allowed_updates=["message"])
        for update in updates:
            state["offset"] = update["update_id"] + 1
            message = update.get("message", {})
            chat = message.get("chat", {})
            text = message.get("text") or message.get("caption") or ""
            if chat.get("type") != "private":
                continue
            if state["owner"] is None and text == f"/start {self.code}":
                state["owner"] = chat["id"]
                texts.append("hi")
                print("Paired.")
            elif state["owner"] is not None and chat["id"] == state["owner"]:
                texts.append(text or "[sent a photo, sticker or voice note you can't open]")
        return texts

    def send(self, state, text):
        self.call("sendMessage", chat_id=state["owner"], text=text[:4000])

    def typing(self, state):
        self.call("sendChatAction", chat_id=state["owner"], action="typing")
