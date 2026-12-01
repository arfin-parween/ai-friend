// Message filtering and the inbox, kept free of WhatsApp code so it can be tested.
import fs from 'node:fs'
import path from 'node:path'

const bare = (jid) => (jid || '').replace(/:\d+@/, '@')

// WhatsApp may show a private "lid" instead of the phone number, so check both.
export async function isOwner(key, ownerJid, lidToPhone = async () => null) {
  if (key.fromMe) return false
  const ids = [bare(key.remoteJid), bare(key.remoteJidAlt)]
  if (ids[0].endsWith('@g.us')) return false
  if (ids.includes(ownerJid)) return true
  const lid = ids.find((id) => id.endsWith('@lid'))
  return lid ? bare(await lidToPhone(lid)) === ownerJid : false
}

export function textOf(message) {
  let m = message
  for (let i = 0; m && i < 3; i++) {
    m = m.ephemeralMessage?.message || m.viewOnceMessageV2?.message || m
  }
  if (!m) return null
  const text = m.conversation || m.extendedTextMessage?.text ||
    m.imageMessage?.caption || m.videoMessage?.caption
  if (text) return text
  if (m.imageMessage) return "[sent a photo you can't see]"
  if (m.audioMessage) return "[sent a voice note you can't hear]"
  if (m.videoMessage) return "[sent a video you can't see]"
  if (m.stickerMessage) return "[sent a sticker you can't see]"
  return null
}

// Saved to disk so nothing is lost if either program restarts.
export class Inbox {
  constructor(file) {
    this.file = file
    this.waiters = new Set()
    this.data = { seq: 0, seen: [], messages: [] }
    if (fs.existsSync(file)) this.data = JSON.parse(fs.readFileSync(file, 'utf8'))
  }
  save() {
    fs.mkdirSync(path.dirname(this.file), { recursive: true })
    fs.writeFileSync(this.file + '.tmp', JSON.stringify(this.data))
    fs.renameSync(this.file + '.tmp', this.file)
  }
  add(waId, text) {
    if (this.data.seen.includes(waId)) return false
    this.data.seen = [...this.data.seen, waId].slice(-300)
    this.data.messages.push({ id: ++this.data.seq, text })
    this.save()
    for (const wake of [...this.waiters]) wake()
    return true
  }
  async read(after, seconds) {
    const before = this.data.messages.length
    this.data.messages = this.data.messages.filter((m) => m.id > after)
    if (this.data.messages.length !== before) this.save()
    if (!this.data.messages.length && seconds > 0) {
      await new Promise((resolve) => {
        const wake = () => { clearTimeout(timer); this.waiters.delete(wake); resolve() }
        const timer = setTimeout(wake, seconds * 1000)
        this.waiters.add(wake)
      })
    }
    return this.data.messages.filter((m) => m.id > after)
  }
}
