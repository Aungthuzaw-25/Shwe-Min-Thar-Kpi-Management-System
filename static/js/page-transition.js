// Page transition (Express/Nunjucks MPA rewrite of the
// page-transition skill): on an internal navigation click the
// content fades/slides out while the browser navigates normally —
// the click is NEVER intercepted and no delay is added (the
// app-loader contract). The incoming page's .page-enter rise
// completes the motion. Reduced-motion: no exit class at all.
(function () {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  document.addEventListener("click", function (event) {
    if (event.defaultPrevented || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    var link = event.target.closest ? event.target.closest("a[href]") : null;
    if (!link) return;
    if (link.target && link.target !== "_self") return;
    if (link.hasAttribute("download")) return;
    var url;
    try {
      url = new URL(link.href, window.location.href);
    } catch (err) {
      return;
    }
    if (url.origin !== window.location.origin) return;
    if (url.pathname.startsWith("/api/")) return;
    if (url.pathname === window.location.pathname && url.search === window.location.search) return;

    var main = document.querySelector("main");
    if (main) main.classList.add("page-exit");
  });

  // Back/forward cache restore must never return to a faded page.
  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) return;
    var main = document.querySelector("main");
    if (main) main.classList.remove("page-exit");
  });
})();
