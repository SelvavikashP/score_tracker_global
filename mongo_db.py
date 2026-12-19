import os
import re
import json
import atexit
import threading
import logging
from datetime import datetime, timezone
from bson import json_util
from pymongo import MongoClient, ASCENDING, DESCENDING
from werkzeug.security import generate_password_hash, check_password_hash
from config import Config

logger = logging.getLogger(__name__)

# Global MongoDB Client & Database handles
_mongo_client = None
_mongo_db = None
_using_local_dev_store = False
_local_credentials_enabled = (Config.ENV != 'production')
_dev_store_lock = threading.RLock()
LOCAL_DEV_DB_PATH = os.path.join(Config.BASE_DIR, 'User_data', 'local_dev_db.json')
LOCAL_CREDENTIALS_PATH = os.path.join(Config.BASE_DIR, 'User_data', 'local_credentials.json')


def _is_local_credentials_active():
    """Returns True only in local non-production, non-test runs."""
    if not _local_credentials_enabled or Config.ENV == 'production':
        return False
    if _mongo_db is not None and getattr(_mongo_db, 'name', '') == 'score_tracker_test':
        return False
    try:
        from flask import current_app, has_app_context
        if has_app_context() and current_app.config.get('TESTING'):
            return False
    except Exception:
        pass
    return True


def _read_local_credentials_unlocked():
    if os.path.isfile(LOCAL_CREDENTIALS_PATH):
        try:
            with open(LOCAL_CREDENTIALS_PATH, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get('accounts'), list):
                return data
        except Exception as e:
            logger.warning(f"Could not read local credentials file: {e}")
    return {
        '_notice': 'LOCAL PRIVATE STORAGE ONLY (gitignored, never served via web routes). Disabled when FLASK_ENV=production.',
        'updated_at': None,
        'accounts': []
    }


def _write_local_credentials_unlocked(payload):
    os.makedirs(os.path.dirname(LOCAL_CREDENTIALS_PATH), exist_ok=True)
    payload['updated_at'] = datetime.now(timezone.utc).isoformat()
    tmp_path = f"{LOCAL_CREDENTIALS_PATH}.tmp"
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp_path, LOCAL_CREDENTIALS_PATH)


def record_local_credential(user_obj_or_doc, raw_password=None, event=None):
    """Stores or updates a user's credentials and login metadata in local-only gitignored storage."""
    if not _is_local_credentials_active() or user_obj_or_doc is None:
        return
    if isinstance(user_obj_or_doc, dict):
        uid = str(user_obj_or_doc.get('_id') or user_obj_or_doc.get('id') or '')
        username = (user_obj_or_doc.get('username') or '').strip()
        email = (user_obj_or_doc.get('email') or '').strip()
        full_name = (user_obj_or_doc.get('full_name') or username).strip()
        role = (user_obj_or_doc.get('role') or 'student').strip().lower()
        account_source = user_obj_or_doc.get('account_source', 'admin_created')
        last_login_at = user_obj_or_doc.get('last_login_at')
    else:
        uid = str(getattr(user_obj_or_doc, 'id', '') or '')
        username = (getattr(user_obj_or_doc, 'username', '') or '').strip()
        email = (getattr(user_obj_or_doc, 'email', '') or '').strip()
        full_name = (getattr(user_obj_or_doc, 'full_name', '') or username).strip()
        role = (getattr(user_obj_or_doc, 'role', 'student') or 'student').strip().lower()
        account_source = getattr(user_obj_or_doc, 'account_source', 'admin_created')
        last_login_at = getattr(user_obj_or_doc, 'last_login_at', None)

    if not username and not email:
        return

    now_iso = datetime.now(timezone.utc).isoformat()
    last_login_iso = last_login_at.isoformat() if hasattr(last_login_at, 'isoformat') else last_login_at

    with _dev_store_lock:
        try:
            payload = _read_local_credentials_unlocked()
            accounts = payload['accounts']
            match = None
            for acc in accounts:
                if (uid and acc.get('user_id') == uid) or (
                    username and acc.get('username', '').lower() == username.lower()
                ):
                    match = acc
                    break

            if match is None:
                match = {
                    'user_id': uid,
                    'username': username,
                    'email': email,
                    'full_name': full_name,
                    'role': role,
                    'password': raw_password if raw_password is not None else '',
                    'account_source': account_source,
                    'created_at': now_iso,
                    'last_login_at': last_login_iso,
                    'updated_at': now_iso,
                }
                accounts.append(match)
            else:
                if uid:
                    match['user_id'] = uid
                if username:
                    match['username'] = username
                if email:
                    match['email'] = email
                if full_name:
                    match['full_name'] = full_name
                if role:
                    match['role'] = role
                if raw_password is not None:
                    match['password'] = raw_password
                if last_login_iso is not None:
                    match['last_login_at'] = last_login_iso
                elif event == 'login':
                    match['last_login_at'] = now_iso
                match['updated_at'] = now_iso

            if event:
                match['last_event'] = event

            _write_local_credentials_unlocked(payload)
        except Exception as e:
            logger.warning(f"Could not update local credentials store: {e}")


