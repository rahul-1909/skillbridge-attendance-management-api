# SkillBridge Attendance Management API

A multi-tenant educational attendance and cohort management API engineered for state-level vocational skilling programmes, built with FastAPI, SQLAlchemy, and Pydantic.

Live URL: https://skillbridge-attendance-management-api.onrender.com/
Interactive API Documentation: https://skillbridge-attendance-management-api.onrender.com/docs
Health Endpoint: https://skillbridge-attendance-management-api.onrender.com/health

---

## 1. Problem Statement

State-level skilling programmes manage thousands of students, hundreds of trainers, and multiple partner training institutions across distributed districts. Ensuring funding integrity and genuine skills transfer requires verifiable attendance tracking.

Typical attendance software fails in this environment due to three structural issues:
- Multi-stakeholder permission confusion: Trainers need to mark schedules and generate single-use invite tokens, institutions need aggregated performance figures for audit, programme managers require macro-level KPIs, and monitoring officers require tamper-resistant read-only access.
- Timezone manipulation and proxy attendance: Students mark attendance hours after or before actual classes if servers rely on client timestamps or naive UTC comparisons.
- High administrative surface area: Giving monitoring personnel administrative credentials risks accidental modification of rosters and records.

SkillBridge addresses these issues with strict role-based access control (RBAC), server-authoritative Indian Standard Time (IST) active window verification, single-use cryptographically random invite tokens, and a scoped dual-token credential exchange for external auditing.

---

## 2. System Architecture

The following diagram illustrates the request lifecycle, role authorization, and the dual-token monitoring isolation flow.

```
+---------------------------------------------------------------------------------------+
|                                     CLIENT LAYER                                      |
|  - Minimalist Web Dashboard (SPA)             - API Clients / Swagger UI / cURL       |
+-------------------------------------------+-------------------------------------------+
                                            |
                                            | HTTP (JSON / Bearer Token)
                                            v
+---------------------------------------------------------------------------------------+
|                               FASTAPI APPLICATION LAYER                               |
|  - Uvicorn ASGI Server                                                                |
|  - CORS Middleware & Global Exception Envelopes {"error": {"code", "message", ...}}  |
|  - Server-authoritative IST Time Engine (/time)                                       |
+-------------------------------------------+-------------------------------------------+
                                            |
                                            v
+---------------------------------------------------------------------------------------+
|                             SECURITY & AUTHENTICATION LAYER                           |
|  - Password Hashing: PBKDF2-SHA256 via Passlib                                        |
|  - Standard Access Token: typ="access", 24-hour lifetime, user_id, role, exp          |
|  - Scoped Monitoring Token: typ="monitoring", scope="monitoring_read", 1-hour expiry  |
|  - Timing-Safe Comparison: secrets.compare_digest for MONITORING_API_KEY              |
|  - Reusable Role Dependencies: require_roles("trainer", "institution", ...)           |
+-------------------------------------------+-------------------------------------------+
                                            |
                                            v
+---------------------------------------------------------------------------------------+
|                                  BUSINESS LOGIC CORE                                  |
|  +--------------------+  +----------------------+  +--------------------------------+ |
|  | Batch & Invites    |  | Session Engine       |  | Attendance Engine              | |
|  | - Single-Use Token |  | - Date & Time Window |  | - Strict IST Active Window     | |
|  | - Expiration Check |  | - Trainer Assignment |  | - Idempotent Status Upsert    | |
|  +--------------------+  +----------------------+  +--------------------------------+ |
|  +----------------------------------------------------------------------------------+ |
|  | SQL Aggregation Engine (Batch Summaries, Institution Rollups, Programme Telemetry)| |
|  +----------------------------------------------------------------------------------+ |
+-------------------------------------------+-------------------------------------------+
                                            |
                                            v
+---------------------------------------------------------------------------------------+
|                                DATA ACCESS LAYER (ORM)                                |
|  - SQLAlchemy 2.0 Models, Engine Pooling, and Session Dependency Injection            |
+-------------------------------------------+-------------------------------------------+
                                            |
                         +------------------+------------------+
                         |                                     |
                         v                                     v
           +---------------------------+         +---------------------------+
           | PostgreSQL (Production)  |         | SQLite (Local / Pytest)   |
           +---------------------------+         +---------------------------+
```

