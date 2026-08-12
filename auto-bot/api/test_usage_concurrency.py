# api/test_usage_concurrency.py
#
# Proves consume_units() actually serializes the extension's concurrent scrub
# fan-out (SCRUB_CONCURRENCY_LIMIT = 3 in extension/panel.js) against a REAL
# PostgreSQL server. A mocked Supabase client cannot demonstrate row locking —
# it would only assert that a mock returns what the test told it to.
#
# Spins up a throwaway cluster with initdb on a spare port, applies
# api/sql/20260810_usage_limits.sql, runs the tests, then stops and deletes it.
# Nothing touches any pre-existing cluster: separate data directory, separate
# port, trust auth, no credentials required.
#
# Skips cleanly if the PostgreSQL binaries or psycopg2 are unavailable.
#
# Run: python -m pytest api/test_usage_concurrency.py -v -s

import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest

psycopg2 = pytest.importorskip("psycopg2", reason="psycopg2 not installed")

PG_PORT = 55432
# Applied in filename order, as they are against the live database.
MIGRATIONS = sorted((Path(__file__).parent / "sql").glob("*.sql"))


def _find_pg_bin(name: str):
    """Locate a PostgreSQL binary on PATH or in the standard Windows install."""
    found = shutil.which(name)
    if found:
        return found
    for base in sorted(Path("C:/Program Files/PostgreSQL").glob("*/bin"), reverse=True):
        cand = base / f"{name}.exe"
        if cand.exists():
            return str(cand)
    return None


INITDB = _find_pg_bin("initdb")
PG_CTL = _find_pg_bin("pg_ctl")
POSTGRES = _find_pg_bin("postgres")

pytestmark = pytest.mark.skipif(
    not (INITDB and POSTGRES),
    reason="PostgreSQL binaries (initdb/postgres) not found",
)


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) != 0


# Minimal stand-in for the production users table (CLAUDE.md: custom table,
# not Supabase Auth). The migration is additive to whatever already exists, so
# the test has to supply the base table it extends.
BOOTSTRAP_USERS = """
CREATE TABLE users (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email              text UNIQUE NOT NULL,
  password_hash      text,
  tier               text NOT NULL DEFAULT 'no_tier',
  stripe_customer_id text,
  created_at         timestamptz NOT NULL DEFAULT now()
);
"""

# Negative control. Deliberately WITHOUT `FOR UPDATE`, with a sleep widening
# the read→write window, i.e. the naive select-then-update the design doc warns
# about. If the test harness is sound, this one must over-grant.
NAIVE_FN = """
CREATE OR REPLACE FUNCTION consume_units_naive(
  p_email text, p_feature text, p_units integer,
  p_allowance integer, p_period_start timestamptz
) RETURNS jsonb
LANGUAGE plpgsql
AS $fn$
DECLARE
  v_user_id uuid;
  v_used    integer;
BEGIN
  SELECT id INTO v_user_id FROM users WHERE email = p_email;   -- no lock
  SELECT units_used INTO v_used FROM usage_periods
   WHERE user_id = v_user_id AND feature = p_feature AND period_start = p_period_start;

  PERFORM pg_sleep(0.30);   -- widen the race window

  IF v_used + p_units <= p_allowance THEN
    UPDATE usage_periods SET units_used = v_used + p_units
     WHERE user_id = v_user_id AND feature = p_feature AND period_start = p_period_start;
    RETURN jsonb_build_object('granted', true);
  END IF;
  RETURN jsonb_build_object('granted', false);
END;
$fn$;
"""


