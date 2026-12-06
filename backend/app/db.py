"""SQLite schema, seed data and clock helpers for the live newsroom desk."""

import json
import os
import sqlite3
import time
from contextlib import contextmanager

PROGRAM_ID = "live-1200"
HARD_POINT_SEC = 12 * 3600 + 12 * 60  # 12:12:00
CLOCK_BASE_SEC = 12 * 3600 + 4 * 60  # 12:04:00, 8 minutes before the hard point
TZ_DATE = "2026-12-06"

# 热线安全延时（秒）：来电支路先经观察窗，主持人返听与听众支路都只取观察通过后的内容
HOTLINE_DELAY_SEC = 10
# 热线演示时钟起点（热线自己的服务端秒轴，从 0 开始计秒）
HOTLINE_BASE_SEC = 0
# 预先批准、用于填补空缺的台号文案（不是静音、不是隐藏内容）
STATION_FILLER_TEXT = "【台号填充】本台新闻热线 AM/FM 新闻频率（预先批准台号）"


SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN
    ('producer','reporter','host','director','operator','safety')),
  title TEXT NOT NULL,
  token TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS programs (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  subtitle TEXT NOT NULL,
  air_date TEXT NOT NULL,
  hardpoint_label TEXT NOT NULL,
  hardpoint_sec INTEGER NOT NULL,
  clock_sec REAL NOT NULL,
  clock_running INTEGER NOT NULL DEFAULT 0,
  clock_real_ms INTEGER NOT NULL DEFAULT 0,
  state_version INTEGER NOT NULL DEFAULT 0,
  override_requested INTEGER NOT NULL DEFAULT 0,
  override_reason TEXT,
  override_by TEXT,
  override_at_sec REAL,
  hotline_clock_sec REAL NOT NULL DEFAULT 0,
  hotline_running INTEGER NOT NULL DEFAULT 0,
  hotline_real_ms INTEGER NOT NULL DEFAULT 0,
  safety_online INTEGER NOT NULL DEFAULT 1,
  safety_resume_call_id TEXT,
  safety_resume_confirmed INTEGER NOT NULL DEFAULT 0,
  safety_hold INTEGER NOT NULL DEFAULT 0,
  hotline_ended INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS segments (
  id TEXT PRIMARY KEY,
  program_id TEXT NOT NULL REFERENCES programs(id),
  seq INTEGER NOT NULL,
  title TEXT NOT NULL,
  kind TEXT NOT NULL,
  owner_id TEXT NOT NULL REFERENCES users(id),
  host_id TEXT NOT NULL REFERENCES users(id),
  expected_sec INTEGER NOT NULL,
  duration_sec INTEGER NOT NULL,
  min_sec INTEGER NOT NULL,
  can_withdraw INTEGER NOT NULL DEFAULT 0,
  must_play INTEGER NOT NULL DEFAULT 0,
  compressible INTEGER NOT NULL DEFAULT 0,
  baseline_start_sec INTEGER NOT NULL,
  baseline_end_sec INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'planned'
    CHECK (status IN ('planned','airing','aired','withdrawn')),
  script_status TEXT NOT NULL DEFAULT 'draft'
    CHECK (script_status IN ('draft','submitted','returned')),
  script_text TEXT NOT NULL DEFAULT '',
  script_version INTEGER NOT NULL DEFAULT 0,
  script_submitted_sec REAL,
  script_late INTEGER NOT NULL DEFAULT 0,
  audio_ready INTEGER NOT NULL DEFAULT 0,
  outline_status TEXT NOT NULL DEFAULT 'pending'
    CHECK (outline_status IN ('pending','confirmed','needs_reconfirm')),
  outline_text TEXT NOT NULL DEFAULT '',
  outline_points TEXT NOT NULL DEFAULT '[]',
  outline_diff TEXT NOT NULL DEFAULT '[]',
  outline_version INTEGER NOT NULL DEFAULT 0,
  outline_first_sec REAL,
  outline_last_changed_by TEXT,
  outline_note TEXT,
  outline_confirmed_by TEXT,
  withdrawal_reason TEXT,
  disposition TEXT,
  unplayed_reason TEXT,
  note TEXT,
  UNIQUE (program_id, seq)
);

CREATE UNIQUE INDEX IF NOT EXISTS one_airing_segment
  ON segments(program_id) WHERE status = 'airing';

CREATE TABLE IF NOT EXISTS facts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  segment_id TEXT NOT NULL REFERENCES segments(id),
  plan_start_sec INTEGER NOT NULL,
  plan_end_sec INTEGER NOT NULL,
  actual_start_sec REAL,
  actual_end_sec REAL,
  script_snapshot TEXT NOT NULL DEFAULT '',
  script_version INTEGER NOT NULL DEFAULT 0,
  outline_snapshot TEXT NOT NULL DEFAULT '',
  outline_version INTEGER NOT NULL DEFAULT 0,
  started_by TEXT,
  stopped_by TEXT,
  note TEXT
);

