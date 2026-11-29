/* Voice client for the Sixt orchestrator.

The mic stays open after the first tap. Partials go to the server while the
person is still talking. "Confirm" in speech is just another sentence: only
the button sends {type:"confirm"}.
*/

const WAKE = /\b(?:(?:hey|hi|okay|ok)\s+sixt|hell?o+(?:\s+sixt)?)\b/i;
const HELLO_ONLY = /^hell?o+(?:\s+sixt)?[.!?]*$/i;
const TOOL_HINT = {
  update_trip: "Updating your trip details.",
  update_booking_draft: "Noting that.",
  get_trip_context: "Checking the route and travel conditions.",
  search_vehicles: "Searching the available fleet.",
  select_vehicle: "Checking that vehicle.",
  get_quote: "Calculating your rental price.",
  configure_booking: "Updating your rental options.",
  create_draft_booking: "Preparing the booking details.",
};
const TOOL_ACTIVITY = {
  update_trip: "Updating your trip brief",
  update_booking_draft: "Saving the booking details",
  get_trip_context: "Checking route and travel conditions",
  search_vehicles: "Searching the SIXT fleet",
  select_vehicle: "Checking the selected vehicle",
  get_quote: "Calculating the rental price",
  configure_booking: "Recalculating your options",
  create_draft_booking: "Preparing your booking",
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
const activityLine = document.getElementById("activity-line");
const progressFill = document.getElementById("trip-progress-fill");
const progressNote = document.getElementById("trip-progress-note");
const confirmNote = document.getElementById("confirm-note");
const voiceDockState = document.getElementById("voice-control-state");
const voiceDockHint = document.getElementById("voice-control-hint");

const PHASE_COPY = {
  asleep: "Ready when you are",
  listening: "Listening · go ahead",
  thinking: "Working on your request",
  speaking: "SIXT is speaking",
  error: "Connection needs attention",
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
let lastPlaybackEnd = 0;
const STOP_WORDS = /^(wait|stop|hold on|sorry|no|nein|warte|stopp|moment|attends|arr[eê]te|non)\b/i;
const NOISE = /^(?:\s|[.,!?…-])*(?:(?:uh+|um+|uhm+|hmm+|hm+|mm+|ah+|eh+|er+|erm+|oh+|ähm?|äh|euh+|thank you\.?|thanks for watching|you)(?:\s|[.,!?…-])*)*$/i;
let draft = {};
let captionParts = [];
let spokenRecently = [];
let expectedSeq = 0;
let speechBuf = new Map();
let playTurn = null;
let playing = false;
let currentAudio = null;
// Voice engine, chosen by the server (/voice/config): "browser" = the browser's own speech recognition and
// synthesis (default, no keys); "live" = OpenAI GPT-Live over WebRTC with the SIXT orchestrator as its backend.
let voiceEngine = "browser";
// ttsProvider: "browser" = speechSynthesis; anything else = the server synthesises each sentence (POST /v1/tts) with a
// neural voice and the page plays the audio. Ignored when the engine is "live" (OpenAI speaks over WebRTC itself).
let ttsProvider = "browser";
const voiceReady = fetch("/v1/voice/config")
  .then((r) => (r.ok ? r.json() : null))
  .then((cfg) => {
    if (!cfg) return;
    if (cfg.engine) voiceEngine = cfg.engine;
    if (cfg.tts && cfg.tts.provider) ttsProvider = cfg.tts.provider;
  })
  .catch(() => {});
const serverTts = () => voiceEngine !== "live" && ttsProvider !== "browser";

// One request per sentence, started as soon as the sentence arrives so the next one is ready when the last ends.
function fetchSentenceAudio(text, lang) {
  return fetch("/v1/tts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, language: lang }),
  }).then((r) => (r.ok ? r.blob() : null)).catch(() => null);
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
// speaking: short fragments contained in what we said count as echo then.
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

function showYou(text, interim) {
  youEl.textContent = text;
  youEl.classList.toggle("interim", !!interim);
}

function setVoiceLevel(level) {
  const safe = Number.isFinite(level) ? Math.max(0, Math.min(1, level)) : 0;
  document.documentElement.style.setProperty("--voice-level", safe.toFixed(3));
}

let voiceMeterFrame = 0;
let outputAudioContext = null;
let outputMeterNodes = null;
function stopVoiceMeter() {
  if (voiceMeterFrame) cancelAnimationFrame(voiceMeterFrame);
  voiceMeterFrame = 0;
  if (outputMeterNodes) {
    try {
      outputMeterNodes.source.disconnect();
      // The analyser is only a visual meter. Disconnecting it must never mute TTS.
      outputMeterNodes.source.connect(outputAudioContext.destination);
    } catch (_) {}
    try { outputMeterNodes.analyser.disconnect(); } catch (_) {}
    outputMeterNodes = null;
  }
  setVoiceLevel(0);
}

function meterPlayback(audio, token) {
  try {
    outputAudioContext ||= new AudioContext();
    if (outputAudioContext.state === "suspended") outputAudioContext.resume().catch(() => {});
    stopVoiceMeter();
    const source = outputAudioContext.createMediaElementSource(audio);
    const analyser = outputAudioContext.createAnalyser();
    analyser.fftSize = 256;
    source.connect(analyser);
    analyser.connect(outputAudioContext.destination);
    outputMeterNodes = { source, analyser };
    const samples = new Uint8Array(analyser.fftSize);
    const tick = () => {
      if (currentAudio !== token || !playing) return;
      analyser.getByteTimeDomainData(samples);
      let sum = 0;
      for (const sample of samples) {
        const v = (sample - 128) / 128;
        sum += v * v;
      }
      const rms = Math.sqrt(sum / samples.length);
      setVoiceLevel(Math.max(0, Math.min(1, (rms - 0.006) * 7.5)));
      voiceMeterFrame = requestAnimationFrame(tick);
    };
    tick();
  } catch (_) {
    // Playback remains fully functional if Web Audio metering is unavailable.
  }
}

function syncVoiceDock() {
  if (orb) {
    orb.setAttribute("aria-pressed", micOn ? "true" : "false");
    orb.setAttribute("aria-label", micOn ? "Turn microphone off" : "Turn microphone on");
    orb.dataset.active = micOn ? "true" : "false";
    orb.dataset.phase = phase;
  }
  if (voiceDockState) {
    voiceDockState.textContent = micStarting ? "CONNECTING"
      : phase === "thinking" ? "SIXT IS THINKING"
      : phase === "speaking" ? "SIXT IS SPEAKING"
      : phase === "error" ? "VOICE UNAVAILABLE"
      : micOn ? "LISTENING" : "VOICE OFF";
  }
  if (voiceDockHint) {
    voiceDockHint.textContent = micStarting ? "Connecting to your microphone…"
      : micOn ? "Tap the orange circle to switch the microphone off"
      : phase === "thinking" ? "Assistant is working · microphone off"
      : phase === "speaking" ? "Assistant is speaking · microphone off"
      : phase === "error" ? "Check permissions or continue by typing"
      : "Tap the orange circle to start speaking";
  }
}

function setPhase(next) {
  phase = next;
  document.body.dataset.phase = next;
  statusLine.textContent = PHASE_COPY[next] || next;
  if (next !== "listening" && next !== "speaking") stopVoiceMeter();
  syncVoiceDock();
}

function setHint(text) {
  hintEl.textContent = text || "";
}

function setActivity(text) {
  if (!activityLine) return;
  activityLine.textContent = text || "";
  activityLine.hidden = !text;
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
// detected mid-conversation applies to this session only.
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
  stopVoiceMeter();
  speechBuf.clear();
  expectedSeq = 0;
  if (playing) lastPlaybackEnd = Date.now();
  playing = false;
  window.speechSynthesis.cancel();
  if (currentAudio) { try { currentAudio.audio && currentAudio.audio.pause(); } catch (_) {} currentAudio = null; }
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
  // Nothing from any earlier turn may play from now on; wait for the server to acknowledge this one.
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

// ---- Local VAD gate: a transcript alone never interrupts the assistant. Barge-in needs sustained,
// real speech energy on the mic (energy VAD with adaptive noise floor; frames are 100 ms).
// A glass dropping or a door slam is shorter than VAD.minSpeechMs and is never confirmed.
const VAD = {
  minSpeechMs: 300,     // voiced audio needed before speech counts as confirmed
  minSilenceMs: 300,    // silence that ends a speech segment
  floorRatio: 3.0,      // frame is voiced when RMS > noiseFloor * ratio ...
  absMin: 0.012,        // ... and above this absolute level
  playbackBoost: 1.6,   // be stricter while our own voice is playing (speaker leakage)
  confirmedTtlMs: 2500, // a transcript may barge in if speech was confirmed within this window
};
const vad = { floor: 0.006, voicedMs: 0, silentMs: 0, speaking: false, confirmedAt: 0 };
function vadFrame(rms, frameMs = 100) {
  const boost = playing ? VAD.playbackBoost : 1;
  const voiced = rms > Math.max(VAD.absMin, vad.floor * VAD.floorRatio) * boost;
  if (voiced) {
    vad.voicedMs += frameMs;
    vad.silentMs = 0;
    if (vad.voicedMs >= VAD.minSpeechMs) { vad.speaking = true; vad.confirmedAt = Date.now(); }
  } else {
    vad.silentMs += frameMs;
    // learn the room's noise floor from non-speech frames only (slow EMA, bounded)
    vad.floor = Math.min(0.05, Math.max(0.002, vad.floor * 0.95 + rms * 0.05));
    if (vad.silentMs >= VAD.minSilenceMs) { vad.voicedMs = 0; vad.speaking = false; }
  }
}
function speechConfirmed() {
  return vad.speaking || Date.now() - vad.confirmedAt < VAD.confirmedTtlMs;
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
  if (!micOn || isEcho(raw)) return;
  const woke = WAKE.test(raw);
  const command = stripWake(raw);
  const inSession = sessionActive || armedByTap || woke;
  if (!inSession || !command) return;
  const words = command.split(/\s+/).filter(Boolean);
  // Barge in only while our voice is actually playing. While we are still thinking, the customer is
  // simply continuing their sentence: the final transcript is merged into the same turn server-side.
  // ... and only on verified speech energy (VAD), never on a bare transcript from background noise.
  if (playing && speechConfirmed() && (words.length >= 2 || STOP_WORDS.test(command))) beginBarge();
  notePartial(command);
  if (phase !== "speaking") showYou(command, true);
}

function onFinal(raw, alts = []) {
  if (!micOn) return;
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
  if (playing) {
    // a final transcript while we speak must be backed by real speech on the mic; otherwise it is noise/echo
    if (!speechConfirmed()) return;
    beginBarge();
  }
  submitUtterance(command || text, alts);
}

// ---- Speech input. Browser engine: the Web Speech API (SpeechRecognition) gives partial/final text.
// The microphone is still opened separately (below) so the local VAD gate can verify real speech energy.
const WORKLET = `class P extends AudioWorkletProcessor{constructor(){super();this.b=new Int16Array(1600);this.n=0}
process(i){const c=i[0][0];if(!c)return true;for(let k=0;k<c.length;k++){const v=Math.max(-1,Math.min(1,c[k]));
this.b[this.n++]=v<0?v*32768:v*32767;if(this.n===1600){this.port.postMessage(this.b.slice().buffer);this.n=0}}return true}}
registerProcessor("pcm16",P)`;
let micStream = null, micCtx = null, sttRecognizer = null, sttRetry = null;
let micNodes = null;

function openStt() {
  clearTimeout(sttRetry);
  if (!micOn || voiceEngine !== "browser") return;
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    stopMic().then(() => setHint("This browser has no speech recognition. Use Chrome or Edge, or type instead."));
    return;
  }
  const rec_ = new SR();
  rec_.continuous = true;
  rec_.interimResults = true;
  rec_.maxAlternatives = 3;
  rec_.lang = ttsLocale || "en-US";
  sttRecognizer = rec_;
  rec_.onresult = (e) => {
    if (sttRecognizer !== rec_) return; // a superseded recognizer must never deliver a second copy
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const res = e.results[i];
      const text = res[0].transcript;
      if (res.isFinal) {
        const alts = [];
        for (let k = 1; k < res.length; k++) alts.push(res[k].transcript);
        onFinal(text, alts);
      } else {
        onInterim(text);
      }
    }
  };
  rec_.onerror = (e) => {
    if (e.error === "not-allowed" || e.error === "service-not-allowed") {
      stopMic().then(() => setHint("Microphone or speech recognition is blocked. Allow it in the browser, or type instead."));
    } else if (e.error === "network") {
      setHint("Speech recognition lost its connection. Retrying...");
    } // "no-speech" / "aborted" are normal: onend restarts listening
  };
  rec_.onend = () => {
    if (sttRecognizer === rec_) sttRecognizer = null;
    if (micOn && voiceEngine === "browser") sttRetry = setTimeout(openStt, 250);
  };
  try { rec_.start(); } catch (_) { sttRetry = setTimeout(openStt, 500); }
}

// ---- GPT-Live engine: the mic and the assistant's voice both travel over one WebRTC connection to OpenAI.
// The server creates the session (the API key never reaches the browser); GPT-Live delegates trip logic to the
// SIXT orchestrator server-side, whose captions/cards arrive on the usual /ws events.
let live = null;
let liveHeard = "", liveHeardTimer = null;

async function startLive() {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  const pc = new RTCPeerConnection();
  const audio = new Audio();
  audio.autoplay = true;
  pc.ontrack = (e) => { audio.srcObject = e.streams[0] || new MediaStream([e.track]); };
  stream.getTracks().forEach((t) => pc.addTrack(t, stream));
  const dc = pc.createDataChannel("oai-events"); // must exist before the offer
  dc.onmessage = (e) => { try { onLiveEvent(JSON.parse(e.data)); } catch (_) { /* ignore malformed */ } };
  try {
    await pc.setLocalDescription(await pc.createOffer());
    await new Promise((resolve) => {
      if (pc.iceGatheringState === "complete") return resolve();
      const t = setTimeout(resolve, 6000);
      pc.onicegatheringstatechange = () => {
        if (pc.iceGatheringState === "complete") { clearTimeout(t); resolve(); }
      };
    });
    const res = await fetch("/live/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        sdp: pc.localDescription.sdp,
        session_id: localStorage.getItem("sixt-session-id") || "",
        language: conversationLanguage,
      }),
    });
    if (!res.ok) throw new Error((await res.text()).slice(0, 200) || `HTTP ${res.status}`);
    const data = await res.json();
    await pc.setRemoteDescription({ type: "answer", sdp: data.sdp });
  } catch (err) {
    stream.getTracks().forEach((t) => t.stop());
    try { pc.close(); } catch (_) {}
    throw err;
  }
  live = { pc, dc, stream, audio };
  micStream = stream;
  micOn = true;
}

