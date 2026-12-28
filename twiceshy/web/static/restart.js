/* Restart page: wait until the service answers with a new start id, then open Connections again. */
(function () {
  "use strict";
  var box = document.getElementById("restart");
  if (!box || box.getAttribute("data-quitting") === "1" || !window.fetch) return;
  var before = box.getAttribute("data-boot"), status = document.getElementById("restart-status"), tries = 0;
  function poll() {
    tries += 1;
    if (tries === 25 && status) status.textContent = "Still starting: the database and the workers take a moment.";
    fetch("/connections/boot", { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        if (j && j.boot && j.boot !== before) { window.location.href = "/connections?done=1"; return; }
        setTimeout(poll, 1000);
      })
      .catch(function () { setTimeout(poll, 1000); });
  }
  setTimeout(poll, 1500);
})();
