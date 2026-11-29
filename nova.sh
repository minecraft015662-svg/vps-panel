#!/usr/bin/env bash
# NovaHost Panel installer (Ubuntu / Debian)
# Online:  curl -fsSL https://raw.githubusercontent.com/GITHUB_USER/REPO/main/nova.sh -o nova.sh && sudo bash nova.sh
# Offline: unzip vpspanel.zip, cd vpspanel, sudo bash nova.sh   (uses the files next to it)
GITHUB_USER="minecraft015662-svg"
REPO_NAME="vps-panel"
BRANCH="main"
REPO="https://github.com/${GITHUB_USER}/${REPO_NAME}.git"
DIR=/opt/nova-panel
DATA=/var/lib/nova-panel
CONF=/etc/nova-panel
SVC=nova-panel
PORT=${PORT:-$(cat /etc/nova-panel/port 2>/dev/null || echo 5000)}   # busy? a free port is picked automatically and remembered
APT="apt-get -o DPkg::Lock::Timeout=900 -y"   # waits if another apt is running
SELF="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"

HAS_SD=0; command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ] && HAS_SD=1
LOG=/var/log/nova-panel.log
PIDF=$CONF/nova.pid
svc_alive() { [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; }
svc_stop() { if [ $HAS_SD = 1 ]; then systemctl stop $SVC 2>/dev/null; else svc_alive && kill "$(cat "$PIDF")" 2>/dev/null; sleep 1; rm -f "$PIDF"; fi; }
svc_start() { if [ $HAS_SD = 1 ]; then systemctl restart $SVC; else svc_stop; nohup "$DIR/run.sh" >> "$LOG" 2>&1 & sleep 1; fi; }
svc_enable() { [ $HAS_SD = 1 ] && systemctl enable $SVC >/dev/null 2>&1; }
svc_disable() { if [ $HAS_SD = 1 ]; then systemctl disable --now $SVC 2>/dev/null; else svc_stop; command -v crontab >/dev/null 2>&1 && (crontab -l 2>/dev/null | grep -v "# nova-panel") | crontab - 2>/dev/null; fi; }
svc_active() { if [ $HAS_SD = 1 ]; then systemctl is-active $SVC 2>/dev/null; else svc_alive && echo active || echo inactive; fi; }
svc_logs() { if [ $HAS_SD = 1 ]; then journalctl -u $SVC -n 15 --no-pager; else tail -n 15 "$LOG" 2>/dev/null; fi; }
nginx_restart() { if [ $HAS_SD = 1 ]; then systemctl enable nginx >/dev/null 2>&1; systemctl restart nginx; else service nginx restart >/dev/null 2>&1 || { nginx -s reload 2>/dev/null || nginx; }; fi; }
nginx_reload() { if [ $HAS_SD = 1 ]; then systemctl reload nginx 2>/dev/null; else nginx -s reload 2>/dev/null; fi; }

[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo bash nova.sh"; exit 1; }

banner() {
  clear; echo -e "\e[1;36m"
  echo "  ╔══════════════════════════════════╗"
  echo "  ║          NOVAHOST PANEL          ║"
  echo "  ╚══════════════════════════════════╝"; echo -e "\e[0m"
}
ask() { local a; read -rp "$1" a </dev/tty; [[ $a =~ ^[Yy]$ ]]; }
installed() { [ -f "$DIR/app.py" ]; }

free_port() {   # never kills other programs: if the port is busy, use the next free one
  svc_stop
  local try=$PORT
  while (exec 3<>/dev/tcp/127.0.0.1/$try) 2>/dev/null; do   # busy = something accepts connections
    echo "Port $try is already used by another program: $(ss -ltnp 2>/dev/null | grep -E ":$try[[:space:]]" | grep -o 'users:.*' | cut -c1-70)"
    try=$((try+1))
  done
  [ "$try" != "$PORT" ] && echo "NovaHost will use free port $try instead (nothing was stopped)." && PORT=$try
  mkdir -p "$CONF"; echo "$PORT" > "$CONF/port"
}

OLDWEB=0
migrate_old() {   # old Nova Cloud (server.py, port 3000) clashes with this panel: same service name + nginx default_server
  [ -f "$CONF/.migrated" ] && return 0   # runs only once, never touches the new service again
  if [ -f /etc/nginx/sites-enabled/nova-cloud ] || grep -qs "server.py" /etc/systemd/system/$SVC.service; then
    echo "Old Nova Cloud found. Its data is backed up to /root/nova-cloud-old-backup (nothing is deleted)."
    mkdir -p /root/nova-cloud-old-backup; cp -a /var/lib/nova-cloud /etc/nova-cloud /root/nova-cloud-old-backup/ 2>/dev/null
    svc_disable
    [ -f /etc/nginx/sites-enabled/nova-cloud ] && OLDWEB=1
    rm -f /etc/nginx/sites-enabled/nova-cloud /etc/nginx/sites-available/nova-cloud
  fi
  mkdir -p "$CONF"; touch "$CONF/.migrated"
}

get_code() {   # copies panel files into $DIR. Data in $DATA is never touched.
  mkdir -p "$DIR"
  if [ -f "$SELF/app.py" ] && [ -f "$SELF/index.html" ]; then
    echo "Using local files from $SELF"
    [ "$SELF" = "$DIR" ] || cp -f "$SELF"/{app.py,index.html,requirements.txt,manage.py,nova.sh} "$DIR"/ 2>/dev/null
  else
    echo "Downloading from $REPO ..."
    rm -rf /tmp/nova-src && git clone --depth 1 -b "$BRANCH" "$REPO" /tmp/nova-src || { echo "Clone failed. Check GITHUB_USER/REPO_NAME and that the repo is public."; return 1; }
    [ -f /tmp/nova-src/app.py ] && [ -f /tmp/nova-src/index.html ] || { echo "app.py + index.html not found in the repo root."; return 1; }
    cp -f /tmp/nova-src/{app.py,index.html,requirements.txt,manage.py,nova.sh} "$DIR"/ 2>/dev/null; rm -rf /tmp/nova-src
  fi
  [ -f "$DIR/nova.sh" ] && install -m 755 "$DIR/nova.sh" /usr/local/bin/nova
  return 0
}

setup_venv() {
  [ -d "$DIR/venv" ] || python3 -m venv "$DIR/venv" || return 1
  "$DIR/venv/bin/pip" install -q --default-timeout=60 --retries 8 -r "$DIR/requirements.txt"
}

write_runsh() {   # no systemd (container/VPS without systemctl): run in background + start on reboot via cron
  cat > "$DIR/run.sh" <<EOT
#!/usr/bin/env bash
export NOVA_DATA=$DATA NOVA_HOST=$1 NOVA_PORT=$PORT NOVA_PROXY=$2
set -a; . $CONF/panel.env; set +a
echo \$\$ > $PIDF
cd $DIR && exec $DIR/venv/bin/python $DIR/app.py
EOT
  chmod +x "$DIR/run.sh"
  if command -v crontab >/dev/null 2>&1; then (crontab -l 2>/dev/null | grep -v "# nova-panel"; echo "@reboot $DIR/run.sh >> $LOG 2>&1 # nova-panel") | crontab - 2>/dev/null; fi
}

write_service() {   # $1 = host to bind
  mkdir -p "$CONF" "$DATA"; chmod 700 "$DATA"
  [ -f "$CONF/panel.env" ] || { printf 'SECRET_KEY=%s\n' "$(python3 -c 'import secrets;print(secrets.token_hex(32))')" > "$CONF/panel.env"; chmod 600 "$CONF/panel.env"; }
  if [ $HAS_SD = 1 ]; then
  cat > /etc/systemd/system/$SVC.service <<EOT
[Unit]
Description=NovaHost Panel
After=network.target

[Service]
WorkingDirectory=$DIR
ExecStart=$DIR/venv/bin/python $DIR/app.py
Environment=NOVA_DATA=$DATA
Environment=NOVA_HOST=${1:-127.0.0.1}
Environment=NOVA_PORT=$PORT
Environment=NOVA_PROXY=${2:-0}
EnvironmentFile=-$CONF/panel.env
Restart=always

[Install]
WantedBy=multi-user.target
EOT
  systemctl daemon-reload; systemctl enable $SVC >/dev/null 2>&1
  else write_runsh "${1:-127.0.0.1}" "${2:-0}"; fi
}

nginx_listen() {   # loopback only: 127.0.0.1 (+ [::1] when the server has IPv6) so Cloudflare URL "localhost" works either way
  local f=/etc/nginx/sites-available/nova-panel
  sed -i '/^  listen /d' $f
  if [ -f /proc/net/if_inet6 ] && grep -q '^00000000000000000000000000000001' /proc/net/if_inet6; then
    sed -i 's/^server {/server {\n  listen 127.0.0.1:80 default_server;\n  listen [::1]:80 default_server;/' $f
  else sed -i 's/^server {/server {\n  listen 127.0.0.1:80 default_server;/' $f; fi
}

nginx_on() {
  $APT install nginx >/dev/null || { echo "nginx install failed"; return 1; }
  cat > /etc/nginx/sites-available/nova-panel <<'EOT'
map $http_x_forwarded_proto $nova_proto { default $scheme; https https; }   # keep https when a tunnel/CDN is in front
server {
  listen 127.0.0.1:80 default_server;
  server_name _;
  client_max_body_size 2m;
  location / {
    proxy_pass http://127.0.0.1:5000;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $nova_proto;
  }
}
EOT
  sed -i "s#127.0.0.1:5000#127.0.0.1:$PORT#" /etc/nginx/sites-available/nova-panel
  nginx_listen
  ln -sf /etc/nginx/sites-available/nova-panel /etc/nginx/sites-enabled/nova-panel
  rm -f /etc/nginx/sites-enabled/default /etc/nginx/conf.d/default.conf
  nginx -t || return 1
  nginx_restart
  return 0
}

check() {
  local i
  for i in 1 2 3 4 5; do
    sleep 2
    if curl -s -m 5 http://127.0.0.1:$PORT/api/public | grep -q '"name"'; then echo "Panel backend is running (API OK)."; [ $HAS_SD = 0 ] && echo "(No systemd here: running in background. Logs: $LOG)"; return 0; fi
  done
  echo "Backend is NOT answering on port $PORT. Logs:"; svc_logs; return 1
}

install_panel() {
  echo "[1/5] Installing packages..."
  $APT update && $APT install python3 python3-venv python3-pip git curl nginx || { echo "Package installation failed"; return; }
  echo "[2/5] Getting panel files..."; get_code || return
  echo "[3/5] Installing Python libraries (venv)..."; setup_venv || { echo "pip install failed"; return; }
  migrate_old
  echo "[4/5] Setting up the panel on port 80 (private, no port in the link)..."
  free_port; write_service 127.0.0.1 1
  nginx_on || return
  svc_start
  echo "[5/5] Checking..."; check || return
  curl -s -m 5 -X POST http://127.0.0.1:$PORT/api/login -H 'Content-Type: application/json' -d '{"email":"admin","password":"admin"}' | grep -q '"ok"' \
    && echo "Login test OK: admin / admin" || echo "Login test failed: run  sudo nova resetadmin"
  curl -s -m 5 http://127.0.0.1/api/public | grep -q '"name"' && echo "Port 80 (nginx) OK" \
    || echo "WARNING: port 80 does not answer. Another web server may use it. Check: sudo nova status"
  local ip; ip=$(curl -fsS -m 5 ifconfig.me 2>/dev/null || echo SERVER_IP)
  echo; echo "================ PANEL READY ================"
  echo " On your Mac/PC run (keep the window open):"
  echo "     sudo ssh -L 80:127.0.0.1:80 root@$ip"
  echo " Then open:   http://localhost"
  echo " Cloudflare tunnel (domain): Public hostname > Service type HTTP, URL = localhost"
  echo " Login: admin / admin   <- change the password after login"
  echo " Cloudflare tunnel: sudo nova cloudflare   (or menu option 8)"
  echo " Menu next time: sudo nova"
  echo "============================================="
  echo; ask "Connect a Cloudflare tunnel now? (y/N): " && cloudflare_setup
}

update_panel() {
  installed || { echo "Not installed. Choose 1 first."; return; }
  backup_data quiet; migrate_old
  get_code && setup_venv || { echo "Update failed."; return; }
  "$DIR/venv/bin/python" -c "import sys; sys.path.insert(0,'$DIR'); import app" >/dev/null 2>&1   # auto DB migration
  svc_enable; svc_start; check && echo "Updated. Users, servers and settings were kept."
  [ -f /etc/nginx/sites-available/nova-panel ] || { echo "Switching to the simple port-80 setup (http://localhost)..."; local_mode; }
}

backup_data() {
  [ -d "$DATA" ] || { echo "No data yet."; return; }
  local d="/root/nova-backup-$(date +%Y%m%d-%H%M%S)"; mkdir -p "$d"; cp -a "$DATA"/. "$d"/ 2>/dev/null
  [ -z "$1" ] && echo "Backup saved: $d" || echo "Auto-backup: $d"
}

uninstall_panel() {
  ask "Remove NovaHost Panel? (y/N): " || { echo "Cancel."; return; }
  local wipe=0; ask "Also DELETE all users/servers data? (y/N, N keeps it in $DATA): " && wipe=1
  [ $wipe = 1 ] && backup_data
  svc_disable; cf_stop
  [ -f "$CONF/.cf-installed" ] && rm -f $CF_BIN "$CONF/.cf-installed"
  rm -f /etc/systemd/system/$SVC.service /usr/local/bin/nova /etc/nginx/sites-enabled/nova-panel /etc/nginx/sites-available/nova-panel
  nginx_reload; [ $HAS_SD = 1 ] && systemctl daemon-reload
  rm -rf "$DIR"; [ $wipe = 1 ] && rm -rf "$DATA" "$CONF"
  echo "Removed. $([ $wipe = 1 ] && echo "Backup is in /root/nova-backup-*" || echo "Data kept in $DATA (reinstall will reuse it)")"
}

take_port() {   # frees port $1: old NovaHost copy is stopped, any other program only after you say yes
  local p=$1 out pids x i
  for i in 1 2 3; do
    (exec 3<>/dev/tcp/127.0.0.1/$p) 2>/dev/null || return 0
    out=$(curl -s -m 3 http://127.0.0.1:$p/api/public)
    pids=$(ss -ltnp 2>/dev/null | grep -E ":$p[[:space:]]" | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u)
    if echo "$out" | grep -q '"name"'; then echo "Port $p is used by an old NovaHost copy, stopping it."
    else
      echo "Port $p is used by another program (pid $pids): $(ps -o args= -p "${pids%% *}" 2>/dev/null | cut -c1-80)"
      ask "Stop it so NovaHost can use port $p? (y/N): " || return 1
    fi
    for x in $pids; do kill $x 2>/dev/null; done; sleep 1
    [ $i = 3 ] && for x in $pids; do kill -9 $x 2>/dev/null; done
  done
  (exec 3<>/dev/tcp/127.0.0.1/$p) 2>/dev/null && return 1
  return 0
}

set_port() {   # switch an installed panel to port $1 (default 5000)
  installed || { echo "Not installed."; return 1; }
  local np=${1:-5000} f
  svc_stop
  take_port "$np" || { echo "Port $np could not be freed. Nothing changed."; svc_start; return 1; }
  PORT=$np; mkdir -p "$CONF"; echo "$PORT" > "$CONF/port"
  if [ $HAS_SD = 1 ]; then f=/etc/systemd/system/$SVC.service; sed -i "s/^Environment=NOVA_PORT=.*/Environment=NOVA_PORT=$PORT/" $f
  else f="$DIR/run.sh"; sed -i "s/NOVA_PORT=[0-9]*/NOVA_PORT=$PORT/" $f; fi
  if ask "Open port $PORT to the internet (http://SERVER_IP:$PORT)? (y/N, N = localhost only): "; then
    sed -i "s/NOVA_HOST=[0-9.]*/NOVA_HOST=0.0.0.0/" $f
    command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active" && ufw allow $PORT/tcp >/dev/null
  else sed -i "s/NOVA_HOST=[0-9.]*/NOVA_HOST=127.0.0.1/" $f; fi
  [ $HAS_SD = 1 ] && systemctl daemon-reload
  if [ -f /etc/nginx/sites-available/nova-panel ]; then
    if ask "Turn OFF nginx port 80, so the panel opens only on port $PORT? (y/N): "; then
      rm -f /etc/nginx/sites-enabled/nova-panel /etc/nginx/sites-available/nova-panel
    else sed -i "s#proxy_pass http://127.0.0.1:[0-9]*#proxy_pass http://127.0.0.1:$PORT#" /etc/nginx/sites-available/nova-panel; fi
    nginx_reload
  fi
  svc_start; check && echo "Done. Panel is on port $PORT (http://localhost:$PORT, or http://SERVER_IP:$PORT if opened to the internet)."
}

local_mode() {   # private: panel + nginx listen on 127.0.0.1 only; open it from your PC as http://localhost through an SSH tunnel
  installed || { echo "Not installed."; return 1; }
  [ -f /etc/nginx/sites-available/nova-panel ] || { nginx_on || return 1; }
  nginx_listen
  local f; if [ $HAS_SD = 1 ]; then f=/etc/systemd/system/$SVC.service; else f="$DIR/run.sh"; fi
  sed -i "s/NOVA_HOST=[0-9.]*/NOVA_HOST=127.0.0.1/" $f
  [ $HAS_SD = 1 ] && systemctl daemon-reload
  nginx -t 2>&1 | tail -1; nginx_restart; svc_start; check || return 1
  echo; echo "Private mode ON: closed to the internet. On your Mac/PC run:"
  echo "   sudo ssh -L 80:127.0.0.1:80 root@$(curl -fsS -m 5 ifconfig.me 2>/dev/null || echo SERVER_IP)"
  echo "Keep that window open, then open  http://localhost   (login: admin / admin)"
  echo "(Port 80 busy on your PC? use: ssh -L 8080:127.0.0.1:80 root@SERVER_IP  ->  http://localhost:8080)"
}

tunnel_mode() {   # Cloudflare tunnel / any HTTPS proxy in front: makes login redirects use https + the real domain
  mkdir -p "$CONF"
  if grep -q '^NOVA_PROXY=' "$CONF/panel.env" 2>/dev/null; then sed -i 's/^NOVA_PROXY=.*/NOVA_PROXY=1/' "$CONF/panel.env"; else echo 'NOVA_PROXY=1' >> "$CONF/panel.env"; fi
  svc_start
  echo "Tunnel mode ON. In Cloudflare Zero Trust > Networks > Tunnels > your tunnel > Public hostname:"
  echo "   Service type: HTTP     URL: localhost"
  echo "Then open your tunnel domain (https://...). Google/Discord redirect URIs: https://YOUR-DOMAIN/auth/google and /auth/discord"
}
CF_SVC=nova-cloudflared
CF_LOG=/var/log/nova-cloudflared.log
CF_BIN=/usr/local/bin/cloudflared
cf_arch() { case "$(uname -m)" in x86_64|amd64) echo amd64;; aarch64|arm64) echo arm64;; armv7l|armv6l|armhf) echo arm;; *) echo 386;; esac; }
cf_install_bin() {
  command -v cloudflared >/dev/null 2>&1 && return 0
  echo "Installing cloudflared..."
  curl -fsSL -m 180 "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$(cf_arch)" -o $CF_BIN && chmod +x $CF_BIN \
    || { echo "cloudflared download failed. Check the internet connection."; rm -f $CF_BIN; return 1; }
  mkdir -p "$CONF"; touch "$CONF/.cf-installed"
}
cf_stop() {
  if [ $HAS_SD = 1 ]; then systemctl disable --now $CF_SVC 2>/dev/null; rm -f /etc/systemd/system/$CF_SVC.service; systemctl daemon-reload; fi
  [ -f "$CONF/cf.pid" ] && kill "$(cat "$CONF/cf.pid")" 2>/dev/null; rm -f "$CONF/cf.pid" "$CONF/cf-run.sh"
  command -v crontab >/dev/null 2>&1 && (crontab -l 2>/dev/null | grep -v "# nova-cf") | crontab - 2>/dev/null
  return 0
}
cf_start() {   # $@ = cloudflared arguments (the token stays in a root-only file)
  cf_stop; mkdir -p "$CONF"; : > $CF_LOG
  if [ $HAS_SD = 1 ]; then
    cat > /etc/systemd/system/$CF_SVC.service <<EOT
[Unit]
Description=NovaHost Cloudflare Tunnel
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=$CF_BIN --no-autoupdate $*
StandardOutput=append:$CF_LOG
StandardError=append:$CF_LOG
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOT
    chmod 600 /etc/systemd/system/$CF_SVC.service
    systemctl daemon-reload; systemctl enable --now $CF_SVC >/dev/null 2>&1
  else   # no systemd: background process + start on reboot via cron
    printf '#!/usr/bin/env bash\necho $$ > %s/cf.pid\nexec %s --no-autoupdate %s >> %s 2>&1\n' "$CONF" "$CF_BIN" "$*" "$CF_LOG" > "$CONF/cf-run.sh"
    chmod 700 "$CONF/cf-run.sh"
    command -v crontab >/dev/null 2>&1 && (crontab -l 2>/dev/null | grep -v "# nova-cf"; echo "@reboot $CONF/cf-run.sh # nova-cf") | crontab - 2>/dev/null
    nohup "$CONF/cf-run.sh" >/dev/null 2>&1 &
  fi
}
cf_alive() { if [ $HAS_SD = 1 ]; then systemctl is-active --quiet $CF_SVC; else [ -f "$CONF/cf.pid" ] && kill -0 "$(cat "$CONF/cf.pid")" 2>/dev/null; fi; }
cf_status() {
  if cf_alive; then echo "Cloudflare tunnel: RUNNING"; else echo "Cloudflare tunnel: not running"; return; fi
  local u; u=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' $CF_LOG 2>/dev/null | tail -1)
  [ -n "$u" ] && echo "Quick link: $u"
  grep -qi "registered tunnel connection" $CF_LOG 2>/dev/null && echo "Tunnel connected to Cloudflare."
}
cloudflare_setup() {
  installed || { echo "Install the panel first (option 1)."; return; }
  echo "  Cloudflare Tunnel"
  echo "  1) My domain      (paste tunnel token)"
  echo "  2) Quick link     (no account/domain, random https://xxxx.trycloudflare.com)"
  echo "  3) Status"
  echo "  4) Remove tunnel"
  local m t u i; read -rp "  Choose [1-4]: " m </dev/tty; echo
  case "$m" in
    1) echo "Cloudflare Zero Trust > Networks > Tunnels > Create tunnel > Cloudflared > copy the token."
       echo "In that tunnel > Public hostname: Service type = HTTP, URL = localhost   (the panel answers on http://localhost)"
       read -rp "Paste token (or the whole 'cloudflared service install ...' line): " t </dev/tty
       t=$(echo "$t" | grep -oE 'eyJ[A-Za-z0-9_=+/-]+' | head -1)
       [ -n "$t" ] || { echo "No valid token found."; return; }
       cf_install_bin || return
       tunnel_mode >/dev/null; cf_start tunnel run --token "$t"
       for i in 1 2 3 4 5 6 7 8; do sleep 2; grep -qi "registered tunnel connection" $CF_LOG 2>/dev/null && break; done
       cf_status; echo "Open your tunnel domain (https://...). Login: admin / admin" ;;
    2) cf_install_bin || return
       tunnel_mode >/dev/null; cf_start tunnel --url http://localhost:80
       echo "Waiting for the link..."
       for i in $(seq 1 15); do sleep 2; u=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' $CF_LOG 2>/dev/null | tail -1); [ -n "$u" ] && break; done
       [ -n "$u" ] && { echo; echo "Panel link:  $u"; echo "(The link changes if the tunnel restarts. For a fixed link use option 1.)"; } || { echo "No link yet. Logs:"; tail -n 15 $CF_LOG; } ;;
    3) cf_status ;;
    4) cf_stop; echo "Cloudflare tunnel removed."
       [ -f "$CONF/.cf-installed" ] && ask "Also delete the cloudflared program? (y/N): " && { rm -f $CF_BIN "$CONF/.cf-installed"; echo "cloudflared deleted."; } ;;
    *) echo "Invalid option." ;;
  esac
}

