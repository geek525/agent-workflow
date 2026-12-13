import fs from 'node:fs'
import {join} from 'node:path'
const root=import.meta.dirname
if(process.argv.length!==2)throw Error('Preview only. See README.md for manual installation.')
for(const name of ['bridge-contact','bridge-collab']){
 const path=join(root,'..','skills',name,'SKILL.md')
 console.log(path)
 console.log(fs.readFileSync(path,'utf8').replaceAll('__BRIDGE_WAIT__',()=>join(root,'wait.mjs')))
}

