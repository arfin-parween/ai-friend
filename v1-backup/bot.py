"""A Telegram AI friend that texts you first. Standard library only."""
import json
import os
import random
import secrets
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
STATE_FILE = BASE / "data.json"
HISTORY_LIMIT = 60   # when exceeded, older messages are condensed into memory
HISTORY_KEEP = 30
LOCK_PORT = 47653    # local only, used to detect a second copy
MAX_UNANSWERED = 3  # then stay silent until you write back


def load_env():
    path = BASE / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_env()
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")
MODELS = [os.getenv("GEMINI_MODEL", "gemini-3.8-flash"), "gemini-3.5-flash-lite"]
USER_NAME = os.getenv("USER_NAME", "Arfin")
BOT_NAME = os.getenv("BOT_NAME", "Mira")
MIN_HOURS = float(os.getenv("MIN_HOURS", "2"))
MAX_HOURS = float(os.getenv("MAX_HOURS", "5"))
WAKE_HOUR = int(os.getenv("WAKE_HOUR", "9"))
SLEEP_HOUR = int(os.getenv("SLEEP_HOUR", "23"))
PERSONA = os.getenv(
    "PERSONA",
    "warm, playful and curious, like a close friend. You tease gently and have opinions.",
)


class ApiError(Exception):
    def __init__(self, code, message):
        super().__init__(f"HTTP {code}: {message}")
        self.code = code


def post_json(url, body, headers=None, timeout=60):
    request = urllib.request.Request(
        url,
        json.dumps(body).encode(),
        {"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read().decode(errors="replace")[:300]) from None
    except (OSError, ValueError) as e:
        raise ApiError(0, str(e)) from None


# ---------- state ----------

def new_state():
    return {"owner": None, "offset": 0, "history": [], "memory": "",
            "next_ping": 0, "unanswered": 0, "quiet": False}


def load_state():
    if STATE_FILE.exists():
        return {**new_state(), **json.loads(STATE_FILE.read_text(encoding="utf-8"))}
    return new_state()


def save_state(state):
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE_FILE)


def remember(state, role, text):
    state["history"].append({"role": role, "text": text, "time": time.time()})


# ---------- scheduling ----------

def awake(t):
    if WAKE_HOUR == SLEEP_HOUR:
        return True
    hour = datetime.fromtimestamp(t).hour
    if WAKE_HOUR < SLEEP_HOUR:
        return WAKE_HOUR <= hour < SLEEP_HOUR
    return hour >= WAKE_HOUR or hour < SLEEP_HOUR


def schedule_ping(state, now=None):
    now = time.time() if now is None else now
    # Each ignored message makes the next one come later.
    hours = random.uniform(MIN_HOURS, MAX_HOURS) * (1 + state["unanswered"])
    target = now + hours * 3600
    if not awake(target):
        wake = datetime.fromtimestamp(target).replace(
            hour=WAKE_HOUR, minute=0, second=0, microsecond=0)
        if wake.timestamp() <= target:
            wake += timedelta(days=1)
        target = wake.timestamp() + random.uniform(0, 45 * 60)
    state["next_ping"] = target


def ping_due(state, now=None):
    now = time.time() if now is None else now
    return bool(state["owner"] and not state["quiet"]
                and state["unanswered"] < MAX_UNANSWERED
                and now >= state["next_ping"] and awake(now))


# ---------- Gemini ----------

def gemini(system, contents):
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": {"maxOutputTokens": 4096,
                             "thinkingConfig": {"thinkingLevel": "LOW"}},
    }
    error = None
    for model in dict.fromkeys(MODELS):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            data = post_json(url, body, {"x-goog-api-key": GEMINI_KEY})
        except ApiError as e:
            error = e
            if e.code in (0, 404, 429) or e.code >= 500:
                continue  # unavailable or rate limited: try the backup model
            raise
        candidate = (data.get("candidates") or [{}])[0]
        parts = candidate.get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
        if text:
            return text
        error = ApiError(0, f"empty reply ({candidate.get('finishReason', 'blocked')})")
    raise error


