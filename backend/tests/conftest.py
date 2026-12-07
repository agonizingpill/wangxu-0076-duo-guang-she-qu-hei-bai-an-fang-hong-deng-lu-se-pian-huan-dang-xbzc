"""Pytest fixtures for allocation planner/API tests.

The integration tests use a real PostgreSQL DSN.  The bundled local validation
run uses the portable server on 127.0.0.1:15432; CI can provide DATABASE_URL.
Tests skip cleanly when no PostgreSQL is available.
"""

import os
import uuid

import pytest

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql://wangxu@127.0.0.1:15432/wangxu",
)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault(
    "JWT_SECRET",
    "allocation-integration-test-jwt-secret-at-least-32-chars",
)
os.environ.setdefault("PROJECT_ID", "wangxu-0076-test")
os.environ.setdefault("SEED_DEMO", "false")

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from core.access import issue  # noqa: E402
from core.passwords import encode_password  # noqa: E402


@pytest.fixture(scope="session")
def migrate_schema():
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=3) as conn:
            conn.execute("SELECT 1")
    except Exception:
        pytest.skip("PostgreSQL is not available for allocation integration tests")
    from core.bootstrap import migrate

    migrate()


@pytest.fixture()
def client():
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from main import app

    return TestClient(app, raise_server_exceptions=True)


@pytest.fixture()
def world(migrate_schema):
    suffix = uuid.uuid4().hex[:8]
    dsn = os.environ["DATABASE_URL"]
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        op_name = f"tst-alloc-op-{suffix}"
        viewer_name = f"tst-alloc-view-{suffix}"
        password = encode_password("test-password-123")
        conn.execute(
            "INSERT INTO users(username,password,role) VALUES (%s,%s,'operator')",
            (op_name, password),
        )
        conn.execute(
            "INSERT INTO users(username,password,role) VALUES (%s,%s,'viewer')",
            (viewer_name, password),
        )
        big_room = f"TST-BIG-{suffix}"
        small_room = f"TST-SMALL-{suffix}"
        frame = f"tst-frame-{suffix}"
        big_paper = f"TST-PB-BIG-{suffix}"
        small_paper = f"TST-PB-SMALL-{suffix}"
        shared = f"TST-SHARED-{suffix}"
        big_alt = f"TST-BIG-ALT-{suffix}"
        small_bad = f"TST-SMALL-BAD-{suffix}"
        small_alt = f"TST-SMALL-ALT-{suffix}"
        conn.execute(
            "INSERT INTO darkrooms(code,location,frame_family) VALUES "
            "(%s,'test big',%s),(%s,'test small',%s)",
            (big_room, frame, small_room, frame),
        )
        conn.execute(
            "INSERT INTO paper_batches(batch,paper_class) VALUES "
            "(%s,'graded_fb'),(%s,'vc_rc')",
            (big_paper, small_paper),
        )
        conn.execute(
            "INSERT INTO red_filters(serial,frame_family,inventory_ref) VALUES "
            "(%s,%s,%s),(%s,%s,%s),(%s,%s,%s),(%s,%s,%s)",
            (
                shared,
                frame,
                f"INV-SHARED-{suffix}",
                big_alt,
                frame,
                f"INV-BIGALT-{suffix}",
                small_bad,
                frame,
                f"INV-SMALLBAD-{suffix}",
                small_alt,
                frame,
                f"INV-SMALLALT-{suffix}",
            ),
        )
        operator = conn.execute(
            "SELECT id,username,role FROM users WHERE username=%s",
            (op_name,),
        ).fetchone()
        viewer = conn.execute(
            "SELECT id,username,role FROM users WHERE username=%s",
            (viewer_name,),
        ).fetchone()
        conn.commit()

        headers = {"Authorization": f"Bearer {issue(operator)}"}
        viewer_headers = {"Authorization": f"Bearer {issue(viewer)}"}
        data = {
            "suffix": suffix,
            "code": f"ALLOC-TST-{suffix}",
            "big_room": big_room,
            "small_room": small_room,
            "frame": frame,
            "big_paper": big_paper,
            "small_paper": small_paper,
            "shared": shared,
            "big_alt": big_alt,
            "small_bad": small_bad,
            "small_alt": small_alt,
            "headers": headers,
            "viewer_headers": viewer_headers,
            "operator": operator,
            "viewer": viewer,
        }
        try:
            yield data
        finally:
            with psycopg.connect(dsn, row_factory=dict_row) as cleanup:
                cleanup.execute(
                    "DELETE FROM allocation_rounds WHERE code LIKE %s",
                    (f"ALLOC-TST-{suffix}%",),
                )
                cleanup.execute(
                    "DELETE FROM red_filters WHERE serial LIKE %s", (f"TST-%-{suffix}",)
                )
                cleanup.execute(
                    "DELETE FROM darkrooms WHERE code LIKE %s", (f"TST-%-{suffix}",)
                )
                cleanup.execute(
                    "DELETE FROM paper_batches WHERE batch LIKE %s",
                    (f"TST-PB-%-{suffix}",),
                )
                cleanup.execute(
                    "DELETE FROM users WHERE username LIKE %s",
                    (f"tst-alloc-%-{suffix}",),
                )
                cleanup.commit()
