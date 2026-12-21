/* Live progress of a run. Polls the page's progress address once a second, updates the bar
 * and the status text, and opens the results when the run has finished. Without this script
 * the page reloads itself instead (a <noscript> refresh).
 */
(function () {
  "use strict";

  function start(panel) {
    var url = panel.getAttribute("data-progress");
    if (!url || panel.getAttribute("data-status") !== "running" || !window.fetch) {
      return;
    }
    var bar = panel.querySelector("progress");
    var text = panel.querySelector("[data-progress-text]");
    var failures = 0;

    function update(data) {
      if (data.status === "finished") {
        window.location.assign(data.href);
        return false;
      }
      if (data.status !== "running") {
        window.location.reload();
        return false;
      }
      if (bar) {
        bar.max = data.total > 0 ? data.total : 1;
        bar.value = data.total > 0 ? data.done : 0;
        bar.textContent = data.done + " of " + data.total;
      }
      if (text && text.textContent !== data.text) {
        text.textContent = data.text;
      }
      return true;
    }

    function poll() {
      window.fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (response) {
          // 404: the check is not known (the server was restarted); its answer says so and
          // the page, reloaded, explains it
          if (!response.ok && response.status !== 404) {
            throw new Error("status " + response.status);
          }
          return response.json();
        })
        .then(function (data) {
          failures = 0;
          if (update(data)) {
            window.setTimeout(poll, 1000);
          }
        })
        .catch(function () {
          failures += 1;
          if (failures < 5) {
            window.setTimeout(poll, 2000);
          } else {
            window.location.reload();
          }
        });
    }

    window.setTimeout(poll, 1000);
  }

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-progress]"), start);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
