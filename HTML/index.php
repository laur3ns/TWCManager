<?php
// TWCManager web interface: grid load, charging budget and chargers.
// Read-only. Data comes from api.php every 5 seconds.
header('Cache-Control: no-cache, no-store, must-revalidate');
// app.js and styles.css carry their file time as ?v=, so a browser loads
// the new file after each deploy and does not use an old cached copy.
?><!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>TWC Manager</title>
    <link rel="icon" type="image/png" href="favicon.png">
    <link rel="stylesheet" href="styles.css?v=<?= @filemtime(__DIR__ . '/styles.css') ?>">
</head>
<body>
<header class="top">
    <h1>TWC Manager</h1>
    <div class="status" id="status"><span class="dot"></span><span id="statusText">Loading…</span></div>
</header>

<main>
    <section class="card" id="gridCard">
        <div class="card-head">
            <h2>Grid</h2>
            <span class="meta" id="meterMeta"></span>
        </div>
        <div class="phases" id="phases"></div>
        <div class="kpis">
            <div class="kpi"><span class="kpi-label">Highest phase</span><span class="kpi-value" id="kpiMax">–</span></div>
            <div class="kpi"><span class="kpi-label">House power</span><span class="kpi-value" id="kpiPower">–</span></div>
            <div class="kpi"><span class="kpi-label">Main fuse</span><span class="kpi-value" id="kpiFuse">–</span></div>
        </div>
    </section>

    <section class="card" id="budgetCard">
        <div class="card-head">
            <h2>Charging budget</h2>
            <span class="meta" id="budgetMeta"></span>
        </div>
        <div class="budget-value"><span id="budgetAmps">–</span><span class="unit">A available</span></div>
        <div class="split" id="split"></div>
        <ul class="legend" id="legend"></ul>
    </section>

    <section class="chargers" id="chargers"></section>

</main>

<footer>
    <span id="updated"></span> · <span id="uptime"></span> · <span id="version"></span> · <a href="debug.php">Debug</a>
</footer>

<script src="app.js?v=<?= @filemtime(__DIR__ . '/app.js') ?>"></script>
</body>
</html>
