/* The shared application frame: ONE definition of the global header and the cinematic BMW background, used by
   Discover (index.html) and My journey (trip.html). A page includes it with a single <script src="/static/shell.js">
   where its header used to be, so the logo, tagline, navigation and background cannot drift apart. Only the active tab
   changes (from the URL). The styling lives in style.css (.topbar, .brand, .tabs, .car-backdrop ...), also shared.

   #conn is kept in the markup because app.js reports the voice connection there; it is taken out of sight by CSS. */
(() => {
  "use strict";
  const path = location.pathname.replace(/\/+$/, "") || "/";
  const onJourney = path === "/trip" || path.startsWith("/trip/");
  const tab = (href, label, active) =>
    `<a class="tab${active ? " on" : ""}" href="${href}"${active ? ' aria-current="page"' : ""}>${label}</a>`;

  const frame = `
  <div class="car-backdrop" aria-hidden="true">
    <span class="headlight-glow headlight-glow-left"></span>
    <span class="headlight-glow headlight-glow-right"></span>
  </div>
  <div class="aurora" aria-hidden="true"></div>
  <div class="grain" aria-hidden="true"></div>

  <header class="topbar">
    <a class="brand" href="/" aria-label="SIXT home">SIXT<span class="brand-dot">.</span></a>
    <div class="topbar-divider" aria-hidden="true"></div>
    <span class="product-label">MOBILITY, REIMAGINED</span>
    <nav class="tabs" aria-label="Main navigation">
      ${tab("/", "Discover", !onJourney)}
      ${tab("/trip", "My journey", onJourney)}
    </nav>
    <p id="conn" class="conn" role="status" aria-live="polite">Connecting</p>
  </header>`;

  const anchor = document.currentScript;
  if (anchor && anchor.parentNode) anchor.insertAdjacentHTML("beforebegin", frame);
  else document.body.insertAdjacentHTML("afterbegin", frame);
  document.body.classList.add("has-shell");
})();
