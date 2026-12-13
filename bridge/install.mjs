import fs from 'node:fs'
import {homedir} from 'node:os'
import {fileURLToPath} from 'node:url'
const home=homedir()
const c=home+'/.codex/config.toml',g=home+'/.gemini/config/mcp_config.json'
const read=f=>fs.readFileSync(f,'utf8')
const toml=read(c),raw=read(g),config=JSON.parse(raw)
const script=fileURLToPath(new URL('bridge.mjs',import.meta.url))
const command=process.execPath
const block='\n[mcp_servers.agent_bridge]\ncommand = '+JSON.stringify(command)+'\nargs = '+JSON.stringify([script,'codex'])+'\n'
if(toml.includes('agent_bridge')||config.mcpServers.agent_bridge) throw Error('Existing agent_bridge entry. Check both configs before changing.')
config.mcpServers.agent_bridge={command,args:[script,'gemini']}
console.log(c,block,g,config.mcpServers.agent_bridge)
if(process.argv.includes('--apply')){
 const suffix='.agent-bridge-'+Date.now()+'.bak'
 const changes=[[g,raw,JSON.stringify(config,null,2)+'\n'],[c,toml,toml+block]]
 for(const [file,original] of changes){
  if(read(file)!==original) throw Error('Config changed')
  fs.copyFileSync(file,file+suffix,fs.constants.COPYFILE_EXCL)
 }
 console.log('Backup suffix',suffix)
 const written=[]
 try{
  for(const [file,original,next] of changes){
   if(read(file)!==original) throw Error('Config changed')
   written.push(file)
   fs.writeFileSync(file,next)
  }
 }catch(e){
  for(const file of written) fs.copyFileSync(file+suffix,file)
  throw e
 }
 console.log('Installed. Restart both clients.')
}else console.log('Preview only. Run node install.mjs --apply to install.')
