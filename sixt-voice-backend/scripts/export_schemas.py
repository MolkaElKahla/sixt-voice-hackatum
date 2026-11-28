"""Export the JSON Schemas of the API payloads for the iOS developer:  python scripts/export_schemas.py"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api_v1 import ClientContext, Confirm, CreateSession, Message  # noqa: E402
from app.models import TripState  # noqa: E402
from app.sixt.base import BookingOptions, Location, Offer, Reservation, Summary  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "docs" / "schemas"
MODELS = {"TripState": TripState, "Offer": Offer, "Location": Location, "BookingOptions": BookingOptions,
          "Summary": Summary, "Reservation": Reservation, "CreateSessionRequest": CreateSession,
          "MessageRequest": Message, "ConfirmRequest": Confirm, "ClientContextRequest": ClientContext}

if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, model in MODELS.items():
        (OUT / f"{name}.json").write_text(json.dumps(model.model_json_schema(), indent=2), encoding="utf-8")
        print("wrote", OUT / f"{name}.json")
