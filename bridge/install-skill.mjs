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
 'bridge-collab':'7217048b6c48dcc1fcdebaf09c7a8b0a2bb46842120edfaff1d516762ca22581'
}
const p4={
  "bridge-collab": "d8802ad22ebcd9dcb0d38e79025fe2d93f489e0227c81d8ae1df224632599bef",
  "bridge-contact": "2442e7787bd7fcdce01c9bd9c9637f459baa7b135eb35297178057328434deff"
}
const p5={
 'bridge-collab':'99ab85ec2e6757ef4f4c84c0465f553b91b7c69b0ee554ee219d604bac440cb8',
 'bridge-contact':'ace79a78afcf28106454f3934e67b8a8ddc98b054063fbbdb008414d095dfc0e'
}
const v22={
 'bridge-collab':'3f9542feccef2aae45364ded41af411fd166158d11e5da8fb3e5695f693089f2',
 'bridge-contact':'c3d43ddb1d524f76f6e06dd6e083eb603db9da9815487243cb517badaa7eb8b1'
}
const updates=[]
for(const name of Object.keys(known)){
 const text=fs.readFileSync(join(root,'skills',name,'SKILL.md'),'utf8')
  .replaceAll('__BRIDGE_CHECK__',()=>join(root,'Preflight.cmd'))
  .replaceAll('__BRIDGE_WAIT__',()=>join(root,'bridge','wait.mjs'))
  .replaceAll('__BRIDGE_MANAGER__',()=>join(root,'View-Mail.cmd'))
 if(!process.argv.includes('--sync-both')){console.log(text);continue}
 for(const parent of ['.codex/skills','.gemini/config/skills']){
  const path=join(homedir(),parent,name,'SKILL.md')
  const before=fs.readFileSync(path,'utf8')
  if(before===text)continue
  if(![known[name],p3[name],p4[name],p5[name],v22[name]].includes(createHash('sha256').update(before).digest('hex')))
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
