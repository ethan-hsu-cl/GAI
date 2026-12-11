"""
The testbed's general Gradio API (the home page, ``{testbed}/home/``).

One Gradio app fronts every v3 job route:

- ``/list_projects`` -> ``[{"id": "prj_…", "name": "Youtube"}, …]``
- ``/create_job(endpoint, payload, project_id)`` (v2) submits one job, e.g.
  endpoint ``/image-to-video/kling`` with that route's JSON body, and returns
  its ``job_id`` at once.
- ``/get_result(job_id)`` (v2) returns the job's state as a JSON string:
  ``status`` queued/running/succeeded/failed and, once finished, ``result``
  (the route's job output). We poll it every POLL_SECONDS.
- ``/call_api`` (v1, one blocking call) is no longer used: a proxy can cut
  its connection on long video jobs.

Every call must name a project (for billing); calls without one are
rejected. We bill to the project named by the config's ``project`` key, by
default DEFAULT_PROJECT.

Doc: {testbed}/api-docs#section/Gradio-API-on-the-testbed
"""
import json
import mimetypes
import threading
import time
from pathlib import Path

from gradio_client.exceptions import AppError

GENERAL_API_PATH = '/home/'
DEFAULT_PROJECT = '其他'

RATE_LIMIT_RETRIES = 3
RATE_LIMIT_WAIT_SECONDS = 60

# v2 polling: the doc asks for a /get_result every 5-10 s; a video job may
# run up to an hour on the testbed, so stop waiting well after that.
POLL_SECONDS = 8
POLL_ERROR_LIMIT = 10
JOB_TIMEOUT_SECONDS = 2 * 60 * 60

_project_ids = {}


def general_api_url():
    """URL of the general API (the testbed home page)."""
    from config_loader import get_testbed_url
    return get_testbed_url() + GENERAL_API_PATH


_project_lock = threading.Lock()


class GeneralAPIError(Exception):
    """A job the testbed ran but that came back with status "error"."""

    def __init__(self, message, error_code=None, vendor_task_id=None):
        super().__init__(message)
        self.error_code = error_code
        self.vendor_task_id = vendor_task_id


def get_project_id(client, name=DEFAULT_PROJECT):
    """Id of the project called ``name`` (cached per process)."""
    with _project_lock:
        if name not in _project_ids:
            projects = client.predict(api_name='/list_projects')
            if isinstance(projects, str):
                projects = json.loads(projects)
            for p in projects:
                _project_ids[p['name']] = p['id']
            if name not in _project_ids:
                names = ', '.join(p['name'] for p in projects)
                raise ValueError(f"No testbed project named '{name}'. Projects: {names}")
        return _project_ids[name]


def _create_job(client, route, payload, project_id):
    """Submit one job through ``/create_job`` and return its ``job_id``."""
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        try:
            job_id = client.predict(route, payload, project_id, api_name='/create_job')
            break
        except AppError as e:
            # A rejected request raises, e.g. "Create job: HTTP 400 …".
            message = getattr(e, 'message', None) or str(e)
            if 'rate limited' in message.lower() and attempt < RATE_LIMIT_RETRIES:
                # "Create job: rate limited by file-server, please retry in a
                # minute": nothing ran yet, so wait and send it again.
                time.sleep(RATE_LIMIT_WAIT_SECONDS)
                continue
            raise GeneralAPIError(message, _error_code(message)) from e
    if isinstance(job_id, (list, tuple)):
        job_id = job_id[0]
    if isinstance(job_id, str) and job_id.startswith('{'):
        job_id = json.loads(job_id).get('job_id')
    if not job_id:
        raise GeneralAPIError(f'/create_job returned no job id for {route}')
    return job_id


def _error_code(message):
    lower = (message or '').lower()
    return 'moderation' if any(s in lower for s in (
        'risk control', 'moderation', 'facedetectionsuspect')) else None


