import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, DubSpec, fileName, matchFormat, MediaInfo, parseClock } from "../api";
import { Card, FileBrowser, Icon, Notice, PageHeader, Segmented, UploadButton } from "../components/ui";

const LANG: Record<string, string> = { en: "English", eng: "English", hi: "Hindi", hin: "Hindi", te: "Telugu", tel: "Telugu" };

export default function Dub({ system }: { system: Record<string, any> | null }) {
  const nav = useNavigate();
  const [info, setInfo] = useState<MediaInfo | null>(null);
  const [track, setTrack] = useState<number | null>(null);
  const [browse, setBrowse] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [check, setCheck] = useState<{ missing: string[]; device: string; install: string } | null>(null);
  const [lang, setLang] = useState<DubSpec["source_language"]>("auto");
  const [mode, setMode] = useState<DubSpec["mode"]>("review");
  const [part, setPart] = useState<"whole" | "part">("part");
  const [from, setFrom] = useState("10:00");
  const [to, setTo] = useState("12:00");
  const [quality, setQuality] = useState<"fast" | "best">("fast");
  const [speedup, setSpeedup] = useState(1.25);
  const [codec, setCodec] = useState<DubSpec["output"]["codec"]>("match");
  const [kbps, setKbps] = useState(640);
  const [muxInto, setMuxInto] = useState(true);
  const [keepOrig, setKeepOrig] = useState(true);
  const [voicesIn, setVoicesIn] = useState<"all" | "centre">("all");

  useEffect(() => { api.dubCheck().then(setCheck).catch(() => setCheck(null)); }, []);

  async function open(path: string) {
    setErr(null);
    try {
      const i = await api.inspect(path);
      const audio = i.tracks.filter((t) => t.type === "audio");
      if (!audio.length) throw new Error("This file has no audio track");
      setInfo(i);
      const pick = audio.find((t) => ["en", "eng", "hi", "hin"].includes(t.language ?? "")) ?? audio[0];
      setTrack(pick.id);
      const l = pick.language ?? "";
      setLang(l.startsWith("en") ? "en" : l.startsWith("hi") ? "hi" : "auto");
    } catch (e: any) { setErr(e.message); }
  }

  const audio = info?.tracks.filter((t) => t.type === "audio") ?? [];
  const hasVideo = !!info?.tracks.some((t) => t.type === "video");
  const sel = audio.find((t) => t.id === track);
  const range = part === "part" ? { start_s: parseClock(from), end_s: parseClock(to) } : null;
  const rangeBad = !!range && (range.start_s === null || range.end_s === null || range.end_s! <= range.start_s!);
  const ready = !!info && track !== null && !rangeBad && !busy;
  const laptop = system?.profile?.name === "laptop_cpu" || check?.device === "cpu";
  const minutes = range && !rangeBad ? (range.end_s! - range.start_s!) / 60 : (info?.duration_s ?? 0) / 60;
  const sepChannels = voicesIn === "centre" ? 1 : Math.max(1, (sel?.channels ?? 2) - ((sel?.channels ?? 2) >= 6 ? 1 : 0));
  const perMin = [6 + 1.5 * (sepChannels - 1), 12 + 3 * (sepChannels - 1)];

  async function start() {
    if (!info || track === null) return;
    setBusy(true); setErr(null);
    const spec: DubSpec = {
      input: { file: info.file, track },
      source_language: lang,
      mode,
      range: range && !rangeBad ? { start_s: range.start_s!, end_s: range.end_s } : null,
      models: { asr: quality === "fast" ? "medium" : "large-v3-turbo", translation: quality === "fast" ? "indictrans2-dist" : "indictrans2-1b", tts: "indicf5", separation: "mdx-voc-ft" },
      fit: { max_speedup: speedup, max_slowdown: 0.85, overflow_s: 0.4 },
      dialogue_channels: voicesIn,
      output: { codec, bitrate_kbps: codec === "eac3" || codec === "ac3" ? kbps : null, mux_into: muxInto && hasVideo ? info.file : null, keep_original_audio: keepOrig, keep_stems: true },
      keep_working_files: false,
    };
    try {
      const r = await api.createDub(spec);
      nav(`/jobs/${r.job_id}`);
    } catch (e: any) { setErr(e.message); setBusy(false); }
  }

  return (
    <div className="mx-auto flex max-w-[1100px] flex-col gap-6">
      <PageHeader title="AI dubbing to Telugu"
        subtitle={<span className="text-sm text-soft">English or Hindi dialogue becomes Telugu in each actor's own voice. Music and effects stay exactly as they are; every line goes back to the same time and the same speakers.</span>} />

      {check && check.missing.length > 0 && (
        <Notice tone="warn"><Icon name="alert" /><span>Dubbing needs a one-time install on this computer: <code className="rounded bg-panel2 px-1.5 py-0.5">{check.install}</code> (in the project folder, with <code>.venv</code> active). Models then download on first use, about 3 GB, and work offline after that.</span></Notice>
      )}
      {err && <Notice tone="error">{err}</Notice>}

      <Card title="1 · Film" actions={
        <div className="flex flex-wrap gap-2">
          {system?.server && <UploadButton label="Upload film" onUploaded={open} />}
          <button className="btn-ghost" onClick={() => setBrowse(true)}><Icon name="folder" />{info ? "Choose another" : system?.server ? "Files on the server" : "Choose film or audio"}</button>
        </div>}>
        {!info ? <p className="text-sm text-muted">Pick the film (MKV/MP4) or an audio file with the English or Hindi dialogue.</p> : (
          <div className="flex flex-col gap-3">
            <div className="text-sm"><b>{fileName(info.file)}</b> <span className="text-muted">· {info.duration_s ? `${Math.round(info.duration_s / 60)} min` : ""}{hasVideo ? " · has video" : ""}</span></div>
            <div className="flex flex-col gap-2">
              {audio.map((t) => (
                <label key={t.id} className={`flex min-h-[44px] cursor-pointer items-center gap-3 rounded-lg border px-3 ${t.id === track ? "border-accent bg-hover" : "border-line"}`}>
                  <input type="radio" name="dubtrack" className="accent-accent" checked={t.id === track} onChange={() => setTrack(t.id)} />
                  <span className="text-sm">Track {t.id} · {LANG[t.language ?? ""] ?? t.language ?? "unknown language"} · {t.codec}{t.spatial ? ` + ${t.spatial}` : ""} {t.channels} ch{t.bitrate_kbps ? ` · ${t.bitrate_kbps} kbps` : ""}{t.name ? ` · ${t.name}` : ""}</span>
                </label>
              ))}
            </div>
            {sel && (sel.channels ?? 0) >= 6 && (
              <div className="flex flex-col gap-2 pt-1">
                <Segmented label="Look for voices in" value={voicesIn} onChange={setVoicesIn}
                  options={[{ value: "all", label: "Every channel (recommended)" }, { value: "centre", label: "Centre only (faster)" }]} />
                <div className="text-xs leading-relaxed text-muted">{voicesIn === "all"
                  ? `Voices are found in every channel (${sel.channels === 8 ? "L, R, C, side and back surrounds" : sel.channels === 12 ? "L, R, C, surrounds and the 4 height channels" : "L, R, C and both surrounds"}; never LFE). Each Telugu line goes back into exactly the channels its original voice was in, at the same level. The original voice is removed only while a line is dubbed; music, effects and everything else stay exactly as they were.`
                  : "Only the centre channel is dubbed. A voice in another channel (for example someone speaking off-screen from the left) stays in the original language."}</div>
              </div>
            )}
          </div>
        )}
      </Card>

      <div className="grid gap-6 md:grid-cols-2">
        <Card title="2 · Languages">
          <Segmented label="Dialogue language in the film" value={lang} onChange={setLang}
            options={[{ value: "auto", label: "Detect" }, { value: "en", label: "English" }, { value: "hi", label: "Hindi" }]} />
          <div className="text-sm text-soft">Dubbed into: <b className="text-ink">Telugu</b></div>
        </Card>

        <Card title="3 · How it runs">
          <Segmented label="Before the voices are made" value={mode} onChange={setMode}
            options={[{ value: "review", label: "Let me review the lines" }, { value: "auto", label: "Fully automatic" }]} />
          <p className="text-xs leading-relaxed text-muted">{mode === "review"
            ? "Stops after translation. You see every numbered line with its time, speaker, original words and Telugu; fix any line, rename speakers, then press Create Telugu voices."
            : "Runs to the end without stopping. You can still edit lines afterwards and re-voice only those."}</p>
        </Card>

        <Card title="4 · Part of the film">
          <Segmented label="Dub" value={part} onChange={setPart}
            options={[{ value: "part", label: "Only a part (try first)" }, { value: "whole", label: "Whole film" }]} />
          {part === "part" && (
            <div className="flex flex-wrap gap-3">
              <label className="label">From (min:sec)<input className="field w-28" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
              <label className="label">To (min:sec)<input className="field w-28" value={to} onChange={(e) => setTo(e.target.value)} /></label>
            </div>
          )}
          {rangeBad && <div className="text-xs text-danger">Write times like 10:00 and make the end later than the start.</div>}
          <p className="text-xs text-muted">Outside the chosen part the film keeps its original sound.</p>
        </Card>

        <Card title="5 · Speed and fit">
          <Segmented label="Models" value={quality} onChange={setQuality}
            options={[{ value: "fast", label: "Faster (laptop)" }, { value: "best", label: "Best (GPU / server)" }]} />
          <label className="label">Fastest a Telugu line may be spoken: {speedup.toFixed(2)}×
            <input type="range" min={1} max={1.4} step={0.05} value={speedup} onChange={(e) => setSpeedup(Number(e.target.value))} className="accent-accent" />
          </label>
          <p className="text-xs text-muted">Each Telugu line starts where the original line starts and is fitted to end where it ends (lip timing). A line that would need more speed-up is marked for you to shorten.</p>
          {laptop && minutes > 0 && (
            <div className="text-xs text-amber">On this computer the models run on the CPU: expect roughly {Math.max(1, Math.round(minutes * perMin[0]))}–{Math.max(2, Math.round(minutes * perMin[1]))} minutes for {Math.round(minutes)} min of film, most of it for the Telugu voices.</div>
          )}
        </Card>
      </div>

      <Card title="6 · Output">
        <div className="flex flex-wrap items-end gap-4">
          <label className="label">Format
            <select className="field" value={codec} onChange={(e) => setCodec(e.target.value as typeof codec)}>
              <option value="match">Same kind as the film's track{sel ? ` → ${matchFormat(sel.codec, sel.bitrate_kbps, sel.channels ?? 2).label}` : ""} (recommended)</option>
              <option value="flac">Lossless FLAC, same channels as the film</option>
              <option value="truehd">Dolby TrueHD, lossless (up to 5.1)</option>
              <option value="eac3">E-AC-3 (Dolby Digital Plus compatible), up to 5.1</option>
              <option value="ac3">AC-3 (Dolby Digital compatible), up to 5.1</option>
              <option value="pcm">PCM WAV, 24-bit</option>
            </select>
          </label>
          {(codec === "eac3" || codec === "ac3") && (
            <label className="label">Bitrate
              <select className="field" value={kbps} onChange={(e) => setKbps(Number(e.target.value))}>
                {(codec === "ac3" ? [448, 640] : [448, 640, 768, 1024]).map((k) => <option key={k} value={k}>{k} kbps</option>)}
              </select>
            </label>
          )}
        </div>
        {hasVideo && (
          <div className="flex flex-col gap-1">
            <label className="flex min-h-[44px] items-center gap-3 text-sm text-soft">
              <input type="checkbox" className="h-5 w-5 accent-accent" checked={muxInto} onChange={(e) => setMuxInto(e.target.checked)} />
              Make a copy of the film with the Telugu track (MKV, video not re-encoded) and Telugu subtitles
            </label>
            {muxInto && (
              <label className="flex min-h-[44px] items-center gap-3 pl-8 text-sm text-soft">
                <input type="checkbox" className="h-5 w-5 accent-accent" checked={keepOrig} onChange={(e) => setKeepOrig(e.target.checked)} />
                Keep the original audio as a second track
              </label>
            )}
          </div>
        )}
        <div className="flex justify-end">
          <button className="btn-primary" disabled={!ready} onClick={start}><Icon name="mic" />{busy ? "Starting…" : "Start dubbing"}</button>
        </div>
      </Card>

      <FileBrowser open={browse} onClose={() => setBrowse(false)} onPick={(p) => { setBrowse(false); open(p); }} title="Choose a film or audio file" />
    </div>
  );
}
