// TWCManager web interface. Polls api.php and renders the page.
(function () {
    'use strict';

    var REFRESH_MS = 5000;
    var CHARGER_COLOURS = ['c1', 'c2', 'c3'];

    // TWC heartbeat states (from the TWCManager protocol notes).
    var STATES = {
        0: 'Ready',
        1: 'Charging',
        2: 'Error',
        3: 'Not charging',
        4: 'Car ready, waiting to charge',
        5: 'Busy',
        6: 'Raising limit',
        7: 'Lowering limit',
        8: 'Starting to charge',
        9: 'Accepting new limit',
        10: 'Limit change done',
        15: 'Unknown (code 15)'
    };

    function $(id) { return document.getElementById(id); }
    function fmt(v, d) { return (v === null || v === undefined || isNaN(v)) ? '–' : Number(v).toFixed(d === undefined ? 1 : d); }
    function pct(v, max) { return Math.max(0, Math.min(100, max > 0 ? v / max * 100 : 0)); }
    // Dates as YYYYMMDD, times as 24h HH:MM:SS (local time).
    function pad(n) { return (n < 10 ? '0' : '') + n; }
    function fmtTime(d) { return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()); }
    function fmtDateTime(d) { return d.getFullYear() + pad(d.getMonth() + 1) + pad(d.getDate()) + ' ' + fmtTime(d).slice(0, 5); }
    // Footer: 'Up 2d · Updated 5s ago · Version abc1234, deployed 1h ago'.
    // Durations: one unit, rounded down (45s, 3m, 2h, 2d); from 1 year on,
    // years and days (1y 4d). A year is 365 days. Absolute times show on hover.
    function fmtDuration(sec) {
        sec = Math.max(0, Math.floor(sec));
        if (sec >= 31536000) {
            var y = Math.floor(sec / 31536000), d = Math.floor(sec % 31536000 / 86400);
            return y + 'y' + (d > 0 ? ' ' + d + 'd' : '');
        }
        if (sec >= 86400) { return Math.floor(sec / 86400) + 'd'; }
        if (sec >= 3600) { return Math.floor(sec / 3600) + 'h'; }
        if (sec >= 60) { return Math.floor(sec / 60) + 'm'; }
        return sec + 's';
    }
    var footer = { app: null, version: null, updated: null };
    function setFooter(id, text, title) {
        $(id).textContent = text;
        $(id).title = title || '';
    }
    function renderFooter() {
        var now = Date.now(), app = footer.app, v = footer.version;
        if (app && typeof app.uptime === 'number') {
            setFooter('uptime', 'Up ' + fmtDuration(app.uptime),
                'TWCManager started ' + fmtDateTime(new Date(app.startTime * 1000)));
        } else {
            setFooter('uptime', 'Up –', 'No reply from TWCManager');
        }
        if (footer.updated) {
            setFooter('updated', 'Updated ' + fmtDuration((now - footer.updated) / 1000) + ' ago',
                'Last update ' + fmtTime(new Date(footer.updated)));
        } else {
            setFooter('updated', 'Not updated yet');
        }
        if (v && v.commit) {
            setFooter('version', 'Version ' + v.commit + ', deployed ' + fmtDuration(now / 1000 - v.deployTime) + ' ago',
                'Commit ' + fmtDateTime(new Date(v.commitTime * 1000)) + ', deployed ' + fmtDateTime(new Date(v.deployTime * 1000)));
        } else {
            setFooter('version', 'Version unknown');
        }
    }
    function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }

    function setStatus(level, text) {
        var el = $('status');
        el.className = 'status ' + level;
        $('statusText').textContent = text;
    }

    function renderGrid(meter, app) {
        var fuse = app ? app.mainFuseAmps : 25;
        var html = '';
        ['l1', 'l2', 'l3'].forEach(function (p) {
            var v = meter ? meter[p] : null;
            var level = v === null ? '' : (v > fuse ? 'over' : (v > fuse * 0.85 ? 'high' : ''));
            html += '<div class="phase ' + level + '">' +
                '<span class="phase-name">' + p.toUpperCase() + '</span>' +
                '<div class="bar"><div class="bar-fill" style="width:' + pct(v || 0, fuse) + '%"></div></div>' +
                '<span class="phase-value">' + fmt(v) + ' A</span></div>';
        });
        $('phases').innerHTML = html;
        $('kpiMax').textContent = meter ? fmt(meter.max) + ' A' : '–';
        $('kpiPower').textContent = meter && meter.power !== null ? fmt(meter.power / 1000, 2) + ' kW' : '–';
        $('kpiFuse').textContent = fuse + ' A';
        $('meterMeta').textContent = meter ? 'Meter data ' + meter.age + ' s old' : 'No meter data';
    }

    function renderBudget(app) {
        var budget = app.maxAmpsToDivide;
        var cap = app.wiringMaxAmpsAllTWCs;
        $('budgetAmps').textContent = fmt(budget);
        $('budgetMeta').textContent = 'of ' + cap + ' A max for all chargers';

        var used = 0, segs = '', legend = '';
        app.twcs.forEach(function (t, i) {
            var c = CHARGER_COLOURS[i % CHARGER_COLOURS.length];
            used += t.ampsActual;
            segs += '<div class="seg ' + c + '" style="width:' + pct(t.ampsActual, cap) + '%" title="' + esc(t.name) + ': ' + fmt(t.ampsActual) + ' A"></div>';
            legend += '<li><span class="sw ' + c + '"></span>' + esc(t.name) + ' <strong>' + fmt(t.ampsActual) + ' A</strong></li>';
        });
        var free = Math.max(0, budget - used);
        segs += '<div class="seg free" style="width:' + pct(free, cap) + '%"></div>';
        legend += '<li><span class="sw free"></span>Unused budget <strong>' + fmt(free) + ' A</strong></li>';
        // Marker for the current budget on the 0..cap scale.
        segs += '<div class="marker" style="left:' + pct(budget, cap) + '%"></div>';
        $('split').innerHTML = segs;
        $('legend').innerHTML = legend;
    }

    function renderChargers(app) {
        if (!app.twcs.length) {
            $('chargers').innerHTML = '<div class="card empty">No chargers found on the RS-485 bus.</div>';
            return;
        }
        var html = '';
        app.twcs.forEach(function (t, i) {
            var c = CHARGER_COLOURS[i % CHARGER_COLOURS.length];
            var charging = t.ampsActual >= 1;
            var label = charging ? 'Charging' : (t.ampsOffered > 0 ? 'Waiting for car' : 'Paused, no power offered');
            if (t.state === 2) { label = 'Error'; }
            var cls = t.state === 2 ? 'error' : (charging ? 'charging' : 'idle');
            var max = Math.min(app.wiringMaxAmpsPerTWC, t.maxAmps || app.wiringMaxAmpsPerTWC);
            html += '<article class="card charger ' + cls + '">' +
                '<img src="twc.png" alt="" class="charger-img">' +
                '<div class="charger-body">' +
                '<div class="card-head"><h2><span class="sw ' + c + '"></span>' + esc(t.name) + '</h2>' +
                '<span class="meta">ID ' + esc(t.id) + '</span></div>' +
                '<div class="pill ' + cls + '">' + label + '</div>' +
                '<div class="charger-amps"><span class="big">' + fmt(t.ampsActual) + '</span><span class="unit">A drawn</span></div>' +
                '<div class="bar"><div class="bar-fill ' + c + '" style="width:' + pct(t.ampsActual, max) + '%"></div>' +
                '<div class="marker" style="left:' + pct(Math.max(0, t.ampsOffered), max) + '%" title="Offered"></div></div>' +
                '<dl class="facts">' +
                '<dt>Offered</dt><dd>' + fmt(Math.max(0, t.ampsOffered)) + ' A</dd>' +
                '<dt>Max</dt><dd>' + max + ' A</dd>' +
                '<dt>TWC state</dt><dd>' + esc(STATES[t.state] || ('Code ' + t.state)) + '</dd>' +
                '<dt>Last seen</dt><dd>' + t.lastSeen + ' s ago</dd>' +
                '</dl></div></article>';
        });
        $('chargers').innerHTML = html;
    }

    function render(data) {
        var app = data.app, meter = data.meter;
        renderGrid(meter, app);
        if (!app) {
            setStatus('bad', data.error || 'TWCManager not reachable');
            return;
        }
        renderBudget(app);
        renderChargers(app);
        if (app.meterFailSafe) {
            setStatus('warn', 'FAIL SAFE: meter data invalid, limited to ' + app.failSafeAmps + ' A');
        } else if (meter && meter.max > app.mainFuseAmps) {
            setStatus('bad', 'Main fuse overloaded');
        } else {
            setStatus('ok', 'Normal');
        }
    }

    function load() {
        fetch('api.php', { cache: 'no-store' })
            .then(function (r) { return r.json(); })
            .then(function (d) {
                render(d);
                footer.app = d.app;
                footer.version = d.version;
                footer.updated = Date.now();
            })
            .catch(function () { footer.app = null; setStatus('bad', 'Web server not reachable'); })
            .then(function () { renderFooter(); setTimeout(load, REFRESH_MS); });
    }

    // Allow a static preview with ?demo (no Pi needed).
    if (window.TWC_DEMO) { render(window.TWC_DEMO); } else { load(); }
})();
