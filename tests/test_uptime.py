"""Uptime of TWCManager.py for the web page (getStatusJson)."""
import ast
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / 'TWCManager.py'


def load(startMonotonic):
    tree = ast.parse(SOURCE.read_text())
    nodes = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name == 'uptime_status']
    assert nodes, 'uptime_status not found in TWCManager.py'
    ns = {'time': time, 'startMonotonic': startMonotonic}
    exec(compile(ast.Module(nodes, []), str(SOURCE), 'exec'), ns)
    return ns['uptime_status']


def test_uptime_and_start_time():
    uptime_status = load(startMonotonic=100.0)
    s = uptime_status(100.0 + 3 * 86400 + 125.4)
    assert s['uptime'] == 3 * 86400 + 125
    assert abs(s['startTime'] - (time.time() - s['uptime'])) <= 2


def test_uptime_never_negative():
    uptime_status = load(startMonotonic=100.0)
    assert uptime_status(50.0)['uptime'] == 0


def test_start_monotonic_is_set_at_module_level():
    tree = ast.parse(SOURCE.read_text())
    names = [t.id for n in tree.body if isinstance(n, ast.Assign)
             for t in n.targets if isinstance(t, ast.Name)]
    assert 'startMonotonic' in names
