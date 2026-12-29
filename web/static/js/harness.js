document.addEventListener("DOMContentLoaded", async () => {
  const res = await fetch("/api/meta/process");
  const data = await res.json();
  document.getElementById("harnessCommands").innerHTML = data.harness_commands
    .map(
      ([label, cmd]) =>
        `<div class="row"><dt>${label}</dt><dd><code class="mono-tag">${cmd}</code></dd></div>`
    )
    .join("");
  document.getElementById("mergeGate").innerHTML = data.merge_gate.map((g) => `<li>${g}</li>`).join("");
});