"""SQLite 持久化层：项目、报告、运行记录、错误、记忆、Agent 会话。

全部使用 Python 标准库，无需任何第三方依赖。
"""
import json
import os
import sqlite3
import threading
from datetime import datetime

CODE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 打包版由 Electron 传入 STAR_RADAR_HOME，把可写数据放到 exe 同目录；源码运行则用项目根目录
BASE_DIR = os.environ.get("STAR_RADAR_HOME") or CODE_DIR
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "agent.db")
REPORT_DIR = os.path.join(DATA_DIR, "reports")
SHOT_DIR = os.path.join(DATA_DIR, "shots")

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS repos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT UNIQUE,
    owner TEXT, name TEXT, url TEXT,
    description TEXT, language TEXT, stars INTEGER, forks INTEGER,
    topics TEXT, created_at TEXT, pushed_at TEXT,
    growth INTEGER DEFAULT 0,
    stars_prev INTEGER DEFAULT 0,
    first_seen TEXT, last_seen TEXT
);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT, title TEXT, markdown TEXT, summary TEXT,
    model TEXT, repo_count INTEGER, created_at TEXT, run_id INTEGER
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT, trigger_by TEXT, status TEXT,
    started_at TEXT, finished_at TEXT,
    message TEXT, stats TEXT
);
CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT, phase TEXT, message TEXT, detail TEXT, context TEXT, run_id INTEGER
);
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT, kind TEXT, content TEXT, source TEXT,
    uses INTEGER DEFAULT 0, last_used TEXT
);
CREATE TABLE IF NOT EXISTS agent_sessions (
    id TEXT PRIMARY KEY, title TEXT, status TEXT,
    created_at TEXT, finished_at TEXT, answer TEXT
);
CREATE TABLE IF NOT EXISTS agent_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT, seq INTEGER, ts TEXT, role TEXT,
    tool TEXT, args TEXT, result TEXT, ok INTEGER, image TEXT
);
CREATE INDEX IF NOT EXISTS idx_steps_session ON agent_steps(session_id);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""

DEFAULTS = {
    "github_token": "",
    "model": "qwen3:8b",
    "ollama_host": "",
    "daily_time": "09:00",
    "auto_daily": "1",
    "max_repos": "12",
    "min_stars": "200",
    "vision": "0",
    "agent_max_steps": "0",
    "auto_start": "1",
    "http_proxy": "",
    "mcp_enabled": "1",
    "mcp_servers": "[]",
}


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today():
    return datetime.now().strftime("%Y-%m-%d")


def init():
    for d in (DATA_DIR, REPORT_DIR, SHOT_DIR):
        os.makedirs(d, exist_ok=True)
    with _lock:
        c = sqlite3.connect(DB_PATH, timeout=30)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            c.commit()
        finally:
            c.close()
    for k, v in DEFAULTS.items():
        set_setting(k, v, only_if_missing=True)
    # 预置一个“自检”MCP 服务器示例（默认禁用，可在设置页一键启用/测试）
    if not q("SELECT 1 FROM settings WHERE key='mcp_servers_seeded'"):
        import sys
        sample = [{"name": "self", "command": sys.executable,
                   "args": [os.path.join(CODE_DIR, "backend", "mcp_server.py")],
                   "env": {}, "cwd": CODE_DIR, "enabled": False}]
        if (get_setting("mcp_servers") or "[]").strip() in ("", "[]"):
            set_setting("mcp_servers", json.dumps(sample, ensure_ascii=False))
        set_setting("mcp_servers_seeded", "1")
    # 升级：补充文件系统 MCP 示例（老库也会补一次，可在设置页关闭）
    if not q("SELECT 1 FROM settings WHERE key='mcp_servers_v2'"):
        try:
            items = json.loads(get_setting("mcp_servers") or "[]")
        except Exception:
            items = []
        if isinstance(items, list) and not any(
                "server-filesystem" in " ".join(str(a) for a in (i.get("args") or []))
                for i in items if isinstance(i, dict)):
            docs = os.path.expanduser("~\\Documents")
            items.append({"name": "filesystem", "command": "npx.cmd",
                          "args": ["-y", "@modelcontextprotocol/server-filesystem", docs],
                          "env": {"npm_config_registry": "https://registry.npmmirror.com"},
                          "cwd": docs, "enabled": True})
            set_setting("mcp_servers", json.dumps(items, ensure_ascii=False))
        set_setting("mcp_servers_v2", "1")


