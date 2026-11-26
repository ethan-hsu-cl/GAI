"""Config-driven handler for any v3 route on the testbed's general API.

An API definition opts in with ``"handler": "general"`` plus a
``general_route`` (e.g. ``/text-to-video/minimax``). Its batch config holds
the route's request body: ``default_payload`` at the root, merged with each
task's ``payload``. One task × ``generation_count`` = one job each, named
``<style_name>-<n>`` like the text-to-video APIs, so the TTV report works for
video outputs unchanged.

Inputs: payload keys listed in the definition's ``media_fields`` take
http(s) URLs. A local path there is uploaded via _media_url() (not yet
possible on the testbed, so such a task fails with a clear reason).

Outputs: every http(s) URL in the job output whose key mentions "url" (bar
cover/thumbnail images) is downloaded to the output folder as
``<base>_generated[_<i>]<ext>``. The whole output is also kept in metadata as
``output``, which is all text / JSON routes (chat, speech-to-text, lists)
produce.
"""
import json
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from core.general_api import GeneralAPIError
from .base_handler import BaseAPIHandler, ValidationError

DEFAULT_EXT = {'video': '.mp4', 'image': '.png', 'audio': '.mp3'}
SKIP_URL_KEYS = ('cover', 'thumbnail', 'preview', 'upload', 'callback')


def _is_url(value):
    return isinstance(value, str) and value.startswith(('http://', 'https://'))


MAGIC = [(b'\x89PNG', '.png'), (b'\xff\xd8', '.jpg'), (b'GIF8', '.gif'), (b'ID3', '.mp3'),
         (b'\xff\xfb', '.mp3'), (b'\xff\xf3', '.mp3'), (b'OggS', '.ogg'), (b'fLaC', '.flac')]


def sniff_ext(blob):
    """File extension for decoded bytes, from their magic number."""
    if blob[:4] == b'RIFF':
        return {b'WEBP': '.webp', b'WAVE': '.wav'}.get(blob[8:12], '.bin')
    if blob[4:8] == b'ftyp':
        return '.mp4'
    return next((ext for magic, ext in MAGIC if blob.startswith(magic)), '.bin')


def collect_inline_media(data, key=''):
    """Decoded bytes of every base64 media blob in a job output, in order.

    Some routes return media inline instead of as a URL (image-generation/
    google "parts[].data", image-generation/openai "data[]"). Anything long
    that decodes cleanly to a known media type counts.
    """
    import base64
    import binascii
    found = []
    if isinstance(data, dict):
        for k, v in data.items():
            found += collect_inline_media(v, str(k))
    elif isinstance(data, list):
        for v in data:
            found += collect_inline_media(v, key)
    elif isinstance(data, str) and len(data) > 512 and not _is_url(data):
        raw = data.split(',', 1)[1] if data.startswith('data:') else data
        try:
            blob = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            return found
        if sniff_ext(blob) != '.bin':
            found.append(blob)
    return found


def collect_output_urls(data, key=''):
    """(key, url) pairs for every downloadable URL in a job output, in order."""
    found = []
    if isinstance(data, dict):
        for k, v in data.items():
            found += collect_output_urls(v, str(k))
    elif isinstance(data, list):
        for v in data:
            found += collect_output_urls(v, key)
    elif _is_url(data):
        k = key.lower()
        if 'url' in k and not any(s in k for s in SKIP_URL_KEYS):
            found.append((key, data))
    return found


