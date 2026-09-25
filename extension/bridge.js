// Runs in the isolated world (has access to chrome.* APIs). Listens for
// records emitted by capture.js (running in the page's MAIN world) and
// persists them to chrome.storage.local, deduped by transaction.
(function () {
  function keyFor(record) {
    return (
      record.transactionId ||
      record.bookingId ||
      [record.eventCode, record.venueCode, record.showDateTime, record.selectedSeats, record.quantity].join("|")
    );
  }

  window.addEventListener("bms-fee-captured", (e) => {
    let record;
    try {
      record = JSON.parse(e.detail);
    } catch (err) {
      console.log("[BMS Fee Logger] bridge: failed to parse detail", e.detail, err);
      return;
    }
    if (!record) return;
    console.log("[BMS Fee Logger] bridge: storing record", record);
    chrome.storage.local.get({ records: {} }, (data) => {
      const records = data.records || {};
      records[keyFor(record)] = record;
      chrome.storage.local.set({ records }, () => {
        console.log("[BMS Fee Logger] bridge: stored. total =", Object.keys(records).length);
      });
    });
  });
})();