CREATE TABLE IF NOT EXISTS script_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  segment_id TEXT NOT NULL REFERENCES segments(id),
  version INTEGER NOT NULL,
  author_id TEXT NOT NULL,
  content TEXT NOT NULL,
  submitted_at_sec REAL NOT NULL,
  late INTEGER NOT NULL DEFAULT 0,
  note TEXT
);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at_sec REAL NOT NULL,
  actor_id TEXT,
  actor_name TEXT,
  type TEXT NOT NULL,
  segment_id TEXT,
  message TEXT NOT NULL,
  detail_json TEXT
);

CREATE TABLE IF NOT EXISTS todos (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  segment_id TEXT,
  created_by TEXT,
  created_at_sec REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done')),
  auto INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  mode TEXT NOT NULL,
  approved_by TEXT NOT NULL,
  at_sec REAL NOT NULL,
  available_sec INTEGER NOT NULL,
  summary_json TEXT NOT NULL,
  items_json TEXT NOT NULL,
  note TEXT
);

-- 热线接线登记：公开称呼/话题对主持可见，真实联系方式仅接线岗（序列化层过滤）
CREATE TABLE IF NOT EXISTS hotline_calls (
  id TEXT PRIMARY KEY,
  call_no TEXT NOT NULL UNIQUE,
  display_name TEXT NOT NULL,
  topic TEXT NOT NULL DEFAULT '',
  contact_real TEXT NOT NULL DEFAULT '',
  consent INTEGER NOT NULL DEFAULT 0,
  consent_at_sec REAL,
  consent_withdrawn INTEGER NOT NULL DEFAULT 0,
  withdrawn_at_sec REAL,
  status TEXT NOT NULL DEFAULT 'queued'
    CHECK (status IN ('queued','connected','disconnected','rejected','ended')),
  registered_by TEXT NOT NULL,
  registered_at_sec REAL NOT NULL,
  connected_at_sec REAL,
  disconnected_at_sec REAL,
  end_reason TEXT,
  note TEXT
);

-- 一秒文本片段：带来源、通话号与生成时刻，代替音频
CREATE TABLE IF NOT EXISTS hotline_segments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  call_id TEXT REFERENCES hotline_calls(id),
  call_no TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('caller','host','filler')),
  origin_sec INTEGER NOT NULL,
  text TEXT NOT NULL,
  -- 观察/切除（只对来电片段有意义）
  flagged INTEGER NOT NULL DEFAULT 0,
  flagged_at_sec REAL,
  flagged_by TEXT,
  cut INTEGER NOT NULL DEFAULT 0,
  cut_at_sec REAL,
  -- 观察窗到期（origin+DELAY）后由管线落定
  released_sec INTEGER,
  disposition TEXT NOT NULL DEFAULT 'pending'
    CHECK (disposition IN
      ('pending','aired','cut','exposed','dropped','filler','host_live')),
  exposed_at_sec REAL,
  exposure_handled INTEGER NOT NULL DEFAULT 0,
  resolved_at_sec REAL,
  note TEXT
);
-- 同一通话每秒至多一条来电/主持文本；台号填充可能同秒补多条，不纳入唯一约束
CREATE UNIQUE INDEX IF NOT EXISTS uniq_caller_per_sec
  ON hotline_segments(call_no, source, origin_sec) WHERE source IN ('caller','host');
