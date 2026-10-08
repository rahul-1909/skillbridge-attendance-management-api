import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import func
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from .auth import (
    create_access_token,
    create_monitoring_token,
    hash_password,
    verify_password,
)
from .db import Base, engine, get_db
from .dependencies import (
    get_current_monitoring_user,
    get_current_user,
    require_roles,
)
from .models import (
    Attendance,
    Batch,
    BatchInvite,
    BatchStudent,
    BatchTrainer,
    Institution,
    Session as SessionModel,
    User,
)
from .schemas import (
    AttendanceListResponse,
    AttendanceMarkRequest,
    BatchCreate,
    BatchInviteCreate,
    BatchJoinRequest,
    BatchSummaryResponse,
    ErrorEnvelope,
    InstitutionCreate,
    InstitutionSummaryResponse,
    LoginRequest,
    MessageResponse,
    MonitoringTokenRequest,
    ProgrammeSummaryResponse,
    SessionAttendanceItem,
    SessionCreate,
    SignupRequest,
    TokenResponse,
)

load_dotenv()

MONITORING_API_KEY = os.getenv("MONITORING_API_KEY", "monitoring-dev-key")
BASE_DIR = Path(__file__).resolve().parent
IST = timezone(timedelta(hours=5, minutes=30))
AUTO_SEED = os.getenv("AUTO_SEED", "true").lower() in ("true", "1")


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    if AUTO_SEED:
        try:
            from .seed import run_seed
            run_seed()
        except Exception as e:
            print(f"Auto-seed status: {e}")
    yield


app = FastAPI(
    title="SkillBridge Attendance API",
    version="1.0.0",
    docs_url="/docs",
    redoc_url=None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(HTTPException)
async def custom_http_exception_handler(request: Request, exc: HTTPException):
    code_map = {
        400: "BAD_REQUEST",
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        405: "METHOD_NOT_ALLOWED",
        409: "CONFLICT",
        410: "GONE",
        422: "VALIDATION_ERROR",
        500: "INTERNAL_SERVER_ERROR",
    }
    code = code_map.get(exc.status_code, f"HTTP_{exc.status_code}")
    message = exc.detail if isinstance(exc.detail, str) else "Request error"
    details = exc.detail if not isinstance(exc.detail, str) else None
    headers = getattr(exc, "headers", None)
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": code, "message": message, "details": details}},
        headers=headers,
    )


@app.exception_handler(405)
async def custom_405_handler(request: Request, exc):
    return JSONResponse(
        status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
        content={
            "error": {
                "code": "METHOD_NOT_ALLOWED",
                "message": f"Method {request.method} not allowed",
                "details": f"The {request.method} method is not allowed for {request.url.path}",
            }
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "Invalid request parameters",
                "details": exc.errors(),
            }
        },
    )


@app.exception_handler(IntegrityError)
async def integrity_error_handler(request: Request, exc: IntegrityError):
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={
            "error": {
                "code": "RESOURCE_CONFLICT",
                "message": "Database integrity constraint violated",
                "details": "A record with matching unique constraints already exists or an invalid reference was provided",
            }
        },
    )


@app.exception_handler(SQLAlchemyError)
async def generic_sqlalchemy_error_handler(request: Request, exc: SQLAlchemyError):
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "error": {
                "code": "DATABASE_ERROR",
                "message": "An unexpected database error occurred",
                "details": None,
            }
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "error": {
                "code": "INTERNAL_SERVER_ERROR",
                "message": "An unexpected server error occurred",
                "details": None,
            }
        },
    )


@app.get("/")
def root() -> FileResponse:
    return FileResponse(BASE_DIR / "frontend" / "application.html")


@app.get("/application")
def actual_application() -> FileResponse:
    return FileResponse(BASE_DIR / "frontend" / "application.html")


@app.get("/app")
def frontend_app() -> FileResponse:
    return FileResponse(BASE_DIR / "frontend" / "application.html")


@app.get("/api-tester")
def api_tester() -> FileResponse:
    return FileResponse(BASE_DIR / "frontend" / "index.html")


@app.get("/role/{role_name}")
def role_frontend(role_name: str) -> FileResponse:
    if role_name in ["student", "trainer", "institution", "programme_manager", "monitoring_officer"]:
        return FileResponse(BASE_DIR / "frontend" / "application.html")
    raise HTTPException(status_code=404, detail="Role not found")


