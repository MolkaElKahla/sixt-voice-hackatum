/* Voice client for the Sixt orchestrator.

The mic stays open after the first tap. Partials go to the server while the
person is still talking. "Confirm" in speech is just another sentence: only
the button sends {type:"confirm"}.
*/

const WAKE = /\b(?:(?:hey|hi|okay|ok)\s+sixt|hell?o+(?:\s+sixt)?)\b/i;
const HELLO_ONLY = /^hell?o+(?:\s+sixt)?[.!?]*$/i;
const TOOL_HINT = {
  update_booking_draft: "Noting that.",
  get_trip_context: "Checking weather and the roads.",
  search_vehicles: "Looking at what's free.",
  get_quote: "Pricing that car.",
  create_draft_booking: "Getting it ready for you.",
};

const statusLine = document.getElementById("status-line");
const connEl = document.getElementById("conn");
const orb = document.getElementById("orb");
const youEl = document.getElementById("you");
const captionEl = document.getElementById("caption");
const hintEl = document.getElementById("hint");
const form = document.getElementById("composer");
const input = document.getElementById("utterance");
const cardBody = document.getElementById("card-body");
const pill = document.getElementById("pill");
const confirmBtn = document.getElementById("confirm");
const resetBtn = document.getElementById("reset");
const languageSelect = document.getElementById("language");

const PHASE_COPY = {
  asleep: "Tap the orb, or say Hello or Hey Sixt.",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
};

let ws = null;
let phase = "asleep";
let sessionActive = false;
let armedByTap = false;
// Turn identity: every utterance we submit carries a client_turn_id. The server answers with
// turn_started{turn_id, client_turn_id}; only speech of that exact turn is ever played.
let clientTurnSeq = 0;
let pendingClientTurn = null; // submitted, waiting for the server's turn_started
let currentTurn = null;       // the server turn whose speech we play (null = play nothing)
let draft = {};
let captionParts = [];
let spokenRecently = [];
let expectedSeq = 0;
let speechBuf = new Map();
let playTurn = null;
let playing = false;
let currentAudio = null;
let lastPlaybackEnd = 0;
const STOP_WORDS = /^(wait|stop|hold on|sorry|no|nein|warte|stopp|moment|attends|arr[eê]te|non)\b/i;
const NOISE = /^(?:\s|[.,!?…-])*(?:(?:uh+|um+|uhm+|hmm+|hm+|mm+|ah+|eh+|er+|erm+|oh+|ähm?|äh|euh+|thank you\.?|thanks for watching|you)(?:\s|[.,!?…-])*)*$/i;
const audioBuf = new Map(); // seq -> Promise<objectURL|null>: sentences are synthesised in parallel, played in order
function fetchAudio(text, lang) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 12000);
  return fetch("/tts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ lang: lang || conversationLanguage, text }),
    signal: ctl.signal
  })
    .then((r) => (r.ok ? r.blob() : null))
    .then((b) => (b && b.size ? URL.createObjectURL(b) : null))
    .catch(() => null)
    .finally(() => clearTimeout(timer));
}
let awaitingListen = false;
let lastPartial = "";
let lastFinalTranscript = "";
let lastFinalAt = 0;
let partialTimer = null;
let micOn = false;
let rec = null;
let voice = null;
let conversationLanguage = ["en", "de", "fr"].includes(localStorage.getItem("sixt-language"))
  ? localStorage.getItem("sixt-language") : "en";
let ttsLocale = { en: "en-US", de: "de-DE", fr: "fr-FR" }[conversationLanguage];
let bookingOptions = null;
let bookingSummary = null;
let selectedOffer = null;
let configurationPending = false;

function norm(s) {
  return (s || "").toLowerCase().replace(/[^a-z0-9\s]/g, " ").replace(/\s+/g, " ").trim();
}

function stripWake(text) {
  return text.replace(WAKE, " ").replace(/\s+/g, " ").trim();
}

