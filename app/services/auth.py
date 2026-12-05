import logging
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timezone import utc_now
from app.models.device_token import DeviceToken
from app.models.user import User

logger = logging.getLogger(__name__)


class AuthService:
    @staticmethod
    async def register_device(
        db: AsyncSession, user: User, fcm_token: str, platform: str, device_id: str
    ):
        logger.info(
            "Registering device user_id=%s platform=%s device_id=%s",
            user.id,
            platform,
            device_id,
        )

        normalized_token = fcm_token.strip()
        if not normalized_token:
            raise ValueError("fcm_token must not be empty")

        await db.execute(
            delete(DeviceToken).where(
                DeviceToken.device_id == device_id,
                DeviceToken.fcm_token != normalized_token,
            )
        )

        result = await db.execute(
            select(DeviceToken).where(DeviceToken.fcm_token == normalized_token)
        )
        existing_devices = result.scalars().all()
        if existing_devices:
            device = existing_devices[0]
            device.user_id = user.id
            device.platform = platform
            device.device_id = device_id
            device.is_active = True
            device.last_seen_at = utc_now()
            duplicate_ids = [d.id for d in existing_devices[1:]]
            if duplicate_ids:
                await db.execute(
                    delete(DeviceToken).where(DeviceToken.id.in_(duplicate_ids))
                )
            await db.commit()
            logger.info("Updated existing device token for user_id=%s", user.id)
            return

        device = DeviceToken(
            user_id=user.id,
            fcm_token=normalized_token,
            platform=platform,
            device_id=device_id,
        )
        db.add(device)
        await db.commit()
        logger.info("Registered new device user_id=%s platform=%s", user.id, platform)

    @staticmethod
    async def unregister_device(db: AsyncSession, user: User, device_id: str):
        logger.info("Unregistering device user_id=%s device_id=%s", user.id, device_id)
        result = await db.execute(
            delete(DeviceToken).where(
                DeviceToken.device_id == device_id,
                DeviceToken.user_id == user.id,
            )
        )
        await db.commit()
        if result.rowcount:
            logger.info("Unregistered device_id=%s", device_id)
        else:
            logger.debug("Device not found for unregister device_id=%s", device_id)
