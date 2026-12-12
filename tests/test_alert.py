"""Tests for twc-alert.py (no network)."""
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / 'twc-alert.py'


@pytest.fixture
def alert(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('twc_alert', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, 'STATE_DIR', str(tmp_path / 'state'))
    monkeypatch.setattr(mod, 'CONFIG_FILE', str(tmp_path / 'missing.conf'))
    monkeypatch.setattr(mod, 'LEGACY_CONFIG_FILE', str(tmp_path / 'legacy.conf'))
    sent = []
    monkeypatch.setattr(mod, 'send', lambda s, b, c: sent.append(s) or True)
    mod.sent = sent
    return mod


def test_rate_limit_one_per_hour_per_type(alert):
    assert alert.rate_limited('rollback', now=1000) is False
    assert alert.rate_limited('rollback', now=2000) is True
    assert alert.rate_limited('failsafe', now=2000) is False


def test_main_sends_once_per_hour(alert):
    alert.main(['x', 'rollback', 'Update rolled back', 'body'])
    alert.main(['x', 'rollback', 'Update rolled back', 'body'])
    assert len(alert.sent) == 1


def test_config_file_parsing(alert, tmp_path):
    conf = tmp_path / 'twc-alert.conf'
    conf.write_text('# comment\nRESEND_API_KEY=re_123\nALERT_FROM="a@b.c"\nALERT_TO=x@y.z\n')
    assert alert.read_config(str(conf)) == {
        'RESEND_API_KEY': 're_123', 'ALERT_FROM': 'a@b.c', 'ALERT_TO': 'x@y.z'}


def test_missing_config_does_not_fail(tmp_path):
    spec = importlib.util.spec_from_file_location('twc_alert2', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.read_config(str(tmp_path / 'none.conf')) == {}
    assert mod.send('s', 'b', {}) is False


def test_config_new_path_then_old_path(alert, tmp_path):
    legacy = tmp_path / 'legacy.conf'
    legacy.write_text('ALERT_TO=old@example.com\n')
    assert alert.read_config()['ALERT_TO'] == 'old@example.com'
    new = tmp_path / 'new.conf'
    new.write_text('ALERT_TO=new@example.com\n')
    alert.CONFIG_FILE = str(new)
    assert alert.read_config()['ALERT_TO'] == 'new@example.com'