// Is this transcript our own voice coming back through the mic? Stricter while we are (or just were)
// speaking: short fragments that are contained in what we said count as echo then.
function isEcho(text) {
  const n = norm(text);
  if (!n) return false;
  const recent = norm(spokenRecently.join(" "));
  if (!recent) return false;
  const live = playing || Date.now() - lastPlaybackEnd < 1500;
  if (n.length < 8) return live && (" " + recent + " ").includes(" " + n + " ");
  if (recent.includes(n)) return true;
  const words = n.split(" ").filter((w) => w.length > 2);
  if (words.length < 3) return false;
  const recentWords = new Set(recent.split(" "));
  const hit = words.filter((w) => recentWords.has(w)).length;
  return hit / words.length > (live ? 0.6 : 0.8);
}

function isNoise(text) {
  const t = (text || "").trim();
  return !/[A-Za-zÀ-ÿ0-9]/.test(t) || NOISE.test(t);
}

function setPhase(next) {
  phase = next;
  document.body.dataset.phase = next;
  statusLine.textContent = PHASE_COPY[next] || next;
}

function setHint(text) {
  hintEl.textContent = text || "";
}

function setConn(text, live) {
  connEl.textContent = text;
  connEl.classList.toggle("live", !!live);
}

function send(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
}

// A/B voice tests: open http://host:8000/?model=claude-haiku-5.5 (or gpt-5.6, gpt-5-mini@minimal, ...)
const urlModel = new URLSearchParams(location.search).get("model");

function sendHello(extra) {
  const sessionId = localStorage.getItem("sixt-session-id");
  const replayFrom = Number(localStorage.getItem("sixt-last-eid") || 0);
  send({
    type: "hello",
    ...(sessionId ? { session_id: sessionId } : {}),
    replay_from_eid: Number.isSafeInteger(replayFrom) && replayFrom >= 0 ? replayFrom : 0,
    ...(localStorage.getItem("sixt-epoch") ? { epoch: localStorage.getItem("sixt-epoch") } : {}),
    ...(urlModel ? { model: urlModel } : {}),
    conversation_language: conversationLanguage,
    stt_locale: { en: "en-US", de: "de-DE", fr: "fr-FR" }[conversationLanguage],
    tts_locale: { en: "en-US", de: "de-DE", fr: "fr-FR" }[conversationLanguage],
    client_context: {
      device_locale: navigator.language,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      ...extra,
    },
  });
}

// Only an explicit choice in the dropdown is remembered across conversations; a language the server
// detected mid-conversation applies to this session only (never leaks into the next conversation).
function setConversationLanguage(language, notifyServer = true, persist = notifyServer) {
  if (!["en", "de", "fr"].includes(language)) return;
  const changed = language !== conversationLanguage;
  conversationLanguage = language;
  ttsLocale = { en: "en-US", de: "de-DE", fr: "fr-FR" }[language];
  if (persist) localStorage.setItem("sixt-language", language);
  languageSelect.value = language;
  pickVoice();
  if (rec && changed && micOn) rec.restart();
  if (notifyServer) {
    send({
      type: "set_language",
      conversation_language: language,
      stt_locale: ttsLocale,
      tts_locale: ttsLocale,
    });
  }
}

function connect() {
  const proto = location.protocol === "https:" ? "wss://" : "ws://";
  ws = new WebSocket(proto + location.host + "/ws");
  ws.onopen = () => {
    setConn("Live", true);
    sendHello();
    if (navigator.geolocation) {
      navigator.geolocation.getCurrentPosition(async (pos) => {
        const city = await reverseCity(pos.coords.latitude, pos.coords.longitude);
        sendHello(city ? { city, latitude: pos.coords.latitude, longitude: pos.coords.longitude } : {
          latitude: pos.coords.latitude,
          longitude: pos.coords.longitude,
        });
      }, () => {});
    }
  };
  ws.onclose = () => {
    setConn("Reconnecting", false);
    setTimeout(connect, 800);
  };
  ws.onerror = () => setConn("Offline", false);
  ws.onmessage = (m) => {
    try { onEvent(JSON.parse(m.data)); } catch (_) { /* ignore malformed */ }
  };
}

