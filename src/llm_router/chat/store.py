"""会話・添付・設定の保存。標準は組込の SQLite、`DATABASE_URL` があるときだけ PostgreSQL。

どの行にも所有者(owner)があり、アカウント機能が無効なら空文字だけを使う。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

Row = dict[str, Any]


class NotFound(ValueError):
    pass


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def new_id() -> str:
    return uuid.uuid4().hex


# 版を上げるときは末尾に足す。既存の項目は変えない。
# {serial} と {seq} は DB ごとの連番の書き方、[sqlite] の行は SQLite だけで使う。
MIGRATIONS = [
    """
CREATE TABLE conversations(
  id TEXT PRIMARY KEY, owner TEXT NOT NULL DEFAULT '', title TEXT NOT NULL, cwd TEXT NOT NULL DEFAULT '',
  provider TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL);
CREATE INDEX conversations_owner ON conversations(owner, updated_at);
CREATE TABLE messages(
  seq {serial}, id TEXT NOT NULL UNIQUE,
  conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  role TEXT NOT NULL, content TEXT NOT NULL, status TEXT NOT NULL, provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'chat',
  created_at BIGINT NOT NULL);
CREATE INDEX messages_conv ON messages(conversation_id, seq);
CREATE TABLE attachments(
  n {serial}, id TEXT NOT NULL UNIQUE, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  message_id TEXT NOT NULL DEFAULT '', name TEXT NOT NULL, path TEXT NOT NULL, mime TEXT NOT NULL, size BIGINT NOT NULL);
CREATE TABLE runs(
  n {serial}, id TEXT NOT NULL UNIQUE, message_id TEXT NOT NULL,
  conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  provider TEXT NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL, wrote INTEGER NOT NULL,
  started_at BIGINT NOT NULL, ended_at BIGINT NOT NULL);
CREATE TABLE cli_sessions(
  owner TEXT NOT NULL, conversation_id TEXT NOT NULL, provider TEXT NOT NULL, session_id TEXT NOT NULL,
  turns INTEGER NOT NULL, last_seq BIGINT NOT NULL, PRIMARY KEY(owner, conversation_id, provider));
CREATE TABLE connector_status(
  owner TEXT NOT NULL, provider TEXT NOT NULL, connector TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL,
  checked_at BIGINT NOT NULL, PRIMARY KEY(owner, provider, connector));
CREATE TABLE kv(owner TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(owner, key));
CREATE TABLE audit_log(
  id {serial}, owner TEXT NOT NULL, at BIGINT NOT NULL, conversation_id TEXT NOT NULL, provider TEXT NOT NULL,
  action TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE users(
  id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, password TEXT NOT NULL, role TEXT NOT NULL,
  disabled INTEGER NOT NULL DEFAULT 0, created_at BIGINT NOT NULL);
""",
]

# 3 文字以上の語を速く探すための索引(日本語も引ける)
SQLITE_FTS = """
CREATE VIRTUAL TABLE messages_fts USING fts5(content, content='messages', content_rowid='seq', tokenize='trigram');
CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, content) VALUES (new.seq, new.content); END;
CREATE TRIGGER messages_ad AFTER DELETE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.seq, old.content); END;
CREATE TRIGGER messages_au AFTER UPDATE OF content ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.seq, old.content);
  INSERT INTO messages_fts(rowid, content) VALUES (new.seq, new.content); END;