@pytest.fixture(scope="module")
def pg_dsn():
    """Throwaway PostgreSQL cluster; torn down unconditionally."""
    if not _port_free(PG_PORT):
        pytest.skip(f"port {PG_PORT} already in use")

    tmp = tempfile.mkdtemp(prefix="autobot_pgtest_")
    datadir = os.path.join(tmp, "data")
    logfile = os.path.join(tmp, "pg.log")
    proc = None
    log_fh = None

    try:
        init = subprocess.run(
            [INITDB, "-D", datadir, "-U", "postgres", "--auth=trust",
             "--encoding=UTF8", "--no-sync"],
            capture_output=True, text=True,
        )
        if init.returncode != 0:
            pytest.skip(f"initdb failed: {init.stderr[-400:]}")

        # Launch the postmaster directly rather than via `pg_ctl start -w`:
        # on Windows pg_ctl can fail to return even once the server is
        # accepting connections, hanging the run. Readiness is polled below.
        log_fh = open(logfile, "w")
        proc = subprocess.Popen(
            [POSTGRES, "-D", datadir, "-p", str(PG_PORT), "-h", "127.0.0.1", "-F"],
            stdout=log_fh, stderr=subprocess.STDOUT,
        )

        dsn = f"host=127.0.0.1 port={PG_PORT} user=postgres dbname=postgres"

        # Wait for readiness.
        deadline = time.time() + 45
        while True:
            if proc.poll() is not None:
                log = Path(logfile).read_text()[-600:] if Path(logfile).exists() else ""
                pytest.skip(f"postgres exited early (rc={proc.returncode}): {log}")
            try:
                psycopg2.connect(dsn, connect_timeout=2).close()
                break
            except Exception:
                if time.time() > deadline:
                    log = Path(logfile).read_text()[-600:] if Path(logfile).exists() else ""
                    pytest.skip(f"postgres never became ready: {log}")
                time.sleep(0.3)

        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(BOOTSTRAP_USERS)
            for migration in MIGRATIONS:
                cur.execute(migration.read_text())
            cur.execute(NAIVE_FN)
        conn.close()

        yield dsn

    finally:
        # `pg_ctl stop` shuts the whole postmaster tree down cleanly (unlike
        # start, it does return); fall back to killing the process directly.
        if proc is not None and proc.poll() is None:
            if PG_CTL:
                subprocess.run([PG_CTL, "-D", datadir, "-m", "immediate", "-w", "-t", "30", "stop"],
                               capture_output=True, text=True)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:      # pragma: no cover
                proc.kill()
                proc.wait(timeout=10)
        if log_fh is not None:
            try:
                log_fh.close()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture
def db(pg_dsn):
    """Fresh user + empty usage tables for each test."""
    conn = psycopg2.connect(pg_dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("TRUNCATE usage_ledger, usage_periods CASCADE;")
        cur.execute("DELETE FROM users;")
    yield conn, pg_dsn
    conn.close()


def _seed(conn, email="racer@test.com", tier="standard", credits=0):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (email, tier, scrub_credits_balance) VALUES (%s,%s,%s) RETURNING id;",
            (email, tier, credits),
        )
        return cur.fetchone()[0]


PERIOD_START = "2026-08-01T00:00:00+00:00"
PERIOD_END = "2026-09-01T00:00:00+00:00"


def _fire_concurrently(dsn, sql, args_list, n=3):
    """Run n calls on n separate connections, released simultaneously."""
    barrier = threading.Barrier(n)
    results, errors = [], []
    lock = threading.Lock()

    def worker(args):
        try:
            c = psycopg2.connect(dsn)
            c.autocommit = True
            with c.cursor() as cur:
                barrier.wait(timeout=30)      # all threads start together
                cur.execute(sql, args)
                out = cur.fetchone()[0]
            c.close()
            with lock:
                results.append(out)
        except Exception as e:                # pragma: no cover
            with lock:
                errors.append(e)

    threads = [threading.Thread(target=worker, args=(a,)) for a in args_list[:n]]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, f"worker errors: {errors}"
    return results


CONSUME_SQL = """
SELECT consume_units(%s, 'scrub', %s, %s, %s::timestamptz, %s::timestamptz, %s, %s);
"""


