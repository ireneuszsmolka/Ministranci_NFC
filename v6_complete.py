"""Supplementary v6 modules: accounts/portals, rankings/exports, audit and backups."""
import csv, io, os, sqlite3, shutil
from pathlib import Path
from datetime import date, datetime
from functools import wraps
from flask import Blueprint, request, session, redirect, url_for, flash, render_template_string, send_file, abort
from werkzeug.security import generate_password_hash, check_password_hash


def register(app, db, db_path):
    bp = Blueprint('v6x', __name__)

    def init_extra():
        with db() as con:
            con.executescript('''
            CREATE TABLE IF NOT EXISTS accounts(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, display_name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS account_roles(account_id INTEGER NOT NULL REFERENCES accounts(id), role TEXT NOT NULL CHECK(role IN ('admin','animator','ministrant','parent')), PRIMARY KEY(account_id,role));
            CREATE TABLE IF NOT EXISTS account_ministrants(account_id INTEGER NOT NULL REFERENCES accounts(id), ministrant_id INTEGER NOT NULL REFERENCES ministrants(id), PRIMARY KEY(account_id,ministrant_id));
            CREATE TABLE IF NOT EXISTS audit_log_v6(id INTEGER PRIMARY KEY, account_id INTEGER, username TEXT, action TEXT NOT NULL, object_type TEXT, object_id TEXT, details TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS password_reset_tokens(id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, token_hash TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT);
            CREATE INDEX IF NOT EXISTS ix_audit_created ON audit_log_v6(created_at);
            ''')

    def audit(action, obj=None, oid=None, details=''):
        with db() as con:
            con.execute('INSERT INTO audit_log_v6(account_id,username,action,object_type,object_id,details) VALUES(?,?,?,?,?,?)',
                (session.get('account_id'),session.get('username'),action,obj,str(oid) if oid is not None else None,details[:1000]))

    def roles(): return set(session.get('roles', []))
    def login_required(fn):
        @wraps(fn)
        def w(*a,**kw):
            if not session.get('account_id'): return redirect(url_for('v6x.login'))
            return fn(*a,**kw)
        return w
    def role_required(*allowed):
        def deco(fn):
            @wraps(fn)
            def w(*a,**kw):
                if not session.get('account_id'): return redirect(url_for('v6x.login'))
                if not roles().intersection(allowed): abort(403)
                return fn(*a,**kw)
            return w
        return deco
    BASE='''<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/css/style.css">
<style>
.v6-shell{max-width:1400px;margin:0 auto;padding:28px 18px}
.v6-top{display:flex;justify-content:space-between;align-items:center;gap:16px;margin-bottom:22px}
.v6-top .eyebrow{font-size:11px;letter-spacing:.14em;font-weight:800;color:#b8dfff}
.v6-top h1{color:#fff;margin:0 0 8px;font-size:clamp(28px,3vw,42px)}
.v6-top .muted{color:#d3e8fa;margin:0}
.v6-brand{
 position:relative;isolation:isolate;overflow:hidden;
 display:flex;align-items:center;gap:28px;
 min-height:178px;padding:24px 34px;margin:0 0 20px;
 border:0;border-bottom:4px solid #168fdb;border-radius:18px 18px 0 0;
 background:linear-gradient(112deg,#041f3d 0%,#082f57 55%,#104b7b 100%);
 box-shadow:0 12px 30px #06264b20
}
.v6-brand:before,.v6-brand:after{
 content:"";position:absolute;z-index:-1;pointer-events:none;right:-4%;width:60%;height:130%;
 border-radius:50%;transform:rotate(-16deg)
}
.v6-brand:before{top:-86%;border:20px solid transparent;border-bottom-color:#168fdb;opacity:.9}
.v6-brand:after{top:-70%;right:10%;width:48%;border:7px solid transparent;border-bottom-color:#d9a82f;opacity:.95}
.v6-brand>img{
 display:block;flex:0 0 auto;width:150px;height:130px;object-fit:contain;
 background:transparent;border-radius:0;padding:0;filter:drop-shadow(0 2px 5px #00172a66)
}
.v6-brand-copy{
 min-width:0;flex:1;display:flex;flex-direction:column;justify-content:center;
 padding-left:28px;border-left:2px solid #b9dfff;position:relative;z-index:1
}
.v6-brand .eyebrow{margin:0 0 10px;color:#36b7f3!important;letter-spacing:.16em}
.v6-brand .v6-top{width:100%;display:flex;align-items:center;justify-content:space-between;gap:24px;margin:0}
.v6-brand .v6-top>div{min-width:0}
.v6-brand .v6-top h1{margin:0 0 8px;text-align:left}
.v6-brand .v6-top .muted{margin:0;text-align:left}
.v6-brand .v6-top>a{flex:0 0 auto;margin-left:auto;position:relative;z-index:2}
.v6-brand .button.secondary{
 background:transparent;color:#fff;border:1.5px solid #dcecff;border-radius:12px;
 padding:13px 23px;font-weight:750;text-decoration:none
}
.v6-brand .button.secondary:hover{background:#ffffff18;border-color:#fff}
.v6-nav{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:10px;margin:0 0 24px;padding:0}
.v6-nav a{display:flex;align-items:center;gap:9px;min-height:90px;justify-content:center;flex-direction:column;padding:12px 8px;border:1px solid #d7e5f2;border-radius:16px;background:#fff;color:#173654;text-decoration:none;font-weight:750;box-shadow:0 5px 16px #2030400a;transition:.15s}
.v6-nav a .ico{display:grid;place-items:center;color:#397fb5}
.v6-nav a .ico svg,.v6-tile .ico svg{width:29px;height:29px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.v6-nav a:hover,.v6-nav a.active{border:2px solid #78add9;background:#eaf4fc;padding:11px 7px}
.v6-content{background:#fff;border:1px solid #d7e5f2;border-radius:18px;padding:26px;box-shadow:0 8px 24px #2030400a}
.v6-content h1,.v6-content h2{color:#102f50}
.v6-content h1{font-size:clamp(27px,3vw,36px);margin:0 0 18px}
.v6-content h2{font-size:21px;margin:0 0 16px}
.v6-content a{color:#245c99}
.v6-content input,.v6-content select{width:100%;padding:11px 12px;border:1px solid #cdddeb;border-radius:9px;font:inherit}
.v6-content button{border:0;border-radius:10px;background:#258bd2;color:white;padding:12px 17px;font-weight:700;cursor:pointer}
.v6-content table{width:100%;border-collapse:collapse}
.v6-content th,.v6-content td{padding:12px 10px;border-bottom:1px solid #edf0f4;text-align:left}
.v6-content th{color:#55718c;font-size:12px;background:#f4f8fc}
.v6-tiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px}
.v6-tile{display:flex;flex-direction:column;gap:10px;padding:22px;border:1px solid #d7e5f2;border-radius:17px;background:#fff;color:#183653;text-decoration:none;min-height:150px;box-shadow:0 5px 16px #2030400a;transition:.15s}
.v6-tile:hover{border-color:#8abbe4;background:#f7fbff;transform:translateY(-2px)}
.v6-tile .ico{display:grid;place-items:center;width:42px;height:42px;border-radius:12px;background:#eff6fc;color:#397fb5}
.v6-tile .ico svg{width:27px;height:27px}
.v6-tile strong{font-size:17px}.v6-tile small{color:#71849b}
.v6-content .nav{display:none}
@media(max-width:1050px){.v6-nav{grid-template-columns:repeat(4,minmax(0,1fr))}.v6-tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:760px){.v6-shell{padding:16px 12px}.v6-nav{grid-template-columns:repeat(2,minmax(0,1fr))}.v6-content{padding:18px}.v6-brand{min-height:132px;padding:18px;gap:14px}.v6-brand>img{width:82px;height:82px}.v6-brand-copy{padding-left:14px}.v6-brand .v6-top{align-items:flex-start}.v6-brand .v6-top h1{font-size:26px}.v6-tiles{grid-template-columns:1fr}}
</style><div class="v6-shell"><header class="v6-brand"><img src="/static/img/parish-cross.png" alt="Logo parafii"><div class="v6-brand-copy"><p class="eyebrow">ZARZĄDZANIE</p><div class="v6-top"><div><h1>Narzędzia</h1><p class="muted">Raporty, konta i ustawienia systemu</p></div><a class="button secondary" href="/v6/logout">Wyloguj</a></div></div></header>
<nav class="v6-nav"><a href="/admin"><span class="ico"><svg viewBox="0 0 24 24"><path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-6v-7h-4v7H4a1 1 0 0 1-1-1z"/></svg></span>Pulpit NFC</a><a href="/admin/calendar"><span class="ico"><svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18"/></svg></span>Kalendarz</a><a href="/admin/people"><span class="ico"><svg viewBox="0 0 24 24"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20v-1.5a6.5 6.5 0 0 1 13 0V20zM16 5.2a3.5 3.5 0 0 1 0 6.6M18 14a5.5 5.5 0 0 1 3.5 5.1"/></svg></span>Ministranci i karty</a><a href="/admin/attendance"><span class="ico"><svg viewBox="0 0 24 24"><rect x="4" y="3" width="16" height="18" rx="2"/><path d="m8 12 2.5 2.5L16.5 8.5"/></svg></span>Frekwencja</a><a href="/admin/points"><span class="ico"><svg viewBox="0 0 24 24"><path d="M8 21h8M12 17v4M7 4h10v3a5 5 0 0 1-10 0zM7 6H4v1a4 4 0 0 0 4 4M17 6h3v1a4 4 0 0 1-4 4"/></svg></span>Punkty i sezony</a><a href="/admin/reports"><span class="ico"><svg viewBox="0 0 24 24"><path d="M4 20V10h4v10M10 20V4h4v16M16 20v-7h4v7M3 20h18"/></svg></span>Raporty i PDF</a><a href="/v6" class="active"><span class="ico"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M19 13.5a7 7 0 0 0 0-3l2-1.5-2-3.5-2.3 1a7 7 0 0 0-2.5-1.4L14 2h-4l-.3 3.1a7 7 0 0 0-2.5 1.4l-2.3-1-2 3.5 2 1.5a7 7 0 0 0 0 3l-2 1.5 2 3.5 2.3-1a7 7 0 0 0 2.5 1.4L10 22h4l.3-3.1a7 7 0 0 0 2.5-1.4l2.3 1 2-3.5z"/></svg></span>Narzędzia</a></nav><main class="v6-content">{% with msgs=get_flashed_messages() %}{% for m in msgs %}<p class="notice">{{m}}</p>{% endfor %}{% endwith %}'''

    @bp.get('/login')
    def login():
        return render_template_string('''<!doctype html>
<html lang="pl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#0b3158"><title>Logowanie · Ministranci NFC</title>
<link rel="stylesheet" href="/static/css/style.css"></head>
<body class="brand-login-body">
<main class="brand-login">
  <a href="/" class="brand-login-back">← Ekran rejestracji obecności</a>
  <section class="brand-login-card">
    <div class="brand-login-mark">
      <img src="/static/img/parish-cross.png" alt="Logo parafii">
      <div><strong>MINISTRANCI <em>NFC</em></strong><small>Parafia Trójcy Przenajświętszej</small></div>
    </div>
    <p class="eyebrow">STREFA UŻYTKOWNIKA</p>
    <h1>Witaj ponownie</h1>
    <p class="muted">Zaloguj się, aby przejść do swojego konta.</p>
    {% with msgs=get_flashed_messages() %}{% for m in msgs %}<p class="error">{{m}}</p>{% endfor %}{% endwith %}
    <form method="post" action="/v6/login" class="brand-login-form">
      <label>Login<input name="username" placeholder="Wpisz login" required autofocus autocomplete="username"></label>
      <label>Hasło<input name="password" type="password" placeholder="Wpisz hasło" required autocomplete="current-password"></label>
      <button class="button" type="submit">Zaloguj się</button>
    </form>
    <p class="muted small">Jeśli nie masz konta, skontaktuj się z administratorem.</p>
  </section>
  <footer class="brand-login-footer">MINISTRANCI NFC · SYSTEM OBECNOŚCI</footer>
</main></body></html>''')
    @bp.post('/login')
    def login_post():
        with db() as con: u=con.execute('SELECT * FROM accounts WHERE username=? AND active=1',(request.form.get('username','').strip(),)).fetchone(); rr=con.execute('SELECT role FROM account_roles WHERE account_id=?',(u['id'],)).fetchall() if u else []
        if not u or not check_password_hash(u['password_hash'],request.form.get('password','')):
            flash('Nieprawidłowy login lub hasło.'); return redirect(url_for('v6x.login'))
        session.clear(); session['account_id']=u['id']; session['username']=u['username']; session['display_name']=u['display_name']; session['roles']=[r['role'] for r in rr]; session['admin']=bool({'admin','animator'}.intersection(session['roles']))
        audit('login'); return redirect(url_for('v6x.home'))
    @bp.get('/logout')
    def logout():
        if session.get('account_id'): audit('logout')
        session.clear(); return redirect(url_for('v6x.login'))

    @bp.get('/')
    @login_required
    def home():
        icon_svg={
          'rank':'<svg viewBox="0 0 24 24"><path d="M8 21h8M12 17v4M7 4h10v3a5 5 0 0 1-10 0zM7 6H4v1a4 4 0 0 0 4 4M17 6h3v1a4 4 0 0 1-4 4"/></svg>',
          'file':'<svg viewBox="0 0 24 24"><path d="M6 3h8l5 5v13H6zM14 3v5h5M9 13h7M9 17h7"/></svg>',
          'chart':'<svg viewBox="0 0 24 24"><path d="M4 20V10h4v10M10 20V4h4v16M16 20v-7h4v7M3 20h18"/></svg>',
          'star':'<svg viewBox="0 0 24 24"><path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9z"/></svg>',
          'lock':'<svg viewBox="0 0 24 24"><rect x="4" y="10" width="16" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3M12 14v3"/></svg>',
          'card':'<svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="11" r="2"/><path d="M6 16c.7-2 5.3-2 6 0M14 10h4M14 14h4"/></svg>',
          'audit':'<svg viewBox="0 0 24 24"><path d="M6 3h12v18H6zM9 7h6M9 11h6M9 15h4"/></svg>',
          'save':'<svg viewBox="0 0 24 24"><path d="M4 3h14l3 3v15H4zM8 3v6h8V3M8 21v-7h8v7"/></svg>'
        }
        items=[('/v6/rankings','rank','Rankingi i statystyki','Wyniki indywidualne, grupowe i okresowe'),('/v6/export/attendance.csv','file','Frekwencja CSV','Pobierz zestawienie obecności'),('/v6/export/attendance.xlsx','chart','Frekwencja Excel','Arkusz do dalszej analizy'),('/v6/export/points.xlsx','star','Punkty Excel','Eksport ewidencji punktów'),('/v6/users','lock','Konta i uprawnienia','Role, użytkownicy i powiązania'),('/v6/history','card','Historia awansów i kart','Historia zmian profili i kart'),('/v6/audit','audit','Dziennik audytowy','Rejestr działań administratorów'),('/v6/backup','save','Kopia zapasowa','Tworzenie i odtwarzanie kopii')]
        links=''.join(f'<a class="v6-tile" href="{u}"><span class="ico">{icon_svg[ico]}</span><strong>{t}</strong><small>{d}</small></a>' for u,ico,t,d in items)
        return render_template_string(BASE+f'<h2>Funkcje administracyjne</h2><div class="v6-tiles">{links}</div></main></div>')

    @bp.route('/users', methods=['GET','POST'])
    @role_required('admin')
    def users():
        if request.method=='POST':
            username=request.form['username'].strip(); password=request.form['password']; name=request.form['display_name'].strip(); role=request.form['role']
            if len(password)<12: flash('Hasło musi mieć co najmniej 12 znaków.'); return redirect(url_for('v6x.users'))
            if role not in ('admin','animator','ministrant','parent'): abort(400)
            try:
                with db() as con:
                    cur=con.execute('INSERT INTO accounts(username,password_hash,display_name) VALUES(?,?,?)',(username,generate_password_hash(password),name)); aid=cur.lastrowid
                    con.execute('INSERT INTO account_roles(account_id,role) VALUES(?,?)',(aid,role))
                    mid=request.form.get('ministrant_id')
                    if mid and role in ('parent','ministrant'): con.execute('INSERT INTO account_ministrants(account_id,ministrant_id) VALUES(?,?)',(aid,int(mid)))
                audit('account_created','account',aid,f'role={role}'); flash('Konto utworzone.')
            except sqlite3.IntegrityError: flash('Taki login już istnieje lub powiązanie jest nieprawidłowe.')
            return redirect(url_for('v6x.users'))
        with db() as con:
            us=con.execute('SELECT a.id,a.username,a.display_name,a.active,group_concat(ar.role,", ") roles FROM accounts a LEFT JOIN account_roles ar ON ar.account_id=a.id GROUP BY a.id ORDER BY a.username').fetchall()
            people=con.execute('SELECT id,first_name,last_name FROM ministrants ORDER BY last_name,first_name').fetchall()
        return render_template_string(BASE+'''<h1>Konta i uprawnienia</h1><form method="post"><input name="username" placeholder="Login" required><input name="display_name" placeholder="Nazwa wyświetlana" required><input name="password" type="password" placeholder="Hasło (min. 12 znaków)" required><select name="role"><option>animator</option><option>admin</option><option>ministrant</option><option>parent</option></select><select name="ministrant_id"><option value="">Bez powiązania</option>{% for p in people %}<option value="{{p.id}}">{{p.last_name}} {{p.first_name}}</option>{% endfor %}</select><button>Utwórz konto</button></form><table><tr><th>Login</th><th>Nazwa</th><th>Role</th><th>Aktywne</th><th>Operacje</th></tr>{% for u in us %}<tr><td>{{u.username}}</td><td>{{u.display_name}}</td><td>{{u.roles}}</td><td>{{u.active}}</td><td><form method='post' action='/v6/users/{{u.id}}/toggle'><button>{{'Zablokuj' if u.active else 'Aktywuj'}}</button></form><form method='post' action='/v6/users/{{u.id}}/password'><input type='password' name='password' placeholder='Nowe hasło (12+ znaków)' required><button>Zmień hasło</button></form></td></tr>{% endfor %}</table></main>''',us=us,people=people)

    @bp.get('/portal')
    @role_required('ministrant','parent')
    def portal():
        with db() as con:
            ids=[r['ministrant_id'] for r in con.execute('SELECT ministrant_id FROM account_ministrants WHERE account_id=?',(session['account_id'],))]
            if not ids: abort(403)
            rows=[]
            for mid in ids:
                p=con.execute('SELECT first_name,last_name FROM ministrants WHERE id=?',(mid,)).fetchone()
                pts=con.execute('SELECT COALESCE(SUM(points_delta),0) n FROM points_ledger WHERE ministrant_id=?',(mid,)).fetchone()['n']
                att=con.execute('SELECT COUNT(*) n FROM attendance WHERE ministrant_id=?',(mid,)).fetchone()['n']
                rows.append((p['first_name']+' '+p['last_name'],pts,att))
        return render_template_string(BASE+'''<h1>Portal {{'rodzica' if 'parent' in roles else 'ministranta'}}</h1><table><tr><th>Ministrant</th><th>Punkty łącznie</th><th>Obecności</th></tr>{% for r in rows %}<tr><td>{{r[0]}}</td><td>{{r[1]}}</td><td>{{r[2]}}</td></tr>{% endfor %}</table><p class="muted">Widoczne są wyłącznie profile jawnie powiązane z tym kontem.</p></main>''',rows=rows,roles=roles())

    @bp.get('/rankings')
    @login_required
    def rankings():
        start=request.args.get('start',date(date.today().year,1,1).isoformat()); end=request.args.get('end',date.today().isoformat()); period=request.args.get('period','custom')
        if period!='custom':
            y=date.today().year; m=date.today().month
            if period=='month': start=date(y,m,1).isoformat(); end=date.today().isoformat()
            elif period=='quarter': q=(m-1)//3; start=date(y,q*3+1,1).isoformat(); end=date.today().isoformat()
            elif period=='year': start=date(y,1,1).isoformat(); end=date.today().isoformat()
            elif period=='season':
                with db() as con: s=con.execute("SELECT starts_on,ends_on FROM seasons WHERE status='active' ORDER BY id DESC LIMIT 1").fetchone()
                if s: start,end=s['starts_on'],min(s['ends_on'],date.today().isoformat())
        if end<start: abort(400)
        with db() as con:
            people=con.execute('''SELECT m.id,m.first_name,m.last_name,COALESCE(g.name,'—') group_name,COALESCE(SUM(l.points_delta),0) points FROM ministrants m LEFT JOIN ministrant_group_history gh ON gh.ministrant_id=m.id AND gh.valid_to IS NULL LEFT JOIN groups_v6 g ON g.id=gh.group_id LEFT JOIN points_ledger l ON l.ministrant_id=m.id AND substr(l.created_at,1,10) BETWEEN ? AND ? WHERE m.active=1 GROUP BY m.id ORDER BY points DESC,m.last_name,m.first_name''',(start,end)).fetchall()
            groups=con.execute('''SELECT g.name,COUNT(DISTINCT m.id) people,COALESCE(SUM(l.points_delta),0) points FROM groups_v6 g LEFT JOIN ministrant_group_history gh ON gh.group_id=g.id AND gh.valid_to IS NULL LEFT JOIN ministrants m ON m.id=gh.ministrant_id AND m.active=1 LEFT JOIN points_ledger l ON l.ministrant_id=m.id AND substr(l.created_at,1,10) BETWEEN ? AND ? WHERE g.active=1 GROUP BY g.id ORDER BY CASE WHEN COUNT(DISTINCT m.id)=0 THEN 0 ELSE SUM(l.points_delta)*1.0/COUNT(DISTINCT m.id) END DESC''',(start,end)).fetchall()
        return render_template_string(BASE+'''<h1>Rankingi i statystyki</h1><form><select name="period"><option value="month">Miesiąc bieżący</option><option value="quarter">Kwartał</option><option value="year">Rok</option><option value="season">Aktywny sezon</option><option value="custom">Własny zakres</option></select><input type="date" name="start" value="{{start}}"><input type="date" name="end" value="{{end}}"><button>Filtruj</button></form><p>{{start}} — {{end}}</p><h2>Ranking indywidualny</h2><table><tr><th>#</th><th>Ministrant</th><th>Grupa</th><th>Punkty</th></tr>{% for p in people %}<tr><td>{{loop.index}}</td><td>{{p.last_name}} {{p.first_name}}</td><td>{{p.group_name}}</td><td>{{p.points}}</td></tr>{% endfor %}</table><h2>Ranking grup (średnia na osobę)</h2><table><tr><th>#</th><th>Grupa</th><th>Osób</th><th>Suma</th><th>Średnia</th></tr>{% for g in groups %}<tr><td>{{loop.index}}</td><td>{{g.name}}</td><td>{{g.people}}</td><td>{{g.points}}</td><td>{{'%.2f'|format(g.points/g.people if g.people else 0)}}</td></tr>{% endfor %}</table><p><a href="/v6/export/points.xlsx?start={{start}}&end={{end}}">Pobierz Excel punktów</a> <a href="/v6/export/points.csv?start={{start}}&end={{end}}">Pobierz CSV</a></p></main>''',people=people,groups=groups,start=start,end=end)

    @bp.get('/export/points.csv')
    @login_required
    def points_csv():
        start=request.args.get('start','2000-01-01'); end=request.args.get('end','2999-12-31')
        with db() as con: rows=con.execute('SELECT m.last_name,m.first_name,l.created_at,l.points_delta,l.reason_code,l.description FROM points_ledger l JOIN ministrants m ON m.id=l.ministrant_id WHERE substr(l.created_at,1,10) BETWEEN ? AND ? ORDER BY l.created_at',(start,end)).fetchall()
        out=io.StringIO(); w=csv.writer(out,delimiter=';'); w.writerow(['Nazwisko','Imię','Data','Punkty','Typ','Opis']); w.writerows([tuple(r) for r in rows]); audit('export_csv','points',None,f'{start}:{end}')
        return send_file(io.BytesIO(('\ufeff'+out.getvalue()).encode('utf-8')),mimetype='text/csv',as_attachment=True,download_name='punkty.csv')
    @bp.get('/export/attendance.csv')
    @login_required
    def attendance_csv():
        with db() as con: rows=con.execute('SELECT m.last_name,m.first_name,s.title,s.starts_at,COALESCE(st.status,CASE WHEN a.id IS NOT NULL THEN "present" ELSE "unknown" END) status FROM services s JOIN ministrants m LEFT JOIN attendance a ON a.service_id=s.id AND a.ministrant_id=m.id LEFT JOIN service_attendance_status st ON st.service_id=s.id AND st.ministrant_id=m.id ORDER BY s.starts_at,m.last_name').fetchall()
        out=io.StringIO(); w=csv.writer(out,delimiter=';'); w.writerow(['Nazwisko','Imię','Wydarzenie','Data','Status']); w.writerows([tuple(r) for r in rows]); audit('export_csv','attendance')
        return send_file(io.BytesIO(('\ufeff'+out.getvalue()).encode('utf-8')),mimetype='text/csv',as_attachment=True,download_name='frekwencja.csv')
    @bp.get('/export/attendance.xlsx')
    @login_required
    def attendance_xlsx():
        from openpyxl import Workbook
        from openpyxl.styles import Font,PatternFill,Alignment
        with db() as con: rows=con.execute('SELECT m.last_name,m.first_name,s.title,s.starts_at,COALESCE(st.status,CASE WHEN a.id IS NOT NULL THEN "present" ELSE "unknown" END) status FROM services s JOIN ministrants m LEFT JOIN attendance a ON a.service_id=s.id AND a.ministrant_id=m.id LEFT JOIN service_attendance_status st ON st.service_id=s.id AND st.ministrant_id=m.id ORDER BY s.starts_at,m.last_name').fetchall()
        wb=Workbook(); ws=wb.active; ws.title='Frekwencja'; ws.append(['Nazwisko','Imię','Wydarzenie','Data','Status'])
        for r in rows: ws.append(list(r))
        for c in ws[1]: c.font=Font(bold=True,color='FFFFFF'); c.fill=PatternFill('solid',fgColor='17365D'); c.alignment=Alignment(horizontal='center')
        for col,width in {'A':24,'B':20,'C':36,'D':22,'E':18}.items(): ws.column_dimensions[col].width=width
        ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions; bio=io.BytesIO(); wb.save(bio); bio.seek(0); audit('export_xlsx','attendance')
        return send_file(bio,mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',as_attachment=True,download_name='frekwencja.xlsx')

    @bp.get('/export/points.xlsx')
    @login_required
    def points_xlsx():
        from openpyxl import Workbook
        from openpyxl.styles import Font,PatternFill,Alignment
        start=request.args.get('start','2000-01-01'); end=request.args.get('end','2999-12-31')
        with db() as con: rows=con.execute('SELECT m.last_name,m.first_name,l.created_at,l.points_delta,l.reason_code,l.description FROM points_ledger l JOIN ministrants m ON m.id=l.ministrant_id WHERE substr(l.created_at,1,10) BETWEEN ? AND ? ORDER BY l.created_at',(start,end)).fetchall()
        wb=Workbook(); ws=wb.active; ws.title='Punkty'; ws.append(['Nazwisko','Imię','Data','Punkty','Typ','Opis'])
        for r in rows: ws.append(list(r))
        for c in ws[1]: c.font=Font(bold=True,color='FFFFFF'); c.fill=PatternFill('solid',fgColor='17365D'); c.alignment=Alignment(horizontal='center')
        for col,width in {'A':24,'B':20,'C':22,'D':12,'E':20,'F':48}.items(): ws.column_dimensions[col].width=width
        ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions; bio=io.BytesIO(); wb.save(bio); bio.seek(0); audit('export_xlsx','points',None,f'{start}:{end}')
        return send_file(bio,mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',as_attachment=True,download_name='punkty.xlsx')

    @bp.post('/ranks')
    @role_required('admin')
    def add_rank():
        name=request.form.get('name','').strip(); order=int(request.form.get('sort_order',0))
        if not name: abort(400)
        with db() as con: con.execute('INSERT INTO ranks_v6(name,sort_order) VALUES(?,?)',(name,order))
        audit('rank_created','rank',name); flash('Dodano stopień.'); return redirect(url_for('v6x.history'))

    @bp.route('/history', methods=['GET','POST'])
    @role_required('admin','animator')
    def history():
        if request.method=='POST':
            mid=int(request.form['ministrant_id']); rid=int(request.form['rank_id']); day=request.form.get('valid_from') or date.today().isoformat()
            with db() as con:
                con.execute('UPDATE ministrant_rank_history SET valid_to=? WHERE ministrant_id=? AND valid_to IS NULL',(day,mid))
                con.execute('INSERT INTO ministrant_rank_history(ministrant_id,rank_id,valid_from,source) VALUES(?,?,?,?)',(mid,rid,day,'manual_admin'))
            audit('rank_assigned','ministrant',mid,f'rank_id={rid}; from={day}'); flash('Zapisano awans i historię stopni.'); return redirect(url_for('v6x.history'))
        with db() as con:
            people=con.execute('SELECT id,first_name,last_name FROM ministrants ORDER BY last_name,first_name').fetchall()
            ranks=con.execute('SELECT id,name FROM ranks_v6 WHERE active=1 ORDER BY sort_order,name').fetchall()
            rh=con.execute('SELECT h.valid_from,h.valid_to,m.first_name,m.last_name,r.name rank_name FROM ministrant_rank_history h JOIN ministrants m ON m.id=h.ministrant_id JOIN ranks_v6 r ON r.id=h.rank_id ORDER BY h.valid_from DESC LIMIT 300').fetchall()
            gh=con.execute('SELECT h.valid_from,h.valid_to,m.first_name,m.last_name,g.name group_name FROM ministrant_group_history h JOIN ministrants m ON m.id=h.ministrant_id JOIN groups_v6 g ON g.id=h.group_id ORDER BY h.valid_from DESC LIMIT 300').fetchall()
            ch=con.execute('SELECT a.valid_from,a.valid_to,m.first_name,m.last_name,c.uid,c.status FROM card_assignments a JOIN ministrants m ON m.id=a.ministrant_id JOIN cards_v6 c ON c.id=a.card_id ORDER BY a.valid_from DESC LIMIT 300').fetchall()
        tpl=BASE+"""<h1>Historia awansów, grup i kart</h1><h2>Dodaj stopień</h2><form method='post' action='/v6/ranks'><input name='name' placeholder='Nazwa stopnia' required><input name='sort_order' type='number' value='0'><button>Dodaj stopień</button></form><h2>Dodaj awans</h2><form method='post'><select name='ministrant_id' required>{% for p in people %}<option value='{{p.id}}'>{{p.last_name}} {{p.first_name}}</option>{% endfor %}</select><select name='rank_id' required>{% for r in ranks %}<option value='{{r.id}}'>{{r.name}}</option>{% endfor %}</select><input type='date' name='valid_from' value='{{today}}'><button>Zapisz awans</button></form><h2>Historia stopni</h2><table><tr><th>Ministrant</th><th>Stopień</th><th>Od</th><th>Do</th></tr>{% for r in rh %}<tr><td>{{r.last_name}} {{r.first_name}}</td><td>{{r.rank_name}}</td><td>{{r.valid_from}}</td><td>{{r.valid_to or 'Aktualny'}}</td></tr>{% endfor %}</table><h2>Historia grup</h2><table><tr><th>Ministrant</th><th>Grupa</th><th>Od</th><th>Do</th></tr>{% for r in gh %}<tr><td>{{r.last_name}} {{r.first_name}}</td><td>{{r.group_name}}</td><td>{{r.valid_from}}</td><td>{{r.valid_to or 'Aktualna'}}</td></tr>{% endfor %}</table><h2>Historia kart NFC</h2><table><tr><th>Ministrant</th><th>UID</th><th>Status</th><th>Od</th><th>Do</th></tr>{% for r in ch %}<tr><td>{{r.last_name}} {{r.first_name}}</td><td>{{r.uid}}</td><td>{{r.status}}</td><td>{{r.valid_from}}</td><td>{{r.valid_to or 'Aktywna'}}</td></tr>{% endfor %}</table></main>"""
        return render_template_string(tpl,people=people,ranks=ranks,rh=rh,gh=gh,ch=ch,today=date.today().isoformat())

    @bp.post('/users/<int:uid>/toggle')
    @role_required('admin')
    def user_toggle(uid):
        with db() as con:
            row=con.execute('SELECT active FROM accounts WHERE id=?',(uid,)).fetchone()
            if not row: abort(404)
            con.execute('UPDATE accounts SET active=? WHERE id=?',(0 if row['active'] else 1,uid))
        audit('account_status_changed','account',uid); return redirect(url_for('v6x.users'))

    @bp.post('/users/<int:uid>/password')
    @role_required('admin')
    def user_password(uid):
        pw=request.form.get('password','')
        if len(pw)<12: abort(400,'Hasło musi mieć co najmniej 12 znaków.')
        with db() as con: con.execute('UPDATE accounts SET password_hash=? WHERE id=?',(generate_password_hash(pw),uid))
        audit('account_password_reset','account',uid); flash('Hasło zostało zmienione.'); return redirect(url_for('v6x.users'))

    @bp.get('/audit')
    @role_required('admin')
    def audit_page():
        with db() as con: rows=con.execute('SELECT * FROM audit_log_v6 ORDER BY id DESC LIMIT 500').fetchall()
        return render_template_string(BASE+'''<h1>Dziennik audytowy</h1><table><tr><th>Data</th><th>Użytkownik</th><th>Akcja</th><th>Obiekt</th><th>Szczegóły</th></tr>{% for r in rows %}<tr><td>{{r.created_at}}</td><td>{{r.username}}</td><td>{{r.action}}</td><td>{{r.object_type}} {{r.object_id}}</td><td>{{r.details}}</td></tr>{% endfor %}</table></main>''',rows=rows)

    def create_backup(prefix='ministranci'):
        target=Path(app.config.get('BACKUP_DIR',Path(db_path).parent/'backups')); target.mkdir(parents=True,exist_ok=True)
        dest=target/f"{prefix}_{datetime.now():%Y%m%d_%H%M%S}.db"
        with db() as con:
            dst=sqlite3.connect(dest); con.backup(dst); dst.close()
        # Keep the latest 30 scheduled/manual backups; never delete the live database.
        old=sorted(target.glob('ministranci_*.db'),key=lambda p:p.stat().st_mtime,reverse=True)
        for f in old[30:]:
            try: f.unlink()
            except OSError: pass
        return dest

    def restore_backup(filename):
        target=(Path(app.config.get('BACKUP_DIR',Path(db_path).parent/'backups'))/Path(filename).name).resolve()
        root=Path(app.config.get('BACKUP_DIR',Path(db_path).parent/'backups')).resolve()
        if target.parent != root or not target.is_file(): raise ValueError('Nieprawidłowy plik kopii.')
        check=sqlite3.connect(f'file:{target}?mode=ro',uri=True)
        valid=check.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ministrants'").fetchone(); check.close()
        if not valid: raise ValueError('Plik nie zawiera bazy Ministranci NFC.')
        create_backup('pre_restore')
        temp=Path(str(db_path)+'.restore.tmp')
        src=sqlite3.connect(f'file:{target}?mode=ro',uri=True); dst=sqlite3.connect(temp); src.backup(dst); dst.close(); src.close()
        os.replace(temp,db_path)

    @bp.route('/backup',methods=['GET','POST'])
    @role_required('admin')
    def backup():
        target=Path(app.config.get('BACKUP_DIR',Path(db_path).parent/'backups')); target.mkdir(parents=True,exist_ok=True)
        if request.method=='POST':
            dest=create_backup(); audit('backup_created','database',dest.name); flash(f'Utworzono kopię: {dest.name}')
        files=sorted(target.glob('ministranci_*.db'),reverse=True)
        return render_template_string(BASE+'''<h1>Kopie zapasowe</h1><form method="post"><button>Utwórz kopię teraz</button></form><p class="muted">Kopie są tworzone spójną metodą SQLite backup API. Przywrócenie najpierw tworzy kopię bezpieczeństwa aktualnej bazy.</p><table><tr><th>Plik</th><th>Rozmiar</th><th>Operacja</th></tr>{% for f in files %}<tr><td>{{f.name}}</td><td>{{f.stat().st_size}} B</td><td><form method="post" action="/v6/backup/restore" onsubmit="return confirm('Przywrócić tę bazę? Aktualna baza zostanie zachowana w kopii pre_restore.')"><input type="hidden" name="filename" value="{{f.name}}"><button>Przywróć</button></form></td></tr>{% endfor %}</table></main>''',files=files)

    @bp.post('/backup/restore')
    @role_required('admin')
    def backup_restore():
        try: restore_backup(request.form.get('filename',''))
        except Exception as exc: flash(f'Nie udało się przywrócić kopii: {exc}'); return redirect(url_for('v6x.backup'))
        audit('backup_restored','database',request.form.get('filename')); flash('Przywrócono kopię. Bieżąca baza została wcześniej zabezpieczona.'); return redirect(url_for('v6x.backup'))

    @app.after_request
    def audit_admin_mutations(response):
        if request.method == 'POST' and request.path.startswith('/admin/') and request.path != '/admin/login' and response.status_code < 400:
            try: audit('admin_post', 'route', request.path, 'legacy PIN panel mutation')
            except Exception: pass
        return response

    app.register_blueprint(bp,url_prefix='/v6')
    app.extensions['v6_extra_init']=init_extra
    app.extensions['v6_extra_backup_job']=lambda: create_backup()
    app.extensions['v6_extra_audit']=audit
