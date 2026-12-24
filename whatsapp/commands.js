const C = {}
const add = (cat,name,run) => { C[name] = {cat,run} }
const pick = a => a[Math.floor(Math.random()*a.length)]
const rnd = (a,b) => a+Math.floor(Math.random()*(b-a+1))
const nums = t => (t.replace(/,/g,'.').match(/-?\d+(?:\.\d+)?/g)||[]).map(Number)
const fmt = n => Number.isFinite(n) ? String(Math.round(n*10000)/10000) : 'Calcul impossible'
const need = (t,f,ex) => t ? f(t) : 'Exemple : '+ex
const up='ABCDEFGHIJKLMNOPQRSTUVWXYZ', low=up.toLowerCase()
const font=(U,L)=>t=>[...t].map(c=>up.includes(c)?String.fromCodePoint(U+up.indexOf(c)):low.includes(c)?String.fromCodePoint(L+low.indexOf(c)):c).join('')
const styles={gras:[0x1D400,0x1D41A],script:[0x1D4D0,0x1D4EA],gothique:[0x1D56C,0x1D586],sans:[0x1D5A0,0x1D5BA],machine:[0x1D670,0x1D68A]}
for(const [n,[U,L]] of Object.entries(styles)) add('Styles',n,({text})=>need(text,font(U,L),'.'+n+' salut'))
const textTools={
 maj:t=>t.toUpperCase(),min:t=>t.toLowerCase(),inverse:t=>[...t].reverse().join(''),
 compte:t=>t.length+' caractères, '+t.trim().split(/\s+/).filter(Boolean).length+' mots',
 titre:t=>t.replace(/(^|\s)\S/g,c=>c.toUpperCase()),espace:t=>[...t].join(' '),colle:t=>t.replace(/\s+/g,''),
 voyelles:t=>(t.match(/[aeiouyàâéèêëîïôùû]/gi)||[]).length+' voyelles',
 binaire:t=>[...Buffer.from(t)].map(b=>b.toString(2).padStart(8,'0')).join(' '),
 hexa:t=>Buffer.from(t).toString('hex'),base64:t=>Buffer.from(t).toString('base64'),
 debase64:t=>Buffer.from(t,'base64').toString(),url:t=>encodeURIComponent(t),
 clap:t=>t.split(/\s+/).join(' 👏 '),barre:t=>'~'+t+'~',italique:t=>'_'+t+'_',
 palindrome:t=>{const s=t.toLowerCase().replace(/[^a-z0-9]/g,'');return s===[...s].reverse().join('')?'Oui ✅':'Non ❌'},
 trier:t=>t.split(/\s+/).sort().join(' '),repete:t=>Array(5).fill(t).join('\n')
}
for(const [n,f] of Object.entries(textTools)) add('Texte',n,({text})=>need(text,f,'.'+n+' salut'))
const conv={kmmiles:x=>x*.621371,mileskm:x=>x*1.609344,mpieds:x=>x*3.28084,piedsm:x=>x*.3048,cmpouces:x=>x/2.54,poucescm:x=>x*2.54,kglivres:x=>x*2.20462,livreskg:x=>x/2.20462,cf:x=>x*9/5+32,fc:x=>(x-32)*5/9,ck:x=>x+273.15,kc:x=>x-273.15,kmhms:x=>x/3.6,mskmh:x=>x*3.6,hmin:x=>x*60,minh:x=>x/60,jh:x=>x*24,hj:x=>x/24,semj:x=>x*7,fcfaeuro:x=>x/655.957,eurofcfa:x=>x*655.957}
for(const [n,f] of Object.entries(conv)) add('Conversion',n,({text})=>{const [x]=nums(text);return x===undefined?'Exemple : .'+n+' 10':fmt(f(x))})
const math={somme:a=>a.reduce((s,x)=>s+x,0),produit:a=>a.reduce((s,x)=>s*x,1),moyenne:a=>a.reduce((s,x)=>s+x,0)/a.length,max:a=>Math.max(...a),min2:a=>Math.min(...a),carre:([x])=>x*x,cube:([x])=>x**3,racine:([x])=>Math.sqrt(x),puissance:([x,y])=>x**y,pourcent:([p,t])=>p*t/100,moitie:([x])=>x/2,double:([x])=>x*2,reste:([x,y])=>x%y,aire:([l,L])=>l*L,cercle:([r])=>Math.PI*r*r}
for(const [n,f] of Object.entries(math)) add('Maths',n,({text})=>{const a=nums(text);return a.length?fmt(f(a)):'Exemple : .'+n+' 10 5'})
add('Maths','calc',({text})=>{if(!/^[\d\s+\-*/().]+$/.test(text))return 'Exemple : .calc (5+3)*2';try{return fmt(Function('"use strict";return ('+text+')')())}catch{return 'Calcul invalide'}})
add('Maths','table',({text})=>{const [x]=nums(text);return x===undefined?'Exemple : .table 7':Array.from({length:10},(_,i)=>x+' × '+(i+1)+' = '+x*(i+1)).join('\n')})
const games={pileouface:['Pile 🪙','Face 🪙'],de:['⚀ 1','⚁ 2','⚂ 3','⚃ 4','⚄ 5','⚅ 6'],ouinon:['Oui ✅','Non ❌'],pfc:['Pierre 🪨','Feuille 🍃','Ciseaux ✂️'],blague:['Pourquoi les plongeurs plongent-ils en arrière ? Sinon ils tombent dans le bateau.','Que dit un zéro à un huit ? Jolie ceinture !'],devinette:['Plus je sèche, plus je suis mouillée. Qui suis-je ? (la serviette)','J’ai des dents mais je ne mords pas. (le peigne)'],citation:['Petit à petit, l’oiseau fait son nid.','Qui ne tente rien n’a rien.'],anime:['Naruto','One Piece','Black Clover','Demon Slayer'],pays:['🇲🇱 Mali','🇸🇳 Sénégal','🇨🇮 Côte d’Ivoire','🇯🇵 Japon']}
for(const [n,a] of Object.entries(games)) add('Fun',n,()=>pick(a))
add('Fun','nombre',({text})=>{const [a=1,b=100]=nums(text);return String(rnd(Math.min(a,b),Math.max(a,b)))})
add('Fun','choisir',({text})=>need(text,t=>pick(t.split(',')).trim(),'.choisir riz, fonio'))
add('Fun','motdepasse',()=>require('crypto').randomBytes(9).toString('base64url'))
add('Infos','ping',()=> 'Pong 🏓')
add('Infos','alive',()=> 'En ligne ✅ depuis '+Math.floor(process.uptime()/60)+' min')
add('Infos','heure',()=>new Date().toLocaleTimeString('fr-FR',{timeZone:'Africa/Bamako'}))
add('Infos','date',()=>new Date().toLocaleDateString('fr-FR',{timeZone:'Africa/Bamako',dateStyle:'full'}))
add('Infos','owner',()=> '© Empereur tech')
const act=(n,a)=>add('Groupe',n,async({sock,jid,targets})=>{if(!targets.length)return 'Mentionne ou réponds à quelqu’un.';await sock.groupParticipantsUpdate(jid,targets,a);return 'Fait ✅'})
act('kick','remove');act('promote','promote');act('demote','demote')
add('Groupe','add',async({sock,jid,text})=>{const n=text.replace(/\D/g,'');if(!n)return 'Exemple : .add 223XXXXXXXX';await sock.groupParticipantsUpdate(jid,[n+'@s.whatsapp.net'],'add');return 'Demande envoyée ✅'})
add('Groupe','tagall',async({sock,jid,meta,text})=>{const ids=meta.participants.map(p=>p.id);await sock.sendMessage(jid,{text:(text||'📢')+'\n'+ids.map(i=>'@'+i.split('@')[0]).join(' '),mentions:ids})})
const setting=(n,v)=>add('Groupe',n,async({sock,jid})=>{await sock.groupSettingUpdate(jid,v);return 'Fait ✅'})
setting('fermer','announcement');setting('ouvrir','not_announcement')
add('Groupe','nomgroupe',async({sock,jid,text})=>{if(!text)return 'Exemple : .nomgroupe Les boss';await sock.groupUpdateSubject(jid,text);return 'Fait ✅'})
add('Groupe','description',async({sock,jid,text})=>{await sock.groupUpdateDescription(jid,text);return 'Fait ✅'})
add('Groupe','lien',async({sock,jid})=>'https://chat.whatsapp.com/'+await sock.groupInviteCode(jid))
add('Infos','menu',()=>{const g={};for(const [n,c] of Object.entries(C))(g[c.cat]||=[]).push('.'+n);return '╭─ 👑 EMPEREUR BOT ─╮\n'+Object.keys(C).length+' commandes\n\n'+Object.entries(g).map(([k,v])=>'*'+k+'*\n'+v.join(' ')).join('\n\n')+'\n\n© Empereur tech'})
module.exports=C
