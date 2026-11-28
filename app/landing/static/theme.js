(function () {
  var KEY = "eth-landing-theme";
  var root = document.documentElement;

  function stored() {
    try { var v = localStorage.getItem(KEY); return v === "dark" || v === "light" ? v : null; } catch (e) { return null; }
  }
  function apply(theme) {
    root.setAttribute("data-theme", theme);
    var btn = document.getElementById("theme-toggle");
    if (btn) {
      btn.setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
      btn.setAttribute("aria-label", theme === "dark" ? "Ganti ke mode terang" : "Ganti ke mode gelap");
    }
  }

  var media = window.matchMedia("(prefers-color-scheme: dark)");
  apply(stored() || (media.matches ? "dark" : "light"));
  var onSystem = function (e) { if (!stored()) apply(e.matches ? "dark" : "light"); };
  if (media.addEventListener) media.addEventListener("change", onSystem);

  document.addEventListener("DOMContentLoaded", function () {
    apply(root.getAttribute("data-theme"));
    var btn = document.getElementById("theme-toggle");
    if (!btn) return;
    btn.addEventListener("click", function () {
      var next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
      try { localStorage.setItem(KEY, next); } catch (e) { /* penyimpanan diblokir */ }
      apply(next);
    });
  });

})();
