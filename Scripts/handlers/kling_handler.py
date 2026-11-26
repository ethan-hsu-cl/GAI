"""Kling API Handler - Only unique logic."""
from pathlib import Path
from gradio_client import handle_file
import time
import shutil
from PIL import Image
from core.general_api import GeneralAPIError
from .base_handler import BaseAPIHandler

# v3 /image-to-video/kling model families (see the route's description).
KLING_V2_MODELS = {'kling-3.0-turbo', 'kling-4.0', 'kling-4.0-flash'}
KLING_OMNI_MODELS = {'kling-video-o1', 'kling-v3-omni'}
KLING_SOUND_MODELS = {'kling-v2-6', 'kling-v3'} | KLING_OMNI_MODELS


def kling_model_name(version):
    """Config model_version ('v2.1', 'v2.0-master', 'v3', …) -> v3 model_name
    ('kling-v2-1', 'kling-v2-master', 'kling-v3', …). Values already in
    'kling-…' form pass through."""
    v = str(version).strip()
    if v.startswith('kling-'):
        return v
    v = v.lstrip('vV').replace('.', '-')
    v = v.replace('2-0-master', '2-master')
    return f'kling-v{v}'


def predict_image_to_video(client, image_path, *, prompt, mode='std', duration=5,
                           cfg=0.5, model='v1.6', negative_prompt='',
                           sound_enabled=False, multishot_type='none',
                           multishot_df=None, end_frame_image=None,
                           resolution='720p', api_name='/Image2Video'):
    """Call Kling's current 12-parameter ``/Image2Video`` endpoint."""
    if multishot_df is None:
        multishot_df = {
            "headers": ["prompt", "duration"],
            "data": [],
            "metadata": None,
        }
    return client.predict(
        image=handle_file(str(image_path)),
        prompt=prompt,
        mode=mode,
        duration=duration,
        cfg=cfg,
        model=model,
        negative_prompt=negative_prompt,
        sound_enabled=sound_enabled,
        multishot_type=multishot_type,
        multishot_df=multishot_df,
        end_frame_image=end_frame_image,
        resolution=resolution,
        api_name=api_name,
    )


