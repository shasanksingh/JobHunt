"""Durable handoff and fenced ownership for at-least-once queue delivery."""
import asyncio
import time
from . import db, runtime

LEASE_SECONDS = 240


async def publish(run_id):
    from vercel.queue import send
    from .queue_worker import searches, SearchRequest
    await send(searches, SearchRequest(run_id=run_id), idempotency_key='jobhunt-' + run_id)
    db.execute('UPDATE queue_outbox SET delivered=? WHERE run_id=?', (time.time(), run_id))


async def recover_pending():
    if not runtime.queued():
        return 0
    rows = db.query("SELECT o.run_id FROM queue_outbox o JOIN runs r ON r.id=o.run_id WHERE o.delivered IS NULL AND o.created<? AND r.status='running' ORDER BY o.created LIMIT 20", (time.time() - 30,))
    done = 0
    for row in rows:
        await publish(row['run_id'])
        done += 1
    return done


def active(run_id, owner):
    return bool(db.query("SELECT r.id FROM runs r JOIN search_leases l ON l.run_id=r.id WHERE r.id=? AND r.status='running' AND l.owner=? AND l.expires>?", (run_id, owner, time.time())))


async def process(run_id):
    from . import service
    from vercel.queue import RetryAfter
    rows = db.query('SELECT * FROM runs WHERE id=?', (run_id,))
    if not rows or rows[0]['status'] != 'running':
        return
    run = rows[0]
    owner, now = db.uid(), time.time()
    claimed = db.query('''INSERT INTO search_leases VALUES(?,?,?,1)
        ON CONFLICT(run_id) DO UPDATE SET owner=excluded.owner,expires=excluded.expires,attempts=search_leases.attempts+1
        WHERE search_leases.expires<? RETURNING attempts''', (run_id, owner, now + LEASE_SECONDS, now))
    if not claimed:
        raise RetryAfter(60)
    try:
        if claimed[0]['attempts'] > 5:
            db.execute("UPDATE runs SET status='failed',finished=?,summary=? WHERE id=? AND status='running'", (time.time(), db.encode({'stage':'failed','errors':[{'source':'search','message':'Search could not finish after repeated worker retries. Any verified results are retained; refresh to try again.'}]}), run_id))
            return
        users = db.query('SELECT user_id FROM agents WHERE id=?', (run['agent_id'],))
        if not users:
            return
        agent = db.agent(users[0]['user_id'])
        # Each delivery gets the run's confirmed snapshot, never subsequent user edits.
        snapshot = db.query('SELECT snapshot FROM queue_outbox WHERE run_id=?', (run_id,))
        if snapshot:
            import json
            agent.update(json.loads(snapshot[0]['snapshot']))
        await service.search(agent, run_id, lease_owner=owner)
    finally:
        db.execute('UPDATE search_leases SET expires=0 WHERE run_id=? AND owner=?', (run_id, owner))