@app.get("/time")
def get_current_ist_time():
    now = datetime.now(IST)
    return {
        "ist_time": now.strftime("%H:%M:%S"),
        "ist_date": str(now.date()),
        "iso": now.isoformat(),
        "timezone": "Asia/Kolkata (IST, UTC+05:30)",
    }


@app.post("/auth/signup", response_model=TokenResponse)
def signup(payload: SignupRequest, db: Session = Depends(get_db)):
    allowed_roles = {"student", "trainer", "institution", "programme_manager", "monitoring_officer"}
    if payload.role not in allowed_roles:
        raise HTTPException(status_code=422, detail="Invalid role specified")

    existing = db.query(User).filter(User.email == payload.email.lower()).first()
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    if payload.role in {"student", "trainer", "institution"} and not payload.institution_id:
        raise HTTPException(status_code=422, detail="institution_id is required for student, trainer, and institution roles")

    if payload.institution_id:
        institution = db.query(Institution).filter(Institution.id == payload.institution_id).first()
        if not institution:
            raise HTTPException(status_code=404, detail="Referenced institution does not exist")

    user = User(
        name=payload.name,
        email=payload.email.lower(),
        hashed_password=hash_password(payload.password),
        role=payload.role,
        institution_id=payload.institution_id,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    token = create_access_token(user_id=user.id, role=user.role)
    return TokenResponse(access_token=token)


@app.post("/auth/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == payload.email.lower()).first()
    if not user or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    token = create_access_token(user_id=user.id, role=user.role)
    return TokenResponse(access_token=token)


@app.post("/auth/monitoring-token", response_model=TokenResponse)
def create_monitoring_readonly_token(
    payload: MonitoringTokenRequest,
    current_user: User = Depends(require_roles("monitoring_officer")),
):
    if not secrets.compare_digest(payload.key, MONITORING_API_KEY):
        raise HTTPException(status_code=401, detail="Invalid monitoring secret key")

    token = create_monitoring_token(user_id=current_user.id, role=current_user.role)
    return TokenResponse(access_token=token)


@app.post("/institutions", response_model=MessageResponse)
def create_institution(
    payload: InstitutionCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("programme_manager")),
):
    existing = db.query(Institution).filter(Institution.name == payload.name).first()
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Institution name already exists")

    institution = Institution(name=payload.name)
    db.add(institution)
    db.commit()
    db.refresh(institution)
    return MessageResponse(message=f"Institution created with id {institution.id}")


@app.post("/batches", response_model=MessageResponse)
def create_batch(
    payload: BatchCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("trainer", "institution")),
):
    institution_id = payload.institution_id
    if current_user.role in {"trainer", "institution"}:
        institution_id = current_user.institution_id

    if not institution_id:
        raise HTTPException(status_code=422, detail="institution_id is required")

    institution = db.query(Institution).filter(Institution.id == institution_id).first()
    if not institution:
        raise HTTPException(status_code=404, detail="Institution not found")

    batch = Batch(name=payload.name, institution_id=institution_id)
    db.add(batch)
    db.flush()

    if current_user.role == "trainer":
        db.add(BatchTrainer(batch_id=batch.id, trainer_id=current_user.id))

    db.commit()
    return MessageResponse(message=f"Batch created with id {batch.id}")


@app.post("/batches/{batch_id}/invite", response_model=MessageResponse)
def generate_invite(
    batch_id: int,
    payload: BatchInviteCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("trainer")),
):
    batch = db.query(Batch).filter(Batch.id == batch_id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    trainer_link = (
        db.query(BatchTrainer)
        .filter(BatchTrainer.batch_id == batch_id, BatchTrainer.trainer_id == current_user.id)
        .first()
    )
    if not trainer_link:
        raise HTTPException(status_code=403, detail="Trainer is not assigned to this batch")

    invite = BatchInvite(
        batch_id=batch_id,
        token=secrets.token_urlsafe(24),
        created_by=current_user.id,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=payload.expires_in_hours),
        used=False,
    )
    db.add(invite)
    db.commit()
    return MessageResponse(message=f"Invite token: {invite.token}")


