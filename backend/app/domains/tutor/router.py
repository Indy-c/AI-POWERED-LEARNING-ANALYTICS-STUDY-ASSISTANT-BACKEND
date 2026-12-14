from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.rate_limit import limiter
from app.domains.auth.dependencies import get_current_user
from app.domains.tutor import service
from app.domains.tutor.schemas import TutorHistory, TutorQuestion, TutorTurnRead
from app.domains.users.model import User

router = APIRouter(prefix="/documents/{document_id}/tutor", tags=["PDF Tutor"])


@router.get("", response_model=TutorHistory)
def read_tutor(
    document_id: int, response: Response, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    response.headers["Cache-Control"] = "no-store"
    return service.read_history(db, document_id, user.id)


@router.post("", response_model=TutorTurnRead, status_code=201)
@limiter.limit("20/hour")
def ask_tutor(
    request: Request, response: Response, document_id: int, body: TutorQuestion,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    response.headers["Cache-Control"] = "no-store"
    return service.ask(db, document_id, user.id, body.question)


@router.delete("", status_code=204)
def clear_tutor(document_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service.clear_history(db, document_id, user.id)
