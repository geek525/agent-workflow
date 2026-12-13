import {spawn} from 'node:child_process'
import {createInterface} from 'node:readline'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import assert from 'node:assert/strict'
import test from 'node:test'
test('two MCP processes and offline delivery',{timeout:15000},async t=>{
 const dir=mkdtempSync(join(tmpdir(),'bridge-'))
 const clients=[]
 t.after(async()=>{
  await Promise.all(clients.map(c=>c.stop()))
  rmSync(dir,{recursive:true})
 })
 async function client(role){
  const child=spawn(process.execPath,['bridge.mjs',role,join(dir,'test.db')],{cwd:import.meta.dirname,stdio:['pipe','pipe','inherit']})
  const closed=new Promise(resolve=>child.on('close',resolve))
  const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]()
  let id=0
  async function rpc(method,params){
   child.stdin.write(JSON.stringify({jsonrpc:'2.0',id:++id,method,params})+'\n')
   const res=JSON.parse((await lines.next()).value)
   assert.equal(res.id,id)
   if(res.error) throw Error(res.error.message)
   return res.result
  }
  const c={stop(){child.stdin.end();return closed},async call(name,args){
   const r=await rpc('tools/call',{name,arguments:args})
   if(r.isError) throw Error(r.content[0].text)
   return JSON.parse(r.content[0].text)
  }}
  clients.push(c)
  assert.equal((await rpc('initialize',{protocolVersion:'2025-06-18',capabilities:{},clientInfo:{name:role,version:'1'}})).protocolVersion,'2025-06-18')
  child.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
  assert.equal((await rpc('tools/list')).tools.length,5)
  return c
 }
 const legacy=new DatabaseSync(join(dir,'test.db'))
 legacy.exec("CREATE TABLE messages(id INTEGER PRIMARY KEY,sender TEXT NOT NULL,thread TEXT NOT NULL,body TEXT NOT NULL,sent TEXT DEFAULT CURRENT_TIMESTAMP,acknowledged TEXT); INSERT INTO messages(sender,thread,body) VALUES('codex','old','legacy')")
 legacy.close()
 const a=await client('codex'),b=await client('gemini')
 assert.equal((await b.call('inbox',{thread:'old'}))[0].project,'default')
 const thread='demo',body='你好\nGemini'
 const {id:scoped}=await a.call('send',{project:'one',thread,body})
 assert.deepEqual(await b.call('inbox',{project:'two',thread}),[])
 assert.deepEqual(await b.call('history',{project:'two',thread}),[])
 assert.equal((await b.call('inbox',{project:'one',thread}))[0].id,scoped)
 await assert.rejects(b.call('ack',{project:'two',id:scoped}),/incoming/)
 await b.call('ack',{project:'one',id:scoped})
 await b.call('ack',{id:1})
 const waiting=b.call('inbox',{thread,wait_seconds:3})
 const {id}=await a.call('send',{thread,body})
 assert.equal((await waiting)[0].body,body)
 assert.deepEqual(await a.call('inbox'),[])
 assert.deepEqual(await b.call('inbox',{thread:'other'}),[])
 await assert.rejects(a.call('ack',{id}),/incoming/)
 await assert.rejects(a.call('send',{thread,body,sender:'gemini'}),/Unknown argument/)
 await b.call('ack',{id})
 await b.call('ack',{id})
 assert.deepEqual(await b.call('inbox'),[])
 const scope={project:'v2',thread:'plans'}
 const request={...scope,body:'review',status:'awaiting_reply'}
 await assert.rejects(a.call('send',{...request,status:'invalid'}),/Invalid/)
 const req=await a.call('send',request)
 const reply={...scope,body:'accepted',reply_to:req.id,status:'done'}
 await assert.rejects(b.call('send',{...reply,thread:'wrong'}),/matching/)
 await assert.rejects(b.call('send',{...reply,project:'wrong'}),/matching/)
 await assert.rejects(a.call('send',reply),/matching/)
 assert.equal((await b.call('inbox',scope)).length,1)
 const res=await b.call('send',reply)
 assert.equal((await b.call('send',reply)).id,res.id)
 await assert.rejects(b.call('send',{...reply,body:'different'}),/Already/)
 await assert.rejects(a.call('send',{...reply,reply_to:res.id}),/matching/)
 assert.deepEqual(await b.call('inbox',scope),[])
 assert.equal((await a.call('history',scope)).length,2)
 assert.equal((await a.call('inbox',scope))[0].reply_to,req.id)
 const notice=await a.call('send',{...request,status:'notify'})
 await assert.rejects(b.call('send',{...reply,reply_to:notice.id}),/matching/)
 await b.call('ack',{project:scope.project,id:notice.id})
 await assert.rejects(a.call('send',{...request,status:'stop'}),/Invalid/)
 await a.stop()
 await b.call('send',{thread,body:'收到'})
 const restarted=await client('codex')
 assert.equal((await restarted.call('inbox'))[0].body,'收到')
 assert.equal((await restarted.call('history',{after:id})).length,1)
})
import {execFileSync} from 'node:child_process'
test('installer preserves settings and backs up both files',()=>{
 const dir=mkdtempSync(join(tmpdir(),'bridge-install-'))
 try{
  const c=join(dir,'.codex'),g=join(dir,'.gemini','config')
  fs.mkdirSync(c);fs.mkdirSync(g,{recursive:true})
  const a=join(c,'config.toml'),b=join(g,'mcp_config.json')
  fs.writeFileSync(a,'test = true')
  fs.writeFileSync(b,'{"mcpServers":{"other":{}}}')
  const env={...process.env,HOME:dir,USERPROFILE:dir}
  const result=execFileSync(process.execPath,['install.mjs','--apply'],{cwd:import.meta.dirname,env,encoding:'utf8'})
  const suffix=result.match(/Backup suffix (\S+)/)[1]
  assert.equal(fs.readFileSync(a+suffix,'utf8'),'test = true')
  assert.equal(fs.readFileSync(b+suffix,'utf8'),'{"mcpServers":{"other":{}}}')
  assert.match(fs.readFileSync(a,'utf8'),/^test = true[\s\S]*"codex"/)
  const servers=JSON.parse(fs.readFileSync(b)).mcpServers
  assert.deepEqual(servers.other,{})
  assert.equal(servers.agent_bridge.args[1],'gemini')
 }finally{rmSync(dir,{recursive:true})}
})
import fs from 'node:fs'
import {DatabaseSync} from 'node:sqlite'
test('local skill and Codex CLI in isolated directory',()=>{
 const dir=mkdtempSync(join(tmpdir(),'bridge-skill-'))
 try{
  for(const file of ['bridge.mjs','install-skill.mjs','mailbox.mjs','wait.mjs','runtime.mjs','session.mjs','report.mjs'])
   fs.copyFileSync(join(import.meta.dirname,file),join(dir,file))
  const options={cwd:dir,env:{...process.env,AGENT_WORKFLOW_HOME:dir,HOME:dir,USERPROFILE:dir},encoding:'utf8'}
  fs.cpSync(join(import.meta.dirname,'..','skills'),join(dir,'skills'),{recursive:true})
  const preview=execFileSync(process.execPath,['install-skill.mjs'],{encoding:'utf8',cwd:import.meta.dirname})
  assert.equal((preview.match(/^name: bridge-/gm)||[]).length,2)
  for(const word of ['找基米','找GPT','协作基米','协作GPT','协作模式','notify','reply_to','wait.mjs'])
   assert.ok(preview.includes(word))
  const call=(name,input)=>JSON.parse(execFileSync(process.execPath,['mailbox.mjs',name],{...options,input:JSON.stringify(input)}))
  const query={project:'example',thread:'topic'}
  assert.equal(call('send',{...query,body:'你好'}).sender,'codex')
  assert.equal(call('history',query)[0].body,'你好')
  const stats=JSON.parse(execFileSync(process.execPath,['report.mjs','example'],options))
  assert.equal(stats.messages.messages,1)
  assert.equal(stats.stats.length,2)
  assert.ok(!JSON.stringify(stats).includes('你好'))
  const db=new DatabaseSync(join(dir,'messages.sqlite'))
  const insert=db.prepare("INSERT INTO messages(sender,project,thread,body) VALUES('gemini',?,?,?)")
  insert.run('other','topic','wrong project')
  insert.run('example','other','wrong thread')
  const first=insert.run('example','topic','first').lastInsertRowid
  insert.run('example','topic','second')
  db.close()
  const wait=(role,topic,after=0)=>execFileSync(process.execPath,['wait.mjs',role,'example',topic,'1',String(after)],{...options,timeout:5000})
  assert.equal(JSON.parse(wait('gemini','topic')).id,1)
  assert.equal(JSON.parse(wait('codex','topic')).id,first)
  assert.equal(JSON.parse(wait('codex','topic',first)).id,first+1)
  assert.throws(()=>wait('codex','missing'),e=>e.status===2 && !e.stdout)
  const log=execFileSync(process.execPath,['mailbox.mjs','watch'],{...options,input:JSON.stringify({...query,seconds:1}),timeout:5000})
  assert.deepEqual(log.trim().split('\n').map(line=>JSON.parse(line).body),['first','second'])
  assert.equal(call('inbox',query).length,2)
  assert.deepEqual(call('inbox',{...query,after:first}).map(row=>row.body),['second'])

 }finally{rmSync(dir,{recursive:true})}
})
