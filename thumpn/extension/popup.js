const COLUMNS = [
  "capturedAt", "eventId", "eventName", "city", "state", "venue", "organiser", "tag", "tags", "eventType", "showStart",
  "ticketName", "priceName", "quantity", "ticketPriceEach", "ticketSubtotal", "ticketTax", "bookingFee", "bookingFeeBase",
  "bookingFeeGst", "feePct", "discount", "totalPayable", "cartId", "eventStart", "eventEnd", "eventUrl", "note",
];

function csvEscape(value) {
  const s = String(value ?? "");
  return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

function toCSV(records) {
  const lines = [COLUMNS.join(",")];
  for (const r of records) lines.push(COLUMNS.map((c) => csvEscape(r[c])).join(","));
  return lines.join("\n");
}

function esc(v) {
  return String(v ?? "").replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
}

function render(records) {
  document.getElementById("count").textContent = `${records.length} record(s) captured`;
  const rows = document.getElementById("rows");
  rows.innerHTML = "";
  for (const r of records) {
    const tr = document.createElement("tr");
    tr.innerHTML =
      `<td>${esc(r.eventName)}</td><td>${esc(r.city)}</td><td>${esc(r.tag)}</td><td>${esc(r.ticketName)}</td>` +
      `<td>${esc(r.ticketSubtotal)}</td><td>${esc(r.bookingFee)}</td><td>${esc(r.bookingFeeGst)}</td>` +
      `<td>${esc(r.totalPayable)}</td><td>${esc(r.feePct)}</td>`;
    rows.appendChild(tr);
  }
}

function load() {
  chrome.storage.local.get({ records: {} }, (data) => {
    const records = Object.values(data.records || {}).sort((a, b) => (a.capturedAt || "").localeCompare(b.capturedAt || ""));
    render(records);

    document.getElementById("export").onclick = () => {
      const blob = new Blob(["﻿" + toCSV(records)], { type: "text/csv;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `thumpn_fees_${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    };

    document.getElementById("clear").onclick = () => {
      if (confirm("Clear all captured records?")) chrome.storage.local.set({ records: {} }, load);
    };
  });
}

load();
