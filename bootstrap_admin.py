#!/usr/bin/env python3
"""Create the first v6 administrator account interactively."""
import getpass, os, sqlite3
from pathlib import Path
from werkzeug.security import generate_password_hash
p=Path(os.getenv('DB_PATH',Path(__file__).parent/'data'/'ministranci.db'))
p.parent.mkdir(parents=True,exist_ok=True)
con=sqlite3.connect(p)
con.executescript('''CREATE TABLE IF NOT EXISTS accounts(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, display_name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at TEXT DEFAULT CURRENT_TIMESTAMP); CREATE TABLE IF NOT EXISTS account_roles(account_id INTEGER NOT NULL REFERENCES accounts(id), role TEXT NOT NULL CHECK(role IN ('admin','animator','ministrant','parent')), PRIMARY KEY(account_id,role));''')
username=input('Login administratora: ').strip()
name=input('Nazwa wyświetlana: ').strip()
pw=getpass.getpass('Hasło (min. 12 znaków): ')
if len(pw)<12: raise SystemExit('Hasło musi mieć co najmniej 12 znaków.')
cur=con.execute('INSERT INTO accounts(username,password_hash,display_name) VALUES(?,?,?)',(username,generate_password_hash(pw),name))
con.execute("INSERT INTO account_roles(account_id,role) VALUES(?,'admin')",(cur.lastrowid,))
con.commit(); con.close(); print('Utworzono konto administratora.')
