import json
from datetime import timedelta

import httpx
import mongomock
import pytest
from fastapi import Response
from fastapi.testclient import TestClient

from app import notifications, payments, refunds
from app.db import MongoStore, as_utc, ensure_indexes, get_store, utcnow
from app.main import app
from app.models import Appointment, DoctorProfile, Notification, Refund, Slot, User, VideoMeeting
from app.security import COOKIE_NAME, issue_session


@pytest.fixture
def db(monkeypatch):
    database = mongomock.MongoClient(tz_aware=True)["notification_tests"]
    ensure_indexes(database)
    store = MongoStore(database)
    monkeypatch.setitem(app.dependency_overrides, get_store, lambda: store)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("NOTIFICATION_EMAIL_ENABLED", "0")
    return store


def account(db, name, *, verified=True):
    verified_at = utcnow() if verified else None
    return db.insert(User(email=f"{name}@example.com", full_name=name, phone="9999999999", password_hash="unused",
                          role="patient", email_verified_at=verified_at, phone_verified_at=verified_at))


def authenticate(db, client, user):
    response = Response()
    issue_session(response, db, user)
    client.cookies.set(COOKIE_NAME, response.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1])


def test_inbox_paginates_legacy_rows_and_bulk_read_uses_the_viewed_boundary(db):
    patient = account(db, "patient")
    other = account(db, "other")
    now = utcnow()
    entries = [db.insert(Notification(user_id=patient.id, body=f"Update {i}", created_at=now)) for i in range(32)]
    db.database.notifications.update_many({}, {"$unset": {"kind": 1, "appointment_id": 1, "email": 1, "read_at": 1}})
    foreign = db.insert(Notification(user_id=other.id, body="Another account's notice"))

    with TestClient(app) as client:
        path = "/api/v1/notifications"
        assert client.get(f"{path}/inbox").status_code == 401
        authenticate(db, client, patient)
        response = client.get(f"{path}/inbox")
        assert response.headers["Cache-Control"] == "no-store"
        first = response.json()
        assert first["unread_count"] == 32
        assert [item["id"] for item in first["items"]] == [item.id for item in reversed(entries[2:])]
        assert first["items"][0]["target"] is None
        second = client.get(f"{path}/inbox", params={"before_id": first["next_before_id"]}).json()
        assert [item["id"] for item in second["items"]] == [entries[1].id, entries[0].id]
        assert second["next_before_id"] is None
        assert len(client.get(path).json()) == 30
        assert client.get(f"{path}/inbox", params={"before_id": foreign.id}).status_code == 404
        assert client.post(f"{path}/{foreign.id}/read").status_code == 404
        assert client.post(f"{path}/read-all", json={"through_id": foreign.id}).status_code == 404

        individual = f"{path}/{entries[0].id}/read"
        assert client.post(individual).json() == {"ok": True}
        first_read = db.get(Notification, entries[0].id).read_at
        assert client.post(individual).status_code == 200
        fresh = db.insert(Notification(user_id=patient.id, body="Newly arrived"))
        assert client.post(f"{path}/read-all", json={"through_id": first["through_id"]}).status_code == 200
        assert db.get(Notification, entries[0].id).read_at == first_read
        assert db.get(Notification, fresh.id).read_at is None
        assert db.get(Notification, foreign.id).read_at is None
        assert client.get(f"{path}/inbox").json()["unread_count"] == 1
        authenticate(db, client, other)
        assert [item["id"] for item in client.get(f"{path}/inbox").json()["items"]] == [foreign.id]


def enable_resend(monkeypatch):
    monkeypatch.setenv("NOTIFICATION_EMAIL_ENABLED", "1")
    monkeypatch.setenv("OTP_EMAIL_PROVIDER", "resend")
    monkeypatch.setenv("RESEND_API_KEY", "fictional-key")
    monkeypatch.setenv("OTP_EMAIL_FROM", "MediConnect <sender@example.com>")


