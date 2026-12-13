import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {execFileSync, spawnSync} from 'node:child_process'
import {DatabaseSync} from 'node:sqlite'

function setup(t) {
 const dir = fs.mkdtempSync(join(tmpdir(), 'p5-session-'))
 t.after(() => fs.rmSync(dir, {recursive: true, force: true}))
 const env = {...process.env, AGENT_WORKFLOW_HOME: dir}
 const dbPath = join(dir, 'messages.sqlite')

 function call(role, name, args = {}) {
  const input = JSON.stringify({
   jsonrpc: '2.0',
   id: 1,
   method: 'tools/call',
   params: {name, arguments: {project: 'demo', ...args}},
  }) + '\n'
  const raw = execFileSync(process.execPath, [join(import.meta.dirname, 'bridge.mjs'), role], {
   input,
   encoding: 'utf8',
   env,
  })
  const {result, error} = JSON.parse(raw)
  if (error || result.isError) throw Error(error?.message ?? result.content[0].text)
  return JSON.parse(result.content[0].text)
 }

 function wait(role, project, topic, seconds, after, mode, delay, sessionId) {
  const before = fs.readFileSync(dbPath)
  const argv = [join(import.meta.dirname, 'wait.mjs'), role, project, topic, String(seconds), String(after), mode, String(delay)]
  if (sessionId !== undefined) argv.push(String(sessionId))
  const res = spawnSync(process.execPath, argv, {env, timeout: 5000, encoding: 'utf8'})
  assert.deepEqual(fs.readFileSync(dbPath), before)
  return {
   status: res.status,
   out: res.stdout.trim() ? JSON.parse(res.stdout.trim()) : null,
   stderr: res.stderr,
  }
 }

 function sql(fn) {
  const db = new DatabaseSync(dbPath)
  try {
   return fn(db)
  } finally {
   db.close()
  }
 }

 return {dir, env, dbPath, call, wait, sql}
}

test('solo, paired infinite silence, non-extending join, leave, rejoin and stopped lifecycle', t => {
 const {call, sql} = setup(t)

 // Initial state is off
 assert.deepEqual(call('codex', 'collaboration', {action: 'status'}), {state: 'off', project: 'demo'})
 assert.throws(() => call('codex', 'collaboration', {action: 'join', session_id: 1}), /Join without session_id/)
 assert.throws(() => call('codex', 'collaboration', {action: 'leave'}), /Leave requires session_id/)

 // First join enters solo with 20m deadline
 const s1 = call('codex', 'collaboration', {action: 'join'})
 assert.equal(s1.state, 'solo')
 assert.equal(s1.codex, 1)
 assert.equal(s1.gemini, 0)
 assert.ok(Number.isInteger(s1.deadline))

 // Duplicate join by same role does NOT extend solo_deadline
 sql(db => db.prepare('UPDATE collaboration_sessions SET solo_deadline=unixepoch()+120 WHERE session_id=?').run(s1.session_id))
 const beforeDup = call('codex', 'collaboration', {action: 'status', session_id: s1.session_id})
 const afterDup = call('codex', 'collaboration', {action: 'join'})
 assert.equal(afterDup.session_id, s1.session_id)
 assert.equal(afterDup.deadline, beforeDup.deadline)

 // Second side joins -> paired with infinite silence (deadline === null)
 const paired = call('gemini', 'collaboration', {action: 'join'})
 assert.equal(paired.session_id, s1.session_id)
 assert.equal(paired.state, 'paired')
 assert.equal(paired.codex, 1)
 assert.equal(paired.gemini, 1)
 assert.equal(paired.deadline, null)

 // One side leaves -> peer drops back to solo with 20m deadline; repeat leave is idempotent
 const afterLeave = call('codex', 'collaboration', {action: 'leave', session_id: s1.session_id})
 assert.equal(afterLeave.state, 'solo')
 assert.equal(afterLeave.codex, 0)
 assert.equal(afterLeave.gemini, 1)
 assert.ok(Number.isInteger(afterLeave.deadline))
 sql(db => db.prepare('UPDATE collaboration_sessions SET solo_deadline=unixepoch()+200 WHERE session_id=?').run(s1.session_id))
 const snap = call('gemini', 'collaboration', {action: 'status', session_id: s1.session_id})
 const repeatLeave = call('codex', 'collaboration', {action: 'leave', session_id: s1.session_id})
 assert.equal(repeatLeave.deadline, snap.deadline)

 // Leaving side re-joins within 20m -> back to paired infinite silence
 const rejoined = call('codex', 'collaboration', {action: 'join'})
 assert.equal(rejoined.session_id, s1.session_id)
 assert.equal(rejoined.state, 'paired')
 assert.equal(rejoined.deadline, null)

 // Both leave -> stopped, and next join creates a new session_id
 call('codex', 'collaboration', {action: 'leave', session_id: s1.session_id})
 const stopped = call('gemini', 'collaboration', {action: 'leave', session_id: s1.session_id})
 assert.equal(stopped.state, 'stopped')
 assert.equal(stopped.deadline, null)

 const s2 = call('gemini', 'collaboration', {action: 'join'})
 assert.ok(s2.session_id > s1.session_id)
 assert.equal(s2.state, 'solo')
})