function stopLive() {
  const l = live;
  live = null;
  if (!l) return;
  try { if (l.dc.readyState === "open") l.dc.send(JSON.stringify({ type: "session.close" })); } catch (_) {}
  setTimeout(() => { try { l.pc.close(); } catch (_) {} l.audio.srcObject = null; }, 400);
  clearTimeout(liveHeardTimer);
  liveHeard = "";
}

function onLiveEvent(ev) {
  switch (ev.type) {
    case "session.started":
      sessionActive = true;
      setPhase("listening");
      setHint("I'm listening.");
      break;
    case "session.input_transcript.delta": // fragments only: GPT-Live sends no "final" transcript event
      liveHeard += ev.delta || "";
      showYou(liveHeard.trim(), true);
      clearTimeout(liveHeardTimer);
      liveHeardTimer = setTimeout(() => {
        if (liveHeard.trim()) showYou(liveHeard.trim(), false);
        liveHeard = "";
      }, 1800);
      break;
    case "error":
      setHint((ev.error && ev.error.message) || "Voice connection problem.");
      break;
    case "session.closed":
      if (micOn) stopMic();
      break;
    default:
      break;
  }
}

let micStarting = false;
async function ensureMic() {
  if (micOn || micStarting) return;
  micStarting = true;
  syncVoiceDock();
  try { await voiceReady; await startMic(); } finally { micStarting = false; syncVoiceDock(); }
}