async function reverseCity(lat, lon) {
  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 2500);
    const res = await fetch(
      `https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat=${lat}&lon=${lon}`,
      { signal: ctrl.signal, headers: { Accept: "application/json" } },
    );
    clearTimeout(timer);
    if (!res.ok) return null;
    const data = await res.json();
    const a = data.address || {};
    return a.city || a.town || a.village || a.municipality || null;
  } catch (_) {
    return null;
  }
}

function cancelPlayback() {
  speechBuf.clear();
  audioBuf.clear();
  expectedSeq = 0;
  if (playing) lastPlaybackEnd = Date.now();
  playing = false;
  window.speechSynthesis.cancel();
  if (currentAudio) { try { currentAudio.audio && currentAudio.audio.pause(); } catch (_) {} currentAudio = null; }
}

function showYou(text, interim) {
  youEl.textContent = text;
  youEl.classList.toggle("interim", !!interim);
}

function submitUtterance(raw, alts = []) {
  const text = (raw || "").trim();
  if (!text) return;
  if (isNoise(text)) {
    setHint("I didn't catch that. Could you say it again?");
    return;
  }
  sessionActive = true;
  cancelPlayback();
  // Nothing from any earlier turn may play from now on; we wait for the server to acknowledge this one.
  clientTurnSeq += 1;
  pendingClientTurn = `c${Date.now().toString(36)}-${clientTurnSeq}`;
  currentTurn = null;
  captionParts = [];
  captionEl.textContent = "";
  awaitingListen = false;
  showYou(text, false);
  setHint("");
  setPhase("thinking");
  send({
    type: "user_text",
    text,
    client_turn_id: pendingClientTurn,
    alternatives: alts.filter((a) => a && a.trim() !== text).slice(0, 3),
  });
}

function beginBarge() {
  cancelPlayback();
  currentTurn = null; // the rest of the interrupted answer must never play
  awaitingListen = false;
  send({ type: "interrupt" });
  setPhase("listening");
  setHint("Go ahead.");
}

function notePartial(text) {
  const cleaned = stripWake(text);
  if (!cleaned || cleaned === lastPartial) return;
  lastPartial = cleaned;
  clearTimeout(partialTimer);
  partialTimer = setTimeout(() => send({ type: "partial", text: cleaned }), 280);
}

// Interim transcripts are display + speculative prefetch only; they never become user messages.
function onInterim(raw) {
  if (isEcho(raw)) return;
  const woke = WAKE.test(raw);
  const command = stripWake(raw);
  const inSession = sessionActive || armedByTap || woke;
  if (!inSession || !command) return;
  const words = command.split(/\s+/).filter(Boolean);
  // Barge in only while our voice is actually playing. While we are still thinking, the customer is
  // simply continuing their sentence: the final transcript will be merged into the same turn server-side.
  if (playing && (words.length >= 2 || STOP_WORDS.test(command))) beginBarge();
  notePartial(command);
  if (phase !== "speaking") showYou(command, true);
}

function onFinal(raw, alts = []) {
  const text = (raw || "").trim();
  if (!text || isEcho(text)) return;
  if (isNoise(text)) {
    if (sessionActive) setHint("I didn't catch that. Could you say it again?");
    return;
  }
  const normalized = norm(text);
  const now = Date.now();
  if (normalized === lastFinalTranscript && now - lastFinalAt < 3000) return; // same utterance committed twice
  lastFinalTranscript = normalized;
  lastFinalAt = now;
  const woke = WAKE.test(text);
  const command = stripWake(text);
  if (!sessionActive && !armedByTap && !woke) return;
  if (woke && !command && !HELLO_ONLY.test(text.trim())) {
    sessionActive = true;
    armedByTap = true;
    setPhase("listening");
    setHint("I'm listening.");
    return;
  }
  if (playing) beginBarge();
  submitUtterance(command || text, alts);
}

