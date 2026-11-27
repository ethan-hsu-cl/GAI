"""Pixverse Image-to-Video API Handler (/submit_3) - Only unique logic."""
from pathlib import Path
from gradio_client import handle_file
import shutil
import time
import re
from datetime import datetime
from .base_handler import BaseAPIHandler
from .pixverse_effect_handler import (pixverse_template_id, pixverse_templates, pixverse_duration,
                                      pixverse_common_fields, pixverse_result)
from core.path_utils import safe_path_name, name_room


class PixverseI2vHandler(BaseAPIHandler):
    """Pixverse image-to-video handler (single image per call, /submit_3).

    Exposes the AI-audio toggle (generate_audio_switch), prompt/negative_prompt,
    motion_mode and style. Note: PixVerse rejects AI audio when a template/effect
    is applied — for effect + sound use the pixverse_effect handler (/submit_5).
    """

    def validate_structure(self, tasks, config):
        """Validate Pixverse with base_folder/effect subfolders.

        Args:
            tasks: List of task configuration dictionaries.
            config: Full processor configuration dictionary.

        Returns:
            list: Valid enhanced task dictionaries with folder paths.

        Raises:
            ValidationError: If invalid files are found.
        """
        return self._validate_base_folder_effects_structure(
            tasks, config, effect_key='effect', custom_effect_key='custom_effect_id',
            parallel=True
        )

    def _make_api_call(self, file_path, task_config, attempt):
        """Make Pixverse API call."""
        default_settings = self.config.get("default_settings", {})
        custom_effect_id = task_config.get("custom_effect_id", "")
        effect = task_config.get("effect", "none")

        if custom_effect_id:
            self.logger.info(f"   Using custom effect: {effect} (id={custom_effect_id})")
        elif effect and effect != "none":
            self.logger.info(f"   Using preset effect: {effect}")

        return self.client.predict(
            model=default_settings.get("model", "v6"),
            duration=default_settings.get("duration", "5s"),
            v6_duration=default_settings.get("v6_duration", 5),
            motion_mode=default_settings.get("motion_mode", "normal"),
            quality=default_settings.get("quality", "540p"),
            style=default_settings.get("style", "none"),
            effect=effect if not custom_effect_id else "none",
            custom_effect_id=custom_effect_id,
            negative_prompt=task_config.get("negative_prompt", ""),
            prompt=task_config.get("prompt", ""),
            use_url=False,
            image=handle_file(str(file_path)),
            image_url="",
            seed=default_settings.get("seed", -1),
            generate_audio_switch=default_settings.get("generate_audio", False),
            generate_multi_clip_switch=default_settings.get("generate_multi_clip", False),
            thinking_type=default_settings.get("thinking_type", "auto"),
            api_name=self.api_defs["api_name"]
        )
    
    def _build_payload(self, image_url, task_config):
        """Request body for the v3 ``/image-to-video/pixverse`` route.

        ``effect`` takes a standard template id: custom_effect_id, else the
        preset effect name looked up in PixVerse's template list.
        """
        settings = self.config.get("default_settings", {})
        model = task_config.get("model", settings.get("model", "v6"))
        payload = {
            "model": model,
            "image_url": image_url,
            "prompt": task_config.get("prompt", "") or "",
            "duration": pixverse_duration(model, settings),
            "quality": settings.get("quality", "540p"),
        }
        payload.update(pixverse_common_fields(model, settings, task_config))
        template_id = pixverse_template_id(self, task_config.get("effect"),
                                           task_config.get("custom_effect_id"))
        if template_id:
            payload["effect"] = template_id
            if not payload["prompt"].strip():
                # The route requires a non-empty prompt; effect tasks usually
                # leave it blank, so use the template's own prompt.
                template = pixverse_templates(self, [template_id]).get(template_id) or {}
                payload["prompt"] = (template.get("display_prompt")
                                     or template.get("display_name")
                                     or task_config.get("effect") or "")
            if "sound_effect_switch" in settings or "sound_effect_switch" in task_config:
                payload["sound_effect_switch"] = bool(
                    task_config.get("sound_effect_switch", settings.get("sound_effect_switch")))
        return payload

    def _general_api_call(self, file_path, task_config, attempt):
        """Run one PixVerse image-to-video job through the general API; returns
        the old /submit_3 result shape so _handle_result is unchanged."""
        payload = self._build_payload(self._media_url(file_path), task_config)
        if payload.get("effect"):
            self.logger.info(f"   Using effect: {task_config.get('effect', '')} (id={payload['effect']})")
        return pixverse_result(self, self.api_defs["general_route"], payload)

    def _handle_result(self, result, file_path, task_config, output_folder, 
                      metadata_folder, base_name, file_name, start_time, attempt):
        """Handle Pixverse API result."""
        if not isinstance(result, tuple):
            raise ValueError(f"Invalid API response format: {result}")
        
        # Capture all fields
        all_fields = self.processor._capture_all_api_fields(
            result, ['output_url', 'output_video', 'error_message', 'completion_time', 'elapsed_time'])
        
        error_message = all_fields.get('error_message')
        
        # Extract VideoID
        video_id = None
        if error_message and "VideoID:" in error_message:
            match = re.search(r'VideoID:\s*(\d+)', error_message)
            if match:
                video_id = match.group(1)
        
        if video_id:
            self.logger.info(f" Video ID: {video_id}")

        # Try to save video first (prioritize video output over error checking)
        output_url = all_fields.get('output_url')
        output_video = result[1] if len(result) > 1 else None

        effect = task_config.get("effect", "none")
        output_video_name = f"{base_name}_{safe_path_name(effect).replace(' ', '_')}_effect.mp4"
        # Drop the effect if the name won't fit under Windows' path limit; the
        # folder already names it and the report matches on base_name
        if len(output_video_name) > name_room(output_folder):
            output_video_name = f"{base_name}_effect.mp4"
        output_path = Path(output_folder) / output_video_name
        
        video_saved = False
        if output_url:
            video_saved = self.processor.download_file(output_url, output_path)
        
        if not video_saved and output_video and isinstance(output_video, dict) and "video" in output_video:
            local_path = Path(output_video["video"])
            if local_path.exists():
                shutil.copy2(local_path, output_path)
                video_saved = True
        
        # If video wasn't saved, check for actual error
        if not video_saved:
            # Log the error message for debugging
            if error_message:
                self.logger.info(f"   ❌ API Error: {error_message}")
            
            # Save failure metadata
            processing_time = time.time() - start_time
            default_settings = self.config.get("default_settings", {})
            metadata = {
                'effect_name': effect,
                'model': default_settings.get("model", "v6"),
                'video_id': video_id,
                'error': error_message or 'Video download/save failed',
                'processing_time_seconds': round(processing_time, 1),
                'processing_timestamp': datetime.now().isoformat(),
                'attempts': attempt + 1,
                'success': False,
                'api_name': self.api_name,
                **all_fields
            }
            self.processor.save_metadata(Path(metadata_folder), base_name, file_name,
                                        metadata, task_config)
            return False
        
        # Save success metadata
        processing_time = time.time() - start_time
        default_settings = self.config.get("default_settings", {})
        
        metadata = {
            'effect_name': effect,
            'model': default_settings.get("model", "v6"),
            'video_id': video_id,
            'generated_video': output_video_name,
            'processing_time_seconds': round(processing_time, 1),
            'processing_timestamp': datetime.now().isoformat(),
            'attempts': attempt + 1,
            'success': True,
            'api_name': self.api_name,
            **all_fields
        }
        
        self.processor.save_metadata(Path(metadata_folder), base_name, file_name,
                                    metadata, task_config)
        self.logger.info(f" ✅ Generated: {output_video_name}")

        return True
