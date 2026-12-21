/* Drop area of the upload forms. Without this script the file picker still works (and most
 * browsers accept files dropped onto it); with it, files can be dropped anywhere on the area
 * and the chosen files are listed with their sizes.
 *
 * The "Paste references" / "Upload files" tabs work without this script (they are radio
 * buttons); with it, each tab says what it holds ("3 files", "12 lines"), so a list pasted
 * on one tab is not forgotten when the other is shown: both are used. Files dropped onto the
 * paste box are added as files instead of opening in the browser.
 *
 * "Use a sample list" fills an empty paste box with the sample of the page (data-sample) and
 * checks nothing by itself. A form marked data-require-input is not sent while it holds
 * neither a pasted list nor a file: the message is shown under the paste box, in the server's
 * words. When a check form is sent, its button says so and cannot be pressed twice.
 */
(function () {
  "use strict";

  function size(bytes) {
    if (bytes < 1024) {
      return bytes + " B";
    }
    var units = ["KiB", "MiB", "GiB"];
    var value = bytes;
    for (var i = 0; i < units.length; i += 1) {
      value /= 1024;
      if (value < 1024 || i === units.length - 1) {
        return value.toFixed(1) + " " + units[i];
      }
    }
    return bytes + " B";
  }

  function list(zone, input) {
    var target = zone.querySelector("[data-dropzone-list]");
    if (!target) {
      return;
    }
    while (target.firstChild) {
      target.removeChild(target.firstChild);
    }
    Array.prototype.forEach.call(input.files || [], function (file) {
      var item = document.createElement("li");
      var name = document.createElement("span");
      name.textContent = file.name;
      var bytes = document.createElement("span");
      bytes.className = "muted";
      bytes.textContent = size(file.size);
      item.appendChild(name);
      item.appendChild(bytes);
      target.appendChild(item);
    });
  }

  function attach(zone) {
    var input = zone.querySelector("input[type=file]");
    if (!input) {
      return;
    }
    var depth = 0;
    zone.addEventListener("dragenter", function (event) {
      event.preventDefault();
      depth += 1;
      zone.classList.add("is-dragover");
    });
    zone.addEventListener("dragover", function (event) {
      event.preventDefault();
      if (event.dataTransfer) {
        event.dataTransfer.dropEffect = "copy";
      }
    });
    zone.addEventListener("dragleave", function () {
      depth = Math.max(0, depth - 1);
      if (depth === 0) {
        zone.classList.remove("is-dragover");
      }
    });
    zone.addEventListener("drop", function (event) {
      event.preventDefault();
      depth = 0;
      zone.classList.remove("is-dragover");
      if (event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files.length) {
        input.files = event.dataTransfer.files;
        input.dispatchEvent(new Event("change")); // lists the files and updates the tab
      }
    });
    input.addEventListener("change", function () {
      list(zone, input);
    });
  }

  function plural(n, one, many) {
    return n + " " + (n === 1 ? one : many);
  }

  function counts(picker) {
    var input = picker.querySelector("input[type=file]");
    var text = picker.querySelector("textarea");
    var files = picker.querySelector("[data-source-count=files]");
    var paste = picker.querySelector("[data-source-count=paste]");
    if (files && input) {
      var n = (input.files || []).length;
      files.textContent = n ? plural(n, "file", "files") : "";
    }
    if (paste && text) {
      var lines = text.value.split(/\r\n|\r|\n/).filter(function (line) {
        return line.trim() !== "";
      }).length;
      paste.textContent = lines ? plural(lines, "line", "lines") : "";
    }
  }

  function attachPicker(picker) {
    var input = picker.querySelector("input[type=file]");
    var text = picker.querySelector("textarea");
    var filesTab = picker.querySelector(".source-radio[value=files]");
    var update = function () {
      counts(picker);
    };
    if (input) {
      input.addEventListener("change", update);
    }
    if (text) {
      text.addEventListener("input", update);
      text.addEventListener("dragover", function (event) {
        if (event.dataTransfer && Array.prototype.indexOf.call(event.dataTransfer.types || [], "Files") >= 0) {
          event.preventDefault();
        }
      });
      text.addEventListener("drop", function (event) {
        if (!input || !event.dataTransfer || !event.dataTransfer.files || !event.dataTransfer.files.length) {
          return;
        }
        event.preventDefault();
        input.files = event.dataTransfer.files;
        input.dispatchEvent(new Event("change"));
        if (filesTab) {
          filesTab.checked = true;
        }
      });
    }
    update();
  }

  function attachSample(button) {
    var text = document.getElementById(button.getAttribute("data-paste-sample"));
    if (!text) {
      return;
    }
    button.hidden = false;
    button.addEventListener("click", function () {
      if (text.value.trim() !== "" && text.value !== button.getAttribute("data-sample")) {
        if (!window.confirm("Replace the text in the box with the sample list?")) {
          return;
        }
      }
      text.value = button.getAttribute("data-sample") || "";
      text.dispatchEvent(new Event("input"));
      text.focus();
    });
  }

  function hasInput(form) {
    var text = form.querySelector("textarea[name=pasted]");
    var input = form.querySelector("input[type=file][name=files]");
    return (text && text.value.trim() !== "") || (input && input.files && input.files.length > 0);
  }

  function attachForm(form) {
    var text = form.querySelector("textarea[name=pasted]");
    var message = form.querySelector("[data-paste-error]");
    var clear = function () {
      if (message && !message.hidden) {
        message.hidden = true;
        message.textContent = "";
        if (text) {
          text.removeAttribute("aria-invalid");
        }
      }
    };
    Array.prototype.forEach.call(form.querySelectorAll("textarea[name=pasted], input[type=file]"), function (el) {
      el.addEventListener(el.tagName === "TEXTAREA" ? "input" : "change", clear);
    });
    form.addEventListener("submit", function (event) {
      if (form.hasAttribute("data-require-input") && !hasInput(form)) {
        event.preventDefault();
        var pasteTab = form.querySelector(".source-radio[value=paste]");
        if (pasteTab) {
          pasteTab.checked = true;
        }
        if (message) {
          message.textContent = "Paste a reference list or add at least one file.";
          message.hidden = false;
        }
        if (text) {
          text.setAttribute("aria-invalid", "true");
          text.focus();
        }
        return;
      }
      var button = form.querySelector("button[type=submit]");
      if (button && button.hasAttribute("data-busy-text")) {
        if (!button.hasAttribute("data-idle-text")) {
          button.setAttribute("data-idle-text", button.textContent);
        }
        // disabled after the form data is taken, so the button's own value is still sent
        window.setTimeout(function () {
          button.disabled = true;
          button.setAttribute("aria-busy", "true");
          button.textContent = button.getAttribute("data-busy-text");
        }, 0);
      }
    });
    // Back to this page from the browser's history: the button works again
    window.addEventListener("pageshow", function (event) {
      var button = form.querySelector("button[type=submit][data-idle-text]");
      if (event.persisted && button) {
        button.disabled = false;
        button.removeAttribute("aria-busy");
        button.textContent = button.getAttribute("data-idle-text");
      }
    });
  }

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-dropzone]"), attach);
    Array.prototype.forEach.call(document.querySelectorAll("[data-source-picker]"), attachPicker);
    Array.prototype.forEach.call(document.querySelectorAll("[data-paste-sample]"), attachSample);
    Array.prototype.forEach.call(document.querySelectorAll("form.check-form"), attachForm);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