@app.post("/batches/join", response_model=MessageResponse)
def join_batch(
    payload: BatchJoinRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("student")),
):
    invite = db.query(BatchInvite).filter(BatchInvite.token == payload.token).first()
    if not invite:
        raise HTTPException(status_code=404, detail="Invite token not found")
    if invite.used:
        raise HTTPException(status_code=400, detail="Invite token has already been used")

    now_utc = datetime.now(timezone.utc)
    invite_exp = invite.expires_at
    if invite_exp.tzinfo is None:
        invite_exp = invite_exp.replace(tzinfo=timezone.utc)

    if invite_exp < now_utc:
        raise HTTPException(status_code=400, detail="Invite token has expired")

    exists = (
        db.query(BatchStudent)
        .filter(BatchStudent.batch_id == invite.batch_id, BatchStudent.student_id == current_user.id)
        .first()
    )
    if exists:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Student has already joined this batch")

    db.add(BatchStudent(batch_id=invite.batch_id, student_id=current_user.id))
    invite.used = True
    db.commit()
    return MessageResponse(message="Joined batch successfully")


@app.post("/sessions", response_model=MessageResponse)
def create_session(
    payload: SessionCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("trainer")),
):
    batch = db.query(Batch).filter(Batch.id == payload.batch_id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    trainer_link = (
        db.query(BatchTrainer)
        .filter(BatchTrainer.batch_id == payload.batch_id, BatchTrainer.trainer_id == current_user.id)
        .first()
    )
    if not trainer_link:
        raise HTTPException(status_code=403, detail="Trainer is not assigned to this batch")

    if payload.end_time <= payload.start_time:
        raise HTTPException(status_code=422, detail="end_time must be later than start_time")

    session = SessionModel(
        batch_id=payload.batch_id,
        trainer_id=current_user.id,
        title=payload.title,
        date=payload.date,
        start_time=payload.start_time,
        end_time=payload.end_time,
    )
    db.add(session)
    db.commit()
    return MessageResponse(message=f"Session created with id {session.id}")


@app.post("/attendance/mark", response_model=MessageResponse)
def mark_attendance(
    payload: AttendanceMarkRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("student")),
):
    if payload.status not in {"present", "absent", "late"}:
        raise HTTPException(status_code=422, detail="Invalid attendance status")

    session = db.query(SessionModel).filter(SessionModel.id == payload.session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    enrollment = (
        db.query(BatchStudent)
        .filter(BatchStudent.batch_id == session.batch_id, BatchStudent.student_id == current_user.id)
        .first()
    )
    if not enrollment:
        raise HTTPException(
            status_code=403,
            detail="Student is not enrolled in this session's batch",
        )

    now = datetime.now(IST)
    current_date = now.date()
    current_time = now.time().replace(tzinfo=None)

    is_active = (
        session.date == current_date
        and session.start_time <= current_time <= session.end_time
    )
    if not is_active:
        raise HTTPException(
            status_code=403,
            detail=f"Session is not currently active. Active window: {session.date} {session.start_time} - {session.end_time} IST",
        )

    existing = (
        db.query(Attendance)
        .filter(Attendance.session_id == session.id, Attendance.student_id == current_user.id)
        .first()
    )
    if existing:
        existing.status = payload.status
        existing.marked_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.commit()
        return MessageResponse(message=f"Attendance updated to {payload.status}")

    attendance_record = Attendance(
        session_id=session.id,
        student_id=current_user.id,
        status=payload.status,
    )
    db.add(attendance_record)
    db.commit()
    return MessageResponse(message="Attendance marked")


@app.get("/sessions/{session_id}/attendance", response_model=AttendanceListResponse)
def get_session_attendance(
    session_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("trainer")),
):
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.trainer_id != current_user.id:
        raise HTTPException(status_code=403, detail="Trainer cannot view attendance for sessions assigned to other trainers")

    rows = (
        db.query(Attendance, User)
        .join(User, User.id == Attendance.student_id)
        .filter(Attendance.session_id == session_id)
        .all()
    )
    records = [
        SessionAttendanceItem(
            student_id=user.id,
            student_name=user.name,
            student_email=user.email,
            status=attendance.status,
            marked_at=attendance.marked_at,
        )
        for attendance, user in rows
    ]
    return AttendanceListResponse(session_id=session_id, records=records)