// ---- ElevenLabs Scribe realtime STT: mic -> PCM16 16 kHz -> /stt (server proxy) -> partial/final text ----
const WORKLET = `class P extends AudioWorkletProcessor{constructor(){super();this.b=new Int16Array(1600);this.n=0}
process(i){const c=i[0][0];if(!c)return true;for(let k=0;k<c.length;k++){const v=Math.max(-1,Math.min(1,c[k]));
this.b[this.n++]=v<0?v*32768:v*32767;if(this.n===1600){this.port.postMessage(this.b.slice().buffer);this.n=0}}return true}}
registerProcessor("pcm16",P)`;
let micStream = null, micCtx = null, sttSocket = null, sttRetry = null;

function openStt() {
  clearTimeout(sttRetry);
  if (!micOn) return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const sock = new WebSocket(`${proto}://${location.host}/stt?lang=${conversationLanguage}`);
  sock.binaryType = "arraybuffer";
  sttSocket = sock;
  sock.onmessage = (m) => {
    if (sttSocket !== sock) return; // a superseded STT socket must never deliver a second copy of a transcript
    let ev; try { ev = JSON.parse(m.data); } catch (_) { return; }
    if (ev.type === "partial") onInterim(ev.text);
    else if (ev.type === "final") onFinal(ev.text, []);
    else if (ev.type === "error") {
      if (ev.code === "no_key") { micOn = false; setHint("Speech recognition needs ELEVENLABS_API_KEY on the server. Type instead."); }
      else if (ev.code === "quota_exceeded") { micOn = false; setHint("ElevenLabs credits exhausted. Type instead."); }
      else setHint("Speech recognition hiccup. Reconnecting...");
    }
  };
  sock.onclose = () => { if (sttSocket === sock) sttSocket = null; if (micOn) sttRetry = setTimeout(openStt, 700); };
}

let micStarting = false;
async function ensureMic() {
  if (micOn || micStarting) return;
  micStarting = true;
  try { await startMic(); } finally { micStarting = false; }
}

async function startMic() {
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
    setHint("This browser can't capture the microphone. Type the trip instead.");
    return;
  }
  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch (_) {
    setHint("Mic is blocked. Type the trip instead.");
    return;
  }
  micCtx = new AudioContext({ sampleRate: 16000 }); // the browser resamples the mic to 16 kHz for us
  const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
  await micCtx.audioWorklet.addModule(url);
  URL.revokeObjectURL(url);
  const node = new AudioWorkletNode(micCtx, "pcm16");
  node.port.onmessage = (e) => { if (sttSocket?.readyState === WebSocket.OPEN) sttSocket.send(e.data); };
  micCtx.createMediaStreamSource(micStream).connect(node);
  micOn = true;
  rec = { restart() { try { sttSocket?.close(); } catch (_) { /* reconnects with the new language */ } } };
  openStt();
}

function pickVoice(language = conversationLanguage, locale = ttsLocale) {
  const voices = window.speechSynthesis.getVoices();
  const candidates = {
    en: ["en-US", "en-GB", "en-AU"],
    de: ["de-DE", "de-AT", "de-CH"],
    fr: ["fr-FR", "fr-CA"],
  }[language] || ["en-US"];
  const ordered = [locale, ...candidates].filter((v, i, all) => all.indexOf(v) === i);
  voice = ordered.map((tag) => voices.find((v) => v.lang.toLowerCase() === tag.toLowerCase()))
    .find(Boolean)
    || voices.find((v) => v.lang.toLowerCase().startsWith(language + "-"))
    || null;
}

function appendCaption(text) {
  captionParts.push(text);
  captionEl.textContent = captionParts.join(" ");
  spokenRecently.push(text);
  if (spokenRecently.length > 12) spokenRecently.shift();
}

