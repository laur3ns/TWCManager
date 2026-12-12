#!/bin/bash
# Update TWCManager from GitHub and deploy it on the Pi.
#
#   update-twc.sh           Interactive: show changes, ask, then update.
#   update-twc.sh --auto    Non-interactive (used by twc-update.timer every
#                           minute): update only if GitHub has a new commit.
#
# One run is enough: if this script itself changed in Git, it installs the
# new version of itself and runs that version.
# If the service does not run, or a charger does not reply within 30 s,
# after an update, the previous version is deployed again and the new commit is skipped until a newer one arrives.

GIT_DIR=/home/pi/scripts/git/TWCManager
APP_DIR=/home/pi/scripts/twc
WEB_DIR=/var/www/html
SELF="$APP_DIR/update-twc.sh"
BAD_COMMIT_FILE=/home/pi/scripts/twc-bad-commit
LOCK_FILE=/tmp/twc-update.lock
ALERT="$APP_DIR/twc-alert.py"
BRANCH=master
# TWC IDs that must reply after an update (3760 = Left, 0861 = Right).
# Leave empty to skip this check.
CHARGER_IDS="3760 0861"
CHARGER_TIMEOUT=30
# Most seconds for one git network command.
GIT_TIMEOUT=60

AUTO=0
AFTER_PULL=0
for arg in "$@"; do
    case "$arg" in
        --auto) AUTO=1 ;;
        --after-pull) AFTER_PULL=1 ;;
    esac
done

log() { echo "update-twc: $*"; }

# alert <type> <subject> <body>: email via twc-alert.py (max 1 per hour per type).
alert() { python3 "$ALERT" "$@" || true; }

confirm() {
    read -r -p "${1:-Are you sure? [y/N]} " response
    case "$response" in
        [yY][eE][sS]|[yY]) true ;;
        *) false ;;
    esac
}

deploy() {
    # Check the Python code before it replaces the running version.
    python3 -W ignore -m py_compile "$GIT_DIR/TWCManager.py" "$GIT_DIR/config.py" || { log "TWCManager.py has errors, deploy stopped."; return 1; }

    # App files
    rsync -Ca --delete \
     --exclude=.gitignore \
     --exclude=TWCManagerSettings.txt \
     --exclude=TWCManager.log \
     --exclude=__pycache__ \
     "$GIT_DIR/" "$APP_DIR/" || return 1
    chmod +x "$APP_DIR/TWCManager.py" "$APP_DIR/twcmanagerctl" "$APP_DIR/update-twc.sh" "$APP_DIR/twc-alert.py"

    # Web interface: copy HTML/ to the web server root. Files with the same
    # name are overwritten; the old version of each overwritten file is kept
    # in a dated backup folder outside the web root. Other files stay.
    local backup="/home/pi/scripts/twc-web-backup-$(date +%Y%m%d-%H%M%S)"
    sudo rsync -Ca --backup --backup-dir="$backup" "$APP_DIR/HTML/" "$WEB_DIR/" || return 1
    [ -d "$backup" ] && log "Overwritten web files saved in: $backup"

    # Version info for the web page footer: commit, commit time, deploy time.
    printf '{"commit":"%s","commitTime":%s,"deployTime":%s}\n' \
        "$(git -C "$GIT_DIR" rev-parse --short HEAD)" \
        "$(git -C "$GIT_DIR" log -1 --format=%ct)" \
        "$(date +%s)" | sudo tee "$WEB_DIR/version.json" >/dev/null

    # systemd units: install or update them.
    local changed=0 unit
    for unit in twcmanager.service twc-update.service twc-update.timer; do
        if ! cmp -s "$APP_DIR/$unit" "/etc/systemd/system/$unit"; then
            sudo install -m 644 "$APP_DIR/$unit" "/etc/systemd/system/$unit" || return 1
            changed=1
        fi
    done
    # /run/twc (RAM, owner pi) for the DSMR meter state; kept at logout.
    if ! cmp -s "$APP_DIR/twc-tmpfiles.conf" /etc/tmpfiles.d/twc.conf; then
        sudo install -D -m 644 "$APP_DIR/twc-tmpfiles.conf" /etc/tmpfiles.d/twc.conf || return 1
        sudo systemd-tmpfiles --create /etc/tmpfiles.d/twc.conf || return 1
        log "Installed /etc/tmpfiles.d/twc.conf (/run/twc)."
    fi
    # Settings folder on disk. Copy files from the old folder if only there.
    mkdir -p -m 700 /home/pi/.config/twcmanager
    local f
    for f in twcmanager.json twc-alert.conf; do
        if [ ! -e "/home/pi/.config/twcmanager/$f" ] && [ -e "/home/pi/private/$f" ]; then
            cp -p "/home/pi/private/$f" "/home/pi/.config/twcmanager/$f" && log "Copied $f to /home/pi/.config/twcmanager."
        fi
    done

    # logind: keep the IPC queues of user pi after logout (see twc-logind.conf).
    if ! cmp -s "$APP_DIR/twc-logind.conf" /etc/systemd/logind.conf.d/twc.conf; then
        sudo install -D -m 644 "$APP_DIR/twc-logind.conf" /etc/systemd/logind.conf.d/twc.conf || return 1
        log "Installed /etc/systemd/logind.conf.d/twc.conf (RemoveIPC=no). Active after reboot."
    fi
    if [ $changed -eq 1 ]; then
        sudo systemctl daemon-reload
        sudo systemctl enable twcmanager
        sudo systemctl enable --now twc-update.timer
    fi

    # Stop the old screen session if it still runs.
    if screen -S twc -Q select >/dev/null 2>&1; then
        log "Stopping old screen session 'twc'..."
        screen -S twc -X quit
        sleep 2
    fi

    RESTART_TS=$(date '+%Y-%m-%d %H:%M:%S')
    sudo systemctl restart twcmanager
}