CREATE INDEX IF NOT EXISTS idx_hotseg_origin ON hotline_segments(origin_sec);
CREATE INDEX IF NOT EXISTS idx_hotseg_disp ON hotline_segments(disposition);

-- 安全员/接线/导播在热线上的每一次操作留痕
CREATE TABLE IF NOT EXISTS hotline_actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at_sec REAL NOT NULL,
  actor_id TEXT,
  actor_name TEXT,
  type TEXT NOT NULL,
  call_id TEXT,
  segment_id INTEGER,
  message TEXT NOT NULL,
  detail_json TEXT
);
"""


def db_path() -> str:
    return os.environ.get("NEWSROOM_DB", os.path.join(os.path.dirname(__file__), "..", "data", "newsroom.db"))


def connect(path: str | None = None) -> sqlite3.Connection:
    path = path or db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def write_tx(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def clock_now(conn: sqlite3.Connection) -> tuple[float, bool]:
    row = conn.execute(
        "SELECT clock_sec, clock_running, clock_real_ms FROM programs WHERE id=?", (PROGRAM_ID,)
    ).fetchone()
    if not row:
        raise RuntimeError("program not initialized")
    if row["clock_running"]:
        now = row["clock_sec"] + (time.time() - row["clock_real_ms"] / 1000.0)
    else:
        now = row["clock_sec"]
    return float(now), bool(row["clock_running"])


def set_clock(conn: sqlite3.Connection, sec: float, running: bool):
    conn.execute(
        "UPDATE programs SET clock_sec=?, clock_running=?, clock_real_ms=? WHERE id=?",
        (float(sec), 1 if running else 0, int(time.time() * 1000), PROGRAM_ID),
    )


def hotline_now(conn: sqlite3.Connection) -> tuple[float, bool]:
    """Hotline's own advanceable server clock (seconds since the hotline opened)."""
    row = conn.execute(
        "SELECT hotline_clock_sec, hotline_running, hotline_real_ms FROM programs WHERE id=?",
        (PROGRAM_ID,),
    ).fetchone()
    if not row:
        raise RuntimeError("program not initialized")
    if row["hotline_running"]:
        now = row["hotline_clock_sec"] + (time.time() - row["hotline_real_ms"] / 1000.0)
    else:
        now = row["hotline_clock_sec"]
    return float(now), bool(row["hotline_running"])


def set_hotline_clock(conn: sqlite3.Connection, sec: float, running: bool):
    conn.execute(
        "UPDATE programs SET hotline_clock_sec=?, hotline_running=?, hotline_real_ms=? WHERE id=?",
        (float(sec), 1 if running else 0, int(time.time() * 1000), PROGRAM_ID),
    )


def bump_version(conn: sqlite3.Connection):
    conn.execute("UPDATE programs SET state_version=state_version+1 WHERE id=?", (PROGRAM_ID,))


def log_event(conn: sqlite3.Connection, now: float, actor: sqlite3.Row | None, type_: str,
              message: str, segment_id: str | None = None, detail: str | None = None):
    conn.execute(
        "INSERT INTO events (at_sec, actor_id, actor_name, type, segment_id, message, detail_json)"
        " VALUES (?,?,?,?,?,?,?)",
        (now, actor["id"] if actor else None, actor["name"] if actor else "系统",
         type_, segment_id, message, detail),
    )


def add_todo(conn: sqlite3.Connection, now: float, text: str, segment_id: str | None,
             created_by: str | None, auto: bool = True):
    conn.execute(
        "INSERT INTO todos (text, segment_id, created_by, created_at_sec, auto) VALUES (?,?,?,?,?)",
        (text, segment_id, created_by, now, 1 if auto else 0),
    )


USERS = [
    ("prod-1", "沈婧", "producer", "制片人", "prod-token"),
    ("rep-1", "陈默", "reporter", "记者", "rep1-token"),
    ("rep-2", "苏远", "reporter", "记者", "rep2-token"),
    ("host-1", "林岚", "host", "主持人", "host-token"),
    ("dir-1", "赵野", "director", "导播", "dir1-token"),
    ("dir-2", "韩松", "director", "导播", "dir2-token"),
    ("op-1", "周禾", "operator", "热线接线员", "op1-token"),
    ("safe-1", "高岩", "safety", "安全播出员", "safe1-token"),
]