test('simulated-clock awaiting_reply timers, notify intermediate reply, retry reuse, ack non-renewal and late reject', t => {
 const {call, sql} = setup(t)
 const s = call('codex', 'collaboration', {action: 'join'})
 call('gemini', 'collaboration', {action: 'join'})
 const sid = s.session_id

 // Session messages require explicit status
 assert.throws(() => call('codex', 'send', {thread: 't1', body: 'hi', session_id: sid}), /require status/)

 // Two awaiting_reply messages get independent 20m timers; earliest deadline governs session_state
 const m1 = call('codex', 'send', {thread: 't1', body: 'q1', status: 'awaiting_reply', session_id: sid})
 const m2 = call('codex', 'send', {thread: 't1', body: 'q2', status: 'awaiting_reply', session_id: sid})
 sql(db => {
  db.prepare('UPDATE pending_replies SET deadline=unixepoch()+100 WHERE message_id=?').run(m1.id)
  db.prepare('UPDATE pending_replies SET deadline=unixepoch()+600 WHERE message_id=?').run(m2.id)
 })
 const st1 = call('gemini', 'collaboration', {action: 'status', session_id: sid})
 assert.equal(st1.state, 'paired')
 const d1 = sql(db => db.prepare('SELECT deadline FROM pending_replies WHERE message_id=?').get(m1.id).deadline)
 const d2 = sql(db => db.prepare('SELECT deadline FROM pending_replies WHERE message_id=?').get(m2.id).deadline)
 assert.equal(st1.deadline, d1)

 // Intermediate reply with notify + reply_to clears m1 timer without closing session
 const r1 = call('gemini', 'send', {
  thread: 't1',
  body: 'ans1',
  status: 'notify',
  reply_to: m1.id,
  session_id: sid,
 })
 assert.equal(r1.reply_to, m1.id)
 assert.equal(r1.status, 'notify')
 assert.equal(r1.session_id, sid)
 const st2 = call('codex', 'collaboration', {action: 'status', session_id: sid})
 assert.equal(st2.state, 'paired')
 assert.equal(st2.deadline, d2)

 // Identical retry returns reused:true with session_id; mismatched retry fails
 const r1Dup = call('gemini', 'send', {
  thread: 't1',
  body: 'ans1',
  status: 'notify',
  reply_to: m1.id,
  session_id: sid,
 })
 assert.equal(r1Dup.id, r1.id)
 assert.equal(r1Dup.reused, true)
 assert.equal(r1Dup.session_id, sid)
 assert.throws(() => call('gemini', 'send', {
  thread: 't1',
  body: 'different',
  status: 'notify',
  reply_to: m1.id,
  session_id: sid,
 }), /Already replied/)

 // Plain ack or unrelated notify does NOT clear m2 pending_replies timer
 call('gemini', 'ack', {id: m2.id})
 call('gemini', 'send', {thread: 't1', body: 'chatter', status: 'notify', session_id: sid})
 const st3 = call('codex', 'collaboration', {action: 'status', session_id: sid})
 assert.equal(st3.state, 'paired')
 assert.equal(st3.deadline, d2)

 // Advance simulated clock past m2 deadline -> timeout; late send rejected & rolled back
 sql(db => db.prepare('UPDATE pending_replies SET deadline=unixepoch()-1 WHERE message_id=?').run(m2.id))
 const timedOut = call('codex', 'collaboration', {action: 'status', session_id: sid})
 assert.equal(timedOut.state, 'timeout')
 const countBefore = sql(db => db.prepare('SELECT count(*) AS n FROM messages').get().n)
 assert.throws(() => call('gemini', 'send', {
  thread: 't1',
  body: 'too late',
  status: 'notify',
  session_id: sid,
 }), /Session inactive/)
 assert.equal(sql(db => db.prepare('SELECT count(*) AS n FROM messages').get().n), countBefore)

 // Joining after timeout materializes closed='timeout', clears old pending_replies, and starts new session
 const sNext = call('codex', 'collaboration', {action: 'join'})
 assert.ok(sNext.session_id > sid)
 assert.equal(sNext.state, 'solo')
 assert.equal(sql(db => db.prepare('SELECT closed FROM collaboration_sessions WHERE session_id=?').get(sid).closed), 'timeout')
 assert.equal(sql(db => db.prepare('SELECT count(*) AS n FROM pending_replies WHERE session_id=?').get(sid).n), 0)
})

