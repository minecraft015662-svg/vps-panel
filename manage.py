#!/usr/bin/env python3
"""NovaHost Panel command line.
  python manage.py upgrade <old_panel_folder>   upgrade old panel in place (data kept, backup made)
  python manage.py backup                       copy panel.db + .fernet to backups/
  python manage.py users                        list users
  python manage.py make-admin <email>           give admin rights   (remove-admin <email> to take away)
  python manage.py set-password <email> <pw>    reset a panel login password
"""
import os, sys, shutil, time, subprocess
HERE = os.path.dirname(os.path.abspath(__file__))
CODE = ["app.py", "index.html", "requirements.txt", "manage.py", "README.md"]   # panel.db and .fernet are NEVER touched

def backup(folder):
    d = os.path.join(folder, "backups", time.strftime("%Y%m%d-%H%M%S")); os.makedirs(d, exist_ok=True)
    for f in ("panel.db", ".fernet"):
        if os.path.exists(os.path.join(folder, f)): shutil.copy2(os.path.join(folder, f), d)
    print("Backup saved:", d); return d

def upgrade(dst):
    dst = os.path.abspath(dst)
    if not os.path.isdir(dst): sys.exit("Folder not found: " + dst)
    if dst != HERE:
        backup(dst)
        for f in CODE:
            if os.path.exists(os.path.join(HERE, f)): shutil.copy2(os.path.join(HERE, f), os.path.join(dst, f))
    print("Installing requirements...")
    subprocess.call([sys.executable, "-m", "pip", "install", "-q", "-r", os.path.join(dst, "requirements.txt")])
    r = subprocess.call([sys.executable, "-c", "import app; print('Database upgraded, all users and servers kept.')"], cwd=dst)
    print("Done. Start with: python app.py" if r == 0 else "Upgrade failed, restore from backups/ folder")

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a: sys.exit(__doc__)
    if a[0] == "upgrade": upgrade(a[1] if len(a) > 1 else HERE); sys.exit()
    if a[0] == "backup": backup(HERE); sys.exit()
    sys.path.insert(0, HERE); import app
    from werkzeug.security import generate_password_hash
    with app.db() as c:
        if a[0] == "users":
            for u in c.execute("SELECT id,name,email,provider,is_admin FROM users"): print(u["id"], u["email"], u["name"], u["provider"], "ADMIN" if u["is_admin"] else "")
        elif a[0] in ("make-admin", "remove-admin") and len(a) > 1:
            n = c.execute("UPDATE users SET is_admin=? WHERE email=?", (int(a[0] == "make-admin"), a[1].lower())).rowcount; print("Updated" if n else "User not found")
        elif a[0] == "set-password" and len(a) > 2:
            n = c.execute("UPDATE users SET pw=? WHERE email=?", (generate_password_hash(a[2]), a[1].lower())).rowcount; print("Password changed" if n else "User not found")
        else: print(__doc__)
