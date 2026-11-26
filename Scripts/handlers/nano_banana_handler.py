"""Nano Banana API Handler - Gemini multi-image generation."""
import base64
from pathlib import Path
from gradio_client import handle_file
import time
from datetime import datetime
from .image_generation_base import BaseImageGenerationHandler, keep_if_valid

# v3 /image-generation/google (see the route's schema).
GOOGLE_V3_MODELS = (
    'gemini-2.5-flash-image', 'gemini-3-pro-image', 'gemini-3.1-flash-image',
    'gemini-3.1-flash-lite-image', 'gemini-nano-banana-2.1',
)
GOOGLE_V3_MAX_IMAGES = {'gemini-2.5-flash-image': 3}
GOOGLE_V3_ASPECT_RATIOS = (
    'auto', '1:1', '2:3', '3:2', '3:4', '4:3', '4:5', '5:4', '9:16', '16:9', '21:9',
)


def google_model_name(model):
    """Config model ('gemini-3-pro-image-preview', …) -> v3 enum value
    ('gemini-3-pro-image', …): the v3 names drop the '-preview' suffix."""
    m = str(model).strip()
    return m[:-len('-preview')] if m.endswith('-preview') else m


def build_google_payload(*, model, prompt, resolution, aspect_ratio, image_urls, logger):
    """Request body for v3 ``/image-generation/google``.

    ``resolution`` is only honoured by gemini-3-pro-image, so it is sent for
    that model only.
    """
    model = google_model_name(model)
    if model not in GOOGLE_V3_MODELS:
        logger.warning(f" ⚠️ model={model!r} is not a v3 Gemini image model "
                       f"({list(GOOGLE_V3_MODELS)}); sending it anyway")
    payload = {'prompt': prompt, 'model': model}
    if image_urls:
        limit = GOOGLE_V3_MAX_IMAGES.get(model, 14)
        if len(image_urls) > limit:
            logger.warning(f" ⚠️ {len(image_urls)} input images; {model} takes {limit}, sending the first {limit}")
        payload['image_urls'] = list(image_urls)[:limit]
    if model == 'gemini-3-pro-image':
        keep_if_valid(payload, 'resolution', str(resolution), ('1K', '2K', '4K'), logger)
    keep_if_valid(payload, 'aspect_ratio', str(aspect_ratio), GOOGLE_V3_ASPECT_RATIOS, logger)
    return payload


def _fetch_as_base64(url, processor):
    """Download ``url`` and return ``image/<ext>;base64,<data>``."""
    import tempfile
    ext = Path(url.split('?')[0]).suffix.lstrip('.').lower() or 'png'
    ext = 'jpeg' if ext == 'jpg' else ext
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / f"image.{ext}"
        if not processor.download_file(url, dest):
            raise IOError(f"download failed: {url}")
        return f"image/{ext};base64," + base64.b64encode(dest.read_bytes()).decode()


def google_parts_as_base64(data, processor):
    """The v3 google job output's ``parts`` in the old /nano_banana
    response_data shape: Image parts carry base64 (a URL is downloaded and
    encoded, a ``data:`` URL is unwrapped), Text parts pass through."""
    parts = []
    for part in (data or {}).get('parts') or []:
        if not isinstance(part, dict):
            continue
        item = dict(part)
        value = item.get('data')
        if item.get('type') == 'Image' and isinstance(value, str):
            if value.startswith(('http://', 'https://')):
                item['data'] = _fetch_as_base64(value, processor)
            elif value.startswith('data:'):
                item['data'] = value[len('data:'):]
        parts.append(item)
    return parts


