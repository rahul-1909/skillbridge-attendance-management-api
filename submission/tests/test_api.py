import os
from datetime import date, datetime, timedelta, timezone
from jose import jwt

import src.main as main_module
from src.auth import ALGORITHM, SECRET_KEY, decode_token


def freeze_time(monkeypatch, target_dt: datetime):
    class FakeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is not None:
                return target_dt.astimezone(tz)
            return target_dt.replace(tzinfo=None)

        @classmethod
        def utcnow(cls):
            return target_dt.astimezone(timezone.utc).replace(tzinfo=None)

    monkeypatch.setattr(main_module, "datetime", FakeDateTime)


def create_institution_and_users(client):
    pm_signup = client.post(
        "/auth/signup",
        json={
            "name": "PM User",
            "email": "pm@test.com",
            "password": "Pass1234!",
            "role": "programme_manager",
        },
    )
    pm_token = pm_signup.json()["access_token"]

    create_inst = client.post(
        "/institutions",
        json={"name": "Alpha Institute"},
        headers={"Authorization": f"Bearer {pm_token}"},
    )
    assert create_inst.status_code == 200

    trainer_signup = client.post(
        "/auth/signup",
        json={
            "name": "Trainer A",
            "email": "trainer@test.com",
            "password": "Pass1234!",
            "role": "trainer",
            "institution_id": 1,
        },
    )
    student_signup = client.post(
        "/auth/signup",
        json={
            "name": "Student A",
            "email": "student@test.com",
            "password": "Pass1234!",
            "role": "student",
            "institution_id": 1,
        },
    )

    return trainer_signup.json()["access_token"], student_signup.json()["access_token"]


def test_student_signup_and_login_returns_jwt(client):
    pm_signup = client.post(
        "/auth/signup",
        json={
            "name": "PM",
            "email": "pm1@test.com",
            "password": "Pass1234!",
            "role": "programme_manager",
        },
    )
    pm_token = pm_signup.json()["access_token"]

    client.post(
        "/institutions",
        json={"name": "Inst One"},
        headers={"Authorization": f"Bearer {pm_token}"},
    )

    signup_resp = client.post(
        "/auth/signup",
        json={
            "name": "Student One",
            "email": "student1@test.com",
            "password": "Pass1234!",
            "role": "student",
            "institution_id": 1,
        },
    )
    assert signup_resp.status_code == 200
    token = signup_resp.json()["access_token"]
    payload = decode_token(token)
    assert payload["role"] == "student"
    assert payload["typ"] == "access"
    assert "user_id" in payload
    assert "exp" in payload

    login_resp = client.post(
        "/auth/login",
        json={"email": "student1@test.com", "password": "Pass1234!"},
    )
    assert login_resp.status_code == 200
    login_token = login_resp.json()["access_token"]
    login_payload = decode_token(login_token)
    assert login_payload["role"] == "student"


