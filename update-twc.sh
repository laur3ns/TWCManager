#!/bin/bash
# Update TWCManager from GitHub and deploy it on the Pi.
# One run is enough: if this script itself changed in Git, it installs the
# new version of itself and runs that version.

GIT_DIR=/home/pi/scripts/git/TWCManager
APP_DIR=/home/pi/scripts/twc
WEB_DIR=/var/www/html
SELF="$APP_DIR/update-twc.sh"

confirm() {
    # call with a prompt string or use a default
    read -r -p "${1:-Are you sure? [y/N]} " response
    case "$response" in
        [yY][eE][sS]|[yY]) true ;;
        *) false ;;
    esac
}

main() {
    cd "$GIT_DIR" || exit 1

    if [ "$1" != "--after-pull" ]; then
        git fetch || exit 1
        git diff --name-only HEAD origin/master
        confirm || exit 1
        git pull || exit 1

        # If this script changed, install the new version and run it.
        if ! cmp -s "$GIT_DIR/update-twc.sh" "$SELF"; then
            echo "update-twc.sh changed, running the new version..."
            install -m 755 "$GIT_DIR/update-twc.sh" "$SELF" || exit 1
            exec "$SELF" --after-pull
        fi
    fi

    # Check the Python code before it replaces the running version.
    python3 -m py_compile "$GIT_DIR/TWCManager.py" || { echo "TWCManager.py has errors, update stopped."; exit 1; }

    # App files
    rsync -Cavr --progress --delete \
     --exclude=.gitignore \
     --exclude=TWCManagerSettings.txt \
     --exclude=TWCManager.log \
     --exclude=__pycache__ \
     "$GIT_DIR/" "$APP_DIR/" || exit 1
    chmod +x "$APP_DIR/TWCManager.py" "$APP_DIR/twcmanagerctl" "$APP_DIR/update-twc.sh"

    # Web interface: copy HTML/ to the web server root. Files with the same
    # name are overwritten; the old version of each overwritten file is kept
    # in a dated backup folder outside the web root. Other files stay.
    BACKUP="/home/pi/scripts/twc-web-backup-$(date +%Y%m%d-%H%M%S)"
    sudo rsync -Cavr --progress --backup --backup-dir="$BACKUP" \
     "$APP_DIR/HTML/" "$WEB_DIR/" || exit 1
    [ -d "$BACKUP" ] && echo "Overwritten web files saved in: $BACKUP"

    # systemd service: install or update it, and stop the old screen session.
    if ! cmp -s "$APP_DIR/twcmanager.service" /etc/systemd/system/twcmanager.service; then
        sudo install -m 644 "$APP_DIR/twcmanager.service" /etc/systemd/system/twcmanager.service || exit 1
        sudo systemctl daemon-reload
        sudo systemctl enable twcmanager
    fi
    if screen -S twc -Q select >/dev/null 2>&1; then
        echo "Stopping old screen session 'twc'..."
        screen -S twc -X quit
        sleep 2
    fi

    # Restart
    "$APP_DIR/twcmanagerctl" restart
}

# Run main only after bash has read the whole file, so it is safe to
# replace this file while it runs.
main "$@"
exit
