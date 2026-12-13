import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {execFileSync} from 'node:child_process'
import {DatabaseSync} from 'node:sqlite'

test('configured launchers share a mailbox and record only operational metrics',()=>{
 const dir=fs.mkdtempSync(join(tmpdir(),'workflow-'))
 try{
  const legacy=join(import.meta.dirname,'../../bridge.mjs')
  const entry=fs.existsSync(legacy)&&fs.readFileSync(legacy,'utf8').trim()==="import './agent-workflow/bridge/bridge.mjs'"?legacy:join(import.meta.dirname,'bridge.mjs')
  const env={...process.env,AGENT_WORKFLOW_HOME:dir}
  const query={project:'sandbox',thread:'trial'}
  function call(role,name,args){
   const input=JSON.stringify({jsonrpc:'2.0',method:'tools/call',params:{name,arguments:{...query,...args}},id:1})+'\n'
   const response=JSON.parse(execFileSync(process.execPath,[entry,role],{input,encoding:'utf8',env}))
   assert.ok(!response.result.isError)
   return JSON.parse(response.result.content[0].text)
  }
  assert.deepEqual(call('gemini','inbox'),[])
  const {id}=call('codex','send',{body:'private text',status:'awaiting_reply'})
  assert.equal(call('gemini','inbox')[0].id,id)
  const reply={reply_to:id,status:'done',body:'reviewed'}
  call('gemini','send',reply)
  assert.ok(call('gemini','send',reply).reused)
  assert.equal(call('codex','inbox')[0].reply_to,id)
  const db=new DatabaseSync(join(dir,'messages.sqlite'),{readOnly:true})
  const stats=db.prepare('SELECT * FROM bridge_stats').all()
  assert.equal(stats.length,6)
  assert.ok(stats.some(r=>r.outcome==='empty'))
  assert.ok(stats.some(r=>r.outcome==='reused'))
  assert.ok(!JSON.stringify(stats).includes('private text'))
  db.close()
 }finally{fs.rmSync(dir,{recursive:true})}
})
