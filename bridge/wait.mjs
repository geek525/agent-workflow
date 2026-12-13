import {DatabaseSync} from 'node:sqlite'
import {setTimeout as pause} from 'node:timers/promises'
import {database} from './runtime.mjs'

const [role,project,topic='*',duration='1800',after='0',mode='discussion',delay='300',sessionId]=process.argv.slice(2)
const seconds=Number(duration),cursor=Number(after),age=Number(delay)
if(!['codex','gemini'].includes(role)||!project?.trim()||!topic.trim()||
   !Number.isInteger(seconds)||seconds<1||seconds>3600||!Number.isSafeInteger(cursor)||cursor<0||
   !['discussion','working'].includes(mode)||!/^\d+$/.test(delay)||age>3600||(sessionId!==undefined && !/^[1-9]\d*$/.test(sessionId))||process.argv.length>10)
 throw Error('Usage: node wait.mjs codex|gemini project [thread|*] [seconds 1..3600] [after] [discussion|working] [delay_seconds 0..3600] [session_id]')
const sender=role==='codex'?'gemini':'codex'
const sid=sessionId!==undefined?Number(sessionId):null
const db=new DatabaseSync(database,{readOnly:true})

function prepare(){
 const columns=db.prepare('PRAGMA table_info(messages)').all().map(c=>c.name)
 const hasSessionView=!!db.prepare("SELECT 1 FROM sqlite_master WHERE type='view' AND name='session_state'").get()
 const sessionQuery=sid!==null&&hasSessionView?db.prepare('SELECT * FROM session_state WHERE session_id=? AND project=?'):null
 const checkSession=sid===null?null:()=>(sessionQuery?sessionQuery.get(sid,project.trim()):null)
 if(sid!==null && !columns.includes('session_id')){
  return {checkSession,lookup:()=>null}
 }
 const args=[project.trim(),sender,cursor,topic.trim(),topic.trim()]
 let sql="SELECT id FROM messages WHERE project=? AND sender=? AND acknowledged IS NULL AND id>? AND (?='*' OR thread=?)"
 if(sid!==null){sql+=' AND session_id=?';args.push(sid)}
 if(mode==='working'){
  const priority=columns.includes('priority')?"coalesce(priority,'normal')":"'normal'"
  const sent=columns.includes('sent')?'sent':'NULL'
  sql+=` AND (${priority}='urgent' OR (${priority} NOT IN ('urgent','low')
         AND (?=0 OR (julianday('now')-julianday(${sent}))*86400>=?)))
         ORDER BY CASE WHEN ${priority}='urgent' THEN 0 ELSE 1 END, id`
  args.push(age,age)
 }else sql+=' ORDER BY id'
 const query=db.prepare(sql+' LIMIT 1')
 return {checkSession,lookup:()=>query.get(...args)}
}

try{
 db.exec('PRAGMA busy_timeout=500')
 const version=db.prepare('PRAGMA schema_version')
 let schema,queries
 const end=performance.now()+seconds*1000
 while(true){
  try{
   // A bridge upgrade can add priority/session_id while an older mailbox is being watched.
   const current=version.get().schema_version
   if(schema!==current){queries=prepare();schema=current}
   if(queries.checkSession){
    const s=queries.checkSession()
    if(!s?.[role]||!['solo','paired'].includes(s.state)){
     console.log(JSON.stringify({state:s?.state??'off',final_id:s?.final_id??null}))
     process.exitCode=3
     break
    }
   }
   const row=queries.lookup()
   if(row){console.log(JSON.stringify(row));break}
  }catch(e){
   if(e.errcode===17) schema=undefined
   else if(![5,6].includes(e.errcode))throw e
  }
  const remaining=end-performance.now()
  if(remaining<=0){process.exitCode=2;break}
  await pause(Math.min(1000,remaining))
 }
}finally{db.close()}
