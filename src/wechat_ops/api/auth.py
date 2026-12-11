import hmac
from dataclasses import dataclass

from fastapi import HTTPException, Request, status


@dataclass(frozen=True, slots=True)
class ReviewerIdentity:
    identity: str


def _authentication_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="认证失败",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_reviewer(request: Request) -> ReviewerIdentity:
    settings = request.app.state.settings
    authorization = request.headers.get("Authorization")
    if not authorization:
        raise _authentication_error()
    scheme, separator, token = authorization.partition(" ")
    if (
        not separator
        or scheme.lower() != "bearer"
        or not token
        or " " in token
    ):
        raise _authentication_error()
    expected = settings.reviewer_api_token.get_secret_value()
    if not hmac.compare_digest(token, expected):
        raise _authentication_error()
    return ReviewerIdentity(identity=settings.reviewer_identity)
