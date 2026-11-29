import os, sqlite3, shlex, time, re, secrets, threading, json
from concurrent.futures import ThreadPoolExecutor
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

with db() as c:   # nodes (host machines running Incus) and VPS (containers on a node)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS nodes(id INTEGER PRIMARY KEY, uid INT, name TEXT, ip TEXT, port INT DEFAULT 22, status TEXT DEFAULT 'pending', driver TEXT DEFAULT '', msg TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS vps(id INTEGER PRIMARY KEY, uid INT, node_id INT, label TEXT, image TEXT, cpu INT, ram INT, disk INT, port INT, pw TEXT, status TEXT DEFAULT 'creating', msg TEXT DEFAULT '', nesting INT DEFAULT 0);""")
    if "bg_url" not in [r["name"] for r in c.execute("PRAGMA table_info(users)")]:
        c.execute("ALTER TABLE users ADD COLUMN bg_url TEXT DEFAULT ''")
    c.execute("UPDATE vps SET status='error', msg='Interrupted by a panel restart. Press Reinstall to retry.' WHERE status IN ('creating','reinstalling')")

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
    with db() as c: u = c.execute("SELECT name,email,provider,is_admin,pw,bg_url FROM users WHERE id=?", (uid(),)).fetchone()
    if not u: return jsonify(user=None)
    d = dict(u); d["default_pw"] = bool(d["pw"] and check_password_hash(d.pop("pw"), "admin")); d.pop("pw", None)
    return jsonify(user=d)

@app.post("/api/me/background")
@need
def my_bg():   # personal wallpaper for the servers / nodes / VPS pages (blank = use the admin's wallpaper)
    u = ((request.json or {}).get("url") or "").strip()
    if u and not re.fullmatch(r"https?://[^\s\"'()\\]{4,900}", u): return jsonify(error="Paste a direct http(s) link to an image or GIF"), 400
    with db() as c: c.execute("UPDATE users SET bg_url=? WHERE id=?", (u, uid()))
    return jsonify(ok=1)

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

def collect_stats(s):
    cmd = ("hostname; uptime -p; awk '/MemTotal/{t=$2}/MemAvailable/{a=$2}END{printf \"%d %d\\n\",t/1024,(t-a)/1024}' /proc/meminfo; "
           "df -P / | awk 'NR==2{printf \"%.1f %.1f\\n\",$2/1048576,$3/1048576}'; cut -d' ' -f1 /proc/loadavg; nproc; . /etc/os-release; echo $PRETTY_NAME")
    o, e, _ = ssh_run(s, cmd); L = o.strip().split("\n")
    mt, mu = map(int, L[2].split()); dt, du = map(float, L[3].split()); cores = int(L[5])
    return dict(hostname=L[0], uptime=L[1], ram_total=mt, ram_used=mu, disk_total=dt, disk_used=du,
                cpu=min(100, round(float(L[4]) / cores * 100)), cores=cores, os=L[6] if len(L) > 6 else "")

@app.get("/api/servers/<int:i>/stats")
@need
@guard
def stats(s):
    return jsonify(collect_stats(s))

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

# ---------- Nodes + VPS (Incus containers, Proxmox-style) ----------
# A node is a Debian/Ubuntu machine. The panel logs in with its own SSH key (you add it with one command),
# installs Incus there, then creates VPS (system containers) with their own SSH port that Termius can reach.
IMAGES = {"ubuntu/24.04": "Ubuntu 24.04", "ubuntu/22.04": "Ubuntu 22.04", "debian/12": "Debian 12", "debian/11": "Debian 11",
          "almalinux/9": "AlmaLinux 9", "rockylinux/9": "Rocky Linux 9"}

