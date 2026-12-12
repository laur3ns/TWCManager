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

# Web interface: copy HTML/ to the web server root (/var/www/html), served
# at http://<pi>/. Files with the same name are overwritten; the old version
# of each overwritten file is kept in a dated backup folder outside the web
# root. Other files in /var/www/html are not deleted.
WEB_DIR=/var/www/html
BACKUP="/home/pi/scripts/twc-web-backup-$(date +%Y%m%d-%H%M%S)"
sudo rsync -Cavr --progress --backup --backup-dir="$BACKUP" \
 /home/pi/scripts/twc/HTML/ "$WEB_DIR/" || exit 1
[ -d "$BACKUP" ] && echo "Overwritten web files saved in: $BACKUP"

# Restart
/home/pi/scripts/twc/twcmanagerctl restart