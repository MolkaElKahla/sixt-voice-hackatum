/* Presentation layer: vehicle cards and trip-context chips, fed by the same server events as app.js. */
(() => {
  const carsWrap = document.getElementById("cars-wrap");
  const carsEl = document.getElementById("cars");
  const carsSub = document.getElementById("cars-sub");
  const chipsEl = document.getElementById("chips");
  const wave = document.querySelector(".wave");

  const S = {"sedan": ["M8 66 C8 56 14 52 26 50 L48 45 C58 34 68 29 84 28 L116 28 C132 28 144 36 152 46 L174 50 C186 52 192 57 192 66 Z", "M64 44 C70 36 78 33 88 33 L112 33 C124 34 132 40 138 45 Z"], "suv": ["M8 68 C8 56 14 52 26 50 L40 46 C46 32 56 26 72 26 L134 26 C146 26 154 32 160 44 L176 49 C188 51 192 57 192 68 Z", "M54 44 C58 34 64 31 74 31 L132 31 C140 32 145 38 150 44 Z"], "wagon": ["M8 68 C8 56 14 52 26 50 L42 46 C48 32 58 27 74 27 L150 27 C160 27 164 32 168 44 L180 48 C188 51 192 57 192 68 Z", "M56 44 C60 35 66 32 76 32 L148 32 C154 33 158 38 162 44 Z"], "convertible": ["M8 66 C8 57 14 53 26 51 L58 44 C66 40 74 38 84 38 L120 38 C130 38 138 42 146 47 L176 51 C188 53 192 58 192 66 Z", "M70 44 C76 40 82 39 90 39 L118 39 C124 40 130 43 136 46 Z"], "van": ["M8 68 L8 34 C8 29 11 26 16 26 L142 26 C150 26 154 28 158 34 L176 50 C188 52 192 58 192 68 Z", "M20 32 L140 32 L150 44 L20 44 Z"]};

  function carSvg(offer) {
    const style = (offer.body_style || offer.bucket || "sedan").toLowerCase();
    const key = /suv|crossover|x\d|ix/.test(style) ? "suv"
      : /wagon|touring|estate|kombi/.test(style) ? "wagon"
      : /convert|cabrio|roadster/.test(style) ? "convertible"
      : /van|bus|minivan/.test(style) ? "van" : "sedan";
    return `<svg viewBox="0 0 200 90" aria-hidden="true">
      <defs><linearGradient id="gcar" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#4a4a54"/><stop offset=".55" stop-color="#25252b"/><stop offset="1" stop-color="#111114"/></linearGradient></defs>
      <ellipse cx="100" cy="81" rx="84" ry="5" fill="#000" opacity=".55"/>
      <path d="${S[key][0]}" fill="url(#gcar)" stroke="#5d5d68" stroke-width="1"/>
      <path d="${S[key][1]}" fill="#0a0a0d" opacity=".9"/>
      <path d="M12 60 L188 60" stroke="#ffffff" stroke-opacity=".08"/>
      <circle cx="52" cy="68" r="12" fill="#08080a" stroke="#74747e" stroke-width="3.5"/><circle cx="52" cy="68" r="4" fill="#74747e"/>
      <circle cx="150" cy="68" r="12" fill="#08080a" stroke="#74747e" stroke-width="3.5"/><circle cx="150" cy="68" r="4" fill="#74747e"/>
      <rect x="178" y="52" width="13" height="4.5" rx="2.2" fill="#ff7a2a"/><rect x="9" y="52" width="8" height="4" rx="2" fill="#b02f00"/>
    </svg>`;
  }

  // Visible car photo: srcset over the MCP's 3 sizes, shimmer while loading, SVG silhouette if absent/broken.
  function carImg(o) {
    const im = o.images || {};
    const src = o.image_url || im.medium || im.large || im.small;
    if (!src) return carSvg(o);
    const set = [im.small && `${esc(im.small)} 350w`, im.medium && `${esc(im.medium)} 752w`, im.large && `${esc(im.large)} 1050w`]
      .filter(Boolean).join(", ");
    return `<img alt="${esc((o.title || "Rental car").replace(/ or similar/i, ""))}" src="${esc(src)}"
      ${set ? `srcset="${set}" sizes="(max-width: 600px) 82vw, 300px"` : ""} loading="lazy" decoding="async" draggable="false">`;
  }
  window.sixtCarImg = carImg; // reusable by app.js / trip.html

  const money = (n, cur = "EUR") => new Intl.NumberFormat(undefined, { style: "currency", currency: cur, maximumFractionDigits: 0 }).format(n);
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function renderOffers(ev) {
    const offers = (ev.offers || []).slice(0, 5);
    if (!offers.length) return;
    carsWrap.hidden = false;
    carsSub.textContent = [ev.station?.title, ev.rental_days ? `${ev.rental_days} ${ev.rental_days === 1 ? "day" : "days"}` : ""].filter(Boolean).join(" · ");
    carsEl.replaceChildren();
    offers.forEach((o, i) => {
      const card = document.createElement("article");
      card.className = "car-card" + (i === 0 ? " rec" : "");
      const perDay = o.per_day ?? (o.days ? o.total / o.days : null);
      const why = (o.reasons || [])[0];
      card.innerHTML = `
        ${i === 0 ? '<span class="badge">Recommended</span>' : ""}
        <div class="car-img loading">${carImg(o)}</div>
        <div>
          <h3 class="car-title">${esc(o.title)}</h3>
          <p class="car-meta">${esc([o.subtitle, o.transmission, o.is_electric ? "Electric" : o.is_hybrid ? "Hybrid" : ""].filter(Boolean).join(" · "))}</p>
        </div>
        <div class="car-specs"><span>👤 ${o.seats}</span><span>🧳 ${o.bags}</span></div>
        ${why ? `<p class="car-why">${esc(why)}</p>` : ""}
        <div class="car-foot">
          <div class="car-price">${perDay != null ? money(perDay, o.currency) : money(o.total, o.currency)}<small>${perDay != null ? "per day · " : ""}${money(o.total, o.currency)} total</small></div>
          <button type="button" class="car-pick">${i === 0 ? "Book this" : "Choose"}</button>
        </div>`;
      card.style.animationDelay = `${i * 90}ms`; // staggered entrance
      const box = card.querySelector(".car-img");
      const img = box.querySelector("img");
      const done = () => box.classList.remove("loading");
      if (img) {
        img.addEventListener("load", () => { done(); img.classList.add("in"); });
        img.addEventListener("error", () => { box.innerHTML = carSvg(o); done(); });
        if (img.complete && img.naturalWidth) { done(); img.classList.add("in"); }
      } else done();
      card.querySelector(".car-pick").addEventListener("click", () => {
        if (typeof submitUtterance === "function") submitUtterance(`I'll take the ${o.title.replace(/ or similar/i, "")}`);
      });
      carsEl.append(card);
    });
  }

  const WX = { sunny: "☀️", clear: "☀️", cloudy: "⛅", overcast: "☁️", rain: "🌧", snow: "❄️", fog: "🌫", storm: "⛈" };
  function chip(html, warn) {
    const c = document.createElement("span");
    c.className = "chip" + (warn ? " warn" : "");
    c.innerHTML = html;
    chipsEl.append(c);
  }

  function renderContext(ev) {
    const ctx = ev.context || {};
    chipsEl.replaceChildren();
    const r = ctx.route;
    if (r && r.distance_km) {
      chip(`🛣 <b>${Math.round(r.distance_km)} km</b> · ${Number(r.duration_h).toFixed(1)} h`);
      if (r.snow_on_route) chip(`❄️ <b>Snow</b> on the route`, true);
    }
    const w = ctx.destination?.weather;
    const day = w?.days?.[0];
    if (day) {
      const icon = WX[String(day.condition || "").toLowerCase()] || "🌤";
      chip(`${icon} ${esc(ctx.destination.place)} <b>${day.temp_max_c != null ? Math.round(day.temp_max_c) + "°" : esc(day.condition)}</b>`);
    }
    (ctx.rules || []).slice(0, 2).forEach((x) => chip(`⚠️ ${esc(x.title)}`, true));
  }

  // keep the confirmed booking so the "My trip" page shows the real reservation
  let lastTrip = null;
  function saveBooking(confirmation, simulated, source) {
    if (!lastTrip) return;
    const o = lastTrip.selected_offer || {};
    localStorage.setItem("sixt-booking", JSON.stringify({
      confirmation: confirmation || lastTrip.confirmation_number || null,
      status: "confirmed",
      simulated: !!simulated,
      source: source || null,
      offer: { title: o.title, subtitle: o.subtitle, brand: o.brand, bucket: o.bucket, body_style: o.body_style,
               transmission: o.transmission, seats: o.seats, bags: o.bags, image_url: o.image_url, images: o.images },
      pickup_location: lastTrip.pickup_location, dropoff_location: lastTrip.dropoff_location,
      pickup_at: lastTrip.pickup_at, dropoff_at: lastTrip.dropoff_at, destination: lastTrip.destination,
      total: lastTrip.summary?.total_display || null,
    }));
  }


  // ---------- Inspector: what the agent heard, did and said, with timings (toggle: button or press "i") ----------
  const panel = document.createElement("aside");
  panel.id = "inspector";
  panel.innerHTML = '<div class="ins-head"><b>Inspector</b><span id="ins-live"></span><button type="button" id="ins-x" aria-label="Close">×</button></div><div id="ins-heard" class="ins-heard"></div><div id="ins-log" class="ins-log"></div>';
  document.body.append(panel);
  const toggle = document.createElement("button");
  toggle.id = "ins-toggle"; toggle.type = "button"; toggle.textContent = "Inspector";
  document.body.append(toggle);
  const open = (on) => { panel.classList.toggle("on", on); toggle.hidden = on; localStorage.setItem("sixt-inspector", on ? "1" : ""); };
  toggle.addEventListener("click", () => open(true));
  panel.querySelector("#ins-x").addEventListener("click", () => open(false));
  addEventListener("keydown", (e) => { if (e.key === "i" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) open(!panel.classList.contains("on")); });
  if (localStorage.getItem("sixt-inspector")) open(true);

  const logEl = panel.querySelector("#ins-log");
  const heardEl = panel.querySelector("#ins-heard");
  const sec = (ms) => (ms == null ? "" : (ms / 1000).toFixed(1) + "s");
  function line(kind, text, ms, cls = "") {
    const d = document.createElement("div");
    d.className = "ins-line " + kind + " " + cls;
    d.innerHTML = `<i>${sec(ms)}</i><span>${esc(text)}</span>`;
    logEl.append(d);
    logEl.scrollTop = logEl.scrollHeight;
    while (logEl.children.length > 120) logEl.firstChild.remove();
  }
  let lastTool = {};
  function inspect(ev) {
    switch (ev.type) {
      case "heard_partial": heardEl.textContent = "👂 " + ev.text; break;
      case "listening_update":
        line("heard", `heard early: ${ev.fields.join(", ")}${ev.working_on?.length ? " → started " + ev.working_on.join(" + ") : ""} (${ev.model}, ${ev.ms}ms)`, null, "good"); break;
      case "speech":
        line("say", `${ev.opener ? "opener" : ev.kind === "filler" ? "filler" : "says"}: ${ev.text}`, ev.t_ms, ev.opener ? "dim" : ev.kind === "filler" ? "dim" : ""); break;
      case "tool_call": lastTool[ev.name] = ev.t_ms; break;
      case "tool_result": {
        const dur = lastTool[ev.name] != null ? ev.t_ms - lastTool[ev.name] : null;
        const err = ev.result && ev.result.error;
        line("tool", `${ev.name}${dur != null ? " " + dur + "ms" : ""}${err ? " ⚠ " + String(err).slice(0, 80) : ""}`, ev.t_ms, err ? "bad" : ""); break;
      }
      case "guard": line("guard", `GUARD ${ev.guard}: ${ev.detail}`, ev.t_ms, "bad"); break;
      case "turn_done": {
        const m = ev.metrics || {};
        line("done", `turn done · first speech ${sec(m.first_speech_ms)} · first real sentence ${sec(m.first_sentence_ms)} · total ${sec(m.total_ms)} · ${m.steps || 0} model steps · ${m.prefetch_hits || 0} prefetch hits${m.failed ? " · FAILED" : ""}`, m.total_ms, m.failed ? "bad" : "good");
        break;
      }
      case "error": line("guard", "error: " + ev.message, ev.t_ms, "bad"); break;
      case "interrupted": line("guard", "interrupted by customer", ev.t_ms, "dim"); break;
    }
  }

  const base = window.onEvent;
  window.onEvent = function (ev) {
    try {
      inspect(ev);
      if (ev.type === "trip" && ev.trip) lastTrip = ev.trip;
      if (ev.type === "confirmed") saveBooking(ev.confirmation_number, ev.simulated, ev.source);
      if (ev.type === "offers") renderOffers(ev);
      else if (ev.type === "context") renderContext(ev);
      else if (ev.type === "ready" || (ev.type === "draft" && !ev.draft?.pickup_location && !ev.draft?.destination)) {
        if (ev.type === "ready") { carsWrap.hidden = true; chipsEl.replaceChildren(); }
      }
    } catch (e) { console.error("ui", e); }
    return base(ev);
  };
  document.getElementById("reset")?.addEventListener("click", () => {
    carsWrap.hidden = true;
    chipsEl.replaceChildren();
    const sid = localStorage.getItem("sixt-session-id");
    if (sid) localStorage.removeItem(`sixt-trip-progress:${sid}`);
  });
})();
