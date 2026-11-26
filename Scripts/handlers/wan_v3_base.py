"""Shared Wan V3 logic - one Gradio route (/wan_v3), four input modes.

The /wan_v3 route on the video_effect testbed accepts a prompt plus a wide set of
optional inputs: a reference-image gallery (max 10), a reference-video gallery
(max 5), reference audio (max 5), first/last frame images, a document, and a web
page URL. Each wan_v3_* handler drives the same route but fills a different
subset of those inputs so the endpoint behaves as one specific mode:

    wan_v3_ttv        prompt only
    wan_v3_i2v        prompt + first_frame
    wan_v3_endframe   prompt + first_frame + last_frame
    wan_v3_reference  prompt + images gallery (source + references)
    wan_v3_v2v        prompt + videos gallery (source video)

Everything a mode doesn't use is sent empty. Generation settings (resolution,
ratio, duration, duration_auto, audio_out, thinking) are shared by all four and
resolved the same way: per-task override -> config default_settings -> the
api_definitions api_params fallback.

Testbed general API (v3 routes): each handler's _general_api_call() hands
_run_general() the (media type, URL) items its mode uses. The payload follows
the API's general_route:

    /omni-video/alibaba        Wan 3.0 (wan3.0-video) - the same model as the
                               old /wan_v3 route; one route, the mode is set
                               by media[].type, exactly like the old one
    /<task>/alibaba-wan        Wan 2.7 per-task routes (t2v / i2v / r2v /
                               videoedit) - a different, older model; settings
                               it has no field for (audio_out, thinking,
                               ratio 'adaptive', 480P, duration_auto) are left
                               out
"""
from pathlib import Path
import shutil
from datetime import datetime
from gradio_client import handle_file
from core.general_api import GeneralAPIError
from .base_handler import BaseAPIHandler

# v3 route prefix of the Wan 3.0 model (the old /wan_v3 route's model)
WAN_OMNI_PREFIX = '/omni-video/'
# Wan 2.7 per-task route -> (payload key of the single input, accepts ratio,
# duration range)
WAN27_ROUTES = {
    '/text-to-video/alibaba-wan': (None, True, (2, 15)),
    '/image-to-video/alibaba-wan': ('image_url', False, (2, 15)),
    '/reference-to-video/alibaba-wan': ('media', True, (2, 15)),
    '/video-edit/alibaba-wan': ('video_url', True, (2, 10)),
}
WAN27_RESOLUTIONS = {'720P', '1080P'}
WAN27_RATIOS = {'16:9', '9:16', '1:1', '4:3', '3:4'}
WAN27_MAX_REF_MEDIA = 5          # reference images + videos on /reference-to-video
WAN27_MAX_EDIT_REFS = 4          # reference images on /video-edit


