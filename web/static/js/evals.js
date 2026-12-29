document.addEventListener("DOMContentLoaded", async () => {
  const sumRes = await fetch("/api/evals/summary");
  const sum = await sumRes.json();
  const s = sum.summary;
  document.getElementById("evalHeadline").innerHTML = `<strong>${s.passed} / ${s.total}</strong> cases passed <span style="color:var(--text-secondary);margin-left:auto;">${s.policy_violations} policy violations · avg rubric ${s.avg_rubric} (quality score only)</span>`;

  const cat = sum.by_category;
  document.getElementById("categoryRows").innerHTML = Object.entries(cat)
    .map(
      ([name, v]) =>
        `<tr><td>${name.replace("_", " ")}</td><td>${v.passed}/${v.total}</td><td>${(v.pass_rate * 100).toFixed(1)}%</td><td>${v.avg_rubric}</td></tr>`
    )
    .join("");

  const caseRes = await fetch("/api/evals/cases");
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