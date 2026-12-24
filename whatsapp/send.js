const fs=require('fs')
const path=require('path')
const file=name=>path.join(__dirname,name)
module.exports=(sock,jid,name,text,quoted)=>{
  let content={text}
  if(name==='menu'){
    if(fs.existsSync(file('menu.mp4'))) content={video:fs.readFileSync(file('menu.mp4')),caption:text}
    else if(fs.existsSync(file('menu.jpg'))) content={image:fs.readFileSync(file('menu.jpg')),caption:text}
  }
  return sock.sendMessage(jid,content,{quoted})
}
