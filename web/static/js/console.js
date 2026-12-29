let sessionId = null;

function appendMessage(role, text) {
  const box = document.getElementById("messages");
  const wrap = document.createElement("div");
  if (role === "agent") {
    wrap.innerHTML = '<div class="msg-meta">SUPPORT DESK</div><div class="msg-agent"><p></p></div>';
    wrap.querySelector("p").textContent = text;
  } else {
    wrap.className = "msg-user";
    wrap.textContent = text;
  }
  box.appendChild(wrap);
  box.scrollTop = box.scrollHeight;
}

async function loadScenarios() {
  const res = await fetch("/api/scenarios");
  const data = await res.json();
  const bar = document.getElementById("scenariosBar");
  bar.innerHTML = "";
  for (const sc of data.scenarios) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.title = sc.description;
    btn.textContent = `${sc.label} · ${sc.badge}`;
    btn.addEventListener("click", async () => {
      await resetChat(false);
      document.getElementById("msgInput").value = sc.starter_message;
      await sendMessage();
    });
    bar.appendChild(btn);
  }
}

async function resetChat(showBanner = true) {
  const res = await fetch("/api/reset", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId }),
  });
  const data = await res.json();
  sessionId = data.session_id;
  document.getElementById("sessionLabel").textContent = `SESSION · ${sessionId}`;
  document.getElementById("messages").innerHTML = "";
  if (showBanner) {
    appendMessage("agent", "Fresh session with a clean mock database. How can we help with your order?");
  }
  document.getElementById("feedbackStatus").textContent = "Closed-loop feedback";
}

async function sendMessage() {
  const input = document.getElementById("msgInput");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  appendMessage("user", text);

  const res = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, message: text }),
  });
  const data = await res.json();
  sessionId = data.session_id;
  document.getElementById("sessionLabel").textContent = `SESSION · ${sessionId}`;
  appendMessage("agent", data.reply);
  renderTrace(data.trace, data.session_summary);
  if (!document.getElementById("traceDrawer").hidden) {
    document.getElementById("traceBody").scrollTop = 0;
  }
}

async function sendFeedback(rating) {
  if (!sessionId) {
    document.getElementById("feedbackStatus").textContent = "Send a message before rating.";
    return;
  }
  const note =
    rating === "down"
      ? window.prompt("Optional note for the strategist team (PII will be scrubbed):") || ""
      : "";
  const res = await fetch("/api/feedback", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, rating, comment: note }),
  });
  const data = await res.json();
  const fb = data.feedback;
  document.getElementById("feedbackStatus").textContent = fb.exported_as_candidate
    ? `Exported Golden Set candidate (${fb.candidate_id})`
    : "Thanks — feedback recorded.";
}

function buildDecisionLedger(tr) {
  const cites = (tr.policy_citations || []).join(", ") || "None yet";
  const tools = tr.tool_calls || [];
  const toolSummary = tools.length
    ? tools.map((t) => `${t.tool}(${t.ok ? "OK" : t.error_code || "ERR"})`).join(", ")
    : "No tools on this turn";
  const verify =
    tr.state_after && tr.state_after !== "identify"
      ? `Journey reached ${tr.state_after} after ${tr.state_before || "identify"}.`
      : "Still gathering intent or verification details.";
  const policy = cites !== "None yet" ? `Policy cited: ${cites}.` : "No policy citation recorded on this turn.";
  const bs = tr.backend_state;
  let action = toolSummary;
  if (bs) {
    if (bs.return_label_created) action = "Return label created after confirmation.";
    else if (bs.exchange_booked) action = "Exchange booked after confirmation.";
    else if (bs.escalation_ticket_created) action = "Escalation ticket raised with verified context.";
    else action = `${toolSummary} — no write completed yet.`;
  }
  return [
    { step: "01 / Verification &amp; state", detail: verify },
    { step: "02 / Policy grounding", detail: policy },
    { step: "03 / Tools &amp; outcome", detail: action },
  ];
}

