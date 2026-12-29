let sessionId = null;
let chatGeneration = 0;
let slowNoticeTimer = null;
let slowNoticeEl = null;
let typingEl = null;
let pendingClientMessageId = null;
let pendingMessageText = null;

function escapeHtml(s) {
  if (s == null) return "";
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function responderLabel(code) {
  const map = {
    llm: "Written by an AI model",
    controller: "Completed by fixed rules after the customer said yes",
    safety: "Handled by fixed safety rules",
    fallback: "AI model unavailable, so fixed rules replied",
  };
  return map[code] || (code ? escapeHtml(code) : "—");
}

function clearSlowNotice() {
  if (slowNoticeTimer) {
    clearTimeout(slowNoticeTimer);
    slowNoticeTimer = null;
  }
  if (slowNoticeEl && slowNoticeEl.parentNode) {
    slowNoticeEl.remove();
  }
  slowNoticeEl = null;
}

function clearTypingNotice() {
  clearSlowNotice();
  if (typingEl && typingEl.parentNode) {
    typingEl.remove();
  }
  typingEl = null;
  const st = document.getElementById("composerStatus");
  if (st) st.textContent = "";
}

function setComposerBusy(busy) {
  const input = document.getElementById("msgInput");
  const sendBtn = document.querySelector(".console-input button[type='submit']");
  const scenarios = document.querySelectorAll("#scenariosBar button");
  if (input) input.disabled = busy;
  if (sendBtn) sendBtn.disabled = busy;
  scenarios.forEach((b) => {
    b.disabled = busy;
  });
}

function startRequestNotices() {
  clearTypingNotice();
  const feed = document.getElementById("messages");
  const st = document.getElementById("composerStatus");
  if (st) st.textContent = "Support desk is typing...";
  typingEl = document.createElement("p");
  typingEl.className = "diagram-caption";
  typingEl.textContent = "Support desk is typing...";
  feed.appendChild(typingEl);
  feed.scrollTop = feed.scrollHeight;
  slowNoticeTimer = setTimeout(() => {
    slowNoticeEl = document.createElement("p");
    slowNoticeEl.className = "diagram-caption";
    slowNoticeEl.id = "slowReplyNotice";
    slowNoticeEl.textContent = "Still working on that…";
    feed.appendChild(slowNoticeEl);
    feed.scrollTop = feed.scrollHeight;
  }, 5000);
}

function showChatError(message, onRetry) {
  const feed = document.getElementById("messages");
  const err = document.createElement("div");
  err.className = "diagram-caption";
  err.style.color = "var(--text-secondary)";
  const p = document.createElement("p");
  p.textContent = message;
  err.appendChild(p);
  if (onRetry) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn-secondary";
    btn.textContent = "Retry";
    btn.style.marginTop = "8px";
    btn.addEventListener("click", onRetry);
    err.appendChild(btn);
  }
  feed.appendChild(err);
  feed.scrollTop = feed.scrollHeight;
}

function newClientMessageId() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return "cm-" + Date.now() + "-" + Math.random().toString(16).slice(2);
}

async function fetchChat(body, gen) {
  const res = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (gen !== chatGeneration) return { dropped: true, res: null, data: null };
  if (res.status === 409) {
    return { dropped: false, res, data: { error: "turn_in_progress" } };
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  return { dropped: false, res, data };
}

function httpErrorMessage(res, data) {
  if (res.status === 413) return "That message is too large. Shorten it and try again.";
  if (res.status === 429) {
    const ra = res.headers.get("Retry-After");
    return ra
      ? `Too many requests. Wait about ${ra} seconds, then retry.`
      : "Too many requests. Please wait a moment and retry.";
  }
  if (res.status >= 500) return "Something went wrong on our side. Please retry.";
  if (data && data.error === "turn_in_progress") return "Still answering your last message. Please wait, then retry.";
  return "The desk didn't respond. Please try again.";
}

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
      try {
        await resetChat(false);
        document.getElementById("msgInput").value = sc.starter_message;
        await sendMessage();
      } catch {
        showChatError("The desk didn't respond. Please try again.", () => sendMessage());
      }
    });
    bar.appendChild(btn);
  }
}

async function resetChat(showBanner = true) {
  chatGeneration += 1;
  clearTypingNotice();
  pendingClientMessageId = null;
  pendingMessageText = null;
  const res = await fetch("/api/reset", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId }),
  });
  if (!res.ok) {
    throw new Error("reset failed");
  }
  const data = await res.json();
  sessionId = data.session_id;
  document.getElementById("sessionLabel").textContent = `SESSION · ${sessionId}`;
  document.getElementById("messages").innerHTML = "";
  if (showBanner) {
    appendMessage("agent", "Fresh session with a clean mock database. How can we help with your order?");
  }
  document.getElementById("feedbackStatus").textContent = "";
}

