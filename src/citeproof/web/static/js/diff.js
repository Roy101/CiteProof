/* Selection on the corrections review queue. Without this script every checkbox still works
 * and the server refuses a bulk decision with nothing selected; with it, the number of
 * selected corrections is announced, "Select all shown" and "Clear selection" are offered, and
 * the bulk buttons are disabled while nothing is selected.
 */
(function () {
  "use strict";

  function boxes(form) {
    var id = form.getAttribute("id");
    if (!id) {
      return [];
    }
    return Array.prototype.filter.call(
      document.querySelectorAll("input[type=checkbox][data-select]"),
      function (box) {
        return box.getAttribute("form") === id;
      }
    );
  }

  function update(form) {
    var all = boxes(form);
    var chosen = all.filter(function (box) {
      return box.checked;
    }).length;
    var count = form.querySelector("[data-selection-count]");
    if (count) {
      count.textContent = chosen === 0
        ? "Nothing selected"
        : chosen + (chosen === 1 ? " correction selected" : " corrections selected");
    }
    Array.prototype.forEach.call(form.querySelectorAll("[data-bulk-submit]"), function (button) {
      button.disabled = chosen === 0;
    });
    var none = form.querySelector("[data-select-none]");
    if (none) {
      none.disabled = chosen === 0;
    }
    var every = form.querySelector("[data-select-all]");
    if (every) {
      every.disabled = all.length === 0 || chosen === all.length;
    }
  }

  function setAll(form, value) {
    boxes(form).forEach(function (box) {
      box.checked = value;
    });
    update(form);
  }

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll("form[data-bulk-form]"), function (form) {
      Array.prototype.forEach.call(form.querySelectorAll("[data-select-all], [data-select-none]"), function (button) {
        button.hidden = false;
      });
      boxes(form).forEach(function (box) {
        box.addEventListener("change", function () {
          update(form);
        });
      });
      update(form);
    });
    document.addEventListener("click", function (event) {
      var target = event.target;
      if (!(target instanceof Element)) {
        return;
      }
      var button = target.closest("[data-select-all], [data-select-none]");
      if (!button) {
        return;
      }
      var form = button.closest("form[data-bulk-form]");
      if (form) {
        setAll(form, button.hasAttribute("data-select-all"));
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
