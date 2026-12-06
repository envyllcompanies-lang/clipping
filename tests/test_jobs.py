

def test_deferred_requeues_without_spending_an_attempt(conn):
    from clipping.core import jobs

    jid = jobs.enqueue(conn, "t_defer", {}, max_attempts=1)

    def h(c, p):
        raise jobs.Deferred("disk guard: paused", 0)

    assert jobs.run_one(conn, {"t_defer": h}, "w")
    row = conn.execute("SELECT status, attempts FROM job WHERE id=%s", (jid,)).fetchone()
    assert row[0] == "queued" and row[1] == 0
