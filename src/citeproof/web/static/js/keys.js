/* Keyboard shortcuts of the CiteProof web UI.
 *
 *   j / k   select the next / previous row of the page's main table (table[data-keynav])
 *   Enter   open the selected row (its first link has the focus, so the browser follows it)
 *   /       go to the filter field
 *   ?       show or hide the list of shortcuts; Esc closes it
 *
 * Shortcuts are ignored while typing in a form field or with Ctrl, Alt or Meta held. The
 * single-key shortcuts can be turned off in the shortcut list (the "Keyboard shortcuts" button
 * in the footer opens it); the choice is kept in localStorage (WCAG 2.1.4).
 */
(function () {
  "use strict";

  var selected = null;
  var returnFocus = null;
  var STORAGE_KEY = "citeproof.shortcuts";

  function enabled() {
    try {
      return window.localStorage.getItem(STORAGE_KEY) !== "off";
    } catch (e) {
      return true;
    }
  }

  function setEnabled(on) {
    try {
      window.localStorage.setItem(STORAGE_KEY, on ? "on" : "off");
    } catch (e) {
      /* storage unavailable: the choice lasts for this page only */
    }
  }

  function syncToggle() {
    var item = document.querySelector("[data-keys-item]");
    if (item) {
      item.hidden = false; /* the shortcut list needs this script, so its button does too */
    }
    var box = document.querySelector("[data-keys-toggle]");
    if (box) {
      box.checked = enabled();
    }
  }

  function typing(target) {
    if (!target || !target.tagName) {
      return false;
    }
    var tag = target.tagName.toLowerCase();
    return tag === "input" || tag === "textarea" || tag === "select" || target.isContentEditable;
  }

  function help() {
    return document.getElementById("keys-help");
  }

  function toggleHelp(show) {
    var panel = help();
    if (!panel) {
      return;
    }
    var open = typeof show === "boolean" ? show : panel.hidden;
    if (open === !panel.hidden) {
      return;
    }
    panel.hidden = !open;
    if (open) {
      returnFocus = document.activeElement;
      var close = panel.querySelector("[data-keys-close]");
      if (close) {
        close.focus();
      }
    } else if (returnFocus && returnFocus.focus && document.contains(returnFocus)) {
      // closing the list gives the focus back to where the reader was
      returnFocus.focus();
      returnFocus = null;
    }
  }

  function visibleRows() {
    var table = document.querySelector("table[data-keynav]");
    if (!table || !table.tBodies[0]) {
      return [];
    }
    return Array.prototype.filter.call(table.tBodies[0].rows, function (row) {
      return !row.hidden;
    });
  }

  function select(step) {
    var rows = visibleRows();
    if (!rows.length) {
      return;
    }
    var index = selected ? rows.indexOf(selected) : -1;
    index = index === -1 ? (step > 0 ? 0 : rows.length - 1) : Math.min(rows.length - 1, Math.max(0, index + step));
    if (selected) {
      selected.classList.remove("is-selected");
    }
    selected = rows[index];
    selected.classList.add("is-selected");
    var link = selected.querySelector("a[href]");
    if (link) {
      link.focus();
    }
    selected.scrollIntoView({ block: "nearest" });
  }

  function focusFilter() {
    var field = document.querySelector("input[data-filter-input], input[type=search]");
    if (field) {
      field.focus();
      field.select();
      return true;
    }
    return false;
  }

  document.addEventListener("keydown", function (event) {
    if (event.ctrlKey || event.altKey || event.metaKey) {
      return;
    }
    if (event.key === "Escape") {
      var panel = help();
      if (panel && !panel.hidden) {
        toggleHelp(false);
        event.preventDefault();
      }
      return;
    }
    if (typing(event.target) || !enabled()) {
      return;
    }
    if (event.key === "?") {
      toggleHelp();
      event.preventDefault();
    } else if (event.key === "j") {
      select(1);
      event.preventDefault();
    } else if (event.key === "k") {
      select(-1);
      event.preventDefault();
    } else if (event.key === "/") {
      if (focusFilter()) {
        event.preventDefault();
      }
    }
  });

  document.addEventListener("click", function (event) {
    var target = event.target;
    if (target && target.closest && target.closest("[data-keys-close]")) {
      toggleHelp(false);
    } else if (target && target.closest && target.closest("[data-keys-open]")) {
      toggleHelp();
    }
  });

  document.addEventListener("change", function (event) {
    var target = event.target;
    if (target && target.matches && target.matches("[data-keys-toggle]")) {
      setEnabled(target.checked);
    }
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", syncToggle);
  } else {
    syncToggle();
  }
})();