# Return 0 if all chargers in CHARGER_IDS replied within CHARGER_TIMEOUT
# seconds after the restart (seen in the TWCManager log).
chargers_reply() {
    local waited=0 id missing
    while true; do
        missing=""
        for id in $CHARGER_IDS; do
            journalctl -u twcmanager --since "$RESTART_TS" -o cat 2>/dev/null \
                | grep -E "SHB $id|TWC $id is ready to link" -q || missing="$missing $id"
        done
        [ -z "$missing" ] && return 0
        if [ $waited -ge "$CHARGER_TIMEOUT" ]; then
            HEALTH_REASON="No reply from charger(s):$missing within ${CHARGER_TIMEOUT} s."
            log "$HEALTH_REASON"
            return 1
        fi
        sleep 2
        waited=$((waited + 2))
    done
}

# Return 0 if the service is running, did not restart for 20 seconds, and
# all chargers replied.
service_healthy() {
    local before after
    HEALTH_REASON="TWCManager did not run for 20 s without a restart."
    before=$(systemctl show -p NRestarts --value twcmanager)
    chargers_reply || return 1
    sleep 20
    after=$(systemctl show -p NRestarts --value twcmanager)
    systemctl is-active --quiet twcmanager && [ "$before" = "$after" ]
}

main() {
    cd "$GIT_DIR" || exit 1

    if [ $AFTER_PULL -eq 0 ]; then
        if [ $AUTO -eq 1 ]; then
            # Cheap check: compare the GitHub commit with the local one.
            local remote
            # timeout: a hung network must not hold the lock (and stop all
            # later updates).
            remote=$(timeout "$GIT_TIMEOUT" git ls-remote origin "refs/heads/$BRANCH" | cut -f1)
            [ -z "$remote" ] && { log "Cannot reach GitHub (or no reply within ${GIT_TIMEOUT} s)."; exit 0; }
            [ "$remote" = "$(git rev-parse HEAD)" ] && exit 0
            [ "$remote" = "$(cat "$BAD_COMMIT_FILE" 2>/dev/null)" ] && exit 0
            log "New commit on GitHub: $remote"
        fi

        timeout "$GIT_TIMEOUT" git fetch -q origin "$BRANCH" || { log "git fetch failed or GitHub did not reply within ${GIT_TIMEOUT} s."; exit 1; }
        if [ $AUTO -eq 0 ]; then
            git diff --name-only HEAD "origin/$BRANCH"
            confirm || exit 1
        fi
        export TWC_PREVIOUS_COMMIT=$(git rev-parse HEAD)
        git merge -q --ff-only "origin/$BRANCH" || { log "git merge failed."; exit 1; }

        # If this script changed, install the new version and run it.
        if ! cmp -s "$GIT_DIR/update-twc.sh" "$SELF"; then
            log "update-twc.sh changed, running the new version..."
            install -m 755 "$GIT_DIR/update-twc.sh" "$SELF" || exit 1
            if [ $AUTO -eq 1 ]; then
                exec "$SELF" --after-pull --auto
            else
                exec "$SELF" --after-pull
            fi
        fi
    fi

    local new prev
    new=$(git rev-parse HEAD)
    prev="${TWC_PREVIOUS_COMMIT:-}"

    if deploy && service_healthy; then
        log "Updated to $new. TWCManager is running."
        rm -f "$BAD_COMMIT_FILE"
        "$APP_DIR/twcmanagerctl" status | head -5
        exit 0
    fi

    log "ERROR: update to $new failed or TWCManager does not run. ${HEALTH_REASON:-}"
    if [ -n "$prev" ] && [ "$prev" != "$new" ]; then
        log "Rolling back to $prev."
        echo "$new" > "$BAD_COMMIT_FILE"
        local reason="${HEALTH_REASON:-Deploy failed.}"
        git reset -q --hard "$prev"
        HEALTH_REASON=""
        if deploy && service_healthy; then
            log "Rollback done. Commit $new is skipped until a newer commit arrives."
            alert rollback "Update rolled back" "Update to commit $new failed: $reason
The previous version ($prev) runs again. Commit $new is skipped until a newer commit arrives."
        else
            log "ERROR: rollback also failed. Check: twcmanagerctl log"
            alert update-failed "Update and rollback failed" "Update to commit $new failed: $reason
The rollback to $prev also failed: ${HEALTH_REASON:-deploy failed}. Check on the Pi: twcmanagerctl log"
        fi
    else
        alert update-failed "Update failed" "Update to commit $new failed: ${HEALTH_REASON:-deploy failed}. Check on the Pi: twcmanagerctl log"
    fi
    exit 1
}

# Only one update at a time.
exec 9>"$LOCK_FILE"
flock -n 9 || exit 0

# Run main only after bash has read the whole file, so it is safe to
# replace this file while it runs.
main
exit
