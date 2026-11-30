from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core import security
from app.api import deps
from app.api.routes import billing, credentials, shifts
from app.services.billing_service import BillingService
from app.services.credential_service import CredentialService
from app.services.shift_service import ShiftService


def check_other_request_completes(app, request, entered, release):
    @app.get("/ping")
    async def ping():
        return {"waiting": entered.is_set() and not release.is_set()}

    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(request, client)
        try:
            assert entered.wait(timeout=5)
            assert client.get("/ping").json() == {"waiting": True}
        finally:
            release.set()
        assert pending.result(timeout=5).status_code == 200


def test_slow_authentication_allows_another_request(monkeypatch):
    app = FastAPI()
    entered, release = Event(), Event()

    def get_user(token):
        assert token == "fictional-token"
        entered.set()
        assert release.wait(timeout=5)
        return SimpleNamespace(user=SimpleNamespace(id="fictional-user"))

    monkeypatch.setattr(
        security,
        "get_supabase_client",
        lambda: SimpleNamespace(auth=SimpleNamespace(get_user=get_user)),
    )

    @app.get("/protected")
    def protected(user=Depends(security.get_current_user)):
        return {"id": user.id}

    check_other_request_completes(
        app,
        lambda c: c.get(
            "/protected", headers={"Authorization": "Bearer fictional-token"}
        ),
        entered,
        release,
    )


def test_slow_invoice_lookup_allows_another_request(monkeypatch):
    app = FastAPI()
    app.include_router(billing.router)
    service = BillingService(Mock(), org_id="fictional-agency")
    monkeypatch.setattr(
        service.org_repo,
        "get_by_id",
        lambda _: SimpleNamespace(stripe_customer_id="fictional-customer"),
    )
    app.dependency_overrides[deps.get_billing_service] = lambda: service
    entered, release = Event(), Event()

    def list_invoices(**kwargs):
        entered.set()
        assert release.wait(timeout=5)
        return SimpleNamespace(data=[], has_more=False)

    monkeypatch.setattr(
        "app.services.billing_service.stripe.Invoice.list", list_invoices
    )
    check_other_request_completes(
        app, lambda c: c.get("/billing/invoices"), entered, release
    )


def test_webhook_preserves_signed_body():
    app = FastAPI()
    app.include_router(billing.router)
    service = Mock()
    service.handle_webhook.return_value = {"received": True}
    app.dependency_overrides[deps.get_billing_webhook_service] = lambda: service
    body = b'{ "type": "fictional.event" }\n'
    with TestClient(app) as client:
        response = client.post(
            "/billing/webhook", content=body, headers={"stripe-signature": "test"}
        )
    assert response.status_code == 200
    service.handle_webhook.assert_called_once_with(body, "test")


def test_credential_upload_allows_another_request(monkeypatch):
    app = FastAPI()
    app.include_router(credentials.router)
    member_id, person_id = uuid4(), uuid4()
    db = Mock()
    service = CredentialService(db, SimpleNamespace(id=uuid4()), uuid4())
    monkeypatch.setattr(
        service, "_assert_member_in_org", lambda _: SimpleNamespace(person_id=person_id)
    )
    monkeypatch.setattr(
        service.credential_repo,
        "upsert_for_member",
        lambda **fields: {
            **fields,
            "id": uuid4(),
            "expiry_date": None,
            "uploaded_at": None,
            "verified_at": None,
            "verified_by": None,
        },
    )
    app.dependency_overrides[deps.get_credential_service] = lambda: service
    storage_client = Mock()
    monkeypatch.setattr(
        "app.services.credential_service.get_supabase_client", lambda: storage_client
    )
    entered, release = Event(), Event()

    def upload(path, file, file_options):
        assert path == f"{person_id}/first_aid_cpr.pdf"
        assert file == b"fictional document"
        entered.set()
        assert release.wait(timeout=5)

    storage_client.storage.from_.return_value.upload.side_effect = upload
    check_other_request_completes(
        app,
        lambda c: c.post(
            f"/org-members/{member_id}/credentials/first_aid_cpr/upload",
            files={"file": ("document.pdf", b"fictional document", "application/pdf")},
        ),
        entered,
        release,
    )
    db.commit.assert_called_once()


def test_slow_schedule_read_allows_another_request():
    app = FastAPI()
    app.include_router(shifts.router)
    service = ShiftService.__new__(ShiftService)
    service.org_id = uuid4()
    service.shift_repo = Mock()
    app.dependency_overrides[deps.get_shift_service] = lambda: service
    entered, release = Event(), Event()

    def get_shifts_in_range(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=5)
        return []

    service.shift_repo.get_shifts_in_range.side_effect = get_shifts_in_range
    check_other_request_completes(
        app,
        lambda c: c.get("/shifts?from_date=2026-01-01&to_date=2026-01-07"),
        entered,
        release,
    )