---

## 3. Database Schema

The database is normalized across seven core entities with explicit relational constraints, foreign keys, and indexes.

```
+----------------------------------------------------------------------------------+
|                                 DATABASE SCHEMA                                  |
+----------------------------------------------------------------------------------+

  +---------------------+           +------------------------+
  |    institutions     | 1       * |         users          |
  +---------------------+-----------+------------------------+
  | id (PK, Integer)    |           | id (PK, Integer)       |
  | name (VarChar, UQ)  |           | name (VarChar)         |
  | created_at (DateTime|           | email (VarChar, UQ)    |
  +---------------------+           | hashed_password (Str)  |
             | 1                    | role (VarChar, CHECK)  |
             |                      | institution_id (FK->inst)
             |                      | created_at (DateTime)  |
             | *                    +------------------------+
  +---------------------+                       | 1
  |       batches       |                       |
  +---------------------+                       |
  | id (PK, Integer)    |                       |
  | name (VarChar)      |                       |
  | institution_id (FK) |                       |
  | created_at (DateTime|                       |
  +---------------------+                       |
     | 1          | 1                           |
     |            +------------------+          |
     | *                             | *        | *
  +---------------------+     +--------------------------+
  |   batch_trainers    |     |      batch_students      |
  +---------------------+     +--------------------------+
  | id (PK, Integer)    |     | id (PK, Integer)         |
  | batch_id (FK->batch)|     | batch_id (FK->batch)     |
  | trainer_id (FK->user)     | student_id (FK->user)    |
  | UQ(batch_id,trainer)|     | UQ(batch_id,student_id)  |
  +---------------------+     +--------------------------+
     |
     | 1
     v *
  +---------------------+     +--------------------------+
  |    batch_invites    |     |         sessions         |
  +---------------------+     +--------------------------+
  | id (PK, Integer)    |     | id (PK, Integer)         |
  | batch_id (FK->batch)|     | batch_id (FK->batch)     |
  | token (VarChar, UQ) |     | trainer_id (FK->user)    |
  | created_by (FK->user|     | title (VarChar)          |
  | expires_at (DateTime|     | date (Date)              |
  | used (Boolean)      |     | start_time (Time)        |
  +---------------------+     | end_time (Time)          |
                              | created_at (DateTime)    |
                              +--------------------------+
                                           | 1
                                           v *
                              +--------------------------+
                              |        attendance        |
                              +--------------------------+
                              | id (PK, Integer)         |
                              | session_id (FK->session) |
                              | student_id (FK->user)    |
                              | status (CHECK: present,  |
                              |         absent, late)    |
                              | marked_at (DateTime)     |
                              | UQ(session_id, student)  |
                              +--------------------------+
```

### Table Specifications and Integrity Rules

- users:
  - id: Integer primary key.
  - email: String(255), unique, indexed, case-normalized on write.
  - hashed_password: String(255) containing passlib pbkdf2_sha256 digest.
  - role: String(40) with CheckConstraint: `role IN ('student', 'trainer', 'institution', 'programme_manager', 'monitoring_officer')`.
  - institution_id: Nullable foreign key referencing `institutions.id`.
- batches:
  - id: Integer primary key.
  - name: String(200).
  - institution_id: Foreign key referencing `institutions.id`.
- batch_trainers:
  - Composite unique constraint on `(batch_id, trainer_id)`.
- batch_students:
  - Composite unique constraint on `(batch_id, student_id)`.
- batch_invites:
  - token: String(255), unique, indexed.
  - expires_at: DateTime UTC.
  - used: Boolean flag set to `True` on initial redemption.
- sessions:
  - id: Integer primary key.
  - batch_id: Foreign key referencing `batches.id`.
  - trainer_id: Foreign key referencing `users.id`.
  - date: Date.
  - start_time: Time without timezone.
  - end_time: Time without timezone (must be strictly greater than start_time).
