import test from 'node:test'
import assert from 'node:assert/strict'
import {DatabaseSync} from 'node:sqlite'
import {execFileSync} from 'node:child_process'
import {mkdtempSync,rmSync,readFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'

test('report separates message history from recorded calls without disclosing content',t=>{
 const dir=mkdtempSync(join(tmpdir(),'p3-report-'))
 t.after(()=>rmSync(dir,{recursive:true}))
 const file=join(dir,'messages.sqlite')
 const report=(...args)=>JSON.parse(execFileSync(process.execPath,['report.mjs',...args],{
  cwd:import.meta.dirname,env:{...process.env,AGENT_WORKFLOW_HOME:dir},encoding:'utf8'
 }))
 const db=new DatabaseSync(file)
 try{
  db.exec(`CREATE TABLE messages(project,sent,acknowledged,body);
   INSERT INTO messages VALUES ('one','2026-01-01 00:00:00','2026-01-01 00:00:04','secret body'),
   ('one','2026-01-01 00:00:01',NULL,'second'),('other','2026-01-01',NULL,'other secret');`)
  const old=report('one')
  assert.equal(old.observations.coverage,'unavailable')
  assert.equal(old.observations.empty_inbox_fraction,null)
  assert.deepEqual(old.messages,{messages:2,processed:1,unprocessed:1,avg_processed_seconds:4})
  db.exec(`CREATE TABLE bridge_stats(project,role,tool,outcome,ms);
   INSERT INTO bridge_stats VALUES ('one','codex','inbox','empty',1),
   ('one','codex','inbox','empty',25000),('one','gemini','inbox','ok',2),
   ('one','gemini','send','reused',3),('other','codex','inbox','empty',99999);`)
 }finally{db.close()}
 const before=readFileSync(file)
 const r=report('one')
 assert.deepEqual(r.observations,{coverage:'recorded',inbox_calls:3,empty_inbox_calls:2,
  empty_inbox_fraction:2/3,reused_replies:1})
 assert.equal(r.stats.find(x=>x.outcome==='empty').total_ms,25001)
 assert.doesNotMatch(JSON.stringify(r),/secret|99999/)
 assert.match(r.interpretation.empty,/cannot be separated/)
 assert.equal(report('unused').observations.coverage,'no_samples')
 assert.equal(report().messages.messages,3)
 assert.deepEqual(readFileSync(file),before)
})
