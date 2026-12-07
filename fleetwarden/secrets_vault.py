"""
The shared service-account `su` password the portal needs, held in memory only.
Held in server memory only — never written to disk. An admin enters it once
on the Configuration page; every user's actions then use it. A server
restart clears it and an admin enters it again.
"""
import logging
import threading

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_password = None


def is_set():
    with _lock:
        return _password is not None


def get_password():
    with _lock:
        if _password is None:
            raise RuntimeError('postgres password not set')
        return _password


def set_password(password):
    if not password:
        raise ValueError('postgres password is required')
    global _password
    with _lock:
        _password = password
    logger.info('Postgres password set in memory')


# Root's su password — used ONLY by PostgreSQL Control (systemctl needs root).
# Kept separately from the service-account password.
_root_password = None


def is_root_set():
    with _lock:
        return _root_password is not None


def get_root_password():
    with _lock:
        if _root_password is None:
            raise RuntimeError('root password not set')
        return _root_password


def set_root_password(password):
    if not password:
        raise ValueError('root password is required')
    global _root_password
    with _lock:
        _root_password = password
    logger.info('Root password set in memory')


def clear():
    """Forgets both session passwords (used on sign-out of the whole portal and by tests)."""
    global _password, _root_password
    with _lock:
        _password = None
        _root_password = None
