# AUDIO FUSION

Rebuild a film's soundtrack from several language versions of the same film:
**dialogue from the language you choose, sound quality and speaker placement from your best tracks.**

Every dubbed version of a film is built on the same music-and-effects (M&E) recording; only the
dialogue differs. AUDIO FUSION lines the versions up to within a sample, keeps what they share,
and rebuilds the soundtrack from genuine source audio. It does not invent music or effects.

For personal use with files you own.

**Full technical specification:** [PROJECT_SPEC.md](PROJECT_SPEC.md) describes every module, algorithm,
file format, API endpoint and screen in enough detail to rebuild the project from it.

## What it does

| Feature | Details |
| --- | --- |
| Automatic sync | Finds delays, PAL speed-up (25 vs 23.976 fps), 24 vs 23.976, and cut or added scenes. Sub-sample accurate. |
| Best-source rebuild | Music, effects and ambience from the best-quality track; your language's dialogue extracted from its own track. |
| Reference-guided upmix | 2.0 or 5.1 to 7.1 using a 7.1 version's real speaker placement as the map. Generic upmix only when no reference exists. |
| Optional AI dialogue restoration | A checkbox, **off by default**. Rebuilds detail lost in low-bitrate dialogue (192 kbps and similar), above the codec's cut-off only, with a 60-second A/B preview. |
| Outputs | Lossless FLAC 2.0 / 5.1 / 7.1 (default), 24-bit PCM, E-AC-3 or AC-3 up to 5.1, and 7.1.4 as 12 mono stems for licensed Atmos encoders. |
| Media tools | Inspect files, extract tracks bit for bit, combine any video with any audio into a new MKV, per-track delay (negative too), drift correction. No re-encoding. |
| Quality checks and source tracking | Sync, clipping, loudness, silent channels, and a timeline showing where every channel's sound came from, with A/B listening. |
| Local or server | The same engine and web app run on your laptop or on a server (Docker, CPU or NVIDIA GPU). |

## Quick start on Windows

1. Install **Python 3.12** from python.org (tick "Add python.exe to PATH") and **Node.js 20+** from nodejs.org.
2. Install FFmpeg and MKVToolNix (PowerShell):
   ```powershell
   winget install Gyan.FFmpeg
   winget install MoritzBunkus.MKVToolNix
   ```
   Or put `ffmpeg.exe`, `ffprobe.exe`, `mkvmerge.exe`, `mkvextract.exe` and `mkvpropedit.exe` in a `bin` folder in this repository.
3. Clone this repository and double-click **`Start AUDIO FUSION.bat`** in its folder.
   The first start installs everything (a few minutes); the app then opens at http://127.0.0.1:8765.

### Starting and stopping (Windows)

| File | What it does |
|---|---|
| `Start AUDIO FUSION.bat` | Starts the app in the background (no window to keep open) and opens the browser. If it is already running, just opens the browser. After a `git pull` it reinstalls Python packages and rebuilds the web app when needed. |
| `Stop AUDIO FUSION.bat` | Stops the app and any FFmpeg it started. If a job is still running it asks first; a stopped job shows as *interrupted* and can be started again. |

Logs are in `jobs\server.log` and `jobs\server-error.log`. Tip: right-click a `.bat` file → *Show more options* →
*Send to → Desktop (create shortcut)* to start and stop from the desktop.

`scripts\start-local.ps1` is the older all-in-one script: it installs anything missing with winget (Python,
FFmpeg, MKVToolNix, Node.js), then runs the app in the PowerShell window (close the window to stop).

