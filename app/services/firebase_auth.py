import asyncio
import logging
import uuid
from firebase_admin import auth
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.firebase import ensure_firebase_initialized
from app.core.security import get_password_hash
from app.models.user import User

logger = logging.getLogger(__name__)


class FirebaseAuthService:
    @staticmethod
    async def verify_id_token(id_token: str) -> dict:
        if not ensure_firebase_initialized():
            raise ValueError("Firebase authentication is not configured on the server")
        try:
            decoded_token = await asyncio.to_thread(auth.verify_id_token, id_token)
            return decoded_token
        except Exception as e:
            raise ValueError(f"Invalid Firebase token: {e}")

    @staticmethod
    async def get_or_create_user(db: AsyncSession, firebase_user: dict) -> User:
        raw_email = firebase_user.get("email")
        if not raw_email or not isinstance(raw_email, str):
            raise ValueError("Firebase token missing email claim")
        email = raw_email.strip()
        firebase_verified = bool(firebase_user.get("email_verified", False))

        result = await db.execute(select(User).where(func.lower(User.email) == email.lower()))
        user = result.scalar_one_or_none()

        if not user:
            user = User(
                id=str(uuid.uuid4()),
                email=email,
                hashed_password=get_password_hash(uuid.uuid4().hex),
                is_verified=firebase_verified,
                is_active=True,
                role="user",
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)
        elif user.role != "admin" and firebase_verified and not user.is_verified:
            # Never overwrite admin verification status from Firebase's email_verified claim,
            # because admin approval is managed by existing admins in the database.
            user.is_verified = True
            await db.commit()
            await db.refresh(user)

        return user

    @staticmethod
    async def create_pending_admin(db: AsyncSession, email: str, password: str) -> User:
        if not ensure_firebase_initialized():
            raise ValueError("Firebase authentication is not configured on the server")

        normalized_email = email.strip()
        try:
            await asyncio.to_thread(
                auth.create_user,
                email=normalized_email,
                password=password,
                email_verified=False,
            )
        except (auth.EmailAlreadyExistsError, auth.UidAlreadyExistsError):
            raise ValueError("A user with this email already exists in Firebase")
        except Exception as e:
            raise ValueError(f"Failed to create Firebase user: {e}")

        result = await db.execute(
            select(User).where(func.lower(User.email) == normalized_email.lower())
        )
        existing_user = result.scalar_one_or_none()
        if existing_user:
            existing_user.role = "admin"
            existing_user.is_verified = False
            existing_user.is_active = True
            await db.commit()
            await db.refresh(existing_user)
            return existing_user

        user = User(
            id=str(uuid.uuid4()),
            email=normalized_email,
            hashed_password=get_password_hash(uuid.uuid4().hex),
            is_verified=False,
            is_active=True,
            role="admin",
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        return user

    @staticmethod
    async def mark_firebase_email_verified(email: str) -> None:
        """Best-effort sync of email_verified=True to Firebase Auth when verifying an admin."""
        if not ensure_firebase_initialized():
            return
        try:
            fb_user = await asyncio.to_thread(auth.get_user_by_email, email)
            if not fb_user.email_verified:
                await asyncio.to_thread(auth.update_user, fb_user.uid, email_verified=True)
        except Exception as e:
            logger.warning("Could not sync email_verified in Firebase for %s: %s", email, e)