def test_trainer_can_create_session(client):
    trainer_token, _ = create_institution_and_users(client)

    batch_resp = client.post(
        "/batches",
        json={"name": "Batch One"},
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    assert batch_resp.status_code == 200

    session_resp = client.post(
        "/sessions",
        json={
            "batch_id": 1,
            "title": "Session 1",
            "date": "2026-04-22",
            "start_time": "10:00:00",
            "end_time": "11:00:00",
        },
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    assert session_resp.status_code == 200
    assert "Session created" in session_resp.json()["message"]


def test_student_can_mark_own_attendance(client, monkeypatch):
    trainer_token, student_token = create_institution_and_users(client)

    client.post(
        "/batches",
        json={"name": "Batch Two"},
        headers={"Authorization": f"Bearer {trainer_token}"},
    )

    invite_resp = client.post(
        "/batches/1/invite",
        json={"expires_in_hours": 2},
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    invite_token = invite_resp.json()["message"].split(": ", 1)[1]

    join_resp = client.post(
        "/batches/join",
        json={"token": invite_token},
        headers={"Authorization": f"Bearer {student_token}"},
    )
    assert join_resp.status_code == 200

    session_date = "2026-04-22"
    client.post(
        "/sessions",
        json={
            "batch_id": 1,
            "title": "Live Session",
            "date": session_date,
            "start_time": "10:00:00",
            "end_time": "11:00:00",
        },
        headers={"Authorization": f"Bearer {trainer_token}"},
    )

    ist = timezone(timedelta(hours=5, minutes=30))
    freeze_time(monkeypatch, datetime(2026, 4, 22, 10, 30, 0, tzinfo=ist))

    mark_resp = client.post(
        "/attendance/mark",
        json={"session_id": 1, "status": "present"},
        headers={"Authorization": f"Bearer {student_token}"},
    )
    assert mark_resp.status_code == 200
    assert mark_resp.json()["message"] == "Attendance marked"


def test_post_monitoring_attendance_returns_405(client):
    for method in [client.post, client.put, client.patch, client.delete]:
        resp = method("/monitoring/attendance")
        assert resp.status_code == 405
        assert resp.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_protected_endpoint_without_token_returns_401(client):
    resp = client.post("/batches", json={"name": "Denied Batch"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHORIZED"

    resp_bad_jwt = client.post(
        "/batches",
        json={"name": "Denied Batch"},
        headers={"Authorization": "Bearer not-a-valid-token"},
    )
    assert resp_bad_jwt.status_code == 401
    assert resp_bad_jwt.json()["error"]["code"] == "UNAUTHORIZED"


def test_wrong_role_returns_403(client):
    _, student_token = create_institution_and_users(client)

    resp = client.post(
        "/batches",
        json={"name": "Student Batch Attempt"},
        headers={"Authorization": f"Bearer {student_token}"},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "FORBIDDEN"


def test_fk_violation_returns_404(client):
    trainer_token, student_token = create_institution_and_users(client)

    session_resp = client.post(
        "/sessions",
        json={
            "batch_id": 9999,
            "title": "Nonexistent Batch Session",
            "date": "2026-04-22",
            "start_time": "10:00:00",
            "end_time": "11:00:00",
        },
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    assert session_resp.status_code == 404
    assert session_resp.json()["error"]["code"] == "NOT_FOUND"

    att_resp = client.post(
        "/attendance/mark",
        json={"session_id": 9999, "status": "present"},
        headers={"Authorization": f"Bearer {student_token}"},
    )
    assert att_resp.status_code == 404
    assert att_resp.json()["error"]["code"] == "NOT_FOUND"


def test_non_enrolled_student_returns_403(client, monkeypatch):
    trainer_token, _ = create_institution_and_users(client)

    outsider_signup = client.post(
        "/auth/signup",
        json={
            "name": "Outsider Student",
            "email": "outsider@test.com",
            "password": "Pass1234!",
            "role": "student",
            "institution_id": 1,
        },
    )
    outsider_token = outsider_signup.json()["access_token"]

    client.post(
        "/batches",
        json={"name": "Restricted Batch"},
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    client.post(
        "/sessions",
        json={
            "batch_id": 1,
            "title": "Enrolled Only Session",
            "date": "2026-04-22",
            "start_time": "10:00:00",
            "end_time": "11:00:00",
        },
        headers={"Authorization": f"Bearer {trainer_token}"},
    )

    ist = timezone(timedelta(hours=5, minutes=30))
    freeze_time(monkeypatch, datetime(2026, 4, 22, 10, 30, 0, tzinfo=ist))

    resp = client.post(
        "/attendance/mark",
        json={"session_id": 1, "status": "present"},
        headers={"Authorization": f"Bearer {outsider_token}"},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "FORBIDDEN"


def test_monitoring_endpoint_rejects_standard_token(client):
    monitor_signup = client.post(
        "/auth/signup",
        json={
            "name": "Monitor Officer",
            "email": "monitor@test.com",
            "password": "Pass1234!",
            "role": "monitoring_officer",
        },
    )
    standard_token = monitor_signup.json()["access_token"]

    resp = client.get(
        "/monitoring/attendance",
        headers={"Authorization": f"Bearer {standard_token}"},
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHORIZED"


def test_monitoring_endpoint_scoped_token_exchange(client):
    monitor_signup = client.post(
        "/auth/signup",
        json={
            "name": "Monitor Officer",
            "email": "monitor2@test.com",
            "password": "Pass1234!",
            "role": "monitoring_officer",
        },
    )
    standard_token = monitor_signup.json()["access_token"]

    bad_key_resp = client.post(
        "/auth/monitoring-token",
        json={"key": "wrong-key"},
        headers={"Authorization": f"Bearer {standard_token}"},
    )
    assert bad_key_resp.status_code == 401

    token_resp = client.post(
        "/auth/monitoring-token",
        json={"key": "monitoring-test-key"},
        headers={"Authorization": f"Bearer {standard_token}"},
    )
    assert token_resp.status_code == 200
    scoped_token = token_resp.json()["access_token"]

    get_resp = client.get(
        "/monitoring/attendance",
        headers={"Authorization": f"Bearer {scoped_token}"},
    )
    assert get_resp.status_code == 200
    assert "records" in get_resp.json()


def test_expired_scoped_token_returns_401(client):
    expired_payload = {
        "user_id": 1,
        "role": "monitoring_officer",
        "scope": "monitoring_read",
        "typ": "monitoring",
        "iat": int((datetime.now(timezone.utc) - timedelta(hours=2)).timestamp()),
        "exp": int((datetime.now(timezone.utc) - timedelta(hours=1)).timestamp()),
    }
    expired_token = jwt.encode(expired_payload, SECRET_KEY, algorithm=ALGORITHM)

    resp = client.get(
        "/monitoring/attendance",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHORIZED"


def test_expired_and_reused_invite_token_handling(client, monkeypatch):
    trainer_token, student_token = create_institution_and_users(client)

    client.post(
        "/batches",
        json={"name": "Invite Test Batch"},
        headers={"Authorization": f"Bearer {trainer_token}"},
    )

    invite_resp = client.post(
        "/batches/1/invite",
        json={"expires_in_hours": 1},
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    token = invite_resp.json()["message"].split(": ", 1)[1]

    join1 = client.post(
        "/batches/join",
        json={"token": token},
        headers={"Authorization": f"Bearer {student_token}"},
    )
    assert join1.status_code == 200

    student2 = client.post(
        "/auth/signup",
        json={
            "name": "Student Two",
            "email": "student2@test.com",
            "password": "Pass1234!",
            "role": "student",
            "institution_id": 1,
        },
    ).json()["access_token"]

    join_reused = client.post(
        "/batches/join",
        json={"token": token},
        headers={"Authorization": f"Bearer {student2}"},
    )
    assert join_reused.status_code == 400
    assert "already been used" in join_reused.json()["error"]["message"]

    invite2_resp = client.post(
        "/batches/1/invite",
        json={"expires_in_hours": 1},
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    token2 = invite2_resp.json()["message"].split(": ", 1)[1]

    future_utc = datetime.now(timezone.utc) + timedelta(hours=2)
    freeze_time(monkeypatch, future_utc)

    join_expired = client.post(
        "/batches/join",
        json={"token": token2},
        headers={"Authorization": f"Bearer {student2}"},
    )
    assert join_expired.status_code == 400
    assert "expired" in join_expired.json()["error"]["message"]


def test_duplicate_signup_email_returns_409(client):
    client.post(
        "/auth/signup",
        json={
            "name": "Original",
            "email": "dupe@test.com",
            "password": "Pass1234!",
            "role": "programme_manager",
        },
    )
    dup = client.post(
        "/auth/signup",
        json={
            "name": "Duplicate",
            "email": "dupe@test.com",
            "password": "Pass1234!",
            "role": "programme_manager",
        },
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "CONFLICT"


def test_idempotent_duplicate_attendance_marking(client, monkeypatch):
    trainer_token, student_token = create_institution_and_users(client)

    client.post(
        "/batches",
        json={"name": "Idempotent Batch"},
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    invite_resp = client.post(
        "/batches/1/invite",
        json={"expires_in_hours": 2},
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    invite_token = invite_resp.json()["message"].split(": ", 1)[1]

    client.post(
        "/batches/join",
        json={"token": invite_token},
        headers={"Authorization": f"Bearer {student_token}"},
    )
    client.post(
        "/sessions",
        json={
            "batch_id": 1,
            "title": "Idempotency Session",
            "date": "2026-04-22",
            "start_time": "10:00:00",
            "end_time": "11:00:00",
        },
        headers={"Authorization": f"Bearer {trainer_token}"},
    )

    ist = timezone(timedelta(hours=5, minutes=30))
    freeze_time(monkeypatch, datetime(2026, 4, 22, 10, 30, 0, tzinfo=ist))

    mark1 = client.post(
        "/attendance/mark",
        json={"session_id": 1, "status": "present"},
        headers={"Authorization": f"Bearer {student_token}"},
    )
    assert mark1.status_code == 200
    assert mark1.json()["message"] == "Attendance marked"

    mark2 = client.post(
        "/attendance/mark",
        json={"session_id": 1, "status": "late"},
        headers={"Authorization": f"Bearer {student_token}"},
    )
    assert mark2.status_code == 200
    assert mark2.json()["message"] == "Attendance updated to late"

    roster = client.get(
        "/sessions/1/attendance",
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    assert roster.status_code == 200
    records = roster.json()["records"]
    assert len(records) == 1
    assert records[0]["status"] == "late"


def test_summary_endpoints_with_real_db_data(client, monkeypatch):
    trainer_token, student_token = create_institution_and_users(client)

    inst_login = client.post(
        "/auth/signup",
        json={
            "name": "Institution Admin",
            "email": "instadmin@test.com",
            "password": "Pass1234!",
            "role": "institution",
            "institution_id": 1,
        },
    )
    inst_token = inst_login.json()["access_token"]

    pm_login = client.post(
        "/auth/login",
        json={"email": "pm@test.com", "password": "Pass1234!"},
    )
    pm_token = pm_login.json()["access_token"]

    client.post(
        "/batches",
        json={"name": "Analytics Batch"},
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    invite_resp = client.post(
        "/batches/1/invite",
        json={"expires_in_hours": 2},
        headers={"Authorization": f"Bearer {trainer_token}"},
    )
    invite_token = invite_resp.json()["message"].split(": ", 1)[1]
    client.post(
        "/batches/join",
        json={"token": invite_token},
        headers={"Authorization": f"Bearer {student_token}"},
    )
    client.post(
        "/sessions",
        json={
            "batch_id": 1,
            "title": "Batch Analytics Session",
            "date": "2026-04-22",
            "start_time": "10:00:00",
            "end_time": "11:00:00",
        },
        headers={"Authorization": f"Bearer {trainer_token}"},
    )

    ist = timezone(timedelta(hours=5, minutes=30))
    freeze_time(monkeypatch, datetime(2026, 4, 22, 10, 30, 0, tzinfo=ist))

    client.post(
        "/attendance/mark",
        json={"session_id": 1, "status": "present"},
        headers={"Authorization": f"Bearer {student_token}"},
    )

    batch_sum = client.get(
        "/batches/1/summary",
        headers={"Authorization": f"Bearer {inst_token}"},
    )
    assert batch_sum.status_code == 200
    b_data = batch_sum.json()
    assert b_data["batch_id"] == 1
    assert b_data["total_sessions"] == 1
    assert b_data["present"] == 1

    inst_sum = client.get(
        "/institutions/1/summary",
        headers={"Authorization": f"Bearer {pm_token}"},
    )
    assert inst_sum.status_code == 200
    i_data = inst_sum.json()
    assert i_data["total_batches"] == 1
    assert i_data["total_sessions"] == 1
    assert i_data["total_students"] == 1
    assert i_data["present"] == 1

    prog_sum = client.get(
        "/programme/summary",
        headers={"Authorization": f"Bearer {pm_token}"},
    )
    assert prog_sum.status_code == 200
    p_data = prog_sum.json()
    assert p_data["total_institutions"] >= 1
    assert p_data["total_batches"] >= 1
    assert p_data["present"] >= 1