def test_email_waits_for_verification_retries_safely_and_keeps_private_copy_in_app(db, monkeypatch):
    user = account(db, "fictional", verified=False)
    db.insert(Notification(user_id=user.id, body="Legacy row"))
    notifications.add_notice(db, user.id, "application_pending", "Email delivery was disabled at creation.")
    enable_resend(monkeypatch)
    notifications.add_notice(db, user.id, "new_booking", "Private fictional patient and prescription", appointment_id=71)
    job = db.first(Notification, {"kind": "new_booking"})
    now = utcnow() + timedelta(seconds=1)
    monkeypatch.setattr(notifications, "utcnow", lambda: now)
    requests = []

    def provider(request):
        requests.append((request.headers["Idempotency-Key"], json.loads(request.content)))
        if len(requests) == 1:
            raise httpx.ReadTimeout("response not received")
        return httpx.Response(200, json={"id": "fictional-provider-id"})

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        monkeypatch.setattr(httpx, "post", client.post)
        notifications.process_notification_email(db)
        assert db.get(Notification, job.id).email["attempts"] == 0
        assert not requests

        db.update(User, {"_id": user.id}, {"email": "verified@example.com", "email_verified_at": now})
        now += timedelta(minutes=5)
        notifications.process_notification_email(db)
        assert db.get(Notification, job.id).email["status"] == "queued"
        assert db.get(Notification, job.id).email["attempts"] == 1
        now += timedelta(seconds=60)
        notifications.process_notification_email(db)
        notifications.process_notification_email(db)

    assert len(requests) == 2 and requests[0] == requests[1]
    key, payload = requests[0]
    assert key == f"notification-{job.email['key']}"
    assert payload["to"] == ["verified@example.com"]
    assert payload["text"] == "You have a new confirmed appointment.\n\nSign in to MediConnect for details."
    assert db.get(Notification, job.id).email["status"] == "sent"
    assert db.get(Notification, job.id).read_at is None


def test_email_respects_active_leases_and_expires_unverified_jobs(db, monkeypatch):
    enable_resend(monkeypatch)
    verified = account(db, "verified")
    unverified = account(db, "unverified", verified=False)
    notifications.add_notice(db, unverified.id, "application_pending", "Pending")
    notifications.add_notice(db, verified.id, "booking_confirmed", "Confirmed")
    waiting = db.first(Notification, {"user_id": unverified.id})
    leased = db.first(Notification, {"user_id": verified.id})
    now = utcnow() + timedelta(seconds=1)
    monkeypatch.setattr(notifications, "utcnow", lambda: now)
    calls = []
    monkeypatch.setattr(notifications, "deliver_email", lambda recipient, *args, **kwargs: calls.append(recipient))
    db.update(Notification, {"_id": leased.id}, {"email.lease_token": "old-lease", "email.lease_until": now + timedelta(seconds=30)})
    db.update(Notification, {"_id": waiting.id}, {"created_at": now - timedelta(days=2)})
    notifications.process_notification_email(db)
    assert calls == []
    assert db.get(Notification, waiting.id).email["status"] == "skipped"
    now += timedelta(seconds=31)
    notifications.process_notification_email(db)
    assert calls == [verified.email]
    assert db.get(Notification, leased.id).email["lease_token"] is None


