import { ReactNode, useEffect, useState } from "react";
import { api, FsEntry, upload } from "../api";

export function Icon({ name, size = 18 }: { name: string; size?: number }) {
  const p = { width: size, height: size, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round" as const, strokeLinejoin: "round" as const, "aria-hidden": true };
  switch (name) {
    case "plus": return <svg {...p}><path d="M12 5v14M5 12h14" /></svg>;
    case "list": return <svg {...p}><path d="M4 6h16M4 12h10M4 18h7" /></svg>;
    case "film": return <svg {...p}><rect x="3" y="5" width="18" height="14" rx="2" /><path d="M3 10h18M8 5v14" /></svg>;
    case "cpu": return <svg {...p}><rect x="6" y="6" width="12" height="12" rx="2" /><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4" /></svg>;
    case "check": return <svg {...p}><path d="M5 12l5 5L20 7" /></svg>;
    case "folder": return <svg {...p}><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /></svg>;
    case "file": return <svg {...p}><path d="M6 3h8l4 4v14H6z" /><path d="M14 3v4h4" /></svg>;
    case "play": return <svg {...p}><path d="M7 5l12 7-12 7z" fill="currentColor" /></svg>;
    case "x": return <svg {...p}><path d="M6 6l12 12M18 6L6 18" /></svg>;
    case "up": return <svg {...p}><path d="M12 19V5M5 12l7-7 7 7" /></svg>;
    case "down": return <svg {...p}><path d="M12 5v14M5 12l7 7 7-7" /></svg>;
    case "mic": return <svg {...p}><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></svg>;
    case "alert": return <svg {...p}><path d="M12 3l10 18H2z" /><path d="M12 10v5M12 18v.5" /></svg>;
    default: return null;
  }
}

export function Card({ title, actions, children, className = "" }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card flex flex-col gap-4 ${className}`}>
      {(title || actions) && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          {title && <h2 className="h2">{title}</h2>}
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}

export function PageHeader({ title, subtitle, right, back }: { title: string; subtitle?: ReactNode; right?: ReactNode; back?: ReactNode }) {
  return (
    <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div className="flex flex-col gap-1.5">
        {back}
        <h1 className="font-display text-[28px] font-semibold leading-tight sm:text-[30px]">{title}</h1>
        {subtitle && <div className="text-sm text-muted">{subtitle}</div>}
      </div>
      {right}
    </header>
  );
}

export function Bar({ value, tone = "accent" }: { value: number; tone?: "accent" | "amber" }) {
  return (
    <div className="h-2 w-full rounded bg-[#223042]" role="progressbar" aria-valuenow={Math.round(value)} aria-valuemin={0} aria-valuemax={100}>
      <div className={`h-2 rounded ${tone === "amber" ? "bg-amber" : "bg-accent"}`} style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />
    </div>
  );
}

export function Notice({ tone = "info", children }: { tone?: "info" | "ok" | "warn" | "error"; children: ReactNode }) {
  const styles = {
    info: "border-line bg-panel2 text-soft",
    ok: "border-accent-deep bg-accent-wash text-[#B9F1E8]",
    warn: "border-amber-deep bg-[#1A160D] text-[#F5D79A]",
    error: "border-[#5B2A2A] bg-[#1A1111] text-danger",
  }[tone];
  return <div role={tone === "error" ? "alert" : undefined} className={`flex items-start gap-2.5 rounded-lg border px-3.5 py-3 text-[13px] leading-relaxed ${styles}`}>{children}</div>;
}

export function Segmented<T extends string>({ value, options, onChange, label }: { value: T; options: { value: T; label: string }[]; onChange: (v: T) => void; label: string }) {
  return (
    <div role="group" aria-label={label} className="flex gap-1 rounded-xl border border-line bg-panel p-1">
      {options.map((o) => (
        <button key={o.value} type="button" aria-pressed={value === o.value} onClick={() => onChange(o.value)}
          className={`min-h-[40px] rounded-lg px-4 text-[13px] ${value === o.value ? "bg-accent font-semibold text-accent-ink" : "font-medium text-soft hover:text-ink"}`}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

/** Speaker map: lights up the channels of the chosen layout. */
export function SpeakerMap({ layout }: { layout: string }) {
  const sets: Record<string, string[]> = {
    "2.0": ["L", "R"], "5.1": ["L", "C", "R", "LFE", "SL", "SR"],
    "7.1": ["L", "C", "R", "LFE", "SL", "SR", "BL", "BR"], "7.1.4": ["L", "C", "R", "LFE", "SL", "SR", "BL", "BR", "T"],
  };
  const on = (k: string) => (sets[layout] ?? []).includes(k) ? 1 : 0.15;
  const dot = (k: string, x: number, y: number, lx = x, ly = y + 28) => (
    <g opacity={on(k)}><circle cx={x} cy={y} r={11} fill="#34D3BE" /><text x={lx} y={ly} textAnchor="middle" fontSize={11} fill="#B7C3D1">{k}</text></g>
  );
  return (
    <svg width="300" height="230" viewBox="0 0 300 230" role="img" aria-label={`Speaker map for ${layout}`} className="max-w-full shrink-0">
      <rect x="10" y="10" width="280" height="210" rx="14" fill="none" stroke="#223042" />
      <rect x="105" y="14" width="90" height="6" rx="3" fill="#2A3A4F" />
      <circle cx="150" cy="122" r="9" fill="#223042" />
      {dot("L", 85, 44)}{dot("C", 150, 38)}{dot("R", 215, 44)}
      <g opacity={on("LFE")}><rect x="245" y="30" width="20" height="20" rx="4" fill="#34D3BE" /><text x="255" y="66" textAnchor="middle" fontSize={11} fill="#B7C3D1">LFE</text></g>
      {dot("SL", 38, 122)}{dot("SR", 262, 122)}
      {dot("BL", 85, 192, 56, 196)}{dot("BR", 215, 192, 244, 196)}
      <g opacity={on("T")} stroke="#F2B84B" strokeWidth={2} fill="none">
        <circle cx="112" cy="92" r="8" /><circle cx="188" cy="92" r="8" /><circle cx="112" cy="154" r="8" /><circle cx="188" cy="154" r="8" />
      </g>
      <text x="150" y="182" textAnchor="middle" fontSize={11} fill="#F2B84B" opacity={on("T")}>4 height</text>
    </svg>
  );
}

/** Modal file browser over the allowed folders. */
export function FileBrowser({ open, onClose, onPick, pickDir = false, title }: { open: boolean; onClose: () => void; onPick: (path: string) => void; pickDir?: boolean; title: string }) {
  const [path, setPath] = useState<string | undefined>(undefined);
  const [data, setData] = useState<{ path: string | null; parent: string | null; entries: FsEntry[] } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    setErr(null);
    api.list(path).then(setData).catch((e) => setErr(e.message));
  }, [open, path]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    if (open) window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" role="dialog" aria-modal="true" aria-label={title}>
      <div className="flex max-h-[80vh] w-full max-w-2xl flex-col gap-3 rounded-2xl border border-line bg-panel p-5">
        <div className="flex items-center justify-between gap-3">
          <h2 className="h2">{title}</h2>
          <button className="btn-ghost !min-h-[36px] !px-2.5" onClick={onClose} aria-label="Close"><Icon name="x" /></button>
        </div>
        <div className="flex items-center gap-2 text-xs text-muted">
          <button className="btn-ghost !min-h-[36px] !px-2.5" disabled={!data?.path} onClick={() => setPath(data?.parent ?? undefined)} aria-label="Up one folder"><Icon name="up" /></button>
          <span className="truncate">{data?.path ?? "Locations"}</span>
        </div>
        {err && <Notice tone="error">{err}</Notice>}
        <ul className="min-h-[200px] overflow-y-auto rounded-lg border border-line">
          {data?.entries.length === 0 && <li className="p-4 text-sm text-muted">No folders or media files here.</li>}
          {data?.entries.map((e) => (
            <li key={e.path}>
              <button className="flex min-h-[44px] w-full items-center gap-3 border-b border-line px-3 text-left text-sm hover:bg-hover"
                onClick={() => (e.dir ? setPath(e.path) : !pickDir && (onPick(e.path), onClose()))}>
                <span className={e.dir ? "text-accent" : "text-soft"}><Icon name={e.dir ? "folder" : "file"} /></span>
                <span className="flex-1 truncate">{e.name}</span>
                {e.size !== undefined && <span className="text-xs text-muted">{(e.size / 1e9).toFixed(2)} GB</span>}
              </button>
            </li>
          ))}
        </ul>
        {pickDir && (
          <div className="flex justify-end">
            <button className="btn-primary" disabled={!data?.path} onClick={() => { if (data?.path) { onPick(data.path); onClose(); } }}>Use this folder</button>
          </div>
        )}
      </div>
    </div>
  );
}

/** Server mode: pick a file on this device and upload it to the server, with progress. */
export function UploadButton({ onUploaded, label = "Upload file" }: { onUploaded: (serverPath: string) => void; label?: string }) {
  const [pct, setPct] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);
  return (
    <span className="inline-flex flex-col gap-1.5">
      <label className={`btn-ghost cursor-pointer ${pct !== null ? "pointer-events-none opacity-60" : ""}`}>
        <Icon name="up" />{pct !== null ? `Uploading ${Math.round(pct)}%` : label}
        <input type="file" className="sr-only" accept=".mkv,.mka,.mp4,.m4a,.m2ts,.ts,.mov,.ac3,.eac3,.thd,.dts,.flac,.wav,.srt,.ass,.sup"
          onChange={async (e) => {
            const f = e.target.files?.[0];
            e.target.value = "";
            if (!f) return;
            setErr(null); setPct(0);
            try { onUploaded(await upload(f, setPct)); } catch (x: any) { setErr(x.message); }
            setPct(null);
          }} />
      </label>
      {pct !== null && <Bar value={pct} />}
      {err && <span className="text-xs text-danger">{err}</span>}
    </span>
  );
}
