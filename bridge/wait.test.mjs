import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {spawnSync} from 'node:child_process'
import {DatabaseSync} from 'node:sqlite'

test('read-only work waits skip delayed and low mail, allow urgent preemption and handle legacy schema',t=>{
 const dir=fs.mkdtempSync(join(tmpdir(),'p4-wait-'))
 t.after(()=>fs.rmSync(dir,{recursive:true}))
 const path=join(dir,'messages.sqlite')
 const db=new DatabaseSync(path)
 function wait(...options){
  const before=fs.readFileSync(path)
  const result=spawnSync(process.execPath,[join(import.meta.dirname,'wait.mjs'),'codex','demo','topic','1',...options],{
   env:{...process.env,AGENT_WORKFLOW_HOME:dir},timeout:5000,encoding:'utf8'
  })
  assert.deepEqual(fs.readFileSync(path),before)
  if(result.status===2){assert.equal(result.stdout,'');return null}
  assert.equal(result.status,0,result.stderr)
  return JSON.parse(result.stdout).id
 }
 try{
  db.exec(`CREATE TABLE messages(id INTEGER PRIMARY KEY,project TEXT DEFAULT 'demo',sender TEXT DEFAULT 'gemini',
   thread TEXT DEFAULT 'topic',sent TEXT DEFAULT CURRENT_TIMESTAMP,acknowledged TEXT);
   INSERT INTO messages(id) VALUES(1);`)
  assert.equal(wait(),1)
  assert.equal(wait('0','working'),null)
  assert.equal(wait('0','working','0'),1)
  db.exec(`ALTER TABLE messages ADD COLUMN priority TEXT;
   UPDATE messages SET sent=datetime('now','-310 seconds');
   INSERT INTO messages(id,priority) VALUES(2,'low'),(3,'normal'),(4,'urgent');
   INSERT INTO messages(id,priority,project) VALUES(5,'urgent','other');
   INSERT INTO messages(id,priority,thread) VALUES(6,'urgent','other');
   INSERT INTO messages(id,priority,sender) VALUES(7,'urgent','codex');`)
  assert.equal(wait('0','discussion'),1)
  assert.equal(wait('0','working'),4)
  db.exec("UPDATE messages SET acknowledged=CURRENT_TIMESTAMP WHERE id=4")
  assert.equal(wait('0','working'),1)
  assert.equal(wait('1','working'),null)
  assert.equal(wait('1','discussion'),2)
  assert.equal(wait('1','working','0'),3)
 }finally{db.close()}
})

test('reject invalid mode or delay before opening a mailbox',()=>{
 for(const tail of [['bad'],['working','-1'],['working','3601'],['working','0.5']]){
  const r=spawnSync(process.execPath,[join(import.meta.dirname,'wait.mjs'),'codex','demo','*','1','0',...tail],{encoding:'utf8',env:{...process.env,AGENT_WORKFLOW_HOME:tmpdir()}})
  assert.equal(r.status,1)
  assert.match(r.stderr,/Usage: node wait/)
 }
})
