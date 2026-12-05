from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.jwt import get_current_user
from app.core.rate_limit import limiter
from app.core.config import settings
from app.db.session import get_db
from app.models.user import User
from app.schemas.auth import UserResponse
from app.services.firebase_auth import FirebaseAuthService

router = APIRouter()


@router.post("/firebase", response_model=UserResponse)
@limiter.limit(settings.RATE_LIMIT_AUTH)
async def firebase_auth(request: Request, db: AsyncSession = Depends(get_db)):
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Firebase token")

    id_token = auth_header.split(" ", 1)[1].strip()
    if not id_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Firebase token")

    try:
        firebase_user = await FirebaseAuthService.verify_id_token(id_token)
        user = await FirebaseAuthService.get_or_create_user(db, firebase_user)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(e))

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your account has been deactivated. Please contact an admin.",
        )

    if not user.is_verified:
        detail = (
            "Your admin account is pending verification. Please contact an admin."
            if user.role == "admin"
            else "Please verify your email address before logging in."
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=detail,
        )

    return UserResponse(id=str(user.id), email=user.email, is_verified=user.is_verified, role=user.role)


@router.get("/me", response_model=UserResponse)
async def get_me(current_user: User = Depends(get_current_user)):
    return UserResponse(
        id=str(current_user.id),
        email=current_user.email,
        is_verified=current_user.is_verified,
        role=current_user.role,
    )