def _wait_for_job(client, job_id):
    """Poll ``/get_result`` until the job succeeds or fails; return its record."""
    deadline = time.time() + JOB_TIMEOUT_SECONDS
    poll_errors = 0
    while True:
        try:
            raw = client.predict(job_id, api_name='/get_result')
            poll_errors = 0
        except Exception as e:
            # A dropped poll does not stop the job: try again, unless the
            # testbed keeps failing (e.g. the sign-in cookie expired).
            poll_errors += 1
            if poll_errors > POLL_ERROR_LIMIT:
                raise GeneralAPIError(
                    f'Lost job {job_id}: /get_result failed {poll_errors} times: {e}') from e
            time.sleep(POLL_SECONDS)
            continue
        job = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(job, dict) and job.get('status') in ('succeeded', 'failed'):
            return job
        if time.time() > deadline:
            raise GeneralAPIError(f'Job {job_id} still {job.get("status") if isinstance(job, dict) else job} '
                                  f'after {JOB_TIMEOUT_SECONDS // 60} min', 'timeout')
        time.sleep(POLL_SECONDS)


def call_api(client, route, payload, project_id):
    """
    Run one job (v2: ``/create_job`` then ``/get_result`` every few seconds)
    and return its output's ``data`` dict.

    v2 replaces the single blocking ``/call_api`` (v1), whose open connection
    a proxy could cut on long video jobs while the job kept running.

    Raises GeneralAPIError when the job is rejected or finished "failed"
    (moderation, vendor failure, …); transport failures on submit propagate
    as gradio_client raises them.
    """
    job_id = _create_job(client, route, payload, project_id)
    job = _wait_for_job(client, job_id)
    out = job.get('result')
    if job['status'] == 'failed':
        out = out if isinstance(out, dict) else {}
        data = out.get('data') if isinstance(out.get('data'), dict) else {}
        message = out.get('message') or out.get('errorMsg') or job.get('error') or 'job failed'
        raise GeneralAPIError(message, data.get('error_code') or _error_code(message),
                              data.get('vendor_task_id'))
    out = out if isinstance(out, dict) else {'data': out}
    if 'status' not in out:
        # A few routes return the vendor's own shape with no status/data
        # wrapper (image-generation/google: {"parts": …, "errorMsg"},
        # image-generation/kling: {"imageURLs": …, "errorMsg"}). The whole
        # object is the output; a non-empty errorMsg is the failure.
        if out.get('errorMsg'):
            raise GeneralAPIError(out['errorMsg'])
        return out
    data = out.get('data')
    if out['status'] != 'success':
        data = data if isinstance(data, dict) else {}
        message = out.get('message') or 'job failed'
        raise GeneralAPIError(message, data.get('error_code') or _error_code(message),
                              data.get('vendor_task_id'))
    return data if data is not None else {}


# Uploaded files: (path, size, mtime) -> (get_url, uploaded_at). The links
# expire after an hour, so a cached one is reused for UPLOAD_REUSE_SECONDS.
UPLOAD_REUSE_SECONDS = 50 * 60
_uploads = {}
_upload_lock = threading.Lock()


def upload_file(client, path):
    """
    Upload a local file for use as a job input and return its public URL.

    ``/request_upload(filename, content_type)`` returns a presigned S3
    ``upload_url`` and a public ``get_url`` (both valid for an hour); the file
    is PUT to the former with the same Content-Type.
    """
    import requests

    path = Path(path)
    stat = path.stat()
    key = (str(path.resolve()), stat.st_size, stat.st_mtime)
    with _upload_lock:
        hit = _uploads.get(key)
        if hit and time.time() - hit[1] < UPLOAD_REUSE_SECONDS:
            return hit[0]
    content_type = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    ticket = client.predict(path.name, content_type, api_name='/request_upload')
    if isinstance(ticket, str):
        ticket = json.loads(ticket)
    with open(path, 'rb') as f:
        r = requests.put(ticket['upload_url'], data=f,
                         headers={'Content-Type': ticket.get('content_type') or content_type},
                         timeout=600)
    r.raise_for_status()
    with _upload_lock:
        _uploads[key] = (ticket['get_url'], time.time())
    return ticket['get_url']
