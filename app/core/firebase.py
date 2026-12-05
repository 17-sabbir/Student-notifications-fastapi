import logging
import firebase_admin
from firebase_admin import credentials
from app.core.config import settings

logger = logging.getLogger(__name__)


def ensure_firebase_initialized() -> bool:
    """Initialize the default Firebase Admin app if not already initialized.

    Returns True when Firebase Admin is ready, or False if credentials are not
    configured / missing on disk.
    """
    if firebase_admin._apps:
        return True

    if not settings.FIREBASE_CREDENTIALS_PATH:
        logger.warning("FIREBASE_CREDENTIALS_PATH is not configured")
        return False

    cred_file = settings.firebase_credentials_file
    if not cred_file.exists():
        logger.warning("Firebase service account file not found: %s", cred_file)
        return False

    cred = credentials.Certificate(str(cred_file))
    firebase_admin.initialize_app(cred)
    logger.info("Firebase Admin SDK initialized")
    return True
