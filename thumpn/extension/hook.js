// Runs inside the page itself (MAIN world): an extension's normal content script can't see the
// page's own network calls. thumpN's pages call
//   GET   /api/events/<evt-id>                (the event: name, city, venue, organiser)
//   GET   /api/events/<id>/similar            (carries each event's TAGS and city)
//   PATCH /api/cart/billing                   (the payment summary: ticket, booking fee, GST, total)
// This watches those responses and hands a copy to content.js via window.postMessage. It only
// observes: requests and responses are untouched. (The cancel of a request is held back for up to
// 3 s so a copy of the response can still be read, as some apps abort a request once they have it.)
(function () {
  if (window.__thumpnFeeHook) return;
  window.__thumpnFeeHook = true;

  const WATCH = /\/api\/(cart\/billing|cart\/add|events\/[^/?]+(\/similar)?)(\?|$)/;

  function kindOf(url) {
    if (/cart\/billing/.test(url)) return "billing";
    if (/cart\/add/.test(url)) return "cartadd";
    if (/\/similar/.test(url)) return "similar";
    return "details";
  }

  function emit(url, text) {
    try {
      const json = JSON.parse(text);
      window.postMessage({ __thumpnFeeLogger: true, kind: kindOf(url), url: url, json: json }, "*");
    } catch (e) {
      /* not JSON - ignore */
    }
  }

  const origFetch = window.fetch;
  window.fetch = function (input, init) {
    let url = null, watched = false, args = arguments, release = function () {};
    try {
      url = typeof input === "string" ? input : input && input.url;
      watched = !!(url && WATCH.test(url) && !/(inventories|layout|access-windows)/.test(url));
      if (watched && init && init.signal && typeof AbortController === "function") {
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
    } catch (e) { args = arguments; }
    const p = origFetch.apply(this, args);
    try {
      if (watched) {
        p.then(function (r) {
          return r.clone().text().then(function (t) { emit(url, t); });
        }).catch(function () {}).then(function () { release(); });
      }
    } catch (e) {}
    return p;
  };

  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__tpUrl = url;
    return origOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (body) {
    const url = this.__tpUrl;
    if (url && WATCH.test(String(url)) && !/(inventories|layout|access-windows)/.test(String(url))) {
      this.addEventListener("load", function () {
        try {
          const text = this.responseType === "json" ? JSON.stringify(this.response) : this.responseText;
          emit(String(url), text);
        } catch (e) {}
      });
    }
    return origSend.apply(this, arguments);
  };
})();
