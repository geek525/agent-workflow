import fs from 'node:fs'
import {join,dirname} from 'node:path'
import {homedir} from 'node:os'
import {createHash} from 'node:crypto'

const root=dirname(import.meta.dirname)
const known={
 'bridge-contact':'6615f6a0354a53787f5b562cb3819248f2e9645e1bbc6d3be08841c681dc81ad',
 'bridge-collab':'d86e1236b7f675dd559ee8395d40b41be49d991a8a4f1e7d242dde3b095a35a4'
}
const p3={
 'bridge-contact':'104deb16c3daf3045bff62d033535f18d7291fc33f7c96893132fc3de6a2eb37',
 'bridge-collab':'7217048b6c48dcc1fcdeba808c7a8b0a2bb46842120edfaFF1d516762ca22581'.toLowerCase()
}
const updates=[]
for(const name of Object.keys(known)){
 const text=fs.readFileSync(join(root,'skills',name,'SKILL.md'),'utf8')
  .replaceAll('__BRIDGE_WAIT__',()=>join(root,'bridge','wait.mjs'))
  .replaceAll('__BRIDGE_MANAGER__',()=>join(root,'View-Mail.cmd'))
 if(!process.argv.includes('--sync-both')){console.log(text);continue}
 for(const parent of ['.codex/skills','.gemini/config/skills']){
  const path=join(homedir(),parent,name,'SKILL.md')
  const before=fs.readFileSync(path,'utf8')
  if(before===text)continue
  if(![known[name],p3[name]].includes(createHash('sha256').update(before).digest('hex')))
   throw Error('Unexpected local edits, nothing written: '+path)
  updates.push({path,before,text})
 }
}
if(process.argv.includes('--sync-both')){
 const suffix='.workflow-'+Date.now()+'.bak'
 for(const u of updates)fs.copyFileSync(u.path,u.path+suffix,fs.constants.COPYFILE_EXCL)
 const written=[]
 try{
  for(const u of updates){
   if(fs.readFileSync(u.path,'utf8')!==u.before)throw Error('File changed: '+u.path)
   written.push(u)
   fs.writeFileSync(u.path,u.text)
   if(fs.readFileSync(u.path,'utf8')!==u.text)throw Error('Verification failed')
  }
 }catch(e){
  for(const u of written.reverse())fs.copyFileSync(u.path+suffix,u.path)
  throw e
 }
 console.log('Verified both clients. Updated:',written.length)
}
