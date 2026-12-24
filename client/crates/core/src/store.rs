use crate::{new_id, now_ms, Settings};
use anyhow::{bail, Result};
use rusqlite::{params, Connection, OptionalExtension, Row};
use serde::Serialize;
use std::path::Path;
use std::sync::{Mutex, MutexGuard};

#[derive(Clone, Debug, Serialize)]
pub struct Conversation {
    pub id: String,
    pub title: String,
    /// 空なら既定の作業フォルダ。
    pub cwd: String,
    /// 空なら自動。
    pub provider: String,
    pub model: String,
    pub effort: String,
    pub pinned: bool,
    pub created_at: i64,
    pub updated_at: i64,
}

#[derive(Clone, Debug, Serialize)]
pub struct Message {
    pub seq: i64,
    pub id: String,
    pub conversation_id: String,
    pub role: String,
    pub content: String,
    /// done / streaming / failed / stopped / needs_confirm
    pub status: String,
    pub provider: String,
    pub model: String,
    pub effort: String,
    /// chat / terminal
    pub source: String,
    pub created_at: i64,
}

#[derive(Clone, Debug, Serialize)]
pub struct Attachment {
    pub id: String,
    pub conversation_id: String,
    pub message_id: String,
    pub name: String,
    pub path: String,
    pub mime: String,
    pub size: i64,
}

#[derive(Clone, Debug, Serialize)]
pub struct Run {
    pub id: String,
    pub message_id: String,
    pub provider: String,
    pub outcome: String,
    pub reason: String,
    pub wrote: bool,
    pub started_at: i64,
    pub ended_at: i64,
}

#[derive(Clone, Debug, Serialize)]
pub struct ProviderSession {
    pub session_id: String,
    pub turns: i64,
    /// このサービスに伝わっている最後のメッセージ。
    pub last_seq: i64,
}

#[derive(Clone, Debug, Serialize)]
pub struct SearchHit {
    pub conversation_id: String,
    pub title: String,
    pub message_id: String,
    pub snippet: String,
    pub created_at: i64,
}

pub struct Store {
    db: Mutex<Connection>,
}

/// 版を上げるときは末尾に足す。既存の項目は変えない。
const MIGRATIONS: &[&str] = &["
CREATE TABLE conversations(
  id TEXT PRIMARY KEY, title TEXT NOT NULL, cwd TEXT NOT NULL DEFAULT '', provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT '', pinned INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
CREATE TABLE messages(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
  conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  role TEXT NOT NULL, content TEXT NOT NULL, status TEXT NOT NULL, provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'chat',
  created_at INTEGER NOT NULL);
CREATE INDEX messages_conv ON messages(conversation_id, seq);
CREATE TABLE attachments(
  id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  message_id TEXT NOT NULL DEFAULT '', name TEXT NOT NULL, path TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL);
CREATE TABLE runs(
  id TEXT PRIMARY KEY, message_id TEXT NOT NULL, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  provider TEXT NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL, wrote INTEGER NOT NULL,
  started_at INTEGER NOT NULL, ended_at INTEGER NOT NULL);
CREATE TABLE provider_sessions(
  conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, provider TEXT NOT NULL,
  session_id TEXT NOT NULL, turns INTEGER NOT NULL, last_seq INTEGER NOT NULL, PRIMARY KEY(conversation_id, provider));
CREATE TABLE connector_status(
  provider TEXT NOT NULL, connector TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL, checked_at INTEGER NOT NULL,
  PRIMARY KEY(provider, connector));
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, conversation_id TEXT NOT NULL, provider TEXT NOT NULL,
  action TEXT NOT NULL, detail TEXT NOT NULL);
CREATE VIRTUAL TABLE messages_fts USING fts5(content, content='messages', content_rowid='seq', tokenize='trigram');
CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, content) VALUES (new.seq, new.content); END;
CREATE TRIGGER messages_ad AFTER DELETE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.seq, old.content); END;
CREATE TRIGGER messages_au AFTER UPDATE OF content ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.seq, old.content);
  INSERT INTO messages_fts(rowid, content) VALUES (new.seq, new.content); END;
