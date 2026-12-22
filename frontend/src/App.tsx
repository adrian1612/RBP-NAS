import { useCallback, useEffect, useState } from "react";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { faHardDrive, faRotate, faCircleCheck, faCircleExclamation } from "@fortawesome/free-solid-svg-icons";
import type { Drive } from "./types";

function formatBytes(bytes: number | null) {
  if (bytes === null || !Number.isFinite(bytes) || bytes < 0) return "Unknown size";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "GB", "TB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

function statusLabel(status: Drive["status"]) {
  if (status === "mounted") return "Mounted";
  if (status === "protected") return "Protected volume";
  return "Not mounted";
}

export default function App() {
  const [drives, setDrives] = useState<Drive[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadDrives = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const response = await fetch("/api/drives");
      if (!response.ok) throw new Error("Inventory unavailable");
      const data = await response.json() as { drives: Drive[] };
      setDrives(data.drives);
    } catch {
      setError("Can't connect to the NAS service. Check that the backend is running.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void loadDrives(); }, [loadDrives]);

  return (
    <main className="min-h-screen bg-slate-50">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-5xl items-center justify-between px-5 py-5">
          <div className="flex items-center gap-3">
            <div className="rounded-xl bg-slate-900 p-3 text-white"><FontAwesomeIcon icon={faHardDrive} /></div>
            <div><h1 className="text-lg font-bold tracking-tight">RBP-NAS</h1><p className="text-xs text-slate-500">Storage manager</p></div>
          </div>
          <span className="rounded-full bg-emerald-50 px-3 py-1 text-xs font-medium text-emerald-700">Local network</span>
        </div>
      </header>
      <section className="mx-auto max-w-5xl px-5 py-8">
        <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
          <div><p className="text-sm font-medium text-sky-700">OVERVIEW</p><h2 className="mt-1 text-2xl font-bold text-slate-900">Connected drives</h2><p className="mt-1 text-sm text-slate-500">View storage connected to your Raspberry Pi.</p></div>
          <button onClick={() => void loadDrives()} disabled={loading} className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-semibold text-slate-700 shadow-sm hover:bg-slate-50 disabled:opacity-50">
            <FontAwesomeIcon icon={faRotate} spin={loading} /> Refresh
          </button>
        </div>
        {error && <div role="alert" className="mb-4 flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800"><FontAwesomeIcon icon={faCircleExclamation} />{error}</div>}
        {loading ? <p role="status" className="rounded-xl border border-slate-200 bg-white p-8 text-center text-sm text-slate-500">Scanning connected drives…</p> :
          drives.length === 0 ? <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center"><FontAwesomeIcon icon={faHardDrive} className="text-3xl text-slate-400" /><h3 className="mt-3 font-semibold text-slate-800">No partitions found</h3><p className="mt-1 text-sm text-slate-500">Connect a USB drive, then refresh this page.</p></div> :
          <div className="grid gap-4 md:grid-cols-2">
            {drives.map((drive, index) => <article key={drive.uuid ?? drive.path ?? index} className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
              <div className="flex items-start justify-between gap-3">
                <div className="flex items-center gap-3"><div className="rounded-lg bg-slate-100 p-3 text-slate-700"><FontAwesomeIcon icon={faHardDrive} /></div><div><h3 className="font-semibold text-slate-900">{drive.label || drive.model || drive.name || "Unnamed drive"}</h3><p className="text-xs text-slate-500">{drive.path || "Device path unavailable"}</p></div></div>
                <span className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium ${drive.status === "mounted" ? "bg-emerald-50 text-emerald-700" : drive.status === "protected" ? "bg-amber-50 text-amber-700" : "bg-slate-100 text-slate-600"}`}>
                  {drive.status === "mounted" ? <FontAwesomeIcon icon={faCircleCheck} /> : null}{statusLabel(drive.status)}
                </span>
              </div>
              <dl className="mt-5 grid grid-cols-2 gap-4 border-t border-slate-100 pt-4 text-sm">
                <div><dt className="text-xs text-slate-500">Capacity</dt><dd className="mt-1 font-medium">{formatBytes(drive.size_bytes)}</dd></div>
                <div><dt className="text-xs text-slate-500">Filesystem</dt><dd className="mt-1 font-medium">{drive.filesystem || "Unknown"}</dd></div>
                <div><dt className="text-xs text-slate-500">Mount point</dt><dd className="mt-1 break-all font-medium">{drive.mountpoints.join(", ") || "—"}</dd></div>
                <div><dt className="text-xs text-slate-500">UUID</dt><dd className="mt-1 break-all font-mono text-xs">{drive.uuid || "Unavailable"}</dd></div>
              </dl>
            </article>)}
          </div>}
        <p className="mt-6 text-xs text-slate-400">Drive detection is read-only. Protected volumes are excluded from future storage actions.</p>
      </section>
    </main>
  );
}
