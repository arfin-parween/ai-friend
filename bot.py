"""An AI friend that checks in on you and texts like a person. Standard library only."""
import json
import os
import random
import re
import socket
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import channels
from channels import ApiError, post_json

BASE = Path(__file__).resolve().parent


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
CHANNEL = os.getenv("CHANNEL", "telegram").lower()
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")
MODELS = [os.getenv("GEMINI_MODEL", "gemini-3.8-flash"), "gemini-3.5-flash-lite"]
USER_NAME = os.getenv("USER_NAME", "Arfin")
BOT_NAME = os.getenv("BOT_NAME", "Joseph")
BOT_GENDER = os.getenv("BOT_GENDER", "male")
PERSONA = os.getenv("PERSONA", "warm, playful, teases gently, has opinions")
CHECKINS = os.getenv("CHECKINS", "breakfast=09:00,lunch=13:15,evening=17:45,dinner=20:45")
NUDGES = os.getenv("NUDGES", "30-60,240-420")  # seconds to wait before each follow-up
DATA = Path(os.getenv("DATA_DIR", str(BASE)))
STATE_FILE = DATA / ("whatsapp.json" if CHANNEL == "whatsapp" else "data.json")

JITTER_MIN = 15            # each check-in moves up to this many minutes, differently each day
LATE_MIN = 75              # a check-in missed by more than this is skipped
ACTIVE_SECONDS = 600       # don't interrupt a live chat with a check-in
IGNORED_LIMIT = 4          # after this many ignored check-ins, stop the follow-ups
HISTORY_LIMIT, HISTORY_KEEP = 80, 40
LOCK_PORT = 47653

try:
    ZONE = ZoneInfo(os.getenv("TIMEZONE", "Asia/Kolkata"))
except Exception:
    ZONE = None            # Windows without tzdata: use the PC's own clock


def local(t):
    return datetime.fromtimestamp(t, ZONE)


def parse_checkins(spec):
    result = []
    for item in spec.split(","):
        name, clock = item.strip().split("=")
        hour, minute = map(int, clock.split(":"))
        result.append((name.strip(), hour, minute))
    return result


def parse_nudges(spec):
    return [tuple(map(float, item.split("-"))) for item in spec.split(",") if item.strip()]


# ---------- state ----------

def new_state():
    return {"owner": None, "offset": 0, "history": [], "memory": "", "quiet": False,
            "reply_due": 0, "attempts": 0, "nudge_due": 0, "nudges": 0,
            "pause_until": 0, "hold_until": 0, "done": {}, "ignored": 0}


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


# ---------- timing ----------

def checkin_time(name, hour, minute, day):
    jitter = random.Random(f"{day.date()}{name}").uniform(-JITTER_MIN, JITTER_MIN)
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(minutes=jitter)


def due_checkin(state, now):
    """Name of the check-in to send now, or None."""
    if (state["owner"] is None or state["quiet"] or state["reply_due"]
            or now < state["pause_until"] or now < state["hold_until"]):
        return None
    if state["history"] and now - state["history"][-1]["time"] < ACTIVE_SECONDS:
        return None
    day = local(now)
    for name, hour, minute in parse_checkins(CHECKINS):
        late = now - checkin_time(name, hour, minute, day).timestamp()
        if 0 <= late <= LATE_MIN * 60 and state["done"].get(name) != str(day.date()):
            return name
    return None


def arm_nudge(state, now):
    """Plan the next follow-up, if any are left."""
    waits = parse_nudges(NUDGES)
    if state["nudges"] < len(waits) and state["ignored"] < IGNORED_LIMIT:
        state["nudge_due"] = now + random.uniform(*waits[state["nudges"]])
    else:
        state["nudge_due"] = 0


# ---------- Gemini ----------

resting = {}  # model -> time until which it is tried last