"];

const CONV: &str = "id,title,cwd,provider,model,effort,pinned,created_at,updated_at";
const MSG: &str = "seq,id,conversation_id,role,content,status,provider,model,effort,source,created_at";

fn conv(r: &Row) -> rusqlite::Result<Conversation> {
    Ok(Conversation {
        id: r.get(0)?,
        title: r.get(1)?,
        cwd: r.get(2)?,
        provider: r.get(3)?,
        model: r.get(4)?,
        effort: r.get(5)?,
        pinned: r.get(6)?,
        created_at: r.get(7)?,
        updated_at: r.get(8)?,
    })
}

fn msg(r: &Row) -> rusqlite::Result<Message> {
    Ok(Message {
        seq: r.get(0)?,
        id: r.get(1)?,
        conversation_id: r.get(2)?,
        role: r.get(3)?,
        content: r.get(4)?,
        status: r.get(5)?,
        provider: r.get(6)?,
        model: r.get(7)?,
        effort: r.get(8)?,
        source: r.get(9)?,
        created_at: r.get(10)?,
    })
}

fn att(r: &Row) -> rusqlite::Result<Attachment> {
    Ok(Attachment {
        id: r.get(0)?,
        conversation_id: r.get(1)?,
        message_id: r.get(2)?,
        name: r.get(3)?,
        path: r.get(4)?,
        mime: r.get(5)?,
        size: r.get(6)?,
    })
}

