

def test_deferred_requeues_without_spending_an_attempt(conn):
    from clipping.core import jobs

    jid = jobs.enqueue(conn, "t_defer", {}, max_attempts=1)

    def h(c, p):
        raise jobs.Deferred("disk guard: paused", 0)

    assert jobs.run_one(conn, {"t_defer": h}, "w")
    from clipping.core import db

    row = db.one(conn, "SELECT status, attempts FROM job WHERE id=%s", jid)
    assert row["status"] == "queued" and row["attempts"] == 0
