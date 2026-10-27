// Runs in the page's MAIN world. Passively watches fetch/XHR responses that
// BMS's own pages make while you browse normally, and pulls out convenience
// fee data whenever it appears (order-summary / payment-listing screens).
// No requests are modified or blocked - purely read-only observation.
(function () {
  const DEBUG = true;

  function extractRecord(body, pageUrl) {
    try {
      const summary = body?.data?.transaction?.Summary?.[0];
      if (!summary) return null;
      const sessionOrder = body?.data?.transaction?.SessionOrder?.[0] || {};
      const widgets = body?.data?.widgets || {};
      const movieSummary =
        widgets["summary-info"]?.items?.["movie-summary-info"]?.data || {};
      const convenience =
        widgets["price-info"]?.items?.["price-info-convenience"]?.data || {};
      const analytics = body?.data?.meta?.analytics || {};

      return {
        capturedAt: new Date().toISOString(),
        pageUrl: pageUrl || "",
        eventCode: sessionOrder.Event_strCode || analytics.event_code || "",
        eventName:
          sessionOrder.Event_strName ||
          movieSummary["summary-name"] ||
          analytics.title ||
          "",
        eventType: summary.Event_strType || "",
        venueCode: sessionOrder.Venue_strCode || analytics.venue_code || "",
        venueName: sessionOrder.Venue_strName || movieSummary["summary-venue"] || "",
        language: movieSummary["summary-language"] || analytics.language || "",
        selectedSeats: movieSummary["selected-seats"] || "",
        showDateTime: summary.Session_dtmRealShow || movieSummary["summary-date"] || "",
        quantity: summary.Order_intTicketsQuantity || sessionOrder.Order_intQuantity || "",
        ticketsTotal: summary.Order_mnyTicketsTotal || "",
        bookingFee: summary.Order_mnyTicketsBookingFee || "",
        convenienceBaseAmount: convenience["convenience-breakdown-value"] || "",
        cgst: convenience["convenience-breakdown-cgst-value"] || "",
        sgst: convenience["convenience-breakdown-sgst-value"] || "",
        discount: summary.Order_mnyDiscount || "",
        orderTotal: summary.Order_mnyTotal || "",
        transactionId: body?.data?.transactionId || "",
        bookingId: body?.data?.bookingId || summary.Booking_strId || "",
      };
    } catch (e) {
      return null;
    }
  }

  function emit(record) {
    if (!record) return;
    console.log("[BMS Fee Logger] captured record", record);
    try {
      window.dispatchEvent(
        new CustomEvent("bms-fee-captured", { detail: JSON.stringify(record) })
      );
    } catch (e) {}
  }

  function isBmsUrl(url) {
    try {
      const u = new URL(url, location.href);
      return /bookmyshow\.com$/.test(u.hostname) || u.hostname.endsWith("bms.bz");
    } catch (e) {
      return false;
    }
  }

  // Handles an already-parsed JS object (e.g. from xhr.response with
  // responseType === "json", or from fetch's response.json()).
  function handleBody(body, url) {
    if (!body) return;
    if (DEBUG && isBmsUrl(url)) {
      const hasSummary = !!body?.data?.transaction?.Summary;
      console.log("[BMS Fee Logger] response", url, "hasSummary:", hasSummary);
    }
    emit(extractRecord(body, location.href));
  }

  function handleText(text, url) {
    if (!text) return;
    try {
      handleBody(JSON.parse(text), url);
    } catch (e) {
      // not JSON, ignore
    }
  }

  // --- fetch ---
  const origFetch = window.fetch;
  window.fetch = function (...args) {
    const url = typeof args[0] === "string" ? args[0] : args[0]?.url;
    return origFetch.apply(this, args).then((response) => {
      try {
        if (isBmsUrl(url) || !url) {
          response
            .clone()
            .text()
            .then((text) => handleText(text, url || response.url))
            .catch(() => {});
        }
      } catch (e) {}
      return response;
    });
  };

  // --- XMLHttpRequest ---
  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    this.__bmsUrl = url;
    return origOpen.call(this, method, url, ...rest);
  };
  XMLHttpRequest.prototype.send = function (...args) {
    const self = this;
    this.addEventListener("load", function () {
      try {
        const rt = self.responseType;
        if (rt === "" || rt === "text") {
          handleText(self.responseText, self.__bmsUrl);
        } else if (rt === "json") {
          handleBody(self.response, self.__bmsUrl);
        } else if (DEBUG) {
          console.log("[BMS Fee Logger] xhr skipped, responseType:", rt, self.__bmsUrl);
        }
      } catch (e) {
        if (DEBUG) console.log("[BMS Fee Logger] xhr handling error", e, self.__bmsUrl);
      }
    });
    return origSend.apply(this, args);
  };

  if (DEBUG) console.log("[BMS Fee Logger] capture.js installed");
})();