impl Store {
    pub fn open(path: &Path) -> Result<Store> {
        let mut db = Connection::open(path)?;
        db.busy_timeout(std::time::Duration::from_secs(5))?;
        db.execute_batch("PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;")?;
        let version: usize = db.query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))? as usize;
        if version > MIGRATIONS.len() {
            bail!("このデータは新しい版の app-connector で作られています。アプリを更新してください");
        }
        for (i, sql) in MIGRATIONS.iter().enumerate().skip(version) {
            let tx = db.transaction()?;
            tx.execute_batch(sql)?;
            tx.pragma_update(None, "user_version", (i + 1) as i64)?;
            tx.commit()?;
        }
        // 前回の終了時に途中だった応答
        db.execute("UPDATE messages SET status='stopped' WHERE status='streaming'", [])?;
        Ok(Store { db: Mutex::new(db) })
    }

    fn db(&self) -> MutexGuard<'_, Connection> {
        self.db.lock().unwrap()
    }

    pub fn settings(&self) -> Result<Settings> {
        let v: Option<String> = self.db().query_row("SELECT value FROM settings WHERE key='settings'", [], |r| r.get(0)).optional()?;
        Ok(v.and_then(|s| serde_json::from_str(&s).ok()).unwrap_or_default())
    }
    pub fn save_settings(&self, s: &Settings) -> Result<()> {
        self.set_value("settings", &serde_json::to_string(s)?)
    }
    pub fn value(&self, key: &str) -> Result<Option<String>> {
        Ok(self.db().query_row("SELECT value FROM settings WHERE key=?1", [key], |r| r.get(0)).optional()?)
    }
    pub fn set_value(&self, key: &str, value: &str) -> Result<()> {
        self.db().execute("INSERT INTO settings(key,value) VALUES(?1,?2) ON CONFLICT(key) DO UPDATE SET value=?2", [key, value])?;
        Ok(())
    }

    pub fn create_conversation(&self, title: &str, cwd: &str) -> Result<Conversation> {
        let (id, now) = (new_id(), now_ms());
        self.db().execute("INSERT INTO conversations(id,title,cwd,created_at,updated_at) VALUES(?1,?2,?3,?4,?4)", params![id, title, cwd, now])?;
        self.conversation(&id)
    }
    pub fn conversation(&self, id: &str) -> Result<Conversation> {
        let c = self.db().query_row(&format!("SELECT {CONV} FROM conversations WHERE id=?1"), [id], conv).optional()?;
        c.ok_or_else(|| anyhow::anyhow!("会話が見つかりません"))
    }
    pub fn conversations(&self) -> Result<Vec<Conversation>> {
        let db = self.db();
        let mut q = db.prepare(&format!("SELECT {CONV} FROM conversations ORDER BY pinned DESC, updated_at DESC"))?;
        let v = q.query_map([], conv)?.collect::<Result<_, _>>()?;
        Ok(v)
    }
    pub fn save_conversation(&self, c: &Conversation) -> Result<()> {
        self.db().execute(
            "UPDATE conversations SET title=?2,cwd=?3,provider=?4,model=?5,effort=?6,pinned=?7 WHERE id=?1",
            params![c.id, c.title, c.cwd, c.provider, c.model, c.effort, c.pinned],
        )?;
        Ok(())
    }
    pub fn delete_conversation(&self, id: &str) -> Result<()> {
        self.db().execute("DELETE FROM conversations WHERE id=?1", [id])?;
        Ok(())
    }
    pub fn conversations_older_than(&self, at: i64) -> Result<Vec<String>> {
        let db = self.db();
        let mut q = db.prepare("SELECT id FROM conversations WHERE pinned=0 AND updated_at<?1")?;
        let v = q.query_map([at], |r| r.get(0))?.collect::<Result<_, _>>()?;
        Ok(v)
    }

    #[allow(clippy::too_many_arguments)]
    pub fn add_message(&self, conversation: &str, role: &str, content: &str, status: &str, provider: &str, model: &str, effort: &str, source: &str) -> Result<Message> {
        let (id, now) = (new_id(), now_ms());
        let db = self.db();
        db.execute(
            "INSERT INTO messages(id,conversation_id,role,content,status,provider,model,effort,source,created_at) VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10)",
            params![id, conversation, role, content, status, provider, model, effort, source, now],
        )?;
        db.execute("UPDATE conversations SET updated_at=?2 WHERE id=?1", params![conversation, now])?;
        Ok(db.query_row(&format!("SELECT {MSG} FROM messages WHERE id=?1"), [&id], msg)?)
    }
    pub fn finish_message(&self, id: &str, content: &str, status: &str, provider: &str, model: &str, effort: &str) -> Result<()> {
        self.db().execute(
            "UPDATE messages SET content=?2,status=?3,provider=?4,model=?5,effort=?6 WHERE id=?1",
            params![id, content, status, provider, model, effort],
        )?;
        Ok(())
    }
    pub fn message(&self, id: &str) -> Result<Message> {
        let m = self.db().query_row(&format!("SELECT {MSG} FROM messages WHERE id=?1"), [id], msg).optional()?;
        m.ok_or_else(|| anyhow::anyhow!("メッセージが見つかりません"))
    }
    pub fn messages(&self, conversation: &str) -> Result<Vec<Message>> {
        let db = self.db();
        let mut q = db.prepare(&format!("SELECT {MSG} FROM messages WHERE conversation_id=?1 ORDER BY seq"))?;
        let v = q.query_map([conversation], msg)?.collect::<Result<_, _>>()?;
        Ok(v)
    }

    pub fn search(&self, query: &str, limit: usize) -> Result<Vec<SearchHit>> {
        let terms: Vec<&str> = query.split_whitespace().collect();
        if terms.is_empty() {
            return Ok(vec![]);
        }
        let long: Vec<String> = terms.iter().filter(|t| t.chars().count() >= 3).map(|t| format!("\"{}\"", t.replace('"', "\"\""))).collect();
        let esc = |t: &str| format!("%{}%", t.replace('\\', "\\\\").replace('%', "\\%").replace('_', "\\_"));
        // trigram は 3 文字未満を引けないので、短い語は部分一致で絞る
        let mut sql = String::from("SELECT m.conversation_id,c.title,m.id,m.content,m.created_at FROM messages m JOIN conversations c ON c.id=m.conversation_id WHERE 1");
        let mut args: Vec<String> = vec![];
        if !long.is_empty() {
            args.push(long.join(" AND "));
            sql += &format!(" AND m.seq IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?{})", args.len());
        }
        for t in terms.iter().filter(|t| t.chars().count() < 3) {
            args.push(esc(t));
            sql += &format!(" AND m.content LIKE ?{} ESCAPE '\\'", args.len());
        }
        sql += &format!(" ORDER BY m.seq DESC LIMIT {limit}");
        let db = self.db();
        let mut q = db.prepare(&sql)?;
        let rows = q.query_map(rusqlite::params_from_iter(args), |r| {
            let content: String = r.get(3)?;
            Ok(SearchHit { conversation_id: r.get(0)?, title: r.get(1)?, message_id: r.get(2)?, snippet: snippet(&content, terms[0]), created_at: r.get(4)? })
        })?;
        let mut hits: Vec<SearchHit> = rows.collect::<Result<_, _>>()?;
        drop(q);
        // 題名だけが一致する会話
        let mut q = db.prepare("SELECT id,title,updated_at FROM conversations WHERE title LIKE ?1 ESCAPE '\\' ORDER BY updated_at DESC LIMIT 20")?;
        let titles = q.query_map([esc(query.trim())], |r| {
            Ok(SearchHit { conversation_id: r.get(0)?, title: r.get(1)?, message_id: String::new(), snippet: String::new(), created_at: r.get(2)? })
        })?;
        for t in titles {
            let t = t?;
            if !hits.iter().any(|h| h.conversation_id == t.conversation_id) {
                hits.push(t);
            }
        }
        Ok(hits)
    }

    pub fn add_attachment(&self, a: &Attachment) -> Result<()> {
        self.db().execute(
            "INSERT INTO attachments(id,conversation_id,message_id,name,path,mime,size) VALUES(?1,?2,?3,?4,?5,?6,?7)",
            params![a.id, a.conversation_id, a.message_id, a.name, a.path, a.mime, a.size],
        )?;
        Ok(())
    }
    pub fn attachments(&self, conversation: &str) -> Result<Vec<Attachment>> {
        let db = self.db();
        let mut q = db.prepare("SELECT id,conversation_id,message_id,name,path,mime,size FROM attachments WHERE conversation_id=?1 ORDER BY rowid")?;
        let v = q.query_map([conversation], att)?.collect::<Result<_, _>>()?;
        Ok(v)
    }
    pub fn bind_attachment(&self, id: &str, conversation: &str, message: &str) -> Result<()> {
        let n = self.db().execute("UPDATE attachments SET message_id=?3 WHERE id=?1 AND conversation_id=?2 AND message_id=''", [id, conversation, message])?;
        if n == 0 {
            bail!("添付が見つかりません");
        }
        Ok(())
    }
    pub fn remove_unsent_attachment(&self, id: &str) -> Result<Option<String>> {
        let db = self.db();
        let path = db.query_row("SELECT path FROM attachments WHERE id=?1 AND message_id=''", [id], |r| r.get(0)).optional()?;
        db.execute("DELETE FROM attachments WHERE id=?1 AND message_id=''", [id])?;
        Ok(path)
    }

    pub fn add_run(&self, conversation: &str, r: &Run) -> Result<()> {
        self.db().execute(
            "INSERT INTO runs(id,message_id,conversation_id,provider,outcome,reason,wrote,started_at,ended_at) VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9)",
            params![r.id, r.message_id, conversation, r.provider, r.outcome, r.reason, r.wrote, r.started_at, r.ended_at],
        )?;
        Ok(())
    }
    pub fn runs(&self, conversation: &str) -> Result<Vec<Run>> {
        let db = self.db();
        let mut q = db.prepare("SELECT id,message_id,provider,outcome,reason,wrote,started_at,ended_at FROM runs WHERE conversation_id=?1 ORDER BY rowid")?;
        let v = q
            .query_map([conversation], |r| {
                Ok(Run {
                    id: r.get(0)?,
                    message_id: r.get(1)?,
                    provider: r.get(2)?,
                    outcome: r.get(3)?,
                    reason: r.get(4)?,
                    wrote: r.get(5)?,
                    started_at: r.get(6)?,
                    ended_at: r.get(7)?,
                })
            })?
            .collect::<Result<_, _>>()?;
        Ok(v)
    }

    pub fn provider_session(&self, conversation: &str, provider: &str) -> Result<Option<ProviderSession>> {
        Ok(self
            .db()
            .query_row("SELECT session_id,turns,last_seq FROM provider_sessions WHERE conversation_id=?1 AND provider=?2", [conversation, provider], |r| {
                Ok(ProviderSession { session_id: r.get(0)?, turns: r.get(1)?, last_seq: r.get(2)? })
            })
            .optional()?)
    }
    pub fn save_provider_session(&self, conversation: &str, provider: &str, s: &ProviderSession) -> Result<()> {
        self.db().execute(
            "INSERT INTO provider_sessions(conversation_id,provider,session_id,turns,last_seq) VALUES(?1,?2,?3,?4,?5)
             ON CONFLICT(conversation_id,provider) DO UPDATE SET session_id=?3,turns=?4,last_seq=?5",
            params![conversation, provider, s.session_id, s.turns, s.last_seq],
        )?;
        Ok(())
    }

    pub fn set_connector(&self, provider: &str, connector: &str, status: &str, detail: &str) -> Result<()> {
        self.db().execute(
            "INSERT INTO connector_status(provider,connector,status,detail,checked_at) VALUES(?1,?2,?3,?4,?5)
             ON CONFLICT(provider,connector) DO UPDATE SET status=?3,detail=?4,checked_at=?5",
            params![provider, connector, status, detail, now_ms()],
        )?;
        Ok(())
    }
    /// (サービス, 連携, 状態, 説明, 確認時刻)
    pub fn connectors(&self) -> Result<Vec<(String, String, String, String, i64)>> {
        let db = self.db();
        let mut q = db.prepare("SELECT provider,connector,status,detail,checked_at FROM connector_status")?;
        let v = q.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)))?.collect::<Result<_, _>>()?;
        Ok(v)
    }

    pub fn audit(&self, conversation: &str, provider: &str, action: &str, detail: &str) -> Result<()> {
        let detail: String = detail.chars().take(2000).collect();
        self.db().execute(
            "INSERT INTO audit_log(at,conversation_id,provider,action,detail) VALUES(?1,?2,?3,?4,?5)",
            params![now_ms(), conversation, provider, action, detail],
        )?;
        Ok(())
    }
    pub fn has_audit(&self, conversation: &str, action: &str) -> Result<bool> {
        Ok(self.db().query_row("SELECT EXISTS(SELECT 1 FROM audit_log WHERE conversation_id=?1 AND action=?2)", [conversation, action], |r| r.get(0))?)
    }
    pub fn audit_list(&self, limit: usize) -> Result<Vec<serde_json::Value>> {
        let db = self.db();
        let mut q = db.prepare("SELECT at,conversation_id,provider,action,detail FROM audit_log ORDER BY id DESC LIMIT ?1")?;
        let v = q
            .query_map([limit as i64], |r| {
                Ok(serde_json::json!({
                    "at": r.get::<_, i64>(0)?, "conversation_id": r.get::<_, String>(1)?, "provider": r.get::<_, String>(2)?,
                    "action": r.get::<_, String>(3)?, "detail": r.get::<_, String>(4)?
                }))
            })?
            .collect::<Result<_, _>>()?;
        Ok(v)
    }
}

fn snippet(content: &str, term: &str) -> String {
    let flat = content.split_whitespace().collect::<Vec<_>>().join(" ");
    let chars: Vec<char> = flat.chars().collect();
    let lower: Vec<char> = flat.chars().map(|c| c.to_lowercase().next().unwrap_or(c)).collect();
    let t: Vec<char> = term.chars().map(|c| c.to_lowercase().next().unwrap_or(c)).collect();
    let at = lower.windows(t.len().max(1)).position(|w| w == t).unwrap_or(0);
    let (from, to) = (at.saturating_sub(24), (at + 60).min(chars.len()));
    let s: String = chars[from..to].iter().collect();
    format!("{}{s}{}", if from > 0 { "…" } else { "" }, if to < chars.len() { "…" } else { "" })
}
