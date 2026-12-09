"""Authentication and workspace profile endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from backend.app.config import BackendSettings
from backend.app.dependencies import (
    get_current_user,
    get_platform_repo,
    get_settings_dep,
)
from backend.app.repositories.platform_repo import PlatformRepository, UserRecord
from backend.app.schemas.auth import (
    AuthResponse,
    LoginRequest,
    RegisterRequest,
    UserResponse,
)
from backend.app.services.auth_service import (
    create_access_token,
    hash_password,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _to_user_response(user: UserRecord) -> UserResponse:
    return UserResponse(
        user_id=user.user_id,
        email=user.email,
        full_name=user.full_name,
        workspace_id=user.workspace_id,
        workspace_name=user.workspace_name,
        created_at=user.created_at,
    )


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    settings: BackendSettings = Depends(get_settings_dep),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> AuthResponse:
    try:
        user = repo.create_user_and_workspace(
            email=payload.email,
            password_hash=hash_password(payload.password),
            full_name=payload.full_name,
            workspace_name=payload.workspace_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    token = create_access_token(user.user_id, user.workspace_id, user.email, settings)
    repo.record_audit_log(
        user.workspace_id, user.user_id, "user.registered", "user", str(user.user_id)
    )
    return AuthResponse(access_token=token, user=_to_user_response(user))


@router.post("/login", response_model=AuthResponse)
def login(
    payload: LoginRequest,
    settings: BackendSettings = Depends(get_settings_dep),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> AuthResponse:
    user = repo.get_user_by_email(payload.email)
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    token = create_access_token(user.user_id, user.workspace_id, user.email, settings)
    repo.record_audit_log(
        user.workspace_id, user.user_id, "user.logged_in", "user", str(user.user_id)
    )
    return AuthResponse(access_token=token, user=_to_user_response(user))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(_current_user: UserRecord = Depends(get_current_user)) -> None:
    # Stateless JWT logout; client discards token. Token revocation list can be added in Phase 2B.
    return None


@router.get("/me", response_model=UserResponse)
def me(current_user: UserRecord = Depends(get_current_user)) -> UserResponse:
    return _to_user_response(current_user)