@app.get("/batches/{batch_id}/summary", response_model=BatchSummaryResponse)
def batch_summary(
    batch_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("institution")),
):
    batch = db.query(Batch).filter(Batch.id == batch_id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    if batch.institution_id != current_user.institution_id:
        raise HTTPException(status_code=403, detail="Not allowed to view batches belonging to another institution")

    total_sessions = db.query(SessionModel).filter(SessionModel.batch_id == batch_id).count()

    status_counts = (
        db.query(Attendance.status, func.count(Attendance.id))
        .join(SessionModel, SessionModel.id == Attendance.session_id)
        .filter(SessionModel.batch_id == batch_id)
        .group_by(Attendance.status)
        .all()
    )
    counts = {status_name: count for status_name, count in status_counts}

    return BatchSummaryResponse(
        batch_id=batch.id,
        batch_name=batch.name,
        total_sessions=total_sessions,
        present=counts.get("present", 0),
        absent=counts.get("absent", 0),
        late=counts.get("late", 0),
    )


@app.get("/institutions/{institution_id}/summary", response_model=InstitutionSummaryResponse)
def institution_summary(
    institution_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("programme_manager")),
):
    institution = db.query(Institution).filter(Institution.id == institution_id).first()
    if not institution:
        raise HTTPException(status_code=404, detail="Institution not found")

    batch_ids_query = db.query(Batch.id).filter(Batch.institution_id == institution_id)
    batch_ids = [row[0] for row in batch_ids_query.all()]

    total_batches = len(batch_ids)
    total_sessions = (
        db.query(SessionModel).filter(SessionModel.batch_id.in_(batch_ids)).count() if batch_ids else 0
    )
    total_students = (
        db.query(func.count(func.distinct(BatchStudent.student_id)))
        .filter(BatchStudent.batch_id.in_(batch_ids))
        .scalar()
        if batch_ids
        else 0
    )

    status_counts = (
        db.query(Attendance.status, func.count(Attendance.id))
        .join(SessionModel, SessionModel.id == Attendance.session_id)
        .filter(SessionModel.batch_id.in_(batch_ids))
        .group_by(Attendance.status)
        .all()
        if batch_ids
        else []
    )
    counts = {status_name: count for status_name, count in status_counts}

    return InstitutionSummaryResponse(
        institution_id=institution.id,
        institution_name=institution.name,
        total_batches=total_batches,
        total_sessions=total_sessions,
        total_students=total_students or 0,
        present=counts.get("present", 0),
        absent=counts.get("absent", 0),
        late=counts.get("late", 0),
    )


@app.get("/programme/summary", response_model=ProgrammeSummaryResponse)
def programme_summary(
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("programme_manager")),
):
    total_institutions = db.query(Institution).count()
    total_batches = db.query(Batch).count()
    total_sessions = db.query(SessionModel).count()
    total_students = db.query(User).filter(User.role == "student").count()

    status_counts = (
        db.query(Attendance.status, func.count(Attendance.id))
        .group_by(Attendance.status)
        .all()
    )
    counts = {status_name: count for status_name, count in status_counts}

    return ProgrammeSummaryResponse(
        total_institutions=total_institutions,
        total_batches=total_batches,
        total_sessions=total_sessions,
        total_students=total_students,
        present=counts.get("present", 0),
        absent=counts.get("absent", 0),
        late=counts.get("late", 0),
    )


@app.get("/monitoring/attendance")
def monitoring_attendance(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_monitoring_user),
):
    rows = (
        db.query(Attendance, SessionModel, User)
        .join(SessionModel, SessionModel.id == Attendance.session_id)
        .join(User, User.id == Attendance.student_id)
        .order_by(Attendance.marked_at.desc())
        .limit(200)
        .all()
    )

    records = [
        {
            "attendance_id": attendance.id,
            "session_id": session.id,
            "session_title": session.title,
            "student_id": student.id,
            "student_name": student.name,
            "status": attendance.status,
            "marked_at": attendance.marked_at.isoformat(),
        }
        for attendance, session, student in rows
    ]
    return {"count": len(records), "records": records}


@app.get("/health")
def health():
    return {"status": "ok"}
