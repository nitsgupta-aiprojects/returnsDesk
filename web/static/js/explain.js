document.addEventListener("DOMContentLoaded", async () => {
  const res = await fetch("/api/trace/sample");
  const data = await res.json();
  const rows = data.decision_ledger
    .map((e) => `<div class="row"><dt>${e.step}</dt><dd>${e.detail}</dd></div>`)
    .join("");
  document.getElementById("sampleLedger").innerHTML = `
    <div class="slip-header"><span class="mono-tag">SAMPLE · ${data.order_id}</span>
      <span class="badge-eligible">${data.state_transition}</span></div>
    <dl class="ledger" style="margin:0;">${rows}</dl>`;
});