test('session_id isolation in inbox/history/wait, single-shot done isolation, session done final_id recovery and exit 3', t => {
 const {call, wait, sql, dir} = setup(t)

 // Single-shot messages (no session_id) exist before and during collaboration
 const singleReq = call('codex', 'send', {thread: 'solo-topic', body: 'one-off q', status: 'awaiting_reply'})

 // Session 1: paired, receives a message, then ends via done
 const s1 = call('codex', 'collaboration', {action: 'join'})
 call('gemini', 'collaboration', {action: 'join'})
 const s1Msg = call('codex', 'send', {thread: 't1', body: 's1 work', status: 'notify', session_id: s1.session_id})

 // Single-shot done (without session_id) does NOT close active session 1
 call('gemini', 'send', {thread: 'solo-topic', body: 'one-off ans', status: 'done', reply_to: singleReq.id})
 assert.equal(call('codex', 'collaboration', {action: 'status', session_id: s1.session_id}).state, 'paired')

 // Cross-session reply_to mismatch is rejected
 const s1Ask = call('codex', 'send', {thread: 't1', body: 's1 ask', status: 'awaiting_reply', session_id: s1.session_id})
 assert.throws(() => call('gemini', 'send', {
  thread: 't1',
  body: 'missing sid',
  status: 'done',
  reply_to: s1Ask.id,
 }), /No matching incoming request/)

 // Session 1 done closes both sides and sets final_id; peer recovers via history + ack
 const s1Done = call('gemini', 'send', {
  thread: 't1',
  body: 's1 complete',
  status: 'done',
  reply_to: s1Ask.id,
  session_id: s1.session_id,
 })
 const closed1 = call('codex', 'collaboration', {action: 'status', session_id: s1.session_id})
 assert.equal(closed1.state, 'done')
 assert.equal(closed1.final_id, s1Done.id)
 assert.equal(closed1.deadline, null)

 // wait.mjs on closed session 1 exits 3 with state=done and final_id
 const wDone = wait('codex', 'demo', '*', 1, 0, 'discussion', 300, s1.session_id)
 assert.equal(wDone.status, 3)
 assert.deepEqual(wDone.out, {state: 'done', final_id: s1Done.id})

 // Codex recovers final message via history(session_id, after=final_id-1, limit=1) and acks
 const recovered = call('codex', 'history', {
  session_id: s1.session_id,
  after: closed1.final_id - 1,
  limit: 1,
 })
 assert.equal(recovered.length, 1)
 assert.equal(recovered[0].id, s1Done.id)
 call('codex', 'ack', {id: s1Done.id})

 // Leave s1Msg unread (session 1) and add another unread single-shot message (session_id=NULL)
 const unreadSingle = call('codex', 'send', {thread: 'other', body: 'noise', status: 'notify'})

 // Session 2 starts -> inbox, history, and wait.mjs with session_id=s2 MUST ignore s1Msg and unreadSingle!
 const s2 = call('codex', 'collaboration', {action: 'join'})
 call('gemini', 'collaboration', {action: 'join'})
 assert.ok(s2.session_id > s1.session_id)

 assert.deepEqual(call('gemini', 'inbox', {mode: 'discussion', session_id: s2.session_id}), [])
 // Without session_id, legacy callers still see unread messages
 const allUnread = call('gemini', 'inbox', {mode: 'discussion'}).map(m => m.id)
 assert.ok(allUnread.includes(s1Msg.id))
 assert.ok(allUnread.includes(unreadSingle.id))

 // wait.mjs with session_id=s2 MUST NOT wake on s1Msg or unreadSingle (times out exit 2)
 const wIsolated = wait('gemini', 'demo', '*', 1, 0, 'discussion', 300, s2.session_id)
 assert.equal(wIsolated.status, 2)
 assert.equal(wIsolated.out, null)

 // Sending a message in session 2 wakes wait.mjs (exit 0) and appears in session-2 inbox/history only
 const s2Msg = call('codex', 'send', {thread: 't2', body: 's2 ping', status: 'notify', session_id: s2.session_id})
 const wHit = wait('gemini', 'demo', '*', 2, 0, 'discussion', 300, s2.session_id)
 assert.equal(wHit.status, 0)
 assert.deepEqual(wHit.out, {id: s2Msg.id})
 assert.deepEqual(call('gemini', 'inbox', {mode: 'discussion', session_id: s2.session_id}).map(m => m.id), [s2Msg.id])
 assert.deepEqual(call('gemini', 'history', {session_id: s2.session_id}).map(m => m.id), [s2Msg.id])

 // If gemini leaves session 2 while codex stays solo, gemini's wait exits 3 immediately
 call('gemini', 'collaboration', {action: 'leave', session_id: s2.session_id})
 const wLeft = wait('gemini', 'demo', '*', 1, 0, 'discussion', 300, s2.session_id)
 assert.equal(wLeft.status, 3)
 assert.deepEqual(wLeft.out, {state: 'solo', final_id: null})

 // If solo deadline expires on simulated clock, codex's wait exits 3 with state=timeout
 sql(db => db.prepare('UPDATE collaboration_sessions SET solo_deadline=unixepoch()-1 WHERE session_id=?').run(s2.session_id))
 const wTimeout = wait('codex', 'demo', '*', 1, 0, 'discussion', 300, s2.session_id)
 assert.equal(wTimeout.status, 3)
 assert.deepEqual(wTimeout.out, {state: 'timeout', final_id: null})

 // Legacy DB without session_state view exits 3 cleanly instead of crashing when session_id is passed
 const legacyDir = join(dir, 'legacy')
 fs.mkdirSync(legacyDir)
 const legacyDb = new DatabaseSync(join(legacyDir, 'messages.sqlite'))
 try {
  legacyDb.exec("CREATE TABLE messages(id INTEGER PRIMARY KEY,project TEXT,sender TEXT,thread TEXT,body TEXT,sent TEXT,acknowledged TEXT);")
 } finally {
  legacyDb.close()
 }
 const legacyRes = spawnSync(
  process.execPath,
  [join(import.meta.dirname, 'wait.mjs'), 'gemini', 'demo', '*', '1', '0', 'discussion', '300', '99'],
  {env: {...process.env, AGENT_WORKFLOW_HOME: legacyDir}, timeout: 5000, encoding: 'utf8'},
 )
 assert.equal(legacyRes.status, 3, legacyRes.stderr)
 assert.deepEqual(JSON.parse(legacyRes.stdout.trim()), {state: 'off', final_id: null})
})
