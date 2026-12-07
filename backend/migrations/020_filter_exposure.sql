CREATE TABLE filter_trials(
    code text PRIMARY KEY,
    room text NOT NULL REFERENCES darkrooms(code),
    current_serial text NOT NULL REFERENCES red_filters(serial),
    candidate_serial text NOT NULL REFERENCES red_filters(serial),
    paper_batch text NOT NULL REFERENCES paper_batches(batch),
    opened_by text NOT NULL REFERENCES users(username),
    CHECK(current_serial<>candidate_serial)
);
CREATE TABLE photometer_runs(
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trial text NOT NULL REFERENCES filter_trials(code),
    meter_ref text NOT NULL UNIQUE,
    blue numeric(9,4) NOT NULL CHECK(blue>=0),
    green numeric(9,4) NOT NULL CHECK(green>=0),
    red numeric(9,4) NOT NULL CHECK(red>=0),
    minutes numeric(6,2) NOT NULL CHECK(minutes>0)
);
CREATE TABLE paper_exposures(
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trial text NOT NULL REFERENCES filter_trials(code),
    meter_run bigint NOT NULL REFERENCES photometer_runs(id),
    control_ref text NOT NULL UNIQUE,
    exposed_ref text NOT NULL UNIQUE,
    control_density numeric(7,4) NOT NULL CHECK(control_density>=0),
    exposed_density numeric(7,4) NOT NULL CHECK(exposed_density>=0),
    inspected_by text NOT NULL REFERENCES users(username),
    CHECK(control_ref<>exposed_ref)
);
CREATE TABLE filter_releases(
    trial text PRIMARY KEY REFERENCES filter_trials(code),
    job_id bigint NOT NULL REFERENCES jobs(id),
    exposure bigint NOT NULL REFERENCES paper_exposures(id),
    seating_ref text NOT NULL UNIQUE,
    signed_by text NOT NULL REFERENCES users(username),
    signed_at timestamptz NOT NULL DEFAULT now()
);
