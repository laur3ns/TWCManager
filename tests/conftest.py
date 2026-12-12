"""Load the pure load-control functions from TWCManager.py for testing.

TWCManager.py opens the RS-485 port and starts its main loop at import, so
it cannot be imported. Instead, the needed functions and settings are taken
from its source with the ast module and run in a separate namespace.
"""
import ast
import sys
import json
import math
import os
import threading
import time
import traceback
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / 'TWCManager.py'
sys.path.insert(0, str(ROOT))
import config  # noqa: E402

FUNCTIONS = {
    'log_throttled', 'read_dsmr_current_max', 'calc_max_amps_to_divide',
    'calc_share', 'calc_idle_offer', 'check_green_energy', 'lead_slave_twc',
    'dsmr_state_path', 'meter_watchdog', 'background_tasks_thread',
}
SETTINGS = {
    'mainFuseAmps', 'wiringMaxAmpsAllTWCs', 'wiringMaxAmpsPerTWC',
    'dsmrMaxAgeSeconds', 'failSafeAmps', 'minBudgetAmps', 'idleOfferAmps',
    'idleOfferSteps', 'idleIncreaseDelaySeconds', 'increaseDelaySeconds',
    'timeIncreaseFirstSeen', 'meterFailSafe', 'meterCurrentMax',
    'meterReadTime', 'lastPrintedBudget', 'logThrottleTimes',
    'meterFailSafeSince', 'failSafeAlertSeconds', 'meterWatchdogSeconds',
    'meterWatchdogAlertTime',
}


def load(dsmr_path):
    tree = ast.parse(SOURCE.read_text())
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in FUNCTIONS:
            nodes.append(node)
        elif (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
              and node.targets[0].id in SETTINGS):
            nodes.append(node)
    ns = {
        'json': json, 'math': math, 'os': os, 'time': time, 'traceback': traceback,
        'time_now': lambda: 'T', 'debugLevel': 0,
        'backgroundTasksLock': threading.Lock(),
        'maxAmpsToDivideAmongSlaves': 0, 'slaveTWCRoundRobin': [],
        'twcAmps': 0.0, 'dsmrState': str(dsmr_path),
        'dsmrStateLegacy': str(dsmr_path) + '.legacy',
        'cfg': dict(config.DEFAULTS),
    }
    ns['total_amps_actual_all_twcs'] = lambda: ns['twcAmps']
    ns['alerts'] = []
    ns['send_alert'] = lambda *a: ns['alerts'].append(a)
    exec(compile(ast.Module(nodes, []), str(SOURCE), 'exec'), ns)
    missing = (FUNCTIONS | SETTINGS) - set(ns)
    assert not missing, 'Not found in TWCManager.py: %s' % missing
    return ns


@pytest.fixture
def twc(tmp_path):
    return load(tmp_path / 'dsmr_state.json')


@pytest.fixture
def meter(twc):
    """Write the DSMR state file: meter(current_max, age_seconds=0)."""
    path = twc['dsmrState']

    def write(value, age=0):
        with open(path, 'w') as f:
            json.dump({'state': {'current_max': value}}, f)
        t = time.time() - age
        os.utime(path, (t, t))
    return write
