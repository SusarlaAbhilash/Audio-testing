import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, clipUrl, downloadUrl, eventsUrl, fileName, formatTime, JobState, withToken } from "../api";
import { Bar, Card, Icon, Notice, PageHeader } from "../components/ui";
import { STATUS } from "./Jobs";
import DubLines from "../components/DubLines";

const PALETTE = ["#34D3BE", "#5B8DEF", "#C084FC", "#F59E0B", "#F472B6"];
const FALLBACK = "#5A6576";

export default function JobDetail() {
  const { id = "" } = useParams();
  const nav = useNavigate();
  const [kind, setKind] = useState<string>("fusion");
  const [payload, setPayload] = useState<any>(null);
  const [state, setState] = useState<JobState | null>(null);
  const [report, setReport] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [freed, setFreed] = useState<number | null>(null);
  const [sel, setSel] = useState<{ start: number; end: number; channel: string } | null>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState<string | null>(null);

  const refresh = useCallback(() => {
    api.job(id).then((j) => { setKind(j.kind); setPayload(j.payload); setState(j.state); }).catch((e) => setErr(e.message));
  }, [id]);

  useEffect(() => {
    refresh();
    const es = new EventSource(eventsUrl(id));
    es.onmessage = (m) => {
      const ev = JSON.parse(m.data);
      if (ev.type === "snapshot") setState(ev.state);
      else if (ev.type === "stage") setState((s) => s ? { ...s, progress: ev.overall, stages: { ...(s.stages ?? {}), [ev.stage]: { label: ev.label, status: ev.status, progress: ev.progress, message: ev.message } } } : s);
      else if (ev.type === "progress") setState((s) => s ? { ...s, progress: ev.progress } : s);
      else if (ev.type === "job") refresh();
    };
    return () => es.close();
  }, [id, refresh]);

  useEffect(() => {
    if (kind === "fusion" && state?.stages?.rebuild?.status === "done") api.report(id).then(setReport).catch(() => undefined);
  }, [id, kind, state?.stages?.rebuild?.status, state?.status]);

  const status = state?.status ?? "queued";
  const running = status === "running" || status === "queued";
  const rebuild = report?.rebuild;
  const sources: any[] = report?.sources ?? [];
  const colorOf = useMemo(() => {
    const m: Record<string, string> = {};
    let i = 0;
    for (const s of sources) {
      const label = `${s.language ?? s.key} (${fileName(s.file)})`;
      m[label] = s.is_target ? "#C9D3DF" : PALETTE[i++ % PALETTE.length];
    }
    return m;
  }, [sources]);

  const duration = rebuild?.blocks?.length ? rebuild.blocks[rebuild.blocks.length - 1].end_s : 0;
  const channels: string[] = rebuild?.blocks?.[0] ? Object.keys(rebuild.blocks.find((b: any) => b.method === "rebuild")?.channels ?? {}) : [];

  function play(source: string) {
    if (!sel || !audioRef.current) return;
    audioRef.current.src = clipUrl(id, source, sel.start, Math.min(15, sel.end - sel.start));
    audioRef.current.play().catch(() => undefined);
    setPlaying(source);
  }

  const title = kind === "fusion"
    ? `${fileName(payload?.inputs?.find((i: any) => i.role === "dialogue")?.file ?? id)} · ${payload?.output?.layout ?? ""} ${payload?.output?.codec?.toUpperCase() ?? ""}`
    : kind === "dub" ? `Telugu dub · ${fileName(payload?.input?.file ?? id)}`
    : kind === "extract" ? `Extract from ${fileName(payload?.path ?? "")}` : `Combine into ${fileName(payload?.output ?? "")}`;

  return (
    <div className="mx-auto flex max-w-[1400px] flex-col gap-6">
      <PageHeader title={title}
        back={<Link to="/jobs" className="text-[13px] text-accent no-underline">← Jobs and queue</Link>}
        subtitle={kind === "fusion" && payload ? (
          <span className="flex flex-wrap gap-2 pt-1">
            <span className="chip border-accent text-accent">{payload.output.layout} · {({ "2.0": 2, "5.1": 6, "7.1": 8, "7.1.4": 12 } as Record<string, number>)[payload.output.layout]} channels</span>
            <span className="chip">{payload.upmix.mode === "reference_guided" ? "Reference-guided upmix" : "Generic upmix"}</span>
            <span className={`chip ${payload.dialogue_restoration.enabled ? "border-amber-deep text-amber" : ""}`}>AI restoration {payload.dialogue_restoration.enabled ? (payload.dialogue_restoration.preview_seconds ? "preview" : "on") : "off"}</span>
            <span className={`chip ${STATUS[status]?.cls ?? ""}`}>{STATUS[status]?.label ?? status}</span>
          </span>
        ) : kind === "dub" && payload ? (
          <span className="flex flex-wrap gap-2 pt-1">
            <span className="chip border-accent text-accent">{({ en: "English", hi: "Hindi", auto: "Detected language" } as Record<string, string>)[payload.source_language] ?? payload.source_language} → Telugu</span>
            <span className="chip">{payload.range ? `Part ${Math.floor(payload.range.start_s / 60)}:${String(Math.round(payload.range.start_s % 60)).padStart(2, "0")}–${payload.range.end_s != null ? `${Math.floor(payload.range.end_s / 60)}:${String(Math.round(payload.range.end_s % 60)).padStart(2, "0")}` : "end"}` : "Whole film"}</span>
            <span className="chip">{payload.mode === "review" ? "Review lines" : "Automatic"}</span>
            <span className={`chip ${STATUS[status]?.cls ?? ""}`}>{STATUS[status]?.label ?? status}</span>
          </span>
        ) : <span className={`chip ${STATUS[status]?.cls ?? ""}`}>{STATUS[status]?.label ?? status}</span>}
        right={
          <div className="flex gap-2.5">
            {running && <button className="btn-danger" onClick={() => api.cancel(id)}>Cancel</button>}
            {(kind === "fusion" || kind === "dub") && ["failed", "cancelled", "interrupted"].includes(status) && <button className="btn-primary" onClick={() => api.resume(id).then(refresh)}>Resume</button>}
            {(kind === "fusion" || kind === "dub") && status === "done" && !(state?.data as any)?.cleaned && (
              <button className="btn-ghost" onClick={() => api.cleanup(id).then((r) => { setFreed(r.freed_bytes); refresh(); }).catch((e) => setErr(e.message))}>Free disk space</button>
            )}
            {!running && <button className="btn-ghost" onClick={() => { if (window.confirm("Remove this job from the list? Your finished files are kept.")) api.remove(id).then(() => nav("/jobs")); }}>Remove job</button>}
          </div>
        } />
      {err && <Notice tone="error">{err}</Notice>}
      {(() => {
        const cleaned = (state?.data as any)?.cleaned as { bytes?: number } | undefined;
        if (freed === null && !cleaned) return null;
        const bytes = freed ?? cleaned?.bytes ?? 0;
        return <Notice tone="ok">Working files removed{bytes ? ` (${(bytes / 1e9).toFixed(1)} GB freed)` : ""}. {kind === "dub" ? "The lines, voices and soundtrack needed to edit lines later are kept." : "Compare clips are now read from your original films and the finished file, so keep those where they are."}</Notice>;
      })()}
      {state?.error && <Notice tone="error"><Icon name="alert" /><span><b>{state.error.message}</b>{state.error.stderr ? <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap text-xs opacity-80">{state.error.stderr}</pre> : null}</span></Notice>}
      {(state?.warnings ?? []).map((w) => <Notice key={w} tone="warn"><Icon name="alert" />{w}</Notice>)}

      <div className="flex flex-wrap items-start gap-6">
        <Card className="max-w-[440px] flex-[1_1_320px]" title="Progress" actions={<span className="font-display text-[22px] font-bold text-accent">{Math.round(state?.progress ?? 0)}%</span>}>
          <Bar value={state?.progress ?? 0} />
          {(kind === "fusion" || kind === "dub") && (
            <ol className="flex flex-col">
              {Object.entries(state?.stages ?? {}).map(([k, s]) => (
                <li key={k} className="flex items-center gap-3 border-b border-[#18212D] px-1 py-2.5 last:border-0">
                  <span className={`inline-flex h-[22px] w-[22px] shrink-0 items-center justify-center rounded-full text-xs font-bold ${s.status === "done" ? "bg-accent text-accent-ink" : s.status === "running" ? "border-2 border-accent text-accent" : s.status === "failed" ? "border-2 border-danger text-danger" : "border-2 border-line2 text-muted"}`}>
                    {s.status === "done" ? "✓" : s.status === "running" ? "•" : s.status === "failed" ? "!" : ""}
                  </span>
                  <span className={`flex-1 text-sm ${s.status === "waiting" || s.status === "skipped" ? "text-muted" : "text-ink"}`}>{s.label}</span>
                  <span className="max-w-[150px] truncate text-right text-[12.5px] text-muted">{s.status === "running" ? (s.message || `${Math.round(s.progress)}%`) : s.status === "skipped" ? (s.message || "Skipped") : s.status === "done" ? "Done" : ""}</span>
                </li>
              ))}
            </ol>
          )}
        </Card>

        <div className="flex min-w-0 flex-[999_1_560px] flex-col gap-4">
          {kind === "dub" && ["review", "done", "failed", "cancelled", "interrupted", "running", "queued"].includes(status) && (state?.stages as any)?.translate?.status === "done" && (
            <DubLines jobId={id} status={status} onApplied={refresh} />
          )}
          {kind === "fusion" && (
            <Card title="Source tracking · where every channel comes from"
              actions={<div className="flex flex-wrap gap-3.5 text-[12.5px] text-soft">
                {Object.entries(colorOf).map(([k, c]) => <span key={k} className="inline-flex items-center gap-1.5"><span className="h-3 w-3 rounded-[3px]" style={{ background: c }} />{k}</span>)}
                <span className="inline-flex items-center gap-1.5"><span className="h-3 w-3 rounded-[3px]" style={{ background: FALLBACK }} />Original fallback</span>
              </div>}>
              {!rebuild && <Notice>The timeline appears when the rebuild stage finishes.</Notice>}
              {rebuild && (
                <>
                  <div className="overflow-x-auto">
                    <div className="flex min-w-[520px] flex-col gap-2">
                      <div className="flex justify-between pl-[52px] text-[11.5px] text-muted">
                        {[0, 0.2, 0.4, 0.6, 0.8, 1].map((f) => <span key={f}>{formatTime(f * duration)}</span>)}
                      </div>
                      {channels.map((ch) => (
                        <div key={ch} className="flex items-center gap-3">
                          <span className="w-10 text-right text-[12.5px] font-semibold text-soft">{ch}</span>
                          <div className="relative h-[26px] flex-1 overflow-hidden rounded bg-[#223042]">
                            {rebuild.blocks.map((b: any, i: number) => {
                              const srcs: string[] = b.channels?.[ch] ?? [b.quality_source];
                              const from = b.method === "fallback" ? null : (ch !== "C" && srcs[srcs.length - 1] === b.placement_source && b.placement_source ? b.placement_source : b.quality_source);
                              const isSel = sel && sel.start === b.start_s && sel.channel === ch;
                              return (
                                <button key={i} title={`${formatTime(b.start_s)}–${formatTime(b.end_s)} · ${b.method === "fallback" ? "original kept" : `sound: ${b.quality_source}${b.placement_source ? `, placement: ${b.placement_source}` : ""}`}`}
                                  aria-label={`${ch} ${formatTime(b.start_s)} to ${formatTime(b.end_s)}`}
                                  onClick={() => setSel({ start: b.start_s, end: b.end_s, channel: ch })}
                                  className={`absolute top-0 h-full border-r border-[#0A0E13] ${isSel ? "outline outline-2 outline-white" : ""}`}
                                  style={{ left: `${(b.start_s / duration) * 100}%`, width: `${((b.end_s - b.start_s) / duration) * 100}%`, background: ch === "C" && b.method !== "fallback" ? `linear-gradient(${colorOf[from ?? ""] ?? FALLBACK} 50%, #C9D3DF 50%)` : (from ? colorOf[from] : FALLBACK) }} />
                              );
                            })}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                  <div className="text-xs text-muted">Centre lanes show the music-and-effects source (top) and your dialogue (bottom). Click any block to compare it.</div>
                  <div className="flex flex-wrap gap-3">
                    <div className="flex flex-[1_1_220px] flex-col gap-2.5 rounded-xl border border-line bg-panel2 p-3.5">
                      <span className="text-[12.5px] text-muted">{sel ? `Compare ${formatTime(sel.start)} – ${formatTime(Math.min(sel.end, sel.start + 15))}` : "Select a block on the timeline to compare"}</span>
                      <div className="flex flex-wrap gap-2">
                        <button className={playing === "output" ? "btn-primary" : "btn-ghost"} disabled={!sel || status !== "done"} onClick={() => play("output")}><Icon name="play" size={14} />Output</button>
                        <button className={playing === "original" ? "btn-primary" : "btn-ghost"} disabled={!sel} onClick={() => play("original")}><Icon name="play" size={14} />Original</button>
                        {sources.filter((s) => !s.is_target).map((s) => (
                          <button key={s.key} className={playing === s.key ? "btn-primary" : "btn-ghost"} disabled={!sel} onClick={() => play(s.key)}><Icon name="play" size={14} />{s.language ?? s.key}</button>
                        ))}
                      </div>
                      <audio ref={audioRef} controls className="w-full" onEnded={() => setPlaying(null)} />
                    </div>
                    <div className="flex flex-[1_1_220px] flex-col gap-1.5 rounded-xl border border-line bg-panel2 p-3.5 text-[13px]">
                      <span className="text-[12.5px] text-muted">Sources</span>
                      {sources.map((s) => (
                        <div key={s.key} className="flex items-center justify-between gap-2">
                          <span className="truncate">{s.language ?? s.key} · {s.codec} {s.channels} ch{s.is_target ? " · dialogue" : ""}</span>
                          <span className="text-muted">{s.score ? `${Math.round(s.score.score)}/100` : ""}</span>
                        </div>
                      ))}
                      {rebuild.fallback_seconds > 0 && <span className="pt-1 text-xs text-muted">{rebuild.fallback_seconds} s kept as the original mix.</span>}
                    </div>
                  </div>
                </>
              )}
            </Card>
          )}

          {report?.qc && (
            <Card title="Quality checks" actions={<span className={`chip ${report.qc.overall === "pass" ? "border-accent-deep text-accent" : report.qc.overall === "warn" ? "border-amber-deep text-amber" : "text-danger"}`}>{report.qc.overall}</span>}>
              <ul className="flex flex-col gap-2 text-sm">
                {report.qc.checks.map((c: any) => (
                  <li key={c.check} className="flex flex-wrap items-center gap-3">
                    <span className={`w-14 text-xs font-semibold uppercase ${c.status === "pass" ? "text-accent" : c.status === "warn" ? "text-amber" : "text-danger"}`}>{c.status}</span>
                    <span className="font-medium">{c.check}</span><span className="text-muted">{c.detail}</span>
                  </li>
                ))}
              </ul>
            </Card>
          )}

          {(state?.outputs?.length ?? 0) > 0 && (
            <Card title={status === "done" ? "Finished files" : "Files"}>
              <ul className="flex flex-col gap-2 text-[13px]">
                {state!.outputs.map((o, i) => (
                  <li key={o.file} className="flex flex-wrap items-center gap-3 rounded-lg bg-panel2 px-3 py-2.5">
                    <span className="chip">{o.kind.replace(/_/g, " ")}</span>
                    <span className="min-w-0 flex-1 break-all">{o.file}</span>
                    {o.kind.startsWith("preview") && <audio controls preload="none" src={withToken(`/api/v1/jobs/${id}/file?index=${i}`)} className="h-9" />}
                    <a className="btn-ghost !min-h-[36px]" href={downloadUrl(id!, i)} download={fileName(o.file)}><Icon name="down" size={16} />Download</a>
                  </li>
                ))}
              </ul>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
