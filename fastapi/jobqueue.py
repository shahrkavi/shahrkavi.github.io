"""FIFO background job queue for file-producing tasks.

Each router owns a JobQueue instance with a single worker thread so heavy jobs
(crop/merge of large rasters) never block the API and never compete for
disk/bandwidth with each other. Mirrors the queue behaviour of ``landsat.py``.
"""

import queue
import threading
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional


class JobQueue:
    def __init__(self, handler: Callable[[str, dict], None], name: str):
        self._handler = handler
        self._jobs: Dict[str, dict] = {}
        self._queue: "queue.Queue" = queue.Queue()
        self._lock = threading.Lock()
        threading.Thread(target=self._worker, daemon=True, name=name).start()

    def _worker(self) -> None:
        while True:
            job_id, payload = self._queue.get()
            try:
                self._handler(job_id, payload)
            except Exception as error:  # never let a bad job kill the worker
                print(f"[worker] job {job_id} crashed: {error}")
                self.update_job(job_id, status="failed",
                                finished_at=datetime.utcnow().isoformat(),
                                error=str(error))
            finally:
                self._queue.task_done()

    def submit(self, record: dict, payload: dict) -> str:
        """Register a job record and enqueue its payload. Returns the job id."""
        job_id = uuid.uuid4().hex[:12]
        job = {
            "job_id": job_id,
            "status": "queued",
            "progress": 0,
            "message": "در صف پردازش قرار گرفت",
            "dataset": None,
            "process_type": None,
            "scene_ids": [],
            "scene_id": None,
            "created_at": datetime.utcnow().isoformat(),
            "started_at": None,
            "finished_at": None,
            "download_url": None,
            "preview_url": None,
            "output_path": None,
            "error": None,
        }
        job.update(record)
        job["job_id"] = job_id
        with self._lock:
            self._jobs[job_id] = job
        self._queue.put((job_id, payload))
        return job_id

    def update_job(self, job_id: str, **fields) -> None:
        with self._lock:
            if job_id in self._jobs:
                self._jobs[job_id].update(fields)

    def get_job(self, job_id: str) -> Optional[dict]:
        with self._lock:
            job = self._jobs.get(job_id)
        return dict(job) if job else None

    def list_jobs(self, limit: Optional[int] = None) -> List[dict]:
        with self._lock:
            jobs = sorted(self._jobs.values(),
                          key=lambda j: j.get("created_at") or "", reverse=True)
            jobs = [dict(j) for j in jobs]
        return jobs[:limit] if limit else jobs
