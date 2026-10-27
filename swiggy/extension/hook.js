// Runs inside the page itself (MAIN world), because an extension's normal
// content script can't see the page's own network calls. Swiggy's checkout
// page asks payments.swiggy.com for the cart/bill; this watches for that
// response and hands a copy to content.js via window.postMessage. It only
// observes - it never changes a request or a response.
(function () {
  if (window.__swiggyFeeHook) return;
  window.__swiggyFeeHook = true;

  const CART_URL = /payments\.swiggy\.com\/api\/v3\/dineout\/view\/DINEOUT/;

  function emit(url, text) {
    try {
      const json = JSON.parse(text);
      window.postMessage({ __swiggyFeeLogger: true, kind: "cart", url: url, json: json }, "*");
    } catch (e) {
      /* not JSON - ignore */
    }
  }

  const origFetch = window.fetch;
  window.fetch = function () {
    const p = origFetch.apply(this, arguments);
    try {
      const a0 = arguments[0];
      const url = typeof a0 === "string" ? a0 : a0 && a0.url;
      if (url && CART_URL.test(url)) {
        p.then(function (r) {
          return r.clone().text().then(function (t) { emit(url, t); });
        }).catch(function () {});
      }
    } catch (e) {}
    return p;
  };

  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__sfUrl = url;
    return origOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function () {
    const url = this.__sfUrl;
    if (url && CART_URL.test(String(url))) {
      this.addEventListener("load", function () {
        try { emit(String(url), this.responseText); } catch (e) {}
      });
    }
    return origSend.apply(this, arguments);
  };
})();
