import hmac
import os
import time
from datetime import datetime
from typing import Literal

from fastapi import Depends, FastAPI, File, HTTPException, Query, Security, UploadFile
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from analyzer import MODEL, analyze_text
from db import get_db
from error_events import extract_error_events
from models import Analysis, ErrorEvent

# Cap input so one request can't trigger dozens of Gemini calls
MAX_LOG_CHARS = int(os.getenv("MAX_LOG_CHARS", "100000"))

app = FastAPI(title="AI Log Debugger", version="0.3.0")

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(provided: str | None = Security(api_key_header)) -> None:
    """Reusable dependency: reject the request unless X-API-Key matches API_KEY."""
    expected = os.getenv("API_KEY")
    if not expected:
        # Fail closed: never run unprotected if the server is misconfigured
        raise HTTPException(status_code=500, detail="Server API key not configured")
    if not provided or not hmac.compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


class AnalyzeRequest(BaseModel):
    log_text: str


class AnalyzeResponse(BaseModel):
    id: int
    model: str
    input_chars: int
    summary: str


def run_analysis(text: str, filename: str | None, db: Session) -> AnalyzeResponse:
    # Rejected requests (400/413) are not analyses, so nothing is saved for them.
    if not text.strip():
        raise HTTPException(status_code=400, detail="Log is empty")
    if len(text) > MAX_LOG_CHARS:
        raise HTTPException(
            status_code=413,
            detail=f"Log too large: {len(text)} chars (max {MAX_LOG_CHARS})",
        )

    started = time.perf_counter()

    # Extraction comes straight from the log, so it works even if Gemini fails.
    events = extract_error_events(text)

    summary = None
    gemini_error = None
    try:
        summary = analyze_text(text)
    except RuntimeError as e:
        gemini_error = str(e)

    latency_ms = int((time.perf_counter() - started) * 1000)

    analysis = Analysis(
        filename=filename,
        model=MODEL,
        input_chars=len(text),
        status="failed" if gemini_error else "success",
        latency_ms=latency_ms,
        summary=summary,  # None (NULL) when Gemini failed
        # Attaching events through the relationship: SQLAlchemy saves the analysis
        # first, then fills in each event's analysis_id.
        error_events=[
            ErrorEvent(
                severity=e.severity,
                category=e.category,
                message=e.message,
                repeat_count=e.repeat_count,
            )
            for e in events
        ],
    )
    db.add(analysis)
    db.commit()  # one transaction: the analysis and all its events, or nothing

    if gemini_error:
        # The attempt is recorded, but the caller still gets the error.
        raise HTTPException(status_code=502, detail=gemini_error)

    return AnalyzeResponse(
        id=analysis.id, model=MODEL, input_chars=len(text), summary=summary
    )


@app.get("/health")
def health():
    return {"status": "ok"}


# Plain `def` (not async): the Gemini call blocks, so FastAPI runs it in a thread
@app.post("/analyze", response_model=AnalyzeResponse, dependencies=[Depends(require_api_key)])
def analyze_json(body: AnalyzeRequest, db: Session = Depends(get_db)):
    return run_analysis(body.log_text, None, db)


@app.post("/analyze/file", response_model=AnalyzeResponse, dependencies=[Depends(require_api_key)])
def analyze_file(file: UploadFile = File(...), db: Session = Depends(get_db)):
    # Read only slightly past the cap (UTF-8 is up to 4 bytes per char)
    data = file.file.read(MAX_LOG_CHARS * 4 + 1)
    text = data.decode("utf-8", errors="replace")
    filename = file.filename[:255] if file.filename else None
    return run_analysis(text, filename, db)


# ---------- Reading past analyses ----------
# from_attributes=True lets these models be filled straight from database objects.


class ErrorEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    severity: str | None
    category: str
    message: str
    repeat_count: int


class AnalysisItem(BaseModel):
    """One row in a list: everything except the long summary and the events."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    filename: str | None
    model: str
    input_chars: int
    status: str
    latency_ms: int | None


class AnalysisDetail(AnalysisItem):
    """One analysis in full: the list fields plus the summary and its events."""

    summary: str | None
    error_events: list[ErrorEventOut]


class AnalysisList(BaseModel):
    total: int  # rows matching the filters across ALL pages
    limit: int
    offset: int
    items: list[AnalysisItem]


@app.get("/analyses", response_model=AnalysisList, dependencies=[Depends(require_api_key)])
def list_analyses(
    status: Literal["success", "failed"] | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    if created_after and created_before and created_after >= created_before:
        raise HTTPException(
            status_code=400, detail="created_after must be earlier than created_before"
        )

    # Collect only the filters the caller actually used.
    conditions = []
    if status:
        conditions.append(Analysis.status == status)
    if created_after:
        conditions.append(Analysis.created_at >= created_after)
    if created_before:
        conditions.append(Analysis.created_at < created_before)

    # The same filters go into both queries: the count and the page of rows.
    count_query = select(func.count()).select_from(Analysis)
    page_query = select(Analysis)
    for condition in conditions:
        count_query = count_query.where(condition)
        page_query = page_query.where(condition)

    total = db.scalar(count_query)
    # id is a tiebreaker so rows with equal timestamps keep a stable order across pages.
    rows = db.scalars(
        page_query.order_by(Analysis.created_at.desc(), Analysis.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return {"total": total, "limit": limit, "offset": offset, "items": rows}


@app.get(
    "/analyses/{analysis_id}",
    response_model=AnalysisDetail,
    dependencies=[Depends(require_api_key)],
)
def get_analysis(analysis_id: int, db: Session = Depends(get_db)):
    analysis = db.get(Analysis, analysis_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Analysis not found")

    detail = AnalysisDetail.model_validate(analysis)
    # Most frequent errors first; id keeps the order stable for ties.
    detail.error_events.sort(key=lambda e: (-e.repeat_count, e.id))
    return detail