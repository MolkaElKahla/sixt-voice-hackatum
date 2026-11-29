/* Journey lifecycle for /trip: timeline, digital check-in, guided pickup inspection, branch route, AR parking guidance,
   digital key, companion notifications, return inspection and the finish screen.

   Honesty rules (also shown in the UI):
   - Booking data is real when it comes from a confirmed session; /trip?demo=1 uses a fixed, labelled demo reservation.
   - Everything after the booking (documents, inspection analysis, parking spot, key, traffic/weather events) is a
     simulation and is labelled "Simulated". Nothing is uploaded, stored or verified by an identity or vehicle service.
   - Inspection "AI results" are deterministic illustrations. No damage-detection model is running.
   - The digital key is a visual simulation; there is no connection to SIXT's vehicle access systems.
   Depends on the inline script of trip.html (D, state, save, show, say, toast, fmt, img, render...) and JourneyArt. */
(() => {
  "use strict";
  const q = new URLSearchParams(location.search);
  const DEMO = q.get("demo") === "1";
  const useCam = q.get("cam") === "1";
  const $q = (s, r = document) => r.querySelector(s);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const pad = (n) => String(n).padStart(2, "0");
  const nowT = () => { const d = new Date(); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  const SPEED = Math.max(0.5, Math.min(4, parseFloat(q.get("speed")) || 1)); // ?speed=2 shortens the pauses (recording / rehearsal)
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms / SPEED));
  const hhmm = (iso) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? "" : `${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  const shift = (iso, min) => { const d = new Date(iso); d.setMinutes(d.getMinutes() + min); return d.toISOString().slice(0, 16); };
  const Art = window.JourneyArt;

  if (DEMO && q.get("reset") === "1") { localStorage.removeItem(progressKey); location.replace("/trip?demo=1"); return; }

  /* ------------------------------------------------------------------ state */
  const DEFAULTS = { pre: 0, loc: 0, ar: 0, ret: 0, fin: 0, docs: {}, at: {}, notes: {} };
  for (const k of Object.keys(DEFAULTS)) if (!(k in state)) state[k] = DEFAULTS[k];

  const DEMO_JOURNEY = {
    checklist: [
      { id: "online_checkin", title: "Digital check-in", detail: "Licence, ID and agreement, all simulated in this demo.", simulated: true },
      { id: "licence", title: "Driving licence", detail: "Bring a valid driving licence for every driver; held for at least one year." },
      { id: "id", title: "ID card or passport", detail: "Required for the main driver." },
      { id: "card", title: "Credit card in the driver's name", detail: "Payment is at pickup; a deposit is blocked on the card." },
      { id: "pet", title: "Pet travel kit", detail: "Crate or harness for the dog, and a blanket for the boot." },
    ],
    pickup: {
      instruction: "Your car is in the rental car park, level 3, spot 52 (plate M-SX 4821). Collect the key at the SIXT desk, or use the SIXT app's digital key if it's offered. From arrivals, follow the 'Car Rental / Mietwagen' signs to the SIXT desk.",
      assignment: { parking: "the rental car park, level 3", spot: "52", plate: "M-SX 4821", simulated: true, source: "simulated assignment (demo)",
        walk: "From arrivals, follow the 'Car Rental / Mietwagen' signs to the SIXT desk." },
      station: { title: "Munich Airport", lat: 48.3539, lon: 11.7873 },
    },
    return: { return_station: "Munich Airport", return_at: "2026-12-06T16:00", leave_destination_by: "2026-12-06T07:45",
      fuel: "Return with the same fuel level as at pickup (or book the refuelling service).",
      checklist: ["remove personal items", "photos of the car at return", "keys to the SIXT desk or key box"] },
  };
  function seedDemo() {
    D = { confirmation: "DEMO-4821", status: "confirmed", stage: "preparation", source: "demo",
      offer: { title: "BMW 520 Touring or similar", body_style: "Wagon", subtitle: "Wagon", transmission: "automatic",
        images: { large: "https://www.sixt.com/fileadmin2/files/global/sideview/user_upload/fleet/png/1050x600/bmw-5-touring-stw-black-2024.png" } },
      pickup_location: "Munich Airport", dropoff_location: "Munich Airport", destination: "Florence, Italy",
      pickup_at: "2026-12-04T10:00", dropoff_at: "2026-12-06T16:00", reservation: { simulated: true, source: "demo" },
      summary: { total_display: "106.23 EUR" } };
    window.loadLiveJourney = async () => {};
    renderBookingData();
    renderLiveJourney(DEMO_JOURNEY);
    $("#dataStatus").textContent = "Demo journey · simulated reservation";
    $("#dataStatus").className = "pill warn";
    $("#sub").textContent = "A deterministic demo journey: one fixed, simulated reservation, then every stage from check-in to return.";
    $("#tripNotice").textContent = "Demo journey: a fixed, simulated reservation. Every stage after booking is a labelled simulation.";
  }

  const confirmed = () => D.status === "confirmed";
  const assign = () => (liveJourney && liveJourney.pickup && liveJourney.pickup.assignment) || null;
  const levelOf = (a) => (a && a.parking && (a.parking.match(/level\s+(\w+)/i) || [])[1]) || "3";
  const zoneOf = (a) => "ABCD"[(Number(a && a.spot) || 0) % 4];
  const branch = () => {
    const s = (liveJourney && liveJourney.pickup && liveJourney.pickup.station) || {};
    return { title: s.title || D.pickup_location || "SIXT branch", lat: s.lat, lon: s.lon };
  };
  const reservationId = () => D.confirmation || "—";
  const vehicleName = () => (D.offer && D.offer.title ? D.offer.title.replace(/ or similar/i, "") : "your car");

  /* ------------------------------------------------------------------ steps / timeline */
  const STEPS = [
    { k: "book", t: "Reservation", sub: "Confirmed", done: () => confirmed() },
    { k: "check", t: "Check-in", sub: "Documents", done: () => !!(state.lic && state.id && state.agr) },
    { k: "insp", t: "Pickup inspection", sub: "10 views", done: () => !!state.pre },
    { k: "loc", t: "Find branch", sub: "Route", done: () => !!state.loc },
    { k: "ar", t: "Find your car", sub: "AR guidance", done: () => !!state.ar },
    { k: "key", t: "Digital key", sub: "Unlock", done: () => !!state.unlock },
    { k: "ret", t: "Return", sub: "Inspection", done: () => !!state.ret },
    { k: "fin", t: "Complete", sub: "Summary", done: () => !!state.fin },
  ];
  const firstOpen = () => { const i = STEPS.findIndex((s) => !s.done()); return i < 0 ? STEPS.length : i; };
  const doneAt = (k) => (state.at && state.at[k]) || "";

  function complete(k) {
    state.at = state.at || {};
    if (!state.at[k]) state.at[k] = nowT();
    save();
    refresh();
    const n = $q(`.jx-n[data-k="${k}"]`);
    if (n) { n.classList.add("flash"); setTimeout(() => n.classList.remove("flash"), 900); }
  }

  function timelineHTML() {
    const cur = firstOpen();
    const c = STEPS.filter((s) => s.done()).length;
    const pct = c === 0 ? 0 : c >= STEPS.length ? 1 : (c - 1 + 0.5) / (STEPS.length - 1);
    return `<div class="jx-tl-row"><div class="jx-tl-fill" style="width:calc((100% - 100% / 8) * ${pct.toFixed(3)})"></div>${STEPS.map((s, i) => {
      const d = s.done();
      return `<div class="jx-n ${d ? "done" : i === cur ? "cur" : ""}" data-k="${s.k}"><i>${d ? "✓" : i + 1}</i><b>${s.t}</b><small>${d ? esc(doneAt(s.k) || "Done") : i === cur ? "Next up" : s.sub}</small></div>`;
    }).join("")}</div>`;
  }

  const NEXT = {
    book: () => ({ h: "Book your car first.", p: "Talk to Hey SIXT and confirm a booking. Your journey starts the moment it is confirmed.", cta: "Open booking", href: "/" }),
    check: () => ({ h: "Check in in three quick steps.", p: "Driving licence, ID and agreement. It takes about a minute and saves the queue at the counter.", cta: "Start check-in", go: () => { show("check"); setTimeout(autoNextDoc, 350); } }),
    insp: () => ({ h: "Document the car before you leave.", p: "Ten guided views. Point, tap the shutter, and the next angle appears by itself.", cta: "Start pickup inspection", go: () => show("hand") }),
    loc: () => ({ h: "Let's get you to the branch.", p: `Share your location and I'll find the best way to ${branch().title}.`, cta: "Find my branch", go: () => show("find") }),
    ar: () => { const a = assign(); return { h: "Now, let's find your car.", p: a ? `Level ${levelOf(a)} · Zone ${zoneOf(a)} · Spot ${a.spot} (simulated demo assignment).` : "Your exact spot is assigned at the desk.", cta: "Start AR navigation", go: () => { show("find"); setTimeout(openAR, 250); } }; },
    key: () => ({ h: "Your phone is the key.", p: `Simulated digital key for reservation ${reservationId()}.`, cta: "Open digital key", go: () => show("key") }),
    ret: () => ({ h: "Ready to hand the car back?", p: "A guided return inspection of 12 views, compared with your pickup record.", cta: "Return the vehicle", go: () => show("ret") }),
    fin: () => ({ h: "That's the whole journey.", p: "Your summary is ready.", cta: "See my summary", go: () => show("done") }),
  };

  function renderTop() {
    const tl = $q("#jxTl");
    if (!tl) return;
    tl.querySelector(".jx-tl-body").innerHTML = timelineHTML();
    const key = (STEPS[firstOpen()] || { k: "fin" }).k;
    const n = (NEXT[key] || NEXT.fin)();
    const box = $q("#jxNext");
    box.innerHTML = `<div><span class="jx-sim">${confirmed() ? "Next up" : "Not booked yet"}</span><h2 style="margin-top:14px">${esc(n.h)}</h2><p>${esc(n.p)}</p></div>
      ${n.href ? `<a class="jx-cta" href="${n.href}">${esc(n.cta)}</a>` : `<button type="button" class="jx-cta" id="jxGo">${esc(n.cta)}</button>`}`;
    const go = $q("#jxGo");
    if (go) go.onclick = n.go;
    // hero chips
    const status = $q("#pillStatus");
    if (status && confirmed()) status.textContent = key === "fin" || firstOpen() >= STEPS.length ? "Journey complete" : "Booked";
  }

  /* ------------------------------------------------------------------ companion notifications */
  const NOTES = {
    pre: { ic: "🌧", src: "Simulated · traffic & weather", text: () => `Just a heads-up: traffic is building up and rain is expected. Your pickup is at ${hhmm(D.pickup_at)}. I'd leave around ${hhmm(shift(D.pickup_at, -45))} to avoid rushing.` },
    guide: { ic: "📍", src: "From your booking", text: () => (liveJourney && liveJourney.pickup && liveJourney.pickup.instruction) || "" },
    trip: { ic: "☔", src: "Simulated · route weather", text: () => "There's some rain along your route. Take it easy through that section." },
    ret: { ic: "🏁", src: "Estimated · route + buffer", text: () => `Your return is scheduled for ${hhmm(D.dropoff_at)}. I've worked out a sensible departure time, with a buffer: I'd leave around ${leaveBy()}.` },
  };
  function leaveBy() {
    const r = liveJourney && liveJourney.return;
    if (r && r.leave_destination_by) return hhmm(r.leave_destination_by);
    return hhmm(shift(D.dropoff_at, -(7 * 60 + 30 + 45)));
  }
  function renderFeed() {
    const box = $q("#jxFeed");
    if (!box) return;
    const ids = Object.keys(state.notes || {}).filter((k) => NOTES[k]).sort((a, b) => String(state.notes[b]).localeCompare(String(state.notes[a])) || 0);
    box.innerHTML = ids.length ? ids.map((id) => {
      const n = NOTES[id], t = n.text();
      if (!t) return "";
      const sim = !/^From your booking/.test(n.src);
      return `<div class="jx-note"><div class="ic">${n.ic}</div><div><p>${esc(t)}</p><div class="meta"><span class="jx-sim ${sim ? "" : "live"}">${esc(n.src.split(" · ")[0])}</span><span>${esc(n.src.split(" · ")[1] || "")}</span><span>· ${esc(state.notes[id])}</span></div></div></div>`;
    }).join("") : '<p class="jx-empty">Your concierge will tell you when something matters. Nothing to report right now.</p>';
  }
  function pushNote(id, voice) {
    if (!NOTES[id] || state.notes[id]) return;
    const text = NOTES[id].text();
    if (!text) return;
    state.notes[id] = nowT();
    save();
    renderFeed();
    moment(NOTES[id], text);
    if (voice) say(text);
  }
  function moment(n, text) {
    $q("#moment")?.remove();
    const el = document.createElement("aside");
    el.id = "moment";
    el.className = "moment";
    el.innerHTML = `<div class="moment-head"><span class="moment-dot"></span><b>Your concierge</b><span class="moment-sim">${esc(n.src.split(" · ")[0])}</span><button type="button" class="moment-x" aria-label="Dismiss">×</button></div><p>${esc(text)}</p>`;
    el.querySelector(".moment-x").onclick = () => el.remove();
    document.body.append(el);
    setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 350); }, 9000);
  }

  /* ------------------------------------------------------------------ navigation */
  function buildNav() {
    const nav = $q("#nav");
    const tabs = [["trip", "🏠", "Trip"], ["check", "✅", "Check-in"], ["hand", "📸", "Inspect"], ["find", "📍", "Find car"], ["key", "🔑", "Key"], ["ret", "🏁", "Return"]];
    nav.innerHTML = tabs.map(([v, i, t]) => `<button type="button" data-v="${v}"${v === "trip" ? ' class="on"' : ""}><i>${i}</i>${t}</button>`).join("");
    nav.querySelectorAll("button").forEach((b) => (b.onclick = () => show(b.dataset.v)));
    const base = window.show;
    window.show = (v) => {
      base(v);
      onShow(v);
    };
  }
  function onShow(v) {
    $q("#moment") && v !== "trip" && $q("#moment").remove();
    if (v === "ret") { renderRet(); if (state.unlock) pushNote("ret"); }
    if (v === "done") renderDone();
    if (v === "check") renderCheck();
    if (v === "hand") renderHand();
    if (v === "find") renderFind();
    if (v === "key") renderKey();
    scrollTo(0, 0);
  }
  function markNav() {
    const done = { check: STEPS[1].done(), hand: STEPS[2].done(), find: STEPS[4].done(), key: STEPS[5].done(), ret: STEPS[6].done(), trip: STEPS[7].done() };
    document.querySelectorAll("#nav button").forEach((b) => b.classList.toggle("done", !!done[b.dataset.v]));
  }

  /* ------------------------------------------------------------------ top of the trip view */
  function buildTop() {
    const hero = $q("#v-trip > .card:nth-of-type(1)");
    const sec = document.createElement("section");
    sec.className = "jx-top";
    sec.innerHTML = `<div class="jx-card jx-tl" id="jxTl"><h3>Your journey</h3><div class="jx-tl-body"></div></div>
      <div class="jx-card jx-next" id="jxNext"></div>
      <div class="jx-card"><h3>Your concierge</h3><div class="jx-feed" id="jxFeed"></div></div>`;
    hero.after(sec);
    const stepper = $q(".stepper");
    if (stepper) stepper.style.display = "none"; // superseded by the 8-step timeline
  }

  /* ------------------------------------------------------------------ check-in */
  const DOCS = {
    lic: { title: "Driving licence", icon: "🪪", sample: "lic", verify: "Checking licence validity…", ok: "Driving licence verified (simulated)",
      fields: [["Full name", "Alex Sample-Demo"], ["Date of birth", "01.01.1990"], ["Licence number", "DEMO-000-0000"], ["Valid until", "31.12.2099"]] },
    id: { title: "Identity document", icon: "🛂", sample: "id", verify: "Matching identity to your licence…", ok: "Identity matched (simulated)",
      fields: [["Full name", "Alex Sample-Demo"], ["Date of birth", "01.01.1990"], ["Document number", "DEMO-ID-0000"], ["Nationality", "Fictional State"]] },
  };

  function buildCheck() {
    const sec = $q("#v-check");
    $q("#ciList").style.display = "none";
    $q("#ciGo").style.display = "none";
    $q(".lead", sec).textContent = "Three quick steps, no queue at the counter. This is a simulated check-in: nothing is uploaded, verified or stored.";
    const wrap = document.createElement("div");
    wrap.id = "jxDocs";
    sec.insertBefore(wrap, $q("#ciList"));
    // document sheet
    const m = document.createElement("div");
    m.className = "jx-modal";
    m.id = "jxDoc";
    m.innerHTML = `<div class="jx-sheet"><div class="jx-sheet-head"><h2 id="jxDocT"></h2><span class="jx-sim">Simulated · nothing is uploaded</span><button type="button" class="close x" id="jxDocX" style="position:static">Close</button></div>
      <div class="jx-sheet-body"><div class="jx-prev" id="jxPrev"></div><div class="jx-fields" id="jxFields"></div></div></div>`;
    document.body.append(m);
    $q("#jxDocX").onclick = () => closeDoc();
    // agreement
    const sheet = $q("#agree .sheet");
    sheet.insertAdjacentHTML("afterbegin", `<div class="jx-stamp" id="jxStamp"><div><div class="big">✓</div><b style="font:700 22px Manrope">Agreement signed</b><p class="fine" style="margin-top:8px">Simulated · not a real rental agreement</p></div></div>`);
    $q("#signOk").onclick = finishAgreement;
    $q("#signNo").onclick = () => $q("#agree").classList.remove("on");
  }

  const docsDone = () => [state.lic, state.id, state.agr].filter(Boolean).length;
  function renderCheck() {
    const w = $q("#jxDocs");
    if (!w) return;
    const next = !state.lic ? "lic" : !state.id ? "id" : !state.agr ? "agr" : null;
    const card = (k, icon, title, desc, done, detail) => `<div class="jx-doc ${done ? "done" : next === k ? "next" : ""}"><div class="ico2">${done ? "✓" : icon}</div>
      <div><b>${title}</b><small>${desc}</small>${done && detail ? `<div class="fields">${detail}</div>` : ""}</div>
      ${done ? '<span class="jx-sim live">Verified · simulated</span>' : `<button type="button" class="jx-cta ${next === k ? "" : "ghost"}" data-doc="${k}">${next === k ? "Start" : "Open"}</button>`}</div>`;
    const det = (k) => { const d = state.docs[k]; return d ? `<span>${esc(d.name)}</span><span>Born ${esc(d.dob)}</span><span>${esc(k === "lic" ? "Licence valid" : "Identity matched")}</span>` : ""; };
    w.innerHTML = `<div class="jx-banner">🔒 Simulated check-in. Sample documents carry a "DEMO — NOT VALID" watermark. Nothing leaves your browser and no identity service is contacted.</div>
      <div class="jx-progress"><b style="font:700 15px Manrope">${docsDone()} of 3 complete</b><div class="jx-bar"><i style="width:${(docsDone() / 3) * 100}%"></i></div></div>
      <div class="jx-docs">${card("lic", "🪪", "Driving licence", "Upload, take a photo or use the demo licence. Details are extracted and checked (simulated).", !!state.lic, det("lic"))}
      ${card("id", "🛂", "Identity document", "ID card or passport, matched against your licence (simulated).", !!state.id, det("id"))}
      ${card("agr", "✍️", "Rental agreement", "Review the summary and sign with your finger or mouse.", !!state.agr, state.agr ? "<span>Signed</span><span>Simulated, not a real agreement</span>" : "")}</div>`;
    w.querySelectorAll("[data-doc]").forEach((b) => (b.onclick = () => (b.dataset.doc === "agr" ? startAgreement() : openDoc(b.dataset.doc))));
    render();
  }
  function autoNextDoc() {
    if (!state.lic) openDoc("lic");
    else if (!state.id) openDoc("id");
    else if (!state.agr) startAgreement();
  }

  let docRun = 0;
  function closeDoc() { docRun++; stopCam(); $q("#jxDoc").classList.remove("on"); }
  function openDoc(kind) {
    const cfg = DOCS[kind];
    const run = ++docRun;
    $q("#jxDocT").textContent = cfg.title;
    $q("#jxDoc").classList.add("on");
    $q("#jxPrev").className = "jx-prev";
    $q("#jxPrev").innerHTML = '<div class="empty">Choose how to add your document.<br>The demo licence is a fictional sample.</div>';
    const f = $q("#jxFields");
    f.innerHTML = `<div class="jx-choices">
        <button type="button" class="jx-cta" id="jxUseDemo">Use the demo ${kind === "lic" ? "licence" : "identity card"}</button>
        <button type="button" class="jx-cta ghost" id="jxUpload">Upload an image…</button>
        <button type="button" class="jx-cta ghost" id="jxCamera">Use my camera</button>
        <input type="file" id="jxFile" accept="image/*" hidden></div>
      <p class="jx-note-line">Your own image is only previewed here. The details that appear are demo values, not read from your document.</p>`;
    $q("#jxUseDemo").onclick = () => processDoc(kind, run, Art.docCard(cfg.sample), true);
    $q("#jxUpload").onclick = () => $q("#jxFile").click();
    $q("#jxFile").onchange = (e) => {
      const file = e.target.files && e.target.files[0];
      if (file) processDoc(kind, run, `<img alt="Your selected image (preview only)" src="${URL.createObjectURL(file)}">`, false);
    };
    $q("#jxCamera").onclick = () => cameraDoc(kind, run);
  }
  let camStream = null;
  function stopCam() { camStream && camStream.getTracks().forEach((t) => t.stop()); camStream = null; }
  async function cameraDoc(kind, run) {
    try {
      camStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
    } catch (e) {
      $q("#jxFields").insertAdjacentHTML("afterbegin", '<div class="jx-status">Camera unavailable. Use the demo document or upload an image.</div>');
      return;
    }
    const prev = $q("#jxPrev");
    prev.innerHTML = "<video autoplay playsinline muted></video>";
    prev.firstChild.srcObject = camStream;
    $q("#jxFields").innerHTML = '<button type="button" class="jx-cta" id="jxSnap">Capture document</button><p class="jx-note-line">The photo stays in your browser and is not stored.</p>';
    $q("#jxSnap").onclick = () => {
      const v = prev.firstChild, c = document.createElement("canvas");
      c.width = v.videoWidth || 640; c.height = v.videoHeight || 400;
      c.getContext("2d").drawImage(v, 0, 0);
      const url = c.toDataURL("image/jpeg", 0.8);
      stopCam();
      processDoc(kind, run, `<img alt="Camera capture (preview only)" src="${url}">`, false);
    };
  }
  async function processDoc(kind, run, previewHTML, sample) {
    const cfg = DOCS[kind], alive = () => run === docRun;
    stopCam();
    const prev = $q("#jxPrev");
    prev.innerHTML = previewHTML + '<i class="scanline"></i>';
    prev.classList.add("scanning");
    const f = $q("#jxFields");
    f.innerHTML = cfg.fields.map(([l]) => `<div class="jx-field"><small>${l}</small><span>&nbsp;</span></div>`).join("") + '<div class="jx-status" id="jxSt"><i class="jx-spin"></i>Reading the document (simulated extraction)…</div>';
    const boxes = [...f.querySelectorAll(".jx-field")], st = $q("#jxSt");
    for (let i = 0; i < cfg.fields.length; i++) {
      await sleep(520);
      if (!alive()) return;
      boxes[i].classList.add("filled");
      boxes[i].querySelector("span").textContent = cfg.fields[i][1];
    }
    prev.classList.remove("scanning");
    st.innerHTML = `<i class="jx-spin"></i>${cfg.verify}`;
    if (kind === "id") {
      f.insertAdjacentHTML("beforeend", '<div class="jx-match"><i id="jxMatch"></i></div><p class="jx-note-line">Illustrative match score: 98%. No identity service is involved.</p>');
      await sleep(80);
      $q("#jxMatch").style.width = "98%";
    }
    await sleep(1500);
    if (!alive()) return;
    st.className = "jx-status ok";
    st.textContent = "✓ " + cfg.ok + (sample ? "" : " · demo values shown");
    state[kind] = 1;
    state.docs[kind] = { name: cfg.fields[0][1], dob: cfg.fields[1][1], at: nowT() };
    save();
    renderCheck();
    refresh();
    await sleep(1400);
    if (!alive()) return;
    $q("#jxDoc").classList.remove("on");
    autoNextDoc(); // licence -> ID -> agreement, no "Next" button
  }

  function startAgreement() {
    const terms = $q("#terms");
    terms.innerHTML = "<b>Simulated rental agreement</b><br>This is a demonstration of the signing step. It is not a legal document, is not stored by SIXT and does not create or change a rental agreement. The real agreement is reviewed and signed at the SIXT branch or in the SIXT app.<br><br>1. The driver holds a valid licence. 2. The vehicle is returned with the agreed fuel level. 3. Payment is made at pickup.";
    const sheet = $q("#agree .sheet");
    sheet.querySelector(".sum")?.remove();
    terms.insertAdjacentHTML("beforebegin", `<div class="sum"><div><small>Vehicle</small><b>${esc(vehicleName())}</b></div><div><small>Pickup</small><b>${esc(fmt(D.pickup_at))}</b></div><div><small>Reservation</small><b>${esc(reservationId())}</b></div></div>`);
    $q("#jxStamp").classList.remove("on");
    openAgree();
  }
  async function finishAgreement() {
    $q("#jxStamp").classList.add("on");
    state.agr = 1; state.docs.agr = { at: nowT() };
    save();
    await sleep(1500);
    $q("#agree").classList.remove("on");
    $q("#jxStamp").classList.remove("on");
    renderCheck();
    complete("check");
    toast("✓ Check-in complete");
    say("That's check-in done. Next, a quick walk-around of the car.");
    setTimeout(() => show("hand"), 1500);
  }

  /* ------------------------------------------------------------------ inspections */
  const PRE_STEPS = [
    { id: "front", view: "front", title: "Front exterior", say: "Let's quickly document the condition of your car before you leave. Start with the front.", sub: "Stand about three metres in front of the car.", note: "Bumper, grille and headlights look intact." },
    { id: "fl", view: "fl", title: "Front-left corner", say: "Lovely. Now step to the front-left corner.", sub: "Keep the front and the side in the frame.", marks: [{ ref: "scratch-fl", x: 27, y: 68, label: "Light scratch · front-left bumper" }], note: "One light scratch flagged." },
    { id: "left", view: "left", title: "Left side", say: "Walk along the left side.", sub: "Capture both doors and the wheels.", note: "Doors and panels look intact." },
    { id: "rear", view: "rear", title: "Rear", say: "Now the back of the car.", sub: "Include the tailgate and bumper.", note: "Tailgate and bumper look intact." },
    { id: "right", view: "right", title: "Right side", say: "Over to the right side.", sub: "Capture both doors and the wheels.", note: "Doors and panels look intact." },
    { id: "wind", view: "windscreen", title: "Windscreen", say: "Next, the windscreen.", sub: "Stand back so the whole glass is visible.", note: "No chips or cracks found." },
    { id: "wheels", view: "wheels", title: "Wheels and tyres", say: "Now a close look at one wheel and tyre.", sub: "Get close to the rim and the tread.", marks: [{ ref: "curb-fr", x: 65, y: 33, label: "Curb rash · front-right alloy (minor)" }], note: "Tread looks fine. One minor rim mark flagged." },
    { id: "int", view: "interior", title: "Interior front", say: "Let's look inside. Start with the front seats.", sub: "Capture the seats and the dashboard.", note: "Seats and dashboard look clean." },
    { id: "seats", view: "seats", title: "Rear seats", say: "Now the rear seats.", sub: "Capture the whole bench.", note: "Clean, no marks found." },
    { id: "dash", view: "dash", title: "Dashboard and odometer", say: "Last one: the dashboard, so we record the mileage.", sub: "Make sure the odometer is readable.", note: "Odometer 48,213 km · fuel level full.", meta: { km: 48213, fuel: 1 } },
  ];
  const RET_STEPS = [
    { id: "front", view: "front", title: "Front", say: "Let's check the car in. Start with the front.", sub: "Stand about three metres in front.", marks: [{ ref: "scratch-fl", x: 27, y: 68, label: "Light scratch · front-left bumper" }], note: "Front looks the same as at pickup." },
    { id: "left", view: "left", title: "Left side", say: "Now the left side.", sub: "Capture both doors and the wheels.", note: "Doors and panels look intact." },
    { id: "rear", view: "rear", title: "Rear", say: "Now the back.", sub: "Include the tailgate and bumper.", marks: [{ ref: "scuff-rear", x: 70, y: 78, label: "Small scuff · rear bumper" }], note: "A small scuff is flagged here." },
    { id: "right", view: "right", title: "Right side", say: "Over to the right side.", sub: "Capture both doors and the wheels.", note: "Doors and panels look intact." },
    { id: "wheels", view: "wheels", title: "Wheels", say: "Now a wheel and tyre.", sub: "Get close to the rim.", marks: [{ ref: "curb-fr", x: 65, y: 33, label: "Curb rash · front-right alloy (minor)" }], note: "Same rim mark as at pickup." },
    { id: "wind", view: "windscreen", title: "Windscreen", say: "The windscreen next.", sub: "Stand back so the whole glass is visible.", note: "No chips or cracks found." },
    { id: "int", view: "interior", title: "Front seats", say: "Inside now: the front seats.", sub: "Capture the seats and dashboard.", note: "Clean, no marks found." },
    { id: "seats", view: "seats", title: "Rear seats", say: "And the rear seats.", sub: "Capture the whole bench.", note: "Clean, no marks found." },
    { id: "dash", view: "dash", title: "Dashboard", say: "The dashboard, please.", sub: "Capture the full instrument cluster.", note: "Dashboard shows no warnings." },
    { id: "odo", view: "odo", title: "Odometer", say: "Now the odometer.", sub: "Make sure the digits are readable.", note: "Odometer 49,585 km · +1,372 km since pickup.", meta: { km: 49585, fuel: 0.75 } },
    { id: "fuel", view: "fuel", title: "Fuel level", say: "And the fuel level.", sub: "Capture the fuel gauge.", note: "Fuel level 75% (pickup: full).", meta: { km: 49585, fuel: 0.75 } },
    { id: "boot", view: "boot", title: "Boot", say: "Last one: the boot. Please check nothing is left behind.", sub: "Open the boot and capture the load space.", note: "Boot is empty and clean." },
  ];
  const I = { mode: null, steps: [], idx: 0, shots: [], busy: false };

  function buildInspection() {
    const ov = document.createElement("div");
    ov.className = "jx-ov";
    ov.id = "jxInsp";
    ov.innerHTML = `<div class="jx-insp"><div class="jx-insp-main">
        <div class="jx-insp-head"><b id="jxiT"></b><span class="jx-sim">Simulated analysis</span><span class="cnt" id="jxiC"></span><button type="button" class="close" id="jxiX">Close</button></div>
        <div class="jx-view aim" id="jxiV"><div class="pic"><div class="fit" id="jxiFit"></div></div>
          <div class="jx-hud"><div class="grid3"></div><i class="br"></i><i class="br"></i><i class="br"></i><i class="br"></i></div>
          <div class="jx-guide" id="jxiG"></div><div class="jx-scanbar"></div><div class="jx-flash" id="jxiF"></div><div class="jx-result" id="jxiR"></div></div>
        <div class="jx-insp-ctrl"><button type="button" class="shutter" id="jxiS" aria-label="Capture photo"></button><small id="jxiH">Tap the shutter to capture. The next angle follows automatically.</small></div>
      </div><aside class="jx-insp-side"><h4 id="jxiSideT">Capture list</h4><div id="jxiList"></div></aside></div>
      <div class="jx-report" id="jxiRep"></div>`;
    document.body.append(ov);
    $q("#jxiX").onclick = closeInsp;
    $q("#jxiS").onclick = shoot;
    document.addEventListener("keydown", (e) => { if ((e.key === " " || e.key === "Enter") && ov.classList.contains("on") && !$q("#jxiRep").classList.contains("on")) { e.preventDefault(); shoot(); } });
  }
  function closeInsp() { I.busy = false; $q("#jxInsp").classList.remove("on"); I.run = (I.run || 0) + 1; }
  function openInsp(mode) {
    Object.assign(I, { mode, steps: mode === "pre" ? PRE_STEPS : RET_STEPS, idx: 0, shots: [], busy: false, run: (I.run || 0) + 1 });
    $q("#jxiT").textContent = mode === "pre" ? "Pickup inspection" : "Return inspection";
    $q("#jxiSideT").textContent = mode === "pre" ? "Pickup capture list" : "Return capture list";
    $q("#jxiRep").classList.remove("on");
    $q("#jxInsp").classList.add("on");
    renderStep();
    say(I.steps[0].say);
  }
  function markHTML(m, kind) { return `<div class="jx-mark ${kind === "new" ? "new" : ""}" style="left:${m.x}%;top:${m.y}%"><span>${esc(m.label)}${kind === "new" ? " · new" : kind === "pre" && I.mode === "ret" ? " · pre-existing" : ""}</span></div>`; }
  function kindOf(m) {
    if (I.mode !== "ret") return "pre";
    const known = (state.pre && state.pre.shots ? state.pre.shots : []).some((s) => (s.marks || []).some((x) => x.ref === m.ref));
    return known ? "pre" : "new";
  }
  function renderStep() {
    const s = I.steps[I.idx], v = $q("#jxiV");
    v.className = "jx-view aim";
    $q("#jxiFit").innerHTML = Art.vehicle(s.view) + '<div class="jx-marks" id="jxiM"></div>';
    $q("#jxiG").innerHTML = `${esc(s.say)}<small>${esc(s.sub)}</small>`;
    $q("#jxiC").textContent = `${I.idx + 1} / ${I.steps.length}`;
    $q("#jxiR").className = "jx-result";
    $q("#jxiS").disabled = false;
    $q("#jxiList").innerHTML = I.steps.map((x, i) => {
      const shot = I.shots[i], flag = shot && shot.marks.length;
      return `<div class="jx-st ${shot ? "done" : i === I.idx ? "cur" : ""}"><i>${shot ? "✓" : i + 1}</i><div><b>${esc(x.title)}</b>${shot ? `<small class="${flag ? "flag " + (shot.kinds.includes("new") ? "new" : "") : ""}">${flag ? "⚠ " + esc(shot.marks[0].label) : "No damage detected · " + esc(shot.at)}</small>` : ""}</div></div>`;
    }).join("");
    const cur = $q("#jxiList .cur");
    cur && cur.scrollIntoView({ block: "nearest" });
  }
  async function shoot() {
    if (I.busy) return;
    const run = I.run, s = I.steps[I.idx];
    I.busy = true;
    $q("#jxiS").disabled = true;
    const v = $q("#jxiV");
    $q("#jxiF").classList.remove("go");
    void $q("#jxiF").offsetWidth;
    $q("#jxiF").classList.add("go");
    await sleep(200);
    if (run !== I.run) return;
    v.classList.remove("aim");
    v.classList.add("scanning");
    $q("#jxiG").innerHTML = `Analysing…<small>Simulated analysis of this view</small>`;
    await sleep(1150);
    if (run !== I.run) return;
    v.classList.remove("scanning");
    const kinds = (s.marks || []).map(kindOf);
    $q("#jxiM").innerHTML = (s.marks || []).map((m, i) => markHTML(m, kinds[i])).join("");
    const r = $q("#jxiR");
    r.innerHTML = `<b>Simulated result</b>${s.marks && s.marks.length ? esc(s.note) : "No damage detected. " + esc(s.note)}`;
    r.className = "jx-result on";
    $q("#jxiG").innerHTML = `${esc(s.title)} captured<small>${nowT()}</small>`;
    I.shots[I.idx] = { id: s.id, view: s.view, title: s.title, at: nowT(), marks: s.marks || [], kinds, note: s.note, meta: s.meta };
    $q("#jxiList").innerHTML = $q("#jxiList").innerHTML; // keep DOM; refreshed below
    await sleep(s.marks && s.marks.length ? 2100 : 1250);
    if (run !== I.run) return;
    if (I.idx < I.steps.length - 1) {
      I.idx++;
      I.busy = false;
      renderStep(); // automatic: no "Next" button between captures
      say(I.steps[I.idx].say);
    } else {
      showReport();
    }
  }
  function thumbHTML(sh) {
    return `<div class="jx-thumb"><div class="im">${Art.vehicle(sh.view)}${sh.marks.map((m, i) => `<i class="mk ${sh.kinds[i] === "new" ? "new" : ""}" style="left:${m.x}%;top:${m.y}%"></i>`).join("")}</div>
      <div class="cap"><b>${esc(sh.title)}</b><small>${esc(sh.at)} · ${sh.marks.length ? "⚠ " + esc(sh.marks[0].label) : "No damage detected"}</small></div></div>`;
  }
  function showReport() {
    I.busy = false;
    const pre = I.mode === "pre";
    const marks = I.shots.flatMap((s) => s.marks.map((m, i) => ({ ...m, kind: s.kinds[i], view: s.title })));
    const last = I.shots[I.shots.length - 1];
    const km = (I.shots.find((s) => s.meta && s.meta.km) || {}).meta;
    let table = "";
    if (!pre) {
      const preMarks = (state.pre && state.pre.shots ? state.pre.shots : []).flatMap((s) => s.marks);
      const refs = [...new Set([...preMarks.map((m) => m.ref), ...marks.map((m) => m.ref)])];
      const label = (ref) => (preMarks.concat(marks).find((m) => m.ref === ref) || {}).label;
      table = `<div class="jx-cmp"><div class="r"><span>Marker</span><span>At pickup</span><span>At return</span></div>
        ${refs.map((ref) => { const atPre = preMarks.some((m) => m.ref === ref), atRet = marks.some((m) => m.ref === ref);
          return `<div class="r"><span>${esc(label(ref))}</span><span>${atPre ? '<span class="jx-tag pre">Recorded</span>' : "—"}</span><span>${atRet ? (atPre ? '<span class="jx-tag pre">Pre-existing · unchanged</span>' : '<span class="jx-tag new">New · simulated</span>') : '<span class="jx-tag ok">Not seen</span>'}</span></div>`; }).join("")}
        <div class="r"><span>Odometer</span><span>48,213 km</span><span>49,585 km <span class="jx-tag ok">+1,372 km</span></span></div>
        <div class="r"><span>Fuel level</span><span>100%</span><span>75%</span></div></div>`;
    }
    const newCount = marks.filter((m) => m.kind === "new").length;
    $q("#jxiRep").innerHTML = `<h2>${pre ? "Your pickup inspection is complete." : "Your return inspection is complete."}</h2>
      <p class="sub">${I.shots.length} views captured · ${nowT()} · <span class="jx-sim">Simulated computer-vision results</span> No trained damage-detection model is running; these results are illustrative.</p>
      <div class="jx-sumrow"><div class="jx-stat"><small>Views</small><b>${I.shots.length}</b></div>
        <div class="jx-stat"><small>${pre ? "Markers recorded" : "Pre-existing"}</small><b>${pre ? marks.length : marks.filter((m) => m.kind === "pre").length}</b></div>
        <div class="jx-stat"><small>${pre ? "Odometer" : "New (simulated)"}</small><b>${pre ? "48,213 km" : newCount}</b></div>
        <div class="jx-stat"><small>${pre ? "Fuel" : "Distance driven"}</small><b>${pre ? "Full" : "1,372 km"}</b></div></div>
      ${table}<div class="jx-thumbs">${I.shots.map(thumbHTML).join("")}</div>
      <div class="foot"><button type="button" class="jx-cta" id="jxiDone">${pre ? "Continue to your branch" : "Finish journey"}</button>
      <span class="fine" style="margin:0">${pre ? "Saved to this demo journey only." : "Illustrative comparison. Not a damage assessment and not a SIXT return receipt."}</span></div>`;
    $q("#jxiRep").classList.add("on");
    $q("#jxiRep").scrollTop = 0;
    say(pre ? "Your pickup inspection is complete." : "Your return inspection is complete.");
    $q("#jxiDone").onclick = () => finishInspection(pre);
  }
  function finishInspection(pre) {
    const rec = { at: nowT(), shots: I.shots.map(({ id, title, at, marks, kinds }) => ({ id, title, at, marks, kinds })) };
    closeInsp();
    if (pre) { state.pre = rec; save(); complete("insp"); setTimeout(() => show("find"), 500); }
    else { state.ret = rec; save(); complete("ret"); finishJourney(); }
  }

  function buildHand() {
    const sec = $q("#v-hand");
    $q(".lead", sec).textContent = "A guided walk-around with ten views. Tap the shutter and the next angle appears by itself. Results are simulated illustrations.";
    $q("#handList").style.display = "none";
    $q("#startHand").style.display = "none";
    const w = document.createElement("div");
    w.id = "jxHand";
    sec.insertBefore(w, $q("#handList"));
  }
  function renderHand() {
    const w = $q("#jxHand");
    if (!w) return;
    if (state.pre) {
      const marks = state.pre.shots.flatMap((s) => s.marks);
      w.innerHTML = `<div class="jx-card"><h3>Pickup inspection · ${esc(state.pre.at)}</h3><p class="fine" style="margin-bottom:14px">${state.pre.shots.length} views · ${marks.length} simulated markers recorded.</p>
        <div class="jx-thumbs">${state.pre.shots.map((s) => thumbHTML({ ...s, view: (PRE_STEPS.find((p) => p.id === s.id) || {}).view })).join("")}</div>
        <button type="button" class="jx-cta ghost" id="jxRe">Repeat inspection</button></div>`;
      $q("#jxRe").onclick = () => openInsp("pre");
      return;
    }
    w.innerHTML = `<div class="jx-card"><div class="jx-banner">📸 Simulated inspection. The camera view shows a demo vehicle; results are deterministic illustrations, not a real damage analysis.</div>
      <div class="jx-thumbs">${["front", "fl", "left", "rear", "right", "windscreen", "wheels", "interior", "seats", "dash"].map((v, i) => `<div class="jx-thumb"><div class="im">${Art.vehicle(v)}</div><div class="cap"><b>${i + 1}. ${esc(PRE_STEPS[i].title)}</b></div></div>`).join("")}</div>
      <button type="button" class="jx-cta" id="jxStartI">Start pickup inspection</button></div>`;
    $q("#jxStartI").onclick = () => openInsp("pre");
  }

  /* ------------------------------------------------------------------ branch route + parking */
  const DEMO_ROUTE = {
    coords: [[48.1374, 11.5755], [48.1530, 11.5810], [48.1700, 11.5890], [48.1930, 11.6040], [48.2150, 11.6220], [48.2400, 11.6340], [48.2700, 11.6420], [48.3000, 11.6560], [48.3220, 11.6880], [48.3380, 11.7300], [48.3480, 11.7600], [48.3539, 11.7873]],
    km: 38.4, min: 36, source: "Demo route · approximate, from central Munich",
    steps: [["Head north through Schwabing", "3.2 km"], ["Join the A9 towards Nürnberg", "22.4 km"], ["Take the A92 towards Flughafen München", "11.9 km"], ["Follow signs to Terminal Mitte and Car Rental", "0.9 km"]],
  };
  const fmtMin = (m) => (m >= 60 ? `${Math.floor(m / 60)} h ${pad(Math.round(m % 60))}` : `${Math.round(m)} min`);
  function buildFind() {
    const sec = $q("#v-find");
    $q("#locBtn").style.display = "none";
    $q("#locOut").style.display = "none";
    const card = document.createElement("div");
    card.className = "card glass";
    card.id = "jxRoute";
    sec.insertBefore(card, sec.querySelector(".card"));
    const park = $q("#v-find > .card:not(#jxRoute)");
    const pk = document.createElement("div");
    pk.id = "jxParkInfo";
    park.after(pk);
  }
  function renderFind() {
    const b = branch(), a = assign();
    $q("#findLead").textContent = "Share your location and I'll find the way to the branch. Then I'll walk you to your car with AR.";
    const r = state.loc && state.loc.route;
    $q("#jxRoute").innerHTML = `<h3>Your route to ${esc(b.title)}</h3><div class="jx-route">
      <div class="jx-map">${r ? mapSVG(r.coords) : mapSVG(null)}<span class="cap jx-sim ${r && r.live ? "live" : ""}">${r ? esc(r.source) : "Waiting for your location"}</span></div>
      <div class="jx-route-side">
        <div class="jx-kv"><div><small>Distance</small><b>${r ? r.km.toFixed(1) + " km" : "—"}</b></div><div><small>Drive</small><b>${r ? fmtMin(r.min) : "—"}</b></div><div><small>Mode</small><b>${r ? "Car" : "—"}</b></div></div>
        ${r ? `<ul class="jx-steps">${r.steps.map(([t, d]) => `<li><i>➜</i><span>${esc(t)} <small style="color:#8d8993">${esc(d || "")}</small></span></li>`).join("")}</ul>` : '<p class="fine">Tap below. If location is unavailable, a clearly labelled demo route is shown instead.</p>'}
        ${a ? `<p class="fine">On arrival: ${esc(a.walk || "follow the Car Rental signs to the SIXT desk.")}</p>` : ""}
        ${r ? '<button type="button" class="jx-cta" id="jxToAR">Next: find your car with AR</button>' : ""}
        <button type="button" class="jx-cta ${r ? "ghost" : ""}" id="jxShare">${r ? "Update my location" : "📍 Share my location"}</button>
        ${r ? "" : '<button type="button" class="jx-cta ghost" id="jxDemoRoute">Use demo route</button>'}
        <p class="fine" id="jxLocMsg" style="margin:0"></p></div></div>`;
    $q("#jxShare").onclick = () => findBranch(false);
    if ($q("#jxDemoRoute")) $q("#jxDemoRoute").onclick = () => findBranch(true);
    if ($q("#jxToAR")) $q("#jxToAR").onclick = openAR;
    $q("#parking").textContent = a ? a.parking : b.title;
    const kv = document.querySelectorAll("#v-find .kv3 small");
    if (kv.length === 3) { kv[0].textContent = "Level"; kv[1].textContent = "Zone (demo)"; kv[2].textContent = "Spot (demo)"; }
    $q("#pickupZone").textContent = a ? zoneOf(a) : "—";
    $q("#jxParkInfo").innerHTML = a ? `<div class="jx-banner" style="margin-top:14px">🅿️ Parking assignment, plate and zone are simulated demo data. Follow the official SIXT signs for your real car.</div>
      <div class="jx-park"><div><small>Level</small><b>${esc(levelOf(a))}</b></div><div><small>Zone (demo)</small><b>${esc(zoneOf(a))}</b></div><div><small>Spot</small><b class="o">${esc(a.spot)}</b></div><div><small>Plate (demo)</small><b style="font-size:19px">${esc(a.plate)}</b></div></div>` : "";
    const ar = $q("#openAR");
    ar.textContent = state.ar ? "📷 Replay AR navigation" : "📷  Start AR navigation";
  }
  async function osrm(lat, lon) {
    const b = branch();
    if (b.lat == null || b.lon == null) throw new Error("no branch coordinates");
    const ctl = new AbortController(), t = setTimeout(() => ctl.abort(), 7000);
    try {
      const url = `https://router.project-osrm.org/route/v1/driving/${lon},${lat};${b.lon},${b.lat}?overview=full&geometries=geojson&steps=true`;
      const res = await fetch(url, { signal: ctl.signal });
      const j = await res.json();
      const rt = j.routes && j.routes[0];
      if (!rt) throw new Error("no route");
      const all = rt.geometry.coordinates, stepN = Math.max(1, Math.floor(all.length / 300));
      const coords = all.filter((_, i) => i % stepN === 0 || i === all.length - 1).map(([x, y]) => [y, x]);
      const steps = (rt.legs[0].steps || []).filter((s) => s.distance > 60 && s.maneuver).slice(0, 8).map((s) => {
        const mv = s.maneuver, verb = mv.type === "depart" ? "Head" : mv.type === "arrive" ? "Arrive" : mv.modifier ? `Turn ${mv.modifier}` : "Continue";
        return [`${verb}${s.name ? " onto " + s.name : ""}`, s.distance >= 1000 ? (s.distance / 1000).toFixed(1) + " km" : Math.round(s.distance) + " m"];
      });
      return { coords, km: rt.distance / 1000, min: rt.duration / 60, steps, live: true, source: "Estimated route · OSRM, from your location" };
    } finally { clearTimeout(t); }
  }
  async function findBranch(demoOnly) {
    const msg = $q("#jxLocMsg");
    let route = null, reason = "Demo route requested";
    if (!demoOnly) {
      msg.textContent = "Asking your browser for your location…";
      try {
        if (!navigator.geolocation) throw Object.assign(new Error("unsupported"), { code: 0 });
        const pos = await new Promise((ok, no) => navigator.geolocation.getCurrentPosition(ok, no, { timeout: 8000, maximumAge: 60000 }));
        msg.textContent = "Calculating the route…";
        route = await osrm(pos.coords.latitude, pos.coords.longitude);
      } catch (e) {
        reason = e && e.code === 1 ? "Location permission not granted" : "Location or routing unavailable";
      }
    }
    if (!route) route = { ...DEMO_ROUTE, live: false, source: `${DEMO_ROUTE.source} · ${reason}` };
    state.loc = { at: nowT(), route: { ...route, coords: route.coords } };
    try { save(); } catch (_) { state.loc.route.coords = route.coords.filter((_, i) => i % 3 === 0); save(); }
    complete("loc");
    renderFind();
    say(`${branch().title} is about ${Math.round(route.km)} kilometres away, roughly ${Math.round(route.min)} minutes by car.`);
  }
  function mapSVG(coords) {
    const W = 640, H = 400;
    let roads = "";
    for (let i = 0; i < 9; i++) roads += `<path d="M${-20 + i * 82} ${H + 10} C ${60 + i * 60} ${250 - i * 12}, ${300 + i * 22} ${160 + i * 16}, ${680 - i * 30} ${-10 + i * 24}" stroke="#1d2027" stroke-width="${i % 3 === 0 ? 5 : 2}" fill="none"/>`;
    let content = "";
    if (coords && coords.length > 1) {
      const lats = coords.map((c) => c[0]), lons = coords.map((c) => c[1]);
      const mid = (Math.min(...lats) + Math.max(...lats)) / 2, kx = Math.cos((mid * Math.PI) / 180);
      const x0 = Math.min(...lons) * kx, x1 = Math.max(...lons) * kx, y0 = Math.min(...lats), y1 = Math.max(...lats);
      const sc = Math.min((W - 130) / Math.max(x1 - x0, 1e-6), (H - 110) / Math.max(y1 - y0, 1e-6));
      const ox = (W - (x1 - x0) * sc) / 2, oy = (H - (y1 - y0) * sc) / 2;
      const P = ([la, lo]) => [ox + (lo * kx - x0) * sc, H - (oy + (la - y0) * sc)];
      const pts = coords.map(P), d = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(" ");
      const s = pts[0], e = pts[pts.length - 1];
      content = `<path d="${d}" stroke="#ff5f00" stroke-width="14" fill="none" opacity=".22" stroke-linecap="round" stroke-linejoin="round"/>
        <path d="${d}" stroke="#ff7a2a" stroke-width="6" fill="none" stroke-linecap="round" stroke-linejoin="round" pathLength="1" stroke-dasharray="1" stroke-dashoffset="1"><animate attributeName="stroke-dashoffset" from="1" to="0" dur="1.6s" fill="freeze"/></path>
        <circle cx="${s[0]}" cy="${s[1]}" r="16" fill="#fff" opacity=".12"><animate attributeName="r" values="10;22;10" dur="2s" repeatCount="indefinite"/></circle><circle cx="${s[0]}" cy="${s[1]}" r="8" fill="#fff" stroke="#111" stroke-width="3"/>
        <text x="${s[0] + 14}" y="${s[1] + 5}" fill="#fff" font-family="Manrope,Arial" font-weight="700" font-size="15">You</text>
        <g transform="translate(${e[0]} ${e[1]})"><path d="M0 0 C-22 -26 -22 -52 0 -52 C22 -52 22 -26 0 0 Z" fill="#ff5f00" stroke="#fff" stroke-width="3" transform="translate(0 -4)"/><circle cx="0" cy="-30" r="8" fill="#fff"/></g>
        <text x="${Math.min(e[0] + 22, W - 90)}" y="${e[1] - 30}" fill="#fff" font-family="Manrope,Arial" font-weight="800" font-size="16">SIXT</text>`;
    } else {
      content = `<g transform="translate(${W / 2} ${H / 2})"><circle r="46" fill="#ff5f00" opacity=".12"><animate attributeName="r" values="30;60;30" dur="2.4s" repeatCount="indefinite"/></circle><circle r="10" fill="#ff5f00" stroke="#fff" stroke-width="3"/></g>`;
    }
    return `<svg viewBox="0 0 ${W} ${H}" aria-hidden="true"><rect width="${W}" height="${H}" fill="#0c0d11"/>
      <g stroke="#15171c" stroke-width="1">${Array.from({ length: 16 }, (_, i) => `<path d="M${i * 40} 0V${H}M0 ${i * 26}H${W}"/>`).join("")}</g>${roads}${content}</svg>`;
  }

  /* ------------------------------------------------------------------ AR parking guidance */
  const AR_KEYS = [[0, 140], [2.4, 100], [4.8, 60], [7.0, 25], [9.0, 5], [10.4, 0]].map(([t, d]) => [t / SPEED, d]);
  const AR_SAY = ["Head straight down the aisle", "Keep going, your car is ahead", "Turn right at the next pillar", "Almost there", "Slow down, it's just ahead", "You've found your car"];
  let arRaf = 0, arRun = 0;
  function buildAR() {
    const ov = $q("#ar");
    ov.className = "jx-ov";
    const a = assign() || {};
    ov.innerHTML = `<div class="jx-ar" id="jxAr"><div class="jx-garage"><div class="ceil"></div><div class="floor"><div class="lane" id="jxLane"></div></div><div id="jxPils"></div><div id="jxLamps"></div>
      <div class="bay" id="jxBay"></div><div class="vehicle" id="jxVeh"></div></div>
      <button type="button" class="close" id="jxArX">Close</button><button type="button" class="close jx-ar-skip" id="jxArSkip">Skip to car</button>
      <div class="jx-ar-top"><div class="sign"><span>DEMO</span> Simulated AR navigation <b>→</b></div></div>
      <div class="jx-ar-say" id="jxArSay"></div>
      <div class="jx-arrow" id="jxArrow"><svg viewBox="0 0 240 200"><path class="c" d="M30 150 L120 100 L210 150"/><path class="c" d="M30 100 L120 50 L210 100"/><path class="c" d="M30 50 L120 0 L210 50"/><path class="ok" d="M50 110 L105 160 L195 40"/></svg></div>
      <div class="jx-ar-dist"><b id="jxArDist">140 m</b><small>to your car</small></div>
      <div class="jx-ar-dots" id="jxArDots">${AR_KEYS.map(() => "<i></i>").join("")}</div>
      <div class="jx-ar-info" id="jxArInfo"></div></div>`;
    $q("#jxArX").onclick = closeAR;
    $q("#jxArSkip").onclick = () => { arRun++; cancelAnimationFrame(arRaf); setAR(0, 5); arrive(arRun); };
    $q("#openAR").onclick = openAR;
    $q("#jxPils").innerHTML = Array.from({ length: 14 }, () => '<div class="pil"></div>').join("");
    $q("#jxLamps").innerHTML = Array.from({ length: 6 }, () => '<div class="lamp"></div>').join("");
    $q("#jxVeh").innerHTML = Art.vehicle("rear").replace(/<rect width="640" height="400"[^>]*\/>/, "");
  }
  function setAR(dist, seg) {
    const p = 1 - dist / 140, ar = $q("#jxAr");
    $q("#jxArDist").textContent = dist <= 0 ? "Here" : `${Math.max(1, Math.round(dist))} m`;
    $q("#jxLane").style.backgroundPositionY = `${p * 2600}px`;
    const ps = $q("#jxPils").children, ls = $q("#jxLamps").children, vw = innerWidth, vh = innerHeight;
    for (let i = 0; i < ps.length; i++) {
      const side = i % 2 ? 1 : -1, t = (((p * 2.4 + Math.floor(i / 2) / 7) % 1) + 1) % 1, e = t ** 1.7;
      const el = ps[i];
      el.style.left = `${50 + side * (4 + e * 50)}%`;
      el.style.width = `${10 + e * 150}px`;
      el.style.height = `${e * vh * 0.62}px`;
      el.style.marginLeft = side < 0 ? `${-(10 + e * 150)}px` : "0";
      el.style.opacity = t < 0.04 ? 0 : 1;
    }
    for (let i = 0; i < ls.length; i++) {
      const t = (((p * 2.4 + i / 6) % 1) + 1) % 1, e = t ** 1.6;
      ls[i].style.left = "50%";
      ls[i].style.top = `${2 + e * 34}%`;
      ls[i].style.transform = `scale(${0.15 + e * 1.5})`;
      ls[i].style.opacity = t < 0.05 ? 0 : 0.95;
    }
    const near = Math.max(0, Math.min(1, (60 - dist) / 60));
    const veh = $q("#jxVeh");
    veh.style.opacity = near > 0 ? 1 : 0;
    veh.style.transform = `translateX(-50%) scale(${0.12 + near * 0.9})`;
    const bay = $q("#jxBay");
    bay.textContent = (assign() || {}).spot || "52";
    bay.style.opacity = dist < 30 ? Math.min(1, (30 - dist) / 20) : 0;
    const sway = Math.sin(performance.now() / 700) * 9, turn = dist < 60 && dist > 22 ? 24 : 0;
    ar.style.setProperty("--rot", `${(dist <= 0 ? 0 : sway + turn).toFixed(1)}deg`);
    $q("#jxArrow").style.setProperty("--rot", `${(dist <= 0 ? 0 : sway + turn).toFixed(1)}deg`);
    $q("#jxArSay").textContent = AR_SAY[Math.min(seg, AR_SAY.length - 1)];
    [...$q("#jxArDots").children].forEach((d, i) => d.classList.toggle("on", i <= seg));
  }
  function openAR() {
    const a = assign();
    if (!a) { toast("No pickup assignment is available for this trip"); return; }
    buildARInfo(a);
    const run = ++arRun;
    $q("#jxAr").classList.remove("arrived");
    $q("#ar").classList.add("on");
    say(`Demo navigation to spot ${a.spot}. Follow official SIXT signs for your actual vehicle.`);
    const t0 = performance.now();
    const frame = () => {
      if (run !== arRun) return;
      const t = (performance.now() - t0) / 1000;
      let seg = 0;
      while (seg < AR_KEYS.length - 1 && t >= AR_KEYS[seg + 1][0]) seg++;
      if (seg >= AR_KEYS.length - 1) { setAR(0, AR_KEYS.length - 1); arrive(run); return; }
      const [ta, da] = AR_KEYS[seg], [tb, db] = AR_KEYS[seg + 1], u = (t - ta) / (tb - ta), s = u * u * (3 - 2 * u);
      setAR(da + (db - da) * s, seg);
      arRaf = requestAnimationFrame(frame);
    };
    arRaf = requestAnimationFrame(frame);
  }
  function buildARInfo(a) {
    $q("#jxArInfo").innerHTML = `<div><small>Structure</small><b>P3</b></div><div><small>Level</small><b>${esc(levelOf(a))}</b></div><div><small>Zone</small><b>${esc(zoneOf(a))}</b></div><div><small>Spot</small><b>${esc(a.spot)}</b></div>`;
  }
  async function arrive(run) {
    $q("#jxAr").classList.add("arrived");
    $q("#jxArSay").textContent = "You've found your car";
    $q("#jxArDist").textContent = "Here";
    [...$q("#jxArDots").children].forEach((d) => d.classList.add("on"));
    navigator.vibrate && navigator.vibrate(120);
    say("You've found your car. Let's unlock it.");
    await sleep(2400);
    if (run !== arRun) return;
    closeAR();
    state.ar = 1; save();
    complete("ar");
    show("key"); // car found -> digital key, automatically
  }
  function closeAR() { arRun++; cancelAnimationFrame(arRaf); $q("#ar").classList.remove("on"); }

  /* ------------------------------------------------------------------ digital key */
  const KEY_STEPS = ["Connecting to vehicle", "Verifying demo reservation", "Digital key ready", "Unlocking", "Vehicle unlocked"];
  function buildKey() {
    const sec = $q("#v-key");
    sec.innerHTML = `<h1 id="keyH">Digital key</h1>
      <p class="lead">Your phone becomes the key for your reservation. <span class="jx-sim">Simulated digital key</span> This prototype is not connected to SIXT's vehicle access systems.</p>
      <div class="jx-key"><div class="card glass keycar" id="keyCar"></div>
        <div class="card glass"><div class="jx-ids" id="jxIds"></div>
          <div class="jx-link" id="jxLink"><svg viewBox="0 0 400 70"><rect x="14" y="14" width="26" height="44" rx="6" fill="none" stroke="#ddd" stroke-width="3"/><circle cx="27" cy="50" r="2.5" fill="#ddd"/>
            <path class="wave" d="M62 35 q 14 -20 28 0 t 28 0"/><path class="wave" d="M130 35 q 14 -20 28 0 t 28 0"/><path class="wave" d="M198 35 q 14 -20 28 0 t 28 0"/>
            <path d="M300 48 L310 30 C316 20 330 18 346 18 L372 18 C382 18 388 26 390 34 L392 46 Z" fill="#3a3b44" stroke="#8d8f99" stroke-width="2"/><circle cx="318" cy="50" r="7" fill="#111" stroke="#8d8f99" stroke-width="2"/><circle cx="372" cy="50" r="7" fill="#111" stroke="#8d8f99" stroke-width="2"/></svg></div>
          <ul class="jx-ks" id="jxKs">${KEY_STEPS.map((s) => `<li><i></i>${s}</li>`).join("")}</ul>
          <button type="button" class="jx-unlock" id="jxUnlock"><span id="jxUnlockT">🔓 Unlock vehicle</span></button>
          <p class="fine" style="margin-top:12px">Simulated interaction for the demo. Use SIXT's real instructions for your rental.</p></div></div>
      <div hidden><span id="rip"></span><span id="unlockTxt"></span><button id="lock"></button><button id="unlock"></button><button id="phys"></button><div id="physCard"></div></div>`;
    $q("#jxUnlock").onclick = unlockKey;
  }
  function renderKey() {
    const a = assign();
    $q("#jxIds").innerHTML = `<div><small>Reservation</small><b>${esc(reservationId())}</b></div><div><small>Vehicle</small><b>${esc(vehicleName())}</b></div>
      <div><small>Assigned spot</small><b>${a ? `Level ${esc(levelOf(a))} · Spot ${esc(a.spot)}` : "At the desk"}</b></div><div><small>Plate (demo)</small><b>${a ? esc(a.plate) : "—"}</b></div>`;
    img($q("#keyCar"));
    $q("#keyH").textContent = "Digital key";
    const btn = $q("#jxUnlock");
    if (state.unlock) {
      btn.className = "jx-unlock open"; btn.disabled = true;
      $q("#jxUnlockT").textContent = "✓ Vehicle unlocked";
      $q("#jxKs").querySelectorAll("li").forEach((l) => l.classList.add("done"));
      $q("#jxLink").classList.add("done");
    }
  }
  let keyBusy = false;
  async function unlockKey() {
    if (keyBusy || state.unlock) return;
    keyBusy = true;
    const btn = $q("#jxUnlock"), lis = [...$q("#jxKs").children], link = $q("#jxLink");
    btn.className = "jx-unlock working"; btn.disabled = true;
    link.classList.add("on");
    for (let i = 0; i < KEY_STEPS.length; i++) {
      lis[i].className = "run";
      $q("#jxUnlockT").textContent = KEY_STEPS[i] + (i < 4 ? "…" : "");
      await sleep(i === 4 ? 700 : 950);
      lis[i].className = "done";
      lis[i].querySelector("i").textContent = "✓";
    }
    link.classList.remove("on"); link.classList.add("done");
    btn.className = "jx-unlock open";
    $q("#jxUnlockT").textContent = "✓ Vehicle unlocked";
    navigator.vibrate && navigator.vibrate(200);
    state.unlock = 1; save();
    complete("key");
    pushNote("trip");
    say("Your car is unlocked. Have a wonderful trip.");
    keyBusy = false;
    await sleep(2600);
    show("trip");
  }

  /* ------------------------------------------------------------------ return + finish */
  function buildRet() {
    const sec = document.createElement("section");
    sec.className = "view";
    sec.id = "v-ret";
    sec.innerHTML = `<h1>Return your car</h1><p class="lead">A guided return inspection with 12 views, compared with your pickup record. Results are simulated illustrations.</p>
      <div class="jx-ret"><div class="card glass jx-plan" id="jxPlan"></div><div class="card glass" id="jxRetGo"></div></div>`;
    $q(".wrap").append(sec);
  }
  function renderRet() {
    const r = (liveJourney && liveJourney.return) || {};
    $q("#jxPlan").innerHTML = `<h3>Return plan</h3>
      <div class="li"><div class="ico">📍</div><div><b>${esc(r.return_station || D.dropoff_location || D.pickup_location || "Return branch")}</b><small>Return by ${esc(fmt(r.return_at || D.dropoff_at))}</small></div></div>
      <div class="li"><div class="ico">🕖</div><div><b>Leave around ${esc(leaveBy())}</b><small>Includes a buffer · estimated, not live traffic</small></div></div>
      <div class="li"><div class="ico">⛽</div><div><b>Fuel</b><small>${esc(r.fuel || "Return with the same fuel level as at pickup.")}</small></div></div>
      ${(r.checklist || []).map((c) => `<div class="li"><div class="ico">✓</div><div><b>${esc(String(c).replace(/^./, (x) => x.toUpperCase()))}</b></div></div>`).join("")}`;
    const ready = !!state.unlock;
    $q("#jxRetGo").innerHTML = `<h3>Return inspection</h3>
      ${state.ret ? `<p class="fine">Completed at ${esc(state.ret.at)}.</p><button type="button" class="jx-cta" id="jxRetBtn">See my summary</button>`
        : `<p class="fine" style="margin-bottom:16px">Twelve guided views: exterior, interior, odometer, fuel level and boot. Tap the shutter; the next view follows by itself.</p>
        <div class="jx-banner">📸 Simulated analysis. Not a damage assessment and not a SIXT return receipt.</div>
        <button type="button" class="jx-cta" id="jxRetBtn" ${ready ? "" : "disabled"}>Start return inspection</button>
        ${ready ? "" : '<p class="fine" style="margin-top:12px">Available once you have collected your car.</p>'}`}`;
    $q("#jxRetBtn").onclick = () => (state.ret ? show("done") : openInsp("ret"));
  }
  function finishJourney() {
    state.fin = 1; save();
    complete("fin");
    show("done");
  }
  function buildDone() {
    const sec = document.createElement("section");
    sec.className = "view";
    sec.id = "v-done";
    $q(".wrap").append(sec);
  }
  function renderDone() {
    const sec = $q("#v-done");
    const marks = (state.ret ? state.ret.shots : []).flatMap((s) => s.marks.map((m, i) => ({ ...m, kind: s.kinds[i] })));
    sec.innerHTML = `<div class="jx-done-hero"><div class="jx-confetti" id="jxConf"></div><div class="tick">✓</div><h1>Journey complete.</h1>
      <p class="lead" style="margin:0 auto">${esc(vehicleName())} · ${esc(D.pickup_location || "")} → ${esc(D.destination || "")}</p>
      <div class="jx-quote">“That's everything. Your return inspection is complete, and you're all set. Hope you had a brilliant trip. See you next time!”</div></div>
      <div class="jx-done-grid"><div class="jx-stat"><small>Reservation</small><b style="font-size:20px">${esc(reservationId())}</b></div>
        <div class="jx-stat"><small>Distance driven</small><b>1,372 km</b></div>
        <div class="jx-stat"><small>Inspections</small><b>${state.pre ? 1 : 0} + ${state.ret ? 1 : 0}</b></div>
        <div class="jx-stat"><small>Digital key</small><b style="font-size:20px">${state.unlock ? "Used · simulated" : "Not used"}</b></div></div>
      <div class="jx-card jx-tl"><h3>Your journey</h3><div class="jx-tl-body">${timelineHTML()}</div></div>
      <p class="fine" style="margin-top:14px">Simulated stages: documents, inspection analysis, parking spot, digital key and the traffic and weather events. ${marks.length ? `${marks.filter((m) => m.kind === "new").length} new and ${marks.filter((m) => m.kind === "pre").length} pre-existing simulated markers in the return report.` : ""}</p>
      <div style="display:flex;gap:14px;margin-top:18px;flex-wrap:wrap"><a class="jx-cta" href="/" style="min-width:260px">Book another journey</a>
        ${DEMO ? '<button type="button" class="jx-cta ghost" id="jxReplay" style="min-width:220px">Replay demo</button>' : '<button type="button" class="jx-cta ghost" id="jxReplay" style="min-width:220px">Reset journey progress</button>'}</div>`;
    $q("#jxReplay").onclick = resetJourney;
    const conf = $q("#jxConf");
    if (conf && !conf.children.length) {
      const colors = ["#ff5f00", "#ff8a3d", "#3ddc84", "#ffffff", "#ffd60a"];
      for (let i = 0; i < 36; i++) {
        const el = document.createElement("i"), ang = Math.random() * Math.PI * 2, d = 120 + Math.random() * 280;
        el.style.cssText = `background:${colors[i % 5]};--x:${Math.cos(ang) * d}px;--y:${Math.sin(ang) * d * 0.7 + 90}px;--r:${Math.random() * 600 - 300}deg;animation-delay:${Math.random() * 0.25}s`;
        conf.append(el);
      }
    }
    if (!sec.dataset.said) { sec.dataset.said = "1"; say("That's everything. Your return inspection is complete, and you're all set. Hope you had a brilliant trip. See you next time!"); }
  }
  function resetJourney() {
    localStorage.removeItem(progressKey);
    speechSynthesis && speechSynthesis.cancel();
    location.href = DEMO ? "/trip?demo=1" : "/trip";
  }

  /* ------------------------------------------------------------------ boot */
  function refresh() {
    renderTop();
    renderFeed();
    markNav();
    try { render(); } catch (_) { /* legacy renderer, elements may be hidden */ }
  }
  function init() {
    buildNav();
    buildTop();
    buildCheck();
    buildHand();
    buildFind();
    buildKey();
    buildRet();
    buildDone();
    buildInspection();
    buildAR();
    const rb = window.renderBookingData, rl = window.renderLiveJourney;
    window.renderBookingData = (...a) => { const r = rb(...a); refresh(); loadPhoto(); return r; };
    window.renderLiveJourney = (...a) => { const r = rl(...a); buildARInfoSafe(); refresh(); if (!DEMO && assign() && confirmed()) pushNote("guide"); return r; };
    if (DEMO) {
      seedDemo();
      const bar = document.createElement("div");
      bar.className = "jx-demo-bar";
      bar.innerHTML = '<span class="jx-sim">Demo journey</span><button type="button" id="jxReset">Reset demo</button>';
      $q(".topbar").insertBefore(bar, $q(".topbar .tabs"));
      $q("#jxReset").onclick = resetJourney;
    }
    loadPhoto();
    renderCheck(); renderHand(); renderFind(); renderKey(); renderRet();
    refresh();
    if (confirmed() && !STEPS[1].done()) setTimeout(() => pushNote("pre"), 1400);
    const v = q.get("view");
    if (v) show(v);
    window.HeySIXT = { state, show, openInsp, openAR, findBranch, unlockKey, resetJourney, steps: () => STEPS.map((s) => [s.k, s.done()]), demo: DEMO };
  }
  // the booked car's own photo (via the same-origin proxy) makes the inspection views consistent with the booking
  let photoLoaded = "";
  async function loadPhoto() {
    const im = (D.offer && D.offer.images) || {}, raw = im.large || im.medium || (D.offer && D.offer.image_url) || "";
    if (!raw) return;
    const url = /^https:\/\/www\.sixt\.com\/fileadmin2\//.test(raw) ? "/img?u=" + encodeURIComponent(raw) : raw;
    if (url === photoLoaded) return;
    photoLoaded = url;
    if (await Art.setPhoto(url)) { renderHand(); }
  }
  const buildARInfoSafe = () => { const a = assign(); if (a && $q("#jxArInfo")) buildARInfo(a); };
  init();
})();