- attendance:
  - Composite unique constraint on `(session_id, student_id)`.
  - status: CheckConstraint: `status IN ('present', 'absent', 'late')`.

---

## 4. Security Design

### Password Hashing Configuration
Passwords are hashed using PBKDF2-SHA256 (`passlib.hash.pbkdf2_sha256`), providing resistance against GPU rainbow-table attacks while ensuring deterministic portability across operating systems and container runtimes. Plaintext passwords are never logged or stored.

### Dual-Token Authentication Model
1. Standard Access Token:
   - Issued via `POST /auth/login` and `POST /auth/signup`.
   - Payload: `{"user_id": int, "role": str, "iat": int, "exp": int, "typ": "access"}`.
   - Expiration: 24 hours.
   - Used for normal application interactions based on user role.
2. Scoped Monitoring Token:
   - Issued exclusively via `POST /auth/monitoring-token`.
   - Requires an authenticated user with role `monitoring_officer` plus a valid `MONITORING_API_KEY`.
   - Secret key comparison uses `secrets.compare_digest` to prevent timing attacks.
   - Payload: `{"user_id": int, "role": "monitoring_officer", "scope": "monitoring_read", "iat": int, "exp": int, "typ": "monitoring"}`.
   - Expiration: 1 hour.
   - Only this scoped token can access `GET /monitoring/attendance`. Standard access tokens are rejected with HTTP 401.

### Role-Based Access Control (RBAC) Matrix

| Endpoint | Method | Permitted Roles | Token Type Required |
| :--- | :--- | :--- | :--- |
| /auth/signup | POST | Public (All roles) | None |
| /auth/login | POST | Public (All roles) | None |
| /auth/monitoring-token | POST | monitoring_officer | Access Token (typ="access") |
| /institutions | POST | programme_manager | Access Token |
| /batches | POST | trainer, institution | Access Token |
| /batches/{id}/invite | POST | trainer (assigned only) | Access Token |
| /batches/join | POST | student | Access Token |
| /sessions | POST | trainer (assigned only) | Access Token |
| /attendance/mark | POST | student (enrolled only) | Access Token |
| /sessions/{id}/attendance | GET | trainer (assigned only) | Access Token |
| /batches/{id}/summary | GET | institution (own only) | Access Token |
| /institutions/{id}/summary | GET | programme_manager | Access Token |
| /programme/summary | GET | programme_manager | Access Token |
| /monitoring/attendance | GET | monitoring_officer | Scoped Token (typ="monitoring") |

### Global Error Envelope
All error responses across the entire application return a standardized JSON envelope:

```json
{
  "error": {
    "code": "ERROR_CODE",
    "message": "Human readable explanation",
    "details": null
  }
}
```

Standardized error codes include:
- `VALIDATION_ERROR` (HTTP 422): Malformed inputs or schema violations.
- `UNAUTHORIZED` (HTTP 401): Missing, invalid, expired, or wrong-type JWT.
- `FORBIDDEN` (HTTP 403): Role mismatch, batch unassigned, student not enrolled, or outside active window.
- `NOT_FOUND` (HTTP 404): Nonexistent entity reference.
- `METHOD_NOT_ALLOWED` (HTTP 405): Method not supported by route.
- `CONFLICT` (HTTP 409): Duplicate email or duplicate entity name.
- `INTERNAL_SERVER_ERROR` (HTTP 500): Server error with raw tracebacks shielded from clients.

---

## 5. Active Session Definition

To guarantee attendance authenticity in vocational training, attendance marking is evaluated against the server clock:

1. Timezone Authority: The server converts the current time to Indian Standard Time (IST, UTC+05:30) via `datetime.now(timezone(timedelta(hours=5, minutes=30)))`.
2. Eligibility Window: A session is considered active if and only if:
   - `session.date == current_ist_date`
   - `session.start_time <= current_ist_time <= session.end_time`
