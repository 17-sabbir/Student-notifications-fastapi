import logging
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.jwt import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.notification import NotificationResponse
from app.services.notification import NotificationService

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/", response_model=list[NotificationResponse])
async def get_notifications(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    notifications = await NotificationService.get_user_notifications(db, current_user.id)
    logger.debug("Returning %d notifications for user_id=%s", len(notifications), current_user.id)
    return notifications


@router.patch("/read-all")
async def mark_all_as_read(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    updated_count = await NotificationService.mark_all_as_read(db, current_user.id)
    logger.info("Marked %d notifications as read for user_id=%s", updated_count, current_user.id)
    return {"message": "All notifications marked as read", "updated_count": updated_count}


@router.patch("/{notification_id}/read")
async def mark_as_read(
    notification_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    read = await NotificationService.mark_as_read(db, notification_id, current_user.id)
    if not read:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    return {"message": "Marked as read"}
