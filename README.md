# NovaHost Panel
## VPS (Ubuntu/Debian) - one command (menu: 1 Install, 2 Uninstall ...)
  bash <(curl -fsSL https://raw.githubusercontent.com/minecraft015662-svg/vps-panel/main/nova.sh)      (as root; with sudo use the two-step command below)
or (works with sudo too):
  curl -fsSL https://raw.githubusercontent.com/minecraft015662-svg/vps-panel/main/nova.sh -o nova.sh && sudo bash nova.sh
or from the zip:  unzip vpspanel.zip && cd vpspanel && sudo bash nova.sh
Menu: 1 Install, 2 Uninstall, 3 Update (keeps data), 4 Backup, 5 Status, 6 Restart, 7 Admin tools, 8 Cloudflare tunnel.
Later just type:  sudo nova      (also: nova update | nova uninstall | nova backup | nova admin EMAIL | nova passwd EMAIL NEWPASS)
Data lives in /var/lib/nova-panel (updates never touch it).

Private mode (default): ssh -L 5000:127.0.0.1:5000 root@SERVER_IP  ->  http://localhost:5000
Default login: admin / admin (change it in Admin panel > My password). Then open "Admin panel" for logo, wallpaper/GIF and Google/Discord keys.

## PC (Windows/Mac/Linux, no root)
  python manage.py install  |  python manage.py start  |  python manage.py uninstall

## Cloudflare tunnel (panel on http://localhost -> your domain)
The panel answers on http://localhost (port 80) on the server, so the tunnel service URL is simply http://localhost.
  sudo nova cloudflare        (or menu option 8, or answer "y" at the end of install)
  1) My domain: paste the tunnel token (Zero Trust > Networks > Tunnels > Create tunnel). Public hostname: HTTP, URL = localhost
  2) Quick link: random https://xxxx.trycloudflare.com, no account needed
  3) Status   4) Remove

## Nodes + VPS (Proxmox-style, Incus containers)
1. Nodes > Connect node: enter a name + the node's IP. The panel shows ONE command. Run it on the node as root.
2. The panel detects the connection by itself and installs Incus on the node (Debian/Ubuntu, 2-5 min, progress is shown).
3. VPS > Create VPS: pick node, OS (Ubuntu/Debian/Alma/Rocky), CPU, RAM, disk, optional SSH port/password.
4. Manage a VPS: IP + port + root password for Termius, start/stop/restart, change port, change password, resize, reinstall, delete.
Notes: the node must be a real VPS/dedicated server (not LXC/OpenVZ). Open the VPS SSH ports in the node's cloud firewall.
Disk limits work only when the node storage supports quotas (the panel tells you).
Background button (Servers/Nodes/VPS pages): your own wallpaper or GIF link.
