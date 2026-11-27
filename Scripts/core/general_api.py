"""
The testbed's general Gradio API (the home page, ``{testbed}/home/``).

One Gradio app fronts every v3 job route:

- ``/list_projects`` -> ``[{"id": "prj_…", "name": "Youtube"}, …]``
- ``/call_api(endpoint, payload, project_id)`` runs one job, e.g. endpoint
  ``/image-to-video/kling`` with that route's JSON body, waits for it (up to
  2 hours) and returns the job's output as a JSON string. A failed job or an
  invalid request raises.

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


def call_api(client, route, payload, project_id):
    """
    Run one job through ``/call_api`` and return its output's ``data`` dict.

    Raises GeneralAPIError when the job finished with status "error"
    (moderation, vendor failure, …); transport and validation failures
    propagate as gradio_client raises them.
    """
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        try:
            raw = client.predict(route, payload, project_id, api_name='/call_api')
            break
        except AppError as e:
            # The testbed raises (rather than returns) a failed job or a rejected
            # request, e.g. "kling task failed: …" or "Create job: HTTP 400 …".
            message = getattr(e, 'message', None) or str(e)
            if 'rate limited' in message.lower() and attempt < RATE_LIMIT_RETRIES:
                # "Create job: rate limited by file-server, please retry in a
                # minute": nothing ran yet, so wait and send it again.
                time.sleep(RATE_LIMIT_WAIT_SECONDS)
                continue
            lower = message.lower()
            code = 'moderation' if any(s in lower for s in (
                'risk control', 'moderation', 'facedetectionsuspect')) else None
            raise GeneralAPIError(message, code) from e
    out = json.loads(raw) if isinstance(raw, str) else raw
    # Tolerate the whole job record ({"status": "succeeded", "result": {...}})
    # as well as the bare job output the doc describes.
    if isinstance(out, dict) and isinstance(out.get('result'), dict):
        out = out['result']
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
        raise GeneralAPIError(out.get('message') or 'job failed',
                              data.get('error_code'), data.get('vendor_task_id'))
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
