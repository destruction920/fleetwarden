"""
Background jobs: runs one operation at a time and keeps its log and status so the browser can poll it.

Only one job runs at a time across the whole portal (a parameter edit and a restart must never overlap).
A browser only WATCHES a job: reloading the page does not stop it, and the page re-attaches to it.
The work is a Python function that receives
a `log(line)` callback, and signals failure by raising OpError / TransportError.
"""
import json
import logging
import os
import threading
import time
import uuid

from .ops import OpError
from .transport import TransportError

logger = logging.getLogger(__name__)

_jobs = {}
_jobs_lock = threading.Lock()
_run_lock = threading.Lock()
_current_id = None


KEEP_JOBS = 200        # the newest operations stay listed (the Notifications panel); older ones are forgotten


def start(kind, servers, work, action=None, on_success=None, on_failure=None, user=None, exclusive=True):
    """Starts `work(log)` in the background and returns the job id. Raises RuntimeError when busy.
    exclusive=False (backups): runs beside other operations instead of one at a time."""
    global _current_id
    if exclusive and not _run_lock.acquire(blocking=False):
        raise RuntimeError('Another operation is already in progress. Wait for it to finish first.')
    job_id = uuid.uuid4().hex
    with _jobs_lock:
        _jobs[job_id] = {'id': job_id, 'kind': kind, 'action': action, 'limit': ','.join(servers), 'status': 'running', 'user': user, 'exclusive': exclusive,
                         'output': [], 'returncode': None, 'error_summary': None, 'started_at': time.time(), 'finished_at': None}
        for old in sorted(_jobs.values(), key=lambda j: j['started_at'])[:-KEEP_JOBS]:
            if old['status'] != 'running':
                _jobs.pop(old['id'], None)
    if exclusive:
        _current_id = job_id
    _mark_running(job_id, kind, action, servers, user)
    logger.info('Job %s started: kind=%s action=%s servers=%s', job_id, kind, action, servers)
    threading.Thread(target=_run, args=(job_id, work, on_success, on_failure), daemon=True).start()
    return job_id


def _log(job_id, line):
    with _jobs_lock:
        _jobs[job_id]['output'].append(str(line))


def _finish(job_id, ok, error=None):
    with _jobs_lock:
        if job_id not in _jobs:
            return
        _jobs[job_id].update(status='success' if ok else 'failed', returncode=0 if ok else 1, error_summary=error, finished_at=time.time())


# Finished operations are kept on disk (the newest KEEP_JOBS): the notifications and their details are still there
# after the portal restarts, like a cloud portal's notification history.
def _history_path():
    from . import config
    os.makedirs(config.runtime_dir(), exist_ok=True)
    return os.path.join(config.runtime_dir(), 'operations.json')


def _save_history():
    with _jobs_lock:
        done = [{**j, 'output': j['output'][-400:]} for j in sorted(_jobs.values(), key=lambda j: j['started_at']) if j['status'] != 'running'][-KEEP_JOBS:]
    try:
        tmp = _history_path() + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(done, f)
        os.replace(tmp, _history_path())
    except OSError:
        logger.warning('Could not keep the operations history on disk', exc_info=True)


def load_history():
    """At start: the operations finished before (shown again in the notifications)."""
    try:
        with open(_history_path(), encoding='utf-8') as f:
            items = json.load(f)
    except (OSError, ValueError):
        return 0
    with _jobs_lock:
        for j in items if isinstance(items, list) else []:
            if isinstance(j, dict) and j.get('id') and j['id'] not in _jobs and j.get('status') != 'running':
                _jobs[j['id']] = j
    return len(items) if isinstance(items, list) else 0


# What runs is also written to disk: when the portal stops in the middle of an operation (a restart, a crash, the
# machine going down), the next start says so - in the activity log and in the notifications - instead of the
# operation simply vanishing. Its outcome on the server is unknown and has to be checked.
_marks_lock = threading.Lock()


def _marks_path():
    from . import config
    os.makedirs(config.runtime_dir(), exist_ok=True)
    return os.path.join(config.runtime_dir(), 'running_operations.json')


