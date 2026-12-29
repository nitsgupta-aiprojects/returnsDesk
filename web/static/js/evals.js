document.addEventListener("DOMContentLoaded", async () => {
  const caseRes = await fetch("/api/evals/cases");
  if (!caseRes.ok) {
    document.getElementById("caseList").innerHTML =
      '<p class="diagram-caption">The case list could not be loaded. Please refresh.</p>';
    return;
  }
  const payload = await caseRes.json();
  const rub = payload.rubric;
  document.getElementById("rubricExplainer").innerHTML = `
    <p>${rub.body}</p>
    <dl class="ledger">${rub.dimensions.map(([t, d]) => `<div class="row"><dt>${t}</dt><dd>${d}</dd></div>`).join("")}</dl>`;

  document.getElementById("caseList").innerHTML = payload.cases
    .map((c) => {
      const smoke = c.smoke_subset ? ' <span class="badge-eligible">smoke</span>' : "";
      const result = c.passed ? "PASS" : "FAIL";
      return `<details class="accordion-card case-card">
        <summary><code class="mono-tag">${c.id}</code> ${c.title}${smoke} · <strong>${result}</strong> · rubric ${c.rubric_avg ?? "—"}</summary>
        <div class="accordion-body">
          <p>${c.plain_description}</p>
          <p class="kicker">Category: ${c.category.replace("_", " ")}${c.mock_order_id ? ` · Order ${c.mock_order_id}` : ""}</p>
        </div>
      </details>`;
    })
    .join("");
});