def conn():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def q(sql, args=()):
    c = conn()
    try:
        return [dict(r) for r in c.execute(sql, args).fetchall()]
    finally:
        c.close()


def x(sql, args=()):
    c = conn()
    try:
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid
    finally:
        c.close()


# ---------------- settings ----------------
def get_setting(key, default=None):
    rows = q("SELECT value FROM settings WHERE key=?", (key,))
    if rows:
        return rows[0]["value"]
    return DEFAULTS.get(key, default)


def set_setting(key, value, only_if_missing=False):
    if only_if_missing and q("SELECT 1 FROM settings WHERE key=?", (key,)):
        return
    x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
      (key, str(value)))


def set_settings(pairs):
    for k, v in (pairs or {}).items():
        if k in DEFAULTS or k.startswith("_"):
            set_setting(k, v)


def all_settings():
    s = dict(DEFAULTS)
    s.update({r["key"]: r["value"] for r in q("SELECT key,value FROM settings")})
    return s


def public_settings():
    s = all_settings()
    token = s.get("github_token") or ""
    s["github_token_set"] = bool(token)
    s["github_token"] = ("*" * 8 + token[-4:]) if token else ""
    return s


# ---------------- runs ----------------
def start_run(kind, trigger_by="manual"):
    return x("INSERT INTO runs(kind,trigger_by,status,started_at) VALUES(?,?,?,?)",
             (kind, trigger_by, "running", now()))


def finish_run(run_id, status, message="", stats=None):
    x("UPDATE runs SET status=?,finished_at=?,message=?,stats=? WHERE id=?",
      (status, now(), message, json.dumps(stats or {}, ensure_ascii=False), run_id))


def running_run(kind=None):
    sql = "SELECT * FROM runs WHERE status='running'"
    args = ()
    if kind:
        sql += " AND kind=?"
        args = (kind,)
    rows = q(sql + " ORDER BY id DESC LIMIT 1", args)
    return rows[0] if rows else None


