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
if (is_array($out['app']) && isset($out['app']['twcs'])) {
    // Add display names and sort the chargers in the order of $chargerNames.
    $order = array_flip(array_keys($chargerNames));
    foreach ($out['app']['twcs'] as &$t) {
        $t['name'] = $chargerNames[$t['id']] ?? ('Charger ' . $t['id']);
        $t['sort'] = $order[$t['id']] ?? 99;
    }
    unset($t);
    usort($out['app']['twcs'], function ($a, $b) {
        return [$a['sort'], $a['id']] <=> [$b['sort'], $b['id']];
    });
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

// Version written by update-twc.sh on deploy.
$ver = @file_get_contents(__DIR__ . '/version.json');
$out['version'] = $ver ? json_decode($ver, true) : null;

echo json_encode($out);
