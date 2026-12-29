document.addEventListener("DOMContentLoaded", async () => {
  const sumRes = await fetch("/api/evals/summary");
  const sum = await sumRes.json();
  const s = sum.summary;
  document.getElementById("evalHeadline").innerHTML = `<strong>${s.passed} / ${s.total}</strong> cases passed <span style="color:var(--text-secondary);margin-left:auto;">${s.policy_violations} violations · avg rubric ${s.avg_rubric}</span>`;

  const cat = sum.by_category;
  document.getElementById("categoryRows").innerHTML = Object.entries(cat)
    .map(
      ([name, v]) =>
        `<tr><td>${name}</td><td>${v.passed}/${v.total}</td><td>${(v.pass_rate * 100).toFixed(1)}%</td><td>${v.avg_rubric}</td></tr>`
    )
    .join("");

  const caseRes = await fetch("/api/evals/cases");
  const cases = await caseRes.json();
  document.getElementById("caseRows").innerHTML = cases.cases
    .map(
      (c) =>
        `<tr><td class="mono-tag">${c.id}</td><td>${c.title}</td><td>${c.category}</td><td>${c.passed ? "PASS" : "FAIL"}</td><td>${c.rubric_avg}</td></tr>`
    )
    .join("");
});