function pump() {
  if (playing || !speechBuf.has(expectedSeq)) {
    if (!playing && speechBuf.size === 0 && awaitingListen && sessionActive) {
      awaitingListen = false;
      setPhase("listening");
    }
    return;
  }
  const seq = expectedSeq;
  const { text, lang } = speechBuf.get(seq);
  const pending = audioBuf.get(seq) || fetchAudio(text, lang);
  speechBuf.delete(seq);
  audioBuf.delete(seq);
  expectedSeq += 1;
  playing = true;
  setPhase("speaking");
  appendCaption(text);
  const token = {};
  currentAudio = token;
  // Exactly one completion per sentence: onerror + play().catch can both fire, and a second done()
  // used to start the next sentence while another was already playing (overlapping audio).
  let finished = false;
  const done = () => {
    if (finished || currentAudio !== token) return;
    finished = true;
    currentAudio = null;
    playing = false;
    lastPlaybackEnd = Date.now();
    pump();
  };
  const fallback = () => {
    if (finished || currentAudio !== token) return;
    // ElevenLabs is the only voice: never fall back to a robotic browser voice. Show the text instead.
    setHint("Voice unavailable (ElevenLabs). Showing text.");
    setTimeout(done, Math.min(4000, 400 + text.length * 45));
  };
  pending.then((url) => {
    if (currentAudio !== token) return; // cancelled meanwhile
    if (!url) return fallback();
    const audio = new Audio(url);
    token.audio = audio;
    audio.onended = () => { URL.revokeObjectURL(url); done(); };
    audio.onerror = fallback;
    audio.play().catch(fallback);
  });
}

function enqueueSpeech(ev) {
  if (playTurn !== ev.turn_id) {
    playTurn = ev.turn_id;
    expectedSeq = 0;
    speechBuf.clear();
    audioBuf.clear();
    captionParts = [];
  }
  if (ev.seq < expectedSeq || speechBuf.has(ev.seq)) return; // already played or queued: never twice
  const lang = ev.conversation_language || conversationLanguage;
  speechBuf.set(ev.seq, { text: ev.text, lang });
  audioBuf.set(ev.seq, fetchAudio(ev.text, lang));
  pump();
}

function adoptTurn(turnId) {
  currentTurn = turnId;
  if (playTurn !== turnId) {
    cancelPlayback();
    playTurn = turnId;
    captionParts = [];
  }
}

function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
  });
}

function row(label, value) {
  const line = document.createElement("div");
  line.className = "row";
  const k = document.createElement("span");
  k.textContent = label;
  const v = document.createElement("strong");
  v.textContent = value;
  line.append(k, v);
  return line;
}

function formatMoney(value, currency = "EUR") {
  if (value == null || !Number.isFinite(Number(value))) return "Price unavailable";
  return new Intl.NumberFormat(
    { en: "en-GB", de: "de-DE", fr: "fr-FR" }[conversationLanguage],
    { style: "currency", currency },
  ).format(Number(value));
}

function optionPrice(option) {
  if (option.price_label) return option.price_label;
  if (option.amount == null) return option.cost_for_rental == null ? "Price unavailable" : formatMoney(option.cost_for_rental);
  return `${formatMoney(option.amount, option.currency)}${option.unit === "per_day" ? " / day" : " once"}`;
}

function sectionTitle(text) {
  const title = document.createElement("h3");
  title.className = "review-heading";
  title.textContent = text;
  cardBody.append(title);
}

function appendSelect(label, options, selected, onChange) {
  const wrap = document.createElement("label");
  wrap.className = "review-control";
  const title = document.createElement("span");
  title.textContent = label;
  const select = document.createElement("select");
  select.disabled = configurationPending || draft.status === "confirmed";
  for (const item of options) {
    const option = document.createElement("option");
    option.value = item.value;
    option.textContent = item.label;
    option.selected = item.value === selected;
    select.append(option);
  }
  select.addEventListener("change", () => onChange(select.value));
  wrap.append(title, select);
  cardBody.append(wrap);
}

