/* Voice client for the Sixt orchestrator.

The mic stays open after the first tap. Partials go to the server while the
person is still talking. "Confirm" in speech is just another sentence: only
the button sends {type:"confirm"}.
*/

const WAKE = /\b(?:hey|hi|okay|ok)\s+sixt\b/i;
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

const PHASE_COPY = {
  asleep: "Tap the orb, or say Hey Sixt.",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
};

let ws = null;
let phase = "asleep";
let sessionActive = false;
let armedByTap = false;
let activeTurn = 0;
let droppedThrough = 0;
let draft = {};
let captionParts = [];
let spokenRecently = [];
let expectedSeq = 0;
let speechBuf = new Map();
let playTurn = null;
let playing = false;
let awaitingListen = false;
let lastPartial = "";
let partialTimer = null;
let micOn = false;
let rec = null;
let voice = null;

function norm(s) {
  return (s || "").toLowerCase().replace(/[^a-z0-9\s]/g, " ").replace(/\s+/g, " ").trim();
}

function stripWake(text) {
  return text.replace(WAKE, " ").replace(/\s+/g, " ").trim();
}

function isEcho(text) {
  const n = norm(text);
  if (!n || n.length < 8) return false;
  const recent = norm(spokenRecently.join(" "));
  if (!recent) return false;
  if (recent.includes(n)) return true;
  const words = n.split(" ").filter((w) => w.length > 2);
  if (words.length < 4) return false;
  const recentWords = new Set(recent.split(" "));
  const hit = words.filter((w) => recentWords.has(w)).length;
  return hit / words.length > 0.75;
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
  send({
    type: "hello",
    ...(urlModel ? { model: urlModel } : {}),
    client_context: {
      locale: navigator.language,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      ...extra,
    },
  });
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
  expectedSeq = 0;
  playing = false;
  window.speechSynthesis.cancel();
}

function submitUtterance(raw) {
  const text = (raw || "").trim();
  if (!text) return;
  sessionActive = true;
  cancelPlayback();
  droppedThrough = activeTurn;
  captionParts = [];
  captionEl.textContent = "";
  awaitingListen = false;
  youEl.textContent = text;
  setHint("");
  setPhase("thinking");
  send({ type: "user_text", text });
}

function beginBarge() {
  cancelPlayback();
  droppedThrough = activeTurn;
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

function onInterim(raw) {
  if (isEcho(raw)) return;
  const woke = WAKE.test(raw);
  const command = stripWake(raw);
  const inSession = sessionActive || armedByTap || woke;
  if (!inSession) return;
  if ((phase === "speaking" || phase === "thinking") && command.split(/\s+/).filter(Boolean).length >= 2) {
    beginBarge();
  }
  if (command) {
    notePartial(command);
    if (phase === "listening" || phase === "asleep") youEl.textContent = command;
  }
}

function onFinal(raw) {
  const text = (raw || "").trim();
  if (!text || isEcho(text)) return;
  const woke = WAKE.test(text);
  const command = stripWake(text);
  if (!sessionActive && !armedByTap && !woke) return;
  if (woke && !command) {
    sessionActive = true;
    armedByTap = true;
    setPhase("listening");
    setHint("I'm listening.");
    return;
  }
  if (phase === "speaking" || phase === "thinking") beginBarge();
  submitUtterance(command || text);
}

function ensureMic() {
  const Rec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Rec) {
    setHint("This browser has no speech recognition. Type the trip instead.");
    return;
  }
  if (micOn) return;
  rec = new Rec();
  rec.continuous = true;
  rec.interimResults = true;
  rec.lang = navigator.language || "en-US";
  rec.onresult = (event) => {
    let interim = "";
    let finalText = "";
    for (let i = event.resultIndex; i < event.results.length; i++) {
      const piece = event.results[i][0].transcript;
      if (event.results[i].isFinal) finalText += piece;
      else interim += piece;
    }
    if (interim) onInterim(interim);
    if (finalText) onFinal(finalText);
  };
  rec.onerror = (event) => {
    if (event.error === "not-allowed" || event.error === "service-not-allowed") {
      micOn = false;
      setHint("Mic is blocked. Type the trip instead.");
    }
  };
  rec.onend = () => {
    if (!micOn) return;
    try { rec.start(); } catch (_) { /* already started */ }
  };
  try {
    rec.start();
    micOn = true;
  } catch (_) {
    setHint("Mic didn't start. Type the trip instead.");
  }
}

function pickVoice() {
  const voices = window.speechSynthesis.getVoices();
  voice = voices.find((v) => /en-GB/i.test(v.lang) && /natural|samantha|google/i.test(v.name))
    || voices.find((v) => /^en/i.test(v.lang))
    || null;
}

function appendCaption(text) {
  captionParts.push(text);
  captionEl.textContent = captionParts.join(" ");
  spokenRecently.push(text);
  if (spokenRecently.length > 4) spokenRecently.shift();
}

function pump() {
  if (playing || !speechBuf.has(expectedSeq)) {
    if (!playing && speechBuf.size === 0 && awaitingListen && sessionActive) {
      awaitingListen = false;
      setPhase("listening");
    }
    return;
  }
  const text = speechBuf.get(expectedSeq);
  speechBuf.delete(expectedSeq);
  expectedSeq += 1;
  playing = true;
  setPhase("speaking");
  appendCaption(text);
  const utter = new SpeechSynthesisUtterance(text);
  utter.rate = 1.02;
  if (voice) utter.voice = voice;
  utter.onend = utter.onerror = () => {
    playing = false;
    pump();
  };
  window.speechSynthesis.speak(utter);
}

function enqueueSpeech(ev) {
  if (playTurn !== ev.turn_id) {
    playTurn = ev.turn_id;
    expectedSeq = 0;
    speechBuf.clear();
    captionParts = [];
  }
  speechBuf.set(ev.seq, ev.text);
  pump();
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
  if (d.pickup_location) lines.push(["Pickup", d.pickup_location]);
  if (d.pickup_location) lines.push(["Drop-off", d.dropoff_location || "Same branch"]);
  if (d.pickup_at) lines.push(["From", when(d.pickup_at)]);
  if (d.dropoff_at) lines.push(["Until", when(d.dropoff_at)]);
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

  const ready = status === "awaiting_confirmation";
  confirmBtn.disabled = !ready;
  confirmBtn.textContent = status === "confirmed"
    ? (d.confirmation_number || "Booked")
    : "Confirm";
}

function onEvent(ev) {
  if (typeof ev.turn_id === "number") {
    if (ev.turn_id <= droppedThrough) return;
    activeTurn = Math.max(activeTurn, ev.turn_id);
  }
  switch (ev.type) {
    case "ready":
    case "draft":
      draft = ev.draft || {};
      renderDraft(draft);
      break;
    case "assistant_delta":
      break;
    case "speech":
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
      draft = { ...draft, status: "confirmed", confirmation_number: ev.confirmation_number };
      renderDraft(draft);
      setHint("You're booked.");
      break;
    case "error":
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
  send({ type: "reset" });
  sessionActive = false;
  armedByTap = false;
  captionParts = [];
  captionEl.textContent = "";
  youEl.textContent = "";
  setHint("");
  setPhase("asleep");
  draft = {};
  renderDraft(draft);
});

window.speechSynthesis.onvoiceschanged = pickVoice;
pickVoice();
renderDraft({});
connect();