SETUP_SH = r'''#!/usr/bin/env bash
export DEBIAN_FRONTEND=noninteractive
fail() { echo "NOVA_SETUP_FAILED: $1"; exit 1; }
trap 'fail "a step failed, see the lines above"' ERR
set -eE
command -v apt-get >/dev/null 2>&1 || fail "Only Debian/Ubuntu nodes are supported"
echo "[1/4] Updating package lists..."
apt-get update -y
apt-get install -y curl ca-certificates iproute2 gnupg
echo "[2/4] Installing Incus..."
if ! command -v incus >/dev/null 2>&1; then
  if ! apt-get install -y incus; then
    . /etc/os-release
    mkdir -p /etc/apt/keyrings
    curl -fsSL https://pkgs.zabbly.com/key.asc -o /etc/apt/keyrings/zabbly.asc
    cat > /etc/apt/sources.list.d/zabbly-incus-stable.sources <<EOT
Enabled: yes
Types: deb
URIs: https://pkgs.zabbly.com/incus/stable
Suites: ${VERSION_CODENAME}
Components: main
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/zabbly.asc
EOT
    apt-get update -y
    apt-get install -y incus
  fi
fi
echo "[3/4] Starting Incus..."
systemctl enable --now incus.socket incus.service >/dev/null 2>&1 || systemctl enable --now incus >/dev/null 2>&1 || true
for i in $(seq 1 20); do incus info >/dev/null 2>&1 && break; sleep 2; done
incus info >/dev/null 2>&1 || fail "Incus is not answering (this VPS may not support containers/virtualization)"
if [ -z "$(incus storage list -f csv 2>/dev/null)" ]; then incus admin init --minimal; fi
echo "[4/4] Network..."
sysctl -w net.ipv4.ip_forward=1 >/dev/null
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  ufw allow in on incusbr0 >/dev/null; ufw route allow in on incusbr0 >/dev/null; ufw route allow out on incusbr0 >/dev/null
fi
echo NOVA_SETUP_DONE
'''

SSH_SH = r'''for i in $(seq 1 40); do getent hosts cloudflare.com >/dev/null 2>&1 && break; sleep 2; done
if ! [ -x /usr/sbin/sshd ]; then
  if command -v apt-get >/dev/null 2>&1; then export DEBIAN_FRONTEND=noninteractive; apt-get update -qq && apt-get install -y -qq openssh-server
  elif command -v dnf >/dev/null 2>&1; then dnf install -y -q openssh-server
  fi
fi
[ -x /usr/sbin/sshd ] || { echo "OpenSSH could not be installed inside the VPS (no internet?)"; exit 1; }
mkdir -p /run/sshd /etc/ssh/sshd_config.d
printf 'PermitRootLogin yes\nPasswordAuthentication yes\nUseDNS no\n' > /etc/ssh/sshd_config.d/00-nova.conf
grep -q '^Include /etc/ssh/sshd_config.d' /etc/ssh/sshd_config 2>/dev/null || sed -i '1i Include /etc/ssh/sshd_config.d/*.conf' /etc/ssh/sshd_config
ssh-keygen -A >/dev/null 2>&1
(systemctl enable ssh >/dev/null 2>&1 && systemctl restart ssh) || (systemctl enable sshd >/dev/null 2>&1 && systemctl restart sshd) || service ssh restart || /usr/sbin/sshd
'''

def upd(table, i, **kw):   # table/column names are fixed strings from this file, never user input
    with db() as c: c.execute(f"UPDATE {table} SET " + ",".join(k + "=?" for k in kw) + " WHERE id=?", (*kw.values(), i))

def node_key():   # one SSH key for the whole panel; the private half never leaves the panel database (encrypted)
    if not S("node_key"):
        from cryptography.hazmat.primitives.asymmetric import ed25519
        from cryptography.hazmat.primitives import serialization as ser
        k = ed25519.Ed25519PrivateKey.generate()
        put("node_key", fer.encrypt(k.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.OpenSSH, ser.NoEncryption())).decode())
        put("node_pub", k.public_key().public_bytes(ser.Encoding.OpenSSH, ser.PublicFormat.OpenSSH).decode() + " nova-panel")
    return S("node_key"), S("node_pub")

def node_srv(n): return {"host": n["ip"], "port": n["port"], "user": "root", "secret": node_key()[0], "kind": "key"}

def authorize_cmd():
    pub = node_key()[1]
    return (f"mkdir -p ~/.ssh && chmod 700 ~/.ssh && {{ grep -qxF '{pub}' ~/.ssh/authorized_keys 2>/dev/null || echo '{pub}' >> ~/.ssh/authorized_keys; }}"
            " && chmod 600 ~/.ssh/authorized_keys && echo NODE_KEY_ADDED")

def get_node(i):
    with db() as c: return c.execute("SELECT * FROM nodes WHERE id=? AND uid=?", (i, uid())).fetchone()

