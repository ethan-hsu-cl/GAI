"""Pixverse Effect API Handler (/submit_5 — template/effect, up to 4 image inputs)."""
from pathlib import Path
from gradio_client import handle_file
import json
import shutil
import time
import random
import re
import threading
from datetime import datetime
from core.general_api import GeneralAPIError
from .base_handler import BaseAPIHandler
from core.path_utils import safe_path_name, name_room, fit_name, SUFFIX_ROOM

# --- v3 general-API helpers shared by the PixVerse handlers -----------------

PIXVERSE_TEMPLATES_ROUTE = '/video-effect-templates/pixverse'
# Models that take generate_audio_switch / thinking_type, and generate_multi_clip_switch
PIXVERSE_AUDIO_MODELS = {'v5.5', 'v5.6', 'v6', 'v6-max', 'c1'}
PIXVERSE_MULTI_CLIP_MODELS = {'v5.5', 'v6', 'v6-max'}
# Models whose duration is any 1-15 s (older ones take 5 or 8, v5.5/v5.6 5/8/10)
PIXVERSE_FREE_DURATION_MODELS = {'v6', 'v6-max', 'c1'}
PIXVERSE_STYLES = {'anime', '3d_animation', 'clay', 'comic', 'cyberpunk'}
PIXVERSE_MOTION_MODES = {'normal', 'fast'}

_templates_by_id = {}
_ids_by_name = {}
_templates_lock = threading.Lock()


def pixverse_templates(handler, template_ids):
    """{id: template} for the given PixVerse template ids (cached per process),
    from /video-effect-templates/pixverse. Each template carries
    ``template_mode`` ('standard' or 'workflow'), ``display_name`` etc."""
    ids = [int(t) for t in template_ids]
    with _templates_lock:
        missing = [t for t in ids if t not in _templates_by_id]
        if missing:
            data = handler._call_general_api(
                PIXVERSE_TEMPLATES_ROUTE,
                {'template_ids': ','.join(str(t) for t in missing)})
            for t in data.get('templates') or []:
                _templates_by_id[int(t['template_id'])] = t
        return {t: _templates_by_id[t] for t in ids if t in _templates_by_id}


def pixverse_template_id(handler, effect='', custom_effect_id=''):
    """PixVerse template id for a task: ``custom_effect_id`` when set, else the
    id of the template whose display name is ``effect`` (looked up among the
    newest 100 standard and 100 workflow templates — the list route has no
    paging). None when the task applies no effect."""
    if custom_effect_id not in (None, ''):
        return int(str(custom_effect_id).strip())
    name = str(effect or '').strip()
    if not name or name.lower() == 'none':
        return None
    key = name.casefold()
    with _templates_lock:
        if not _ids_by_name:
            for mode in ('standard', 'workflow'):
                data = handler._call_general_api(
                    PIXVERSE_TEMPLATES_ROUTE, {'template_mode': mode, 'page_size': 100})
                for t in data.get('templates') or []:
                    _templates_by_id[int(t['template_id'])] = t
                    _ids_by_name.setdefault(str(t.get('display_name', '')).casefold(),
                                            int(t['template_id']))
        if key in _ids_by_name:
            return _ids_by_name[key]
    raise ValueError(f"No PixVerse template named '{name}' among the newest templates; "
                     "set custom_effect_id to its template id")


def pixverse_duration(model, settings):
    """Config duration ('5s' / v6_duration 5) -> integer seconds for the v3 route."""
    if model in PIXVERSE_FREE_DURATION_MODELS:
        return int(settings.get('v6_duration', 5))
    return int(str(settings.get('duration', '5s')).lower().rstrip('s'))


