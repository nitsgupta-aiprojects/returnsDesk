function row(i, title, body) {
  return `<li><code>${String(i).padStart(2, "0")}</code><strong>${title}</strong><span>${body}</span></li>`;
}

document.addEventListener("DOMContentLoaded", async () => {
  const res = await fetch("/api/meta/architecture");
  const data = await res.json();
  document.getElementById("archLayers").innerHTML = data.layers
    .map(([name, desc], i) => row(i + 1, name, desc))
    .join("");
  document.getElementById("archFlow").textContent = data.turn_flow;
});