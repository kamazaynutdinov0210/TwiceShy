/* Connections page: "Check connection" asks the server without leaving the page, so a key you typed stays in
   its field. Without this file the buttons still work as plain form posts. Keys go only to this app on
   127.0.0.1, which makes one small read-only request to the provider; they are never stored by this script. */
(function () {
  "use strict";
  var form = document.getElementById("conn-form");
  if (!form || !window.fetch || !window.URLSearchParams || !window.FormData) return;
  form.addEventListener("click", function (e) {
    var btn = e.target && e.target.closest ? e.target.closest("button[data-check-btn]") : null;
    if (!btn) return;
    e.preventDefault();
    var section = btn.getAttribute("data-check-btn");
    var out = form.querySelector('[data-check="' + section + '"]');
    var body = new URLSearchParams(new FormData(form));
    body.set("section", section);
    btn.disabled = true;
    if (out) { out.className = "check is-busy"; out.textContent = "Checking…"; }
    fetch("/connections/test", { method: "POST", credentials: "same-origin", body: body,
                                 headers: { "Accept": "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        var r = j[section] || { ok: false, message: j.error || "No answer." };
        if (out) { out.className = "check " + (r.ok ? "is-ok" : "is-bad"); out.textContent = r.message; }
      })
      .catch(function () {
        if (out) { out.className = "check is-bad"; out.textContent = "TwiceShy did not answer. Is it still running?"; }
      })
      .then(function () { btn.disabled = false; });
  });
})();
