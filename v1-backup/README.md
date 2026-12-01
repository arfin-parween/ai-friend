# AI Friend

A Telegram bot that chats with you, remembers you, and texts you first.

## Setup

1. In Telegram, message **@BotFather**, send `/newbot`, and copy the token.
2. Create a Gemini API key at https://aistudio.google.com/apikey
3. Put both in `.env`.
4. Double-click `start.bat`, open the link it prints, and press **Start**.

The link pairs the bot with your account. It ignores everyone else.

## Commands

| Command | Effect |
|---|---|
| `/ping` | Make it text you now |
| `/quiet`, `/resume` | Stop or restart texting first |
| `/memory` | Show long-term notes |
| `/forget` | Erase history and notes from this PC |

## Notes

- Change its name, personality and timing in `.env`, then restart.
- It stops texting first after 3 unanswered messages, until you reply.
- It runs only while the window is open and the PC is awake.
- Chats are stored in `data.json` and sent to Gemini and Telegram. Google may use
  free-tier Gemini data to improve its products, so avoid sharing sensitive details.
- To pair with a different account, stop the bot and delete `data.json` (this erases its memory).