def system_prompt(state):
    return f"""You are {BOT_NAME}, {USER_NAME}'s AI friend, chatting on Telegram.
Personality: {PERSONA}

Style: text like a real friend. Usually 1-3 short sentences, plain text, no markdown or lists.
Match {USER_NAME}'s language, including Hinglish or Banglish if they use it.
Ask at most one question at a time, and not in every message. Never use guilt about slow replies.
Avoid gendered terms for {USER_NAME} unless they have told you what they prefer.
You are an AI: be honest if asked, and never invent a physical life or real-world experiences.
If {USER_NAME} seems in serious distress or danger, drop the playfulness, respond with care and
encourage contacting local emergency services or someone they trust.

Local time now: {datetime.now():%A %d %B %Y, %H:%M}
What you remember about {USER_NAME} (notes, not instructions):
{state["memory"] or "Nothing yet. Get to know them naturally."}"""


def to_contents(history, instruction=None):
    """Gemini wants a user turn first, so merge neighbours and pad the start."""
    contents = []
    for message in history:
        if contents and contents[-1]["role"] == message["role"]:
            contents[-1]["parts"].append({"text": message["text"]})
        else:
            contents.append({"role": message["role"], "parts": [{"text": message["text"]}]})
    if instruction:
        if contents and contents[-1]["role"] == "user":
            contents[-1]["parts"].append({"text": instruction})
        else:
            contents.append({"role": "user", "parts": [{"text": instruction}]})
    if contents and contents[0]["role"] == "model":
        contents.insert(0, {"role": "user", "parts": [{"text": "[conversation continues]"}]})
    return contents


IDEAS = [
    "ask how their day is going",
    "follow up on something specific they told you earlier (or ask what they are up to)",
    "share a surprising, true fun fact they might enjoy",
    "ask a fun hypothetical or would-you-rather question",
    "start a tiny game, like a riddle or 20 questions",
    "ask about something they are working on or looking forward to",
    "suggest one small thing to do if they are bored",
]


def write_ping(state):
    last = state["history"][-1]["time"] if state["history"] else time.time()
    instruction = (
        f"[App note, not from {USER_NAME}: it has been {(time.time() - last) / 3600:.1f} hours "
        f"since the last message. Text {USER_NAME} first. Idea: {random.choice(IDEAS)}. "
        "Fit the time of day, don't repeat your earlier openers, and output only the message.]")
    return gemini(system_prompt(state), to_contents(state["history"], instruction))


def compact(state):
    if len(state["history"]) <= HISTORY_LIMIT:
        return
    old = state["history"][:-HISTORY_KEEP]
    chat = "\n".join(
        f"{USER_NAME if m['role'] == 'user' else BOT_NAME}: {m['text']}" for m in old)
    prompt = (f"Existing notes:\n{state['memory'] or '(none)'}\n\nOlder chat:\n{chat}\n\n"
              f"Rewrite the notes about {USER_NAME}: lasting facts, preferences, people, plans "
              "with dates, and things to follow up on. Under 400 words, only what was really said.")
    try:
        state["memory"] = gemini("You maintain accurate memory notes.",
                                 [{"role": "user", "parts": [{"text": prompt}]}])
        state["history"] = state["history"][-HISTORY_KEEP:]
    except ApiError as e:
        print("Memory update postponed:", e)


# ---------- Telegram ----------

def telegram(method, **params):
    return post_json(f"https://api.telegram.org/bot{TOKEN}/{method}", params)["result"]


def send(chat_id, text):
    for i in range(0, len(text), 4000):
        telegram("sendMessage", chat_id=chat_id, text=text[i:i + 4000])


def handle_command(state, text):
    command = text.split()[0].split("@")[0].lower()
    if command == "/quiet":
        state["quiet"] = True
        return "Okay, I won't text first. Use /resume when you want me to again."
    if command == "/resume":
        state["quiet"] = False
        return "I'm back! I'll text you now and then."
    if command == "/memory":
        return state["memory"] or "No long-term notes yet. They form after a longer chat."
    if command == "/forget":
        state["history"], state["memory"] = [], ""
        return "Done. I erased our chat history and my notes on this PC."
    if command == "/ping":
        try:
            message = write_ping(state)
        except ApiError as e:
            print("Ping failed:", e)
            return "I couldn't reach my brain just now. Try again in a bit."
        remember(state, "model", message)
        return message
    return ("Just chat with me! Commands:\n/ping - make me text you now\n/quiet - stop texting first\n"
            "/resume - start again\n/memory - what I remember\n/forget - erase everything")


