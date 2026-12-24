import { useEffect, useMemo, useRef, useState } from "react";
import { api, clock, DubLine, DubLines as DubLinesData, lineAudioUrl } from "../api";
import { Card, Icon, Notice } from "./ui";

const COLORS = ["#34D3BE", "#5B8DEF", "#C084FC", "#F59E0B", "#F472B6", "#A3E635", "#FB7185", "#38BDF8"];
const LAYOUT_CHANNELS: Record<string, string[]> = {
  "1.0": ["C"], "2.0": ["L", "R"], "5.1": ["L", "R", "C", "LFE", "SL", "SR"],
  "7.1": ["L", "R", "C", "LFE", "BL", "BR", "SL", "SR"],
  "7.1.4": ["L", "R", "C", "LFE", "BL", "BR", "SL", "SR", "TFL", "TFR", "TBL", "TBR"],
};
const channelNames = (layout: string) => LAYOUT_CHANNELS[layout] ?? [];

const NOTE: Record<string, { text: string; cls: string }> = {
  too_long: { text: "Too long: shorten the Telugu", cls: "text-danger" },
  short: { text: "Shorter than the original", cls: "text-amber" },
  ok: { text: "Fits", cls: "text-accent" },
};

/** The numbered lines of a dubbing job: listen, edit the Telugu, change the speaker, re-voice. */
export default function DubLines({ jobId, status, onApplied }: { jobId: string; status: string; onApplied: () => void }) {
  const [data, setData] = useState<DubLinesData | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [filter, setFilter] = useState<"all" | "attention" | "edited">("all");
  const [query, setQuery] = useState("");
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [changed, setChanged] = useState(false);
  const audio = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState<string | null>(null);

  const load = () => api.dubLines(jobId).then(setData).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, [jobId, status]);

  const speakers = data?.speakers ?? {};
  const colour = (sid: string) => COLORS[(parseInt(sid.slice(1), 10) - 1) % COLORS.length];
  const editable = !["running", "queued"].includes(status);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.lines ?? []).filter((l) => {
      if (filter === "attention" && !(l.status === "failed" || l.fit?.note === "too_long")) return false;
      if (filter === "edited" && !l.edited) return false;
      return !q || l.source.toLowerCase().includes(q) || l.telugu.includes(query.trim()) || String(l.id) === q;
    });
  }, [data, filter, query]);

  function play(l: DubLine, which: "original" | "telugu") {
    if (!audio.current) return;
    const key = `${l.id}-${which}`;
    if (playing === key) { audio.current.pause(); setPlaying(null); return; }
    audio.current.src = lineAudioUrl(jobId, l.id, which, l.status + l.telugu);
    audio.current.play().catch(() => setErr(which === "telugu" ? "This line has no Telugu voice yet" : "Cannot play this line"));
    setPlaying(key);
  }

  async function save(l: DubLine) {
    const text = drafts[l.id];
    if (text === undefined || text.trim() === l.telugu) return;
    try {
      const upd = await api.editLine(jobId, l.id, { telugu: text });
      setData((d) => d && { ...d, lines: d.lines.map((x) => (x.id === l.id ? upd : x)) });
      setDrafts(({ [l.id]: _, ...rest }) => rest);
      setChanged(true);
    } catch (e: any) { setErr(e.message); }
  }

  async function setSpeaker(l: DubLine, sid: string) {
    try {
      const upd = await api.editLine(jobId, l.id, { speaker: sid });
      setData((d) => d && { ...d, lines: d.lines.map((x) => (x.id === l.id ? upd : x)) });
      setChanged(true);
    } catch (e: any) { setErr(e.message); }
  }

  async function setKeep(l: DubLine, keep: boolean) {
    try {
      const upd = await api.editLine(jobId, l.id, { keep_original: keep });
      setData((d) => d && { ...d, lines: d.lines.map((x) => (x.id === l.id ? upd : x)) });
      setChanged(true);
    } catch (e: any) { setErr(e.message); }
  }

  async function rename(sid: string, name: string) {
    try {
      await api.editSpeaker(jobId, sid, name);
      setData((d) => d && { ...d, speakers: { ...d.speakers, [sid]: { ...d.speakers[sid], name } } });
    } catch (e: any) { setErr(e.message); }
  }

  async function apply() {
    setBusy(true); setErr(null);
    try {
      for (const l of data?.lines ?? []) if (drafts[l.id] !== undefined) await save(l);
      await api.applyDub(jobId);
      setChanged(false);
      onApplied();
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }

  if (!data) return err ? <Notice tone="error">{err}</Notice> : null;
  if (!data.lines.length) return null;
  const attention = data.lines.filter((l) => l.status === "failed" || l.fit?.note === "too_long").length;
  const pending = Object.keys(drafts).length > 0;

  return (
    <Card title={`Lines · ${data.lines.length} numbered from the ${data.language === "hi" ? "Hindi" : data.language === "en" ? "English" : "original"} dialogue`}
      actions={editable && (status === "review" || changed || pending) ? (
        <button className="btn-primary" disabled={busy} onClick={apply}><Icon name="mic" />{busy ? "Starting…" : status === "review" ? "Create Telugu voices" : "Re-voice changed lines"}</button>
      ) : undefined}>
      {err && <Notice tone="error">{err}</Notice>}
      {status === "review" && <Notice tone="warn"><Icon name="alert" />Read through the Telugu. Fix any line by typing in it (it is kept exactly as you write it), set the right speaker, then press Create Telugu voices.</Notice>}

      <div className="flex flex-wrap gap-2">
        {Object.entries(speakers).map(([sid, sp]) => (
          <span key={sid} className="flex items-center gap-2 rounded-lg border border-line px-2.5 py-1.5 text-[13px]">
            <span className="h-2.5 w-2.5 rounded-full" style={{ background: colour(sid) }} />
            <input aria-label={`Name of ${sid}`} className="w-28 bg-transparent text-ink outline-none" defaultValue={sp.name}
              disabled={!editable} onBlur={(e) => e.target.value !== sp.name && rename(sid, e.target.value)} />
            <span className="text-muted">{sp.lines} lines</span>
          </span>
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <div className="flex gap-1 rounded-lg border border-line p-1 text-[13px]">
          {([["all", "All"], ["attention", `Needs attention (${attention})`], ["edited", "Edited"]] as const).map(([v, label]) => (
            <button key={v} className={`rounded-md px-2.5 py-1 ${filter === v ? "bg-hover text-ink" : "text-soft"}`} onClick={() => setFilter(v)}>{label}</button>
          ))}
        </div>
        <input className="field max-w-[260px] !min-h-[36px]" placeholder="Search words or line number" value={query} onChange={(e) => setQuery(e.target.value)} />
      </div>

      <audio ref={audio} onEnded={() => setPlaying(null)} className="hidden" />
      <ol className="flex flex-col gap-2">
        {shown.map((l) => {
          const note = l.keep_original ? { text: "Kept in the original language", cls: "text-soft" }
            : l.status === "failed" ? { text: (l.error || "Not voiced") + " · original voice kept", cls: "text-danger" }
            : l.fit?.note ? NOTE[l.fit.note] : null;
          const chans = (data.layout && l.levels?.length) ? channelNames(data.layout).filter((_, i) => (l.levels[i] ?? 0) > 0) : [];
          return (
            <li key={l.id} className="flex flex-col gap-2 rounded-lg bg-panel2 px-3 py-2.5" style={{ borderLeft: `3px solid ${colour(l.speaker)}` }}>
              <div className="flex flex-wrap items-center gap-2 text-[12.5px] text-muted">
                <b className="text-ink">#{l.id}</b>
                <span>{clock(l.start)} – {clock(l.end)} ({l.duration.toFixed(1)} s)</span>
                <select aria-label="Speaker" className="rounded border border-line bg-panel px-1.5 py-0.5 text-[12.5px] text-ink" value={l.speaker} disabled={!editable}
                  onChange={(e) => setSpeaker(l, e.target.value)}>
                  {Object.entries(speakers).map(([sid, sp]) => <option key={sid} value={sid}>{sp.name}</option>)}
                </select>
                {l.edited && <span className="chip !py-0">edited</span>}
                {chans.length > 0 && <span className="chip !py-0" title="Channels this voice is in; the Telugu goes back into the same ones">{chans.join(" ")}</span>}
                {note && <span className={note.cls}>{note.text}{l.fit?.speed && l.fit.speed !== 1 ? ` · ${l.fit.speed.toFixed(2)}×` : ""}</span>}
                <span className="ml-auto flex gap-1.5">
                  <button className="btn-ghost !min-h-[32px] !px-2.5 text-[12.5px]" onClick={() => play(l, "original")}><Icon name="play" size={14} />{playing === `${l.id}-original` ? "Stop" : "Original"}</button>
                  <button className="btn-ghost !min-h-[32px] !px-2.5 text-[12.5px]" disabled={l.status !== "voiced"} onClick={() => play(l, "telugu")}><Icon name="play" size={14} />{playing === `${l.id}-telugu` ? "Stop" : "Telugu"}</button>
                </span>
              </div>
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="text-sm text-soft">{l.source}</div>
                <label className="flex items-center gap-1.5 text-[12.5px] text-muted" title="For songs or lines that should stay as they are">
                  <input type="checkbox" className="accent-accent" checked={l.keep_original} disabled={!editable} onChange={(e) => setKeep(l, e.target.checked)} />
                  Keep original (don't dub)
                </label>
              </div>
              {!l.keep_original && <textarea lang="te" aria-label={`Telugu for line ${l.id}`} rows={Math.max(1, Math.ceil((drafts[l.id] ?? l.telugu).length / 70))}
                className="field !min-h-0 resize-y py-1.5 text-[15px] leading-relaxed"
                value={drafts[l.id] ?? l.telugu} disabled={!editable}
                onChange={(e) => setDrafts((d) => ({ ...d, [l.id]: e.target.value }))}
                onBlur={() => save(l)} />}
              {l.candidates.length > 1 && editable && (
                <details className="text-[12.5px] text-muted">
                  <summary className="cursor-pointer">Other translations ({l.candidates.length - 1})</summary>
                  <div className="mt-1.5 flex flex-col gap-1">
                    {l.candidates.filter((c) => c !== l.telugu).map((c) => (
                      <button key={c} className="rounded px-2 py-1 text-left text-[14px] text-soft hover:bg-hover" onClick={() => setDrafts((d) => ({ ...d, [l.id]: c }))}>{c}</button>
                    ))}
                  </div>
                </details>
              )}
            </li>
          );
        })}
      </ol>
    </Card>
  );
}
