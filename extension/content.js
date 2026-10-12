// Watches the rendered page (not network calls) for the convenience-fee
// breakdown that BMS shows on the order-summary/payment screen, and logs it
// whenever it appears. This is deliberately simple and robust: no debugger
// permission, no dependency on exactly how/when BMS's backend populates its
// API responses - if the fee is visible on screen, we capture it.
(function () {
  let lastSignature = null;
  let debounceTimer = null;

  function getLeafTexts() {
    const leaves = [];
    const all = document.querySelectorAll("body *");
    for (const el of all) {
      if (el.children.length > 0) continue;
      const text = (el.textContent || "").trim();
      if (!text || text.length > 120) continue;
      leaves.push(text);
    }
    return leaves;
  }

  function findValueAfterLabel(leaves, labelMatchers, maxLookahead = 4) {
    for (let i = 0; i < leaves.length; i++) {
      if (labelMatchers.some((m) => m.test(leaves[i]))) {
        for (let j = i; j < Math.min(i + maxLookahead, leaves.length); j++) {
          const m = leaves[j].match(/₹\s?[\d,]+(\.\d{1,2})?/);
          if (m) return m[0].replace(/\s/g, "");
        }
      }
    }
    return "";
  }

  function extractFromDom() {
    const leaves = getLeafTexts();

    const ticketsTotal = findValueAfterLabel(leaves, [/ticket\(s\)\s*price/i]);
    const bookingFee = findValueAfterLabel(leaves, [/convenience\s*fee/i]);
    const orderTotal = findValueAfterLabel(leaves, [/order\s*total/i, /amount\s*payable/i]);

    // Require at least the ticket price + fee to be visible before treating
    // this as a real capture (avoids logging blank/loading states).
    if (!ticketsTotal || !bookingFee) return null;

    // Venue/date/time line looks like:
    // "Cinepolis: Nexus Seawoods, Nerul, Navi Mumbai (AUDI 08) | Wed, 23 Sep, 2026 | 02:00 PM"
    let venueLine = "";
    let movieName = "";
    for (let i = 0; i < leaves.length; i++) {
      const t = leaves[i];
      if ((t.match(/\|/g) || []).length >= 2 && /\d{1,2}:\d{2}\s?(AM|PM)/i.test(t)) {
        venueLine = t;
        if (i > 0) movieName = leaves[i - 1];
        break;
      }
    }

    // Seat category line, e.g. "PREMIUM - H8, H9"
    let selectedSeats = "";
    for (const t of leaves) {
      if (/^[A-Z][A-Z\s]*-\s*[A-Z0-9,\s]+$/.test(t) && t.length < 60) {
        selectedSeats = t;
        break;
      }
    }

    const [venuePart, datePart, timePart] = venueLine.split("|").map((s) => (s || "").trim());

    return {
      capturedAt: new Date().toISOString(),
      pageUrl: location.href,
      eventName: movieName,
      venueName: venuePart || "",
      // Venue lines look like "21 Shots - Skybar & Brewery: Gurugram" - the
      // text after the last colon is the real city of the venue.
      venueCity: (venuePart && venuePart.includes(":")) ? venuePart.split(":").pop().trim() : "",
      showDateTime: [datePart, timePart].filter(Boolean).join(" "),
      selectedSeats,
      // Set by automate_events.py via page.evaluate right after it clicks a
      // ticket category's "Add" button. Stored as a <html> data-attribute
      // (not a window global) because content scripts run in an isolated
      // JS world with their own `window` - only the DOM is shared with the
      // page's main world where Playwright's page.evaluate() runs. Survives
      // BMS's client-side (SPA) route changes through Ticket -> Review ->
      // order-summary, so it lets us dedupe/label records by the actual
      // category chosen instead of guessing from ticketsTotal (which can be
      // identical across two categories, e.g. "Single Pass" vs "Early Pass"
      // at the same price).
      ticketCategory: document.documentElement.dataset.bmsCategoryHint || "",
      // Same mechanism as ticketCategory: which city's BMS Navratri listing
      // page automate_events.py discovered this event from.
      city: document.documentElement.dataset.bmsCityHint || "",
      // Which listing (club-gigs / music-shows / navratri) the event was found through.
      listing: document.documentElement.dataset.bmsListingHint || "",
      // Event type label from the listing feed (Club Gigs / Concerts / Music Festivals / Open Mic...).
      eventTag: document.documentElement.dataset.bmsTagHint || "",
      ticketsTotal,
      bookingFee,
      orderTotal,
    };
  }

  function keyFor(record) {
    return [
      record.eventName,
      record.venueName,
      record.showDateTime,
      record.selectedSeats,
      record.ticketCategory,
      record.ticketsTotal,
      record.orderTotal,
    ].join("|");
  }

  function tryCapture() {
    const record = extractFromDom();
    if (!record) return;
    const signature = JSON.stringify(record);
    if (signature === lastSignature) return;
    lastSignature = signature;

    console.log("[BMS Fee Logger] captured record", record);
    chrome.storage.local.get({ records: {} }, (data) => {
      const records = data.records || {};
      records[keyFor(record)] = record;
      chrome.storage.local.set({ records });
    });
  }

  const observer = new MutationObserver(() => {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(tryCapture, 800);
  });
  observer.observe(document.body, { childList: true, subtree: true, characterData: true });

  setTimeout(tryCapture, 1500);
})();
