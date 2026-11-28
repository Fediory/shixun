PRAGMA foreign_keys = ON;
PRAGMA user_version = 1;

CREATE TABLE scenario_settings (
    key TEXT PRIMARY KEY NOT NULL,
    value_json TEXT NOT NULL
);

CREATE TABLE stores (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    employee_count INTEGER NOT NULL CHECK (employee_count >= 0)
);

CREATE TABLE employees (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    employment_type TEXT NOT NULL CHECK (employment_type IN ('full_time', 'part_time', 'intern')),
    store_id TEXT NOT NULL REFERENCES stores(id),
    hourly_rate INTEGER NOT NULL CHECK (hourly_rate >= 0)
);
CREATE INDEX employees_store ON employees(store_id);

CREATE TABLE employee_qualifications (
    employee_id TEXT NOT NULL REFERENCES employees(id),
    kind TEXT NOT NULL CHECK (kind IN ('skills', 'certifications')),
    value TEXT NOT NULL,
    PRIMARY KEY (employee_id, kind, value)
);

CREATE TABLE employee_availability (
    employee_id TEXT NOT NULL REFERENCES employees(id),
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    PRIMARY KEY (employee_id, start_at, end_at)
);

CREATE TABLE shifts (
    id TEXT PRIMARY KEY NOT NULL,
    employee_id TEXT NOT NULL REFERENCES employees(id),
    store_id TEXT NOT NULL REFERENCES stores(id),
    role TEXT NOT NULL,
    status TEXT NOT NULL,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL
);
CREATE INDEX shifts_store_start ON shifts(store_id, start_at);
CREATE INDEX shifts_employee_start ON shifts(employee_id, start_at);

CREATE TABLE worked_time (
    employee_id TEXT NOT NULL REFERENCES employees(id),
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    PRIMARY KEY (employee_id, start_at, end_at)
);

CREATE TABLE leaves (
    id TEXT PRIMARY KEY NOT NULL,
    employee_id TEXT NOT NULL REFERENCES employees(id),
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    source_message TEXT NOT NULL,
    status TEXT NOT NULL,
    submitted_at TEXT NOT NULL
);

CREATE TABLE leave_affected_shifts (
    leave_id TEXT NOT NULL REFERENCES leaves(id),
    shift_id TEXT NOT NULL REFERENCES shifts(id),
    PRIMARY KEY (leave_id, shift_id)
);

CREATE TABLE coverage_windows (
    id INTEGER PRIMARY KEY,
    store_id TEXT NOT NULL REFERENCES stores(id),
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL
);

CREATE TABLE coverage_requirements (
    window_id INTEGER NOT NULL REFERENCES coverage_windows(id),
    role TEXT NOT NULL,
    minimum_staff INTEGER NOT NULL CHECK (minimum_staff >= 0),
    PRIMARY KEY (window_id, role)
);

CREATE TABLE snapshot_shifts (
    stage TEXT NOT NULL CHECK (stage IN ('original', 'after_leave')),
    id TEXT NOT NULL,
    employee_id TEXT NOT NULL REFERENCES employees(id),
    store_id TEXT NOT NULL REFERENCES stores(id),
    role TEXT NOT NULL,
    status TEXT NOT NULL,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    PRIMARY KEY (stage, id, start_at, end_at)
);
