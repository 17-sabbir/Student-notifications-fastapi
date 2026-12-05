import asyncio
import logging
from sqlalchemy import text

from app.db.session import AsyncSessionLocal, engine
from app.services.notification import NotificationService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

LOCK_ID = 0x5FCEA9D2


async def main():
    try:
        async with AsyncSessionLocal() as db:
            acquired = (
                await db.execute(
                    text("SELECT pg_try_advisory_xact_lock(:lock_id)"),
                    {"lock_id": LOCK_ID},
                )
            ).scalar()
            if not acquired:
                logger.info("[Cron] Another re-notify run is in progress, skipping")
                return
            try:
                await NotificationService.send_re_notifications(db)
            except Exception:
                await db.rollback()
                raise
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
