<?php
// TWCManager debug page: debug level, state dump and read-only TWC queries.
// Commands that change charging current are not available here.
require __DIR__ . '/lib.php';
noCacheHeaders();

// Read-only TWC queries only. Free-text RS-485 messages are not allowed.
$queries = [
    'FB1B' => 'Firmware version',
    'FB19' => 'Serial number (S)TSN',
    'FB1A' => 'Model',
];

$output = '';

if (isset($_GET['setDebugLevel']) && $_GET['setDebugLevel'] !== '') {
    $level = max(0, min(11, intval($_GET['setDebugLevel'])));
    ipcCommand('setDebugLevel=' . $level);
    $output = "Debug level set to $level.";
} elseif (isset($_GET['query']) && isset($queries[$_GET['query']])) {
    $q = $_GET['query'];
    ipcCommand('sendTWCMsg=' . $q);
    // Most messages get a response within 2 seconds.
    sleep(3);
    $response = (string)ipcQuery('getLastTWCMsgResponse');
    $output = $queries[$q] . " response: " . $response . "\n" . decodeResponse($response);
} elseif (isset($_GET['dumpState'])) {
    $output = (string)ipcQuery('dumpState', true);
}

function hexBytesToAscii($response)
{
    $text = '';
    foreach (explode(' ', substr($response, 6, strlen($response) - 9)) as $hex) {
        $c = hexdec($hex);
        if ($c > 0 && $c < 0xFF) {
            $text .= chr($c);
        }
    }
    return $text;
}

function decodeResponse($response)
{
    $type = substr($response, 0, 5);
    if ($type === 'FD 1B') {
        return 'Firmware version: ' . hexdec(substr($response, 6, 2)) . '.'
            . hexdec(substr($response, 9, 2)) . '.' . hexdec(substr($response, 12, 2));
    }
    if ($type === 'FD 19') {
        return 'Serial number: ' . hexBytesToAscii($response);
    }
    if ($type === 'FD 1A') {
        return 'Model: ' . hexBytesToAscii($response);
    }
    return $response === '' ? 'No response. Try again.' : '';
}
?><!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>TWC Manager – Debug</title>
    <link rel="icon" type="image/png" href="favicon.png">
    <link rel="stylesheet" href="styles.css?v=<?= @filemtime(__DIR__ . '/styles.css') ?>">
</head>
<body class="debug">
<header class="top">
    <h1>TWC Manager – Debug</h1>
    <a class="status" href="./">Back to status</a>
</header>
<main>
    <section class="card">
        <h2>Debug level</h2>
        <p class="meta">0 = errors only, 1 = normal, 10 = all. Resets to the value in TWCManager.py on restart.</p>
        <form method="get">
            <input type="text" name="setDebugLevel" inputmode="numeric" placeholder="1">
            <button type="submit">Set</button>
        </form>
    </section>

    <section class="card">
        <h2>Charger information</h2>
        <p class="meta">Read-only queries to the first charger on the RS-485 bus. Each takes about 3 seconds.</p>
        <form method="get">
            <?php foreach ($queries as $code => $label): ?>
                <button type="submit" name="query" value="<?= $code ?>"><?= htmlspecialchars($label) ?></button>
            <?php endforeach; ?>
        </form>
    </section>

    <section class="card">
        <h2>State dump</h2>
        <form method="get"><button type="submit" name="dumpState" value="1">Dump state</button></form>
    </section>

    <?php if ($output !== ''): ?>
    <section class="card">
        <h2>Result</h2>
        <pre><?= htmlspecialchars($output) ?></pre>
    </section>
    <?php endif; ?>
</main>
</body>
</html>
