import {spawn} from 'node:child_process'
import {createInterface} from 'node:readline'
import {join} from 'node:path'
let input=''
process.stdin.setEncoding('utf8')
for await(const chunk of process.stdin) input+=chunk
const args=JSON.parse(input.replace(/^\uFEFF/,''))
const child=spawn(process.execPath,[join(import.meta.dirname,'bridge.mjs'),'codex'],{stdio:['pipe','pipe','inherit']})
const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]()
function send(data){child.stdin.write(JSON.stringify({jsonrpc:'2.0',...data})+'\n')}
async function rpc(id,method,params){
 send({id,method,params})
 const res=JSON.parse((await lines.next()).value)
 if(res.error) throw Error(res.error.message)
 return res.result
}
try{
 await rpc(1,'initialize',{protocolVersion:'2025-06-18',capabilities:{},clientInfo:{name:'mailbox',version:'1'}})
 send({method:'notifications/initialized'})
 const name=process.argv[2]
 const watch=name==='watch'
 const {seconds=60,...filters}=args
 if(watch && (!filters.project?.trim() || !Number.isInteger(seconds) || seconds<1 || seconds>600))
  throw Error('watch needs project and optional seconds (1-600)')
 const end=Date.now()+seconds*1000
 let cursor=filters.after??0
 let request=2
 do {
  const params=watch ? {name:'inbox',arguments:{...filters,after:cursor,wait_seconds:Math.min(25,Math.ceil((end-Date.now())/1000))}} : {name,arguments:args}
  const result=await rpc(request++,'tools/call',params)
  const text=result.content[0].text
  if(result.isError){console.error(text);process.exitCode=1;break}
  if(!watch){console.log(text);break}
  const batch=JSON.parse(text)
  for(const message of batch){
   console.log(JSON.stringify(message))
   cursor=message.id
  }
 }while(Date.now()<end)
}finally{child.stdin.end()}