async function stopMic() {
  micOn = false;
  micStarting = false;
  clearTimeout(sttRetry);
  sttRetry = null;
  if (sttRecognizer) {
    const r = sttRecognizer;
    sttRecognizer = null;
    r.onend = null;
    try { r.abort(); } catch (_) { /* already stopped */ }
  }
  stopLive();
  if (micNodes) {
    try { micNodes.source.disconnect(); } catch (_) {}
    try { micNodes.worklet.disconnect(); } catch (_) {}
    try { micNodes.mute.disconnect(); } catch (_) {}
    micNodes = null;
  }
  if (micStream) {
    micStream.getTracks().forEach((track) => track.stop());
    micStream = null;
  }
  const ctx = micCtx;
  micCtx = null;
  if (ctx && ctx.state !== "closed") {
    try { await ctx.close(); } catch (_) { /* best-effort audio cleanup */ }
  }
  clearTimeout(partialTimer);
  partialTimer = null;
  lastPartial = "";
  setVoiceLevel(0);
  if (phase === "listening") setPhase("asleep");
  else syncVoiceDock();
}

async function startMic() {
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
    setPhase("error");
    setHint("This browser can't capture the microphone. Type your trip instead.");
    return;
  }

  if (voiceEngine === "live") {
    try {
      await startLive();
      return;
    } catch (err) {
      // GPT-Live unavailable (no credits, bad key, network): keep the page usable with the browser's own voice.
      const raw = String(err.message || err);
      const reason = /no credits|insufficient_quota|\b429\b/i.test(raw) ? "the OpenAI account has no credits" : "it could not connect";
      voiceEngine = "browser";
      console.warn("GPT-Live failed:", raw);
      setHint(`GPT-Live unavailable (${reason}). Using browser voice instead.`);
    }
  }

  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    micCtx = new AudioContext({ sampleRate: 16000 }); // Resample mic audio to the STT service's 16 kHz input.
    const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
    try {
      await micCtx.audioWorklet.addModule(url);
    } finally {
      URL.revokeObjectURL(url);
    }
    await micCtx.resume();

    const source = micCtx.createMediaStreamSource(micStream);
    const node = new AudioWorkletNode(micCtx, "pcm16");
    node.port.onmessage = (e) => {
      const frame = e.data;
      // One RMS per frame feeds both the VAD gate (this audio never leaves the browser) and the waveform.
      const pcm = new Int16Array(frame);
      let sum = 0;
      for (let i = 0; i < pcm.length; i++) {
        const sample = pcm[i] / 32768;
        sum += sample * sample;
      }
      const rms = Math.sqrt(sum / Math.max(1, pcm.length));
      vadFrame(rms);
      if (phase === "listening") setVoiceLevel(Math.max(0, Math.min(1, (rms - 0.004) * 11)));
    };

    // Keep the worklet in the active audio graph without monitoring the user's mic.
    const mute = micCtx.createGain();
    mute.gain.value = 0;
    source.connect(node);
    node.connect(mute);
    mute.connect(micCtx.destination);
    micNodes = { source, worklet: node, mute };

    micOn = true;
    rec = { restart() { try { sttRecognizer?.abort(); } catch (_) { /* onend reopens it in the new language */ } } };
    openStt();
  } catch (error) {
    micOn = false;
    micStream?.getTracks().forEach((track) => track.stop());
    micStream = null;
    if (micCtx && micCtx.state !== "closed") {
      try { await micCtx.close(); } catch (_) { /* best-effort cleanup */ }
    }
    micCtx = null;
    micNodes = null;
    setPhase("error");
    syncVoiceDock();
    setHint("Microphone setup failed. Check browser permissions or type your trip instead.");
  }
}

