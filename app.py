from __future__ import annotations
import os, sqlite3, calendar as calendar_module, json
from pathlib import Path
from datetime import datetime, date, time, timedelta
from flask import Flask, render_template, jsonify, request, redirect, url_for, session, flash
from apscheduler.schedulers.background import BackgroundScheduler

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("DB_PATH", BASE_DIR / "data" / "ministranci.db"))
SECRET_KEY = os.getenv("SECRET_KEY", "change-this-development-secret")
ADMIN_PIN = os.getenv("ADMIN_PIN", "")
POINTS_PER_ATTENDANCE = int(os.getenv("POINTS_PER_ATTENDANCE", "5"))
GENERATE_DAYS = 90

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=os.getenv('HTTPS_ENABLED','0') == '1')
scheduler = BackgroundScheduler(daemon=True)

def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con

def has_column(con, table, column):
    return column in [r["name"] for r in con.execute(f"PRAGMA table_info({table})")]



def init_people_module():
    """Create/ensure the v6 people, group, rank and card structures."""
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS groups_v6 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT,
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
        );
        CREATE TABLE IF NOT EXISTS ministrant_group_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ministrant_id INTEGER NOT NULL REFERENCES ministrants(id),
            group_id INTEGER NOT NULL REFERENCES groups_v6(id),
            valid_from TEXT NOT NULL,
            valid_to TEXT,
            source TEXT NOT NULL DEFAULT 'admin'
        );
        CREATE TABLE IF NOT EXISTS ranks_v6 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
        );
        CREATE TABLE IF NOT EXISTS ministrant_rank_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ministrant_id INTEGER NOT NULL REFERENCES ministrants(id),
            rank_id INTEGER NOT NULL REFERENCES ranks_v6(id),
            valid_from TEXT NOT NULL,
            valid_to TEXT,
            source TEXT NOT NULL DEFAULT 'admin'
        );
        CREATE TABLE IF NOT EXISTS cards_v6 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT NOT NULL UNIQUE,
            label TEXT,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK(status IN ('active','blocked','lost','retired')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS card_assignments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            card_id INTEGER NOT NULL REFERENCES cards_v6(id),
            ministrant_id INTEGER NOT NULL REFERENCES ministrants(id),
            valid_from TEXT NOT NULL,
            valid_to TEXT,
            source TEXT NOT NULL DEFAULT 'admin',
            note TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_card_one_current_assignment
        ON card_assignments(card_id) WHERE valid_to IS NULL;
        """)
        # Bring any legacy group names into the normalized group table.
        names = con.execute("""
            SELECT DISTINCT TRIM(COALESCE(group_name,'')) FROM ministrants
            WHERE TRIM(COALESCE(group_name,'')) <> ''
        """).fetchall()
        for row in names:
            con.execute("INSERT OR IGNORE INTO groups_v6(name) VALUES(?)", (row[0],))
        # Backfill missing current group memberships only; never rewrite history.
        for person in con.execute("SELECT id,group_name,created_at FROM ministrants").fetchall():
            group_name = (person["group_name"] or "").strip()
            if not group_name:
                continue
            group = con.execute("SELECT id FROM groups_v6 WHERE name=?", (group_name,)).fetchone()
            active_link = con.execute("""
                SELECT 1 FROM ministrant_group_history
                WHERE ministrant_id=? AND valid_to IS NULL
            """, (person["id"],)).fetchone()
            if group and not active_link:
                con.execute("""
                    INSERT INTO ministrant_group_history
                    (ministrant_id,group_id,valid_from,source)
                    VALUES(?,?,?,'legacy_backfill')
                """, (person["id"], group["id"], (person["created_at"] or date.today().isoformat())[:10]))
        # Import legacy UID cards if not already represented.
        for person in con.execute("SELECT id,uid,created_at FROM ministrants").fetchall():
            uid = (person["uid"] or "").strip().upper()
            if not uid:
                continue
            con.execute("INSERT OR IGNORE INTO cards_v6(uid) VALUES(?)", (uid,))
            card = con.execute("SELECT id FROM cards_v6 WHERE uid=?", (uid,)).fetchone()
            assigned = con.execute("""
                SELECT 1 FROM card_assignments
                WHERE card_id=? AND valid_to IS NULL
            """, (card["id"],)).fetchone()
            if not assigned:
                con.execute("""
                    INSERT INTO card_assignments(card_id,ministrant_id,valid_from,source)
                    VALUES(?,?,?,'legacy_backfill')
                """, (card["id"],person["id"],(person["created_at"] or date.today().isoformat())[:10]))

def current_group(con, ministrant_id):
    return con.execute("""
        SELECT g.id,g.name FROM ministrant_group_history h
        JOIN groups_v6 g ON g.id=h.group_id
        WHERE h.ministrant_id=? AND h.valid_to IS NULL
        ORDER BY h.id DESC LIMIT 1
    """, (ministrant_id,)).fetchone()

def current_rank(con, ministrant_id):
    return con.execute("""
        SELECT r.id,r.name FROM ministrant_rank_history h
        JOIN ranks_v6 r ON r.id=h.rank_id
        WHERE h.ministrant_id=? AND h.valid_to IS NULL
        ORDER BY h.id DESC LIMIT 1
    """, (ministrant_id,)).fetchone()



def init_points_module():
    """Add configurable event types, point policies, seasons and append-only ledger."""
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS seasons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            starts_on TEXT NOT NULL,
            ends_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'planned' CHECK(status IN ('planned','active','closed')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK(ends_on >= starts_on)
        );
        CREATE TABLE IF NOT EXISTS event_types (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            category TEXT NOT NULL DEFAULT 'other',
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
        );
        CREATE TABLE IF NOT EXISTS points_policies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            points INTEGER NOT NULL CHECK(points >= 0),
            valid_from TEXT NOT NULL,
            valid_to TEXT,
            event_type_id INTEGER NOT NULL REFERENCES event_types(id),
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
        );
        CREATE TABLE IF NOT EXISTS points_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ministrant_id INTEGER NOT NULL REFERENCES ministrants(id),
            season_id INTEGER REFERENCES seasons(id),
            event_id INTEGER,
            legacy_attendance_id INTEGER UNIQUE,
            points_delta INTEGER NOT NULL,
            reason_code TEXT NOT NULL,
            description TEXT,
            source TEXT NOT NULL,
            created_at TEXT NOT NULL,
            created_by_user_id INTEGER,
            group_id_at_award INTEGER REFERENCES groups_v6(id),
            reverses_entry_id INTEGER REFERENCES points_ledger(id)
        );
        CREATE TABLE IF NOT EXISTS points_adjustment_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attendance_id INTEGER NOT NULL UNIQUE,
            ledger_id INTEGER NOT NULL UNIQUE REFERENCES points_ledger(id)
        );
        """)
        for table, col, definition in [
            ('services','event_type_id','INTEGER REFERENCES event_types(id)'),
            ('services','points_override','INTEGER'),
            ('recurring_rules','event_type_id','INTEGER REFERENCES event_types(id)'),
        ]:
            if table in [r['name'] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'") ] and not has_column(con,table,col):
                con.execute(f'ALTER TABLE {table} ADD COLUMN {col} {definition}')
        defaults = [
            ('Msza niedzielna','liturgia',5),
            ('Msza w tygodniu','liturgia',3),
            ('Zbiórka ministrancka','formacja',4),
            ('Nabożeństwo','modlitwa',4),
            ('Różaniec','modlitwa',3),
            ('Droga krzyżowa','modlitwa',4),
            ('Rekolekcje','formacja',10),
            ('Uroczystość','liturgia',8),
            ('Wyjazd','integracja',12),
            ('Pomoc przy parafii','służba',5),
        ]
        for name, category, pts in defaults:
            con.execute('INSERT OR IGNORE INTO event_types(name,category) VALUES(?,?)',(name,category))
            et=con.execute('SELECT id FROM event_types WHERE name=?',(name,)).fetchone()['id']
            if not con.execute('SELECT 1 FROM points_policies WHERE event_type_id=? AND active=1',(et,)).fetchone():
                con.execute('INSERT INTO points_policies(name,points,valid_from,event_type_id) VALUES(?,?,?,?)',
                            (f'Stawka podstawowa: {name}',pts,'2000-01-01',et))
        # Preserve legacy point values for all already-created services as fixed overrides.
        if has_column(con,'services','points_override'):
            con.execute('UPDATE services SET points_override=points WHERE points_override IS NULL AND event_type_id IS NULL')
        # Assign a reasonable event category to recurring rules and generated services.
        lit=con.execute("SELECT id FROM event_types WHERE name='Msza niedzielna'").fetchone()['id']
        con.execute('UPDATE recurring_rules SET event_type_id=? WHERE event_type_id IS NULL',(lit,))
        con.execute("UPDATE services SET event_type_id=? WHERE event_type_id IS NULL AND (lower(title) LIKE '%msz%' OR lower(title) LIKE '%liturg%')",(lit,))
        # Ensure the ledger can safely record one award for each attendance.
        con.execute('CREATE UNIQUE INDEX IF NOT EXISTS ux_points_ledger_attendance ON points_ledger(legacy_attendance_id) WHERE legacy_attendance_id IS NOT NULL')
        # Keep all service IDs represented in events_v6 because points_ledger.event_id
        # references that table in databases migrated by the v5->v6 converter.
        for service_row in con.execute("SELECT id FROM services").fetchall():
            mirror_service_event(con,service_row['id'])
        # Backfill any attendance rows not yet represented in the ledger. Existing migrated
        # ledger entries are detected by legacy_attendance_id and are never duplicated.
        missing = con.execute("""SELECT a.id,a.ministrant_id,a.service_id,a.scanned_at,a.points,
                s.starts_at,m.group_name FROM attendance a
                JOIN services s ON s.id=a.service_id
                JOIN ministrants m ON m.id=a.ministrant_id
                LEFT JOIN points_ledger l ON l.legacy_attendance_id=a.id
                WHERE l.id IS NULL ORDER BY a.id""").fetchall()
        for a in missing:
            grp=current_group(con,a['ministrant_id'])
            season=active_season_for_date(con,a['starts_at'][:10])
            con.execute("""INSERT INTO points_ledger
                (ministrant_id,season_id,event_id,legacy_attendance_id,points_delta,
                 reason_code,description,source,created_at,group_id_at_award)
                VALUES(?,?,?,?,?,'legacy_attendance','Import obecności bez wpisu w rejestrze punktów',?,?,?)""",
                (a['ministrant_id'],season['id'] if season else None,a['service_id'],a['id'],
                 a['points'],'migration_backfill',a['scanned_at'],grp['id'] if grp else None))


def mirror_service_event(con, service_id):
    """Keep the normalized events_v6 parent row in sync with legacy services.

    The migrated points ledger references events_v6; this mirror preserves that
    foreign-key relationship for events created by the running v6 application.
    """
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events_v6'").fetchone():
        return
    row=con.execute("SELECT * FROM services WHERE id=?",(service_id,)).fetchone()
    if not row: return
    con.execute("""INSERT OR IGNORE INTO events_v6
        (id,title,starts_at,window_before,window_after,points_default,status,source,
         legacy_service_id,legacy_rule_id,legacy_slot_id)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (row['id'],row['title'],row['starts_at'],row['window_before'],row['window_after'],
         row['points'],'cancelled' if row['cancelled'] else ('scheduled' if row['active'] else 'completed'),
         row['source'] or 'v6',row['id'],row['rule_id'],row['slot_id']))


def active_season_for_date(con, date_text):
    return con.execute("""SELECT id FROM seasons
        WHERE status IN ('active','planned') AND starts_on<=? AND ends_on>=?
        ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, starts_on DESC LIMIT 1""",
        (date_text,date_text)).fetchone()


def points_for_service(con, service):
    if service['points_override'] is not None:
        return int(service['points_override'])
    if service['event_type_id']:
        row=con.execute("""SELECT points FROM points_policies
            WHERE event_type_id=? AND active=1 AND valid_from<=?
              AND (valid_to IS NULL OR valid_to>=?)
            ORDER BY valid_from DESC,id DESC LIMIT 1""",
            (service['event_type_id'],service['starts_at'][:10],service['starts_at'][:10])).fetchone()
        if row: return int(row['points'])
    return int(service['points'])


def add_attendance_points(con, attendance_id, ministrant_id, service, points, scanned_at):
    # A historical snapshot prevents later group changes from rewriting group rankings.
    grp=current_group(con,ministrant_id)
    season=active_season_for_date(con,service['starts_at'][:10])
    cur=con.execute("""INSERT INTO points_ledger
        (ministrant_id,season_id,event_id,legacy_attendance_id,points_delta,
         reason_code,description,source,created_at,group_id_at_award)
        VALUES(?,?,?,?,?,'attendance','Obecność na wydarzeniu','nfc',?,?)""",
        (ministrant_id,season['id'] if season else None,service['id'],attendance_id,
         points,scanned_at,grp['id'] if grp else None))
    return cur.lastrowid


def init_attendance_module():
    """Separate attendance status from points; absence/excused do not award points."""
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS service_attendance_status (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            service_id INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
            ministrant_id INTEGER NOT NULL REFERENCES ministrants(id),
            status TEXT NOT NULL CHECK(status IN ('present','absent','excused')),
            source TEXT NOT NULL DEFAULT 'admin',
            note TEXT,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(service_id, ministrant_id)
        );
        CREATE INDEX IF NOT EXISTS ix_attendance_status_service
            ON service_attendance_status(service_id,status);
        CREATE INDEX IF NOT EXISTS ix_attendance_status_person
            ON service_attendance_status(ministrant_id,status);
        """)
        # Existing attendance records are authoritative and are backfilled as present.
        con.execute("""
            INSERT OR IGNORE INTO service_attendance_status
                (service_id,ministrant_id,status,source,updated_at)
            SELECT service_id,ministrant_id,'present','legacy_backfill',scanned_at
            FROM attendance
        """)

def set_attendance_status(con, service, ministrant_id, status, note=""):
    """Set event attendance. Only 'present' creates a real attendance and awards points."""
    if status not in ("present","absent","excused"):
        raise ValueError("Nieprawidłowy status obecności.")
    existing = con.execute(
        "SELECT * FROM attendance WHERE service_id=? AND ministrant_id=?",
        (service["id"], ministrant_id)
    ).fetchone()
    if status in ("absent","excused") and existing:
        raise ValueError("Ta osoba ma już zarejestrowaną obecność. Nie można oznaczyć jej jako nieobecnej.")
    if status == "present" and not existing:
        pts = points_for_service(con, service)
        stamp = datetime.now().isoformat(timespec="seconds")
        cur = con.execute(
            "INSERT INTO attendance(ministrant_id,service_id,scanned_at,points) VALUES(?,?,?,?)",
            (ministrant_id,service["id"],stamp,pts)
        )
        add_attendance_points(con,cur.lastrowid,ministrant_id,service,pts,stamp)
    con.execute("""
        INSERT INTO service_attendance_status
            (service_id,ministrant_id,status,source,note,updated_at)
        VALUES(?,?,?,'admin',?,?)
        ON CONFLICT(service_id,ministrant_id) DO UPDATE SET
            status=excluded.status,source='admin',note=excluded.note,
            updated_at=excluded.updated_at
    """,(service["id"],ministrant_id,status,note,datetime.now().isoformat(timespec="seconds")))

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS ministrants (
            id INTEGER PRIMARY KEY AUTOINCREMENT, first_name TEXT NOT NULL,
            last_name TEXT NOT NULL, uid TEXT NOT NULL UNIQUE,
            group_name TEXT DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS services (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            starts_at TEXT NOT NULL, window_before INTEGER NOT NULL DEFAULT 45,
            window_after INTEGER NOT NULL DEFAULT 15, points INTEGER NOT NULL DEFAULT 5,
            active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ministrant_id INTEGER NOT NULL REFERENCES ministrants(id),
            service_id INTEGER NOT NULL REFERENCES services(id),
            scanned_at TEXT NOT NULL, points INTEGER NOT NULL,
            UNIQUE(ministrant_id, service_id)
        );
        CREATE TABLE IF NOT EXISTS recurring_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            start_date TEXT NOT NULL, end_date TEXT NOT NULL,
            weekdays TEXT NOT NULL, window_before INTEGER NOT NULL DEFAULT 45,
            window_after INTEGER NOT NULL DEFAULT 15, points INTEGER NOT NULL DEFAULT 5,
            active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS recurring_slots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rule_id INTEGER NOT NULL REFERENCES recurring_rules(id),
            slot_title TEXT NOT NULL, starts_time TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS service_exceptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rule_id INTEGER NOT NULL REFERENCES recurring_rules(id),
            service_date TEXT NOT NULL, slot_id INTEGER,
            kind TEXT NOT NULL, UNIQUE(rule_id, service_date, slot_id)
        );
        CREATE TABLE IF NOT EXISTS kiosk_state (
            id INTEGER PRIMARY KEY CHECK(id=1),
            selected_service_id INTEGER REFERENCES services(id),
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        INSERT OR IGNORE INTO kiosk_state(id,selected_service_id) VALUES(1,NULL);
        CREATE TABLE IF NOT EXISTS kiosk_scan_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            service_id INTEGER,
            result_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """)
        # Safe, additive migration: existing services and attendance are retained.
        for col, definition in [
            ("source", "TEXT NOT NULL DEFAULT 'manual'"),
            ("rule_id", "INTEGER"),
            ("slot_id", "INTEGER"),
            ("cancelled", "INTEGER NOT NULL DEFAULT 0")
        ]:
            if not has_column(con, "services", col):
                con.execute(f"ALTER TABLE services ADD COLUMN {col} {definition}")
        if con.execute("SELECT COUNT(*) FROM ministrants").fetchone()[0] == 0:
            con.executemany("INSERT INTO ministrants(first_name,last_name,uid,group_name) VALUES(?,?,?,?)", [
                ("Jan","Kowalski","04A1B2C3","Ministrant"),
                ("Piotr","Nowak","04D4E5F6","Lektor"),
                ("Adam","Wiśniewski","0499AABB","Ministrant")])
        if con.execute("SELECT COUNT(*) FROM services").fetchone()[0] == 0:
            today = date.today()
            days = (6-today.weekday()) % 7
            if days == 0 and datetime.now().time() > time(10,30): days = 7
            starts = datetime.combine(today+timedelta(days=days), time(10,30))
            con.execute("INSERT INTO services(title,starts_at,window_before,window_after,points) VALUES(?,?,?,?,?)",
                        ("Msza święta", starts.isoformat(timespec="minutes"),45,15,POINTS_PER_ATTENDANCE))
    init_people_module()
    init_points_module()
    generate_upcoming_services()

def generate_upcoming_services():
    """Materialize recurring rules through the next 90 days; never recreate cancelled/exception dates."""
    today = date.today()
    horizon = today + timedelta(days=GENERATE_DAYS)
    with db() as con:
        rules = con.execute("SELECT * FROM recurring_rules WHERE active=1").fetchall()
        for rule in rules:
            start = max(today, date.fromisoformat(rule["start_date"]))
            end = min(horizon, date.fromisoformat(rule["end_date"]))
            if end < start: continue
            weekdays = {int(x) for x in rule["weekdays"].split(",") if x.strip().isdigit()}
            slots = con.execute("SELECT * FROM recurring_slots WHERE rule_id=? AND active=1", (rule["id"],)).fetchall()
            day = start
            while day <= end:
                if day.weekday() in weekdays:
                    for slot in slots:
                        exception = con.execute(
                            "SELECT kind FROM service_exceptions WHERE rule_id=? AND service_date=? AND slot_id=?",
                            (rule["id"], day.isoformat(), slot["id"])).fetchone()
                        if exception and exception["kind"] == "cancel": continue
                        starts = datetime.combine(day, time.fromisoformat(slot["starts_time"]))
                        exists = con.execute("SELECT id FROM services WHERE rule_id=? AND slot_id=? AND starts_at=?",
                                             (rule["id"],slot["id"],starts.isoformat(timespec="minutes"))).fetchone()
                        if not exists:
                            con.execute("""INSERT INTO services(title,starts_at,window_before,window_after,points,
                                         source,rule_id,slot_id,event_type_id) VALUES(?,?,?,?,?,'recurring',?,?,?)""",
                                        (slot["slot_title"], starts.isoformat(timespec="minutes"),
                                         rule["window_before"],rule["window_after"],rule["points"],
                                         rule["id"],slot["id"],rule["event_type_id"]))
                            new_id=con.execute("SELECT last_insert_rowid()").fetchone()[0]
                            mirror_service_event(con,new_id)
                day += timedelta(days=1)

def current_service():
    now = datetime.now()
    with db() as con:
        rows = con.execute("SELECT * FROM services WHERE active=1 AND cancelled=0 ORDER BY starts_at").fetchall()
    for row in rows:
        start = datetime.fromisoformat(row["starts_at"])
        if start-timedelta(minutes=row["window_before"]) <= now <= start+timedelta(minutes=row["window_after"]):
            return row
    return None

def open_services():
    """Return every service whose NFC attendance window is open now."""
    now = datetime.now()
    with db() as con:
        rows = con.execute("SELECT * FROM services WHERE active=1 AND COALESCE(cancelled,0)=0 ORDER BY starts_at").fetchall()
    result = []
    for row in rows:
        start = datetime.fromisoformat(row["starts_at"])
        if start-timedelta(minutes=row["window_before"]) <= now <= start+timedelta(minutes=row["window_after"]):
            result.append(row)
    return result

def scan_uid(uid, service_id=None):
    uid = "".join(ch for ch in (uid or "").upper().strip() if ch.isalnum())
    if not uid: return {"ok":False,"message":"Nie podano UID karty."},400
    if service_id is None:
        service = current_service()
    else:
        service = next((row for row in open_services() if int(row["id"]) == int(service_id)), None)
    if service is None: return {"ok":False,"message":"To wydarzenie nie jest teraz dostępne do rejestracji. Wybierz wydarzenie ponownie."},200
    with db() as con:
        person = con.execute("""
            SELECT DISTINCT m.* FROM ministrants m
            LEFT JOIN card_assignments ca ON ca.ministrant_id=m.id AND ca.valid_to IS NULL
            LEFT JOIN cards_v6 c ON c.id=ca.card_id
            WHERE m.active=1 AND (
                (UPPER(m.uid)=? AND NOT EXISTS
                    (SELECT 1 FROM cards_v6 known WHERE UPPER(known.uid)=?))
                OR (UPPER(c.uid)=? AND c.status='active')
            )
            ORDER BY CASE WHEN UPPER(c.uid)=? THEN 0 ELSE 1 END
            LIMIT 1
        """,(uid,uid,uid,uid)).fetchone()
        if person is None: return {"ok":False,"message":"Nieznana karta. Zgłoś się do administratora."},200
        try:
            pts=points_for_service(con,service)
            scanned=datetime.now().isoformat(timespec="seconds")
            cur=con.execute("INSERT INTO attendance(ministrant_id,service_id,scanned_at,points) VALUES(?,?,?,?)",
                            (person["id"],service["id"],scanned,pts))
            add_attendance_points(con,cur.lastrowid,person["id"],service,pts,scanned)
            con.execute("""INSERT INTO service_attendance_status
                (service_id,ministrant_id,status,source,updated_at)
                VALUES(?,?,'present','nfc',?)
                ON CONFLICT(service_id,ministrant_id) DO UPDATE SET
                    status='present',source='nfc',note=NULL,updated_at=excluded.updated_at""",
                (service["id"],person["id"],scanned))
        except sqlite3.IntegrityError:
            return {"ok":False,"duplicate":True,"message":f'{person["first_name"]} {person["last_name"]} — obecność już zaliczona.'},200
    return {"ok":True,"name":f'{person["first_name"]} {person["last_name"]}',
            "points":pts,"message":f'Witaj, {person["first_name"]}! Obecność zaliczona: +{pts} pkt.'},200

@app.get("/")
def index():
    # Publiczny ekran kiosku — celowo bez admin_required().
    return render_template("index.html")

@app.get("/api/events/open")
def api_open_events():
    events = []
    for row in open_services():
        start = datetime.fromisoformat(row["starts_at"])
        events.append({"id": row["id"], "title": row["title"],
                       "starts_at": row["starts_at"],
                       "time": start.strftime("%H:%M"),
                       "date": start.strftime("%d.%m.%Y"),
                       "window_before": row["window_before"],
                       "window_after": row["window_after"]})
    return jsonify({"events": events})

@app.get("/api/status")
def api_status():
    service=current_service()
    with db() as con:
        total=con.execute("SELECT COUNT(*) FROM ministrants WHERE active=1").fetchone()[0]
        recent=con.execute("""SELECT m.first_name,m.last_name,a.scanned_at,a.points
            FROM attendance a JOIN ministrants m ON m.id=a.ministrant_id ORDER BY a.id DESC LIMIT 8""").fetchall()
        points=con.execute("SELECT COALESCE(SUM(points_delta),0) FROM points_ledger").fetchone()[0]
    return jsonify({"open":service is not None,"service":dict(service) if service else None,
                    "active_ministrants":total,"total_points":points,"recent":[dict(r) for r in recent]})

@app.post("/api/scan")
def api_scan():
    payload=request.get_json(silent=True) or request.form
    result,status=scan_uid(payload.get("uid",""), payload.get("service_id"))
    return jsonify(result),status

@app.post("/api/kiosk/select")
def api_kiosk_select():
    payload=request.get_json(silent=True) or request.form
    service_id=payload.get("service_id")
    if service_id in (None, ""):
        with db() as con:
            con.execute("UPDATE kiosk_state SET selected_service_id=NULL,updated_at=? WHERE id=1",
                        (datetime.now().isoformat(timespec="seconds"),))
        return jsonify({"ok":True,"service_id":None})
    service=next((row for row in open_services() if str(row["id"]) == str(service_id)),None)
    if service is None:
        return jsonify({"ok":False,"message":"Wybrane wydarzenie nie jest już dostępne."}),409
    with db() as con:
        con.execute("UPDATE kiosk_state SET selected_service_id=?,updated_at=? WHERE id=1",
                    (service["id"],datetime.now().isoformat(timespec="seconds")))
    return jsonify({"ok":True,"service_id":service["id"]})

@app.get("/api/kiosk/selection")
def api_kiosk_selection():
    with db() as con:
        row=con.execute("SELECT selected_service_id FROM kiosk_state WHERE id=1").fetchone()
    service_id=row["selected_service_id"] if row else None
    service=next((row for row in open_services() if row["id"] == service_id),None) if service_id else None
    return jsonify({"service_id":service["id"] if service else None,
                    "title":service["title"] if service else None})

@app.post("/api/reader/scan")
def api_reader_scan():
    """Endpoint for the local RC522 bridge; it uses the kiosk's selected event."""
    payload=request.get_json(silent=True) or request.form
    with db() as con:
        row=con.execute("SELECT selected_service_id FROM kiosk_state WHERE id=1").fetchone()
    service_id=row["selected_service_id"] if row else None
    if service_id is None:
        result,status={"ok":False,"message":"Najpierw wybierz wydarzenie na ekranie kiosku."},200
    else:
        result,status=scan_uid(payload.get("uid",""),service_id)
    with db() as con:
        con.execute("INSERT INTO kiosk_scan_log(service_id,result_json,created_at) VALUES(?,?,?)",
                    (service_id,json.dumps(result,ensure_ascii=False),datetime.now().isoformat(timespec="seconds")))
    return jsonify(result),status

@app.get("/api/kiosk/last-scan")
def api_kiosk_last_scan():
    try: after=int(request.args.get("after","0"))
    except ValueError: after=0
    with db() as con:
        row=con.execute("SELECT id,result_json,created_at FROM kiosk_scan_log WHERE id>? ORDER BY id DESC LIMIT 1",(after,)).fetchone()
    if not row: return jsonify({"scan":None})
    return jsonify({"scan":{"id":row["id"],"result":json.loads(row["result_json"]),"created_at":row["created_at"]}})

@app.get("/admin/login")
def admin_login():
    return redirect("/v6/login")

@app.post("/admin/login")
def admin_login_post():
    # Compatibility route: authentication is now handled by the v6 account system.
    return redirect("/v6/login")

@app.get("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("index"))

def admin_required():
    if not session.get("admin"): return redirect(url_for("admin_login"))
    return None

@app.get("/admin")
def admin():
    guard=admin_required()
    if guard: return guard
    generate_upcoming_services()
    with db() as con:
        people=con.execute("""SELECT m.*,
            COALESCE((SELECT SUM(l.points_delta) FROM points_ledger l WHERE l.ministrant_id=m.id),0) points,
            (SELECT COUNT(*) FROM attendance a WHERE a.ministrant_id=m.id) attendances
            FROM ministrants m ORDER BY m.last_name,m.first_name""").fetchall()
        services=con.execute("""SELECT s.*,r.title AS rule_title FROM services s
            LEFT JOIN recurring_rules r ON r.id=s.rule_id
            ORDER BY s.starts_at DESC LIMIT 250""").fetchall()
        rules=con.execute("SELECT * FROM recurring_rules ORDER BY id DESC").fetchall()
        event_types=con.execute("SELECT * FROM event_types WHERE active=1 ORDER BY name").fetchall()
        slots=con.execute("SELECT * FROM recurring_slots ORDER BY rule_id,id").fetchall()
    return render_template("admin.html",people=people,services=services,rules=rules,slots=slots,event_types=event_types)

@app.get("/admin/calendar")
def admin_calendar():
    guard=admin_required()
    if guard: return guard
    generate_upcoming_services()
    raw=request.args.get("month", date.today().strftime("%Y-%m"))
    try:
        year, month = map(int, raw.split("-"))
        if month < 1 or month > 12: raise ValueError()
        first=date(year,month,1)
    except Exception:
        first=date.today().replace(day=1)
        year,month=first.year,first.month
    cal=calendar_module.Calendar(firstweekday=0)
    weeks=cal.monthdayscalendar(year,month)
    month_start=first.isoformat()
    month_end=date(year,month,calendar_module.monthrange(year,month)[1]).isoformat()
    with db() as con:
        rows=con.execute("""SELECT s.*, COUNT(a.id) AS attendance_count
            FROM services s LEFT JOIN attendance a ON a.service_id=s.id
            WHERE substr(s.starts_at,1,10) BETWEEN ? AND ?
            GROUP BY s.id ORDER BY s.starts_at""",(month_start,month_end)).fetchall()
    by_day={}
    for row in rows:
        key=date.fromisoformat(row["starts_at"][:10]).day
        by_day.setdefault(key,[]).append(dict(row))
    prev=(first-timedelta(days=1)).replace(day=1)
    next_month=(first.replace(day=28)+timedelta(days=4)).replace(day=1)
    return render_template("calendar.html", weeks=weeks, by_day=by_day, year=year, month=month,
        month_label=f"{['','stycznia','lutego','marca','kwietnia','maja','czerwca','lipca','sierpnia','września','października','listopada','grudnia'][month]} {year}",
        prev_month=prev.strftime("%Y-%m"), next_month=next_month.strftime("%Y-%m"),
        weekday_names=["Pon","Wt","Śr","Czw","Pt","Sob","Niedz"],
        month_services=rows)

@app.post("/admin/ministrant")
def add_ministrant():
    guard=admin_required()
    if guard: return guard
    first=request.form.get("first_name","").strip(); last=request.form.get("last_name","").strip()
    uid=request.form.get("uid","").strip().upper(); group=request.form.get("group_name","").strip()
    if not first or not last or not uid: flash("Imię, nazwisko i UID są wymagane.")
    else:
        try:
            with db() as con: con.execute("INSERT INTO ministrants(first_name,last_name,uid,group_name) VALUES(?,?,?,?)",(first,last,uid,group))
            flash("Dodano ministranta.")
        except sqlite3.IntegrityError: flash("Taki UID jest już przypisany.")
    return redirect(url_for("admin"))

@app.post("/admin/service")
def add_service():
    guard=admin_required()
    if guard: return guard
    try:
        title=request.form.get("title","Msza święta").strip() or "Msza święta"
        starts=request.form.get("starts_at","").strip()
        datetime.fromisoformat(starts)
        before=max(0,int(request.form.get("window_before",45))); after=max(0,int(request.form.get("window_after",15)))
        points=max(0,int(request.form.get("points",5)))
        event_type_id=int(request.form.get("event_type_id") or 0) or None
        override_raw=request.form.get("points_override","").strip()
        override=max(0,int(override_raw)) if override_raw else None
        with db() as con:
            if event_type_id:
                probe={"event_type_id":event_type_id,"points_override":override,"starts_at":starts,"points":points}
                effective=points_for_service(con,probe)
            else: effective=points
            cur=con.execute("INSERT INTO services(title,starts_at,window_before,window_after,points,source,event_type_id,points_override) VALUES(?,?,?,?,?,'manual',?,?)",
                        (title,starts,before,after,effective,event_type_id,override))
            mirror_service_event(con,cur.lastrowid)
        flash("Dodano pojedynczy termin.")
    except Exception: flash("Sprawdź datę i wartości liczbowe.")
    target=request.form.get("return_to", "")
    return redirect(target if target.startswith("/admin/calendar") else url_for("admin"))

@app.post("/admin/recurring")
def add_recurring():
    guard=admin_required()
    if guard: return guard
    try:
        title=request.form.get("rule_title","Harmonogram").strip() or "Harmonogram"
        start=date.fromisoformat(request.form["start_date"])
        end=date.fromisoformat(request.form["end_date"])
        weekdays=sorted({int(x) for x in request.form.getlist("weekdays")})
        if end < start or not weekdays or any(x<0 or x>6 for x in weekdays):
            raise ValueError()
        before=max(0,int(request.form.get("window_before",45)))
        after=max(0,int(request.form.get("window_after",15)))
        points=max(0,int(request.form.get("points",5)))
        event_type_id=int(request.form.get("event_type_id") or 0) or None
        slots=[]
        for i in range(1,6):
            t=request.form.get(f"time_{i}","").strip()
            if not t: continue
            time.fromisoformat(t)
            slot_title=request.form.get(f"title_{i}","").strip() or f"{title} {t}"
            slots.append((slot_title,t))
        if not slots: raise ValueError()
        with db() as con:
            cur=con.execute("""INSERT INTO recurring_rules(title,start_date,end_date,weekdays,window_before,window_after,points,event_type_id)
                VALUES(?,?,?,?,?,?,?,?)""",(title,start.isoformat(),end.isoformat(),",".join(map(str,weekdays)),before,after,points,event_type_id))
            rid=cur.lastrowid
            con.executemany("INSERT INTO recurring_slots(rule_id,slot_title,starts_time) VALUES(?,?,?)",
                            [(rid,n,t) for n,t in slots])
        generate_upcoming_services()
        flash(f"Utworzono harmonogram i wygenerowano terminy na najbliższe {GENERATE_DAYS} dni.")
    except Exception:
        flash("Sprawdź zakres dat, dni tygodnia i maksymalnie 5 poprawnych godzin.")
    return redirect(url_for("admin"))

@app.post("/admin/service/<int:service_id>/cancel")
def cancel_service(service_id):
    guard=admin_required()
    if guard: return guard
    with db() as con:
        row=con.execute("SELECT * FROM services WHERE id=?",(service_id,)).fetchone()
        if row:
            con.execute("UPDATE services SET active=0,cancelled=1 WHERE id=?",(service_id,))
            if row["rule_id"] is not None:
                con.execute("""INSERT OR IGNORE INTO service_exceptions(rule_id,service_date,slot_id,kind)
                    VALUES(?,?,?,'cancel')""",(row["rule_id"],row["starts_at"][:10],row["slot_id"]))
            flash("Termin anulowano. Historia obecności i punktów została zachowana.")
    target=request.form.get("return_to", "")
    return redirect(target if target.startswith("/admin/calendar") else url_for("admin"))

@app.post("/admin/slot/<int:slot_id>/stop")
def stop_slot(slot_id):
    guard=admin_required()
    if guard: return guard
    with db() as con:
        slot=con.execute("SELECT * FROM recurring_slots WHERE id=?",(slot_id,)).fetchone()
        if slot:
            con.execute("UPDATE recurring_slots SET active=0 WHERE id=?",(slot_id,))
            con.execute("""UPDATE services SET active=0,cancelled=1 WHERE slot_id=? AND starts_at>=?""",
                        (slot_id,datetime.now().isoformat(timespec="minutes")))
            flash("Zatrzymano generowanie tego terminu. Historia pozostaje w bazie.")
    return redirect(url_for("admin"))

@app.post("/admin/rule/<int:rule_id>/stop")
def stop_rule(rule_id):
    guard=admin_required()
    if guard: return guard
    with db() as con:
        con.execute("UPDATE recurring_rules SET active=0 WHERE id=?",(rule_id,))
        con.execute("""UPDATE services SET active=0,cancelled=1 WHERE rule_id=? AND starts_at>=?""",
                    (rule_id,datetime.now().isoformat(timespec="minutes")))
    flash("Zatrzymano cały harmonogram. Historia obecności została zachowana.")
    return redirect(url_for("admin"))



@app.get("/admin/people")
def admin_people():
    guard=admin_required()
    if guard: return guard
    with db() as con:
        people = con.execute("""
            SELECT m.*,
                (SELECT g.name FROM ministrant_group_history h
                 JOIN groups_v6 g ON g.id=h.group_id
                 WHERE h.ministrant_id=m.id AND h.valid_to IS NULL
                 ORDER BY h.id DESC LIMIT 1) AS current_group,
                (SELECT r.name FROM ministrant_rank_history h
                 JOIN ranks_v6 r ON r.id=h.rank_id
                 WHERE h.ministrant_id=m.id AND h.valid_to IS NULL
                 ORDER BY h.id DESC LIMIT 1) AS current_rank,
                (SELECT COUNT(*) FROM card_assignments ca
                 JOIN cards_v6 c ON c.id=ca.card_id
                 WHERE ca.ministrant_id=m.id AND ca.valid_to IS NULL AND c.status='active') AS card_count
            FROM ministrants m ORDER BY m.last_name,m.first_name
        """).fetchall()
        groups=con.execute("SELECT * FROM groups_v6 WHERE active=1 ORDER BY name").fetchall()
        ranks=con.execute("SELECT * FROM ranks_v6 WHERE active=1 ORDER BY sort_order,name").fetchall()
        cards=con.execute("""
            SELECT c.*, ca.ministrant_id, m.first_name, m.last_name
            FROM cards_v6 c LEFT JOIN card_assignments ca
              ON ca.card_id=c.id AND ca.valid_to IS NULL
            LEFT JOIN ministrants m ON m.id=ca.ministrant_id
            ORDER BY c.uid
        """).fetchall()
    return render_template("people.html", people=people, groups=groups, ranks=ranks, cards=cards)

@app.post("/admin/people")
def add_person_v6():
    guard=admin_required()
    if guard: return guard
    first=request.form.get("first_name","").strip()
    last=request.form.get("last_name","").strip()
    joined=request.form.get("joined_on","").strip() or date.today().isoformat()
    group_id=request.form.get("group_id","").strip()
    rank_id=request.form.get("rank_id","").strip()
    uid=request.form.get("uid","").strip().upper()
    if not first or not last:
        flash("Imię i nazwisko są wymagane.")
        return redirect(url_for("admin_people"))
    try:
        with db() as con:
            # UID optional in v6. The legacy column is kept for scanner compatibility.
            legacy_uid=uid or f"NOUID-{datetime.now().strftime('%Y%m%d%H%M%S%f')}"
            cur=con.execute("""
                INSERT INTO ministrants(first_name,last_name,uid,group_name,active,created_at)
                VALUES(?,?,?,'',1,?)
            """,(first,last,legacy_uid,joined))
            mid=cur.lastrowid
            if group_id:
                group=con.execute("SELECT id,name FROM groups_v6 WHERE id=? AND active=1",(int(group_id),)).fetchone()
                if group:
                    con.execute("""INSERT INTO ministrant_group_history
                        (ministrant_id,group_id,valid_from,source) VALUES(?,?,?,'admin')""",
                        (mid,group["id"],joined))
                    con.execute("UPDATE ministrants SET group_name=? WHERE id=?",(group["name"],mid))
            if rank_id:
                rank=con.execute("SELECT id FROM ranks_v6 WHERE id=? AND active=1",(int(rank_id),)).fetchone()
                if rank:
                    con.execute("""INSERT INTO ministrant_rank_history
                        (ministrant_id,rank_id,valid_from,source) VALUES(?,?,?,'admin')""",
                        (mid,rank["id"],joined))
            if uid:
                cur=con.execute("INSERT INTO cards_v6(uid) VALUES(?)",(uid,))
                cid=cur.lastrowid
                con.execute("""INSERT INTO card_assignments
                    (card_id,ministrant_id,valid_from,source) VALUES(?,?,?,'admin')""",(cid,mid,joined))
    except (sqlite3.IntegrityError, ValueError):
        flash("Nie udało się dodać osoby. Sprawdź, czy UID lub dane nie są już używane.")
    else:
        flash("Dodano profil ministranta.")
    return redirect(url_for("admin_people"))

@app.post("/admin/people/<int:mid>/update")
def update_person_v6(mid):
    guard=admin_required()
    if guard: return guard
    first=request.form.get("first_name","").strip()
    last=request.form.get("last_name","").strip()
    active=1 if request.form.get("active")=="1" else 0
    group_id=request.form.get("group_id","").strip()
    rank_id=request.form.get("rank_id","").strip()
    today=date.today().isoformat()
    try:
        with db() as con:
            person=con.execute("SELECT * FROM ministrants WHERE id=?",(mid,)).fetchone()
            if not person: raise ValueError("Nie znaleziono ministranta.")
            if not first or not last: raise ValueError("Imię i nazwisko są wymagane.")
            con.execute("UPDATE ministrants SET first_name=?,last_name=?,active=? WHERE id=?",
                        (first,last,active,mid))
            old_group=current_group(con,mid)
            new_group=con.execute("SELECT id,name FROM groups_v6 WHERE id=? AND active=1",(int(group_id),)).fetchone() if group_id else None
            if (old_group["id"] if old_group else None)!=(new_group["id"] if new_group else None):
                con.execute("UPDATE ministrant_group_history SET valid_to=? WHERE ministrant_id=? AND valid_to IS NULL",(today,mid))
                if new_group:
                    con.execute("""INSERT INTO ministrant_group_history
                        (ministrant_id,group_id,valid_from,source) VALUES(?,?,?,'admin')""",(mid,new_group["id"],today))
                con.execute("UPDATE ministrants SET group_name=? WHERE id=?",(new_group["name"] if new_group else "",mid))
            old_rank=current_rank(con,mid)
            new_rank=con.execute("SELECT id,name FROM ranks_v6 WHERE id=? AND active=1",(int(rank_id),)).fetchone() if rank_id else None
            if (old_rank["id"] if old_rank else None)!=(new_rank["id"] if new_rank else None):
                con.execute("UPDATE ministrant_rank_history SET valid_to=? WHERE ministrant_id=? AND valid_to IS NULL",(today,mid))
                if new_rank:
                    con.execute("""INSERT INTO ministrant_rank_history
                        (ministrant_id,rank_id,valid_from,source) VALUES(?,?,?,'admin')""",(mid,new_rank["id"],today))
    except Exception as e:
        flash(f"Nie udało się zapisać profilu: {e}")
    else:
        flash("Zapisano zmiany profilu.")
    return redirect(url_for("admin_people"))

@app.post("/admin/groups")
def add_group_v6():
    guard=admin_required()
    if guard: return guard
    name=request.form.get("name","").strip()
    if name:
        try:
            with db() as con:
                con.execute("INSERT INTO groups_v6(name,description) VALUES(?,?)",
                            (name,request.form.get("description","").strip()))
            flash("Dodano grupę.")
        except sqlite3.IntegrityError:
            flash("Grupa o takiej nazwie już istnieje.")
    return redirect(url_for("admin_people"))

@app.post("/admin/ranks")
def add_rank_v6():
    guard=admin_required()
    if guard: return guard
    name=request.form.get("name","").strip()
    try:
        order=int(request.form.get("sort_order","0"))
        if not name: raise ValueError()
        with db() as con:
            con.execute("INSERT INTO ranks_v6(name,sort_order) VALUES(?,?)",(name,order))
        flash("Dodano stopień.")
    except (ValueError,sqlite3.IntegrityError):
        flash("Nie udało się dodać stopnia. Sprawdź nazwę i kolejność.")
    return redirect(url_for("admin_people"))

@app.post("/admin/cards/assign")
def assign_card_v6():
    guard=admin_required()
    if guard: return guard
    uid=request.form.get("uid","").strip().upper()
    mid=request.form.get("ministrant_id","").strip()
    today=date.today().isoformat()
    try:
        with db() as con:
            person=con.execute("SELECT id FROM ministrants WHERE id=?",(int(mid),)).fetchone()
            if not person or not uid: raise ValueError()
            con.execute("INSERT OR IGNORE INTO cards_v6(uid) VALUES(?)",(uid,))
            card=con.execute("SELECT * FROM cards_v6 WHERE uid=?",(uid,)).fetchone()
            if card["status"]!="active": raise ValueError("Karta jest zablokowana.")
            previous=con.execute("""
                SELECT ministrant_id FROM card_assignments
                WHERE card_id=? AND valid_to IS NULL
            """,(card["id"],)).fetchone()
            con.execute("UPDATE card_assignments SET valid_to=? WHERE card_id=? AND valid_to IS NULL",(today,card["id"]))
            if previous and previous["ministrant_id"] != int(mid):
                # Keep the legacy unique UID column consistent without leaving a retired card usable.
                old_uid=con.execute("SELECT uid FROM ministrants WHERE id=?",(previous["ministrant_id"],)).fetchone()
                if old_uid and (old_uid["uid"] or "").strip().upper()==uid:
                    con.execute("UPDATE ministrants SET uid=? WHERE id=?",
                                (f"NOUID-{previous['ministrant_id']}-{datetime.now().strftime('%Y%m%d%H%M%S%f')}",previous["ministrant_id"]))
            con.execute("""INSERT INTO card_assignments
                (card_id,ministrant_id,valid_from,source) VALUES(?,?,?,'admin')""",(card["id"],int(mid),today))
            # Keep one legacy UID for compatibility with older scanner clients.
            con.execute("UPDATE ministrants SET uid=? WHERE id=?",(uid,int(mid)))
    except Exception as e:
        flash(f"Nie udało się przypisać karty: {e}")
    else:
        flash("Przypisano kartę NFC.")
    return redirect(url_for("admin_people"))

@app.post("/admin/cards/<int:card_id>/close")
def close_card_v6(card_id):
    guard=admin_required()
    if guard: return guard
    today=date.today().isoformat()
    with db() as con:
        con.execute("UPDATE card_assignments SET valid_to=? WHERE card_id=? AND valid_to IS NULL",(today,card_id))
        con.execute("UPDATE cards_v6 SET status='retired' WHERE id=?",(card_id,))
    flash("Zakończono przypisanie i wycofano kartę.")
    return redirect(url_for("admin_people"))



@app.get("/admin/points")
def admin_points():
    guard=admin_required()
    if guard: return guard
    with db() as con:
        seasons=con.execute("SELECT * FROM seasons ORDER BY starts_on DESC").fetchall()
        event_types=con.execute("SELECT * FROM event_types WHERE active=1 ORDER BY name").fetchall()
        policies=con.execute("""SELECT p.*,e.name event_name FROM points_policies p
            JOIN event_types e ON e.id=p.event_type_id ORDER BY e.name,p.valid_from DESC,p.id DESC""").fetchall()
        people=con.execute("SELECT id,first_name,last_name FROM ministrants WHERE active=1 ORDER BY last_name,first_name").fetchall()
        ledger=con.execute("""SELECT l.*,m.first_name,m.last_name,e.name event_name,g.name group_name
            FROM points_ledger l JOIN ministrants m ON m.id=l.ministrant_id
            LEFT JOIN services s ON s.id=l.event_id
            LEFT JOIN event_types e ON e.id=s.event_type_id
            LEFT JOIN groups_v6 g ON g.id=l.group_id_at_award
            ORDER BY l.id DESC LIMIT 100""").fetchall()
        totals=con.execute("""SELECT m.id,m.first_name,m.last_name,COALESCE(SUM(l.points_delta),0) points
            FROM ministrants m LEFT JOIN points_ledger l ON l.ministrant_id=m.id
            GROUP BY m.id ORDER BY points DESC,m.last_name,m.first_name""").fetchall()
        group_totals=con.execute("""SELECT g.id,g.name,COALESCE(SUM(l.points_delta),0) points,
            COUNT(DISTINCT l.ministrant_id) people,
            CASE WHEN COUNT(DISTINCT l.ministrant_id)=0 THEN 0.0
                 ELSE 1.0*SUM(l.points_delta)/COUNT(DISTINCT l.ministrant_id) END avg_points
            FROM groups_v6 g LEFT JOIN points_ledger l ON l.group_id_at_award=g.id
            GROUP BY g.id ORDER BY points DESC,g.name""").fetchall()
    return render_template("points.html",seasons=seasons,event_types=event_types,policies=policies,
                           people=people,ledger=ledger,totals=totals,group_totals=group_totals)

@app.post("/admin/seasons")
def add_season():
    guard=admin_required()
    if guard: return guard
    try:
        name=request.form.get('name','').strip()
        start=date.fromisoformat(request.form['starts_on'])
        end=date.fromisoformat(request.form['ends_on'])
        if not name or end<start: raise ValueError()
        with db() as con:
            overlap=con.execute("""SELECT 1 FROM seasons WHERE status<>'closed'
                AND starts_on<=? AND ends_on>=? LIMIT 1""",(end.isoformat(),start.isoformat())).fetchone()
            if overlap: raise ValueError('Zakres sezonu nakłada się na istniejący sezon.')
            con.execute("INSERT INTO seasons(name,starts_on,ends_on,status) VALUES(?,?,?,'active')",
                        (name,start.isoformat(),end.isoformat()))
        flash('Dodano sezon. Nowe punkty będą przypisywane do sezonu zgodnie z datą wydarzenia.')
    except Exception: flash('Nie udało się dodać sezonu. Sprawdź nazwę i zakres dat.')
    return redirect(url_for('admin_points'))

@app.post("/admin/event-types")
def add_event_type():
    guard=admin_required()
    if guard: return guard
    name=request.form.get('name','').strip(); category=request.form.get('category','other').strip() or 'other'
    try:
        if not name: raise ValueError()
        with db() as con: con.execute('INSERT INTO event_types(name,category) VALUES(?,?)',(name,category))
        flash('Dodano rodzaj wydarzenia. Ustaw mu punktację w formularzu poniżej.')
    except Exception: flash('Nie udało się dodać rodzaju wydarzenia — nazwa może już istnieć.')
    return redirect(url_for('admin_points'))

@app.post("/admin/points/policies")
def add_points_policy():
    guard=admin_required()
    if guard: return guard
    try:
        event_type_id=int(request.form['event_type_id']); points=int(request.form['points'])
        valid_from=date.fromisoformat(request.form['valid_from'])
        valid_to=request.form.get('valid_to','').strip() or None
        if points<0 or (valid_to and date.fromisoformat(valid_to)<valid_from): raise ValueError()
        with db() as con:
            et=con.execute('SELECT name FROM event_types WHERE id=?',(event_type_id,)).fetchone()
            if not et: raise ValueError()
            # Close the currently open policy on the day before the new rate starts.
            con.execute("UPDATE points_policies SET valid_to=? WHERE event_type_id=? AND active=1 AND valid_to IS NULL AND valid_from<?",
                        ((valid_from-timedelta(days=1)).isoformat(),event_type_id,valid_from.isoformat()))
            con.execute("INSERT INTO points_policies(name,points,valid_from,valid_to,event_type_id) VALUES(?,?,?,?,?)",
                        (f'{et["name"]} — {points} pkt',points,valid_from.isoformat(),valid_to,event_type_id))
        flash('Dodano nową stawkę. Wcześniejsze wpisy punktowe nie zostały zmienione.')
    except Exception: flash('Nie udało się zapisać stawki. Sprawdź daty i punkty.')
    return redirect(url_for('admin_points'))

@app.post("/admin/points/adjust")
def adjust_points():
    guard=admin_required()
    if guard: return guard
    try:
        mid=int(request.form['ministrant_id']); delta=int(request.form['points_delta'])
        reason=request.form.get('description','').strip()
        if delta==0 or not reason: raise ValueError()
        when=request.form.get('created_at','').strip() or datetime.now().isoformat(timespec='seconds')
        date.fromisoformat(when[:10])
        with db() as con:
            person=con.execute('SELECT id FROM ministrants WHERE id=?',(mid,)).fetchone()
            if not person: raise ValueError()
            season=active_season_for_date(con,when[:10])
            grp=current_group(con,mid)
            con.execute("""INSERT INTO points_ledger
                (ministrant_id,season_id,points_delta,reason_code,description,source,created_at,group_id_at_award)
                VALUES(?,?,?,'manual_adjustment',?,'admin',?,?)""",
                (mid,season['id'] if season else None,delta,reason,when,grp['id'] if grp else None))
        flash('Zapisano korektę punktów jako nowy wpis w historii.')
    except Exception: flash('Nie udało się zapisać korekty. Wybierz osobę, niezerową liczbę punktów i podaj uzasadnienie.')
    return redirect(url_for('admin_points'))


@app.get("/admin/attendance")
def admin_attendance():
    guard=admin_required()
    if guard: return guard
    generate_upcoming_services()
    today=date.today().isoformat()
    with db() as con:
        services=con.execute("""
            SELECT s.*,et.name AS event_type_name,
                (SELECT COUNT(*) FROM attendance a WHERE a.service_id=s.id) AS present_count,
                (SELECT COUNT(*) FROM service_attendance_status st
                 WHERE st.service_id=s.id AND st.status='absent') AS absent_count,
                (SELECT COUNT(*) FROM service_attendance_status st
                 WHERE st.service_id=s.id AND st.status='excused') AS excused_count
            FROM services s LEFT JOIN event_types et ON et.id=s.event_type_id
            WHERE s.cancelled=0
            ORDER BY CASE WHEN substr(s.starts_at,1,10)>=? THEN 0 ELSE 1 END,
                     CASE WHEN substr(s.starts_at,1,10)>=? THEN s.starts_at END ASC,
                     CASE WHEN substr(s.starts_at,1,10)<? THEN s.starts_at END DESC
            LIMIT 120
        """,(today,today,today)).fetchall()
    return render_template("attendance.html",services=services,today=today)

@app.get("/admin/attendance/<int:service_id>")
def admin_attendance_event(service_id):
    guard=admin_required()
    if guard: return guard
    with db() as con:
        service=con.execute("""
            SELECT s.*,et.name AS event_type_name
            FROM services s LEFT JOIN event_types et ON et.id=s.event_type_id
            WHERE s.id=?
        """,(service_id,)).fetchone()
        if not service:
            flash("Nie znaleziono wydarzenia.")
            return redirect(url_for("admin_attendance"))
        people=con.execute("""
            SELECT m.id,m.first_name,m.last_name,
                   COALESCE(st.status,CASE WHEN a.id IS NOT NULL THEN 'present' ELSE 'unmarked' END) AS attendance_status,
                   a.scanned_at,a.points,st.source,st.note,
                   COALESCE((SELECT SUM(l.points_delta) FROM points_ledger l
                             WHERE l.legacy_attendance_id=a.id),0) AS attendance_ledger_points
            FROM ministrants m
            LEFT JOIN attendance a ON a.service_id=? AND a.ministrant_id=m.id
            LEFT JOIN service_attendance_status st ON st.service_id=? AND st.ministrant_id=m.id
            WHERE m.active=1
            ORDER BY m.last_name,m.first_name
        """,(service_id,service_id)).fetchall()
        counts={r["status"]:r["n"] for r in con.execute("""
            SELECT status,COUNT(*) n FROM service_attendance_status
            WHERE service_id=? GROUP BY status
        """,(service_id,)).fetchall()}
        present=con.execute("SELECT COUNT(*) FROM attendance WHERE service_id=?",(service_id,)).fetchone()[0]
        total=con.execute("SELECT COUNT(*) FROM ministrants WHERE active=1").fetchone()[0]
    return render_template("attendance_event.html",service=service,people=people,
                           present=present,absent=counts.get("absent",0),
                           excused=counts.get("excused",0),total=total)

@app.post("/admin/attendance/<int:service_id>/<int:ministrant_id>")
def admin_set_attendance(service_id,ministrant_id):
    guard=admin_required()
    if guard: return guard
    status=request.form.get("status","")
    note=request.form.get("note","").strip()
    try:
        with db() as con:
            service=con.execute("SELECT * FROM services WHERE id=?",(service_id,)).fetchone()
            person=con.execute("SELECT id FROM ministrants WHERE id=? AND active=1",(ministrant_id,)).fetchone()
            if not service or not person or service["cancelled"]:
                raise ValueError("Nieprawidłowe wydarzenie lub nieaktywny ministrant.")
            set_attendance_status(con,service,ministrant_id,status,note)
        flash("Zapisano status obecności." + (" Punkty przyznano zgodnie ze stawką wydarzenia." if status=="present" else ""))
    except Exception as exc:
        flash(str(exc))
    return redirect(url_for("admin_attendance_event",service_id=service_id))


@app.get("/simulator")
def simulator():
    with db() as con:
        people=con.execute("SELECT first_name,last_name,uid FROM ministrants WHERE active=1 ORDER BY last_name").fetchall()
    return render_template("simulator.html",people=people)

# ---------------------------------------------------------------------------
# Raporty i wydruki PDF — moduł v6
# ---------------------------------------------------------------------------
from io import BytesIO
from flask import send_file
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

REPORT_NAVY = colors.HexColor('#17324D')
REPORT_BLUE = colors.HexColor('#2E6F95')
REPORT_PALE = colors.HexColor('#EAF1F6')
REPORT_LINE = colors.HexColor('#D6DEE5')
REPORT_MUTED = colors.HexColor('#657786')


def _report_fonts():
    regular = BASE_DIR / 'static' / 'fonts' / 'DejaVuSans.ttf'
    bold = BASE_DIR / 'static' / 'fonts' / 'DejaVuSans-Bold.ttf'
    if regular.exists() and bold.exists():
        if 'DejaVu' not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont('DejaVu', str(regular)))
            pdfmetrics.registerFont(TTFont('DejaVu-Bold', str(bold)))
        return 'DejaVu', 'DejaVu-Bold'
    return 'Helvetica', 'Helvetica-Bold'


def _report_styles():
    regular, bold = _report_fonts()
    return {
        'title': ParagraphStyle('RTitle', fontName=bold, fontSize=19, leading=23, textColor=REPORT_NAVY, spaceAfter=3*mm),
        'subtitle': ParagraphStyle('RSub', fontName=regular, fontSize=8.5, leading=12, textColor=REPORT_MUTED, spaceAfter=5*mm),
        'section': ParagraphStyle('RSection', fontName=bold, fontSize=10, leading=14, textColor=REPORT_NAVY, spaceBefore=3*mm, spaceAfter=2*mm),
        'body': ParagraphStyle('RBody', fontName=regular, fontSize=8, leading=11, textColor=colors.HexColor('#263746')),
        'small': ParagraphStyle('RSmall', fontName=regular, fontSize=7, leading=9, textColor=REPORT_MUTED),
    }


def _report_table(rows, widths, right_cols=(), font_size=7.5):
    regular, bold = _report_fonts()
    table = Table(rows, colWidths=widths, repeatRows=1, hAlign='LEFT')
    commands = [
        ('BACKGROUND',(0,0),(-1,0),REPORT_NAVY), ('TEXTCOLOR',(0,0),(-1,0),colors.white),
        ('FONTNAME',(0,0),(-1,0),bold), ('FONTNAME',(0,1),(-1,-1),regular),
        ('FONTSIZE',(0,0),(-1,-1),font_size), ('LEADING',(0,0),(-1,-1),font_size+2),
        ('VALIGN',(0,0),(-1,-1),'MIDDLE'), ('LEFTPADDING',(0,0),(-1,-1),6),
        ('RIGHTPADDING',(0,0),(-1,-1),6), ('TOPPADDING',(0,0),(-1,-1),6),
        ('BOTTOMPADDING',(0,0),(-1,-1),6), ('LINEBELOW',(0,0),(-1,0),0.7,REPORT_BLUE),
        ('LINEBELOW',(0,1),(-1,-1),0.35,REPORT_LINE),
    ]
    for i in range(2,len(rows),2): commands.append(('BACKGROUND',(0,i),(-1,i),REPORT_PALE))
    for col in right_cols: commands.append(('ALIGN',(col,0),(col,-1),'RIGHT'))
    table.setStyle(TableStyle(commands))
    return table


def _report_footer(canvas, doc):
    canvas.saveState(); w, _ = doc.pagesize
    canvas.setStrokeColor(REPORT_LINE); canvas.setLineWidth(.5)
    canvas.line(doc.leftMargin,15*mm,w-doc.rightMargin,15*mm)
    canvas.setFont(_report_fonts()[0],7); canvas.setFillColor(REPORT_MUTED)
    canvas.drawString(doc.leftMargin,10*mm,'MINISTRANCI NFC  •  Zestawienie wygenerowane automatycznie')
    canvas.drawRightString(w-doc.rightMargin,10*mm,f'Strona {doc.page}')
    canvas.restoreState()


def _make_pdf(title, subtitle, story, wide=False):
    output=BytesIO(); styles=_report_styles(); page=landscape(A4) if wide else A4
    doc=SimpleDocTemplate(output,pagesize=page,rightMargin=15*mm,leftMargin=15*mm,topMargin=16*mm,bottomMargin=21*mm,title=title,author='Ministranci NFC')
    doc.build([Paragraph(title,styles['title']),Paragraph(subtitle,styles['subtitle'])]+story,onFirstPage=_report_footer,onLaterPages=_report_footer)
    output.seek(0); return output


def _report_dates():
    start=request.args.get('od',date.today().replace(day=1).isoformat()); end=request.args.get('do',date.today().isoformat())
    try: date.fromisoformat(start); date.fromisoformat(end)
    except ValueError: raise ValueError('Daty muszą być w formacie RRRR-MM-DD.')
    if end<start: raise ValueError('Data końcowa nie może być wcześniejsza niż początkowa.')
    return start,end


@app.get('/admin/reports')
def admin_reports():
    guard=admin_required()
    if guard: return guard
    return render_template('reports.html',today=date.today().isoformat(),month_start=date.today().replace(day=1).isoformat())


@app.get('/admin/reports/attendance.pdf')
def report_attendance_pdf():
    guard=admin_required()
    if guard: return guard
    try: start,end=_report_dates()
    except ValueError as exc: return str(exc),400
    with db() as con:
        rows=con.execute("""SELECT s.starts_at,s.title,m.last_name,m.first_name,
            COALESCE(st.status,CASE WHEN a.id IS NOT NULL THEN 'present' ELSE 'unmarked' END) status,a.points
            FROM services s JOIN ministrants m ON m.active=1
            LEFT JOIN attendance a ON a.service_id=s.id AND a.ministrant_id=m.id
            LEFT JOIN service_attendance_status st ON st.service_id=s.id AND st.ministrant_id=m.id
            WHERE substr(s.starts_at,1,10) BETWEEN ? AND ? AND COALESCE(s.cancelled,0)=0
            ORDER BY s.starts_at,m.last_name,m.first_name""",(start,end)).fetchall()
    styles=_report_styles(); story=[Paragraph('Obecność według wydarzeń',styles['section'])]
    if not rows: story.append(Paragraph('Brak wydarzeń w wybranym okresie.',styles['body']))
    else:
        data=[['Data','Wydarzenie','Ministrant','Status','Punkty']]
        labels={'present':'Obecny','absent':'Nieobecny','excused':'Usprawiedliwiony','unmarked':'Brak wpisu'}
        for r in rows: data.append([r['starts_at'][:16].replace('T',' '),r['title'],f"{r['last_name']} {r['first_name']}",labels.get(r['status'],r['status']),str(r['points'] if r['points'] is not None else '—')])
        story.append(_report_table(data,[27*mm,43*mm,62*mm,37*mm,16*mm],font_size=7))
        story += [Spacer(1,4*mm),Paragraph(f"Liczba wpisów: {len(rows)}  •  Obecności: {sum(1 for r in rows if r['status']=='present')}  •  Okres: {start} – {end}",styles['small'])]
    pdf=_make_pdf('Raport frekwencji',f'Okres: {start} – {end}  |  Wygenerowano: {datetime.now():%Y-%m-%d %H:%M}',story,True)
    return send_file(pdf,mimetype='application/pdf',as_attachment=True,download_name=f'frekwencja_{start}_{end}.pdf')


@app.get('/admin/reports/points.pdf')
def report_points_pdf():
    guard=admin_required()
    if guard: return guard
    try: start,end=_report_dates()
    except ValueError as exc: return str(exc),400
    with db() as con:
        rows=con.execute("""SELECT m.id,m.first_name,m.last_name,COALESCE(g.name,m.group_name,'—') group_name,COALESCE(SUM(l.points_delta),0) points
            FROM ministrants m LEFT JOIN points_ledger l ON l.ministrant_id=m.id AND substr(l.created_at,1,10) BETWEEN ? AND ?
            LEFT JOIN ministrant_group_history gh ON gh.ministrant_id=m.id AND gh.valid_to IS NULL
            LEFT JOIN groups_v6 g ON g.id=gh.group_id WHERE m.active=1 GROUP BY m.id
            ORDER BY points DESC,m.last_name,m.first_name""",(start,end)).fetchall()
    styles=_report_styles(); data=[['Miejsce','Ministrant','Grupa','Punkty']]
    for i,r in enumerate(rows,1): data.append([str(i),f"{r['last_name']} {r['first_name']}",r['group_name'],str(r['points'])])
    story=[Paragraph('Punkty ministrantów',styles['section'])]
    if len(data)==1: story.append(Paragraph('Brak danych w wybranym okresie.',styles['body']))
    else: story.append(_report_table(data,[18*mm,75*mm,65*mm,22*mm],right_cols=(3,)))
    story += [Spacer(1,4*mm),Paragraph(f"Suma punktów w zestawieniu: {sum(int(r['points']) for r in rows)}  •  Okres: {start} – {end}",styles['small'])]
    pdf=_make_pdf('Zestawienie punktów',f'Ranking indywidualny  |  {start} – {end}  |  Wygenerowano: {datetime.now():%Y-%m-%d %H:%M}',story)
    return send_file(pdf,mimetype='application/pdf',as_attachment=True,download_name=f'punkty_{start}_{end}.pdf')


@app.get('/admin/reports/groups.pdf')
def report_groups_pdf():
    guard=admin_required()
    if guard: return guard
    try: start,end=_report_dates()
    except ValueError as exc: return str(exc),400
    with db() as con:
        rows=con.execute("""SELECT g.id,g.name,COUNT(DISTINCT m.id) people,COALESCE(SUM(l.points_delta),0) points
            FROM groups_v6 g LEFT JOIN ministrant_group_history gh ON gh.group_id=g.id AND gh.valid_to IS NULL
            LEFT JOIN ministrants m ON m.id=gh.ministrant_id AND m.active=1
            LEFT JOIN points_ledger l ON l.ministrant_id=m.id AND substr(l.created_at,1,10) BETWEEN ? AND ?
            WHERE g.active=1 GROUP BY g.id
            ORDER BY points*1.0/CASE WHEN COUNT(DISTINCT m.id)=0 THEN 1 ELSE COUNT(DISTINCT m.id) END DESC,g.name""",(start,end)).fetchall()
    styles=_report_styles(); data=[['Miejsce','Grupa','Liczba osób','Suma punktów','Średnia / osobę']]
    for i,r in enumerate(rows,1): data.append([str(i),r['name'],str(r['people']),str(r['points']),f"{(r['points']/r['people']) if r['people'] else 0:.2f}".replace('.',',')])
    story=[Paragraph('Ranking grup',styles['section'])]
    if len(data)==1: story.append(Paragraph('Brak grup do zestawienia.',styles['body']))
    else: story.append(_report_table(data,[18*mm,55*mm,32*mm,35*mm,40*mm],right_cols=(2,3,4)))
    story += [Spacer(1,4*mm),Paragraph('Ranking grup sortowany według średniej liczby punktów na osobę. Suma punktów pozostaje widoczna jako dodatkowa informacja.',styles['small'])]
    pdf=_make_pdf('Ranking grup',f'{start} – {end}  |  Wygenerowano: {datetime.now():%Y-%m-%d %H:%M}',story)
    return send_file(pdf,mimetype='application/pdf',as_attachment=True,download_name=f'ranking_grup_{start}_{end}.pdf')


# Additional v6 modules: individual accounts, portals, rankings, exports, audit and backups.
from v6_complete import register as register_v6_complete
register_v6_complete(app, db, DB_PATH)



if __name__=="__main__":
    init_db()
    init_attendance_module()
    app.extensions["v6_extra_init"]()
    scheduler.add_job(app.extensions["v6_extra_backup_job"], "cron", hour=int(os.getenv("BACKUP_HOUR", "2")), id="daily_sqlite_backup", replace_existing=True)
    scheduler.start()
    app.run(host="0.0.0.0",port=5000,debug=False)