function renderBookingReview() {
  if (!bookingOptions) return;
  sectionTitle(bookingSummary ? "Review and edit before confirming" : "Choose options");

  const days = Number(bookingOptions.days || selectedOffer?.days || 0);
  const baseTotal = Number(bookingOptions.total ?? selectedOffer?.total);
  const perDay = selectedOffer?.per_day != null
    ? Number(selectedOffer.per_day)
    : (days > 0 && Number.isFinite(baseTotal) ? baseTotal / days : null);
  cardBody.append(row("Vehicle price per day", perDay == null
    ? "Price unavailable" : `${formatMoney(perDay, bookingOptions.currency)} / day`));
  if (days) cardBody.append(row("Rental length", `${days} ${days === 1 ? "day" : "days"}`));
  if (Number.isFinite(baseTotal)) cardBody.append(row("Vehicle rental", formatMoney(baseTotal, bookingOptions.currency)));

  const summaryMileage = bookingSummary?.mileage;
  const mileage = bookingOptions.mileage || [];
  if (mileage.length) {
    const current = mileage.find((item) => item.name === summaryMileage || item.code === summaryMileage)
      || mileage.find((item) => item.selected) || mileage[0];
    appendSelect("Mileage", mileage.map((item) => ({
      value: item.code,
      label: `${item.name} · ${optionPrice(item)}`,
    })), current.code, (code) => configureSelection({ mileage: code }));
  }

  const protection = bookingOptions.protection || [];
  if (protection.length) {
    const current = protection.find((item) => item.name === bookingSummary?.protection || item.code === bookingSummary?.protection)
      || protection.find((item) => item.selected) || protection.find((item) => (item.amount || 0) === 0)
      || protection[0];
    appendSelect("Protection", protection.map((item) => ({
      value: item.code,
      label: `${item.name} · ${optionPrice(item)}`,
    })), current.code, (code) => configureSelection({ protection: code }));
  }

  const addons = bookingOptions.addons || [];
  if (addons.length) {
    sectionTitle("Add-ons");
    const savedAddons = draft.booking_config?.addons || {};
    for (const item of addons) {
      const selected = bookingSummary
        ? (bookingSummary.add_ons || []).includes(item.name)
        : (Object.hasOwn(savedAddons, item.name) || item.selected === true);
      const wrap = document.createElement("label");
      wrap.className = "addon-choice";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = selected;
      checkbox.disabled = configurationPending || draft.status === "confirmed";
      const text = document.createElement("span");
      text.textContent = `${item.name} · ${optionPrice(item)}`;
      checkbox.addEventListener("change", () => configureSelection());
      wrap.append(checkbox, text);
      cardBody.append(wrap);
    }
  }

  if (bookingSummary) {
    sectionTitle("Price breakdown");
    for (const line of bookingSummary.lines || []) {
      cardBody.append(row(line.label || "Rental item",
        line.amount == null ? "Price unavailable" : formatMoney(line.amount, bookingSummary.currency)));
    }
    cardBody.append(row("Total due at pickup", bookingSummary.total_display));
    const note = document.createElement("p");
    note.className = "review-note";
    note.textContent = "Options remain editable until you confirm.";
    cardBody.append(note);
  }
}

function configureSelection(overrides = {}) {
  if (!bookingOptions || draft.status === "confirmed") return;
  const controls = [...cardBody.querySelectorAll(".addon-choice")];
  const addons = (bookingOptions.addons || []).filter((_, index) => controls[index]?.querySelector("input")?.checked)
    .map((item) => item.name);
  const removeAddons = (bookingOptions.addons || []).filter((_, index) => !controls[index]?.querySelector("input")?.checked)
    .map((item) => item.name);
  const mileageSelect = [...cardBody.querySelectorAll(".review-control")].find((item) => item.querySelector("span")?.textContent === "Mileage")?.querySelector("select");
  const protectionSelect = [...cardBody.querySelectorAll(".review-control")].find((item) => item.querySelector("span")?.textContent === "Protection")?.querySelector("select");
  configurationPending = true;
  confirmBtn.disabled = true;
  setHint("Updating your options and total…");
  send({
    type: "configure_booking",
    mileage: overrides.mileage || mileageSelect?.value,
    protection: overrides.protection || protectionSelect?.value,
    addons,
    remove_addons: removeAddons,
    user_requested: true,
  });
  renderDraft(draft);
}

const PILL = {
  collecting: ["Building the trip", ""],
  quoted: ["Priced", ""],
  awaiting_confirmation: ["Ready for you", "ready"],
  confirmed: ["Booked", "done"],
};

