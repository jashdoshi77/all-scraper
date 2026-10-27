// Service worker: attaches Chrome's DevTools protocol (debugger API) to any
// BookMyShow tab and inspects network responses at the browser level. This
// catches every request regardless of how the page issues it (fetch, XHR,
// from a worker, etc.) - far more reliable than patching window.fetch/XHR
// from a content script.
//
// Note: while attached, Chrome shows an infobar ("... started debugging
// this browser") on that tab, and you can't have DevTools open on the same
// tab at the same time (Chrome only allows one debugger client per tab).
//
// MV3 service workers get suspended after ~30s of inactivity, which would
// wipe any in-memory tracking of "requests we're waiting to read the body
// of". To survive that, pending-request tracking lives in
// chrome.storage.session (persists across service worker restarts), and a
// repeating alarm keeps the worker alive during an active booking flow.

const BMS_HOST_RE = /(^|\.)bookmyshow\.com$/;
const attachedTabs = new Set();
const PENDING_KEY = "pendingRequests";

chrome.alarms.create("keepAlive", { periodInMinutes: 0.4 });
chrome.alarms.onAlarm.addListener(() => {
  // no-op: the alarm firing is enough to wake/keep this service worker alive.
});

function isBmsUrl(url) {
  try {
    return BMS_HOST_RE.test(new URL(url).hostname);
  } catch (e) {
    return false;
  }
}

async function getPendingMap() {
  const data = await chrome.storage.session.get({ [PENDING_KEY]: {} });
  return data[PENDING_KEY] || {};
}

async function setPending(requestId, info) {
  const map = await getPendingMap();
  map[requestId] = info;
  await chrome.storage.session.set({ [PENDING_KEY]: map });
}

async function popPending(requestId) {
  const map = await getPendingMap();
  const info = map[requestId];
  if (info) {
    delete map[requestId];
    await chrome.storage.session.set({ [PENDING_KEY]: map });
  }
  return info;
}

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

function keyFor(record) {
  return (
    record.transactionId ||
    record.bookingId ||
    [record.eventCode, record.venueCode, record.showDateTime, record.selectedSeats, record.quantity].join("|")
  );
}

function storeRecord(record) {
  if (!record) return;
  console.log("[BMS Fee Logger] captured record", record);
  chrome.storage.local.get({ records: {} }, (data) => {
    const records = data.records || {};
    records[keyFor(record)] = record;
    chrome.storage.local.set({ records });
  });
}

function attachDebugger(tabId) {
  if (attachedTabs.has(tabId)) return;
  chrome.debugger.attach({ tabId }, "1.3", () => {
    if (chrome.runtime.lastError) {
      console.log("[BMS Fee Logger] attach failed:", chrome.runtime.lastError.message);
      return;
    }
    attachedTabs.add(tabId);
    chrome.debugger.sendCommand({ tabId }, "Network.enable", {}, () => {
      if (chrome.runtime.lastError) {
        console.log("[BMS Fee Logger] Network.enable failed:", chrome.runtime.lastError.message);
      } else {
        console.log("[BMS Fee Logger] Network.enable OK on tab", tabId);
      }
    });
    console.log("[BMS Fee Logger] attached to tab", tabId);
  });
}

function detachDebugger(tabId) {
  if (!attachedTabs.has(tabId)) return;
  attachedTabs.delete(tabId);
  chrome.debugger.detach({ tabId }, () => {});
}

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (changeInfo.status === "loading" && tab.url && isBmsUrl(tab.url)) {
    attachDebugger(tabId);
  }
});

chrome.tabs.onRemoved.addListener((tabId) => {
  detachDebugger(tabId);
});

chrome.debugger.onDetach.addListener((source) => {
  if (source.tabId) attachedTabs.delete(source.tabId);
});

chrome.debugger.onEvent.addListener((source, method, params) => {
  const tabId = source.tabId;
  if (!tabId) return;

  if (method === "Network.responseReceived") {
    const { requestId, response } = params;
    if (response?.url && isBmsUrl(response.url)) {
      setPending(requestId, { url: response.url, tabId });
    }
  } else if (method === "Network.loadingFinished") {
    const { requestId } = params;
    popPending(requestId).then((pending) => {
      if (!pending) return;

      setTimeout(() => {
      chrome.debugger.sendCommand(
        { tabId: pending.tabId },
        "Network.getResponseBody",
        { requestId },
        (result) => {
          if (chrome.runtime.lastError) {
            console.log("[BMS Fee Logger] getResponseBody error:", chrome.runtime.lastError.message, pending.url);
            return;
          }
          if (!result) {
            console.log("[BMS Fee Logger] getResponseBody: no result", pending.url);
            return;
          }
          try {
            const text = result.base64Encoded ? atob(result.body) : result.body;
            const body = JSON.parse(text);
            const hasSummary = !!body?.data?.transaction?.Summary;
            const convenience =
              body?.data?.widgets?.["price-info"]?.items?.["price-info-convenience"]?.data;
            console.log(
              "[BMS Fee Logger] got body for", pending.url,
              "hasSummary:", hasSummary,
              "len:", text.length,
              "convenienceWidget:", convenience
            );
            storeRecord(extractRecord(body, pending.url));
          } catch (e) {
            console.log("[BMS Fee Logger] parse error for", pending.url, e.message);
          }
        }
      );
      }, 150);
    });
  }
});

// Attach to any BMS tabs that are already open when the extension loads/reloads.
chrome.tabs.query({ url: "*://in.bookmyshow.com/*" }, (tabs) => {
  for (const tab of tabs) attachDebugger(tab.id);
});