## Installing with requirements.txt (any OS)

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt    # all Python libraries + the app itself (the `fusion` command)
cd web && npm install && npm run build && cd ..
fusion serve
```

FFmpeg and MKVToolNix are programs, not Python libraries, so pip cannot install them: install them as shown
above. Optional: `requirements-dev.txt` (tests) and `requirements-restore.txt` (AI restoration models).

## Quick start on macOS or Linux

```bash
brew install python ffmpeg mkvtoolnix node            # macOS
sudo apt install python3-venv ffmpeg mkvtoolnix nodejs npm   # Ubuntu / Debian
./scripts/start.sh      # starts in the background, opens the browser; logs in jobs/server.log
./scripts/stop.sh       # stops it (asks first if a job is running; --force skips the question)
```

Both take an optional port (default 8765), e.g. `./scripts/start.sh 9000`.

## Using the app

1. **New fusion job:** add every language version of the film (any order). Pick the track whose dialogue you want.
2. Choose the **output layout** (2.0, 5.1, 7.1, 7.1.4). The speaker map shows which speakers are used and which
   source gives the placement.
3. Leave **AI dialogue restoration** unticked for the normal flow. Tick it to restore low-bitrate dialogue; keep
   "60-second preview first" on to compare before processing the whole film. Choose **Server (hybrid)** to run
   only the AI part on your server (see below).
   **Neural centre clean-up** (also off by default) helps where the versions' centre channels disagree. It needs
   `pip install -r requirements-separate.txt` and is slow on a laptop CPU, so try it on a short clip first.
4. **Start fusion.** Watch each stage, then use the source-tracking timeline and the A/B buttons to compare any
   part of the result with the original and each source.
5. The result is saved next to your dialogue film: the audio file, the stems (M&E bed and dialogue), a report,
   and (if ticked) a new MKV with the new track as the default audio. **Your original files are never changed.**
6. **Media tools → Combine:** "Auto-sync delay" measures each audio track's delay against the film's own audio;
   "Preview 10 s" plays a short clip of the video with the chosen audio and delay before you create the MKV.

Sources released at PAL speed are corrected automatically, both the classic kind (pitch raised) and
pitch-corrected releases (pitch kept), which are time-stretched back.

### Disk space

While a job runs, its folder under `jobs` holds uncompressed copies of every track: tens of GB for a film.
When the job finishes these are deleted automatically (tick "Keep working files" on the New job page to keep
them). The job page keeps working: its timeline, report and compare players read short clips from your original
films and the finished file, so leave those where they are. For older jobs, press **Free disk space** on the
job page. **Remove job** takes a job off the list; your finished files are never deleted.

To keep working files off your system drive (or out of OneDrive), set `FUSION_JOBS_DIR`, e.g.
`setx FUSION_JOBS_DIR "D:\AudioFusion\jobs"`, then restart the app.

### Output size

A 640 kbps E-AC-3 track is compressed (lossy). To mix it, the app decodes it to plain audio; the result is then
saved in the format you pick. **FLAC** (default) is lossless, so it keeps the mix exactly but needs about
420 kbps per channel: roughly 1.8 GB for a 1 h 40 min 5.1 film. That size does not mean higher quality than the
sources; it means no further loss. **E-AC-3 640 kbps** gives about 470 MB for the same film, at the cost of one
more lossy compression. The New job page shows the expected size before you start.

The MKV contains the video, the new audio track and the subtitles. Tick "Keep the film's original audio tracks
too" if you also want the original audio in it.

## Cross-mixing Dolby and DTS

On **New fusion job** every track gets a number (#1, #2, …) and a **Dolby** or **DTS** badge. In the **Mix**
box choose the dialogue track, the track for **music and effects**, and which track the **output format
follows**. **Cross-mix with DTS…** (or with Dolby) adds a track of the other family and uses it for the music
and effects. With **Match the main track** (the default) the result takes the main track's format:

| Main track | Result |
|---|---|
| Dolby TrueHD | Dolby TrueHD, lossless (up to 5.1; 7.1 becomes lossless FLAC) |
| E-AC-3 / AC-3 | the same codec at 640 kbps or more (up to 5.1) |
| DTS-HD Master Audio | lossless FLAC: the same quality; DTS-HD MA itself needs a licensed DTS encoder |
| other DTS | lossless FLAC (free DTS encoding damages the bass channel) |

The format list shows the main track's family first; "Cross-format" shows the other family's options.

## DTS

Every DTS kind works as a source: DTS 5.1, DTS-ES 6.1 (turned into 7.1), DTS 96/24, DTS-HD HRA, DTS-HD Master
Audio (lossless) and DTS Express. DTS:X and DTS:X IMAX tracks are recognised and marked; the app uses their
channel bed (for example 7.1), because the height/object part needs a licensed DTS decoder. Media tools show
the exact kind of every track.

Results are written as FLAC or PCM (lossless, all channels), or as 7.1.4 stems for a licensed DTS:X or Atmos
encoder. There is no DTS output: FFmpeg's free DTS encoder damages the bass (LFE) channel, and DTS-HD MA and
DTS:X can only be made with licensed DTS software. "DTS" and "DTS:X" are trademarks of DTS, Inc.; the app
uses no DTS logos.

## AI dubbing to Telugu

Open **AI dubbing (Telugu)**, pick an English or Hindi film, and choose:
- **Let me review the lines** (stops after translation so you can fix the Telugu, rename speakers and pick
  the right speaker per line) or **Fully automatic**;
- **Only a part** (try 2 minutes first) or the whole film.

What happens: the dialogue is separated from the music and effects in each channel; the speech is
transcribed and cut into numbered lines with their start and end times; lines are grouped by speaker;
each line is translated into Telugu (the version that best fits the line's time is chosen) and spoken in
that actor's own voice, cloned from the film; each Telugu line is fitted to start and end where the
original did, matched in tone and level, and put back into the same channels (for example 5.1 centre, or
left and centre if the voice was panned, a surround, or only the right channel for an off-screen voice).
Voices are looked for in every channel except LFE ("Centre only" is a faster option). The original voice is
removed only while a line is dubbed and only in the channels that carry that actor's own voice, so music,
effects, LFE, songs and background voices (a crowd or chatter in the surrounds) stay exactly as they were.
(A background voice in the same channel as the actor, at the same moment, is partly removed with the actor.) Tick **Keep original** on any line (for example a song) to leave it undubbed. You get the Telugu track,
stems, a Telugu subtitle file and, if you like, an MKV copy of the film with the Telugu track.

Install once: `pip install -r requirements-dub.txt` (inside `.venv`). The models (about 3 GB) download the
first time and then work offline. On a laptop CPU a minute of film takes very roughly 6–12 minutes,
mostly for the Telugu voices; a GPU with 4 GB or more, or a server, is much faster.

After a dub you can still edit any line and press **Re-voice changed lines**: only those lines are made
again. Video lip movement is not changed; lines are timed to the original mouth movements.

## Command line

```bash
fusion probe                          # hardware, tools, performance profile
fusion inspect movie.mkv              # list tracks
fusion extract movie.mkv -t 1 2 -o out/
fusion mux spec.json                  # see MuxSpec in engine/fusion_engine/mkvtools/mux.py
fusion drift 300 120 6900 480         # delay and stretch from two measured offsets
fusion run examples/job.json          # run a fusion job
fusion serve                          # web app and API on http://127.0.0.1:8765 (docs at /api/docs)
```

## Hardware

The main flow is signal processing and runs on an ordinary laptop CPU. On a 2-core test machine a 73-second
7.1 job took 27 seconds, so a 2-hour film takes roughly 45 minutes there, less on a 4-core i5.
Plan for **16 GB RAM** (8 GB minimum) and about **100 GB free disk** per film being processed: films are
decoded to 32-bit float temporarily and processed in blocks, never loaded whole.

AI restoration models (AudioSR, Resemble Enhance) are slow on a CPU: use the preview on a laptop and run
whole films on an NVIDIA GPU or the server. The built-in restoration option runs fast on any CPU.
Install AI backends only if you want them:

```bash
pip install -r requirements-restore.txt
```

## Server

```bash
cd docker
echo "FUSION_API_TOKEN=$(openssl rand -hex 24)" > .env
docker compose up -d --build                 # CPU image
# GPU VM:  docker build -f docker/Dockerfile.gpu -t audio-fusion:gpu .. && docker run --gpus all ...
```

Server mode requires the token (enter it in the app's System page), accepts uploads, and only reads and writes
inside `/data`. Settings are environment variables, documented in `api/fusion_api/settings.py`.
On a server the New job and Media tools pages show **Upload** buttons, and every output has a **Download** button.

**Hybrid mode** (laptop does the work, server does only the AI restoration): run the server as above, then on
the laptop open **System → Hybrid mode server**, enter its address and token, and press *Test and save*. In a
job, tick AI dialogue restoration and pick *Server (hybrid)*. Only the dialogue stem (a mono FLAC, roughly
100–300 MB for a film) is uploaded. If the server can't be reached, the film still finishes without restoration.

## How it works

```
inspect -> decode (48 kHz float) -> score sources -> sync (speed, offsets, edit map)
        -> best-source rebuild + reference-guided upmix -> [optional AI restoration]
        -> mix and loudness match -> encode -> quality checks -> MKV mux
