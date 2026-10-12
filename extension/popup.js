const COLUMNS = [
  "capturedAt",
  "eventName",
  "listing",
  "eventTag",
  "city",
  "venueCity",
  "venueName",
  "showDateTime",
  "selectedSeats",
  "ticketCategory",
  "ticketsTotal",
  "bookingFee",
  "orderTotal",
  "pageUrl",
];

function csvEscape(value) {
  const s = String(value ?? "");
  if (/[",\n]/.test(s)) {
    return '"' + s.replace(/"/g, '""') + '"';
  }
  return s;
}

function toCSV(records) {
  const lines = [COLUMNS.join(",")];
  for (const r of records) {
    lines.push(COLUMNS.map((c) => csvEscape(r[c])).join(","));
  }
  return lines.join("\n");
}

function render(records) {
  document.getElementById("count").textContent = `${records.length} record(s) captured`;
  const rows = document.getElementById("rows");
  rows.innerHTML = "";
  for (const r of records) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${r.eventName || ""}</td><td>${r.listing || ""}</td><td>${r.eventTag || ""}</td><td>${r.city || ""}</td><td>${r.venueCity || ""}</td><td>${r.selectedSeats || ""}</td><td>${r.ticketCategory || ""}</td><td>${r.ticketsTotal || ""}</td><td>${r.bookingFee || ""}</td><td>${r.orderTotal || ""}</td>`;
    rows.appendChild(tr);
  }
}

function load() {
  chrome.storage.local.get({ records: {} }, (data) => {
    const records = Object.values(data.records || {}).sort((a, b) =>
      (a.capturedAt || "").localeCompare(b.capturedAt || "")
    );
    render(records);

    document.getElementById("export").onclick = () => {
      const csv = toCSV(records);
      const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `bms_convenience_fees_${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    };

    document.getElementById("clear").onclick = () => {
      if (confirm("Clear all captured records?")) {
        chrome.storage.local.set({ records: {} }, load);
      }
    };
  });
}

load();
