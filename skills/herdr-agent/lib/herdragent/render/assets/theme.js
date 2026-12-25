{
  const key = "agent-report-theme";
  const box = document.getElementById("theme");
  const systemDark = matchMedia("(prefers-color-scheme: dark)");
  let choice = null;
  try { choice = localStorage.getItem(key); } catch {}
  const applyChoice = () => {
    if (choice) box.checked = (choice === "dark") !== systemDark.matches;
  };
  box.addEventListener("change", () => {
    choice = box.checked !== systemDark.matches ? "dark" : "light";
    try { localStorage.setItem(key, choice); } catch {}
  });
  systemDark.addEventListener("change", applyChoice);
  applyChoice();
}
