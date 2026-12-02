"""
Business Call Tracker - Safaricom line
--------------------------------------
Zero-dependency server (Python 3.9+ standard library only).

Calls get into the system three ways:
  1. Africa's Talking voice webhook  -> fully automatic, with call recordings
     (POST /webhook/africastalking)
  2. Android phone with the Safaricom SIM -> an automation app (MacroDroid/Tasker)
     posts each call after it ends  (POST /webhook/phone?key=...)
  3. CSV import of a phone call-log export or statement (dashboard "Import" button)

Run:   python server.py        then open http://localhost:8080
"""
import base64
import csv
import filecmp
import hmac
import io
import json
import mimetypes
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
# Where config.json and calls.db live. The desktop app points this at its AppData folder.
DATA_DIR = os.environ.get("CALLTRACKER_DATA", BASE)
os.makedirs(DATA_DIR, exist_ok=True)
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
DEFAULT_CONFIG = {
    "port": 8080,
    "business_number": "+254700000000",
    "webhook_key": "change-me-to-a-long-random-string",
    # Africa's Talking: which staff phone(s) incoming calls ring (comma separated)
    "forward_to": "+254700000001",
    "record_calls": True,
    # Played to callers before ringing staff (legal notice that calls are recorded)
    "greeting": "Thank you for calling. This call may be recorded for quality and record keeping.",
    "db_file": "calls.db",
    # Dashboard logins: {"username": "password"}. Leave empty only for local testing.
    "dashboard_users": {},
}


def load_config():
    if not os.path.exists(CONFIG_PATH):
        import secrets  # first run: generate a phone key and a dashboard password
        # no look-alike characters (0/O, 1/l/I), grouped so people can type them from the screen
        easy = "abcdefghjkmnpqrstuvwxyz23456789"
        make = lambda groups: "-".join("".join(secrets.choice(easy) for _ in range(4)) for _ in range(groups))
        first = {**DEFAULT_CONFIG, "webhook_key": make(6), "dashboard_users": {"admin": make(4)}}
        with open(CONFIG_PATH, "w") as f:
            json.dump(first, f, indent=2)
    with open(CONFIG_PATH) as f:
        cfg = {**DEFAULT_CONFIG, **json.load(f)}
    return cfg


CFG = load_config()
DB_PATH = os.path.join(DATA_DIR, CFG["db_file"])
REC_DIR = os.path.join(DATA_DIR, "recordings")  # uploaded call audio
os.makedirs(REC_DIR, exist_ok=True)
MAX_RECORDING = 200 * 1024 * 1024
for _ext, _type in {".m4a": "audio/mp4", ".aac": "audio/aac", ".amr": "audio/amr", ".3gp": "audio/3gpp",
                    ".ogg": "audio/ogg", ".opus": "audio/ogg", ".mp3": "audio/mpeg", ".wav": "audio/wav"}.items():
    mimetypes.add_type(_type, _ext)
DB_LOCK = threading.Lock()