def _strip_blobs(data):
    if isinstance(data, dict):
        return {k: _strip_blobs(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_strip_blobs(v) for v in data]
    if isinstance(data, str) and collect_inline_media(data):
        return f"<base64 media, {len(data)} chars, saved as a file>"
    return data


class GeneralHandler(BaseAPIHandler):
    """Runs one general-API job per task generation, straight from config."""

    @property
    def route(self):
        return self.api_defs['general_route']

    @property
    def output_kind(self):
        return self.api_defs.get('output', 'video')

    # ------------------------------------------------------------ structure
    def validate_structure(self, tasks, config):
        if not config.get('output_folder'):
            raise ValidationError("Config needs an output_folder")
        valid = []
        for i, task in enumerate(tasks, 1):
            if not task.get('style_name'):
                self.logger.warning(f"⚠️ Task {i}: missing style_name, skipped")
                continue
            payload = task.get('payload', {})
            if not isinstance(payload, dict):
                self.logger.warning(f"⚠️ Task {i}: payload must be a mapping, skipped")
                continue
            task['task_num'] = i
            valid.append(task)
            self.logger.info(f"✓ Task {i}: {task['style_name']}")
        if not valid:
            raise ValidationError(f"No valid {self.api_name} tasks found")
        return valid

    def _folders(self):
        root = Path(self.config['output_folder'])
        out = root / self.api_defs.get('folders', {}).get('output', 'Generated_Video')
        meta = root / self.api_defs.get('folders', {}).get('metadata', 'Metadata')
        out.mkdir(parents=True, exist_ok=True)
        meta.mkdir(parents=True, exist_ok=True)
        return out, meta

    # ------------------------------------------------------------- payload
    def build_payload(self, task_config):
        payload = dict(self.config.get('default_payload') or {})
        payload.update(task_config.get('payload') or {})
        # A task-level prompt fills the payload's prompt, so tasks can be
        # written (and reported) like every other prompt-driven API.
        if task_config.get('prompt') and 'prompt' not in (task_config.get('payload') or {}):
            payload['prompt'] = str(task_config['prompt']).strip()
        payload = self._resolve_media(payload)
        return {k: v for k, v in payload.items() if v is not None and v != ''}

    def _is_media_key(self, key):
        key = str(key)
        return key in self.api_defs.get('media_fields', ()) or (
            ('url' in key.lower() or key.endswith('Uri')) and 'callback' not in key.lower())

    def _resolve_media(self, value, key=''):
        """Turn local paths into URLs wherever a media field sits, including
        nested ones (image_list[].image_url, content[].url, fileData.fileUri)."""
        if isinstance(value, dict):
            return {k: self._resolve_media(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [self._resolve_media(v, key) for v in value]
        if value and self._is_media_key(key):
            return self._as_url(value)
        return value

    def _as_url(self, value):
        if _is_url(value) or not isinstance(value, str):
            return value
        path = Path(value)
        if not path.exists():
            raise FileNotFoundError(f"Media file not found: {value}")
        return self._media_url(path)

    # ---------------------------------------------------------- api / result
    def _make_api_call(self, file_path, task_config, attempt):
        payload = self.build_payload(task_config)
        try:
            return {'data': self._call_general_api(self.route, payload), 'payload': payload}
        except GeneralAPIError as e:
            return {'error': str(e), 'error_code': e.error_code,
                    'vendor_task_id': e.vendor_task_id, 'payload': payload}

    def _download(self, url, out_folder, base_name, index, key):
        ext = Path(urlparse(url).path).suffix.lower()
        if not ext or len(ext) > 5:
            guessed = 'audio' if 'audio' in key.lower() else (
                'image' if 'image' in key.lower() else self.output_kind)
            ext = DEFAULT_EXT.get(guessed, '.bin')
        name = f"{base_name}_generated{'' if index == 0 else f'_{index + 1}'}{ext}"
        if self.processor.download_file(url, Path(out_folder) / name):
            return name
        return None

    def _handle_result(self, result, file_path, task_config, output_folder,
                       metadata_folder, base_name, file_name, start_time, attempt):
        data = result.get('data')
        saved, error = [], result.get('error')
        if data is not None:
            for i, (key, url) in enumerate(collect_output_urls(data)):
                name = self._download(url, output_folder, base_name, i, key)
                if name:
                    saved.append(name)
                else:
                    error = f"Download failed: {url}"
            blobs = collect_inline_media(data)
            for blob in blobs:
                i = len(saved)
                name = f"{base_name}_generated{'' if i == 0 else f'_{i + 1}'}{sniff_ext(blob)}"
                (Path(output_folder) / name).write_bytes(blob)
                saved.append(name)
            if blobs:
                # Keep metadata readable: the inline media was saved as files.
                data = _strip_blobs(data)
            if self.output_kind in ('text', 'json'):
                out = Path(output_folder) / f"{base_name}_output.json"
                out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
                saved.insert(0, out.name)
            elif not saved and not error:
                error = 'Job succeeded but returned no output URL'

        success = data is not None and not error
        metadata = {
            'style_name': task_config.get('style_name'),
            'generation_number': task_config.get('generation_number', 1),
            'route': self.route,
            'project': self.config.get('project') or '其他',
            'payload': result.get('payload'),
            'output': data,
            'generated_files': saved,
            'processing_time_seconds': round(time.time() - start_time, 1),
            'processing_timestamp': datetime.now().isoformat(),
            'attempts': attempt + 1,
            'success': success,
        }
        # The TTV report pairs a row with this file.
        if self.output_kind == 'video':
            metadata['generated_video'] = next(
                (n for n in saved if n.endswith(('.mp4', '.mov', '.webm'))), None)
        if error:
            metadata['error'] = error
            if result.get('error_code'):
                metadata['error_code'] = result['error_code']
            self.logger.info(f"   ❌ {error}")
        if result.get('vendor_task_id') or (data or {}).get('vendor_task_id'):
            metadata['vendor_task_id'] = result.get('vendor_task_id') or data.get('vendor_task_id')
        self.processor.save_metadata(Path(metadata_folder), base_name, file_name,
                                     metadata, task_config, log_status=True)
        return success

    # ------------------------------------------------------------- running
    def process_task(self, task, task_num, total_tasks):
        output_folder, metadata_folder = self._folders()
        style_name = task['style_name']
        count = task.get('generation_count') or self.config.get('generation_count', 1) or 1
        max_retries = self.api_defs.get('max_retries', 1)
        self.logger.info(f"📁 Task {task_num}/{total_tasks}: {style_name} ({count} generations)")
        done = 0
        for gen in range(1, int(count) + 1):
            base_name = self._style_base_name(style_name, gen)
            meta_file = metadata_folder / f"{base_name}_metadata.json"
            if meta_file.exists():
                try:
                    meta = json.loads(meta_file.read_text(encoding='utf-8'))
                except (json.JSONDecodeError, OSError):
                    meta = {}
                if meta.get('success'):
                    self.logger.info(f" ⏭️ {base_name} (already processed)")
                    done += 1
                    continue
                if meta.get('attempts', 0) >= max_retries:
                    self.logger.info(f" ⏭️ {base_name} (failed - max retries reached)")
                    continue
            self.logger.info(f" 🎬 {base_name}")
            job = dict(task, generation_number=gen)
            job.setdefault('design_link', self.config.get('design_link', ''))
            job.setdefault('source_video_link', self.config.get('source_video_link', ''))
            if self.processor.process_file(None, job, output_folder, metadata_folder):
                done += 1
            if gen < count:
                time.sleep(self.api_defs.get('rate_limit', 3))
        self.logger.info(f"✓ Task {task_num}: {done}/{count} successful")

    def process(self, file_path, task_config, output_folder, metadata_folder, attempt, max_retries):
        base_name = self._style_base_name(task_config['style_name'],
                                          task_config.get('generation_number', 1))
        start = time.time()
        result = self._make_api_call_with_connection_retry(file_path, task_config, attempt)
        return self._handle_result(result, file_path, task_config, output_folder,
                                   metadata_folder, base_name, None, start, attempt)
