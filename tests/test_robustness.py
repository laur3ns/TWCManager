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
    twc['meter_watchdog'](now + 1)
    assert len(twc['alerts']) == 1   # at most one email per hour


def test_watchdog_keeps_lower_budget(twc):
    now = time.time()
    twc['meterReadTime'] = now - 30
    twc['maxAmpsToDivideAmongSlaves'] = 0
    twc['meter_watchdog'](now)
    assert twc['maxAmpsToDivideAmongSlaves'] == 0
