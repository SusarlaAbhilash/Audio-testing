import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, fileName, formatTime, MediaInfo, MuxTrack, codecClass, SPATIAL_NOTE } from "../api";
import { Card, FileBrowser, Icon, Notice, PageHeader, Segmented, UploadButton } from "../components/ui";

type Tab = "extract" | "combine" | "delay";
type Item = MuxTrack & { type: string; codec: string; channels?: number | null };

const TYPE_STYLE: Record<string, string> = { audio: "border-accent-deep text-accent", video: "", subtitles: "" };

export default function MediaTools({ system }: { system: Record<string, any> | null }) {
  const nav = useNavigate();
  const [tab, setTab] = useState<Tab>("extract");
  const [info, setInfo] = useState<MediaInfo | null>(null);
  const [sel, setSel] = useState<number[]>([]);
  const [browse, setBrowse] = useState<null | "open" | "out" | "save">(null);
  const [outDir, setOutDir] = useState("");
  const [items, setItems] = useState<Item[]>([]);
  const [output, setOutput] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [drift, setDrift] = useState({ t1: 300, o1: 0, t2: 6900, o2: 0 });
  const [driftRes, setDriftRes] = useState<{ delay_ms: number; stretch: number } | null>(null);
  const [syncing, setSyncing] = useState<number | null>(null);
  const [notes, setNotes] = useState<Record<number, { tone: "ok" | "warn"; text: string }>>({});
  const [pvAudio, setPvAudio] = useState<number>(-1);
  const [pvStart, setPvStart] = useState(60);
  const [pvUrl, setPvUrl] = useState<string | null>(null);
  const [pvBusy, setPvBusy] = useState(false);

  const videoItem = items.find((t) => t.type === "video");
  const audioIdx = items.map((t, i) => (t.type === "audio" ? i : -1)).filter((i) => i >= 0);

  /** Reference for auto-sync: an audio track from the video's file, else the first other audio track. */
  function referenceFor(i: number): Item | undefined {
    const others = items.filter((t, j) => j !== i && t.type === "audio");
    return others.find((t) => videoItem && t.file === videoItem.file) ?? others[0];
  }

  async function autoSync(i: number) {
    const ref = referenceFor(i);
    if (!ref) return;
    setSyncing(i); setErr(null);
    try {
      const r = await api.autoSync({ file: ref.file, id: ref.id }, { file: items[i].file, id: items[i].id });
      setItems((cur) => cur.map((x, j) => (j === i ? { ...x, delay_ms: r.delay_ms } : x)));
      setNotes((n) => ({ ...n, [i]: r.note ? { tone: "warn", text: r.note } : { tone: "ok", text: `Delay set to ${r.delay_ms} ms (matched against ${fileName(ref.file)} #${ref.id}, confidence ${Math.round(r.confidence * 100)}%).` } }));
    } catch (e: any) { setErr(e.message); }
    setSyncing(null);
  }

  async function runPreview() {
    const ai = pvAudio >= 0 ? pvAudio : audioIdx[0];
    if (!videoItem || ai === undefined) return;
    const a = items[ai];
    setPvBusy(true); setErr(null);
    try {
      if (pvUrl) URL.revokeObjectURL(pvUrl);
      setPvUrl(await api.preview({ video: { file: videoItem.file, id: videoItem.id }, audio: { file: a.file, id: a.id }, start_s: pvStart, duration_s: 10, delay_ms: a.delay_ms }));
    } catch (e: any) { setErr(e.message); }
    setPvBusy(false);
  }

  async function open(path: string) {
    setErr(null);
    try {
      const i = await api.inspect(path);
      setInfo(i);
      setSel(i.tracks.filter((t) => t.type === "audio").map((t) => t.id));
      if (!output) setOutput(path.replace(/\.[^.\\/]+$/, "") + " - combined.mkv");
    } catch (e: any) { setErr(e.message); }
  }

  function addSelected() {
    if (!info) return;
    const add = info.tracks.filter((t) => sel.includes(t.id)).map<Item>((t) => ({
      file: info.file, id: t.id, type: t.type, codec: t.codec, channels: t.channels, language: t.language ?? null,
      name: t.name ?? null, delay_ms: 0, default: t.default,
    }));
    setItems([...items, ...add]);
    setTab("combine");
  }

  const update = (i: number, patch: Partial<Item>) => setItems(items.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const move = (i: number, d: number) => {
    const j = i + d;
    if (j < 0 || j >= items.length) return;
    const next = [...items];
    [next[i], next[j]] = [next[j], next[i]];
    setItems(next);
  };

  async function runExtract() {
    if (!info) return;
    setBusy(true); setErr(null);
    try { const { job_id } = await api.extract(info.file, sel, outDir || undefined); nav(`/jobs/${job_id}`); }
    catch (e: any) { setErr(e.message); setBusy(false); }
  }

  async function runCombine() {
    setBusy(true); setErr(null);
    try {
      const { job_id } = await api.mux({ output, tracks: items.map(({ type: _t, codec: _c, channels: _ch, ...t }) => t) });
      nav(`/jobs/${job_id}`);
    } catch (e: any) { setErr(e.message); setBusy(false); }
  }

  return (
    <div className="mx-auto flex max-w-[1400px] flex-col gap-6">
      <PageHeader title="Media tools" subtitle="Inspect, extract and combine tracks, and fix delays. Nothing is re-encoded."
        right={<Segmented label="Tool" value={tab} onChange={setTab}
          options={[{ value: "extract", label: "Extract" }, { value: "combine", label: `Combine${items.length ? ` (${items.length})` : ""}` }, { value: "delay", label: "Delay & drift" }]} />} />
      {err && <Notice tone="error"><Icon name="alert" />{err}</Notice>}

      <div className="flex flex-wrap items-start gap-6">
        <Card className="min-w-0 flex-[999_1_600px]"
          title={info ? <span className="flex flex-col gap-1"><span>{fileName(info.file)}</span><span className="text-[12.5px] font-normal text-muted">{info.duration_s ? formatTime(info.duration_s) : ""} · {info.tracks.length} tracks · {info.container}</span></span> : "Open a file"}
          actions={<div className="flex flex-wrap gap-2">{system?.server && <UploadButton label="Upload from this device" onUploaded={open} />}<button className="btn-ghost" onClick={() => setBrowse("open")}><Icon name="folder" />{info ? "Open another file" : system?.server ? "Files on the server" : "Open file"}</button></div>}>
          {!info && <Notice>Open an MKV, MP4 or M2TS file to see its tracks.</Notice>}
          {info && (
            <>
              <div className="overflow-x-auto">
                <table className="w-full min-w-[640px] border-collapse text-[13px]">
                  <thead><tr className="text-left text-muted">
                    <th className="px-2 py-2"><span className="sr-only">Select</span></th><th className="px-2 py-2 font-medium">ID</th><th className="px-2 py-2 font-medium">Type</th>
                    <th className="px-2 py-2 font-medium">Format</th><th className="px-2 py-2 font-medium">Language</th><th className="px-2 py-2 font-medium">Delay</th><th className="px-2 py-2 font-medium">Default</th>
                  </tr></thead>
                  <tbody>
                    {info.tracks.map((t) => (
                      <tr key={t.id} className="border-t border-line">
                        <td className="px-2 py-2.5"><input type="checkbox" aria-label={`Select track ${t.id}`} className="h-5 w-5 accent-accent" checked={sel.includes(t.id)}
                          onChange={(e) => setSel(e.target.checked ? [...sel, t.id] : sel.filter((x) => x !== t.id))} /></td>
                        <td className="px-2 py-2.5 text-muted">{t.id}</td>
                        <td className="px-2 py-2.5"><span className={`chip ${TYPE_STYLE[t.type] ?? ""}`}>{t.type}</span></td>
                        <td className="px-2 py-2.5"><div className="flex flex-wrap items-center gap-1.5">{t.codec}
                          {t.spatial && <span className="chip !py-0 border-amber-deep text-amber" title={SPATIAL_NOTE}>{t.spatial}</span>}
                          {t.type === "audio" && codecClass(t.codec) && <span className="chip !py-0">{codecClass(t.codec)}</span>}
                        </div><div className="mt-0.5 text-xs text-muted">
                          {t.type === "audio" ? `${t.channels} ch${t.channel_layout ? ` (${t.channel_layout})` : ""}${t.bitrate_kbps ? ` · ${Math.round(t.bitrate_kbps)} kbps` : ""}` : t.type === "video" ? `${t.width}×${t.height}${t.fps ? ` · ${fpsLabel(t.fps)} fps` : ""}` : t.name ?? ""}
                        </div></td>
                        <td className="px-2 py-2.5">{t.language ?? "—"}</td>
                        <td className="px-2 py-2.5 text-muted">{t.delay_ms ? `${t.delay_ms} ms` : "0 ms"}</td>
                        <td className="px-2 py-2.5">{t.default ? "Yes" : "No"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="flex flex-wrap gap-2">
                <button className="btn-ghost" disabled={!sel.length} onClick={addSelected}><Icon name="plus" />Add selected to Combine</button>
              </div>
            </>
          )}
        </Card>

        <div className="flex min-w-0 flex-[1_1_380px] flex-col gap-4">
          {tab === "extract" && (
            <Card title="Extract selected tracks">
              <p className="text-[13px] leading-relaxed text-soft">Saved as their original streams, bit for bit. Each track's delay and language are saved next to it so combining later keeps the timing.</p>
              <ul className="flex flex-col gap-2 text-[13px]">
                {info?.tracks.filter((t) => sel.includes(t.id)).map((t) => (
                  <li key={t.id} className="flex justify-between rounded-lg bg-panel2 px-3 py-2.5"><span>Track {t.id} · {t.type} {t.language ?? ""}</span><span className="text-muted">{t.codec}</span></li>
                ))}
              </ul>
              <div className="flex items-end gap-2">
                <label className="label flex-1">Save to
                  <input className="field" value={outDir} placeholder="Next to the file, in an 'extracted' folder" onChange={(e) => setOutDir(e.target.value)} />
                </label>
                <button className="btn-ghost" onClick={() => setBrowse("out")}><Icon name="folder" />Browse</button>
              </div>
              <button className="btn-primary !text-[15px]" disabled={!info || !sel.length || busy} onClick={runExtract}>Extract {sel.length} track{sel.length === 1 ? "" : "s"}</button>
            </Card>
          )}

          {tab === "combine" && (
            <Card title="Combine into a new MKV">
              {items.length === 0 && <Notice>Open files and use “Add selected to Combine” to collect video, audio and subtitle tracks from any of them.</Notice>}
              <ol className="flex flex-col gap-2">
                {items.map((t, i) => (
                  <li key={`${t.file}-${t.id}-${i}`} className={`flex flex-col gap-2 rounded-lg border bg-panel2 p-3 ${t.type === "audio" ? "border-accent-deep" : "border-line"}`}>
                    <div className="flex items-center gap-2 text-[13px]">
                      <span className={`chip ${TYPE_STYLE[t.type] ?? ""}`}>{t.type}</span>
                      <span className="flex-1 truncate">{fileName(t.file)} · #{t.id} · {t.codec}{t.channels ? ` ${t.channels} ch` : ""}</span>
                      <button className="btn-ghost !min-h-[32px] !px-2" aria-label="Move up" onClick={() => move(i, -1)}><Icon name="up" size={14} /></button>
                      <button className="btn-ghost !min-h-[32px] !px-2" aria-label="Remove" onClick={() => setItems(items.filter((_, j) => j !== i))}><Icon name="x" size={14} /></button>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <input className="field !min-h-[38px] w-20" aria-label="Language" placeholder="lang" value={t.language ?? ""} onChange={(e) => update(i, { language: e.target.value || null })} />
                      <input className="field !min-h-[38px] min-w-[120px] flex-1" aria-label="Track name" placeholder="Track name" value={t.name ?? ""} onChange={(e) => update(i, { name: e.target.value || null })} />
                      <label className="flex items-center gap-1.5 text-xs text-muted">Delay
                        <input type="number" className="field !min-h-[38px] w-24" aria-label="Delay in ms" value={t.delay_ms} onChange={(e) => update(i, { delay_ms: Number(e.target.value) })} />ms</label>
                      {t.type !== "video" && <label className="flex items-center gap-1.5 text-xs text-muted"><input type="checkbox" className="h-4 w-4 accent-accent" checked={!!t.default} onChange={(e) => update(i, { default: e.target.checked })} />Default</label>}
                      {t.type === "audio" && (
                        <button className="btn-ghost !min-h-[38px] !px-3 !text-xs" disabled={syncing !== null || !referenceFor(i)} onClick={() => autoSync(i)}
                          title={referenceFor(i) ? `Match against ${fileName(referenceFor(i)!.file)} #${referenceFor(i)!.id}` : "Add another audio track to match against"}>
                          {syncing === i ? "Measuring…" : "Auto-sync delay"}
                        </button>
                      )}
                    </div>
                    {notes[i] && <Notice tone={notes[i].tone}>{notes[i].text}</Notice>}
                  </li>
                ))}
              </ol>
              <div className="flex items-end gap-2">
                <label className="label flex-1">Output file
                  <input className="field" value={output} onChange={(e) => setOutput(e.target.value)} />
                </label>
              </div>
              <p className="text-xs text-muted">A negative delay moves a track earlier; the app does this by delaying the other tracks, so nothing is cut. Auto-sync compares the first 10 minutes with a reference audio track (one from the video's file if there is one).</p>
              {videoItem && audioIdx.length > 0 && (
                <div className="flex flex-col gap-2.5 rounded-xl border border-line bg-panel2 p-3.5">
                  <span className="text-[13px] font-semibold">Check sync before creating</span>
                  <div className="flex flex-wrap items-end gap-2">
                    <label className="label flex-1">Audio
                      <select className="field !min-h-[40px]" value={pvAudio >= 0 ? pvAudio : audioIdx[0]} onChange={(e) => setPvAudio(Number(e.target.value))}>
                        {audioIdx.map((i) => <option key={i} value={i}>{fileName(items[i].file)} #{items[i].id} {items[i].language ?? ""} · {items[i].delay_ms} ms</option>)}
                      </select>
                    </label>
                    <label className="label w-28">Start (s)
                      <input type="number" min={0} className="field !min-h-[40px]" value={pvStart} onChange={(e) => setPvStart(Number(e.target.value))} />
                    </label>
                    <button className="btn-ghost" disabled={pvBusy} onClick={runPreview}><Icon name="play" size={14} />{pvBusy ? "Rendering…" : "Preview 10 s"}</button>
                  </div>
                  {pvUrl && <video src={pvUrl} controls autoPlay className="w-full rounded-lg bg-black" />}
                </div>
              )}
              <button className="btn-primary !text-[15px]" disabled={!items.length || !output || busy} onClick={runCombine}>Create MKV</button>
            </Card>
          )}

          {tab === "delay" && (
            <Card title="Fix a drifting track">
              <p className="text-[13px] leading-relaxed text-soft">If a track's gap grows over the film, measure the offset at two points (in ms, positive means the audio is late). This gives the delay and stretch to enter in Combine.</p>
              <div className="grid grid-cols-2 gap-3">
                <label className="label">Point 1 time (s)<input type="number" className="field" value={drift.t1} onChange={(e) => setDrift({ ...drift, t1: Number(e.target.value) })} /></label>
                <label className="label">Point 1 offset (ms)<input type="number" className="field" value={drift.o1} onChange={(e) => setDrift({ ...drift, o1: Number(e.target.value) })} /></label>
                <label className="label">Point 2 time (s)<input type="number" className="field" value={drift.t2} onChange={(e) => setDrift({ ...drift, t2: Number(e.target.value) })} /></label>
                <label className="label">Point 2 offset (ms)<input type="number" className="field" value={drift.o2} onChange={(e) => setDrift({ ...drift, o2: Number(e.target.value) })} /></label>
              </div>
              <button className="btn-ghost" onClick={() => api.drift(drift.t1, drift.o1, drift.t2, drift.o2).then(setDriftRes).catch((e) => setErr(e.message))}>Calculate</button>
              {driftRes && <Notice tone="ok">Delay {driftRes.delay_ms} ms · stretch {driftRes.stretch.toFixed(9)}. For a 4% PAL speed difference use a fusion job instead: it resamples properly.</Notice>}
            </Card>
          )}
          <Notice>Originals are never changed. Every new file is checked for its tracks and duration before it is marked done.</Notice>
        </div>
      </div>
      <FileBrowser open={browse === "open"} onClose={() => setBrowse(null)} onPick={open} title="Open a media file" />
      <FileBrowser open={browse === "out"} onClose={() => setBrowse(null)} onPick={setOutDir} pickDir title="Choose where to save" />
    </div>
  );
}

function fpsLabel(r: string): string {
  const [a, b] = r.split("/").map(Number);
  return b ? (a / b).toFixed(3).replace(/\.?0+$/, "") : r;
}