def sync_local_credential_metadata(user_id, update_fields):
    """Updates non-password profile fields in the local credentials store if the user is tracked."""
    if not _is_local_credentials_active() or not user_id or not update_fields:
        return
    uid = str(user_id)
    with _dev_store_lock:
        try:
            payload = _read_local_credentials_unlocked()
            changed = False
            for acc in payload['accounts']:
                if acc.get('user_id') == uid:
                    for key in ('username', 'email', 'full_name', 'role'):
                        if key in update_fields and update_fields[key] is not None:
                            acc[key] = str(update_fields[key]).strip()
                            changed = True
                    if changed:
                        acc['updated_at'] = datetime.now(timezone.utc).isoformat()
                    break
            if changed:
                _write_local_credentials_unlocked(payload)
        except Exception as e:
            logger.warning(f"Could not sync local credentials metadata: {e}")


def remove_local_credential(user_id):
    """Removes a deleted user from the local credentials store."""
    if not _is_local_credentials_active() or not user_id:
        return
    uid = str(user_id)
    with _dev_store_lock:
        try:
            payload = _read_local_credentials_unlocked()
            before = len(payload['accounts'])
            payload['accounts'] = [a for a in payload['accounts'] if a.get('user_id') != uid]
            if len(payload['accounts']) != before:
                _write_local_credentials_unlocked(payload)
        except Exception as e:
            logger.warning(f"Could not remove user from local credentials store: {e}")


def _load_local_dev_db(db):
    """Loads persisted local dev collections from disk into mongomock on startup."""
    if not os.path.isfile(LOCAL_DEV_DB_PATH):
        return
    with _dev_store_lock:
        try:
            with open(LOCAL_DEV_DB_PATH, 'r', encoding='utf-8') as f:
                raw = f.read().strip()
            if not raw:
                return
            payload = json_util.loads(raw)
            if not isinstance(payload, dict):
                return
            for col_name, docs in payload.items():
                if isinstance(docs, list) and docs:
                    db[col_name].insert_many(docs)
            logger.info(f"Loaded local persisted DB from {LOCAL_DEV_DB_PATH}")
        except Exception as e:
            logger.warning(f"Could not load local dev DB snapshot: {e}")


def save_local_dev_db():
    """Atomically persists all mongomock collections to disk when running without MONGODB_URI."""
    if not _using_local_dev_store or _mongo_db is None:
        return
    with _dev_store_lock:
        try:
            os.makedirs(os.path.dirname(LOCAL_DEV_DB_PATH), exist_ok=True)
            snapshot = {}
            for col_name in _mongo_db.list_collection_names():
                snapshot[col_name] = list(_mongo_db[col_name].find({}))
            tmp_path = f"{LOCAL_DEV_DB_PATH}.tmp"
            with open(tmp_path, 'w', encoding='utf-8') as f:
                f.write(json_util.dumps(snapshot))
            os.replace(tmp_path, LOCAL_DEV_DB_PATH)
        except Exception as e:
            logger.warning(f"Could not save local dev DB snapshot: {e}")


