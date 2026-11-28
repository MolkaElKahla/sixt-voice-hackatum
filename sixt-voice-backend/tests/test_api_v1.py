"""HTTP contracts the iOS app relies on: WebSocket (legacy + resume) and REST/SSE."""
import json

import pytest
from starlette.testclient import TestClient

from helpers import DEMO_1, DEMO_2


def test_language_contract_on_session_and_context(client):
    created = client.post("/v1/sessions", json={
        "client_context": {"device_locale": "de-DE", "city": "Munich"},
        "conversation_language": "fr",
        "stt_locale": "fr-FR",
        "tts_locale": "fr-FR",
    })
    assert created.status_code == 200
    state = created.json()
    assert state["conversation_language"] == "fr"
    assert state["stt_locale"] == "fr-FR"
    assert state["tts_locale"] == "fr-FR"

    sid = state["session_id"]
    updated = client.post(f"/v1/sessions/{sid}/context", json={
        "client_context": {"device_locale": "de-DE"},
        "conversation_language": "de",
    })
    assert updated.status_code == 200
    state = client.get(f"/v1/sessions/{sid}").json()
    assert state["conversation_language"] == "de"
    assert state["stt_locale"] == "de-DE"
    assert state["tts_locale"] == "de-DE"


@pytest.fixture()
def client():
    from app.server import app

    with TestClient(app) as c:
        yield c


def sse_events(resp) -> list[dict]:
    out = []
    for block in resp.text.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                out.append(json.loads(line[6:]))
    return out


def test_health_lists_real_vs_simulated(client):
    h = client.get("/health").json()
    assert h["ok"] and h["integrations"]["traffic_congestion"] == "simulated"
    assert h["integrations"]["flight_status"] == "simulated"
    page = client.get("/")
    assert page.status_code == 200


def test_legacy_websocket_flow_still_works(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "hello", "client_context": {}})
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["session_id"] and "draft" in ready
        ws.send_json({"type": "user_text", "text": "BMW from Munich Airport to Florence this friday back on sunday"})
        seen = []
        while True:
            e = ws.receive_json()
            seen.append(e["type"])
            if e["type"] == "turn_done":
                break
        assert {"speech", "draft", "trip", "offers", "context", "recommendations"} <= set(seen)
        ws.send_json({"type": "user_text", "text": "no thanks"})
        while ws.receive_json()["type"] != "turn_done":
            pass
        ws.send_json({"type": "confirm"})  # legacy confirm: no total -> uses the server-held summary
        types = []
        while "confirmed" not in types:
            types.append(ws.receive_json()["type"])


def test_rest_sse_journey_with_siri_style_start(client):
    r = client.post("/v1/sessions", json={"client_context": {"locale": "en-DE", "city": "Garching"}})
    sid = r.json()["session_id"]
    resp = client.post(f"/v1/sessions/{sid}/messages", json={"text": DEMO_1})
    assert resp.headers["content-type"].startswith("text/event-stream")
    evs = sse_events(resp)
    assert evs[-1]["type"] == "turn_done" and any(e["type"] == "speech" for e in evs)
    assert all("eid" in e for e in evs)
    sse_events(client.post(f"/v1/sessions/{sid}/messages", json={"text": DEMO_2}))
    sse_events(client.post(f"/v1/sessions/{sid}/messages", json={"text": "yes"}))
    state = client.get(f"/v1/sessions/{sid}").json()
    assert state["status"] == "awaiting_confirmation" and state["summary"]["total_display"]

    bad = client.post(f"/v1/sessions/{sid}/actions/confirm", json={"agreed_total": "1.00 EUR"})
    assert bad.status_code == 409
    ok = client.post(f"/v1/sessions/{sid}/actions/confirm",
                     json={"agreed_total": state["summary"]["total_display"], "consent_ids": []}).json()
    assert ok["confirmation_number"] and ok["trip"]["status"] == "confirmed"

    j = client.get(f"/v1/sessions/{sid}/journey").json()
    assert {c["id"] for c in j["checklist"]} >= {"online_checkin", "licence", "card", "pet"}
    n = client.post(f"/v1/demo/{sid}/advance", params={"to": "arrived"}).json()
    assert n["stage"] == "pickup" and n["notification"]["kind"] == "pickup_guidance"
    assert client.get(f"/v1/sessions/{sid}/notifications").json()["notifications"]
    actions = [a["action"] for a in client.get(f"/v1/sessions/{sid}/audit").json()["audit"]]
    assert actions == ["select_vehicle", "configure_booking", "confirm"]


def test_initial_text_then_websocket_attach_replays_events(client):
    r = client.post("/v1/sessions", json={"initial_text": DEMO_1}).json()
    sid = r["session_id"]
    assert r["turn_id"] == 1
    import time
    for _ in range(50):  # the first turn runs server-side right away
        if client.get(f"/v1/sessions/{sid}").json()["trip"]["preferences"]["brands"]:
            break
        time.sleep(0.05)
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "hello", "session_id": sid, "replay_from_eid": 0})
        types = []
        while "ready" not in types:
            types.append(ws.receive_json()["type"])
        assert "speech" in types and "trip" in types  # missed events were replayed before "ready"


def test_recommendation_decline_endpoint_and_unknown_session(client):
    sid = client.post("/v1/sessions", json={}).json()["session_id"]
    r = client.post(f"/v1/sessions/{sid}/recommendations/convertible_upgrade/decline").json()
    assert r["declined"] == ["convertible_upgrade"]
    assert client.get("/v1/sessions/does-not-exist").status_code == 404
    assert client.post(f"/v1/demo/{sid}/advance", params={"to": "nope"}).status_code == 400