# 仅在迁移旧库时补建热线账号（新库走完整种子）
HOTLINE_USERS = [
    ("op-1", "周禾", "operator", "热线接线员", "op1-token"),
    ("safe-1", "高岩", "safety", "安全播出员", "safe1-token"),
]


def _t(hh: int, mm: int, ss: int = 0) -> int:
    return hh * 3600 + mm * 60 + ss


SEGMENTS = [
    # id, seq, title, kind, owner, host, expected, min, withdraw, must, compressible,
    # baseline start/end, status, script status/text/version, audio, outline status/text/version
    dict(id="S01", seq=1, title="开场提要", kind="口播", owner="host-1", host="host-1",
         expected=120, minimum=120, withdraw=0, must=0, compress=0,
         bstart=_t(11, 0), bend=_t(11, 2), status="aired", sstatus="submitted",
         stext="开场提要：午间新闻，关注城市更新与高温预警。", aver=1, ostatus="confirmed",
         otext="开场问候 + 三条提要，1:30 内收住。",
         points=[{"key": "p1", "label": "开场问候", "sec": 30},
                 {"key": "p2", "label": "三条提要", "sec": 90}], over=1),
    dict(id="S02", seq=2, title="今日要闻", kind="新闻", owner="rep-2", host="host-1",
         expected=480, minimum=420, withdraw=0, must=0, compress=0,
         bstart=_t(11, 2), bend=_t(11, 10), status="aired", sstatus="submitted",
         stext="要闻串联：防汛调度、轨道交通新线、消费券发放。", aver=1, ostatus="confirmed",
         otext="三条要闻，每条约 2:30。",
         points=[{"key": "p1", "label": "防汛调度", "sec": 180},
                 {"key": "p2", "label": "轨道新线", "sec": 180},
                 {"key": "p3", "label": "消费券发放", "sec": 120}]),
    dict(id="S03", seq=3, title="城市观察", kind="专题", owner="rep-1", host="host-1",
         expected=600, minimum=540, withdraw=0, must=0, compress=0,
         bstart=_t(11, 10), bend=_t(11, 20), status="aired", sstatus="submitted",
         stext="城市观察：老街区更新中的小店去留。", aver=1, ostatus="confirmed",
         otext="短片 + 主持人两句点评。",
         points=[{"key": "p1", "label": "短片", "sec": 480},
                 {"key": "p2", "label": "主持人点评", "sec": 120}]),
    dict(id="S04", seq=4, title="财经速递", kind="新闻", owner="rep-2", host="host-1",
         expected=480, minimum=420, withdraw=0, must=0, compress=0,
         bstart=_t(11, 20), bend=_t(11, 28), status="aired", sstatus="submitted",
         stext="财经速递：上午盘面、汇率与本地外贸数据。", aver=1, ostatus="confirmed",
         otext="数据板 + 一句风险提示。",
         points=[{"key": "p1", "label": "盘面与汇率", "sec": 360},
                 {"key": "p2", "label": "外贸数据与提示", "sec": 120}]),
    dict(id="S05", seq=5, title="现场连线", kind="连线", owner="rep-1", host="host-1",
         expected=540, minimum=480, withdraw=0, must=0, compress=0,
         bstart=_t(11, 28), bend=_t(11, 37), status="aired", sstatus="submitted",
         stext="现场连线：滨江防汛演练现场，记者出镜口播。", aver=1, ostatus="confirmed",
         otext="连线提问两轮，注意回传延时。",
         points=[{"key": "p1", "label": "现场出镜", "sec": 300},
                 {"key": "p2", "label": "演播室追问", "sec": 240}]),
    dict(id="S06", seq=6, title="气象服务", kind="服务", owner="rep-2", host="host-1",
         expected=180, minimum=150, withdraw=0, must=0, compress=0,
         bstart=_t(11, 37), bend=_t(11, 40), status="aired", sstatus="submitted",
         stext="气象服务：未来 24 小时高温与雷雨提示。", aver=1, ostatus="confirmed",
         otext="天气图 + 出行提示。",
         points=[{"key": "p1", "label": "天气图", "sec": 90},
                 {"key": "p2", "label": "出行提示", "sec": 90}]),
    dict(id="S07", seq=7, title="午间访谈", kind="访谈", owner="rep-1", host="host-1",
         expected=960, minimum=840, withdraw=0, must=0, compress=0,
         bstart=_t(11, 40), bend=_t(11, 56), status="aired", sstatus="submitted",
         stext="演播室访谈：高温下的户外劳动者保障。", aver=1, ostatus="confirmed",
         otext="三段访谈，收在 15:30。",
         points=[{"key": "p1", "label": "开场与嘉宾介绍", "sec": 240},
                 {"key": "p2", "label": "户外作业保障", "sec": 480},
                 {"key": "p3", "label": "收尾与预告", "sec": 240}]),
    dict(id="S08", seq=8, title="午间人物采访", kind="采访", owner="rep-1", host="host-1",
         expected=360, minimum=300, withdraw=0, must=0, compress=0,
         bstart=_t(11, 56), bend=_t(12, 2), status="aired", sstatus="submitted",
         stext="记者现场采访社区食堂负责人，原计划 6 分钟。", aver=1, ostatus="confirmed",
         otext="现场采访，主持人远程串场。",
         points=[{"key": "p1", "label": "食堂现场", "sec": 240},
                 {"key": "p2", "label": "负责人回应", "sec": 120}]),
    dict(id="S09", seq=9, title="高温下的坚守·访谈", kind="访谈", owner="rep-1", host="host-1",
         expected=180, minimum=120, withdraw=0, must=0, compress=1,
         bstart=_t(12, 2), bend=_t(12, 5), status="planned", sstatus="submitted",
         stext=("【访谈稿 v1】主持人与市政环卫处负责人对谈：\n"
                "1. 高温时段作业如何错峰？\n2. 补水与休息点怎样落实？\n"
                "3. 市民可以怎样参与关怀行动？\n"
                "预计时长 3 分钟，可压缩至 2 分钟。"), aver=1, ostatus="pending",
         otext="提纲待确认：三问，每问约 1 分钟。",
         points=[{"key": "p1", "label": "环卫错峰作业", "sec": 60},
                 {"key": "p2", "label": "补水与休息点", "sec": 60},
                 {"key": "p3", "label": "市民参与方式", "sec": 60}]),
    dict(id="S10", seq=10, title="高温预警·新闻", kind="新闻", owner="rep-2", host="host-1",
         expected=180, minimum=120, withdraw=0, must=0, compress=1,
         bstart=_t(12, 5), bend=_t(12, 8), status="planned", sstatus="draft",
         stext="【新闻稿草稿】高温橙色预警升级，供电负荷创新高。尚未提交。", aver=1,
         ostatus="pending", otext="提纲待确认：预警信息 + 保供措施，各约 1:30。",
         points=[{"key": "p1", "label": "预警信息", "sec": 90},
                 {"key": "p2", "label": "电网保供", "sec": 90}]),
    dict(id="S11", seq=11, title="服务资讯", kind="服务", owner="rep-1", host="host-1",
         expected=120, minimum=120, withdraw=1, must=0, compress=0,
         bstart=_t(12, 8), bend=_t(12, 10), status="planned", sstatus="submitted",
         stext="【服务资讯稿】高温天办事指南：错峰办理、线上预约、清凉驿站地图。", aver=0,
         ostatus="confirmed", otext="两条服务信息，各 1 分钟。",
         points=[{"key": "p1", "label": "错峰办理与线上预约", "sec": 60},
                 {"key": "p2", "label": "清凉驿站地图", "sec": 60}]),
    dict(id="S12", seq=12, title="台号串联", kind="台号", owner="rep-2", host="host-1",
         expected=120, minimum=120, withdraw=0, must=1, compress=0,
         bstart=_t(12, 10), bend=_t(12, 12), status="planned", sstatus="submitted",
         stext="【台号串联口播】本台台号 + 下一档节目预告，严格 2 分钟。", aver=1,
         ostatus="confirmed", otext="台号口播，2:00 整点前收口。",
         points=[{"key": "p1", "label": "台号", "sec": 60},
                 {"key": "p2", "label": "下档预告", "sec": 60}]),
]

