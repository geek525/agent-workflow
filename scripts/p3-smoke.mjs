import assert from 'node:assert/strict'
import {spawnSync} from 'node:child_process'
import {existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {dirname, join, resolve} from 'node:path'
import {DatabaseSync} from 'node:sqlite'

const repoRoot = resolve(import.meta.dirname, '..')

function run(cmd, args, options = {}) {
 const res = spawnSync(cmd, args, {
  encoding: 'utf8',
  windowsHide: true,
  ...options,
 })
 if (res.error) throw res.error
 return res
}

function findMainRepoRoot() {
 const res = run('git', ['-C', repoRoot, 'rev-parse', '--git-common-dir'])
 if (res.status !== 0) return repoRoot
 const raw = res.stdout.trim()
 const commonDir = resolve(repoRoot, raw)
 return dirname(commonDir)
}

function resolveGuardInvocation() {
 const roots = [...new Set([repoRoot, findMainRepoRoot()])]
 const exeRel = process.platform === 'win32'
  ? ['guard', '.venv', 'Scripts', 'agent-guard.exe']
  : ['guard', '.venv', 'bin', 'agent-guard']
 for (const root of roots) {
  const candidate = join(root, ...exeRel)
  if (existsSync(candidate)) {
   return {cmd: candidate, prefix: [], source: candidate}
  }
 }
 const pyRel = process.platform === 'win32'
  ? ['guard', '.venv', 'Scripts', 'python.exe']
  : ['guard', '.venv', 'bin', 'python']
 for (const root of roots) {
  const py = join(root, ...pyRel)
  if (existsSync(py)) {
   return {
    cmd: py,
    prefix: ['-m', 'agent_guard.cli'],
    env: {PYTHONPATH: join(repoRoot, 'guard', 'src')},
    source: py,
   }
  }
 }
 return {
  cmd: 'uv',
  prefix: ['run', '--offline', '--project', join(repoRoot, 'guard'), 'agent-guard'],
  source: 'uv',
 }
}

function runGuard(inv, args, env) {
 return run(inv.cmd, [...inv.prefix, ...args], {
  env: {...env, ...(inv.env ?? {})},
 })
}

function smokeGuard(baseDir) {
 const guard = resolveGuardInvocation()
 const repo = join(baseDir, 'repo')
 const eventsDir = join(baseDir, 'events')
 const tasksPath = join(baseDir, 'tasks.json')

 const cleanEnv = {...process.env}
 delete cleanEnv.AGENT_GUARD_EVENTS_DIR
 const env = {...cleanEnv, AGENT_GUARD_EVENTS_DIR: eventsDir}

 const git = (...args) => {
  const r = run('git', ['-C', repo, ...args], {env: cleanEnv})
  assert.equal(r.status, 0, `git ${args.join(' ')} failed: ${r.stderr}`)
  return r.stdout.trim()
 }

 assert.equal(run('git', ['init', '-b', 'main', repo], {env: cleanEnv}).status, 0)
 git('config', 'user.name', 'P3 Smoke')
 git('config', 'user.email', 'p3-smoke@example.local')
 writeFileSync(join(repo, 'frozen.txt'), 'contract v1\n', 'utf8')
 writeFileSync(join(repo, 'allowed.txt'), 'initial\n', 'utf8')
 writeFileSync(join(repo, 'other.txt'), 'untouched\n', 'utf8')
 git('add', '.')
 git('commit', '-m', 'init baseline')

 writeFileSync(tasksPath, JSON.stringify({
  schema_version: 1,
  frozen_files: ['frozen.txt'],
  tasks: [
   {task_id: 'T1', reads: ['frozen.txt'], writes: ['allowed.txt'], depends_on: []},
  ],
 }, null, 2), 'utf8')

 const plan = runGuard(guard, ['plan', tasksPath, '--fail-on-conflict', '--json', '--repo', repo], env)
 assert.equal(plan.status, 0, `plan failed: ${plan.stderr}`)
 const planData = JSON.parse(plan.stdout)
 assert.equal(planData.valid, true)
 assert.equal(planData.has_conflicts, false)

 const start = runGuard(guard, ['start', '--task', 'T1', '--agent', 'smoke', '--repo', repo], env)
 assert.equal(start.status, 0, `start failed: ${start.stderr}`)

 // Compliant change passes gate
 writeFileSync(join(repo, 'allowed.txt'), 'updated\n', 'utf8')
 const checkOk = runGuard(guard, ['check', '--task', 'T1', '--tasks', tasksPath, '--json', '--repo', repo], env)
 assert.equal(checkOk.status, 0, `expected pass: ${checkOk.stdout} ${checkOk.stderr}`)
 const okData = JSON.parse(checkOk.stdout)
 assert.equal(okData.passed, true)
 assert.deepEqual(okData.violations, [])

 // Frozen file + out-of-whitelist change fails gate with exit 1
 writeFileSync(join(repo, 'frozen.txt'), 'tampered\n', 'utf8')
 writeFileSync(join(repo, 'other.txt'), 'unauthorized\n', 'utf8')
 const checkFail = runGuard(guard, ['check', '--task', 'T1', '--tasks', tasksPath, '--json', '--repo', repo], env)
 assert.equal(checkFail.status, 1, `expected gate failure (exit 1), got ${checkFail.status}`)
 const failData = JSON.parse(checkFail.stdout)
 assert.equal(failData.passed, false)
 const kinds = new Set(failData.violations.map(v => v.kind))
 assert.ok(kinds.has('frozen_file_modified'), 'missing frozen_file_modified violation')
 assert.ok(kinds.has('outside_writes_whitelist'), 'missing outside_writes_whitelist violation')

 // Revert unauthorized files, finish, and verify report aggregation
 git('checkout', '--', 'frozen.txt', 'other.txt')
 const finish = runGuard(guard, ['finish', '--task', 'T1', '--status', 'ok', '--repo', repo], env)
 assert.equal(finish.status, 0, `finish failed: ${finish.stderr}`)

 const report = runGuard(guard, ['report', '--json'], env)
 assert.equal(report.status, 0, `report failed: ${report.stderr}`)
 const repData = JSON.parse(report.stdout)
 assert.equal(repData.failure_counts.frozen_file_modified, 1)
 assert.equal(repData.failure_counts.outside_writes_whitelist, 1)
 assert.deepEqual(repData.corrupted_files, [])
 assert.equal(repData.task_durations.length, 1)
 assert.equal(repData.task_durations[0].status, 'ok')

 return {events_count: repData.events.length, violations_caught: [...kinds].sort()}
}

function smokeWait(baseDir) {
 const wfHome = join(baseDir, 'wf-home')
 mkdirSync(wfHome, {recursive: true})
 const dbPath = join(wfHome, 'messages.sqlite')
 const waitScript = join(repoRoot, 'bridge', 'wait.mjs')
 assert.ok(existsSync(waitScript), 'bridge/wait.mjs missing')

 const db = new DatabaseSync(dbPath)
 try {
  db.exec(`CREATE TABLE messages(
   id INTEGER PRIMARY KEY, sender TEXT NOT NULL, thread TEXT NOT NULL,
   body TEXT NOT NULL, sent TEXT DEFAULT CURRENT_TIMESTAMP, acknowledged TEXT,
   project TEXT NOT NULL DEFAULT 'default', reply_to INTEGER, status TEXT);
   INSERT INTO messages(sender,thread,body,project,status)
   VALUES('codex','smoke-topic','ping','proj-a','awaiting_reply');`)
 } finally {
  db.close()
 }

 const before = readFileSync(dbPath)
 const env = {...process.env, AGENT_WORKFLOW_HOME: wfHome}

 // Matching project wakes up immediately with exit 0 and message id 1
 const hit = run(process.execPath, [waitScript, 'gemini', 'proj-a', '*', '2'], {env})
 assert.equal(hit.status, 0, `wait hit failed: ${hit.stderr}`)
 assert.deepEqual(JSON.parse(hit.stdout.trim()), {id: 1})

 // Different project isolates cleanly and times out with exit 2
 const miss = run(process.execPath, [waitScript, 'gemini', 'proj-b', '*', '1'], {env})
 assert.equal(miss.status, 2, `expected timeout exit 2, got ${miss.status}`)

 // Verify strictly read-only behavior against sqlite file
 assert.deepEqual(readFileSync(dbPath), before)
 return {matched_id: 1, cross_project_exit: miss.status, read_only_verified: true}
}

const tempDir = mkdtempSync(join(tmpdir(), 'agent-workflow-p3-smoke-'))
try {
 const guardResult = smokeGuard(tempDir)
 const waitResult = smokeWait(tempDir)
 console.log(JSON.stringify({
  ok: true,
  guard_smoke: guardResult,
  wait_smoke: waitResult,
 }, null, 2))
} finally {
 rmSync(tempDir, {recursive: true, force: true})
}