class TestConcurrentConsume:

    def test_three_concurrent_scrubs_against_one_unit_grant_exactly_one(self, db):
        """
        The real race: allowance = 1, the panel fires 3 scrubs at once.
        Exactly one must be granted. This is the case a naive
        select-then-update gets wrong.
        """
        conn, dsn = db
        _seed(conn)

        args = [("racer@test.com", 1, 1, PERIOD_START, PERIOD_END, False, f"req-{i}")
                for i in range(3)]
        results = _fire_concurrently(dsn, CONSUME_SQL, args, n=3)

        granted = [r for r in results if r.get("granted")]
        denied = [r for r in results if not r.get("granted")]

        print(f"\n  [allowance=1, 3 concurrent] granted={len(granted)} denied={len(denied)}")
        for r in results:
            print(f"    {r.get('granted')!s:<5} source={r.get('source')} "
                  f"used={r.get('allowance_used')} remaining={r.get('allowance_remaining')} "
                  f"block={r.get('block_reason')}")

        assert len(granted) == 1, f"expected exactly 1 grant, got {len(granted)}"
        assert len(denied) == 2
        assert all(d.get("block_reason") == "quota_exhausted" for d in denied)

        with conn.cursor() as cur:
            cur.execute("SELECT units_used FROM usage_periods WHERE feature='scrub';")
            assert cur.fetchone()[0] == 1, "units_used must not exceed the allowance"
            cur.execute("SELECT count(*) FROM usage_ledger WHERE reason='consume';")
            assert cur.fetchone()[0] == 1, "exactly one consume row"

    def test_naive_implementation_overgrants_proving_the_test_detects_it(self, db):
        """
        Negative control. The same race against a function without FOR UPDATE
        must over-grant — otherwise the test above proves nothing.
        """
        conn, dsn = db
        user_id = _seed(conn)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO usage_periods (user_id, feature, period_start, period_end, units_used)"
                " VALUES (%s,'scrub',%s::timestamptz,%s::timestamptz,0);",
                (user_id, PERIOD_START, PERIOD_END),
            )

        naive_sql = "SELECT consume_units_naive(%s,'scrub',%s,%s,%s::timestamptz);"
        args = [("racer@test.com", 1, 1, PERIOD_START) for _ in range(3)]
        results = _fire_concurrently(dsn, naive_sql, args, n=3)

        granted = [r for r in results if r.get("granted")]
        with conn.cursor() as cur:
            cur.execute("SELECT units_used FROM usage_periods WHERE feature='scrub';")
            used = cur.fetchone()[0]

        print(f"\n  [NEGATIVE CONTROL, no FOR UPDATE] granted={len(granted)}/3, units_used={used}")

        assert len(granted) > 1, (
            "the unlocked implementation should over-grant; if it does not, the "
            "harness is not actually racing and the locking test is vacuous"
        )

    def test_allowance_exhausts_then_credits_take_over(self, db):
        """Allowance is spent before credits, and credits cover the overflow."""
        conn, dsn = db
        _seed(conn, credits=2)

        args = [("racer@test.com", 1, 1, PERIOD_START, PERIOD_END, True, f"mix-{i}")
                for i in range(3)]
        results = _fire_concurrently(dsn, CONSUME_SQL, args, n=3)

        sources = sorted(r.get("source") or "denied" for r in results)
        print(f"\n  [allowance=1 + 2 credits, 3 concurrent] sources={sources}")

        assert all(r.get("granted") for r in results), "all three should be served"
        assert sources == ["allowance", "credits", "credits"]

        with conn.cursor() as cur:
            cur.execute("SELECT scrub_credits_balance FROM users;")
            assert cur.fetchone()[0] == 0, "both credits spent, never negative"
            cur.execute("SELECT units_used FROM usage_periods;")
            assert cur.fetchone()[0] == 1

    def test_credits_not_touched_when_not_allowed(self, db):
        """p_allow_credits=false (no active subscription) leaves the balance alone."""
        conn, dsn = db
        _seed(conn, credits=5)

        args = [("racer@test.com", 1, 0, PERIOD_START, PERIOD_END, False, "nocred-1")]
        results = _fire_concurrently(dsn, CONSUME_SQL, args, n=1)

        assert results[0].get("granted") is False
        with conn.cursor() as cur:
            cur.execute("SELECT scrub_credits_balance FROM users;")
            assert cur.fetchone()[0] == 5

    def test_same_request_id_replays_instead_of_double_charging(self, db):
        """A client retry with the same request_id must not charge twice."""
        conn, dsn = db
        _seed(conn)

        sql_args = ("racer@test.com", 1, 10, PERIOD_START, PERIOD_END, False, "retry-me")
        with conn.cursor() as cur:
            cur.execute(CONSUME_SQL, sql_args)
            first = cur.fetchone()[0]
            cur.execute(CONSUME_SQL, sql_args)
            second = cur.fetchone()[0]

        print(f"\n  [idempotency] first={first.get('granted')}/{first.get('allowance_used')} "
              f"second={second.get('granted')}/{second.get('allowance_used')} "
              f"replayed={second.get('replayed')}")

        assert first["granted"] is True and second["granted"] is True
        assert second.get("replayed") is True
        assert second["allowance_used"] == first["allowance_used"]

        with conn.cursor() as cur:
            cur.execute("SELECT units_used FROM usage_periods;")
            assert cur.fetchone()[0] == 1, "charged once despite two calls"

    def test_concurrent_retries_of_one_request_id_charge_once(self, db):
        """Three simultaneous retries of the same request_id → one charge."""
        conn, dsn = db
        _seed(conn)

        args = [("racer@test.com", 1, 10, PERIOD_START, PERIOD_END, False, "same-id")
                for _ in range(3)]
        results = _fire_concurrently(dsn, CONSUME_SQL, args, n=3)

        assert all(r.get("granted") for r in results)
        with conn.cursor() as cur:
            cur.execute("SELECT units_used FROM usage_periods;")
            used = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM usage_ledger WHERE reason='consume';")
            rows = cur.fetchone()[0]
        print(f"\n  [3 concurrent retries, same request_id] units_used={used} ledger_rows={rows}")
        assert used == 1 and rows == 1


