// Anonymous visit counting for the CiteProof website, sent to GoatCounter.
//
// This file is part of the website only, and only of a build made with the GOATCOUNTER_CODE
// setting; the program itself (command line, desktop app, Docker image, web interface, REST
// API) contains no counting of any kind. The script sets no cookie and stores nothing. It
// sends the page path and title, or for the browser edition the fixed event name
// "check-finished", to the endpoint named in its data-endpoint attribute, as one image
// request (GoatCounter's documented no-JavaScript endpoint). No referrer, no file name, no
// reference, no setting and no result is ever sent. Nothing is counted when the browser asks
// sites not to track it (Do Not Track or Global Privacy Control), when the page is opened from
// a file or from this computer, or when the browser is driven by automation software.
(function () {
  "use strict";

  var script = document.currentScript;
  var endpoint = script ? script.getAttribute("data-endpoint") : null;
  if (!endpoint || !/^https:\/\/[a-z0-9-]+\.goatcounter\.com\/count$/.test(endpoint)) return;

  function allowed() {
    var nav = window.navigator;
    if (nav.doNotTrack === "1" || window.doNotTrack === "1" || nav.globalPrivacyControl === true) return false;
    if (nav.webdriver) return false;
    var host = window.location.hostname;
    if (window.location.protocol !== "https:") return false;
    if (host === "localhost" || host === "127.0.0.1" || host === "[::1]" || host.endsWith(".localhost")) return false;
    return true;
  }

  function send(params) {
    if (!allowed()) return;
    var query = [];
    for (var key in params) {
      if (Object.prototype.hasOwnProperty.call(params, key)) {
        query.push(encodeURIComponent(key) + "=" + encodeURIComponent(params[key]));
      }
    }
    // a cache-busting value, so that a repeated count is not answered from the browser cache
    query.push("rnd=" + Math.random().toString(36).slice(2));
    var img = new Image(1, 1);
    img.referrerPolicy = "no-referrer";
    img.src = endpoint + "?" + query.join("&");
  }

  // one page view, without the query string or fragment of the address
  send({ p: window.location.pathname, t: document.title });

  // the browser edition announces a finished online check with this event; nothing about the
  // check travels with it
  document.addEventListener("citeproof:check-finished", function () {
    send({ p: "check-finished", t: "Check finished in the browser edition", e: "true" });
  });
})();