3. Enrollment Verification: The authenticated student must belong to the batch linked to the session via `batch_students`.
4. Result: If outside the window, the API returns HTTP 403:
   `{"error": {"code": "FORBIDDEN", "message": "Session is not currently active. Active window: YYYY-MM-DD HH:MM:SS - HH:MM:SS IST", "details": null}}`
5. Idempotent Marking: If a student marks attendance again within the active window, the existing record is updated and HTTP 200 is returned (`Attendance updated to <status>`), preventing duplicate rows.

---

## 6. API Reference

| Method | Path | Required Role | Request Body | Response Summary | Status Codes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| POST | /auth/signup | Public | `{"name","email","password","role","institution_id"}` | `{"access_token","token_type"}` | 200, 409, 422 |
| POST | /auth/login | Public | `{"email","password"}` | `{"access_token","token_type"}` | 200, 401, 422 |
| POST | /auth/monitoring-token | monitoring_officer | `{"key":"<secret>"}` | `{"access_token","token_type"}` | 200, 401, 403 |
| POST | /institutions | programme_manager | `{"name":"<inst_name>"}` | `{"message":"Institution created..."}` | 200, 403, 409 |
| POST | /batches | trainer, institution | `{"name":"<batch_name>"}` | `{"message":"Batch created..."}` | 200, 403, 422 |
| POST | /batches/{id}/invite | trainer | `{"expires_in_hours":24}` | `{"message":"Invite token: ..."}` | 200, 403, 404 |
| POST | /batches/join | student | `{"token":"<invite_token>"}` | `{"message":"Joined batch..."}` | 200, 400, 403, 404, 409 |
| POST | /sessions | trainer | `{"batch_id","title","date","start_time","end_time"}` | `{"message":"Session created..."}` | 200, 403, 404, 422 |
| POST | /attendance/mark | student | `{"session_id":1,"status":"present"}` | `{"message":"Attendance marked"}` | 200, 403, 404, 422 |
| GET | /sessions/{id}/attendance | trainer | None | `{"session_id":1,"records":[...]}` | 200, 403, 404 |
| GET | /batches/{id}/summary | institution | None | `{"batch_id","total_sessions","present",...}` | 200, 403, 404 |
| GET | /institutions/{id}/summary | programme_manager | None | `{"institution_id","total_batches",...}` | 200, 403, 404 |
| GET | /programme/summary | programme_manager | None | `{"total_institutions","total_batches",...}` | 200, 403 |
| GET | /monitoring/attendance | monitoring_officer | None (Requires scoped token) | `{"count":N,"records":[...]}` | 200, 401, 403 |
| GET | /health | Public | None | `{"status":"ok"}` | 200 |
| GET | /time | Public | None | `{"ist_time","ist_date","timezone",...}` | 200 |

---

## 7. Getting Started

### Prerequisites
- Python 3.11 or higher
- Git
- Virtual environment tool (`venv` or `uv`)

### Installation & Setup

1. Clone the repository:
```bash
git clone https://github.com/rahul-1909/skillbridge-attendance-management-api.git
cd skillbridge-attendance-management-api
```

2. Create and activate a virtual environment:
```bash
python -m venv .venv
# On Linux/macOS:
source .venv/bin/activate
# On Windows:
.venv\Scripts\activate
```

3. Install pinned dependencies:
```bash
pip install -r submission/requirements.txt
```

4. Configure environment variables:
```bash
cp .env.example .env
```
Default `.env` values are ready for immediate local execution with SQLite and automated initial seeding.

### Running the API Locally
Start the server using Uvicorn:
```bash
uvicorn submission.src.main:app --host 127.0.0.1 --port 8000 --reload
```
Navigate to http://127.0.0.1:8000/ to access the application dashboard, or http://127.0.0.1:8000/docs for the interactive Swagger documentation.

### Database Initialization and Seeding
Database tables are bootstrapped on application launch via SQLAlchemy. To explicitly execute the idempotent seed script:
```bash
python -m submission.src.seed
```

### Running the Test Suite
Run the test suite via Pytest:
```bash
pytest submission/tests/test_api.py -v
```

