function row(i, title, body) {
  return `<li><code>${String(i).padStart(2, "0")}</code><strong>${title}</strong><span>${body}</span></li>`;
}

document.addEventListener("DOMContentLoaded", async () => {
  const res = await fetch("/api/meta/process");
  const data = await res.json();
  document.getElementById("journeyList").innerHTML = data.journey_states
    .map(([name, desc], i) => row(i + 1, name, desc))
    .join("");
  document.getElementById("toolsList").innerHTML = data.tools
    .map((t, i) => {
      const name = Array.isArray(t) ? t[0] : t.id || t[0];
      const desc = Array.isArray(t) ? t[2] || t[1] : t.description;
      return row(i + 1, name, desc);
    })
    .join("");
  document.getElementById("adlcList").innerHTML = data.adlc_phases
    .map(([name, desc], i) => row(i + 1, name, desc))
    .join("");
});