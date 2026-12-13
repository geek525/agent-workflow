import fs from 'node:fs'
import {join,resolve,dirname} from 'node:path'
import {homedir} from 'node:os'
import {DatabaseSync} from 'node:sqlite'
import {database,home} from '../bridge/runtime.mjs'

const root=resolve(import.meta.dirname,'..')
const checks={}
const expected=join(root,'bridge','bridge.mjs')
function entry(path){
 if(!path || !fs.existsSync(path)) return false
 return resolve(path)===expected || (resolve(dirname(path),'agent-workflow','bridge','bridge.mjs')===expected &&
 fs.readFileSync(path,'utf8').trim()==="import './agent-workflow/bridge/bridge.mjs'")
}
function check(name,fn){
 try{checks[name]=!!fn()}catch{checks[name]=false}
}
check('node24',()=>Number(process.versions.node.split('.')[0])>=24)
check('guard',()=>fs.existsSync(join(root,'guard/src/agent_guard/cli.py')))
check('sharedSkills',()=>['bridge-contact','bridge-collab'].every(n=>fs.existsSync(join(root,'skills',n,'SKILL.md'))))
check('codex',()=>{
 const toml=fs.readFileSync(join(homedir(),'.codex/config.toml'),'utf8')
 const block=toml.split('[mcp_servers.agent_bridge]')[1].split(/^\s*\[/m)[0]
 const args=JSON.parse(block.match(/^args\s*=\s*(\[.*\])/m)[1])
 return args[1]==='codex' && entry(args[0])
})
check('gemini',()=>{
 const args=JSON.parse(fs.readFileSync(join(homedir(),'.gemini/config/mcp_config.json'),'utf8')).mcpServers.agent_bridge.args
 return args[1]==='gemini' && entry(args[0])
})
check('database',()=>{
 const db=new DatabaseSync(database,{readOnly:true})
 try{
  const count=db.prepare('SELECT count(*) n FROM messages').get().n
  console.log(JSON.stringify({home,count}))
  return db.prepare('PRAGMA quick_check').get().quick_check==='ok' &&
    db.prepare("SELECT 1 FROM sqlite_master WHERE name='bridge_stats'").get()
 }finally{db.close()}
})
console.log(JSON.stringify(checks))
if(Object.values(checks).includes(false))process.exitCode=1
