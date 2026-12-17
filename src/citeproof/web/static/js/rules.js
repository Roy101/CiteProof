/* Rule configuration forms (the forms work without this script).
 *
 * - form[data-rule-config]: every checkbox and select that carries data-initial is compared
 *   with its initial value. A changed row gets the text "changed" in its state cell, the
 *   element marked data-changed-count says how many rules have unsaved changes, and leaving
 *   the page with unsaved changes asks for confirmation. The reset button restores the
 *   initial values.
 */
(function () {
  "use strict";

  function changed(control) {
    var initial = control.getAttribute("data-initial");
    if (control.type === "checkbox") {
      return (control.checked ? "1" : "0") !== initial;
    }
    return control.value !== initial;
  }

  function rowOf(control) {
    var node = control.parentNode;
    while (node && node.nodeName !== "TR" && node.nodeName !== "FORM") {
      node = node.parentNode;
    }
    return node;
  }

  function attach(form) {
    var controls = Array.prototype.slice.call(form.querySelectorAll("[data-initial]"));
    var counter = form.querySelector("[data-changed-count]");
    var submitting = false;

    function update() {
      var rows = [];
      controls.forEach(function (control) {
        var row = rowOf(control);
        if (changed(control) && rows.indexOf(row) === -1) {
          rows.push(row);
        }
      });
      Array.prototype.forEach.call(form.querySelectorAll("[data-changed-mark]"), function (mark) {
        mark.textContent = rows.indexOf(rowOf(mark)) !== -1 ? " (changed)" : "";
      });
      if (counter) {
        if (rows.length === 0) {
          counter.textContent = "";
        } else if (rows.length === 1) {
          counter.textContent = "1 rule with unsaved changes.";
        } else {
          counter.textContent = rows.length + " rules with unsaved changes.";
        }
      }
      return rows.length;
    }

    form.addEventListener("change", update);
    form.addEventListener("reset", function () {
      window.setTimeout(update, 0);
    });
    form.addEventListener("submit", function () {
      submitting = true;
    });
    window.addEventListener("beforeunload", function (event) {
      if (!submitting && update() > 0) {
        event.preventDefault();
        event.returnValue = "";
      }
    });
    update();
  }

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll("form[data-rule-config]"), attach);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
