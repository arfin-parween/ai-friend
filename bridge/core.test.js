import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { Inbox, isOwner, textOf } from './core.js'

const me = '911234567890@s.whatsapp.net'

test('only the owner gets through', async () => {
  assert.equal(await isOwner({ remoteJid: me }, me), true)
  assert.equal(await isOwner({ remoteJid: '5@lid', remoteJidAlt: me }, me), true)
  assert.equal(await isOwner({ remoteJid: '5@lid' }, me, async () => '911234567890:0@s.whatsapp.net'), true)
  assert.equal(await isOwner({ remoteJid: '5@lid' }, me), false)
  assert.equal(await isOwner({ remoteJid: '9199@s.whatsapp.net' }, me), false)
  assert.equal(await isOwner({ remoteJid: me, fromMe: true }, me), false)
  assert.equal(await isOwner({ remoteJid: '1@g.us', remoteJidAlt: me }, me), false)
})

test('reads text', () => {
  assert.equal(textOf({ conversation: 'hi' }), 'hi')
  assert.equal(textOf({ ephemeralMessage: { message: { extendedTextMessage: { text: 'yo' } } } }), 'yo')
  assert.match(textOf({ audioMessage: {} }), /voice note/)
  assert.equal(textOf({ protocolMessage: {} }), null)
  assert.equal(textOf(null), null)
})

test('inbox keeps order, drops duplicates, survives restart, wakes waiters', async () => {
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'inbox-')), 'i.json')
  const a = new Inbox(file)
  assert.equal(a.add('x', 'one'), true)
  assert.equal(a.add('x', 'one'), false)
  const b = new Inbox(file)
  assert.deepEqual(await b.read(0, 0), [{ id: 1, text: 'one' }])
  const waiting = b.read(1, 5)
  b.add('y', 'two')
  assert.deepEqual(await waiting, [{ id: 2, text: 'two' }])
})