def test_booking_confirmation_email_includes_details_and_meeting_link_when_forced(db, monkeypatch):
    monkeypatch.setenv("OTP_EMAIL_PROVIDER", "resend")
    monkeypatch.setenv("RESEND_API_KEY", "fictional-key")
    monkeypatch.setenv("OTP_EMAIL_FROM", "MediConnect <sender@example.com>")
    doctor = db.insert(User(email="doctor@example.com", full_name="Dr Demo", phone="9999999998", password_hash="unused",
                            role="doctor", email_verified_at=utcnow(), phone_verified_at=utcnow()))
    patient = db.insert(User(email="patient@example.com", full_name="Demo Patient", phone="9999999999", password_hash="unused",
                             role="patient", email_verified_at=utcnow(), phone_verified_at=utcnow()))
    db.insert(DoctorProfile(user_id=doctor.id, council="NMC", registration_number="REG123", registration_date=utcnow().date(),
                            qualifications="MBBS", specialty="General Medicine", experience_years=8,
                            clinic_name="Demo Clinic", clinic_address="1 Main Street", city="Kolkata",
                            clinic_fee_paise=60000, online_fee_paise=50000, verification_status="published"))
    slot = db.insert(Slot(doctor_id=doctor.id, mode="online", start_at=utcnow() + timedelta(days=1),
                          end_at=utcnow() + timedelta(days=1, minutes=30), status="booked"))
    item = db.insert(Appointment(slot_id=slot.id, doctor_id=doctor.id, patient_id=patient.id, mode="online",
                                 amount_paise=50000, hold_expires_at=utcnow(), status="confirmed",
                                 room_name="MediConnect-demo-room"))
    notifications.add_notice(db, patient.id, "booking_confirmed", "Your appointment was confirmed.",
                             appointment_id=item.id, force_email=True)
    notice = db.first(Notification, {"appointment_id": item.id})
    sent = []

    def fake_deliver(recipient, subject, message, *, idempotency_key):
        sent.append((recipient, subject, message, idempotency_key))

    monkeypatch.setattr(notifications, "deliver_email", fake_deliver)
    notifications.process_notification_email(db)
    assert len(sent) == 1
    recipient, subject, message, key = sent[0]
    assert recipient == patient.email
    assert subject == "Your MediConnect appointment is confirmed"
    assert "Confirmation Receipt: MC-" in message
    assert "Appointment ID:" in message
    assert "Doctor: Dr Demo" in message
    assert "Mode: Online" in message
    assert "Consultation Fee: INR 500" in message
    assert "Google Meet Link: It will be shared with you at the scheduled appointment time." in message
    assert "https://meet.jit.si/MediConnect-demo-room" not in message
    assert key == f"notification-{notice.email['key']}"
    assert db.get(Notification, notice.id).email["status"] == "sent"


def test_clinic_confirmation_email_contains_receipt_without_meeting_link(db, monkeypatch):
    monkeypatch.setenv("OTP_EMAIL_PROVIDER", "resend")
    monkeypatch.setenv("RESEND_API_KEY", "fictional-key")
    monkeypatch.setenv("OTP_EMAIL_FROM", "MediConnect <sender@example.com>")
    doctor = db.insert(User(email="doctor2@example.com", full_name="Dr Clinic", phone="9999999988", password_hash="unused",
                            role="doctor", email_verified_at=utcnow(), phone_verified_at=utcnow()))
    patient = db.insert(User(email="patient2@example.com", full_name="Clinic Patient", phone="9999999977", password_hash="unused",
                             role="patient", email_verified_at=utcnow(), phone_verified_at=utcnow()))
    db.insert(DoctorProfile(user_id=doctor.id, council="NMC", registration_number="REG456", registration_date=utcnow().date(),
                            qualifications="MBBS", specialty="General Medicine", experience_years=6,
                            clinic_name="City Clinic", clinic_address="22 Health Road", city="Kolkata",
                            clinic_fee_paise=80000, online_fee_paise=70000, verification_status="published"))
    slot = db.insert(Slot(doctor_id=doctor.id, mode="clinic", start_at=utcnow() + timedelta(days=1),
                          end_at=utcnow() + timedelta(days=1, minutes=30), status="booked"))
    item = db.insert(Appointment(slot_id=slot.id, doctor_id=doctor.id, patient_id=patient.id, mode="clinic",
                                 amount_paise=80000, hold_expires_at=utcnow(), status="confirmed"))
    notifications.add_notice(db, patient.id, "booking_confirmed", "Your appointment was confirmed.",
                             appointment_id=item.id, force_email=True)
    sent = []
    monkeypatch.setattr(notifications, "deliver_email",
                        lambda recipient, subject, message, *, idempotency_key: sent.append((recipient, subject, message)))
    notifications.process_notification_email(db)
    assert len(sent) == 1
    _, _, message = sent[0]
    assert "Confirmation Receipt: MC-" in message
    assert "Mode: Clinic" in message
    assert "Clinic: City Clinic" in message
    assert "Google Meet Link:" not in message


