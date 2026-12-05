import asyncio
import logging
from datetime import timedelta
from typing import Optional
from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.timezone import to_bd_isoformat, utc_now
from app.db.session import AsyncSessionLocal
from app.models.device_token import DeviceToken
from app.models.notification import Notification, NotificationRead
from app.models.user import User
from app.services.fcm import send_fcm_notification

logger = logging.getLogger(__name__)


class NotificationService:
    @staticmethod
    async def create_notification(
        db: AsyncSession,
        title: str,
        body: str,
        created_by_admin_id: str,
        is_global: bool = True,
        send_immediately: bool = True,
    ) -> Notification:
        clean_title = title.strip()
        clean_body = body.strip()
        logger.info(
            "Creating notification title=%r is_global=%s created_by=%s",
            clean_title,
            is_global,
            created_by_admin_id,
        )

        notification = Notification(
            title=clean_title,
            body=clean_body,
            created_by_admin_id=created_by_admin_id,
            is_global=is_global,
        )
        db.add(notification)
        await db.flush()

        result = await db.execute(
            select(User.id).where(User.is_active.is_(True), User.role != "admin")
        )
        user_ids = [row[0] for row in result.fetchall()]
        logger.info("Assigning notification id=%s to %d active students", notification.id, len(user_ids))

        # Stamp last_notified_at at creation so the re-notify scheduler does not
        # pick up a brand-new notification before its initial send window passes.
        now = utc_now()
        if user_ids:
            db.add_all(
                [
                    NotificationRead(
                        notification_id=notification.id,
                        user_id=uid,
                        last_notified_at=now,
                    )
                    for uid in user_ids
                ]
            )

        await db.commit()
        await db.refresh(notification)

        if send_immediately:
            await NotificationService.send_initial_notification(db, notification)

        return notification

    @staticmethod
    async def send_initial_notification_by_id(notification_id: str) -> None:
        async with AsyncSessionLocal() as db:
            try:
                result = await db.execute(
                    select(Notification).where(Notification.id == notification_id)
                )
                notification = result.scalar_one_or_none()
                if not notification:
                    logger.warning("Background send skipped: notification id=%s not found", notification_id)
                    return
                await NotificationService.send_initial_notification(db, notification)
            except Exception:
                logger.exception("Background initial FCM send failed for notification id=%s", notification_id)

    @staticmethod
    async def send_initial_notification(db: AsyncSession, notification: Notification):
        now = utc_now()
        result = await db.execute(
            select(NotificationRead, DeviceToken)
            .join(DeviceToken, DeviceToken.user_id == NotificationRead.user_id)
            .join(User, User.id == NotificationRead.user_id)
            .where(
                NotificationRead.notification_id == notification.id,
                NotificationRead.is_read.is_(False),
                User.is_active.is_(True),
                User.role != "admin",
            )
        )
        rows = result.fetchall()
        logger.info("Sending initial notification id=%s to %d device rows", notification.id, len(rows))

        eligible_rows = []
        sent_tokens = set()
        for read, device in rows:
            if device.fcm_token in sent_tokens:
                continue
            sent_tokens.add(device.fcm_token)
            eligible_rows.append((read, device))

        if not eligible_rows:
            return

        semaphore = asyncio.Semaphore(settings.FCM_SEND_CONCURRENCY)

        async def send_to_device(read, device):
            async with semaphore:
                success, invalid_token = await send_fcm_notification(
                    device.fcm_token,
                    notification.title,
                    notification.body,
                    str(notification.id),
                )
                return read, device, success, invalid_token

        results = await asyncio.gather(
            *(send_to_device(read, device) for read, device in eligible_rows),
            return_exceptions=True,
        )

        successful_sends = 0
        invalid_device_ids = []
        touched = False

        for res in results:
            if isinstance(res, Exception):
                logger.warning("Initial FCM send raised exception: %s", res)
                continue
            read, device, success, invalid_token = res
            if invalid_token:
                invalid_device_ids.append(device.id)
                touched = True
                continue
            read.last_notified_at = now
            touched = True
            if success:
                successful_sends += 1

        if invalid_device_ids:
            logger.info("Removing %d invalid device tokens", len(invalid_device_ids))
            await db.execute(delete(DeviceToken).where(DeviceToken.id.in_(invalid_device_ids)))

        if touched:
            await db.commit()

        logger.info("Initial send complete for id=%s: %d delivered", notification.id, successful_sends)

    @staticmethod
    async def get_user_notifications(db: AsyncSession, user_id: str) -> list[dict]:
        result = await db.execute(
            select(Notification, NotificationRead)
            .join(NotificationRead, Notification.id == NotificationRead.notification_id)
            .where(NotificationRead.user_id == user_id)
            .order_by(Notification.created_at.desc())
        )
        notifications = []
        for notification, read in result.fetchall():
            notifications.append({
                "id": str(notification.id),
                "title": notification.title,
                "body": notification.body,
                "is_global": notification.is_global,
                "created_at": to_bd_isoformat(notification.created_at),
                "is_read": read.is_read,
                "read_at": to_bd_isoformat(read.read_at),
                "last_notified_at": to_bd_isoformat(read.last_notified_at),
            })
        return notifications

    @staticmethod
    async def mark_as_read(db: AsyncSession, notification_id: str, user_id: str):
        result = await db.execute(
            select(NotificationRead).where(
                and_(
                    NotificationRead.notification_id == notification_id,
                    NotificationRead.user_id == user_id,
                )
            )
        )
        read = result.scalar_one_or_none()
        if not read:
            return None
        if not read.is_read:
            read.is_read = True
            read.read_at = utc_now()
            await db.commit()
        return read

    @staticmethod
    async def mark_all_as_read(db: AsyncSession, user_id: str) -> int:
        now = utc_now()
        result = await db.execute(
            update(NotificationRead)
            .where(
                and_(
                    NotificationRead.user_id == user_id,
                    NotificationRead.is_read.is_(False),
                )
            )
            .values(is_read=True, read_at=now)
        )
        await db.commit()
        return result.rowcount or 0

    @staticmethod
    async def delete_notification(db: AsyncSession, notification_id: str) -> bool:
        result = await db.execute(
            select(Notification).where(Notification.id == notification_id)
        )
        notification = result.scalar_one_or_none()
        if not notification:
            return False
        await db.delete(notification)
        await db.commit()
        return True

    @staticmethod
    async def list_notifications_with_stats(
        db: AsyncSession, limit: int, offset: int
    ) -> list[dict]:
        read_count_expr = func.coalesce(
            func.sum(case((NotificationRead.is_read.is_(True), 1), else_=0)), 0
        )
        result = await db.execute(
            select(
                Notification,
                func.count(NotificationRead.id).label("total"),
                read_count_expr.label("read_count"),
            )
            .outerjoin(NotificationRead, NotificationRead.notification_id == Notification.id)
            .group_by(Notification.id)
            .order_by(Notification.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = result.all()
        return [
            {
                "id": str(notification.id),
                "title": notification.title,
                "body": notification.body,
                "created_at": to_bd_isoformat(notification.created_at),
                "total_recipients": total,
                "read_count": read_count,
                "unread_count": total - read_count,
            }
            for notification, total, read_count in rows
        ]

    @staticmethod
    async def get_notification_with_stats(db: AsyncSession, notification_id: str) -> Optional[dict]:
        result = await db.execute(select(Notification).where(Notification.id == notification_id))
        notification = result.scalar_one_or_none()
        if not notification:
            return None

        read_count_expr = func.coalesce(
            func.sum(case((NotificationRead.is_read.is_(True), 1), else_=0)), 0
        )
        result = await db.execute(
            select(func.count(NotificationRead.id), read_count_expr).where(
                NotificationRead.notification_id == notification_id
            )
        )
        total, read_count = result.one()
        return {
            "id": str(notification.id),
            "title": notification.title,
            "body": notification.body,
            "created_at": to_bd_isoformat(notification.created_at),
            "total_recipients": total,
            "read_count": read_count,
            "unread_count": total - read_count,
        }

    @staticmethod
    async def get_notification_recipients(
        db: AsyncSession,
        notification_id: str,
        status: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict]:
        query = (
            select(NotificationRead, User)
            .join(User, User.id == NotificationRead.user_id)
            .where(NotificationRead.notification_id == notification_id)
        )
        if status == "read":
            query = query.where(NotificationRead.is_read.is_(True))
        elif status == "unread":
            query = query.where(NotificationRead.is_read.is_(False))
        if search:
            query = query.where(User.email.ilike(f"%{search}%"))
        query = (
            query.order_by(NotificationRead.read_at.desc().nulls_last(), User.email)
            .limit(limit)
            .offset(offset)
        )
        result = await db.execute(query)
        rows = result.fetchall()
        return [
            {
                "user_id": str(user.id),
                "email": user.email,
                "is_read": read.is_read,
                "read_at": to_bd_isoformat(read.read_at),
            }
            for read, user in rows
        ]

    @staticmethod
    async def send_re_notifications(db: AsyncSession):
        now = utc_now()
        cutoff = now - timedelta(minutes=settings.NOTIFICATION_RENOTIFY_INTERVAL_MINUTES)
        result = await db.execute(
            select(NotificationRead, Notification, DeviceToken)
            .join(Notification, Notification.id == NotificationRead.notification_id)
            .join(DeviceToken, DeviceToken.user_id == NotificationRead.user_id)
            .join(User, User.id == NotificationRead.user_id)
            .where(
                NotificationRead.is_read.is_(False),
                User.is_active.is_(True),
                User.role != "admin",
                or_(
                    NotificationRead.last_notified_at.is_(None),
                    NotificationRead.last_notified_at < cutoff,
                ),
            )
        )
        rows = result.fetchall()
        if not rows:
            return

        logger.info("Found %d unread notification-device pairs to re-notify", len(rows))

        deduped_rows = []
        seen_pairs = set()
        for read, notification, device in rows:
            pair = (notification.id, device.fcm_token)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            deduped_rows.append((read, notification, device))

        count = 0
        touched = False
        invalid_device_ids = []
        semaphore = asyncio.Semaphore(settings.FCM_SEND_CONCURRENCY)

        async def send_and_maybe_cleanup(read, notification, device):
            async with semaphore:
                success, invalid_token = await send_fcm_notification(
                    device.fcm_token,
                    notification.title,
                    notification.body,
                    str(notification.id),
                )
            return read, device, success, invalid_token

        results = await asyncio.gather(
            *(send_and_maybe_cleanup(read, notification, device) for read, notification, device in deduped_rows),
            return_exceptions=True,
        )
        for res in results:
            if isinstance(res, Exception):
                logger.warning("Re-notify FCM send raised exception: %s", res)
                continue
            read, device, success, invalid_token = res
            if invalid_token:
                invalid_device_ids.append(device.id)
                touched = True
                continue
            read.last_notified_at = now
            touched = True
            if success:
                count += 1

        if invalid_device_ids:
            logger.info("Deleting %d invalid device tokens during re-notify", len(invalid_device_ids))
            await db.execute(delete(DeviceToken).where(DeviceToken.id.in_(invalid_device_ids)))

        if touched:
            await db.commit()

        logger.info("Re-notified %d unread notifications", count)