# actual facts for aired segments (start, end)
ACTUALS = {
    "S01": (_t(11, 0, 0), _t(11, 2, 10)),
    "S02": (_t(11, 2, 10), _t(11, 10, 20)),
    "S03": (_t(11, 10, 20), _t(11, 20, 30)),
    "S04": (_t(11, 20, 30), _t(11, 28, 40)),
    "S05": (_t(11, 28, 40), _t(11, 38, 0)),
    "S06": (_t(11, 38, 0), _t(11, 41, 0)),
    "S07": (_t(11, 41, 0), _t(11, 57, 0)),
    "S08": (_t(11, 57, 0), _t(12, 4, 0)),
}


def _migrate(conn: sqlite3.Connection) -> None:
    """Upgrade a database created before the hotline feature, preserving all rows."""
    prog_cols = {r["name"] for r in conn.execute("PRAGMA table_info(programs)").fetchall()}
    added = [
        ("hotline_clock_sec", "REAL NOT NULL DEFAULT 0"),
        ("hotline_running", "INTEGER NOT NULL DEFAULT 0"),
        ("hotline_real_ms", "INTEGER NOT NULL DEFAULT 0"),
        ("safety_online", "INTEGER NOT NULL DEFAULT 1"),
        ("safety_resume_call_id", "TEXT"),
        ("safety_resume_confirmed", "INTEGER NOT NULL DEFAULT 0"),
        ("safety_hold", "INTEGER NOT NULL DEFAULT 0"),
        ("hotline_ended", "INTEGER NOT NULL DEFAULT 0"),
    ]
    for name, decl in added:
        if name not in prog_cols:
            conn.execute(f"ALTER TABLE programs ADD COLUMN {name} {decl}")

    user_sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    needs_rebuild = not user_sql or "operator" not in (user_sql[0] or "")
    if needs_rebuild:
        # SQLite cannot ALTER a CHECK constraint; rebuild the table and keep every user.
        fk_was_on = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("ALTER TABLE users RENAME TO users_legacy")
        conn.execute(
            "CREATE TABLE users ("
            "id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL CHECK (role IN "
            "('producer','reporter','host','director','operator','safety')), "
            "title TEXT NOT NULL, token TEXT NOT NULL UNIQUE)"
        )
        conn.execute("INSERT INTO users (id,name,role,title,token) "
                     "SELECT id,name,role,title,token FROM users_legacy")
        conn.execute("DROP TABLE users_legacy")
        if fk_was_on:
            conn.execute("PRAGMA foreign_keys=ON")

    existing_tokens = {r["token"] for r in conn.execute("SELECT token FROM users").fetchall()}
    has_program = conn.execute("SELECT COUNT(*) AS n FROM programs").fetchone()["n"] > 0
    for uid, name, role, title, token in HOTLINE_USERS:
        # 旧库迁移时补建热线账号；全新库由下方完整种子统一写入，避免唯一约束冲突
        if has_program and token not in existing_tokens:
            conn.execute(
                "INSERT INTO users (id,name,role,title,token) VALUES (?,?,?,?,?)",
                (uid, name, role, title, token),
            )


