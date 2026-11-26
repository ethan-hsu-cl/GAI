"""Vidu Effects API Handler - Only unique logic."""
from pathlib import Path
from gradio_client import handle_file
import time
from datetime import datetime
from core.general_api import GeneralAPIError
from .base_handler import BaseAPIHandler
from core.path_utils import safe_path_name, name_room


class ViduEffectsHandler(BaseAPIHandler):
    """Vidu Effects handler."""

    def validate_structure(self, tasks, config):
        """Validate Vidu Effects with base_folder/effect subfolders.

        Supports both 'effect' and 'custom_effect_name' keys.

        Args:
            tasks: List of task configuration dictionaries.
            config: Full processor configuration dictionary.

        Returns:
            list: Valid enhanced task dictionaries with folder paths.

        Raises:
            ValidationError: If invalid files are found.
        """
        return self._validate_base_folder_effects_structure(
            tasks, config, effect_key='effect', custom_effect_key='custom_effect_name',
            parallel=True
        )

    def _make_api_call(self, file_path, task_config, attempt):
        """Make Vidu Effects API call."""
        prompt = task_config.get('prompt', '') or self.config.get('prompt', '')
        effect = task_config.get('effect', '')
        custom_effect_name = task_config.get('custom_effect_name', '')
        model = task_config.get('model', self.config.get('model_version', 'viduq2-pro'))
        
        # When custom_effect_name is provided, category and effect must be "Custom"
        if custom_effect_name:
            effect = 'Custom'
            task_config['category'] = 'Custom'
        
        self.logger.info(f"   Model: {model}, Effect: {effect}")
        if custom_effect_name:
            self.logger.info(f"   Custom Effect Name: {custom_effect_name}")
        
        return self.client.predict(
            effect=effect,
            prompt=prompt,
            aspect_ratio="as input image",
            area="auto",
            beast="auto",
            bgm=False,
            images=(handle_file(str(file_path)),),
            custom_effect_name=custom_effect_name,
            api_name=self.api_defs['api_name']
        )
    
    @staticmethod
    def vidu_template_id(task_config):
        """Vidu scene template id for a task: custom_effect_name (already an id
        such as 'pole_dance'), else the effect name in snake_case."""
        name = task_config.get('custom_effect_name') or task_config.get('effect', '')
        return '_'.join(str(name).strip().lower().replace('-', ' ').split())

    def _build_payload(self, image_url, task_config):
        """Request body for the v3 ``/video-effect/vidu`` route.

        The old route's model and "as input image" aspect ratio have no v3
        field (the template decides); area/beast only go to the one template
        each applies to.
        """
        params = self.api_defs.get('api_params', {})
        template = self.vidu_template_id(task_config)
        payload = {'template': template, 'image_urls': [image_url]}
        prompt = task_config.get('prompt', '') or self.config.get('prompt', '')
        if prompt:
            payload['prompt'] = prompt
        aspect = task_config.get('aspect_ratio', self.config.get('aspect_ratio'))
        if aspect and ':' in str(aspect):
            payload['aspect_ratio'] = aspect
        if template == 'exotic_princess':
            payload['area'] = task_config.get('area', params.get('area', 'auto'))
        if template == 'beast_companion':
            payload['beast'] = task_config.get('beast', params.get('beast', 'auto'))
        if task_config.get('bgm', self.config.get('bgm', params.get('bgm', False))):
            payload['bgm'] = True
        return payload

    def _general_api_call(self, file_path, task_config, attempt):
        """Run one Vidu effect job through the general API. Returns the old
        route's (video_url, video_url, thumbnail_url, task_id, error) tuple."""
        payload = self._build_payload(self._media_url(file_path), task_config)
        self.logger.info(f"   Template: {payload['template']}")
        try:
            data = self._call_general_api(self.api_defs['general_route'], payload)
        except GeneralAPIError as e:
            reason = f"{e.error_code}: {e}" if e.error_code else str(e)
            return None, None, None, e.vendor_task_id, reason
        url = data.get('video_url')
        return url, url, data.get('cover_url'), data.get('vendor_task_id'), None

    def _handle_result(self, result, file_path, task_config, output_folder, 
                      metadata_folder, base_name, file_name, start_time, attempt):
        """Handle Vidu Effects API result."""
        if not isinstance(result, tuple) or len(result) < 4:
            raise ValueError("Invalid API response format")
        
        # Vidu Effects API returns: (video_url, video_url_duplicate, thumbnail_url, task_id, error_msg)
        output_urls = result[0]  # Video URL
        thumbnail_url = result[2] if len(result) >= 3 else ''
        task_id = result[3] if len(result) >= 4 else ''  # Actual task ID (numeric string)
        
        self.logger.info(f" Task ID: {task_id}")
        
        if not output_urls:
            error = result[4] if len(result) >= 5 else None
            raise ValueError(f"API error: {error}" if error else "No output URLs returned")
        
        # Download video
        output_url = output_urls[0] if isinstance(output_urls, (tuple, list)) else output_urls
        effect_name = safe_path_name(task_config.get('effect', '') or task_config.get('custom_effect_name', '')).replace(' ', '_').replace('-', '_')
        output_video_name = f"{base_name}_{effect_name}_effect.mp4"
        # Drop the effect if the name won't fit under Windows' path limit; the
        # folder already names it and the report matches on base_name
        if len(output_video_name) > name_room(output_folder):
            output_video_name = f"{base_name}_effect.mp4"
        output_path = Path(output_folder) / output_video_name
        
        if not self.processor.download_file(output_url, output_path):
            raise IOError("Video download failed")
        
        # Save success metadata - only essential fields, no config duplication
        processing_time = time.time() - start_time
        metadata = {
            "effect_category": task_config.get('category', ''),
            "effect_name": task_config.get('effect', ''),
            "custom_effect_name": task_config.get('custom_effect_name', ''),
            "model": task_config.get('model', self.config.get('model_version', 'viduq2-pro')),
            "prompt": task_config.get('prompt', ''),
            "video_url": output_url,
            "thumbnail_url": thumbnail_url,
            "task_id": task_id,
            "generated_video": output_video_name,
            "processing_time_seconds": round(processing_time, 1),
            "processing_timestamp": datetime.now().isoformat(),
            "attempts": attempt + 1,
            "success": True,
            "api_name": self.api_name
        }
        
        # Pass empty dict as task_config to prevent config pollution
        self.processor.save_metadata(Path(metadata_folder), base_name, file_name, 
                                    metadata, {})
        self.logger.info(f" ✅ Generated: {output_video_name}")
        
        return True
