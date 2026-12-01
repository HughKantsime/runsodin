"""The React payload assertion uses this same complete request fixture."""
import json
from pathlib import Path
import pytest
from fastapi import HTTPException
from modules.printers.models import Printer
from modules.system.routes_setup import SetupTestPrinterRequest, SetupPrinterRequest, setup_create_printer
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_license_user_limits import signed_license


def test_actual_prusalink_wizard_payload_validates_both_backend_models():
    payload = json.loads((Path(__file__).parents[1] / 'fixtures/setup_prusalink_payload.json').read_text())
    for model in (SetupTestPrinterRequest, SetupPrinterRequest):
        request = model.model_validate(payload)
        assert request.api_type == 'prusalink'
        assert request.api_host == payload['api_host']
        assert request.api_key == payload['api_key']


def test_setup_normalizes_printer_type_before_saving_and_checking_credentials(review_db, signed_license):
    signed_license(max_printers=10)
    request = SetupPrinterRequest(name="Setup printer", api_type=" Moonraker ")
    created = setup_create_printer(request, {}, review_db)
    assert review_db.get(Printer, created["id"]).api_type == "moonraker"
    with pytest.raises(HTTPException) as refusal:
        setup_create_printer(SetupPrinterRequest(name="Another printer", api_type=" Anycubic_LAN ", api_key="test"),
                             {}, review_db)
    assert refusal.value.status_code == 400


def test_setup_cannot_set_a_camera_address(review_db, signed_license):
    signed_license(max_printers=10)
    request = SetupPrinterRequest.model_validate({
        "name": "Setup Bambu", "api_type": "bambu", "camera_url": "http://192.0.2.80/stream",
    })
    created = setup_create_printer(request, {}, review_db)
    printer = review_db.get(Printer, created["id"])
    assert printer.api_type == "bambu" and printer.camera_url is None
