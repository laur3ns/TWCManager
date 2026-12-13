"""Errors must never stop charger control (see the IPC incident of 20261212)."""
import queue
import threading
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / 'TWCManager.py'


# --- Item 1: the lock is always released ------------------------------------

def test_lock_always_released():
    """backgroundTasksLock is only used with 'with', so an error never leaves
    it locked (a locked lock stops the main loop)."""
    src = SOURCE.read_text()
    assert 'backgroundTasksLock.acquire(' not in src
    assert 'backgroundTasksLock.release(' not in src
    assert src.count('with backgroundTasksLock:') >= 3


# --- Item 2: background thread survives errors; meter watchdog --------------

def test_background_thread_survives_error(twc):
    calls = []

    def check():
        calls.append(1)
        if len(calls) == 1:
            raise ValueError('test error')

    twc['check_green_energy'] = check
    twc['backgroundTasksQueue'] = queue.Queue()
    twc['backgroundTasksCmds'] = {}
    t = threading.Thread(target=twc['background_tasks_thread'], daemon=True)
    t.start()
    for _ in range(2):
        twc['backgroundTasksCmds']['checkGreenEnergy'] = True
        twc['backgroundTasksQueue'].put({'cmd': 'checkGreenEnergy'})
        twc['backgroundTasksQueue'].join()
    assert len(calls) == 2          # the second task ran after the error
    assert t.is_alive()
    assert twc['backgroundTasksCmds'] == {}   # flag cleared after the error


def test_watchdog_quiet_when_meter_checked(twc):
    now = time.time()
    twc['meterReadTime'] = now - 2
    twc['maxAmpsToDivideAmongSlaves'] = 25
    assert twc['meter_watchdog'](now) is False
    assert twc['maxAmpsToDivideAmongSlaves'] == 25


def test_watchdog_quiet_before_first_check(twc):
    twc['meterReadTime'] = 0
    twc['maxAmpsToDivideAmongSlaves'] = 0
    assert twc['meter_watchdog'](time.time()) is False


def test_watchdog_limits_to_failsafe(twc):
    now = time.time()
    twc['meterReadTime'] = now - 30
    twc['maxAmpsToDivideAmongSlaves'] = 25
    assert twc['meter_watchdog'](now) is True
    assert twc['maxAmpsToDivideAmongSlaves'] == twc['failSafeAmps'] == 6
    assert len(twc['alerts']) == 1


def test_watchdog_keeps_lower_budget(twc):
    now = time.time()
    twc['meterReadTime'] = now - 30
    twc['maxAmpsToDivideAmongSlaves'] = 0
    twc['meter_watchdog'](now)
    assert twc['maxAmpsToDivideAmongSlaves'] == 0


# --- Items 3 and 4: main loop errors ------------------------------------------

import ast  # noqa: E402
import errno  # noqa: E402

import pytest  # noqa: E402


class SerialException(IOError):
    pass


class FakeSerial:
    SerialException = SerialException


def load_loop_functions():
    names = {'main_loop_error', 'serial_port_lost'}
    settings = {'loopErrorExitSeconds', 'loopErrorGapSeconds',
                'loopErrorSince', 'loopErrorLast'}
    tree = ast.parse(SOURCE.read_text())
    nodes = [n for n in tree.body
             if (isinstance(n, ast.FunctionDef) and n.name in names)
             or (isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                 and n.targets[0].id in settings)]
    ns = {'serial': FakeSerial, 'errno': errno}
    exec(compile(ast.Module(nodes, []), str(SOURCE), 'exec'), ns)
    assert names | settings <= set(ns)
    return ns


def test_no_long_sleep_after_error():
    assert 'time.sleep(5)' not in SOURCE.read_text()


def test_repeated_errors_exit_after_60s():
    ns = load_loop_functions()
    t = 1000.0
    for i in range(600):          # one error every 0.1 s for 60 s
        assert ns['main_loop_error'](t + i * 0.1) is False
    assert ns['main_loop_error'](t + 60.2) is True


def test_occasional_errors_never_exit():
    ns = load_loop_functions()
    for i in range(100):          # one error every 10 s
        assert ns['main_loop_error'](1000.0 + i * 10) is False


@pytest.mark.parametrize('error, lost', [
    (SerialException('device disconnected'), True),
    (OSError(errno.EIO, 'Input/output error'), True),
    (OSError(errno.ENODEV, 'No such device'), True),
    (OSError(errno.ENOENT, 'No such file'), False),
    (ValueError('bad value'), False),
    (KeyError('x'), False),
])
def test_serial_port_lost(error, lost):
    assert load_loop_functions()['serial_port_lost'](error) is lost


# --- Item 5: systemd watchdog notify -----------------------------------------

