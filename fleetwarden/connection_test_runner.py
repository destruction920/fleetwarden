"""
Connection tests: a short checklist of what has to work, each step ok, failed (with a diagnosis: what happened
and how to fix it) or skipped.
"""
from . import diagnosis, ops, transport

STAGES = [
    ('reach', 'Connect to the server', 'Log in and run a command.'),
    ('privilege', 'Switch to the service account', 'Become the account that owns the database.'),
    ('client', 'Find the database client', 'Locate psql / mysql / mariadb.'),
    ('service', 'Find the database service', 'Locate the system service that runs the database.'),
]
def _tail(text, lines=6):
    return '\n'.join(text.splitlines()[-lines:])


def _result(rows, output, stage_defs=None):
    labels = {s: (label, d) for s, label, d in (stage_defs or STAGES)}
    stages = [{'id': s, 'label': labels[s][0], 'description': labels[s][1], 'status': st, 'detail': detail, 'diagnosis': d}
              for s, st, detail, d in rows]
    first = next((s for s in stages if s['status'] == 'fail'), None)
    return {'ok': first is None and all(s['status'] == 'ok' for s in stages), 'stages': stages,
            'failed_stage': first['id'] if first else None,
            'diagnosis': first['diagnosis'] if first else None, 'output': output}


def run_native_test(server, context=None):
    """The four-step checklist, run natively over whatever transport the server uses."""
    method = server['connection']
    rows, failed = [], False
    try:
        with transport.open_for_server(server, connect_timeout=10) as t:
            produced = {}
            for stage, ok, detail in ops.connection_stages(t, ops.Context(server)):
                produced[stage] = (ok, detail)
    except transport.TransportError as exc:
        produced = {'reach': (False, exc.text)}
    for stage, _label, _desc in STAGES:
        found = produced.get(stage)
        if failed or found is None:
            rows.append((stage, 'skipped', '', None))
        elif found[0]:
            rows.append((stage, 'ok', '', None))
        else:
            rows.append((stage, 'fail', found[1], diagnosis.diagnose(found[1], method, context)))
            failed = True
    return _result(rows, [])