"""

CONV = "id,title,cwd,provider,model,effort,pinned,created_at,updated_at"
MSG = "seq,id,conversation_id,role,content,status,provider,model,effort,source,created_at"
ATT = "id,conversation_id,message_id,name,path,mime,size"
RUN = "id,message_id,provider,outcome,reason,wrote,started_at,ended_at"


class Database:
    """SQLite と PostgreSQL の違いを吸収する薄い層。SQL は `?` で書く。"""

    def __init__(self, path: Path, url: str = "") -> None:
        self.postgres = bool(url)
        if self.postgres:
            if not re.match(r"^postgres(ql)?://", url):
                raise ValueError("DATABASE_URL は postgresql://… の形で指定してください")
            try:
                import psycopg
                from psycopg.rows import dict_row
            except ImportError as exc:
                raise RuntimeError("DATABASE_URL を使うには psycopg が必要です: pip install 'llm-router[postgres]'") from exc
            self._db: Any = psycopg.connect(url, autocommit=True, row_factory=dict_row)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
            self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=5)
            self._db.row_factory = sqlite3.Row
            self._db.executescript("PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;")
        self._migrate()

    def _migrate(self) -> None:
        serial = "BIGSERIAL PRIMARY KEY" if self.postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        self.run("CREATE TABLE IF NOT EXISTS schema_version(version INTEGER NOT NULL)")
        row = self.one("SELECT version FROM schema_version")
        version = row["version"] if row else 0
        if version > len(MIGRATIONS):
            raise RuntimeError("このデータは新しい版の llm-router で作られています。更新してください")
        for i in range(version, len(MIGRATIONS)):
            sql = MIGRATIONS[i].replace("{serial}", serial)
            if i == 0 and not self.postgres:
                sql += SQLITE_FTS
            mark = f"DELETE FROM schema_version; INSERT INTO schema_version(version) VALUES({i + 1});"
            if self.postgres:
                with self._db.transaction():
                    self._db.execute(sql + mark)
            else:
                self._db.executescript(f"BEGIN; {sql} {mark} COMMIT;")

    def run(self, sql: str, args: tuple[Any, ...] | list[Any] = ()) -> Any:
        if self.postgres:
            sql = sql.replace("%", "%%").replace("?", "%s")
        return self._db.execute(sql, tuple(args))

    def all(self, sql: str, args: tuple[Any, ...] | list[Any] = ()) -> list[Row]:
        return [dict(r) for r in self.run(sql, args).fetchall()]

    def one(self, sql: str, args: tuple[Any, ...] | list[Any] = ()) -> Row | None:
        r = self.run(sql, args).fetchone()
        return dict(r) if r else None

    def close(self) -> None:
        self._db.close()


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def snippet(content: str, term: str) -> str:
    flat = " ".join(content.split())
    at = max(flat.lower().find(term.lower()), 0)
    start, end = max(at - 24, 0), min(at + 60, len(flat))
    return ("…" if start else "") + flat[start:end] + ("…" if end < len(flat) else "")


class Store:
    """1 人の利用者から見た保存先。ほかの所有者の行は「見つからない」として扱う。"""

    def __init__(self, db: Database, owner: str = "") -> None:
        self.db = db
        self.owner = owner

    # ---- 会話 ----

    def create_conversation(self, title: str, cwd: str = "") -> Row:
        cid, now = new_id(), now_ms()
        self.db.run(
            "INSERT INTO conversations(id,owner,title,cwd,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (cid, self.owner, title, cwd, now, now),
        )
        return self.conversation(cid)

    def conversation(self, cid: str) -> Row:
        r = self.db.one(f"SELECT {CONV} FROM conversations WHERE id=? AND owner=?", (cid, self.owner))
        if r is None:
            raise NotFound("会話が見つかりません")
        return {**r, "pinned": bool(r["pinned"])}

    def conversations(self) -> list[Row]:
        rows = self.db.all(f"SELECT {CONV} FROM conversations WHERE owner=? ORDER BY pinned DESC, updated_at DESC", (self.owner,))
        return [{**r, "pinned": bool(r["pinned"])} for r in rows]

    def save_conversation(self, c: Row) -> None:
        self.db.run(
            "UPDATE conversations SET title=?,cwd=?,provider=?,model=?,effort=?,pinned=? WHERE id=? AND owner=?",
            (c["title"], c["cwd"], c["provider"], c["model"], c["effort"], int(c["pinned"]), c["id"], self.owner),
        )

    def delete_conversation(self, cid: str) -> None:
        self.db.run("DELETE FROM cli_sessions WHERE owner=? AND conversation_id=?", (self.owner, cid))
        self.db.run("DELETE FROM conversations WHERE id=? AND owner=?", (cid, self.owner))

    def conversations_older_than(self, at: int) -> list[str]:
        rows = self.db.all("SELECT id FROM conversations WHERE owner=? AND pinned=0 AND updated_at<?", (self.owner, at))
        return [r["id"] for r in rows]

    # ---- メッセージ ----

    def add_message(self, cid: str, role: str, content: str, status: str = "done", provider: str = "", source: str = "chat") -> Row:
        self.conversation(cid)
        mid, now = new_id(), now_ms()
        self.db.run(
            "INSERT INTO messages(id,conversation_id,role,content,status,provider,source,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (mid, cid, role, content, status, provider, source, now),
        )
        self.db.run("UPDATE conversations SET updated_at=? WHERE id=?", (now, cid))
        return self.message(mid)

    def finish_message(self, mid: str, content: str, status: str, provider: str = "", model: str = "", effort: str = "") -> None:
        self.db.run(
            "UPDATE messages SET content=?,status=?,provider=?,model=?,effort=? WHERE id=?",
            (content, status, provider, model, effort, mid),
        )

    def message(self, mid: str) -> Row:
        r = self.db.one(f"SELECT {MSG} FROM messages WHERE id=?", (mid,))
        if r is None:
            raise NotFound("メッセージが見つかりません")
        self.conversation(r["conversation_id"])
        return r

    def messages(self, cid: str) -> list[Row]:
        self.conversation(cid)
        return self.db.all(f"SELECT {MSG} FROM messages WHERE conversation_id=? ORDER BY seq", (cid,))

    def search(self, query: str, limit: int = 100) -> list[Row]:
        terms = query.split()
        if not terms:
            return []
        like = "ILIKE" if self.db.postgres else "LIKE"
        sql = (
            "SELECT m.conversation_id,c.title,m.id AS message_id,m.content,m.created_at"
            " FROM messages m JOIN conversations c ON c.id=m.conversation_id WHERE c.owner=?"
        )
        args: list[Any] = [self.owner]
        # trigram は 3 文字未満を引けないので、短い語は部分一致で絞る
        long = [] if self.db.postgres else [t for t in terms if len(t) >= 3]
        if long:
            sql += " AND m.seq IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?)"
            args.append(" AND ".join('"' + t.replace('"', '""') + '"' for t in long))
        for t in terms:
            if t not in long:
                sql += f" AND m.content {like} ? ESCAPE '\\'"
                args.append(_like(t))
        rows = self.db.all(sql + " ORDER BY m.seq DESC LIMIT ?", [*args, limit])
        hits = [{**{k: r[k] for k in r if k != "content"}, "snippet": snippet(r["content"], terms[0])} for r in rows]
        # 題名だけが一致する会話
        seen = {h["conversation_id"] for h in hits}
        for r in self.db.all(
            f"SELECT id,title,updated_at FROM conversations WHERE owner=? AND title {like} ? ESCAPE '\\' ORDER BY updated_at DESC LIMIT 20",
            (self.owner, _like(query.strip())),
        ):
            if r["id"] not in seen:
                hits.append({"conversation_id": r["id"], "title": r["title"], "message_id": "", "snippet": "", "created_at": r["updated_at"]})
        return hits

    # ---- 添付と実行記録 ----

    def add_attachment(self, a: Row) -> None:
        self.conversation(a["conversation_id"])
        self.db.run(f"INSERT INTO attachments({ATT}) VALUES(?,?,?,?,?,?,?)", [a[k] for k in ATT.split(",")])

    def attachments(self, cid: str) -> list[Row]:
        self.conversation(cid)
        return self.db.all(f"SELECT {ATT} FROM attachments WHERE conversation_id=? ORDER BY n", (cid,))

    def bind_attachment(self, aid: str, cid: str, mid: str) -> None:
        done = self.db.run("UPDATE attachments SET message_id=? WHERE id=? AND conversation_id=? AND message_id=''", (mid, aid, cid))
        if done.rowcount == 0:
            raise NotFound("添付が見つかりません")

    def remove_unsent_attachment(self, aid: str) -> str | None:
        r = self.db.one("SELECT conversation_id,path FROM attachments WHERE id=? AND message_id=''", (aid,))
        if r is None:
            return None
        self.conversation(r["conversation_id"])
        self.db.run("DELETE FROM attachments WHERE id=?", (aid,))
        return str(r["path"])

    def add_run(self, cid: str, r: Row) -> None:
        self.db.run(
            f"INSERT INTO runs({RUN},conversation_id) VALUES(?,?,?,?,?,?,?,?,?)",
            [int(r[k]) if k == "wrote" else r[k] for k in RUN.split(",")] + [cid],
        )

    def runs(self, cid: str) -> list[Row]:
        self.conversation(cid)
        rows = self.db.all(f"SELECT {RUN} FROM runs WHERE conversation_id=? ORDER BY n", (cid,))
        return [{**r, "wrote": bool(r["wrote"])} for r in rows]

    # ---- CLI のセッション ----

    def cli_session(self, cid: str, provider: str) -> Row | None:
        return self.db.one(
            "SELECT session_id,turns,last_seq FROM cli_sessions WHERE owner=? AND conversation_id=? AND provider=?", (self.owner, cid, provider)
        )

    def save_cli_session(self, cid: str, provider: str, session_id: str, last_seq: int = 0) -> None:
        old = self.cli_session(cid, provider)
        same = old if old and old["session_id"] == session_id else None
        turns = (same["turns"] if same else 0) + 1
        last_seq = max(last_seq, same["last_seq"] if same else 0)
        self.db.run(
            "INSERT INTO cli_sessions(owner,conversation_id,provider,session_id,turns,last_seq) VALUES(?,?,?,?,?,?)"
            " ON CONFLICT(owner,conversation_id,provider) DO UPDATE SET"
            " session_id=excluded.session_id,turns=excluded.turns,last_seq=excluded.last_seq",
            (self.owner, cid, provider, session_id, turns, last_seq),
        )

    # ---- 連携・設定・記録 ----

    def set_connector(self, provider: str, connector: str, status: str, detail: str) -> None:
        self.db.run(
            "INSERT INTO connector_status(owner,provider,connector,status,detail,checked_at) VALUES(?,?,?,?,?,?)"
            " ON CONFLICT(owner,provider,connector) DO UPDATE SET"
            " status=excluded.status,detail=excluded.detail,checked_at=excluded.checked_at",
            (self.owner, provider, connector, status, detail, now_ms()),
        )

    def connectors(self) -> list[Row]:
        return self.db.all("SELECT provider,connector,status,detail,checked_at FROM connector_status WHERE owner=?", (self.owner,))

    def value(self, key: str) -> Any:
        r = self.db.one("SELECT value FROM kv WHERE owner=? AND key=?", (self.owner, key))
        return json.loads(r["value"]) if r else None

    def set_value(self, key: str, value: Any) -> None:
        self.db.run(
            "INSERT INTO kv(owner,key,value) VALUES(?,?,?) ON CONFLICT(owner,key) DO UPDATE SET value=excluded.value",
            (self.owner, key, json.dumps(value, ensure_ascii=False)),
        )

    def audit(self, cid: str, provider: str, action: str, detail: str) -> None:
        self.db.run(
            "INSERT INTO audit_log(owner,at,conversation_id,provider,action,detail) VALUES(?,?,?,?,?,?)",
            (self.owner, now_ms(), cid, provider, action, detail[:2000]),
        )

    def has_audit(self, cid: str, action: str) -> bool:
        return self.db.one("SELECT 1 AS x FROM audit_log WHERE owner=? AND conversation_id=? AND action=? LIMIT 1", (self.owner, cid, action)) is not None

    def audit_list(self, limit: int = 200) -> list[Row]:
        return self.db.all(
            "SELECT at,conversation_id,provider,action,detail FROM audit_log WHERE owner=? ORDER BY id DESC LIMIT ?", (self.owner, limit)
        )


def recover(db: Database) -> None:
    """前回の終了時に途中だった応答を止まった扱いにする。"""
    db.run("UPDATE messages SET status='stopped' WHERE status='streaming'")
