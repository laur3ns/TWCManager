#!/bin/bash

confirm() {
    # call with a prompt string or use a default
    read -r -p "${1:-Are you sure? [y/N]} " response
    case "$response" in
        [yY][eE][sS]|[yY])
            true
            ;;
        *)
            false
            ;;
    esac
}

# git update
cd /home/pi/scripts/git/TWCManager

git fetch
git diff --name-only origin/master
confirm || exit 1
git pull || exit 1

rsync -Cavr --progress --delete \
 --exclude=.gitignore \
 --exclude=TWCManagerSettings.txt \
 --exclude=TWCManager.log  \
 /home/pi/scripts/git/TWCManager/ \
 /home/pi/scripts/twc/

cd /home/pi/scripts/twc/
chmod +x TWCManager.py twcmanagerctl update-twc.sh

# Web interface: copy HTML/ to the web server folder.
# The web interface is served at http://<pi>/twc/, so the target is
# /var/www/html/twc. A dated backup of the current web folder is kept first
# (outside the web root, so it is not served),
# and files that are not in Git are not deleted.
WEB_DIR=/var/www/html/twc
if [ -d "$WEB_DIR" ]; then
  BACKUP="/home/pi/scripts/twc-web-backup-$(date +%Y%m%d-%H%M%S)"
  sudo cp -a "$WEB_DIR" "$BACKUP" && echo "Web folder backup: $BACKUP"
fi
sudo mkdir -p "$WEB_DIR"
sudo rsync -Cavr --progress /home/pi/scripts/twc/HTML/ "$WEB_DIR/" || exit 1

# Restart
/home/pi/scripts/twc/twcmanagerctl restart