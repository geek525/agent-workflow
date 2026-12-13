import {DatabaseSync} from 'node:sqlite'
import {database} from './runtime.mjs'

const project=process.argv[2]?.trim() || null
const db=new DatabaseSync(database,{readOnly:true})
try{
 db.exec('PRAGMA busy_timeout=5000; BEGIN')
 const messages=db.prepare(`SELECT count(*) messages,count(acknowledged) processed,
 count(*)-count(acknowledged) unprocessed,
 round(avg((julianday(acknowledged)-julianday(sent))*86400),1) avg_processed_seconds
 FROM messages WHERE (? IS NULL OR project=?)`).get(project,project)
 const hasStats=!!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bridge_stats'").get()
 const stats=hasStats?db.prepare(`SELECT role,tool,outcome,count(*) calls,sum(ms) total_ms,
 max(ms) longest_ms FROM bridge_stats WHERE (? IS NULL OR project=?)
 GROUP BY role,tool,outcome ORDER BY role,tool,outcome`).all(project,project):[]
 db.exec('COMMIT')
 const calls=(tool,outcome)=>stats.reduce((n,row)=>
  n+(row.tool===tool && (!outcome || row.outcome===outcome)?row.calls:0),0)
 const inbox=calls('inbox')
 const empty=calls('inbox','empty')
 const observations={
  coverage:!hasStats?'unavailable':stats.length?'recorded':'no_samples',
  inbox_calls:inbox, empty_inbox_calls:empty,
  empty_inbox_fraction:inbox?empty/inbox:null,
  reused_replies:calls('send','reused')
 }
 const interpretation={
  messages:'All stored messages in scope. Processing time is send to acknowledgement, not model latency.',
  stats:'Recorded tool calls only. Durations are wall time in ms, including requested waits.',
  empty:'An empty inbox can be an immediate check or a long poll. These cannot be separated.',
  unobserved:['wait.mjs activity','model calls, tokens and subscription usage','calls before instrumentation']
 }
 console.log(JSON.stringify({project,messages,stats,observations,interpretation},null,2))
}finally{db.close()}