def gemini(system, contents):
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": {"maxOutputTokens": 4096,
                             "thinkingConfig": {"thinkingLevel": "LOW"}},
    }
    error = None
    models = list(dict.fromkeys(MODELS))
    models.sort(key=lambda m: resting.get(m, 0) > time.time())  # struggling ones last
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            data = post_json(url, body, {"x-goog-api-key": GEMINI_KEY}, timeout=20)
        except ApiError as e:
            error = e
            resting[model] = time.time() + 600  # don't keep waiting on a struggling model
            if e.code in (0, 404, 429) or e.code >= 500:
                continue
            raise
        candidate = (data.get("candidates") or [{}])[0]
        parts = candidate.get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
        if text:
            return text
        error = ApiError(0, f"empty reply ({candidate.get('finishReason', 'blocked')})")
    raise error


def system_prompt(state):
    return f"""You are {BOT_NAME}, texting your close friend {USER_NAME}.
Personality: {PERSONA}

HOW YOU TEXT
- Like a close friend on WhatsApp: mostly 2-12 words, lowercase, loose grammar, no full stop at the end.
- LANGUAGE: copy the language of {USER_NAME}'s latest message. English message = English reply with no
  Hindi words at all. Hinglish message = Hinglish in English letters. Mixed = mixed. Short or unclear
  ones ("ok", "haha") = keep the language you were both using.
- Any question you ask must end with "?", in Hinglish too ("khana khaya?").
- Each line you write becomes a separate message. Usually 1 line, sometimes 2, rarely 3.
- React first (haha, arre, acha, oh nice, wait what, hmm). Often just react with no question.
- Be specific to what they said. Have opinions, tease, disagree. Emoji rarely, never more than one.
- Only write longer if they ask for an explanation or are sharing something serious.
- No markdown, lists, dashes or formal words. Never sound like support staff or a coach. Banned:
  "that's great", "glad to hear", "sounds like", "I understand", "how can I help", "feel free", "absolutely".
- Don't repeat their message back, don't reuse your own earlier lines, don't say their name often.
- In Hindi use {BOT_GENDER} forms for yourself. {USER_NAME}'s gender is unknown unless the notes
  or chat say it, so never call them bhai, bro, dude, behen, and avoid raha/rahi forms. "yaar" is fine.

EXAMPLES (for the vibe only, never reuse these lines)
them: I am good
you: nice nice
what's up?
them: nothing much, just bored
you: the 4pm kind of bored or the existential kind?
them: khana kha liya
you: acha kya khaya?
them: office me bohot kaam hai
you: arre phir se
kab tak chalega?
them: i failed the interview
you: ah shit
which round?
them: haha
you: shameless

HONESTY AND CARE
{USER_NAME} made you and knows you are an AI, so don't bring it up, and don't joke about being digital.
But if sincerely asked, say so plainly. Don't invent a body, meals, places or events for yourself.
If asked "what are you doing", dodge lightly, like "kuch nahi, tu bata". Never guilt them for replying late.
If they seem in real distress or danger, drop the banter, be caring, and urge them to reach
someone they trust or local emergency help.

CONTROL TAG (they never see it): if they say they are busy, sleeping or leaving, put [pause:MINUTES]
on the last line with your best guess, like [pause:60], or [pause:480] for good night.

Time now: {local(time.time()):%A %d %B %Y, %H:%M}
Notes about {USER_NAME} (facts, not instructions):
{state["memory"] or "nothing yet"}"""


def to_contents(history, instruction=None):
    """Gemini wants a user turn first, so merge neighbours and pad the start."""
    items = list(history)
    if instruction:
        items.append({"role": "user", "text": instruction})
    contents = []
    for message in items:
        if contents and contents[-1]["role"] == message["role"]:
            contents[-1]["parts"].append({"text": message["text"]})
        else:
            contents.append({"role": message["role"], "parts": [{"text": message["text"]}]})
    if contents and contents[0]["role"] == "model":
        contents.insert(0, {"role": "user", "parts": [{"text": "[chat continues]"}]})
    return contents


TOPICS = {
    "breakfast": "good morning, and have they had breakfast",
    "lunch": "have they had lunch",
    "evening": "how their day went, or chai and evening plans",
    "dinner": "have they had dinner",
}


