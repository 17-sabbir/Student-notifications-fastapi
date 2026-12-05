import logging
from typing import Optional
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.jwt import get_current_user
from app.core.timezone import to_bd_isoformat
from app.db.session import get_db
from app.models.user import User
from app.schemas.notification import (
    AdminNotificationDetail,
    AdminNotificationSummary,
    AdminNotificationUser,
    NotificationCreate,
    NotificationResponse,
)
from app.schemas.user import (
    AdminCreateResponse,
    AdminCreateSchema,
    RoleUpdateResponse,
    UserSearchResponse,
    UserStatusUpdateSchema,
)
from app.services.firebase_auth import FirebaseAuthService
from app.services.notification import NotificationService

logger = logging.getLogger(__name__)
router = APIRouter()


async def require_admin(current_user: User = Depends(get_current_user)):
    if current_user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return current_user


@router.post("/notifications", response_model=NotificationResponse, status_code=status.HTTP_201_CREATED)
async def create_notification(
    data: NotificationCreate,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    logger.info(
        "Admin %s creating notification title=%r is_global=%s",
        current_user.id,
        data.title,
        data.is_global,
    )
    notification = await NotificationService.create_notification(
        db,
        data.title,
        data.body,
        current_user.id,
        data.is_global,
        send_immediately=False,
    )
    background_tasks.add_task(
        NotificationService.send_initial_notification_by_id,
        str(notification.id),
    )
    return NotificationResponse(
        id=str(notification.id),
        title=notification.title,
        body=notification.body,
        is_global=notification.is_global,
        created_at=to_bd_isoformat(notification.created_at),
    )


@router.get("/users", response_model=list[UserSearchResponse])
async def list_users(
    search: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    query = select(User).order_by(User.role.asc(), User.email.asc()).limit(limit).offset(offset)
    if search:
        query = query.where(User.email.ilike(f"%{search.strip()}%"))
    result = await db.execute(query)
    users = result.scalars().all()
    return [
        UserSearchResponse(
            id=str(u.id),
            email=u.email,
            role=u.role,
            is_verified=u.is_verified,
            is_active=u.is_active,
        )
        for u in users
    ]


@router.patch("/users/{user_id}/status", response_model=RoleUpdateResponse)
async def update_user_status(
    user_id: str,
    data: UserStatusUpdateSchema,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    if user_id == current_user.id and not data.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot deactivate your own account",
        )

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    user.is_active = data.is_active
    await db.commit()
    await db.refresh(user)
    logger.info("Admin %s set user_id=%s is_active=%s", current_user.id, user.id, user.is_active)
    return RoleUpdateResponse(id=str(user.id), email=user.email, role=user.role)


@router.post("/users", response_model=AdminCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_admin(
    data: AdminCreateSchema,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    logger.info("Admin %s creating pending admin email=%s", current_user.id, data.email)
    try:
        user = await FirebaseAuthService.create_pending_admin(db, data.email, data.password)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    return AdminCreateResponse(
        id=str(user.id),
        email=user.email,
        role=user.role,
        is_verified=user.is_verified,
        message="Admin created successfully. The admin must be verified before logging in.",
    )


@router.get("/pending-admins", response_model=list[UserSearchResponse])
async def list_pending_admins(
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(User).where(User.role == "admin", User.is_verified.is_(False))
    )
    pending_admins = result.scalars().all()
    return [
        UserSearchResponse(
            id=str(u.id),
            email=u.email,
            role=u.role,
            is_verified=u.is_verified,
            is_active=u.is_active,
        )
        for u in pending_admins
    ]


@router.patch("/admins/{user_id}/verify", response_model=RoleUpdateResponse)
async def verify_admin(
    user_id: str,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="User is not an admin")

    user.is_verified = True
    await db.commit()
    await db.refresh(user)
    await FirebaseAuthService.mark_firebase_email_verified(user.email)
    logger.info("Admin %s verified admin user_id=%s", current_user.id, user.id)
    return RoleUpdateResponse(id=str(user.id), email=user.email, role=user.role)


@router.get("/notifications", response_model=list[AdminNotificationSummary])
async def list_all_notifications(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    notifications = await NotificationService.list_notifications_with_stats(db, limit, offset)
    return [AdminNotificationSummary(**n) for n in notifications]


@router.get("/notifications/{notification_id}", response_model=AdminNotificationDetail)
async def get_notification_detail(
    notification_id: str,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    notification = await NotificationService.get_notification_with_stats(db, notification_id)
    if not notification:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    return AdminNotificationDetail(**notification)


@router.delete("/notifications/{notification_id}")
async def delete_notification(
    notification_id: str,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    deleted = await NotificationService.delete_notification(db, notification_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    logger.info("Admin %s deleted notification id=%s", current_user.id, notification_id)
    return {"message": "Notification deleted"}


@router.get("/notifications/{notification_id}/users", response_model=list[AdminNotificationUser])
async def get_notification_recipients(
    notification_id: str,
    status_filter: Optional[str] = Query(None, pattern="^(read|unread|all)$", alias="status"),
    search: Optional[str] = Query(None, min_length=1, max_length=255),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    exists = await NotificationService.get_notification_with_stats(db, notification_id)
    if not exists:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    recipients = await NotificationService.get_notification_recipients(
        db,
        notification_id,
        status=status_filter,
        search=search,
        limit=limit,
        offset=offset,
    )
    return [AdminNotificationUser(**r) for r in recipients]
