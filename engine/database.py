"""Export the demo snapshot to SQLite and load it through the engine's state contract."""

import argparse
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .fixtures import make_demo_state


ENGINE_DIR = Path(__file__).resolve().parent
DEFAULT_DATABASE = ENGINE_DIR / 'data' / 'demo.sqlite3'
SHIFT_COLUMNS = ('id', 'employee_id', 'store_id', 'role', 'status', 'start_at', 'end_at')
TABLES = {
    'stores': ('id', 'name', 'kind', 'employee_count'),
    'employees': ('id', 'name', 'employment_type', 'store_id', 'hourly_rate'),
    'shifts': SHIFT_COLUMNS,
    'worked_time': ('employee_id', 'start_at', 'end_at'),
    'leaves': ('id', 'employee_id', 'start_at', 'end_at', 'reason', 'source_message', 'status', 'submitted_at'),
}


def _insert(db, table, columns, rows):
    placeholders = ', '.join('?' for _ in columns)
    db.executemany('INSERT INTO %s (%s) VALUES (%s)' % (table, ', '.join(columns), placeholders),
                   (tuple(row[column] for column in columns) for row in rows))


def _populate(db, state):
    for table, columns in TABLES.items():
        _insert(db, table, columns, state[table])
    for employee in state['employees']:
        eid = employee['id']
        db.executemany('INSERT INTO employee_qualifications VALUES (?, ?, ?)',
                       ((eid, kind, value) for kind in ('skills', 'certifications') for value in employee[kind]))
        db.executemany('INSERT INTO employee_availability VALUES (?, ?, ?)',
                       ((eid, row['start_at'], row['end_at']) for row in employee['availability']))
    db.executemany('INSERT INTO leave_affected_shifts VALUES (?, ?)',
                   ((leave['id'], sid) for leave in state['leaves'] for sid in leave['affected_shift_ids']))
    rules = dict(state['rules'])
    for window_id, window in enumerate(rules.pop('coverage_requirements'), 1):
        db.execute('INSERT INTO coverage_windows VALUES (?, ?, ?, ?)',
                   (window_id, window['store_id'], window['start_at'], window['end_at']))
        db.executemany('INSERT INTO coverage_requirements VALUES (?, ?, ?)',
                       ((window_id, role, count) for role, count in window['required'].items()))
    snapshots = dict(state['snapshots'])
    for stage in ('original', 'after_leave'):
        _insert(db, 'snapshot_shifts', ('stage',) + SHIFT_COLUMNS,
                (dict(row, stage=stage) for row in snapshots.pop(stage)))
    settings = {key: value for key, value in state.items() if key not in TABLES}
    settings.update(rules=rules, snapshots=snapshots)
    db.executemany('INSERT INTO scenario_settings VALUES (?, ?)',
                   ((key, json.dumps(value, ensure_ascii=False)) for key, value in settings.items()))


def build_demo_database(path=DEFAULT_DATABASE, *, replace=False):
    """Write a complete fresh demo database. Replacing a file requires explicit opt-in."""
    path = Path(path)
    if path.exists() and not replace:
        raise FileExistsError('数据库已存在：%s' % path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='sqlite-build-', dir=str(path.parent)) as work:
        staging = Path(work) / 'demo.sqlite3'
        with closing(sqlite3.connect(str(staging))) as db:
            db.executescript((ENGINE_DIR / 'schema.sql').read_text(encoding='utf-8'))
            with db:
                _populate(db, make_demo_state())
        if replace:
            os.replace(str(staging), str(path))
        else:
            # Publish only after committing; linking fails if the destination appeared during build.
            os.link(str(staging), str(path))
    return path


def load_demo_state(path=DEFAULT_DATABASE):
    """Read a SQLite snapshot into the structured state consumed by engine.api."""
    uri = Path(path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        if db.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise ValueError('不支持的模拟数据库版本')
        db.execute('BEGIN')
        state = {row['key']: json.loads(row['value_json'])
                 for row in db.execute('SELECT key, value_json FROM scenario_settings')}
        for table, columns in TABLES.items():
            state[table] = [dict(row) for row in db.execute(
                'SELECT %s FROM %s ORDER BY rowid' % (', '.join(columns), table))]
        employees = {row['id']: row for row in state['employees']}
        for employee in employees.values():
            employee.update(skills=[], certifications=[], availability=[])
        for employee_id, kind, value in db.execute(
                'SELECT employee_id, kind, value FROM employee_qualifications ORDER BY rowid'):
            employees[employee_id][kind].append(value)
        for eid, start, end in db.execute(
                'SELECT employee_id, start_at, end_at FROM employee_availability ORDER BY rowid'):
            employees[eid]['availability'].append(dict(start_at=start, end_at=end))
        leaves = {row['id']: row for row in state['leaves']}
        for leave in leaves.values():
            leave['affected_shift_ids'] = []
        for lid, sid in db.execute('SELECT leave_id, shift_id FROM leave_affected_shifts ORDER BY rowid'):
            leaves[lid]['affected_shift_ids'].append(sid)
        windows = {}
        for window_id, store_id, start, end in db.execute(
                'SELECT id, store_id, start_at, end_at FROM coverage_windows ORDER BY id'):
            windows[window_id] = dict(store_id=store_id, start_at=start, end_at=end, required={})
        for wid, role, minimum in db.execute(
                'SELECT window_id, role, minimum_staff FROM coverage_requirements ORDER BY rowid'):
            windows[wid]['required'][role] = minimum
        state['rules']['coverage_requirements'] = list(windows.values())
        for stage in ('original', 'after_leave'):
            state['snapshots'][stage] = [dict(row) for row in db.execute(
                'SELECT %s FROM snapshot_shifts WHERE stage = ? ORDER BY rowid' % ', '.join(SHIFT_COLUMNS),
                (stage,))]
        return state


def main():
    parser = argparse.ArgumentParser(description='生成当前 400 人排班场景的 SQLite 数据库')
    parser.add_argument('--output', type=Path, default=DEFAULT_DATABASE)
    parser.add_argument('--replace', action='store_true', help='覆盖已有的数据库')
    args = parser.parse_args()
    try:
        path = build_demo_database(args.output, replace=args.replace)
    except FileExistsError as error:
        parser.exit(2, '%s\n' % error)
    print(path)


if __name__ == '__main__':
    main()