async function sendMessage(retryText) {
  const input = document.getElementById("msgInput");
  const text = (retryText != null ? retryText : input.value).trim();
  if (!text) return;
  if (retryText == null) {
    input.value = "";
    appendMessage("user", text);
    pendingClientMessageId = newClientMessageId();
    pendingMessageText = text;
  }
  const gen = chatGeneration;
  const clientMessageId = pendingClientMessageId || newClientMessageId();
  pendingClientMessageId = clientMessageId;

  setComposerBusy(true);
  startRequestNotices();
  const retry = () => sendMessage(pendingMessageText || text);

  try {
    const { dropped, res, data } = await fetchChat(
      { session_id: sessionId, message: text, client_message_id: clientMessageId },
      gen
    );
    clearTypingNotice();
    setComposerBusy(false);
    if (dropped) return;
    if (!res.ok) {
      showChatError(httpErrorMessage(res, data), retry);
      return;
    }
    sessionId = data.session_id;
    document.getElementById("sessionLabel").textContent = `SESSION · ${sessionId}`;
    if (data.session_reset) {
      appendMessage(
        "agent",
        "Your previous chat session expired on the server. Please re-enter your order details to continue."
      );
    }
    appendMessage("agent", data.reply);
    renderTrace(data.trace, data.session_summary);
    if (!document.getElementById("traceDrawer").hidden) {
      document.getElementById("traceBody").scrollTop = 0;
    }
    pendingClientMessageId = null;
    pendingMessageText = null;
  } catch {
    clearTypingNotice();
    setComposerBusy(false);
    showChatError("Network error. Check your connection and retry.", retry);
  }
}

async function sendFeedback(rating) {
  if (!sessionId) {
    document.getElementById("feedbackStatus").textContent = "Send a message first.";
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
  if (!res.ok) {
    document.getElementById("feedbackStatus").textContent = "Could not save feedback right now.";
    return;
  }
  const data = await res.json();
  const fb = data.feedback;
  document.getElementById("feedbackStatus").textContent = fb.exported_as_candidate
    ? `Flagged for Golden Set (${fb.candidate_id})`
    : "Thanks for the feedback.";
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
    { step: "01 / Verification & state", detail: verify },
    { step: "02 / Policy grounding", detail: policy },
    { step: "03 / Tools & outcome", detail: action },
  ];
}

