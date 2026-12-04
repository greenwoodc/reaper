"""gunicorn settings for the reaper-backend container
(`gunicorn -c backend/gunicorn.conf.py backend.app:app`).

Local development can still run `python3 backend/app.py` (Werkzeug).
"""

bind = ["0.0.0.0:5001"]

# Exactly one worker process. Jobs (downloads, imports) are tracked in
# backend/jobs.py's in-memory JobManager, in the process that started them:
# with more workers, the frontend's once-a-second job poll could land on a
# process that has never heard of the job. Threads handle concurrent
# requests instead (the job poll, log tail and page loads overlap).
workers = 1
worker_class = "gthread"
threads = 8

# Load the app in the worker, not the master: job threads started before a
# fork wouldn't survive in the worker. And never recycle the worker
# (max_requests stays 0), which would drop every running job.
preload_app = False
max_requests = 0

# Background jobs run on their own threads, not in requests, but some
# requests (scan, finalize) do real work against Navidrome. Generous, so a
# slow library doesn't get the worker killed mid-request.
timeout = 120

# Errors and print() output to the container log. No access log: the
# frontend polls a job every second while one runs.
errorlog = "-"
capture_output = True
