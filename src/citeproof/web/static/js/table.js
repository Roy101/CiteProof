/* Table enhancements of the CiteProof web UI (the pages work without them).
 *
 * - table[data-sortable]: each column header gets a native button that sorts the rows
 *   (numbers numerically, everything else by text; a cell's data-sort attribute wins);
 *   the header's aria-sort says the current order.
 * - input[data-filter-input="<table id>"]: hides the rows that do not contain the typed text
 *   and updates the element marked data-filter-count="<table id>".
 */
(function () {
  "use strict";

  function cellValue(row, index) {
    var cell = row.cells[index];
    if (!cell) {
      return "";
    }
    var sortKey = cell.getAttribute("data-sort");
    return (sortKey !== null ? sortKey : cell.textContent || "").trim();
  }

  function asNumber(text) {
    var cleaned = text.replace(/[\s,]/g, "");
    if (cleaned === "" || !/^-?\d+(\.\d+)?$/.test(cleaned)) {
      return null;
    }
    return parseFloat(cleaned);
  }

  function sortRows(table, index, descending) {
    var body = table.tBodies[0];
    if (!body) {
      return;
    }
    var rows = Array.prototype.slice.call(body.rows);
    var keyed = rows.map(function (row, position) {
      var text = cellValue(row, index);
      return { row: row, text: text.toLowerCase(), number: asNumber(text), position: position };
    });
    var numeric = keyed.every(function (k) { return k.number !== null || k.text === ""; });
    keyed.sort(function (a, b) {
      var result;
      if (numeric) {
        result = (a.number === null ? -Infinity : a.number) - (b.number === null ? -Infinity : b.number);
      } else {
        result = a.text < b.text ? -1 : a.text > b.text ? 1 : 0;
      }
      if (descending) {
        result = -result;
      }
      return result !== 0 ? result : a.position - b.position;
    });
    keyed.forEach(function (k) { body.appendChild(k.row); });
  }

  function makeSortable(table) {
    var head = table.tHead;
    if (!head || !head.rows.length) {
      return;
    }
    var headers = Array.prototype.slice.call(head.rows[0].cells);
    headers.forEach(function (th, index) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "sort-button";
      while (th.firstChild) {
        button.appendChild(th.firstChild);
      }
      var mark = document.createElement("span");
      mark.className = "sort-mark";
      mark.setAttribute("aria-hidden", "true");
      button.appendChild(mark);
      th.appendChild(button);
      button.addEventListener("click", function () {
        var descending = th.getAttribute("aria-sort") === "ascending";
        headers.forEach(function (other) {
          other.removeAttribute("aria-sort");
          var otherMark = other.querySelector(".sort-mark");
          if (otherMark) {
            otherMark.textContent = "";
          }
        });
        th.setAttribute("aria-sort", descending ? "descending" : "ascending");
        mark.textContent = descending ? " ↓" : " ↑";
        sortRows(table, index, descending);
      });
    });
  }

  function attachFilter(input) {
    var table = document.getElementById(input.getAttribute("data-filter-input"));
    if (!table || !table.tBodies[0]) {
      return;
    }
    var counter = document.querySelector('[data-filter-count="' + table.id + '"]');
    var rows = Array.prototype.slice.call(table.tBodies[0].rows);
    var original = counter ? counter.textContent : "";
    input.addEventListener("input", function () {
      var needle = input.value.trim().toLowerCase();
      var shown = 0;
      rows.forEach(function (row) {
        var match = needle === "" || (row.textContent || "").toLowerCase().indexOf(needle) !== -1;
        row.hidden = !match;
        if (match) {
          shown += 1;
        }
      });
      if (counter) {
        counter.textContent = needle === "" ? original : shown + " of " + rows.length + " rows shown.";
      }
    });
  }

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll("table[data-sortable]"), makeSortable);
    Array.prototype.forEach.call(document.querySelectorAll("input[data-filter-input]"), attachFilter);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