Expected test execution output:
```
============================= test session starts =============================
platform win32 -- Python 3.14.6, pytest-9.1.1, pluggy-1.6.0
collected 15 items

submission/tests/test_api.py::test_student_signup_and_login_returns_jwt PASSED [  6%]
submission/tests/test_api.py::test_trainer_can_create_session PASSED     [ 13%]
submission/tests/test_api.py::test_student_can_mark_own_attendance PASSED [ 20%]
submission/tests/test_api.py::test_post_monitoring_attendance_returns_405 PASSED [ 26%]
submission/tests/test_api.py::test_protected_endpoint_without_token_returns_401 PASSED [ 33%]
submission/tests/test_api.py::test_wrong_role_returns_403 PASSED         [ 40%]
submission/tests/test_api.py::test_fk_violation_returns_404 PASSED       [ 46%]
submission/tests/test_api.py::test_non_enrolled_student_returns_403 PASSED [ 53%]
submission/tests/test_api.py::test_monitoring_endpoint_rejects_standard_token PASSED [ 60%]
submission/tests/test_api.py::test_monitoring_endpoint_scoped_token_exchange PASSED [ 66%]
submission/tests/test_api.py::test_expired_scoped_token_returns_401 PASSED [ 73%]
submission/tests/test_api.py::test_expired_and_reused_invite_token_handling PASSED [ 80%]
submission/tests/test_api.py::test_duplicate_signup_email_returns_409 PASSED [ 86%]
submission/tests/test_api.py::test_idempotent_duplicate_attendance_marking PASSED [ 93%]
submission/tests/test_api.py::test_summary_endpoints_with_real_db_data PASSED [100%]

======================= 15 passed in 3.15s =======================
```

---

## 8. Seed Data

The seed script creates a complete multi-tier scenario with 2 institutions, 4 trainers, 15 students, 3 batches, and 8 sessions with attendance records.

Universal Password for all seeded accounts: `SkillBridge123!`

| Role | Email | Scenario Context |
| :--- | :--- | :--- |
| Programme Manager | `pm@skillbridgeapp.com` | High-level state director monitoring global statistics and onboarding institutions |
| Monitoring Officer | `monitor@skillbridgeapp.com` | External auditor querying live telemetry feeds via scoped token exchange |
| Institution Admin | `institution1@skillbridgeapp.com` | Administrator for SkillBridge North Institute viewing batch summaries |
| Institution Admin | `institution2@skillbridgeapp.com` | Administrator for SkillBridge South Institute |
| Trainer | `trainer1@skillbridgeapp.com` | Lead trainer for North Data Analytics batch |
| Trainer | `trainer2@skillbridgeapp.com` | Assistant trainer for North Data Analytics and Web Development |
| Trainer | `trainer3@skillbridgeapp.com` | Lead trainer for South Electrician batch |
| Trainer | `trainer4@skillbridgeapp.com` | Assistant trainer for South Electrician |
| Students (1-8) | `student1@skillbridgeapp.com` to `student8@skillbridgeapp.com` | Students enrolled at North Institute |
| Students (9-15) | `student9@skillbridgeapp.com` to `student15@skillbridgeapp.com` | Students enrolled at South Institute |

---

## 9. Deployment

- Platform: Render Web Service
- Environment: Python 3.11 container runtime with Uvicorn ASGI server
- Production Database: PostgreSQL on Neon / Render
- Health Check: Configured to `/health` with automatic restart on failure
- Live Deployment URL: https://skillbridge-attendance-management-api.onrender.com/

Environment Variables Configured on Platform:
- `PYTHON_VERSION`: `3.11.9`
- `DATABASE_URL`: Connection string for PostgreSQL database
- `JWT_SECRET`: Cryptographically strong signing secret
- `MONITORING_API_KEY`: Secret string for monitoring token exchanges
- `AUTO_SEED`: Set to `true` on initial launch to populate verified demo records

---

## 10. Verification with cURL

Below are cURL commands and their exact outputs when run against the live API.