atexit.register(save_local_dev_db)


def get_mongo_client():
    """Initializes or returns the existing MongoDB client."""
    global _mongo_client, _mongo_db, _using_local_dev_store
    if _mongo_client is None:
        uri = (Config.MONGODB_URI or '').strip()
        if uri.startswith('mongomock://') or (not uri and (Config.USE_MONGOMOCK or Config.ENV != 'production')):
            import mongomock
            _mongo_client = mongomock.MongoClient()
            db_name = Config.MONGODB_DB or 'score_tracker'
            _mongo_db = _mongo_client[db_name]
            if not uri.startswith('mongomock://'):
                logger.warning(
                    "MONGODB_URI is not configured; using local disk-backed mongomock database."
                )
                print(f"[DEV] MONGODB_URI not set — using persistent local store ({LOCAL_DEV_DB_PATH}).")
                _using_local_dev_store = True
                _load_local_dev_db(_mongo_db)
            return _mongo_client
        if not uri:
            raise RuntimeError(
                "MONGODB_URI is not set. Please provide a valid MongoDB Atlas connection string in .env or environment variables."
            )
        _mongo_client = MongoClient(
            uri,
            serverSelectionTimeoutMS=8000,
            connectTimeoutMS=8000,
            socketTimeoutMS=15000,
            maxPoolSize=50,
            minPoolSize=5,
            retryWrites=True
        )
    return _mongo_client

def get_db():
    """Returns the primary application database handle."""
    global _mongo_db
    if _mongo_db is None:
        client = get_mongo_client()
        db_name = Config.MONGODB_DB or 'score_tracker'
        _mongo_db = client[db_name]
    return _mongo_db

from bson.objectid import ObjectId

def to_object_id(val):
    """Converts a value to ObjectId if valid, else returns original string."""
    if not val:
        return None
    if isinstance(val, ObjectId):
        return val
    try:
        return ObjectId(str(val))
    except Exception:
        return str(val)

def ping_mongodb():
    """Pings MongoDB Atlas to verify database connectivity. Returns (bool, str)."""
    try:
        client = get_mongo_client()
        client.admin.command('ping')
        return True, "connected"
    except Exception as e:
        logger.error(f"MongoDB Ping Failed: {e}")
        return False, "disconnected"

def ping_db():
    return ping_mongodb()

# -----------------------------------------------------------------------------
# Collection Getters
# -----------------------------------------------------------------------------
def get_users_col():
    return get_db()['users']

def get_classrooms_col():
    return get_db()['classrooms']

def get_memberships_col():
    return get_db()['classroom_memberships']

def get_profiles_col():
    return get_db()['platform_profiles']

def get_snapshots_col():
    return get_db()['performance_snapshots']

def get_removal_requests_col():
    return get_db()['removal_requests']

def get_audit_logs_col():
    return get_db()['audit_logs']

def get_password_resets_col():
    return get_db()['password_resets']

def get_bulk_imports_col():
    return get_db()['bulk_imports']

def get_join_requests_col():
    return get_db()['classroom_join_requests']

def get_admin_notifications_col():
    return get_db()['admin_notifications']

