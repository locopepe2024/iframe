import asyncio
import time
from uuid import uuid4

from fastapi.responses import StreamingResponse


def start_batch(jobs, owner, project, operation, generate):
    def work(job_id):
        for kind, payload in generate():
            if kind in ('batch_complete', 'initialize_complete'):
                return payload
            jobs.publish_event(job_id, kind, payload)
        raise RuntimeError('Missing batch completion')

    return jobs.start(owner, project, operation + ':' + uuid4().hex, work,
                      pass_job_id=True, reuse_running=True)


def subscribe(jobs, owner, project, job_id, operation, cursor):
    jobs.get(owner, project, job_id)

    async def events():
        import json
        last = cursor
        heartbeat = time.monotonic() + 15
        while True:
            job, rows = await asyncio.to_thread(jobs.read_events, owner, project, job_id, last)
            for row in rows:
                last = row['sequence']
                yield f"id: {last}\nevent: {row['kind']}\ndata: {row['payload']}\n\n"
            if len(rows) == 100:
                continue
            if job['status'] != 'running':
                kind = 'initialize_complete' if operation == 'initialize' else 'batch_complete'
                if job['status'] != 'completed':
                    kind = 'job_error'
                yield f"event: {kind}\ndata: {json.dumps(job['result'] or {'error': job['error']})}\n\n"
                return
            if time.monotonic() >= heartbeat:
                yield ': heartbeat\n\n'
                heartbeat = time.monotonic() + 15
            await asyncio.sleep(1)

    return StreamingResponse(events(), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
