# NovaHost Panel
Install:    python manage.py install      (Linux auto-start: sudo python3 manage.py install --service)
Start:      python manage.py start        -> http://localhost:5000
Uninstall:  python manage.py uninstall    (add --keep-data to keep users/servers)
The first account you register becomes Admin. Open "Admin panel" to set logo, wallpaper/GIF and Google/Discord keys.

Upgrade an OLD panel (keeps all users, servers, passwords):
  python manage.py upgrade /path/to/old/panel
Backup is saved in old_panel/backups/ first. panel.db and .fernet are never overwritten.

Commands:  python manage.py users | make-admin EMAIL | remove-admin EMAIL | set-password EMAIL NEWPASS | backup