function renderTrace(tr, summary) {
  const ledger = buildDecisionLedger(tr)
    .map((e) => `<div class="row"><dt>${escapeHtml(e.step)}</dt><dd>${escapeHtml(e.detail)}</dd></div>`)
    .join("");

  const states = ["identify", "verify_order", "check_eligibility", "resolve", "confirm", "escalated"];
  const stateHtml = states
    .map((s) => {
      const cls =
        s === tr.state_after ? (s === "escalated" ? "state-chip escalated" : "state-chip active") : "state-chip";
      return `<span class="${cls}">${escapeHtml(s)}</span>`;
    })
    .join("");

  const rt = tr.router || {};
  const simulated = rt.simulated === true;
  const tierCls = rt.tier === 1 ? "b-tier1" : "b-tier2";
  const complexityBadge = rt.tier === 2 ? "Complex request" : "Routine request";
  const tb = tr.token_budget || {};
  const cites = tr.policy_citations || [];
  const tools = tr.tool_calls || [];
  let toolsHtml = tools.length
    ? tools
        .map(
          (t) =>
            `<span class="badge ${t.ok ? "b-tier1" : "b-danger"}">${escapeHtml(t.tool)}(${t.ok ? "OK" : escapeHtml(t.error_code || "ERR")})</span>`
        )
        .join("")
    : '<span style="color:var(--text-muted)">No tools on this turn</span>';
  if (tr.backend_state) {
    toolsHtml += `<pre class="trace-pre">${escapeHtml(
      JSON.stringify(
        {
          order_id: tr.backend_state.order_id,
          return_label_created: tr.backend_state.return_label_created,
          exchange_booked: tr.backend_state.exchange_booked,
          escalation_ticket_created: tr.backend_state.escalation_ticket_created,
          refund_status: tr.backend_state.refund_status,
        },
        null,
        2
      )
    )}</pre>`;
  }

  const pii = tr.pii_redacted_types || [];
  const imp = (summary && summary.implicit_signals) || tr.implicit_signals || [];
  let sigHtml = "";
  if (pii.length)
    sigHtml += pii.map((p) => `<span class="badge b-danger">PII scrubbed: ${escapeHtml(p)}</span>`).join("");
  if (imp.length) sigHtml += imp.map((s) => `<span class="badge b-warn">${escapeHtml(s)}</span>`).join("");

  const costUsd =
    tr.cost_usd == null ? "not reported" : `$${Number(tr.cost_usd).toFixed(6)} USD`;
  const costAud =
    tb.turn_cost_aud != null ? `A$${Number(tb.turn_cost_aud).toFixed(5)}` : "not reported";

  const complexityBlock = simulated
    ? `<span class="badge ${tierCls}">${escapeHtml(complexityBadge)}</span>
      <p style="margin:8px 0 0;color:var(--text-secondary);font-size:13px;">Simulated. The desk chose which size of AI model would suit this message, but no AI model was called. Fixed rules wrote the reply.</p>
      <p style="margin:6px 0 0;color:var(--text-secondary);font-size:13px;">${escapeHtml(rt.reason || "")}</p>`
    : `<span class="badge ${tierCls}">${escapeHtml(complexityBadge)}</span>
      <p style="margin:6px 0 0;color:var(--text-secondary);font-size:13px;">${escapeHtml(rt.reason || "")}</p>`;

  const usageBlock = simulated
    ? `<div class="meter-bar"><div class="meter-fill" style="width:${Number(tb.budget_utilization_pct || 0)}%"></div></div>
      <div class="kv-grid">
        <div>Estimated tokens, this message: <b>${escapeHtml(tb.turn_total_tokens || 0)}</b></div>
        <div>Estimated tokens, this chat: <b>${escapeHtml(tb.cumulative_tokens || 0)} / ${escapeHtml(tb.max_conversation_tokens || 8000)}</b></div>
        <div>Estimated cost, this message (A$): <b>${escapeHtml(Number(tb.turn_cost_aud || 0).toFixed(5))}</b></div>
        <div>Estimated cost, this chat (A$): <b>${escapeHtml(Number(tb.cumulative_cost_aud || 0).toFixed(5))}</b></div>
      </div>
      <p style="margin:8px 0 0;color:var(--text-secondary);font-size:13px;">What an AI model might have used. Nothing was charged.</p>`
    : `<div class="kv-grid">
        <div>Reported tokens: <b>${escapeHtml((tr.usage && tr.usage.total_tokens) || "not reported")}</b></div>
        <div>Reported cost: <b>${escapeHtml(costUsd)}</b></div>
        <div>Estimated chat cost (A$): <b>${escapeHtml(costAud)}</b></div>
      </div>`;

  document.getElementById("traceBody").innerHTML = `
    <div class="trace-section">
      <h3>Explainability · this turn</h3>
      <dl class="ledger" style="margin:0;">${ledger}</dl>
    </div>
    <div class="trace-section">
      <h3>Responder</h3>
      <p style="margin:0;font-size:13px;">${escapeHtml(responderLabel(tr.responder))}</p>
      ${
        tr.responder === "llm" || tr.provider
          ? `<p style="margin:6px 0 0;font-size:13px;">Provider: <b>${escapeHtml(tr.provider || "not reported")}</b> · Model: <b>${escapeHtml(tr.model || "not reported")}</b></p>`
          : ""
      }
    </div>
    <div class="trace-section">
      <h3>Journey · turn ${escapeHtml(tr.turn)} · ${escapeHtml(tr.latency_ms)}ms</h3>
      <p class="mono-tag">${escapeHtml(tr.state_before)} → ${escapeHtml(tr.state_after)}</p>
      <div class="state-row">${stateHtml}</div>
    </div>
    <div class="trace-section">
      <h3>How complex was this message?</h3>
      ${complexityBlock}
    </div>
    <div class="trace-section">
      <h3>Reasoning summary</h3>
      <p style="margin:0;font-size:13px;">${escapeHtml(tr.reasoning_summary || "—")}</p>
    </div>
    <div class="trace-section">
      <h3>${simulated ? "Estimated AI usage (simulated)" : "Reported AI usage"}</h3>
      ${usageBlock}
    </div>
    <div class="trace-section">
      <h3>Policy · ${escapeHtml(tr.rag_mode || "—")}</h3>
      ${
        cites.length
          ? cites.map((c) => `<span class="badge b-cite">${escapeHtml(c)}</span>`).join("")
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