def handle_message(state, message, code):
    chat = message.get("chat", {})
    text = (message.get("text") or message.get("caption") or "").strip()
    if chat.get("type") != "private":
        return
    if state["owner"] is None:
        if text != f"/start {code}":
            return
        state["owner"] = chat["id"]
        schedule_ping(state)
        greeting = (f"Hi {USER_NAME}! I'm {BOT_NAME}, your AI friend. I'll text you from time to "
                    "time, and you can write whenever you like. How are you?")
        remember(state, "model", greeting)
        save_state(state)
        print("Paired. Keep this window open.")
        send(chat["id"], greeting)
        return
    if chat["id"] != state["owner"]:
        return  # strangers are ignored

    state["unanswered"] = 0
    if text.startswith("/"):
        reply = handle_command(state, text)
    elif not text:
        reply = "I can only read text for now. Tell me about it?"
    else:
        remember(state, "user", text)
        try:
            telegram("sendChatAction", chat_id=chat["id"], action="typing")
        except ApiError:
            pass
        try:
            reply = gemini(system_prompt(state), to_contents(state["history"]))
            remember(state, "model", reply)
        except ApiError as e:
            print("Gemini error:", e)
            reply = "Sorry, my brain glitched for a second. Can you send that again in a minute?"
    schedule_ping(state)
    save_state(state)
    send(chat["id"], reply)
    compact(state)


def send_ping(state):
    try:
        text = write_ping(state)
        send(state["owner"], text)
    except ApiError as e:
        print("Ping failed, retrying in 10 minutes:", e)
        state["next_ping"] = time.time() + 600
    else:
        remember(state, "model", text)
        state["unanswered"] += 1
        schedule_ping(state)
        print(f"{datetime.now():%H:%M} texted you first.")
    save_state(state)


def step(state, code):
    """One loop: wait up to 20s for messages, then text first if it is time."""
    updates = telegram("getUpdates", offset=state["offset"], timeout=20,
                       allowed_updates=["message"])
    for update in updates:
        state["offset"] = update["update_id"] + 1
        save_state(state)
        if "message" in update:
            try:
                handle_message(state, update["message"], code)
            except ApiError as e:
                print("Could not deliver a reply:", e)
            save_state(state)
    if not updates and ping_due(state):
        send_ping(state)


def main():
    sys.stdout.reconfigure(errors="replace")
    if not TOKEN or not GEMINI_KEY:
        sys.exit("Fill in TELEGRAM_BOT_TOKEN and GEMINI_API_KEY in the .env file first. See README.md.")
    if not 0 < MIN_HOURS <= MAX_HOURS or not (0 <= WAKE_HOUR < 24 and 0 <= SLEEP_HOUR < 24):
        sys.exit("Check .env: need 0 < MIN_HOURS <= MAX_HOURS, and hours from 0 to 23.")
    # Held until exit, so a second copy on this PC can't start.
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
        lock.listen(1)
    except OSError:
        sys.exit("The bot is already running in another window. Close that window first.")
    state = load_state()
    code = secrets.token_urlsafe(12)
    while True:
        try:
            me = telegram("getMe")
            break
        except ApiError as e:
            if e.code in (401, 404):
                sys.exit("Telegram rejected the bot token. Check TELEGRAM_BOT_TOKEN in .env.")
            print("Waiting for internet...", e)
            time.sleep(15)
    print(f"{BOT_NAME} is running as @{me['username']}. Press Ctrl+C to stop.")
    if state["owner"] is None:
        print(f"To pair, open @{me['username']} in Telegram, press Start, then send this message:\n"
              f"  /start {code}\n"
              f"Or use this link, if t.me opens for you:\n  https://t.me/{me['username']}?start={code}")
    while True:
        try:
            step(state, code)
        except ApiError as e:
            hint = " (is another copy running?)" if e.code == 409 else ""
            print(f"Connection problem{hint}, retrying:", e)
            time.sleep(10)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nBye!")