```

- **Sync:** onset envelopes of the dialogue-free channels, speed-ratio search, sliding normalised
  cross-correlation, cut detection, then GCC-PHAT refinement to a fraction of a sample.
- **Rebuild:** per time-frequency bin, two versions that agree in level and phase hold no dialogue there, so
  their shared sound is known exactly. Channels that are the same in every version (usually L, R, surrounds,
  LFE) are copied untouched from the best source.
- **Reference-guided upmix:** each channel's share of energy in the reference layout is applied to the
  better-sounding source.
- Every stage is checkpointed: a stopped job resumes where it left off.

## Measured on the synthetic test film

`scripts/make_test_set.py` builds a film with known ground truth (7.1 lossless, 5.1 E-AC-3 192 kbps with a delay
and a cut, 5.1 AC-3 with PAL speed-up). Results against the truth:

| Measure | Result |
| --- | --- |
| Sync offset and cut position | Within 1 sample; cut placed within 5 ms |
| PAL speed-up | Detected and corrected |
| L, R, surrounds, LFE from the lossless source | 63-84 dB SNR (bit-near copies) |
| Back surrounds from a 5.1 source, reference-guided vs generic | 6-8 dB vs 0 dB SNR; placement tracking 0.94 vs 0.78 |
| Centre channel when all three dubs talk at once | About 5 dB SNR: the hardest case, see the roadmap |

## Roadmap

- Licensed encoder plug-in slot (Dolby Digital Plus 7.1, TrueHD, Atmos). Free encoders stop at 5.1 for E-AC-3.

## Notes on formats and trademarks

AC-3, E-AC-3 and TrueHD are named here only to describe file formats. Dolby, Dolby Atmos and related marks are
trademarks of Dolby Laboratories; this project is not affiliated with or endorsed by Dolby and uses no Dolby
logos. Real Atmos (object) encoding needs Dolby's licensed tools; AUDIO FUSION can export 7.1.4 stems for them.

## Development

```bash
pip install -r requirements-dev.txt
pytest -q                     # builds a synthetic test film and runs everything
ruff check .
cd web && npm install && npm run dev    # UI with hot reload; run `fusion serve` alongside
```
