# Automated Processing & Reporting Automation Suite

A Python automation framework for batch processing images/videos through 30 AI APIs with automated PowerPoint report generation.

## Contents

- [Quick Start](#-quick-start)
- [Installation](#-installation)
- [Testbed Location & Certificate](#-testbed-location--certificate)
- [Testbed Cookie Setup](#-testbed-cookie-setup)
- [General API (v3 routes)](#-general-api-v3-routes)
- [Platforms at a Glance](#-platforms-at-a-glance)
- [Folder Conventions](#-folder-conventions)
- [Configuration Reference](#%EF%B8%8F-configuration-reference)
  - [Kling family](#kling-family)
  - [Pixverse family](#pixverse-family)
  - [Vidu family](#vidu-family)
  - [Seedance family](#seedance-family)
  - [Google Veo family](#google-veo-family)
  - [Image generation (Nano Banana, OpenAI Image, Seedream Image, GenVideo)](#image-generation-nano-banana-openai-image-seedream-image-genvideo)
  - [Pipelines (I2I2V)](#pipelines-i2i2v)
  - [Other (Wan 2.2, DreamActor)](#other-wan-22-dreamactor)
- [Report Generation](#-report-generation)
- [Desktop GUI](#%EF%B8%8F-desktop-gui)
- [Building the Desktop App](#-building-the-desktop-app)
- [Architecture](#-architecture)
- [Project Structure](#-project-structure)

---

## 🚀 Quick Start

The suite needs Python 3.10+ (the testbed's Gradio 5 home page needs `gradio_client` 1.11+, which macOS's own Python 3.9 can't install). It runs from a virtual environment in the repo root, `.venv`, built with Homebrew's Python 3.14:

```bash
/opt/homebrew/bin/python3.14 -m venv .venv
.venv/bin/pip install -r requirements.txt -r Scripts/requirements.txt
source .venv/bin/activate   # then `python` below is the venv's
```

```bash
cd Scripts

# Syntax: python core/runall.py <platform> <action> [options]
python core/runall.py kling auto      # Process + generate report
python core/runall.py nano process    # Process only
python core/runall.py pixverse_i2v report # Report only
python core/runall.py all auto        # All APIs at once

# Options
--parallel       # Run APIs in parallel (with 'all')
--config FILE    # Override the default config path
--verbose        # Debug logging
```

`<action>` is one of `process` (run the API only), `report` (regenerate the PowerPoint from existing outputs), or `auto` (process then report).

## 🔧 Installation

```bash
cd Scripts
pip install -r requirements.txt
brew install ffmpeg   # macOS — required for video processing
```

**Requirements:** Python 3.8+, FFmpeg, 8 GB+ RAM

Key dependencies:

| Package | Purpose |
| --- | --- |
| `gradio_client` | Talks to the testbed APIs |
| `ruamel.yaml` | Round-trip YAML editing that preserves formatting |
| `python-pptx` | PowerPoint report generation |
| `opencv-python` | Video / image processing |
| `pillow-heif` | HEIC / HEIF support |
| `wakepy` | Cross-platform sleep prevention (non-macOS) |
| `tqdm` | Progress bars |

## 🌐 Testbed Location & Certificate

Configs and `api_definitions.json` never spell out the testbed host. They write endpoints as `'{testbed}/kling/'`, `'{testbed}/video_effect/'` and so on (quoted — YAML would read a bare `{` as a mapping), and `{testbed}` expands at load time to:

1. `TESTBED_URL` from the environment or `Scripts/.env`, else
2. `DEFAULT_TESTBED_URL` in `Scripts/core/config_loader.py` (currently `https://192.168.27.155/external-testbed`).

Browser-cookie auto-fetch looks up the current host first, then the older hosts in `LEGACY_TESTBED_HOSTS`.

**When the testbed moves:**

1. Change `DEFAULT_TESTBED_URL` (or, for just your machine, add `TESTBED_URL=https://new-host/external-testbed` to `Scripts/.env`).
2. If it serves a self-signed certificate, fetch it on the office network and check the printed fingerprint and dates:

   ```bash
   python Scripts/core/config_loader.py --fetch-cert
   ```

   This writes `Scripts/core/certs/testbed_<host>.crt`. Delete the old host's `.crt` once that host is gone.
3. `python Scripts/core/config_loader.py --show` prints the URL and cookie hosts in use.

Every `.crt` in `Scripts/core/certs/` is trusted automatically when `config_loader` is imported (it builds a CA bundle and sets `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE`), so no `verify=False` is needed. When the server renews its certificate, rerun `--fetch-cert`.

## 🔐 Testbed Cookie Setup

The testbed requires browser cookie authentication. Each user must provide their own cookie. **Cookies are never committed to Git.**

### Option 1 — `.env` file (recommended for CLI use)

```bash
cd Scripts
cp .env.example .env
```

Edit `.env`:

```env
TESTBED_COOKIE=session_id=abc123; auth_token=xyz789
```

### Option 2 — GUI field

Open the GUI → **Advanced Options** → **Testbed Cookie**. The field auto-loads from `.env` on launch; you can paste a different cookie there to use just for the current run.

### Option 3 — Environment variable

```bash
export TESTBED_COOKIE="session_id=abc123; auth_token=xyz789"
python core/runall.py kling auto
```

### How to get your cookie

1. Open the testbed URL in your browser and log in.
2. Open DevTools (F12) → **Network** tab.
3. Reload the page and click any request to the testbed host.
4. Copy the full **Cookie** header value from the request headers.

If you copy the value from **Application → Cookies** instead, include the cookie's name: the testbed's cookie is `_oauth2_proxy`, so the line is `TESTBED_COOKIE=_oauth2_proxy=<value>`. A bare value is ignored and every request redirects to the ECL login page.

## 🔀 General API (v3 routes)

The testbed is retiring its per-feature Gradio pages (`{testbed}/kling/`, `{testbed}/video_effect/`, …). Every job now goes through one Gradio app on the testbed home page, `{testbed}/home/`:

- `/list_projects`: the projects a job can be billed to.
- `/create_job(endpoint, payload, project_id)` (v2): submits one v3 job route (e.g. `/image-to-video/kling`) with that route's JSON request body and returns a `job_id` at once. **`project_id` is required**; calls without one are rejected.
- `/get_result(job_id)` (v2): the job's state; the suite polls it every 8 s until the job has `succeeded` or `failed`.

The suite uses v2. The v1 `/call_api` held one connection open for the whole job, which a proxy could cut on long video jobs.

The full route reference is the testbed's API doc: `{testbed}/api-docs#section/Gradio-API-on-the-testbed`.

**Project.** Jobs are billed to the project named by a config's `project:` key, default **其他** (`DEFAULT_PROJECT` in `Scripts/core/general_api.py`). The id is looked up once per run.

**Local media is uploaded for you.** v3 routes take http(s) URLs only, so `BaseAPIHandler._media_url()` uploads each local Source file through the home page's `/request_upload` (a presigned S3 PUT) and sends the public link. Links are valid for an hour and reused for 50 minutes. Job creation that hits the file server's rate limit waits a minute and retries (up to 3 times).

### Switching an existing API

Each existing API in `api_definitions.json` has:

- `general_route`: its v3 route;
- `use_general_api`: `true` runs it on the general API (its handler's `_general_api_call`, which builds the v3 request body from the same config), `false` keeps the old route.

Flip one with a one-line change; nothing else differs, and the configs are unchanged.

- **On (live-tested through the real pipeline):** every existing API except those below. Prompt-only ones were tested as is; media ones with an uploaded source (Wan 3.0 and HappyHorse with a pet image, YCE with a product image; see the face note below).
- **Off, blocked on the testbed/vendor:** `veo` and `veo_itv` (the testbed adds a Google label `platform: "External POC"` that Google rejects), `seedance_ttv` and `seedance_i2v` (BytePlus account has not activated the Seedance models), `dreamactor` (the testbed has no BytePlus keys for `/motion-transfer/byteplus`).
- **Real human faces:** on the v3 routes Wan 3.0 (`/omni-video/alibaba`) rejects them as "likeness of a public figure", HappyHorse as "real human faces" (both `FaceDetectionSuspect`), and YCE as "copyright restrictions". Those failures are recorded as moderation in the metadata.
- Model notes: Kling has discontinued `kling-v2-1` (code 1203; `batch_kling_endframe_config.yaml` still uses v2.1), and the OpenAI image route answers "model 'gpt-image-1' does not exist" although its spec lists it (`batch_genvideo_config.yaml` defaults to it).
- `wan` (Wan 2.2 Animate) runs on its own server and has no v3 route.

### General-API platforms

Every other v3 route is a platform of its own, run by one shared, config-driven handler (`Scripts/handlers/general_handler.py`, chosen by `"handler": "general"`). Config `config/batch_<name>_config.yaml`:

```yaml
project: 其他
generation_count: 1
output_folder: Media Files/MiniMax Text to Video/1126 Sample
default_payload:          # the route's request body, shared by every task
  model: T2V-01
tasks:
- style_name: Sample      # outputs are named <style_name>-<n>
  prompt: |               # fills payload.prompt
    A golden retriever runs across a sunny park toward the camera.
  payload: {}             # per-task overrides of default_payload
```

Each config's `comments:` lists every field of its route (type, allowed values, defaults). Media fields take an http(s) URL or a local path (uploaded automatically), including nested ones such as `image_list[].image_url`. Outputs are downloaded to `output_folder/Generated_Video` (video) or `Generated_Output` (images, audio, and `<name>-<n>_output.json` for text/JSON results); the full job output is also kept in each metadata file. Video platforms get the standard text-to-video report; the others produce files only.

| Platform | Name | Route | Output | Media fields |
|---|---|---|---|---|
| `alibaba_image` | Alibaba Image Generation | `/image-generation/alibaba` | image | image_urls |
| `bfl_image` | BFL Image Generation | `/image-generation/bfl` | image | input_image |
| `kling_image` | Kling Image Generation | `/image-generation/kling` | image | — |
| `vidu_ref_image` | Vidu Reference to Image | `/reference-to-image/vidu` | image | image_urls |
| `kling_tryon` | Kling Virtual Try-On | `/virtual-try-on/kling` | image | cloth_image_url, human_image_url |
| `happyhorse_ttv` | Alibaba HappyHorse Text to Video | `/text-to-video/alibaba-happyhorse` | video | — |
| `bfl_ttv` | BFL Text to Video | `/text-to-video/bfl` | video | — |
| `minimax_ttv` | MiniMax Text to Video | `/text-to-video/minimax` | video | — |
| `openai_ttv` | OpenAI Text to Video | `/text-to-video/openai` | video | — |
| `perfectcorp_ttv` | PerfectCorp Text to Video | `/text-to-video/perfectcorp` | video | — |
| `pika_ttv` | Pika Text to Video | `/text-to-video/pika` | video | — |
| `vidu_ttv` | Vidu Text to Video | `/text-to-video/vidu` | video | wm_url |
| `xai_ttv` | xAI Text to Video | `/text-to-video/xai` | video | — |
| `happyhorse_i2v` | Alibaba HappyHorse Image to Video | `/image-to-video/alibaba-happyhorse` | video | image_url |
| `bfl_i2v` | BFL Image to Video | `/image-to-video/bfl` | video | image_urls |
| `minimax_i2v` | MiniMax Image to Video | `/image-to-video/minimax` | video | image_url |
| `openai_i2v` | OpenAI Image to Video | `/image-to-video/openai` | video | image_url |
| `perfectcorp_i2v` | PerfectCorp Image to Video | `/image-to-video/perfectcorp` | video | image_url |
| `pika_i2v` | Pika Image to Video | `/image-to-video/pika` | video | image_url |
| `runway_i2v` | Runway Image to Video | `/image-to-video/runway` | video | end_image_url, first_image_url |
| `xai_i2v` | xAI Image to Video | `/image-to-video/xai` | video | image_url |
| `perfectcorp_startend` | PerfectCorp Start/End to Video | `/start-end-to-video/perfectcorp` | video | image_url, tail_url |
| `pixverse_startend` | PixVerse Start/End to Video | `/start-end-to-video/pixverse` | video | first_frame_url, last_frame_url |
| `vidu_startend` | Vidu Start/End to Video | `/start-end-to-video/vidu` | video | first_image_url, last_image_url |
| `happyhorse_reference` | Alibaba HappyHorse Reference to Video | `/reference-to-video/alibaba-happyhorse` | video | reference_image_urls |
| `minimax_reference` | MiniMax Reference to Video | `/reference-to-video/minimax` | video | subject_image_url |
| `pixverse_reference` | PixVerse Reference to Video | `/reference-to-video/pixverse` | video | — |
| `xai_reference` | xAI Reference to Video | `/reference-to-video/xai` | video | reference_image_urls |
| `bfl_extend` | BFL Video Extend | `/video-extend/bfl` | video | video_url |
| `kling_extend` | Kling Video Extend | `/video-extend/kling` | video | — |
| `pixverse_extend` | PixVerse Video Extend | `/video-extend/pixverse` | video | video_url |
| `pixverse_swap_mask` | PixVerse Video Edit Swap Mask | `/swap-mask/pixverse` | json | video_url |
| `bfl_vedit` | BFL Video Edit | `/video-edit/bfl` | video | video_url |
| `openai_vedit` | OpenAI Video Edit | `/video-edit/openai` | video | — |
| `pixverse_vedit` | PixVerse Video Edit | `/video-edit/pixverse` | video | image_urls, mask_urls, video_url |
| `runway_vedit` | Runway Video Edit | `/video-edit/runway` | video | reference_image_url, video_url |
| `kling_identify_face` | Kling Lip Sync Identify Face | `/identify-face/kling` | json | video_url |
| `kling_lipsync` | Kling Lip Sync | `/lip-sync/kling` | video | audio_url |
| `byteplus_enhance` | BytePlus Video Enhance | `/video-enhance/byteplus` | video | video_url |
| `pika_effect` | Pika Video Effect | `/video-effect/pika` | video | image_url |
| `vidu_ad_video` | Vidu Ad Video | `/ad-video/vidu` | video | image_urls |
| `minimax_omni` | MiniMax Omni Video | `/omni-video/minimax` | video | — |
| `elevenlabs_tts` | ElevenLabs Text to Speech | `/text-to-speech/elevenlabs` | audio | — |
| `google_cloud_tts` | Google Cloud Text to Speech | `/text-to-speech/google-cloud` | audio | — |
| `gemini_tts` | Google Gemini Text to Speech | `/text-to-speech/google-gemini` | audio | clone_audio_url, consent_audio_url |
| `minimax_tts` | MiniMax Text to Speech | `/text-to-speech/minimax` | audio | — |
| `elevenlabs_stt` | ElevenLabs Speech to Text | `/speech-to-text/elevenlabs` | json | audio_url |
| `google_stt` | Google Speech to Text | `/speech-to-text/google` | json | audio_url |
| `azure_stt` | Microsoft Azure Speech to Text | `/speech-to-text/microsoft-azure` | json | audio_url |
| `mai_stt` | Microsoft MAI Speech to Text | `/speech-to-text/microsoft-mai` | json | audio_url |
| `elevenlabs_sound` | ElevenLabs Text to Sound | `/text-to-sound/elevenlabs` | audio | — |
| `google_music` | Google Music Generation | `/music-generation/google` | audio | image_urls |
| `elevenlabs_dubbing` | ElevenLabs Dubbing | `/dubbing/elevenlabs` | audio | source_url |
| `heygen_dubbing` | HeyGen Dubbing | `/dubbing/heygen` | audio | video_url |
| `elevenlabs_voice_clone` | ElevenLabs Voices Clone | `/voices/clone/elevenlabs` | json | audio_urls |
| `minimax_voice_clone` | MiniMax Voices Clone | `/voices/clone/minimax` | json | audio_url |
| `elevenlabs_voice_delete` | ElevenLabs Voices Delete | `/voices/delete/elevenlabs` | json | — |
| `google_voices` | Google Voices List | `/voices/list/google` | json | — |
| `minimax_voices` | MiniMax Voices List | `/voices/list/minimax` | json | — |
| `kling_element_create` | Kling Elements Create | `/elements/create/kling` | json | frontal_image_url, refer_image_urls, refer_video_url |
| `kling_element_delete` | Kling Elements Delete | `/elements/delete/kling` | json | — |
| `kling_elements` | Kling Elements List | `/elements/list/kling` | json | — |
| `heygen_dubbing_languages` | HeyGen Dubbing Languages | `/dubbing-languages/heygen` | json | — |
| `pixverse_effect_templates` | PixVerse Video Effect Templates | `/video-effect-templates/pixverse` | json | — |
| `google_chat` | Google Chat | `/chat/google` | json | — |
| `openai_chat` | OpenAI Chat | `/chat/openai` | json | — |
| `anthropic_chat` | Anthropic Chat | `/chat/anthropic` | json | — |
| `google_safe_search` | Google Safe Search | `/safe-search/google` | json | image_urls |
| `google_music_prompt` | Google Music Prompt | `/music-prompt/google` | json | — |
| `vidu_prompt_recommend` | Vidu Prompt Recommend | `/prompt-recommend/vidu` | json | image_url |
| `wan27_ttv` | Wan 2.7 Text to Video | `/text-to-video/alibaba-wan` | video | audio_url |
| `wan27_i2v` | Wan 2.7 Image to Video | `/image-to-video/alibaba-wan` | video | audio_url, image_url, last_frame_url |
| `wan27_reference` | Wan 2.7 Reference to Video | `/reference-to-video/alibaba-wan` | video | — |
| `wan27_vedit` | Wan 2.7 Video Edit | `/video-edit/alibaba-wan` | video | reference_image_urls, video_url |

## 📋 Platforms at a Glance

### Command short names

Every API's full name also works (e.g. `veo_itv`); `python Scripts/core/runall.py` prints the current list from `api_definitions.json`.

| Short name | Full name | Type | Key feature |
| --- | --- | --- | --- |
| `kling` | Kling I2V | I2V | Streaming downloads, negative prompts, v1.6 – v3.0 models |
| `klingfx` | Kling Effects | I2V | 100+ preset effects, custom effects |
| `kling_endframe` | Kling Endframe | I2V | A→B transitions, pairing modes |
| `kling_ttv` | Kling TTV | T2V | Text-to-video, optional sound generation |
| `klingmotion` | Kling Motion | I+V | Image × video motion cross-matching |
| `kling_omni` (`klingomni`) | Kling Omni | I2V | `/omniGenerate`, O1/O3 omni models, source image as start frame, multi-generation per image |
| `pixverse_i2v` | Pixverse I2V | I2V | `/submit_3`, v6 model, custom effect IDs, multi-clip, AI audio (not for templates) |
| `pixverse_effect` | Pixverse Effects | I2V | `/submit_5` templates (1–4 images), template-compatible sound (global + per-task), sequential / deterministic-random picking |
| `pixversettv` | Pixverse TTV | T2V | Text-to-video, v6 model, effects |
| `vidu` | Vidu Effects | I2V | Category-organized presets, viduq2-pro |
| `viduref` | Vidu Reference | I2V | Up to 6 references per source |
| `vidu_i2v` | Vidu I2V | I2V | `/submitI2V`, custom prompts, q1 – q3 models, optional audio |
| `seedance_ttv` | Seedance TTV | T2V | Text-to-video, dreamina-seedance-2.0 models |
| `seedance_i2v` | Seedance I2V | I2V | Image-to-video with custom prompts |
| `veo` | Google Veo | T2V | Veo 2.0 – 3.1, audio generation, compression options |
| `veoitv` | Google Veo ITV | I2V | Image-to-video, multi-generation per image |
| `gemini_omni_ttv` (`omni`) | Gemini Omni TTV | T2V | `/gemini_omni_async_submit`, Async mode (blocking), prompt-only |
| `nano` | Nano Banana | I2I | Multi-image (up to 14), random source selection |
| `openai_image` | OpenAI Image | I2I | `gpt-image-1` / `gpt-image-2`, multi-image, reference images |
| `seedream_image` (`seedream`) | Seedream Image | I2I | `dola-seedream-5-0-pro`, transparent background, layer decomposition, sequential images |
| `genvideo` | GenVideo | I2I | Gashapon-style image transformation |
| `wan` | Wan 2.2 | I+V | Auto-cropping, video × image cross-match |
| `wan_v3_ttv` (`wanv3ttv`) | Wan V3 TTV | T2V | `/wan_v3`, prompt only |
| `wan_v3_i2v` (`wanv3i2v`) | Wan V3 I2V | I2V | `/wan_v3`, source image as first frame |
| `wan_v3_v2v` (`wanv3v2v`) | Wan V3 V2V | V2V | `/wan_v3`, source video in the reference-video gallery |
| `wan_v3_endframe` (`wanv3endframe`) | Wan V3 Endframe | I2V | `/wan_v3`, A→B first/last frame pairs |
| `wan_v3_reference` (`wanv3ref`) | Wan V3 Reference | I2V | `/wan_v3`, source + up to 9 references in one gallery |
| `yce_reference` (`yceref`) | YCE Reference | I2V | PerfectCorp YCE `/gen_ref_v2` (Seedance 2.5), source + up to 29 references as `@Image 1…N` |
| `dreamactor` | DreamActor | I+V | Face reenactment via image × video cross-match |
| `motion_swap` | Motion Swap | I+V | Motion transfer via subject image × motion video cross-match |
| `happyhorse_vedit` | HappyHorse Video Edit | V2V | Prompt-driven video edit with up to 5 reference images (append or cross-match) |
| `i2i2v` | I2I2V | I2I2V | Generic image → image → video pipeline (Nano Banana / OpenAI Image + Kling / Wan V3) |
| `all` | All Platforms | — | Run every API in sequence (or `--parallel`) |

### File limits

| API | Max size | Min / max dim | Formats |
| --- | --- | --- | --- |
| Kling | 10 MB | 300 px / — | JPG, PNG, WebP |
| Kling Effects | 30 MB | 300 px / — | JPG, PNG, BMP, TIFF |
| Kling Endframe | 10 MB | 300 px / — | JPG, PNG, BMP, TIFF |
| Kling Motion | image 50 MB / video 500 MB | 128 px / — | image: JPG, PNG, WebP; video: MP4, MOV, AVI, MKV, WebM |
| Pixverse I2V | 20 MB | 128 px / 4000 px | JPG, PNG, BMP, TIFF, WebP |
| Pixverse Effects | 20 MB | 128 px / 10000 px | JPG, PNG, WebP |
| Vidu Effects / I2V | 20 MB | 128 px / 4000 px | JPG, PNG, WebP |
| Vidu Reference | 50 MB | 128 px / — | JPG, PNG, WebP |
| Seedance I2V | 30 MB | 300 px / — | JPG, PNG, WebP |
| Veo ITV | 30 MB | 300 px / — | JPG, PNG, WebP |
| Wan V3 I2V / Endframe | 30 MB | 300 px / — | JPG, PNG, BMP, WebP |
| Wan V3 Reference | 30 MB | 300 px / — | JPG, PNG, WebP |
| YCE Reference | 30 MB | 300 px / 6000 px, ratio 0.4–2.5 | JPG, PNG, WebP, BMP, TIFF, GIF |
| Wan V3 V2V | 500 MB | 320 px / — | MP4, MOV, AVI, MKV, WebM (**1–15 s**) |
| Nano Banana | 32 MB | 300 px / — | JPG, PNG, WebP |
| OpenAI Image | 32 MB | 100 px / — | JPG, PNG, WebP |
| Seedream Image | 32 MB | 100 px / — | JPG, PNG, WebP |
| GenVideo | 50 MB | 128 px / — | JPG, PNG, WebP |
| Wan 2.2 | image 50 MB / video 500 MB | 128 px / — | image: JPG, PNG, WebP; video: MP4, MOV, AVI, MKV, WebM |
| DreamActor | image 50 MB / video 500 MB | 128 px / — | image: JPG, PNG, WebP; video: MP4, MOV, AVI, MKV, WebM |
| Motion Swap | image 50 MB / video 500 MB | 128 px / — | image: JPG, PNG, WebP; video: MP4, MOV, AVI, MKV, WebM |
| HappyHorse Video Edit | image 10 MB / video 100 MB | image ≥ 300 px; video shorter ≥ 320 px, longer ≤ 2160 px, 3–60 s, AR 1:2.5–2.5:1 | image: JPG, PNG, WebP; video: MP4, MOV |
| I2I2V | 30 MB | 256 px / — | JPG, PNG, WebP |

(Text-to-video APIs — Kling TTV, Pixverse TTV, Seedance TTV, Veo, Gemini Omni TTV, Wan V3 TTV — take no source files.)

### Output filenames

| API | Output pattern |
| --- | --- |
| Kling | `{filename}_generated.mp4` |
| Kling Effects / Pixverse I2V / Vidu | `{filename}_{effect}_effect.mp4` |
| Kling Endframe | `{filename}_generated_{n}.mp4` |
| Kling TTV / Pixverse TTV / Seedance TTV / Gemini Omni TTV / Wan V3 TTV | `{style}-{n}_generated.mp4` |
| Kling Motion | `{video}_{image}_motion.mp4` |
| Veo / Veo ITV | `{style}-{n}_generated.mp4` / `{source_image}_{n}.mp4` |
| Pixverse Multi | `iter{NNN}_{img1_stem}_{img2_stem}_..._{Effect}_effect.mp4` |
| Wan 2.2 / DreamActor | `{video}_{image}_{mode}.mp4` |
| Motion Swap | `{video}_{image}_motion_swap.mp4` |
| HappyHorse Video Edit | `{video}_generated.mp4` (cross-match: `{video}_ref{NN}_{refname}_generated.mp4`) |
| Nano Banana | `{filename}_image_{n}.{ext}` |
| OpenAI Image | `{filename}_image_{n}.{ext}` |
| Seedream Image | `{filename}_image_{n}.{ext}` (in `Generated_Image/`) |
| GenVideo | `{filename}_generated.{ext}` |
| Seedance I2V | `{source_image}_{n}.mp4` |
| Wan V3 I2V | `{source_image}_{n}.mp4` |
| Wan V3 V2V | `{source_video}_{n}.mp4` |
| Wan V3 Endframe | `{filename}_generated.mp4` (multi-gen: `{filename}_generated_{n}.mp4`) |
| Wan V3 Reference | `{filename}_{effect}.mp4` |
| YCE Reference | `{filename}_{effect}.mp4` |
| I2I2V | video `{source_image}_{n}.mp4`, frames `{source_image}_{n}.{ext}` |

All metadata is stored alongside the outputs as `{filename}_metadata.json` (includes success, processing time, API params, attempt count).

## 📂 Folder Conventions

Most APIs follow a per-task folder structure with a `Source/` input subfolder. Output and metadata subfolders are auto-created on first run.

```bash
TaskFolder/
├── Source/              # Input images / videos (most APIs)
├── Source Image/        # Wan 2.2, DreamActor, Motion Swap, Kling Motion: source images
├── Source Video/        # Wan 2.2, DreamActor, Motion Swap, Kling Motion: source videos
├── Additional/          # Nano Banana / OpenAI Image / Seedream Image: extra images for multi-image mode
├── Reference/           # Vidu Reference, Nano Banana, OpenAI Image, Seedream Image: reference images
├── Generated_Video/     # Auto-created video outputs (video APIs)
├── Generated_Output/    # Auto-created outputs (Nano Banana, OpenAI Image)
├── Generated_Image/     # Auto-created outputs (Seedream Image, GenVideo)
├── Generated_Frames/    # Auto-created intermediate frames (I2I2V)
└── Metadata/            # Auto-created metadata JSONs
```

API-specific input layouts:

- Most APIs → `Source/`
- Wan 2.2 / DreamActor / Motion Swap / Kling Motion → `Source Image/` + `Source Video/` (cross-matched)
- Nano Banana multi-image → `Source/` + `Additional/` (or `Source/` only with random selection) + optional `Reference/`
- OpenAI Image → same as Nano Banana
- Seedream Image → same as Nano Banana, but outputs land in `Generated_Image/`
- HappyHorse Video Edit → `Source/` (videos) + optional `Reference/` (up to 5 images, append or cross-match)
- Vidu Reference / Wan V3 Reference / YCE Reference → `Source/` + `Reference/`
- Pixverse Effects → `Source/` (Source pool is consumed in chunks of `image_count`)
- I2I2V → `Source/` (frames in `Generated_Frames/`, videos in `Generated_Video/`)

## ⚙️ Configuration Reference

All configs live in `Scripts/config/` and follow the `batch_{api}_config.yaml` naming convention.

### Common fields

These apply across most config files (each API will only use the subset relevant to it):

- **`design_link`** — URL to design reference material (used in report titles)
- **`source_video_link`** — URL to source video reference (used in report titles)
- **`reference_folder`** — Path to a reference comparison folder
- **`use_comparison_template`** — Enable the 3-media comparison template
- **`schedule.start_time`** — Delayed start in `HH:MM` 24-hour format; empty = immediate
- **`output.directory`** — Directory for generated PPTX reports (optional; defaults to the repo's `Report/`, or `$REPORT_DIR`)
- **`output.group_tasks_by`** — Group N tasks into one combined report (0 = individual)
- **`template_path`** / **`comparison_template_path`** — PowerPoint templates (optional; default is the API's `report.template_path` in `api_definitions.json`, else the 5col templates)

---

### Kling family

#### Kling I2V (`config/batch_kling_config.yaml`)

```yaml
testbed: '{testbed}/kling/'
model_version: v2.5-turbo
group_tasks_by: 4

schedule:
  start_time: ""  # HH:MM or empty for immediate

tasks:
  - mode: std
    folder: /path/to/TaskName1
    prompt: "Transform this portrait into a cinematic video"
    negative_prompt: "blurry, low quality"
```

**Options:** Model (`v1.6` / `v2.1` / `v2.5-turbo` / `v3`), Mode (`std` / `pro`), Duration (`5` / `10`), CFG (`0.0` – `1.0`).

`model_version` can also be set **per task**, overriding the root value — useful when one batch mixes prompts that each ship on a different model version. See [Model A/B comparison](#model-ab-comparison).

#### Kling Effects (`config/batch_kling_effects_config.yaml`)

Applies premade video effects to images. Supports both preset effects and custom effect names.

```yaml
base_folder: Media Files/Kling Effects/1127 Test
testbed: '{testbed}/kling/'
duration: '5'
effect: 3d_cartoon_1       # Preset effect from dropdown
custom_effect: ''           # Custom effect name (takes priority if specified)

tasks:
  - style_name: 3D Cartoon
    effect: 3d_cartoon_1
    custom_effect: ''
  - style_name: Custom Style
    effect: ''
    custom_effect: my_custom_effect
```

Effect selection:

- Use `effect` to pick from 100+ presets (e.g., `3d_cartoon_1`, `anime_figure`, `japanese_anime_1`, `american_comics`, `angel_wing`, `baseball`, `boss_coming`, `car_explosion`, `celebration`, `demon_transform`, `disappear`, `emoji`, `firework`, `gallery_ring`, `halloween_escape`, `jelly_jiggle`, `magic_broom`, `mushroom`, `pixelpixel`, `santa_gifts`, `steampunk`, `vampire_transform`, `zombie_transform`, …).
- Use `custom_effect` to specify a custom name (takes priority over `effect`).

Folder layout:

```bash
BaseFolder/
├── StyleName1/
│   ├── Source/              # Input images
│   ├── Generated_Video/     # auto-created
│   └── Metadata/            # auto-created
├── StyleName2/
│   └── ...
```

#### Kling Endframe (`config/batch_kling_endframe_config.yaml`)

Generates videos from start/end image pairs, producing smooth A→B transitions.

```yaml
testbed: '{testbed}/kling/'
model_version: v2.1
generation_count: 1

output:
  group_tasks_by: 3

tasks:
  - mode: pro
    folder: Media Files/Kling Endframe/1030 3 Styles/Anime Awakening
    prompt: "Smooth transition from start to end frame"
    duration: 5
    cfg: 0.5
    pairing_mode: ab_naming     # 'ab_naming' or 'sequential'
    generation_count: 3
```

Pairing modes:

- `ab_naming` (default) — `Style_A.jpg` ↔ `Style_B.jpg`
- `sequential` — first half = start frames, second half = end frames

**Options:** `mode` (`pro` / `std`), `duration` (`5` / `10`), `cfg` (`0.0` – `1.0`), `model_version` (`v1.6` / `v2.1`).

#### Kling TTV (`config/batch_kling_ttv_config.yaml`)

Text-to-video — no source images needed.

```yaml
testbed: '{testbed}/kling/'
model: "v2.5-turbo"
output_folder: Media Files/Kling TTV/Test
generation_count: 1
sound_enabled: true

tasks:
  - style_name: "Dog Running"
    prompt: "A dog is happily running toward its owner"
    neg_prompt: ""
    mode: "pro"
    duration: 5
    ratio: "1:1"
    cfg: 0.5
```

**Options:** Model (`v1.6` / `v2.0-master` / `v2.1-master` / `v2.5-turbo`), Mode (`std` / `pro`), Ratio (`16:9` / `9:16` / `1:1`), `sound_enabled`, `generation_count`.

#### Kling Motion (`config/batch_kling_motion_config.yaml`)

Cross-matches all reference images with all motion source videos.

```yaml
testbed: '{testbed}/kling/'

default_params:
  prompt: ''
  model: v3
  character_orientation: video
  mode: pro
  keep_original_sound: true
  element_list_str: ''

tasks:
  - folder: Media Files/Kling Motion/Style1
```

Folder layout:

```bash
TaskFolder/
├── Source Image/        # Reference images (character appearance)
├── Source Video/        # Motion source videos
├── Generated_Video/
└── Metadata/
```

**Options:** Model (`v2.6` / `v3`), Character Orientation (`image` / `video`), Mode (`std` / `pro`), `keep_original_sound`, `element_list_str` (comma-separated IDs).

#### Kling Omni (`config/batch_kling_omni_config.yaml`)

Drives `/omniGenerate` (Kling O1 `omni` / O3 `omni-v3`) as image-to-video: each image in a style's `Source/` folder is sent as `img1` (type `start`) with the task prompt; the video input, `img2`–`img7` and element IDs are left empty. Outputs are named `{source}_{generation}.mp4`.

```yaml
testbed: '{testbed}/kling/'
generation_count: 1
concurrent_requests: 3

default_settings:
  model: omni-v3
  mode: pro
  duration: 5
  aspect_ratio: '16:9'
  sound_enabled: false
  multishot_type: none
  image_type: start

tasks:
  - style_name: Smile_Wave
    folder: Media Files/Kling Omni/1019 1 Style/Smile_Wave
    prompt: |
      The person from the input image smiles warmly and waves at the camera...
```

**Defaults:** `omni-v3`, `pro`, 5 s (range 3–15), `16:9`, no sound, no multishot. Every `default_settings` key can be overridden per task.

---

### Pixverse family

#### Pixverse I2V (`config/batch_pixverse_i2v_config.yaml`)

Single-image image-to-video via `/submit_3`. Exposes prompt / negative_prompt, motion_mode, style and the AI-audio toggle. Note: PixVerse rejects AI audio when a template/effect is applied — use Pixverse Effects for template + sound.

```yaml
base_folder: Media Files/Pixverse
testbed: '{testbed}/video_effect/'

default_settings:
  model: v6
  duration: 5s
  v6_duration: 5
  motion_mode: normal
  quality: 540p
  style: none
  seed: -1
  generate_audio: false
  generate_multi_clip: false
  thinking_type: auto

tasks:
  - effect: Dynamic Motion
    prompt: "Add dynamic motion"
    custom_effect_id: ""
```

**Defaults:** Model v6, Duration 5 s, Quality 540p, Motion Mode `normal`, Seed `-1`.

#### Pixverse Effects (`config/batch_pixverse_effect_config.yaml`)

PixVerse templates/effects via `/submit_5`. Each task consumes images from `base_folder/<effect>/Source` in groups of `image_count` (1 – 4) per API call. Set `image_count: 1` to run an effect one-image-per-video. Unlike the i2v endpoint, this carries `sound_effect_switch`, the template-compatible sound toggle (global default, overridable per task).

```yaml
base_folder: Media Files/Pixverse Multi/0526 Multi Input
testbed: '{testbed}/video_effect/'

default_settings:
  model: v6
  duration: 5
  quality: 1080p
  sound_effect_switch: true
  image_count: 2
  selection_mode: sequential   # 'sequential' or 'random'
  # random_seed: 42            # optional; auto-derived from folder path if omitted
  num_iterations: 0            # 0 = floor(len(source) / image_count), one full pass

tasks:
  - effect: Stands Duo
    custom_effect_id: '402880241531072'   # PixVerse Template ID (required)
    image_count: 2
    selection_mode: sequential
    sound_effect_switch: true             # per-task override of the global default
```

**Defaults:** Model v6, Quality 1080p, Sound effect on, Image count 1, Sequential selection. `sound_effect_switch` is settable globally and per task (per task wins), so one batch can mix sounded and silent effects.

Notes from the PixVerse testbed page:

- A PixVerse Template ID is **required** (enable the template on the PixVerse platform first).
- `image_count` (1 – 4) controls how many images are sent. Multi-image templates require multiple images; single-image templates should use 1.
- Image formats: JPG / JPEG / PNG / WebP. Max 10000 × 10000 px. Size < 20 MB.
- The template controls the actual duration and aspect ratio. PixVerse ignores any prompt, so this config does not expose one.
- `selection_mode: random` shuffles the Source pool with a deterministic seed (auto-derived from the folder path, or set `random_seed` explicitly).

#### Pixverse TTV (`config/batch_pixverse_ttv_config.yaml`)

```yaml
output_folder: Media Files/Pixverse TTV
testbed: '{testbed}/video_effect/'
generation_count: 1

default_settings:
  model: v6
  aspect_ratio: "16:9"
  duration: 5s
  v6_duration: 5
  motion_mode: normal
  quality: 540p
  style: none
  seed: -1
  generate_audio: false
  generate_multi_clip: false
  thinking_type: auto

tasks:
  - style_name: "Sample Prompt"
    prompt: "A golden retriever running on a sunny beach"
    negative_prompt: ""
    effect: none
    custom_effect_id: ""
    aspect_ratio: "16:9"
    generation_count: 1
```

**Defaults:** Model v6, Aspect Ratio 16:9, Duration 5 s, Quality 540p, Seed `-1`.

---

### Vidu family

#### Vidu Effects (`config/batch_vidu_effects_config.yaml`)

```yaml
base_folder: Media Files/Vidu/1027 Product
testbed: '{testbed}/video_effect/'
model_version: viduq2-pro

tasks:
  - category: Product
    effect: Auto Spin
```

#### Vidu Reference (`config/batch_vidu_reference_config.yaml`)

```yaml
base_folder: Media Files/Vidu_Ref/1201 1 Style
testbed: '{testbed}/video_effect/'
model: viduq1
duration: 5
resolution: 1080p
movement: auto

tasks:
  - effect: Style Transfer
    prompt: "Apply artistic style"
```

**Options:** Duration (`4` / `5` / `8` s), Resolution (`720p` / `1080p`), up to 6 reference images per source.

#### Vidu I2V (`config/batch_vidu_i2v_config.yaml`)

```yaml
base_folder: Media Files/Vidu I2V/0518 3 Styles
testbed: '{testbed}/video_effect/'
model: viduq2-pro
resolution: 720p
movement: auto
audio: true

tasks:
  - custom_effect_name: Police
    duration: 5
    prompt: |
      Custom prompt describing the desired motion / scene.
```

**Options:** Model (`viduq1`, `viduq1-classic`, `viduq2-pro`, `viduq2-turbo`, `viduq2-pro-fast`, `viduq3-pro`, `viduq3-turbo`), Duration (seconds), Resolution (`360p` / `540p` / `720p` / `1080p` / `2K`), Movement (`auto` / `small` / `medium` / `large`), Audio sync (q3 models only).

---

### Seedance family

#### Seedance TTV (`config/batch_seedance_ttv_config.yaml`)

```yaml
output_folder: Media Files/Seedance TTV
testbed: '{testbed}/video_effect/'
generation_count: 1

default_settings:
  model: dreamina-seedance-2-0-260128
  aspect_ratio: adaptive
  duration: 5
  resolution: 720p
  seed: -1
  service_tier: default
  generate_audio: true
  draft: false
  cam_fix: false
  expires: 172800

tasks:
  - style_name: "Sample Prompt"
    prompt: "A golden retriever running on a sunny beach"
    aspect_ratio: adaptive
    generation_count: 1
```

**Defaults:** Model `dreamina-seedance-2-0-260128`, Aspect Ratio `adaptive`, Duration 5 s, Resolution 720p, Seed `-1`, Audio enabled.

#### Seedance I2V (`config/batch_seedance_i2v_config.yaml`)

```yaml
root_folder: Media Files/Seedance I2V
testbed: '{testbed}/video_effect/'
generation_count: 1

default_settings:
  model: dreamina-seedance-2-0-260128
  aspect_ratio: adaptive
  duration: 5
  resolution: 720p
  seed: -1
  service_tier: default
  generate_audio: true
  draft: false
  cam_fix: false
  expires: 172800

tasks:
  - style_name: "Sample Style"
    folder: Media Files/Seedance I2V/0416 21 Styles/Sample_Style
    prompt: "A golden retriever running on a sunny beach"
    aspect_ratio: adaptive
```

Each task folder must contain a `Source/` subfolder with input images.

---

### Google Veo family

#### Veo (`config/batch_veo_config.yaml`)

Text-to-video — no source images needed.

```yaml
testbed: '{testbed}/google_veo/'
generation_count: 1

tasks:
  - prompt: "A serene landscape with mountains at sunset"
    style_name: Mountain_Sunset
    model_id: veo-3.1-generate-preview
    duration_seconds: 6
    aspect_ratio: "16:9"
    resolution: 1080p
    compression_quality: optimized
    enhance_prompt: true
    generate_audio: true
    person_generation: allow_all
    output_folder: Media Files/Veo/Test1/Generated_Video
```

**Models:** `veo-2.0-generate-001`, `veo-3.0-generate-001`, `veo-3.0-fast-generate-001`, `veo-3.0-generate-preview`, `veo-3.1-generate-preview`, `veo-3.1-fast-generate-preview`, `veo-3.1-generate-001`, `veo-3.1-fast-generate-001`.

**Options:** Ratio (`16:9` / `9:16`), Resolution (`720p` / `1080p`), `compression_quality` (`optimized` / `lossless`), `enhance_prompt`, `generate_audio`, `person_generation` (`allow_all` / `allow_adult` / `dont_allow`).

#### Veo ITV (`config/batch_veo_itv_config.yaml`)

Image-to-video with source images.

```yaml
root_folder: Media Files/Veo_ITV
generation_count: 2   # videos per source image

tasks:
  - style_name: Style 11_Statue Selfie
    folder: Media Files/Veo_ITV/Style 11_Statue Selfie
    prompt: "The statue comes to life in a cinematic motion."
    model_id: veo-3.1-generate-001
    duration_seconds: 8
```

Folder layout:

```bash
root_folder/
├── Style 11_Statue Selfie/
│   ├── Source/
│   ├── Generated_Video/    # {image_name}_{n}.mp4
│   └── Metadata/
```

#### Gemini Omni TTV (`config/batch_gemini_omni_ttv_config.yaml`)

Text-to-video on the `/gemini_omni_async_submit` endpoint (same `google_veo`
testbed) — no source images needed. Runs in **Async** mode (the Gradio UI
default); the `predict()` call still blocks until the video is ready, so a
single call returns the finished video. Switch `mode` to `Sync（等待結果）` if
preferred.

```yaml
testbed: '{testbed}/google_veo/'
generation_count: 1

output_folder: Media Files/Gemini Omni TTV/0624 21 Styles

default_settings:
  mode: Async（背景輪詢）
  parent_id_field: previous_interaction_id

tasks:
  - style_name: Dog_Run_To_Owner
    prompt: |
      A dog is happily running toward its owner with excitement
```

**Defaults:** Async mode, prompt-only (the endpoint's optional video and up to 5
reference images are left empty). Videos save to
`{output_folder}/Generated_Video/{style}-{n}_generated.mp4`.

---

### Image generation (Nano Banana, OpenAI Image, Seedream Image, GenVideo)

#### Nano Banana (`config/batch_nano_banana_config.yaml`)

Two modes: **Random Source Selection** (pick N random images from Source folder per call) and **Multi-Image** (Source + Additional folder pairing).

```yaml
testbed: '{testbed}/image_generation/'

output:
  group_tasks_by: 2

tasks:
  # Random Source Selection (recommended)
  - folder: /path/to/TaskName1
    model: gemini-3-pro-image-preview
    resolution: "2K"
    aspect_ratio: "3:4"
    prompt: "Your prompt here"
    use_random_source_selection: true
    use_deterministic_random: true
    random_seed: 42
    min_images: 1
    max_images: 4
    num_iterations: 50
    generations_per_source: 1
    use_reference_images: false

  # Multi-Image (Source + Additional folder)
  - folder: /path/to/TaskName2
    model: gemini-2.5-flash-image
    prompt: "Generate variations"
    use_multi_image: true
    multi_image_config:
      mode: sequential   # or 'random_pairing'
      folders: ["/path/to/Additional/"]
```

**Per-task fields:** `model`, `resolution` (`1K` / `2K`), `aspect_ratio` (`1:1` / `2:3` / `3:2` / `3:4` / `4:3` / `4:5` / `5:4` / `9:16` / `16:9` / `21:9` — auto-detected from source if omitted).

Model limits:

- `gemini-2.5-flash-image` — max 3 images
- `gemini-3-pro-image-preview` — max 14 images
- `gemini-3.1-flash-image-preview` — max 14 images

Random Source Selection:

- `use_random_source_selection` — enable selecting N images per call from `Source/`
- `use_deterministic_random` — same seed ⇒ same selections every run (reproducible)
- `random_seed` — explicit seed (auto-generated from folder path if omitted)
- `min_images` / `max_images` — range per call
- `num_iterations` — how many calls (defaults to source file count)
- `generations_per_source` — calls per source group (default 1); e.g., 50 iterations × 5 generations = 250 total calls
- Optimal formula: `sources_needed = num_iterations × (min_images + max_images) / 2`

Reference images:

- `use_reference_images: true` — prepend reference images from `<task_folder>/Reference/` to every call
- Reference images **do not** count toward `min_images` / `max_images`
- E.g., with 1 reference and `min_images=1, max_images=4`, the API receives 2 – 5 images per call

Error 429 retry:

Nano Banana retries `429 RESOURCE_EXHAUSTED` errors across runs. The count persists in each file's `_metadata.json` as `error429_retries`; cap is `max_retries_error429` (default `3`) in `api_definitions.json`.

#### OpenAI Image (`config/batch_openai_image_config.yaml`)

Image generation using OpenAI's `gpt-image-N` family — same multi-image / random-source / reference-image features as Nano Banana.

```yaml
testbed: '{testbed}/image_generation/'

output:
  group_tasks_by: 1

tasks:
  - folder: Media Files/OpenAI Image/0520 Sample
    model: gpt-image-2
    quality: auto
    resolution: "1K"
    aspect_ratio: "16:9"
    prompt: |
      Photorealistic broadcast-style portrait...
    use_random_source_selection: false
    use_deterministic_random: true
    random_seed: 42
    min_images: 1
    max_images: 4
    num_iterations: 0
    generations_per_source: 1
    use_reference_images: false
```

Options:

- **Models:** `gpt-image-1`, `gpt-image-2`
- **Quality:** `auto` / `low` / `medium` / `high`
- **Resolution:** `1K` / `2K`
- **Aspect ratio:** `auto`, `1:1`, `2:3`, `3:2`, `3:4`, `4:3`, `4:5`, `5:4`, `9:16`, `16:9`, `21:9`
- Reuses the **Random Source Selection** and **Reference Images** behavior from Nano Banana.

#### Seedream Image (`config/batch_seedream_image_config.yaml`)

Image generation on the `dola-seedream-N` models — same multi-image / random-source / reference-image / text-to-image features as Nano Banana and OpenAI Image, plus Seedream's own output controls.

```yaml
testbed: '{testbed}/image_generation/'

output:
  group_tasks_by: 1

tasks:
  - folder: Media Files/Seedream Image/0902 Sample
    model: dola-seedream-5-0-pro-260628
    resolution: "1K"
    aspect_ratio: "auto"
    output_format: jpeg          # jpeg / png
    background: opaque           # opaque / transparent (pair with png)
    optimize_prompt_mode: standard   # standard / off / aggressive
    layer_decomposition: false
    sequential_enabled: false
    sequential_max_images: 1
    prompt: |
      Photorealistic broadcast-style portrait...
    use_random_source_selection: false
    num_iterations: 0
    generations_per_source: 1
    use_reference_images: false
```

Options:

- **Models:** `dola-seedream-5-0-pro-260628`
- **Resolution:** `1K` / `2K` / `4K`
- **Aspect ratio:** `auto`, `1:1`, `2:3`, `3:2`, `3:4`, `4:3`, `4:5`, `5:4`, `9:16`, `16:9`, `21:9`
- **Output format:** `jpeg` / `png` — use `png` with `background: transparent`
- **Background:** `opaque` / `transparent`
- **Prompt optimization:** `optimize_prompt_mode` — `standard` (default), `off` (benchmark the prompt verbatim), `aggressive`
- **Layer decomposition:** `layer_decomposition: true` returns the generation split into layers instead of one flattened image
- **Sequential images:** `sequential_enabled: true` plus `sequential_max_images: N` lets one call return a set of related images
- Reuses the **Random Source Selection**, **Reference Images** and **text-to-image** behavior from Nano Banana / OpenAI Image.

Defaults (from `api_definitions.json`): model `dola-seedream-5-0-pro-260628`, `1K`, aspect ratio `auto`, `jpeg`, opaque background, `standard` prompt optimization, sequential off; 1 attempt per file with 3 extra retries each for 429 and timeout responses.

#### GenVideo (`config/batch_genvideo_config.yaml`)

```yaml
testbed: '{testbed}/genvideo/'

tasks:
  - folder: /path/to/TaskName1
    img_prompt: "Generate a gashapon capsule"
    model: gpt-image-1
    quality: low
```

**Models:** `gpt-image-1`, `gemini-2.5-flash-image-preview` | **Quality:** `low` / `medium` / `high`.

---

### Pipelines (I2I2V)

An image-to-image-to-video pipeline that chains an image-generation step with a video-generation step.

#### I2I2V (`config/batch_i2i2v_config.yaml`)

Generic two-step pipeline: **image generation** (Nano Banana **or** OpenAI Image) **→ video generation** (Kling **or** Wan V3). Each task picks its image service with `image_service` and its video service with `video_service`.

```yaml
testbed: '{testbed}/image_generation/'

output:
  group_tasks_by: 2

tasks:
  - style_name: 滑草V10
    folder: Media Files/I2I2V/0522 滑草V10
    # ---- Image generation step ----
    image_service: nano_banana             # 'nano_banana' or 'openai_image'
    image_model: gemini-3.1-flash-image-preview
    image_quality: auto                    # openai_image only: auto / low / medium / high
    image_resolution: '1K'
    image_aspect_ratio: '9:16'
    image_prompt: |
      ...
    # ---- Video generation step ----
    video_service: kling                   # 'kling' (default) or 'wan_v3'
    video_model: v3
    video_mode: pro
    video_duration: 5
    video_ratio: '9:16'
    video_prompt: |
      ...
    video_negative_prompt: ''
```

Image-step models:

- `nano_banana`: `gemini-3.1-flash-image-preview`, `gemini-3-pro-image-preview`, `gemini-2.5-flash-image`
- `openai_image`: `gpt-image-1`, `gpt-image-1-mini`, `gpt-image-1.5`, `gpt-image-2`, `gpt-image-2.5-flare`, `gpt-image-2.5-sunburst`

**Video step — two services.** The generated frame is the input either way, but the
parameters differ; a field belonging to the other service is ignored, so check
`video_service` first when a setting seems to have no effect.

| | `kling` (default) | `wan_v3` |
| --- | --- | --- |
| Route | Kling testbed `/Image2Video` | video_effect testbed `/wan_v3` (frame sent as `first_frame`) |
| Models | `v1.6`, `v1.5`, `v2.0-master`, `v2.1`, `v2.1-master`, `v2.5-turbo`, `v2.6`, `v3` | n/a — the route is the model |
| Service-only fields | `video_model`, `video_mode`, `video_negative_prompt`, `video_sound_enabled` | `video_ratio`, `video_audio_out`, `video_duration_auto`, `video_thinking` |
| Shared fields | `video_prompt`, `video_duration`, `video_resolution` | same |
| Negative prompt | supported | **not supported** — one set on a `wan_v3` task is logged and dropped, never folded into the positive prompt |

A `wan_v3` video step looks like this:

```yaml
    video_service: wan_v3
    video_resolution: '720P'               # 480P / 720P / 1080P
    video_ratio: '1:1'                     # or 'adaptive' to follow the frame
    video_duration: 10
    video_audio_out: true
    video_prompt: |
      ...
```

Folder layout:

```bash
{folder}/
├── Source/              # input reference images
├── Generated_Frames/    # intermediate generated images (reused on resume)
├── Generated_Video/     # final mp4s
└── Metadata/
```

---

### Other (Wan 2.2, DreamActor)

#### Wan 2.2 (`config/batch_wan_config.yaml`)

```yaml
testbed: http://210.244.31.18:7007/

tasks:
  - folder: Media Files/Wan 2.2/Test
    prompt: "The person is dancing"
    animation_mode: move   # or 'mix'
```

**Cross-matching:** all videos × all images (e.g., 5 videos × 4 images = 20 outputs). Requires `Source Image/` and `Source Video/` folders.

#### Wan V3 (four platforms, one endpoint)

The `/wan_v3` route on the `video_effect` testbed takes a prompt plus a reference-image gallery (max 10), a reference-video gallery, reference audio, first/last frame images, a document, and a web page URL. Five platforms drive that one route, each filling a different subset of the inputs and leaving the rest empty:

| Platform | Config | Inputs sent |
| --- | --- | --- |
| `wan_v3_ttv` | `config/batch_wan_v3_ttv_config.yaml` | prompt only |
| `wan_v3_i2v` | `config/batch_wan_v3_i2v_config.yaml` | prompt + source image as `first_frame` |
| `wan_v3_v2v` | `config/batch_wan_v3_v2v_config.yaml` | prompt + source video in the `videos` gallery |
| `wan_v3_endframe` | `config/batch_wan_v3_endframe_config.yaml` | prompt + `first_frame` (A) + `last_frame` (B) |
| `wan_v3_reference` | `config/batch_wan_v3_reference_config.yaml` | prompt + source and reference images in the `images` gallery |

All five share the same `default_settings` block, and every key in it can be overridden per task:

```yaml
testbed: '{testbed}/video_effect/'

default_settings:
  resolution: 1080P      # 480P / 720P / 1080P
  ratio: adaptive        # 16:9 / 9:16 / 1:1 / 4:3 / 3:4 / adaptive
  duration: 5            # seconds; ignored when duration_auto is true
  duration_auto: false
  audio_out: true
  thinking: false
```

**Wan V3 TTV** — prompt-only; all generations share one root `output_folder`.

```yaml
output_folder: Media Files/Wan V3 TTV/0806 21 Styles
generation_count: 1

tasks:
  - style_name: Dog_Run_To_Owner
    prompt: |
      A dog is happily running toward its owner with excitement
    ratio: "16:9"
```

**Wan V3 I2V** — one folder per style, each with a `Source/` subfolder.

```yaml
root_folder: Media Files/Wan V3 I2V
generation_count: 1   # videos per source image

tasks:
  - style_name: Dog_Run_To_Owner
    folder: Media Files/Wan V3 I2V/0806 21 Styles/Dog_Run_To_Owner
    prompt: |
      A dog is happily running toward its owner with excitement
    ratio: adaptive
```

**Wan V3 V2V** — one folder per style, each with a `Source/` subfolder holding videos. Each source video is sent on its own call as the single entry of the reference-video gallery (the component holds up to 5), so one video in means one video out.

```yaml
root_folder: Media Files/Wan V3 V2V
generation_count: 1   # videos per source video

tasks:
  - style_name: Pumpkin_Head_Transform
    folder: Media Files/Wan V3 V2V/0921 2 Styles/Pumpkin_Head_Transform
    prompt: |
      PRESERVE FROM THE SOURCE VIDEO: keep the original motion, timing and pacing.
    resolution: 720P
    ratio: "1:1"
    duration: 5
    audio_out: true
```

Defaults: `resolution 720P`, `ratio adaptive`, `duration 5`, `duration_auto false`, `audio_out true`, `thinking false`.

**The source video must be 15 seconds or shorter.** The backend rejects a longer
one with `InvalidParameter - … duration should be at most 15s`, and only after the
whole file has uploaded — so the handler validates duration locally and skips
over-long sources before the call. Trim footage to ≤ 15 s to include it in a run.
This cap is on the *input*; the `duration` setting is the output length and is
independent of it.

**Wan V3 Endframe** — A/B image pairs in `Source/`, same pairing modes as Kling Endframe.

```yaml
generation_count: 1

tasks:
  - folder: Media Files/Wan V3 Endframe/0806 1 Style/Iron Raptor
    prompt: |
      The bird ignites, its feathers reforged into gleaming metal plating.
    pairing_mode: ab_naming   # or 'sequential'
    ratio: adaptive
```

**Wan V3 Reference** — `base_folder/<effect>/{Source,Reference}`; the source image plus up to 9 references go into the gallery together, addressable in the prompt as `image1`, `image2`, ….

```yaml
base_folder: Media Files/Wan V3 Reference/0806 1 Style

tasks:
  - effect: New Year - Japan Style
    prompt: |
      The woman from image1 wears the kimono from image2, framed from the waist up.
    ratio: adaptive
```

**Defaults:** 1080P, adaptive ratio, 5 s, auto-duration off, audio on, thinking off. Outputs are `{style}-{n}_generated.mp4` (TTV), `{source_image}_{n}.mp4` (I2V), `{name}_A_generated.mp4` (Endframe), and `{source}_{Effect}.mp4` (Reference).

#### YCE Reference (`config/batch_yce_reference_config.yaml`)

PerfectCorp YCE testbed, Reference to Video tab (`{testbed}/yce/`, `/gen_ref_v2`). Same `base_folder/<effect>/{Source,Reference}` layout and per-source pairing as Wan V3 Reference. The source is sent as `@Image 1` and its references as `@Image 2`, `@Image 3`, … (Seedance 2.5: 30 images per request; 2.0 series: 9). Reference video/audio slots are left empty.

```yaml
base_folder: Media Files/YCE Reference/1111 1 Style
testbed: '{testbed}/yce/'

default_settings:
  model: dreamina-seedance-2-5-260628
  resolution: 720p
  generate_audio: false
  ratio: adaptive
  duration: 5
  seed: -1
  duration_auto: false
  output_format: mp4
  omni_task_type: auto

tasks:
  - effect: Product Showcase
    prompt: |
      The product from @Image 1, shown from the angles in @Image 2 and @Image 3, slowly rotates on a white studio table.
```

**Defaults:** Seedance 2.5, 720p, adaptive ratio, 5 s, audio off, mp4, omni task type auto; any key can be overridden per task. API errors (including moderation blocks) are recorded in the metadata `error` field. Output: `{source}_{Effect}.mp4`.

#### DreamActor (`config/batch_dreamactor_config.yaml`)

Same `Source Image/` + `Source Video/` cross-match pattern as Wan 2.2; targets face reenactment.

```yaml
testbed: '{testbed}/video_effect/'

tasks:
  - folder: Media Files/DreamActor/Style1
    use_base64: true
    cut_switch: true
```

**Options:** `use_base64`, `cut_switch`, `video_url_direct`.

#### Motion Swap (`config/batch_motion_swap_config.yaml`)

Same `Source Image/` + `Source Video/` cross-match pattern as DreamActor; transfers the motion of each reference video onto each subject image. Takes no extra API parameters.

```yaml
testbed: '{testbed}/video_effect/'

tasks:
  - folder: Media Files/Motion Swap/0529 9 Style
    use_comparison_template: false
```

**Options:** none beyond the standard task fields (`folder`, `design_link`, `source_video_link`, `reference_folder`, `use_comparison_template`).

#### HappyHorse Video Edit (`config/batch_happyhorse_vedit_config.yaml`)

Edits a source video guided by a prompt and up to 5 optional reference images. Each task folder holds source videos in `Source/` and (optionally) reference images in `Reference/`. Reference behavior mirrors Nano Banana: by default all references are appended after the source video (sent as `i1..i5`), or set `reference_cross_match: true` to pair each source video with each reference image individually.

```yaml
testbed: '{testbed}/video_effect/'

default_settings:
  model: happyhorse-1.0-video-edit
  resolution: "720P"        # "1080P" | "720P"
  audio_setting: origin     # "auto" | "origin"
  seed: -1                  # -1 for random

tasks:
  - folder: Media Files/HappyHorse Video Edit/0602 Video Edit
    prompt: |
      Describe the edit to apply to the source video here.
    use_reference_images: false   # send Reference/ images as i1..i5
    reference_cross_match: false  # true → each video × each reference individually
```

Defaults: `happyhorse-1.0-video-edit` model, `720P`, `origin` audio, random seed; one generation per source video (references appended) unless `reference_cross_match` is enabled.

**Options:** `model`, `resolution`, `audio_setting`, `seed`, `use_reference_images`, `reference_cross_match` (all overridable per task).

---

## 📊 Report Generation

PowerPoint reports are generated automatically with title slides, side-by-side comparisons, per-slide metadata boxes, and hyperlinks.

- **Templates:** `Scripts/templates/` holds four templates, named for the two properties that vary — media layout (`standard` = 2-media, `comparison` = 3-media) and Executive Summary table (`5col` = `Pass符合prompt`/`Pass不合prompt`, `4col` = single `Pass`). Each API's default lives in `api_definitions.json` (`report.template_path`, 5col when absent); a config's `template_path` / `comparison_template_path` overrides it.
- **Output:** `Report/[MMDD] API Name Task Name.pptx` — the repo's `Report/` folder unless `$REPORT_DIR` or a config's `output.directory` says otherwise

Run `python core/runall.py <platform> report` to regenerate the report from existing media (no re-processing).

### Cross-API Comparison Reports

Compare the same source against multiple APIs in a single report. Add a `comparison_folders` list to any config (e.g. `batch_motion_swap_config.yaml`). The primary folder (`tasks[0].folder`, or the root-level `output_folder` for text-to-video configs) plus each listed folder become **labeled columns** sharing the same source media, so you can see each API's result side-by-side.

```yaml
comparison:
  enabled: true              # false → skip comparison, run the normal report
  primary_label: ''          # optional label for the primary folder's column
comparison_folders:
  - folder: Media Files/DreamActor/0529 9 Style
    label: ''                # optional; defaults to the folder's api_name
  - folder: Media Files/Wan 2.2/0529 9 Style
```

Then run `python core/runall.py motion_swap report` — comparison mode runs when `comparison_folders` is present **and** `comparison.enabled` is not `false` (the flag is optional and defaults to enabled), writing `Report/[MMDD] Comparison A vs B vs C.pptx`. Set `comparison.enabled: false` to keep the folder list in the config but fall back to the normal single-API report.

Rules:

- **Same family only.** Folders must be the same structural kind — image+video (`motion_swap`, `dreamactor`, `wan`, `kling_motion`) compare together; image-to-video (`kling`, `vidu_i2v`, `veo_itv`, `seedance_i2v`) compare together; text-to-video (`veo`, `kling_ttv`, `pixverse_ttv`, `seedance_ttv`, `gemini_omni_ttv`) compare together. Mixing families (e.g. image+video with text-to-video) **stops the run with an error**.
- **Auto-labeled.** Each column's label is read from that folder's metadata `api_name`; override per folder with `label`.
- **Matching.** Entries are matched across folders by their shared source — image+video matches on `(source_image, source_video)`; image-to-video matches on `source_image`; text-to-video matches on `style_name`. A folder missing a given combination shows a "Missing / failed" box for that cell.
- **Auto-fit columns.** Every folder (primary + each `comparison_folders` entry) becomes one labeled column. The grid sizes itself to the number of columns — 1 row for ≤3 columns, 2 rows above that — so adding more folders just adds more columns automatically.
- **Text-to-video layout.** For text-to-video comparisons the prompt is parked off-slide (kept in the file but outside the viewable area) so the generated videos fill the full slide width.
- **Reviewer boxes.** The "Rank / comments:" box under each video is a PowerPoint placeholder — single-click to type, and the greyed prompt text disappears as you type (no double-click needed).
- Currently supported families for rendering: **image+video**, **image-to-video**, and **text-to-video**.

### Model A/B comparison

Run the same prompts and the same source images on two model versions and review them side by side. The pair `config/batch_kling_v3ab_baseline_config.yaml` (control) and `config/batch_kling_v3ab_config.yaml` (test) is a worked example — 10 prompts on their current model version vs. Kling v3.

1. **Two folder trees, identical sources.** Each prompt gets a task folder per side, e.g. `Media Files/Kling 2.1/0827 Example_109_Soft-Flick` and `Media Files/Kling 3.0/0827 Example_109_Soft-Flick`. Drop the source images into the test side, then mirror them:

   ```bash
   for d in "Media Files/Kling 3.0/0827 Example_"*; do
     n=$(basename "$d")
     base="Media Files/Kling 2.1/$n"; [ -d "$base" ] || base="Media Files/Kling 1.6/$n"
     rsync -a --delete "$d/Source/" "$base/Source/"
   done
   ```

   The report matches the two sides by source-image filename, so the images must be the same files.

2. **Hold everything else constant.** `mode`, `duration`, `resolution` and the prompt/negative-prompt text must be identical in both configs — the model version is the only variable.

3. **Run the control side, process only.** Per-task `model_version` lets one run cover a mixed baseline (e.g. 7 prompts on `v2.1`, 3 on `v1.6`):

   ```bash
   python core/runall.py kling process --config config/batch_kling_v3ab_baseline_config.yaml
   ```

4. **Run the test side with its report.** Each test task sets `use_comparison_template: true` and points `reference_folder` at its control folder, so the deck uses the 3-media comparison template — source image plus both videos on one slide:

   ```bash
   python core/runall.py kling auto --config config/batch_kling_v3ab_config.yaml
   ```

On each comparison slide the columns are **Source | Video 1 = test output | Video 2 = control output** (Kling's comparison layout renders the generated result before the reference), the metadata box under the source describes the test run — including the `Model:` line — and each video gets its own "Rank / comments" box.

`group_tasks_by` decides how the deck is split — `10` puts all ten comparisons in one file, `4` or `5` produces a set of smaller decks. The 5col template's Executive Summary (`Pass符合prompt` / `Pass不合prompt`) and the per-slide "Rank / comments" boxes are filled in by the reviewer.

Re-running only the test side later (`report` action) rebuilds the deck from existing media without regenerating anything.

## 🖥️ Desktop GUI

A graphical desktop app provides the same functionality without using the command line.

```bash
cd Scripts
python gui_app.py
```

Or run the packaged executable — see [build_executable.md](build_executable.md).

### GUI controls

| Control | Description |
| --- | --- |
| **Platform** | Select which AI API to use |
| **Action** | Process + Report (Auto) / Process Only / Report Only |
| **Configuration File** | The YAML file with settings; click **Use Default** to auto-select the standard one for the chosen platform |
| **Task Folder** | (Optional) override the folder path in the config for this run |
| **Run in Parallel** | When running "All Platforms", process multiple APIs simultaneously |
| **Verbose Logging** | Show debug messages in the log console |

### Advanced Options

Click **▶ Advanced Options** to expand the override section. You can temporarily change config values **without editing the YAML file on disk**.

Format:

```text
key = value
key: value
tasks.0.prompt = Override the first task's prompt
```

### Important notes

- Runtime overrides are temporary — they apply to the current run only.
- FFmpeg must be installed locally for video processing.
- Reports are saved to the `Report/` folder with date-prefixed filenames.
- For the bundled `.app`, the working directory defaults to your home folder; use absolute paths or the folder picker.

## 📦 Building the Desktop App

```bash
cd Scripts
pip install pyinstaller
pyinstaller --name "AI Video Suite" --onedir --windowed \
    --add-data "config:config" --add-data "templates:templates" \
    --add-data "core:core" --add-data "handlers:handlers" \
    --hidden-import ruamel.yaml --collect-data gradio_client gui_app.py
```

The app bundle is created at `Scripts/dist/AI Video Suite.app` (macOS) or `Scripts/dist/AI Video Suite.exe` (Windows).

For detailed instructions including troubleshooting, distribution, and platform-specific options, see [build_executable.md](build_executable.md).

## 🔧 Architecture

The framework uses an auto-discovery handler system.

- **`HandlerRegistry`** — auto-discovers and registers API handlers by scanning `handlers/*_handler.py`
- **`BaseAPIHandler`** — common processing logic (validation, metadata, retries, connection backoff, 429/timeout handling)
- **`UnifiedAPIProcessor`** — image conversion, video extraction, optimal ratio matching, file downloads
  - **Sleep prevention** — on macOS uses native `caffeinate -di` subprocess tracked by PID; on other platforms uses `wakepy`. Cleanup is guaranteed via `finally`, `atexit`, and `SIGINT` / `SIGTERM` handlers so orphaned processes can't block sleep. Multiple concurrent script instances are safe.
- **`UnifiedReportGenerator`** — PowerPoint generation with parallel metadata loading

- **`api_definitions.json`** — one entry per API and the single place an API is registered: endpoint, params and validation, plus `display_name`, `aliases` (runall short names), `description` (runall help) and `traits`. `runall.py` builds its platform and config maps from it, and the report generator its display names. Shared code checks `traits` (`self._is('image_output')`, ...) instead of lists of API names; the `_traits` block at the top of the file explains each one.

One handler per API lives in `handlers/`; `python core/runall.py` (no arguments) lists every platform with its aliases.

All APIs use deterministic file sorting for reproducible results.

## 📁 Project Structure

```bash
GAI/
└── Scripts/
    ├── config/                              # YAML configs (one per API)
    │   ├── batch_kling_config.yaml
    │   ├── batch_kling_effects_config.yaml
    │   ├── batch_kling_endframe_config.yaml
    │   ├── batch_kling_ttv_config.yaml
    │   ├── batch_kling_motion_config.yaml
    │   ├── batch_kling_omni_config.yaml
    │   ├── batch_pixverse_i2v_config.yaml
    │   ├── batch_pixverse_effect_config.yaml
    │   ├── batch_pixverse_ttv_config.yaml
    │   ├── batch_vidu_effects_config.yaml
    │   ├── batch_vidu_reference_config.yaml
    │   ├── batch_vidu_i2v_config.yaml
    │   ├── batch_seedance_ttv_config.yaml
    │   ├── batch_seedance_i2v_config.yaml
    │   ├── batch_veo_config.yaml
    │   ├── batch_veo_itv_config.yaml
    │   ├── batch_nano_banana_config.yaml
    │   ├── batch_openai_image_config.yaml
    │   ├── batch_seedream_image_config.yaml
    │   ├── batch_genvideo_config.yaml
    │   ├── batch_wan_config.yaml
    │   ├── batch_dreamactor_config.yaml
    │   └── batch_i2i2v_config.yaml
    ├── core/
    │   ├── api_definitions.json            # API specifications (endpoints, params, defaults)
    │   ├── runall.py                       # Main CLI entry point
    │   ├── unified_api_processor.py        # Processing engine
    │   └── unified_report_generator.py     # Report generation engine
    ├── handlers/                            # One handler per API (auto-discovered)
    │   ├── base_handler.py
    │   ├── handler_registry.py
    │   ├── kling_handler.py
    │   ├── kling_effects_handler.py
    │   ├── kling_endframe_handler.py
    │   ├── kling_ttv_handler.py
    │   ├── kling_motion_handler.py
    │   ├── pixverse_i2v_handler.py
    │   ├── pixverse_effect_handler.py
    │   ├── pixverse_ttv_handler.py
    │   ├── vidu_effects_handler.py
    │   ├── vidu_reference_handler.py
    │   ├── vidu_i2v_handler.py
    │   ├── seedance_ttv_handler.py
    │   ├── seedance_i2v_handler.py
    │   ├── veo_handler.py
    │   ├── veo_itv_handler.py
    │   ├── nano_banana_handler.py
    │   ├── openai_image_handler.py
    │   ├── seedream_image_handler.py
    │   ├── genvideo_handler.py
    │   ├── wan_handler.py
    │   ├── dreamactor_handler.py
    │   └── i2i2v_handler.py
    ├── templates/                           # PowerPoint templates
    │   ├── I2V standard 5col.pptx           # 2-media layout, split Pass columns
    │   ├── I2V standard 4col.pptx           # 2-media layout, single Pass column
    │   ├── I2V comparison 5col.pptx         # 3-media layout, split Pass columns
    │   └── I2V comparison 4col.pptx         # 3-media layout, single Pass column
    ├── gui_app.py                           # Tk-based GUI
    └── requirements.txt
```

---

> **Tip:** Download videos with: `yt-dlp -f "bv*[vcodec~='^(h264|avc)']+ba[acodec~='^(mp?4a|aac)']" "URL" -o "%(title)s.%(ext)s"`