function renderTrace(tr, summary) {
  const ledger = buildDecisionLedger(tr)
    .map((e) => `<div class="row"><dt>${e.step}</dt><dd>${e.detail}</dd></div>`)
    .join("");

  const states = ["identify", "verify_order", "check_eligibility", "resolve", "confirm", "escalated"];
  const stateHtml = states
    .map((s) => {
      const cls =
        s === tr.state_after ? (s === "escalated" ? "state-chip escalated" : "state-chip active") : "state-chip";
      return `<span class="${cls}">${s}</span>`;
    })
    .join("");

  const rt = tr.router || {};
  const tierCls = rt.tier === 1 ? "b-tier1" : "b-tier2";
  const tb = tr.token_budget || {};
  const cites = tr.policy_citations || [];
  const tools = tr.tool_calls || [];
  let toolsHtml = tools.length
    ? tools
        .map(
          (t) =>
            `<span class="badge ${t.ok ? "b-tier1" : "b-danger"}">${t.tool}(${t.ok ? "OK" : t.error_code || "ERR"})</span>`
        )
        .join("")
    : '<span style="color:var(--text-muted)">No tools on this turn</span>';
  if (tr.backend_state) {
    toolsHtml += `<pre class="trace-pre">${JSON.stringify(
      {
        order_id: tr.backend_state.order_id,
        return_label_created: tr.backend_state.return_label_created,
        exchange_booked: tr.backend_state.exchange_booked,
        escalation_ticket_created: tr.backend_state.escalation_ticket_created,
        refund_status: tr.backend_state.refund_status,
      },
      null,
      2
    )}</pre>`;
  }

  const pii = tr.pii_redacted_types || [];
  const imp = (summary && summary.implicit_signals) || tr.implicit_signals || [];
  let sigHtml = "";
  if (pii.length) sigHtml += pii.map((p) => `<span class="badge b-danger">PII scrubbed: ${p}</span>`).join("");
  if (imp.length) sigHtml += imp.map((s) => `<span class="badge b-warn">${s}</span>`).join("");

  document.getElementById("traceBody").innerHTML = `
    <div class="trace-section">
      <h3>Explainability · this turn</h3>
      <dl class="ledger" style="margin:0;">${ledger}</dl>
    </div>
    <div class="trace-section">
      <h3>Journey · turn ${tr.turn} · ${tr.latency_ms}ms</h3>
      <p class="mono-tag">${tr.state_before} → ${tr.state_after}</p>
      <div class="state-row">${stateHtml}</div>
    </div>
    <div class="trace-section">
      <h3>Router</h3>
      <span class="badge ${tierCls}">${rt.tier_name || "Tier ?"} · ${rt.model_label || ""}</span>
      <p style="margin:6px 0 0;color:var(--text-secondary);font-size:13px;">${rt.reason || ""}</p>
    </div>
    <div class="trace-section">
      <h3>Reasoning summary</h3>
      <p style="margin:0;font-size:13px;">${tr.reasoning_summary || "—"}</p>
    </div>
    <div class="trace-section">
      <h3>Token budget</h3>
      <div class="meter-bar"><div class="meter-fill" style="width:${tb.budget_utilization_pct || 0}%"></div></div>
      <div class="kv-grid">
        <div>Turn: <b>${tb.turn_total_tokens || 0}</b></div>
        <div>Cum: <b>${tb.cumulative_tokens || 0} / ${tb.max_conversation_tokens || 8000}</b></div>
        <div>Turn A$: <b>${Number(tb.turn_cost_aud || 0).toFixed(5)}</b></div>
        <div>Session A$: <b>${Number(tb.cumulative_cost_aud || 0).toFixed(5)}</b></div>
      </div>
    </div>
    <div class="trace-section">
      <h3>Policy · ${tr.rag_mode || "—"}</h3>
      ${
        cites.length
          ? cites.map((c) => `<span class="badge b-cite">${c}</span>`).join("")
          : '<span style="color:var(--text-muted)">None</span>'
      }
    </div>
    <div class="trace-section">
      <h3>Tools &amp; backend</h3>
      ${toolsHtml}
    </div>
    <div class="trace-section">
      <h3>Privacy &amp; signals</h3>
      ${sigHtml || '<span style="color:var(--text-muted)">Clean turn</span>'}
    </div>`;
}

function setTraceOpen(open) {
  const drawer = document.getElementById("traceDrawer");
  const workspace = document.getElementById("workspace");
  const toggle = document.getElementById("traceToggle");
  drawer.hidden = !open;
  toggle.setAttribute("aria-expanded", open ? "true" : "false");
  toggle.textContent = open ? "Hide trace" : "View trace";
  workspace.classList.toggle("trace-open", open);
  drawer.classList.toggle("trace-open-mobile", open);
  if (open) document.getElementById("traceClose").focus();
  else toggle.focus();
}

document.addEventListener("DOMContentLoaded", () => {
  const bubble = document.getElementById("presenceBtn");
  if (bubble) {
    bubble.addEventListener("click", () => {
      bubble.classList.toggle("bob");
      bubble.setAttribute(
        "aria-label",
        bubble.classList.contains("bob") ? "Pause mascot motion" : "Play mascot motion"
      );
    });
  }
  document.getElementById("traceToggle").addEventListener("click", () => {
    setTraceOpen(document.getElementById("traceDrawer").hidden);
  });
  document.getElementById("traceBody").innerHTML =
    '<p class="kicker">Send a message, then read the explainability ledger here — same fields auditors use, tied to this session.</p>';
  document.getElementById("traceClose").addEventListener("click", () => setTraceOpen(false));
  document.getElementById("traceDrawer").addEventListener("keydown", (e) => {
    if (e.key === "Escape") setTraceOpen(false);
  });
  if (new URLSearchParams(location.search).get("trace") === "1") setTraceOpen(true);
  loadScenarios();
});