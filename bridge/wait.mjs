import {DatabaseSync} from 'node:sqlite'
import {setTimeout as pause} from 'node:timers/promises'
import {join} from 'node:path'

const [role,project,topic='*',duration='1800',after='0']=process.argv.slice(2)
const seconds=Number(duration),cursor=Number(after)
if(!['codex','gemini'].includes(role)||!project?.trim()||!topic.trim()||
   !Number.isInteger(seconds)||seconds<1||seconds>3600||!Number.isSafeInteger(cursor)||cursor<0)
 throw Error('Usage: node wait.mjs codex|gemini project [thread|*] [seconds 1..3600] [after]')
const sender=role==='codex'?'gemini':'codex'
const db=new DatabaseSync(join(import.meta.dirname,'messages.sqlite'),{readOnly:true})
try{
 db.exec('PRAGMA busy_timeout=1000')
 const query=db.prepare(`SELECT id FROM messages WHERE project=? AND sender=? AND acknowledged IS NULL
 AND id>? AND (?='*' OR thread=?) ORDER BY id LIMIT 1`)
 const end=performance.now()+seconds*1000
 while(true){
  try{
   const row=query.get(project.trim(),sender,cursor,topic.trim(),topic.trim())
   if(row){console.log(JSON.stringify(row));break}
  }catch(e){if(![5,6].includes(e.errcode))throw e}
  const remaining=end-performance.now()
  if(remaining<=0){process.exitCode=2;break}
  await pause(Math.min(1000,remaining))
 }
}finally{db.close()}