class NanoBananaHandler(BaseImageGenerationHandler):
    """Gemini-based image generation handler (Nano Banana endpoint).

    Supports:
        - gemini-2.5-flash-image: max 3 images (faster)
        - gemini-3-pro-image-preview: max 14 images (better quality)
        - gemini-3.1-flash-image-preview: max 14 images

    Modes (inherited from BaseImageGenerationHandler):
        - Standard: 1 source image + optional Additional folder images
        - Random Source Selection: N images chosen from Source folder per call
    """

    MODEL_MAX_IMAGES = {
        'gemini-2.5-flash-image': 3,
        'gemini-3-pro-image-preview': 14,
        'gemini-3.1-flash-image-preview': 14,
    }
    DEFAULT_MAX_IMAGES = 3
    DEFAULT_MODEL = 'gemini-2.5-flash-image'

    def _make_api_call(self, file_path, task_config, attempt):
        """Make Nano Banana API call with multi-image support.

        Args:
            file_path: Path to the source image file.
            task_config: Task configuration dictionary.
            attempt: Current attempt number (0-indexed).

        Returns:
            tuple: API response tuple (response_id, error_msg, response_data).
        """
        model = task_config.get('model', self.DEFAULT_MODEL)
        resolution = str(task_config.get('resolution') or '1K')

        paths, aspect_ratio = self._select_image_paths(file_path, task_config)
        if paths is None:
            return (None, "No images selected", [])
        images_list = [handle_file(p) for p in paths]

        max_images = self.MODEL_MAX_IMAGES.get(model, self.DEFAULT_MAX_IMAGES)
        self.logger.debug(f" 📷 Sending {len(images_list)} images (max {max_images} for {model})")
        self.logger.debug(f" 📐 Using aspect ratio: {aspect_ratio}")

        return self.client.predict(
            prompt=task_config['prompt'],
            model=model,
            images=images_list,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            api_name=self.api_defs['api_name']
        )

    def _select_image_paths(self, file_path, task_config):
        """Pick the input images for one call (sources first, references
        appended after them) and record them on ``task_config`` for metadata.

        Returns:
            tuple: ``(list[str] paths, aspect_ratio)``, or ``(None, None)`` when
            random source selection yielded no images.
        """
        use_random_source = task_config.get('use_random_source_selection', False)
        text_to_image = task_config.get('text_to_image', False)

        if text_to_image:
            # No source image — generate from the prompt alone. Reference images
            # (if any) are still sent so they can guide the generation.
            ref_image_paths = task_config.get('_reference_images', [])
            paths = [str(ref) for ref in ref_image_paths]
            task_config['_call_all_images'] = list(ref_image_paths)
            task_config['_call_additional_images'] = []
            if ref_image_paths:
                self.logger.info(f" ✍️ Text-to-image with {len(ref_image_paths)} reference image(s)")
            else:
                self.logger.info(" ✍️ Text-to-image (prompt only, no images)")
            aspect_ratio = str(self._get_aspect_ratio(file_path, task_config))
        elif use_random_source:
            iteration_index = task_config.get('_iteration_index')
            if iteration_index is None:
                source_images = self._get_source_images_for_task(task_config)
                try:
                    iteration_index = next(
                        i for i, img in enumerate(source_images)
                        if str(img) == str(file_path)
                    )
                except StopIteration:
                    iteration_index = 0

            selected_images = self._get_random_source_selection(task_config, iteration_index)
            if not selected_images:
                self.logger.error(" ❌ No images selected for API call")
                return None, None

            task_config['_call_all_images'] = [str(img) for img in selected_images]
            task_config['_call_additional_images'] = []

            paths = [str(img) for img in selected_images]

            ref_image_paths = task_config.get('_reference_images', [])
            if ref_image_paths:
                paths = paths + [str(ref) for ref in ref_image_paths]
                task_config['_call_all_images'] = [str(img) for img in selected_images] + ref_image_paths
                self.logger.info(f" 📎 Appended {len(ref_image_paths)} reference images after sources")

            self.logger.info(f" 📷 Sending {len(paths)} images to API: {[img.name for img in selected_images]}")
            aspect_ratio = str(self._get_aspect_ratio(selected_images[0], task_config))
        else:
            additional_imgs = self._get_additional_images(file_path, task_config)
            task_config['_call_additional_images'] = additional_imgs
            task_config['_call_all_images'] = [str(file_path)] + additional_imgs

            paths = [str(file_path)] + [str(p) for p in additional_imgs if p]

            ref_image_paths = task_config.get('_reference_images', [])
            if ref_image_paths:
                paths = paths + [str(ref) for ref in ref_image_paths]
                task_config['_call_all_images'] = [str(file_path)] + additional_imgs + ref_image_paths
                self.logger.info(f" 📎 Appended {len(ref_image_paths)} reference images after sources")

            aspect_ratio = str(self._get_aspect_ratio(file_path, task_config))

        return paths, aspect_ratio

    def _build_general_payload(self, task_config, image_urls, aspect_ratio):
        """Request body for v3 ``/image-generation/google``."""
        return build_google_payload(
            model=task_config.get('model', self.DEFAULT_MODEL),
            prompt=task_config['prompt'],
            resolution=str(task_config.get('resolution') or '1K'),
            aspect_ratio=aspect_ratio,
            image_urls=image_urls,
            logger=self.logger,
        )

    def _general_result(self, data, error):
        """The old ``(response_id, error_msg, response_data)`` tuple, with every
        Image part's data as base64 (what ``save_nano_responses`` decodes)."""
        if error:
            return None, error, []
        return (data or {}).get('id'), None, google_parts_as_base64(data, self.processor)

    def _handle_result(self, result, file_path, task_config, output_folder,
                       metadata_folder, base_name, file_name, start_time, attempt):
        """Handle Nano Banana API result — response format: (response_id, error_msg, response_data).

        Args:
            result: API response tuple.
            file_path: Path to the source image file.
            task_config: Task configuration dictionary.
            output_folder: Path to save generated outputs.
            metadata_folder: Path to save metadata files.
            base_name: Base name for output files.
            file_name: Original source file name.
            start_time: Processing start timestamp.
            attempt: Current attempt number (0-indexed).

        Returns:
            bool: True if processing succeeded, False otherwise.
        """
        response_id, error_msg, response_data = result[:3]
        processing_time = time.time() - start_time

        self.logger.info(f" Response ID: {response_id}")

        use_random_source = task_config.get('use_random_source_selection', False)
        additional_imgs = task_config.get('_call_additional_images', [])
        additional_imgs_info = [Path(img).name for img in additional_imgs if img]
        ref_image_paths = task_config.get('_reference_images', [])
        ref_imgs_info = [Path(img).name for img in ref_image_paths if img]
        all_imgs = task_config.get('_call_all_images', [])
        all_imgs_info = [Path(img).name for img in all_imgs if img]

        is_failed = False
        failure_reason = error_msg if error_msg else None
        has_images_in_response = False
        text_responses_list = []
        all_error_messages = []

        if error_msg:
            all_error_messages.append(error_msg)

        if response_data and isinstance(response_data, list):
            for item in response_data:
                if isinstance(item, dict):
                    item_data = item.get('data')
                    item_type = item.get('type')

                    if item_data == 'BLOCKED_MODERATION':
                        is_failed = True
                        failure_reason = 'BLOCKED_MODERATION'
                        all_error_messages.append('BLOCKED_MODERATION')
                    elif item_type == 'Text':
                        text_content = str(item_data) if item_data else ''
                        if text_content:
                            text_responses_list.append(text_content)
                            all_error_messages.append(text_content)
                    elif item_type == 'Image':
                        has_images_in_response = True
                    else:
                        if item_type or item_data:
                            unknown_msg = f"Unknown response type: {item_type}, data: {item_data}"
                            all_error_messages.append(unknown_msg)
                            self.logger.warning(f" ⚠️ {unknown_msg}")

        if not response_data or (isinstance(response_data, list) and len(response_data) == 0):
            is_failed = True
            if not failure_reason:
                failure_reason = "No content parts in response"
                all_error_messages.append(failure_reason)

        if text_responses_list and not has_images_in_response:
            is_failed = True
            if not failure_reason:
                failure_reason = text_responses_list[0]
                if not any(failure_reason.lower().startswith(p) for p in ['error', 'failed', 'blocked', 'invalid']):
                    failure_reason = f"Error: {failure_reason}"

        if error_msg or is_failed:
            if text_responses_list:
                self.logger.info(f" ❌ API Error: {failure_reason}")
                self.logger.info(f" 📝 Text response: {text_responses_list[0][:200]}")
            else:
                self.logger.info(f" ❌ API Error: {failure_reason}")

            metadata = {
                'response_id': response_id,
                'error': failure_reason,
                'success': False,
                'attempts': attempt + 1,
                'processing_time_seconds': round(processing_time, 1),
                'processing_timestamp': datetime.now().isoformat(),
                'api_name': self.api_name
            }
            if all_error_messages:
                metadata['all_errors'] = all_error_messages
            if text_responses_list:
                metadata['text_responses'] = text_responses_list
            combined_errors = str(failure_reason or '') + ' '.join(str(e) for e in all_error_messages)
            if self._is_error_429(combined_errors):
                task_config['_last_error_is_429'] = True
                metadata['error429_retries'] = self._read_error429_retries(base_name, metadata_folder) + 1
            if use_random_source and all_imgs_info:
                metadata['all_images_used'] = all_imgs_info
                metadata['random_source_selection'] = True
            elif additional_imgs_info:
                metadata['additional_images_used'] = additional_imgs_info
            gen_idx = task_config.get('_generation_index')
            gens_per_source = task_config.get('_generations_per_source', 1)
            if gen_idx is not None and gens_per_source > 1:
                metadata['generation_index'] = gen_idx
                metadata['generations_per_source'] = gens_per_source
            if task_config.get('_base_name'):
                metadata['_base_name'] = task_config['_base_name']
            self.processor.save_nano_metadata(Path(metadata_folder), base_name, file_name,
                                              metadata, task_config)
            return False

        saved_files, text_responses = self.processor.save_nano_responses(
            response_data, Path(output_folder), base_name)
        has_images = len(saved_files) > 0

        if not has_images:
            error_reason = "No images generated"
            if text_responses_list:
                error_reason = text_responses_list[0]
                if not any(error_reason.lower().startswith(p) for p in ['error', 'failed', 'blocked', 'invalid']):
                    error_reason = f"Error: {error_reason}"
            elif text_responses:
                text_contents = [tr.get('content', '') for tr in text_responses if isinstance(tr, dict)]
                if text_contents:
                    error_reason = text_contents[0]
                    if not any(error_reason.lower().startswith(p) for p in ['error', 'failed', 'blocked', 'invalid']):
                        error_reason = f"Error: {error_reason}"

            self.logger.info(f" ❌ {error_reason}")

            metadata = {
                'response_id': response_id,
                'error': error_reason,
                'success': False,
                'attempts': attempt + 1,
                'processing_time_seconds': round(processing_time, 1),
                'processing_timestamp': datetime.now().isoformat(),
                'api_name': self.api_name
            }
            if text_responses_list:
                metadata['text_responses'] = text_responses_list
            elif text_responses:
                metadata['text_responses'] = text_responses
            if self._is_error_429(error_reason):
                task_config['_last_error_is_429'] = True
                metadata['error429_retries'] = self._read_error429_retries(base_name, metadata_folder) + 1
            if use_random_source and all_imgs_info:
                metadata['all_images_used'] = all_imgs_info
                metadata['random_source_selection'] = True
            elif additional_imgs_info:
                metadata['additional_images_used'] = additional_imgs_info
            gen_idx = task_config.get('_generation_index')
            gens_per_source = task_config.get('_generations_per_source', 1)
            if gen_idx is not None and gens_per_source > 1:
                metadata['generation_index'] = gen_idx
                metadata['generations_per_source'] = gens_per_source
            if task_config.get('_base_name'):
                metadata['_base_name'] = task_config['_base_name']
            self.processor.save_nano_metadata(Path(metadata_folder), base_name, file_name,
                                              metadata, task_config)
            return False

        # Success
        metadata = {
            'response_id': response_id,
            'saved_files': [Path(f).name for f in saved_files],
            'text_responses': text_responses,
            'success': True,
            'attempts': attempt + 1,
            'images_generated': len(saved_files),
            'processing_time_seconds': round(processing_time, 1),
            'processing_timestamp': datetime.now().isoformat(),
            'api_name': self.api_name
        }
        if use_random_source and all_imgs_info:
            metadata['all_images_used'] = all_imgs_info
            metadata['random_source_selection'] = True
            metadata['min_images'] = task_config.get('min_images', self.DEFAULT_MIN_IMAGES)
            metadata['max_images'] = task_config.get('max_images',
                self.MODEL_MAX_IMAGES.get(task_config.get('model', self.DEFAULT_MODEL), self.DEFAULT_MAX_IMAGES))
        elif additional_imgs_info:
            metadata['additional_images_used'] = additional_imgs_info
        if ref_imgs_info:
            metadata['reference_images_used'] = ref_imgs_info
        gen_idx = task_config.get('_generation_index')
        gens_per_source = task_config.get('_generations_per_source', 1)
        if gen_idx is not None and gens_per_source > 1:
            metadata['generation_index'] = gen_idx
            metadata['generations_per_source'] = gens_per_source
        if task_config.get('_base_name'):
            metadata['_base_name'] = task_config['_base_name']

        self.processor.save_nano_metadata(Path(metadata_folder), base_name, file_name,
                                          metadata, task_config)

        self.logger.info(f" ✅ Generated: {len(saved_files)} images")
        if use_random_source and all_imgs_info:
            self.logger.info(f" 🖼️ Input images ({len(all_imgs_info)}): {', '.join(all_imgs_info)}")
        elif additional_imgs_info:
            self.logger.info(f" 🖼️ Additional images: {', '.join(additional_imgs_info)}")

        return True
