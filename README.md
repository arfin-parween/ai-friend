# AI Friend

A friend who texts you first on WhatsApp, asks about meals and your evening, and follows up if
you don't answer. `bot.py` is the brain, `bridge/` connects to WhatsApp, `compose.yaml` runs both 24/7.

## Run it 24/7 on a VPS with WhatsApp

You need: an Ubuntu VPS (1 GB RAM or more), and a spare number already registered on WhatsApp.

1. In `.env`, fill in `OWNER_NUMBER` (you) and `BOT_NUMBER` (the spare), with country code.
2. On the VPS, install Docker: https://docs.docker.com/engine/install/ubuntu/
3. From PowerShell on your PC, copy the project (replace `USER` and `SERVER_IP`):

   ```
   cd d:\projects\ai-friend
   ssh USER@SERVER_IP "mkdir -p ai-friend/bridge"
   scp .env .dockerignore Dockerfile compose.yaml bot.py channels.py USER@SERVER_IP:ai-friend/
   scp bridge/.dockerignore bridge/Dockerfile bridge/package.json bridge/package-lock.json bridge/index.js bridge/core.js USER@SERVER_IP:ai-friend/bridge/
   ```

4. On the VPS:

   ```
   cd ~/ai-friend
   chmod 600 .env
   docker compose up -d --build
   docker compose logs -f bridge
   ```

5. It prints a pairing code. On the **spare phone**: WhatsApp > Linked devices > Link a device >
   Link with phone number instead, and type the code. Wait for `WhatsApp connected.`
6. From your own WhatsApp, save the spare number as a contact and send it "hi".

It restarts by itself after crashes and reboots. Open the spare phone's WhatsApp at least every
two weeks, or WhatsApp unlinks the device.

| Task | Command on the VPS |
|---|---|
| See what it is doing | `docker compose logs -f` |
| Apply `.env` or code changes | `docker compose up -d --build` |
| Stop | `docker compose down` |

## Run on Telegram instead

Double-click `start.bat`. It uses Telegram unless `CHANNEL=whatsapp` is set.

## Settings in .env

- `CHECKINS`: daily times as `name=HH:MM`, separated by commas.
- `NUDGES`: wait before each follow-up in seconds. `30-60` for just one, empty for none.
- `BOT_NAME`, `BOT_GENDER`, `PERSONA`, `TIMEZONE`.

Follow-ups stop when you reply, when you say you're busy or sleeping, and after 4 check-ins in a
row without an answer.

## Commands you can text

`/ping` `/quiet` `/resume` `/memory` `/forget`

## Risks

- Baileys is unofficial. WhatsApp may ban the number, so use the spare one only.
- The VPS stores the WhatsApp login and your chats. Use SSH keys and keep it updated.
- Chats go to Gemini. Google may use free-tier data to improve its products.

## Tests

`python -m unittest test_bot`, and `npm ci --ignore-scripts && npm test` in `bridge/`.
Version 1 is in `v1-backup/`.
