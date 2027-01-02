// Keeps the server-side session alive while this page is open.
// Fires a lightweight ping at half the inactivity timeout so one missed
// beat never causes a surprise logout during active monitoring.
(function () {
    var ms = parseInt(document.currentScript.dataset.intervalMs, 10);
    if (!ms || ms < 30000) { return; }
    setInterval(function () {
        fetch("/ping", { credentials: "same-origin" }).catch(function () {});
    }, ms);
}());
