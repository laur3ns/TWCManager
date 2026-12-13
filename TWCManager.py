#!/usr/bin/python3

################################################################################
# Code and TWC protocol reverse engineering by Chris Dragon.
#
# Additional logs and hints provided by Teslamotorsclub.com users:
#   TheNoOne, IanAmber, and twc.
# Thank you!
#
# For support and information, please read through this thread:
# https://teslamotorsclub.com/tmc/threads/new-wall-connector-load-sharing-protocol.72830
#
# Report bugs at https://github.com/cdragon/TWCManager/issues
#
# This software is released under the "Unlicense" model: http://unlicense.org
# This means source code and TWC protocol knowledge are released to the general
# public free for personal or commercial use. I hope the knowledge will be used
# to increase the use of green energy sources by controlling the time and power
# level of car charging.
#
# WARNING:
# Misuse of the protocol described in this software can direct a Tesla Wall
# Charger to supply more current to a car than the charger wiring was designed
# for. This will trip a circuit breaker or may start a fire in the unlikely
# event that the circuit breaker fails.
# This software was not written or designed with the benefit of information from
# Tesla and there is always a small possibility that some unforeseen aspect of
# its operation could damage a Tesla vehicle or a Tesla Wall Charger. All
# efforts have been made to avoid such damage and this software is in active use
# on the author's own vehicle and TWC.
#
# In short, USE THIS SOFTWARE AT YOUR OWN RISK.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN
# ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
# WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
#
# For more information, please visit http://unlicense.org

################################################################################
# TWCManager acts as a fake master Tesla Wall Connector (TWC) on the RS-485
# bus and sets the charge current of the slave TWCs (rotary switch F).
# Protocol notes: docs/PROTOCOL.md.

import serial
import time
import re
import subprocess
import queue
import math
import struct
import traceback
import sysv_ipc
import sys
import errno
# Laur3ns: all timers use time.monotonic(), which never jumps. The Pi has
# no real-time clock, so the wall clock (time.time()) can jump at boot when
# NTP corrects it. The wall clock is only used for the meter file age and
# the time shown on the web page.
import socket
import json
import os
from datetime import datetime
import threading


##########################
#
# Configuration parameters
#
# Laur3ns: the settings, their defaults and their ranges are in config.py.
# Local overrides: /home/pi/.config/twcmanager/twcmanager.json (outside Git), for example
# {"debugLevel": 2}. See config.py.
import config
cfg, cfgSources, cfgErrors = config.load()

rs485Adapter = cfg['rs485Adapter']
wiringMaxAmpsAllTWCs = cfg['wiringMaxAmpsAllTWCs']
wiringMaxAmpsPerTWC = cfg['wiringMaxAmpsPerTWC']
mainFuseAmps = cfg['mainFuseAmps']
minAmpsPerTWC = cfg['minAmpsPerTWC']
dsmrState = cfg['dsmrState']
dsmrStateLegacy = config.LEGACY_DSMR_STATE
dsmrMaxAgeSeconds = cfg['dsmrMaxAgeSeconds']
failSafeAmps = cfg['failSafeAmps']
minBudgetAmps = cfg['minBudgetAmps']
idleOfferAmps = cfg['idleOfferAmps']
idleOfferSteps = cfg['idleOfferSteps']
idleIncreaseDelaySeconds = cfg['idleIncreaseDelaySeconds']
debugLevel = cfg['debugLevel']
displayMilliseconds = cfg['displayMilliseconds']

# TWC's rs485 port runs at 9600 baud which has been verified with an
# oscilloscope. Don't change this unless something changes in future hardware.
baud = 9600

# All TWCs ship with a random two-byte TWCID. We default to using 0x7777 as our
# fake TWC ID. There is a 1 in 64535 chance that this ID will match each real
# TWC on the network, in which case you should pick a different random id below.
# This isn't really too important because even if this ID matches another TWC on
# the network, that TWC will pick its own new random ID as soon as it sees ours
# conflicts.
fakeTWCID = bytearray(b'\x78\x87')

# TWCs send a seemingly-random byte after their 2-byte TWC id in a number of
# messages. I call this byte their "Sign" for lack of a better term. The byte
# never changes unless the TWC is reset or power cycled. We use hard-coded
# values for now because I don't know if there are any rules to what values can
# be chosen. I picked 77 because it's easy to recognize when looking at logs.
# These shouldn't need to be changed.
masterSign = bytearray(b'\x88')

#
# End configuration parameters
#
##############################


##############################
#
# Begin functions
#

# Laur3ns: print a message at most once per interval for each key, so
# repeated warnings do not flood the log.
logThrottleTimes = {}

def log_throttled(key, msg, interval=60):
    now = time.monotonic()
    # 'key not in' and not a default of 0: time.monotonic() starts near 0 at boot.
    if(key not in logThrottleTimes or now - logThrottleTimes[key] >= interval):
        logThrottleTimes[key] = now
        print(msg)

# Laur3ns: send an alert email with twc-alert.py (Resend API). The script
# limits each alert type to one email per hour and never blocks: it runs as
# a separate process.
alertScript = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'twc-alert.py')

alertMinInterval = 3600
alertLastSent = {}

def send_alert(alertType, subject, body=''):
    # Laur3ns: at most one process for each alert type for each hour. Some
    # callers (fail safe) call this about once per second.
    now = time.monotonic()
    if(now - alertLastSent.get(alertType, -alertMinInterval) < alertMinInterval):
        return False
    alertLastSent[alertType] = now
    try:
        subprocess.Popen(['python3', alertScript, alertType, subject, body],
                         stdin=subprocess.DEVNULL)
    except Exception as e:
        print('send_alert failed: ' + str(e))
    return True


# Laur3ns: systemd notify protocol (Type=notify, WatchdogSec in
# twcmanager.service). Without NOTIFY_SOCKET (tests, manual start) this does
# nothing.
def sd_notify(state):
    addr = os.environ.get('NOTIFY_SOCKET')
    if(not addr):
        return False
    if(addr[0] == '@'):
        addr = '\0' + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(addr)
            sock.sendall(state.encode('ascii'))
        return True
    except OSError:
        return False

timeLastWatchdogNotify = 0

def time_now():
    global displayMilliseconds
    return(datetime.now().strftime("%H:%M:%S" + (
        ".%f" if displayMilliseconds else "")))

def hex_str(ba:bytearray):
    return " ".join("{:02X}".format(c) for c in ba)

def trim_pad(s:bytearray, makeLen):
    # Trim or pad s with zeros so that it's makeLen length.
    while(len(s) < makeLen):
        s += b'\x00'

    if(len(s) > makeLen):
        s = s[0:makeLen]

    return s


def send_msg(msg):
    # Send msg on the RS485 network. We'll escape bytes with a special meaning,
    # add a CRC byte to the message end, and add a C0 byte to the start and end
    # to mark where it begins and ends.
    global ser, timeLastTx

    msg = bytearray(msg)
    checksum = 0
    for i in range(1, len(msg)):
        checksum += msg[i]

    msg.append(checksum & 0xFF)

    # Escaping special chars:
    # The protocol uses C0 to mark the start and end of the message.  If a C0
    # must appear within the message, it is 'escaped' by replacing it with
    # DB and DC bytes.
    # A DB byte in the message is escaped by replacing it with DB DD.
    #
    # User FuzzyLogic found that this method of escaping and marking the start
    # and end of messages is based on the SLIP protocol discussed here:
    #   https://en.wikipedia.org/wiki/Serial_Line_Internet_Protocol
    i = 0
    while(i < len(msg)):
        if(msg[i] == 0xc0):
            msg[i:i+1] = b'\xdb\xdc'
            i = i + 1
        elif(msg[i] == 0xdb):
            msg[i:i+1] = b'\xdb\xdd'
            i = i + 1
        i = i + 1

    msg = bytearray(b'\xc0' + msg + b'\xc0')

    if(debugLevel >= 9):
        print("Tx@" + time_now() + ": " + hex_str(msg))

    ser.write(msg)

    timeLastTx = time.monotonic()

def unescape_msg(msg:bytearray, msgLen):
    # Given a message received on the RS485 network, remove leading and trailing
    # C0 byte, unescape special byte values, and verify its data matches the CRC
    # byte.
    msg = msg[0:msgLen]

    # See notes in send_msg() for the way certain bytes in messages are escaped.
    # We basically want to change db dc into c0 and db dd into db.
    # Only scan to one less than the length of the string to avoid running off
    # the end looking at i+1.
    i = 0
    while i < len(msg):
        if(msg[i] == 0xdb):
            if(msg[i+1] == 0xdc):
                # Replace characters at msg[i] and msg[i+1] with 0xc0,
                # shortening the string by one character. In Python, msg[x:y]
                # refers to a substring starting at x and ending immediately
                # before y. y - x is the length of the substring.
                msg[i:i+2] = [0xc0]
            elif(msg[i+1] == 0xdd):
                msg[i:i+2] = [0xdb]
            else:
                print(time_now(), "ERROR: Special character 0xDB in message is " \
                  "followed by invalid character 0x%02X.  " \
                  "Message may be corrupted." %
                  (msg[i+1]))

                # Replace the character with something even though it's probably
                # not the right thing.
                msg[i:i+2] = [0xdb]
        i = i+1

    # Remove leading and trailing C0 byte.
    msg = msg[1:len(msg)-1]
    return msg


def send_master_linkready1():
    if(debugLevel >= 1):
        print(time_now() + ": Send master linkready1")

    # linkready1 behaviour: see docs/PROTOCOL.md, "Master linkready1".
    send_msg(bytearray(b'\xFC\xE1') + fakeTWCID + masterSign + bytearray(b'\x00\x00\x00\x00\x00\x00\x00\x00'))


def send_master_linkready2():
    if(debugLevel >= 1):
        print(time_now() + ": Send master linkready2")

    # linkready2 behaviour: see docs/PROTOCOL.md, "Master linkready2".
    send_msg(bytearray(b'\xFB\xE2') + fakeTWCID + masterSign + bytearray(b'\x00\x00\x00\x00\x00\x00\x00\x00'))

