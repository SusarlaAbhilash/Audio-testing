# AUDIO FUSION — Complete Project Specification

This document describes **everything** AUDIO FUSION does and how, precisely enough that a developer or an
AI coding assistant can rebuild the whole project from it: purpose, architecture, every module, every
algorithm with its exact parameters, all file formats, the HTTP API, the web UI, tests and deployment.

If something in the code and this document ever disagree, the code is the source of truth and this
document should be updated.

---

## Contents

1. [Purpose and core idea](#1-purpose-and-core-idea)
2. [Features at a glance](#2-features-at-a-glance)
3. [Technology stack](#3-technology-stack)
4. [Repository layout](#4-repository-layout)
5. [Installing and running](#5-installing-and-running)
6. [Architecture and data flow](#6-architecture-and-data-flow)
7. [Conventions shared by every module](#7-conventions-shared-by-every-module)
8. [Engine modules in detail](#8-engine-modules-in-detail)
9. [The pipeline (job runner)](#9-the-pipeline-job-runner)
10. [Files a job writes](#10-files-a-job-writes)
11. [Job specification (JSON)](#11-job-specification-json)
12. [Command-line interface](#12-command-line-interface)
13. [HTTP API](#13-http-api)
14. [Web UI](#14-web-ui)
15. [Tests and the synthetic test film](#15-tests-and-the-synthetic-test-film)
16. [Deployment (Docker, CI)](#16-deployment-docker-ci)
17. [Known limits and roadmap](#17-known-limits-and-roadmap)
18. [Rebuilding this project from scratch](#18-rebuilding-this-project-from-scratch)

---

## 1. Purpose and core idea

AUDIO FUSION rebuilds a film's soundtrack from several **language versions of the same film**
(for example Hindi, Tamil and English releases). The output keeps:

- the **dialogue** of the language the user chooses, and
- the best available **music, effects and ambience** ("M&E") and **speaker placement**, taken from the
  other versions.

Typical case: the Hindi track is a 192 kbps 5.1 E-AC-3 stream (dull, lossy), while the Tamil release has a
lossless 7.1 TrueHD track. AUDIO FUSION outputs a lossless 7.1 track with Hindi dialogue and the Tamil
version's sound and placement, and can add it to the Hindi MKV without re-encoding the video.

**Core idea.** Every dubbed version of a film is built on the same M&E recording; only the dialogue differs.
After the versions are aligned to within a sample:

```
x_k(t) = g_k · ME(t) + D_k(t) + n_k(t)
```

`x_k` is version k, `g_k` a per-channel gain, `ME` the shared music-and-effects, `D_k` that language's
dialogue and `n_k` codec error. In any time-frequency bin where two versions agree in **both magnitude and
phase**, neither carries dialogue there, so the shared sound is known exactly. Channels that are identical
across versions (usually L, R, surrounds, LFE: dialogue lives mostly in the centre) are copied untouched
from the best source. Nothing is generated: every output sample comes from real source audio, masked or
mixed. The only exception is the **optional** AI dialogue restoration, which is off by default.

Intended for personal use with files the user owns. The app never decrypts discs or removes DRM.

---

## 2. Features at a glance

| Area | What it does |
| --- | --- |
| Sync | Detects speed differences (PAL 25 vs 23.976 fps, 24 vs 23.976, 25 vs 24), start delays, and cut or inserted scenes; aligns to a fraction of a sample. Tells classic PAL (pitch raised) from pitch-corrected PAL (pitch kept) and undoes each the right way: resampling or time-stretching. |
| Source scoring | Scores each track 0–100 from codec, bitrate and measured high-frequency content. |
| Cross-mix Dolby ⇄ DTS | Tracks are numbered (#1, #2, …) with a Dolby / DTS badge. Dialogue from one track, music and effects from another (`me_source`), in any Dolby/DTS combination. Output codec `match` (default) follows the main track (`follow_input`, default the dialogue track): TrueHD → TrueHD (lossless, ≤ 5.1), E-AC-3/AC-3 → the same at ≥ 640 kbps (≤ 5.1), DTS-HD MA → lossless FLAC (DTS-HD MA itself needs a licensed encoder), other DTS → FLAC; above 5.1 Dolby falls back to FLAC. |
| DTS | Reads every DTS kind as a source: DTS (core), DTS-ES (6.1, decoded to 7.1), DTS 96/24, DTS-HD HRA, DTS-HD Master Audio (lossless), DTS Express, and DTS:X / DTS:X IMAX (detected and shown; their channel bed is used — object/height data needs a licensed decoder). DTS output is not offered: FFmpeg's free DTS encoder damages the LFE channel (see §8.11); results are FLAC/PCM, or 7.1.4 stems for a licensed DTS:X (or Atmos) encoder. |
| Best-source rebuild | M&E from the highest-scored track; target dialogue extracted from the target track — from the centre and from every other channel it is panned into (left, right, surrounds, heights), and put back into the same channels. |
| Reference-guided upmix | Uses the per-bin channel energy shares of a source that already has the output layout (e.g. 7.1) to place the better-sounding source's audio. Generic upmix only if no such source exists. |
| Optional neural centre clean-up | Checkbox, off by default. A vocal-separation model (MDX-Net Voc FT or BS-RoFormer via `audio-separator`) is consulted only in blocks where the versions' centre channels disagree, and only as a bound on the cross-version estimate, never as a replacement. |
| Optional AI dialogue restoration | Checkbox, off by default. Restores high frequencies lost by low-bitrate codecs, only above the detected cut-off, with a strength blend, voice-safety check and a 60 s A/B preview mode. Backends: built-in DSP, AudioSR, Resemble Enhance. |
| Mix | Centre dialogue into the centre, dialogue found in other channels (`dialogue_sides.wav`) into the same channels, loudness matched to the original target track, peak kept below −1 dBFS. |
| Outputs | FLAC (≤ 8 ch, default), 24-bit PCM WAV/RF64, E-AC-3 or AC-3 (≤ 5.1), or 7.1.4 as 12 mono stems for licensed Atmos encoders. Stems: M&E bed, dialogue, and "dialogue other channels" when the target had dialogue outside the centre. JSON report. |
| MKV integration | Adds the new track (default flag on) to a **new** copy of the dialogue film; video and subtitles copied untouched; the original audio tracks only if `keep_original_audio` is on (off by default). |
| Media tools | Inspect files, extract tracks bit-exact, combine tracks from several files into a new MKV, per-track delay (negative allowed), drift correction, in-place flag edits. |
| Quality checks | Channels present, clipping, sync held, loudness, genuine-source coverage. |
| Source tracking | Per block and per output channel: which source supplied the sound and placement. Timeline in the UI with A/B listening. |
| Media tools: sync helpers | "Auto-sync delay" measures the delay of an audio track against a reference track (first 10 minutes); "Preview 10 s" renders a small MP4 of the video with the chosen audio and delay, played in the browser before creating the MKV. |
| AI dubbing to Telugu | English or Hindi dialogue → Telugu, offline. Dialogue is separated from music and effects per channel; lines are transcribed, numbered with their times, grouped by speaker, translated (several candidates, the best-fitting one chosen), voiced in each actor's own voice, fitted to the original start and end, matched in tone and level, and placed back in the same channels. Review mode stops for editing; edits re-voice only changed lines. Outputs: Telugu track, M&E and Telugu-dialogue stems, Telugu SRT, MKV. |
| Execution | One engine for laptop (CPU) and server (Docker, CPU or NVIDIA GPU). Jobs are queued, resumable and cancellable. Server mode has upload and download buttons. **Hybrid mode:** the laptop runs the job and sends only the mono dialogue stem (FLAC) to the server for AI restoration. |

---

## 3. Technology stack

| Layer | Choice |
| --- | --- |
| Language (engine and API) | Python ≥ 3.11 (developed on 3.12/3.13) |
| Signal processing | NumPy, SciPy (`signal.stft/istft`, `resample_poly`, Butterworth `sosfiltfilt`, `ndimage.uniform_filter`), soxr (resampling), pyloudnorm (ITU-R BS.1770) |
| Audio files | soundfile (libsndfile); intermediates are 32-bit float **RF64 WAV** |
| External programs | FFmpeg + ffprobe (decode, encode, stream copy), MKVToolNix: mkvmerge, mkvextract, mkvpropedit |
| Models / validation | pydantic v2 |
| API | FastAPI + uvicorn, server-sent events for progress |
| System info | psutil; PyTorch only if installed (GPU detection, AI restoration) |
| Web UI | React 18 + TypeScript, Vite 5, Tailwind CSS 3, react-router-dom 6 |
| Tests / lint | pytest, ruff (rules E, F, W, I, B, UP; ignore E501, B008), mypy |
| Packaging | setuptools (`pyproject.toml`), entry point `fusion = fusion_engine.cli:main` |

Python dependencies are listed in `requirements.txt` (runtime + the app itself), `requirements-dev.txt`
and `requirements-restore.txt` (optional AI backends: `audiosr==0.0.7`, `resemble-enhance`).

---

## 4. Repository layout

```
.
├── PROJECT_SPEC.md              this document
├── README.md                    user guide
├── pyproject.toml               package metadata, deps, ruff/mypy/pytest config
├── requirements.txt             pip install -r requirements.txt  (deps + the app)
├── requirements-dev.txt         + pytest, ruff, mypy, httpx
├── requirements-restore.txt     + optional AI restoration models
├── requirements-separate.txt    + optional neural centre clean-up (audio-separator, CPU torch)
├── requirements-dub.txt         + optional AI dubbing (faster-whisper, IndicTrans2, f5-tts, speechbrain)
├── engine/fusion_engine/        the audio engine (no UI code)
│   ├── __init__.py              __version__ = "0.1.0"
│   ├── tools.py                 find/run FFmpeg & MKVToolNix safely
│   ├── layouts.py               channel layouts and names
│   ├── jobspec.py               JobSpec (pydantic)
│   ├── hw.py                    hardware probe, performance profiles
│   ├── audio/io.py              decode to RF64, chunked reader/writer
│   ├── analyze.py               source quality score
│   ├── sync.py                  speed, offsets, edit map
│   ├── rebuild.py               best-source rebuild + upmix
│   ├── restore/__init__.py      public API of the restoration module
│   ├── restore/core.py          optional AI dialogue restoration
│   ├── separate/__init__.py     public API of the separation module
│   ├── separate/core.py         optional neural vocal separation (Separator)
│   ├── remote.py                hybrid mode client (upload, restore on server, download)
│   ├── cleanup.py               free disk space after a job; compare clips decoded from the films
│   ├── dub/                     AI dubbing to Telugu (§8.14)
│   │   ├── spec.py              DubSpec (job settings)
│   │   ├── telugu.py            numbers in Telugu words, speech clean-up, akshara count, speaking time
│   │   ├── backends.py          Whisper, IndicTrans2, IndicF5, speaker embeddings (+ MFCC fallback)
│   │   ├── lines.py             Line, cutting at pauses, speaker clustering, translation choice
│   │   ├── audio.py             dialogue/M&E split per channel, fitting, tone match, placement, mix
│   │   └── pipeline.py          DubPipeline: stages, review pause, re-voice changed lines, clean-up
│   ├── mix.py                   final mix + loudness match
│   ├── encode.py                FLAC / PCM / E-AC-3 / AC-3 / 7.1.4 stems
│   ├── qc.py                    quality checks
│   ├── mkvtools/inspect.py      inspect (mkvmerge -J + ffprobe)
│   ├── mkvtools/extract.py      extract tracks bit-exact
│   ├── mkvtools/mux.py          combine into MKV, delays, drift, propedit
│   ├── mkvtools/quicktools.py   auto_sync (delay of a track vs a reference), preview (10 s MP4)
│   ├── pipeline.py              stage runner with checkpoints and events
│   └── cli.py                   `fusion` command
├── api/fusion_api/
│   ├── settings.py              environment-variable settings, path guard
│   ├── jobs.py                  queue + worker, job persistence, events
│   └── app.py                   FastAPI routes, serves the web UI
├── web/                         React + TypeScript UI (Vite, Tailwind)
│   ├── src/api.ts               typed API client
│   ├── src/App.tsx              shell, sidebar, routes
│   ├── src/pages/Dub.tsx        AI dubbing form
│   ├── src/components/DubLines.tsx  numbered lines: listen, edit Telugu, speaker, re-voice
│   ├── src/components/ui.tsx    Icon, Card, PageHeader, Bar, Notice, Segmented, SpeakerMap, FileBrowser, UploadButton
│   └── src/pages/               NewJob, Jobs, JobDetail, MediaTools, System
├── scripts/
│   ├── start-local.ps1          Windows: install missing tools with winget, set up, start
│   ├── start.ps1 / stop.ps1     Windows: start in the background (PID in jobs/server.pid) / stop
│   ├── start.sh / stop.sh       macOS/Linux: the same
│   └── make_test_set.py         synthetic multi-language test film with ground truth
├── tests/                       pytest suite (47 tests; dub_fakes.py: stand-in dubbing models)
├── docker/                      Dockerfile.cpu, Dockerfile.gpu, compose.yaml
├── models/registry.yaml         optional models, sources, licences
├── examples/job.json            example job
└── .github/workflows/ci.yml     CI on Windows, macOS, Linux + web build
```

---

## 5. Installing and running

**Windows (recommended path):**

```powershell
git clone <repo-url>
cd <repo>
powershell -ExecutionPolicy Bypass -File scripts\start-local.ps1
```

The script installs anything missing with winget (`Python.Python.3.12`, `Gyan.FFmpeg`,
`MoritzBunkus.MKVToolNix`, `OpenJS.NodeJS.LTS`), refreshes PATH (and adds `C:\Program Files\MKVToolNix`),
creates `.venv`, runs `pip install -r requirements.txt`, builds the web UI if `web/dist` is missing,
then opens http://127.0.0.1:8765 and runs `fusion serve`. `-SetupOnly` stops after setup.

**Start / stop files.** `Start AUDIO FUSION.bat` and `Stop AUDIO FUSION.bat` (repository root) call
`scripts\start.ps1` / `scripts\stop.ps1` with `-ExecutionPolicy Bypass`; `scripts/start.sh` / `stop.sh` do the
same on macOS/Linux. Start: if `GET /api/v1/health` answers, only open the browser. Otherwise run
`start-local.ps1 -SetupOnly` when `.venv` is missing; `pip install -r requirements.txt` when a `requirements*.txt`
or `pyproject.toml` is newer than `.venv/.audio-fusion-installed`; `npm ci` when `package-lock.json` is newer than
`node_modules`, and `npm run build` when anything in `web/src`, `web/index.html` or `web/package.json` is newer
than `web/dist/index.html`. Then start `fusion serve --port <port>` hidden (stdout → `jobs/server.log`, stderr →
`jobs/server-error.log`), write its PID to `jobs/server.pid`, wait up to 30 s for health, open the browser.
Stop: `GET /api/v1/jobs`; if any job is running or queued, list them and ask (skipped with `-Force` /
`--force`); kill the PID from `jobs/server.pid`, else the process listening on the port, with its child
processes (`taskkill /T /F` on Windows; SIGTERM to children then the server, SIGKILL after 5 s elsewhere).
Interrupted jobs are marked `interrupted` on the next start. `tools.find_tool` also looks in
`%ProgramFiles%\MKVToolNix` on Windows.

Optional extras (each file includes `requirements.txt`):
- `pip install -r requirements-dub.txt` — AI dubbing to Telugu (includes requirements-separate.txt; adds
  faster-whisper, transformers < 5, IndicTransToolkit, sentencepiece, f5-tts, speechbrain). Do not install
  IndicF5's own GitHub package: it pins numpy ≤ 1.26.4, which conflicts with audio-separator (numpy ≥ 2).
- `pip install -r requirements-separate.txt` — neural centre clean-up (`audio-separator[cpu]`, `audioread`,
  `librosa`). The model file (~65 MB for MDX-Net Voc FT) downloads on first use into `FUSION_MODEL_DIR`
  (default `~/.audio-fusion/models`). For an NVIDIA GPU install `audio-separator[gpu]` instead.
- `pip install -r requirements-restore.txt` — AI dialogue restoration models.

**Manual (any OS):**

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cd web && npm install && npm run build && cd ..
fusion serve                                             # http://127.0.0.1:8765, API docs at /api/docs
```

External programs are found in this order: environment variable `FUSION_FFMPEG`, `FUSION_FFPROBE`,
`FUSION_MKVMERGE`, `FUSION_MKVEXTRACT`, `FUSION_MKVPROPEDIT`; then a `bin/` folder in the repository
(override with `FUSION_BIN_DIR`); then PATH.

---

## 6. Architecture and data flow

```
             ┌──────────────── Web UI (React) ────────────────┐
             │ New job · Jobs · Job detail · Media tools · System │
             └──────────────────────┬─────────────────────────┘
                                    │ HTTP /api/v1 (+ SSE)
             ┌──────────────────────▼─────────────────────────┐
             │ FastAPI app  ── JobManager (queue, 1 worker)    │
             └──────────────────────┬─────────────────────────┘
                                    │ Python calls
┌───────────────────────────────────▼────────────────────────────────────────┐
│ fusion_engine.pipeline.Pipeline                                            │
│ inspect → decode → analyze → sync → rebuild → [restore] → mix → encode     │
│        → qc → mux                                                          │
└───────────────────────────────────┬────────────────────────────────────────┘
                                    │ subprocess (argument lists, never shell)
                         FFmpeg / ffprobe / mkvmerge / mkvextract / mkvpropedit
```

The same engine runs locally and on a server. The UI never talks to FFmpeg directly. Only one job runs at a
time (a laptop stays usable); more jobs wait in a queue.

---

## 7. Conventions shared by every module

- **Sample rate:** everything internal is **48 000 Hz** (`SR = 48000` in `audio/io.py`).
- **Sample format:** 32-bit float. Intermediate files are **RF64 WAV** written by libsndfile
  (`format="RF64", subtype="FLOAT"`) or by FFmpeg (`-c:a pcm_f32le -f wav -rf64 auto`).
  Do **not** use FFmpeg-written Wave64 (.w64) float files: libsndfile misreads them as integers.
- **Never load a whole film.** Read and write in blocks (`AudioReader.read(start, n)`). A 2-hour 7.1 film is
  about 11 GB as float32.
- **Channel order = FFmpeg order.** Internal channel names and orders (see `layouts.py`):

  | Layout | Channels (in order) | FFmpeg layout string |
  | --- | --- | --- |
  | 1.0 | C | `mono` |
  | 2.0 | L R | `stereo` |
  | 5.1 | L R C LFE SL SR | `5.1(side)` |
  | 7.1 | L R C LFE BL BR SL SR | `7.1` |
  | 7.1.4 | L R C LFE BL BR SL SR TFL TFR TBL TBR | `7.1.4` |

  A 5.1 source labelled with back surrounds (`5.1` = FL FR FC LFE BL BR) is normalised to SL/SR: in 5.1 the
  surround pair means the same thing either way. FFmpeg names map FL→L, FR→R, FC→C, LFE, SL, SR, BL, BR,
  TFL, TFR, TBL, TBR. Unknown names with a standard channel count fall back to FFmpeg order.
- **External programs** are always called with an argument list (`subprocess`), never a shell string.
  mkvmerge/mkvextract/mkvpropedit return 1 for warnings: exit codes 0 and 1 are success for them; 0 only for
  FFmpeg. Failures raise `ToolError(message, code, stderr)`; missing programs raise code `tool_missing`.
- **Never modify the user's files.** Outputs are always new files. The only in-place edit is the explicit
  `propedit` media tool.
- **Delivered file names** use only letters, digits, spaces and `. _ -`.
- **Progress callbacks:** engine functions take `on_progress(percent[, message])` and optionally
  `cancelled() -> bool`.

---

## 8. Engine modules in detail

### 8.1 `tools.py`

- `TOOLS = ("ffmpeg", "ffprobe", "mkvmerge", "mkvextract", "mkvpropedit")`.
- `find_tool(name)`: env var `FUSION_<NAME>` if it is a file → `<FUSION_BIN_DIR or repo>/bin/<name>[.exe]` →
  `shutil.which(name)`.
- `require_tool(name)` raises `ToolError(code="tool_missing")` with an install hint.
- `run(name, args, check=True, capture=True, on_line=None, timeout=None)`: with `on_line`, stream merged
  stdout/stderr line by line (used for progress). On failure raise `ToolError` with the last 2000 characters
  of output.
- `tool_versions()`: first line of `-version` (FFmpeg) or `--version` (MKVToolNix), or `None` if missing.

### 8.2 `layouts.py`

- `Layout(name, channels: tuple, ffmpeg: str)` with `count`, `index(ch)`, `has(ch)`.
- `LAYOUTS` dict as in §7. `DEFAULT_BY_COUNT = {1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1", 12: "7.1.4"}`.
- `normalise_source_channels(ffmpeg_names) -> (Layout, order)` where `order[i]` is the file column that feeds
  internal channel i.
- `DOWNMIX_STEREO`: per channel (left gain, right gain): L (1,0), R (0,1), C (0.7071, 0.7071), LFE (0,0),
  SL/BL (0.7071, 0), SR/BR (0, 0.7071), TFL/TBL (0.5, 0), TFR/TBR (0, 0.5).

### 8.3 `jobspec.py`

See [§11](#11-job-specification-json). Validation: at least one input; at most one input with
`role = "dialogue"`. `dialogue_input()` returns the input with role `dialogue`, else the first whose
`language` equals `target_language` (case-insensitive), else the first input.

### 8.4 `hw.py` — hardware probe and profiles

`probe()` returns OS, CPU, physical/logical cores, RAM (GB), GPU name and kind (`cuda`, `mps` or none, via
PyTorch if installed; if only `nvidia-smi` exists, report "NVIDIA GPU (driver found, PyTorch CUDA not
installed)"), and free disk of the jobs folder.

`choose_profile(info, requested="auto")`:

| Profile | Chosen when | Block seconds | AI restoration on full film |
| --- | --- | --- | --- |
| `server` | env `FUSION_SERVER=1` | 30 | only if a GPU exists |
| `local_gpu` | a CUDA/MPS GPU is found | 20 | yes |
| `laptop_cpu` | otherwise | 8 if RAM < 12 GB, else 15 | no (preview recommended) |

Threads = physical cores. `report()` adds warnings: RAM < 8 GB; free disk < 100 GB.

### 8.5 `audio/io.py` — decode and block I/O

6.1 sources (DTS-ES: FL FR FC LFE BC SL SR, and "6.1(back)") are decoded through an FFmpeg `pan` filter into
7.1 with the back centre at 0.7071 in both back surrounds (unnamed 7-channel audio is treated as 6.1).
"7.1(wide)" / "7.1(wide-side)" (FLC/FRC, a label some DTS-HD 7.1 tracks carry) use that pair as the
surround pair the layout lacks.

- `decode_track(file, stream_index, out_path, channels, channel_layout, duration_s, on_progress)`:
  ```
  ffmpeg -hide_banner -nostdin -y -i FILE -map 0:STREAM -vn -sn -c:a pcm_f32le -f wav -rf64 auto
         -progress pipe:1 -nostats -af aresample=48000:resampler=soxr OUT
  ```
  If that fails (FFmpeg without soxr), retry with `-ar 48000` instead of the filter. Progress is parsed from
  `out_time_us=`. The track's channel layout string is looked up in `FFMPEG_LAYOUT_CHANNELS` (mono, stereo,
  2.1, 3.0, 4.0, quad, 5.0, 5.0(side), 5.1, 5.1(side), 6.1, 7.1, 7.1(wide), 7.1(wide-side), 7.1.4) to build
  the internal layout and column order. The file is written in its **original** column order; the order is
  stored in a sidecar `OUT.json`.
- `DecodedTrack` (dataclass): `path, layout, order, frames, source_file, stream_index`; `save_meta()` writes
  `path + ".json"`, `load(path)` reads it.
- `AudioReader(track)`: `read(start, n)` returns `(n, channels)` float32 in **internal** order; any part
  outside the file (negative start, past the end) is zeros.
- `AudioWriter(path, channels)`: RF64 float writer. `write_meta_for(path, layout, frames, ...)` writes the
  sidecar for a file produced by the engine (identity order).

### 8.6 `analyze.py` — source score (0–100)

DTS lossy kinds (DTS, DTS-ES, DTS 96/24, DTS-HD HRA) use 192 kbps per full channel as "very good" (1509 kbps
5.1 → 50 points, 768 kbps → 40; AC-3 640 → 50); DTS-HD HRA ×1.1 up to 55 (52 when no bitrate is reported);
DTS Express counts as an efficient codec like E-AC-3; DTS-HD MA is lossless (60).

`measure(reader, probes=24, seconds=4.0)`: take 24 excerpts of 4 s spread evenly; sum the Hann-windowed
power spectrum of the channel mean; count samples with |x| ≥ 0.999 (clipping). From the summed spectrum (dB
relative to its maximum):
- `mid` = mean dB in 1–4 kHz; `high` = mean dB in 12–20 kHz; `hf = high − mid`.
- `bandwidth` = highest frequency above 1 kHz where the spectrum smoothed over 256 bins is above `mid − 30` dB.

`score_source(track, codec, bitrate_kbps, channels)`:
- Codec points: lossless (`TrueHD, FLAC, PCM, DTS-HD MA, MLP, ALAC`) → 60. Unknown bitrate → 30.
  Otherwise `per_ch = bitrate / (channels − 1 if channels ≥ 6 else channels)`,
  `points = clip(per_ch / 128, 0.1, 1) × 50`; for E-AC-3, AAC and Opus multiply by 1.1, capped at 52.
- High-frequency points: `clip((hf + 30) / 25, 0, 1) × 35`.
- Clipping penalty: `min(15, clipped_ratio × 1e5)`.
- `score = clamp(codec_points + hf_points + 5 − penalty, 0, 100)`, rounded to 0.1.
- Returns `SourceScore(score, codec_points, bandwidth_hz, high_band_db, clipping_ratio, note)`.

### 8.7 `sync.py` — align every donor to the target timeline

Constants: `ENV_RATE = 100` envelope frames per second; `LOW_SR = 8000`.
`SPEED_CANDIDATES` (ratio applied to the source to match the target):

| Name | Ratio |
| --- | --- |
| same | 1.0 |
| pal_to_film | 25 / (24000/1001) ≈ 1.04271 |
| film_to_pal | (24000/1001) / 25 |
| 24_to_23976 | 24 / (24000/1001) |
| 23976_to_24 | (24000/1001) / 24 |
| 25_to_24 | 25 / 24 |
| 24_to_25 | 24 / 25 |

**Alignment signal.** `alignment_weights(layout)`: L, R → 1.0; SL, SR, BL, BR → 0.7071 if the layout has back
surrounds else 1.0; heights → 0.5; C and LFE → 0 (dialogue and little detail). This makes 7.1 and 5.1 versions
fold identically. `low_rate_signal(track)`: in 60 s blocks, `block @ weights`, then
`resample_poly(x, 1, 6)` to 8 kHz.

**Onset envelope** (`onset_envelope`): frames of 256 samples, hop 80 (= 100 fps), Hann window,
`log1p(|rfft| × 10)`, positive spectral difference summed over bins (spectral flux), subtract a 50-frame moving
average, clip at 0.

**Correlation helpers.**
- `xcorr_peak(a, b, max_lag=None) -> (lag, score)`: FFT cross-correlation of z-scored signals; lag L maximises
  Σ a[t]·b[t+L]; score = peak / min(len a, len b).
- `_xcorr_curve(a, b)`: **normalised** cross-correlation of `a` against every position of a longer `b`
  (per-position mean and variance of `b` from cumulative sums), values in [−1, 1].
- `gcc_phat(a, b, lo, hi) -> float`: GCC-PHAT (cross-spectrum divided by its magnitude), search lags
  [lo, hi] (wrapping indices), parabolic interpolation of the peak for a fractional lag. Convention:
  `b[t + L] ≈ a[t]`.

**Algorithm** (`build_edit_map(target, source, work_dir, on_progress)`):
1. Envelopes of target and source.
2. `detect_speed`: compare the middle min(len, 600 s) of the target envelope with the source envelope
   stretched by each candidate ratio (`np.interp`); pick the highest `xcorr_peak` score.
3. If ratio ≠ 1: `resample_speed` the whole source with `soxr.ResampleStream(48000, 48000·ratio, ch,
   quality="VHQ")` in 30 s chunks to `<stem>_speed<ratio:.5f>.wav` (pitch follows speed, as in a PAL
   speed-up); recompute its envelope.
   **Pitch-corrected PAL** (sped up with the pitch kept): before resampling, `pitch_was_kept(target,
   source, ratio)` compares long-term spectra. `_log_spectrum(x)` = Welch PSD of a 60 s mono excerpt from the
   middle, interpolated onto a log-frequency grid (96 bins per octave, 100 Hz–8 kHz), in dB, detrended (linear
   fit removed). Correlate the target's log spectrum with the source's as-is and with the source's shifted by
   `log2(ratio)` octaves (what resampling would do). If as-is correlates higher by more than 0.05, pitch was
   kept → `timestretch_speed`: `ffmpeg -af rubberband=tempo=<1/ratio>:transients=crisp:window=standard`
   (fallback `atempo`) to `<stem>_tempo<ratio:.5f>.wav`, keeping the column order (write a new sidecar with
   `save_meta`). Set `EditMap.speed_fix` = `"resample"` | `"timestretch"` | `"none"`.
4. `coarse` = `xcorr_peak(env_t, env_s)` lag.
5. Window length `win_s = clip(duration_s / 6, 5, 30)`, hop `win_s / 3`.
   `local_offsets(env_t, env_s, coarse, win_s, hop_s, search_s=20, near_s=4)`: for each target window
   skip it if it is flat or if `[start + coarse, start + coarse + win)` is outside the source envelope;
   search the source from `start + coarse − search` to `start + coarse + win + search` with
   `_xcorr_curve`; offset = `lo + lag − start`. Prefer the best lag within ±near of the previous window's
   offset if its score ≥ 0.85 × the global best (films only change offset at edits; repeating music can
   create false far matches). Output `(window centre frame, offset frames, score)`.
6. `segment_offsets(points, total, tol=10, min_conf=0.12)`: keep points with score ≥ max(0.12, 0.6 × median
   score). Group consecutive points whose offset is within ±10 frames of the group's median. Drop a
   single-window group whose neighbours on both sides agree with each other; merge adjacent groups with
   medians within tol. Boundaries are midpoints between groups; first starts at 0, last ends at the end.
7. `refine_boundaries(search=3000, w=150, step=10)`: around each boundary, for windows of 150 frames every 10,
   compute `corr(prev offset) − corr(cur offset)`; choose the split index maximising
   Σ(before) − Σ(after); boundary = that window start + w/2.
8. `find_gaps(w=300, step=100, min_corr=0.02, min_len=400)`: within each segment, runs of active windows whose
   correlation at the segment's offset is NaN or < 0.02, at least 400 frames long, are removed: the target has
   audio there that the source does not (inserted scenes). Gaps become "source not available".
9. For each segment, in samples (`hop = 480`): `refine_offset(probes=6, seconds=3.0)`: at 6 evenly spaced
   probes, GCC-PHAT between the target's 3 s alignment mix and the source's, read from
   `p + coarse − 2048` with 2048 extra samples each side, lag range [0, 4096]; offset =
   `coarse − 2048 + lag`; result = median, spread = median absolute deviation. Confidence is halved if
   spread ≥ 2 samples.
10. Where two segments touch, `refine_boundary_fine(search_s=1.5, win_s=0.08, step_s=0.01)`: within ±1.5 s at
    full rate, for 80 ms windows every 10 ms compute `log(err_cur / err_prev)` (squared error against the
    source read at each offset), clipped to ±3; split at the cumulative-sum optimum. Clamp so each segment
    keeps at least 1 s.

**Time-stretched sources** are not sample-coherent with the target, so for them skip `refine_offset`
(GCC-PHAT) and `refine_boundary_fine`, and use `fine = offset_frames · hop`; boundaries get a second, wider
pass `refine_boundaries(..., search=300, w=60, step=2)`. In the rebuild they are used for scoring and
masks but never for exact complex subtraction (`Source.phase_ok = False`), and their score is reduced by 15.

**EditMap** (saved as JSON): `source_file, speed_ratio, speed_name, speed_fix, segments: [{target_start, target_end,
offset, confidence}]`, samples at 48 kHz on the target timeline. `source_sample = target_sample + offset`
(fractional). `offset_at(sample)` returns `(offset, confidence)` or `None` if no segment covers it.

Measured on the synthetic film: offsets within 1 sample; cut placed within 5 ms; PAL detected.
Pitch-corrected PAL (German test track): detected as `timestretch`, offsets correct, cut within 0.2 s.
Note: FFmpeg versions differ in whether they trim the E-AC-3 decoder's 256-sample start delay; the edit map
measures whatever the decoder produces, so both are handled.

### 8.8 `rebuild.py` — best-source rebuild and upmix

Constants: `NFFT = 2048`, `HOP = 512` (75 % overlap, Hann), `EPS = 1e-9`, `AGREE_THR = 0.35`,
`SHARED_CORR = 0.9`. STFT via `scipy.signal.stft(..., nperseg=2048, noverlap=1536, axis=0)` stored as
complex64 `(freq, frames)`; inverse via `istft`, trimmed/padded to the block length.

**Data types.** `Source(name, track: DecodedTrack, edit_map: EditMap | None, score, is_target=False,
phase_ok=True)`
(the target has no edit map). `BlockRecord(start_s, end_s, quality_source, placement_source, method
("rebuild" | "fallback"), sources, channels: {output channel: [source names]})`.

**Channel maths.**
- `fold_matrix(src, dst)` (dst × src) when dst has no more channels than src, else `None`:
  - same layout → identity;
  - to 5.1/7.1: L, R, C, LFE 1:1; to 7.1 also BL, BR, SL, SR 1:1; to 5.1: SL ← SL (+ BL), SR ← SR (+ BR) at
    0.7071 each if both exist, else 1.0; heights TFL→L, TFR→R, TBL→SL, TBR→SR at 0.7071;
  - to 2.0: L/R 1.0; TFL/TFR 0.5; C → both at 0.7071; surrounds/backs/TBL/TBR at 0.7071 if the source has ≤ 6
    channels, else 0.5, to their side;
  - to 1.0: average of all channels.
- `direct_channel_ok(src, dst, ch)`: a smaller source may supply L, R, C, LFE of a larger layout directly when
  both have ≥ 6 channels; a 7.1 source may supply any of its channels to 7.1.4.
- `candidate(block, src, dst, ch)`: the source signal that corresponds to `dst` channel `ch`
  (fold if possible, else direct channel, else `None`).

**Shared-sound estimator** (`shared_estimate(base, others, complex_out=False)`): candidates
`[base, *others]` (complex STFTs, already gain-matched and sub-sample aligned). For every pair (i, j):
`r = |X_i − X_j| / (|X_i| + |X_j| + EPS)`; keep per bin the pair with the smallest r, its mean magnitude and
its complex mean. `agree = clip(1 − r_best / 0.35, 0, 1)`; `floor = min magnitude over all candidates`;
`est = agree · mean_mag_best + (1 − agree) · floor`. With `complex_out` it returns
`(complex_mean_best, agree, est)`. With one candidate it returns the base unchanged.

`shared_mask(base, others) = uniform_filter(clip(est / |base|, 0, 1), size=(1, 3))` (smoothed over 3
frames); all ones when there are no others.

**Calibration** (`calibrate_gains(target, sources, domain_layout, base)`): 12 probes × 4 s spread over the
target timeline; for every other source and every channel of the domain layout, least squares
`g = Σ base·cand / Σ cand·cand` and correlation `Σ base·cand / sqrt(Σ cand² · Σ base²)` over all probes
(using the aligned reads below). The centre's gain is replaced by the median of the other channels' positive
gains (the centre carries different dialogue). Gains are clipped to [0.05, 20].
Three calibrations are made: to the **target** layout/scale, to the **quality** source layout/scale, and to
the **placement** source (if any).

**Aligned reads** (`_read_aligned(reader, src, start, n)`): for the target, a plain read. For a donor, the edit
map offset at the block centre; read from `start + floor(offset)` and return the fractional part separately;
`None` if the source lacks that part. The fractional part is applied in the STFT domain:
`Z · exp(j·2π·k·frac / NFFT)` (`_frac_shift`).

**Block plan** (`_block_bounds`): regular blocks of `block_seconds` (from the hardware profile), plus extra
boundaries at every donor segment start/end (so offsets never change inside a block); blocks shorter than
0.25 s merge into the previous one. Each block is processed with a 0.5 s margin on each side; only the core is
written.

**Per block** (`_process_block`): a donor is used only if its edit map gives the same offset (±1 sample) at
the block's first and last sample.
1. **Fallback:** if no donor is available, convert the target with `generic_convert` and output no separate
   dialogue (the original mix is kept as is). Record `method = "fallback"`.
2. **Target dialogue** in the target's own layout. Dialogue channels: `C`, or `L` and `R` for a 2.0 target.
   For each: `T` = target STFT; others = each donor's `candidate` for that channel, gain-matched to the
   target, frac-shifted. `(m_c, agree, est) = shared_estimate(T, others, complex_out=True)`;
   `est = min(est, |T|)`; `d_mask = sqrt(clip(1 − est² / |T|², 0, 1))`;
   `D = agree · (T − m_c) + (1 − agree) · d_mask · T` (exact complex subtraction where two versions agree,
   Wiener-style mask elsewhere). Only `phase_ok` donors are used here (all donors if none is).
   **With the neural separator** (`separator` given and `_disagreement(T, agree) > SEP_NEED = 0.25`, i.e. more
   than a quarter of the energy is in bins where no two versions agree): `(_, rest) = separator.split(target
   centre)` (cached per block), `me_est = min(est, |STFT(rest)|)`, `d_mask` from `me_est` instead of `est`;
   the agree part is unchanged. The network can only lower the M&E estimate, never invent one. Record
   `BlockRecord.separated = True`. Sum C at 1.0, or L and R at 0.7071 each. Divide by the quality source's centre
   **Dialogue in other channels** (target has a centre): for every other channel except LFE, the same
   extraction gives a leftover D_ch. A voice panned there is the centre voice at another level, so it is
   judged against the centre dialogue D_C: only 150 Hz–4 kHz (low-bitrate E-AC-3/AC-3 channel coupling copies
   high frequencies between channels, which is not a panned voice); "strong" bins = the top 30 % of |D_C| in
   that band. `_side_gain`: every 8 frames, over a sliding window of 94 frames (~1 s), correlation r of
   log|D_ch| and log|D_C| on the strong bins after removing each frequency's mean over the window (so the
   shared spectral tilt does not count) and level g = sqrt(Σ|D_ch|² / Σ|D_C|²) on those bins; kept where
   r ≥ 0.6 (`SIDE_CORR`) and 20·log10 g ≥ −14 dB (`SIDE_DIALOGUE_DB`), runs shorter than 47 frames (~0.5 s,
   `SIDE_MIN_FRAMES`) dropped, interpolated per frame. The channel's dialogue = g(t)·D_C (rebuilt from the clean
   centre voice, so no codec noise is carried), divided by that channel's gain to the quality source, put into
   the output layout with `map_channel` (same channel if it exists; BL→SL→L, SL→BL→L, heights to the nearest
   bed channel; L/R stand-ins at 0.7071) and written to `dialogue_sides.wav` (output layout).
   `BlockRecord.side_dialogue`; report `side_dialogue_seconds`. On the test film: a voice panned L 0.6 / C 0.8
   came out at 0.76 × the centre voice (truth 0.75), correlation 0.91 with the true voice; nothing in any
   other channel or time, and nothing at all for the film with dialogue only in the centre.
   gain relative to the target to put the dialogue at the quality source's level.
3. **M&E in the quality source's layout** (quality = highest score among sources available in this block).
   For each of its channels: `Q` = its own STFT (frac-shifted); others = every other available source's
   `candidate` for that channel, gain-matched to the quality scale. If the channel is LFE, or there are no
   others, or every other source's calibrated correlation for this channel is ≥ 0.9 → copy `Q` untouched.
   Otherwise `Q · shared_mask(Q, others)` (removes the quality source's own foreign dialogue). For C with a
   separator in a disagreeing block: `mag = min(|rest_Q|, est_Q, |Q|)`, `q_bed = agree · masked + (1 − agree)
   · mag · Q/|Q|`.
4. **Placement into the output layout:**
   - quality layout == output layout → use the M&E bed as is;
   - else if `upmix = reference_guided` and a source has exactly the output layout (the **placement** source:
     highest score among those) → build its M&E bed the same way (copy channels that are ≥ 0.9 similar, mask
     the rest), then `reference_guided`:
     `P_c = |placement_c|²` smoothed `uniform_filter(size=(1, 3, 5))` over channels × freq × time, LFE excluded;
     `G_c = P_c / Σ P`; `E = Σ |quality_c|²` over the quality source's non-LFE channels;
     `Y_c = sqrt(G_c · E) · phase`, where phase comes from the quality source's channel `c` if it has it and
     (layouts have the same count or `c` ∈ {L, R, C}), else from the placement source's channel `c`.
     LFE = quality LFE if present, else lowpass(Σ quality channels) × 0.3;
   - else `generic_convert`.
   `generic_convert(bed, src, dst)`: fold if possible; otherwise upmix:
   - 2.0 → 5.1: C = 0 (dialogue is added later), LFE = lowpass(L + R, 120 Hz) × 0.5,
     SL = decorrelate(L, 12 ms) × 0.5, SR = decorrelate(R, 15 ms) × 0.5;
   - 5.1 → 7.1: SL, SR × 0.7071; BL = decorrelate(SL, 9 ms) × 0.7071; BR = decorrelate(SR, 11 ms) × 0.7071;
   - → 7.1.4: TFL = decorrelate(L + SL, 7 ms) × 0.25; TFR = decorrelate(R + SR, 8 ms) × 0.25;
     TBL = decorrelate(BL, 10 ms) × 0.3; TBR = decorrelate(BR, 13 ms) × 0.3.
   `decorrelate(Z, ms)` is a pure delay in the STFT domain; `lowpass` zeroes bins above 120 Hz.
5. Inverse STFT of every output channel; record `BlockRecord` with, per output channel, the list of sources
   used (plus the placement source when reference-guided).

**Outputs** of `rebuild(target, donors, out_layout, work_dir, upmix_mode, block_seconds, margin_seconds=0.5,
on_progress, cancelled)`: `bed.wav` (output layout, quality-source level), `dialogue.wav` (mono),
and `rebuild_report.json`:
`{quality_source, placement_source, output_layout, gains_to_target, gains_to_quality,
channel_similarity_to_quality, blocks: [BlockRecord...], fallback_seconds, separated_seconds}`.

Measured on the synthetic film (truth known): channels copied from the lossless source 63–84 dB SNR;
back surrounds from a 5.1 source with a 7.1 reference 6–8 dB SNR (generic upmix: ≈ 0 dB), placement envelope
correlation 0.94 (generic 0.78); centre channel when all three dubs talk simultaneously ≈ 5 dB SNR; extracted
dialogue ≈ 2 dB better than the raw target centre. With the neural separator (MDX-Net Voc FT, 75 s film):
centre M&E 4.5 → 4.9 dB, dialogue 8.8 → 8.9 dB, at ~40× the run time on 2 CPU cores. The synthetic voice is
not real speech, so judge it on real films with A/B listening.

### 8.9 `restore/` — optional AI dialogue restoration

Runs **only** when `dialogue_restoration.enabled` is true, on the mono dialogue stem only.

- `ensure_backend(model)`: for `audiosr-speech` (module `audiosr`) and `resemble-enhance` (module
  `resemble_enhance`), check `importlib.util.find_spec` **before any processing**; if missing raise
  `RestoreUnavailable('… Run: pip install "audio-fusion[restore-audiosr]"')` (or `restore-resemble`).
- `detect_cutoff(x)`: frames of 4096 with 50 % hop; keep frames above the 60th energy percentile; mean power
  spectrum (Hann); reference = mean dB 2–4 kHz; cut-off = highest frequency above 3 kHz where the spectrum
  smoothed over 16 bins is within 40 dB of the reference. Returns SR/2 for short input.
- `voice_regions(x)`: 20 ms RMS frames; threshold = max(1e-4, 95th percentile × 0.05); regions padded by
  0.3 s, at least 0.4 s long, overlapping regions merged.
- Backends (`BACKENDS[model](segment, cutoff)`):
  - `dsp` (built in, fast on any CPU): band-pass the octave below the cut-off
    (`butter(4, [max(1000, cutoff/2), 0.98·cutoff])`, zero-phase), full-wave rectify and remove its mean
    (creates harmonics), high-pass at the cut-off (`butter(6)`), add at
    `0.35 × std(band) / std(highpassed)`. No-op if cut-off ≥ SR/2 − 500.
  - `audiosr-speech`: `audiosr.build_model(model_name="speech", device=cuda|cpu)`; process 5.12 s chunks
    through temporary WAV files with `super_resolution(model, path, seed=42, guidance_scale=3.5,
    ddim_steps=50)`.
  - `resemble-enhance`: `enhance(tensor, 48000, device, nfe=32, solver="midpoint", lambd=0.1, tau=0.5)`,
    resample the result to 48 kHz with soxr VHQ.
- `restore_dialogue(dialogue, out_path, model, strength=0.5, above_cutoff_only=True, preview_start=0,
  preview_seconds=None, on_progress)`:
  1. Read the whole stem, or only `[preview_start, +preview_seconds]` in preview mode.
  2. Detect the cut-off. If it is ≥ SR/2 − 1500 Hz and `above_cutoff_only`, do nothing (note "already full
     bandwidth").
  3. For each voice region: run the backend; if `above_cutoff_only`, keep the original below the cut-off and
     take only the new band above it (`_split`: 8th-order Butterworth low-pass at max(500, cutoff − 400) Hz,
     high band = signal − low band); blend `(1 − strength) · original + strength · restored`.
  4. **Voice-safety check:** keep the blend only if the correlation of the low bands (original vs blended)
     is > 0.9; otherwise keep the original for that region and mark it `applied: false`.
  5. Scale down if peak > 0.99. Write `out_path` plus `out_path.report.json`
     `{model, strength, cutoff_hz, above_cutoff_only, segments: [{start_s, end_s, applied}], preview, note?}`.

### 8.9a `separate/` — optional neural vocal separation

`MODELS = {"mdx-voc-ft": "UVR-MDX-NET-Voc_FT.onnx", "bs-roformer": "model_bs_roformer_ep_317_sdr_12.9755.ckpt"}`.
`MODEL_DIR` = env `FUSION_MODEL_DIR` or `~/.audio-fusion/models`. `ensure_separator()` raises
`SeparationUnavailable` if `importlib.util.find_spec("audio_separator")` is None. `Separator(model)`: loads
`audio_separator.separator.Separator(model_file_dir=MODEL_DIR, output_dir=<temp>, output_format="WAV")` lazily
under a lock; `split(x: mono float32 at 48 kHz) -> (voice, rest)`: resample to 44.1 kHz (soxr), write a temp
WAV, `separate()`, pick the output whose name contains "(Vocals)" (the other is the rest), resample back,
trim/pad to the input length. `close()` removes the temp folder.

Pipeline: when `spec.separation.enabled`, `_stage_rebuild` creates a `Separator` and passes it to `rebuild`;
on `SeparationUnavailable` it adds the warning "Neural centre clean-up skipped: …" and reruns without it.

### 8.9b `remote.py` — hybrid mode client

`load_config(jobs_dir)`: env `FUSION_REMOTE_URL` (+ `FUSION_REMOTE_TOKEN`), else `<jobs dir>/remote.json`
`{url, token}`, else None. `RemoteClient(url, token, timeout=120)` uses `http.client` only (no extra
dependency): `request(method, path, payload)` JSON with Bearer token; errors → `RemoteError(message, code)`
with codes `remote_unreachable`, `remote_unauthorized`, `remote_failed`, `bad_remote_url`.
`upload(path)` streams multipart to `POST /api/v1/uploads` in 4 MB chunks with a computed Content-Length;
`download(path, dest)` streams to disk. `restore(flac, dest, model, strength, above_cutoff_only, on_progress,
cancelled)`: health → upload (progress 0–30) → `POST /api/v1/remote/restore` → poll `GET /jobs/{id}` every
2 s (30–90; cancel forwards `POST /jobs/{id}/cancel`) → download the output of kind `restored` → `DELETE
/jobs/{id}` → return the server's report.

Pipeline restore stage with `execution.where = "hybrid"`: write the dialogue (or the preview window) as mono
FLAC, `RemoteClient.restore`, decode the result back to `dialogue_restored(.preview).wav`, report `where:
"server"`. If the server fails for a full film, warn "Hybrid AI restoration skipped: …" and finish with the
plain dialogue.

### 8.9c `cleanup.py` — free disk space

A film's job folder holds float32 copies of every track, the aligned copies, stems and the final mix (≈ 50 GB
for a 100-minute film with two 5.1 sources). When a job finishes with status `done` and
`execution.keep_working_files` is false (default), `cleanup_job_dir(job_dir)` deletes every file in the folder
with an audio suffix (`.wav .w64 .flac .raw .f32 .mka .ac3 .eac3 .thd`) that is not listed in `outputs`, and
records `data.cleaned = {bytes}`. JSON files (state, edit maps, sidecars) and logs stay. Failed, cancelled
and interrupted jobs keep their files so they can resume. `POST /jobs/{id}/cleanup` does the same for an older
job.

`GET /jobs/{id}/clip` then uses `clip_from_files(state, source, start, dur)`: `ffmpeg -ss <start> -t <dur> -i
<file> -map <stream> -af aresample=48000[,speed] -ac 2 -f f32le -` (6-decimal times, both before `-i` so they
count in source time; negative starts are padded with silence). `output` → the output of kind `audio`
(else `mkv`, `0:a:0`); `original` → the dialogue film's stream; a donor → its own film: offset from its edit map
at the clip's middle, `source_start = (start + offset/48000) / speed_ratio`, read `dur / speed_ratio`, then
`asetrate=48000/ratio,aresample=48000` (resampled sources) or `rubberband=tempo=1/ratio` (fallback `atempo`) for
time-stretched ones. Measured against the clips from the working files: same timing within 0.5 ms (MKV
timestamps are in whole milliseconds), waveform correlation ≥ 0.95 (≈ 0.97 for time-stretched sources).

### 8.10 `mix.py`

- `_stereo(x, layout)` uses `DOWNMIX_STEREO`.
- `loudness(track, probes=60, seconds=3.0)`: integrated loudness (pyloudnorm, BS.1770) of 60 evenly spaced
  3 s stereo-downmixed excerpts concatenated.
- `mix(bed, dialogue, target, out_path)`: in 20 s blocks add the dialogue to C (or to L and R at 0.7071 if
  the layout has no centre), track the peak; gain = `target_LUFS − mix_LUFS` (0 if either is −∞); if
  `peak · gain > 0.891` (−1 dBFS), reduce the gain to `0.891 / peak`. Write `final.wav`.
  Returns `{target_lufs, mix_lufs_before, gain_db, peak_dbfs}`.

### 8.11 `encode.py`

**Dolby TrueHD output** (`truehd`): FFmpeg's experimental TrueHD encoder (`-c:a truehd -strict -2
-sample_fmt s32p`, `.thd`, up to 5.1(side)) was measured bit-exact on 24-bit 5.1 including LFE, also after
muxing into MKV. `match_format(codec, kbps, channels)` / `family(codec)` (dolby: AC-3, E-AC-3, TrueHD; dts:
DTS, DTS-ES, DTS 96/24, DTS-HD HRA, DTS-HD MA, DTS Express) implement the rules in the table of §2; the web
client mirrors them (`api.ts matchFormat`). The fusion pipeline resolves `match` at encode time
(`data.format = {follows, source_codec, codec, bitrate_kbps, note}`); the dub pipeline matches the film's track.

**Why there is no DTS output.** FFmpeg's only DTS encoder (`dca`, experimental, `-strict -2`, at most 5.1(side))
was measured: main channels decode well (SNR 22 dB on a noise-heavy test vs 15 dB for AC-3 640), but the LFE
comes back 6.6–9.9 dB quieter depending on frequency (40–100 Hz) and at 80–100 Hz turns into 6–14 Hz rumble,
so it cannot be corrected by a fixed gain. DTS-HD MA and DTS:X have no free encoder at all. The project keeps
FFmpeg's DTS encoder only to make a DTS test input.


Input always goes through `-af channelmap=channel_layout=<ffmpeg layout>` so FFmpeg labels the channels
correctly without remixing.

| Codec | Command essentials | Limits |
| --- | --- | --- |
| `flac` | `-c:a flac -sample_fmt s32 -bits_per_raw_sample 24 -compression_level 8` → `.flac` | ≤ 8 channels (error otherwise: suggest PCM or stems) |
| `pcm` | `-c:a pcm_s24le -rf64 auto` → `.wav` | any |
| `eac3` | `-c:a eac3 -b:a <kbps or 1024>k` → `.eac3` | ≤ 6 channels (FFmpeg's encoder has no 7.1) |
| `ac3` | `-c:a ac3 -b:a <kbps or 640>k` → `.ac3` | ≤ 6 channels |
| `stems_714` | one `-af pan=mono\|c0=c<i> -c:a pcm_s24le` file per channel: `<base>_stems/NN_<CH>.wav` | needs the 7.1.4 layout |

Too many channels raise `ToolError(code="layout_not_supported")` with a plain-language suggestion.

### 8.12 `qc.py`

16 probes × 4 s of the final mix and the original target:
- **Channels present:** RMS < 1e-5 on any channel except LFE → fail.
- **Clipping:** any |x| ≥ 0.999 → warn.
- **Sync held:** cross-correlate the mono mean of each stereo downmix, decimated by 4, `max_lag = 200`;
  median lag × 4 must be within ±8 samples → else fail.
- **Loudness matched:** |gain_db| < 12 → pass, else warn.
- **Genuine source coverage:** fallback seconds < 30 → pass, else warn.
Overall = fail if any fail, else warn if any warn, else pass. Each check is `{check, status, detail}`.

### 8.13 `mkvtools/` — media tools (no re-encoding)

`inspect` runs ffprobe with `-probesize 50M -analyzeduration 20M` (DTS-HD MA / DTS:X extensions are only
recognised after the first ~12 MB). `TrackInfo` also carries `profile` (decoder profile name), `spatial`
("Atmos", "DTS:X", "DTS:X IMAX" from the profile) and `dts_x`. Readable DTS codecs come from the profile:
"DTS-HD MA + DTS:X IMAX" / "DTS-HD MA + DTS:X" / "DTS-HD MA" → `DTS-HD MA`; then `DTS-HD HRA`, `DTS Express`,
`DTS 96/24`, `DTS-ES`, else `DTS`. The web app shows the kind, a "lossless"/"lossy" chip and a DTS:X / Atmos
chip (with a note that object/height data is not decoded).

**`inspect(path) -> MediaInfo`** `{file, container, duration_s, tracks: [TrackInfo]}`. Always runs
`ffprobe -v error -print_format json -show_format -show_streams`. For `.mkv/.mka/.mks/.webm` with mkvmerge
available, also `mkvmerge -J` and merge by order: the track `id` becomes mkvmerge's ID, plus `codec_id`,
`language_ietf` or `language`, `track_name`, `default_track`, `forced_track`; container "matroska".
`TrackInfo`: `id, stream_index, type (video|audio|subtitles), codec (readable: AC-3, E-AC-3, TrueHD, DTS,
DTS-HD MA, FLAC, AAC, Opus, MP3, HEVC, H.264, AV1, VP9, MPEG-2, SRT, ASS, PGS, VobSub), codec_id, language,
name, channels, channel_layout, sample_rate, bitrate_kbps (from bit_rate or the BPS tag), width, height, fps,
default, forced, delay_ms (stream start − format start), atmos (profile contains "atmos" or "joc")`.

**`extract_tracks(path, track_ids, out_dir, names=None, on_progress)`**: MKV → `mkvextract @options.json`
where the JSON array is `[source, "tracks", "ID:dest", …]` (options files avoid Windows quoting and length
limits); progress from `NN%`. Other containers → `ffmpeg -i SRC -map 0:<index> -c copy DEST` per track.
Default names: `<stem>_track<ID>_<lang>_<N>ch<ext>`, extension from the Matroska codec ID
(A_AC3 .ac3, A_EAC3 .eac3, A_TRUEHD .thd, A_MLP .mlp, A_DTS .dts, A_FLAC .flac, A_AAC .aac, A_OPUS .opus,
A_VORBIS .ogg, A_MPEG/L3 .mp3, A_PCM/INT/LIT .wav, V_MPEGH/ISO/HEVC .h265, V_MPEG4/ISO/AVC .h264, V_AV1/V_VP9
.ivf, S_TEXT/UTF8 .srt, S_TEXT/ASS .ass, S_TEXT/SSA .ssa, S_HDMV/PGS .sup, S_VOBSUB .idx; fallback by readable
codec, else .mka). Each output gets a sidecar `<file>.fusion.json`
`{source, track_id, type, codec, language, name, channels, delay_ms, default}` so a later combine can restore
timing.

**`MuxSpec`** `{output, tracks: [MuxTrack], title?, chapters_from?, keep_attachments=true}`;
**`MuxTrack`** `{file, id=0, language?, name?, delay_ms=0, stretch?, default?, forced?}` — tracks in output
order. `build_args(spec)`:
- group tracks by file (order of first appearance); per file pass `--video-tracks`/`--audio-tracks`/
  `--subtitle-tracks` with the chosen IDs, or `--no-video`/`--no-audio`/`--no-subtitles`;
  `--no-chapters` for every file except `chapters_from` (default: the first file); `--no-attachments` for all
  files but the first (or all if `keep_attachments` is false);
- per track: `--language ID:lang`, `--track-name ID:name`, `--default-track-flag ID:yes|no`,
  `--forced-display-flag ID:yes|no`, `--sync ID:<delay_ms>[,<stretch>]`;
- **negative delays:** shift = −min(delay) if negative; every track's delay is increased by the shift, so the
  most negative becomes 0 and nothing is cut;
- `--track-order 0:ID,1:ID,…` in spec order; `--title` if given.
`mux(spec)`: refuse if the output equals an input; run `mkvmerge @options.json`; verify with `inspect` that
the output has at least as many tracks; return `{output, tracks, duration_s}`.

**`drift_from_two_points(t1_s, offset1_ms, t2_s, offset2_ms) -> (delay_ms, stretch)`**:
`slope = (off2 − off1) / ((t2 − t1) · 1000)`, `stretch = 1 + slope`, `delay = off1 − slope · t1 · 1000`
(mkvmerge maps ts → ts · stretch + delay). Small drifts only; a 4 % PAL difference must be resampled.

**`auto_sync(ref_file, ref_id, file, track_id, seconds=600, work_dir)`** (`quicktools.py`): decode the first
`seconds` of both tracks (`decode_track(..., max_seconds)` adds `-t`), `build_edit_map(ref, trk)`, take the
longest segment: `delay_ms = (ref.delay_ms − trk.delay_ms) − offset · 1000 / 48000`; return `{delay_ms,
confidence, speed, speed_fix, segments, note}`; note warns when the speed differs (a delay cannot fix that:
use a fusion job) or when edits are present (the delay is right for the longest part only).

**`preview(video_file, video_id, audio_file, audio_id, out_path, start_s=60, duration_s=10, delay_ms=0)`**:
`ffmpeg -ss start -t dur -i video`, and the audio input seeked to `start − delay/1000` (if negative, seek 0
and `adelay` the gap), `-map` the chosen streams, scale to 480 p, H.264 (`libx264 -preset veryfast -crf 28`,
fallback `libopenh264`), AAC 160 kbps stereo, `+faststart`.

**`propedit(path, track_id, language?, name?, default?, forced?)`**: `mkvpropedit FILE --edit
track:<id+1> --set language=… --set name=… --set flag-default=0|1 --set flag-forced=0|1`. The only
in-place edit in the project.

---

### 8.14 `dub/` — AI dubbing to Telugu

Goal: a Telugu dialogue track for an English or Hindi film that keeps the film's own music and effects,
puts every line back at its original time and in its original channels, and uses each actor's own voice.
Everything runs locally; models download once (Hugging Face cache under `FUSION_MODEL_DIR/hf`).

**Spec (`DubSpec`).** `input {file, track}`, `source_language auto|en|hi`, `target_language te`,
`mode review|auto` (default review), `range {start_s, end_s}` (optional: dub only this part; outside it the
original sound is kept), `models {asr: small|medium|large-v3-turbo|large-v3 (default large-v3-turbo),
translation: indictrans2-dist|indictrans2-1b, tts: indicf5, separation: mdx-voc-ft|bs-roformer}`,
`fit {max_speedup 1.25 (1.0–1.6), max_slowdown 0.85 (0.6–1.0), overflow_s 0.4 (0–2)}`,
`dialogue_channels all|centre|all_front|auto` (default all = every channel except LFE; auto = all; stereo
always L+R, mono C),
`output {codec flac|pcm|eac3|ac3, bitrate_kbps, mux_into, keep_original_audio, output_dir, track_name,
keep_stems}`, `keep_working_files false`. The web form uses medium + dist models for "Faster (laptop)" and
large-v3-turbo + 1B for "Best".

**Backends (`backends.py`).** Each checks its package (`DubUnavailable` naming `pip install -r
requirements-dub.txt`). `torch_device()` = "cuda" only if a CUDA GPU has > 3.5 GB free, else "cpu".
- `Transcriber(model)`: faster-whisper `WhisperModel(model, device, compute_type=float16 on GPU else int8,
  download_root=MODEL_DIR/whisper)`. `detect_language(x16k)` on the first 60 s; `transcribe(x16k, lang)` with
  `beam_size=5, word_timestamps=True, vad_filter=True (min_silence 300 ms), condition_on_previous_text=False`
  → `Segment(start, end, text, words[Word(start, end, text)])`.
- `Translator(source, quality)`: IndicTrans2 via transformers (`trust_remote_code`) and IndicTransToolkit
  `IndicProcessor`. en: `ai4bharat/indictrans2-en-indic-dist-200M` (or `-1B`); hi:
  `ai4bharat/indictrans2-indic-indic-dist-320M` (or `-1B`). Codes eng_Latn / hin_Deva → tel_Telu.
  `candidates(texts, n=4)`: `generate(num_beams=max(n,4), num_return_sequences=n, max_length=256)`,
  post-processed, de-duplicated, best first.
- `VoiceModel()`: `AutoModel.from_pretrained("ai4bharat/IndicF5", trust_remote_code=True)` (24 kHz output).
  `speak(text, ref_audio_48k, ref_text, seconds)`: writes the reference to a temp WAV, calls
  `model(text, ref_audio_path=…, ref_text=…, fix_duration=ref_len + seconds)` when the model accepts it
  (F5's total-length control), else without; int16 → float; resampled to 48 kHz.
- `SpeakerModel()`: SpeechBrain `speechbrain/spkrec-ecapa-voxceleb` embeddings (unit length) when installed,
  else `mfcc_fingerprint`: 16 kHz STFT (512/160 hop), 40-band mel, log, DCT-II coefficients 1–20 on voiced
  frames (energy above the 40th percentile): mean and std, plus 4·ln(f0) from autocorrelation (80–400 Hz).

**Telugu text (`telugu.py`).** `number_to_telugu(n)` (సున్నా…పందొమ్మిది, tens ఇరవై…తొంభై, వంద/నూట, X వందలు /
X వందల + rest, వెయ్యి/వేలు/వేల, లక్ష/లక్షలు/లక్షల, కోటి/కోట్లు/కోట్ల; "ఒక లక్ష"/"ఒక కోటి" when followed by more).
`clean_for_speech`: drop ZWJ/ZWNJ, symbols to words (% శాతం, & మరియు, ₹ రూపాయలు, $ డాలర్లు, + ప్లస్,
= సమానం), digits (with , and .) to words, strip quotes/markup, one space after punctuation.
`count_aksharas`: consonants U+0C15–0C39 not followed by virama U+0C4D, plus independent vowels
U+0C05–0C14, plus ⌈Latin letters / 2⌉. `estimate_seconds = aksharas / 6.5 + 0.15 · inner punctuation`.

**Lines (`lines.py`).** `Line {id, start, end, source, speaker, telugu, candidates, edited, keep_original, status
new|translated|voiced|kept|failed, fit, levels[per channel], voice_key, error}`. `keep_original`: not voiced,
not removed — the original stays (songs, chants, lines left as they are). `make_lines(segments, offset)`:
words in order; a new line starts after a pause ≥ 0.45 s, or when the line would pass 12 s and the last word
ends a sentence; lines shorter than 0.35 s dropped; numbered from 1. `cluster_speakers`: average-linkage
cosine clustering (`fcluster` by distance), speakers numbered S1, S2… by first appearance.
`assign_short_lines`: lines without a clustered embedding take the nearest centroid, else the previous line's
speaker. `available_time(i) = duration + min(overflow_s, gap to next line − 0.1)`.
`choose_translation`: for each candidate with Telugu script: `est = estimate_seconds(clean(c))`,
`target = plan_length(est, …)`, score = |ln((est+0.1)/(target+0.1))| + 0.7·|ln((target+0.1)/(slot+0.1))| +
0.12·rank + 1.0 if too_long; lowest wins.

**Audio (`audio.py`).**
- `split_dialogue(track, separator, channels, …, start_s, end_s)`: inside the range, 60 s chunks (+1 s overlap
  cross-faded linearly with the previous chunk's estimate); for each searched channel `voice = separator.split`;
  writes `dialogue.wav` (separated voice in those channels, 0 elsewhere and outside the range).
- `voice_channels(levels)`: a channel carries a line's voice when its level ≥ 0.1 × the loudest channel's
  (`VOICE_GATE`); lower ones (separation leftovers) are set to 0.
- `same_voice_levels(dialogue, levels)`: keeps only the line's OWN voice: the main (loudest) channel plus
  channels whose separated voice follows it word for word — 2048-point STFT (75 % overlap), 150 Hz–4 kHz,
  log magnitudes with each frequency's mean removed, correlation on the main channel's top-30 % bins
  ≥ 0.6 (`SAME_VOICE_CORR`). Other channels (crowd, chatter, announcements) get level 0: neither removed nor
  replaced. Limit: another voice in the SAME channel at the same moment is partly removed with the actor.
- `removal_mask(windows, pos, n, channels)` and `build_soundtrack(src, dialogue, windows, placed, final, me,
  telugu)`: `final = original − mask × separated voice + Telugu lines`, where the mask is 1 only from 0.1 s
  before to 0.1 s after each **dubbed** line (40 ms ramps) and only in that line's voice channels. Everything
  else — LFE, music, effects, background voices, songs, lines kept original or not voiced, parts outside the
  range — is the original, bit for bit. `me` (optional stem) = original − mask × voice; `telugu` = the lines.
- `plan_length(est, slot, available, max_speedup, max_slowdown)`: `t = clip(est, 0.9·slot, max(available,
  0.3))`, then `t = max(t, est/max_speedup)`, `t = min(t, est/max_slowdown)`; note `too_long` if t > available
  + 0.05, `short` if t < 0.75·slot, else `ok`.
- `trim_silence` (10 ms frames, −45 dB re peak, 30 ms pad); `stretch(x, n)`: FFmpeg
  `rubberband=tempo=…:transients=smooth:formant=preserved`, else chained `atempo`; exact length by trim/pad.
- `match_tone(y, ref)`: 2048-point STFT; 1/3-octave band powers from 62.5 Hz; gain = 10·log10(Pref/Py),
  minus the median, clipped to ±6 dB, interpolated on log-frequency, applied, inverse STFT.
- `active_rms`: RMS of 20 ms frames within 40 dB of the loudest frame. `channel_levels(dialogue)` = active RMS
  per channel. `render_line(voice, levels) = voice/active_rms(voice) × levels` (one column per channel).
- `mix_lines(me, placed)`: 10 s blocks of M&E plus every placed line overlapping the block; `tanh` soft
  limit only if a block peaks above 0.999.

**Pipeline (`DubPipeline`).** State in `state.json` like a fusion job (plus `kind: "dub"`), lines in
`lines.json`. Stages and weights: inspect 1 (checks packages), decode 4 (`src.wav`), separate 25, transcribe
12 (weighted mono of the separated voice over the range — C 1.0, L/R 0.6, others 0.25, so background
voices in the surrounds do not confuse the recogniser; stereo/mono equal — → 16 kHz → Whisper; auto language must be en or hi;
`make_lines` with the range start as offset), speakers 3 (levels per line = `same_voice_levels(voice, voice_channels(channel_levels(voice)))`; embeddings of lines ≥ 0.8 s
from the level-weighted voice; the
MFCC fingerprints are z-scored over the film and re-normalised; clustering uses lines ≥ 1.5 s with threshold
0.55 for ECAPA, 0.9 for MFCC; speakers `{S1: {name: "Speaker 1", lines, seconds}}`), translate 8 (batches
of 16, skip edited or already translated lines), review 0 (mode review and not `data.review_done` → the run
stops with status `review` and the stage waiting), voice 35, mix 6, encode 4, mux 2.
- **voice:** lines with `keep_original` get status `kept` and are skipped; per line `text = clean_for_speech(telugu)`, `target, note = plan_length(...)`,
  `voice_key = sha1(text|speaker|start|end|target)[:16]`; skipped when the key matches and
  `voices/NNNNN.wav` exists. The original voice of a line (`_voice_of`) is the separated voice of its channels weighted by their levels.
  Reference: lines ≥ 2.5 s use their own original voice (trimmed, ≤ 10 s) and
  source text, keeping that moment's emotion; shorter lines use the speaker reference (their longest lines,
  trimmed, joined with 0.25 s gaps up to 8 s, ≤ 12 s). After synthesis: trim silence; if the length is off by
  > 3 %, stretch within the speed limits; tone match to the original line; 10 ms fades; save; `fit =
  {target_s, generated_s, final_s, speed, note}`. One failing line is marked failed (silence) and the job
  goes on; a warning counts them.
- **mix:** every voiced line (not kept original) rendered with its levels (no measurable original voice → 0.1
  in the searched channels) at `round(start·48000)`; windows = (start, end, channels with level > 0);
  `build_soundtrack(src, dialogue, windows, placed)` → `final.wav` (+ `me.wav`, `telugu_dialogue.wav` with
  `keep_stems`). A line whose voice failed keeps its original voice (never silence).
- **encode:** `<input stem> - TELUGU AI DUB[ (part)].<ext>` (next to the input or in output_dir); stems
  `ME bed` and `Telugu dialogue`; `… - Telugu.srt` from the Telugu lines.
- **mux:** video of `mux_into` + the Telugu track (`tel`, default, name "TELUGU <layout> AI DUB") + original
  audio if kept + the SRT (`tel`, "Telugu (AI dub script)") + the film's subtitles →
  `<name> - TELUGU AI DUB[ (part)].mkv`.
- **apply edits:** `mark_for_rebuild()` sets voice, mix, encode, mux to waiting, review done,
  `data.review_done = true`, clears outputs, status queued; the worker runs it again (only changed lines are
  voiced).
- **clean-up** (finished jobs unless `keep_working_files`): encodes `dialogue.wav` to `dialogue.flac` (24-bit,
  all channels; mostly silence, so small), then deletes the `src`, `dialogue`, `me`, `final`,
  `telugu_dialogue` WAVs and sidecars. Later edits decode `dialogue.flac` back and decode the film's track
  again from the film (so the film must stay where it is).

Measured with stand-in models on the synthetic 5.1 film (tests): lines and times exact, two voices told apart
(MFCC fallback), every channel outside the dubbed lines identical to the original (< 1e-5), LFE always
identical, each Telugu line at the original level in exactly its channels (± 10 %): C only, L 0.5 + C 0.7,
C 0.5 + SL 0.6, and R only (off-screen); background chatter in SR during the C+SL line left untouched; the original voice gone after a shorter Telugu line; a line kept
original identical to the original; outside a range identical to the original.

## 9. The pipeline (job runner)

`Pipeline(spec, job_dir, on_event=None, cancel: threading.Event = None)`; `run() -> state`.

Stages (key, label, weight for overall progress):

| Key | Label | Weight | Does |
| --- | --- | --- | --- |
| inspect | Inspect files | 1 | `inspect` every input; the chosen track must be audio; store `tracks` (key `src0…`) and the `target` key (from `dialogue_input()`) |
| decode | Decode tracks | 10 | `decode_track` → `src<i>.wav` (skipped if its sidecar exists) |
| analyze | Score sources | 4 | `score_source` for each |
| sync | Sync and edit map | 15 | `build_edit_map` for every donor → `src<i>.editmap.json`; remember the aligned (maybe speed-corrected) file |
| rebuild | Best-source rebuild and upmix | 40 | `rebuild` with the profile's block size |
| restore | AI dialogue restoration | 10 | skipped unless enabled (see below) |
| mix | Mix and match loudness | 6 | `mix` → `final.wav` (restored dialogue if it exists and restoration is enabled) |
| encode | Encode | 8 | `encode` into the output folder; plus stems (`ME bed` and `dialogue`, FLAC, or PCM if > 8 channels) in `<base>_stems/` when `keep_stems` |
| qc | Quality checks | 3 | `check` + write `<base> - report.json` |
| mux | Mux into MKV | 3 | if `mux_into` (and not stems): new MKV `<film stem> - AUDIO FUSION.mkv` with video tracks, then the new audio (language = target, name `<LANG> <layout> AUDIO FUSION` or `track_name`, default yes), then the original audio tracks (default no) only when `output.keep_original_audio` is true, then subtitles |

Source names shown in reports: `"<language or key> (<file name>)"`. Output base name:
`<output_dir or dialogue film folder>/<dialogue film stem> - <lang> <layout> AUDIO FUSION`.

**Restore stage:**
- disabled → `skipped`;
- `preview_seconds` set → restore only that window to `dialogue_restored_preview.wav`, then write two A/B
  files, `preview_original.flac` and `preview_restored.flac` (bed + plain / restored dialogue in C, peak
  normalised to 0.89), mark mix/encode/qc/mux `skipped` ("Preview only") and stop: job `done`;
- full film → `dialogue_restored.wav`; if the backend is missing (`RestoreUnavailable`), add a warning
  "AI restoration skipped: …" and continue with the plain dialogue (**do no harm**).

**State** is persisted to `state.json` after every change (atomic write via a temp file):
`{spec, status (queued|running|done|failed|cancelled; interrupted is set by the API on restart), stages:
{key: {label, status (waiting|running|done|skipped|failed), progress, message}}, data: {tracks, target,
scores, sync, rebuild (report without blocks), restore, mix, qc}, outputs: [{kind, file}], warnings?, error:
{code, message, stderr} | null, created, progress}`.
Output kinds: `audio`, `stem_bed`, `stem_dialogue`, `report`, `mkv`, `preview_original`, `preview_restored`.

**Resume:** stages already `done` or `skipped` are not run again. **Cancel:** checked between stages and
between rebuild blocks → status `cancelled`. **Errors:** `ToolError`, `RestoreUnavailable`, `ValueError`,
`FileNotFoundError` → `failed` with their code; anything else → `internal_error` and the traceback in
`error.log`.

**Events** sent to `on_event`: `{"type": "stage", "stage", "label", "status", "progress", "message",
"overall"}` and finally `{"type": "job", "status", "error", "outputs", "overall"}`.

---

## 10. Files a job writes

In the job folder (`<jobs dir>/<job id>/`): `job.json` (API metadata), `state.json`, `src<i>.wav` +
`.json` sidecars, speed-corrected copies `*_speed<ratio>.wav`, `src<i>.editmap.json`, `bed.wav`,
`dialogue.wav`, `rebuild_report.json`, optional `dialogue_restored*.wav` + `.report.json`, `final.wav`,
`preview_*.flac` in preview mode, `error.log` on internal errors. These are working files and can be deleted
(the API's DELETE removes them).

Next to the dialogue film (or in `output_dir`): the encoded audio, the `_stems` folder, the report JSON, and
the new MKV. The user's original files are never modified.

---

## 11. Job specification (JSON)

```json
{
  "inputs": [
    {"file": "D:/Movies/Movie (Hindi).mkv",   "track": 1, "role": "dialogue", "language": "hin"},
    {"file": "D:/Movies/Movie (Tamil).mkv",   "track": 1, "role": "donor",    "language": "tam"},
    {"file": "D:/Movies/Movie (English).mkv", "track": 2, "role": "donor",    "language": "eng"}
  ],
  "target_language": "hin",
  "output": {
    "layout": "7.1",               // "2.0" | "5.1" | "7.1" | "7.1.4"           default "7.1"
    "codec": "flac",               // "flac" | "pcm" | "eac3" | "ac3" | "stems_714"  default "flac"
    "bitrate_kbps": null,          // AC-3 / E-AC-3 only
    "mux_into": "D:/Movies/Movie (Hindi).mkv",   // a NEW MKV is written next to it
    "keep_original_audio": false,                 // true: also copy the film's own audio tracks into it
    "follow_input": null,                         // codec "match": input whose format to follow (null: dialogue)
    "output_dir": null,            // default: folder of the dialogue film
    "track_name": null,
    "keep_stems": true
  },
  "upmix": {"mode": "reference_guided", "fallback": "generic"},
  "dialogue_restoration": {
    "enabled": false,              // the checkbox: false = normal flow only
    "model": "audiosr-speech",     // "dsp" | "audiosr-speech" | "resemble-enhance"
    "strength": 0.5,               // 0..1
    "above_cutoff_only": true,
    "preview_seconds": null,       // e.g. 60 for an A/B preview only
    "preview_start": 0.0
  },
  "separation": {
    "enabled": false,              // neural centre clean-up checkbox: false = normal flow only
    "model": "mdx-voc-ft"          // "mdx-voc-ft" | "bs-roformer"
  },
  "quality_preset": "balanced",    // "fast" | "balanced" | "best" (reserved)
  "execution": {"where": "local", "profile": "auto", "work_dir": null, "keep_working_files": false},
  "me_source": null                // input index that supplies the music and effects (null: best-scored)
  // where: "local" | "server" | "hybrid" (hybrid = AI restoration on the configured server)
}
```

`track` is the track ID shown by inspect (mkvmerge ID for MKV, stream index otherwise). `role` may also be
`"auto"`.

---

## 12. Command-line interface

```
fusion probe                          hardware, tools, profile, warnings (JSON)
fusion inspect FILE                   MediaInfo (JSON)
fusion extract FILE -t ID [ID…] -o DIR
fusion mux SPEC.json                  MuxSpec JSON
fusion drift T1 OFF1 T2 OFF2          → {delay_ms, stretch, mkvmerge_sync}
fusion run JOB.json [-w WORK_DIR]     run a job; progress on stderr; result JSON on stdout; exit 0 if done
fusion serve [--host 127.0.0.1] [--port 8765]
fusion --version
```

Errors (`ToolError`, missing file, bad value) print `Error: …` and exit 2.

---

## 13. HTTP API

Base path `/api/v1`. OpenAPI docs at `/api/docs`. Errors are JSON `{"error": {"code", "message",
"detail"?}}` with status 403 (`forbidden_path`), 404 (`not_found`, `job_not_found`), 422 (tool errors),
401 (`unauthorized`).

**Settings** (environment variables, `api/fusion_api/settings.py`):

| Variable | Meaning | Default |
| --- | --- | --- |
| `FUSION_JOBS_DIR` | jobs and working files | `./jobs` |
| `FUSION_MEDIA_ROOTS` | allowed folders (OS path separator) | home folder; plus drive roots (Windows), `/Volumes` (macOS), `/media` and `/mnt` (Linux) |
| `FUSION_API_TOKEN` | if set, every request needs `Authorization: Bearer <token>` (or `?token=` for SSE/audio URLs) | none |
| `FUSION_SERVER` | `1` = server mode: token required (startup fails without it), uploads enabled, uploads folder added to the allowed roots | off |
| `FUSION_WEB_DIR` | built web UI | `<repo>/web/dist` |
| `FUSION_MAX_UPLOAD_GB` | upload limit | 20 |
| `FUSION_REMOTE_URL`, `FUSION_REMOTE_TOKEN` | laptop side of hybrid mode (overrides `remote.json`) | none |
| `FUSION_MODEL_DIR` | neural separation model files | `~/.audio-fusion/models` |

Every path received from a client is resolved and must sit inside an allowed root (`settings.allowed`).

**Endpoints:**

| Method and path | Body / query | Returns |
| --- | --- | --- |
| GET `/health` | – | `{ok, version}` (no auth) |
| GET `/system` | – | `hw.report()` + `tools`, `server`, `media_roots`, `version` |
| GET `/fs/list` | `?path=` (none = list roots) | `{path, parent, entries: [{name, path, dir, size?}]}`; folders first; hidden entries skipped; files limited to media extensions (.mkv .mka .mp4 .m4a .m2ts .ts .mov .ac3 .eac3 .thd .dts .flac .wav .w64 .aac .opus .mp3 .srt .ass .sup) |
| POST `/uploads` | multipart `file` | `{path, size}`; server mode only; streamed in 8 MB chunks; 413 above the limit; an existing name gets a `-<8 hex>` suffix (never overwritten) |
| GET `/dub/check` | – | `{missing: [packages], device: cpu|cuda, install}` |
| POST `/dub` | DubSpec | `{job_id}` (kind `dub`); paths checked against the allowed folders |
| GET `/jobs/{id}/lines` | – | `{status, language, speakers, lines[], layout, dialogue_channels}` |
| PATCH `/jobs/{id}/lines/{n}` | `{telugu?, speaker?, start?, end?, keep_original?}` | the line; 409 while running; a changed Telugu text sets `edited` |
| PATCH `/jobs/{id}/speakers/{sid}` | `{name}` | the speaker |
| POST `/jobs/{id}/apply` | – | creates the voices after review, or re-voices changed lines of a finished dub (409 before translation or while running) |
| GET `/jobs/{id}/lines/{n}/audio?which=original|telugu` | – | 16-bit WAV, peak 0.9: the separated original voice of the line's channels, weighted by their levels (± 0.15 s; from `dialogue.wav`,
else `dialogue.flac`, else the film) or the Telugu voice (404 until voiced) |
| POST `/jobs/{id}/cleanup` | – | `{freed_bytes}`; 409 while running; deletes working audio, keeps report, edit maps and outputs |
| POST `/remote/restore` | `{path, model, strength, above_cutoff_only}` | `{job_id}` (kind `restore`): hybrid server side; checks the model is installed first (422 `restore_unavailable`); the job restores the mono stem, outputs `{kind: "restored"}` FLAC and deletes the upload |
| GET `/settings/remote` | – | `{configured, url}` (the token is never returned) |
| PUT `/settings/remote` | `{url, token}` | tests `GET /system` on that server, then writes `<jobs dir>/remote.json`; empty url removes it; refused in server mode |
| POST `/media/autosync` | `{reference: {file, id}, track: {file, id}, seconds=600}` (20–1800) | `auto_sync` result |
| POST `/media/preview` | `{video: {file, id}, audio: {file, id}, start_s, duration_s, delay_ms}` | MP4 file (from `<jobs dir>/previews`, files older than 1 h are removed) |
| POST `/media/inspect` | `{path}` | MediaInfo |
| POST `/media/extract` | `{path, track_ids, out_dir?}` (default `<stem> - extracted` next to the file) | `{job_id}` (kind `extract`) |
| POST `/media/mux` | MuxSpec | `{job_id}` (kind `mux`) |
| POST `/media/drift` | `{t1_s, offset1_ms, t2_s, offset2_ms}` | `{delay_ms, stretch}` |
| POST `/media/propedit` | `{path, track_id, language?, name?, default?, forced?}` | `{ok}` |
| POST `/jobs` | JobSpec | `{job_id}` (kind `fusion`) |
| GET `/jobs` | – | summaries `{id, kind, title, status, progress, created}`, newest first |
| GET `/jobs/{id}` | – | `{id, kind, payload, state}` |
| POST `/jobs/{id}/cancel` | – | `{ok}` |
| POST `/jobs/{id}/resume` | – | `{ok}` (fusion jobs only) |
| DELETE `/jobs/{id}` | – | removes the job folder (409 if running); never touches films or outputs |
| GET `/jobs/{id}/events` | – | SSE: first `{"type":"snapshot","state"}`, then pipeline events; `: keep-alive` every 15 s |
| GET `/jobs/{id}/report` | – | `{sources: [{key, file, language, codec, channels, bitrate_kbps, score, is_target}], sync, rebuild (full, with blocks), mix, qc, restore, warnings}` |
| GET `/jobs/{id}/clip` | `?source=output\|original\|<src key>&start=&duration=` (0.5–30 s) | 16-bit stereo WAV for A/B listening; donors are read aligned through their edit map; peak normalised to 0.95 |
| GET `/jobs/{id}/file` | `?index=` | download `outputs[index]` |
| GET `/*` | – | the web UI (static files from `/assets`, SPA fallback to `index.html`) |

**Job manager** (`jobs.py`): job IDs `YYYYmmdd-HHMMSS-<6 hex>`; folder `<jobs dir>/<id>/job.json`
`{id, kind, payload, created, state?}`. One daemon worker thread takes job IDs from a queue. Fusion jobs run
`Pipeline` (state in `state.json`); extract and mux jobs keep a simple state `{status, progress, message,
outputs, error}` in `job.json`. Events are pushed to SSE subscribers with `loop.call_soon_threadsafe`. On
startup, jobs found `running` or `queued` are marked `interrupted` (fusion: running stages reset to
`waiting`), so they can be resumed.

---

## 14. Web UI

React 18 + TypeScript + Tailwind; built by Vite into `web/dist`, served by the API. During development
`npm run dev` proxies `/api` to `http://127.0.0.1:8765`.

**Design tokens** (`tailwind.config.js`): dark studio theme.

| Token | Value | Use |
| --- | --- | --- |
| ground | `#0A0E13` | page background |
| panel / panel2 / hover | `#111821` / `#0D131B` / `#161F2B` | cards, insets, hover |
| line / line2 | `#1B2533` / `#2A3A4F` | borders |
| ink / soft / muted | `#E6EDF5` / `#B7C3D1` / `#93A1B3` | text |
| accent | `#34D3BE` (ink `#06231F`, deep `#1D4A44`, wash `#0E1A1A`) | actions, selection, done |
| amber | `#F2B84B` (deep `#5A4520`) | only for optional AI features |
| danger | `#F3A3A3` | errors |

Fonts: Inter (text), Space Grotesk (headings, layout names) from Google Fonts. Components in `index.css`:
`.card` (rounded-2xl, border, panel, p-5), `.chip`, `.btn`, `.btn-primary`, `.btn-ghost`, `.btn-danger`
(all ≥ 44 px tall), `.field`, `.label`, `.h2`. Accessibility: labelled controls, visible focus ring in the
accent colour, 44 px touch targets, `role="progressbar"`, dialogs with `aria-modal` and Escape to close.
No Dolby logos or symbols: formats are shown as original badges and plain codec names.

**Shell** (`App.tsx`): sidebar (full width on phones) with the logo mark (rounded square with five bars),
nav links New fusion job `/`, Jobs and queue `/jobs`, Media tools `/media`, System `/system`, and a
"Running on" card (This computer / Server, profile, cores, RAM, GPU) from `GET /system`.

**Shared components** (`components/ui.tsx`): `Icon` (inline stroke SVGs), `Card`, `PageHeader`, `Bar`,
`Notice` (info/ok/warn/error), `Segmented`, **`SpeakerMap`** (300×230 SVG: room outline, screen bar,
listener dot; speakers L C R, LFE square, SL SR, BL BR, and four amber height rings; speakers not in the
selected layout drawn at 15 % opacity), **`FileBrowser`** (modal over `/fs/list`: roots, folders, media files
with sizes, up button, remembers the last folder; folder-pick mode with "Use this folder").

**Pages:**

1. **New fusion job** (`/`): step chips (Sources, Dialogue track, Output, Run). *Sources* card: "Add file"
   opens the file browser → `inspect`; table rows show file name, an audio-track dropdown
   (`#ID codec (Atmos) · N ch · kbps · lang`), editable language, a "Dialogue" radio (first file selected by
   default), remove button. *Output layout* card: four buttons 2.0 / 5.1 / 7.1 / 7.1.4 with subtitles
   (Stereo, 6, 8, 12 channels); the speaker map; a large badge of the chosen layout and a one-line note; which
   source will give placement (a source with that channel count) or a note that generic upmix will be used;
   output format select filtered by layout (FLAC for ≤ 7.1; PCM always; E-AC-3 and AC-3 for ≤ 5.1; stems for
   7.1.4); upmix method select; "Also add it to a copy of the dialogue film" checkbox; optional output folder.
   *AI dialogue restoration* card (amber): the checkbox (off by default) and, when ticked: strength slider,
   model select (AudioSR speech, Resemble Enhance, built-in harmonic restoration), "repair only above the
   cut-off", "60-second preview first" with start time, and a laptop warning when an AI model is chosen on the
   CPU profile; outside server mode a "Where the AI runs" switch (This computer / Server (hybrid)) with a note
   naming the server, or a prompt to add one on the System page (start is disabled until then).
   *Neural centre clean-up* card (amber, above restoration): checkbox off by default; when ticked a model
   select (MDX-Net Voc FT / BS-RoFormer) and a laptop speed note. In server mode the Sources card has an
   "Upload film" button (`UploadButton`: hidden file input, XHR with upload progress bar, resolves to the
   server path, then `inspect`) beside "Files on the server". Start button ("Start fusion" / "Start preview") enabled with ≥ 2 sources and a dialogue track;
   navigates to the job page.
2. **Jobs and queue** (`/jobs`): list polled every 3 s: kind chip, title, progress bar, status chip,
   created time; each row links to the job.
3. **Job detail** (`/jobs/:id`): header with layout, upmix, restoration and status chips; Cancel (while
   running), Resume (failed / cancelled / interrupted fusion jobs), Delete working files. Error and warning
   notices. *Progress* card from SSE (`EventSource`): overall percent and a stage list with status dots and
   messages. *Source tracking* card (after rebuild): legend (one colour per source; the target in light grey;
   fallback `#5A6576`), time ruler, one lane per output channel with a button per block coloured by the source
   of its sound (surround lanes show the placement source when reference-guided); centre lanes split
   top/bottom: M&E source / dialogue. Clicking a block selects it; A/B buttons play `/clip` for Output,
   Original and each donor (up to 15 s) in an `<audio>` player. Sources panel with scores and fallback
   seconds. *Quality checks* card. *Files* card listing outputs (preview files get an inline audio player; every
   output has a Download button → `/jobs/{id}/file?index=` with the token).
4. **Media tools** (`/media`): segmented tabs Extract / Combine (count) / Delay & drift. Left: track table of
   the opened file (checkbox, ID, type chip, format with channels/bitrate or resolution/fps, language, delay,
   default) and "Add selected to Combine". Extract tab: selected tracks, output folder, Extract button
   (creates an extract job). Combine tab: ordered list of collected tracks from any files, each with language,
   track name, delay (ms, negative allowed), default checkbox, move up and remove; output file; Create MKV
   (creates a mux job). Each audio item has **Auto-sync delay** (reference = an audio track from the video's
   file, else the first other audio track; fills the delay and shows the note). **Check sync before creating**
   panel: audio select, start seconds, **Preview 10 s** → `<video>` player with the MP4 blob. In server mode
   an "Upload from this device" button sits beside "Files on the server". Delay & drift tab: two time/offset pairs → `/media/drift` result.
5. **AI dubbing (Telugu)** (`/dub`): notice with the install command when `/dub/check` reports missing
   packages. Cards: 1 Film (pick or upload; audio tracks as radio rows, English/Hindi preselected); 2 Languages
   (Detect / English / Hindi → Telugu); 3 How it runs (Let me review the lines / Fully automatic); 4 Part of the
   film (Only a part, default 10:00–12:00 / Whole film; min:sec fields); for 5.1/7.1/7.1.4 tracks "Look for
   voices in": Every channel (recommended, default) / Centre only (faster), with an explanation listing the
   channels; 5 Speed and fit (Faster (laptop) /
   Best (GPU / server); slider "Fastest a Telugu line may be spoken" 1.00–1.40, default 1.25; CPU time
   estimate (6 + 1.5·(channels−1)) to (12 + 3·(channels−1)) min per film minute); 6 Output (format, bitrate for (E-)AC-3, MKV copy with Telugu track and
   subtitles, keep original audio as a second track). Start → job page.
   **Job page for dubs:** chips (language → Telugu, part or whole, review/automatic, status); the same stage
   list; the **Lines** card (`DubLines`): speaker chips with editable names; filters All / Needs attention
   (failed or too long) / Edited; search; one row per line: #, times, duration, speaker select, edited chip,
   a chip with the line's voice channels (e.g. "L C", "C SL", "R"), fit note (Fits / Shorter than the
   original / Too long: shorten the Telugu / Kept in the original language) with speed, a "Keep original
   (don't dub)" checkbox (hides the Telugu box), Original and Telugu
   play buttons, the source text, the Telugu in an editable `lang="te"` text area (saved on blur), "Other
   translations" to pick from. Button **Create Telugu voices** (status review) or **Re-voice changed lines**
   (after edits). Telugu uses "Noto Sans Telugu", "Nirmala UI", "Gautami", "Vani".
6. **System** (`/system`): hardware, profile, tools (missing ones in red), server token field (stored in
   `localStorage` with try/catch; sent as Bearer header or `?token=`), allowed folders. Outside server mode a
   *Hybrid mode server* card: address, token, "Test and save" (shows the server's profile and GPU) or Remove.

---

## 15. Tests and the synthetic test film

`scripts/make_test_set.py OUT_DIR --seconds N` builds a film with known ground truth at 48 kHz:
- **M&E 7.1 bed:** chord progression (2 s chords, 5 harmonics, attack/decay envelopes, amplitude 0.08)
  spread over L/R (0.8), C (0.3), SL/SR (0.35), BL/BR (0.25); random broadband bursts (one per 3 s, 0.2–0.8 s,
  exponential decay) panned along the ring L → SL → BL → BR → SR → R; LFE = 400-sample moving average of
  effects + music × 0.6; independent noise 0.004 on every channel.
- **Dialogue** per language (seeds 1, 2, 3): harmonic voice (24 partials, f0 = 140 + 40·sin + 15·sin Hz)
  times a syllable envelope (~4 Hz), in phrases of 1.5–4 s with 0.8–2.5 s pauses, plus fricative noise.
- **Versions:** `movie_tamil.mkv` 7.1 FLAC (reference timing); `movie_hindi.mkv` 5.1 E-AC-3 192 kbps,
  250 ms late, 2.5 s cut out at 53 % of the length; `movie_english.mkv` 5.1 AC-3 448 kbps, PAL speed-up
  (resampled by 23.976/25); `movie_german.mkv` 5.1 AC-3 448 kbps, dialogue seed 4, **pitch-corrected PAL**
  (`rubberband=tempo=25/23.976`, Tamil timing); `movie_hindi_truehd.mkv`: the Hindi mix as Dolby TrueHD 5.1 (lossless); `movie_tamil_dts.mkv`: the Tamil mix as DTS 5.1 core 1509 kbps (FFmpeg's experimental encoder);
  `movie_hindi_panned.mkv`: the Hindi track with its
  dialogue also in the left channel from 4 s to 12 s (C 0.8, L 0.6, 50 ms ramps). Each MKV carries a black MPEG-4 video track at 23.976 fps. Also writes
  `truth_me_71.wav`, `truth_dialogue_hin.wav`, `truth.json`.

Test suite (`pytest -q`, 47 tests, builds a 30 s film once per run):
- **units:** restoration off by default; single dialogue role; 5.1 back-surround normalisation; 7.1→5.1 fold
  gains; drift maths; `xcorr_peak` and `gcc_phat` find a known lag; shared estimate removes one-off dialogue; separation off by default; separation trigger
  (`_disagreement`); remote config (file, env, bad URL, unreachable server).
- **media tools:** inspect; extract is bit-exact (compare **stream-copied packet** MD5s, not decoded audio);
  mux with delays including a negative delay (relative to the video, against the source's own delays);
  refuse to overwrite an input.
- **pipeline:** sync finds delay, cut and PAL (accept a 0 or 256-sample decoder delay), English
  `speed_fix = resample`; German `timestretch` with offsets within 10 ms; full job without
  restoration (restore skipped, QC pass/warn, 8-channel output, MKV with the new default track); restoration
  preview produces both A/B files; a missing AI backend skips restoration with a warning; resume reruns only
  the unfinished stage.
- **cross-mix:** `match_format` rules; TrueHD dialogue + DTS music-and-effects (`me_source`) → TrueHD track
  in the MKV, rebuild report quality source = the DTS file; following the DTS track → FLAC.
- **DTS:** every FFmpeg DTS profile name → kind and DTS:X flag (and Atmos for E-AC-3/TrueHD); DTS vs AC-3
  scores; 6.1 decoded to 7.1 with the back centre split; a fusion job with a DTS 5.1 source (scored above
  E-AC-3 192 kbps).
- **dub (`tests/test_dub.py`, stand-in models from `tests/dub_fakes.py`: band-split separator,
  transcript from the known lines, three Telugu candidates of different lengths, a voice that sings the
  reference's pitch for exactly the requested time; real MFCC speaker fallback):** Telugu numbers and
  aksharas; `plan_length` limits; full dub (times, speakers, untouched LFE/surrounds, voice pitch per actor,
  level per channel for C-only, L+C, C+SL and R-only lines, every channel identical outside the dubbed lines,
  original voice gone, SRT); review pause → edit + keep-original → apply (the kept
  line identical to the original) → only the edited line re-voiced on a second edit; range (only lines inside, outside identical); API flow (review,
  edit line and speaker, line audio, apply, automatic clean-up keeping `dialogue.flac` and voices, edit and apply
  again after clean-up).
- **API:** health/system/fs-list and path guard (403 outside roots); inspect + fusion job + report + clips;
  extract task; auto-sync (Tamil ≈ +250 ms) and preview MP4; server mode: token required, two uploads with the
  same name kept apart, `/remote/restore` with the built-in model and download of the FLAC.

---

## 16. Deployment (Docker, CI)

- `docker/Dockerfile.cpu`: Node 22 stage builds the UI; `python:3.12-slim` with `ffmpeg mkvtoolnix`,
  non-root user `fusion`, `FUSION_SERVER=1`, `FUSION_JOBS_DIR=/data/jobs`, `FUSION_MEDIA_ROOTS=/data/media`,
  port 8765, `fusion serve --host 0.0.0.0`.
- `docker/Dockerfile.gpu`: same on `nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04` with Python 3.11,
  PyTorch cu124 and the AudioSR extra.
- `docker/compose.yaml`: CPU image, `FUSION_API_TOKEN` from `.env` (required), upload limit 40 GB,
  `./data:/data`, restart unless stopped.
- `.github/workflows/ci.yml`: on push and pull request; matrix Ubuntu, Windows, macOS with Python 3.12;
  installs FFmpeg + MKVToolNix (apt / brew / choco, adds `C:\Program Files\MKVToolNix` to PATH);
  `pip install -e ".[dev]"`, `ruff check .`, `pytest -q`; separate job builds the web UI with Node 22.
- **Repository format:** the Git repository must use the standard **SHA-1** object format; GitHub Actions
  cannot check out SHA-256 repositories.

---

## 17. Known limits and roadmap

- **Centre channel when every dub talks at the same moment:** cross-version estimation cannot separate
  simultaneous dialogue well (≈ 5 dB SNR on the synthetic test). The optional neural clean-up helps a little
  on synthetic audio; its real benefit must be checked on real films. It is slow on a CPU (≈ 3–4× the film
  length on a Core i5).
- **Replaced music or rebuilt effects** in a dub: those segments fall back to the original target mix
  (shown as fallback in the report).
- **Pitch-corrected PAL** sources are time-stretched back; cut placement is coarser (≈ 0.2 s) than for
  resampled sources, and they never supply exact-phase subtraction.
- **Dolby Digital Plus 7.1, TrueHD and Atmos** encoding need Dolby-licensed encoders; FFmpeg's E-AC-3
  encoder stops at 5.1. AUDIO FUSION exports 7.1.4 stems for licensed tools. Dolby marks are trademarks of
  Dolby Laboratories; the project is not affiliated with Dolby and uses no Dolby logos.
- A licensed-encoder plug-in slot is planned.
- **AI dubbing:** the real models (Whisper, IndicTrans2, IndicF5) were not run in the development
  workspace (Hugging Face was not reachable there); the pipeline is tested with stand-ins. Check on real
  clips: IndicF5 cloning from an English reference (its training covers Indian languages only), translation
  naturalness (sentence-level MT, no film context), Telugu speaking rate (6.5 aksharas/s assumed), and
  separation quality on music-heavy scenes. Video lip movement is not changed (timing only). Overlapping
  speakers in one line get one voice. CPU only below 4 GB of GPU memory.
- AI restoration models are slow on a laptop CPU: preview there, full films on an NVIDIA GPU or server.

---

## 18. Rebuilding this project from scratch

Build in this order; each step has a check that proves it works.

1. **Scaffold:** `pyproject.toml` (package dirs `engine/` and `api/`, entry point `fusion`), requirements
   files, ruff/pytest config, CI. *Check:* `pip install -r requirements.txt` then `fusion --version`.
2. **tools.py, layouts.py, jobspec.py, hw.py** as in §8.1–8.4. *Check:* `fusion probe` prints hardware and
   tool versions.
3. **mkvtools** (§8.13). *Check:* inspect lists tracks; extract matches packet MD5s; mux with a −200 ms
   delay shifts the other tracks instead.
4. **audio/io.py** (§8.5) with RF64 float intermediates. *Check:* decode a 5.1 E-AC-3 and a 7.1 FLAC track;
   levels look like audio (not ±0.5 noise).
5. **make_test_set.py** (§15). *Check:* three MKVs with known delay, cut and PAL speed-up.
6. **sync.py** (§8.7), exactly in the step order given. *Check:* offsets within 2 samples of the truth, the
   cut within 50 ms, English detected as `pal_to_film`.
7. **analyze.py** (§8.6). *Check:* lossless 7.1 scores highest, 192 kbps E-AC-3 lowest.
8. **rebuild.py** (§8.8). *Check:* against `truth_me_71.wav` (map target time to truth time with the Tamil
   edit map, including the fractional offset): copied channels > 60 dB SNR; reference-guided back surrounds
   beat generic upmix.
9. **mix.py, encode.py, qc.py** (§8.10–8.12). **restore/** (§8.9). **separate/** (§8.9a): *Check:* with
   the separator on, centre M&E SNR is not worse than without it. **remote.py** (§8.9b): *Check:* run a second
   instance with `FUSION_SERVER=1 FUSION_API_TOKEN=…`, set `FUSION_REMOTE_URL`, run a job with
   `where: "hybrid"` and the `dsp` model: restore stage reports `where: "server"`.
10. **pipeline.py and cli.py** (§9, §12). *Check:* `fusion run examples/job.json` (with your paths)
    finishes with QC pass and a new MKV.
11. **API** (§13). *Check:* API tests pass; SSE streams stage events.
12. **Web UI** (§14). *Check:* `npm run build` without type errors; add two files, run a job, see the
    timeline and play A/B clips.
13. **Docker and CI** (§16). *Check:* CI green on all three operating systems.
