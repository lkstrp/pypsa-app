"""Authentication routes: setup, register, login, logout, me, password change."""

from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    Request,
    Response,
)
from sqlalchemy.orm import Session

from pypsa_app.backend.api.cookies import (
    attach_session_cookie,
    clear_session_cookie,
    request_sign_in_secret,
)
from pypsa_app.backend.api.deps import get_current_user_optional, get_db
from pypsa_app.backend.api.ratelimit import password_attempts, rate_limit_login
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    PasswordChangeRequest,
    RedeemResetRequest,
    RegisterRequest,
    RegisterResponse,
    SetupRequest,
    UserResponse,
    VerifyRequest,
    VerifyResponse,
)
from pypsa_app.backend.services.accounts import auth as auth_service
from pypsa_app.backend.services.accounts import password_reset
from pypsa_app.backend.services.accounts.password_attempts import PasswordAttempts
from pypsa_app.backend.services.accounts.users import user_response

router = APIRouter()


@router.post(
    "/setup",
    status_code=201,
    dependencies=[Depends(rate_limit_login)],
)
def setup(
    body: SetupRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    """Create the first admin while no login-capable user exists. 409 afterwards.

    The password-less system row from local mode does not count, so a reused
    database still reaches setup.
    """
    signed_in = auth_service.setup(db, body)
    attach_session_cookie(response, signed_in.secret)
    return user_response(signed_in.user)


@router.post(
    "/register",
    status_code=201,
    dependencies=[Depends(rate_limit_login)],
)
def register(
    body: RegisterRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> RegisterResponse:
    """Register an account, or email a verification link if required."""
    result = auth_service.register(db, body)

    response.status_code = result.status_code
    return result.response


@router.post("/verify", dependencies=[Depends(rate_limit_login)])
def verify(
    body: VerifyRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> VerifyResponse:
    """Confirm a pending signup and sign in, unless the account awaits approval."""
    auth_service.require_registration_enabled()
    result = auth_service.confirm_signup(db, body.token, body.password)
    if result.secret is not None:
        attach_session_cookie(response, result.secret)

    return result.response


@router.post(
    "/forgot-password", status_code=204, dependencies=[Depends(rate_limit_login)]
)
def forgot_password(
    body: ForgotPasswordRequest, db: Annotated[Session, Depends(get_db)]
) -> None:
    """Email a link to set a new password, if the address may have one.

    204 whether or not it does. 503 on a server that cannot send email.
    """
    password_reset.request_password_reset(db, body.email)


@router.post(
    "/reset-password", status_code=204, dependencies=[Depends(rate_limit_login)]
)
def reset_password(
    body: RedeemResetRequest, db: Annotated[Session, Depends(get_db)]
) -> None:
    """Set a new password with the emailed token and end every sign-in.

    Signs nobody in. 422 on a link that is used, expired or unknown.
    """
    password_reset.redeem_password_reset(db, body.token, body.password)


@router.post("/login", dependencies=[Depends(rate_limit_login)])
def login(
    body: LoginRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    attempts: Annotated[PasswordAttempts, Depends(password_attempts)],
) -> UserResponse:
    """Sign in by username or email.

    401 on bad creds, 403 for a pending user, 429 after too many wrong passwords.
    """
    signed_in = auth_service.login(db, body, attempts)
    attach_session_cookie(response, signed_in.secret)
    return user_response(signed_in.user)


@router.post("/logout", status_code=204)
def logout(request: Request, db: Annotated[Session, Depends(get_db)]) -> Response:
    """End the sign-in and clear the cookie. 204 either way."""
    auth_service.sign_out(db, request_sign_in_secret(request))

    response = Response(status_code=204)
    clear_session_cookie(response)
    return response


@router.get("/me")
def me(
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> UserResponse:
    """Return the signed-in user, 401 when signed out, 403 for an inactive account."""
    return user_response(auth_service.require_active(user))


@router.put("/password", status_code=204)
def change_password(
    body: PasswordChangeRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User | None, Depends(get_current_user_optional)],
    attempts: Annotated[PasswordAttempts, Depends(password_attempts)],
) -> Response:
    """Change the signed-in user's password and end every other sign-in.

    The caller's browser gets a new cookie, its old one stops working. 403 on a
    wrong current password, 429 after too many of them.
    """
    signed_in = auth_service.require_active(user)

    secret = auth_service.change_password(
        db,
        signed_in,
        body.current_password,
        body.new_password,
        attempts=attempts,
    )

    return attach_session_cookie(Response(status_code=204), secret)