def new_slave(newSlaveID, maxAmps):
    global slaveTWCs, slaveTWCRoundRobin

    try:
        slaveTWC = slaveTWCs[newSlaveID]
        # We didn't get KeyError exception, so this slave is already in
        # slaveTWCs and we can simply return it.
        return slaveTWC
    except KeyError:
        pass

    slaveTWC = TWCSlave(newSlaveID, maxAmps)
    slaveTWCs[newSlaveID] = slaveTWC
    slaveTWCRoundRobin.append(slaveTWC)

    if(len(slaveTWCRoundRobin) > 3):
        print("WARNING: More than 3 slave TWCs seen on network.  " \
            "Dropping oldest: " + hex_str(slaveTWCRoundRobin[0].TWCID) + ".")
        delete_slave(slaveTWCRoundRobin[0].TWCID)

    return slaveTWC

def lead_slave_twc():
    # Laur3ns: the TWC that gets the minimum current when the budget is too
    # small for all cars: the first TWC that is charging, else the first TWC.
    for slaveTWC in slaveTWCRoundRobin:
        if(slaveTWC.reportedAmpsActual >= 1.0):
            return slaveTWC
    if(len(slaveTWCRoundRobin) > 0):
        return slaveTWCRoundRobin[0]
    return None

# Laur3ns: web interface IPC queue. systemd-logind removes the SysV IPC
# objects of user pi when the last login session of pi ends (RemoveIPC=yes,
# for example when an SSH session closes). The queue can then disappear
# while TWCManager runs, so open a new queue when that happens.
def open_web_ipc_queue():
    key = sysv_ipc.ftok(webIPCdir, ord('T'), True)
    # Read/write access for all users (the web server runs as www-data).
    return sysv_ipc.MessageQueue(key, sysv_ipc.IPC_CREAT, 0o666)


def web_ipc_receive():
    """Return (message, type) of the next web message, or None if no
    message waits. If the queue was removed, open a new one and return None."""
    global webIPCqueue
    try:
        return webIPCqueue.receive(False, 2)
    except sysv_ipc.BusyError:
        return None
    except sysv_ipc.ExistentialError:
        log_throttled('webipc-removed', time_now() + ": Web interface IPC queue "
                      "was removed. Opening a new queue.")
        webIPCqueue = open_web_ipc_queue()
        return None


# Laur3ns: errors in the main loop. If errors repeat (less than
# loopErrorGapSeconds apart) for more than loopErrorExitSeconds, exit so that
# systemd restarts TWCManager with a clean state.
loopErrorExitSeconds = 60
loopErrorGapSeconds = 2
loopErrorSince = 0
loopErrorLast = 0

def main_loop_error(now):
    """Record a main loop error. Return True if TWCManager must exit."""
    global loopErrorSince, loopErrorLast
    if(now - loopErrorLast > loopErrorGapSeconds):
        loopErrorSince = now
    loopErrorLast = now
    return now - loopErrorSince > loopErrorExitSeconds


def serial_port_lost(e):
    """Return True if the error means the RS-485 adapter is gone (USB
    disconnect or reset). The port cannot be used again: exit and restart."""
    if(isinstance(e, serial.SerialException)):
        return True
    return (isinstance(e, OSError)
            and e.errno in (errno.EIO, errno.ENXIO, errno.ENODEV, errno.EBADF))


def msg_length_ok(msg):
    # Length after unescaping, with checksum: 14 (protocol 1), 16 (protocol
    # 2) or 20 (reports of firmware 4.5.3 and newer).
    return len(msg) in (14, 16, 20)


def delete_slave(deleteSlaveID):
    global slaveTWCs, slaveTWCRoundRobin

    for i in range(0, len(slaveTWCRoundRobin)):
        if(slaveTWCRoundRobin[i].TWCID == deleteSlaveID):
            del slaveTWCRoundRobin[i]
            break
    try:
        del slaveTWCs[deleteSlaveID]
    except KeyError:
        pass

def total_amps_actual_all_twcs():
    global debugLevel, slaveTWCRoundRobin, wiringMaxAmpsAllTWCs

    totalAmps = 0
    for slaveTWC in slaveTWCRoundRobin:
        totalAmps += slaveTWC.reportedAmpsActual
    if(debugLevel >= 10):
        print("Total amps all slaves are using: " + str(totalAmps))
    return totalAmps


def queue_background_task(task):
    global backgroundTasksQueue, backgroundTasksCmds

    if(debugLevel >= 10):
        print(time_now() + ': queue_background_task - {} '.format(task['cmd']))

    if(task['cmd'] in backgroundTasksCmds):
        # The meter check is queued about once per second. Don't queue two
        # of the same task.
        return

    # Insert task['cmd'] in backgroundTasksCmds to prevent queuing another
    # task['cmd'] till we've finished handling this one.
    backgroundTasksCmds[task['cmd']] = True

    # Queue the task to be handled by background_tasks_thread.
    backgroundTasksQueue.put(task)


def background_tasks_thread():
    global backgroundTasksQueue, backgroundTasksCmds

    while True:

        task = backgroundTasksQueue.get()

        if(debugLevel >= 10):
            print(time_now() + ': background_tasks_thread - {} '.format(task['cmd']))


        # Laur3ns: an error must not stop this thread. Without the thread the
        # budget is never updated and the fail safe never starts.
        try:
            if(task['cmd'] == 'checkGreenEnergy'):
                check_green_energy()
        except Exception:
            log_throttled('background-error', time_now() + ": ERROR in background task "
                          + str(task['cmd']) + ":\n" + traceback.format_exc())

        # Delete task['cmd'] from backgroundTasksCmds such that
        # queue_background_task() can queue another task['cmd'] in the future.
        backgroundTasksCmds.pop(task['cmd'], None)

        # task_done() must be called to let the queue know the task is finished.
        # backgroundTasksQueue.join() can then be used to block until all tasks
        # in the queue are done.
        backgroundTasksQueue.task_done()

def uptime_status(now):
    # Laur3ns: uptime in seconds and start time (wall clock, Unix time) for
    # the web page. The start time is derived from the monotonic uptime, so
    # it is correct also when NTP set the clock after the start.
    uptime = max(0, now - startMonotonic)
    return {'uptime': round(uptime), 'startTime': round(time.time() - uptime)}

def dsmr_state_path():
    # Laur3ns: the meter reader may still write the old path (in
    # /home/pi/private). Use whichever of the two files is newer.
    best, bestTime = dsmrState, -1
    for path in (dsmrState, dsmrStateLegacy):
        try:
            t = os.path.getmtime(path)
        except OSError:
            continue
        if(t > bestTime):
            best, bestTime = path, t
    return best


def read_dsmr_current_max():
    # Laur3ns: read the highest phase current from the DSMR state file.
    # Returns the current in amps, or None if the data is missing, unreadable,
    # invalid or stale. The caller must then use failSafeAmps.
    global dsmrState, dsmrMaxAgeSeconds

    path = dsmr_state_path()
    state = None
    for attempt in range(3):
        try:
            age = time.time() - os.path.getmtime(path)
            with open(path, 'r') as infile:
                state = json.load(infile)
            break
        except Exception as e:
            lastError = e
            time.sleep(0.5)

    if(state is None):
        log_throttled('meter', time_now() + ": ERROR: Cannot read {}: {}".format(path, lastError))
        return None

    # Laur3ns: a file time more than 2 s in the future (wall clock jumped
    # back) is also stale.
    if(age > dsmrMaxAgeSeconds or age < -2):
        log_throttled('meter', time_now() + ": ERROR: {} is stale ({:.0f}s old, limit {}s)".format(
              path, age, dsmrMaxAgeSeconds))
        return None

    try:
        current_max = float(state['state']['current_max'])
    except (KeyError, TypeError, ValueError) as e:
        log_throttled('meter', time_now() + ": ERROR: No valid state.current_max in {}: {}".format(path, e))
        return None

    # Negative values mean export (home battery or solar), which is valid.
    if(math.isnan(current_max) or current_max < -100 or current_max > 200):
        log_throttled('meter', time_now() + ": ERROR: Invalid current_max {} in {}".format(current_max, path))
        return None

    return current_max


def calc_share(budget, othersActual):
    # Laur3ns: amps to offer one TWC, from the budget for all TWCs and the
    # current that the other TWCs actually draw. Returns (amps, numCarsCharging).
    # The TWC gets what the others leave, but not more than a fair share of
    # the budget among the cars that charge (this TWC counted as one).
    desired = budget - sum(othersActual)
    numCarsCharging = 1 + len([a for a in othersActual if a >= 1.0])
    #Nicer82: rounding on 1 digit works better on EU chargers.
    fairShare = round(budget / numCarsCharging, 1)
    return min(desired, fairShare), numCarsCharging


def calc_idle_offer(desired, ampsActual, minAmpsTWC, lastOffered, timeIncreaseSeen, now):
    # Laur3ns: offer to a TWC with no car drawing current (ampsActual < 1A).
    # Returns (amps, timeIncreaseSeen).
    # - At most idleOfferAmps (never less than the TWC minimum). Without this,
    #   every idle TWC is offered the full budget, so two cars that start at
    #   the same time can draw up to twice the budget.
    # - Only fixed steps (idleOfferSteps, rounded down). Each offer change
    #   changes the pilot signal, which can wake a parked car. A lower step
    #   applies at once (safety). A higher step applies only after it was
    #   possible for idleIncreaseDelaySeconds without a break.
    # A TWC that draws current is not changed here.
    if(ampsActual >= 1.0):
        return desired, 0
    idleCap = max(idleOfferAmps, minAmpsTWC)
    if(desired > idleCap):
        desired = idleCap
    if(desired < minAmpsTWC):
        # Too little for a car; the caller handles this case.
        return desired, 0
    steps = [x for x in idleOfferSteps if minAmpsTWC <= x <= idleCap]
    steps.append(minAmpsTWC)
    stepped = max([x for x in steps if x <= desired])
    if(stepped > lastOffered >= minAmpsTWC):
        if(timeIncreaseSeen == 0):
            timeIncreaseSeen = now
        if(now - timeIncreaseSeen < idleIncreaseDelaySeconds):
            return lastOffered, timeIncreaseSeen
    return stepped, 0