def test_video_link_email_waits_until_slot_start(db, monkeypatch):
    monkeypatch.setenv("OTP_EMAIL_PROVIDER", "resend")
    monkeypatch.setenv("RESEND_API_KEY", "fictional-key")
    monkeypatch.setenv("OTP_EMAIL_FROM", "MediConnect <sender@example.com>")
    now = utcnow()
    monkeypatch.setattr(notifications, "utcnow", lambda: now)
    doctor = db.insert(User(email="doctor3@example.com", full_name="Dr Video", phone="9999999966", password_hash="unused",
                            role="doctor", email_verified_at=now, phone_verified_at=now))
    patient = db.insert(User(email="patient3@example.com", full_name="Video Patient", phone="9999999955", password_hash="unused",
                             role="patient", email_verified_at=now, phone_verified_at=now))
    slot = db.insert(Slot(doctor_id=doctor.id, mode="online", start_at=now + timedelta(minutes=45),
                          end_at=now + timedelta(minutes=75), status="booked"))
    item = db.insert(Appointment(slot_id=slot.id, doctor_id=doctor.id, patient_id=patient.id, mode="online",
                                 amount_paise=50000, hold_expires_at=now, status="confirmed"))
    db.insert(VideoMeeting(appointment_id=item.id, doctor_id=doctor.id, event_id="evt-1", status="ready",
                           url="https://meet.google.com/abc-defg-hij"))
    notifications.add_notice(db, patient.id, "patient_video_ready", "Your Google Meet link is ready.",
                             appointment_id=item.id, force_email=True)
    notice = db.first(Notification, {"user_id": patient.id, "kind": "patient_video_ready"})
    sent = []
    monkeypatch.setattr(notifications, "deliver_email",
                        lambda recipient, subject, message, *, idempotency_key: sent.append((recipient, subject, message)))

    notifications.process_notification_email(db)
    assert sent == []
    waiting = db.get(Notification, notice.id)
    assert waiting.email["status"] == "queued"
    scheduled = as_utc(waiting.email["next_attempt_at"])
    expected = as_utc(slot.start_at)
    assert abs((scheduled - expected).total_seconds()) < 1

    now = as_utc(slot.start_at)
    notifications.process_notification_email(db)
    assert len(sent) == 1
    assert "https://meet.google.com/abc-defg-hij" in sent[0][2]


@pytest.mark.parametrize("provider_status, kind", [("processed", "refund_processed"), ("failed", "refund_needs_review")])
def test_terminal_refund_creates_one_notice_for_the_patient(db, monkeypatch, provider_status, kind):
    patient = account(db, "patient")
    doctor = account(db, "doctor")
    item = db.insert(Appointment(slot_id=1, doctor_id=doctor.id, patient_id=patient.id, mode="clinic",
                                 amount_paise=50000, hold_expires_at=utcnow(), status="cancelled"))
    refunds.queue_refund(db, item.id, "payment-id", 50000)
    monkeypatch.setattr(payments, "create_refund", lambda *_: {"id": "refund-id", "payment_id": "payment-id",
                        "amount": 50000, "currency": "INR", "status": provider_status})
    refunds.process_refunds(db)
    refunds.process_refunds(db)
    assert db.get(Refund, "payment-id").status == kind.removeprefix("refund_")
    assert [(notice.user_id, notice.kind, notice.appointment_id) for notice in db.find(Notification)] == [
        (patient.id, kind, item.id)]
