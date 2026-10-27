// thumpN Fee Logger - content script (isolated world).
//  1. When an event's details load (hook.js forwards /api/events/<id>), remember the event: name,
//     city, state, venue, organiser, dates.
//  2. When a "similar events" list loads, remember each listed event's TAGS and city (thumpN only
//     shows tags there).
//  3. When the payment summary is built (hook.js forwards PATCH /api/cart/billing), record the
//     ticket, the Booking Fees (+ the GST in them), the ticket tax and the total, joined with the
//     event above. Every event is recorded, whatever its tags or city.
// Observe-only: nothing here clicks, pays or changes anything.
(function () {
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

  const num = (o) => (o && o.amount != null ? Number(o.amount) : 0);

  // ---------------------------------------------------------------- event details
  function onDetails(msg) {
    const j = msg.json || {};
    const ev = j.event || {};
    const id = ev.external_id;
    if (!id) return;
    const loc = j.location || {};
    const venue = ev.venue || {};
    const shows = j.shows || [];
    const starts = shows.map((s) => s.start_time).filter(Boolean).sort();
    const ends = shows.map((s) => s.end_time).filter(Boolean).sort();
    const meta = {
      id: id,
      name: ev.name || "",
      city: loc.city_name || venue.city || "",
      state: loc.state_name || venue.state || "",
      venue: venue.name || "",
      organiser: (j.organiser || {}).name || "",
      eventType: ev.event_type || "",
      eventStart: starts[0] || "",
      eventEnd: ends[ends.length - 1] || "",
      eventUrl: ev.slug ? "https://thumpn.com/event/" + id.replace(/^evt-/, "") + "/" + ev.slug : "",
      seenAt: new Date().toISOString(),
    };
    withStorage((records, events) => {
      events[id] = Object.assign(events[id] || {}, meta);
      return { records, events };
    });
  }

  // ---------------------------------------------------------------- tags (similar events)
  function onSimilar(msg) {
    const list = (msg.json && msg.json.events) || [];
    if (!list.length) return;
    withStorage((records, events) => {
      for (const e of list) {
        const id = e.core_event_external_id;
        if (!id) continue;
        const cur = events[id] || { id: id };
        cur.tags = (e.tags || []).join(" | ");
        cur.tag = (e.tags || [])[0] || cur.tag || "";
        if (!cur.city) cur.city = e.city || "";
        if (!cur.name) cur.name = e.title || "";
        events[id] = cur;
      }
      return { records, events };
    });
  }

  // ---------------------------------------------------------------- payment summary
  function onBilling(msg) {
    const j = msg.json || {};
    const d = j.data;
    if (!j.success || !d || !d.price_breakdown) return;
    const pb = d.price_breakdown;
    const cf = pb.convenience_fee_breakdown || {};
    const items = d.items || [];
    if (!items.length || !cf.convenience_fee_inclusive) return;
    const first = items[0];
    const md = first.metadata || {};
    const id = d.event_external_id;
    withStorage((records, events) => {
      const meta = events[id] || { name: (d.metadata || {}).event_name || "" };
      const sub = num(pb.cost_total), fee = num(cf.convenience_fee_inclusive);
      const rec = {
        capturedAt: new Date().toISOString(),
        eventId: id,
        eventName: meta.name || (d.metadata || {}).event_name || "",
        city: meta.city || "", state: meta.state || "", venue: meta.venue || (md.venue || {}).name || "",
        organiser: meta.organiser || "", tag: meta.tag || "", tags: meta.tags || "", eventType: meta.eventType || "",
        showStart: (md.show || {}).start_time || "",
        ticketName: md.inventory_name || "", priceName: md.price_name || "",
        quantity: items.reduce((s, it) => s + (it.quantity || 1), 0),
        ticketPriceEach: items.length === 1 ? num(first.cost_price) : "",
        ticketSubtotal: sub, ticketTax: num(pb.tax_total),
        bookingFee: fee, bookingFeeBase: num(cf.convenience_fee), bookingFeeGst: num(cf.total_gst_on_convenience_fee),
        feePct: sub ? Math.round((10000 * fee) / sub) / 100 : "",
        discount: Math.max(0, Math.round((sub + num(pb.tax_total) + fee - (num(pb.order_total) || num(d.total_amount))) * 100) / 100),
        totalPayable: num(pb.order_total) || num(d.total_amount),
        cartId: d.cart_id || "",
        eventStart: meta.eventStart || "", eventEnd: meta.eventEnd || "",
        eventUrl: meta.eventUrl || (d.event_slug ? "https://thumpn.com/event/" + String(id).replace(/^evt-/, "") + "/" + d.event_slug : ""),
      };
      const key = [id, rec.showStart, rec.ticketName, rec.priceName, rec.quantity, rec.totalPayable].join("|");
      records[key] = rec;
      console.log("[thumpN Fee Logger] captured", rec);
      return { records, events };
    });
  }

  // ---------------------------------------------------------------- very expensive tickets
  // Above a price thumpN asks for a PAN before checkout can continue, so the billing step never
  // succeeds - but the cart already holds the full fee breakdown. Record it from there (only for
  // those carts; every other ticket is recorded from the billing step).
  function onCartAdd(msg) {
    const d = msg.json || {};
    if (!d.pan_verification_required || !d.price_breakdown) return;
    const pb = d.price_breakdown;
    const cf = pb.convenience_fee_breakdown || {};
    const items = d.items || [];
    if (!items.length || !cf.convenience_fee_inclusive) return;
    const first = items[0];
    const id = (d.event || {}).external_id;
    const val = (x) => (x && typeof x === "object" ? Number(x.amount) || 0 : Number(x) || 0);
    withStorage((records, events) => {
      const meta = events[id] || { name: (d.event || {}).name || "" };
      const sub = val(pb.cost_total), fee = val(cf.convenience_fee_inclusive);
      const rec = {
        capturedAt: new Date().toISOString(),
        eventId: id,
        eventName: meta.name || (d.event || {}).name || "",
        city: meta.city || "", state: meta.state || "", venue: meta.venue || ((d.event || {}).venue || {}).name || "",
        organiser: meta.organiser || "", tag: meta.tag || "", tags: meta.tags || "", eventType: meta.eventType || "",
        showStart: "",
        ticketName: first.inventory_name || "", priceName: first.price_name || "",
        quantity: items.reduce((s, it) => s + (it.quantity || 1), 0),
        ticketPriceEach: first.price != null ? Number(first.price) : "",
        ticketSubtotal: sub, ticketTax: val(pb.tax_total),
        bookingFee: fee, bookingFeeBase: val(cf.convenience_fee), bookingFeeGst: val(cf.total_gst_on_convenience_fee),
        feePct: sub ? Math.round((10000 * fee) / (sub + val(pb.tax_total))) / 100 : "",
        discount: Math.max(0, Math.round((sub + val(pb.tax_total) + fee - (val(pb.order_total) || val(d.total_amount))) * 100) / 100),
        totalPayable: val(pb.order_total) || val(d.total_amount),
        cartId: d.cart_id || d.id || "",
        eventStart: meta.eventStart || "", eventEnd: meta.eventEnd || "",
        eventUrl: meta.eventUrl || "",
        note: "fee read from the cart: checkout asks for a PAN at this price",
      };
      records[[id, "", rec.ticketName, rec.priceName, rec.quantity, rec.totalPayable].join("|")] = rec;
      console.log("[thumpN Fee Logger] captured (cart, PAN needed)", rec);
      return { records, events };
    });
  }

  window.addEventListener("message", (ev) => {
    if (ev.source !== window || !ev.data || !ev.data.__thumpnFeeLogger) return;
    if (ev.data.kind === "cartadd") onCartAdd(ev.data);
    else if (ev.data.kind === "details") onDetails(ev.data);
    else if (ev.data.kind === "similar") onSimilar(ev.data);
    else if (ev.data.kind === "billing") onBilling(ev.data);
  });
})();