def calc_max_amps_to_divide(current_max, current_amps_actual_all_twcs):
    # Laur3ns: current left for the TWCs on the most loaded phase. Never more
    # than the TWC wiring can handle, never less than minBudgetAmps.
    # Returns None if current_max is None (no valid meter data).
    if(current_max is None):
        return None
    available = mainFuseAmps - current_max + current_amps_actual_all_twcs
    return max(minBudgetAmps, min(wiringMaxAmpsAllTWCs, available))


# Laur3ns: time when we first saw more current available than the current
# budget. Increases are applied only after increaseDelaySeconds, decreases at
# once.
increaseDelaySeconds = cfg['increaseDelaySeconds']
timeIncreaseFirstSeen = 0

# Laur3ns: last meter result, for the web interface.
meterFailSafe = False
meterCurrentMax = None
meterReadTime = 0
lastPrintedBudget = -100
meterFailSafeSince = 0
failSafeAlertSeconds = cfg['failSafeAlertSeconds']

# Laur3ns: second guard for the fail safe. If the background thread did not
# check the meter for meterWatchdogSeconds, limit the TWCs to failSafeAmps.
meterWatchdogSeconds = 10

def meter_watchdog(now):
    global maxAmpsToDivideAmongSlaves
    if(meterReadTime == 0 or now - meterReadTime <= meterWatchdogSeconds):
        return False
    with backgroundTasksLock:
        if(maxAmpsToDivideAmongSlaves > failSafeAmps):
            maxAmpsToDivideAmongSlaves = failSafeAmps
    log_throttled('meter-watchdog', time_now() + ": FAIL SAFE: no meter check for {:.0f}s, "
                  "limit TWCs to {}A".format(now - meterReadTime, failSafeAmps))
    send_alert('meter-watchdog', 'Meter check stopped',
               'The meter was not checked for {:.0f} s. The chargers are limited to {}A.'
               .format(now - meterReadTime, failSafeAmps))
    return True


