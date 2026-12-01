// Connects to WhatsApp as a linked device and gives the Python bot a tiny local API.
import http from 'node:http'
import path from 'node:path'
import makeWASocket, {
  Browsers, DisconnectReason, fetchLatestBaileysVersion, useMultiFileAuthState,
} from '@whiskeysockets/baileys'
import pino from 'pino'
import { Inbox, isOwner, textOf } from './core.js'

const digits = (s) => (s || '').replace(/\D/g, '')
const OWNER = digits(process.env.OWNER_NUMBER)
const BOT = digits(process.env.BOT_NUMBER)
const DATA = process.env.DATA_DIR || './data'
const HOST = process.env.HOST || '127.0.0.1'
const PORT = Number(process.env.PORT || 8099)
const OWNER_JID = `${OWNER}@s.whatsapp.net`
if (OWNER.length < 8 || BOT.length < 8 || OWNER === BOT) {
  console.error('Set OWNER_NUMBER and BOT_NUMBER in .env: two different numbers with country code.')
  process.exit(1)
}

const inbox = new Inbox(path.join(DATA, 'inbox.json'))
const sent = new Map() // lets WhatsApp ask for a resend
let sock = null
let connected = false
let failures = 0

async function connect() {
  const { state, saveCreds } = await useMultiFileAuthState(path.join(DATA, 'auth'))
  const { version } = await fetchLatestBaileysVersion()
  const s = makeWASocket({
    version,
    auth: state,
    logger: pino({ level: 'error' }),
    browser: Browsers.ubuntu('Chrome'),
    markOnlineOnConnect: false,
    syncFullHistory: false,
    getMessage: async (key) => sent.get(key.id),
  })
  sock = s
  let asked = false

  s.ev.on('creds.update', saveCreds)

  s.ev.on('connection.update', async ({ connection, lastDisconnect, qr }) => {
    if (qr && !state.creds.registered && !asked) {
      asked = true
      try {
        const code = await s.requestPairingCode(BOT)
        console.log(`\n  PAIRING CODE: ${code.slice(0, 4)}-${code.slice(4)}\n` +
          '  On the SPARE phone: WhatsApp > Linked devices > Link a device > Link with phone number\n')
      } catch (e) {
        console.error('Could not get a pairing code:', e.message)
      }
    }
    if (connection === 'open') {
      connected = true
      failures = 0
      console.log('WhatsApp connected.')
    }
    if (connection === 'close') {
      connected = false
      const code = lastDisconnect?.error?.output?.statusCode
      const fatal = {
        [DisconnectReason.loggedOut]: 'Logged out. Run: docker compose down && docker volume rm ai-friend_wa-data, then start again.',
        [DisconnectReason.forbidden]: 'WhatsApp refused this account. It may be restricted or banned.',
        [DisconnectReason.connectionReplaced]: 'Another copy of the bridge took over. Stop it, then restart this one.',
      }[code]
      if (fatal) return console.error(fatal)
      retry(code === DisconnectReason.restartRequired ? 0 : undefined, code)
    }
  })

  s.ev.on('messages.upsert', async ({ messages }) => {
    for (const msg of messages) {
      try {
        const lids = s.signalRepository?.lidMapping
        const owner = await isOwner(msg.key, OWNER_JID,
          async (lid) => (lids?.getPNForLID ? lids.getPNForLID(lid) : null))
        if (!owner || Date.now() / 1000 - Number(msg.messageTimestamp) > 3600) continue
        const text = textOf(msg.message)
        if (text && inbox.add(msg.key.id, text)) {
          s.readMessages([msg.key]).catch(() => {})
        }
      } catch (e) {
        console.error('Could not read a message:', e.message)
      }
    }
  })
}

function retry(delay, code) {
  failures++
  const wait = delay ?? Math.min(300, 5 * 2 ** Math.min(failures, 6))
  console.log(`WhatsApp disconnected (${code ?? 'unknown'}), reconnecting in ${wait}s`)
  setTimeout(() => connect().catch((e) => { console.error(e.message); retry() }), wait * 1000)
}

const api = {
  async inbox({ after = 0, wait = 0 }) {
    return { messages: await inbox.read(after, Math.min(wait, 25)) }
  },
  async send({ text }) {
    const result = await sock.sendMessage(OWNER_JID, { text: String(text) })
    sent.set(result.key.id, result.message)
    if (sent.size > 200) sent.delete(sent.keys().next().value)
    return { ok: true }
  },
  async typing() {
    await sock.sendPresenceUpdate('composing', OWNER_JID)
    return { ok: true }
  },
}

http.createServer(async (req, res) => {
  const reply = (status, body) => {
    res.writeHead(status, { 'Content-Type': 'application/json' }).end(JSON.stringify(body))
  }
  const name = req.url.slice(1)
  try {
    if (name === 'status') return reply(connected ? 200 : 503, { connected })
    if (req.method !== 'POST' || !Object.hasOwn(api, name)) return reply(404, { error: 'not found' })
    let raw = ''
    for await (const chunk of req) raw += chunk
    if (name !== 'inbox' && !connected) return reply(503, { error: 'WhatsApp is not connected' })
    reply(200, await api[name](JSON.parse(raw || '{}')))
  } catch (e) {
    reply(500, { error: e.message })
  }
}).listen(PORT, HOST, () => console.log(`Bridge listening on ${HOST}:${PORT}`))

connect().catch((e) => { console.error(e.message); retry() })
