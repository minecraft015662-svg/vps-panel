#!/usr/bin/env python3
"""NovaHost Panel commands
  python manage.py install [--service]        install requirements + create database (--service: Linux auto-start)
  python manage.py start                      run panel at http://localhost:5000
  python manage.py upgrade <old_panel_folder> upgrade old panel in place (data kept, backup made)
  python manage.py uninstall [--keep-data] [--yes] [--packages]
                                              remove panel. Data is backed up to your home folder first.
                                              --keep-data  keep panel.db + .fernet (users/servers) in place
                                              --packages   also pip-uninstall flask, paramiko, authlib...
  python manage.py backup                     copy panel.db + .fernet to backups/
  python manage.py users                      list users
  python manage.py make-admin <email>         (remove-admin <email> to take away)
  python manage.py reset-admin [pw]           create/reset login admin / admin (or admin / pw)
  python manage.py set-password <email> <pw>  reset a panel login password
"""
import os, sys, shutil, time, subprocess
HERE = os.path.dirname(os.path.abspath(__file__))
CODE = ["app.py", "index.html", "requirements.txt", "manage.py", "README.md"]   # panel.db and .fernet are NEVER touched by upgrade
DATA = ["panel.db", ".fernet"]
SERVICE = "/etc/systemd/system/novahost.service"
PKGS = ["flask", "paramiko", "authlib", "requests", "cryptography"]
py = lambda *a, **k: subprocess.call([sys.executable, *a], **k)

def backup(folder, dest=None):
    d = dest or os.path.join(folder, "backups", time.strftime("%Y%m%d-%H%M%S")); os.makedirs(d, exist_ok=True)
    for f in DATA:
        if os.path.exists(os.path.join(folder, f)): shutil.copy2(os.path.join(folder, f), d)
    print("Backup saved:", d); return d

def pip_install(folder):
    req = os.path.join(folder, "requirements.txt")
    if py("-m", "pip", "install", "-q", "-r", req) != 0:
        print("Retrying with --break-system-packages ...")
        return py("-m", "pip", "install", "-q", "--break-system-packages", "-r", req) == 0
    return True

def install(service=False):
    print("[1/3] Installing requirements...")
    if not pip_install(HERE): sys.exit("Install failed: check internet and that Python 3.9+ is installed.")
    print("[2/3] Creating database...")
    if py("-c", "import app", cwd=HERE) != 0: sys.exit("Database setup failed.")
    if service:
        if not sys.platform.startswith("linux") or os.geteuid() != 0: sys.exit("--service needs Linux and root: sudo python3 manage.py install --service")
        open(SERVICE, "w").write(f"[Unit]\nDescription=NovaHost Panel\nAfter=network.target\n\n[Service]\nWorkingDirectory={HERE}\nExecStart={sys.executable} {HERE}/app.py\nRestart=always\n\n[Install]\nWantedBy=multi-user.target\n")
        subprocess.call("systemctl daemon-reload && systemctl enable --now novahost", shell=True)
        print("[3/3] Service 'novahost' started (auto-starts on boot).")
    else: print("[3/3] Done. Start with: python manage.py start")
    print("Open http://localhost:5000 and register first: first account = Admin.")

def upgrade(dst):
    dst = os.path.abspath(dst)
    if not os.path.isdir(dst): sys.exit("Folder not found: " + dst)
    if dst != HERE:
        backup(dst)
        for f in CODE:
            if os.path.exists(os.path.join(HERE, f)): shutil.copy2(os.path.join(HERE, f), os.path.join(dst, f))
    print("Installing requirements..."); pip_install(dst)
    r = py("-c", "import app; print('Database upgraded, all users and servers kept.')", cwd=dst)
    print("Done. Start with: python app.py" if r == 0 else "Upgrade failed, restore from backups/ folder")

def uninstall(keep, yes, pkgs):
    print("This removes the panel from:", HERE)
    print("User/server data:", "KEPT (--keep-data)" if keep else "DELETED (a backup is saved in your home folder first)")
    if not yes and input("Type YES to continue: ").strip() != "YES": sys.exit("Cancelled, nothing was changed.")
    if not keep and any(os.path.exists(os.path.join(HERE, f)) for f in DATA):
        backup(HERE, os.path.join(os.path.expanduser("~"), "novahost-backup-" + time.strftime("%Y%m%d-%H%M%S")))
    if sys.platform.startswith("linux") and os.path.exists(SERVICE):
        subprocess.call("systemctl disable --now novahost; rm -f " + SERVICE + "; systemctl daemon-reload", shell=True); print("Service removed.")
    rm = ["app.py", "index.html", "requirements.txt", "README.md", "__pycache__"] + ([] if keep else DATA + ["backups"])
    for f in rm:
        p = os.path.join(HERE, f)
        shutil.rmtree(p, True) if os.path.isdir(p) else (os.path.exists(p) and os.remove(p))
    if pkgs: py("-m", "pip", "uninstall", "-y", *PKGS)
    print("Uninstalled. You can now delete this folder." if not keep else "Uninstalled. Data kept: reinstall by copying new files here.")

if __name__ == "__main__":
    a = sys.argv[1:]; fl = [x for x in a if x.startswith("--")]; a = [x for x in a if not x.startswith("--")]
    if not a: sys.exit(__doc__)
    c = a[0]
    if c == "install": install("--service" in fl); sys.exit()
    if c == "uninstall": uninstall("--keep-data" in fl, "--yes" in fl, "--packages" in fl); sys.exit()
    if c == "start": sys.exit(py(os.path.join(HERE, "app.py")))
    if c == "upgrade": upgrade(a[1] if len(a) > 1 else HERE); sys.exit()
    if c == "backup": backup(os.environ.get("NOVA_DATA", HERE)); sys.exit()
    sys.path.insert(0, HERE); import app
    from werkzeug.security import generate_password_hash
    with app.db() as cn:
        if c == "users":
            for u in cn.execute("SELECT id,name,email,provider,is_admin FROM users"): print(u["id"], u["email"], u["name"], u["provider"], "ADMIN" if u["is_admin"] else "")
        elif c in ("make-admin", "remove-admin") and len(a) > 1:
            n = cn.execute("UPDATE users SET is_admin=? WHERE email=?", (int(c == "make-admin"), a[1].lower())).rowcount; print("Updated" if n else "User not found")
        elif c == "reset-admin":
            pw = generate_password_hash(a[1] if len(a) > 1 else "admin")
            if cn.execute("SELECT 1 FROM users WHERE email='admin'").fetchone(): cn.execute("UPDATE users SET pw=?,is_admin=1 WHERE email='admin'", (pw,))
            else: cn.execute("INSERT INTO users(name,email,pw,provider,is_admin) VALUES('admin','admin',?,'local',1)", (pw,))
            print("Login is now: admin /", a[1] if len(a) > 1 else "admin")
        elif c == "set-password" and len(a) > 2:
            n = cn.execute("UPDATE users SET pw=? WHERE email=?", (generate_password_hash(a[2]), a[1].lower())).rowcount; print("Password changed" if n else "User not found")
        else: print(__doc__)
