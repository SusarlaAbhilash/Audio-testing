import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, fileName, JobSpec, MediaInfo } from "../api";
import { Card, FileBrowser, Icon, Notice, PageHeader, Segmented, SpeakerMap, UploadButton } from "../components/ui";

type Layout = JobSpec["output"]["layout"];
type Codec = JobSpec["output"]["codec"];
type Row = { info: MediaInfo; track: number; dialogue: boolean; language: string };

const LAYOUTS: { value: Layout; name: string; sub: string; note: string }[] = [
  { value: "2.0", name: "2.0", sub: "Stereo", note: "Stereo. Dialogue sits in the phantom centre between L and R." },
  { value: "5.1", name: "5.1", sub: "6 channels", note: "Dialogue in C. Surrounds and LFE taken from the best-quality track." },
  { value: "7.1", name: "7.1", sub: "8 channels", note: "Dialogue in C. Side and back placement mapped from a 7.1 reference when you add one." },
  { value: "7.1.4", name: "7.1.4", sub: "12 channels", note: "Adds 4 height channels by upmix, for licensed Atmos or DTS:X encoding as stems or WAV." },
];

const CODECS: { value: Codec; label: string; layouts: Layout[] }[] = [
  { value: "flac", label: "Lossless FLAC, all channels (recommended)", layouts: ["2.0", "5.1", "7.1"] },
  { value: "pcm", label: "PCM WAV, 24-bit, all channels", layouts: ["2.0", "5.1", "7.1", "7.1.4"] },
  { value: "eac3", label: "E-AC-3 (Dolby Digital Plus compatible), up to 5.1", layouts: ["2.0", "5.1"] },
  { value: "ac3", label: "AC-3 (Dolby Digital compatible), up to 5.1", layouts: ["2.0", "5.1"] },
  { value: "stems_714", label: "12 mono stems for licensed Atmos or DTS:X encoding", layouts: ["7.1.4"] },
];

