from datetime import datetime, timedelta, timezone
import os

from dotenv import load_dotenv
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from sqlalchemy.orm import Session

from database import get_db
from models import User


_password_hash = PasswordHash.recommended()
_bearer_scheme = HTTPBearer(auto_error=False)
_JWT_ALGORITHM = "HS256"
_TOKEN_LIFETIME = timedelta(minutes=60)

load_dotenv()


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return _password_hash.verify(password, password_hash)


def create_access_token(user_id: str) -> str:
    secret = os.getenv("JWT_SECRET_KEY")
    if not secret:
        raise RuntimeError("JWT_SECRET_KEY must be configured.")
    expires_at = datetime.now(timezone.utc) + _TOKEN_LIFETIME
    return jwt.encode(
        {"sub": user_id, "exp": expires_at},
        secret,
        algorithm=_JWT_ALGORITHM,
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing access token.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise unauthorized

    secret = os.getenv("JWT_SECRET_KEY")
    if not secret:
        raise RuntimeError("JWT_SECRET_KEY must be configured.")
    try:
        payload = jwt.decode(
            credentials.credentials,
            secret,
            algorithms=[_JWT_ALGORITHM],
        )
    except jwt.InvalidTokenError:
        raise unauthorized from None

    user_id = payload.get("sub")
    if not isinstance(user_id, str):
        raise unauthorized
    user = db.get(User, user_id)
    if user is None:
        raise unauthorized
    return user
