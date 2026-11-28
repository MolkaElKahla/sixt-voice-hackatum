# Frontend handoff: car images + animation

Everything the backend sends is a JSON event over the session WebSocket (see `API.md`). The UI reacts to events only.

## Car images (from the SIXT stage MCP)
Each offer in the `offers` event carries:

| field | meaning |
|---|---|
| `image_url` | medium side-view PNG (752x500), default for cards |
| `images.small` / `.medium` / `.large` | 350x200 / 752x500 / 1050x600, transparent PNG, sixt.com CDN, 1-day cache |
| `title` | e.g. `"Fiat 500 or similar"` (strip ` or similar` for display, keep it in legal text) |
| `subtitle`, `body_style`, `group_type`, `bucket` | text + silhouette fallback key |
| `seats`, `bags`, `transmission`, `is_electric`, `is_hybrid` | spec chips |
| `total`, `per_day`, `currency`, `days` | prices |
| `reasons[]` | why the agent recommends it (first one is shown on the card) |

Only a side view exists (`vehicle_images_v2[key=sideview]`). Some offers/mock data have no image: always keep the SVG fallback (`sixtCarImg(offer)` in `web/ui.js` does `srcset` + fallback).
The selected car is also in `trip.selected_offer` (same image fields) so the trip page / confirmation can show it.

Sizes per surface: list thumb = `small`, carousel card = `medium` (srcset picks), trip hero = `large`.

## Animation hooks (all event-driven, CSS in `web/style.css`)
| trigger | effect |
|---|---|
| `body[data-phase]` = `listening` / `thinking` / `speaking` | orb pulse / glow / talk, waveform speed |
| `offers` event | cards rise in, staggered 90 ms; photo slides in after load; shimmer while loading |
| first card | "Recommended" badge glows |
| hover | card lifts, photo nudges + scales |
| `prefers-reduced-motion` | all of the above disabled |

## What the agent can see
The model gets `compact()` per car: type, seats, bags, transmission, price, `electric`, `hybrid`, and `photo_on_screen: true` when the photo is displayed, so it may say "you can see it on screen". It never receives image URLs.

## iOS (not done yet)
`SessionModel.swift` ignores the `offers` event. Needed: decode `offers[]` and show a carousel with `AsyncImage(url: image_url)`, placeholder = SF Symbol `car.side.fill`. Same fields as above.

## Local check
`python -m scripts.chat_demo` / run the server and open `web/index.html`; use mock mode for offline (no images there, fallback SVG shows).
