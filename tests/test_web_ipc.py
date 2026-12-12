"""Web interface IPC queue: TWCManager must survive a removed queue.

systemd-logind removes the SysV IPC queues of user pi when pi logs out
(RemoveIPC=yes). Before the fix, every receive then raised ExistentialError,
the main loop slept 5 s per error and stopped reading RS-485.
"""
import ast
import time
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parent.parent / 'TWCManager.py'
FUNCTIONS = {'log_throttled', 'open_web_ipc_queue', 'web_ipc_receive'}


class BusyError(Exception):
    pass


class ExistentialError(Exception):
    pass


class FakeQueue:
    def __init__(self, removed=False, messages=()):
        self.removed = removed
        self.messages = list(messages)

    def receive(self, block, msgType):
        if self.removed:
            raise ExistentialError('The queue no longer exists')
        if not self.messages:
            raise BusyError('No message')
        return self.messages.pop(0)


class FakeSysvIpc:
    BusyError = BusyError
    ExistentialError = ExistentialError
    IPC_CREAT = 0o1000

    def __init__(self):
        self.created = []

    def ftok(self, path, char, silence_warning=False):
        return 1234

    def MessageQueue(self, key, flags, mode):
        q = FakeQueue(messages=[(b'new', 2)])
        self.created.append((key, flags, mode, q))
        return q


def load(sysv_ipc_module, queue):
    tree = ast.parse(SOURCE.read_text())
    nodes = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name in FUNCTIONS]
    ns = {'sysv_ipc': sysv_ipc_module, 'time': time, 'time_now': lambda: 'T',
          'logThrottleTimes': {}, 'webIPCdir': '/tmp/', 'webIPCqueue': queue}
    exec(compile(ast.Module(nodes, []), str(SOURCE), 'exec'), ns)
    assert FUNCTIONS <= set(ns), 'Not found in TWCManager.py'
    return ns


def test_receive_returns_message():
    ns = load(FakeSysvIpc(), FakeQueue(messages=[(b'getStatusJson', 2)]))
    assert ns['web_ipc_receive']() == (b'getStatusJson', 2)


def test_receive_none_when_no_message():
    ns = load(FakeSysvIpc(), FakeQueue())
    assert ns['web_ipc_receive']() is None


def test_removed_queue_is_recreated(capsys):
    ipc = FakeSysvIpc()
    old = FakeQueue(removed=True)
    ns = load(ipc, old)

    assert ns['web_ipc_receive']() is None
    assert len(ipc.created) == 1
    key, flags, mode, new = ipc.created[0]
    assert flags == ipc.IPC_CREAT and mode == 0o666
    assert ns['webIPCqueue'] is new
    assert 'removed' in capsys.readouterr().out
    # The next receive uses the new queue.
    assert ns['web_ipc_receive']() == (b'new', 2)


def test_web_errors_never_stop_rs485_loop():
    """The try block around web_ipc_receive() in the main loop must catch
    every Exception without a sleep, so the RS-485 part after it always
    runs."""
    tree = ast.parse(SOURCE.read_text())
    tries = [node for node in ast.walk(tree) if isinstance(node, ast.Try) and any(
        isinstance(n, ast.Call) and getattr(n.func, 'id', '') == 'web_ipc_receive'
        for stmt in node.body for n in ast.walk(stmt))]
    assert tries, 'web_ipc_receive() not called in a try block'
    # The innermost try (the outer one is the whole main loop).
    node = min(tries, key=lambda t: t.end_lineno - t.lineno)
    handlers = [h for h in node.handlers
                if h.type is None or ast.unparse(h.type) == 'Exception']
    assert handlers, 'web errors are not all caught'
    for h in handlers:
        assert 'sleep' not in ast.unparse(h)


def test_real_queue_removed_and_recreated(tmp_path):
    """Same as above with real SysV IPC (skipped if sysv_ipc is missing)."""
    sysv_ipc = pytest.importorskip('sysv_ipc')
    ns = load(sysv_ipc, None)
    ns['webIPCdir'] = str(tmp_path) + '/'
    q = ns['open_web_ipc_queue']()
    ns['webIPCqueue'] = q
    try:
        q.remove()  # what logind does on logout
        assert ns['web_ipc_receive']() is None
        new = ns['webIPCqueue']
        assert new.id != q.id
        new.send(b'hello', type=2)
        assert ns['web_ipc_receive']() == (b'hello', 2)
    finally:
        try:
            ns['webIPCqueue'].remove()
        except Exception:
            pass


def test_lock_always_released():
    """backgroundTasksLock must only be used with 'with', so an error never
    leaves it locked (that would stop the main loop)."""
    src = SOURCE.read_text()
    assert 'backgroundTasksLock.acquire(' not in src
    assert 'backgroundTasksLock.release(' not in src
    assert src.count('with backgroundTasksLock:') >= 2