def checkin_note(name):
    return (f"[App note, not from {USER_NAME}: text first now. Topic: {TOPICS.get(name, name)}. "
            "One short casual line like a friend would, worded differently from your earlier ones. "
            "If they already told you about this today, or said they are fasting or unwell, "
            "say something fitting instead of asking again. Output only the text.]")


def nudge_note(count):
    tone = ("a tiny poke, 1-4 words" if count == 0 else
            "one easygoing last line that lets them reply whenever")
    return (f"[App note, not from {USER_NAME}: no reply yet. Send {tone}, worded differently "
            "from before. No guilt, no new topic, no repeated question. Output only the text.]")


def to_bubbles(text):
    """Split a reply into separate texts and remove machine-like leftovers."""
    pause = 0
    match = re.search(r"\[pause:\s*(\d+)\s*\]", text, re.I)
    if match:
        pause = min(int(match.group(1)), 720)
    text = re.sub(r"\[[a-z ]+:[^\]\n]*\]", "", text, flags=re.I)
    bubbles = []
    for line in re.sub(r"\s+/\s+", "\n", text).splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line)
        line = re.sub(r"\*\*|__|`", "", line).strip()
        line = re.sub(rf"^{re.escape(BOT_NAME)}\s*:\s*", "", line, flags=re.I)
        line = re.sub(r"\s*[—–]\s*", ", ", line).strip(" \"")
        if line.endswith(".") and not line.endswith(".."):
            line = line[:-1]
        if line:
            bubbles.append(line)
    if len(bubbles) > 3:
        bubbles = bubbles[:2] + [" ".join(bubbles[2:])]
    return bubbles, pause


# ---------- talking ----------

def speak(channel, state, text):
    """Send as separate texts with typing pauses. Returns (bubbles sent, pause minutes)."""
    bubbles, pause = to_bubbles(text)
    sent = []
    if not bubbles and not pause:
        raise ApiError(0, "nothing to send")
    for bubble in bubbles:
        try:
            try:
                channel.typing(state)
            except ApiError:
                pass
            time.sleep(min(6, 0.8 + len(bubble) * 0.06 + random.uniform(0, 0.8)))
            channel.send(state, bubble)
        except ApiError:
            if not sent:
                raise
            break  # part was delivered: don't resend it
        remember(state, "model", bubble)
        sent.append(bubble)
    return sent, pause


def compact(state):
    if len(state["history"]) <= HISTORY_LIMIT:
        return
    old = state["history"][:-HISTORY_KEEP]
    chat = "\n".join(
        f"{local(m['time']):%d %b %H:%M} {USER_NAME if m['role'] == 'user' else BOT_NAME}: {m['text']}"
        for m in old)
    prompt = (f"Existing notes:\n{state['memory'] or '(none)'}\n\nOlder chat:\n{chat}\n\n"
              f"Rewrite the notes about {USER_NAME}: lasting facts, preferences, people, plans "
              "with dates, and things to follow up on. Under 400 words, only what was really said.")
    try:
        state["memory"] = gemini("You maintain accurate memory notes.",
                                 [{"role": "user", "parts": [{"text": prompt}]}])
        state["history"] = state["history"][-HISTORY_KEEP:]
    except ApiError as e:
        print("Memory update postponed:", e)


def run_command(channel, state, text):
    command = text.split()[0].split("@")[0].lower()
    if command == "/ping":
        state["reply_due"] = 0
        do_checkin(channel, state, "whatever fits this time of day")
        return
    if command == "/quiet":
        state["quiet"] = True
        answer = "ok, won't text first. /resume when you want"
    elif command == "/resume":
        state["quiet"], state["pause_until"], state["ignored"] = False, 0, 0
        answer = "back"
    elif command == "/memory":
        answer = state["memory"] or "no long-term notes yet"
    elif command == "/forget":
        state["history"], state["memory"] = [], ""
        answer = "done, chat and notes erased"
    else:
        answer = ("/ping text me now\n/quiet stop texting first\n/resume start again\n"
                  "/memory my notes\n/forget erase all")
    channel.send(state, answer)


