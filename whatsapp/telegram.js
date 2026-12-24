const fs = require('fs')
const path = require('path')
const http = require('http')
const C = require('./commands')
const send = require('./send')

const TOKEN = process.env.TELEGRAM_BOT_TOKEN
const SECRET = process.env.WHATSAPP_CONTROL_SECRET
const PORT = Number(process.env.WHATSAPP_CONTROL_PORT || 8765)
const MAX = Math.min(3, Math.max(1, Number(process.env.WHATSAPP_MAX_USERS || 3)))
const DIR = process.env.WHATSAPP_SESSIONS_DIR || path.join(__dirname, 'sessions')

if (!TOKEN || !SECRET) {
  console.error('[WhatsApp] TELEGRAM_BOT_TOKEN ou secret de contrôle manquant.')
  process.exit(1)
}
fs.mkdirSync(DIR, {recursive:true})
const live = new Map()

const tg = async (method, data) => {
  const response = await fetch('https://api.telegram.org/bot' + TOKEN + '/' + method, {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
  })
  const result = await response.json()
  if (!result.ok) throw new Error(result.description || 'Telegram send error')
  return result
}
const say = (id, text) => tg('sendMessage', {chat_id:id, text}).catch(e => console.error('[WhatsApp Telegram]', e.message))
const authPath = (id, phone) => path.join(DIR, id + '_' + phone)
const wipe = (id, phone) => {
  const entry = live.get(id)
  if (entry?.phone === phone) live.delete(id)
  fs.rmSync(authPath(id, phone), {recursive:true, force:true})
}

