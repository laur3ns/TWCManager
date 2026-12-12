"""Tests for config.py: defaults, overrides and range checks."""
import json

import config


def write(tmp_path, data):
    path = tmp_path / 'twcmanager.json'
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return str(path)


def test_no_file_gives_defaults(tmp_path):
    values, sources, errors = config.load(str(tmp_path / 'missing.json'))
    assert values == config.DEFAULTS
    assert set(sources.values()) == {'default'}
    assert errors == []


def test_defaults_are_valid():
    for name, value in config.DEFAULTS.items():
        assert config.check(name, value) is None, name


def test_current_site_values():
    d = config.DEFAULTS
    assert d['wiringMaxAmpsAllTWCs'] == 25 and d['wiringMaxAmpsPerTWC'] == 25
    assert d['mainFuseAmps'] == 25 and d['failSafeAmps'] == 6
    assert d['minBudgetAmps'] == 0 and d['idleOfferAmps'] == 16
    assert d['idleOfferSteps'] == [6, 10, 16] and d['debugLevel'] == 1


def test_valid_override(tmp_path):
    values, sources, errors = config.load(write(tmp_path, {'debugLevel': 2, 'minBudgetAmps': 6}))
    assert values['debugLevel'] == 2 and sources['debugLevel'] == 'file'
    assert values['minBudgetAmps'] == 6
    assert sources['failSafeAmps'] == 'default'
    assert errors == []


def test_bad_values_use_default(tmp_path):
    values, sources, errors = config.load(write(tmp_path, {
        'wiringMaxAmpsAllTWCs': 80,      # above range
        'debugLevel': '2',               # wrong type
        'displayMilliseconds': 1,        # not a bool
        'idleOfferSteps': [16, 6],       # not ascending
        'chargeNowAmps': 25,             # unknown
    }))
    assert values['wiringMaxAmpsAllTWCs'] == 25
    assert values['debugLevel'] == 1
    assert values['displayMilliseconds'] is False
    assert values['idleOfferSteps'] == [6, 10, 16]
    assert len(errors) == 5
    assert set(sources.values()) == {'default'}


def test_bool_is_not_int(tmp_path):
    values, _, errors = config.load(write(tmp_path, {'failSafeAmps': True}))
    assert values['failSafeAmps'] == 6 and errors


def test_unreadable_file_uses_defaults(tmp_path):
    values, _, errors = config.load(write(tmp_path, '{not json'))
    assert values == config.DEFAULTS and len(errors) == 1
    values, _, errors = config.load(write(tmp_path, '[1, 2]'))
    assert values == config.DEFAULTS and len(errors) == 1


def test_limits_never_exceed_wiring(tmp_path):
    values, _, errors = config.load(write(tmp_path, {
        'wiringMaxAmpsAllTWCs': 10, 'failSafeAmps': 16, 'idleOfferAmps': 16}))
    assert values['failSafeAmps'] == 10 and values['idleOfferAmps'] == 10
    assert values['wiringMaxAmpsPerTWC'] == 10
    assert len(errors) == 3


def test_defaults_not_changed_by_load(tmp_path):
    values, _, _ = config.load(str(tmp_path / 'missing.json'))
    values['idleOfferSteps'].append(20)
    assert config.DEFAULTS['idleOfferSteps'] == [6, 10, 16]


def test_settings_folder_is_on_disk():
    # /home/pi/private is a link to /run/user/1000, deleted at logout.
    assert config.CONFIG_DIR == '/home/pi/.config/twcmanager'
    assert config.DEFAULTS['dsmrState'] == '/run/twc/dsmr_state.json'


def test_find_file_prefers_new_then_old(tmp_path, monkeypatch):
    new, old = tmp_path / 'new', tmp_path / 'old'
    new.mkdir()
    old.mkdir()
    monkeypatch.setattr(config, 'CONFIG_DIR', str(new))
    monkeypatch.setattr(config, 'LEGACY_DIR', str(old))
    assert config.find_file('x.json') == str(new / 'x.json')
    (old / 'x.json').write_text('{}')
    assert config.find_file('x.json') == str(old / 'x.json')
    (new / 'x.json').write_text('{}')
    assert config.find_file('x.json') == str(new / 'x.json')