def pixverse_common_fields(model, settings, task_config):
    """Optional v3 PixVerse I2V/T2V fields shared by both routes, left out
    when the model doesn't take them or the config holds the "off" value."""
    out = {}
    negative = task_config.get('negative_prompt') or settings.get('negative_prompt')
    if negative:
        out['negative_prompt'] = negative
    motion = settings.get('motion_mode')
    if motion in PIXVERSE_MOTION_MODES:
        out['motion_mode'] = motion
    style = task_config.get('style', settings.get('style'))
    if style in PIXVERSE_STYLES:
        out['style'] = style
    seed = settings.get('seed', -1)
    if seed is not None and int(seed) >= 0:
        out['seed'] = int(seed)
    if model in PIXVERSE_AUDIO_MODELS:
        out['generate_audio_switch'] = bool(settings.get('generate_audio', False))
        if settings.get('thinking_type'):
            out['thinking_type'] = settings['thinking_type']
    if model in PIXVERSE_MULTI_CLIP_MODELS:
        out['generate_multi_clip_switch'] = bool(settings.get('generate_multi_clip', False))
    return out


def pixverse_result(handler, route, payload):
    """Run a PixVerse v3 job and return the old route's result shape,
    (output_url, output_video, error_message, completion_time, elapsed_time).

    The vendor's video id goes into error_message as "VideoID: <id>", where
    the old route put it and where _handle_result already looks for it.
    """
    try:
        data = handler._call_general_api(route, payload)
    except GeneralAPIError as e:
        reason = f"{e.error_code}: {e}" if e.error_code else str(e)
        if e.vendor_task_id:
            reason += f" VideoID: {e.vendor_task_id}"
        return None, None, reason, None, None
    vid = data.get('vendor_task_id')
    return data.get('video_url'), None, (f"VideoID: {vid}" if vid else None), None, None


