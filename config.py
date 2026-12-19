import os
import secrets
from datetime import timedelta
from dotenv import load_dotenv

# Load .env if present
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, '.env'))


def _get_or_create_local_secret_key():
    """Returns SECRET_KEY from env or a persisted local dev key so multi-worker sessions stay valid."""
    env_key = os.environ.get('SECRET_KEY')
    if env_key:
        return env_key
    secret_file = os.path.join(BASE_DIR, 'User_data', '.secret_key')
    try:
        if os.path.isfile(secret_file):
            with open(secret_file, 'r', encoding='utf-8') as f:
                val = f.read().strip()
                if val:
                    return val
        os.makedirs(os.path.dirname(secret_file), exist_ok=True)
        generated = secrets.token_hex(32)
        with open(secret_file, 'w', encoding='utf-8') as f:
            f.write(generated)
        return generated
    except OSError:
        return secrets.token_hex(32)


class Config:
    """Central application configuration for Score Tracker (MongoDB native)."""

    BASE_DIR = BASE_DIR

    # Environment & Debugging
    ENV = os.environ.get('FLASK_ENV', 'development')
    DEBUG = os.environ.get('FLASK_DEBUG', 'False').lower() in ('true', '1', 't')

    # Secret Key for session signing
    SECRET_KEY = _get_or_create_local_secret_key()

    # Base URL for public external links and email templates (Production vs Local)
    APP_BASE_URL = os.environ.get('APP_BASE_URL', 'http://127.0.0.1:5000').rstrip('/')

    # MongoDB Database Configuration
    MONGODB_URI = os.environ.get('MONGODB_URI') or os.environ.get('MONGO_URI') or ''
    MONGODB_DB = os.environ.get('MONGODB_DB', 'score_tracker')
    USE_MONGOMOCK = os.environ.get('USE_MONGOMOCK', 'False').lower() in ('true', '1', 't')

    # Default Student Password for staff provisioning and bulk import
    DEFAULT_STUDENT_PASSWORD = os.environ.get('DEFAULT_STUDENT_PASSWORD', 'Student@123')

    # Demo data opt-in (disabled by default in production)
    ENABLE_DEMO_DATA = os.environ.get('ENABLE_DEMO_DATA', 'False').lower() in ('true', '1', 't')
    ALLOW_PUBLIC_STAFF_SIGNUP = os.environ.get('ALLOW_PUBLIC_STAFF_SIGNUP', 'False').lower() in ('true', '1', 't')

    # Session & Security Settings (1-hour inactivity timeout)
    PERMANENT_SESSION_LIFETIME = timedelta(hours=1)
    SESSION_INACTIVITY_TIMEOUT_SECONDS = int(os.environ.get('SESSION_INACTIVITY_TIMEOUT_SECONDS', 3600))
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = os.environ.get('SESSION_COOKIE_SECURE', 'False').lower() in ('true', '1', 't')

    # Initial Admin Bootstrap (Configured via environment variables)
    INITIAL_ADMIN_EMAIL = os.environ.get('INITIAL_ADMIN_EMAIL', 'selvavikashuser@scoretracker.io')
    INITIAL_ADMIN_USERNAME = os.environ.get('INITIAL_ADMIN_USERNAME', 'selvavikashuser')
    INITIAL_ADMIN_PASSWORD = os.environ.get('INITIAL_ADMIN_PASSWORD', 'Asdf@1234')
    INITIAL_ADMIN_FULLNAME = os.environ.get('INITIAL_ADMIN_FULLNAME', 'Super Admin')

    # Permanent Default Staff & Student Accounts
    DEFAULT_STAFF_EMAIL = os.environ.get('DEFAULT_STAFF_EMAIL', 'admin@scoretracker.io')
    DEFAULT_STAFF_USERNAME = os.environ.get('DEFAULT_STAFF_USERNAME', 'admin')
    DEFAULT_STAFF_PASSWORD = os.environ.get('DEFAULT_STAFF_PASSWORD', 'Asdf@1234')
    DEFAULT_STAFF_FULLNAME = os.environ.get('DEFAULT_STAFF_FULLNAME', 'Faculty Admin')

    DEFAULT_SEED_STUDENT_EMAIL = os.environ.get('DEFAULT_SEED_STUDENT_EMAIL', 'student@scoretracker.io')
    DEFAULT_SEED_STUDENT_USERNAME = os.environ.get('DEFAULT_SEED_STUDENT_USERNAME', 'student')
    DEFAULT_SEED_STUDENT_PASSWORD = os.environ.get('DEFAULT_SEED_STUDENT_PASSWORD', 'Asdf@1234')
    DEFAULT_SEED_STUDENT_FULLNAME = os.environ.get('DEFAULT_SEED_STUDENT_FULLNAME', 'Default Student')

    # Platform Sync & Caching Settings
    SYNC_CACHE_MINUTES = int(os.environ.get('SYNC_CACHE_MINUTES', 30))
    MAX_CONCURRENT_SYNC_WORKERS = int(os.environ.get('MAX_CONCURRENT_SYNC_WORKERS', 4))

    # Excel Exports Directory
    EXCEL_EXPORT_DIR = os.path.join(BASE_DIR, 'User_data', 'exports')

    # Scheduler Settings
    SCHEDULER_API_ENABLED = False

    # Password Reset Token Settings
    PASSWORD_RESET_EXPIRE_MINUTES = int(os.environ.get('PASSWORD_RESET_EXPIRE_MINUTES', 15))

    # Email & Notification Settings
    REQUIRE_EMAIL_VERIFICATION = os.environ.get('REQUIRE_EMAIL_VERIFICATION', 'False').lower() in ('true', '1', 't')
    OTP_EXPIRE_MINUTES = int(os.environ.get('OTP_EXPIRE_MINUTES', 10))
    SMTP_HOST = os.environ.get('SMTP_HOST')
    SMTP_PORT = int(os.environ.get('SMTP_PORT', 587))
    SMTP_USER = os.environ.get('SMTP_USER')
    SMTP_PASSWORD = os.environ.get('SMTP_PASSWORD')
    SMTP_USE_TLS = os.environ.get('SMTP_USE_TLS', 'True').lower() in ('true', '1', 't')
    SMTP_FROM_EMAIL = os.environ.get('SMTP_FROM_EMAIL', 'no-reply@scoretracker.io')