class WanV3BaseHandler(BaseAPIHandler):
    """Common /wan_v3 call plumbing and result handling."""

    # Gallery caps enforced by the Gradio components
    MAX_GALLERY_IMAGES = 10
    MAX_GALLERY_VIDEOS = 5

    # Settings shared by every wan_v3 mode, with their endpoint defaults
    SETTING_DEFAULTS = {
        'resolution': '1080P',
        'ratio': 'adaptive',
        'duration': 5,
        'duration_auto': False,
        'audio_out': True,
        'thinking': False,
    }

    def _settings(self, task_config):
        """Resolve wan_v3 generation settings for one call.

        Precedence: per-task value -> config default_settings -> api_params in
        api_definitions.json -> the endpoint default in SETTING_DEFAULTS.

        Args:
            task_config: Task configuration dictionary.

        Returns:
            dict: Resolved settings keyed by API parameter name.
        """
        defaults = self.config.get('default_settings', {}) or {}
        api_params = self.api_defs.get('api_params', {}) or {}

        resolved = {}
        for key, endpoint_default in self.SETTING_DEFAULTS.items():
            if task_config.get(key) is not None:
                resolved[key] = task_config[key]
            elif defaults.get(key) is not None:
                resolved[key] = defaults[key]
            elif api_params.get(key) is not None:
                resolved[key] = api_params[key]
            else:
                resolved[key] = endpoint_default
        return resolved

    def _gallery(self, image_paths):
        """Wrap image paths as Gradio Gallery entries, capped at the component max.

        Args:
            image_paths: Iterable of image paths (str or Path).

        Returns:
            list: Gallery entries in {'image': FileData, 'caption': None} form.
        """
        return [
            {'image': handle_file(str(p)), 'caption': None}
            for p in list(image_paths)[:self.MAX_GALLERY_IMAGES]
        ]

    def _video_gallery(self, video_paths):
        """Wrap video paths as Gradio Gallery entries, capped at the component max.

        The Reference Videos gallery takes the same entry shape as the image
        gallery but keyed on 'video' rather than 'image'.

        Args:
            video_paths: Iterable of video paths (str or Path).

        Returns:
            list: Gallery entries in {'video': FileData, 'caption': None} form.
        """
        return [
            {'video': handle_file(str(p)), 'caption': None}
            for p in list(video_paths)[:self.MAX_GALLERY_VIDEOS]
        ]

    def _predict_wan_v3(self, task_config, images=None, videos=None,
                        first_frame=None, last_frame=None):
        """Call /wan_v3 with the inputs this mode uses; everything else empty.

        Args:
            task_config: Task configuration dictionary (supplies prompt + overrides).
            images: Optional list of Gallery entries for the reference-image input.
            videos: Optional list of Gallery entries for the reference-video input.
            first_frame: Optional first-frame FileData handle.
            last_frame: Optional last-frame FileData handle.

        Returns:
            tuple: API response tuple (video dict, task id).
        """
        settings = self._settings(task_config)

        return self.client.predict(
            prompt=task_config.get('prompt', ''),
            images=images or [],
            videos=videos or [],
            audios=[],
            first_frame=first_frame,
            last_frame=last_frame,
            document=None,
            link='',
            resolution=settings['resolution'],
            ratio=settings['ratio'],
            duration=settings['duration'],
            duration_auto=settings['duration_auto'],
            audio_out=settings['audio_out'],
            thinking=settings['thinking'],
            api_name=self.api_defs['api_name']
        )

    # ------------------------------------------------------------------
    # Testbed general API (v3 routes)
    # ------------------------------------------------------------------
    def _build_general_payload(self, task_config, media):
        """Request body for this API's general_route.

        Args:
            task_config: Task configuration dictionary (prompt + overrides).
            media: List of (type, url) pairs, type one of 'first_frame',
                'last_frame', 'reference_image', 'reference_video'.

        Returns:
            dict: JSON body for the route.
        """
        route = self.api_defs['general_route']
        if route.startswith(WAN_OMNI_PREFIX):
            return self._omni_payload(task_config, media)
        if route in WAN27_ROUTES:
            return self._wan27_payload(route, task_config, media)
        raise ValueError(f"No Wan payload builder for general_route {route}")

    def _omni_payload(self, task_config, media):
        """Wan 3.0 /omni-video/alibaba body: every old /wan_v3 setting has a field."""
        s = self._settings(task_config)
        images = [m for m in media if m[0] == 'reference_image'][:self.MAX_GALLERY_IMAGES]
        videos = [m for m in media if m[0] == 'reference_video'][:self.MAX_GALLERY_VIDEOS]
        frames = [m for m in media if m[0] in ('first_frame', 'last_frame')]
        payload = {
            'duration': -1 if s['duration_auto'] else int(s['duration']),
            'resolution': str(s['resolution']).upper(),
            'ratio': s['ratio'],
            'audio': bool(s['audio_out']),
            'enable_thinking': bool(s['thinking']),
        }
        prompt = (task_config.get('prompt') or '').strip()
        if prompt:
            payload['prompt'] = prompt
        items = frames + images + videos
        if items:
            payload['media'] = [{'type': t, 'url': u} for t, u in items]
        return payload

    def _wan27_payload(self, route, task_config, media):
        """Wan 2.7 per-task route body (t2v / i2v / r2v / videoedit).

        Only fields the route takes are sent: ratio 'adaptive' and 480P have no
        Wan 2.7 value and are left to the model default, as are audio_out and
        thinking (no such fields; on video-edit audio_out picks audio_setting).
        """
        s = self._settings(task_config)
        input_key, takes_ratio, (lo, hi) = WAN27_ROUTES[route]
        payload = {}
        prompt = (task_config.get('prompt') or '').strip()
        if prompt:
            payload['prompt'] = prompt
        if task_config.get('negative_prompt'):
            payload['negative_prompt'] = task_config['negative_prompt']

        resolution = str(s['resolution']).upper()
        if resolution in WAN27_RESOLUTIONS:
            payload['resolution'] = resolution
        else:
            self.logger.warning(f" ⚠️ Wan 2.7 has no {resolution}; using the model default")
        if takes_ratio and s['ratio'] in WAN27_RATIOS:
            payload['ratio'] = s['ratio']

        is_edit = input_key == 'video_url'
        if s['duration_auto']:
            if is_edit:
                payload['duration'] = 0           # keep the source length
        else:
            duration = int(s['duration'])
            clamped = min(max(duration, lo), hi)
            if clamped != duration:
                self.logger.warning(f" ⚠️ Wan 2.7 duration is {lo}-{hi}s; sending {clamped}s")
            payload['duration'] = clamped

        if input_key == 'image_url':
            frames = dict(m for m in media if m[0] in ('first_frame', 'last_frame'))
            payload['image_url'] = frames['first_frame']
            if 'last_frame' in frames:
                payload['last_frame_url'] = frames['last_frame']
        elif input_key == 'video_url':
            payload['video_url'] = next(u for t, u in media if t == 'reference_video')
            refs = [u for t, u in media if t == 'reference_image'][:WAN27_MAX_EDIT_REFS]
            if refs:
                payload['reference_image_urls'] = refs
            payload['audio_setting'] = 'auto' if s['audio_out'] else 'origin'
        elif input_key == 'media':
            refs = [m for m in media if m[0] in ('reference_image', 'reference_video')]
            if len(refs) > WAN27_MAX_REF_MEDIA:
                self.logger.warning(
                    f" ⚠️ Wan 2.7 takes {WAN27_MAX_REF_MEDIA} reference items; "
                    f"dropping {len(refs) - WAN27_MAX_REF_MEDIA}")
            payload['media'] = [{'type': t, 'url': u} for t, u in refs[:WAN27_MAX_REF_MEDIA]]
        return payload

    def _run_general(self, task_config, media):
        """Run one job on the general API.

        Returns the same (video, task_id) tuple the old /wan_v3 route did - the
        video as its URL, which _save_video downloads - so _handle_result is
        unchanged. A failed job (moderation, vendor error) is raised, so the
        normal failure path records its reason in the metadata.
        """
        payload = self._build_general_payload(task_config, media)
        try:
            data = self._call_general_api(self.api_defs['general_route'], payload)
        except GeneralAPIError as e:
            parts = [p for p in (e.error_code, str(e)) if p]
            if e.vendor_task_id:
                parts.append(f"vendor_task_id={e.vendor_task_id}")
            raise GeneralAPIError(': '.join(parts), e.error_code, e.vendor_task_id) from e
        return data.get('video_url'), data.get('vendor_task_id')

    @staticmethod
    def _parse_wan_v3_result(result):
        """Split the /wan_v3 response tuple into (video, task_id).

        Args:
            result: Raw API response.

        Returns:
            tuple: (video_dict, task_id)

        Raises:
            ValueError: If the response isn't the expected tuple.
        """
        if not isinstance(result, tuple):
            raise ValueError(f"Invalid API response format: {result}")
        video_dict = result[0] if len(result) > 0 else None
        task_id = result[1] if len(result) > 1 else None
        return video_dict, task_id

    def _save_video(self, video_dict, output_path):
        """Save the returned video, trying URL download before a local copy.

        The Video component returns {'video': filepath, 'subtitles': ...}, but the
        inner value may be a plain path or a FileData dict depending on the
        gradio_client version, so both shapes are unwrapped here.

        Args:
            video_dict: The response's video field.
            output_path: Destination path for the saved video.

        Returns:
            bool: True if a video was saved.
        """
        candidates = []
        if isinstance(video_dict, str):
            candidates.append(video_dict)
        elif isinstance(video_dict, dict):
            candidates.append(video_dict.get('url'))
            inner = video_dict.get('video')
            if isinstance(inner, dict):
                candidates.extend([inner.get('url'), inner.get('path')])
            elif inner:
                candidates.append(inner)

        for candidate in [c for c in candidates if c]:
            if str(candidate).startswith(('http://', 'https://')):
                if self.processor.download_file(candidate, output_path):
                    return True
            else:
                local_path = Path(candidate)
                if local_path.exists():
                    shutil.copy2(local_path, output_path)
                    return True
        return False

    @staticmethod
    def _subtitles(video_dict):
        """Extract the subtitles path from the response video field, if any."""
        if isinstance(video_dict, dict) and video_dict.get('subtitles'):
            return str(video_dict['subtitles'])
        return None

    def _wan_v3_metadata(self, task_config, task_id, processing_time, attempt, success):
        """Build the metadata fields common to every wan_v3 mode.

        Args:
            task_config: Task configuration dictionary.
            task_id: Task ID returned by the API.
            processing_time: Elapsed seconds for this generation.
            attempt: Current attempt number (0-based).
            success: Whether the generation succeeded.

        Returns:
            dict: Metadata fields to merge into the mode-specific metadata.
        """
        settings = self._settings(task_config)
        return {
            'task_id': task_id,
            'prompt': task_config.get('prompt', ''),
            'resolution': settings['resolution'],
            'ratio': settings['ratio'],
            'duration': settings['duration'],
            'duration_auto': settings['duration_auto'],
            'audio_out': settings['audio_out'],
            'thinking': settings['thinking'],
            'processing_time_seconds': round(processing_time, 1),
            'processing_timestamp': datetime.now().isoformat(),
            'attempts': attempt + 1,
            'success': success,
            'api_name': self.api_name,
        }