CATEGORIES = ["Uncategorised", "Sales / Enquiry", "Customer Support", "Supplier",
              "Order", "Complaint", "Payment", "Internal", "Personal", "Spam"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id   TEXT UNIQUE,
    started_at    TEXT NOT NULL,           -- ISO local time
    direction     TEXT NOT NULL,           -- incoming | outgoing
    status        TEXT NOT NULL,           -- answered | missed | rejected | voicemail
    phone_number  TEXT NOT NULL,
    duration_sec  INTEGER DEFAULT 0,
    staff         TEXT DEFAULT '',
    recording_url TEXT DEFAULT '',
    source        TEXT DEFAULT 'manual',   -- africastalking | phone | import | manual
    category      TEXT DEFAULT 'Uncategorised',
    summary       TEXT DEFAULT '',
    notes         TEXT DEFAULT '',
    important     INTEGER DEFAULT 0,
    follow_up     TEXT DEFAULT '',         -- date (YYYY-MM-DD) or ''
    follow_up_done INTEGER DEFAULT 0,
    is_work       INTEGER DEFAULT 1,
    created_at    TEXT DEFAULT (datetime('now','localtime')),
    updated_at    TEXT DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_calls_started ON calls(started_at);
CREATE INDEX IF NOT EXISTS idx_calls_number  ON calls(phone_number);
-- calls deleted in the dashboard: the phone re-sends recent calls, so remember not to re-add them
CREATE TABLE IF NOT EXISTS deleted_calls (
    external_id  TEXT PRIMARY KEY,
    phone_number TEXT,
    started_at   TEXT
);
CREATE TABLE IF NOT EXISTS contacts (
    phone_number TEXT PRIMARY KEY,
    name         TEXT DEFAULT '',
    company      TEXT DEFAULT '',
    is_work      INTEGER DEFAULT 1
);
"""


def db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with DB_LOCK, db() as c:
        c.executescript(SCHEMA)


# ---------------------------------------------------------------- helpers
def normalize_number(raw):
    """Turn 0712..., 712..., 254712..., +254 712 ... into +254712...."""
    if not raw:
        return "Unknown"
    s = re.sub(r"[^\d+]", "", str(raw))
    if not s:
        return str(raw).strip() or "Unknown"
    if s.startswith("+"):
        return s
    if s.startswith("254") and len(s) == 12:
        return "+" + s
    if s.startswith("0") and len(s) == 10:
        return "+254" + s[1:]
    if len(s) == 9 and s[0] in "17":
        return "+254" + s
    return s


def parse_time(value):
    """Accept ISO strings, 'YYYY-MM-DD HH:MM[:SS]', d/m/Y, or epoch (s or ms)."""
    if value in (None, ""):
        return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    v = str(value).strip()
    if re.fullmatch(r"\d{10,13}", v):
        n = int(v)
        if n > 10**11:
            n //= 1000
        return datetime.fromtimestamp(n).strftime("%Y-%m-%dT%H:%M:%S")
    fmts = ["%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
            "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M",
            "%m/%d/%Y %I:%M %p", "%d/%m/%Y %I:%M %p", "%b %d, %Y %I:%M %p", "%Y-%m-%d"]
    v2 = v.replace("Z", "").split(".")[0].split("+")[0] if "T" in v else v
    for fmt in fmts:
        try:
            return datetime.strptime(v2, fmt).strftime("%Y-%m-%dT%H:%M:%S")
        except ValueError:
            pass
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def parse_duration(value):
    if value in (None, ""):
        return 0
    v = str(value).strip()
    if re.fullmatch(r"\d+(\.\d+)?", v):
        return int(float(v))
    parts = [int(p) for p in re.findall(r"\d+", v)]
    if ":" in v:  # hh:mm:ss or mm:ss
        total = 0
        for p in parts:
            total = total * 60 + p
        return total
    m = re.findall(r"(\d+)\s*([hms])", v.lower())
    return sum(int(n) * {"h": 3600, "m": 60, "s": 1}[u] for n, u in m)


def norm_direction(v):
    v = str(v or "").lower()
    if v.startswith("out") or v in ("2", "dialed", "dialled", "outbound"):
        return "outgoing"
    return "incoming"


def norm_status(v, duration):
    v = str(v or "").lower()
    if "miss" in v or v == "3":
        return "missed"
    if "reject" in v or "decline" in v or "block" in v or v in ("5", "6"):
        return "rejected"
    if "voice" in v or v == "4":
        return "voicemail"
    if v in ("answered", "completed", "1", "2", "incoming", "outgoing", "connected"):
        return "answered"
    return "answered" if duration > 0 else "missed"


def upsert_call(data):
    """Insert a call, or update it if external_id already exists. Returns id."""
    number = normalize_number(data.get("phone_number"))
    duration = parse_duration(data.get("duration_sec"))
    row = {
        "external_id": data.get("external_id") or None,
        "started_at": parse_time(data.get("started_at")),
        "direction": norm_direction(data.get("direction")),
        "status": data.get("status") if data.get("status") in
        ("answered", "missed", "rejected", "voicemail") else norm_status(data.get("status"), duration),
        "phone_number": number,
        "duration_sec": duration,
        "staff": data.get("staff", "") or "",
        "recording_url": data.get("recording_url", "") or "",
        "source": data.get("source", "manual"),
        "summary": data.get("summary", "") or "",
        "notes": data.get("notes", "") or "",
    }
    with DB_LOCK, db() as c:
        contact = c.execute("SELECT is_work FROM contacts WHERE phone_number=?", (number,)).fetchone()
        row["is_work"] = contact["is_work"] if contact else 1
        if row["external_id"]:
            existing = c.execute("SELECT id FROM calls WHERE external_id=?", (row["external_id"],)).fetchone()
            if existing:
                # Only overwrite telemetry fields; keep human edits (notes, category...)
                c.execute("""UPDATE calls SET duration_sec=MAX(duration_sec,?), status=?,
                             recording_url=CASE WHEN ?<>'' THEN ? ELSE recording_url END,
                             updated_at=datetime('now','localtime') WHERE id=?""",
                          (row["duration_sec"], row["status"], row["recording_url"],
                           row["recording_url"], existing["id"]))
                return existing["id"]
        cols = ",".join(row.keys())
        q = ",".join("?" * len(row))
        cur = c.execute(f"INSERT INTO calls ({cols}) VALUES ({q})", list(row.values()))
        return cur.lastrowid


CALL_SELECT = """SELECT calls.*, COALESCE(contacts.name,'') AS contact_name,
                 COALESCE(contacts.company,'') AS contact_company
                 FROM calls LEFT JOIN contacts ON contacts.phone_number = calls.phone_number"""


def build_filters(qs):
    where, args = [], []
    g = lambda k: (qs.get(k) or [""])[0].strip()
    if g("from"):
        where.append("calls.started_at >= ?"); args.append(g("from") + "T00:00:00")
    if g("to"):
        where.append("calls.started_at <= ?"); args.append(g("to") + "T23:59:59")
    if g("direction"):
        where.append("calls.direction = ?"); args.append(g("direction"))
    if g("status"):
        where.append("calls.status = ?"); args.append(g("status"))
    if g("category"):
        where.append("calls.category = ?"); args.append(g("category"))
    if g("important") == "1":
        where.append("calls.important = 1")
    if g("followup") == "1":
        where.append("calls.follow_up <> '' AND calls.follow_up_done = 0")
    if g("work") == "1":
        where.append("calls.is_work = 1")
    if g("recorded") == "1":
        where.append("calls.recording_url <> ''")
    if g("q"):
        like = f"%{g('q')}%"
        # "0712 345 678", "254712..." and "+254712..." all find the same number
        digits = re.sub(r"\D", "", g("q"))
        if len(digits) >= 4 and re.fullmatch(r"[\d\s+()-]+", g("q")):
            digits = re.sub(r"^(254|0)", "", digits) or digits
        num_like = f"%{digits}%" if len(digits) >= 4 else like
        where.append("""(calls.phone_number LIKE ? OR calls.notes LIKE ? OR calls.summary LIKE ?
                       OR calls.staff LIKE ? OR contacts.name LIKE ? OR contacts.company LIKE ?)""")
        args += [num_like] + [like] * 5
    return (" WHERE " + " AND ".join(where)) if where else "", args


def list_calls(qs):
    close_stale_calls()
    where, args = build_filters(qs)
    limit = min(int((qs.get("limit") or ["50"])[0]), 500)
    offset = int((qs.get("offset") or ["0"])[0])
    with DB_LOCK, db() as c:
        rows = c.execute(f"{CALL_SELECT}{where} ORDER BY calls.started_at DESC LIMIT ? OFFSET ?",
                         args + [limit, offset]).fetchall()
        total = c.execute(f"SELECT COUNT(*) FROM calls LEFT JOIN contacts ON contacts.phone_number=calls.phone_number{where}",
                          args).fetchone()[0]
    return {"total": total, "calls": [dict(r) for r in rows]}


def stats(qs):
    where, args = build_filters(qs)
    j = " LEFT JOIN contacts ON contacts.phone_number=calls.phone_number"
    with DB_LOCK, db() as c:
        s = c.execute(f"""SELECT COUNT(*) total,
            SUM(direction='incoming') incoming, SUM(direction='outgoing') outgoing,
            SUM(status='missed') missed, SUM(important=1) important,
            SUM(follow_up<>'' AND follow_up_done=0) followups,
            COALESCE(SUM(duration_sec),0) talk_sec,
            COUNT(DISTINCT calls.phone_number) callers
            FROM calls{j}{where}""", args).fetchone()
        top = c.execute(f"""SELECT calls.phone_number, COALESCE(contacts.name,'') name, COUNT(*) n
            FROM calls{j}{where} GROUP BY calls.phone_number ORDER BY n DESC LIMIT 5""", args).fetchall()
    return {**{k: (s[k] or 0) for k in s.keys()}, "top_callers": [dict(r) for r in top]}


EDITABLE = {"category", "summary", "notes", "important", "follow_up", "follow_up_done",
            "staff", "is_work", "status", "direction", "duration_sec", "started_at", "phone_number"}


def update_call(call_id, data):
    sets, args = [], []
    for k, v in data.items():
        if k in EDITABLE:
            if k == "phone_number":
                v = normalize_number(v)
            if k == "started_at":
                v = parse_time(v)
            sets.append(f"{k}=?"); args.append(v)
    with DB_LOCK, db() as c:
        if sets:
            c.execute(f"UPDATE calls SET {','.join(sets)}, updated_at=datetime('now','localtime') WHERE id=?",
                      args + [call_id])
        # contact name/company live on the contacts table so every call from that number shows it
        if "contact_name" in data or "contact_company" in data:
            num = c.execute("SELECT phone_number FROM calls WHERE id=?", (call_id,)).fetchone()
            if num:
                c.execute("""INSERT INTO contacts (phone_number,name,company) VALUES (?,?,?)
                    ON CONFLICT(phone_number) DO UPDATE SET
                    name=COALESCE(?,name), company=COALESCE(?,company)""",
                          (num[0], data.get("contact_name", ""), data.get("contact_company", ""),
                           data.get("contact_name"), data.get("contact_company")))
        row = c.execute(f"{CALL_SELECT} WHERE calls.id=?", (call_id,)).fetchone()
    return dict(row) if row else None


def import_csv(text):
    """Flexible importer: matches common column names from phone call-log exports."""
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    aliases = {
        "phone_number": ["number", "phone", "phone number", "phone_number", "msisdn", "caller",
                         "callernumber", "other party", "b-number", "called number", "contact number"],
        "started_at": ["date", "datetime", "date time", "time", "started_at", "start time", "call date", "timestamp"],
        "duration_sec": ["duration", "duration_sec", "duration (s)", "durationinseconds", "seconds", "call duration"],
        "direction": ["direction", "type", "call type", "calltype"],
        "status": ["status", "result", "outcome"],
        "contact_name": ["name", "contact", "contact name", "cached name"],
        "notes": ["notes", "note", "comment", "comments"],
    }
    if not reader.fieldnames:
        return 0
    lower = {f.lower().strip(): f for f in reader.fieldnames}
    pick = {}
    for key, names in aliases.items():
        for n in names:
            if n in lower:
                pick[key] = lower[n]; break
    count = 0
    for r in reader:
        get = lambda k: r.get(pick[k], "") if k in pick else ""
        if not get("phone_number"):
            continue
        typ = get("direction")
        status = get("status") or (typ if re.search(r"miss|reject|voice", typ, re.I) else "")
        num, when = normalize_number(get("phone_number")), parse_time(get("started_at"))
        ext = "import:" + "|".join([num, when])
        # skip calls the phone already reported live (same number within 3 minutes)
        t0 = datetime.strptime(when, "%Y-%m-%dT%H:%M:%S")
        with DB_LOCK, db() as c:
            dup = c.execute("""SELECT id FROM calls WHERE phone_number=? AND source<>'import'
                               AND started_at BETWEEN ? AND ?""",
                            (num, (t0 - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%S"),
                             (t0 + timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%S"))).fetchone()
        if dup:
            continue
        cid = upsert_call({
            "external_id": ext, "phone_number": get("phone_number"), "started_at": get("started_at"),
            "duration_sec": get("duration_sec"), "direction": typ, "status": status,
            "notes": get("notes"), "source": "import"})
        if get("contact_name"):
            with DB_LOCK, db() as c:
                c.execute("""INSERT INTO contacts(phone_number,name) VALUES(?,?)
                             ON CONFLICT(phone_number) DO UPDATE SET name=CASE WHEN name='' THEN excluded.name ELSE name END""",
                          (normalize_number(get("phone_number")), get("contact_name")))
        count += 1
    return count


def export_csv(qs):
    qs = {**qs, "limit": ["500000"], "offset": ["0"]}
    where, args = build_filters(qs)
    with DB_LOCK, db() as c:
        rows = c.execute(f"{CALL_SELECT}{where} ORDER BY calls.started_at DESC", args).fetchall()
    out = io.StringIO()
    cols = ["started_at", "direction", "status", "phone_number", "contact_name", "contact_company",
            "duration_sec", "category", "important", "summary", "notes", "follow_up", "follow_up_done",
            "staff", "recording_url", "source"]
    w = csv.writer(out)
    w.writerow(cols)
    for r in rows:
        w.writerow([r[c] for c in cols])
    return out.getvalue()


def save_contact_name(number, name):
    if not name or name.strip().startswith("{"):  # skip unfilled MacroDroid magic text
        return
    with DB_LOCK, db() as c:
        c.execute("""INSERT INTO contacts(phone_number,name) VALUES(?,?)
                     ON CONFLICT(phone_number) DO UPDATE SET name=CASE WHEN name='' THEN excluded.name ELSE name END""",
                  (number, name.strip()))


def phone_event(data):
    """Live events from an Android phone (MacroDroid). The phone can't report duration,
    so it sends 'start' when a call connects and 'end' when it hangs up; we time it here.
      event: start | end | missed      direction: incoming | outgoing
    """
    event = str(data.get("event", "")).lower()
    number = normalize_number(data.get("number") or data.get("phone_number"))
    direction = norm_direction(data.get("direction") or data.get("type"))
    staff = data.get("staff", "") or ""
    now = datetime.now()
    now_s = now.strftime("%Y-%m-%dT%H:%M:%S")
    save_contact_name(number, data.get("name", ""))

    with DB_LOCK, db() as c:
        # the most recent call with this number in the last 4h that is still "open"
        open_call = c.execute(
            """SELECT id, started_at FROM calls WHERE phone_number=? AND source='phone'
               AND status='in-progress' AND started_at >= ? ORDER BY started_at DESC LIMIT 1""",
            (number, (now - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%S"))).fetchone()
        recent = lambda secs: c.execute(
            "SELECT id FROM calls WHERE phone_number=? AND started_at >= ? ORDER BY started_at DESC LIMIT 1",
            (number, (now - timedelta(seconds=secs)).strftime("%Y-%m-%dT%H:%M:%S"))).fetchone()

        if event == "start":
            if open_call:  # duplicate start (e.g. call put on hold)
                return {"ok": True, "id": open_call["id"], "note": "already open"}
            contact = c.execute("SELECT is_work FROM contacts WHERE phone_number=?", (number,)).fetchone()
            cur = c.execute("""INSERT INTO calls (started_at,direction,status,phone_number,staff,source,is_work)
                               VALUES (?,?,'in-progress',?,?,'phone',?)""",
                            (now_s, direction, number, staff, contact["is_work"] if contact else 1))
            return {"ok": True, "id": cur.lastrowid}

        if event == "end":
            if open_call:
                started = datetime.strptime(open_call["started_at"], "%Y-%m-%dT%H:%M:%S")
                dur = max(0, int((now - started).total_seconds()))
                c.execute("""UPDATE calls SET status='answered', duration_sec=?,
                             updated_at=datetime('now','localtime') WHERE id=?""", (dur, open_call["id"]))
                return {"ok": True, "id": open_call["id"], "duration_sec": dur}
            # ended without ever connecting: rejected incoming, or a 'missed' event already logged it
            if recent(90):
                return {"ok": True, "note": "already logged"}
            cur = c.execute("""INSERT INTO calls (started_at,direction,status,phone_number,staff,source)
                               VALUES (?,?,?,?,?,'phone')""",
                            (now_s, direction, "rejected" if direction == "incoming" else "missed", number, staff))
            return {"ok": True, "id": cur.lastrowid}

        if event == "missed":
            if recent(90):  # the 'end' event got here first: correct it to missed
                c.execute("UPDATE calls SET status='missed' WHERE id=? AND duration_sec=0", (recent(90)["id"],))
                return {"ok": True, "note": "updated"}
            cur = c.execute("""INSERT INTO calls (started_at,direction,status,phone_number,staff,source)
                               VALUES (?,'incoming','missed',?,?,'phone')""", (now_s, number, staff))
            return {"ok": True, "id": cur.lastrowid}

    return {"ok": False, "error": "event must be start, end or missed"}


ANDROID_TYPES = {  # android.provider.CallLog.Calls.TYPE
    1: ("incoming", "answered"), 2: ("outgoing", "answered"), 3: ("incoming", "missed"),
    4: ("incoming", "voicemail"), 5: ("incoming", "rejected"), 6: ("incoming", "rejected"),
    7: ("incoming", "answered"),  # answered on another device
}


def android_batch(data):
    """Batch of entries read straight from the phone's call log by the Android app.
    Safe to resend: each entry has a stable id per device, so repeats update instead of duplicating."""
    device = str(data.get("device", "android"))[:64]
    staff = data.get("staff", "") or ""
    saved = 0
    for e in data.get("calls", []):
        number = normalize_number(e.get("number"))
        direction, status = ANDROID_TYPES.get(int(e.get("type", 1)), ("incoming", "answered"))
        duration = int(e.get("duration") or 0)
        if direction == "outgoing" and duration == 0:
            status = "missed"  # dialled but nobody picked up
        when = parse_time(e.get("date"))
        ext = f"android:{device}:{e.get('id')}"
        save_contact_name(number, e.get("name", ""))
        t0 = datetime.strptime(when, "%Y-%m-%dT%H:%M:%S")
        with DB_LOCK, db() as c:
            # deleted on purpose (any install of the app, same number and second): don't bring it back
            if c.execute("""SELECT 1 FROM deleted_calls WHERE external_id=?
                            OR (phone_number=? AND started_at=?)""", (ext, number, when)).fetchone():
                continue
            if c.execute("SELECT 1 FROM calls WHERE external_id=?", (ext,)).fetchone():
                c.execute("UPDATE calls SET duration_sec=?, status=? WHERE external_id=?", (duration, status, ext))
                saved += 1
                continue
            # same call sent before by an earlier install of the app (reinstalling gives a new device id)
            same = c.execute("""SELECT id FROM calls WHERE source='android' AND phone_number=? AND started_at=?
                                AND direction=?""", (number, when, direction)).fetchone()
            if same:
                c.execute("UPDATE calls SET external_id=?, duration_sec=?, status=? WHERE id=?",
                          (ext, duration, status, same["id"]))
                saved += 1
                continue
            # same call already reported another way (MacroDroid/CSV): upgrade it with exact data
            dup = c.execute("""SELECT id FROM calls WHERE phone_number=? AND (external_id IS NULL
                               OR external_id NOT LIKE 'android:%') AND started_at BETWEEN ? AND ?
                               ORDER BY ABS(strftime('%s',started_at) - strftime('%s',?)) LIMIT 1""",
                            (number, (t0 - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%S"),
                             (t0 + timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%S"), when)).fetchone()
            if dup:
                c.execute("""UPDATE calls SET external_id=?, started_at=?, duration_sec=?, status=?,
                             direction=?, source='android', updated_at=datetime('now','localtime') WHERE id=?""",
                          (ext, when, duration, status, direction, dup["id"]))
                saved += 1
                continue
            contact = c.execute("SELECT is_work FROM contacts WHERE phone_number=?", (number,)).fetchone()
            c.execute("""INSERT INTO calls (external_id,started_at,direction,status,phone_number,
                         duration_sec,staff,source,is_work) VALUES (?,?,?,?,?,?,?,'android',?)""",
                      (ext, when, direction, status, number, duration, staff, contact["is_work"] if contact else 1))
            saved += 1
    return {"ok": True, "saved": saved}


def close_stale_calls():
    """Calls left 'in-progress' for over 4h (phone lost signal before hang-up) -> answered, unknown length."""
    cutoff = (datetime.now() - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%S")
    with DB_LOCK, db() as c:
        c.execute("UPDATE calls SET status='answered' WHERE status='in-progress' AND started_at < ?", (cutoff,))


def africastalking_response(form):
    """Voice callback from Africa's Talking. Logs the call and returns call-control XML."""
    g = lambda k: (form.get(k) or [""])[0]
    session = g("sessionId")
    direction = "incoming" if g("direction").lower() == "inbound" else "outgoing"
    other = g("callerNumber") if direction == "incoming" else g("destinationNumber") or g("clientDialedNumber")
    active = g("isActive") == "1"
    duration = g("durationInSeconds") or g("dialDurationInSeconds") or "0"
    state = g("callSessionState") or g("status")
    status = "answered"
    if not active:
        if int(parse_duration(duration)) == 0 or "NotAnswered" in state or "NoAnswer" in g("dialStatus"):
            status = "missed"
    upsert_call({
        "external_id": "at:" + session if session else None,
        "phone_number": other, "direction": direction,
        "status": status, "duration_sec": duration,
        "recording_url": g("recordingUrl"), "staff": g("dialDestinationNumber"),
        "source": "africastalking"})
    if active and direction == "incoming":
        rec = "true" if CFG.get("record_calls") else "false"
        greet = CFG.get("greeting", "")
        say = f"<Say>{greet}</Say>" if greet else ""
        return ('<?xml version="1.0" encoding="UTF-8"?><Response>' + say +
                f'<Dial phoneNumbers="{CFG["forward_to"]}" record="{rec}" sequential="true"/>'
                '</Response>')
    return '<?xml version="1.0" encoding="UTF-8"?><Response/>'


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "CallTracker/1.0"

    def log_message(self, fmt, *args):
        print(f"[{datetime.now():%H:%M:%S}] {self.address_string()} {fmt % args}")

    def send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, default=str)
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n).decode("utf-8", errors="replace") if n else ""

    def json_body(self):
        raw = self.body()
        ctype = self.headers.get("Content-Type", "")
        if "json" in ctype or raw.strip().startswith("{"):
            try:
                return json.loads(raw or "{}")
            except json.JSONDecodeError:
                return {}
        return {k: v[0] for k, v in parse_qs(raw).items()}

    def key_ok(self, qs, data=None):
        key = (qs.get("key") or [""])[0] or (data or {}).get("key", "") or self.headers.get("X-Webhook-Key", "")
        return key == CFG["webhook_key"]

    def authed(self):
        """Dashboard + API need the password; /webhook/* use their own key instead."""
        if urlparse(self.path).path.startswith("/webhook/"):
            return True
        users = CFG.get("dashboard_users") or {}
        if not users:
            return True
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(h[6:]).decode().partition(":")
                if user in users and hmac.compare_digest(users[user], pw):
                    return True
            except Exception:
                pass
        self.send(401, {"error": "login required"},
                  extra={"WWW-Authenticate": 'Basic realm="Call Tracker", charset="UTF-8"'})
        return False

    def handle_one_request(self):
        # gate every method behind the login check
        try:
            self.raw_requestline = self.rfile.readline(65537)
            if not self.raw_requestline:
                self.close_connection = True
                return
            if not self.parse_request():
                return
            if not self.authed():
                return
            method = getattr(self, "do_" + self.command, None)
            if not method:
                return self.send_error(501)
            method()
            self.wfile.flush()
        except (TimeoutError, ConnectionError):
            self.close_connection = True

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            with open(os.path.join(BASE, "static", "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/calls":
            return self.send(200, list_calls(qs))
        if u.path == "/api/stats":
            return self.send(200, stats(qs))
        if u.path == "/api/setup":  # what to type into the phone app (dashboard login required)
            import socket
            ips = set()
            try:
                for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                    if not info[4][0].startswith("127."):
                        ips.add(info[4][0])
            except OSError:
                pass
            port = int(os.environ.get("PORT", CFG["port"]))
            return self.send(200, {"key": CFG["webhook_key"], "port": port,
                                   "addresses": [f"http://{ip}:{port}" for ip in sorted(ips)],
                                   "public_url": CFG.get("public_url", "")})
        if u.path == "/api/meta":
            return self.send(200, {"categories": CATEGORIES, "business_number": CFG["business_number"]})
        if u.path.startswith("/recordings/"):
            return self.serve_recording(u.path[len("/recordings/"):])
        if u.path == "/api/export.csv":
            return self.send(200, export_csv(qs), "text/csv",
                             {"Content-Disposition": f'attachment; filename="calls-{datetime.now():%Y%m%d}.csv"'})
        m = re.fullmatch(r"/api/calls/(\d+)", u.path)
        if m:
            with DB_LOCK, db() as c:
                r = c.execute(f"{CALL_SELECT} WHERE calls.id=?", (int(m.group(1)),)).fetchone()
                hist = []
                if r:
                    hist = [dict(h) for h in c.execute(
                        "SELECT id, started_at, direction, status, duration_sec, summary FROM calls "
                        "WHERE phone_number=? AND id<>? ORDER BY started_at DESC LIMIT 20",
                        (r["phone_number"], r["id"]))]
            return self.send(200, {**dict(r), "history": hist}) if r else self.send(404, {"error": "not found"})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if u.path == "/webhook/africastalking":
            form = parse_qs(self.body())
            return self.send(200, africastalking_response(form), "application/xml")
        if u.path == "/webhook/recording":
            return self.receive_recording(qs)
        if u.path == "/webhook/android":
            data = self.json_body()
            if not self.key_ok(qs, data):
                return self.send(403, {"error": "bad key"})
            return self.send(200, android_batch(data))
        if u.path == "/webhook/ping":  # lets the phone app test its settings
            return self.send(200 if self.key_ok(qs) else 403, {"ok": self.key_ok(qs)})
        if u.path == "/webhook/phone":
            data = self.json_body()
            if not self.key_ok(qs, data):
                return self.send(403, {"error": "bad key"})
            if data.get("event"):
                return self.send(200, phone_event(data))
            ext =data.get("id") or f"phone:{normalize_number(data.get('number'))}|{parse_time(data.get('timestamp') or data.get('date'))}"
            cid = upsert_call({
                "external_id": ext,
                "phone_number": data.get("number") or data.get("phone_number"),
                "started_at": data.get("timestamp") or data.get("date"),
                "duration_sec": data.get("duration"), "direction": data.get("direction") or data.get("type"),
                "status": data.get("status") or data.get("type"), "staff": data.get("staff", ""),
                "source": "phone"})
            if data.get("name"):
                with DB_LOCK, db() as c:
                    c.execute("""INSERT INTO contacts(phone_number,name) VALUES(?,?)
                                 ON CONFLICT(phone_number) DO UPDATE SET name=CASE WHEN name='' THEN excluded.name ELSE name END""",
                              (normalize_number(data.get("number") or data.get("phone_number")), data["name"]))
            return self.send(200, {"ok": True, "id": cid})
        if u.path == "/api/calls":
            data = self.json_body()
            cid = upsert_call({**data, "source": "manual"})
            return self.send(200, update_call(cid, data))
        if u.path == "/api/import":
            n = import_csv(self.body())
            return self.send(200, {"imported": n})
        self.send(404, {"error": "not found"})

    def do_PATCH(self):
        m = re.fullmatch(r"/api/calls/(\d+)", urlparse(self.path).path)
        if not m:
            return self.send(404, {"error": "not found"})
        row = update_call(int(m.group(1)), self.json_body())
        self.send(200 if row else 404, row or {"error": "not found"})

    def do_DELETE(self):
        m = re.fullmatch(r"/api/calls/(\d+)", urlparse(self.path).path)
        if not m:
            return self.send(404, {"error": "not found"})
        with DB_LOCK, db() as c:
            r = c.execute("SELECT recording_url, external_id, phone_number, started_at FROM calls WHERE id=?",
                          (int(m.group(1)),)).fetchone()
            if r and r["external_id"]:
                c.execute("INSERT OR IGNORE INTO deleted_calls VALUES (?,?,?)",
                          (r["external_id"], r["phone_number"], r["started_at"]))
            c.execute("DELETE FROM calls WHERE id=?", (int(m.group(1)),))
        if r and r[0].startswith("/recordings/"):
            try:
                os.remove(os.path.join(REC_DIR, os.path.basename(r[0])))
            except OSError:
                pass
        self.send(200, {"ok": True})

    # ------------------------------------------------------------ recordings
    def receive_recording(self, qs):
        """Phone uploads the audio file for a call it already synced (raw bytes in the body)."""
        g = lambda k: (qs.get(k) or [""])[0]
        n = int(self.headers.get("Content-Length") or 0)
        if not self.key_ok(qs):
            self.rfile.read(n)
            return self.send(403, {"error": "bad key"})
        if n <= 0 or n > MAX_RECORDING:
            self.rfile.read(min(n, MAX_RECORDING))
            self.close_connection = True
            return self.send(413, {"error": "empty or too large"})
        ext_id = f"android:{g('device')[:64]}:{g('id')}"
        with DB_LOCK, db() as c:
            row = c.execute("SELECT id, recording_url FROM calls WHERE external_id=?", (ext_id,)).fetchone()
        if not row:
            self.rfile.read(n)
            with DB_LOCK, db() as c:
                gone = c.execute("SELECT 1 FROM deleted_calls WHERE external_id=?", (ext_id,)).fetchone()
            if gone:  # 409 tells the phone to stop offering this recording
                return self.send(409, {"error": "call was deleted"})
            return self.send(404, {"error": "call not synced yet"})
        ext = re.sub(r"[^a-z0-9]", "", g("ext").lower())[:5] or "m4a"
        fname = f"call{row['id']}_{datetime.now():%Y%m%d%H%M%S}_{os.urandom(3).hex()}.{ext}"
        tmp = os.path.join(REC_DIR, fname + ".part")
        left = n
        with open(tmp, "wb") as f:
            while left:
                chunk = self.rfile.read(min(65536, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            os.remove(tmp)
            return self.send(400, {"error": "upload cut off"})
        # the same audio file must never end up on two different calls
        for other in os.listdir(REC_DIR):
            p = os.path.join(REC_DIR, other)
            if other.endswith(".part") or other.startswith(f"call{row['id']}_") or os.path.getsize(p) != n:
                continue
            if filecmp.cmp(p, tmp, shallow=False):
                os.remove(tmp)
                return self.send(409, {"error": "this recording already belongs to another call", "file": other})
        os.replace(tmp, os.path.join(REC_DIR, fname))
        old = row["recording_url"]
        with DB_LOCK, db() as c:
            c.execute("UPDATE calls SET recording_url=?, updated_at=datetime('now','localtime') WHERE id=?",
                      (f"/recordings/{fname}", row["id"]))
        if old.startswith("/recordings/") and os.path.basename(old) != fname:  # replaced an earlier upload
            try:
                os.remove(os.path.join(REC_DIR, os.path.basename(old)))
            except OSError:
                pass
        return self.send(200, {"ok": True, "call": row["id"], "file": fname})

    def serve_recording(self, name):
        """Plays a stored recording; supports Range so the player can seek."""
        path = os.path.join(REC_DIR, os.path.basename(name))
        if not os.path.isfile(path):
            return self.send(404, {"error": "not found"})
        size = os.path.getsize(path)
        ctype = mimetypes.guess_type(path)[0] or "audio/mpeg"
        start, end = 0, size - 1
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if "download" in urlparse(self.path).query:
            self.send_header("Content-Disposition", f'attachment; filename="{os.path.basename(path)}"')
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)


if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", CFG["port"]))
    print(f"Call Tracker running on http://localhost:{port}", flush=True)
    print(f"  Phone webhook:  POST /webhook/phone?key={CFG['webhook_key']}")
    print("  Africa's Talking callback: POST /webhook/africastalking")
    import socket

    class DualStackServer(ThreadingHTTPServer):
        address_family = socket.AF_INET6

        def server_bind(self):
            try:  # accept IPv4 and IPv6 so "localhost" is fast on Windows
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except OSError:
                pass
            super().server_bind()

    try:
        httpd = DualStackServer(("::", port), Handler)
    except OSError:
        httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    httpd.serve_forever()