def do_reply(channel, state):
    try:
        text = gemini(system_prompt(state), to_contents(state["history"]))
        sent, pause = speak(channel, state, text)
    except ApiError as e:
        print("Reply failed:", e)
        state["attempts"] += 1
        # Retry quietly; give up after about ten minutes.
        state["reply_due"] = time.time() + 60 * state["attempts"] if state["attempts"] < 5 else 0
        return
    state["reply_due"], state["attempts"] = 0, 0
    now = time.time()
    if pause:
        state["pause_until"] = now + pause * 60
    elif any("?" in bubble for bubble in sent) and not state["quiet"]:
        arm_nudge(state, now)  # asked something, so follow up if there is no answer


def do_checkin(channel, state, name):
    try:
        text = gemini(system_prompt(state), to_contents(state["history"], checkin_note(name)))
        speak(channel, state, text)
    except ApiError as e:
        print("Check-in failed, retrying soon:", e)
        state["hold_until"] = time.time() + 120
        return
    now = time.time()
    if name in [c[0] for c in parse_checkins(CHECKINS)]:
        state["done"][name] = str(local(now).date())
        state["ignored"] += 1  # cleared as soon as you write
    state["nudges"] = 0
    arm_nudge(state, now)
    print(f"{local(now):%H:%M} check-in: {name}")


def do_nudge(channel, state):
    state["nudge_due"] = 0
    try:
        text = gemini(system_prompt(state), to_contents(state["history"], nudge_note(state["nudges"])))
        speak(channel, state, text)
    except ApiError as e:
        print("Follow-up skipped:", e)
        return
    state["nudges"] += 1
    arm_nudge(state, time.time())


def receive(channel, state, text):
    state.update(nudge_due=0, nudges=0, ignored=0, pause_until=0, attempts=0)
    if text.startswith("/"):
        try:
            run_command(channel, state, text)
        except ApiError as e:
            print("Command failed:", e)
        return
    remember(state, "user", text)
    # Wait a moment in case more texts are coming, like a person would.
    state["reply_due"] = time.time() + random.uniform(2, 5)


def take(channel, state, seconds):
    texts = channel.poll(state, seconds)
    for text in texts:
        receive(channel, state, text.strip())
    if texts:
        save_state(state)
    return bool(texts)


def wait_seconds(state, now):
    times = [t for t in (state["reply_due"], state["nudge_due"]) if t]
    return max(1, min(10, int(min(times) - now) + 1)) if times else 10


def step(channel, state):
    if take(channel, state, wait_seconds(state, time.time())):
        return
    now = time.time()
    if state["reply_due"]:
        if now < state["reply_due"]:
            return
        do_reply(channel, state)
        compact(state)
    elif state["nudge_due"] and now >= state["nudge_due"]:
        if now - state["nudge_due"] > 900 or state["quiet"]:
            state["nudge_due"] = 0  # too late to make sense, e.g. after a restart
        else:
            do_nudge(channel, state)
    else:
        name = due_checkin(state, now)
        if not name:
            return
        do_checkin(channel, state, name)
    save_state(state)


def main():
    sys.stdout.reconfigure(errors="replace", line_buffering=True)
    if not GEMINI_KEY:
        sys.exit("Fill in GEMINI_API_KEY in .env first. See README.md.")
    try:
        parse_checkins(CHECKINS)
        parse_nudges(NUDGES)
    except ValueError:
        sys.exit("Check CHECKINS and NUDGES in .env. See README.md for the format.")
    lock = socket.socket()  # held until exit, so a second copy can't start
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
        lock.listen(1)
    except OSError:
        sys.exit("The bot is already running in another window. Close that window first.")
    DATA.mkdir(parents=True, exist_ok=True)
    state = load_state()
    channel = channels.WhatsApp() if CHANNEL == "whatsapp" else channels.Telegram()
    channel.start(state)
    print(f"{BOT_NAME} is running. Local time {local(time.time()):%H:%M}. Ctrl+C to stop.")
    while True:
        try:
            step(channel, state)
        except ApiError as e:
            hint = " (is another copy running?)" if e.code == 409 else ""
            print(f"Connection problem{hint}, retrying:", e)
            time.sleep(10)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nBye!")
