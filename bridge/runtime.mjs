import {existsSync,readFileSync} from 'node:fs'
import {join,resolve} from 'node:path'
import {homedir} from 'node:os'

const root=resolve(import.meta.dirname,'..')
const marker=join(root,'.workflow-home')
function locate(){
 if(process.env.AGENT_WORKFLOW_HOME) return resolve(process.env.AGENT_WORKFLOW_HOME)
 if(existsSync(marker)) return resolve(root,readFileSync(marker,'utf8').trim())
 if(existsSync(join(root,'.git')) && !existsSync(join(root,'.git','HEAD'))){
  throw Error('Use the main checkout or set AGENT_WORKFLOW_HOME for this worktree')
 }
 return join(homedir(),'.agent-workflow')
}
export const home=locate()
export const database=join(home,'messages.sqlite')
