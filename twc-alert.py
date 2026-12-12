#!/usr/bin/env python3
"""Send an alert email for TWCManager through the Resend API.

Usage:
    twc-alert.py <type> <subject> [body]    send, at most once per hour per type
    twc-alert.py test                       send a test email now

Configuration (outside Git, readable by user pi only):
    /home/pi/.config/twcmanager/twc-alert.conf
    (old path /home/pi/private/twc-alert.conf is read if the new one is missing)
        RESEND_API_KEY=re_...
        ALERT_FROM=sender@example.com
        ALERT_TO=recipient@example.com

If the file or a value is missing, a warning is printed and nothing is sent.
This script never raises an error to its caller: alerts must not stop
TWCManager or the update.
"""
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request

CONFIG_FILE = '/home/pi/.config/twcmanager/twc-alert.conf'
LEGACY_CONFIG_FILE = '/home/pi/private/twc-alert.conf'
STATE_DIR = '/home/pi/scripts/twc-alert-state'
MIN_INTERVAL = 3600  # seconds between two emails of the same type
API_URL = 'https://api.resend.com/emails'


def log(msg):
    print('twc-alert: ' + msg, flush=True)


def read_config(path=None):
    if path is None:
        path = CONFIG_FILE
        if not os.path.exists(path) and os.path.exists(LEGACY_CONFIG_FILE):
            path = LEGACY_CONFIG_FILE
    config = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, value = line.split('=', 1)
                    config[key.strip()] = value.strip().strip('"\'')
    except OSError as e:
        log('WARNING: cannot read %s (%s). No email sent.' % (path, e.strerror))
    return config


def rate_limited(alert_type, now=None):
    """Return True if an email of this type was sent in the last hour.
    Otherwise record the time and return False."""
    now = time.time() if now is None else now
    safe_type = ''.join(c for c in alert_type if c.isalnum() or c in '-_') or 'alert'
    stamp = os.path.join(STATE_DIR, safe_type)
    try:
        if now - os.path.getmtime(stamp) < MIN_INTERVAL:
            return True
    except OSError:
        pass
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(stamp, 'w') as f:
            f.write(str(int(now)))
    except OSError as e:
        log('WARNING: cannot write %s (%s).' % (stamp, e.strerror))
    return False


def send(subject, body, config):
    key = config.get('RESEND_API_KEY')
    sender = config.get('ALERT_FROM')
    recipient = config.get('ALERT_TO')
    if not (key and sender and recipient):
        log('WARNING: RESEND_API_KEY, ALERT_FROM or ALERT_TO missing in %s. No email sent.'
            % CONFIG_FILE)
        return False
    data = json.dumps({
        'from': 'TWCManager <%s>' % sender,
        'to': [a.strip() for a in recipient.split(',') if a.strip()],
        'subject': subject,
        'text': body,
    }).encode()
    req = urllib.request.Request(API_URL, data=data, method='POST', headers={
        'Authorization': 'Bearer ' + key,
        'Content-Type': 'application/json',
        'User-Agent': 'twcmanager-alert/1.0',
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            log('Email sent (%s): %s' % (resp.status, subject))
            return True
    except urllib.error.HTTPError as e:
        log('ERROR: Resend returned %s: %s' % (e.code, e.read()[:300].decode('utf-8', 'replace')))
    except (urllib.error.URLError, OSError) as e:
        log('ERROR: cannot reach Resend: %s' % e)
    return False


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 0
    host = socket.gethostname()
    if argv[1] == 'test':
        subject = '[TWCManager %s] Test email' % host
        body = 'This is a test email from twc-alert.py on %s.' % host
        return 0 if send(subject, body, read_config()) else 1
    alert_type = argv[1]
    subject = '[TWCManager %s] %s' % (host, argv[2] if len(argv) > 2 else alert_type)
    body = argv[3] if len(argv) > 3 else subject
    if rate_limited(alert_type):
        log('Not sent, %s already sent in the last hour: %s' % (alert_type, subject))
        return 0
    send(subject, body + '\n\nTime: %s\nHost: %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), host),
         read_config())
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv))
    except Exception as e:  # never fail the caller
        log('ERROR: %s' % e)
        sys.exit(0)
