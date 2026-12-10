// Runs before the first paint so the saved theme is applied without a flash. Not a module: a plain blocking script.
(function () {
  try {
    var v = localStorage.getItem("aipb-theme");
    if (v === "light" || v === "dark") document.documentElement.setAttribute("data-theme", v);
  } catch (e) { /* storage blocked: follow the system setting */ }
})();
