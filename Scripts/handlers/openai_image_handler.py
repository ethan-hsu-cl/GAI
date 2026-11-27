"""OpenAI Image API Handler.

Wraps the /openai_image gradio endpoint (gpt-image-N models). Builds on the
shared image-generation base (multi-image input, random source selection,
reference images, generations-per-source, iteration-based processing, and
429-error retry) and adds the parts unique to this endpoint:

* its own model/quality/resolution parameters (independent of Nano Banana)
* the predict() signature (adds ``quality``)

Its response format (``(list[str], str)`` of file paths + status text, instead
of Nano Banana's base64-in-response_data tuple) and its server-side timeout
retry are handled by the shared base.
"""
from gradio_client import handle_file

from .image_generation_base import BaseImageGenerationHandler, keep_if_valid

# v3 /image-generation/openai enums (see the route's schema).
OPENAI_V3_MODELS = (
    'gpt-image-2.6-sunburst', 'gpt-image-2.6-flare', 'gpt-image-2.5-sunburst',
    'gpt-image-2.5-flare', 'gpt-image-2', 'gpt-image-1', 'gpt-image-1.5', 'gpt-image-1-mini',
)
OPENAI_V3_QUALITIES = ('auto', 'low', 'medium', 'high')
OPENAI_V3_ASPECT_RATIOS = ('auto', '1:1', '4:3', '3:4', '16:9', '9:16', '3:2', '2:3', '21:9')
# gpt-image-1 and gpt-image-1.5 take 1K only; the others also take 2K.
OPENAI_1K_ONLY_MODELS = ('gpt-image-1', 'gpt-image-1.5')
# Models limited to OpenAI's three fixed sizes.
OPENAI_FIXED_SIZE_MODELS = ('gpt-image-1', 'gpt-image-1-mini', 'gpt-image-1.5')


def fixed_openai_size(aspect_ratio):
    """Nearest of 1024x1024 / 1024x1536 / 1536x1024 for a 'W:H' ratio."""
    try:
        w, h = (float(x) for x in str(aspect_ratio).split(':'))
    except ValueError:
        return None
    r = w / h
    if r < 0.85:
        return '1024x1536'
    if r > 1 / 0.85:
        return '1536x1024'
    return '1024x1024'


def build_openai_payload(*, model, prompt, quality, resolution, aspect_ratio,
                         image_urls, logger):
    """Request body for v3 ``/image-generation/openai``.

    No ``input_images`` → text-to-image; with them → edit. Values the route
    doesn't accept for the model (2K on gpt-image-1/1.5, 4:5 / 5:4 ratios)
    are left out with a warning rather than sent and rejected.
    """
    model = str(model)
    if model not in OPENAI_V3_MODELS:
        logger.warning(f" ⚠️ model={model!r} is not a v3 OpenAI image model "
                       f"({list(OPENAI_V3_MODELS)}); sending it anyway")
    payload = {
        'model': model,
        'img_prompt': prompt,
        'quality': quality if quality in OPENAI_V3_QUALITIES else 'auto',
    }
    if quality not in OPENAI_V3_QUALITIES:
        logger.warning(f" ⚠️ quality={quality!r} not accepted; using 'auto'")
    aspect_ratio = str(aspect_ratio)
    if model in OPENAI_FIXED_SIZE_MODELS and aspect_ratio not in ('auto', '1:1', '2:3', '3:2'):
        # The gpt-image-1 family only takes 1024x1024 / 1024x1536 / 1536x1024;
        # the route turns e.g. 9:16 into 800x1424, which OpenAI rejects.
        size = fixed_openai_size(aspect_ratio)
        if size:
            logger.warning(f" ⚠️ {model} has no {aspect_ratio} output; requesting size {size}")
            payload['size'] = size
            aspect_ratio = None
    resolutions = ('1K',) if model in OPENAI_1K_ONLY_MODELS else ('1K', '2K')
    if 'size' not in payload:
        keep_if_valid(payload, 'resolution', str(resolution), resolutions, logger)
    keep_if_valid(payload, 'aspect_ratio', aspect_ratio, OPENAI_V3_ASPECT_RATIOS, logger)
    if image_urls:
        payload['input_images'] = list(image_urls)[:16]
        if len(image_urls) > 16:
            logger.warning(f" ⚠️ {len(image_urls)} input images; the route takes 16, sending the first 16")
    return payload


class OpenaiImageHandler(BaseImageGenerationHandler):
    """Handler for the /openai_image endpoint."""

    # Conservative per-call image cap; can be overridden per-task with max_images.
    MODEL_MAX_IMAGES = {
        'gpt-image-1': 10,
        'gpt-image-2': 10,
    }

    DEFAULT_MAX_IMAGES = 10
    DEFAULT_MIN_IMAGES = 1

    DEFAULT_MODEL = 'gpt-image-2'
    DEFAULT_QUALITY = 'auto'
    DEFAULT_RESOLUTION = '1K'

    def _make_api_call(self, file_path, task_config, attempt):
        """Build the image list (parity with nano_banana) and call /openai_image."""
        api_params = self.api_defs.get('api_params', {})
        model = task_config.get('model') or api_params.get('model', self.DEFAULT_MODEL)
        quality = str(task_config.get('quality') or api_params.get('quality', self.DEFAULT_QUALITY))
        resolution = str(task_config.get('resolution') or api_params.get('resolution', self.DEFAULT_RESOLUTION))

        images_list, aspect_ratio = self._build_images_payload(file_path, task_config)
        if images_list is None:
            return ([], "No images selected")

        max_images = self.MODEL_MAX_IMAGES.get(model, self.DEFAULT_MAX_IMAGES)
        self.logger.info(f"   Model: {model}, Quality: {quality}, Resolution: {resolution}, Aspect: {aspect_ratio}")
        self.logger.debug(f" 📷 Sending {len(images_list)} images (max {max_images} for {model})")

        prompt = task_config['prompt']
        return self.client.predict(
            prompt=prompt,
            model=model,
            quality=quality,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            images=images_list,
            api_name=self.api_defs['api_name'],
        )

    def _build_general_payload(self, task_config, image_urls, aspect_ratio):
        """Request body for v3 ``/image-generation/openai``."""
        return build_openai_payload(
            model=self._param(task_config, 'model', self.DEFAULT_MODEL),
            prompt=task_config['prompt'],
            quality=str(self._param(task_config, 'quality', self.DEFAULT_QUALITY)),
            resolution=str(self._param(task_config, 'resolution', self.DEFAULT_RESOLUTION)),
            aspect_ratio=aspect_ratio,
            image_urls=image_urls,
            logger=self.logger,
        )