def node_json(n):
    d = {k: n[k] for k in ("id", "name", "ip", "port", "status", "driver", "msg")}
    d["command"] = authorize_cmd() if n["status"] == "pending" else ""
    with db() as c: d["vps"] = c.execute("SELECT COUNT(*) n FROM vps WHERE node_id=?", (n["id"],)).fetchone()["n"]
    return d

def num(d, k, lo, hi, dflt):
    try: x = int(d.get(k) or dflt)
    except (TypeError, ValueError): raise ValueError(f"{k} must be a number")
    if not lo <= x <= hi: raise ValueError(f"{k} must be between {lo} and {hi}")
    return x

@app.get("/api/nodes")
@need
def nodes_list():
    with db() as c: r = c.execute("SELECT * FROM nodes WHERE uid=? ORDER BY id", (uid(),)).fetchall()
    return jsonify([node_json(n) for n in r])

@app.post("/api/nodes")
@need
def add_node():
    d = request.json or {}; name = (d.get("name") or "").strip()[:40]; ip = (d.get("ip") or "").strip()
    try: port = int(d.get("port") or 22)
    except ValueError: port = 0
    if not name or not re.fullmatch(r"[A-Za-z0-9.\-]{3,100}", ip) or not 1 <= port <= 65535:
        return jsonify(error="Node name, a valid IP/hostname and SSH port are required"), 400
    with db() as c: nid = c.execute("INSERT INTO nodes(uid,name,ip,port) VALUES(?,?,?,?)", (uid(), name, ip, port)).lastrowid
    return jsonify(ok=1, id=nid)

@app.delete("/api/nodes/<int:i>")
@need
def del_node(i):
    n = get_node(i)
    if not n: return jsonify(error="Node not found"), 404
    with db() as c:
        if c.execute("SELECT 1 FROM vps WHERE node_id=?", (i,)).fetchone(): return jsonify(error="Delete the VPS on this node first"), 400
        c.execute("DELETE FROM nodes WHERE id=?", (i,))
    return jsonify(ok=1)

def start_setup(n, s):   # runs in the background on the node; the panel just reads its log
    ssh_run(s, "cat > /root/.nova-node-setup.sh", stdin=SETUP_SH, timeout=20)
    ssh_run(s, "rm -f /var/log/nova-node-setup.log; setsid nohup bash /root/.nova-node-setup.sh >/var/log/nova-node-setup.log 2>&1 </dev/null & echo started", timeout=20)
    upd("nodes", n["id"], status="installing", msg="")

@app.post("/api/nodes/<int:i>/check")
@need
def node_check(i):
    n = get_node(i)
    if not n: return jsonify(error="Node not found"), 404
    s = node_srv(n); log = ""
    try:
        o, e, c = ssh_run(s, "id -u", timeout=15)
        if o.strip() != "0": raise RuntimeError("SSH works but the user is not root")
    except Exception as ex:
        hint = "Not connected yet. Run the command on the node as root, then wait a few seconds." if n["status"] == "pending" else f"Node not reachable: {str(ex)[:120]}"
        return jsonify(node=node_json(n), online=False, hint=hint, log="")
    try:
        if n["status"] == "pending": start_setup(n, s)
        elif n["status"] == "installing":
            o, e, c = ssh_run(s, "tail -n 40 /var/log/nova-node-setup.log 2>/dev/null; echo; pgrep -f '[n]ova-node-setup.sh' >/dev/null && echo NOVA_RUNNING", timeout=15)
            log = "\n".join(l for l in o.splitlines() if l.strip() and l != "NOVA_RUNNING")[-1500:]
            if "NOVA_SETUP_DONE" in o:
                drv = ssh_run(s, "incus storage show default 2>/dev/null | awk '/^driver:/{print $2; exit}'", timeout=15)[0].strip()
                upd("nodes", i, status="ready", driver=drv or "dir", msg="")
            elif "NOVA_SETUP_FAILED" in o: upd("nodes", i, status="error", msg=log.splitlines()[-1][:300])
            elif "NOVA_RUNNING" not in o: upd("nodes", i, status="error", msg="Setup stopped unexpectedly. Press Retry setup.")
    except Exception as ex:
        return jsonify(node=node_json(get_node(i)), online=True, hint=f"Check failed: {str(ex)[:120]}", log=log)
    return jsonify(node=node_json(get_node(i)), online=True, hint="", log=log)

