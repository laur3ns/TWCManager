<?php
// JSON status for the web interface: TWCManager state plus DSMR meter data.
require __DIR__ . '/lib.php';
noCacheHeaders();
header('Content-Type: application/json');

$out = ['ok' => true, 'app' => null, 'meter' => null];

$resp = ipcQuery('getStatusJson', true);
if ($resp !== null) {
    $out['app'] = json_decode($resp, true);
}
if ($out['app'] === null) {
    $out['ok'] = false;
    $out['error'] = 'No response from TWCManager.py. Is it running?';
}

$raw = @file_get_contents($dsmrStateFile);
$dsmr = $raw ? json_decode($raw, true) : null;
if ($dsmr && isset($dsmr['state'])) {
    $s = $dsmr['state'];
    $out['meter'] = [
        'l1'    => isset($s['current_l1']) ? (float)$s['current_l1'] : null,
        'l2'    => isset($s['current_l2']) ? (float)$s['current_l2'] : null,
        'l3'    => isset($s['current_l3']) ? (float)$s['current_l3'] : null,
        'max'   => isset($s['current_max']) ? (float)$s['current_max'] : null,
        'power' => isset($s['power_total']) ? (float)$s['power_total'] : null,
        'age'   => time() - filemtime($dsmrStateFile),
    ];
}

echo json_encode($out);
