"""Shared FIFO background job queue.

Jobs are processed sequentially by a single worker thread so heavy file
producing work (crop/merge of large COGs) never blocks the API and never
competes for disk/bandwidth with other jobs. Mirrors the queue behaviour of
``landsat.py`` but is importable by any router.
"""

import queue
import threading
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

JOBS: Dict[str, dict] = {}
JOB_QUEUE: "queue.Queue" = queue.Queue()
JOBS_LOCK = threading.Lock()


def submit(record: dict, payload: Any) -> str:
    """Register a job record and enqueue its payload for the worker.

    ``record`` must contain at least ``dataset``; the usual keys are
    ``dataset``, ``process_type``, ``scene_ids``, ``message``. Returns the
    generated job id (also stamped onto the record).
    """
    job_id = uuid.uuid4().hex[:12]
    now = datetime.utcnow().isoformat()
    job = {
        "job_id": job_id,
        "status": "queued",
        "progress": 0,
        "message": "در صف پردازش قرار گرفت",
        "dataset": None,
        "process_type": None,
        "scene_ids": [],
        "scene_id": None,
        "created_at": now,
        "started_at": None,
        "finished_at": None,
        "download_url": None,
        "preview_url": None,
        "output_path": None,
        "error": None,
    }
    job.update(record)
    job["job_id"] = job_id
    with JOBS_LOCK:
        JOBS[job_id] = job
    JOB_QUEUE.put((job_id, payload))
    return job_id


def update_job(job_id: str, **fields) -> None:
    """Thread-safe partial update of a job record."""
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id].update(fields)


def get_job(job_id: str) -> Optional[dict]:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    return dict(job) if job else None


def list_jobs(limit: Optional[int] = None) -> List[dict]:
    with JOBS_LOCK:
        jobs = sorted(JOBS.values(), key=lambda j: j.get("created_at") or "", reverse=True)
        jobs = [dict(j) for j in jobs]
    return jobs[:limit] if limit else jobs


def start_worker(handler: Callable[[str, Any], None], name: str) -> None:
    """Start the daemon thread that consumes queued jobs one at a time."""

    def _worker() -> None:
        while True:
            job_id, payload = JOB_QUEUE.get()
            try:
                handler(job_id, payload)
            except Exception as error:  # never let a bad job kill the worker
                print(f"[{name}] job {job_id} crashed: {error}")
                update_job(job_id, status="failed",
                           finished_at=datetime.utcnow().isoformat(),
                           error=str(error))
            finally:
                JOB_QUEUE.task_done()

    threading.Thread(target=_worker, daemon=True, name=name).start()
