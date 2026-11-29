from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def test_visible_journey_flow_excludes_checkin_and_vehicle_inspections():
    js = (ROOT / "web" / "journey.js").read_text(encoding="utf-8")
    html = (ROOT / "web" / "trip.html").read_text(encoding="utf-8")

    steps = re.search(r"const STEPS = \[([\s\S]*?)\n  \];", js)
    assert steps, "Journey timeline step definition not found"
    step_block = steps.group(1)
    for retired in ('k: "check"', 'k: "insp"', 'Pickup inspection', 'Check-in'):
        assert retired not in step_block
    for active in ('k: "book"', 'k: "loc"', 'k: "ar"', 'k: "key"', 'k: "ret"', 'k: "fin"'):
        assert active in step_block

    assert '[["trip", "🏠", "Trip"], ["find", "📍", "Find car"], ["key", "🔑", "Digital key"], ["ret", "🏁", "Return"]]' in js
    assert '#v-check, #v-hand, #agree, #hand { display:none !important; }' in html
    assert 'sixt-trip-progress:v2:' in html


def test_return_stage_is_a_simple_plan_not_an_inspection():
    js = (ROOT / "web" / "journey.js").read_text(encoding="utf-8")
    start = js.index("  function buildRet()")
    end = js.index("  function finishJourney()", start)
    return_ui = js[start:end]
    assert "Return inspection" not in return_ui
    assert "Complete demo return" in return_ui
    assert "openInsp" not in return_ui


def test_ar_starts_by_itself_and_the_journey_ends_with_a_personal_thank_you():
    js = (ROOT / "web" / "journey.js").read_text(encoding="utf-8")
    assert "function autoStartAR" in js and "autoStartAR();" in js         # no extra Next tap between route and AR
    assert 'show("key"); // car found -> digital key, automatically' in js  # arrival opens the digital key
    assert "Thank you for letting me look after your trip" in js            # personal, uses the destination
    assert "online check-in" not in (ROOT / "app" / "orchestrator.py").read_text(encoding="utf-8").split("def localize_notification")[0].lower()
