"""Live contract test against the HackaTUM SIXT stage MCP. Opt-in:  RUN_LIVE=1 pytest -m live

Runs the domain API end to end up to the final summary (CreateBooking only makes
an expiring draft). It NEVER calls ConfirmBooking.
"""
import asyncio
import os
from datetime import date, timedelta

import pytest

STAGE = "https://hackatum26-mcp-stage.goorange.sixt.com/customer/mcp"
pytestmark = [pytest.mark.live,
              pytest.mark.skipif(os.environ.get("RUN_LIVE") != "1", reason="set RUN_LIVE=1 to hit the stage server")]


def test_stage_chain_normalizes():
    from app.real_mcp import RealSixtMCP
    from app.sixt.real import RealSixtBackend

    async def go():
        b = RealSixtBackend(RealSixtMCP(os.environ.get("MCP_URL") or STAGE, os.environ.get("MCP_AUTH_TOKEN", "")))
        try:
            locs = await b.suggest_locations("Munich Airport")
            assert locs and locs[0].location_id.startswith("BRANCH:")
            st = await b.select_location(locs[0])
            assert st.selection_id and st.lat and st.address
            fri = date.today() + timedelta(days=(4 - date.today().weekday()) % 7 or 7)
            pick, ret = f"{fri}T17:00", f"{fri + timedelta(days=2)}T18:00"
            offers = await b.search_offers(st, st, pick, ret, buckets=["wagon", "suv", "convertible"], brands=["BMW"])
            assert offers and all(o.total > 0 and o.matrix_id for o in offers)
            bmw = [o for o in offers if o.brand == "BMW"]
            assert bmw, "expected BMW offers at Munich Airport"
            opts = await b.create_booking(sorted(bmw, key=lambda o: o.total)[0])
            assert opts.booking_id and opts.mileage and opts.protection and opts.addons
            assert any(m.unlimited for m in opts.mileage)
            assert all(a.cost_for_rental is not None for a in opts.addons if a.unit != "unknown")
            unl = next(m for m in opts.mileage if m.unlimited)
            await b.configure(opts.booking_id, mileage_plan=unl.code)
            s = await b.get_summary(opts.booking_id)
            assert s.total > 0 and s.total_display.endswith(s.currency) and s.terms
            assert "nlimited" in (s.mileage or "")
        finally:
            await b.close()

    asyncio.run(go())