mng() { NOVA_DATA=$DATA "$DIR/venv/bin/python" "$DIR/manage.py" "$@"; }
status_panel() {
  [ $HAS_SD = 1 ] && systemctl status $SVC --no-pager -l | head -n 12; echo; svc_logs; echo
  echo "--- self test ---"
  echo "Panel port: $PORT   (service: $(svc_active))"
  echo -n "Port 80    : "; curl -s -m 5 http://127.0.0.1/api/public | cut -c1-60; echo
  echo -n "API public : "; local r; r=$(curl -s -m 5 http://127.0.0.1:$PORT/api/public); echo "$r" | cut -c1-120
  echo "$r" | grep -q '"name"' || echo "!! NovaHost is NOT the program answering on port $PORT. In use by: $(ss -ltnp 2>/dev/null | grep -E ":$PORT[[:space:]]" | grep -o 'users:.*' | cut -c1-80). Run: sudo nova install (it picks a free port)."
  echo -n "Login admin: "; curl -s -m 5 -X POST http://127.0.0.1:$PORT/api/login -H 'Content-Type: application/json' -d '{"email":"admin","password":"admin"}'; echo
  cf_status
  echo "(ok=1 means admin/admin works. If wrong password: sudo nova resetadmin)"
}
admin_menu() {
  installed || { echo "Not installed."; return; }
  mng users; echo
  ask "Reset login to admin / admin? (y/N): " && mng reset-admin
  read -rp "Email to make ADMIN (blank = skip): " e </dev/tty; [ -n "$e" ] && mng make-admin "$e"
  read -rp "Email to RESET panel password (blank = skip): " e </dev/tty
  [ -n "$e" ] && { read -rsp "New password: " p </dev/tty; echo; mng set-password "$e" "$p"; }
}

case "$1" in
  install|panel) install_panel; exit 0 ;;
  update) update_panel; exit 0 ;;
  uninstall) uninstall_panel; exit 0 ;;
  backup) backup_data; exit 0 ;;
  status|logs) status_panel; exit 0 ;;
  tunnel) tunnel_mode; exit 0 ;;
  cloudflare|cf) cloudflare_setup; exit 0 ;;
  local) local_mode; exit 0 ;;
  port) set_port "$2"; exit 0 ;;
  restart) svc_start && echo "Restarted."; exit 0 ;;
  users) mng users; exit 0 ;;
  resetadmin) mng reset-admin ${2:+"$2"}; exit 0 ;;
  admin) mng make-admin "$2"; exit 0 ;;
  passwd) mng set-password "$2" "$3"; exit 0 ;;
esac

while true; do
  banner
  echo "  1) Install"
  echo "  2) Uninstall"
  echo "  3) Update panel (keeps data)"
  echo "  4) Backup data"
  echo "  5) Status & logs"
  echo "  6) Restart"
  echo "  7) Admin tools (make admin / reset password)"
  echo "  8) Cloudflare tunnel (domain / quick link)"
  echo "  0) Exit"; echo
  read -rp "  Choose an option [0-8]: " c </dev/tty; echo
  case "$c" in
    1) install_panel ;; 2) uninstall_panel ;; 3) update_panel ;; 4) backup_data ;;
    5) status_panel ;; 6) svc_start && echo "Restarted." ;; 7) admin_menu ;; 8) cloudflare_setup ;;
    0) exit 0 ;; *) echo "Invalid option." ;;
  esac
  echo; read -rp "Press Enter to return to the menu..." _ </dev/tty
done
