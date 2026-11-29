/* Presentation layer: vehicle cards and trip-context chips, fed by the same server events as app.js. */
(() => {
  const carsWrap = document.getElementById("cars-wrap");
  const carsEl = document.getElementById("cars");
  const carsSub = document.getElementById("cars-sub");
  const chipsEl = document.getElementById("chips");
  const wave = document.querySelector(".wave");
  let selectedScene = null;
  let selectedOfferKey = null;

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
  // SIXT photos are blocked when loaded cross-origin (ERR_BLOCKED_BY_ORB): load them through our own server.
  const px = (u) => (u && /^https:\/\/www\.sixt\.com\/fileadmin2\//.test(u) ? "/img?u=" + encodeURIComponent(u) : u);
  window.sixtImgProxy = px;
  function carImg(o) {
    const im = o.images || {};
    // Prefer an actual transparent/cut-out asset when the SIXT payload provides one.
    const transparentSrc = o.transparent_image_url || o.cutout_image_url || im.transparent || im.cutout;
    const src = px(transparentSrc || o.image_url || im.medium || im.large || im.small);
    if (!src) return carSvg(o);
    const set = transparentSrc ? "" : [im.small && `${esc(px(im.small))} 350w`, im.medium && `${esc(px(im.medium))} 752w`, im.large && `${esc(px(im.large))} 1050w`]
      .filter(Boolean).join(", ");
    return `<img alt="${esc((o.title || "Rental car").replace(/ or similar/i, ""))}" src="${esc(src)}"
      ${set ? `srcset="${set}" sizes="(max-width: 600px) 82vw, 300px"` : ""} loading="lazy" decoding="async" draggable="false">`;
  }
  window.sixtCarImg = carImg; // reusable by app.js / trip.html

  const uiLocale = () => ({ en: "en-GB", de: "de-DE", fr: "fr-FR" }[localStorage.getItem("sixt-language")] || "en-GB");
  const money = (n, cur = "EUR") => new Intl.NumberFormat(uiLocale(), { style: "currency", currency: cur, minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Number(n));
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function ensureSelectedScene() {
    if (selectedScene) return selectedScene;
    selectedScene = document.createElement("section");
    selectedScene.className = "selected-vehicle-scene";
    selectedScene.hidden = true;
    selectedScene.innerHTML = `
      <div class="selected-vehicle-copy">
        <p class="overline">YOUR CHOICE</p>
        <h3 class="selected-vehicle-title"></h3>
        <p class="selected-vehicle-subtitle">Selected from your SIXT offers</p>
      </div>
      <div class="selected-vehicle-runway" aria-hidden="true">
        <span class="vehicle-light-trail"></span>
        <div class="selected-vehicle-art"></div>
      </div>`;
    carsWrap.insertBefore(selectedScene, carsWrap.firstElementChild);
    return selectedScene;
  }

  function renderSelectedVehicle(offer) {
    if (!offer || !(offer.title || offer.name)) return;
    const key = String(offer.offer_id || offer.id || offer.title || offer.name);
    if (key === selectedOfferKey) return;
    selectedOfferKey = key;
    carsWrap.hidden = false;
    const scene = ensureSelectedScene();
    scene.hidden = false;
    scene.classList.remove("drive-in");
    scene.querySelector(".selected-vehicle-title").textContent = (offer.title || offer.name).replace(/ or similar/i, "");
    scene.querySelector(".selected-vehicle-subtitle").textContent = [offer.subtitle, offer.transmission, offer.body_style || offer.bucket].filter(Boolean).join(" · ") || "Selected from your SIXT offers";
    const art = scene.querySelector(".selected-vehicle-art");
    art.innerHTML = carImg(offer);
    const image = art.querySelector("img");
    if (image) image.addEventListener("error", () => { art.innerHTML = carSvg(offer); }, { once: true });
    requestAnimationFrame(() => requestAnimationFrame(() => scene.classList.add("drive-in")));
  }

  function clearSelectedVehicle() {
    selectedOfferKey = null;
    if (selectedScene) selectedScene.hidden = true;
  }

  let vehicleModal = null;
  let comparedOffers = new Map();

  function ensureVehicleModal() {
    if (vehicleModal) return vehicleModal;
    vehicleModal = document.createElement("div");
    vehicleModal.className = "vehicle-modal";
    vehicleModal.hidden = true;
    vehicleModal.innerHTML = `
      <section class="vehicle-modal-panel" role="dialog" aria-modal="true" aria-labelledby="vehicle-modal-title">
        <div class="vehicle-modal-head"><div><p class="overline">SIXT VEHICLE DETAILS</p><h3 id="vehicle-modal-title">Vehicle</h3></div><button type="button" class="vehicle-modal-close" aria-label="Close">×</button></div>
        <div class="vehicle-modal-content"></div>
      </section>`;
    vehicleModal.addEventListener("click", (event) => {
      if (event.target === vehicleModal || event.target.closest(".vehicle-modal-close")) closeVehicleModal();
    });
    document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !vehicleModal.hidden) closeVehicleModal(); });
    document.body.append(vehicleModal);
    return vehicleModal;
  }

  function closeVehicleModal() {
    if (vehicleModal) vehicleModal.hidden = true;
  }

  function openVehicleModal(title, renderContent) {
    const modal = ensureVehicleModal();
    modal.querySelector("#vehicle-modal-title").textContent = title;
    const content = modal.querySelector(".vehicle-modal-content");
    content.replaceChildren();
    renderContent(content);
    modal.hidden = false;
  }

  function detailItem(label, value) {
    const item = document.createElement("div");
    item.className = "vehicle-detail-item";
    const caption = document.createElement("span");
    caption.textContent = label;
    const val = document.createElement("b");
    val.textContent = value == null || value === "" ? "Not provided" : String(value);
    item.append(caption, val);
    return item;
  }

  function offerPowertrain(o) {
    if (o.is_electric === true) return "Electric";
    if (o.is_hybrid === true) return "Hybrid";
    return o.fuel_type || null;
  }

  function offerFeatures(o) {
    const features = [];
    if (o.seats != null && o.seats !== "") features.push(`👤 ${o.seats} seats`);
    if (o.bags != null && o.bags !== "") features.push(`🧳 ${o.bags} bags`);
    if (o.transmission) features.push(o.transmission);
    const powertrain = offerPowertrain(o);
    if (powertrain) features.push(powertrain);
    return features;
  }

  function showVehicleDetails(o) {
    const title = (o.title || "Vehicle").replace(/ or similar/i, "");
    const facts = [
      ["Category", o.body_style || o.bucket || o.subtitle],
      ["Transmission", o.transmission],
      ["Passengers", o.seats != null ? String(o.seats) : null],
      ["Luggage", o.bags != null ? String(o.bags) : null],
      ["Powertrain", offerPowertrain(o)],
      ["Daily price", o.per_day != null ? money(o.per_day, o.currency) : null],
      ["Rental total", o.total != null ? money(o.total, o.currency) : null],
    ];
    openVehicleModal(title, (content) => {
      if (o.image_url || o.images?.large || o.images?.medium) {
        const image = document.createElement("img");
        image.src = px(o.image_url || o.images?.large || o.images?.medium);
        image.alt = title;
        image.className = "vehicle-modal-image";
        content.append(image);
      }
      const grid = document.createElement("div");
      grid.className = "vehicle-detail-grid";
      facts.forEach(([label, value]) => grid.append(detailItem(label, value)));
      content.append(grid);
      if (Array.isArray(o.reasons) && o.reasons.length) {
        const explanation = document.createElement("p");
        explanation.className = "car-why";
        explanation.textContent = o.reasons.join(" ");
        content.append(explanation);
      }
      const note = document.createElement("p");
      note.className = "review-note";
      note.textContent = "Only specifications and prices returned for this offer are shown.";
      content.append(note);
    });
  }

  function showComparison() {
    const offers = [...comparedOffers.values()].slice(0, 3);
    if (offers.length < 2) return;
    openVehicleModal("Compare your shortlist", (content) => {
      const table = document.createElement("table");
      table.className = "compare-table";
      const head = document.createElement("tr");
      head.append(document.createElement("td"));
      offers.forEach((o) => {
        const th = document.createElement("th");
        th.textContent = (o.title || "Vehicle").replace(/ or similar/i, "");
        head.append(th);
      });
      const thead = document.createElement("thead");
      thead.append(head);
      table.append(thead);
      const rows = [
        ["Rental total", (o) => o.total != null ? money(o.total, o.currency) : null],
        ["Per day", (o) => o.per_day != null ? money(o.per_day, o.currency) : null],
        ["Category", (o) => o.body_style || o.bucket || o.subtitle],
        ["Passengers", (o) => o.seats != null ? o.seats : null],
        ["Luggage", (o) => o.bags != null ? o.bags : null],
        ["Transmission", (o) => o.transmission],
        ["Powertrain", offerPowertrain],
      ];
      const tbody = document.createElement("tbody");
      rows.forEach(([label, getter]) => {
        const tr = document.createElement("tr");
        const name = document.createElement("td");
        name.textContent = label;
        tr.append(name);
        offers.forEach((o) => {
          const td = document.createElement("td");
          const val = getter(o);
          td.textContent = val == null || val === "" ? "Not provided" : String(val);
          tr.append(td);
        });
        tbody.append(tr);
      });
      table.append(tbody);
      content.append(table);
      const note = document.createElement("p");
      note.className = "review-note";
      note.textContent = "Comparison uses only data present in the returned vehicle offers.";
      content.append(note);
    });
  }

  function updateCompareBar() {
    const bar = document.getElementById("compare-bar");
    const count = document.getElementById("compare-count");
    const open = document.getElementById("compare-open");
    if (!bar || !count || !open) return;
    const n = comparedOffers.size;
    bar.hidden = n === 0;
    count.textContent = `${n} selected`;
    open.disabled = n < 2;
    open.textContent = n < 2 ? "Select one more" : `Compare ${n} vehicles`;
  }

  function renderOffers(ev) {
    const offers = (ev.offers || []).slice(0, 5);
    if (!offers.length) return;
    comparedOffers = new Map();
    carsWrap.hidden = false;
    carsSub.textContent = [ev.station?.title, ev.rental_days ? `${ev.rental_days} ${ev.rental_days === 1 ? "day" : "days"}` : ""].filter(Boolean).join(" · ");
    carsEl.replaceChildren();
    offers.forEach((o, i) => {
      const card = document.createElement("article");
      const offerKey = String(o.offer_id || o.id || o.title || `offer-${i}`);
      card.dataset.offerId = offerKey;
      card.className = "car-card" + (i === 0 ? " rec" : "");
      const title = (o.title || "Rental vehicle").replace(/ or similar/i, "");
      const perDay = o.per_day ?? (o.days && o.total != null ? Number(o.total) / Number(o.days) : null);
      const features = offerFeatures(o);
      const why = (o.reasons || []).filter(Boolean);
      const meta = [o.subtitle, o.body_style || o.bucket, o.transmission].filter(Boolean).join(" · ");
      const totalText = o.total != null ? money(o.total, o.currency) : "Price unavailable";
      const dailyText = perDay != null ? money(perDay, o.currency) : null;
      card.innerHTML = `
        ${i === 0 ? '<span class="badge">Best match</span>' : ""}
        <div class="car-img loading">${carImg(o)}</div>
        <div><h3 class="car-title">${esc(title)}</h3><p class="car-meta">${esc(meta)}</p></div>
        <div class="car-specs">${features.map((f) => `<span>${esc(f)}</span>`).join("")}</div>
        ${why.length ? `<p class="car-why">${esc(why[0])}</p>` : '<p class="car-why">Offer details from the SIXT vehicle search.</p>'}
        <div class="car-foot">
          <div class="car-price">${dailyText || totalText}<small>${dailyText ? `per day · ${totalText} total` : "rental total"}</small></div>
          <div class="car-actions">
            <button type="button" class="car-details">Details</button>
            <button type="button" class="car-compare" aria-pressed="false">Compare</button>
            <button type="button" class="car-pick">${i === 0 ? "Choose car" : "Select"}</button>
          </div>
        </div>`;
      card.style.animationDelay = `${i * 70}ms`;
      const box = card.querySelector(".car-img");
      const img = box.querySelector("img");
      const done = () => box.classList.remove("loading");
      if (img) {
        img.addEventListener("load", () => { done(); img.classList.add("in"); });
        img.addEventListener("error", () => { box.innerHTML = carSvg(o); done(); });
        if (img.complete && img.naturalWidth) { done(); img.classList.add("in"); }
      } else done();
      card.querySelector(".car-details").addEventListener("click", () => showVehicleDetails(o));
      const compareButton = card.querySelector(".car-compare");
      compareButton.addEventListener("click", () => {
        if (comparedOffers.has(offerKey)) {
          comparedOffers.delete(offerKey);
          compareButton.setAttribute("aria-pressed", "false");
          compareButton.textContent = "Compare";
        } else if (comparedOffers.size < 3) {
          comparedOffers.set(offerKey, o);
          compareButton.setAttribute("aria-pressed", "true");
          compareButton.textContent = "Selected";
        } else {
          compareButton.title = "Compare up to three vehicles";
        }
        updateCompareBar();
      });
      card.querySelector(".car-pick").addEventListener("click", () => {
        if (typeof submitUtterance === "function") submitUtterance(`I'll take the ${title}`);
      });
      carsEl.append(card);
    });
    updateCompareBar();
    const compareOpen = document.getElementById("compare-open");
    if (compareOpen && !compareOpen.dataset.bound) {
      compareOpen.dataset.bound = "1";
      compareOpen.addEventListener("click", showComparison);
    }
    if (typeof setActivity === "function") setActivity(`${offers.length} vehicle ${offers.length === 1 ? "offer" : "offers"} returned`);
  }
  const WX = { sunny: "☀️", clear: "☀️", cloudy: "⛅", overcast: "☁️", rain: "🌧", snow: "❄️", fog: "🌫", storm: "⛈" };

  // Munich weather is a visual atmosphere for the vehicle cut-outs. The frontend
  // supports a backend event/API, a browser Open-Meteo fallback, and URL overrides
  // (?weather=rain|snow|fog|sun) for deterministic demo/review screenshots.
  const MUNICH_WEATHER_URL = "https://api.open-meteo.com/v1/forecast?latitude=48.1372&longitude=11.5756&current=temperature_2m,weather_code,is_day&timezone=Europe%2FBerlin";
  const munichWeatherEl = document.getElementById("munich-weather");
  const munichWeatherCopy = document.getElementById("munich-weather-copy");
  const munichWeatherIcon = munichWeatherEl?.querySelector(".munich-weather-icon");
  const WMO_LABELS = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Freezing fog", 51: "Drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Freezing drizzle", 57: "Freezing drizzle", 61: "Light rain", 63: "Rain", 65: "Heavy rain",
    66: "Freezing rain", 67: "Heavy freezing rain", 71: "Light snow", 73: "Snow", 75: "Heavy snow",
    77: "Snow grains", 80: "Rain showers", 81: "Rain showers", 82: "Heavy showers",
    85: "Snow showers", 86: "Heavy snow showers", 95: "Thunderstorm", 96: "Thunderstorm", 99: "Thunderstorm"
  };
  const WMO_RAIN = new Set([51,53,55,56,57,61,63,65,66,67,80,81,82,95,96,99]);
  const WMO_SNOW = new Set([71,73,75,77,85,86]);
  let backendWeatherReceived = false;

  function weatherPresentation(code, isDay) {
    if (WMO_SNOW.has(code)) return { mode: "snow", icon: "❄️", label: WMO_LABELS[code] || "Snow" };
    if (code === 45 || code === 48) return { mode: "fog", icon: "🌫️", label: WMO_LABELS[code] || "Fog" };
    if (WMO_RAIN.has(code)) return { mode: "rain", icon: "🌧️", label: WMO_LABELS[code] || "Rain" };
    if (isDay && code <= 2) return { mode: "sun", icon: "☀️", label: WMO_LABELS[code] || "Sunshine" };
    return { mode: "neutral", icon: code === 3 ? "☁️" : "🌙", label: WMO_LABELS[code] || "Current conditions" };
  }

  function normalizeWeather(data = {}) {
    const raw = data.condition ?? data.weather ?? data.mode ?? data.description ?? data.weather_code ?? data.code;
    const code = Number(raw);
    if (raw !== undefined && raw !== null && raw !== "" && Number.isFinite(code)) {
      return weatherPresentation(code, data.is_day === true || Number(data.is_day) === 1);
    }
    const value = String(raw || "neutral").toLowerCase();
    if (/snow|sleet|blizzard|ice pellet/.test(value)) return { mode: "snow", icon: "❄️", label: data.label || "Snow" };
    if (/fog|mist|haze/.test(value)) return { mode: "fog", icon: "🌫️", label: data.label || "Fog" };
    if (/rain|drizzle|shower|storm|thunder/.test(value)) return { mode: "rain", icon: "🌧️", label: data.label || "Rain" };
    if (/sun|sunny|sunshine/.test(value)) return { mode: "sun", icon: "☀️", label: data.label || "Sunny" };
    if (/clear|fair/.test(value)) {
      const daytime = data.is_day === undefined || data.is_day === true || Number(data.is_day) === 1;
      return daytime ? { mode: "sun", icon: "☀️", label: data.label || "Clear sky" }
        : { mode: "neutral", icon: "🌙", label: data.label || "Clear night" };
    }
    if (/cloud|overcast/.test(value)) return { mode: "neutral", icon: "☁️", label: data.label || "Cloudy" };
    return { mode: "neutral", icon: "🌙", label: data.label || "Current conditions" };
  }

  function applyMunichWeather(data = {}, source = "backend") {
    if (!carsWrap || !munichWeatherEl || !munichWeatherCopy || !munichWeatherIcon) return;
    const presentation = normalizeWeather(data);
    const mode = presentation.mode;
    carsWrap.dataset.weather = mode;
    munichWeatherEl.dataset.weather = mode;
    munichWeatherIcon.textContent = presentation.icon;
    const temp = data.temperature_c ?? data.temperature_2m ?? data.temperature;
    const temperature = temp !== undefined && temp !== null && Number.isFinite(Number(temp)) ? ` · ${Math.round(Number(temp))}°C` : "";
    const place = String(data.location || data.city || "Munich").toUpperCase();
    const sourceLabel = source === "backend" ? "LIVE" : source === "demo" ? "PREVIEW" : "LIVE";
    munichWeatherCopy.textContent = `${place} · ${presentation.label.toUpperCase()}${temperature}`;
    munichWeatherEl.dataset.source = sourceLabel.toLowerCase();
    munichWeatherEl.title = `${sourceLabel} weather visualisation · decorative vehicle atmosphere only`;
    munichWeatherEl.hidden = false;
  }

  // Public frontend contract for the existing app/backend integration.
  // Backend may call window.SIXTWeatherUI.set(data) or dispatch sixt:munich-weather.
  window.SIXTWeatherUI = {
    set(data) {
      backendWeatherReceived = true;
      applyMunichWeather(data || {}, "backend");
    },
    preview(condition) {
      applyMunichWeather({ condition, location: "Munich" }, "demo");
    },
    clear() {
      carsWrap.dataset.weather = "neutral";
      munichWeatherEl.hidden = true;
    },
  };
  window.addEventListener("sixt:munich-weather", (event) => window.SIXTWeatherUI.set(event.detail || {}));

  async function refreshMunichWeather() {
    if (!munichWeatherEl || backendWeatherReceived) return;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(MUNICH_WEATHER_URL, { signal: controller.signal, cache: "no-store" });
      if (!response.ok) throw new Error(`weather service returned ${response.status}`);
      const payload = await response.json();
      const current = payload.current;
      if (!current || !Number.isFinite(Number(current.weather_code))) throw new Error("current weather unavailable");
      // A backend update arriving while the request was in flight always wins.
      if (backendWeatherReceived) return;
      applyMunichWeather({
        weather_code: Number(current.weather_code),
        is_day: Number(current.is_day) === 1,
        temperature_2m: current.temperature_2m,
        location: "Munich",
      }, "open-meteo");
    } catch (error) {
      // Do not invent a condition when the live weather source is unavailable.
      if (!backendWeatherReceived && !new URLSearchParams(location.search).has("weather")) {
        carsWrap.dataset.weather = "neutral";
        munichWeatherEl.hidden = true;
      }
      console.info("Munich weather visualisation unavailable", error);
    } finally {
      clearTimeout(timeout);
    }
  }

  const weatherOverride = new URLSearchParams(location.search).get("weather");
  if (["rain", "snow", "fog", "sun"].includes(weatherOverride)) {
    applyMunichWeather({ condition: weatherOverride, location: "Munich" }, "demo");
  } else {
    refreshMunichWeather();
    window.setInterval(refreshMunichWeather, 10 * 60 * 1000);
  }

  function chip(html, warn) {
    const c = document.createElement("span");
    c.className = "chip" + (warn ? " warn" : "");
    c.innerHTML = html;
    chipsEl.append(c);
  }

  function renderContext(ev) {
    const ctx = ev.context || {};
    const munichWeather = ctx.munich_weather || ctx.munichWeather || ctx.current_weather?.munich;
    if (munichWeather) window.SIXTWeatherUI.set(munichWeather);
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

  // ---------- Concierge moments: proactive messages (flight delay, arrival...) with explicit consent buttons ----------
  const pad = (n) => String(n).padStart(2, "0");
  const hhmm = (iso) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? "" : `${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  function submitAsCustomer(text) {
    const input = document.getElementById("utterance");
    const form = document.getElementById("composer");
    if (!input || !form) return;
    input.value = text;
    form.requestSubmit();
  }
  function dismissMoment() {
    const el = document.getElementById("moment");
    if (!el) return;
    el.classList.add("out");
    setTimeout(() => el.remove(), 320);
  }
  function showMoment(ev) {
    document.getElementById("moment")?.remove();
    const el = document.createElement("aside");
    el.id = "moment";
    el.className = "moment";
    el.setAttribute("role", "status");
    const simulated = ev.simulated || ev.data?.simulated;
    const move = (ev.actions || []).find((a) => a.id === "shift_pickup" && a.pickup_at);
    const booked = ev.kind === "booking_confirmed";
    const buttons = [];
    if (move) {
      buttons.push(`<button type="button" class="moment-yes" data-say="Yes, please move my pickup to ${esc(hhmm(move.pickup_at))}.">Yes, move pickup to ${esc(hhmm(move.pickup_at))}</button>`);
      buttons.push(`<button type="button" class="moment-no" data-say="No, keep my pickup time as it is.">Keep it</button>`);
    } else if (booked) {
      buttons.push(`<a class="moment-yes" href="/trip">Open My journey</a>`);
    } else if (ev.kind === "pickup_guidance") {
      buttons.push(`<a class="moment-yes" href="/trip#find">Find my car</a>`);
    }
    el.innerHTML = `
      <div class="moment-head"><span class="moment-dot"></span><b>${esc(ev.title || "Update from your concierge")}</b>
        ${simulated ? '<span class="moment-sim">Simulated demo data</span>' : ""}
        <button type="button" class="moment-x" aria-label="Dismiss">×</button></div>
      <p>${esc(ev.body || ev.speak || "")}</p>
      ${buttons.length ? `<div class="moment-actions">${buttons.join("")}</div>` : ""}
      ${move ? '<small>Your booking only changes if you say yes.</small>' : ""}`;
    el.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      if (b.classList.contains("moment-x")) return dismissMoment();
      if (b.dataset.say) { submitAsCustomer(b.dataset.say); dismissMoment(); }
    });
    document.body.append(el);
  }

  document.getElementById("composer")?.addEventListener("submit", dismissMoment, true);
  let scrolledToCars = false;
  const base = window.onEvent;
  window.onEvent = function (ev) {
    try {
      inspect(ev);
      if (["turn_started", "offers", "draft", "trip", "speech"].includes(ev.type) && ev.type !== "ready") document.body.dataset.chat = "on";
      if (ev.type === "reset" || (ev.type === "ready" && !(ev.trip?.pickup_location || ev.trip?.destination || ev.draft?.pickup_location))) {
        delete document.body.dataset.chat;
        scrolledToCars = false;
        document.getElementById("moment")?.remove();
      }
      if (ev.type === "notification") showMoment(ev);
      if (ev.type === "confirmed") showMoment({ kind: "booking_confirmed", title: "You're booked", simulated: !!ev.simulated,
        body: ev.simulated ? "Your reservation is confirmed as a simulated demo reservation. Check-in, pickup and return are one tap away."
          : "Your reservation is confirmed. Check-in, pickup guidance, your digital key and return are all in My journey." });
      if (ev.type === "turn_started") delete document.body.dataset.decision;
      if (ev.type === "offers" && (ev.offers || []).length && !scrolledToCars) {
        scrolledToCars = true;
        setTimeout(() => carsWrap.scrollIntoView({ behavior: "smooth", block: "start" }), 700);
      }
      if (ev.type === "booking_summary" || (ev.type === "offers" && (ev.offers || []).length)) document.body.dataset.decision = "on";
      if ((ev.type === "trip" || ev.type === "ready") && ev.trip) lastTrip = ev.trip;
      const tripView = ev.trip || ev.draft || null;
      if (tripView?.selected_offer) renderSelectedVehicle(tripView.selected_offer);
      else if (ev.type === "reset" || (ev.type === "ready" && tripView)) clearSelectedVehicle();
      if (ev.type === "confirmed") saveBooking(ev.confirmation_number, ev.simulated, ev.source);
      if (ev.type === "offers") renderOffers(ev);
      else if (ev.type === "context") renderContext(ev);
      else if (ev.type === "ready" || (ev.type === "draft" && !ev.draft?.pickup_location && !ev.draft?.destination)) {
        if (ev.type === "ready") {
          if (!tripView?.selected_offer) carsWrap.hidden = true;
          chipsEl.replaceChildren();
        }
      }
    } catch (e) { console.error("ui", e); }
    return base(ev);
  };
  document.getElementById("reset")?.addEventListener("click", () => {
    carsWrap.hidden = true;
    clearSelectedVehicle();
    chipsEl.replaceChildren();
    const sid = localStorage.getItem("sixt-session-id");
    if (sid) localStorage.removeItem(`sixt-trip-progress:${sid}`);
  });
})();