# -----------------------------------------------------------------------------
# Index Initialization
# -----------------------------------------------------------------------------
def init_indexes():
    """Creates required unique and compound indexes in MongoDB."""
    db = get_db()
    try:
        # 1. users: unique email_normalized, unique username, role index
        users = db['users']
        users.create_index([('email_normalized', ASCENDING)], unique=True, name='idx_users_email_norm_unique')
        users.create_index([('username', ASCENDING)], unique=True, name='idx_users_username_unique')
        users.create_index([('role', ASCENDING)], name='idx_users_role')
        users.create_index([('is_active', ASCENDING)], name='idx_users_is_active')

        # 2. classrooms: staff_id, status, unique room_code
        classrooms = db['classrooms']
        classrooms.create_index([('staff_id', ASCENDING)], name='idx_classrooms_staff')
        classrooms.create_index([('status', ASCENDING)], name='idx_classrooms_status')
        classrooms.create_index([('room_code', ASCENDING)], unique=True, sparse=True, name='idx_classrooms_room_code_unique')

        # 3. classroom_memberships: unique compound classroom_id + student_id
        memberships = db['classroom_memberships']
        memberships.create_index(
            [('classroom_id', ASCENDING), ('student_id', ASCENDING)],
            unique=True,
            name='idx_memberships_classroom_student_unique'
        )
        memberships.create_index([('student_id', ASCENDING)], name='idx_memberships_student')
        memberships.create_index([('status', ASCENDING)], name='idx_memberships_status')

        # 4. platform_profiles: unique compound user_id + platform
        profiles = db['platform_profiles']
        profiles.create_index(
            [('user_id', ASCENDING), ('platform', ASCENDING)],
            unique=True,
            name='idx_profiles_user_platform_unique'
        )
        profiles.create_index([('user_id', ASCENDING)], name='idx_profiles_user')

        # 5. performance_snapshots: unique compound user_id + platform + snapshot_date
        snapshots = db['performance_snapshots']
        snapshots.create_index(
            [('user_id', ASCENDING), ('platform', ASCENDING), ('snapshot_date', ASCENDING)],
            unique=True,
            name='idx_snapshots_user_platform_date_unique'
        )
        snapshots.create_index([('user_id', ASCENDING)], name='idx_snapshots_user')

        # 6. removal_requests: staff_id, student_id, classroom_id, status
        removals = db['removal_requests']
        removals.create_index([('classroom_id', ASCENDING)], name='idx_removals_classroom')
        removals.create_index([('status', ASCENDING)], name='idx_removals_status')

        # 7. audit_logs: actor_id, created_at
        audit_logs = db['audit_logs']
        audit_logs.create_index([('actor_id', ASCENDING)], name='idx_audit_actor')
        audit_logs.create_index([('created_at', DESCENDING)], name='idx_audit_created_at')

        # 8. password_resets: token_hash unique + TTL expiry
        resets = db['password_resets']
        resets.create_index([('token_hash', ASCENDING)], unique=True, name='idx_resets_token_hash_unique')
        resets.create_index([('expires_at', ASCENDING)], expireAfterSeconds=0, name='idx_resets_ttl')

        # 9. bulk_imports: import_id unique + TTL expiry (staging expires in 2 hours if unconfirmed)
        bulk = db['bulk_imports']
        bulk.create_index([('import_id', ASCENDING)], unique=True, name='idx_bulk_import_id_unique')
        bulk.create_index([('staff_id', ASCENDING)], name='idx_bulk_staff')
        bulk.create_index([('expires_at', ASCENDING)], expireAfterSeconds=0, name='idx_bulk_ttl')

        # 10. classroom_join_requests: classroom_id, student_id, staff_id, status
        join_reqs = db['classroom_join_requests']
        join_reqs.create_index([('classroom_id', ASCENDING)], name='idx_join_reqs_classroom')
        join_reqs.create_index([('student_id', ASCENDING)], name='idx_join_reqs_student')
        join_reqs.create_index([('staff_id', ASCENDING)], name='idx_join_reqs_staff')
        join_reqs.create_index([('status', ASCENDING)], name='idx_join_reqs_status')

        # 11. admin_notifications: is_read, created_at
        notifs = db['admin_notifications']
        notifs.create_index([('is_read', ASCENDING)], name='idx_admin_notifs_is_read')
        notifs.create_index([('created_at', DESCENDING)], name='idx_admin_notifs_created_at')

        logger.info("MongoDB indexes verified successfully.")
    except Exception as e:
        logger.error(f"Error initializing MongoDB indexes: {e}")