@app.post("/api/nodes/<int:i>/setup")
@need
def node_setup(i):
    n = get_node(i)
    if not n: return jsonify(error="Node not found"), 404
    try: start_setup(n, node_srv(n))
    except Exception as e: return jsonify(error=f"SSH failed: {str(e)[:150]}"), 502
    return jsonify(ok=1)

@app.get("/api/nodes/<int:i>/stats")
@need
def node_stats(i):
    n = get_node(i)
    if not n: return jsonify(error="Node not found"), 404
    try: return jsonify(collect_stats(node_srv(n)))
    except Exception as e: return jsonify(error=f"SSH failed: {e}"), 502

# ----- VPS -----
def inc(s, cmd, **kw):
    o, e, c = ssh_run(s, cmd, **kw)
    if c != 0: raise RuntimeError((e.strip() or o.strip() or f"command failed ({c})")[-300:])
    return o

def port_busy(s, port): return bool(ssh_run(s, f"ss -ltnH 'sport = :{int(port)}'", timeout=15)[0].strip())
def fw_open(s, port): ssh_run(s, f"command -v ufw >/dev/null 2>&1 && ufw status | grep -q 'Status: active' && ufw allow {int(port)}/tcp >/dev/null; true", timeout=20)
def fw_close(s, port): ssh_run(s, f"command -v ufw >/dev/null 2>&1 && ufw status | grep -q 'Status: active' && ufw delete allow {int(port)}/tcp >/dev/null; true", timeout=20)
def rand_pw(): return "".join(secrets.choice("abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(14))
def fwd(port): return f"proxy listen=tcp:0.0.0.0:{int(port)} connect=tcp:127.0.0.1:22"

def free_port(n):
    with db() as c: used = {r["port"] for r in c.execute("SELECT port FROM vps WHERE node_id=?", (n["id"],))}
    while True:
        p = 20000 + secrets.randbelow(20000)
        if p not in used and p != n["port"]: return p

def build_vps(vid, replace=False):   # background thread: create (or wipe + recreate) the container
    with db() as c:
        v = c.execute("SELECT * FROM vps WHERE id=?", (vid,)).fetchone()
        n = c.execute("SELECT * FROM nodes WHERE id=?", (v["node_id"],)).fetchone()
    s, nm = node_srv(n), f"nova-{vid}"
    try:
        if v["image"] not in IMAGES: raise RuntimeError("Unknown OS image")
        pw = fer.decrypt(v["pw"].encode()).decode()
        if replace:
            upd("vps", vid, msg="Removing the old system...")
            ssh_run(s, f"incus delete -f {nm}", timeout=180)
        if port_busy(s, v["port"]): raise RuntimeError(f"Port {v['port']} is already in use on the node. Choose another port.")
        upd("vps", vid, msg="Downloading the OS image and creating the VPS (1-3 min)...")
        cmd = f"incus launch images:{v['image']} {nm} -c limits.cpu={v['cpu']} -c limits.memory={v['ram']}MiB"
        if v["nesting"]: cmd += " -c security.nesting=true"
        if n["driver"] not in ("", "dir"): cmd += f" -d root,size={v['disk']}GiB"   # dir storage cannot enforce disk size
        inc(s, cmd, timeout=900)
        inc(s, f"incus config device add {nm} ssh {fwd(v['port'])}")
        upd("vps", vid, msg="Setting up SSH inside the VPS...")
        inc(s, f"incus exec {nm} -- sh -s", stdin=SSH_SH, timeout=300)
        inc(s, f"incus exec {nm} -- chpasswd", stdin=f"root:{pw}\n", timeout=30)
        fw_open(s, v["port"])
        upd("vps", vid, status="running", msg="")
    except Exception as ex:
        try: ssh_run(s, f"incus delete -f {nm}", timeout=120)
        except Exception: pass
        upd("vps", vid, status="error", msg=str(ex)[:300])

def live_map(n):   # one SSH call per node: state of every container
    try:
        o, e, c = ssh_run(node_srv(n), "incus list --format json", timeout=15); out = {}
        for x in json.loads(o): out[x["name"]] = {"state": (x.get("status") or "").lower(), "mem": round((((x.get("state") or {}).get("memory") or {}).get("usage") or 0) / 1048576)}
        return out
    except Exception: return None

@app.get("/api/vps")
@need
def vps_list():
    with db() as c:
        rows = c.execute("SELECT v.id,v.node_id,v.label,v.image,v.cpu,v.ram,v.disk,v.port,v.status,v.msg,v.nesting,n.name nname,n.ip nip,n.driver FROM vps v JOIN nodes n ON n.id=v.node_id WHERE v.uid=? ORDER BY v.id", (uid(),)).fetchall()
        nodes = c.execute("SELECT * FROM nodes WHERE uid=? AND status='ready'", (uid(),)).fetchall()
    with ThreadPoolExecutor(4) as ex: lm = dict(zip([n["id"] for n in nodes], ex.map(live_map, nodes)))
    out = []
    for r in rows:
        d = dict(r); live = lm.get(r["node_id"])
        if r["status"] in ("creating", "reinstalling", "error"): d["state"] = r["status"]
        elif live is None: d["state"] = "offline"
        else: x = live.get(f"nova-{r['id']}"); d["state"] = x["state"] if x else "missing"; d["mem"] = x["mem"] if x else 0
        out.append(d)
    return jsonify(out)

@app.post("/api/vps")
@need
def create_vps():
    d = request.json or {}
    try:
        n = get_node(int(d.get("node_id") or 0))
        if not n or n["status"] != "ready": return jsonify(error="Choose a node that is Ready"), 400
        label = (d.get("label") or "").strip()[:40] or "My VPS"
        image = d.get("image") if d.get("image") in IMAGES else "ubuntu/24.04"
        cpu, ram, disk = num(d, "cpu", 1, 64, 1), num(d, "ram", 128, 262144, 1024), num(d, "disk", 1, 2000, 10)
        pw = d.get("password") or rand_pw()
        if len(pw) < 6 or "\n" in pw: return jsonify(error="Password needs 6+ characters"), 400
        port = num(d, "port", 1024, 65535, 0) if d.get("port") else free_port(n)
    except (ValueError, TypeError) as e: return jsonify(error=str(e)), 400
    with db() as c:
        if port == n["port"] or c.execute("SELECT 1 FROM vps WHERE node_id=? AND port=?", (n["id"], port)).fetchone(): return jsonify(error="That port is already used on this node"), 400
        vid = c.execute("INSERT INTO vps(uid,node_id,label,image,cpu,ram,disk,port,pw,nesting) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (uid(), n["id"], label, image, cpu, ram, disk, port, fer.encrypt(pw.encode()).decode(), int(bool(d.get("nesting"))))).lastrowid
    threading.Thread(target=build_vps, args=(vid,), daemon=True).start()
    return jsonify(ok=1, id=vid)

def vguard(f):
    def w(i):
        with db() as c:
            v = c.execute("SELECT * FROM vps WHERE id=? AND uid=?", (i, uid())).fetchone()
            n = c.execute("SELECT * FROM nodes WHERE id=?", (v["node_id"],)).fetchone() if v else None
        if not v: return jsonify(error="VPS not found"), 404
        if v["status"] in ("creating", "reinstalling") and f.__name__ != "vps_creds": return jsonify(error="This VPS is still being built"), 409
        try: return f(v, n, node_srv(n))
        except Exception as e: return jsonify(error=str(e)[:300]), 502
    w.__name__ = f.__name__; return w

@app.get("/api/vps/<int:i>/creds")
@need
@vguard
def vps_creds(v, n, s):
    return jsonify(host=n["ip"], port=v["port"], user="root", password=fer.decrypt(v["pw"].encode()).decode())

@app.post("/api/vps/<int:i>/power")
@need
@vguard
def vps_power(v, n, s):
    nm = f"nova-{v['id']}"; a = (request.json or {}).get("action")
    cmd = {"start": f"incus start {nm}", "stop": f"incus stop {nm} --timeout 20 || incus stop {nm} --force",
           "restart": f"incus restart {nm} --timeout 20 || incus restart {nm} --force"}.get(a)
    if not cmd: return jsonify(error="bad action"), 400
    inc(s, cmd, timeout=90); return jsonify(ok=1)

@app.post("/api/vps/<int:i>/passwd")
@need
@vguard
def vps_passwd(v, n, s):
    pw = (request.json or {}).get("password", "")
    if len(pw) < 6 or "\n" in pw: return jsonify(error="Password needs 6+ characters"), 400
    inc(s, f"incus exec nova-{v['id']} -- chpasswd", stdin=f"root:{pw}\n", timeout=30)
    upd("vps", v["id"], pw=fer.encrypt(pw.encode()).decode()); return jsonify(ok=1)

@app.post("/api/vps/<int:i>/port")
@need
@vguard
def vps_port(v, n, s):
    try: p = num(request.json or {}, "port", 1024, 65535, 0)
    except ValueError as e: return jsonify(error=str(e)), 400
    with db() as c: taken = c.execute("SELECT 1 FROM vps WHERE node_id=? AND port=? AND id!=?", (n["id"], p, v["id"])).fetchone()
    if p == n["port"] or taken: return jsonify(error="That port is already used on this node"), 400
    if p == v["port"]: return jsonify(ok=1)
    if port_busy(s, p): return jsonify(error="That port is busy on the node. Choose another one."), 400
    nm = f"nova-{v['id']}"
    inc(s, f"incus config device remove {nm} ssh")
    try: inc(s, f"incus config device add {nm} ssh {fwd(p)}")
    except Exception: inc(s, f"incus config device add {nm} ssh {fwd(v['port'])}"); raise
    fw_open(s, p); fw_close(s, v["port"]); upd("vps", v["id"], port=p); return jsonify(ok=1, port=p)

@app.post("/api/vps/<int:i>/resize")
@need
@vguard
def vps_resize(v, n, s):
    try: d = request.json or {}; cpu, ram, disk = num(d, "cpu", 1, 64, 1), num(d, "ram", 128, 262144, 1024), num(d, "disk", 1, 2000, 10)
    except ValueError as e: return jsonify(error=str(e)), 400
    nm = f"nova-{v['id']}"
    inc(s, f"incus config set {nm} limits.cpu={cpu} limits.memory={ram}MiB")
    if n["driver"] not in ("", "dir"): inc(s, f"incus config device set {nm} root size={disk}GiB || incus config device override {nm} root size={disk}GiB")
    upd("vps", v["id"], cpu=cpu, ram=ram, disk=disk); return jsonify(ok=1)

@app.post("/api/vps/<int:i>/reinstall")
@need
@vguard
def vps_reinstall(v, n, s):
    d = request.json or {}; image = d.get("image") if d.get("image") in IMAGES else v["image"]; pw = d.get("password") or ""
    if pw and (len(pw) < 6 or "\n" in pw): return jsonify(error="Password needs 6+ characters"), 400
    kw = dict(status="reinstalling", msg="Starting reinstall...", image=image)
    if pw: kw["pw"] = fer.encrypt(pw.encode()).decode()
    upd("vps", v["id"], **kw)
    threading.Thread(target=build_vps, args=(v["id"], True), daemon=True).start()
    return jsonify(ok=1)

@app.delete("/api/vps/<int:i>")
@need
@vguard
def vps_delete(v, n, s):
    ssh_run(s, f"incus delete -f nova-{v['id']}", timeout=120); fw_close(s, v["port"])
    with db() as c: c.execute("DELETE FROM vps WHERE id=?", (v["id"],))
    return jsonify(ok=1)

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
    with db() as c:
        if c.execute("SELECT 1 FROM vps WHERE uid=?", (i,)).fetchone(): return jsonify(error="This user still has VPS. Delete them first"), 400
        c.execute("DELETE FROM nodes WHERE uid=?", (i,))
    with db() as c: c.execute("DELETE FROM servers WHERE uid=?", (i,)); c.execute("DELETE FROM users WHERE id=?", (i,))
    return jsonify(ok=1)

@app.get("/")
def index():
    r = send_from_directory(BASE, "index.html"); r.headers["Cache-Control"] = "no-store"; return r   # updates show instantly

if __name__ == "__main__":
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
    app.run(os.environ.get("NOVA_HOST", "127.0.0.1"), int(os.environ.get("NOVA_PORT", "5000")), debug=False)
