// Skillbox Fee Logger - content script (isolated world).
//  1. When an event's details load (hook.js forwards event-details), remember the
//     event: name, venue, dates, city, its main tag and genre sub-tags, and
//     whether it is one we collect (music / nightlife / concert / club-gig /
//     Navratri tag, in Delhi / Mumbai / Bengaluru / Hyderabad / Goa, up to 31 Dec 2026).
//  2. When checkout is opened (hook.js forwards event-book), record the ticket,
//     the Handling Fee (+ the GST on it) and the total, joined with that event.
// Observe-only: nothing here clicks, pays or changes anything. The rules below
// mirror skillbox_events.py, so the extension and the Python scraper agree.
(function () {
  const MAIN_TAGS = new Set([
    "club gigs - music", "club gigs music", "music concerts", "music festivals", "open air music festivals",
    "music event", "music events", "live music event", "live concert", "open mic event", "culture and music",
    "dance & music", "cafe gigs", "concert", "open air concert", "open air gig", "edm fest", "dj/producer",
    "musician/band", "party", "party or social gathering", "night", "lounge & chill evenings",
    "open air pool party", "boat party", "bar crawl", "coffee rave - music", "jamming", "interactive music show",
    "home concerts", "multi genre", "classical music", "album listening session", "album launch events",
    "musical poetry show", "live event", "navratri celebrations", "navratri celebration",
  ]);
  const SUB_RE = /\b(music|dj|techno|edm|trance|psytrance|rock|metal|jazz|blues|concert|gig|gigs|hip[- ]?hop|rap|club show|club sow|live band|nightlife|rave|open mic|sufi|qawwali|garba|dandiya|navratri|house|disco|halloween party|party|karaoke|singing)\b/i;
  const SUB_EXCLUDE = /pop culture|music video|music workshop|storytelling|poetry/i;
  const CITY_LABELS = {
    "new delhi": "Delhi", "delhi": "Delhi", "delhi ncr": null,
    "mumbai": "Mumbai",
    "bengaluru": "Bengaluru", "bangalore": "Bengaluru", "bangalore city": null,
    "hyderabad": "Hyderabad",
    "goa": "Goa", "north goa": "Goa", "south goa": "Goa",
    "gurugram": "Gurugram", "gurgaon": "Gurugram", "noida": "Noida", "greater noida": "Noida", "faridabad": "Faridabad",
  };
  const NCR_WANTED = [["Gurugram", /gurugram|gurgaon/i], ["Noida", /noida/i], ["Faridabad", /faridabad/i]];
  // Skillbox labels some Goa events by town ("Anjuna") instead of "Goa"
  ["anjuna", "vagator", "chapora", "calangute", "candolim", "baga", "arpora", "assagao", "morjim", "ashwem",
   "mandrem", "arambol", "panjim", "panaji", "mapusa", "margao", "palolem", "colva", "benaulim", "siolim",
   "saligao", "porvorim", "vasco", "utorda", "cavelossim"].forEach((t) => { CITY_LABELS[t] = "Goa"; });
  const OTHER_NCR = /ghaziabad|sonipat/i; // NCR cities that are NOT wanted
  const OTHER_CITY = {
    Delhi: /mumbai|bengaluru|bangalore|hyderabad|\bgoa\b|pune|chennai|kolkata/i,
    Bengaluru: /mumbai|delhi|hyderabad|\bgoa\b|pune|chennai|kolkata/i,
  };
  const DATE_END = new Date("2026-12-31T23:59:59");

  // ---- serialise storage read-modify-write so concurrent captures can't clobber each other
  let queue = Promise.resolve();
  function withStorage(fn) {
    queue = queue
      .then(
        () =>
          new Promise((resolve) => {
            chrome.storage.local.get({ records: {}, events: {} }, (data) => {
              const out = fn(data.records || {}, data.events || {});
              chrome.storage.local.set(out, resolve);
            });
          })
      )
      .catch(() => {});
    return queue;
  }

  function decideCity(label, d, title) {
    const key = String(label || "").trim().toLowerCase();
    if (!(key in CITY_LABELS)) return { city: null, basis: "label " + label + " is not one of the five cities" };
    const city = CITY_LABELS[key];
    if (city) return { city, basis: "label " + label };
    const amb = key === "delhi ncr" ? "Delhi" : "Bengaluru";
    const text = [d.venue_address, d.venue_name, d.state_ldjson, title].filter(Boolean).join(" ");
    if (amb === "Delhi") {
      for (const [c, rx] of NCR_WANTED) if (rx.test(text)) return { city: c, basis: "label Delhi NCR; address is in " + c };
      if (OTHER_NCR.test(text)) return { city: null, basis: "address is in an unwanted NCR city" };
    }
    if (OTHER_CITY[amb].test(text)) return { city: null, basis: "address names another city" };
    return { city: amb, basis: "label " + label + (d.venue_address ? "; address checked" : "; venue TBA") };
  }

  function tagInfo(main, subs) {
    if (MAIN_TAGS.has(String(main || "").trim().toLowerCase())) return { ok: true, via: "main:" + main };
    for (const s of subs) if (SUB_RE.test(s) && !SUB_EXCLUDE.test(s)) return { ok: true, via: "sub:" + s };
    return { ok: false, via: "" };
  }

  function parseDt(s) {
    const m = String(s || "").match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
    return m ? new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]) : null;
  }

  // The event's slug is also in the page address: /events/ticket/<slug>, /booking/<slug>, /events/<slug>
  function slugFromPath() {
    const m = location.pathname.match(/^\/(?:events\/ticket|booking|events)\/([^/]+)\/?$/);
    return m ? m[1] : "";
  }

  // ---------------------------------------------------------------- event details
  function onDetails(msg) {
    const d = (msg.json && msg.json.data) || {};
    const slug = (msg.req && msg.req.slug) || d.slug || slugFromPath();
    if (!slug) return;
    const subs = (d.subcategories || []).map((s) => s && s.name).filter(Boolean);
    const main = d.category_name || "";
    const tag = tagInfo(main, subs);
    const cityInfo = decideCity(d.city_name, d, d.event_name || d.event_display_name || "");
    const start = parseDt(d.date_from), end = parseDt(d.date_to);
    const inWindow = !(start && start > DATE_END) && !(end && end < new Date());
    const meta = {
      slug: slug,
      name: d.event_name || d.event_display_name || d.title || "",
      city: cityInfo.city || "",
      cityLabel: d.city_name || "",
      tag: main,
      tags: [main].concat(subs).filter(Boolean).join(" | "),
      tagVia: tag.via,
      venue: d.venue_name || "",
      address: d.venue_address || "",
      eventStart: d.date_from || "",
      eventEnd: d.date_to || "",
      feeSettingPct: d.ih_fees != null ? d.ih_fees : "",
      collect: !!(tag.ok && cityInfo.city && inWindow),
      eventUrl: "https://www.skillboxes.com/events/" + slug,
      seenAt: new Date().toISOString(),
    };
    withStorage((records, events) => {
      events[slug] = Object.assign(events[slug] || {}, meta);
      return { records, events };
    });
  }

  // ---------------------------------------------------------------- checkout
  function onBook(msg) {
    const j = msg.json || {};
    const d = j.data || {};
    const slug = d.slug || (msg.req && msg.req.slug) || slugFromPath();
    if (!j.success || !slug || d.sub_total == null) return;
    withStorage((records, events) => {
      const meta = events[slug];
      // Only collect events known to carry a wanted tag, in a wanted city. If the
      // event's details were not seen (its tags are unknown), don't guess - skip.
      if (!meta || meta.collect !== true) {
        console.log("[Skillbox Fee Logger] ignored - event not (known to be) a wanted tag/city:", slug);
        return { records, events };
      }
      const tickets = d.tickets || [];
      const first = tickets[0] || {};
      const qty = tickets.reduce((s, t) => s + (t.quantity || 0), 0) || (msg.req && msg.req.tickets && msg.req.tickets[0] && msg.req.tickets[0].quantity) || 1;
      const fee = d.totalIH != null ? d.totalIH : 0;
      // Some events add GST on the ticket itself: sub_total = listed price + that GST.
      const ticketGst = d.total_gst_amt || 0;
      const sub = d.sub_total - ticketGst;
      const rec = {
        capturedAt: new Date().toISOString(),
        eventName: meta.name,
        city: meta.city, cityLabel: meta.cityLabel,
        tag: meta.tag, tags: meta.tags, tagVia: meta.tagVia,
        venue: meta.venue, address: meta.address,
        eventStart: meta.eventStart, eventEnd: meta.eventEnd,
        ticketName: tickets.map((t) => t.ticket_name).join(" + "),
        quantity: qty,
        ticketPriceEach: tickets.length === 1 ? first.ticket_price : "",
        ticketTotal: sub,
        ticketGst: ticketGst,
        handlingFee: fee,
        handlingFeeBase: d.baseIH != null ? d.baseIH : "",
        handlingFeeGst: d.taxIH != null ? d.taxIH : "",
        totalPayable: d.pay_amount,
        feePct: sub ? Math.round((10000 * fee) / sub) / 100 : "",
        feeSettingPct: meta.feeSettingPct,
        orderNo: d.order_no || "",
        eventUrl: meta.eventUrl,
        slug: slug,
      };
      const key = [slug, rec.ticketName, rec.quantity, rec.totalPayable].join("|");
      records[key] = rec;
      console.log("[Skillbox Fee Logger] captured", rec);
      return { records, events };
    });
  }

  window.addEventListener("message", (ev) => {
    if (ev.source !== window || !ev.data || !ev.data.__skillboxFeeLogger) return;
    if (ev.data.kind === "details") onDetails(ev.data);
    else if (ev.data.kind === "book") onBook(ev.data);
  });
})();