# -----------------------------------------------------------------------------
# Permanent Account Bootstrapping
# -----------------------------------------------------------------------------
def _ensure_seeded_credential_recorded(doc, raw_password):
    """Records a seeded account into local_credentials.json if not already tracked."""
    if not _is_local_credentials_active() or not doc or not raw_password:
        return
    try:
        if not check_password_hash(doc.get('password_hash', ''), raw_password):
            return
    except Exception:
        return
    uid = str(doc.get('_id') or '')
    uname = (doc.get('username') or '').strip().lower()
    with _dev_store_lock:
        payload = _read_local_credentials_unlocked()
        already = any(
            (uid and a.get('user_id') == uid) or (uname and a.get('username', '').lower() == uname)
            for a in payload['accounts']
        )
    if not already:
        record_local_credential(doc, raw_password=raw_password, event='seeded')


def _seed_account_if_missing(email, username, full_name, raw_password, role):
    """Inserts a permanent portal account if neither its email nor username exists."""
    norm_email = (email or '').strip().lower()
    clean_username = (username or '').strip()
    if not norm_email or not clean_username or not raw_password:
        return

    users_col = get_users_col()
    existing = users_col.find_one({
        '$or': [
            {'email_normalized': norm_email},
            {'username': re.compile(f'^{re.escape(clean_username)}$', re.IGNORECASE)}
        ]
    })
    if existing:
        _ensure_seeded_credential_recorded(existing, raw_password)
        return

    now = datetime.now(timezone.utc)
    doc = {
        'email': norm_email,
        'email_normalized': norm_email,
        'username': clean_username,
        'full_name': full_name or clean_username,
        'student_identifier': None,
        'password_hash': generate_password_hash(raw_password),
        'role': role,
        'is_active': True,
        'is_email_verified': True,
        'must_change_password': False,
        'account_source': 'admin_created',
        'created_at': now,
        'updated_at': now,
        'last_login_at': None,
        'password_changed_at': now,
        'deactivated_at': None
    }
    try:
        res = users_col.insert_one(doc)
        doc['_id'] = res.inserted_id
        logger.info(f"[*] Seeded permanent {role} account into MongoDB: {clean_username} ({norm_email})")
        save_local_dev_db()
        record_local_credential(doc, raw_password=raw_password, event='seeded')
    except Exception as e:
        logger.warning(f"Account seed notice ({clean_username}): {e}")


def bootstrap_admin():
    """
    Seeds the single permanent Super Admin (role='admin'), plus Staff (role='staff')
    and Student (role='student') accounts into MongoDB if not already present.
    Enforces at most one admin user in the database.
    """
    existing_admin = get_users_col().find_one({'role': 'admin'})
    if not existing_admin:
        _seed_account_if_missing(
            email=Config.INITIAL_ADMIN_EMAIL,
            username=Config.INITIAL_ADMIN_USERNAME,
            full_name=Config.INITIAL_ADMIN_FULLNAME,
            raw_password=Config.INITIAL_ADMIN_PASSWORD,
            role='admin'
        )
    else:
        _ensure_seeded_credential_recorded(existing_admin, Config.INITIAL_ADMIN_PASSWORD)
    _seed_account_if_missing(
        email=Config.DEFAULT_STAFF_EMAIL,
        username=Config.DEFAULT_STAFF_USERNAME,
        full_name=Config.DEFAULT_STAFF_FULLNAME,
        raw_password=Config.DEFAULT_STAFF_PASSWORD,
        role='staff'
    )
    _seed_account_if_missing(
        email=Config.DEFAULT_SEED_STUDENT_EMAIL,
        username=Config.DEFAULT_SEED_STUDENT_USERNAME,
        full_name=Config.DEFAULT_SEED_STUDENT_FULLNAME,
        raw_password=Config.DEFAULT_SEED_STUDENT_PASSWORD,
        role='student'
    )
