// Epoch seconds in SQLite keep the two independent MCP processes on one clock.
export function installSessions(db){
 db.exec(`
 CREATE TABLE IF NOT EXISTS collaboration_sessions(
  session_id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL,
  codex INTEGER NOT NULL DEFAULT 0, gemini INTEGER NOT NULL DEFAULT 0,
  solo_deadline INTEGER, closed TEXT, final_id INTEGER);
 CREATE UNIQUE INDEX IF NOT EXISTS current_session ON collaboration_sessions(project) WHERE closed IS NULL;
 CREATE TABLE IF NOT EXISTS pending_replies(
  message_id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, deadline INTEGER NOT NULL);
 CREATE INDEX IF NOT EXISTS reply_deadlines ON pending_replies(session_id,deadline);
 CREATE VIEW IF NOT EXISTS session_state AS
 WITH deadlines AS (
   SELECT s.*, (SELECT min(deadline) FROM pending_replies p WHERE p.session_id=s.session_id) AS pending
   FROM collaboration_sessions s
 ), due AS (
   SELECT *,CASE WHEN pending IS NULL THEN solo_deadline
                 WHEN solo_deadline IS NULL THEN pending ELSE min(pending,solo_deadline) END AS deadline
   FROM deadlines
 )
 SELECT session_id,project,codex,gemini,final_id,
   CASE WHEN closed IS NOT NULL THEN NULL ELSE deadline END AS deadline,
   coalesce(closed,CASE WHEN deadline<=unixepoch() THEN 'timeout'
     WHEN codex AND gemini THEN 'paired' ELSE 'solo' END) AS state FROM due;
 `)
}

export function session(db,project,role,action,id){
 if(action==='join' && id)throw Error('Join without session_id')
 if(action==='leave' && !id)throw Error('Leave requires session_id')
 db.exec('BEGIN IMMEDIATE')
 try{
  const byId=db.prepare('SELECT * FROM session_state WHERE project=? AND session_id=?')
  let row=id ? byId.get(project,id) : db.prepare('SELECT * FROM session_state WHERE project=? ORDER BY session_id DESC LIMIT 1').get(project)
  if(id&&!row)throw Error('Unknown session')
  if(action==='join'){
   if(row?.state==='timeout'){
    db.prepare("UPDATE collaboration_sessions SET closed='timeout',solo_deadline=NULL WHERE session_id=?").run(row.session_id)
    db.prepare('DELETE FROM pending_replies WHERE session_id=?').run(row.session_id)
   }
   if(!['solo','paired'].includes(row?.state)){
    id=db.prepare(`INSERT INTO collaboration_sessions(project,${role},solo_deadline) VALUES(?,1,unixepoch()+1200)`).run(project).lastInsertRowid
   }else{
    id=row.session_id
    if(!row[role])db.prepare(`UPDATE collaboration_sessions SET ${role}=1,solo_deadline=NULL WHERE session_id=?`).run(id)
   }
   row=byId.get(project,id)
  }else if(action==='leave'){
   if(row[role] && ['solo','paired'].includes(row.state)){
    const stopping=row.state==='solo'
    db.prepare(`UPDATE collaboration_sessions SET ${role}=0,
      solo_deadline=CASE WHEN ? THEN NULL ELSE unixepoch()+1200 END,
      closed=CASE WHEN ? THEN 'stopped' ELSE NULL END WHERE session_id=?`).run(Number(stopping),Number(stopping),id)
    if(stopping)db.prepare('DELETE FROM pending_replies WHERE session_id=?').run(id)
    row=byId.get(project,id)
   }
  }
  db.exec('COMMIT')
  return row??{state:'off',project}
 }catch(err){db.exec('ROLLBACK');throw err}
}

// Called inside the same write transaction as send. No timer, remote wakeup or polling required.
export function track(db,row,role){
 if(!row.session_id)return
 const current=db.prepare('SELECT * FROM session_state WHERE project=? AND session_id=?').get(row.project,row.session_id)
 if(!current?.[role] || !['solo','paired'].includes(current.state))throw Error('Session inactive. Check collaboration status.')
 if(row.reply_to)db.prepare('DELETE FROM pending_replies WHERE session_id=? AND message_id=?').run(row.session_id,row.reply_to)
 if(row.status==='awaiting_reply'){
  db.prepare('INSERT INTO pending_replies VALUES(?,?,unixepoch()+1200)').run(row.id,row.session_id)
 }
 if(row.status==='done'){
  db.prepare("UPDATE collaboration_sessions SET closed='done',final_id=? WHERE session_id=?").run(row.id,row.session_id)
  db.prepare('DELETE FROM pending_replies WHERE session_id=?').run(row.session_id)
 }
}