GRANT_SQL = "SELECT grant_units(%s,'scrub',%s,%s,%s,%s);"


class TestGrant:

    def test_purchase_adds_credits_and_writes_a_ledger_row(self, db):
        conn, dsn = db
        _seed(conn, credits=0)
        with conn.cursor() as cur:
            cur.execute(GRANT_SQL,
                        ("racer@test.com", 200, "pack_medium", "evt_1", "cs_1"))
            out = cur.fetchone()[0]
            cur.execute("SELECT scrub_credits_balance FROM users;")
            balance = cur.fetchone()[0]
            cur.execute("SELECT source, reason, units_delta, pack_id "
                        "FROM usage_ledger WHERE stripe_event_id='evt_1';")
            row = cur.fetchone()

        print(f"\n  [grant] {out} balance={balance} ledger={row}")
        assert out["granted"] is True and out["credits_balance"] == 200
        assert balance == 200
        assert row == ("purchase", "pack_purchase", 200, "pack_medium")

    def test_replayed_stripe_event_does_not_double_grant(self, db):
        """Stripe retries on timeout; Render cold starts make that routine."""
        conn, dsn = db
        _seed(conn, credits=0)
        with conn.cursor() as cur:
            cur.execute(GRANT_SQL, ("racer@test.com", 50, "pack_small", "evt_dup", "cs_1"))
            first = cur.fetchone()[0]
            cur.execute(GRANT_SQL, ("racer@test.com", 50, "pack_small", "evt_dup", "cs_1"))
            second = cur.fetchone()[0]
            cur.execute("SELECT scrub_credits_balance FROM users;")
            balance = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM usage_ledger WHERE reason='pack_purchase';")
            rows = cur.fetchone()[0]

        print(f"\n  [grant replay] first={first['granted']} second={second} "
              f"balance={balance} ledger_rows={rows}")
        assert first["granted"] is True
        assert second["granted"] is False
        assert second["block_reason"] == "already_granted"
        assert balance == 50, "credited exactly once"
        assert rows == 1

    def test_three_concurrent_deliveries_of_one_event_grant_once(self, db):
        """The real Stripe failure mode: the same event delivered in parallel."""
        conn, dsn = db
        _seed(conn, credits=0)

        args = [("racer@test.com", 100, "pack_medium", "evt_race", "cs_race")
                for _ in range(3)]
        results = _fire_concurrently(dsn, GRANT_SQL, args, n=3)

        granted = [r for r in results if r.get("granted")]
        with conn.cursor() as cur:
            cur.execute("SELECT scrub_credits_balance FROM users;")
            balance = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM usage_ledger WHERE reason='pack_purchase';")
            rows = cur.fetchone()[0]

        print(f"\n  [grant, 3 concurrent same event] granted={len(granted)}/3 "
              f"balance={balance} ledger_rows={rows}")
        assert len(granted) == 1
        assert balance == 100 and rows == 1

    def test_granted_credits_are_immediately_spendable(self, db):
        """End to end: purchase then scrub with allowance already exhausted."""
        conn, dsn = db
        _seed(conn, credits=0)
        with conn.cursor() as cur:
            cur.execute(GRANT_SQL, ("racer@test.com", 2, "pack_small", "evt_2", "cs_2"))
            cur.execute(CONSUME_SQL,
                        ("racer@test.com", 1, 0, PERIOD_START, PERIOD_END, True, "spend-1"))
            spent = cur.fetchone()[0]
            cur.execute("SELECT scrub_credits_balance FROM users;")
            balance = cur.fetchone()[0]

        print(f"\n  [grant then spend] source={spent['source']} balance={balance}")
        assert spent["granted"] is True and spent["source"] == "credits"
        assert balance == 1

    def test_unknown_user_is_not_granted(self, db):
        conn, dsn = db
        with conn.cursor() as cur:
            cur.execute(GRANT_SQL, ("ghost@test.com", 50, "pack_small", "evt_3", "cs_3"))
            out = cur.fetchone()[0]
        assert out["granted"] is False
        assert out["block_reason"] == "user_not_found"

    def test_non_positive_units_raise(self, db):
        conn, dsn = db
        _seed(conn)
        with pytest.raises(psycopg2.Error):
            with conn.cursor() as cur:
                cur.execute(GRANT_SQL, ("racer@test.com", 0, "pack_small", "evt_4", "cs_4"))