import os  # noqa: E402
import socket  # noqa: E402


def load_functions(names, extra=None):
    tree = ast.parse(SOURCE.read_text())
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ns = {'os': os, 'socket': socket, 'time': time}
    ns.update(extra or {})
    exec(compile(ast.Module(nodes, []), str(SOURCE), 'exec'), ns)
    assert set(names) <= set(ns)
    return ns


def test_sd_notify_without_systemd(monkeypatch):
    monkeypatch.delenv('NOTIFY_SOCKET', raising=False)
    assert load_functions({'sd_notify'})['sd_notify']('WATCHDOG=1') is False


def test_sd_notify_sends_to_socket(monkeypatch, tmp_path):
    path = str(tmp_path / 'notify.sock')
    server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    server.bind(path)
    try:
        monkeypatch.setenv('NOTIFY_SOCKET', path)
        assert load_functions({'sd_notify'})['sd_notify']('WATCHDOG=1') is True
        assert server.recv(100) == b'WATCHDOG=1'
    finally:
        server.close()


def test_service_has_watchdog():
    unit = (SOURCE.parent / 'twcmanager.service').read_text()
    assert 'Type=notify' in unit and 'WatchdogSec=30' in unit
    src = SOURCE.read_text()
    assert "sd_notify('READY=1')" in src and "sd_notify('WATCHDOG=1')" in src


# --- Item 6: alert processes at most once per type per hour ------------------

class FakeSubprocess:
    DEVNULL = -3

    def __init__(self):
        self.started = []

    def Popen(self, args, **kw):
        self.started.append(args)


def test_alert_process_once_per_hour(monkeypatch):
    sub = FakeSubprocess()
    ns = load_functions({'send_alert'}, {
        'subprocess': sub, 'alertScript': 'twc-alert.py',
        'alertMinInterval': 3600, 'alertLastSent': {}})
    clock = [1000.0]
    monkeypatch.setattr(time, 'monotonic', lambda: clock[0])
    for i in range(100):           # 100 calls in 100 s
        clock[0] = 1000.0 + i
        ns['send_alert']('failsafe', 'subject')
    assert len(sub.started) == 1
    ns['send_alert']('charger-3760', 'subject')   # other type: own limit
    assert len(sub.started) == 2
    clock[0] = 1000.0 + 3601
    ns['send_alert']('failsafe', 'subject')
    assert len(sub.started) == 3


# --- Item 7: monotonic timers --------------------------------------------------

def test_timers_use_monotonic_clock():
    """Only the meter file age, the web page time and the start time shown
    on the web page use the wall clock."""
    src = SOURCE.read_text()
    code = [ln for ln in src.splitlines() if not ln.lstrip().startswith('#')]
    wall = [ln.strip() for ln in code if 'time.time()' in ln]
    assert wall == [
        "return {'uptime': round(uptime), 'startTime': round(time.time() - uptime)}",
        'age = time.time() - os.path.getmtime(path)',
        "'time': round(time.time()),",
    ]


def test_log_throttled_first_message_at_boot(twc, capsys):
    """time.monotonic() is near 0 shortly after boot: the first message
    must still be printed."""
    twc['logThrottleTimes'].clear()
    real = time.monotonic
    try:
        time.monotonic = lambda: 5.0
        twc['log_throttled']('k', 'first')
        twc['log_throttled']('k', 'second')
    finally:
        time.monotonic = real
    assert capsys.readouterr().out == 'first\n'


def test_meter_file_in_future_is_stale(twc, meter):
    meter(5, age=-60)   # file time 60 s in the future (clock jumped back)
    assert twc['read_dsmr_current_max']() is None


def test_meter_file_small_future_ok(twc, meter):
    meter(5, age=-1)
    assert twc['read_dsmr_current_max']() == 5


# --- Item 8: git network timeout in the update script ------------------------

def test_update_script_git_timeout():
    script = (SOURCE.parent / 'update-twc.sh').read_text()
    assert 'timeout "$GIT_TIMEOUT" git ls-remote' in script
    assert 'timeout "$GIT_TIMEOUT" git fetch' in script


# --- Upstream 7fb019a: 20-byte messages of firmware 4.5.3 and newer -----------

@pytest.mark.parametrize('length, ok', [
    (13, False), (14, True), (15, False), (16, True),
    (17, False), (19, False), (20, True), (22, False),
])
def test_msg_length_ok(length, ok):
    ns = load_functions({'msg_length_ok'})
    assert ns['msg_length_ok'](bytearray(length)) is ok


def test_unknown_20_byte_messages_only_at_debug_level():
    src = SOURCE.read_text()
    assert "foundMsgMatch == False and (len(msg) != 20 or debugLevel >= 2)" in src
