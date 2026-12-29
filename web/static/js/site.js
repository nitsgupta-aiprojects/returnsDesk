async function loadResetMeta() {
  const el = document.getElementById("resetMeta");
  if (!el) return;
  try {
    const res = await fetch("/api/meta/demo-reset");
    const data = await res.json();
    if (data.last_reset_at) {
      const when = new Date(data.last_reset_at).toLocaleString("en-AU", { timeZone: "Australia/Sydney" });
      el.textContent = `Mock data last reset ${when} (Sydney). Next reset ${data.next_reset_at ? new Date(data.next_reset_at).toLocaleString("en-AU", { timeZone: "Australia/Sydney" }) : "midnight Sydney"}.`;
    }
  } catch (_e) {
    /* ignore */
  }
}

document.addEventListener("DOMContentLoaded", loadResetMeta);