function renderDraft(d) {
  cardBody.replaceChildren();
  const status = d.status || "collecting";
  const [label, cls] = PILL[status] || [status, ""];
  pill.textContent = label;
  pill.className = "pill" + (cls ? " " + cls : "");

  const lines = [];
  // Values the customer did not state exactly are marked, so nothing assumed looks confirmed.
  const flag = (key, text) => {
    if ((d.unclear || []).includes(key)) return `${text} (to confirm)`;
    if ((d.assumed || []).includes(key)) return `${text} (time assumed)`;
    return text;
  };
  if (d.pickup_location) lines.push(["Pickup", d.pickup_location]);
  if (d.pickup_location) lines.push(["Drop-off", d.dropoff_location || "Same branch"]);
  if (d.pickup_at) lines.push(["From", flag("pickup_at", when(d.pickup_at))]);
  if (d.dropoff_at) lines.push(["Until", flag("dropoff_at", when(d.dropoff_at))]);
  if (d.vehicle_class) lines.push(["Class", d.vehicle_class]);
  if (d.transmission) lines.push(["Transmission", d.transmission]);
  if (d.quote && d.quote.offer) lines.push(["Car", d.quote.offer]);
  if (d.quote && d.quote.total != null) {
    lines.push(["Price", `about ${Math.round(d.quote.total)} ${d.quote.currency || "EUR"}`]);
  }
  if (Array.isArray(d.extras) && d.extras.length) {
    lines.push(["Extras", d.extras.map((e) => e.replaceAll("_", " ")).join(", ")]);
  }
  if (d.trip && typeof d.trip === "object") {
    const bits = ["purpose", "vibe", "party", "luggage"].map((k) => d.trip[k]).filter(Boolean);
    const notes = Array.isArray(d.trip.notes) ? d.trip.notes : [];
    const vibe = bits.concat(notes).join(" · ");
    if (vibe) lines.push(["Trip", vibe]);
  }
  if (d.confirmation_number) lines.push(["Confirmation", d.confirmation_number]);

  if (!lines.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "Tell me where you're going. I'll fill this in as we talk.";
    cardBody.append(empty);
  } else {
    lines.forEach(([k, v]) => cardBody.append(row(k, v)));
  }
  renderBookingReview();

  const ready = status === "awaiting_confirmation" && !!bookingSummary && !configurationPending;
  confirmBtn.disabled = !ready;
  confirmBtn.textContent = status === "confirmed"
    ? (d.confirmation_number || "Booked")
    : "Confirm booking";
}