# ---------------- repos ----------------
def upsert_repos(repos):
    """写入/更新项目，返回 (新增数, 更新数)。"""
    created = updated = 0
    ts = now()
    for r in repos:
        full = r["full_name"]
        old = q("SELECT id,stars FROM repos WHERE full_name=?", (full,))
        topics = json.dumps(r.get("topics") or [], ensure_ascii=False)
        if old:
            prev = old[0]["stars"] or 0
            x("""UPDATE repos SET description=?,language=?,stars=?,forks=?,topics=?,
                 pushed_at=?,growth=?,stars_prev=?,last_seen=? WHERE id=?""",
              (r.get("description"), r.get("language"), r.get("stars") or 0, r.get("forks") or 0,
               topics, r.get("pushed_at"), r.get("growth") or 0, prev, ts, old[0]["id"]))
            updated += 1
        else:
            x("""INSERT INTO repos(full_name,owner,name,url,description,language,stars,forks,
                 topics,created_at,pushed_at,growth,stars_prev,first_seen,last_seen)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (full, r.get("owner"), r.get("name"), r.get("url"), r.get("description"),
               r.get("language"), r.get("stars") or 0, r.get("forks") or 0, topics,
               r.get("created_at"), r.get("pushed_at"), r.get("growth") or 0, 0, ts, ts))
            created += 1
    return created, updated


def list_repos(search="", language="", sort="stars", limit=300):
    sql = "SELECT * FROM repos WHERE 1=1"
    args = []
    if search:
        sql += " AND (full_name LIKE ? OR description LIKE ?)"
        args += [f"%{search}%", f"%{search}%"]
    if language:
        sql += " AND language=?"
        args.append(language)
    order = {"stars": "stars DESC", "growth": "growth DESC", "new": "first_seen DESC",
             "name": "full_name ASC"}.get(sort, "stars DESC")
    sql += f" ORDER BY {order} LIMIT ?"
    args.append(limit)
    return q(sql, args)


def repo_stats():
    row = q("""SELECT COUNT(*) AS total,
                      SUM(CASE WHEN substr(first_seen,1,10)=? THEN 1 ELSE 0 END) AS new_today,
                      SUM(stars) AS stars
               FROM repos""", (today(),))
    data = row[0] if row else {}
    return {"total": data.get("total") or 0,
            "new_today": data.get("new_today") or 0,
            "stars": data.get("stars") or 0}


def language_stats(limit=8):
    return q("""SELECT COALESCE(language,'未知') AS language, COUNT(*) AS count, SUM(stars) AS stars
                FROM repos GROUP BY language ORDER BY count DESC LIMIT ?""", (limit,))


# ---------------- reports ----------------
def save_report(date, title, markdown, summary, model, repo_count, run_id):
    old = q("SELECT id FROM reports WHERE date=?", (date,))
    if old:
        x("""UPDATE reports SET title=?,markdown=?,summary=?,model=?,repo_count=?,
             created_at=?,run_id=? WHERE id=?""",
          (title, markdown, summary, model, repo_count, now(), run_id, old[0]["id"]))
        return old[0]["id"]
    return x("""INSERT INTO reports(date,title,markdown,summary,model,repo_count,created_at,run_id)
                VALUES(?,?,?,?,?,?,?,?)""",
             (date, title, markdown, summary, model, repo_count, now(), run_id))


def list_reports(limit=60):
    return q("""SELECT id,date,title,summary,model,repo_count,created_at FROM reports
                ORDER BY date DESC, id DESC LIMIT ?""", (limit,))


def get_report(report_id):
    rows = q("SELECT * FROM reports WHERE id=?", (report_id,))
    return rows[0] if rows else None


def latest_report():
    rows = q("SELECT * FROM reports ORDER BY date DESC, id DESC LIMIT 1")
    return rows[0] if rows else None


# ---------------- errors ----------------
def add_error(phase, message, detail="", context="", run_id=None):
    msg = str(message)[:500]
    x("INSERT INTO errors(ts,phase,message,detail,context,run_id) VALUES(?,?,?,?,?,?)",
      (now(), phase, msg, str(detail)[:4000], str(context)[:2000], run_id))
    print(f"[error:{phase}] {msg}")


def list_errors(limit=200):
    return q("SELECT * FROM errors ORDER BY id DESC LIMIT ?", (limit,))


def clear_errors():
    x("DELETE FROM errors")


# ---------------- memories ----------------
def add_memory(content, kind="lesson", source="auto", run_id=None):
    content = (content or "").strip()
    if not content:
        return None
    if q("SELECT 1 FROM memories WHERE content=?", (content,)):
        return None
    return x("INSERT INTO memories(ts,kind,content,source,uses) VALUES(?,?,?,?,0)",
             (now(), kind, content[:1000], source if run_id is None else f"{source}#{run_id}"))


def list_memories(limit=200):
    return q("SELECT * FROM memories ORDER BY id DESC LIMIT ?", (limit,))


def recall_memories(limit=8):
    rows = q("SELECT * FROM memories WHERE kind IN ('lesson','rule') ORDER BY id DESC LIMIT ?", (limit,))
    if rows:
        ids = ",".join("?" * len(rows))
        x(f"UPDATE memories SET uses=uses+1,last_used=? WHERE id IN ({ids})", [now()] + [r["id"] for r in rows])
    return rows


def delete_memory(mid):
    x("DELETE FROM memories WHERE id=?", (mid,))


# ---------------- agent sessions / steps ----------------
def create_session(sid, title):
    x("INSERT INTO agent_sessions(id,title,status,created_at) VALUES(?,?,?,?)",
      (sid, title[:100], "running", now()))


def set_session_status(sid, status, answer=None):
    if answer is None:
        x("UPDATE agent_sessions SET status=?,finished_at=? WHERE id=?", (status, now(), sid))
    else:
        x("UPDATE agent_sessions SET status=?,finished_at=?,answer=? WHERE id=?",
          (status, now(), answer, sid))


def get_session(sid):
    rows = q("SELECT * FROM agent_sessions WHERE id=?", (sid,))
    return rows[0] if rows else None


def list_sessions(limit=30):
    return q("SELECT id,title,status,created_at,finished_at FROM agent_sessions ORDER BY created_at DESC LIMIT ?",
             (limit,))


def add_step(sid, seq, role, tool="", args="", result="", ok=1, image=""):
    return x("""INSERT INTO agent_steps(session_id,seq,ts,role,tool,args,result,ok,image)
                VALUES(?,?,?,?,?,?,?,?,?)""",
             (sid, seq, now(), role, tool, str(args)[:2000], str(result)[:4000], 1 if ok else 0, image))


def list_steps(sid):
    return q("SELECT * FROM agent_steps WHERE session_id=? ORDER BY id ASC", (sid,))


def session_errors(sid):
    return q("SELECT * FROM errors WHERE context LIKE ? ORDER BY id ASC", (f"%{sid}%",))