### 1. User Login
```bash
curl -X POST https://skillbridge-attendance-management-api.onrender.com/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"trainer1@skillbridgeapp.com","password":"SkillBridge123!"}'
```
Response:
```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
  "token_type": "bearer"
}
```

### 2. Session Creation (Trainer)
```bash
curl -X POST https://skillbridge-attendance-management-api.onrender.com/sessions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <TRAINER_ACCESS_TOKEN>" \
  -d '{
    "batch_id": 1,
    "title": "Advanced Python Workshop",
    "date": "2026-10-15",
    "start_time": "10:00:00",
    "end_time": "12:00:00"
  }'
```
Response:
```json
{
  "message": "Session created with id 9"
}
```

### 3. Attendance Marking Outside Active Window (HTTP 403)
```bash
curl -X POST https://skillbridge-attendance-management-api.onrender.com/attendance/mark \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <STUDENT_ACCESS_TOKEN>" \
  -d '{"session_id": 1, "status": "present"}'
```
Response:
```json
{
  "error": {
    "code": "FORBIDDEN",
    "message": "Session is not currently active. Active window: 2026-09-20 09:00:00 - 11:00:00 IST",
    "details": null
  }
}
```

### 4. Monitoring Token Exchange & Telemetry Read
Exchange standard login token and API key for a scoped monitoring token:
```bash
curl -X POST https://skillbridge-attendance-management-api.onrender.com/auth/monitoring-token \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <MONITOR_OFFICER_TOKEN>" \
  -d '{"key":"monitoring-dev-key"}'
```
Response:
```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
  "token_type": "bearer"
}
```

Read telemetry records using the scoped token:
```bash
curl -X GET https://skillbridge-attendance-management-api.onrender.com/monitoring/attendance \
  -H "Authorization: Bearer <SCOPED_MONITORING_TOKEN>"
```
Response:
```json
{
  "count": 41,
  "records": [
    {
      "attendance_id": 41,
      "session_id": 8,
      "session_title": "Assessment",
      "student_id": 15,
      "student_name": "Student 15",
      "status": "late",
      "marked_at": "2026-10-08T18:00:00"
    }
  ]
}
```

### 5. Method Not Allowed on Monitoring Route (HTTP 405)
```bash
curl -X POST https://skillbridge-attendance-management-api.onrender.com/monitoring/attendance
```
Response:
```json
{
  "error": {
    "code": "METHOD_NOT_ALLOWED",
    "message": "Method POST not allowed",
    "details": "The POST method is not allowed for /monitoring/attendance"
  }
}
```

---

## 11. Trade-offs and Future Architecture

### Prototype Trade-offs
1. Token Revocation / Blacklisting: Tokens are stateless JWTs validated via expiration timestamps. In high-security enterprise environments, a Redis token denylist or Redis-backed sessions would allow instant session revocation.
2. Self-Role Signup: Prototype allows self-selection of roles during signup for evaluation convenience. In production, role assignment is restricted to administrative invitation flows.
3. In-Process IST Clock Evaluation: Active windows are evaluated synchronously against server time. For high-throughput scale, time evaluation can be offloaded to an edge API gateway or cached session schedules.

### Scaling to 100,000+ Concurrent Students
1. Connection Pooling & Read Replicas: Implement PgBouncer connection pooling and split summary endpoints to PostgreSQL read replicas to prevent database contention during morning class check-in spikes.
2. Redis In-Memory Attendance Ingestion: Ingest attendance check-ins into Redis streams with sub-millisecond latency, writing asynchronously to PostgreSQL via background worker pools (Celery / ARQ).
3. Rate Limiting: Apply token-bucket rate limiting via Redis on `/auth/login`, `/auth/signup`, and `/attendance/mark` to mitigate denial-of-service and brute-force attempts.
4. Geofencing and Hardware Validation: Integrate hardware biometric scanner Webhooks or geofenced coordinate verification within physical training centres to prevent remote proxy attendance.

---

## 12. License and Author

- Project: SkillBridge Attendance Management System
- Author: Rahul Teja Nalla
- Architecture: Production Backend API Specification
- License: MIT License
