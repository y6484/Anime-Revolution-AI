const fs = require('fs')
const path = require('path')
const C = require('./commands')
const send = require('./send')
const TOKEN = process.env.TG_TOKEN
const MAX = Math.min(10, Math.max(1, Number(process.env.MAX_USERS || 10)))
const DIR = process.env.WHATSAPP_SESSIONS_DIR || path.join(__dirname, 'sessions')
if (!TOKEN) { console.error('[WhatsApp] TG_TOKEN manquant (token distinct obligatoire).'); process.exit(1) }
fs.mkdirSync(DIR, { recursive: true })
const live = new Map()
const accepted = new Set()
const tg = async (method, data) => {
  const r = await fetch('https://api.telegram.org/bot' + TOKEN + '/' + method, {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(data)
  })
  const result = await r.json()
  if (!result.ok) throw new Error(result.description || 'Telegram API error')
  return result
}
const say = (id, text) => tg('sendMessage', {chat_id:id, text}).catch(e => console.error('[WhatsApp/TG]', e.message))
const authPath = (id, phone) => path.join(DIR, id + '_' + phone)
const wipe = (id, phone) => { live.delete(id); fs.rmSync(authPath(id, phone), {recursive:true, force:true}) }

async function connect(id, phone, entry = {phone}) {
  live.set(id, entry)
  const b = await import('@whiskeysockets/baileys')
  const makeWASocket = b.default?.default || b.default || b.makeWASocket
  const {state, saveCreds} = await b.useMultiFileAuthState(authPath(id, phone))
  const {version} = await b.fetchLatestBaileysVersion()
  if (entry.stopped) return
  const sock = makeWASocket({auth:state, version, logger:require('pino')({level:'silent'})})
  entry.sock = sock
  sock.ev.on('creds.update', saveCreds)
  let asked = false
  sock.ev.on('connection.update', async ({connection, lastDisconnect, qr}) => {
    if (entry.stopped) return
    if (qr && !asked && !state.creds.registered) {
      asked = true
      try {
        const code = await sock.requestPairingCode(phone)
        say(id, 'Code de liaison : ' + code + '\n\nWhatsApp > Appareils connectés > Connecter avec le numéro.\nNe partage jamais ce code.')
      } catch (e) { console.error('[WhatsApp pairing]', e.message); say(id, 'Code impossible à créer. Tape /stop puis réessaie.') }
    }
    if (connection === 'open') say(id, 'WhatsApp connecté ✅ Envoie .menu depuis TON compte. /stop pour déconnecter.')
    if (connection === 'close') {
      const status = lastDisconnect?.error?.output?.statusCode
      if (status === b.DisconnectReason.loggedOut ||
          (!state.creds.registered && status !== b.DisconnectReason.restartRequired)) {
        wipe(id, phone)
        say(id, 'Session fermée. Tape /accept puis /connect pour recommencer.')
      } else {
        setTimeout(() => !entry.stopped && live.get(id) === entry &&
          connect(id, phone, entry).catch(console.error), 3000)
      }
    }
  })
  sock.ev.on('messages.upsert', async ({messages, type}) => {
    if (type !== 'notify') return
    for (const m of messages) {
      if (!m.key.fromMe) continue
      const msg = m.message?.ephemeralMessage?.message || m.message
      const body = msg?.conversation || msg?.extendedTextMessage?.text || ''
      if (!body.startsWith('.')) continue
      const [first, ...rest] = body.slice(1).trim().split(/\s+/)
      const name = (first || '').toLowerCase()
      if (!Object.hasOwn(C, name)) continue
      const jid = m.key.remoteJid
      try {
        const info = msg.extendedTextMessage?.contextInfo || {}
        const ctx = {sock, jid, text:rest.join(' '), targets:info.mentionedJid?.length ? info.mentionedJid : info.participant ? [info.participant] : []}
        if (C[name].cat === 'Groupe') {
          if (!jid.endsWith('@g.us')) continue
          ctx.meta = await sock.groupMetadata(jid)
        }
        let out = await C[name].run(ctx)
        if (out?.startsWith('.')) out = '\u200b' + out
        if (out) await send(sock, jid, name, out, m)
      } catch (e) { console.error('[WhatsApp command]', name, e.message) }
    }
  })
}

async function handle(message) {
  if (message.chat?.type !== 'private') return
  const id = String(message.from.id)
  const [cmd, ...rest] = (message.text || '').trim().split(/\s+/)
  const current = live.get(id)
  if (cmd === '/start') return say(id,
    '👑 EMPEREUR — CONNEXION WHATSAPP\n\n' +
    '1. Lis l’avertissement.\n2. Tape /accept si tu acceptes.\n3. Tape /connect 223XXXXXXXX avec TON numéro.\n' +
    '/stop : déconnecter et effacer ta session.\n\n' +
    '⚠️ La liaison donne au serveur un accès technique à ton compte et à tes messages. ' +
    'Ne relie que ton propre compte, avec ton accord. Des restrictions WhatsApp sont possibles.')
  if (cmd === '/accept') {
    accepted.add(id)
    return say(id, 'Accord enregistré pour cette conversation. Tu peux taper /connect 223XXXXXXXX.')
  }
  if (cmd === '/connect') {
    if (!accepted.has(id)) return say(id, 'Lis d’abord /start puis tape /accept.')
    const phone = rest.join('').replace(/\D/g, '')
    if (phone.length < 8 || phone.length > 15) return say(id, 'Exemple : /connect 223XXXXXXXX')
    if (current) return say(id, 'Tu as déjà une session. Tape /stop d’abord.')
    if (live.size >= MAX) return say(id, 'Service complet : ' + MAX + ' comptes maximum.')
    if ([...live.values()].some(v => v.phone === phone)) return say(id, 'Ce numéro est déjà utilisé.')
    say(id, 'Préparation du code de liaison…')
    return connect(id, phone).catch(e => {
      console.error('[WhatsApp connect]', e.message); wipe(id, phone); say(id, 'Connexion impossible. Vérifie le numéro et réessaie.')
    })
  }
  if (cmd === '/stop') {
    if (!current) return say(id, 'Aucune session active.')
    current.stopped = true
    try { await current.sock?.logout() } catch {}
    wipe(id, current.phone)
    return say(id, 'Déconnecté et session effacée ✅ Vérifie aussi Appareils connectés dans WhatsApp.')
  }
}

;(async () => {
  const folders = fs.readdirSync(DIR).filter(x => /^\d+_\d{8,15}$/.test(x)).slice(0, MAX)
  for (const folder of folders) {
    const [id, phone] = folder.split('_')
    connect(id, phone).catch(e => console.error('[WhatsApp restore]', e.message))
  }
  let offset = 0
  for (;;) {
    try {
      const r = await tg('getUpdates', {offset, timeout:30, allowed_updates:['message']})
      for (const u of r.result) {
        offset = u.update_id + 1
        if (u.message) handle(u.message).catch(e => console.error('[WhatsApp manager]', e.message))
      }
    } catch (e) {
      console.error('[WhatsApp polling]', e.message)
      await new Promise(resolve => setTimeout(resolve, 5000))
    }
  }
})()