class PixverseEffectHandler(BaseAPIHandler):
    """Pixverse effects handler driving the /submit_5 template endpoint.

    Each effect's Source/ folder is consumed in groups of `image_count` images
    (1-4) per API call. Selection is either sequential (alphabetical) or
    deterministic random (shuffled with a seed). num_iterations defaults to one
    full pass. Set image_count: 1 to run an effect one-image-per-video.

    Unlike the i2v endpoint, /submit_5 carries `sound_effect_switch`, the
    template-compatible background-sound toggle. It is resolvable per task
    (falling back to default_settings), so one batch can mix sounded and silent
    effects.

    `use_workflow` picks between the classic and the workflow ("new API")
    template paths. Set it per task or in default_settings to force a mode;
    left unset, the first iteration of each effect probes off-then-on and the
    rest of the effect reuses whichever worked (or stays off if neither did).
    """

    MAX_IMAGES_PER_CALL = 4

    def validate_structure(self, tasks, config):
        """Reuse the base_folder/effect_name/Source layout from regular pixverse."""
        return self._validate_base_folder_effects_structure(
            tasks, config, effect_key='effect', custom_effect_key='custom_effect_id',
            parallel=True
        )

    def _resolve_image_count(self, task_config):
        default = self.config.get('default_settings', {}).get('image_count', 1)
        count = int(task_config.get('image_count', default) or 1)
        return max(1, min(count, self.MAX_IMAGES_PER_CALL))

    def _resolve_sound_effect_switch(self, task_config):
        """Per-task sound_effect_switch, falling back to default_settings (default True)."""
        default = self.config.get('default_settings', {}).get('sound_effect_switch', True)
        value = task_config.get('sound_effect_switch', default)
        return bool(value)

    def _resolve_use_workflow(self, task_config, metadata_folder):
        """Return (use_workflow, needs_probe) for a task.

        An explicit per-task or default_settings value wins. Otherwise reuse the
        mode a previous successful iteration recorded, so reruns don't re-probe.
        """
        default = self.config.get('default_settings', {}).get('use_workflow')
        explicit = task_config.get('use_workflow', default)
        if self.uses_general_api(self.api_defs):
            # The v3 route reads the template's own mode; nothing to probe.
            return bool(explicit), False
        if explicit is not None:
            return bool(explicit), False
        for meta_file in sorted(Path(metadata_folder).glob('*_metadata.json')):
            try:
                with open(meta_file, 'r') as f:
                    meta = json.load(f)
            except (json.JSONDecodeError, IOError):
                continue
            if meta.get('success') and 'use_workflow' in meta:
                return bool(meta['use_workflow']), False
        return False, True

    def _probe_use_workflow(self, primary, iter_task, output_folder, metadata_folder,
                            max_retries):
        """Run one iteration with use_workflow off, then on; return the mode that worked or None."""
        for attempt, use_workflow in enumerate((False, True)):
            if attempt >= max_retries:
                break
            iter_task['_use_workflow'] = use_workflow
            self.logger.info(f" 🔍 Probing use_workflow={use_workflow}")
            try:
                if self.process(primary, iter_task, output_folder, metadata_folder,
                                attempt, max_retries):
                    self.logger.info(f" 🔍 use_workflow={use_workflow} works — using it for this effect")
                    return use_workflow
            except Exception as e:
                self.logger.info(f"   ❌ use_workflow={use_workflow} failed: {e}")
        return None

    def _resolve_selection_mode(self, task_config):
        default = self.config.get('default_settings', {}).get('selection_mode', 'sequential')
        mode = str(task_config.get('selection_mode', default) or 'sequential').lower()
        return mode if mode in ('sequential', 'random') else 'sequential'

    def _build_selection_plan(self, source_images, image_count, num_iterations,
                              mode, seed, task_key):
        """Return a list of length num_iterations, each entry a list of image_count Paths.

        Sequential: images consumed in sorted order, cycling when exhausted.
        Random: same, but pool is shuffled with a deterministic seed first.
        """
        if not source_images:
            return []

        pool = list(source_images)
        if mode == 'random':
            rng = random.Random(seed)
            rng.shuffle(pool)

        plan = []
        cursor = 0
        for _ in range(num_iterations):
            picks = []
            for _ in range(image_count):
                if cursor >= len(pool):
                    cursor = 0
                    if mode == 'random':
                        # Re-shuffle for next cycle (same seed → same order)
                        rng = random.Random(seed)
                        rng.shuffle(pool)
                picks.append(pool[cursor])
                cursor += 1
            plan.append(picks)
        return plan

    def process_task(self, task, task_num, total_tasks):
        """Override base: iterate selection plans instead of one-file-at-a-time."""
        folder = Path(task.get('folder', task.get('folder_path', '')))
        source_folder = Path(task.get('source_dir', folder / 'Source'))
        output_folder = Path(task.get('generated_dir', folder / 'Generated_Video'))
        metadata_folder = Path(task.get('metadata_dir', folder / 'Metadata'))

        output_folder.mkdir(parents=True, exist_ok=True)
        metadata_folder.mkdir(parents=True, exist_ok=True)

        effect = task.get('effect', '') or folder.name
        self.logger.info(f"📁 Task {task_num}/{total_tasks}: {effect}")

        source_images = self.processor._get_files_by_type(source_folder, 'image')
        source_images = sorted(source_images, key=lambda p: p.name.lower())
        if not source_images:
            self.logger.warning(f" ⚠️ No source images found in {source_folder}")
            return

        image_count = self._resolve_image_count(task)
        if len(source_images) < image_count:
            self.logger.warning(
                f" ⚠️ {effect}: image_count={image_count} but only "
                f"{len(source_images)} source image(s) available — skipping"
            )
            return

        mode = self._resolve_selection_mode(task)
        default_seed = self.config.get('default_settings', {}).get('random_seed')
        seed_raw = task.get('random_seed', default_seed)
        if seed_raw is None:
            seed = abs(hash(str(folder))) % (2 ** 32)
        else:
            seed = int(seed_raw)

        default_iterations = self.config.get('default_settings', {}).get('num_iterations', 0)
        num_iterations = int(task.get('num_iterations', default_iterations) or 0)
        if num_iterations <= 0:
            num_iterations = len(source_images) // image_count

        if num_iterations <= 0:
            self.logger.warning(f" ⚠️ {effect}: 0 iterations resolved — skipping")
            return

        plan = self._build_selection_plan(source_images, image_count, num_iterations,
                                          mode, seed, str(folder))

        seed_info = f", seed={seed}" if mode == 'random' else ""
        self.logger.info(
            f" 🎬 {effect}: {num_iterations} iterations × {image_count} image(s) "
            f"({mode}{seed_info}, pool={len(source_images)})"
        )

        max_retries = self.api_defs.get('max_retries', 3)
        use_workflow, probing = self._resolve_use_workflow(task, metadata_folder)
        successful = 0
        skipped = 0

        for idx, picks in enumerate(plan):
            base_name = self._make_base_name(idx, picks, len(plan), output_folder, metadata_folder)
            primary = picks[0]

            is_complete, status = self._get_iteration_status(base_name, metadata_folder)
            if is_complete:
                if status == 'success':
                    self.logger.info(f" ⏭️ {idx + 1}/{num_iterations}: {base_name} (already processed)")
                    successful += 1
                else:
                    self.logger.info(f" ⏭️ {idx + 1}/{num_iterations}: {base_name} (failed - max retries reached)")
                skipped += 1
                continue

            picks_label = ", ".join(p.name for p in picks)
            self.logger.info(f" 🖼️ {idx + 1}/{num_iterations}: {picks_label}")

            iter_task = task.copy()
            iter_task['_iteration_index'] = idx
            iter_task['_base_name'] = base_name
            iter_task['_selected_images'] = [str(p) for p in picks]
            iter_task['_image_count'] = image_count
            iter_task['_selection_mode'] = mode
            iter_task['_random_seed'] = seed if mode == 'random' else None

            # The first iteration that actually runs doubles as the use_workflow
            # probe; if neither mode works, keep the default and spend the
            # remaining attempts on it as usual.
            first_attempt = 0
            if probing:
                probing = False
                found = self._probe_use_workflow(primary, iter_task, output_folder,
                                                 metadata_folder, max_retries)
                if found is not None:
                    use_workflow = found
                    first_attempt = max_retries
                    successful += 1
                else:
                    self.logger.info(f" 🔍 Both modes failed — keeping use_workflow={use_workflow}")
                    first_attempt = 2
            iter_task['_use_workflow'] = use_workflow

            for attempt in range(first_attempt, max_retries):
                try:
                    if attempt > 0:
                        self.logger.info(f" 🔄 Retry {attempt}/{max_retries - 1}")
                        time.sleep(5)
                    ok = self.process(primary, iter_task, output_folder, metadata_folder,
                                      attempt, max_retries)
                    if ok:
                        successful += 1
                        break
                except Exception as e:
                    if attempt == max_retries - 1:
                        self.logger.error(f" ❌ All {max_retries} attempts failed: {e}")

            if idx + 1 < num_iterations:
                time.sleep(self.api_defs.get('rate_limit', 3))

        self.logger.info(
            f"✓ Task {task_num}: {successful}/{num_iterations} successful ({skipped} skipped)"
        )

    def _make_base_name(self, iteration_index, picks, total_iterations, *folders):
        """Build a deterministic base name from iteration index and picked image stems,
        cut further if needed so every file named from it fits in folders under
        Windows' path limit."""
        joined = "_".join(p.stem for p in picks)
        if len(joined) > 120:
            joined = joined[:117] + "..."
        width = max(3, len(str(total_iterations)))
        return fit_name(f"iter{iteration_index:0{width}d}_{joined}",
                        name_room(*folders) - SUFFIX_ROOM)

    def _get_iteration_status(self, base_name, metadata_folder):
        """Check whether an iteration's metadata file marks it complete."""
        import json
        meta_file = Path(metadata_folder) / f"{base_name}_metadata.json"
        if not meta_file.exists():
            return False, None
        try:
            with open(meta_file, 'r') as f:
                meta = json.load(f)
        except (json.JSONDecodeError, IOError):
            return False, None

        if meta.get('success', False):
            return True, 'success'
        max_retries = self.api_defs.get('max_retries', 3)
        if meta.get('attempts', 0) >= max_retries:
            return True, 'failed_exhausted'
        return False, None

    def process(self, file_path, task_config, output_folder, metadata_folder,
                attempt, max_retries):
        """Override base process() to use the injected _base_name for naming/metadata."""
        base_name = task_config.get('_base_name') or Path(file_path).stem
        file_name = Path(file_path).name
        start_time = time.time()

        try:
            result = self._make_api_call_with_connection_retry(file_path, task_config, attempt)
            success = self._handle_result(result, file_path, task_config, output_folder,
                                          metadata_folder, base_name, file_name,
                                          start_time, attempt)
            if not success and attempt < max_retries - 1:
                time.sleep(5)
                return False
            return success
        except Exception as e:
            self._save_failure(file_path, task_config, metadata_folder, str(e),
                               attempt, start_time)
            raise

    def _make_api_call(self, file_path, task_config, attempt):
        """Call /submit_5 with up to 4 image slots (unused slots repeat the first image)."""
        default_settings = self.config.get('default_settings', {})
        selected = [Path(p) for p in task_config.get('_selected_images', [file_path])]
        if not selected:
            selected = [Path(file_path)]

        # Pad unused image slots by repeating the first picked image — the API
        # ignores anything past image_count, but every param_8..param_11 is "Required".
        padded = list(selected) + [selected[0]] * (self.MAX_IMAGES_PER_CALL - len(selected))
        image_handles = [handle_file(str(p)) for p in padded]

        template_id = task_config.get('custom_effect_id') or task_config.get('template_id') or ''
        if not template_id:
            raise ValueError(
                f"pixverse_effect requires 'custom_effect_id' for effect "
                f"'{task_config.get('effect', '')}'"
            )

        self.logger.info(
            f"   Using custom effect: {task_config.get('effect', '')} (id={template_id})"
        )

        return self.client.predict(
            use_workflow=task_config.get('_use_workflow', False),
            model=default_settings.get('model', 'v6'),
            duration=default_settings.get('duration', 5),
            quality=default_settings.get('quality', '1080p'),
            template_id=str(template_id),
            sound_effect_switch=self._resolve_sound_effect_switch(task_config),
            image_count=len(selected),
            use_url=False,
            param_8=image_handles[0],
            param_9=image_handles[1],
            param_10=image_handles[2],
            param_11=image_handles[3],
            param_12="",
            param_13="",
            param_14="",
            param_15="",
            param_16="",
            param_17="",
            param_18="",
            # Video/audio slots: unused by image templates, but the API now
            # rejects the call unless every one is supplied.
            param_19="upload_file",
            param_20="upload_file",
            param_21=None,
            param_22=None,
            param_23="",
            param_24="",
            param_25=0,
            param_26=0,
            param_27="upload_file",
            param_28="upload_file",
            param_29=None,
            param_30=None,
            param_31="",
            param_32="",
            api_name=self.api_defs['api_name'],
        )

    def _template_mode(self, template_id, task_config):
        """'standard' or 'workflow' for a template, from the templates route;
        falls back to the config's use_workflow when the lookup fails."""
        try:
            template = pixverse_templates(self, [template_id]).get(int(template_id))
            if template and template.get('template_mode'):
                return template['template_mode']
            self.logger.warning(f"   PixVerse template {template_id} not found in the template list")
        except Exception as e:
            self.logger.warning(f"   PixVerse template lookup failed: {e}")
        return 'workflow' if task_config.get('_use_workflow') else 'standard'

    def _build_payload(self, image_urls, task_config):
        """Request body for the v3 ``/video-effect/pixverse`` route.

        Standard templates take model/duration/quality/sound_effect_switch;
        workflow templates only take their inputs (images fill the template's
        image slots in order, empty text slots use the template's defaults).
        """
        default_settings = self.config.get('default_settings', {})
        template_id = (task_config.get('custom_effect_id') or task_config.get('template_id')
                       or '')
        if not template_id:
            raise ValueError(
                f"pixverse_effect requires 'custom_effect_id' for effect "
                f"'{task_config.get('effect', '')}'"
            )
        template_id = int(str(template_id).strip())
        payload = {'template_id': template_id, 'image_urls': list(image_urls)}
        mode = self._template_mode(template_id, task_config)
        if mode != 'workflow':
            payload['model'] = default_settings.get('model', 'v6')
            payload['duration'] = int(default_settings.get('duration', 5))
            payload['quality'] = default_settings.get('quality', '1080p')
            payload['sound_effect_switch'] = self._resolve_sound_effect_switch(task_config)
        task_config['_use_workflow'] = mode == 'workflow'
        return payload

    def _general_api_call(self, file_path, task_config, attempt):
        """Run one PixVerse template job through the general API; returns the
        old /submit_5 result shape so _handle_result is unchanged."""
        selected = [Path(p) for p in task_config.get('_selected_images', [file_path])] \
            or [Path(file_path)]
        image_urls = [self._media_url(p) for p in selected]
        payload = self._build_payload(image_urls, task_config)
        self.logger.info(
            f"   Using template: {task_config.get('effect', '')} "
            f"(id={payload['template_id']}, {'workflow' if task_config['_use_workflow'] else 'standard'})"
        )
        return pixverse_result(self, self.api_defs['general_route'], payload)

    def _handle_result(self, result, file_path, task_config, output_folder,
                       metadata_folder, base_name, file_name, start_time, attempt):
        """Mirrors PixverseI2vHandler but tracks the multi-image selection in metadata."""
        if not isinstance(result, tuple):
            raise ValueError(f"Invalid API response format: {result}")

        all_fields = self.processor._capture_all_api_fields(
            result, ['output_url', 'output_video', 'error_message',
                     'completion_time', 'elapsed_time'])

        error_message = all_fields.get('error_message')
        video_id = None
        if error_message and "VideoID:" in error_message:
            match = re.search(r'VideoID:\s*(\d+)', error_message)
            if match:
                video_id = match.group(1)

        if video_id:
            self.logger.info(f" Video ID: {video_id}")

        output_url = all_fields.get('output_url')
        output_video = result[1] if len(result) > 1 else None

        effect = task_config.get('effect', 'none')
        safe_effect = safe_path_name(effect).replace(' ', '_')
        output_video_name = f"{base_name}_{safe_effect}_effect.mp4"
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

        processing_time = time.time() - start_time
        default_settings = self.config.get('default_settings', {})
        selected_images = task_config.get('_selected_images', [str(file_path)])
        selected_names = [Path(p).name for p in selected_images]

        base_metadata = {
            'effect_name': effect,
            'model': default_settings.get('model', 'v6'),
            'video_id': video_id,
            'image_count': task_config.get('_image_count', len(selected_images)),
            'sound_effect_switch': self._resolve_sound_effect_switch(task_config),
            'use_workflow': task_config.get('_use_workflow', False),
            'selection_mode': task_config.get('_selection_mode', 'sequential'),
            'random_seed': task_config.get('_random_seed'),
            'iteration_index': task_config.get('_iteration_index'),
            'source_images_used': selected_names,
            'processing_time_seconds': round(processing_time, 1),
            'processing_timestamp': datetime.now().isoformat(),
            'attempts': attempt + 1,
            'api_name': self.api_name,
            **all_fields,
        }

        if not video_saved:
            if error_message:
                self.logger.info(f"   ❌ API Error: {error_message}")
            base_metadata['success'] = False
            base_metadata['error'] = error_message or 'Video download/save failed'
            self.processor.save_metadata(Path(metadata_folder), base_name,
                                         selected_names[0] if selected_names else file_name,
                                         base_metadata, task_config)
            return False

        base_metadata['success'] = True
        base_metadata['generated_video'] = output_video_name
        self.processor.save_metadata(Path(metadata_folder), base_name,
                                     selected_names[0] if selected_names else file_name,
                                     base_metadata, task_config)
        self.logger.info(f" ✅ Generated: {output_video_name}")
        return True
