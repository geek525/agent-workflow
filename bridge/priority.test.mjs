import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {execFileSync} from 'node:child_process'
import {DatabaseSync} from 'node:sqlite'

test('discussion and working respect project, priority, age and deferred older IDs',t=>{
 const dir=fs.mkdtempSync(join(tmpdir(),'priority-'))
 t.after(()=>fs.rmSync(dir,{recursive:true}))
 const env={...process.env,AGENT_WORKFLOW_HOME:dir}
 function call(name,args={},role='gemini'){
  const input=JSON.stringify({jsonrpc:'2.0',id:1,method:'tools/call',params:{name,arguments:{project:'demo',...args}}})+'\n'
  const {result,error}=JSON.parse(execFileSync(process.execPath,[join(import.meta.dirname,'bridge.mjs'),role],{input,encoding:'utf8',env}))
  if(error || result.isError)throw Error(error?.message ?? result.content[0].text)
  return JSON.parse(result.content[0].text)
 }
 const send=(priority,extra={})=>call('send',{body:'body',thread:'x',priority,...extra},'codex')
 const low=send('low'), normal=send(), urgent=send('urgent')
 assert.equal(normal.priority,'normal')
 send('urgent',{thread:'other'})
 send('urgent',{project:'other'})
 const working={thread:'x',mode:'working'}
 const ids=args=>call('inbox',args).map(r=>r.id)
 assert.deepEqual(ids(working),[urgent.id])
 assert.deepEqual(ids({...working,delay_seconds:0}),[urgent.id,normal.id])
 assert.deepEqual(ids({...working,delay_seconds:0,limit:1}),[urgent.id])
 call('ack',{id:urgent.id})
 assert.deepEqual(ids(working),[])
 const db=new DatabaseSync(join(dir,'messages.sqlite'))
 try{
  db.prepare("UPDATE messages SET sent=datetime('now','-301 seconds') WHERE id=?").run(normal.id)
 }finally{db.close()}
 assert.deepEqual(ids(working),[normal.id])
 assert.deepEqual(ids({thread:'x',mode:'discussion'}),[low.id,normal.id])
 assert.deepEqual(ids({thread:'x'}),[low.id,normal.id])
 call('ack',{id:normal.id})
 assert.deepEqual(ids(working),[])
 assert.deepEqual(ids({thread:'x'}),[low.id])
 send('normal')
 send('normal')
 assert.equal(call('history').length,5)
 assert.equal(call('history',{after:5}).length,2)
 assert.equal(call('history',{limit:20}).length,6)
 assert.throws(()=>send('bad'),/priority/)
 for(const args of [{mode:'invalid'},{limit:21},{delay_seconds:-1}])
  assert.throws(()=>call('inbox',args),/Invalid/)
})
