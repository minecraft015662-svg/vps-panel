# NovaHost Panel
## VPS (Ubuntu/Debian) - one command
  curl -fsSL https://raw.githubusercontent.com/minecraft015662-svg/vps-panel/main/nova.sh -o nova.sh && sudo bash nova.sh
or from the zip:  unzip vpspanel.zip && cd vpspanel && sudo bash nova.sh
Menu: 1 Install, 2 Uninstall, 3 Update (keeps data), 4 Backup, 5 Status, 6 Restart, 7 Admin tools.
Later just type:  sudo nova      (also: nova update | nova uninstall | nova backup | nova admin EMAIL | nova passwd EMAIL NEWPASS)
Data lives in /var/lib/nova-panel (updates never touch it).

Private mode (default): ssh -L 5000:127.0.0.1:5000 root@SERVER_IP  ->  http://localhost:5000
Default login: admin / admin (change it in Admin panel > My password). Then open "Admin panel" for logo, wallpaper/GIF and Google/Discord keys.

## PC (Windows/Mac/Linux, no root)
  python manage.py install  |  python manage.py start  |  python manage.py uninstall