export default function NewJob({ system }: { system: Record<string, any> | null }) {
  const nav = useNavigate();
  const [rows, setRows] = useState<Row[]>([]);
  const [browse, setBrowse] = useState(false);
  const [browseOut, setBrowseOut] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [layout, setLayout] = useState<Layout>("7.1");
  const [codec, setCodec] = useState<Codec>("flac");
  const [upmix, setUpmix] = useState<"reference_guided" | "generic">("reference_guided");
  const [muxInto, setMuxInto] = useState(true);
  const [keepOrig, setKeepOrig] = useState(false);
  const [keepWork, setKeepWork] = useState(false);
  const [kbps, setKbps] = useState(640);
  const [outDir, setOutDir] = useState<string>("");
  const [restore, setRestore] = useState(false);
  const [model, setModel] = useState<JobSpec["dialogue_restoration"]["model"]>("audiosr-speech");
  const [strength, setStrength] = useState(50);
  const [aboveCut, setAboveCut] = useState(true);
  const [preview, setPreview] = useState(true);
  const [previewStart, setPreviewStart] = useState(60);
  const [separate, setSeparate] = useState(false);
  const [sepModel, setSepModel] = useState<JobSpec["separation"]["model"]>("mdx-voc-ft");
  const [where, setWhere] = useState<"local" | "hybrid">("local");
  const [remote, setRemote] = useState<{ configured: boolean; url: string | null } | null>(null);
  useEffect(() => { if (system && !system.server) api.remoteSettings().then(setRemote).catch(() => setRemote(null)); }, [system]);

  const laptop = system?.profile?.name === "laptop_cpu";
  const allowedCodecs = CODECS.filter((c) => c.layouts.includes(layout));
  const lay = LAYOUTS.find((l) => l.value === layout)!;
  const placementRef = rows.find((r) => r.info.tracks.find((t) => t.id === r.track)?.channels === ({ "2.0": 2, "5.1": 6, "7.1": 8, "7.1.4": 12 } as const)[layout]);

  const pickLayout = (l: Layout) => {
    setLayout(l);
    if (!CODECS.find((c) => c.value === codec)?.layouts.includes(l)) setCodec(CODECS.find((c) => c.layouts.includes(l))!.value);
  };

  async function addFile(path: string) {
    setErr(null);
    try {
      const info = await api.inspect(path);
      const audio = info.tracks.filter((t) => t.type === "audio");
      if (!audio.length) { setErr(`${fileName(path)} has no audio tracks.`); return; }
      setRows((r) => [...r, { info, track: audio[0].id, dialogue: r.length === 0, language: audio[0].language ?? "" }]);
    } catch (e: any) { setErr(e.message); }
  }

  const dialogueRow = rows.find((r) => r.dialogue);
  const ready = rows.length >= 2 && !!dialogueRow;

  async function start() {
    if (!dialogueRow) return;
    setBusy(true); setErr(null);
    const spec: JobSpec = {
      inputs: rows.map((r) => ({ file: r.info.file, track: r.track, role: r.dialogue ? "dialogue" : "donor", language: r.language || null })),
      target_language: dialogueRow.language || null,
      output: { layout, codec, bitrate_kbps: codec === "eac3" || codec === "ac3" ? kbps : null, keep_original_audio: keepOrig, mux_into: muxInto && codec !== "stems_714" ? dialogueRow.info.file : null, output_dir: outDir || null, keep_stems: true },
      upmix: { mode: upmix },
      dialogue_restoration: {
        enabled: restore, model, strength: strength / 100, above_cutoff_only: aboveCut,
        preview_seconds: restore && preview ? 60 : null, preview_start: previewStart,
      },
      separation: { enabled: separate, model: sepModel },
      quality_preset: "balanced",
      execution: { where: restore && where === "hybrid" ? "hybrid" : system?.server ? "server" : "local", profile: "auto", keep_working_files: keepWork },
    };
    try { const { job_id } = await api.createJob(spec); nav(`/jobs/${job_id}`); }
    catch (e: any) { setErr(e.message); setBusy(false); }
  }

  const steps = useMemo(() => [
    { n: 1, label: "Sources", done: rows.length >= 2 },
    { n: 2, label: "Dialogue track", done: !!dialogueRow },
    { n: 3, label: "Output", done: ready },
    { n: 4, label: "Run", done: false },
  ], [rows.length, dialogueRow, ready]);

  return (
    <div className="mx-auto flex max-w-[1400px] flex-col gap-6">
      <PageHeader title="New fusion job" subtitle="Dialogue from your language, sound and placement from your best tracks."
        right={<span className="chip border-accent-deep text-accent">{system?.server ? "Server" : "This computer"}</span>} />
      <ol aria-label="Steps" className="-mt-2 flex flex-wrap gap-2">
        {steps.map((s) => <li key={s.n} className={`chip ${s.done ? "border-accent text-accent" : ""}`}>{s.n} · {s.label}</li>)}
      </ol>

      <div className="flex flex-wrap items-start gap-6">
        <div className="flex min-w-0 flex-[1_1_520px] flex-col gap-4">
          <Card title="Sources" actions={<div className="flex flex-wrap gap-2">{system?.server && <UploadButton label="Upload film" onUploaded={addFile} />}<button className="btn-ghost" onClick={() => setBrowse(true)}><Icon name="plus" />{system?.server ? "Files on the server" : "Add file"}</button></div>}>
            {rows.length === 0 && (
              <Notice>Add every language version of the same film: the one whose dialogue you want, and the others whose sound you want to use. Two or more are needed.</Notice>
            )}
            {rows.length > 0 && (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[520px] border-collapse text-[13px]">
                  <thead><tr className="text-left text-muted">
                    <th className="px-2.5 py-2 font-medium">File</th><th className="px-2.5 py-2 font-medium">Audio track</th>
                    <th className="px-2.5 py-2 font-medium">Language</th><th className="px-2.5 py-2 font-medium">Dialogue</th><th className="sr-only">Remove</th>
                  </tr></thead>
                  <tbody>
                    {rows.map((r, i) => {
                      const audio = r.info.tracks.filter((t) => t.type === "audio");
                      return (
                        <tr key={r.info.file + i} className="border-t border-line align-top">
                          <td className="px-2.5 py-3"><div className="font-semibold">{fileName(r.info.file)}</div><div className="mt-0.5 text-xs text-muted">{r.info.duration_s ? `${Math.round(r.info.duration_s / 60)} min` : ""}</div></td>
                          <td className="px-2.5 py-3">
                            <select aria-label="Audio track" className="field !min-h-[40px] min-w-[230px]" value={r.track}
                              onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, track: Number(e.target.value) } : x))}>
                              {audio.map((t) => <option key={t.id} value={t.id}>#{t.id} {t.codec}{t.spatial ? ` + ${t.spatial}` : t.atmos ? " (Atmos)" : ""} · {t.channels} ch{t.bitrate_kbps ? ` · ${Math.round(t.bitrate_kbps)} kbps` : ""}{t.language ? ` · ${t.language}` : ""}</option>)}
                            </select>
                          </td>
                          <td className="px-2.5 py-3"><input aria-label="Language" className="field !min-h-[40px] w-24" value={r.language} placeholder="hin"
                            onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, language: e.target.value } : x))} /></td>
                          <td className="px-2.5 py-3"><input type="radio" name="dialogue" aria-label="Use this track's dialogue" className="h-5 w-5 accent-accent" checked={r.dialogue}
                            onChange={() => setRows(rows.map((x, j) => ({ ...x, dialogue: j === i })))} /></td>
                          <td className="px-2.5 py-3"><button className="btn-ghost !min-h-[36px] !px-2" aria-label="Remove" onClick={() => setRows(rows.filter((_, j) => j !== i))}><Icon name="x" /></button></td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {rows.length > 0 && <Notice tone="info">The engine scores every track's sound quality and syncs them automatically when the job starts. Speed differences (PAL), delays and cut scenes are handled.</Notice>}
          </Card>
        </div>

        <div className="flex min-w-0 flex-[1_1_440px] flex-col gap-4">
          <Card title="Output layout">
            <div className="grid grid-cols-4 gap-2.5">
              {LAYOUTS.map((l) => (
                <button key={l.value} type="button" aria-pressed={layout === l.value} onClick={() => pickLayout(l.value)}
                  className={`flex min-h-[44px] flex-col gap-2 rounded-xl bg-panel p-3.5 text-left ${layout === l.value ? "border-[1.5px] border-accent" : "border border-[#223042]"}`}>
                  <span className="font-display text-[22px] font-bold">{l.name}</span>
                  <span className="text-[11.5px] text-muted">{l.sub}</span>
                </button>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-4 rounded-xl border border-line bg-panel2 p-4">
              <SpeakerMap layout={layout} />
              <div className="flex flex-[1_1_180px] flex-col gap-2.5">
                <div className="inline-flex items-baseline gap-2 self-start rounded-lg border-[1.5px] border-accent bg-accent/10 px-3.5 py-2">
                  <span className="font-display text-[28px] font-bold text-accent">{lay.name}</span><span className="text-xs text-[#B9F1E8]">{lay.sub}</span>
                </div>
                <div className="text-[13px] leading-relaxed text-soft">{lay.note}</div>
                {upmix === "reference_guided" && rows.length > 0 && (
                  <div className="text-xs text-muted">{placementRef ? `Placement map: ${fileName(placementRef.info.file)}` : `No ${layout} source added: generic upmix will be used.`}</div>
                )}
              </div>
            </div>
            <label className="label">Output format
              <select className="field" value={codec} onChange={(e) => setCodec(e.target.value as Codec)}>
                {allowedCodecs.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
              </select>
            </label>
            {(codec === "eac3" || codec === "ac3") && (
              <label className="label">Bitrate
                <select className="field" value={codec === "ac3" ? Math.min(kbps, 640) : kbps} onChange={(e) => setKbps(Number(e.target.value))}>
                  {(codec === "ac3" ? [448, 640] : [448, 640, 768, 1024]).map((k) => <option key={k} value={k}>{k} kbps</option>)}
                </select>
              </label>
            )}
            {(() => {
              const secs = rows.find((r) => r.dialogue)?.info.duration_s;
              if (!secs) return null;
              const ch = { "2.0": 2, "5.1": 6, "7.1": 8, "7.1.4": 12 }[layout];
              const rate = codec === "flac" ? ch * 420 : codec === "pcm" ? ch * 1152 : codec === "stems_714" ? 12 * 1152 : Math.min(kbps, codec === "ac3" ? 640 : 1024);
              const gb = (rate * 1000 / 8) * secs / 1e9;
              return (
                <div className="text-xs leading-relaxed text-muted">
                  Expected audio size: about {gb >= 1 ? `${gb.toFixed(1)} GB` : `${Math.round(gb * 1000)} MB`}.
                  {codec === "flac" && " FLAC is lossless: it stores the decoded, mixed sound exactly, so it is larger than the compressed sources but adds no further loss. It does not add quality the sources didn't have."}
                  {(codec === "eac3" || codec === "ac3") && " Small, but it is lossy: the mix is compressed once more."}
                </div>
              );
            })()}
            <label className="label">Upmix method
              <select className="field" value={upmix} onChange={(e) => setUpmix(e.target.value as typeof upmix)}>
                <option value="reference_guided">Reference-guided (placement from your source with this layout)</option>
                <option value="generic">Generic upmix</option>
              </select>
            </label>
            <label className="flex min-h-[44px] items-center gap-3 text-sm">
              <input type="checkbox" className="h-5 w-5 accent-accent" checked={muxInto} disabled={codec === "stems_714"} onChange={(e) => setMuxInto(e.target.checked)} />
              Also add it to a copy of the dialogue film (MKV, video not re-encoded)
            </label>
            {muxInto && codec !== "stems_714" && (
              <label className="flex min-h-[44px] items-center gap-3 pl-8 text-sm text-soft">
                <input type="checkbox" className="h-5 w-5 accent-accent" checked={keepOrig} onChange={(e) => setKeepOrig(e.target.checked)} />
                Keep the film's original audio tracks too (off: only the new track)
              </label>
            )}
            <label className="flex min-h-[44px] items-center gap-3 text-sm text-soft">
              <input type="checkbox" className="h-5 w-5 accent-accent" checked={keepWork} onChange={(e) => setKeepWork(e.target.checked)} />
              Keep working files after the job (tens of GB per film; off: removed automatically, the job page still works)
            </label>
            <div className="flex items-end gap-2">
              <label className="label flex-1">Save to (optional)
                <input className="field" value={outDir} placeholder="Same folder as the dialogue film" onChange={(e) => setOutDir(e.target.value)} />
              </label>
              <button className="btn-ghost" onClick={() => setBrowseOut(true)}><Icon name="folder" />Browse</button>
            </div>
          </Card>

          <section className={`card flex flex-col gap-3.5 ${separate ? "!border-amber-deep" : ""}`}>
            <label className="flex cursor-pointer items-start gap-3.5">
              <input type="checkbox" className="mt-0.5 h-[22px] w-[22px] shrink-0 accent-amber" checked={separate} onChange={(e) => setSeparate(e.target.checked)} />
              <span className="flex flex-col gap-1">
                <span className="text-[15px] font-semibold">Neural centre clean-up <span className="chip ml-1.5 border-amber-deep text-amber">Optional · AI</span></span>
                <span className="text-[13px] leading-relaxed text-muted">Helps where the versions' centre channels disagree, for example a different mix or heavy music under the voice. Only those moments use the AI. Off: the normal flow runs unchanged.</span>
              </span>
            </label>
            {separate && (
              <div className="flex flex-col gap-3 pt-1">
                <label className="label">Separation model
                  <select className="field" value={sepModel} onChange={(e) => setSepModel(e.target.value as typeof sepModel)}>
                    <option value="mdx-voc-ft">MDX-Net Voc FT (faster, good on a CPU)</option>
                    <option value="bs-roformer">BS-RoFormer (best quality, wants a GPU)</option>
                  </select>
                </label>
                {laptop && <div className="text-[12.5px] text-amber">Slow on this computer: expect roughly 3 to 4 times the film's length on a Core i5.</div>}
              </div>
            )}
          </section>

          <section className={`card flex flex-col gap-3.5 ${restore ? "!border-amber-deep" : ""}`}>
            <label className="flex cursor-pointer items-start gap-3.5">
              <input type="checkbox" className="mt-0.5 h-[22px] w-[22px] shrink-0 accent-amber" checked={restore} onChange={(e) => setRestore(e.target.checked)} />
              <span className="flex flex-col gap-1">
                <span className="text-[15px] font-semibold">AI dialogue restoration <span className="chip ml-1.5 border-amber-deep text-amber">Optional</span></span>
                <span className="text-[13px] leading-relaxed text-muted">Rebuilds detail lost in low-bitrate dialogue. Off: the normal flow runs unchanged.</span>
              </span>
            </label>
            {restore && (
              <div className="flex flex-col gap-3 pt-1">
                <label className="label">Strength · {strength}%
                  <input type="range" min={0} max={100} value={strength} onChange={(e) => setStrength(Number(e.target.value))} className="accent-amber" />
                </label>
                <label className="label">Model
                  <select className="field" value={model} onChange={(e) => setModel(e.target.value as typeof model)}>
                    <option value="audiosr-speech">AudioSR speech (AI, best on a GPU)</option>
                    <option value="resemble-enhance">Resemble Enhance (AI)</option>
                    <option value="dsp">Built-in harmonic restoration (fast on any CPU)</option>
                  </select>
                </label>
                <label className="flex items-center gap-3 text-sm"><input type="checkbox" className="h-5 w-5 accent-amber" checked={aboveCut} onChange={(e) => setAboveCut(e.target.checked)} />Repair only above the detected cut-off (keeps the real voice)</label>
                <label className="flex items-center gap-3 text-sm"><input type="checkbox" className="h-5 w-5 accent-amber" checked={preview} onChange={(e) => setPreview(e.target.checked)} />60-second preview first (A/B before the whole film)</label>
                {preview && (
                  <label className="label">Preview starts at (seconds)
                    <input type="number" min={0} className="field w-32" value={previewStart} onChange={(e) => setPreviewStart(Number(e.target.value))} />
                  </label>
                )}
                {!system?.server && (
                  <div className="flex flex-col gap-2">
                    <Segmented label="Where the AI runs" value={where} onChange={setWhere}
                      options={[{ value: "local", label: "This computer" }, { value: "hybrid", label: "Server (hybrid)" }]} />
                    {where === "hybrid" && (remote?.configured
                      ? <div className="text-[12.5px] text-muted">Only the dialogue stem is sent to {remote.url}; everything else stays here. If the server can't be reached, the film still finishes without restoration.</div>
                      : <div className="text-[12.5px] text-amber">Add your server's address on the System page first.</div>)}
                  </div>
                )}
                {laptop && model !== "dsp" && where === "local" && <div className="text-[12.5px] text-amber">On this computer: preview recommended. A full film runs best on a GPU, the server, or hybrid mode.</div>}
              </div>
            )}
          </section>

          {err && <Notice tone="error"><Icon name="alert" />{err}</Notice>}
          <div className="flex flex-wrap items-center justify-end gap-3">
            {!ready && <span className="text-[13px] text-muted">Add at least two versions and pick the dialogue track.</span>}
            <button className="btn-primary !px-6 !text-[15px]" disabled={!ready || busy || (restore && where === "hybrid" && !remote?.configured)} onClick={start}>{busy ? "Starting…" : restore && preview ? "Start preview" : "Start fusion"}</button>
          </div>
        </div>
      </div>
      <FileBrowser open={browse} onClose={() => setBrowse(false)} onPick={addFile} title="Add a film or audio file" />
      <FileBrowser open={browseOut} onClose={() => setBrowseOut(false)} onPick={setOutDir} pickDir title="Choose the output folder" />
    </div>
  );
}
