"""SQLite 存储层：快照、缺口任务、内容草稿、发布记录、归因、成本台账。"""
import sqlite3
import json
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "geo.db"


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _migrate(conn):
    """向前兼容：为旧库补齐新增列（M1 库无 citations/domain_cited）。"""
    cur = conn.execute("PRAGMA table_info(snapshots)")
    cols = {r[1] for r in cur.fetchall()}
    for col, ctype in [("citations", "TEXT"), ("domain_cited", "REAL"),
                       ("entity_accuracy", "REAL")]:
        if col not in cols:
            conn.execute(f"ALTER TABLE snapshots ADD COLUMN {col} {ctype}")
    # content_drafts 的 source 列（M2 记录软文来源：real/mock）
    cur2 = conn.execute("PRAGMA table_info(content_drafts)")
    cols2 = {r[1] for r in cur2.fetchall()}
    if "source" not in cols2:
        conn.execute("ALTER TABLE content_drafts ADD COLUMN source TEXT DEFAULT 'mock'")
    # competitor_compare 的 platform 列（区分竞品识别来自哪个采集源，避免 Mock 污染真实判断）
    cur3 = conn.execute("PRAGMA table_info(competitor_compare)")
    cols3 = {r[1] for r in cur3.fetchall()}
    if cols3 and "platform" not in cols3:
        conn.execute("ALTER TABLE competitor_compare ADD COLUMN platform TEXT")


def init_db():
    conn = get_conn()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            round_idx INTEGER,
            platform TEXT,
            term TEXT,
            term_type TEXT,
            answer TEXT,
            citations TEXT,
            mention REAL,
            rank INTEGER,
            sentiment TEXT,
            completeness REAL,
            cta REAL,
            domain_cited REAL,
            entity_accuracy REAL,
            total REAL,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS gaps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            term TEXT,
            platform TEXT,
            trigger TEXT,
            status TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS content_drafts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            term TEXT,
            platform TEXT,
            kind TEXT,
            content TEXT,
            compliance_status TEXT,
            compliance_issues TEXT,
            status TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS publish_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            term TEXT,
            platform TEXT,
            url TEXT,
            domain TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS attribution (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            term TEXT,
            platform TEXT,
            published_url TEXT,
            cited_back INTEGER,
            round_idx INTEGER,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS cost_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item TEXT,
            amount REAL,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS competitor_compare (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            round_idx INTEGER,
            platform TEXT,
            query TEXT,
            brand TEXT,
            brand_type TEXT,
            mentioned INTEGER,
            rank INTEGER,
            share REAL,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS geo_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rules TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            gap_id INTEGER,
            platform TEXT,
            term TEXT,
            scene TEXT,
            acceptance TEXT,
            status TEXT DEFAULT 'open',
            baseline_total REAL,
            created_at TEXT,
            last_verified_round INTEGER,
            verified_at TEXT
        );
        CREATE TABLE IF NOT EXISTS content_variants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            draft_id INTEGER,
            term TEXT,
            platform TEXT,
            platform_label TEXT,
            content TEXT,
            char_count INTEGER,
            compliance_status TEXT,
            compliance_issues TEXT,
            source TEXT,
            llm_status TEXT,
            schema_path TEXT,
            status TEXT DEFAULT 'pending',
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS publish_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            draft_id INTEGER,
            variant_id INTEGER,
            term TEXT,
            platform TEXT,
            platform_label TEXT,
            status TEXT DEFAULT 'queued',
            target_url TEXT,
            published_at TEXT,
            note TEXT,
            created_at TEXT
        );
        """
    )
    _migrate(conn)
    conn.commit()
    conn.close()


def insert_snapshot(s):
    conn = get_conn()
    conn.execute(
        """INSERT INTO snapshots
           (round_idx,platform,term,term_type,answer,citations,mention,rank,sentiment,
            completeness,cta,domain_cited,entity_accuracy,total,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (s.round_idx, s.platform, s.term, s.term_type, s.answer, s.citations,
         s.mention, s.rank, s.sentiment, s.completeness, s.cta,
         s.domain_cited, getattr(s, "entity_accuracy", 0.0),
         s.total, s.created_at),
    )
    conn.commit()
    conn.close()


def latest_round():
    conn = get_conn()
    row = conn.execute("SELECT MAX(round_idx) AS m FROM snapshots").fetchone()
    conn.close()
    return row["m"] or 0


