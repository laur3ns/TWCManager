# TWCManager
TWCManager lets you control the amount of power delivered by a Tesla Wall Connector (TWC) to the car it's charging.  This can save around 6kWh per month when used to track a local green energy source like solar panels on your roof.  It can also avoid drawing grid energy for those without net metering or limit charging to times of day when prices are cheapest.

Due to hardware limitations, TWCManager will not work with Tesla's older High Power Wall Connectors (HPWCs) that were discontinued around April 2016.

See **TWCManager Installation.pdf** for how to install and use.

## Running on the Pi (laur3ns variant)

- TWCManager runs as the systemd service `twcmanager` (user `pi`) and restarts automatically.
- `twcmanagerctl {start|stop|restart|status|log}` controls the service. `log` follows the journal.
- `update-twc.sh` pulls from GitHub, installs the app, the web interface (`/var/www/html`) and the service, and restarts it. One run is enough.
- Auto-update: `twc-update.timer` checks GitHub every minute and runs `update-twc.sh --auto` when there is a new commit. If TWCManager does not run, or charger 3760 or 0861 does not reply within 30 s, the previous version is deployed again. Log: `journalctl -u twc-update`. Stop: `sudo systemctl disable --now twc-update.timer`.
- Settings: defaults and allowed ranges are in `config.py`. To change a setting on the Pi only, put it in `/home/pi/private/twcmanager.json`, for example `{"debugLevel": 2}`, and run `twcmanagerctl restart`. Auto-update does not change this file. A bad value is logged, emailed and replaced by the default. `debug.php` > Dump state shows each setting and its source.
- Tests: `pip install -r requirements-dev.txt && pytest tests` (no hardware needed). GitHub Actions runs them with lint and PHP/shell syntax checks on every PR.
- Email alerts (`twc-alert.py`, Resend API): update rolled back or failed, fail safe active for more than 5 minutes, a charger that stops replying, TWCManager stopping by itself. At most one email per type per hour. Settings in `/home/pi/private/twc-alert.conf` (not in Git): `RESEND_API_KEY`, `ALERT_FROM`, `ALERT_TO`. Test: `python3 /home/pi/scripts/twc/twc-alert.py test`.

## Protocol notes
See [docs/PROTOCOL.md](docs/PROTOCOL.md) for the RS-485 load sharing protocol notes.