async function connect(id, phone, entry = {phone}) {
  if (live.has(id) && live.get(id) !== entry) throw new Error('Une session existe déjà pour cet utilisateur.')
  live.set(id, entry)
  const b = await import('@whiskeysockets/baileys')
  const makeWASocket = b.default?.default || b.default || b.makeWASocket
  const {state, saveCreds} = await b.useMultiFileAuthState(authPath(id, phone))
  const {version} = await b.fetchLatestBaileysVersion()
  if (entry.stopped) return
  const sock = makeWASocket({auth:state, version, logger:require('pino')({level:'silent'})})
  entry.sock = sock
  entry.connected = false
  sock.ev.on('creds.update', saveCreds)

  let pairingStarted = false
  sock.ev.on('connection.update', async ({connection, lastDisconnect, qr}) => {
    if (entry.stopped) return
    // Baileys ne fournit pas toujours un QR quand on utilise le code de liaison.
    // L'état "connecting" est donc aussi utilisé pour déclencher la demande.
    if ((connection === 'connecting' || qr) && !pairingStarted && !state.creds.registered) {
      pairingStarted = true
      setTimeout(async () => {
        if (entry.stopped || state.creds.registered) return
        try {
          const code = await sock.requestPairingCode(phone)
          await say(id,
            '🔐 Code de liaison WhatsApp : ' + code +
            '\n\nSur WhatsApp : Appareils connectés → Connecter un appareil → Connecter avec le numéro de téléphone.' +
            '\n\nNe partage jamais ce code.')
        } catch (e) {
          pairingStarted = false
          console.error('[WhatsApp pairing]', e.stack || e.message)
          await say(id, 'Impossible de générer le code de liaison : ' + String(e.message || e).slice(0, 250) + '\nVérifie le numéro puis relance /wa_connect.')
        }
      }, 2500)
    }
    if (connection === 'open') {
      entry.connected = true
      await say(id, '✅ WhatsApp est connecté ! Envoie .menu depuis TON compte WhatsApp pour voir les commandes. /wa_stop déconnecte.')
    }
    if (connection === 'close') {
      entry.connected = false
      const status = lastDisconnect?.error?.output?.statusCode
      if (status === b.DisconnectReason.loggedOut ||
          (!state.creds.registered && status !== b.DisconnectReason.restartRequired)) {
        wipe(id, phone)
        await say(id, 'La session WhatsApp est fermée. Relance /whatsapp puis /wa_connect pour reconnecter.')
      } else {
        setTimeout(() => !entry.stopped && live.get(id) === entry &&
          connect(id, phone, entry).catch(e => console.error('[WhatsApp reconnect]', e.message)), 3000)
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
        const ctx = {
          sock, jid, text:rest.join(' '),
          targets:info.mentionedJid?.length ? info.mentionedJid : info.participant ? [info.participant] : []
        }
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

async function handleControl(req, res) {
  if (req.url === '/health' && req.method === 'GET') {
    res.writeHead(200, {'Content-Type':'application/json'})
    return res.end(JSON.stringify({ok:true, service:'baileys'}))
  }
  if (req.headers['x-wa-secret'] !== SECRET) {
    res.writeHead(403); return res.end('forbidden')
  }
  let body = ''
  for await (const chunk of req) {
    body += chunk
    if (body.length > 8192) { res.writeHead(413); return res.end('too large') }
  }
  let data = {}
  try { data = body ? JSON.parse(body) : {} } catch {
    res.writeHead(400); return res.end(JSON.stringify({error:'JSON invalide'}))
  }
  const id = String(data.userId || '')
  if (!/^\d{1,24}$/.test(id)) {
    res.writeHead(400); return res.end(JSON.stringify({error:'Identifiant Telegram invalide'}))
  }
  const current = live.get(id)

  if (req.url === '/connect' && req.method === 'POST') {
    const phone = String(data.phone || '').replace(/\D/g, '')
    if (phone.length < 8 || phone.length > 15) {
      res.writeHead(400); return res.end(JSON.stringify({error:'Numéro international invalide'}))
    }
    if (current) {
      res.writeHead(409); return res.end(JSON.stringify({error:'Une session est déjà active. Utilise /wa_status ou /wa_stop.'}))
    }
    if (live.size >= MAX) {
      res.writeHead(429); return res.end(JSON.stringify({error:'Limite de comptes atteinte : ' + MAX}))
    }
    if ([...live.values()].some(item => item.phone === phone)) {
      res.writeHead(409); return res.end(JSON.stringify({error:'Ce numéro est déjà associé à un compte.'}))
    }
    try {
      await connect(id, phone)
      res.writeHead(202, {'Content-Type':'application/json'})
      return res.end(JSON.stringify({ok:true, message:'Demande lancée. Le code sera envoyé dans ce chat Telegram.'}))
    } catch (e) {
      wipe(id, phone)
      res.writeHead(500, {'Content-Type':'application/json'})
      return res.end(JSON.stringify({error:e.message}))
    }
  }

  if (req.url === '/stop' && req.method === 'POST') {
    if (!current) {
      res.writeHead(404); return res.end(JSON.stringify({error:'Aucune session active.'}))
    }
    current.stopped = true
    try { await current.sock?.logout() } catch {}
    wipe(id, current.phone)
    res.writeHead(200, {'Content-Type':'application/json'})
    return res.end(JSON.stringify({ok:true, message:'Session effacée.'}))
  }

  if (req.url === '/status' && req.method === 'POST') {
    res.writeHead(200, {'Content-Type':'application/json'})
    return res.end(JSON.stringify({
      active:!!current, connected:!!current?.connected,
      phone:current?.phone || null, maximum:MAX, activeCount:live.size
    }))
  }

  res.writeHead(404); res.end('not found')
}

http.createServer((req, res) => {
  handleControl(req, res).catch(e => {
    console.error('[WhatsApp control]', e)
    if (!res.headersSent) res.writeHead(500)
    res.end(JSON.stringify({error:'Erreur interne du gestionnaire WhatsApp'}))
  })
}).listen(PORT, '127.0.0.1', () => {
  console.log('[WhatsApp] Service Baileys prêt sur 127.0.0.1:' + PORT + ' (max ' + MAX + ')')
})

;(async () => {
  const folders = fs.readdirSync(DIR).filter(x => /^\d+_\d{8,15}$/.test(x)).slice(0, MAX)
  for (const folder of folders) {
    const [id, phone] = folder.split('_')
    connect(id, phone).catch(e => console.error('[WhatsApp restore]', e.message))
  }
})()
