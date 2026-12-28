// Case page: refresh the live part every 2 seconds until the case is final.
// Scoreboard page: reload every 4 seconds while a run is in progress.
(function () {
  var sb = document.getElementById("sb-running");
  if (sb) setTimeout(function () { location.reload(); }, 4000);

  var box = document.getElementById("live");
  if (!box) return;
  var last = box.innerHTML;
  function tick() {
    if (box.dataset.final === "1") return;
    fetch(box.dataset.url, { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(r.status); })
      .then(function (html) {
        var tmp = document.createElement("div"); tmp.innerHTML = html;
        var fresh = tmp.querySelector("#live");
        if (!fresh) return;
        // Swap only when something changed, so running animations and the reader's place are kept.
        if (fresh.innerHTML !== last) { box.innerHTML = fresh.innerHTML; last = box.innerHTML; }
        box.dataset.final = fresh.dataset.final;
      })
      .catch(function () {})
      .finally(function () { if (box.dataset.final !== "1") setTimeout(tick, 2000); });
  }
  setTimeout(tick, 1500);
})();
