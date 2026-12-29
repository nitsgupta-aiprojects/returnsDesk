document.addEventListener("DOMContentLoaded", async () => {
  const res = await fetch("/api/meta/adlc");
  const data = await res.json();

  document.getElementById("adlcScorecard").innerHTML = data.scorecard
    .map(([label, value]) => `<div class="row"><dt>${label}</dt><dd><strong>${value}</strong></dd></div>`)
    .join("");

  document.getElementById("adlcStages").innerHTML = data.stages
    .map(
      (s) => `
      <details class="accordion-card" open>
        <summary><code class="mono-tag">${s.stage}</code> ${s.title}</summary>
        <div class="accordion-body">
          <p>${s.summary}</p>
          <ul>${s.delivered.map((item) => `<li>${item}</li>`).join("")}</ul>
          <p class="adlc-outcome"><strong>Outcome:</strong> ${s.outcome}</p>
        </div>
      </details>`
    )
    .join("");
});