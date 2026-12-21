// CiteProof website: the paste box of the home page. On "Check in your browser" it puts the
// pasted list into this tab's session storage and lets the form open the browser edition
// (browser/) of the same site, which takes the list into its own paste box and removes it from
// the storage at once. Nothing is sent: the box has no name, so the form submits no field.
// "Use a sample list" fills the box with the sample of the apps (data-sample); it checks nothing.
(() => {
  "use strict";
  const KEY = "citeproof.pasted"; // the same key as site/browser/app.js
  const form = document.getElementById("paste-form");
  const box = document.getElementById("home-pasted");
  const error = document.getElementById("paste-error");
  const sample = document.getElementById("home-sample");
  if (!form || !box || !error) return;
  const clear = () => {
    error.hidden = true;
    box.removeAttribute("aria-invalid");
  };
  box.addEventListener("input", clear);
  if (sample) {
    sample.hidden = false;
    sample.addEventListener("click", () => {
      const text = sample.getAttribute("data-sample") || "";
      if (box.value.trim() !== "" && box.value !== text) {
        if (!window.confirm("Replace the text in the box with the sample list?")) return;
      }
      box.value = text;
      clear();
      box.focus();
    });
  }
  form.addEventListener("submit", (event) => {
    clear();
    const text = box.value;
    if (!text.trim()) return; // the browser edition opens empty: files can be added there
    try {
      window.sessionStorage.setItem(KEY, text);
    } catch {
      event.preventDefault();
      error.hidden = false;
      box.setAttribute("aria-invalid", "true");
      box.focus();
    }
  });
})();
