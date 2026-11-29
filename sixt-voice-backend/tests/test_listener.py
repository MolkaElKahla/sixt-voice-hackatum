import asyncio
import json
from dataclasses import dataclass

from app.listener import ListenerAgent
from tests.helpers import make_session, run


@dataclass
class Ev:
    kind: str
    text: str = ""


class FakeLLM:
    def __init__(self, payload):
        self.payload = payload

    async def stream(self, messages, tools, model=None):
        yield Ev("text", json.dumps(self.payload))


def _agent(payload):
    s, events = make_session()
    ag = ListenerAgent(s)
    s.llm = FakeLLM(payload)
    return s, ag


def test_listener_fills_empty_fields_and_starts_prefetch():
    async def go():
        s, ag = _agent({"destination": "Florence", "pickup_location": "Munich Airport",
                        "pickup_at": "2099-12-05T17:00", "dropoff_at": "2099-12-07T18:00",
                        "adults": 2, "pets": ["dog"], "brands": ["BMW"]})
        await ag._apply(await ag._extract("going to florence"))
        t = s.trip
        assert (t.destination, t.pickup_location) == ("Florence", "Munich Airport")
        assert t.travellers.adults == 2 and t.travellers.pets == ["dog"]
        assert t.preferences.brands == ["BMW"]
        assert not t.missing()
        assert s.tools._bg  # search/context started in the background
        await s.close()
    run(go())


def test_listener_never_overwrites_foreign_values_but_updates_its_own():
    async def go():
        s, ag = _agent({"destination": "Rome"})
        s.trip.apply({"destination": "Paris"})  # set by the main agent / user
        await ag._apply({"destination": "Rome"})
        assert s.trip.destination == "Paris"
        s.trip.destination = None
        await ag._apply({"destination": "Florence"})
        await ag._apply({"destination": "Verona"})
        assert s.trip.destination is None
        await s.close()

        s, ag = _agent({"destination": "Rome"})
        await ag._apply({"destination": "Rome"})
        await ag._apply({"destination": "Verona"})  # own provisional guess may be corrected
        assert s.trip.destination == "Verona"
        await s.close()
    run(go())


def test_listener_ignores_past_dates():
    async def go():
        s, ag = _agent({})
        await ag._apply({"pickup_at": "2001-01-01T10:00"})
        assert s.trip.pickup_at is None
        await s.close()
    run(go())


def test_baby_means_child_seat_added_but_paid_upsells_are_not():
    from tests.helpers import make_session, run

    async def go():
        s, events = make_session()
        t = s.tools
        await t.call("update_trip", {"pickup_location": "Munich Airport", "destination": "Florence",
                                     "pickup_at": "2099-12-05T10:00", "dropoff_at": "2099-12-07T18:00",
                                     "travellers": {"adults": 2, "children": 1}})
        res = await t.call("search_vehicles", {})
        oid = res["offers"][0]["offer_id"]
        out = await t.call("select_vehicle", {"offer_id": oid})
        names = " ".join(str(x) for x in out.get("extras", []))
        assert "child" in names.lower() or "Child" in names, out
        assert "winter" not in names.lower() and "unlimited" not in names.lower()
        await s.close()
    run(go())


def test_repeat_detection_keeps_changed_totals():
    from app.orchestrator import is_repeat
    said = ["The total is 79 euros 98, includes 600 kilometres, tap Confirm in the app."]
    assert is_repeat("The total is 79 euros 98, includes 600 kilometres, tap Confirm in the app when ready.", said)
    assert not is_repeat("The total is 91 euros 20, includes 600 kilometres, tap Confirm in the app.", said)
    assert not is_repeat("Sure.", said)


def _strict_session():
    s, events = make_session()
    s.tools.strict = True
    return s, events


def test_guard_blocks_selecting_a_car_in_the_turn_it_is_first_recommended():
    async def go():
        s, ev = _strict_session()
        t = s.tools
        # trip setup done by the app (no customer turn yet), so grounding does not apply to it
        await t.call("update_trip", {"pickup_location": "Munich Airport", "destination": "Florence",
                                     "pickup_at": "2099-12-05T10:00", "dropoff_at": "2099-12-07T18:00"})
        t.begin_turn("a car to florence from munich airport this friday")
        res = await t.call("search_vehicles", {})
        oid = res["offers"][0]["offer_id"]
        blocked = await t.call("select_vehicle", {"offer_id": oid})
        assert "error" in blocked and s.trip.selected_offer_id is None
        t.begin_turn("yes, take that one")
        ok = await t.call("select_vehicle", {"offer_id": oid})
        assert "error" not in ok and s.trip.selected_offer_id == oid
        await s.close()
    run(go())


def test_consent_ledger_drops_paid_options_nobody_asked_for():
    async def go():
        s, ev = _strict_session()
        t = s.tools
        # trip setup done by the app (no customer turn yet), so grounding does not apply to it
        await t.call("update_trip", {"pickup_location": "Munich Airport", "destination": "Florence",
                                     "pickup_at": "2099-12-05T10:00", "dropoff_at": "2099-12-07T18:00"})
        t.begin_turn("a car please")
        res = await t.call("search_vehicles", {})
        t.begin_turn("take it")
        await t.call("select_vehicle", {"offer_id": res["offers"][0]["offer_id"]})
        t.begin_turn("sounds good")  # no mention of extras
        out = await t.call("configure_booking", {"mileage": "unlimited", "addons": ["additional_driver"],
                                                 "protection": "all inclusive"})
        assert out.get("warnings") or "error" in out
        assert not s.trip.booking_config.get("addons")
        assert s.trip.booking_config.get("mileage") != "Unlimited"
        t.begin_turn("yes add the additional driver")
        out = await t.call("configure_booking", {"addons": ["additional_driver"]})
        assert s.trip.booking_config["addons"], out
        await s.close()
    run(go())


def test_guard_still_allows_the_child_seat_when_the_model_passes_it_by_code():
    async def go():
        s, ev = _strict_session()
        t = s.tools
        # trip setup done by the app (no customer turn yet), so grounding does not apply to it
        await t.call("update_trip", {"pickup_location": "Munich Airport", "destination": "Florence",
                                     "pickup_at": "2099-12-05T10:00", "dropoff_at": "2099-12-07T18:00",
                                     "travellers": {"adults": 2, "children": 1}})
        t.begin_turn("a car for me, my wife and our baby")
        res = await t.call("search_vehicles", {})
        t.begin_turn("yes take it")
        await t.call("select_vehicle", {"offer_id": res["offers"][0]["offer_id"], "addons": ["child_seat"]})
        assert s.trip.booking_config.get("addons"), s.trip.booking_config
        await s.close()
    run(go())