// Browsers list every installed voice and the first match is usually the worst (an old desktop voice that reads like a
// screen reader). Prefer neural / "natural" / online voices, then well-known good ones, female first for the concierge.
const VOICE_QUALITY = [/natural/i, /neural/i, /online/i, /\bsonia\b|\bava\b|\bjenny\b|\baria\b|\bemma\b|\bvivienne\b|\bseraphina\b|\bamala\b|\bdenise\b/i,
  /google/i, /samantha|ava|allison|karen|moira|anna|amelie|am\u00e9lie|audrey|marie|petra|katja|hedda/i];
function voiceScore(v) {
  let score = 0;
  VOICE_QUALITY.forEach((rx, i) => { if (rx.test(v.name)) score += (VOICE_QUALITY.length - i) * 10; });
  if (/microsoft (david|mark|zira|hazel|george|james|catherine|richard)\b(?!.*online)/i.test(v.name)) score -= 25; // legacy SAPI voices
  if (/espeak|festival/i.test(v.name)) score -= 50;
  if (!v.localService) score += 5; // online voices are the natural-sounding ones in Chrome/Edge
  return score;
}

function pickVoice(language = conversationLanguage, locale = ttsLocale) {
  const voices = window.speechSynthesis.getVoices();
  const candidates = {
    en: ["en-US", "en-GB", "en-AU"],
    de: ["de-DE", "de-AT", "de-CH"],
    fr: ["fr-FR", "fr-CA"],
  }[language] || ["en-US"];
  const ordered = [locale, ...candidates].filter((v, i, all) => all.indexOf(v) === i);
  for (const tag of ordered) {
    const matches = voices.filter((v) => v.lang.toLowerCase().replace("_", "-") === tag.toLowerCase());
    if (matches.length) {
      voice = matches.sort((a, b) => voiceScore(b) - voiceScore(a))[0];
      return;
    }
  }
  const loose = voices.filter((v) => v.lang.toLowerCase().startsWith(language + "-"));
  voice = loose.sort((a, b) => voiceScore(b) - voiceScore(a))[0] || null;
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
      setPhase(micOn ? "listening" : "asleep");
    }
    return;
  }
  const seq = expectedSeq;
  const { text, audio: pendingAudio, lang: sentenceLang } = speechBuf.get(seq);
  speechBuf.delete(seq);
  expectedSeq += 1;
  playing = true;
  setPhase("speaking");
  appendCaption(text);
  const token = {};
  currentAudio = token;
  // Exactly one completion per sentence (onend, onerror and the safety timer can all fire).
  let finished = false;
  let guard = null;
  const done = () => {
    clearTimeout(guard);
    if (finished || currentAudio !== token) return;
    finished = true;
    currentAudio = null;
    stopVoiceMeter();
    playing = false;
    lastPlaybackEnd = Date.now();
    pump();
  };
  if (voiceEngine === "live") {
    // GPT-Live speaks this itself over WebRTC; the sentence is only shown as a caption here.
    guard = setTimeout(done, Math.min(8000, 300 + text.length * 55));
    return;
  }
  const speakWithBrowserVoice = () => {
  const utter = new SpeechSynthesisUtterance(text);
  if (voice) { utter.voice = voice; utter.lang = voice.lang; } else utter.lang = ttsLocale;
  token.utter = utter;
  clearTimeout(guard);
  guard = setTimeout(done, 2500 + text.length * 90); // Chrome sometimes never fires onend
  utter.onend = done;
  utter.onerror = done;
  utter.onstart = () => {
    const tick = () => {
      if (currentAudio !== token || !playing) return;
      setVoiceLevel(0.2 + Math.random() * 0.45); // speechSynthesis exposes no audio: animate the orb while it speaks
      voiceMeterFrame = requestAnimationFrame(tick);
    };
    tick();
  };
  window.speechSynthesis.speak(utter);
  };

  if (pendingAudio) {
    // Server neural voice. The sentence is already being synthesised; if that fails for any reason the browser voice
    // speaks this one sentence instead, so the assistant never goes silent.
    guard = setTimeout(() => { if (!token.started) speakWithBrowserVoice(); }, 12000);
    pendingAudio.then((blob) => {
      if (finished || currentAudio !== token) return;
      if (!blob || !blob.size) { clearTimeout(guard); return speakWithBrowserVoice(); }
      const url = URL.createObjectURL(blob);
      const el = new Audio(url);
      token.audio = el;
      const release = () => { try { URL.revokeObjectURL(url); } catch (_) {} };
      el.onended = () => { release(); done(); };
      el.onerror = () => { release(); if (!finished && currentAudio === token) { clearTimeout(guard); speakWithBrowserVoice(); } };
      el.onplaying = () => { token.started = true; clearTimeout(guard); guard = setTimeout(done, 30000); meterPlayback(el, token); };
      el.play().catch(() => { release(); if (!finished && currentAudio === token) { clearTimeout(guard); speakWithBrowserVoice(); } });
    });
    return;
  }
  speakWithBrowserVoice();
}

