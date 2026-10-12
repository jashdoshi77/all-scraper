// Swiggy Scenes Fee Logger - content script (isolated world).
//  1. On an event page (/scenes/<category>/<slug>/<city>/<id>) remember the
//     event's details (name, venue, date, "from" price, and whether it carries
//     the party-nightlife-music tag) from the page's server-rendered data.
//  2. When the checkout page loads its bill (hook.js forwards the response),
//     record the ticket price, the Booking (convenience) fee, the GST on it
//     and the total, joined with the event details above.
// Observe-only: nothing here clicks, pays or changes anything.
(function () {
  const TAG_RE = /Party_Nightlife_Music/i;

  // ---- serialise storage read-modify-write so concurrent captures can't clobber each other
  let queue = Promise.resolve();
  function withStorage(fn) {
    queue = queue.then(
      () =>
        new Promise((resolve) => {
          chrome.storage.local.get({ records: {}, events: {} }, (data) => {
            const out = fn(data.records || {}, data.events || {});
            chrome.storage.local.set(out, resolve);
          });
        })
    ).catch(() => {});
    return queue;
  }

  function g(o, ...path) {
    for (const p of path) {
      if (o == null) return undefined;
      o = o[p];
    }
    return o;
  }

  // ---------------------------------------------------------------- event details
  function parseEventPage() {
    const m = location.pathname.match(/^\/scenes\/([^/]+)\/([^/]+)\/([^/]+)\/(\d+)\/?$/);
    if (!m) return null;
    const el = document.getElementById("__NEXT_DATA__");
    if (!el) return null;
    let nd;
    try {
      nd = JSON.parse(el.textContent);
    } catch (e) {
      return null;
    }
    // After client-side navigation the SSR blob can belong to a previous page.
    if (String(g(nd, "query", "event-id")) !== m[4]) return null;
    const success = g(nd, "props", "pageProps", "widgetResponse", "success");
    if (!success) return null;
    const seo = success.seo_metadata || {};
    const keywords = seo.keywords || "";
    const tagList = [];
    for (const k of keywords.split(",")) {
      const t = k.trim();
      if (t && !tagList.includes(t)) tagList.push(t);
    }
    const meta = {
      event_id: m[4],
      category: m[1],
      city: m[3],
      name: seo.name || "",
      // "Party_Nightlife_Music_CoC" in the page keywords is the party-nightlife-music tag
      tag_match: TAG_RE.test(keywords),
      tags: tagList.join(" | "),
      event_url: location.origin + location.pathname,
    };
    for (const card of success.cards || []) {
      const inner = g(card, "card", "card") || {};
      const type = String(inner["@type"] || "").split(".").pop();
      if (type === "EntityInfoWithMasthead") {
        const loc = g(inner, "info", "locationInfo") || {};
        meta.venue = g(loc, "text", "info") || g(inner, "info", "entityAttributes", "eventEntityAttributes", "restaurantName") || "";
        meta.area = g(loc, "subtext", "info") || "";
        meta.address = loc.formattedAddress || "";
        meta.date_text = g(inner, "info", "timingsInfo", "message") || "";
      } else if (type === "CtaList") {
        meta.from_price = g(inner, "text", "subtitle") || "";
      }
    }
    return meta;
  }

  let lastUrl = "";
  function tryCaptureEvent() {
    if (location.href === lastUrl && lastUrl) return;
    const meta = parseEventPage();
    if (!meta) return;
    lastUrl = location.href;
    meta.seen_at = new Date().toISOString();
    withStorage((records, events) => {
      events[meta.event_id] = Object.assign(events[meta.event_id] || {}, meta);
      return { records, events };
    });
  }

  document.addEventListener("DOMContentLoaded", tryCaptureEvent);
  setInterval(tryCaptureEvent, 1500); // client-side route changes don't reload the page

  // ---------------------------------------------------------------- cart / bill
  function buildRecord(cart, meta) {
    const d = cart && cart.data;
    if (!d || !d.bill || !d.bill.dineoutPricingInfo) return null;
    const pricing = d.bill.dineoutPricingInfo;
    const charges = d.bill.charges || [];
    const feeLine = charges.find((c) => c.type === "convenienceFee") || {};
    const items = d.items || [];
    const agg = d.aggregatedItemsInfo || {};
    const store = (d.storesInfo || [])[0] || {};
    const first = items[0] || {};
    const attrs = first.ticketAttributes || {};

    const eventId = String(agg.eventId || meta.event_id || "");
    const ticketNames = items.map((it) =>
      String(g(it, "ticketAttributes", "variantTitle") || it.savingsLine || "").replace(/\s*x\s*\d+\s*$/i, "")
    );
    const quantity = items.reduce((s, it) => s + (it.quantity || 0), 0) || 1;
    const ticketTotal = pricing.totalBillExcludingExtras;
    const fee = pricing.totalFee != null ? pricing.totalFee : feeLine.value;
    const gst = g(feeLine, "taxes", "value");

    return {
      capturedAt: new Date().toISOString(),
      eventId: eventId,
      eventName: meta.name || agg.ticketTitle || "",
      category: meta.category || "",
      city: meta.city || String(store.cityName || "").toLowerCase(),
      venue: meta.venue || store.name || "",
      area: meta.area || store.displayAreaName || store.locality || "",
      eventDate: agg.dateDisplayTitle || first.bookingDate || "",
      eventTime: agg.timeDisplayTitle || first.bookingSlotTime || "",
      tag: "party-nightlife-music",
      tags: meta.tags || "",
      ticketName: ticketNames.join(" + "),
      quantity: quantity,
      ticketPriceEach: items.length === 1 ? attrs.basePrice : "",
      ticketTotal: ticketTotal,
      bookingFee: fee,
      gstOnFee: gst === undefined ? "" : gst,
      totalToPay: pricing.billToPay,
      feePct: ticketTotal && fee != null ? Math.round((10000 * fee) / ticketTotal) / 100 : "",
      eventUrl: meta.event_url || "",
    };
  }

  window.addEventListener("message", (ev) => {
    if (ev.source !== window || !ev.data || !ev.data.__swiggyFeeLogger || ev.data.kind !== "cart") return;
    const cart = ev.data.json;
    const eventId = String(g(cart, "data", "aggregatedItemsInfo", "eventId") || "");
    withStorage((records, events) => {
      const meta = events[eventId];
      // Only events tagged party-nightlife-music are collected. If we haven't
      // seen this event's page (so its tags are unknown), don't guess - skip.
      if (!meta || meta.tag_match !== true) {
        console.log("[Swiggy Fee Logger] ignored - event not (known to be) tagged party-nightlife-music", eventId);
        return { records, events };
      }
      const rec = buildRecord(cart, meta);
      if (!rec) return { records, events };
      const key = [rec.eventId, rec.ticketName, rec.quantity, rec.totalToPay].join("|");
      records[key] = rec;
      console.log("[Swiggy Fee Logger] captured", rec);
      return { records, events };
    });
  });
})();