function onEvent(ev) {
  const knownSessionId = localStorage.getItem("sixt-session-id");
  if (ev.session_id && ev.session_id !== knownSessionId) {
    localStorage.setItem("sixt-session-id", ev.session_id);
    localStorage.removeItem("sixt-last-eid");
  }
  // Event ids restart when the server restarts; a new epoch resets our watermark. (Before this, every
  // event after a server restart had a "lower" id than the stored one and was silently dropped.)
  if (ev.epoch && ev.epoch !== localStorage.getItem("sixt-epoch")) {
    localStorage.setItem("sixt-epoch", ev.epoch);
    localStorage.setItem("sixt-last-eid", "0");
  }
  if (Number.isSafeInteger(ev.eid) && ev.eid > 0) {
    const lastEid = Number(localStorage.getItem("sixt-last-eid") || 0);
    if (ev.eid <= lastEid) return;
    localStorage.setItem("sixt-last-eid", String(ev.eid));
  }
  if (ev.type === "turn_started") {
    if (ev.replayed) return;
    if (pendingClientTurn && ev.client_turn_id === pendingClientTurn) {
      pendingClientTurn = null;
      adoptTurn(ev.turn_id);
      if (ev.text && ev.merged_from) showYou(ev.text, false); // our pause-split sentence, merged into one turn
    } else if (!pendingClientTurn) {
      adoptTurn(ev.turn_id); // a system turn (confirmation, notification) or another client's turn
    }
    return;
  }
  if (typeof ev.turn_id === "number" && ev.turn_id !== currentTurn) {
    // Belongs to a turn we superseded or never adopted: no speech, no phase change.
    if (["speech", "state", "turn_done", "interrupted", "assistant_delta", "tool_call"].includes(ev.type)) return;
  }
  if (ev.replayed && ["speech", "state", "turn_done", "interrupted", "tool_call"].includes(ev.type)) return;
  switch (ev.type) {
    case "duplicate_turn":
      if (ev.client_turn_id && ev.client_turn_id === pendingClientTurn) pendingClientTurn = null;
      break;
    case "transcript_ignored":
      pendingClientTurn = null;
      setHint("I didn't catch that. Could you say it again?");
      setPhase(sessionActive ? "listening" : "asleep");
      break;
    case "ready":
      if (ev.session_id) localStorage.setItem("sixt-session-id", ev.session_id);
      setConversationLanguage(ev.conversation_language || conversationLanguage, false, false);
      draft = ev.draft || {};
      renderDraft(draft);
      break;
    case "draft":
      draft = ev.draft || {};
      renderDraft(draft);
      break;
    case "trip":
      if (ev.trip) {
        draft = ev.trip;
        selectedOffer = ev.trip.selected_offer || selectedOffer;
        renderDraft(draft);
      }
      break;
    case "booking_options":
      bookingOptions = ev.options || null;
      bookingSummary = null;
      configurationPending = false;
      renderDraft(draft);
      break;
    case "booking_summary":
      bookingSummary = ev.summary || null;
      configurationPending = false;
      setHint("");
      renderDraft(draft);
      break;
    case "language":
      setConversationLanguage(ev.conversation_language || "en", false, false);
      break;
    case "assistant_delta":
      break;
    case "speech":
      // The sentence carries its own language for TTS; it never changes the session language
      // (that is what the explicit "language" event is for).
      enqueueSpeech(ev);
      break;
    case "tool_call":
      if (TOOL_HINT[ev.name]) setHint(TOOL_HINT[ev.name]);
      break;
    case "state":
      if (ev.state === "thinking") setPhase("thinking");
      if (ev.state === "listening" && !playing && speechBuf.size === 0) setPhase(sessionActive ? "listening" : "asleep");
      break;
    case "turn_done":
      awaitingListen = true;
      pump();
      break;
    case "interrupted":
      setPhase("listening");
      break;
    case "confirmed":
      configurationPending = false;
      draft = { ...draft, status: "confirmed", confirmation_number: ev.confirmation_number };
      renderDraft(draft);
      setHint("You're booked.");
      break;
    case "error":
      configurationPending = false;
      renderDraft(draft);
      setHint(ev.message || "Something went wrong.");
      break;
    default:
      break;
  }
}

orb.addEventListener("click", () => {
  ensureMic();
  if (phase === "speaking" || phase === "thinking") {
    beginBarge();
    return;
  }
  sessionActive = true;
  armedByTap = true;
  setPhase("listening");
  setHint("I'm listening.");
});

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const text = input.value;
  input.value = "";
  submitUtterance(text);
});

confirmBtn.addEventListener("click", () => {
  if (confirmBtn.disabled) return;
  send({ type: "confirm" });
});

resetBtn.addEventListener("click", () => {
  cancelPlayback();
  pendingClientTurn = null;
  currentTurn = null;
  send({ type: "reset" });
  // a new conversation starts in the explicitly chosen language (English by default), not a detected one
  setConversationLanguage(localStorage.getItem("sixt-language") || "en", true, false);
  sessionActive = false;
  armedByTap = false;
  captionParts = [];
  captionEl.textContent = "";
  youEl.textContent = "";
  setHint("");
  setPhase("asleep");
  draft = {};
  bookingOptions = null;
  bookingSummary = null;
  selectedOffer = null;
  configurationPending = false;
  renderDraft(draft);
});

languageSelect.value = conversationLanguage;
languageSelect.addEventListener("change", () => setConversationLanguage(languageSelect.value));
window.speechSynthesis.onvoiceschanged = pickVoice;
pickVoice(conversationLanguage, ttsLocale);
renderDraft({});
connect();