function enqueueSpeech(ev) {
  if (playTurn !== ev.turn_id) {
    playTurn = ev.turn_id;
    expectedSeq = 0;
    speechBuf.clear();
    captionParts = [];
  }
  if (ev.seq < expectedSeq || speechBuf.has(ev.seq)) return; // already played or queued: never twice
  const lang = ev.conversation_language || conversationLanguage;
  speechBuf.set(ev.seq, { text: ev.text, lang, audio: serverTts() && ev.kind !== "filler" ? fetchSentenceAudio(ev.text, lang) : null });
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

// Values the customer did not state exactly are labelled, so nothing assumed looks confirmed.
// Works for both the full TripState (slot_meta) and the compact draft view (assumed / unclear).
function slotMeta(d, key) {
  const m = (d.slot_meta || {})[key];
  if ((d.unclear || []).includes(key) || m?.ambiguous) return "To confirm · the date you gave can mean two days";
  if ((d.assumed || []).includes(key) || m?.status === "inferred") return "Time assumed · tell me if you prefer another";
  return undefined;
}

function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString({ en: "en-GB", de: "de-DE", fr: "fr-FR" }[conversationLanguage] || "en-GB", {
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

function checkoutCategory(title, description, className = "") {
  const section = document.createElement("section");
  section.className = `checkout-category ${className}`.trim();
  const heading = document.createElement("div");
  heading.className = "checkout-category-head";
  const headingText = document.createElement("h4");
  headingText.textContent = title;
  const supporting = document.createElement("p");
  supporting.textContent = description;
  heading.append(headingText, supporting);
  section.append(heading);
  cardBody.append(section);
  return section;
}

function appendSelect(label, options, selected, onChange, parent = cardBody) {
  const wrap = document.createElement("label");
  wrap.className = "review-control";
  const title = document.createElement("span");
  title.textContent = label;
  const select = document.createElement("select");
  select.disabled = configurationPending || draft.status === "confirmed";
  if (!selected) {
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Select an option";
    placeholder.selected = true;
    select.append(placeholder);
  }
  for (const item of options) {
    const option = document.createElement("option");
    option.value = item.value;
    option.textContent = item.label;
    option.selected = item.value === selected;
    select.append(option);
  }
  select.addEventListener("change", () => onChange(select.value));
  wrap.append(title, select);
  parent.append(wrap);
}

function optionDescription(item) {
  return item.description || item.details || item.coverage_description || item.subtitle || item.short_description || "";
}

function optionCode(item) {
  return item.code ?? item.id ?? "";
}

function renderBookingReview() {
  if (!bookingOptions) return;
  sectionTitle("Configure your rental");

  const days = Number(bookingOptions.days || selectedOffer?.days || 0);
  const baseTotal = Number(bookingOptions.total ?? selectedOffer?.total);
  const perDay = selectedOffer?.per_day != null
    ? Number(selectedOffer.per_day)
    : (days > 0 && Number.isFinite(baseTotal) ? baseTotal / days : null);
  const base = document.createElement("div");
  base.className = "checkout-base-summary";
  const vehiclePrice = document.createElement("div");
  vehiclePrice.className = "checkout-base-price";
  vehiclePrice.innerHTML = `<span>Vehicle rental</span><strong>${Number.isFinite(baseTotal) ? formatMoney(baseTotal, bookingOptions.currency) : "Price unavailable"}</strong>`;
  const rentalMeta = document.createElement("p");
  rentalMeta.textContent = [
    perDay == null ? "Daily rate unavailable" : `${formatMoney(perDay, bookingOptions.currency)} per day`,
    days ? `${days} ${days === 1 ? "day" : "days"}` : "",
  ].filter(Boolean).join(" · ");
  base.append(vehiclePrice, rentalMeta);
  cardBody.append(base);

  // STEP 5 — mileage plan. All option labels and prices come from the SIXT payload.
  const mileage = bookingOptions.mileage?.length ? bookingOptions.mileage : (bookingOptions.mileage_options || []);
  if (mileage.length) {
    const category = checkoutCategory("Mileage plan", "Choose how much distance is included.", "mileage-category");
    const summaryMileage = bookingSummary?.mileage;
    const current = mileage.find((item) => item.name === summaryMileage || item.code === summaryMileage || item.id === summaryMileage)
      || mileage.find((item) => item.selected);
    appendSelect("Mileage allowance", mileage.map((item) => ({
      value: String(optionCode(item)),
      label: `${item.name || "Mileage option"} · ${optionPrice(item)}`,
    })), current ? String(optionCode(current)) : "", (code) => configureSelection({ mileage: code }), category);
  }

  // STEP 6 — insurance/protection is its own category, never mixed with extras.
  const protection = bookingOptions.protection?.length ? bookingOptions.protection
    : bookingOptions.insurance?.length ? bookingOptions.insurance
      : (bookingOptions.protection_options || []);
  if (protection.length) {
    const group = document.createElement("div");
    group.className = "protection-options";
    const category = checkoutCategory("Insurance & protection", "Compare the cover options available for this rental.", "protection-category");
    category.append(group);
    const summaryProtection = bookingSummary?.protection;
    const chosen = protection.find((item) => item.name === summaryProtection || optionCode(item) === summaryProtection)
      || protection.find((item) => item.selected === true);
    for (const item of protection) {
      const code = String(optionCode(item));
      const label = document.createElement("label");
      label.className = "protection-option";
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "sixt-protection";
      radio.value = code;
      radio.checked = !!chosen && (chosen === item || (optionCode(chosen) && optionCode(chosen) === optionCode(item)));
      radio.disabled = configurationPending || draft.status === "confirmed" || !code;
      const copy = document.createElement("span");
      copy.className = "protection-copy";
      const name = document.createElement("strong");
      name.textContent = item.name || "Protection option";
      const description = document.createElement("small");
      description.textContent = optionDescription(item);
      const price = document.createElement("b");
      price.className = "option-price";
      price.textContent = optionPrice(item);
      copy.append(name);
      if (description.textContent) copy.append(description);
      label.append(radio, copy, price);
      radio.addEventListener("change", () => configureSelection({ protection: code }));
      group.append(label);
    }
  }

  // STEP 7 — paid extras remain individually opt-in and visually separate.
  const addons = bookingOptions.addons?.length ? bookingOptions.addons : (bookingOptions.add_ons || []);
  if (addons.length) {
    const group = document.createElement("div");
    group.className = "addon-options";
    const category = checkoutCategory("Extras & add-ons", "Add only what you need. Every extra is optional.", "addons-category");
    category.append(group);
    const savedAddons = draft.booking_config?.addons || {};
    const summaryAddons = bookingSummary?.add_ons || [];
    for (const item of addons) {
      const key = item.name || item.code || item.id || "";
      const selected = bookingSummary
        ? summaryAddons.includes(item.name) || summaryAddons.includes(item.code) || summaryAddons.includes(item.id)
        : ((savedAddons[key] != null && savedAddons[key] !== false && savedAddons[key] !== 0)
          || item.selected === true);
      const wrap = document.createElement("label");
      wrap.className = "addon-choice";
      wrap.dataset.addonName = key;
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = selected;
      checkbox.disabled = configurationPending || draft.status === "confirmed";
      const copy = document.createElement("span");
      copy.className = "addon-copy";
      const name = document.createElement("strong");
      name.textContent = item.name || "Optional extra";
      const description = document.createElement("small");
      description.textContent = optionDescription(item);
      copy.append(name);
      if (description.textContent) copy.append(description);
      const price = document.createElement("b");
      price.className = "option-price";
      price.textContent = optionPrice(item);
      checkbox.addEventListener("change", () => configureSelection());
      wrap.append(checkbox, copy, price);
      group.append(wrap);
    }
  }

  if (bookingSummary) {
    const category = checkoutCategory("Price breakdown", "A transparent summary of the current configuration.", "checkout-summary-category");
    for (const line of bookingSummary.lines || []) {
      const rowEl = row(line.label || "Rental item",
        line.amount == null ? "Price unavailable" : formatMoney(line.amount, bookingSummary.currency));
      category.append(rowEl);
    }
    const total = document.createElement("div");
    total.className = "checkout-total";
    const totalLabel = document.createElement("span");
    totalLabel.textContent = "Total due at pickup";
    const totalValue = document.createElement("strong");
    totalValue.textContent = bookingSummary.total_display || "Price unavailable";
    total.append(totalLabel, totalValue);
    category.append(total);
    const note = document.createElement("p");
    note.className = "review-note";
    note.textContent = "Options remain editable until you confirm.";
    category.append(note);
  }
}

function configureSelection(overrides = {}) {
  if (!bookingOptions || draft.status === "confirmed" || configurationPending) return;
  const availableAddons = bookingOptions.addons?.length ? bookingOptions.addons : (bookingOptions.add_ons || []);
  const addons = availableAddons
    .filter((item) => {
      const control = [...cardBody.querySelectorAll("[data-addon-name]")]
        .find((el) => el.dataset.addonName === (item.name || item.code || item.id || ""));
      return !!control?.querySelector("input")?.checked;
    })
    .map((item) => item.name || item.code || item.id);
  const removeAddons = availableAddons
    .filter((item) => !addons.includes(item.name || item.code || item.id))
    .map((item) => item.name || item.code || item.id);
  const mileageSelect = [...cardBody.querySelectorAll(".review-control")]
    .find((item) => item.querySelector("span")?.textContent === "Mileage allowance")?.querySelector("select");
  const protectionRadio = cardBody.querySelector('input[name="sixt-protection"]:checked');
  const payload = {
    type: "configure_booking",
    addons,
    remove_addons: removeAddons,
    user_requested: true,
  };
  const mileageCode = overrides.mileage ?? mileageSelect?.value;
  const protectionCode = overrides.protection ?? protectionRadio?.value;
  if (mileageCode) payload.mileage = mileageCode;
  if (protectionCode) payload.protection = protectionCode;
  configurationPending = true;
  confirmBtn.disabled = true;
  setHint("Updating your options and total…");
  send(payload);
  renderDraft(draft);
}
const PILL = {
  collecting: ["Planning", ""],
  quoted: ["Quote ready", ""],
  awaiting_confirmation: ["Review & confirm", "ready"],
  confirmed: ["Booked", "done"],
};

function fieldSection(title, items, kind = "detail") {
  const valid = items.filter((item) => item && item.value !== null && item.value !== undefined && String(item.value).trim() !== "");
  if (!valid.length) return;
  const section = document.createElement("section");
  section.className = "field-section";
  const heading = document.createElement("h3");
  heading.className = "field-section-title";
  heading.textContent = title;
  section.append(heading);
  for (const item of valid) {
    const line = document.createElement("div");
    line.className = "field-row";
    const copy = document.createElement("div");
    copy.className = "field-copy";
    const label = document.createElement("span");
    label.className = "field-label";
    label.textContent = item.label;
    const value = document.createElement("strong");
    value.className = "field-value";
    value.textContent = String(item.value);
    const meta = document.createElement("span");
    meta.className = "field-meta" + (kind === "context" ? " context" : "");
    meta.textContent = item.meta || (kind === "context" ? "Assistant context" : "From your trip details");
    copy.append(label, value, meta);
    line.append(copy);
    if (item.editPrompt && draft.status !== "confirmed") {
      const edit = document.createElement("button");
      edit.type = "button";
      edit.className = "field-edit";
      edit.textContent = "Edit";
      edit.setAttribute("aria-label", `Edit ${item.label}`);
      edit.addEventListener("click", () => {
        input.value = item.editPrompt;
        input.focus();
        input.scrollIntoView({ behavior: "smooth", block: "center" });
        setHint(`Tell me the updated ${item.label.toLowerCase()} and I’ll revise it.`);
      });
      line.append(edit);
    }
    section.append(line);
  }
  cardBody.append(section);
}

function renderDraft(d) {
  cardBody.replaceChildren();
  const status = d.status || "collecting";
  const [label, cls] = PILL[status] || [status, ""];
  pill.textContent = label;
  pill.className = "pill" + (cls ? " " + cls : "");
  document.body.dataset.bookingState = status;

  const progress = {
    collecting: [14, "Start with your destination and dates."],
    quoted: [48, "A rental quote is available. Review your options."],
    awaiting_confirmation: [82, "Your booking is ready for your review."],
    confirmed: [100, "Booking confirmed. Your journey continues in My journey."],
  }[status] || [10, "Your trip is taking shape."];
  if (progressFill) progressFill.style.width = `${progress[0]}%`;
  if (progressNote) progressNote.textContent = progress[1];

  const route = [];
  if (d.pickup_location) route.push({ label: "Pickup branch", value: d.pickup_location, editPrompt: "Change the pickup location to " });
  if (d.dropoff_location) route.push({ label: "Return branch", value: d.dropoff_location, editPrompt: "Change the return location to " });
  else if (d.pickup_location) route.push({ label: "Return branch", value: "Same as pickup", meta: "Default assumption · change if needed", editPrompt: "Change the return location to " });
  if (d.destination) route.push({ label: "Destination", value: d.destination, editPrompt: "Change my destination to " });
  if (d.pickup_at) route.push({ label: "Pickup time", value: when(d.pickup_at), meta: slotMeta(d, "pickup_at"), editPrompt: "Change the pickup date and time to " });
  if (d.dropoff_at) route.push({ label: "Return time", value: when(d.dropoff_at), meta: slotMeta(d, "dropoff_at"), editPrompt: "Change the return date and time to " });
  fieldSection("Route & timing", route);

  const preferences = d.preferences || {};
  const selected = d.selected_offer || selectedOffer || {};
  const vehicle = [];
  if (preferences.brands?.length) vehicle.push({ label: "Preferred brand", value: preferences.brands.join(", "), editPrompt: "Change my preferred car brand to " });
  if (selected.title) vehicle.push({ label: "Selected vehicle", value: selected.title.replace(/ or similar/i, "") });
  if (d.vehicle_class) vehicle.push({ label: "Vehicle class", value: d.vehicle_class, editPrompt: "Change the vehicle class to " });
  if (d.transmission) vehicle.push({ label: "Transmission", value: d.transmission, editPrompt: "I prefer " });
  if (Array.isArray(d.extras) && d.extras.length) vehicle.push({ label: "Requested extras", value: d.extras.map((e) => String(e).replaceAll("_", " ")).join(", "), editPrompt: "Change my requested extras to " });
  fieldSection("Vehicle preferences", vehicle);

  const travellers = d.travellers || {};
  const people = d.passengers ?? (travellers.adults != null ? Number(travellers.adults) + Number(travellers.children || 0) : null);
  const party = [];
  if (people != null) party.push({ label: "Travellers", value: `${people} ${people === 1 ? "person" : "people"}`, editPrompt: "Change the number of travellers to " });
  if (travellers.adults != null) party.push({ label: "Adults", value: String(travellers.adults), editPrompt: "Change the number of adults to " });
  if (travellers.children) party.push({ label: "Children", value: String(travellers.children), editPrompt: "Change the number of children to " });
  if (travellers.pets?.length) party.push({ label: "Travelling with", value: travellers.pets.join(", "), editPrompt: "Update the pets travelling with me: " });
  if (preferences.budget_total != null) party.push({ label: "Total budget", value: formatMoney(preferences.budget_total), editPrompt: "Set my total rental budget to " });
  if (preferences.comfort) party.push({ label: "Comfort", value: preferences.comfort, editPrompt: "I prefer a " });
  if (preferences.ev != null) party.push({ label: "Powertrain", value: preferences.ev ? "Electric preferred" : "No electric preference" });
  if (d.driver_age != null) party.push({ label: "Driver age", value: String(d.driver_age), editPrompt: "The driver's age is " });
  fieldSection("Travellers & requirements", party);

  const context = d.trip || {};
  const softContext = [];
  for (const [key, caption] of [["purpose", "Trip purpose"], ["vibe", "Travel style"], ["party", "Party context"], ["luggage", "Luggage"]]) {
    if (context[key]) softContext.push({ label: caption, value: context[key] });
  }
  if (Array.isArray(context.notes) && context.notes.length) softContext.push({ label: "Notes", value: context.notes.join(" · ") });
  fieldSection("Travel context", softContext, "context");

  if (d.quote?.total != null && !bookingSummary) {
    const quoted = document.createElement("div");
    quoted.className = "field-row";
    quoted.innerHTML = "<div class='field-copy'><span class='field-label'>Latest estimate</span><strong class='field-value'></strong><span class='field-meta'>Estimate · not a final total</span></div>";
    quoted.querySelector(".field-value").textContent = `${formatMoney(d.quote.total, d.quote.currency || "EUR")}`;
    cardBody.append(quoted);
  }
  if (d.confirmation_number) {
    fieldSection("Reservation", [{ label: "Confirmation number", value: d.confirmation_number }]);
  }

  if (!cardBody.children.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.innerHTML = "<span class='empty-orbit' aria-hidden='true'>✳</span><p class='empty-title'>A blank page. A better journey.</p><p class='empty'>Share your plans naturally. I’ll organise the details as we go.</p>";
    cardBody.append(empty);
  }
  renderBookingReview();

  const ready = status === "awaiting_confirmation" && !!bookingSummary && !configurationPending;
  confirmBtn.disabled = !ready;
  confirmBtn.textContent = status === "confirmed"
    ? (d.confirmation_number || "Booking confirmed")
    : "Confirm booking";
  if (confirmNote) {
    confirmNote.textContent = status === "confirmed"
      ? "Confirmed by the booking service. Open My journey for the route to the branch and your car."
      : status === "awaiting_confirmation"
        ? "Review the rental total and options above. Your booking is not confirmed yet."
        : "No booking is created until you review and confirm.";
  }
}
function onEvent(ev) {
  const knownSessionId = localStorage.getItem("sixt-session-id");
  if (ev.session_id && ev.session_id !== knownSessionId) {
    localStorage.setItem("sixt-session-id", ev.session_id);
    localStorage.removeItem("sixt-last-eid");
  }
  // Event ids restart when the server restarts; a new epoch resets our watermark. (Before, every event
  // after a server restart had a "lower" id than the stored one and was silently dropped.)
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
      if (ev.text && ev.merged_from) showYou(ev.text, false); // a pause-split sentence, merged into one turn
    } else if (!pendingClientTurn) {
      adoptTurn(ev.turn_id); // a system turn (confirmation, notification) or another client's turn
    }
    return;
  }
  if (typeof ev.turn_id === "number" && ev.turn_id !== currentTurn) {
    // Belongs to a turn we superseded or never adopted: no speech, no phase change.
    if (["speech", "state", "turn_done", "interrupted", "assistant_delta", "tool_call", "tool_result"].includes(ev.type)) return;
  }
  if (ev.replayed && ["speech", "state", "turn_done", "interrupted", "tool_call", "tool_result"].includes(ev.type)) return;
  switch (ev.type) {
    case "duplicate_turn":
      if (ev.client_turn_id && ev.client_turn_id === pendingClientTurn) pendingClientTurn = null;
      break;
    case "transcript_ignored":
      pendingClientTurn = null;
      setHint("I didn't catch that. Could you say it again?");
      setPhase(micOn && sessionActive ? "listening" : "asleep");
      break;
    case "munich_weather":
      // Real current Munich conditions from the backend weather service (decorative car atmosphere only).
      if (ev.weather && window.SIXTWeatherUI) window.SIXTWeatherUI.set(ev.weather);
      break;
    case "notice":
      if (ev.message) setHint(ev.message);
      break;
    case "ready":
      if (ev.session_id) localStorage.setItem("sixt-session-id", ev.session_id);
      setConversationLanguage(ev.conversation_language || conversationLanguage, false, false);
      // `ready` includes both the compact legacy draft and the full TripState.
      // Prefer TripState so restored sessions immediately show preferences and selections.
      draft = ev.trip || ev.draft || {};
      selectedOffer = draft.selected_offer || null;
      renderDraft(draft);
      break;
    case "draft":
      draft = ev.draft || {};
      renderDraft(draft);
      break;
    case "trip":
      if (ev.trip) {
        draft = ev.trip;
        selectedOffer = ev.trip.selected_offer || null;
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
      // (the explicit "language" event does that).
      enqueueSpeech(ev);
      break;
    case "tool_call":
      if (TOOL_HINT[ev.name]) setHint(TOOL_HINT[ev.name]);
      setActivity(TOOL_ACTIVITY[ev.name] || "Working on your request");
      break;
    case "tool_result":
      if (ev.result?.error) setActivity(`Couldn’t complete ${ev.name.replaceAll("_", " ")}: ${ev.result.error}`);
      else if (TOOL_ACTIVITY[ev.name]) setActivity(`${TOOL_ACTIVITY[ev.name]} · done`);
      break;
    case "state":
      if (ev.state === "thinking") setPhase("thinking");
      if (ev.state === "listening" && !playing && speechBuf.size === 0) setPhase(micOn && sessionActive ? "listening" : "asleep");
      break;
    case "turn_done":
      setActivity("");
      awaitingListen = true;
      pump();
      break;
    case "interrupted":
      setPhase(micOn ? "listening" : "asleep");
      break;
    case "confirmed":
      configurationPending = false;
      draft = { ...draft, status: "confirmed", confirmation_number: ev.confirmation_number };
      renderDraft(draft);
      setActivity(ev.simulated ? "Demo reservation confirmed" : "Reservation confirmed by the booking service");
      setHint("You're booked.");
      break;
    case "error":
      configurationPending = false;
      renderDraft(draft);
      setPhase("error");
      setActivity("Request failed · check the message below");
      setHint(ev.message || "Something went wrong.");
      break;
    default:
      break;
  }
}

orb.addEventListener("click", async () => {
  if (micOn) {
    await stopMic();
    armedByTap = false;
    if (phase !== "speaking" && phase !== "thinking") setPhase("asleep");
    setHint("Microphone off.");
    return;
  }
  await ensureMic();
  if (!micOn) return; // Never show a live listening state without an active microphone.
  sessionActive = true;
  armedByTap = true;
  setPhase("listening");
  setHint("I'm listening. Tap the orange circle again to switch the microphone off.");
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
  showYou("", false);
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