class TestRefund:

    def test_refund_returns_allowance_and_is_not_repeatable(self, db):
        conn, dsn = db
        _seed(conn)
        with conn.cursor() as cur:
            cur.execute(CONSUME_SQL,
                        ("racer@test.com", 1, 10, PERIOD_START, PERIOD_END, False, "boom"))
            cur.execute("SELECT units_used FROM usage_periods;")
            assert cur.fetchone()[0] == 1

            cur.execute("SELECT refund_units('racer@test.com','scrub','boom','refund_error');")
            first = cur.fetchone()[0]
            cur.execute("SELECT units_used FROM usage_periods;")
            after = cur.fetchone()[0]

            cur.execute("SELECT refund_units('racer@test.com','scrub','boom','refund_error');")
            second = cur.fetchone()[0]

        print(f"\n  [refund allowance] first={first} units_after={after} second={second}")
        assert first["refunded"] is True
        assert after == 0
        assert second["refunded"] is False
        assert second["block_reason"] == "already_refunded"

    def test_refund_returns_credits_to_balance(self, db):
        conn, dsn = db
        _seed(conn, credits=3)
        with conn.cursor() as cur:
            # allowance 0 forces the credit path
            cur.execute(CONSUME_SQL,
                        ("racer@test.com", 1, 0, PERIOD_START, PERIOD_END, True, "credit-fail"))
            charged = cur.fetchone()[0]
            assert charged["source"] == "credits"

            cur.execute("SELECT scrub_credits_balance FROM users;")
            assert cur.fetchone()[0] == 2

            cur.execute("SELECT refund_units('racer@test.com','scrub','credit-fail','refund_error');")
            out = cur.fetchone()[0]
            cur.execute("SELECT scrub_credits_balance FROM users;")
            restored = cur.fetchone()[0]

        print(f"\n  [refund credits] {out} balance_restored={restored}")
        assert out["refunded"] is True
        assert restored == 3
