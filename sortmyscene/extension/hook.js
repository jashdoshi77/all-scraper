// Runs inside the page itself (MAIN world): an extension's normal content script
// can't see the page's own network calls. SortMyScene's pages ask
//   POST /events/eventId-v2        (the event: name, venue, dates, city, tags, fee setting)
//   POST /payment/generate-order   (the Payment step: ticket, Booking Fees, total)
// This watches those two responses and hands a copy to content.js via
// window.postMessage. It only observes: requests and responses are untouched.
//
// Handles both fetch and XMLHttpRequest, the request body when the app passes a
// Request object, and an app that cancels a request (AbortController) the moment
// it has the answer: the cancel is held back (max 3 s) until our copy is read.
(function () {
  if (window.__smsFeeHook) return;
  window.__smsFeeHook = true;

  const WATCH = /\/(events\/eventId-v2|payment\/generate-order)(\?|$)/;

  function emit(url, reqBody, text) {
    try {
      const json = JSON.parse(text);
      const kind = /generate-order/.test(url) ? "order" : "details";
      let req = null;
      try { req = reqBody ? JSON.parse(reqBody) : null; } catch (e) {}
      window.postMessage({ __smsFeeLogger: true, kind: kind, url: url, req: req, json: json }, "*");
    } catch (e) {
      /* not JSON - ignore */
    }
  }

  const origFetch = window.fetch;
  window.fetch = function (input, init) {
    let url = null, watched = false, bodyP = Promise.resolve(null), args = arguments, release = function () {};
    try {
      url = typeof input === "string" ? input : input && input.url;
      watched = !!(url && WATCH.test(url));
      if (watched) {
        if (init && typeof init.body === "string") bodyP = Promise.resolve(init.body);
        else if (input && typeof input !== "string" && typeof input.clone === "function")
          bodyP = input.clone().text().catch(function () { return null; });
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
          args = [input, Object.assign({}, init, { signal: ac.signal })];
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
    this.__smsUrl = url;
    return origOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (body) {
    const url = this.__smsUrl;
    if (url && WATCH.test(String(url))) {
      const reqBody = typeof body === "string" ? body : null;
      this.addEventListener("load", function () {
        try {
          const text = this.responseType === "json" ? JSON.stringify(this.response) : this.responseText;
          emit(String(url), reqBody, text);
        } catch (e) {}
      });
    }
    return origSend.apply(this, arguments);
  };
})();