def check_green_energy():
    # Laur3ns: this no longer checks green energy. It limits TWC charging so the
    # house plus the TWCs stay below the main fuse rating, using the DSMR meter.
    # Fail safe: if the meter data is missing, invalid or stale, set the budget
    # to failSafeAmps.
    global debugLevel, maxAmpsToDivideAmongSlaves, backgroundTasksLock, \
           timeIncreaseFirstSeen, meterFailSafe, meterCurrentMax, meterReadTime, \
           lastPrintedBudget, meterFailSafeSince

    current_max = read_dsmr_current_max()
    meterFailSafe = (current_max is None)
    # Laur3ns: email if the fail safe is active for more than 5 minutes.
    if(meterFailSafe):
        if(meterFailSafeSince == 0):
            meterFailSafeSince = time.monotonic()
        elif(time.monotonic() - meterFailSafeSince > failSafeAlertSeconds):
            send_alert('failsafe', 'FAIL SAFE active for more than {} minutes'.format(failSafeAlertSeconds // 60),
                       'The DSMR meter data ({}) is missing, invalid or stale. '
                       'The chargers are limited to {}A.'.format(dsmrState, failSafeAmps))
    else:
        meterFailSafeSince = 0
    meterCurrentMax = current_max
    meterReadTime = time.monotonic()
    current_amps_actual_all_twcs = total_amps_actual_all_twcs()
    newMaxAmpsToDivideAmongSlaves = calc_max_amps_to_divide(current_max, current_amps_actual_all_twcs)

    if(newMaxAmpsToDivideAmongSlaves is None):
        newMaxAmpsToDivideAmongSlaves = failSafeAmps
        timeIncreaseFirstSeen = 0
        log_throttled('failsafe', time_now() + ": FAIL SAFE: no valid meter data, limit TWCs to {}A".format(failSafeAmps))
    else:
        if(current_max > mainFuseAmps):
            log_throttled('overfuse', time_now() + ": WARNING: highest phase current {}A > mainFuseAmps {}A".format(
                  current_max, mainFuseAmps))
        # Print the budget only when it changes by more than 0.5A, or at
        # debug level 2 and higher.
        if(debugLevel >= 2 or abs(newMaxAmpsToDivideAmongSlaves - lastPrintedBudget) > 0.5):
            lastPrintedBudget = newMaxAmpsToDivideAmongSlaves
            print(time_now() + ": Budget {:.1f}A = fuse {}A - highest phase {:.2f}A + chargers {:.2f}A (limits {}-{}A)".format(
                  newMaxAmpsToDivideAmongSlaves, mainFuseAmps, current_max,
                  current_amps_actual_all_twcs, minBudgetAmps, wiringMaxAmpsAllTWCs))

        if(newMaxAmpsToDivideAmongSlaves - maxAmpsToDivideAmongSlaves > 1):
            # More than 1A extra is available. Wait increaseDelaySeconds before
            # we increase, so short dips in house load do not cause oscillation.
            # Decreases and small increases are applied at once.
            now = time.monotonic()
            if(timeIncreaseFirstSeen == 0):
                timeIncreaseFirstSeen = now
            if(now - timeIncreaseFirstSeen < increaseDelaySeconds):
                if(debugLevel >= 2):
                    print(time_now() + ": More current available, increase after {}s delay".format(
                          increaseDelaySeconds))
                return
        timeIncreaseFirstSeen = 0

    # Use backgroundTasksLock to prevent changing maxAmpsToDivideAmongSlaves
    # if the main thread is in the middle of examining and later using
    # that value.
    with backgroundTasksLock:
        maxAmpsToDivideAmongSlaves = newMaxAmpsToDivideAmongSlaves

#
# End functions
#
##############################


##############################
#
# Begin TWCSlave class
#

class TWCSlave:
    TWCID = None
    maxAmps = None

    # Protocol 2 TWCs tend to respond to commands sent using protocol 1, so
    # default to that till we know for sure we're talking to protocol 2.
    protocolVersion = 1
    minAmpsTWCSupports = 6 # Laur3ns: not sure if 5 would work, keep 6
    masterHeartbeatData = bytearray(b'\x00\x00\x00\x00\x00\x00\x00\x00\x00')
    timeLastRx = time.monotonic()

    # reported* vars below are reported to us in heartbeat messages from a Slave
    # TWC.
    reportedAmpsMax = 0
    reportedAmpsActual = 0
    reportedState = 0
    timeIdleIncreaseSeen = 0

    # reportedAmpsActual frequently changes by small amounts, like 5.14A may
    # frequently change to 5.23A and back.
    # reportedAmpsActualSignificantChangeMonitor is set to reportedAmpsActual
    # whenever reportedAmpsActual is at least 0.8A different than
    # reportedAmpsActualSignificantChangeMonitor. Whenever
    # reportedAmpsActualSignificantChangeMonitor is changed,
    # timeReportedAmpsActualChangedSignificantly is set to the time of the
    # change. The value of reportedAmpsActualSignificantChangeMonitor should not
    # be used for any other purpose. timeReportedAmpsActualChangedSignificantly
    # is used for things like preventing start and stop charge on a car more
    # than once per minute.
    reportedAmpsActualSignificantChangeMonitor = -1
    timeReportedAmpsActualChangedSignificantly = time.monotonic()

    lastAmpsOffered = -1
    timeLastAmpsOfferedChanged = time.monotonic()
    lastHeartbeatDebugOutput = ''
    timeLastHeartbeatDebugOutput = 0
    wiringMaxAmps = wiringMaxAmpsPerTWC

    def __init__(self, TWCID, maxAmps):
        self.TWCID = TWCID
        self.maxAmps = maxAmps

    def print_status(self, heartbeatData):
        try:
            debugOutput = ": SHB %02X%02X: %02X %05.2f/%05.2fA %02X%02X" % \
                (self.TWCID[0], self.TWCID[1], heartbeatData[0],
                (((heartbeatData[3] << 8) + heartbeatData[4]) / 100),
                (((heartbeatData[1] << 8) + heartbeatData[2]) / 100),
                heartbeatData[5], heartbeatData[6]
                )
            if(self.protocolVersion == 2):
                debugOutput += (" %02X%02X" % (heartbeatData[7], heartbeatData[8]))
            debugOutput += "  M"

            debugOutput += ": %02X %05.2f/%05.2fA %02X%02X" % \
                    (self.masterHeartbeatData[0],
                    (((self.masterHeartbeatData[3] << 8) + self.masterHeartbeatData[4]) / 100),
                    (((self.masterHeartbeatData[1] << 8) + self.masterHeartbeatData[2]) / 100),
                    self.masterHeartbeatData[5], self.masterHeartbeatData[6])
            if(self.protocolVersion == 2):
                debugOutput += (" %02X%02X" %
                    (self.masterHeartbeatData[7], self.masterHeartbeatData[8]))

            # Only output once-per-second heartbeat debug info when it's
            # different from the last output or if the only change has been amps
            # in use and it's only changed by 1.0 or less. Also output f it's
            # been 10 mins since the last output or if debugLevel is turned up
            # to 11.
            lastAmpsUsed = 0
            ampsUsed = 1
            debugOutputCompare = debugOutput
            m1 = re.search(r'SHB ....: .. (..\...)/', self.lastHeartbeatDebugOutput)
            if(m1):
                lastAmpsUsed = float(m1.group(1))
            m2 = re.search(r'SHB ....: .. (..\...)/', debugOutput)
            if(m2):
                ampsUsed = float(m2.group(1))
                if(m1):
                    debugOutputCompare = debugOutputCompare[0:m2.start(1)] + \
                        self.lastHeartbeatDebugOutput[m1.start(1):m1.end(1)] + \
                        debugOutputCompare[m2.end(1):]
            if(
                debugOutputCompare != self.lastHeartbeatDebugOutput
                or abs(ampsUsed - lastAmpsUsed) >= 1.0
                or time.monotonic() - self.timeLastHeartbeatDebugOutput > 600
                or debugLevel >= 11
            ):
                print(time_now() + debugOutput)
                self.lastHeartbeatDebugOutput = debugOutput
                self.timeLastHeartbeatDebugOutput = time.monotonic()
        except IndexError:
            # This happens if we try to access, say, heartbeatData[8] when
            # len(heartbeatData) < 9. This was happening due to a bug I fixed
            # but I may as well leave this here just in case.
            if(len(heartbeatData) != (7 if self.protocolVersion == 1 else 9)):
                print(time_now() + ': Error in print_status displaying heartbeatData',
                      heartbeatData, 'based on msg', hex_str(msg))
            if(len(self.masterHeartbeatData) != (7 if self.protocolVersion == 1 else 9)):
                print(time_now() + ': Error in print_status displaying masterHeartbeatData', self.masterHeartbeatData)

    def send_master_heartbeat(self):
        # Send our fake master's heartbeat to this TWCSlave.
        #
        # Data bytes: see docs/PROTOCOL.md, "Master heartbeat data".
        global fakeTWCID

        send_msg(bytearray(b'\xFB\xE0') + fakeTWCID + bytearray(self.TWCID)
                 + bytearray(self.masterHeartbeatData))


    def receive_slave_heartbeat(self, heartbeatData):
        # Handle heartbeat message received from real slave TWC.
        global debugLevel, maxAmpsToDivideAmongSlaves, wiringMaxAmpsAllTWCs, \
               timeLastGreenEnergyCheck, slaveTWCRoundRobin, \
               spikeAmpsToCancel6ALimit, minAmpsPerTWC

        now = time.monotonic()
        self.timeLastRx = now

        self.reportedAmpsMax = ((heartbeatData[1] << 8) + heartbeatData[2]) / 100
        self.reportedAmpsActual = ((heartbeatData[3] << 8) + heartbeatData[4]) / 100
        self.reportedState = heartbeatData[0]

        # self.lastAmpsOffered is initialized to -1.
        # If we find it at that value, set it to the current value reported by the
        # TWC.
        if(self.lastAmpsOffered < 0):
            self.lastAmpsOffered = self.reportedAmpsMax

        # Keep track of the amps the slave is actually using and the last time it
        # changed by more than 0.8A.
        # Also update self.reportedAmpsActualSignificantChangeMonitor if it's
        # still set to its initial value of -1.
        if(self.reportedAmpsActualSignificantChangeMonitor < 0
           or abs(self.reportedAmpsActual - self.reportedAmpsActualSignificantChangeMonitor) > 0.8
        ):
            self.timeReportedAmpsActualChangedSignificantly = now
            self.reportedAmpsActualSignificantChangeMonitor = self.reportedAmpsActual

        # Laur3ns: the meter logic always sets the budget. Check the meter
        # about once per second in the background thread.
        if(now - timeLastGreenEnergyCheck > 1):
            timeLastGreenEnergyCheck = now
            queue_background_task({'cmd':'checkGreenEnergy'})
        meter_watchdog(now)

        # Use backgroundTasksLock to prevent the background thread from changing
        # the value of maxAmpsToDivideAmongSlaves after we've checked the value
        # is safe to use but before we've used it.
        # Laur3ns: 'with' releases the lock also after an error. A lock left
        # locked stops the main loop at the next heartbeat.
        with backgroundTasksLock:
            if(maxAmpsToDivideAmongSlaves > wiringMaxAmpsAllTWCs):
                # Never tell the slaves to draw more amps than the physical charger
                # wiring can handle.
                if(debugLevel >= 1):
                    print(time_now() +
                        " ERROR: maxAmpsToDivideAmongSlaves " + str(maxAmpsToDivideAmongSlaves) +
                        " > wiringMaxAmpsAllTWCs " + str(wiringMaxAmpsAllTWCs) +
                        ".\nSee notes above wiringMaxAmpsAllTWCs in the 'Configuration parameters' section.")
                maxAmpsToDivideAmongSlaves = wiringMaxAmpsAllTWCs

            # Determine how many cars are charging and how many amps they're using
            desiredAmpsOffered, numCarsCharging = calc_share(
                maxAmpsToDivideAmongSlaves,
                [t.reportedAmpsActual for t in slaveTWCRoundRobin if t.TWCID != self.TWCID])

            desiredAmpsOffered, self.timeIdleIncreaseSeen = calc_idle_offer(
                desiredAmpsOffered, self.reportedAmpsActual, self.minAmpsTWCSupports,
                self.lastAmpsOffered, self.timeIdleIncreaseSeen, now)

            if(debugLevel >= 10):
                print("desiredAmpsOffered reduced from " + str(maxAmpsToDivideAmongSlaves)
                      + " to " + str(desiredAmpsOffered)
                      + " with " + str(numCarsCharging)
                      + " cars charging.")

        minAmpsToOffer = minAmpsPerTWC
        if(self.minAmpsTWCSupports > minAmpsToOffer):
            minAmpsToOffer = self.minAmpsTWCSupports

        if(desiredAmpsOffered < minAmpsToOffer):
            if(maxAmpsToDivideAmongSlaves / numCarsCharging > minAmpsToOffer):
                # There is enough power available to give each car
                # minAmpsToOffer, but currently-charging cars are leaving us
                # less power than minAmpsToOffer to give this car.
                #
                # minAmpsToOffer is based on minAmpsPerTWC which is
                # user-configurable, whereas self.minAmpsTWCSupports is based on
                # the minimum amps TWC must be set to reliably start a car
                # charging.
                #
                # Unfortunately, we can't tell if a car is plugged in or wanting
                # to charge without offering it minAmpsTWCSupports. As the car
                # gradually starts to charge, we will see it using power and
                # tell other TWCs on the network to use less power. This could
                # cause the sum of power used by all TWCs to exceed
                # wiringMaxAmpsAllTWCs for a few seconds, but I don't think
                # exceeding by up to minAmpsTWCSupports for such a short period
                # of time will cause problems.
                if(debugLevel >= 10):
                    print("desiredAmpsOffered increased from " + str(desiredAmpsOffered)
                          + " to " + str(self.minAmpsTWCSupports)
                          + " (self.minAmpsTWCSupports)")
                desiredAmpsOffered = self.minAmpsTWCSupports
            else:
                # There is not enough power available to give each car
                # minAmpsToOffer, so don't offer power to any cars. Alternately,
                # we could charge one car at a time and switch cars
                # periodically, but I'm not going to try to implement that.
                #
                # Note that 5A is the lowest value you can set using the Tesla car's
                # main screen, so lower values might have some adverse affect on the
                # car. I actually tried lower values when the sun was providing
                # under 5A of power and found the car would occasionally set itself
                # to state 03 and refuse to charge until you re-plugged the charger
                # cable. Clicking "Start charging" in the car's UI or in the phone
                # app would not start charging.
                #
                # A 5A charge only delivers ~3 miles of range to the car per hour,
                # but it forces the car to remain "on" at a level that it wastes
                # some power while it's charging. The lower the amps, the more power
                # is wasted. This is another reason not to go below 5A.
                #
                # So if there isn't at least 5A of power available, pass 0A as the
                # desired value. This tells the car to stop charging and it will
                # enter state 03 and go to sleep. You will hear the power relay in
                # the TWC turn off. When desiredAmpsOffered trends above 6A again,
                # it tells the car there's power.
                # If a car is set to energy saver mode in the car's UI, the car
                # seems to wake every 15 mins or so (unlocking or using phone app
                # also wakes it) and next time it wakes, it will see there's power
                # and start charging. Without energy saver mode, the car should
                # begin charging within about 10 seconds of changing this value.
                if(debugLevel >= 10):
                    print("desiredAmpsOffered reduced to 0 from " + str(desiredAmpsOffered)
                          + " because maxAmpsToDivideAmongSlaves "
                          + str(maxAmpsToDivideAmongSlaves)
                          + " / numCarsCharging " + str(numCarsCharging)
                          + " < minAmpsToOffer " + str(minAmpsToOffer))
                desiredAmpsOffered = 0

                # Laur3ns: never go below the minimum. If the budget is enough
                # for one car but not for all, give minAmpsToOffer to one
                # lead TWC and pause the others. The lead TWC is the first TWC
                # that is charging, or the first TWC if none is charging.
                if(maxAmpsToDivideAmongSlaves >= minAmpsToOffer
                   and lead_slave_twc() is self):
                    if(debugLevel >= 10):
                        print("desiredAmpsOffered set to " + str(minAmpsToOffer)
                              + " because this TWC is the lead TWC")
                    desiredAmpsOffered = minAmpsToOffer

            if(
                   self.lastAmpsOffered > 0
                     and
                   (
                     now - self.timeLastAmpsOfferedChanged < 60
                       or
                     now - self.timeReportedAmpsActualChangedSignificantly < 60
                       or
                     self.reportedAmpsActual < 4.0
                   )
                ):
                    # We were previously telling the car to charge but now we want
                    # to tell it to stop. However, it's been less than a minute
                    # since we told it to charge or since the last significant
                    # change in the car's actual power draw or the car has not yet
                    # started to draw at least 5 amps (telling it 5A makes it
                    # actually draw around 4.18-4.27A so we check for
                    # self.reportedAmpsActual < 4.0).
                    #
                    # Once we tell the car to charge, we want to keep it going for
                    # at least a minute before turning it off again. concern is that
                    # yanking the power at just the wrong time during the
                    # start-charge negotiation could put the car into an error state
                    # where it won't charge again without being re-plugged. This
                    # concern is hypothetical and most likely could not happen to a
                    # real car, but I'd rather not take any chances with getting
                    # someone's car into a non-charging state so they're stranded
                    # when they need to get somewhere. Note that non-Tesla cars
                    # using third-party adapters to plug in are at a higher risk of
                    # encountering this sort of hypothetical problem.
                    #
                    # The other reason for this tactic is that in the minute we
                    # wait, desiredAmpsOffered might rise above 5A in which case we
                    # won't have to turn off the charger power at all. Avoiding too
                    # many on/off cycles preserves the life of the TWC's main power
                    # relay and may also prevent errors in the car that might be
                    # caused by turning its charging on and off too rapidly.
                    #
                    # Seeing self.reportedAmpsActual < 4.0 means the car hasn't
                    # ramped up to whatever level we told it to charge at last time.
                    # It may be asleep and take up to 15 minutes to wake up, see
                    # there's power, and start charging.
                    #
                    # Unfortunately, self.reportedAmpsActual < 4.0 can also mean the
                    # car is at its target charge level and may not accept power for
                    # days until the battery drops below a certain level. I can't
                    # think of a reliable way to detect this case. When the car
                    # stops itself from charging, we'll see self.reportedAmpsActual
                    # drop to near 0.0A and heartbeatData[0] becomes 03, but we can
                    # see the same 03 state when we tell the TWC to stop charging.
                    # We could record the time the car stopped taking power and
                    # assume it won't want more for some period of time, but we
                    # can't reliably detect if someone unplugged the car, drove it,
                    # and re-plugged it so it now needs power, or if someone plugged
                    # in a different car that needs power. Even if I see the car
                    # hasn't taken the power we've offered for the
                    # last hour, it's conceivable the car will reach a battery state
                    # where it decides it wants power the moment we decide it's safe
                    # to stop offering it. Thus, I think it's safest to always wait
                    # until the car has taken 5A for a minute before cutting power
                    # even if that means the car will charge for a minute when you
                    # first plug it in after a trip even at a time when no power
                    # should be available.
                    #
                    # One advantage of the above situation is that whenever you plug
                    # the car in, unless no power has been available since you
                    # unplugged, the charge port will turn green and start charging
                    # for a minute. This lets the owner quickly see that TWCManager
                    # is working properly each time they return home and plug in.
                    if(debugLevel >= 10):
                        print("Don't stop charging yet because: " +
                              'time - self.timeLastAmpsOfferedChanged ' +
                              str(int(now - self.timeLastAmpsOfferedChanged)) +
                              ' < 60 or time - self.timeReportedAmpsActualChangedSignificantly ' +
                              str(int(now - self.timeReportedAmpsActualChangedSignificantly)) +
                              ' < 60 or self.reportedAmpsActual ' + str(self.reportedAmpsActual) +
                              ' < 4')
                    desiredAmpsOffered = minAmpsToOffer
        else:
            # We can tell the TWC how much power to use in 0.01A increments, but
            # the car will only alter its power in larger increments (somewhere
            # between 0.5 and 0.6A). The car seems to prefer being sent whole
            # amps and when asked to adjust between certain values like 12.6A
            # one second and 12.0A the next second, the car reduces its power
            # use to ~5.14-5.23A and refuses to go higher. So it seems best to
            # stick with whole amps.
            #Nicer82: to use this change with care, but in my case, it seems to work bettor on a EU charger rounding on 1 digit.
            desiredAmpsOffered = round(desiredAmpsOffered,1)

            if(self.lastAmpsOffered == 0
               and now - self.timeLastAmpsOfferedChanged < 60
            ):
                # Keep charger off for at least 60 seconds before turning back
                # on. See reasoning above where I don't turn the charger off
                # till it's been on at least 60 seconds.
                if(debugLevel >= 10):
                    print("Don't start charging yet because: " +
                          'self.lastAmpsOffered ' +
                          str(self.lastAmpsOffered) + " == 0 " +
                          'and time - self.timeLastAmpsOfferedChanged ' +
                          str(int(now - self.timeLastAmpsOfferedChanged)) +
                          " < 60")
                desiredAmpsOffered = self.lastAmpsOffered
            else:
                # Mid Oct 2017, Tesla pushed a firmware update to their cars
                # that seems to create the following bug:
                # If you raise desiredAmpsOffered AT ALL from the car's current
                # max amp limit, the car will drop its max amp limit to the 6A
                # setting (5.14-5.23A actual use as reported in
                # heartbeatData[2-3]). The odd fix to this problem is to tell
                # the car to raise to at least spikeAmpsToCancel6ALimit for 5 or
                # more seconds, then tell it to lower the limit to
                # desiredAmpsOffered. Even 0.01A less than
                # spikeAmpsToCancel6ALimit is not enough to cancel the 6A limit.
                #
                # I'm not sure how long we have to hold spikeAmpsToCancel6ALimit
                # but 3 seconds is definitely not enough but 5 seconds seems to
                # work. It doesn't seem to matter if the car actually hits
                # spikeAmpsToCancel6ALimit of power draw. In fact, the car is
                # slow enough to respond that even with 10s at 21A the most I've
                # seen it actually draw starting at 6A is 13A.
                if(debugLevel >= 10): 
                    print('desiredAmpsOffered=' + str(desiredAmpsOffered) +
                          ' spikeAmpsToCancel6ALimit=' + str(spikeAmpsToCancel6ALimit) +
                          ' self.lastAmpsOffered=' + str(self.lastAmpsOffered) +
                          ' self.reportedAmpsActual=' + str(self.reportedAmpsActual) +
                          ' now - self.timeReportedAmpsActualChangedSignificantly=' +
                          str(int(now - self.timeReportedAmpsActualChangedSignificantly)))

                if(
                    # If we just moved from a lower amp limit to
                    # a higher one less than spikeAmpsToCancel6ALimit.
                   (
                     desiredAmpsOffered < spikeAmpsToCancel6ALimit
                       and
                     desiredAmpsOffered > self.lastAmpsOffered
                   )
                      or
                   (
                     # ...or if we've been offering the car more amps than it's
                     # been using for at least 10 seconds, then we'll change the
                     # amps we're offering it. For some reason, the change in
                     # amps offered will get the car to up its amp draw.
                     #
                     # First, check that the car is drawing enough amps to be
                     # charging...
                     self.reportedAmpsActual > 2.0
                       and
                     # ...and car is charging at under spikeAmpsToCancel6ALimit.
                     # I think I've seen cars get stuck between spikeAmpsToCancel6ALimit
                     # and lastAmpsOffered, but more often a car will be limited
                     # to under lastAmpsOffered by its UI setting or by the
                     # charger hardware it has on board, and we don't want to
                     # keep reducing it to spikeAmpsToCancel6ALimit.
                     # If cars really are getting stuck above
                     # spikeAmpsToCancel6ALimit, I may need to implement a
                     # counter that tries spikeAmpsToCancel6ALimit only a
                     # certain number of times per hour.
                     (self.reportedAmpsActual <= spikeAmpsToCancel6ALimit)
                       and
                     # ...and car is charging at over two amps under what we
                     # want it to charge at. I have to use 2 amps because when
                     # offered, say 40A, the car charges at ~38.76A actual.
                     # Using a percentage instead of 2.0A doesn't work because
                     # 38.58/40 = 95.4% but 5.14/6 = 85.6%
                     (self.lastAmpsOffered - self.reportedAmpsActual) > 2.0
                       and
                     # ...and car hasn't changed its amp draw significantly in
                     # over 10 seconds, meaning it's stuck at its current amp
                     # draw.
                     now - self.timeReportedAmpsActualChangedSignificantly > 10
                   )
                ):
                    # We must set desiredAmpsOffered to a value that gets
                    # reportedAmpsActual (amps the car is actually using) up to
                    # a value near lastAmpsOffered. At the end of all these
                    # checks, we'll set lastAmpsOffered = desiredAmpsOffered and
                    # timeLastAmpsOfferedChanged if the value of lastAmpsOffered was
                    # actually changed.
                    if(self.lastAmpsOffered == spikeAmpsToCancel6ALimit
                       and now - self.timeLastAmpsOfferedChanged > 10):
                        # We've been offering the car spikeAmpsToCancel6ALimit
                        # for over 10 seconds but it's still drawing at least
                        # 2A less than spikeAmpsToCancel6ALimit.  I saw this
                        # happen once when an error stopped the car from
                        # charging and when the error cleared, it was offered
                        # spikeAmpsToCancel6ALimit as the first value it saw.
                        # The car limited itself to 6A indefinitely. In this
                        # case, the fix is to offer it lower amps.
                        if(debugLevel >= 1):
                            print(time_now() + ': Car stuck when offered spikeAmpsToCancel6ALimit.  Offering 2 less.')
                        desiredAmpsOffered = spikeAmpsToCancel6ALimit - 2.0
                    elif(now - self.timeLastAmpsOfferedChanged > 5):
                        # self.lastAmpsOffered hasn't gotten the car to draw
                        # enough amps for over 5 seconds, so try
                        # spikeAmpsToCancel6ALimit
                        desiredAmpsOffered = spikeAmpsToCancel6ALimit
                    else:
                        # Otherwise, don't change the value of lastAmpsOffered.
                        desiredAmpsOffered = self.lastAmpsOffered

                    # Note that the car should have no problem increasing max
                    # amps to any whole value over spikeAmpsToCancel6ALimit as
                    # long as it's below any upper limit manually set in the
                    # car's UI. One time when I couldn't get TWC to push the car
                    # over 21A, I found the car's UI had set itself to 21A
                    # despite setting it to 40A the day before. I have been
                    # unable to reproduce whatever caused that problem.
                elif(desiredAmpsOffered < self.lastAmpsOffered):
                    # Tesla doesn't mind if we set a lower amp limit than the
                    # one we're currently using, but make sure we don't change
                    # limits more often than every 5 seconds. This has the side
                    # effect of holding spikeAmpsToCancel6ALimit set earlier for
                    # 5 seconds to make sure the car sees it.
                    if(debugLevel >= 10):
                        print('Reduce amps: time - self.timeLastAmpsOfferedChanged ' +
                            str(int(now - self.timeLastAmpsOfferedChanged)))
                    if(now - self.timeLastAmpsOfferedChanged < 5):
                        desiredAmpsOffered = self.lastAmpsOffered

        # set_last_amps_offered does some final checks to see if the new
        # desiredAmpsOffered is safe. It should be called after we've picked a
        # final value for desiredAmpsOffered.
        desiredAmpsOffered = self.set_last_amps_offered(desiredAmpsOffered)

        # See docs/PROTOCOL.md, "Slave heartbeat data", for how we transmit
        # desiredAmpsOffered and the meaning of masterHeartbeatData[0].
        #
        # Rather than only sending desiredAmpsOffered when slave is sending code
        # 04 or 08, it seems to work better to send desiredAmpsOffered whenever
        # it does not equal self.reportedAmpsMax reported by the slave TWC.
        # Doing it that way will get a slave charging again even when it's in
        # state 00 or 03 which it swings between after you set
        # desiredAmpsOffered = 0 to stop charging.
        #
        # I later found that a slave may end up swinging between state 01 and 03
        # when desiredAmpsOffered == 0:
        #   S 032e 0.25/0.00A: 01 0000 0019 0000  M: 00 0000 0000 0000
        #   S 032e 0.25/6.00A: 03 0258 0019 0000  M: 05 0000 0000 0000
        #   S 032e 0.25/0.00A: 01 0000 0019 0000  M: 00 0000 0000 0000
        #   S 032e 0.25/6.00A: 03 0258 0019 0000  M: 05 0000 0000 0000
        #
        # While it's doing this, it's continuously opening and closing the relay
        # on the TWC each second which makes an audible click and will wear out
        # the relay. To avoid that problem, always send code 05 when
        # desiredAmpsOffered == 0. In that case, slave's response should always
        # look like this:
        #   S 032e 0.25/0.00A: 03 0000 0019 0000 M: 05 0000 0000 0000
        if(self.reportedAmpsMax != desiredAmpsOffered
           or desiredAmpsOffered == 0
        ):
            desiredHundredthsOfAmps = int(desiredAmpsOffered * 100)
            self.masterHeartbeatData = bytearray([(0x09 if self.protocolVersion == 2 else 0x05),
              (desiredHundredthsOfAmps >> 8) & 0xFF,
              desiredHundredthsOfAmps & 0xFF,
              0x00,0x00,0x00,0x00,0x00,0x00])
        else:
            self.masterHeartbeatData = bytearray([0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00])

        if(debugLevel >= 1):
            self.print_status(heartbeatData)


    def set_last_amps_offered(self, desiredAmpsOffered):
        # self.lastAmpsOffered should only be changed using this sub.
        global debugLevel

        if(debugLevel >= 10):
            print("set_last_amps_offered(TWCID=" + hex_str(self.TWCID) +
                  ", desiredAmpsOffered=" + str(desiredAmpsOffered) + ")")

        if(desiredAmpsOffered != self.lastAmpsOffered):
            oldLastAmpsOffered = self.lastAmpsOffered
            self.lastAmpsOffered = desiredAmpsOffered

            # Set totalAmpsAllTWCs to the total amps all TWCs are actually using
            # minus amps this TWC is using, plus amps this TWC wants to use.
            totalAmpsAllTWCs = total_amps_actual_all_twcs() \
                  - self.reportedAmpsActual + self.lastAmpsOffered
            if(totalAmpsAllTWCs > wiringMaxAmpsAllTWCs):
                # totalAmpsAllTWCs would exceed wiringMaxAmpsAllTWCs if we
                # allowed this TWC to use desiredAmpsOffered.  Instead, try
                # offering as many amps as will increase total_amps_actual_all_twcs()
                # up to wiringMaxAmpsAllTWCs.
                self.lastAmpsOffered = int(wiringMaxAmpsAllTWCs -
                                          (total_amps_actual_all_twcs() - self.reportedAmpsActual))

                if(self.lastAmpsOffered < self.minAmpsTWCSupports):
                    # Always offer at least minAmpsTWCSupports amps.
                    # See notes in receive_slave_heartbeat() beneath
                    # 'if(maxAmpsToDivideAmongSlaves / numCarsCharging > minAmpsToOffer):'
                    self.lastAmpsOffered = self.minAmpsTWCSupports

                log_throttled('wiring%02X%02X' % (self.TWCID[0], self.TWCID[1]),
                    time_now() + ": Offering slave TWC %02X%02X %.1fA instead of " \
                    "%.1fA to stay within wiringMaxAmpsAllTWCs." % (
                    self.TWCID[0], self.TWCID[1], self.lastAmpsOffered, desiredAmpsOffered))

            if(self.lastAmpsOffered > self.wiringMaxAmps):
                # We reach this case frequently in some configurations, such as
                # when two 80A TWCs share a 125A line.  Therefore, don't print
                # an error.
                self.lastAmpsOffered = self.wiringMaxAmps
                if(debugLevel >= 10):
                    print("Offering slave TWC %02X%02X %.1fA instead of " \
                        "%.1fA to avoid overloading the TWC rated at %.1fA." % (
                        self.TWCID[0], self.TWCID[1], self.lastAmpsOffered,
                        desiredAmpsOffered, self.wiringMaxAmps))

            if(self.lastAmpsOffered != oldLastAmpsOffered):
                self.timeLastAmpsOfferedChanged = time.monotonic()
        return self.lastAmpsOffered

#
# End TWCSlave class
#
##############################


##############################
#
# Begin global vars
#

# Laur3ns: process start, for the uptime on the web page. Monotonic, so a
# wall-clock jump at boot (NTP) does not change the uptime.
startMonotonic = time.monotonic()

data = ''
dataLen = 0
ignoredData = bytearray()
msg = bytearray()
msgLen = 0
lastTWCResponseMsg = None

numInitMsgsToSend = 10
msgRxCount = 0
timeLastTx = 0

slaveTWCs = {}
slaveTWCRoundRobin = []
idxSlaveToSendNextHeartbeat = 0

maxAmpsToDivideAmongSlaves = 0

spikeAmpsToCancel6ALimit = 16 # laur3ns: Tried 8A, but car got stuck at 6A still sometimes
timeLastGreenEnergyCheck = 0

timeLastHeartbeatDebugOutput = 0

webMsgPacked = ''
webMsgMaxSize = 300
webMsgResult = 0


backgroundTasksQueue = queue.Queue()
backgroundTasksCmds = {}
backgroundTasksLock = threading.Lock()

ser = None
ser = serial.Serial(rs485Adapter, baud, timeout=0)

#
# End global vars
#
##############################


##############################
#
# Begin main program
#


# Create a background thread to handle tasks that take too long on the main
# thread.  For a primer on threads in Python, see:
# http://www.laurentluce.com/posts/python-threads-synchronization-locks-rlocks-semaphores-conditions-events-and-queues/
# Laur3ns: report settings from the override file and any errors in it.
for name in cfg:
    if(cfgSources[name] == 'file'):
        print("Setting from " + config.CONFIG_FILE + ": " + name + " = " + repr(cfg[name]))
if(cfgErrors):
    for err in cfgErrors:
        print("ERROR: settings: " + err)
    send_alert('config', 'Error in TWCManager settings', '\n'.join(cfgErrors))

backgroundTasksThread = threading.Thread(target=background_tasks_thread, args = ())
backgroundTasksThread.daemon = True
backgroundTasksThread.start()


# IPC message queue for the web interface. See docs/PROTOCOL.md,
# "Web interface IPC queue".
webIPCdir = re.sub('/[^/]+$', '/', __file__)
webIPCqueue = open_web_ipc_queue()


sd_notify('READY=1')

print("TWC Manager starting as fake Master with id %02X%02X and sign %02X" \
    % (ord(fakeTWCID[0:1]), ord(fakeTWCID[1:2]), ord(masterSign)))

while True:
    try:
        # In this area, we always send a linkready message when we first start.
        # Whenever there is no data available from other TWCs to respond to,
        # we'll loop back to this point to send another linkready or heartbeat
        # message. By only sending our periodic messages when no incoming
        # message data is available, we reduce the chance that we will start
        # transmitting a message in the middle of an incoming message, which
        # would corrupt both messages.

        # Add a 25ms sleep to prevent pegging pi's CPU at 100%. Lower CPU means
        # less power used and less waste heat.
        time.sleep(0.025)

        now = time.monotonic()

        # Laur3ns: tell systemd the loop runs (WatchdogSec in the service).
        if(abs(now - timeLastWatchdogNotify) >= 1):
            timeLastWatchdogNotify = now
            sd_notify('WATCHDOG=1')

        # A real master sends 5 copies of linkready1 and linkready2 whenever
        # it starts up, which we do here.
        # It doesn't seem to matter if we send these once per second or once
        # per 100ms so I do once per 100ms to get them over with.
        if(numInitMsgsToSend > 5):
            send_master_linkready1()
            time.sleep(0.1) # give slave time to respond
            numInitMsgsToSend -= 1
        elif(numInitMsgsToSend > 0):
            send_master_linkready2()
            time.sleep(0.1) # give slave time to respond
            numInitMsgsToSend = numInitMsgsToSend - 1
        else:
            # After finishing the 5 startup linkready1 and linkready2
            # messages, master will send a heartbeat message to every slave
            # it's received a linkready message from. Do that here.
            # A real master would keep sending linkready messages periodically
            # as long as no slave was connected, but since real slaves send
            # linkready once every 10 seconds till they're connected to a
            # master, we'll just wait for that.
            if(time.monotonic() - timeLastTx >= 1.0):
                # It's been about a second since our last heartbeat.
                if(len(slaveTWCRoundRobin) > 0):
                    slaveTWC = slaveTWCRoundRobin[idxSlaveToSendNextHeartbeat]
                    if(time.monotonic() - slaveTWC.timeLastRx > 26):
                        # A real master stops sending heartbeats to a slave
                        # that hasn't responded for ~26 seconds. It may
                        # still send the slave a heartbeat every once in
                        # awhile but we're just going to scratch the slave
                        # from our little black book and add them again if
                        # they ever send us a linkready.
                        print(time_now() + ": WARNING: We haven't heard from slave " \
                            "%02X%02X for over 26 seconds.  " \
                            "Stop sending them heartbeat messages." % \
                            (slaveTWC.TWCID[0], slaveTWC.TWCID[1]))
                        silentID = "%02X%02X" % (slaveTWC.TWCID[0], slaveTWC.TWCID[1])
                        send_alert('charger-' + silentID,
                                   'Charger %s does not reply' % silentID,
                                   'No message from TWC %s for more than 26 seconds. '
                                   'TWCManager stopped sending it heartbeats until it links again.' % silentID)
                        delete_slave(slaveTWC.TWCID)
                    else:
                        slaveTWC.send_master_heartbeat()

                    idxSlaveToSendNextHeartbeat = idxSlaveToSendNextHeartbeat + 1
                    if(idxSlaveToSendNextHeartbeat >= len(slaveTWCRoundRobin)):
                        idxSlaveToSendNextHeartbeat = 0
                    time.sleep(0.1) # give slave time to respond

        ########################################################################
        # See if there's any message from the web interface.
        # If the message is longer than msgMaxSize, MSG_NOERROR tells it to
        # return what it can of the message and discard the rest.
        # When no message is available, IPC_NOWAIT tells msgrcv to return
        # msgResult = 0 and $! = 42 with description 'No message of desired
        # type'.
        # If there is an actual error, webMsgResult will be -1.
        # On success, webMsgResult is the length of webMsgPacked.
        # Laur3ns: an error here must never stop the RS-485 part below, so
        # all errors are caught and logged, without the 5 s sleep.
        try:
            webMsgRaw = web_ipc_receive()
            if(webMsgRaw is not None and len(webMsgRaw[0]) > 0):
                webMsgType = webMsgRaw[1]
                unpacked = struct.unpack('=LH', webMsgRaw[0][0:6])
                webMsgTime = unpacked[0]
                webMsgID = unpacked[1]
                webMsg = webMsgRaw[0][6:len(webMsgRaw[0])]

                # Laur3ns: status polls from the web page arrive every 5 s,
                # so only log them at debug level 2 and higher.
                if(debugLevel >= 2 or (debugLevel >= 1 and webMsg != b'getStatusJson')):
                    print(time_now() + ": Web query: '" + str(webMsg) + "', id " + str(webMsgID) +
                                       ", time " + str(webMsgTime) + ", type " + str(webMsgType))
                webResponseMsg = ''
                numPackets = 0
                if(webMsg == b'getStatusJson'):
                    # Laur3ns: status for the web interface, as JSON.
                    webResponseMsg = json.dumps({
                        'time': round(time.time()),
                        **uptime_status(now),
                        'maxAmpsToDivide': round(maxAmpsToDivideAmongSlaves, 2),
                        'mainFuseAmps': mainFuseAmps,
                        'wiringMaxAmpsAllTWCs': wiringMaxAmpsAllTWCs,
                        'wiringMaxAmpsPerTWC': wiringMaxAmpsPerTWC,
                        'failSafeAmps': failSafeAmps,
                        'minBudgetAmps': minBudgetAmps,
                        'meterFailSafe': meterFailSafe,
                        'meterCurrentMax': meterCurrentMax,
                        'meterReadAge': round(now - meterReadTime) if meterReadTime else None,
                        'twcs': [{
                            'id': "%02X%02X" % (t.TWCID[0], t.TWCID[1]),
                            'maxAmps': t.maxAmps,
                            'ampsActual': round(t.reportedAmpsActual, 2),
                            'ampsOffered': round(t.lastAmpsOffered, 2),
                            'state': t.reportedState,
                            'lastSeen': round(now - t.timeLastRx),
                        } for t in slaveTWCRoundRobin],
                    }, separators=(',', ':'))
                    numPackets = math.ceil(len(webResponseMsg) / 290)
                elif(webMsg[0:11] == b'sendTWCMsg='):
                    m = re.search(b'([0-9a-fA-F]+)', webMsg[11:len(webMsg)], re.MULTILINE)
                    if(m):
                        twcMsg = trim_pad(bytearray.fromhex(m.group(1).decode('ascii')),
                                          15 if len(slaveTWCRoundRobin) == 0 \
                                          or slaveTWCRoundRobin[0].protocolVersion == 2 else 13)
                        if((twcMsg[0:2] == b'\xFC\x19') or (twcMsg[0:2] == b'\xFC\x1A')):
                            print("\n*** ERROR: Web interface requested sending command:\n"
                                  + hex_str(twcMsg)
                                  + "\nwhich could permanently disable the TWC.  Aborting.\n")
                        elif((twcMsg[0:2] == b'\xFB\xE8')):
                            print("\n*** ERROR: Web interface requested sending command:\n"
                                  + hex_str(twcMsg)
                                  + "\nwhich could crash the TWC.  Aborting.\n")
                        else:
                            lastTWCResponseMsg = bytearray();
                            send_msg(twcMsg)
                elif(webMsg == b'getLastTWCMsgResponse'):
                    if(lastTWCResponseMsg != None and lastTWCResponseMsg != b''):
                        webResponseMsg = hex_str(lastTWCResponseMsg)
                    else:
                        webResponseMsg = 'None'
                elif(webMsg == b'dumpState'):
                    # dumpState commands are used for debugging. They are called
                    # using a web page:
                    # http://(Pi address)/index.php?submit=1&dumpState=1
                    webResponseMsg = ('time=' + str(now) + ', baud=' + str(baud)
                        + ', debugLevel (live)=' + str(debugLevel) + '\n'
                        + 'Settings (source: default or ' + config.CONFIG_FILE + '):\n'
                        + config.describe(cfg, cfgSources) + '\n')
                    for err in cfgErrors:
                        webResponseMsg += 'Settings error: ' + err + '\n'
                    webResponseMsg += 'slaveTWCRoundRobin:\n'
                    for slaveTWC in slaveTWCRoundRobin:
                        webResponseMsg += str(slaveTWC.__dict__) + '\n'

                    numPackets = math.ceil(len(webResponseMsg) / 290)
                elif(webMsg[0:14] == b'setDebugLevel='):
                    m = re.search(b'([-0-9]+)', webMsg[14:len(webMsg)], re.MULTILINE)
                    if(m):
                        debugLevel = int(m.group(1))
                else:
                    print(time_now() + ": Unknown IPC request from web server: " + str(webMsg))

                if(len(webResponseMsg) > 0):
                    if(debugLevel >= 5):
                        print(time_now() + ": Web query response: '" + webResponseMsg + "'")

                    try:
                        if(numPackets == 0):
                            if(len(webResponseMsg) > 290):
                                webResponseMsg = webResponseMsg[0:290]

                            webIPCqueue.send(struct.pack('=LH' + str(len(webResponseMsg)) + 's', webMsgTime, webMsgID,
                                   webResponseMsg.encode('ascii')), block=False)
                        else:
                            # In this case, block=False prevents blocking if the message
                            # queue is too full for our message to fit. Instead, an
                            # error is returned.
                            msgTemp = struct.pack('=LH1s', webMsgTime, webMsgID, bytearray([numPackets]))
                            webIPCqueue.send(msgTemp, block=False)
                            for i in range(0, numPackets):
                                packet = webResponseMsg[i*290:i*290+290]
                                webIPCqueue.send(struct.pack('=LH' + str(len(packet)) + 's', webMsgTime, webMsgID,
                                   packet.encode('ascii')), block=False)

                    except sysv_ipc.BusyError:
                        print(time_now() + ": Error: IPC queue full when trying to send response to web interface.")
                    except sysv_ipc.ExistentialError:
                        # Queue removed after the receive: the next receive
                        # opens a new one. The web page asks again.
                        pass

        except Exception:
            log_throttled('webipc-error', time_now() + ": ERROR in web interface handling "
                          "(RS-485 continues):\n" + traceback.format_exc())

        ########################################################################
        # See if there's an incoming message on the RS485 interface.

        timeMsgRxStart = time.monotonic()
        while True:
            now = time.monotonic()
            dataLen = ser.inWaiting()
            if(dataLen == 0):
                if(msgLen == 0):
                    # No message data waiting and we haven't received the
                    # start of a new message yet. Break out of inner while
                    # to continue at top of outer while loop where we may
                    # decide to send a periodic message.
                    break
                else:
                    # No message data waiting but we've received a partial
                    # message that we should wait to finish receiving.
                    if(now - timeMsgRxStart >= 2.0):
                        if(debugLevel >= 9):
                            print(time_now() + ": Msg timeout (" + hex_str(ignoredData) +
                                  ') ' + hex_str(msg[0:msgLen]))
                        msgLen = 0
                        ignoredData = bytearray()
                        break

                    time.sleep(0.025)
                    continue
            else:
                dataLen = 1
                data = ser.read(dataLen)

            if(dataLen != 1):
                # This should never happen
                print("WARNING: No data available.")
                break

            timeMsgRxStart = now
            timeLastRx = now
            if(msgLen == 0 and data[0] != 0xc0):
                # We expect to find these non-c0 bytes between messages, so
                # we don't print any warning at standard debug levels.
                if(debugLevel >= 11):
                    print("Ignoring byte %02X between messages." % (data[0]))
                ignoredData += data
                continue
            elif(msgLen > 0 and msgLen < 15 and data[0] == 0xc0):
                # If you see this when the program is first started, it
                # means we started listening in the middle of the TWC
                # sending a message so we didn't see the whole message and
                # must discard it. That's unavoidable.
                # If you see this any other time, it means there was some
                # corruption in what we received. It's normal for that to
                # happen every once in awhile but there may be a problem
                # such as incorrect termination or bias resistors on the
                # rs485 wiring if you see it frequently.
                if(debugLevel >= 10):
                    print("Found end of message before full-length message received.  " \
                          "Discard and wait for new message.")

                msg = data
                msgLen = 1
                continue

            if(msgLen == 0):
                msg = bytearray()
            msg += data
            msgLen += 1

            # Message framing: see docs/PROTOCOL.md, "Message framing".
            if(msgLen >= 16 and data[0] == 0xc0):
                break

        if(msgLen >= 16):
            msg = unescape_msg(msg, msgLen)
            # Set msgLen = 0 at start so we don't have to do it on errors below.
            # len($msg) now contains the unescaped message length.
            msgLen = 0

            msgRxCount += 1

            # When the sendTWCMsg web command is used to send a message to the
            # TWC, it sets lastTWCResponseMsg = b''.  When we see that here,
            # set lastTWCResponseMsg to any unusual message received in response
            # to the sent message.  Never set lastTWCResponseMsg to a commonly
            # repeated message like master or slave linkready, heartbeat, or
            # voltage/kWh report.
            if(lastTWCResponseMsg == b''
               and msg[0:2] != b'\xFB\xE0' and msg[0:2] != b'\xFD\xE0'
               and msg[0:2] != b'\xFC\xE1' and msg[0:2] != b'\xFB\xE2'
               and msg[0:2] != b'\xFD\xE2' and msg[0:2] != b'\xFB\xEB'
               and msg[0:2] != b'\xFD\xEB' and msg[0:2] != b'\xFD\xE0'
            ):
                lastTWCResponseMsg = msg

            if(debugLevel >= 9):
                print("Rx@" + time_now() + ": (" + hex_str(ignoredData) + ') ' \
                      + hex_str(msg) + "")

            ignoredData = bytearray()

            # After unescaping special values and removing the leading and
            # trailing C0 bytes, the messages we know about are always 14 bytes
            # long in original TWCs, or 16 bytes in newer TWCs (protocolVersion
            # == 2).
            # Laur3ns (from upstream 7fb019a): firmware 4.5.3 and newer sends
            # FD EB (kWh and voltage report), FD ED, FD EE, FD EF, FD F1 and
            # FB A4 messages of length 20. Our chargers run firmware 4.5.10.
            if(not msg_length_ok(msg)):
                print(time_now() + ": ERROR: Ignoring message of unexpected length %d: %s" % \
                       (len(msg), hex_str(msg)))
                continue

            checksumExpected = msg[len(msg) - 1]
            checksum = 0
            for i in range(1, len(msg) - 1):
                checksum += msg[i]

            if((checksum & 0xFF) != checksumExpected):
                print("ERROR: Checksum %X does not match %02X.  Ignoring message: %s" %
                    (checksum, checksumExpected, hex_str(msg)))
                continue


            foundMsgMatch = False
            # We end each regex message search below with \Z instead of $
            # because $ will match a newline at the end of the string or the
            # end of the string (even without the re.MULTILINE option), and
            # sometimes our strings do end with a newline character that is
            # actually the CRC byte with a value of 0A or 0D.
            msgMatch = re.search(rb'^\xfd\xe2(..)(.)(..)\x00\x00\x00\x00\x00\x00.+\Z', msg, re.DOTALL)
            if(msgMatch and foundMsgMatch == False):
                # Handle linkready message from slave.
                #
                # We expect to see one of these before we start sending our
                # own heartbeat message to slave.
                # Once we start sending our heartbeat to slave once per
                # second, it should no longer send these linkready messages.
                # If slave doesn't hear master's heartbeat for around 10
                # seconds, it sends linkready once per 10 seconds and starts
                # flashing its red LED 4 times with the top green light on.
                # Red LED stops flashing if we start sending heartbeat
                # again.
                foundMsgMatch = True
                senderID = msgMatch.group(1)
                sign = msgMatch.group(2)
                maxAmps = ((msgMatch.group(3)[0] << 8) + msgMatch.group(3)[1]) / 100

                if(debugLevel >= 1):
                    print(time_now() + ": %.2f amp slave TWC %02X%02X is ready to link.  Sign: %s" % \
                        (maxAmps, senderID[0], senderID[1],
                        hex_str(sign)))

                if(maxAmps >= 80):
                    # U.S. chargers need a spike to 21A to cancel a 6A
                    # charging limit imposed in an Oct 2017 Tesla car
                    # firmware update. See notes where
                    # spikeAmpsToCancel6ALimit is used.
                    spikeAmpsToCancel6ALimit = 21
                else:
                    # EU chargers need a spike to only 16A.  This value
                    # comes from a forum post and has not been directly
                    # tested.
                    spikeAmpsToCancel6ALimit = 16 # laur3ns: tried 8A but car still got stuck at 6A sometimes

                if(senderID == fakeTWCID):
                    print(time_now + ": Slave TWC %02X%02X reports same TWCID as master.  " \
                          "Slave should resolve by changing its TWCID." % \
                          (senderID[0], senderID[1]))
                    # I tested sending a linkready to a real master with the
                    # same TWCID as master and instead of master sending back
                    # its heartbeat message, it sent 5 copies of its
                    # linkready1 and linkready2 messages. Those messages
                    # will prompt a real slave to pick a new random value
                    # for its TWCID.
                    #
                    # We mimic that behavior by setting numInitMsgsToSend =
                    # 10 to make the idle code at the top of the for()
                    # loop send 5 copies of linkready1 and linkready2.
                    numInitMsgsToSend = 10
                    continue

                # We should always get this linkready message at least once
                # and generally no more than once, so this is a good
                # opportunity to add the slave to our known pool of slave
                # devices.
                slaveTWC = new_slave(senderID, maxAmps)

                if(slaveTWC.protocolVersion == 1 and slaveTWC.minAmpsTWCSupports == 6):
                    if(len(msg) == 14):
                        slaveTWC.protocolVersion = 1
                        slaveTWC.minAmpsTWCSupports = 5
                    elif(len(msg) == 16):
                        slaveTWC.protocolVersion = 2
                        slaveTWC.minAmpsTWCSupports = 6

                    if(debugLevel >= 1):
                        print(time_now() + ": Set slave TWC %02X%02X protocolVersion to %d, minAmpsTWCSupports to %d." % \
                             (senderID[0], senderID[1], slaveTWC.protocolVersion, slaveTWC.minAmpsTWCSupports))

                # We expect maxAmps to be 80 on U.S. chargers and 32 on EU
                # chargers. Either way, don't allow
                # slaveTWC.wiringMaxAmps to be greater than maxAmps.
                if(slaveTWC.wiringMaxAmps > maxAmps):
                    print("\n\n!!! DANGER DANGER !!!\nYou have set wiringMaxAmpsPerTWC to "
                          + str(wiringMaxAmpsPerTWC)
                          + " which is greater than the max "
                          + str(maxAmps) + " amps your charger says it can handle.  " \
                          "Please review instructions in the source code and consult an " \
                          "electrician if you don't know what to do.")
                    slaveTWC.wiringMaxAmps = maxAmps / 4

                # Make sure we print one SHB message after a slave
                # linkready message is received by clearing
                # lastHeartbeatDebugOutput. This helps with debugging
                # cases where I can't tell if we responded with a
                # heartbeat or not.
                slaveTWC.lastHeartbeatDebugOutput = ''

                slaveTWC.timeLastRx = time.monotonic()
                slaveTWC.send_master_heartbeat()
            else:
                msgMatch = re.search(rb'\A\xfd\xe0(..)(..)(.......+?).\Z', msg, re.DOTALL)
            if(msgMatch and foundMsgMatch == False):
                # Handle heartbeat message from slave.
                #
                # These messages come in as a direct response to each
                # heartbeat message from master. Slave does not send its
                # heartbeat until it gets one from master first.
                # A real master sends heartbeat to a slave around once per
                # second, so we do the same near the top of this for()
                # loop. Thus, we should receive a heartbeat reply from the
                # slave around once per second as well.
                foundMsgMatch = True
                senderID = msgMatch.group(1)
                receiverID = msgMatch.group(2)
                heartbeatData = msgMatch.group(3)

                try:
                    slaveTWC = slaveTWCs[senderID]
                except KeyError:
                    # Normally, a slave only sends us a heartbeat message if
                    # we send them ours first, so it's not expected we would
                    # hear heartbeat from a slave that's not in our list.
                    print(time_now() + ": ERROR: Received heartbeat message from " \
                            "slave %02X%02X that we've not met before." % \
                            (senderID[0], senderID[1]))
                    continue

                if(fakeTWCID == receiverID):
                    slaveTWC.receive_slave_heartbeat(heartbeatData)
                else:
                    # I've tried different fakeTWCID values to verify a
                    # slave will send our fakeTWCID back to us as
                    # receiverID. However, I once saw it send receiverID =
                    # 0000.
                    # I'm not sure why it sent 0000 and it only happened
                    # once so far, so it could have been corruption in the
                    # data or an unusual case.
                    if(debugLevel >= 1):
                        print(time_now() + ": WARNING: Slave TWC %02X%02X status data: " \
                              "%s sent to unknown TWC %02X%02X." % \
                            (senderID[0], senderID[1],
                            hex_str(heartbeatData), receiverID[0], receiverID[1]))
            else:
                msgMatch = re.search(rb'\A\xfd\xeb(..)(..)(.+?).\Z', msg, re.DOTALL)
            if(msgMatch and foundMsgMatch == False):
                # Handle kWh total and voltage message from slave.
                # See docs/PROTOCOL.md, "kWh and voltage message".
                foundMsgMatch = True
                senderID = msgMatch.group(1)
                receiverID = msgMatch.group(2)
                data = msgMatch.group(3)

                if(debugLevel >= 1):
                    print(time_now() + ": Slave TWC %02X%02X unexpectedly reported kWh and voltage data: %s." % \
                        (senderID[0], senderID[1],
                        hex_str(data)))
            else:
                msgMatch = re.search(rb'\A\xfc(\xe1|\xe2)(..)(.)\x00\x00\x00\x00\x00\x00\x00\x00.+\Z', msg, re.DOTALL)
            if(msgMatch and foundMsgMatch == False):
                foundMsgMatch = True
                print(time_now() + " ERROR: TWC is set to Master mode so it can't be controlled by TWCManager.  " \
                       "Search installation instruction PDF for 'rotary switch' and set " \
                       "switch so its arrow points to F on the dial.")
            # Laur3ns: unknown 20-byte messages (newer firmware reports) are
            # normal; log them only at debug level 2 and higher.
            if(foundMsgMatch == False and (len(msg) != 20 or debugLevel >= 2)):
                print(time_now() + ": *** UNKNOWN MESSAGE FROM SLAVE:" + hex_str(msg)
                      + "\nPlease private message user CDragon at http://teslamotorsclub.com " \
                      "with a copy of this error.")

    except KeyboardInterrupt:
        print("Exiting after background tasks complete...")
        break

    except Exception as e:
        # Laur3ns: log the error (at most once per minute) and continue at
        # once, so heartbeats and RS-485 reads go on. The original code slept
        # 5 s here, which dropped the chargers when an error repeated.
        if(serial_port_lost(e)):
            print(time_now() + ": ERROR: RS-485 adapter lost (" + str(e) + "). "
                  "Exit; systemd starts TWCManager again and opens the port.")
            sys.exit(1)
        log_throttled('loop-error', time_now() + ": ERROR in main loop:\n" + traceback.format_exc())
        if(main_loop_error(time.monotonic())):
            print(time_now() + ": ERROR: main loop errors for more than {}s. "
                  "Exit; systemd starts TWCManager again.".format(loopErrorExitSeconds))
            sys.exit(1)
        time.sleep(0.1)


# Wait for background tasks thread to finish all tasks.
# Note that there is no such thing as backgroundTasksThread.stop(). Because we
# set the thread type to daemon, it will be automatically killed when we exit
# this program.
backgroundTasksQueue.join()

ser.close()

#
# End main program
#
##############################