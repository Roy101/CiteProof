/* The "Reference list" section of a run page (the page works without it: the corrected list and
 * the list of problems are in the page as text, and the files can be downloaded).
 *
 * - input[data-reflist-use="<record id>"]: unticking leaves that change out; the corrected list
 *   (textarea[data-reflist-corrected="<table id>"]) is rebuilt from the rows of the table:
 *   each row's data-corrected (ticked) or data-original (unticked) text, followed by its
 *   data-sep, ending with one line end. This is exactly how the corrected list file is built,
 *   so with every box ticked the text equals references.corrected.txt.
 * - button[data-reflist-copy="<textarea id>"]: copies that text; the status line
 *   ([data-reflist-status]) says what was copied.
 * - a[data-reflist-download="<textarea id>"]: downloads the corrected list as it stands (the
 *   boxes as ticked), so the file follows the boxes; without this script the link serves the
 *   file with every change applied.
 * - button[data-reflist-filter]: "Needs attention" shows only rows with data-attention="yes".
 *   The filter row ([data-reflist-filters], hidden in the page) is shown by this script and
 *   starts at its data-default ("attention" when some but not all references need it).
 */
(function () {
  "use strict";

  function rows(table) {
    return Array.prototype.slice.call(table.tBodies[0].rows);
  }

  function rebuild(table) {
    var parts = [];
    var changed = 0;
    var list = rows(table);
    list.forEach(function (row, index) {
      var box = row.querySelector("input[data-reflist-use]");
      var useIt = !box || box.checked;
      var text = useIt ? row.getAttribute("data-corrected") : row.getAttribute("data-original");
      if (text !== row.getAttribute("data-original")) {
        changed += 1;
      }
      parts.push(text.replace(/\n+$/, ""));
      if (index < list.length - 1) {
        parts.push(row.getAttribute("data-sep"));
      }
    });
    var out = parts.join("");
    var area = document.querySelector('textarea[data-reflist-corrected="' + table.id + '"]');
    if (area) {
      area.value = out === "" ? out : out + "\n";
      area.setAttribute("data-changed", String(changed));
    }
  }

  function status(button, text) {
    var section = button.closest("[data-reflist]");
    var line = section ? section.querySelector("[data-reflist-status]") : null;
    if (line) {
      line.textContent = text;
    }
  }

  function copy(button) {
    var area = document.getElementById(button.getAttribute("data-reflist-copy"));
    if (!area) {
      return;
    }
    var text = area.value;
    var what = button.getAttribute("data-what") || "text";
    var done = function () {
      var changed = area.getAttribute("data-changed");
      status(button, "Copied the " + what + (changed !== null ? " (" + changed + " references changed)." : "."));
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () {
        fallback(area, done, button);
      });
    } else {
      fallback(area, done, button);
    }
  }

  function fallback(area, done, button) {
    var hidden = area.hasAttribute("hidden");
    if (hidden) {
      area.removeAttribute("hidden");
    }
    area.select();
    var ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (err) {
      ok = false;
    }
    if (hidden) {
      area.setAttribute("hidden", "");
    }
    if (ok) {
      done();
    } else {
      status(button, "Select the text and copy it with the keyboard.");
    }
  }

  function filter(button) {
    var table = document.getElementById(button.getAttribute("data-target"));
    if (!table) {
      return;
    }
    var only = button.getAttribute("data-reflist-filter") === "attention";
    rows(table).forEach(function (row) {
      row.hidden = only && row.getAttribute("data-attention") !== "yes";
    });
    var group = button.parentNode.querySelectorAll("button[data-reflist-filter]");
    Array.prototype.forEach.call(group, function (b) {
      b.setAttribute("aria-pressed", b === button ? "true" : "false");
    });
  }

  function download(link, event) {
    var area = document.getElementById(link.getAttribute("data-reflist-download"));
    if (!area || !window.Blob || !window.URL || !URL.createObjectURL) {
      return;
    }
    event.preventDefault();
    var url = URL.createObjectURL(new Blob([area.value], { type: "text/plain;charset=utf-8" }));
    var a = document.createElement("a");
    a.href = url;
    a.download = link.getAttribute("download") || "references.corrected.txt";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () {
      URL.revokeObjectURL(url);
    }, 1000);
  }

  function start() {
    var bars = document.querySelectorAll("[data-reflist-filters]");
    Array.prototype.forEach.call(bars, function (bar) {
      bar.removeAttribute("hidden");
      var wanted = bar.getAttribute("data-default") || "all";
      var button = bar.querySelector('button[data-reflist-filter="' + wanted + '"]');
      if (button) {
        filter(button);
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }

  document.addEventListener("change", function (event) {
    var box = event.target;
    if (box && box.matches && box.matches("input[data-reflist-use]")) {
      var table = box.closest("table");
      if (table) {
        rebuild(table);
      }
    }
  });

  document.addEventListener("click", function (event) {
    var link = event.target && event.target.closest ? event.target.closest("a[data-reflist-download]") : null;
    if (link) {
      download(link, event);
      return;
    }
    var target = event.target && event.target.closest ? event.target.closest("button") : null;
    if (!target) {
      return;
    }
    if (target.hasAttribute("data-reflist-copy")) {
      copy(target);
    } else if (target.hasAttribute("data-reflist-filter")) {
      filter(target);
    }
  });
})();
