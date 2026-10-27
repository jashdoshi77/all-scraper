// Runs inside the page itself (MAIN world): an extension's normal content script
// can't see the page's own network calls. Skillbox is an Angular app; it asks
//   .../event-new/event-details   (the event: venue, dates, tags, city)
//   .../event-new/event-book      (checkout: the ticket, the Handling Fee, the total)
// This watches those two responses and hands a copy to content.js via
// window.postMessage. It only observes: requests and responses are untouched.
//
// Two quirks of Skillbox's app handled here:
//  * it calls fetch(new Request(...)) in places, so the request body is read off
//    the Request (copied before the real fetch consumes it);
//  * it cancels each request (AbortController) the moment it has the answer,
//    which also kills any copy of the response body still being read. So the
//    cancel is held back until our copy has been read (at most 3 s).
(function () {
  if (window.__skillboxFeeHook) return;
  window.__skillboxFeeHook = true;

  const WATCH = /event-new\/(event-details|event-book)(\?|$)/;

  function emit(url, reqBody, text) {
    try {
      const json = JSON.parse(text);
      const kind = /event-book/.test(url) ? "book" : "details";
      let req = null;
      try { req = reqBody ? JSON.parse(reqBody) : null; } catch (e) {}
      window.postMessage({ __skillboxFeeLogger: true, kind: kind, url: url, req: req, json: json }, "*");
    } catch (e) {
      /* not JSON - ignore */
    }
  }

  const origFetch = window.fetch;
  window.fetch = function (input, init) {
    let url = null;
    let watched = false;
    let bodyP = Promise.resolve(null);
    let args = arguments;
    let release = function () {};
    try {
      url = typeof input === "string" ? input : input && input.url;
      watched = !!(url && WATCH.test(url));
      if (watched) {
        if (init && typeof init.body === "string") bodyP = Promise.resolve(init.body);
        else if (input && typeof input !== "string" && typeof input.clone === "function")
          bodyP = input.clone().text().catch(function () { return null; });
        // hold back the app's own cancel until we have read our copy
        if (init && init.signal && typeof AbortController === "function") {
          const ac = new AbortController();
          const appSig = init.signal;
          let done = false, abortWanted = false;
          const doAbort = function () { try { ac.abort(); } catch (e) {} };
          release = function () { done = true; if (abortWanted) doAbort(); };
          if (appSig.aborted) abortWanted = true;
          else appSig.addEventListener("abort", function () {
            abortWanted = true;
            if (done) doAbort(); else setTimeout(doAbort, 3000);
          });
          const init2 = Object.assign({}, init, { signal: ac.signal });
          args = [input, init2];
        }
      }
    } catch (e) { args = arguments; }
    const p = origFetch.apply(this, args);
    try {
      if (watched) {
        p.then(function (r) {
          return r.clone().text().then(function (t) {
            return bodyP.then(function (b) { emit(url, b, t); });
          });
        }).catch(function () {}).then(function () { release(); });
      }
    } catch (e) {}
    return p;
  };

  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__sbUrl = url;
    return origOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (body) {
    const url = this.__sbUrl;
    if (url && WATCH.test(String(url))) {
      const reqBody = typeof body === "string" ? body : null;
      this.addEventListener("load", function () {
        try { emit(String(url), reqBody, this.responseText); } catch (e) {}
      });
    }
    return origSend.apply(this, arguments);
  };
})();
