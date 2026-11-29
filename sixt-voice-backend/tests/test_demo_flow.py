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
