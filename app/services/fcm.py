import asyncio
import json
import logging
from firebase_admin import messaging

from app.core.firebase import ensure_firebase_initialized

logger = logging.getLogger(__name__)


async def send_fcm_notification(
    fcm_token: str,
    title: str,
    body: str,
    notification_id: str,
):
    """Send an FCM notification.

    Returns a tuple of (success, invalid_token).
    success=True when Firebase accepted the message.
    invalid_token=True when Firebase reported this token as no longer valid.
    """
    if not ensure_firebase_initialized():
        logger.debug("Skipping FCM send: Firebase Admin not initialized")
        return False, False

    try:
        message = messaging.Message(
            notification=messaging.Notification(
                title=title,
                body=body,
            ),
            android=messaging.AndroidConfig(
                priority="high",
                notification=messaging.AndroidNotification(
                    channel_id="student_notifications_high_importance",
                    sound="default",
                    priority="high",
                ),
            ),
            apns=messaging.APNSConfig(
                payload=messaging.APNSPayload(
                    aps=messaging.Aps(sound="default"),
                ),
            ),
            data={
                "notification_id": notification_id,
                "event": "student_notification",
            },
            token=fcm_token,
        )

        response = await asyncio.to_thread(messaging.send, message)
        logger.info(
            json.dumps({
                "event": "fcm_accepted",
                "notification_id": notification_id,
                "firebase_message_id": response,
                "token_prefix": fcm_token[:12],
            })
        )
        return True, False
    except (messaging.UnregisteredError, messaging.SenderIdMismatchError) as e:
        logger.warning(
            json.dumps({
                "event": "fcm_send_failed",
                "notification_id": notification_id,
                "token_prefix": fcm_token[:12],
                "error": str(e),
                "unregistered": True,
            })
        )
        return False, True
    except Exception as e:
        logger.warning(
            json.dumps({
                "event": "fcm_send_failed",
                "notification_id": notification_id,
                "token_prefix": fcm_token[:12],
                "error": str(e),
            })
        )
        return False, False
