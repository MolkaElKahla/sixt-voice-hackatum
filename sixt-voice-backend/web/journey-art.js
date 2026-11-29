/* Illustrated assets for the simulated journey stages.
   - Vehicle views: one consistent graphite BMW-style wagon rendered from every inspection angle (designed placeholders,
     not photographs and not the customer's real car).
   - Sample documents: obviously fictional, with a large "DEMO - NOT VALID" watermark. No real credential layout,
     security features, QR codes or machine-readable zones. */
window.JourneyArt = (() => {
  const W = 640, H = 400;
  let uid = 0;
  const wrap = (inner, id) => `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" role="img" aria-hidden="true">
    <defs>
      <radialGradient id="bg${id}" cx="50%" cy="80%" r="80%"><stop offset="0" stop-color="#34353d"/><stop offset=".6" stop-color="#16171b"/><stop offset="1" stop-color="#09090b"/></radialGradient>
      <linearGradient id="bd${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#4a4b55"/><stop offset=".45" stop-color="#26272d"/><stop offset="1" stop-color="#101114"/></linearGradient>
      <linearGradient id="gl${id}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#27384b"/><stop offset=".5" stop-color="#101a25"/><stop offset="1" stop-color="#0a0e14"/></linearGradient>
      <linearGradient id="al${id}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#c9ccd6"/><stop offset=".5" stop-color="#7d808b"/><stop offset="1" stop-color="#4a4c55"/></linearGradient>
      <linearGradient id="sh${id}" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".5" stop-color="#fff" stop-opacity=".16"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>
    </defs>
    <rect width="${W}" height="${H}" fill="url(#bg${id})"/>${inner}</svg>`;

  const wheel = (cx, cy, r, id, spokes = 5) => {
    let s = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="#07070a"/><circle cx="${cx}" cy="${cy}" r="${r * 0.72}" fill="url(#al${id})"/><circle cx="${cx}" cy="${cy}" r="${r * 0.58}" fill="#17181c"/>`;
    for (let i = 0; i < spokes; i++) {
      const a = (i / spokes) * Math.PI * 2 - Math.PI / 2;
      s += `<path d="M${cx} ${cy} L${(cx + Math.cos(a - 0.2) * r * 0.7).toFixed(1)} ${(cy + Math.sin(a - 0.2) * r * 0.7).toFixed(1)} L${(cx + Math.cos(a + 0.2) * r * 0.7).toFixed(1)} ${(cy + Math.sin(a + 0.2) * r * 0.7).toFixed(1)} Z" fill="url(#al${id})"/>`;
    }
    return s + `<circle cx="${cx}" cy="${cy}" r="${r * 0.14}" fill="#2d2e34" stroke="#8d8f99" stroke-width="2"/>`;
  };
  const plate = (x, y, w = 96) => `<rect x="${x}" y="${y}" width="${w}" height="26" rx="4" fill="#ecebe5"/><rect x="${x + 3}" y="${y + 3}" width="${w - 6}" height="20" rx="2" fill="none" stroke="#1d3b8b" stroke-width="1.4"/><text x="${x + w / 2}" y="${y + 19}" text-anchor="middle" font-family="Manrope,Arial,sans-serif" font-weight="800" font-size="15" fill="#1a1a1d">M-SX 4821</text>`;
  const shadow = (cx = 320, cy = 338, rx = 250) => `<ellipse cx="${cx}" cy="${cy}" rx="${rx}" ry="20" fill="#000" opacity=".55"/>`;

  // side profile, front pointing LEFT (the car's left side seen from outside)
  const side = (id, flip) => `${shadow()}<g ${flip ? 'transform="translate(640 0) scale(-1 1)"' : ""}>
    <path d="M52 282 C52 252 72 242 104 238 L146 228 C172 190 204 172 250 170 L438 170 C478 170 500 186 516 216 L548 230 C570 238 590 252 590 282 Z" fill="url(#bd${id})" stroke="#6a6b76" stroke-width="1.5"/>
    <path d="M204 224 C214 198 232 184 256 184 L302 184 L298 224 Z" fill="url(#gl${id})"/>
    <path d="M312 184 L424 184 C444 186 458 202 468 224 L312 224 Z" fill="url(#gl${id})"/>
    <path d="M302 184 L306 270 M424 184 L432 270" stroke="#0b0b0d" stroke-width="2" opacity=".7"/>
    <rect x="266" y="236" width="26" height="6" rx="3" fill="#8b8d97"/><rect x="368" y="236" width="26" height="6" rx="3" fill="#8b8d97"/>
    <path d="M178 226 L206 222 L206 236 L186 238 Z" fill="#1a1b20" stroke="#5c5d68"/>
    <path d="M52 262 L60 252 L84 250 L84 266 Z" fill="#d9dde6" opacity=".9"/><path d="M576 250 L590 262 L590 272 L572 266 Z" fill="#a8261f"/>
    <path d="M110 246 C260 236 420 238 540 250" stroke="url(#sh${id})" stroke-width="10" fill="none" opacity=".7"/>
    ${wheel(164, 286, 44, id)}${wheel(486, 286, 44, id)}
    <path d="M114 270 A50 50 0 0 1 214 270" stroke="#09090b" stroke-width="6" fill="none"/><path d="M436 270 A50 50 0 0 1 536 270" stroke="#09090b" stroke-width="6" fill="none"/></g>`;

  const front = (id) => `${shadow()}
    <path d="M118 316 L118 224 C118 204 130 196 156 190 L186 188 L224 112 C240 98 400 98 416 112 L454 188 L484 190 C510 196 522 204 522 224 L522 316 Z" fill="url(#bd${id})" stroke="#6a6b76" stroke-width="1.5"/>
    <path d="M214 184 L244 120 C262 110 378 110 396 120 L426 184 Z" fill="url(#gl${id})"/>
    <path d="M232 182 L254 128" stroke="#fff" stroke-opacity=".08" stroke-width="10"/>
    <path d="M132 222 L236 208 L240 236 L140 250 Z" fill="#dfe3ec" opacity=".92"/><path d="M508 222 L404 208 L400 236 L500 250 Z" fill="#dfe3ec" opacity=".92"/>
    <path d="M150 226 L226 216 L228 228 L152 238 Z" fill="#4a5568"/><path d="M490 226 L414 216 L412 228 L488 238 Z" fill="#4a5568"/>
    <rect x="262" y="226" width="50" height="50" rx="14" fill="#08080a" stroke="#6a6b76" stroke-width="2"/><rect x="328" y="226" width="50" height="50" rx="14" fill="#08080a" stroke="#6a6b76" stroke-width="2"/>
    <path d="M270 238 H304 M270 250 H304 M270 262 H304 M336 238 H370 M336 250 H370 M336 262 H370" stroke="#3a3b42" stroke-width="3"/>
    <rect x="178" y="290" width="284" height="22" rx="11" fill="#08080a"/>${plate(272, 284)}
    <rect x="96" y="186" width="30" height="16" rx="6" fill="#1b1c21" stroke="#5c5d68"/><rect x="514" y="186" width="30" height="16" rx="6" fill="#1b1c21" stroke="#5c5d68"/>
    <ellipse cx="156" cy="322" rx="38" ry="14" fill="#07070a"/><ellipse cx="484" cy="322" rx="38" ry="14" fill="#07070a"/>`;

  const rear = (id) => `${shadow()}
    <path d="M122 316 L122 218 C122 200 134 192 160 188 L196 186 L222 122 C236 108 404 108 418 122 L444 186 L480 188 C506 192 518 200 518 218 L518 316 Z" fill="url(#bd${id})" stroke="#6a6b76" stroke-width="1.5"/>
    <path d="M222 182 L240 128 C256 118 384 118 400 128 L418 182 Z" fill="url(#gl${id})"/>
    <path d="M132 206 L262 202 L262 226 L136 232 Z" fill="#b5251e"/><path d="M508 206 L378 202 L378 226 L504 232 Z" fill="#b5251e"/>
    <path d="M140 210 L254 207" stroke="#ff6a5f" stroke-width="3" opacity=".7"/><path d="M500 210 L386 207" stroke="#ff6a5f" stroke-width="3" opacity=".7"/>
    <path d="M200 244 H440" stroke="#0b0b0d" stroke-width="2" opacity=".7"/>
    ${plate(272, 252)}
    <rect x="150" y="288" width="340" height="22" rx="11" fill="#0b0b0d"/>
    <ellipse cx="226" cy="312" rx="16" ry="7" fill="#2d2e34" stroke="#8d8f99"/><ellipse cx="414" cy="312" rx="16" ry="7" fill="#2d2e34" stroke="#8d8f99"/>
    <ellipse cx="160" cy="324" rx="34" ry="13" fill="#07070a"/><ellipse cx="480" cy="324" rx="34" ry="13" fill="#07070a"/>`;

  const threeQuarter = (id) => `${shadow(330, 340, 260)}
    <g transform="translate(150 0) scale(.78 1)">
      <path d="M52 282 C52 252 72 242 104 238 L146 228 C172 190 204 172 250 170 L438 170 C478 170 500 186 516 216 L548 230 C570 238 590 252 590 282 Z" fill="url(#bd${id})" stroke="#6a6b76" stroke-width="1.5"/>
      <path d="M204 224 C214 198 232 184 256 184 L302 184 L298 224 Z" fill="url(#gl${id})"/><path d="M312 184 L424 184 C444 186 458 202 468 224 L312 224 Z" fill="url(#gl${id})"/>
      <path d="M302 184 L306 270 M424 184 L432 270" stroke="#0b0b0d" stroke-width="2" opacity=".7"/>
      ${wheel(486, 286, 44, id)}</g>
    <path d="M120 300 L120 246 C120 226 134 218 160 212 L196 208 L226 150 C238 140 262 140 270 148 L270 300 Z" fill="url(#bd${id})" stroke="#6a6b76" stroke-width="1.5"/>
    <path d="M214 204 L240 156 C250 150 262 150 268 154 L268 204 Z" fill="url(#gl${id})"/>
    <path d="M128 244 L190 232 L194 256 L134 268 Z" fill="#dfe3ec" opacity=".92"/>
    <rect x="198" y="248" width="34" height="38" rx="10" fill="#08080a" stroke="#6a6b76" stroke-width="2"/>
    <rect x="150" y="288" width="110" height="18" rx="9" fill="#08080a"/>${wheel(176, 312, 36, id)}`;

  const windscreen = (id) => `
    <path d="M70 360 L130 120 C140 84 200 64 320 64 C440 64 500 84 510 120 L570 360 Z" fill="url(#gl${id})" stroke="#6a6b76" stroke-width="3"/>
    <path d="M140 340 L190 120 C200 100 250 92 320 92" stroke="#fff" stroke-opacity=".1" stroke-width="40" fill="none"/>
    <path d="M110 330 L420 232" stroke="#d9dde6" stroke-width="7" stroke-linecap="round"/><path d="M110 330 L316 262" stroke="#d9dde6" stroke-width="5" stroke-linecap="round" opacity=".6"/>
    <rect x="252" y="40" width="136" height="38" rx="10" fill="#101114" stroke="#5c5d68"/><rect x="498" y="150" width="46" height="30" rx="4" fill="#ecebe5" opacity=".85"/>
    <text x="521" y="170" text-anchor="middle" font-family="Manrope,Arial" font-size="10" font-weight="800" fill="#222">DEMO</text>
    <path d="M0 360 H640 V400 H0 Z" fill="#0b0b0d"/>`;

  const wheels = (id) => `${shadow(320, 352, 240)}
    <path d="M40 120 C160 40 480 40 600 120 L600 360 L40 360 Z" fill="#101114"/>
    <path d="M40 120 C160 40 480 40 600 120" stroke="#3a3b42" stroke-width="10" fill="none"/>
    <circle cx="320" cy="214" r="150" fill="#06060a"/><circle cx="320" cy="214" r="150" fill="none" stroke="#2a2b30" stroke-width="3"/>
    <circle cx="320" cy="214" r="112" fill="url(#al${id})"/><circle cx="320" cy="214" r="86" fill="#15161a"/>
    ${[0, 1, 2, 3, 4].map((i) => { const a = (i / 5) * Math.PI * 2 - Math.PI / 2; return `<path d="M320 214 L${(320 + Math.cos(a - 0.26) * 106).toFixed(0)} ${(214 + Math.sin(a - 0.26) * 106).toFixed(0)} L${(320 + Math.cos(a + 0.26) * 106).toFixed(0)} ${(214 + Math.sin(a + 0.26) * 106).toFixed(0)} Z" fill="url(#al${id})"/>`; }).join("")}
    <circle cx="320" cy="214" r="22" fill="#2d2e34" stroke="#9a9ca6" stroke-width="3"/>
    <path d="M404 140 A112 112 0 0 1 432 220 L396 214 A76 76 0 0 0 378 168 Z" fill="#8f2a1c" opacity=".85"/>
    <path d="M118 214 A202 202 0 0 1 150 120" stroke="#fff" stroke-opacity=".08" stroke-width="18" fill="none"/>
    <text x="320" y="392" text-anchor="middle" font-family="Manrope,Arial" font-size="13" fill="#85828c" letter-spacing="3">225/55 R17 · TREAD OK</text>`;

  const interiorFront = (id) => `
    <path d="M0 0 H640 V150 C520 120 120 120 0 150 Z" fill="#101114"/>
    <path d="M0 150 C120 120 520 120 640 150 L640 230 C520 205 120 205 0 230 Z" fill="url(#bd${id})"/>
    <rect x="236" y="138" width="168" height="76" rx="12" fill="#06070a" stroke="#4a4b55"/><rect x="246" y="146" width="148" height="52" rx="6" fill="#0d1620"/>
    <path d="M258 186 L290 166 L316 176 L346 156 L380 170" stroke="#ff6a1a" stroke-width="3" fill="none"/>
    <g><circle cx="190" cy="268" r="104" fill="none" stroke="#08080a" stroke-width="30"/><circle cx="190" cy="268" r="104" fill="none" stroke="#3b3c44" stroke-width="2"/>
      <rect x="150" y="248" width="80" height="34" rx="10" fill="#17181c" stroke="#3b3c44"/><path d="M92 268 H150 M230 268 H288 M190 282 V372" stroke="#17181c" stroke-width="22"/></g>
    <path d="M520 250 C560 240 600 260 640 300 L640 400 L486 400 C486 340 500 280 520 250 Z" fill="#1a1b20" stroke="#3b3c44"/>
    <path d="M0 330 C40 300 70 310 90 340 L90 400 L0 400 Z" fill="#1a1b20" stroke="#3b3c44"/>
    <rect x="296" y="322" width="48" height="74" rx="14" fill="#101114" stroke="#3b3c44"/><circle cx="320" cy="326" r="14" fill="#2a2b31"/>`;

  const rearSeats = (id) => `
    <rect x="0" y="0" width="640" height="400" fill="#0d0d10"/>
    <path d="M0 80 H640 V120 H0 Z" fill="#17181c"/>
    <rect x="70" y="120" width="500" height="200" rx="26" fill="url(#bd${id})" stroke="#4a4b55" stroke-width="2"/>
    ${[100, 250, 400].map((x) => `<rect x="${x + 6}" y="86" width="84" height="48" rx="14" fill="#2b2c33" stroke="#4a4b55"/>`).join("")}
    <path d="M70 180 H570 M240 124 V318 M400 124 V318" stroke="#0b0b0d" stroke-width="3" opacity=".8"/>
    <path d="M118 130 L186 330 M520 130 L452 330" stroke="#0b0b0d" stroke-width="14" opacity=".9"/>
    <rect x="50" y="318" width="540" height="44" rx="16" fill="#17181c" stroke="#3b3c44"/>
    <path d="M0 360 H640 V400 H0 Z" fill="#0a0a0c"/>`;

  const dash = (id, km, fuel) => `
    <rect width="640" height="400" fill="#0a0a0c"/>
    <rect x="30" y="90" width="580" height="230" rx="36" fill="#0e0f12" stroke="#2f3037" stroke-width="3"/>
    ${[[160, 205], [480, 205]].map(([cx, cy]) => `<circle cx="${cx}" cy="${cy}" r="92" fill="#07080a" stroke="#3a3b42" stroke-width="3"/>${Array.from({ length: 21 }, (_, i) => { const a = (-210 + i * 12) * Math.PI / 180; return `<line x1="${(cx + Math.cos(a) * 78).toFixed(1)}" y1="${(cy + Math.sin(a) * 78).toFixed(1)}" x2="${(cx + Math.cos(a) * 88).toFixed(1)}" y2="${(cy + Math.sin(a) * 88).toFixed(1)}" stroke="${i > 16 ? '#ff453a' : '#9aa0ac'}" stroke-width="${i % 5 === 0 ? 3 : 1.5}"/>`; }).join("")}`).join("")}
    <line x1="160" y1="205" x2="118" y2="248" stroke="#ff6a1a" stroke-width="4" stroke-linecap="round"/><line x1="480" y1="205" x2="500" y2="140" stroke="#ff6a1a" stroke-width="4" stroke-linecap="round"/>
    <rect x="250" y="128" width="140" height="150" rx="18" fill="#05070a" stroke="#2f3037"/>
    <text x="320" y="176" text-anchor="middle" font-family="Manrope,Arial" font-weight="800" font-size="25" fill="#fff" letter-spacing="-1">${km}</text>
    <text x="320" y="196" text-anchor="middle" font-family="Manrope,Arial" font-size="12" fill="#85828c" letter-spacing="3">KM · ODOMETER</text>
    <rect x="272" y="226" width="96" height="10" rx="5" fill="#1b1c21"/><rect x="272" y="226" width="${96 * fuel}" height="10" rx="5" fill="#3ddc84"/>
    <text x="320" y="258" text-anchor="middle" font-family="Manrope,Arial" font-size="12" fill="#a8a4ae" letter-spacing="2">FUEL ${Math.round(fuel * 100)}%</text>`;

  const boot = (id) => `
    <rect width="640" height="400" fill="#09090b"/>
    <path d="M60 60 H580 L620 300 H20 Z" fill="#15161a" stroke="#34353c" stroke-width="3"/>
    <path d="M20 300 H620 V360 H20 Z" fill="url(#bd${id})"/>
    <path d="M60 60 H580 V130 H60 Z" fill="#101114"/><path d="M96 300 L120 130 M544 300 L520 130" stroke="#23242a" stroke-width="3"/>
    <rect x="150" y="190" width="340" height="80" rx="12" fill="#0f1013" stroke="#2a2b31"/><path d="M170 220 H470 M170 240 H470" stroke="#1c1d22" stroke-width="2"/>
    <circle cx="86" cy="196" r="9" fill="#2a2b31"/><circle cx="554" cy="196" r="9" fill="#2a2b31"/>`;

  const fuelGauge = (id, f) => `
    <rect width="640" height="400" fill="#0a0a0c"/>
    <path d="M110 300 A210 210 0 0 1 530 300" stroke="#26272d" stroke-width="30" fill="none" stroke-linecap="round"/>
    <path d="M110 300 A210 210 0 0 1 ${(320 - Math.cos(Math.PI * (1 - f)) * 210).toFixed(0)} ${(300 - Math.sin(Math.PI * (1 - f)) * 210).toFixed(0)}" stroke="#3ddc84" stroke-width="30" fill="none" stroke-linecap="round"/>
    <text x="320" y="262" text-anchor="middle" font-family="Manrope,Arial" font-weight="800" font-size="64" fill="#fff" letter-spacing="-3">${Math.round(f * 100)}%</text>
    <text x="320" y="300" text-anchor="middle" font-family="Manrope,Arial" font-size="15" fill="#85828c" letter-spacing="4">FUEL LEVEL</text>`;

  const VIEWS = {
    front: (id) => front(id), fl: threeQuarter, left: (id) => side(id, false), rear, right: (id) => side(id, true),
    windscreen, wheels, interior: interiorFront, seats: rearSeats, boot,
    dash: (id) => dash(id, "48,213", 1), odo: (id) => dash(id, "49,585", 0.75), fuel: (id) => fuelGauge(id, 0.75),
  };
  // The booked car's own side-view photo (same-origin proxy URL) is used for the side views and the front-left corner
  // when it loads; every other angle is a designed illustration in the same studio light.
  let PHOTO = null;
  const setPhoto = (url) => new Promise((ok) => {
    if (!url) { PHOTO = null; return ok(false); }
    const im = new Image();
    im.onload = () => { PHOTO = url; ok(true); };
    im.onerror = () => { PHOTO = null; ok(false); };
    im.src = url;
  });
  // the SIXT side-view photo faces right (= the car's right side); the left side is its mirror image
  const photoCar = (mirror) => `<g ${mirror ? 'transform="translate(640 0) scale(-1 1)"' : ""}><image href="${PHOTO}" x="-87" y="-45" width="789" height="450" preserveAspectRatio="xMidYMid meet"/></g>`;
  const photoViews = {
    right: () => `<ellipse cx="325" cy="298" rx="270" ry="16" fill="#000" opacity=".5"/>${photoCar(false)}`,
    left: () => `<ellipse cx="315" cy="298" rx="270" ry="16" fill="#000" opacity=".5"/>${photoCar(true)}`,
    fl: () => `<svg x="0" y="0" width="${W}" height="${H}" viewBox="14 100 330 206" overflow="hidden"><ellipse cx="315" cy="298" rx="270" ry="16" fill="#000" opacity=".5"/>${photoCar(true)}</svg>`,
  };
  const vehicle = (kind) => {
    const id = "v" + ++uid;
    if (PHOTO && photoViews[kind]) return wrap(photoViews[kind](), id);
    return wrap((VIEWS[kind] || VIEWS.left)(id), id);
  };

  // ---- fictional sample documents (always watermarked) ----
  const docCard = (kind) => {
    const id = "d" + ++uid;
    const licence = kind === "lic";
    const body = licence
      ? `<text x="34" y="52" font-family="Manrope,Arial" font-weight="800" font-size="17" fill="#1b2a49" letter-spacing="2">SAMPLE DRIVING LICENCE</text>
         <text x="34" y="72" font-family="Manrope,Arial" font-size="11" fill="#44506e" letter-spacing="2">FICTIONAL STATE · DEMO</text>
         <rect x="34" y="92" width="104" height="128" rx="8" fill="#c9d3e6"/><circle cx="86" cy="140" r="26" fill="#8d9bb8"/><path d="M40 218 C46 176 126 176 132 218 Z" fill="#8d9bb8"/>
         <text x="160" y="112" font-family="Manrope,Arial" font-size="10" fill="#66718b">SURNAME</text><text x="160" y="130" font-family="Manrope,Arial" font-weight="800" font-size="19" fill="#1b2a49">SAMPLE-DEMO</text>
         <text x="160" y="156" font-family="Manrope,Arial" font-size="10" fill="#66718b">GIVEN NAME</text><text x="160" y="174" font-family="Manrope,Arial" font-weight="800" font-size="19" fill="#1b2a49">ALEX</text>
         <text x="160" y="200" font-family="Manrope,Arial" font-size="10" fill="#66718b">DATE OF BIRTH</text><text x="160" y="218" font-family="Manrope,Arial" font-weight="800" font-size="17" fill="#1b2a49">01.01.1990</text>
         <text x="320" y="200" font-family="Manrope,Arial" font-size="10" fill="#66718b">CLASS</text><text x="320" y="218" font-family="Manrope,Arial" font-weight="800" font-size="17" fill="#1b2a49">B</text>`
      : `<text x="34" y="52" font-family="Manrope,Arial" font-weight="800" font-size="17" fill="#3a2410" letter-spacing="2">SAMPLE IDENTITY CARD</text>
         <text x="34" y="72" font-family="Manrope,Arial" font-size="11" fill="#6b4a2d" letter-spacing="2">FICTIONAL STATE · DEMO</text>
         <rect x="34" y="92" width="104" height="128" rx="8" fill="#e6d5c0"/><circle cx="86" cy="140" r="26" fill="#b99b78"/><path d="M40 218 C46 176 126 176 132 218 Z" fill="#b99b78"/>
         <text x="160" y="112" font-family="Manrope,Arial" font-size="10" fill="#8a6b4a">SURNAME</text><text x="160" y="130" font-family="Manrope,Arial" font-weight="800" font-size="19" fill="#3a2410">SAMPLE-DEMO</text>
         <text x="160" y="156" font-family="Manrope,Arial" font-size="10" fill="#8a6b4a">GIVEN NAME</text><text x="160" y="174" font-family="Manrope,Arial" font-weight="800" font-size="19" fill="#3a2410">ALEX</text>
         <text x="160" y="200" font-family="Manrope,Arial" font-size="10" fill="#8a6b4a">DATE OF BIRTH</text><text x="160" y="218" font-family="Manrope,Arial" font-weight="800" font-size="17" fill="#3a2410">01.01.1990</text>`;
    const c1 = licence ? "#dfe7f5" : "#f3e7d6", c2 = licence ? "#bccae6" : "#e0c9a8";
    return `<svg viewBox="0 0 440 280" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Fictional sample document, not valid">
      <defs><linearGradient id="${id}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="${c1}"/><stop offset="1" stop-color="${c2}"/></linearGradient></defs>
      <rect x="8" y="8" width="424" height="264" rx="22" fill="url(#${id})" stroke="#7d8aa6" stroke-width="2"/>${body}
      <g transform="rotate(-18 220 140)"><rect x="40" y="108" width="360" height="62" rx="8" fill="#d0021b" opacity=".16"/>
      <text x="220" y="152" text-anchor="middle" font-family="Manrope,Arial" font-weight="900" font-size="38" fill="#d0021b" opacity=".78" letter-spacing="2">DEMO — NOT VALID</text></g></svg>`;
  };
  return { vehicle, docCard, setPhoto, viewIds: Object.keys(VIEWS) };
})();