class KlingHandler(BaseAPIHandler):
    """Kling Image2Video handler."""

    def _validate_media(self, file_path, file_type='image'):
        """Kling-specific image validation with size and ratio checks.

        Args:
            file_path: Path to the file to validate.
            file_type: 'image' or 'video'.

        Returns:
            tuple: (is_valid, reason_string)
        """
        if file_type == 'video':
            return super()._validate_media(file_path, file_type)
        try:
            validation_rules = self.api_defs.get('validation', {})
            file_path_obj = file_path if isinstance(file_path, Path) else Path(file_path)
            file_size_mb = file_path_obj.stat().st_size / (1024 * 1024)
            min_dimensions = validation_rules.get('min_dimension', 300)
            aspect_ratio_range = validation_rules.get('aspect_ratio', [0.4, 2.5])

            with Image.open(file_path) as img:
                w, h = img.size
                if file_size_mb >= validation_rules.get('max_size_mb', 32):
                    return False, "Size > 32MB"
                if w <= min_dimensions or h <= min_dimensions:
                    return False, f"Dims {w}x{h} too small"
                ratio = w / h
                if not (aspect_ratio_range[0] <= ratio <= aspect_ratio_range[1]):
                    return False, f"Ratio {ratio:.2f} invalid"
                return True, f"{w}x{h}, {ratio:.2f}"
        except Exception as e:
            return False, f"Error: {str(e)}"

    def _resolve_model(self, task_config):
        """Model version for a task: per-task value, else the config-wide one.

        The per-task override lets one batch mix model versions — e.g. an A/B
        baseline where each prompt runs on the version it currently ships with.
        """
        return task_config.get('model_version',
                               self.config.get('model_version', 'v2.1'))

    def _make_api_call(self, file_path, task_config, attempt):
        """Make Kling API call (old /Image2Video route)."""
        return predict_image_to_video(
            self.client,
            file_path,
            prompt=task_config['prompt'],
            mode=task_config.get('mode', 'std'),
            duration=task_config.get('duration', 5),
            cfg=0.5,
            model=self._resolve_model(task_config),
            negative_prompt=task_config.get('negative_prompt', ''),
            sound_enabled=task_config.get('sound_enabled', False),
            multishot_type=task_config.get('multishot_type', 'none'),
            multishot_df=task_config.get('multishot_df', {"headers": ["prompt", "duration"], "data": [], "metadata": None}),
            end_frame_image=None,
            resolution=task_config.get('resolution', '720p'),
            api_name=self.api_defs['api_name']
        )

    def _build_payload(self, image_url, task_config):
        """Request body for the v3 ``/image-to-video/kling`` route.

        Fields a model doesn't take are left out rather than sent empty: the
        route rejects e.g. ``cfg_scale`` on v2.x and ``resolution`` on anything
        but the turbo / 4.0 models.
        """
        model = kling_model_name(self._resolve_model(task_config))
        payload = {
            'model_name': model,
            'image_url': image_url,
            'prompt': task_config['prompt'],
            'duration': int(task_config.get('duration', 5)),
        }
        is_v2 = model in KLING_V2_MODELS          # kling-3.0-turbo / 4.0 / 4.0-flash
        is_omni = model in KLING_OMNI_MODELS
        if not is_v2 and '-master' not in model:
            payload['mode'] = task_config.get('mode', 'std')
        if not is_v2 and not is_omni and task_config.get('negative_prompt'):
            payload['negative_prompt'] = task_config['negative_prompt']
        if model.startswith('kling-v1'):
            payload['cfg_scale'] = task_config.get('cfg', 0.5)
        if model in KLING_SOUND_MODELS:
            payload['sound'] = 'on' if task_config.get('sound_enabled') else 'off'
        if is_v2:
            payload['resolution'] = task_config.get('resolution', '720p')
        if is_omni and task_config.get('aspect_ratio'):
            payload['aspect_ratio'] = task_config['aspect_ratio']

        shots = (task_config.get('multishot_df') or {}).get('data') or []
        shot_type = task_config.get('multishot_type', 'none')
        if shot_type and shot_type != 'none':
            payload['multi_shot'] = True
            payload['shot_type'] = shot_type
            if shots:
                payload['multi_prompt'] = [
                    {'index': i, 'prompt': row[0], 'duration': int(row[1])}
                    for i, row in enumerate(shots, 1)
                ]
        return payload

    def _general_api_call(self, file_path, task_config, attempt):
        """Run one Kling image-to-video job through the general API.

        Returns the same (url, video_dict, video_id, task_id, error) tuple the
        old /Image2Video endpoint did, so _handle_result is unchanged.
        """
        image_url = self._media_url(file_path)
        payload = self._build_payload(image_url, task_config)
        try:
            data = self._call_general_api(self.api_defs['general_route'], payload)
        except GeneralAPIError as e:
            reason = f"{e.error_code}: {e}" if e.error_code else str(e)
            return None, None, None, e.vendor_task_id, reason
        return data.get('video_url'), None, data.get('video_id'), data.get('vendor_task_id'), None
    
    def _handle_result(self, result, file_path, task_config, output_folder, 
                      metadata_folder, base_name, file_name, start_time, attempt):
        """Handle Kling API result."""
        url, video_dict, video_id, task_id, error = result[:5]
        processing_time = time.time() - start_time
        
        self.logger.info(f" Video ID: {video_id}, Task ID: {task_id}")
        
        # Check for API error
        if error:
            self.logger.info(f" ❌ API Error: {error}")
            metadata = {
                'video_id': video_id, 'task_id': task_id, 'error': error,
                'model': self._resolve_model(task_config),
                'attempts': attempt + 1, 'success': False,
                'processing_time_seconds': round(processing_time, 1)
            }
            self.processor.save_kling_metadata(Path(metadata_folder), base_name, file_name, 
                                              metadata, task_config)
            return False
        
        # Try to save video
        output_path = Path(output_folder) / f"{base_name}_generated.mp4"
        video_saved = False
        
        # Method 1: URL download
        if url:
            video_saved = self.processor.download_file(url, output_path)
        
        # Method 2: Local file copy
        if not video_saved and video_dict and 'video' in video_dict:
            local_path = Path(video_dict['video'])
            if local_path.exists():
                shutil.copy2(local_path, output_path)
                video_saved = True
        
        # Save metadata
        metadata = {
            'output_url': url, 'video_id': video_id, 'task_id': task_id,
            'generated_video': output_path.name if video_saved else None,
            'model': self._resolve_model(task_config),
            'attempts': attempt + 1, 'success': video_saved,
            'processing_time_seconds': round(processing_time, 1)
        }
        
        self.processor.save_kling_metadata(Path(metadata_folder), base_name, file_name, 
                                          metadata, task_config)
        
        if video_saved:
            self.logger.info(f" ✅ Generated: {output_path.name}")
        
        return video_saved
