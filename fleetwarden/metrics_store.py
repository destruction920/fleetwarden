"""
Where metric samples are kept: one SQLite file on the machine that runs the portal
(<home>/metrics/metrics.db). Nothing is stored on, or installed on, the database servers.

One row per (server, metric, time). Reads return evenly spaced points so a month of data
is as quick to draw as an hour: samples that fall in the same time bucket are averaged.
"""
import os
import sqlite3
import threading
import time

from . import config

_lock = threading.Lock()
_ready = set()


def _path():
    folder = os.path.join(config.home(), 'metrics')
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, 'metrics.db')


def _connect():
    path = _path()
    db = sqlite3.connect(path, timeout=15)
    if path not in _ready:
        with _lock:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE IF NOT EXISTS samples (server TEXT NOT NULL, metric TEXT NOT NULL, ts INTEGER NOT NULL, '
                       'value REAL NOT NULL, PRIMARY KEY (server, metric, ts)) WITHOUT ROWID')
            db.commit()
            _ready.add(path)
    return db


def write(server, ts, values):
    """Stores one sample: {metric: number}. Values that are None are left out."""
    rows = [(server, k, int(ts), float(v)) for k, v in values.items() if v is not None]
    if not rows:
        return
    db = _connect()
    try:
        db.executemany('INSERT OR REPLACE INTO samples (server, metric, ts, value) VALUES (?,?,?,?)', rows)
        db.commit()
    finally:
        db.close()


def series(server, metrics, since, until, points=240, agg='avg'):
    """{metric: [[ts, value], ...]} between `since` and `until`, at most about `points` per metric. Samples that
    fall in one point are combined by `agg`: avg, min, max or sum (as a cloud portal's "aggregation")."""
    fn = {'avg': 'AVG', 'min': 'MIN', 'max': 'MAX', 'sum': 'SUM'}.get(agg, 'AVG')
    since, until = int(since), int(until)
    bucket = max(1, (until - since) // max(1, points))
    out = {m: [] for m in metrics}
    if not metrics:
        return out, bucket
    marks = ','.join('?' * len(metrics))
    db = _connect()
    try:
        cur = db.execute(
            f'SELECT metric, (ts / ?) * ? AS b, {fn}(value) FROM samples WHERE server = ? AND metric IN ({marks}) AND ts >= ? AND ts <= ? '
            'GROUP BY metric, b ORDER BY b', (bucket, bucket, server, *metrics, since, until))
        for metric, ts, value in cur:
            out[metric].append([ts, round(value, 4)])
    finally:
        db.close()
    return out, bucket


def aggregate(server, metric, since, until, agg='avg'):
    """One number: the samples of `metric` between since and until combined by avg / min / max / sum (None: no samples)."""
    fn = {'avg': 'AVG', 'min': 'MIN', 'max': 'MAX', 'sum': 'SUM'}.get(agg, 'AVG')
    db = _connect()
    try:
        row = db.execute(f'SELECT {fn}(value) FROM samples WHERE server = ? AND metric = ? AND ts >= ? AND ts <= ?',
                         (server, metric, int(since), int(until))).fetchone()
    finally:
        db.close()
    return row[0] if row and row[0] is not None else None


def latest(server, max_age=None):
    """{metric: [ts, value]} - the newest sample of every metric (optionally only if recent)."""
    db = _connect()
    try:
        cur = db.execute('SELECT s.metric, s.ts, s.value FROM samples s JOIN (SELECT metric, MAX(ts) AS t FROM samples WHERE server = ? GROUP BY metric) m '
                         'ON s.metric = m.metric AND s.ts = m.t WHERE s.server = ?', (server, server))
        rows = {metric: [ts, value] for metric, ts, value in cur}
    finally:
        db.close()
    if max_age is not None:
        cutoff = time.time() - max_age
        rows = {k: v for k, v in rows.items() if v[0] >= cutoff}
    return rows


def purge(older_than_ts, server=None, exclude=()):
    """Removes samples older than the time: of every server (except `exclude`), or of one `server`."""
    db = _connect()
    try:
        if server:
            n = db.execute('DELETE FROM samples WHERE server = ? AND ts < ?', (server, int(older_than_ts))).rowcount
        elif exclude:
            marks = ','.join('?' * len(exclude))
            n = db.execute(f'DELETE FROM samples WHERE ts < ? AND server NOT IN ({marks})', (int(older_than_ts), *exclude)).rowcount
        else:
            n = db.execute('DELETE FROM samples WHERE ts < ?', (int(older_than_ts),)).rowcount
        db.commit()
        return n
    finally:
        db.close()


def server_info(server):
    """How much is kept for one server: {'samples', 'oldest', 'newest'}."""
    db = _connect()
    try:
        n, lo, hi = db.execute('SELECT count(*), min(ts), max(ts) FROM samples WHERE server = ?', (server,)).fetchone()
    finally:
        db.close()
    return {'samples': n or 0, 'oldest': lo, 'newest': hi}


def rename_server(old, new):
    db = _connect()
    try:
        db.execute('DELETE FROM samples WHERE server = ?', (new,))
        db.execute('UPDATE samples SET server = ? WHERE server = ?', (new, old))
        db.commit()
    finally:
        db.close()


def delete_server(name):
    db = _connect()
    try:
        db.execute('DELETE FROM samples WHERE server = ?', (name,))
        db.commit()
    finally:
        db.close()


def info():
    """Where the data is and how much there is (shown in the portal so nothing is a mystery)."""
    path = _path()
    db = _connect()
    try:
        count, oldest, newest = db.execute('SELECT COUNT(*), MIN(ts), MAX(ts) FROM samples').fetchone()
    finally:
        db.close()
    size = sum(os.path.getsize(p) for p in (path, path + '-wal') if os.path.exists(p))
    return {'path': path, 'bytes': size, 'samples': count, 'oldest': oldest, 'newest': newest}
