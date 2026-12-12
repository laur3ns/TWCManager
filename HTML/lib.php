<?php
// Shared settings and IPC helpers for the TWCManager web interface.

// Folder that contains TWCManager.py. TWCManager.py and this web interface
// derive the same IPC key from this folder, so it must match.
$twcScriptDir = "/home/pi/scripts/twc/";

// DSMR meter state file (written by the meter reader every second).
// The meter reader may still write the old path: use the newer file.
$dsmrStateFile = "/run/twc/dsmr_state.json";
$dsmrStateLegacy = "/home/pi/private/dsmr_state.json";
if (@filemtime($dsmrStateLegacy) > (int)@filemtime($dsmrStateFile)) {
    $dsmrStateFile = $dsmrStateLegacy;
}

// Display names for the chargers, by TWC ID. Chargers are shown in this
// order. Unknown IDs are shown as "Charger <ID>".
$chargerNames = [
    '3760' => 'Left Charger',
    '0861' => 'Right Charger',
];

$ipcQueue = msg_get_queue(ftok($twcScriptDir, "T"), 0666);

function ipcSend($msgTime, $msgID, $msg, $type = 2)
{
    // Type 2 = message to TWCManager.py, type 1 = response from it.
    global $ipcQueue;
    $err = 0;
    return msg_send($ipcQueue, $type, pack("LSa*", $msgTime, $msgID, $msg), false, false, $err);
}

// Send a command to TWCManager.py. No response is expected.
function ipcCommand($cmd)
{
    ipcSend(time(), 0, $cmd);
}

// Send a query to TWCManager.py and wait up to 5 s for the response.
// Returns the response, or null if there is no response.
function ipcQuery($query, $usePackets = false)
{
    global $ipcQueue;
    $msgID = rand(1, 65535);
    if (!ipcSend(time(), $msgID, $query)) {
        return null;
    }

    $numPackets = 0;
    $result = '';
    for ($i = 0; $i < 50; $i++) {
        $type = 0;
        $recv = '';
        $err = 0;
        if (msg_receive($ipcQueue, 1, $type, 300, $recv, false,
                        MSG_IPC_NOWAIT | MSG_NOERROR, $err)) {
            $msg = unpack("Ltime/SID/a*msg", $recv);
            if ($msg['ID'] == $msgID) {
                if (!$usePackets) {
                    return $msg['msg'];
                }
                if ($numPackets == 0) {
                    $numPackets = ord($msg['msg']);
                } else {
                    $result .= $msg['msg'];
                    if (--$numPackets == 0) {
                        return $result;
                    }
                }
                continue;
            }
            // Not our response. Put it back if another client may still
            // wait for it.
            if (time() - $msg['time'] < 30) {
                ipcSend($msg['time'], $msg['ID'], $msg['msg'], 1);
            }
        }
        usleep(100000);
    }
    return null;
}

function noCacheHeaders()
{
    header('Cache-Control: no-cache, no-store, must-revalidate');
    header('Pragma: no-cache');
    header('Expires: 0');
}
