function accordion(title, innerHtml) {
  return `<details class="accordion-card" open><summary>${title}</summary><div class="accordion-body">${innerHtml}</div></details>`;
}

document.addEventListener("DOMContentLoaded", async () => {
  const res = await fetch("/api/meta/process");
  const data = await res.json();

  const steps = ["Smoke", "Day 3", "Golden 30", "Merge gate"];
  document.getElementById("harnessDiagram").innerHTML = `
    <div class="harness-flow">
      ${steps.map((s, i) => `<div class="harness-node">${s}${i < steps.length - 1 ? '<span class="flow-arrow down">↓</span>' : ""}</div>`).join("")}
    </div>
    <p class="diagram-caption">Each stage must pass before we treat a change as safe. GitHub Actions runs smoke, Day 3, full Golden Set (with merge gate), and a quick web health check on every PR to <code>main</code>.</p>`;

  document.getElementById("harnessSteps").innerHTML = data.harness_steps
    .map((s) =>
      accordion(
        s.title,
        `<p>${s.plain}</p><p><code class="mono-tag">${s.command}</code></p>`
      )
    )
    .join("");

  document.getElementById("mergeGate").innerHTML = data.merge_gate.map((g) => `<li>${g}</li>`).join("");
});