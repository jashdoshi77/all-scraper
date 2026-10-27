// SortMyScene Fee Logger - content script (isolated world).
//  1. When an event's details load (hook.js forwards eventId-v2), remember the event:
//     name, venue, dates, city, the organiser's tags, and whether it is one we collect
//     (music / nightlife tag, in one of the 8 cities, not over, starting by 31 Dec 2026).
//  2. When the Payment step is opened (hook.js forwards generate-order), record the
//     ticket, the Booking Fees (+ the GST in them) and the total, joined with that event.
// Observe-only: nothing here clicks, pays or changes anything. The rules below mirror
// sortmyscene_events.py, so the extension and the Python scraper agree.
(function () {
  const STRONG = /\b(bollywood|bollytech|commercial|live music|live gigs|hip[- ]?hop|rap|techno|electronic|house|edm|psychedelic|psy|psytrance|darkpsy|psycore|trance|rave|raves|disco|afro|afrobeat|progressive|punjabi|hollywood|indie|rock|metal|jazz|dj|djnight|dj night|nightlife|party|club|concert|music|jam|jamming|jammimg|karaoke|karoke|open mic|dancehall|reggae|latin|salsa|bachata|kizomba|dubstep|dnb|d&b|jungle|breaks|minimal|hi-tech|hardgroove|hypnotic|sufi|retro|bar crawl|pub|rnb|batida|kuduro|gqom|soca|baithak|folk music|global sounds?|rooftop parties|pool parties|house parties|beach party|regional night|girls night|girls.? night out|live dhol|singing|melodic bollywood|tollywood|k-pop|pop)\b/i;
  const MEDIUM = /\b(garba|dandiya|dhandiya|dandia|navratri|navaratri|navrtri|halloween|festival|music festivals|dance)\b/i;
  const NOT_NIGHTLIFE = /workshop|worksshops|yoga|wellness|pilates|meditation|breathing|sound healing|healing|fitness|sports|football|cricket|badminton|running|turf|trek|camp|kayak|watersport|exhibi|flea|painting|pottery|craft|\bdiy\b|storytelling|reading|book|literary|networking|founder|startup|entrepreneur|screening|comedy|theatre|drama|magic show|kids|children|family|parent|retreat|guided tour|walking tour|day tours|hobbies|games|pet event|garba masterclass|garba choreography|garba dance lessons|pro garba moves|fashion|shopping|diwali market|pop[- ]?up/i;
  const OVERRIDE = /techno|house|edm|hip hop|live music|bollywood|commercial|rave|dj/i;
  const CITY_LABELS = {
    "mumbai": "Mumbai", "delhi": "Delhi", "new delhi": "Delhi", "bengaluru": "Bengaluru", "bangalore": "Bengaluru",
    "hyderabad": "Hyderabad", "goa": "Goa", "gurgaon": "Gurugram", "gurugram": "Gurugram", "noida": "Noida", "faridabad": "Faridabad",
  };
  ["anjuna", "vagator", "calangute", "candolim", "baga", "panjim", "panaji", "mapusa", "margao", "arpora", "assagao", "morjim",
   "ashwem", "arambol", "chapora", "north goa", "south goa", "juna"].forEach((t) => { CITY_LABELS[t] = "Goa"; });
  const DATE_END = new Date("2026-12-31T23:59:59+05:30");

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

  function classify(tags) {
    const strong = tags.filter((t) => STRONG.test(t) && !/pop[- ]?up/i.test(t));
    const medium = tags.filter((t) => MEDIUM.test(t));
    const blockers = tags.filter((t) => NOT_NIGHTLIFE.test(t));
    if (strong.length && !(blockers.length && !strong.some((t) => OVERRIDE.test(t)))) return { ok: true, via: "tag:" + strong[0] };
    if (medium.length && !blockers.length) return { ok: true, via: "tag:" + medium[0] };
    return { ok: false, via: "" };
  }

  function toDate(v) {
    if (v == null || v === "") return null;
    const d = typeof v === "number" || /^\d+$/.test(String(v)) ? new Date(Number(v)) : new Date(v);
    return isNaN(d) ? null : d;
  }

  // ---------------------------------------------------------------- event details
  function onDetails(msg) {
    const d = msg.json || {};
    const id = d._id;
    if (!id) return;
    const tags = (d.event_category || []).map((x) => String(x).trim()).filter(Boolean);
    const cls = classify(tags);
    const city = CITY_LABELS[String(d.location || "").trim().toLowerCase()] || "";
    const start = toDate(d.rawStartTime), end = toDate(d.rawEndTime);
    const inWindow = !(start && start > DATE_END) && !(end && end < new Date());
    const meta = {
      id: id,
      name: d.event_name || "",
      city: city,
      cityLabel: d.location || "",
      venue: d.club || "",
      tag: tags[0] || "",
      tags: tags.join(" | "),
      tagVia: cls.via,
      eventStart: start ? start.toISOString() : "",
      eventEnd: end ? end.toISOString() : "",
      feeSettingPct: d.fees != null ? Math.round(Number(d.fees) * 10000) / 100 : "",
      collect: !!(cls.ok && city && inWindow),
      eventUrl: d.event_url ? "https://www.sortmyscene.com/event/" + d.event_url : "",
      seenAt: new Date().toISOString(),
    };
    withStorage((records, events) => {
      events[id] = Object.assign(events[id] || {}, meta);
      return { records, events };
    });
  }

  // ---------------------------------------------------------------- Payment step
  function onOrder(msg) {
    const j = msg.json || {};
    const req = msg.req || {};
    const id = req.eventID;
    if (!id || j.totalConv == null) return;
    withStorage((records, events) => {
      const meta = events[id];
      // Only collect events known to carry a wanted tag, in a wanted city. If the
      // event's details were not seen (its tags are unknown), don't guess - skip.
      if (!meta || meta.collect !== true) {
        console.log("[SortMyScene Fee Logger] ignored - event not (known to be) a wanted tag/city:", id);
        return { records, events };
      }
      const sel = req.selectedTickets || [];
      const first = sel[0] || {};
      const sales = Number(j.sales) || 0, fee = Number(j.totalConv) || 0, base = Number(j.base) || 0;
      const rec = {
        capturedAt: new Date().toISOString(),
        eventName: meta.name, city: meta.city, cityLabel: meta.cityLabel,
        tag: meta.tag, tags: meta.tags, tagVia: meta.tagVia,
        venue: meta.venue, eventStart: meta.eventStart, eventEnd: meta.eventEnd,
        ticketName: sel.map((t) => t.name).join(" + "),
        ticketType: sel.length === 1 ? first.ticketType : "",
        quantity: sel.reduce((s, t) => s + (t.qty || 0), 0) || 1,
        ticketPriceEach: sel.length === 1 ? first.price : "",
        ticketTotal: sales,
        bookingFee: fee,
        bookingFeeBase: base,
        bookingFeeGst: Math.round((fee - base) * 100) / 100,
        discount: Math.max(0, Math.round((sales + fee - (Number(j.amount) || 0)) * 100) / 100),
        totalPayable: j.amount,
        feePct: sales ? Math.round((10000 * fee) / sales) / 100 : "",
        feeSettingPct: meta.feeSettingPct,
        orderId: j.orderID || "",
        eventUrl: meta.eventUrl,
      };
      const key = [id, rec.ticketName, rec.quantity, rec.totalPayable].join("|");
      records[key] = rec;
      console.log("[SortMyScene Fee Logger] captured", rec);
      return { records, events };
    });
  }

  window.addEventListener("message", (ev) => {
    if (ev.source !== window || !ev.data || !ev.data.__smsFeeLogger) return;
    if (ev.data.kind === "details") onDetails(ev.data);
    else if (ev.data.kind === "order") onOrder(ev.data);
  });
})();
