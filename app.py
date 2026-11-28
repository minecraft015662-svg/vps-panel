import os, sqlite3, shlex, time
from flask import Flask, request, session, jsonify, redirect, send_from_directory, url_for
from werkzeug.security import generate_password_hash, check_password_hash
from authlib.integrations.flask_client import OAuth
from cryptography.fernet import Fernet
import paramiko

BASE = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder="static")
if os.environ.get("NOVA_PROXY") == "1":   # behind nginx: trust forwarded host/https so OAuth redirects are right
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-change-me")
DATA_DIR = os.environ.get("NOVA_DATA", BASE); os.makedirs(DATA_DIR, exist_ok=True)   # nova.sh keeps data in /var/lib/nova-panel
DB = os.path.join(DATA_DIR, "panel.db")
KF = os.path.join(DATA_DIR, ".fernet")
if not os.path.exists(KF):
    open(KF, "wb").write(Fernet.generate_key())
fer = Fernet(open(KF, "rb").read())

def db():
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row; return c
with db() as c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, email TEXT UNIQUE, pw TEXT, provider TEXT, is_admin INT DEFAULT 0);
    CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS servers(id INTEGER PRIMARY KEY, uid INT, name TEXT, host TEXT, port INT, user TEXT, secret TEXT, kind TEXT);""")

# ---------- Settings (stored in DB, editable from Admin panel) ----------
DEFAULT_BG = "https://media3.giphy.com/media/v1.Y2lkPTc5MGI3NjExc2J2bjlwYzBubnl0cG9yNnlud3BiajNvNjZoMmVmbjI1bm02a3E3ZCZlcD12MV9pbnRlcm5hbF9naWZfYnlfaWQmY3Q9Zw/3X0nNZFjUamRcC0zPO/giphy.webp"
SECRETS = ("google_secret", "discord_secret")
def S(k, d=""):
    with db() as c: r = c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
    return r["v"] if r and r["v"] is not None else d
def SS(k):
    v = S(k); return fer.decrypt(v.encode()).decode() if v else ""
def put(k, v):
    with db() as c: c.execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

# ---------- Auto-upgrade: keeps all old data, only adds what is missing ----------
with db() as c:
    if "is_admin" not in [r["name"] for r in c.execute("PRAGMA table_info(users)")]:
        c.execute("ALTER TABLE users ADD COLUMN is_admin INT DEFAULT 0")
    if not c.execute("SELECT 1 FROM users WHERE is_admin=1").fetchone():   # old panel had no admins: oldest user becomes admin
        c.execute("UPDATE users SET is_admin=1 WHERE id=(SELECT MIN(id) FROM users)")
for _k, _e in (("google_id", "GOOGLE_CLIENT_ID"), ("discord_id", "DISCORD_CLIENT_ID")):   # old .env keys move into Admin panel
    if os.environ.get(_e) and not S(_k): put(_k, os.environ[_e])
for _k, _e in (("google_secret", "GOOGLE_CLIENT_SECRET"), ("discord_secret", "DISCORD_CLIENT_SECRET")):
    if os.environ.get(_e) and not S(_k): put(_k, fer.encrypt(os.environ[_e].encode()).decode())

with db() as c:   # fresh install: default admin account  (login: admin / admin, change it after first login)
    if c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"] == 0:
        c.execute("INSERT INTO users(name,email,pw,provider,is_admin) VALUES('admin','admin',?,'local',1)", (generate_password_hash("admin"),))

def default_admin_active():
    with db() as c: u = c.execute("SELECT pw FROM users WHERE email='admin' AND is_admin=1").fetchone()
    return bool(u and u["pw"] and check_password_hash(u["pw"], "admin"))

def client(p):
    o = OAuth(app)
    if p == "google":
        o.register("google", client_id=S("google_id"), client_secret=SS("google_secret"),
            server_metadata_url="https://accounts.google.com/.well-known/openid-configuration", client_kwargs={"scope": "openid email profile"})
    else:
        o.register("discord", client_id=S("discord_id"), client_secret=SS("discord_secret"),
            access_token_url="https://discord.com/api/oauth2/token", authorize_url="https://discord.com/api/oauth2/authorize",
            api_base_url="https://discord.com/api/", client_kwargs={"scope": "identify email"})
    return o.create_client(p)

@app.get("/login/<p>")
def oauth_login(p):
    if p not in ("google", "discord") or not S(p + "_id"): return redirect("/?err=" + p + "_not_configured")
    return client(p).authorize_redirect(url_for("oauth_cb", p=p, _external=True))

@app.get("/auth/<p>")
def oauth_cb(p):
    try:
        cl = client(p); tok = cl.authorize_access_token()
        if p == "google": info = tok.get("userinfo") or cl.userinfo(); name, email = info["name"], info["email"]
        else: info = cl.get("users/@me", token=tok).json(); name, email = info["username"], info.get("email") or f"{info['id']}@discord"
    except Exception:
        return redirect("/?err=" + p + "_login_failed")
    session["uid"] = upsert_user(name, email, p); return redirect("/")

def upsert_user(name, email, provider, pw=None):
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if not u:
            first = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"] == 0  # first user = admin
            c.execute("INSERT INTO users(name,email,pw,provider,is_admin) VALUES(?,?,?,?,?)", (name, email, pw, provider, int(first)))
            u = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        return u["id"]

@app.get("/api/public")
def public():
    return jsonify(name=S("site_name", "NovaHost"), logo=S("logo_url"), bg=S("bg_url") or DEFAULT_BG,
                   google=bool(S("google_id")), discord=bool(S("discord_id")), register=S("allow_register", "1") == "1", default_admin=default_admin_active())

# ---------- Local auth ----------
def uid():
    return session.get("uid")
def need(f):
    def w(*a, **k):
        if not uid(): return jsonify(error="login required"), 401
        return f(*a, **k)
    w.__name__ = f.__name__; return w

@app.post("/api/register")
def register():
    d = request.json; n, e, p = d.get("name", "").strip(), d.get("email", "").strip().lower(), d.get("password", "")
    if not (n and "@" in e and len(p) >= 6): return jsonify(error="Name, valid email and 6+ char password required"), 400
    if S("allow_register", "1") != "1":
        with db() as c: has = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        if has: return jsonify(error="Registration is closed by the admin"), 403
    with db() as c:
        if c.execute("SELECT 1 FROM users WHERE email=?", (e,)).fetchone(): return jsonify(error="Email already registered"), 400
    upsert_user(n, e, "local", generate_password_hash(p))
    return login()

FAILS = {}   # simple brute-force guard: 10 wrong logins per 5 minutes per IP
@app.post("/api/login")
def login():
    d = request.json or {}; now = time.time()
    ip = (request.headers.get("CF-Connecting-IP") or request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote_addr) + "|" + d.get("email", "").strip().lower()
    FAILS[ip] = [t for t in FAILS.get(ip, []) if now - t < 300]
    if len(FAILS[ip]) >= 10: return jsonify(error="Too many attempts. Wait 5 minutes."), 429
    with db() as c: u = c.execute("SELECT * FROM users WHERE email=?", (d.get("email", "").strip().lower(),)).fetchone()
    if not u or not u["pw"] or not check_password_hash(u["pw"], d.get("password", "")):
        FAILS[ip].append(now); return jsonify(error="Wrong username/email or password"), 401
    FAILS.pop(ip, None); session["uid"] = u["id"]; return jsonify(ok=1)

@app.post("/api/logout")
def logout(): session.clear(); return jsonify(ok=1)

@app.get("/api/me")
def me():
    if not uid(): return jsonify(user=None)
    with db() as c: u = c.execute("SELECT name,email,provider,is_admin,pw FROM users WHERE id=?", (uid(),)).fetchone()
    if not u: return jsonify(user=None)
    d = dict(u); d["default_pw"] = bool(d["pw"] and check_password_hash(d.pop("pw"), "admin")); d.pop("pw", None)
    return jsonify(user=d)

@app.post("/api/me/password")
@need
def my_password():
    d = request.json; new = d.get("new", "")
    with db() as c: u = c.execute("SELECT pw FROM users WHERE id=?", (uid(),)).fetchone()
    if u["pw"] and not check_password_hash(u["pw"], d.get("old", "")): return jsonify(error="Current password is wrong"), 400
    if len(new) < 6: return jsonify(error="New password needs 6+ characters"), 400
    with db() as c: c.execute("UPDATE users SET pw=? WHERE id=?", (generate_password_hash(new), uid()))
    return jsonify(ok=1)

# ---------- Servers ----------
def get_srv(i):
    with db() as c: return c.execute("SELECT * FROM servers WHERE id=? AND uid=?", (i, uid())).fetchone()

def ssh_run(s, cmd, stdin=None, timeout=25):
    cl = paramiko.SSHClient(); cl.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    sec = fer.decrypt(s["secret"].encode()).decode()
    kw = dict(hostname=s["host"], port=s["port"], username=s["user"], timeout=10, look_for_keys=False, allow_agent=False)
    if s["kind"] == "key":
        import io
        for K in (paramiko.RSAKey, paramiko.Ed25519Key, paramiko.ECDSAKey):   # RSA, Ed25519 and ECDSA keys
            try: kw["pkey"] = K.from_private_key(io.StringIO(sec)); break
            except Exception: pass
        else: raise ValueError("Invalid or unsupported private key")
    else: kw["password"] = sec
    cl.connect(**kw)
    try:
        i, o, e = cl.exec_command(cmd, timeout=timeout, get_pty=False)
        if stdin: i.write(stdin); i.channel.shutdown_write()
        out, err, code = o.read().decode(errors="replace"), e.read().decode(errors="replace"), o.channel.recv_exit_status()
        return out, err, code
    finally: cl.close()

@app.get("/api/servers")
@need
def servers():
    with db() as c: r = c.execute("SELECT id,name,host,port,user,kind FROM servers WHERE uid=?", (uid(),)).fetchall()
    return jsonify([dict(x) for x in r])

@app.post("/api/servers")
@need
def add_server():
    d = request.json
    if not (d.get("host") and d.get("secret")): return jsonify(error="Host and password/key required"), 400
    with db() as c:
        c.execute("INSERT INTO servers(uid,name,host,port,user,secret,kind) VALUES(?,?,?,?,?,?,?)", (uid(), d.get("name") or d["host"], d["host"],
            int(d.get("port") or 22), d.get("user") or "root", fer.encrypt(d["secret"].encode()).decode(), d.get("kind", "password")))
    return jsonify(ok=1)

@app.delete("/api/servers/<int:i>")
@need
def del_server(i):
    with db() as c: c.execute("DELETE FROM servers WHERE id=? AND uid=?", (i, uid()))
    return jsonify(ok=1)

def guard(f):
    def w(i):
        s = get_srv(i)
        if not s: return jsonify(error="Server not found"), 404
        try: return f(s)
        except Exception as e: return jsonify(error=f"SSH failed: {e}"), 502
    w.__name__ = f.__name__; return w

@app.get("/api/servers/<int:i>/stats")
@need
@guard
def stats(s):
    cmd = ("hostname; uptime -p; awk '/MemTotal/{t=$2}/MemAvailable/{a=$2}END{printf \"%d %d\\n\",t/1024,(t-a)/1024}' /proc/meminfo; "
           "df -P / | awk 'NR==2{printf \"%.1f %.1f\\n\",$2/1048576,$3/1048576}'; cut -d' ' -f1 /proc/loadavg; nproc; . /etc/os-release; echo $PRETTY_NAME")
    o, e, _ = ssh_run(s, cmd); L = o.strip().split("\n")
    mt, mu = map(int, L[2].split()); dt, du = map(float, L[3].split()); cores = int(L[5])
    return jsonify(hostname=L[0], uptime=L[1], ram_total=mt, ram_used=mu, disk_total=dt, disk_used=du,
                   cpu=min(100, round(float(L[4]) / cores * 100)), cores=cores, os=L[6] if len(L) > 6 else "")

@app.post("/api/servers/<int:i>/exec")
@need
@guard
def execute(s):
    o, e, c = ssh_run(s, request.json.get("cmd", "echo hi")); return jsonify(out=o, err=e, code=c)

@app.post("/api/servers/<int:i>/passwd")
@need
@guard
def passwd(s):
    d = request.json; target, pw = d.get("user") or s["user"], d.get("password", "")
    if len(pw) < 6 or ":" in target or "\n" in pw + target: return jsonify(error="Invalid user or password (min 6 chars)"), 400
    o, e, c = ssh_run(s, "chpasswd" if s["user"] == "root" else "sudo -n chpasswd", stdin=f"{target}:{pw}\n")
    if c == 0 and target == s["user"] and s["kind"] == "password":
        with db() as cn: cn.execute("UPDATE servers SET secret=? WHERE id=?", (fer.encrypt(pw.encode()).decode(), s["id"]))
    return jsonify(ok=c == 0, error=e.strip() or None)

@app.post("/api/servers/<int:i>/power")
@need
@guard
def power(s):
    act = request.json.get("action")
    cmd = {"reboot": "nohup sh -c 'sleep 1; reboot' >/dev/null 2>&1 &", "shutdown": "nohup sh -c 'sleep 1; poweroff' >/dev/null 2>&1 &"}.get(act)
    if not cmd: return jsonify(error="bad action"), 400
    ssh_run(s, cmd if s["user"] == "root" else "sudo -n " + cmd); return jsonify(ok=1)

# ---------- Admin ----------
def admin_only(f):
    def w(*a, **k):
        if not uid(): return jsonify(error="login required"), 401
        with db() as c: u = c.execute("SELECT is_admin FROM users WHERE id=?", (uid(),)).fetchone()
        if not u or not u["is_admin"]: return jsonify(error="Admins only"), 403
        return f(*a, **k)
    w.__name__ = f.__name__; return w

@app.get("/api/admin/settings")
@admin_only
def admin_get():
    d = {k: S(k) for k in ("site_name", "logo_url", "bg_url", "google_id", "discord_id")}
    d["allow_register"] = S("allow_register", "1")
    for k in SECRETS: d[k + "_set"] = bool(S(k))
    return jsonify(d)

@app.post("/api/admin/settings")
@admin_only
def admin_set():
    d = request.json
    for k in ("site_name", "logo_url", "bg_url", "google_id", "discord_id", "allow_register"):
        if k in d: put(k, str(d[k]).strip())
    for k in SECRETS:
        if d.get(k): put(k, fer.encrypt(d[k].strip().encode()).decode())   # blank = keep old
    return jsonify(ok=1)

@app.get("/api/admin/users")
@admin_only
def admin_users():
    with db() as c: r = c.execute("SELECT id,name,email,provider,is_admin,(SELECT COUNT(*) FROM servers WHERE uid=users.id) servers FROM users").fetchall()
    return jsonify([dict(x) for x in r])

@app.post("/api/admin/users/<int:i>/admin")
@admin_only
def admin_toggle(i):
    if i == uid(): return jsonify(error="You cannot change your own role"), 400
    with db() as c: c.execute("UPDATE users SET is_admin=1-is_admin WHERE id=?", (i,))
    return jsonify(ok=1)

@app.delete("/api/admin/users/<int:i>")
@admin_only
def admin_del(i):
    if i == uid(): return jsonify(error="You cannot delete yourself"), 400
    with db() as c: c.execute("DELETE FROM servers WHERE uid=?", (i,)); c.execute("DELETE FROM users WHERE id=?", (i,))
    return jsonify(ok=1)

@app.get("/")
def index():
    r = send_from_directory(BASE, "index.html"); r.headers["Cache-Control"] = "no-store"; return r   # updates show instantly

if __name__ == "__main__":
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
    app.run(os.environ.get("NOVA_HOST", "127.0.0.1"), int(os.environ.get("NOVA_PORT", "5000")), debug=False)
