import {DatabaseSync} from 'node:sqlite'
import {database} from './runtime.mjs'
const db=new DatabaseSync(database,{readOnly:true})
try{
 const project=process.argv[2] || null
 const stats=db.prepare(`SELECT role,tool,outcome,count(*) calls,sum(ms) total_ms,
 max(ms) longest_ms FROM bridge_stats WHERE (? IS NULL OR project=?)
 GROUP BY role,tool,outcome ORDER BY role,tool,outcome`).all(project,project)
 const messages=db.prepare(`SELECT count(*) messages,count(acknowledged) processed,
 count(*)-count(acknowledged) unprocessed,
 round(avg((julianday(acknowledged)-julianday(sent))*86400),1) avg_processed_seconds
 FROM messages WHERE (? IS NULL OR project=?)`).get(project,project)
 console.log(JSON.stringify({project,messages,stats},null,2))
}finally{db.close()}
