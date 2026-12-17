/* Drop area of the upload forms. Without this script the file picker still works (and most
 * browsers accept files dropped onto it); with it, files can be dropped anywhere on the area
 * and the chosen files are listed with their sizes.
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
        list(zone, input);
      }
    });
    input.addEventListener("change", function () {
      list(zone, input);
    });
  }

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-dropzone]"), attach);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
