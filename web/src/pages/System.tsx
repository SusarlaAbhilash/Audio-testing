import { useEffect, useState } from "react";
import { api } from "../api";
import { Card, Notice, PageHeader } from "../components/ui";
import { profileName } from "../App";

export default function System() {
  const [s, setS] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [token, setToken] = useState(() => { try { return localStorage.getItem("fusion_token") ?? ""; } catch { return ""; } });
  const [rUrl, setRUrl] = useState("");
  const [rToken, setRToken] = useState("");
  const [rMsg, setRMsg] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [rBusy, setRBusy] = useState(false);
  useEffect(() => { api.system().then(setS).catch((e) => setErr(e.message)); }, []);
  useEffect(() => { api.remoteSettings().then((r) => setRUrl(r.url ?? "")).catch(() => {}); }, []);
  async function saveRemote() {
    setRBusy(true); setRMsg(null);
    try {
      const r = await api.saveRemote(rUrl, rToken);
      setRMsg(r.configured ? { tone: "ok", text: `Connected. Server profile: ${r.server_profile ?? "?"}${r.server_gpu ? ` · GPU: ${r.server_gpu}` : ""}` } : { tone: "ok", text: "Hybrid server removed." });
    } catch (e: any) { setRMsg({ tone: "error", text: e.message }); }
    setRBusy(false);
  }
  const h = s?.hardware;
  return (
    <div className="mx-auto flex max-w-[1000px] flex-col gap-6">
      <PageHeader title="System" subtitle="Hardware, tools and the performance profile used for jobs." />
      {err && <Notice tone="error">{err}</Notice>}
      {s?.warnings?.map((w: string) => <Notice key={w} tone="warn">{w}</Notice>)}
      <div className="grid gap-4 md:grid-cols-2">
        <Card title="Hardware">
          {h && <dl className="grid grid-cols-[140px_1fr] gap-y-2 text-sm">
            <dt className="text-muted">System</dt><dd>{h.os}</dd>
            <dt className="text-muted">CPU</dt><dd>{h.cpu} · {h.physical_cores} cores / {h.logical_cores} threads</dd>
            <dt className="text-muted">Memory</dt><dd>{h.ram_gb} GB</dd>
            <dt className="text-muted">GPU</dt><dd>{h.gpu ?? "None found"}</dd>
            <dt className="text-muted">Free disk</dt><dd>{h.free_disk_gb} GB (jobs folder)</dd>
          </dl>}
        </Card>
        <Card title="Performance profile">
          {s?.profile && <>
            <div className="font-display text-xl font-semibold text-accent">{profileName(s.profile.name)}</div>
            <p className="text-sm text-soft">{s.profile.note}</p>
            <div className="text-xs text-muted">Block size {s.profile.block_seconds} s · {s.profile.threads} threads</div>
          </>}
        </Card>
        <Card title="Tools">
          <ul className="flex flex-col gap-2 text-sm">
            {s && Object.entries(s.tools as Record<string, string | null>).map(([k, v]) => (
              <li key={k} className="flex gap-3"><span className={`w-24 font-medium ${v ? "text-ink" : "text-danger"}`}>{k}</span><span className="truncate text-muted">{v ?? "Not found: see README"}</span></li>
            ))}
          </ul>
        </Card>
        <Card title="Server sign-in">
          <p className="text-[13px] text-soft">Only needed when this app runs on a server with a sign-in token.</p>
          <input className="field" type="password" placeholder="Server token" value={token} onChange={(e) => setToken(e.target.value)} />
          <button className="btn-ghost" onClick={() => { try { localStorage.setItem("fusion_token", token); } catch { /* storage blocked */ } window.location.reload(); }}>Save token</button>
          <div className="text-xs text-muted">Allowed folders: {s?.media_roots?.join(", ")}</div>
        </Card>
        {s && !s.server && (
          <Card title="Hybrid mode server" className="md:col-span-2">
            <p className="text-[13px] text-soft">Run the job on this computer and send only the dialogue stem to your server for AI restoration. The server runs AUDIO FUSION with <code>FUSION_SERVER=1</code> and a token.</p>
            <div className="grid gap-3 md:grid-cols-[1fr_260px_auto] md:items-end">
              <label className="label">Server address<input className="field" placeholder="https://my-server:8000" value={rUrl} onChange={(e) => setRUrl(e.target.value)} /></label>
              <label className="label">Server token<input className="field" type="password" value={rToken} onChange={(e) => setRToken(e.target.value)} /></label>
              <button className="btn-ghost" disabled={rBusy} onClick={saveRemote}>{rBusy ? "Checking…" : rUrl ? "Test and save" : "Remove"}</button>
            </div>
            {rMsg && <Notice tone={rMsg.tone}>{rMsg.text}</Notice>}
          </Card>
        )}
      </div>
    </div>
  );
}
