from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import User

# Local single-user instance: no login required. The pipeline/scripts user
# (pipeline@example.com) is preferred so the UI and the pipeline share the
# same organization; otherwise the oldest user is used.
LOCAL_USER_EMAIL = "pipeline@example.com"


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.headers.get("authorization", "")
    if token.lower().startswith("bearer "):
        token = token[7:]
    elif request.cookies.get("auth"):
        token = request.cookies.get("auth", "")
    if token:
        import jwt as pyjwt

        from app.core.config import settings

        try:
            payload = pyjwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
            user = db.get(User, payload.get("sub"))
            if user:
                return user
        except pyjwt.PyJWTError:
            pass
    user = db.query(User).filter(User.email == LOCAL_USER_EMAIL).first()
    if not user:
        user = db.query(User).order_by(User.createdAt).first()
    if not user:
        raise HTTPException(500, "No user in database - register once first")
    return user
