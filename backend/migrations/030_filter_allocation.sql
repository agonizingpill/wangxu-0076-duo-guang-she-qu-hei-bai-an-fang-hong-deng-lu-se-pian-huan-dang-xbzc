-- 两间暗房同班分片：轮次、班级请求、逐序号有效预测快照与领取状态（规则增补 030）。
-- 分配是纯二分匹配；数据库用咨询锁和部分唯一索引保证并发提交时同一序号只给一个班。

CREATE TABLE allocation_rounds (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL UNIQUE,
    lesson_ref text,
    status text NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'allocated', 'partial', 'closed', 'cancelled')),
    policy text NOT NULL DEFAULT 'coverage_then_class_size_weighted_margin',
    idempotency_key text UNIQUE,
    created_by text REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE allocation_requests (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    round_id bigint NOT NULL REFERENCES allocation_rounds(id) ON DELETE CASCADE,
    request_code text UNIQUE,
    room text NOT NULL REFERENCES darkrooms(code),
    class_code text,
    class_name text,
    class_size integer NOT NULL CHECK (class_size BETWEEN 1 AND 100000),
    priority integer NOT NULL DEFAULT 0 CHECK (priority BETWEEN -10000 AND 10000),
    paper_batch text NOT NULL REFERENCES paper_batches(batch),
    status text NOT NULL DEFAULT 'submitted'
        CHECK (status IN ('submitted', 'allocated', 'claimed', 'unassigned', 'withdrawn')),
    idempotency_key text UNIQUE,
    submitted_by text REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (round_id, room)
);

CREATE TABLE allocation_observations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_id bigint NOT NULL REFERENCES allocation_requests(id) ON DELETE CASCADE,
    serial text NOT NULL REFERENCES red_filters(serial),
    source text NOT NULL
        CHECK (source IN ('submission', 'meter', 'retest', 'job', 'catalog', 'reported')),
    meter_ref text UNIQUE,
    blue numeric(9,4) CHECK (blue IS NULL OR blue >= 0),
    green numeric(9,4) CHECK (green IS NULL OR green >= 0),
    red numeric(9,4) CHECK (red IS NULL OR red >= 0),
    minutes numeric(6,2) CHECK (minutes IS NULL OR minutes > 0),
    predicted_fog numeric(8,6) CHECK (predicted_fog IS NULL OR predicted_fog >= 0),
    training_rmse numeric(8,7) CHECK (training_rmse IS NULL OR training_rmse >= 0),
    fog_limit numeric(8,6) NOT NULL DEFAULT 0.050
        CHECK (fog_limit >= 0),
    margin numeric(9,6),
    qualified boolean NOT NULL DEFAULT false,
    effective boolean NOT NULL DEFAULT true,
    reason text,
    method text,
    sample_count integer CHECK (sample_count IS NULL OR sample_count >= 0),
    training_sha256 text,
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    superseded_at timestamptz
);

CREATE INDEX allocation_observations_request_serial_idx
    ON allocation_observations(request_id, serial, id DESC);

CREATE TABLE allocation_assignments (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    round_id bigint NOT NULL REFERENCES allocation_rounds(id) ON DELETE CASCADE,
    request_id bigint NOT NULL REFERENCES allocation_requests(id) ON DELETE CASCADE,
    serial text NOT NULL REFERENCES red_filters(serial),
    observation_id bigint REFERENCES allocation_observations(id),
    status text NOT NULL DEFAULT 'allocated'
        CHECK (status IN ('allocated', 'claimed', 'withdrawn')),
    recheck_required boolean NOT NULL DEFAULT false,
    withdraw_reason text,
    claim_ref text UNIQUE,
    assigned_by text REFERENCES users(username),
    claimed_by text REFERENCES users(username),
    assigned_at timestamptz NOT NULL DEFAULT now(),
    claimed_at timestamptz,
    withdrawn_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 每个班在一轮中至多有一个有效分片；每个序号在全局至多有一个未撤回分片。
CREATE UNIQUE INDEX allocation_active_request_ux
    ON allocation_assignments(request_id)
    WHERE status IN ('allocated', 'claimed');

CREATE UNIQUE INDEX allocation_active_serial_ux
    ON allocation_assignments(serial)
    WHERE status IN ('allocated', 'claimed');

CREATE INDEX allocation_assignments_round_idx
    ON allocation_assignments(round_id, id);

CREATE TABLE allocation_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    round_id bigint NOT NULL REFERENCES allocation_rounds(id) ON DELETE CASCADE,
    request_id bigint REFERENCES allocation_requests(id) ON DELETE CASCADE,
    assignment_id bigint REFERENCES allocation_assignments(id) ON DELETE CASCADE,
    event_type text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    actor text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX allocation_events_round_idx ON allocation_events(round_id, id);
