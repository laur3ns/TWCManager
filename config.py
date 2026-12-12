"""TWCManager settings.

The defaults below are kept in Git. To change a setting on the Pi without a
code change, put only that key in the override file (JSON), for example:

    {"debugLevel": 2}

Override file: /home/pi/.config/twcmanager/twcmanager.json (or the path in
the environment variable TWC_CONFIG). If that file does not exist, the old
path /home/pi/private/twcmanager.json is read. Auto-update never changes
this file.

Each value is checked against its type and range. An unknown key or a bad
value is reported and the default is used, so one bad line does not stop
charging.
"""
import json
import os

# Settings and secrets on disk. /home/pi/private was a link to
# /run/user/1000, which systemd deletes at logout of pi and at reboot.
CONFIG_DIR = '/home/pi/.config/twcmanager'
LEGACY_DIR = '/home/pi/private'
# Meter state, written every second: in RAM, made at boot by
# /etc/tmpfiles.d/twc.conf, kept at logout.
DSMR_STATE = '/run/twc/dsmr_state.json'
LEGACY_DSMR_STATE = LEGACY_DIR + '/dsmr_state.json'


def find_file(name):
    """Return the path of a file in CONFIG_DIR, or in LEGACY_DIR if it is
    only there."""
    path = os.path.join(CONFIG_DIR, name)
    legacy = os.path.join(LEGACY_DIR, name)
    if not os.path.exists(path) and os.path.exists(legacy):
        return legacy
    return path


CONFIG_FILE = os.environ.get('TWC_CONFIG') or find_file('twcmanager.json')

# name: (default, type, minimum, maximum, description)
SETTINGS = {
    'rs485Adapter': ('/dev/serial/by-id/usb-FTDI_USB-RS485_Cable_FT2URZ1S-if00-port0',
                     str, None, None, 'Serial port of the RS-485 adapter.'),
    # Wiring and RCBOs are rated for 25A. Never set these above the rating of
    # the wiring and the circuit breakers.
    'wiringMaxAmpsAllTWCs': (25, int, 6, 32, 'Most current for all TWCs together (A).'),
    'wiringMaxAmpsPerTWC': (25, int, 6, 32, 'Most current for one TWC (A).'),
    'mainFuseAmps': (25, int, 6, 100, 'Rating of the main grid connection, per phase (A).'),
    'minAmpsPerTWC': (0, int, 0, 32, 'Lowest current offered to a charging TWC (A).'),
    'dsmrState': (DSMR_STATE, str, None, None,
                  'DSMR meter state file (JSON, key state.current_max). The old '
                  'path ' + LEGACY_DSMR_STATE + ' is used if it is newer.'),
    'dsmrMaxAgeSeconds': (10, int, 2, 300, 'Meter data older than this is stale (s).'),
    'failSafeAmps': (6, int, 0, 32, 'Limit for all TWCs when meter data is missing, invalid or stale (A).'),
    'minBudgetAmps': (0, int, 0, 32, 'Lowest budget with valid meter data. 0 = pause charging, 6 = never pause (A).'),
    'idleOfferAmps': (16, int, 6, 32, 'Most current offered to a TWC with no car drawing current (A).'),
    'idleOfferSteps': ([6, 10, 16], list, 6, 32, 'Steps for the offer to an idle TWC (A, ascending).'),
    'idleIncreaseDelaySeconds': (300, int, 0, 3600, 'Delay before an idle TWC gets a higher step (s).'),
    'increaseDelaySeconds': (10, int, 0, 600, 'Delay before the budget increases by more than 1A (s).'),
    'failSafeAlertSeconds': (300, int, 60, 86400, 'Email when the fail safe is active longer than this (s).'),
    'debugLevel': (1, int, 0, 11, '0 = errors, 1 = normal, 2 = more detail, 9 = raw RS-485, 10-11 = all.'),
    'displayMilliseconds': (False, bool, None, None, 'Show milliseconds in log times.'),
}

DEFAULTS = {name: spec[0] for name, spec in SETTINGS.items()}


def check(name, value):
    """Return None if value is valid for setting name, else the reason."""
    if name not in SETTINGS:
        return 'unknown setting'
    default, typ, lo, hi, _ = SETTINGS[name]
    if typ is int:
        # bool is a subclass of int in Python: refuse it here.
        if isinstance(value, bool) or not isinstance(value, int):
            return 'must be a whole number'
        values = [value]
    elif typ is list:
        if (not isinstance(value, list) or not value
                or any(isinstance(v, bool) or not isinstance(v, int) for v in value)):
            return 'must be a list of whole numbers'
        if value != sorted(set(value)):
            return 'must be ascending without repeats'
        values = value
    elif not isinstance(value, typ):
        return 'must be of type ' + typ.__name__
    else:
        values = []
    for v in values:
        if lo is not None and v < lo:
            return 'must be at least %s' % lo
        if hi is not None and v > hi:
            return 'must be at most %s' % hi
    return None


def load(path=None):
    """Return (values, sources, errors).

    values: all settings, defaults with valid overrides applied.
    sources: name -> 'default' or 'file'.
    errors: list of messages for unreadable files, unknown keys or bad values.
    """
    path = path or CONFIG_FILE
    values = dict(DEFAULTS)
    values['idleOfferSteps'] = list(values['idleOfferSteps'])
    sources = {name: 'default' for name in SETTINGS}
    errors = []
    try:
        with open(path) as f:
            overrides = json.load(f)
    except FileNotFoundError:
        return values, sources, errors
    except (OSError, ValueError) as e:
        errors.append('Cannot read %s: %s. Using defaults.' % (path, e))
        return values, sources, errors
    if not isinstance(overrides, dict):
        errors.append('%s must contain a JSON object. Using defaults.' % path)
        return values, sources, errors

    for name, value in overrides.items():
        reason = check(name, value)
        if reason:
            errors.append('%s: %s = %r %s. Using default %r.'
                          % (path, name, value, reason, DEFAULTS.get(name)))
            continue
        values[name] = value
        sources[name] = 'file'

    # Cross checks: the fail safe and the idle offer may not exceed the wiring.
    for name in ('failSafeAmps', 'idleOfferAmps', 'wiringMaxAmpsPerTWC'):
        if values[name] > values['wiringMaxAmpsAllTWCs']:
            errors.append('%s %s > wiringMaxAmpsAllTWCs %s. Using %s.'
                          % (name, values[name], values['wiringMaxAmpsAllTWCs'],
                             values['wiringMaxAmpsAllTWCs']))
            values[name] = values['wiringMaxAmpsAllTWCs']
    return values, sources, errors


def describe(values, sources):
    """One line per setting, for the debug page."""
    return '\n'.join('%s = %r (%s)' % (name, values[name], sources[name])
                     for name in SETTINGS)
