"""
Base API Handler - Consolidates all common processing logic.
New APIs only need to implement the unique parts.
"""
import time
import shutil
from pathlib import Path
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from PIL import Image
from core import general_api
from core.path_utils import (safe_path_name, name_room, fit_name, MAX_PATH,
                              SUFFIX_ROOM, LONGEST_OUTPUT_DIR)


class ValidationError(Exception):
    """Exception raised when file validation fails.

    This exception signals that invalid files were found during validation.
    When caught, processing should stop and report generation should be skipped.
    """
    pass


class BaseAPIHandler:
    """Base handler with ALL common logic. Subclasses override only what's different."""
    
    # Connection error patterns that warrant extended retry with backoff.
    # Includes both socket-level connection failures and transient HTTP 5xx
    # responses (Bad Gateway / Service Unavailable / Gateway Timeout) — both
    # represent "server temporarily unreachable" and benefit from the same
    # exponential-backoff retry.
    #
    # Matched against _error_text(), i.e. the exception's class name *and* its
    # message: several transport failures (httpx.RemoteProtocolError, and the
    # CancelledError gradio_client raises when its SSE stream dies mid-job)
    # carry an empty str(), so message-only matching misses them entirely.
    CONNECTION_ERROR_PATTERNS = [
        'Connection refused',
        'ConnectionRefusedError',
        'ConnectionResetError',
        'ConnectionError',
        'ConnectError',
        'ConnectTimeout',
        'Errno 61',   # Connection refused (macOS)
        'Errno 111',  # Connection refused (Linux)
        'Errno 10061',  # Connection refused (Windows)
        'RemoteDisconnected',
        'ConnectionAbortedError',
        'BrokenPipeError',
        'Server disconnected',
        'Connection reset by peer',
        'peer closed connection',
        '502 Bad Gateway',
        '503 Service Unavailable',
        '504 Gateway Timeout',
        'Bad Gateway',
        'Service Unavailable',
        'Gateway Timeout',
        # gradio_client / httpx transport failures raised when the testbed
        # restarts underneath an in-flight job
        'RemoteProtocolError',
        'ReadError',
        'WriteError',
        'PoolTimeout',
        'CancelledError',   # SSE stream dropped; carries no message
        'Server stopped',
        'QueueError',
        'Queue is full',
    ]
    
    # Type keywords that steer effect Source-folder auto-population toward a
    # specific Media Files/Sources subfolder (see _resolve_media_sources_pool).
    # Anything not matching a keyword here falls back to the default 'human' type.
    NON_DEFAULT_SOURCE_TYPE_KEYWORDS = ['Pet', 'Building']

    # Upper bound on parallel API requests (server-side queue safety)
    MAX_CONCURRENT_REQUESTS = 10

    # Connection retry configuration
    CONNECTION_RETRY_MAX_DURATION = 240  # 4 minutes max wait
    CONNECTION_RETRY_INITIAL_WAIT = 10   # Start with 10 seconds
    CONNECTION_RETRY_MAX_WAIT = 60       # Cap at 60 seconds between retries
    CONNECTION_RETRY_BACKOFF = 1.5       # Exponential backoff multiplier

    # Timeout error patterns (server-side generation timeout, distinct from connection errors)
    TIMEOUT_ERROR_PATTERNS = ['timed out', 'timeout']
    TIMEOUT_RETRY_WAIT = 60              # Base wait (seconds) between timeout retries
    
    def __init__(self, processor):
        self.processor = processor
        self.api_defs = processor.api_definitions
        self.config = processor.config
        self.client = processor.client
        self.logger = processor.logger
        self.api_name = processor.api_name

        # Testbed general API (v3 routes on {testbed}/home/). A handler that
        # supports it defines _general_api_call() returning the same result
        # shape its _handle_result() expects from the old route; when the API's
        # definition sets "use_general_api": true it replaces _make_api_call,
        # so every caller (process(), retries, custom process overrides) goes
        # through the new route without further changes.
        if self.uses_general_api(self.api_defs) and hasattr(self, '_general_api_call'):
            self._make_api_call = self._general_api_call

    @staticmethod
    def uses_general_api(api_defs):
        """True when this API is switched to the testbed's general API."""
        return bool(api_defs.get('use_general_api') and api_defs.get('general_route'))

    def _get_concurrent_requests(self, task_config):
        """Resolve concurrent_requests setting (per-task → root config → 1), capped at MAX.

        Args:
            task_config: Task configuration dictionary.

        Returns:
            int: Number of concurrent requests to use (1-MAX_CONCURRENT_REQUESTS).
        """
        val = task_config.get('concurrent_requests',
                              self.config.get('concurrent_requests', 1))
        try:
            val = int(val)
        except (TypeError, ValueError):
            val = 1
        return max(1, min(val, self.MAX_CONCURRENT_REQUESTS))

    def _run_concurrent(self, work_items, run_one, max_workers):
        """Run ``run_one`` over ``work_items`` in a thread pool; return success count.

        A worker returning truthy counts as one success; worker exceptions are
        logged and skipped.

        On Ctrl+C (KeyboardInterrupt in the main thread), this cancels any
        queued-but-unstarted work and tears the pool down with ``wait=False``
        instead of the default ``shutdown(wait=True)``. That lets the interrupt
        propagate immediately to the top-level handler (which force-exits) rather
        than blocking until every in-flight request finishes.

        Args:
            work_items: Iterable of items to pass to ``run_one``.
            run_one: Callable invoked once per item in a worker thread.
            max_workers: Maximum number of concurrent worker threads.

        Returns:
            int: Number of items for which ``run_one`` returned a truthy value.
        """
        successful = 0
        executor = ThreadPoolExecutor(max_workers=max_workers)
        try:
            futures = [executor.submit(run_one, item) for item in work_items]
            for future in as_completed(futures):
                try:
                    if future.result():
                        successful += 1
                except Exception as e:
                    self.logger.error(f" ❌ Worker raised: {e}")
        except KeyboardInterrupt:
            self.logger.warning(" ⛔ Interrupted by user — cancelling pending requests")
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            executor.shutdown(wait=True)
        return successful

    def _setup_concurrent_task(self, task):
        """Hook for subclasses to perform single-threaded pre-concurrent setup.

        Called once before worker threads are dispatched. Override to preload
        caches or pools that must not race across threads (e.g., image pools).

        Args:
            task: Task configuration dictionary.
        """
        pass

    def _process_standard_concurrent(self, task, task_num, total_tasks,
                                     source_folder, output_folder, metadata_folder):
        """Process task files with parallel API calls when concurrent_requests > 1.

        File discovery, skip-checks, and subclass setup run single-threaded before
        workers are dispatched so each worker thread only performs API I/O.

        Args:
            task: Task configuration dictionary.
            task_num: Current task number (for logging).
            total_tasks: Total number of tasks (for logging).
            source_folder: Path to the source folder.
            output_folder: Path to the output folder.
            metadata_folder: Path to the metadata folder.
        """
        folder = Path(task.get('folder', task.get('folder_path', '')))
        concurrent_requests = self._get_concurrent_requests(task)
        task_name = task.get('effect', '') or task.get('custom_effect_name', '') or folder.name
        self.logger.info(
            f"📁 Task {task_num}/{total_tasks}: {task_name} "
            f"(up to {concurrent_requests} concurrent)"
        )

        # Single-threaded file discovery and subclass setup before dispatching threads
        files = self._get_task_files(task, source_folder)
        self._setup_concurrent_task(task)

        successful = 0
        skipped = 0
        work_files = []

        for file_path in files:
            is_complete, status = self._get_processing_status(file_path, metadata_folder)
            if is_complete:
                if status == 'success':
                    self.logger.info(f" ⏭️ {file_path.name} (already processed)")
                    successful += 1
                elif status == 'failed_timeout_exhausted':
                    self.logger.info(f" ⏭️ {file_path.name} (failed - timeout retries exhausted)")
                else:
                    self.logger.info(f" ⏭️ {file_path.name} (failed - max retries reached)")
                skipped += 1
                continue
            work_files.append(file_path)

        def run_one(file_path):
            self.logger.info(f" 🖼️ Processing {file_path.name}")
            # Pass a per-call copy so concurrent threads don't mutate the same dict
            return self.processor.process_file(file_path, dict(task),
                                               output_folder, metadata_folder)

        if work_files:
            self.logger.info(
                f" 🚀 Dispatching {len(work_files)} API calls with up to "
                f"{concurrent_requests} in parallel"
            )
            successful += self._run_concurrent(work_files, run_one, concurrent_requests)

        self.logger.info(
            f"✓ Task {task_num}: {successful}/{len(files)} successful ({skipped} skipped)"
        )

    @staticmethod
    def _error_text(error):
        """Render an exception for classification and logging.

        Returns ``"ClassName: message"`` so classification can key off the
        exception type as well as its text. This matters for the Gradio
        transport failures a restarting testbed produces — ``RemoteProtocolError``
        and the ``CancelledError`` raised when the SSE stream is dropped both
        have an empty ``str()``, and would otherwise look like an unclassifiable
        error and abort the connection backoff loop on the spot.

        Args:
            error: An exception, or anything else describing a failure.

        Returns:
            str: Text to match against the error pattern lists.
        """
        if isinstance(error, BaseException):
            message = str(error)
            name = type(error).__name__
            return f"{name}: {message}" if message else name
        return str(error)

    def _is_connection_error(self, error_str):
        """Check if an error is a connection-related error."""
        error_lower = self._error_text(error_str).lower()
        return any(p.lower() in error_lower for p in self.CONNECTION_ERROR_PATTERNS)

    def _reconnect_client(self):
        """Rebuild the Gradio client before retrying after a connection failure.

        A dropped connection almost always means the testbed restarted, and the
        old ``Client`` does not survive that: it holds a dead SSE stream thread,
        a stale ``session_hash``, and event ids that will never complete. Reusing
        it makes every subsequent call fail instantly, which is how one 502
        cascades into a whole batch of failures. Waiting for the server to come
        back is only half the recovery — the client has to be rebuilt too.

        Returns:
            bool: True if a fresh client was created.
        """
        try:
            if self.processor.initialize_client():
                # Handlers cache processor.client at construction, so refresh
                # the local reference for the rest of this retry loop.
                self.client = self.processor.client
                return True
        except Exception as e:
            self.logger.warning(f" ⚠️ Client reconnect failed: {self._error_text(e)}")
        return False

    def _is_timeout_error(self, error_str):
        """Check if an error is a server-side generation timeout."""
        if not error_str:
            return False
        error_lower = error_str.lower()
        return any(p in error_lower for p in self.TIMEOUT_ERROR_PATTERNS)

    def _read_timeout_retries(self, base_name, metadata_folder):
        """Read the persisted timeout retry count from a metadata file."""
        import json
        meta_file = Path(metadata_folder) / f"{base_name}_metadata.json"
        if meta_file.exists():
            try:
                with open(meta_file, 'r') as f:
                    meta = json.load(f)
                return meta.get('timeout_retries', 0)
            except (json.JSONDecodeError, IOError):
                pass
        return 0
    
    def _make_api_call_with_connection_retry(self, file_path, task_config, attempt):
        """Wrap API call with connection error retry logic.
        
        Implements exponential backoff retry specifically for connection errors,
        allowing the server up to CONNECTION_RETRY_MAX_DURATION seconds to recover.
        
        Args:
            file_path: Path to the source file.
            task_config: Task configuration dictionary.
            attempt: Current attempt number from the outer retry loop.
        
        Returns:
            API result if successful.
        
        Raises:
            Exception: Re-raises the last exception if all retries fail.
        """
        total_wait_time = 0
        current_wait = self.CONNECTION_RETRY_INITIAL_WAIT
        connection_retry_count = 0
        last_exception = None
        
        # Loops until the wait budget is spent *and then* tries once more, so the
        # last slice of the budget is actually used to make a request rather than
        # being slept away and abandoned.
        while True:
            try:
                return self._make_api_call(file_path, task_config, attempt)
            except Exception as e:
                error_str = self._error_text(e)
                
                # Only retry for connection errors
                if not self._is_connection_error(error_str):
                    raise e
                
                last_exception = e
                connection_retry_count += 1
                remaining_time = self.CONNECTION_RETRY_MAX_DURATION - total_wait_time
                
                # Don't wait if we've exceeded max duration
                if remaining_time <= 0:
                    break
                
                # Cap wait time to remaining duration
                actual_wait = min(current_wait, remaining_time)
                
                self.logger.warning(
                    f" ⚠️ Connection error (attempt {connection_retry_count}): {error_str}"
                )
                self.logger.info(
                    f" ⏳ Waiting {actual_wait:.0f}s for server recovery "
                    f"(total waited: {total_wait_time:.0f}s / {self.CONNECTION_RETRY_MAX_DURATION}s max)"
                )
                
                time.sleep(actual_wait)
                total_wait_time += actual_wait

                # The server we just waited for has almost certainly restarted,
                # which leaves the existing Gradio client unusable. Rebuild it
                # so the next attempt talks to a live session.
                self._reconnect_client()
                
                # Apply exponential backoff for next iteration
                current_wait = min(current_wait * self.CONNECTION_RETRY_BACKOFF, 
                                   self.CONNECTION_RETRY_MAX_WAIT)
        
        # All connection retries exhausted
        self.logger.error(
            f" ❌ Server unavailable after {total_wait_time:.0f}s "
            f"({connection_retry_count} connection retries)"
        )
        raise last_exception
    
    def process(self, file_path, task_config, output_folder, metadata_folder, attempt, max_retries):
        """Process a single file. Override _make_api_call() to customize.

        Iteration-style callers (e.g. random source selection) may set
        ``task_config['_base_name']`` to name outputs/metadata after the
        iteration instead of the source file.
        """
        base_name = task_config.get('_base_name') or Path(file_path).stem
        file_name = Path(file_path).name
        start_time = time.time()

        try:
            # Make API-specific call with connection retry wrapper
            result = self._make_api_call_with_connection_retry(file_path, task_config, attempt)

            # Parse and save result (subclass can override)
            success = self._handle_result(result, file_path, task_config, output_folder,
                                         metadata_folder, base_name, file_name, start_time, attempt)

            if not success and attempt < max_retries - 1:
                time.sleep(5)
                return False

            return success

        except Exception as e:
            error_str = self._error_text(e)

            # Connection/server errors take priority over every other
            # classification: a 5xx / dropped connection means the server failed,
            # not that anything is wrong with the generation request. These have
            # already exhausted the exponential-backoff loop in
            # _make_api_call_with_connection_retry by the time they reach here, so
            # propagate without consuming any other retry budget.
            # (Checked before the timeout branch because '504 Gateway Timeout' /
            # 'Gateway Timeout' would otherwise be misread as a generation timeout.)
            #
            # Deliberately no _save_failure() here: an unreachable server tells us
            # nothing about this file. Writing a failure record would let the
            # resume logic count it against max_retries — and with max_retries: 1
            # (every wan_v3_* API) a single outage would permanently mark every
            # remaining file 'failed - max retries reached' on re-run. Leaving no
            # record means a re-run simply picks the file up again.
            if self._is_connection_error(error_str):
                self.logger.error(f" ❌ Server/connection error: {error_str}")
                self.logger.info(
                    " ↻ Not recorded as a failure — re-run will retry this file"
                )
                raise e

            is_timeout = self._is_timeout_error(error_str)

            if is_timeout:
                timeout_count = self._read_timeout_retries(base_name, metadata_folder) + 1
                self._save_failure(file_path, task_config, metadata_folder, error_str,
                                   attempt, start_time, timeout_retries=timeout_count)
                max_timeout_retries = self.api_defs.get('max_retries_timeout', 0)
                if max_timeout_retries > 0 and timeout_count < max_timeout_retries:
                    wait_secs = self.TIMEOUT_RETRY_WAIT * timeout_count
                    self.logger.info(
                        f" ⏳ Timeout retry {timeout_count}/{max_timeout_retries} "
                        f"(waiting {wait_secs}s)"
                    )
                    time.sleep(wait_secs)
                elif max_timeout_retries > 0:
                    self.logger.info(
                        f" ⏭️ Timeout retry limit reached ({timeout_count}/{max_timeout_retries})"
                    )
            else:
                self._save_failure(file_path, task_config, metadata_folder, error_str,
                                   attempt, start_time)
            raise e
    
    def _call_general_api(self, route, payload):
        """Run one v3 job through the testbed's general API, billed to the
        config's ``project`` (default "其他"). Returns the job output's ``data``;
        raises general_api.GeneralAPIError if the job failed."""
        project_id = general_api.get_project_id(
            self.client, self.config.get('project') or general_api.DEFAULT_PROJECT)
        return general_api.call_api(self.client, route, payload, project_id)

    def _media_url(self, file_path):
        """http(s) URL the testbed can hand to the vendor for a local file.

        The general API only takes URLs (a data: URI or raw base64 is rejected
        with "failed on the 'http_url' tag"), and the home page exposes no
        upload route yet.
        """
        raise NotImplementedError(
            "The testbed's general API has no file upload yet, so local "
            f"source files can't be sent: {Path(file_path).name}")

    def _make_api_call(self, file_path, task_config, attempt):
        """Override this in subclass to make API-specific call."""
        raise NotImplementedError(f"{self.__class__.__name__} must implement _make_api_call()")
    
    def _handle_result(self, result, file_path, task_config, output_folder, 
                      metadata_folder, base_name, file_name, start_time, attempt):
        """Override this to handle API-specific result format."""
        raise NotImplementedError(f"{self.__class__.__name__} must implement _handle_result()")
    
    def failure_base_name(self, file_path, task_config):
        """Metadata base name to record a failure for this call under.

        A failure record is only useful where the success would have been
        written: both the resume check and the report generator look a result
        up by that name, so a record filed anywhere else is never read. The
        default names it after the source file; handlers that save results per
        generation override this to keep the two in step.

        Args:
            file_path: Path to the source file, or None for text-to-video.
            task_config: Task configuration dictionary.

        Returns:
            str: Base name for the failure metadata file.
        """
        if file_path is not None:
            return task_config.get('_base_name') or Path(file_path).stem

        # For text-to-video, use style name or fallback
        return self._style_base_name(task_config.get('style_name', 'unknown'),
                                     task_config.get('generation_number', 1))

    # Cap on the style part of a text-to-video name. Fixed rather than measured
    # from the folder, so every place that names a generation agrees without
    # knowing the folder; _validate_text_to_video_structure checks it fits.
    STYLE_NAME_MAX = 80

    def _style_base_name(self, style_name, gen_num):
        """'<style>-<n>' base name for a text-to-video generation."""
        safe_style = "".join(c if c.isalnum() or c in (' ', '-', '_') else '_' for c in style_name)
        safe_style = fit_name(safe_style.strip().replace(' ', '_'), self.STYLE_NAME_MAX)
        return f"{safe_style}-{gen_num}"

    def _combo_base(self, video_file, image_file, metadata_folder):
        """'<video>_<image>' base name for a cross-match generation.

        Two source names together can outgrow Windows' path limit, so the name
        is cut to fit beside Metadata and Generated_Video. Metadata records the
        generated file's name, which is what the report matches on.
        """
        folders = (metadata_folder, Path(metadata_folder).parent / 'Generated_Video')
        return fit_name(f"{Path(video_file).stem}_{Path(image_file).stem}",
                        name_room(*folders) - SUFFIX_ROOM)

    def _save_failure(self, file_path, task_config, metadata_folder, error, attempt, start_time,
                      timeout_retries=None):
        """Save failure metadata - common for all APIs."""
        # Handle text-to-video cases where file_path might be None
        base_name = self.failure_base_name(file_path, task_config)
        file_name = Path(file_path).name if file_path is not None else None

        processing_time = time.time() - start_time
        
        metadata = {
            "error": error,
            "attempts": attempt + 1,
            "success": False,
            "processing_time_seconds": round(processing_time, 1),
            "processing_timestamp": datetime.now().isoformat(),
            "api_name": self.api_name
        }

        if timeout_retries is not None:
            metadata["timeout_retries"] = timeout_retries

        # Add source file name if available
        if file_name is not None:
            metadata[self._get_source_field()] = file_name

        # Add task-specific fields
        for key in ['prompt', 'effect', 'model', 'resolution', 'ratio', 'duration']:
            if key in task_config:
                metadata[key] = task_config[key]
        
        self.processor.save_metadata(Path(metadata_folder), base_name, file_name, 
                                    metadata, task_config)
    
    def _get_source_field(self):
        """Get appropriate source field name based on API."""
        return "source_image"
    
    def _get_processing_status(self, file_path, metadata_folder, base_name=None):
        """Get detailed processing status for a file.

        Args:
            file_path: Path to the source file.
            metadata_folder: Path to the metadata folder.
            base_name: Optional metadata key override (iteration-style callers
                whose outputs aren't named after the source file).

        Returns:
            tuple: (is_complete, status_reason) where:
                - is_complete: True if file should be skipped
                - status_reason: 'success', 'failed_exhausted', or None if not complete
        """
        base_name = base_name or Path(file_path).stem
        metadata_file = Path(metadata_folder) / f"{base_name}_metadata.json"
        
        if metadata_file.exists():
            try:
                import json
                with open(metadata_file, 'r') as f:
                    metadata = json.load(f)
                
                # Skip if previous processing was successful
                if metadata.get('success', False):
                    return True, 'success'
                
                # Also skip if failed and exhausted all retries
                max_retries = self.api_defs.get('max_retries', 3)
                attempts = metadata.get('attempts', 0)
                if not metadata.get('success', False) and attempts >= max_retries:
                    error = str(metadata.get('error', ''))
                    if self._is_timeout_error(error):
                        max_timeout_retries = self.api_defs.get('max_retries_timeout', 0)
                        if max_timeout_retries > 0:
                            if metadata.get('timeout_retries', 0) >= max_timeout_retries:
                                return True, 'failed_timeout_exhausted'
                            return False, None
                        # No separate timeout limit configured — always allow retry
                        return False, None
                    return True, 'failed_exhausted'
                
                return False, None
            except (json.JSONDecodeError, IOError):
                return False, None
        return False, None
    
    def _is_file_processed(self, file_path, metadata_folder):
        """Check if a file has already been processed (success or exhausted retries).
        
        A file is considered processed if:
        - It was successfully processed (success: True), OR
        - It failed but has exhausted all retry attempts (success: False, attempts >= max_retries)
        
        Args:
            file_path: Path to the source file.
            metadata_folder: Path to the metadata folder.
        
        Returns:
            bool: True if file has been processed, False otherwise.
        """
        is_complete, _ = self._get_processing_status(file_path, metadata_folder)
        return is_complete
    
    def process_task(self, task, task_num, total_tasks):
        """Process entire task - common structure for most APIs."""
        folder = Path(task.get('folder', task.get('folder_path', '')))

        # Get folder paths (handles both structures)
        if 'source_dir' in task:
            source_folder = Path(task['source_dir'])
            output_folder = Path(task['generated_dir'])
            metadata_folder = Path(task['metadata_dir'])
        else:
            source_folder = folder / "Source"
            output_folder = self._get_output_folder(folder)
            metadata_folder = folder / "Metadata"

        # Ensure output and metadata folders exist
        output_folder.mkdir(parents=True, exist_ok=True)
        metadata_folder.mkdir(parents=True, exist_ok=True)

        # Route to concurrent path when multiple workers are requested
        if self._get_concurrent_requests(task) > 1:
            self._process_standard_concurrent(task, task_num, total_tasks,
                                              source_folder, output_folder, metadata_folder)
            return

        task_name = task.get('effect', '') or task.get('custom_effect_name', '') or folder.name
        self.logger.info(f"📁 Task {task_num}/{total_tasks}: {task_name}")

        # Get files to process
        files = self._get_task_files(task, source_folder)

        # Process files sequentially
        successful = 0
        skipped = 0
        for i, file_path in enumerate(files, 1):
            # Check if file was already processed (success or failed with exhausted retries)
            is_complete, status = self._get_processing_status(file_path, metadata_folder)
            if is_complete:
                if status == 'success':
                    self.logger.info(f" ⏭️ {i}/{len(files)}: {file_path.name} (already processed)")
                    successful += 1
                elif status == 'failed_timeout_exhausted':
                    self.logger.info(f" ⏭️ {i}/{len(files)}: {file_path.name} (failed - timeout retries exhausted)")
                else:  # failed_exhausted
                    self.logger.info(f" ⏭️ {i}/{len(files)}: {file_path.name} (failed - max retries reached)")
                skipped += 1
                continue

            self.logger.info(f" 🖼️ {i}/{len(files)}: {file_path.name}")

            if self.processor.process_file(file_path, task, output_folder, metadata_folder):
                successful += 1

            if i < len(files):
                time.sleep(self.api_defs.get('rate_limit', 3))

        self.logger.info(f"✓ Task {task_num}: {successful}/{len(files)} successful ({skipped} skipped)")
    
    def _get_output_folder(self, folder):
        """Get the output folder for this API, named by its api_definitions entry."""
        output_name = self.api_defs.get('folders', {}).get('output', 'Generated_Video')
        return folder / output_name
    
    def _get_task_files(self, task, source_folder):
        """Get files for this task. Override for special handling."""
        return self.processor._get_files_by_type(source_folder, 'image')

    # ==================== VALIDATION METHODS ====================

    def validate_file(self, file_path, file_type='image'):
        """Validate a single file: its outputs must fit under Windows' path
        limit, then the API's media rules (_validate_media) must pass.

        Args:
            file_path: Path to the file to validate.
            file_type: 'image' or 'video'.

        Returns:
            tuple: (is_valid, reason_string)
        """
        room_error = self._output_room_error(file_path)
        if room_error:
            return False, room_error
        return self._validate_media(file_path, file_type)

    def _output_room_error(self, file_path):
        """Why this source file's outputs wouldn't fit under MAX_PATH, or None.

        Outputs are named after the source's stem, and the report pairs them by
        it, so a stem too long can't be cut later; it has to be caught before
        the API call.
        """
        task_folder = Path(file_path).parent.parent
        room = name_room(task_folder / LONGEST_OUTPUT_DIR, task_folder / 'Metadata') - SUFFIX_ROOM
        excess = len(Path(file_path).stem) - room
        if excess > 0:
            return (f"Name too long for Windows' {MAX_PATH}-character path limit: shorten it "
                    f"by {excess} characters or move the folder closer to the drive root")
        return None

    def _validate_media(self, file_path, file_type='image'):
        """Validate a file's media properties. Override for API-specific rules.

        Args:
            file_path: Path to the file to validate.
            file_type: 'image' or 'video'.

        Returns:
            tuple: (is_valid, reason_string)
        """
        try:
            validation_rules = self.api_defs.get('validation', {})

            if file_type == 'video':
                file_path_obj = file_path if isinstance(file_path, Path) else Path(file_path)
                file_size_mb = file_path_obj.stat().st_size / (1024 * 1024)
                video_rules = validation_rules.get('video', {})

                if file_size_mb > video_rules.get('max_size_mb', 500):
                    return False, f"Size {file_size_mb:.1f}MB too large"

                info = self.processor._get_video_info(file_path)
                if not info:
                    return False, "Cannot read video info"

                duration_range = video_rules.get('duration', [1, 30])
                if not (duration_range[0] <= info['duration'] <= duration_range[1]):
                    return False, f"Duration {info['duration']:.1f}s invalid"

                min_dim = video_rules.get('min_dimension', 320)
                if info['width'] < min_dim or info['height'] < min_dim:
                    return False, f"Resolution {info['width']}x{info['height']} too small"

                return True, f"{info['width']}x{info['height']}, {info['duration']:.1f}s, {info['size_mb']:.1f}MB"

            else:
                file_path_obj = file_path if isinstance(file_path, Path) else Path(file_path)
                file_size_mb = file_path_obj.stat().st_size / (1024 * 1024)

                with Image.open(file_path) as img:
                    w, h = img.size

                    max_size = validation_rules.get('max_size_mb', 50)
                    if file_size_mb >= max_size:
                        return False, f"Size > {max_size}MB"

                    min_dim = validation_rules.get('min_dimension', 128)
                    if w < min_dim or h < min_dim:
                        return False, f"Dims {w}x{h} too small"

                    max_dim = validation_rules.get('max_dimension')
                    if max_dim and (w > max_dim or h > max_dim):
                        return False, f"Dims {w}x{h} exceed {max_dim}x{max_dim}"

                    aspect_ratio_range = validation_rules.get('aspect_ratio')
                    if aspect_ratio_range:
                        ratio = w / h
                        if not (aspect_ratio_range[0] <= ratio <= aspect_ratio_range[1]):
                            return False, f"Ratio {ratio:.2f} invalid"

                    return True, f"{w}x{h}"

        except Exception as e:
            return False, f"Error: {str(e)}"

    def validate_structure(self, tasks, config):
        """Validate folder structure and return valid tasks.

        Override this in subclasses for API-specific folder structures.
        Default: simple folder/Source → images pattern.

        Args:
            tasks: List of task configuration dictionaries.
            config: Full processor configuration dictionary.

        Returns:
            list: Valid task dictionaries ready for processing.

        Raises:
            ValidationError: If invalid files are found.
        """
        return self._validate_source_images_structure(tasks)

    def _validate_source_images_structure(self, tasks, output_dir_name='Generated_Video',
                                          extra_dirs=None):
        """Validate simple folder/Source → images structure.

        Shared base pattern for APIs that read images from a Source subfolder.

        Args:
            tasks: List of task dicts each containing 'folder' key.
            output_dir_name: Name of the output directory to create.
            extra_dirs: Optional list of additional directory names to create.

        Returns:
            list: Valid task dictionaries.

        Raises:
            ValidationError: If invalid files are found.
        """
        valid_tasks, invalid_images = [], []
        for i, task in enumerate(tasks, 1):
            folder = Path(task['folder'])
            folder.mkdir(parents=True, exist_ok=True)
            source_folder = folder / "Source"
            source_folder.mkdir(exist_ok=True)

            image_files = self.processor._get_files_by_type(source_folder, 'image')
            if not image_files:
                self.logger.warning(f"❌ Empty source: {source_folder}")
                continue

            valid_count = 0
            for img_file in image_files:
                is_valid, reason = self.validate_file(img_file)
                if not is_valid:
                    invalid_images.append({
                        'path': str(img_file), 'folder': str(folder),
                        'name': img_file.name, 'reason': reason
                    })
                else:
                    valid_count += 1

            if valid_count > 0:
                (folder / output_dir_name).mkdir(exist_ok=True)
                (folder / "Metadata").mkdir(exist_ok=True)
                if extra_dirs:
                    for d in extra_dirs:
                        (folder / d).mkdir(exist_ok=True)
                valid_tasks.append(task)
                self.logger.info(f"✓ Task {i}: {valid_count}/{len(image_files)} valid images")

        if invalid_images:
            self.processor.write_invalid_report(invalid_images, self.api_name)
            raise ValidationError(f"{len(invalid_images)} invalid images found")
        return valid_tasks

    def _media_files_sources_root(self):
        """Absolute path to Media Files/Sources, independent of the caller's cwd."""
        return Path(__file__).resolve().parent.parent.parent / "Media Files" / "Sources"

    def _list_image_files(self, folder):
        """Non-mutating image listing (no format conversion / resize side effects).

        Safe to call against shared source pools (base_folder/Source, Media
        Files/Sources) that must not be modified in place. Use
        processor._get_files_by_type for per-effect Source folders instead,
        since that path is expected to normalize formats.
        """
        folder = Path(folder)
        if not folder.is_dir():
            return []
        exts = set(self.processor._all_image_exts)
        return sorted(
            (f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in exts),
            key=lambda p: p.name.lower()
        )

    def _resolve_media_sources_pool(self, source_type):
        """Pick a folder under Media Files/Sources matching source_type.

        Filters candidate 'Source*' folders by type keyword (or excludes known
        non-default keywords for the default 'human' type), then prefers names
        containing '20', then names containing 'Sample', then the most
        recently modified folder.
        """
        sources_root = self._media_files_sources_root()
        if not sources_root.is_dir():
            return None

        candidates = [d for d in sources_root.iterdir()
                      if d.is_dir() and d.name.lower().startswith('source')]
        if not candidates:
            return None

        type_norm = (source_type or 'human').strip().lower()
        if type_norm in ('human', 'default', ''):
            filtered = [d for d in candidates
                        if not any(kw.lower() in d.name.lower()
                                   for kw in self.NON_DEFAULT_SOURCE_TYPE_KEYWORDS)]
        else:
            filtered = [d for d in candidates if type_norm in d.name.lower()]
        pool = filtered or candidates

        with_20 = [d for d in pool if '20' in d.name]
        pool = with_20 or pool
        with_sample = [d for d in pool if 'sample' in d.name.lower()]
        pool = with_sample or pool

        if len(pool) == 1:
            return pool[0]
        return max(pool, key=lambda d: d.stat().st_mtime)

    def _resolve_base_source_pool(self, base_folder, source_type):
        """Look for a Source pool directly under base_folder, shared across all
        effect subfolders, honoring optional per-type subfolders/siblings:

            base_folder/Source/<Type>          e.g. Source/Pet
            base_folder/'Source <Type>'        e.g. 'Source Pet'
            base_folder/Source                 flat pool (default/any type)

        Returns the first non-empty match, or None if base_folder has no
        usable Source folder (caller should fall back to Media Files/Sources).
        """
        source_root = base_folder / "Source"
        type_title = (source_type or 'human').strip().title()

        for candidate in (source_root / type_title, base_folder / f"Source {type_title}"):
            if self._list_image_files(candidate):
                return candidate

        if source_root.is_dir() and self._list_image_files(source_root):
            return source_root
        return None

    def _resolve_source_pool(self, base_folder, source_type):
        """base_folder's own Source (if present) wins; otherwise fall back to
        the shared Media Files/Sources library, matched by source_type."""
        pool = self._resolve_base_source_pool(base_folder, source_type)
        if pool:
            return pool
        return self._resolve_media_sources_pool(source_type)

    def _sync_source_images(self, pool_dir, dest_dir):
        """Copy every image from pool_dir into dest_dir, overwriting same-named
        files. Never deletes files already in dest_dir that aren't in
        pool_dir, so manually-added extras survive re-runs."""
        dest_dir.mkdir(parents=True, exist_ok=True)
        for img in self._list_image_files(pool_dir):
            shutil.copy2(img, dest_dir / img.name)

    def _validate_base_folder_effects_structure(self, tasks, config, effect_key='effect',
                                                 custom_effect_key='custom_effect',
                                                 parallel=False):
        """Validate base_folder/effect_name/Source pattern.

        Shared pattern for effects-based APIs (kling_effects, vidu_effects, pixverse).

        Before validating, each task's Source folder is auto-populated from
        (in priority order): a Source pool directly under base_folder (see
        _resolve_base_source_pool), or the shared Media Files/Sources library
        matched by the task's optional 'source_type' (default 'human'; see
        _resolve_media_sources_pool). Existing files are refreshed on every
        run but never deleted.

        Args:
            tasks: List of task dicts each containing an effect key.
            config: Processor config containing 'base_folder'.
            effect_key: Key in task dict for the effect name.
            custom_effect_key: Key in task dict for custom effect override.
            parallel: Whether to use parallel validation.

        Returns:
            list: Valid enhanced task dictionaries with folder paths.

        Raises:
            ValidationError: If invalid files are found.
        """
        base_folder = Path(config.get('base_folder', ''))
        base_folder.mkdir(parents=True, exist_ok=True)

        valid_tasks = []
        invalid_images = []

        def process_task(task):
            custom_effect = task.get(custom_effect_key, '')
            effect = task.get(effect_key, '')
            folder_name = effect if effect else custom_effect
            if not folder_name:
                self.logger.warning(f"⚠️ Task has no {effect_key} or {custom_effect_key} specified")
                return None, []

            task_folder = base_folder / safe_path_name(folder_name)
            task_folder.mkdir(parents=True, exist_ok=True)
            source_dir = task_folder / "Source"
            source_dir.mkdir(exist_ok=True)

            source_type = task.get('source_type', 'human')
            pool = self._resolve_source_pool(base_folder, source_type)
            if pool:
                self._sync_source_images(pool, source_dir)

            image_files = self.processor._get_files_by_type(source_dir, 'image')
            if not image_files:
                self.logger.warning(f"⚠️ No images found in: {source_dir}")
                return None, []

            invalid_for_task = []
            valid_count = 0
            for img_file in image_files:
                is_valid, reason = self.validate_file(img_file)
                if not is_valid:
                    invalid_for_task.append({
                        'folder': folder_name, 'filename': img_file.name, 'reason': reason
                    })
                else:
                    valid_count += 1

            if valid_count > 0:
                (task_folder / "Generated_Video").mkdir(exist_ok=True)
                (task_folder / "Metadata").mkdir(exist_ok=True)
                enhanced_task = task.copy()
                enhanced_task.update({
                    'folder': str(task_folder),
                    'folder_name': folder_name,
                    'source_dir': str(source_dir),
                    'generated_dir': str(task_folder / "Generated_Video"),
                    'metadata_dir': str(task_folder / "Metadata")
                })
                self.logger.info(f"✓ {folder_name}: {valid_count}/{len(image_files)} valid images")
                return enhanced_task, invalid_for_task
            return None, invalid_for_task

        if parallel and self.api_defs.get('parallel_validation', False):
            with ThreadPoolExecutor(max_workers=4) as executor:
                results = list(executor.map(process_task, tasks))
        else:
            results = [process_task(task) for task in tasks]

        for task, invalid_for_task in results:
            if task:
                valid_tasks.append(task)
            invalid_images.extend(invalid_for_task)

        if invalid_images:
            self.processor.write_invalid_report(invalid_images, self.api_name)
            raise ValidationError(f"{len(invalid_images)} invalid images found")

        if not valid_tasks:
            raise Exception(f"No valid {self.api_name} tasks found")
        return valid_tasks

    def _validate_image_video_cross_match_structure(self, tasks):
        """Validate Source Image + Source Video cross-match pattern.

        Shared pattern for APIs that cross-match images with videos
        (wan, dreamactor, kling_motion).

        Args:
            tasks: List of task dicts each containing 'folder' key.

        Returns:
            list: Valid task dictionaries.

        Raises:
            ValidationError: If invalid files are found.
        """
        valid_tasks = []
        invalid_images = []
        invalid_videos = []

        for i, task in enumerate(tasks, 1):
            folder = Path(task['folder'])
            folder.mkdir(parents=True, exist_ok=True)
            source_image_folder = folder / "Source Image"
            source_video_folder = folder / "Source Video"
            source_image_folder.mkdir(exist_ok=True)
            source_video_folder.mkdir(exist_ok=True)

            image_files = self.processor._get_files_by_type(source_image_folder, 'image')
            if not image_files:
                self.logger.warning(f"❌ Task {i}: No images found in {source_image_folder}")
                continue

            video_files = self.processor._get_files_by_type(source_video_folder, 'video')
            if not video_files:
                self.logger.warning(f"❌ Task {i}: No videos found in {source_video_folder}")
                continue

            valid_image_count = 0
            for image_file in image_files:
                is_valid, reason = self.validate_file(image_file, 'image')
                if not is_valid:
                    invalid_images.append({
                        'path': str(image_file), 'folder': str(folder),
                        'name': image_file.name, 'reason': reason
                    })
                else:
                    valid_image_count += 1

            valid_video_count = 0
            for video_file in video_files:
                is_valid, reason = self.validate_file(video_file, 'video')
                if not is_valid:
                    invalid_videos.append({
                        'path': str(video_file), 'folder': str(folder),
                        'name': video_file.name, 'reason': reason
                    })
                else:
                    valid_video_count += 1

            if valid_image_count == 0 or valid_video_count == 0:
                self.logger.warning(f"❌ Task {i}: Insufficient valid files")
                continue

            (folder / "Generated_Video").mkdir(exist_ok=True)
            (folder / "Metadata").mkdir(exist_ok=True)
            valid_tasks.append(task)
            total_combinations = valid_image_count * valid_video_count
            self.logger.info(
                f"✓ Task {i}: {valid_image_count} images × {valid_video_count} videos = "
                f"{total_combinations} total generations"
            )

        if invalid_images:
            self.processor.write_invalid_report(invalid_images, f'{self.api_name}_images')
            raise ValidationError(f"{len(invalid_images)} invalid images found")
        if invalid_videos:
            self.processor.write_invalid_report(invalid_videos, f'{self.api_name}_videos')
            raise ValidationError(f"{len(invalid_videos)} invalid videos found")
        return valid_tasks

    def _validate_text_to_video_structure(self, tasks):
        """Validate text-to-video structure (prompt + output_folder).

        Shared pattern for TTV APIs (veo, kling_ttv).

        Args:
            tasks: List of task dicts with 'prompt' and 'output_folder'.

        Returns:
            list: Valid task dictionaries with task_num added.

        Raises:
            Exception: If no valid tasks found.
        """
        valid_tasks = []
        for i, task in enumerate(tasks, 1):
            if not task.get('prompt'):
                self.logger.warning(f"⚠️ Task {i}: Missing prompt")
                continue
            output_folder = Path(task.get('output_folder', ''))
            if not output_folder or str(output_folder) == '':
                self.logger.warning(f"⚠️ Task {i}: Missing output_folder")
                continue
            output_folder.mkdir(parents=True, exist_ok=True)
            metadata_folder = output_folder.parent / "Metadata"
            metadata_folder.mkdir(parents=True, exist_ok=True)
            # Most TTV handlers write under the config-level output_folder instead
            folders = [output_folder, metadata_folder]
            if self.config.get('output_folder'):
                root = Path(self.config['output_folder'])
                folders += [root / "Generated_Video", root / "Metadata"]
            longest = self._style_base_name(task.get('style_name', 'unknown'),
                                            task.get('generation_count') or self.config.get('generation_count', 1))
            excess = len(longest) + SUFFIX_ROOM - name_room(*folders)
            if excess > 0:
                raise ValidationError(
                    f"Task {i}: output folder too deep for Windows' {MAX_PATH}-character "
                    f"path limit; move it {excess} characters closer to the drive root")
            task['task_num'] = i
            valid_tasks.append(task)
            self.logger.info(f"✓ Task {i}: Text-to-video prompt configured")

        if not valid_tasks:
            raise Exception(f"No valid {self.api_name} tasks found")
        return valid_tasks
