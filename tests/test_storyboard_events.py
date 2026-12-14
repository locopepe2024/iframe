import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi import HTTPException

from src.apps.comic_gen.extraction_jobs import ExtractionJobs
from src.apps.comic_gen.storyboard_events import start_batch, subscribe


def test_disconnect_resume_and_owner_scope(tmp_path):
    released = Event()
    started = Event()

    def generate():
        yield 'frame_refine_start', {'frame_id': 'one'}
        started.set()
        assert released.wait(5)
        yield 'frame_refine_complete', {'frame_id': 'one'}
        yield 'batch_complete', {'total': 1, 'success': 1, 'failed': 0}

    async def disconnect():
        stream = subscribe(jobs, 'owner', 'project', job_id, 'refine_batch', 0).body_iterator
        first = await anext(stream)
        await stream.aclose()
        assert 'frame_refine_start' in first
        return int(first.splitlines()[0].split(':')[1])

    async def resume():
        stream = subscribe(jobs, 'owner', 'project', job_id, 'refine_batch', cursor).body_iterator
        return [chunk async for chunk in stream]

    with ThreadPoolExecutor(1) as pool:
        jobs = ExtractionJobs(tmp_path / 'events.db', executor=pool)
        job_id = start_batch(jobs, 'owner', 'project', 'refine_batch', generate)['id']
        try:
            assert started.wait(3)
            assert start_batch(jobs, 'owner', 'project', 'refine_batch', generate)['id'] == job_id
            cursor = asyncio.run(disconnect())
            for owner, project in [('other', 'project'), ('owner', 'other')]:
                with pytest.raises(HTTPException) as error:
                    subscribe(jobs, owner, project, job_id, 'refine_batch', 0)
                assert error.value.status_code == 404
        finally:
            released.set()
    assert jobs.get('owner', 'project', job_id)['status'] == 'completed'
    events = asyncio.run(resume())
    assert len(events) == 2
    assert 'frame_refine_complete' in events[0]
    assert 'batch_complete' in events[1]