def get_snapshots(term=None, platform=None, limit=50, exclude_platform=None):
    conn = get_conn()
    q = "SELECT * FROM snapshots"
    clauses, params = [], []
    if term:
        clauses.append("term=?"); params.append(term)
    if platform:
        clauses.append("platform=?"); params.append(platform)
    if exclude_platform:
        clauses.append("platform<>?"); params.append(exclude_platform)
    if clauses:
        q += " WHERE " + " AND ".join(clauses)
    q += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(q, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_term_history(term, platform=None):
    conn = get_conn()
    q = "SELECT round_idx, platform, total, mention, rank, sentiment, domain_cited FROM snapshots WHERE term=?"
    p = [term]
    if platform:
        q += " AND platform=?"; p.append(platform)
    q += " ORDER BY round_idx"
    rows = conn.execute(q, p).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def insert_gap(term, platform, trigger, status="pending", created_at=""):
    conn = get_conn()
    conn.execute(
        "INSERT INTO gaps (term,platform,trigger,status,created_at) VALUES (?,?,?,?,?)",
        (term, platform, trigger, status, created_at),
    )
    conn.commit()
    conn.close()


def list_gaps(status=None):
    conn = get_conn()
    q = "SELECT * FROM gaps"
    p = []
    if status:
        q += " WHERE status=?"; p.append(status)
    q += " ORDER BY id DESC"
    rows = conn.execute(q, p).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_gap_status(gid, status):
    conn = get_conn()
    conn.execute("UPDATE gaps SET status=? WHERE id=?", (status, gid))
    conn.commit()
    conn.close()


# ---- 内容草稿 ----
def insert_content_draft(d):
    conn = get_conn()
    cur = conn.execute(
        """INSERT INTO content_drafts
           (term,platform,kind,content,compliance_status,compliance_issues,source,status,created_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (d.term, d.platform, d.kind, d.content, d.compliance_status,
         d.compliance_issues, getattr(d, "source", "mock"), d.status, d.created_at),
    )
    conn.commit()
    gid = cur.lastrowid
    conn.close()
    return gid


def list_content_drafts(status=None):
    conn = get_conn()
    q = "SELECT * FROM content_drafts"
    p = []
    if status:
        q += " WHERE status=?"; p.append(status)
    q += " ORDER BY id DESC"
    rows = conn.execute(q, p).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_content_draft_status(did, status):
    conn = get_conn()
    conn.execute("UPDATE content_drafts SET status=? WHERE id=?", (status, did))
    conn.commit()
    conn.close()


def update_content_draft_content(did, content, compliance_status=None, compliance_issues=None):
    """就地更新草稿正文与合规结果（用于清洗 AI 声明后回写，不改 status）。"""
    conn = get_conn()
    if compliance_status is None:
        conn.execute("UPDATE content_drafts SET content=? WHERE id=?", (content, did))
    else:
        conn.execute(
            "UPDATE content_drafts SET content=?, compliance_status=?, compliance_issues=? WHERE id=?",
            (content, compliance_status, compliance_issues or "[]", did))
    conn.commit()
    conn.close()


# ---- 发布记录 ----
def insert_publish_log(term, platform, url, domain, created_at=""):
    conn = get_conn()
    conn.execute(
        "INSERT INTO publish_log (term,platform,url,domain,created_at) VALUES (?,?,?,?,?)",
        (term, platform, url, domain, created_at),
    )
    conn.commit()
    conn.close()


def list_publish_logs(term=None):
    conn = get_conn()
    q = "SELECT * FROM publish_log"
    p = []
    if term:
        q += " WHERE term=?"; p.append(term)
    q += " ORDER BY id DESC"
    rows = conn.execute(q, p).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ---- 闭环归因 ----
def insert_attribution(term, platform, published_url, cited_back, round_idx, created_at=""):
    conn = get_conn()
    conn.execute(
        """INSERT INTO attribution (term,platform,published_url,cited_back,round_idx,created_at)
           VALUES (?,?,?,?,?,?)""",
        (term, platform, published_url, cited_back, round_idx, created_at),
    )
    conn.commit()
    conn.close()


def get_attribution():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM attribution ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ---- 竞品同屏对比 ----
def insert_competitor_compare(rows: list):
    conn = get_conn()
    for r in rows:
        conn.execute(
            """INSERT INTO competitor_compare
               (round_idx,platform,query,brand,brand_type,mentioned,rank,share,created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (r["round_idx"], r.get("platform"), r["query"], r["brand"], r["brand_type"],
             r["mentioned"], r["rank"], r["share"], r["created_at"]),
        )
    conn.commit()
    conn.close()


def get_competitor_compare(round_idx: int = None, exclude_platform: str = None):
    conn = get_conn()
    q = "SELECT * FROM competitor_compare"
    clauses, p = [], []
    if round_idx is not None:
        clauses.append("round_idx=?"); p.append(round_idx)
    if exclude_platform:
        clauses.append("(platform IS NULL OR platform<>?)"); p.append(exclude_platform)
    if clauses:
        q += " WHERE " + " AND ".join(clauses)
    q += " ORDER BY id DESC"
    rows = conn.execute(q, p).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_competitor_rounds():
    """返回有竞品对比数据的期次列表（升序），用于趋势。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT DISTINCT round_idx FROM competitor_compare ORDER BY round_idx"
    ).fetchall()
    conn.close()
    return [r["round_idx"] for r in rows]


# ---- GEO 动态规则（AutoGEO 式内容偏好规则）----
def save_geo_rules(rules: list):
    """写入最新一组 GEO 规则（保留历史，load 取最新）。"""
    conn = get_conn()
    conn.execute(
        "INSERT INTO geo_rules (rules, created_at) VALUES (?, ?)",
        (json.dumps(rules, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()
    conn.close()


def load_geo_rules():
    """读取最新一组 GEO 规则列表；无则返回空。"""
    conn = get_conn()
    row = conn.execute(
        "SELECT rules FROM geo_rules ORDER BY id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    if not row:
        return []
    try:
        return json.loads(row["rules"])
    except Exception:
        return []


# ---- 缺口工单 + 复采验收闭环（借鉴 GeoLook）----
def save_ticket(gap_id, platform, term, scene, acceptance, baseline_total):
    conn = get_conn()
    conn.execute(
        "INSERT INTO tickets (gap_id, platform, term, scene, acceptance, status, "
        "baseline_total, created_at) VALUES (?, ?, ?, ?, ?, 'open', ?, ?)",
        (gap_id, platform, term, scene, acceptance, baseline_total,
         datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()
    conn.close()


def load_tickets(status=None):
    conn = get_conn()
    if status:
        rows = conn.execute(
            "SELECT * FROM tickets WHERE status=? ORDER BY id DESC", (status,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM tickets ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def close_ticket(tid):
    conn = get_conn()
    conn.execute(
        "UPDATE tickets SET status='closed', verified_at=? WHERE id=?",
        (datetime.now().isoformat(timespec="seconds"), tid),
    )
    conn.commit()
    conn.close()


def verify_tickets(round_idx):
    """下轮复采后，逐 open 工单比对最新快照与基线，达标则 close。返回 (closed, open)。"""
    conn = get_conn()
    open_tickets = conn.execute(
        "SELECT * FROM tickets WHERE status='open'"
    ).fetchall()
    closed, still_open = 0, 0
    for t in open_tickets:
        t = dict(t)
        row = conn.execute(
            "SELECT total FROM snapshots WHERE round_idx=? AND platform=? AND term=? "
            "ORDER BY id DESC LIMIT 1",
            (round_idx, t["platform"], t["term"]),
        ).fetchone()
        if not row:
            still_open += 1
            continue
        cur = row["total"]
        base = t["baseline_total"] or 0
        # 验收：相对基线提升 >=5 分，或已达 60 分（强源金指标阈值）
        if cur - base >= 5 or cur >= 60:
            conn.execute(
                "UPDATE tickets SET status='closed', last_verified_round=?, "
                "verified_at=? WHERE id=?",
                (round_idx, datetime.now().isoformat(timespec="seconds"), t["id"]),
            )
            closed += 1
        else:
            still_open += 1
    conn.commit()
    conn.close()
    return closed, still_open


# ============================================================
# 多平台改写稿（content_variants）：一篇主稿 → 多个平台适配版本
# ============================================================
def insert_content_variant(v: dict) -> int:
    """写入一条平台改写稿（v 为 dict，缺失字段取默认值）。返回新行 id。"""
    conn = get_conn()
    cur = conn.execute(
        """INSERT INTO content_variants
           (draft_id,term,platform,platform_label,content,char_count,
            compliance_status,compliance_issues,source,llm_status,schema_path,
            status,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (v.get("draft_id"), v.get("term"), v.get("platform"), v.get("platform_label"),
         v.get("content"), v.get("char_count"), v.get("compliance_status"),
         v.get("compliance_issues"), v.get("source"), v.get("llm_status"),
         v.get("schema_path", "") or "", v.get("status", "pending"),
         v.get("created_at", "")),
    )
    conn.commit()
    vid = cur.lastrowid
    conn.close()
    return vid


def list_content_variants(term=None, platform=None, status=None, source=None,
                          draft_id=None, limit=None):
    """按条件查询平台改写稿（默认按 term、平台顺序返回）。"""
    conn = get_conn()
    q = "SELECT * FROM content_variants"
    clauses, params = [], []
    if term:
        clauses.append("term=?"); params.append(term)
    if platform:
        clauses.append("platform=?"); params.append(platform)
    if status:
        clauses.append("status=?"); params.append(status)
    if source:
        clauses.append("source=?"); params.append(source)
    if draft_id is not None:
        clauses.append("draft_id=?"); params.append(draft_id)
    if clauses:
        q += " WHERE " + " AND ".join(clauses)
    q += " ORDER BY term, id"
    if limit:
        q += f" LIMIT {int(limit)}"
    rows = conn.execute(q, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_content_variant_status(vid, status):
    conn = get_conn()
    conn.execute("UPDATE content_variants SET status=? WHERE id=?", (status, vid))
    conn.commit()
    conn.close()


def delete_content_variants(term=None, platform=None, status=None):
    """删除平台改写稿（用于 --force 重生成前清理）。返回删除行数。"""
    conn = get_conn()
    q = "DELETE FROM content_variants"
    clauses, params = [], []
    if term:
        clauses.append("term=?"); params.append(term)
    if platform:
        clauses.append("platform=?"); params.append(platform)
    if status:
        clauses.append("status=?"); params.append(status)
    if clauses:
        q += " WHERE " + " AND ".join(clauses)
    n = conn.execute(q, params).rowcount
    conn.commit()
    conn.close()
    return n


# ============================================================
# 待发布队列（publish_queue）：审核通过 ≠ 已发布
# ============================================================
# 设计要点：本系统不内置任何平台发布能力（无平台 API 调用、无 RPA）。
# 「审核通过」只把稿子推进本队列；只有运营在平台侧真实发布、并把真实文章
# 链接回填后，才写入 publish_log 并参与「发布 -> 被引用」闭环归因。
# 这样 publish_log / attribution 里始终只有真实链接，不会污染指标基线。
def enqueue_publish(term, platform, platform_label="", draft_id=None,
                    variant_id=None, note="", created_at=""):
    """把已审核通过的稿子推进待发布队列。返回队列 id。"""
    conn = get_conn()
    cur = conn.execute(
        """INSERT INTO publish_queue
           (draft_id,variant_id,term,platform,platform_label,status,note,created_at)
           VALUES (?,?,?,?,?,'queued',?,?)""",
        (draft_id, variant_id, term, platform, platform_label, note, created_at),
    )
    conn.commit()
    qid = cur.lastrowid
    conn.close()
    return qid


def list_publish_queue(status=None, term=None):
    """查询待发布队列；status 为 None 时返回全部。"""
    conn = get_conn()
    q = "SELECT * FROM publish_queue"
    clauses, params = [], []
    if status:
        clauses.append("status=?"); params.append(status)
    if term:
        clauses.append("term=?"); params.append(term)
    if clauses:
        q += " WHERE " + " AND ".join(clauses)
    q += " ORDER BY id DESC"
    rows = conn.execute(q, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_queue_item(qid):
    conn = get_conn()
    row = conn.execute("SELECT * FROM publish_queue WHERE id=?", (qid,)).fetchone()
    conn.close()
    return dict(row) if row else None


def mark_queue_published(qid, url, domain="", published_at="", note=""):
    """回填真实文章链接：队列标记 published，并写入 publish_log（真实发布记录）。

    这是唯一会写 publish_log 的用户侧入口 —— 必须在平台侧真实发布之后调用。
    """
    conn = get_conn()
    conn.execute(
        "UPDATE publish_queue SET status='published', target_url=?, published_at=?, "
        "note=COALESCE(?,note) WHERE id=?",
        (url, published_at, note or None, qid),
    )
    conn.commit()
    item = conn.execute("SELECT * FROM publish_queue WHERE id=?", (qid,)).fetchone()
    conn.close()
    if not item:
        return None
    item = dict(item)
    if not domain:
        domain = url.split("//")[-1].split("/")[0] if "//" in url else ""
    insert_publish_log(
        f"{item['term']}@{item.get('platform_label') or item['platform']}",
        item["platform"], url, domain, created_at=published_at or "",
    )
    return item


def update_queue_status(qid, status, note=""):
    """更新队列状态（skip/failed 等），不写 publish_log。"""
    conn = get_conn()
    conn.execute(
        "UPDATE publish_queue SET status=?, note=COALESCE(?,note) WHERE id=?",
        (status, note or None, qid),
    )
    conn.commit()
    conn.close()


def clear_publish_logs(ids=None):
    """清理发布记录（默认全清）。仅用于纠错/重置归因基线。返回删除行数。"""
    conn = get_conn()
    if ids:
        marks = ",".join("?" for _ in ids)
        n = conn.execute(f"DELETE FROM publish_log WHERE id IN ({marks})", list(ids)).rowcount
    else:
        n = conn.execute("DELETE FROM publish_log").rowcount
    conn.execute("DELETE FROM attribution")
    conn.commit()
    conn.close()
    return n
