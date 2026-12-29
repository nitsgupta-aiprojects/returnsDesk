function accordion(title, innerHtml, open = false) {
  return `<details class="accordion-card"${open ? " open" : ""}><summary>${title}</summary><div class="accordion-body">${innerHtml}</div></details>`;
}

function buildStepByStep(flow, journey) {
  const journeyHtml = journey
    .map(([name]) => `<span class="flow-journey-step">${name}</span>`)
    .join('<span class="flow-arrow">→</span>');
  const rows = flow
    .map(
      ([n, title, desc]) =>
        `<div class="flow-row"><span class="flow-num">${n}</span><span class="flow-title">${title}</span><span class="flow-desc">${desc}</span></div>`
    )
    .join("");
  return `
    <div class="flow-journey-band">
      <span class="kicker">Journey spine</span>
      <div class="flow-journey">${journeyHtml}</div>
    </div>
    <div class="flow-list">${rows}</div>
    <div class="flow-legend">
      <span><strong>Fixed business rules:</strong> order tools, eligibility calculator, and input/output safety checks (always consistent).</span>
      <span><strong>Routine requests:</strong> straightforward, high-volume turns — will use a fast, low-cost AI model once connected.</span>
      <span><strong>Complex requests:</strong> multi-rule, exception, or sensitive turns — will use a stronger AI model once connected.</span>
      <span><strong>Offline test harness:</strong> replays 30 customer stories in CI before any code goes live.</span>
    </div>`;
}

document.addEventListener("DOMContentLoaded", async () => {
  const res = await fetch("/api/meta/architecture");
  const data = await res.json();
  document.getElementById("archLede").textContent = data.journey_note;
  document.getElementById("archDiagram").innerHTML = buildStepByStep(data.flow, data.journey_states);
  document.getElementById("journeyInline").innerHTML = data.journey_states
    .map(([name, desc], i) => `<li><code>${String(i + 1).padStart(2, "0")}</code><strong>${name}</strong><span>${desc}</span></li>`)
    .join("");

  const routingHtml = `<p>${data.model_routing.intro}</p><dl class="ledger">${data.model_routing.tiers
    .map(
      (t) =>
        `<div class="ledger-row"><dt><strong>${t.name}</strong><br /><span class="badge-eligible">${t.badge}</span></dt><dd><strong>When used:</strong> ${t.when}<br /><strong>Handles:</strong> ${t.handles}</dd></div>`
    )
    .join("")}</dl>`;

  const toolsHtml = data.tools
    .map(
      (t) =>
        `<div class="ledger-row"><dt><code class="mono-tag">${t.id}</code> <span class="badge-eligible">${t.kind}</span></dt><dd>${t.description}</dd></div>`
    )
    .join("");

  const originHtml = `<p>Every rule in the policy library has a short prefix so anyone reviewing a conversation can immediately tell where that rule came from — and so the business can update a single rule without rewriting the whole agent.</p>
    <dl class="ledger">${data.policy_origins
      .map(
        (o) =>
          `<div class="ledger-row"><dt><code class="mono-tag">${o.prefix}</code> ${o.name}</dt><dd>${o.story}</dd></div>`
      )
      .join("")}</dl>`;

  const policyHtml = data.policy_chunks
    .map((p) => `<div class="ledger-row"><dt><code class="mono-tag">${p.id}</code> ${p.title}</dt><dd>${p.summary}</dd></div>`)
    .join("");

  const guardHtml = `<p>${data.guardrails.intro}</p>
    <h3 class="kicker">Always-on fixed checks</h3><ul>${data.guardrails.deterministic.map((x) => `<li>${x}</li>`).join("")}</ul>
    <h3 class="kicker">Extra AI safety check (not in use today)</h3><ul>${data.guardrails.llm_layer.map((x) => `<li>${x}</li>`).join("")}</ul>`;

  const harnessHtml = data.harness_summary
    .map((h) => `<a href="/design/harness"><strong>${h.title}</strong></a><p>${h.plain}</p><code class="mono-tag">${h.command}</code>`)
    .join("<hr class='hairline' />");

  document.getElementById("archAccordions").innerHTML =
    accordion("Message sorting — routine vs complex requests", routingHtml) +
    accordion("Order & returns tools — what the desk can read and change", `<dl class="ledger">${toolsHtml}</dl>`) +
    accordion(
      "Policy library (RAG) — where POL, EXC, BND & SZ rules come from",
      `${originHtml}<h3 class="kicker" style="margin-top:16px;">All indexed policy &amp; knowledge chunks</h3><dl class="ledger">${policyHtml}</dl>`
    ) +
    accordion("Safety guardrails — fixed rules vs optional AI check", guardHtml) +
    accordion("Offline test harness — how we verify changes before release", `<p>See the <a href="/design/harness">Harness</a> tab for the full testing pipeline.</p>${harnessHtml}`);
});