def init_db(path: str | None = None) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        if conn.execute("SELECT COUNT(*) AS n FROM programs").fetchone()["n"]:
            return
        with write_tx(conn):
            for uid, name, role, title, token in USERS:
                conn.execute(
                    "INSERT INTO users (id,name,role,title,token) VALUES (?,?,?,?,?)",
                    (uid, name, role, title, token),
                )
            conn.execute(
                "INSERT INTO programs (id,title,subtitle,air_date,hardpoint_label,hardpoint_sec,"
                "clock_sec,clock_running,clock_real_ms,state_version) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (PROGRAM_ID, "午间新闻直播", "12:00 档 · 整点前最后一轮编排", TZ_DATE,
                 "12:12 整点联播硬点", HARD_POINT_SEC, CLOCK_BASE_SEC, 0, 0, 0),
            )
            for s in SEGMENTS:
                conn.execute(
                    """INSERT INTO segments (id,program_id,seq,title,kind,owner_id,host_id,expected_sec,
                    duration_sec,min_sec,can_withdraw,must_play,compressible,baseline_start_sec,
                    baseline_end_sec,status,script_status,script_text,script_version,script_submitted_sec,
                    audio_ready,outline_status,outline_text,outline_points,outline_diff,outline_version)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (s["id"], PROGRAM_ID, s["seq"], s["title"], s["kind"], s["owner"], s["host"],
                     s["expected"], s["expected"], s["minimum"], s["withdraw"], s["must"],
                     s["compress"], s["bstart"], s["bend"], s["status"], s["sstatus"],
                     s["stext"], 1 if s["sstatus"] == "submitted" else 0,
                     CLOCK_BASE_SEC if s["status"] == "planned" else s["bend"] - 300,
                     s["aver"], s["ostatus"], s["otext"],
                     json.dumps(s.get("points", []), ensure_ascii=False),
                     json.dumps([], ensure_ascii=False),
                     1 if s["ostatus"] == "confirmed" else 0),
                )
                if s["sstatus"] == "submitted":
                    conn.execute(
                        "INSERT INTO script_versions (segment_id,version,author_id,content,submitted_at_sec,note)"
                        " VALUES (?,?,?,?,?,?)",
                        (s["id"], 1, s["owner"], s["stext"],
                         CLOCK_BASE_SEC if s["status"] == "planned" else s["bstart"], "初次提交"),
                    )
            for sid, (start, end) in ACTUALS.items():
                seg = next(x for x in SEGMENTS if x["id"] == sid)
                conn.execute(
                    """INSERT INTO facts (segment_id,plan_start_sec,plan_end_sec,actual_start_sec,
                    actual_end_sec,script_snapshot,script_version,outline_snapshot,outline_version,
                    started_by,stopped_by)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (sid, seg["bstart"], seg["bend"], start, end, seg["stext"], 1, seg["otext"],
                     1 if seg["ostatus"] == "confirmed" else 0, "dir-1", "dir-1"),
                )
            for todo_text, sid_, worker in [
                ("交班：12:12 联播后核对本期撤出稿件归档与晚间选题", None, "dir-1"),
                ("S09 主持提纲待确认，开播前需主持人确认三问提纲", "S09", "prod-1"),
                ("S10 稿件仍为草稿未提交，开播前需记者交稿", "S10", "prod-1"),
                ("S11 音源未就绪且可撤，若保留需记者标记音源就绪", "S11", "prod-1"),
            ]:
                conn.execute(
                    "INSERT INTO todos (text,segment_id,created_by,created_at_sec,status,auto)"
                    " VALUES (?,?,?,?,?,?)",
                    (todo_text, sid_, worker, CLOCK_BASE_SEC, "open",
                     0 if sid_ is None else 1),
                )
            events = [
                ("program", None, "12:00 午间新闻直播开播，硬点 12:12。"),
                ("overrun", "S05", "现场连线实际 09:20，比计划 09:00 多播 00:20，前序累计晚点 01:00。"),
                ("overrun", "S08", "午间人物采访实际 07:00，比计划 06:00 多播 01:00，当前累计晚点 02:00。"),
                ("clock", None, "节目时钟在 12:04:00 暂停，剩余 08:00 到硬点。可按需要恢复。"),
                ("note", None, "剩余内容预计合计 10:00（访谈 3:00、新闻 3:00、服务资讯 2:00、台号 2:00），已出现 02:00 截止差额。"),
            ]
            for type_, sid, msg in events:
                conn.execute(
                    "INSERT INTO events (at_sec,actor_id,actor_name,type,segment_id,message)"
                    " VALUES (?,?,?,?,?,?)",
                    (CLOCK_BASE_SEC, "prod-1", "沈婧", type_, sid, msg),
                )
    finally:
        conn.close()