def _read_marks():
    try:
        with open(_marks_path(), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _mark_running(job_id, kind, action, servers, user, done=False):
    try:
        with _marks_lock:
            marks = _read_marks()
            if done:
                if marks.pop(job_id, None) is None:
                    return
            else:
                marks[job_id] = {'kind': kind, 'action': action, 'servers': list(servers or []), 'user': user, 'started_at': time.time()}
            tmp = _marks_path() + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(marks, f)
            os.replace(tmp, _marks_path())
    except OSError:
        logger.warning('Could not record the running operation %s on disk', job_id, exc_info=True)


def recover_interrupted(audit):
    """At start: operations that were running when the portal stopped. Each becomes a failed operation in the
    notifications and an entry in the activity log ("interrupted"). Returns them."""
    with _marks_lock:
        marks = _read_marks()
        if not marks:
            return []
        try:
            os.remove(_marks_path())
        except OSError:
            pass
    found = []
    for job_id, m in marks.items():
        when = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(m.get('started_at') or 0))
        text = (f'Interrupted: the portal stopped while this was running (started {when}). What it finished on the server is '
                'not known: check the server (installed packages, the database) before running it again.')
        with _jobs_lock:
            _jobs[job_id] = {'id': job_id, 'kind': m.get('kind'), 'action': m.get('action'), 'limit': ','.join(m.get('servers') or []),
                             'status': 'failed', 'user': m.get('user'), 'exclusive': True, 'output': [f'[portal] {text}'], 'returncode': 1,
                             'error_summary': text, 'started_at': m.get('started_at') or time.time(), 'finished_at': time.time(), 'interrupted': True}
        try:
            audit({'user': m.get('user'), 'type': m.get('kind') or 'operation', 'action': m.get('action'), 'kind': m.get('action'),
                   'hosts': m.get('servers') or [], 'status': 'failed', 'interrupted': True, 'error': text})
        except Exception:  # noqa: BLE001
            logger.exception('Could not record the interrupted operation %s', job_id)
        logger.warning('Operation %s (%s %s on %s) was interrupted by a stop of the portal', job_id, m.get('kind'), m.get('action'), m.get('servers'))
        found.append({'id': job_id, **m})
    _save_history()
    return found


def _failed(job_id, on_failure):
    if on_failure:
        try:
            on_failure(get_job(job_id))
        except Exception:  # noqa: BLE001
            logger.exception('Job %s: on_failure raised', job_id)


def _run(job_id, work, on_success, on_failure=None):
    try:
        work(lambda line: _log(job_id, line))
        _finish(job_id, True)
        if on_success:
            try:
                on_success(get_job(job_id))
            except Exception:  # noqa: BLE001 - a bug in the callback must never make a successful run look failed
                logger.exception('Job %s: on_success raised', job_id)
    except (OpError, TransportError) as exc:
        _log(job_id, f'[portal] {exc.text}')
        _finish(job_id, False, exc.text)
        logger.warning('Job %s failed: %s', job_id, exc.text)
        _failed(job_id, on_failure)
    except Exception as exc:  # noqa: BLE001 - last resort: record it, never lose the run lock
        logger.exception('Job %s crashed', job_id)
        _log(job_id, f'[portal] Failed: {exc}')
        _finish(job_id, False, f'Failed: {exc}')
        _failed(job_id, on_failure)
    finally:
        _mark_running(job_id, None, None, None, None, done=True)   # after the activity entry: kept on disk
        _save_history()
        if (_jobs.get(job_id) or {}).get('exclusive', True):     # only a one-at-a-time job holds the lock
            _run_lock.release()


def get_job(job_id):
    with _jobs_lock:
        job = _jobs.get(job_id)
        return dict(job, output=list(job['output'])) if job else None


def recent_jobs(limit=50):
    """The newest operations first, without their output."""
    with _jobs_lock:
        jobs = sorted(_jobs.values(), key=lambda j: j['started_at'], reverse=True)[:limit]
        return [dict(j, output=[]) for j in jobs]


def get_current_job(kind=None):
    if _current_id is None:
        return None
    job = get_job(_current_id)
    if kind is not None and not (job and job.get('kind') == kind):
        return None
    return job


def is_busy():
    if _run_lock.acquire(blocking=False):
        _run_lock.release()
        return False
    return True
