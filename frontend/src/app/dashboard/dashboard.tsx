"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import {
  type Appointment,
  type CallDetail,
  type CallSummary,
  type ClinicInfo,
  type StaffRequest,
  type TurnLatency,
  decideRequest,
  getJson,
} from "@/lib/api";

type Topic = "appointments" | "requests" | "calls";
const FALLBACK_POLL_MS = 30_000;
const JUST_BOOKED_MS = 2 * 60_000;
const TARGET_SECONDS = 1.5;
const DOCTOR_COLORS = ["var(--series-1)", "var(--series-2)", "var(--series-3)"];

/** Bumps a counter per topic when the server says that data changed (SSE), and every 30 s
 * as a fallback, so each panel knows when to refetch. */
function useLiveTopics(): { versions: Record<Topic, number>; connected: boolean } {
  const [versions, setVersions] = useState<Record<Topic, number>>({
    appointments: 0,
    requests: 0,
    calls: 0,
  });
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    const bump = (topic: Topic) => setVersions((v) => ({ ...v, [topic]: v[topic] + 1 }));
    const source = new EventSource("/api/v1/events");
    source.addEventListener("ready", () => setConnected(true));
    source.onerror = () => setConnected(false); // EventSource reconnects by itself
    for (const topic of ["appointments", "requests", "calls"] as const) {
      source.addEventListener(topic, () => bump(topic));
    }
    const poll = setInterval(() => {
      bump("appointments");
      bump("requests");
      bump("calls");
    }, FALLBACK_POLL_MS);
    return () => {
      source.close();
      clearInterval(poll);
    };
  }, []);

  return { versions, connected };
}

function useResource<T>(path: string, version: number): T | undefined {
  const [data, setData] = useState<T>();
  useEffect(() => {
    let cancelled = false;
    getJson<T>(path)
      .then((d) => !cancelled && setData(d))
      .catch(() => {}); // keep showing the last good data; the next signal retries
    return () => {
      cancelled = true;
    };
  }, [path, version]);
  return data;
}

export function Dashboard() {
  const { versions, connected } = useLiveTopics();
  const clinic = useResource<ClinicInfo>("/clinic", 0);
  const appointments = useResource<Appointment[]>("/appointments?days=10", versions.appointments);
  const requests = useResource<StaffRequest[]>("/requests", versions.requests);
  const calls = useResource<CallSummary[]>("/calls", versions.calls);
  const liveCalls = calls?.filter((c) => c.status === "active").length ?? 0;

  return (
    <main className="mx-auto flex max-w-7xl flex-col gap-6 p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="text-sm font-medium text-emerald-700">{clinic?.name ?? "Clinic"}</p>
          <h1 className="text-2xl font-semibold">Front desk dashboard</h1>
        </div>
        <div className="flex items-center gap-3 text-sm">
          {liveCalls > 0 && (
            <span className="rounded-full bg-emerald-600 px-3 py-1 font-medium text-white">
              ● {liveCalls} call{liveCalls > 1 ? "s" : ""} in progress
            </span>
          )}
          <span className="text-zinc-500">{connected ? "Live updates on" : "Reconnecting…"}</span>
          <Link href="/" className="rounded-full border border-zinc-300 px-3 py-1 hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-900">
            📞 Call the clinic
          </Link>
        </div>
      </header>

      <div className="grid gap-6 lg:grid-cols-[1fr_22rem]">
        <Calendar clinic={clinic} appointments={appointments} />
        <div className="flex flex-col gap-6">
          <Requests requests={requests} />
          <Calls calls={calls} version={versions.calls} />
        </div>
      </div>
    </main>
  );
}

// --- calendar -----------------------------------------------------------------------

function formatter(timezone: string, options: Intl.DateTimeFormatOptions) {
  return new Intl.DateTimeFormat("en-US", { timeZone: timezone, ...options });
}

function Calendar({ clinic, appointments }: { clinic?: ClinicInfo; appointments?: Appointment[] }) {
  // Read the clock only in the browser (a prerendered page must not bake in a time).
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    const tick = () => setNow(Date.now());
    const first = setTimeout(tick, 0);
    const t = setInterval(tick, 15_000);
    return () => {
      clearTimeout(first);
      clearInterval(t);
    };
  }, []);

  const doctorColor = useMemo(() => {
    const map = new Map<string, string>();
    clinic?.doctors.forEach((d, i) => map.set(d.id, DOCTOR_COLORS[i % DOCTOR_COLORS.length]));
    return map;
  }, [clinic]);

  const days = useMemo(() => {
    if (!clinic || !appointments) return [];
    const dayKey = formatter(clinic.timezone, { year: "numeric", month: "2-digit", day: "2-digit" });
    const byDay = new Map<string, Appointment[]>();
    for (const a of appointments) {
      const key = dayKey.format(new Date(a.starts_at));
      byDay.set(key, [...(byDay.get(key) ?? []), a]);
    }
    return [...byDay.entries()].slice(0, 5);
  }, [clinic, appointments]);

  if (!clinic || !appointments) return <Panel title="Appointments">Loading…</Panel>;
  const dayLabel = formatter(clinic.timezone, { weekday: "short", month: "short", day: "numeric" });
  const timeLabel = formatter(clinic.timezone, { hour: "numeric", minute: "2-digit" });

  return (
    <Panel
      title="Appointments"
      aside={
        <ul className="flex flex-wrap gap-3 text-xs" aria-label="Doctors">
          {clinic.doctors.map((d) => (
            <li key={d.id} className="flex items-center gap-1.5">
              <span className="h-2.5 w-2.5 rounded-full" style={{ background: doctorColor.get(d.id) }} />
              {d.name}
            </li>
          ))}
        </ul>
      }
    >
      <p className="mb-3 text-xs text-zinc-500">Times in {clinic.timezone}. 📞 = booked by Maya on a call.</p>
      <div className="grid gap-3 md:grid-cols-5">
        {days.map(([key, items]) => (
          <section key={key} className="flex min-w-0 flex-col gap-2">
            <h3 className="text-sm font-medium">{dayLabel.format(new Date(items[0].starts_at))}</h3>
            <div className="flex max-h-[38rem] flex-col gap-1.5 overflow-y-auto pr-1">
              {items.map((a) => {
                const fresh =
                  a.booked_by_receptionist &&
                  now != null &&
                  now - new Date(a.created_at).getTime() < JUST_BOOKED_MS;
                const cancelled = a.status === "cancelled";
                return (
                  <article
                    key={a.id}
                    className={`rounded-lg border-l-4 bg-white p-2 text-xs shadow-sm dark:bg-zinc-900 ${
                      cancelled ? "opacity-50" : ""
                    } ${fresh ? "just-booked" : ""}`}
                    style={{ borderLeftColor: doctorColor.get(a.doctor_id) }}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="font-medium">{timeLabel.format(new Date(a.starts_at))}</span>
                      {a.booked_by_receptionist && <span title="Booked by Maya on a call">📞</span>}
                    </div>
                    <p className={cancelled ? "line-through" : ""}>{a.patient_name}</p>
                    <p className="truncate text-zinc-500">{a.doctor_name}</p>
                    {cancelled && (
                      <p className="font-medium text-red-700 dark:text-red-400">
                        Cancelled{a.late_cancellation ? " · late" : ""}
                      </p>
                    )}
                  </article>
                );
              })}
            </div>
          </section>
        ))}
      </div>
    </Panel>
  );
}

// --- staff requests -----------------------------------------------------------------

const KIND_LABEL: Record<StaffRequest["kind"], string> = {
  urgent_symptoms: "🚨 Possible emergency",
  prescription_refill: "💊 Refill request",
  billing: "🧾 Billing",
  other: "📝 Message",
};

function Requests({ requests }: { requests?: StaffRequest[] }) {
  const pending = requests?.filter((r) => r.status === "pending") ?? [];
  const decided = requests?.filter((r) => r.status !== "pending").slice(0, 4) ?? [];
  return (
    <Panel title={`Needs a human (${pending.length})`}>
      {!requests && "Loading…"}
      {requests && pending.length === 0 && <p className="text-sm text-zinc-500">Nothing waiting.</p>}
      <div className="flex flex-col gap-3">
        {pending.map((r) => (
          <PendingRequest key={r.id} request={r} />
        ))}
      </div>
      {decided.length > 0 && (
        <details className="mt-3 text-sm">
          <summary className="cursor-pointer text-zinc-500">Recently decided</summary>
          <ul className="mt-2 flex flex-col gap-2">
            {decided.map((r) => (
              <li key={r.id} className="text-xs">
                <span className="font-medium">{r.status === "approved" ? "✓ Approved" : "✕ Rejected"}</span>
                {" · "}
                {KIND_LABEL[r.kind]} · {r.patient_name ?? "Unknown caller"}
                {r.decision_note && <span className="text-zinc-500"> — {r.decision_note}</span>}
              </li>
            ))}
          </ul>
        </details>
      )}
    </Panel>
  );
}

function PendingRequest({ request }: { request: StaffRequest }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const urgent = request.kind === "urgent_symptoms";

  async function decide(decision: "approved" | "rejected") {
    setBusy(true);
    setError(null);
    try {
      await decideRequest(request.id, decision, note); // the live event refreshes the list
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed");
      setBusy(false);
    }
  }

  return (
    <article
      className={`rounded-xl border p-3 text-sm ${
        urgent ? "border-red-300 bg-red-50 dark:border-red-900 dark:bg-red-950" : "border-zinc-200 dark:border-zinc-800"
      }`}
    >
      <p className="font-medium">{KIND_LABEL[request.kind]}</p>
      <p className="text-xs text-zinc-500">
        {request.patient_name ?? "Unverified caller"} · {new Date(request.created_at).toLocaleTimeString()}
      </p>
      <p className="mt-1">{request.summary}</p>
      <input
        value={note}
        onChange={(e) => setNote(e.target.value)}
        placeholder="Note (optional)"
        className="mt-2 w-full rounded border border-zinc-300 bg-transparent px-2 py-1 text-xs dark:border-zinc-700"
      />
      <div className="mt-2 flex gap-2">
        <button
          disabled={busy}
          onClick={() => decide("approved")}
          className="rounded bg-emerald-600 px-3 py-1 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
        >
          {urgent ? "Handled" : "Approve"}
        </button>
        <button
          disabled={busy}
          onClick={() => decide("rejected")}
          className="rounded border border-zinc-300 px-3 py-1 text-xs hover:bg-zinc-100 disabled:opacity-50 dark:border-zinc-700 dark:hover:bg-zinc-800"
        >
          Reject
        </button>
      </div>
      {error && <p className="mt-1 text-xs text-red-600">{error}</p>}
    </article>
  );
}

// --- calls --------------------------------------------------------------------------

function Calls({ calls, version }: { calls?: CallSummary[]; version: number }) {
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <Panel title="Recent calls">
      {!calls && "Loading…"}
      {calls?.length === 0 && <p className="text-sm text-zinc-500">No calls yet.</p>}
      <ul className="flex flex-col divide-y divide-zinc-200 dark:divide-zinc-800">
        {calls?.map((c) => (
          <li key={c.id}>
            <button
              onClick={() => setSelected(selected === c.id ? null : c.id)}
              className="flex w-full items-center justify-between gap-2 py-2 text-left text-sm"
            >
              <span>
                {c.status === "active" ? "● Live · " : ""}
                {c.emergency ? "🚨 " : ""}
                {c.patient_name ?? "Unverified caller"}
                <span className="block text-xs text-zinc-500">
                  {new Date(c.started_at).toLocaleString()} · {c.turns} turns
                </span>
              </span>
              <span className="text-xs text-zinc-500">{c.p50_ms != null ? `p50 ${(c.p50_ms / 1000).toFixed(2)} s` : ""}</span>
            </button>
            {selected === c.id && <CallView id={c.id} version={version} />}
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function CallView({ id, version }: { id: string; version: number }) {
  const call = useResource<CallDetail>(`/calls/${id}`, version);
  if (!call) return <p className="pb-3 text-xs text-zinc-500">Loading…</p>;
  if (call.status === "active") return <p className="pb-3 text-xs text-zinc-500">The call is still in progress.</p>;
  return (
    <div className="flex flex-col gap-3 pb-4">
      <div className="grid grid-cols-2 gap-2 text-center">
        <Stat label="Typical (p50)" value={call.p50_ms} />
        <Stat label="Slowest (p95)" value={call.p95_ms} />
        <div className="rounded-lg bg-zinc-50 p-2 dark:bg-zinc-900">
          <p className="text-lg font-semibold">{call.turns}</p>
          <p className="text-xs text-zinc-500">Turns</p>
        </div>
        <div className="rounded-lg bg-zinc-50 p-2 dark:bg-zinc-900" title={costBreakdown(call)}>
          <p className="text-lg font-semibold">{call.cost_usd ? "$" + call.cost_usd.total.toFixed(3) : "–"}</p>
          <p className="text-xs text-zinc-500">Cost at list price*</p>
        </div>
      </div>
      <p className="text-xs text-zinc-500">
        * Runs on free tiers, so the real cost is $0. Estimate from published prices (checked Dec 11, 2026).
      </p>
      <LatencyChart turns={call.turn_latencies} />
      {call.actions.length > 0 && (
        <p className="text-xs">
          <span className="font-medium">Actions:</span> {call.actions.join(" · ")}
        </p>
      )}
      <div className="flex max-h-72 flex-col gap-1.5 overflow-y-auto rounded-lg bg-zinc-50 p-2 text-xs dark:bg-zinc-900">
        {call.transcript.map((t, i) => (
          <p key={i}>
            <span className="font-medium">{t.role === "user" ? "Caller" : "Maya"}:</span> {t.text}
            {t.interrupted && <span className="text-zinc-500"> (interrupted)</span>}
          </p>
        ))}
      </div>
    </div>
  );
}

function costBreakdown(call: CallDetail): string | undefined {
  const c = call.cost_usd;
  if (!c) return undefined;
  return [
    "AI $" + c.llm,
    "speech-to-text $" + c.speech_to_text,
    "voice $" + c.text_to_speech,
    "platform $" + c.voice_platform,
  ].join(" · ");
}

function Stat({ label, value }: { label: string; value: number | null }) {
  return (
    <div className="rounded-lg bg-zinc-50 p-2 dark:bg-zinc-900">
      <p className="text-lg font-semibold">{value == null ? "–" : `${(value / 1000).toFixed(2)} s`}</p>
      <p className="text-xs text-zinc-500">{label}</p>
    </div>
  );
}

const ms = (s: number | null) => (s == null ? "–" : `${Math.round(s * 1000)} ms`);

/** Response time per turn (one series, so no legend: the title names it), with the 1.5 s
 * target as a reference line, a hover tooltip with the breakdown, and a table view. */
function LatencyChart({ turns }: { turns: TurnLatency[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const measured = turns.map((t, i) => ({ ...t, turn: i + 1 })).filter((t) => t.total != null);
  if (measured.length === 0) return null;

  const width = 300;
  const height = 120;
  const pad = { top: 8, right: 8, bottom: 18, left: 30 };
  const maxY = Math.max(2.5, ...measured.map((t) => t.total!)) * 1.05;
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;
  const band = plotW / measured.length;
  const barW = Math.min(18, band - 2); // 2px gap between adjacent bars
  const y = (s: number) => pad.top + plotH - (s / maxY) * plotH;
  const ticks = [0, 1, 2, 3].filter((t) => t <= maxY);
  const h = hover != null ? measured[hover] : null;

  return (
    <figure className="relative">
      <figcaption className="mb-1 text-xs font-medium">Response time per turn (seconds)</figcaption>
      <svg viewBox={`0 0 ${width} ${height}`} className="w-full" role="img" aria-label="Response time per turn">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={pad.left} x2={width - pad.right} y1={y(t)} y2={y(t)} stroke="var(--chart-grid)" strokeWidth={1} />
            <text x={pad.left - 4} y={y(t) + 3} textAnchor="end" className="fill-zinc-500" fontSize={9}>
              {t}
            </text>
          </g>
        ))}
        {measured.map((t, i) => {
          const x = pad.left + i * band + (band - barW) / 2;
          const top = y(t.total!);
          const r = Math.min(4, barW / 2);
          const bottom = y(0);
          // Rounded only at the data end (top), square at the baseline.
          const d = `M${x},${bottom} V${top + r} Q${x},${top} ${x + r},${top} H${x + barW - r} Q${x + barW},${top} ${x + barW},${top + r} V${bottom} Z`;
          return (
            <g key={t.turn}>
              <path d={d} fill="var(--series-1)" opacity={hover == null || hover === i ? 1 : 0.45} />
              <rect
                x={pad.left + i * band}
                y={pad.top}
                width={band}
                height={plotH}
                fill="transparent"
                onMouseEnter={() => setHover(i)}
                onMouseLeave={() => setHover(null)}
              />
              <text x={pad.left + i * band + band / 2} y={height - 5} textAnchor="middle" className="fill-zinc-500" fontSize={9}>
                {t.turn}
              </text>
            </g>
          );
        })}
        <line
          x1={pad.left}
          x2={width - pad.right}
          y1={y(TARGET_SECONDS)}
          y2={y(TARGET_SECONDS)}
          stroke="var(--chart-target)"
          strokeDasharray="4 3"
          strokeWidth={1.5}
          pointerEvents="none"
        />
        <text x={width - pad.right} y={y(TARGET_SECONDS) - 3} textAnchor="end" className="fill-zinc-500" fontSize={9}>
          1.5 s target
        </text>
      </svg>
      {h && (
        <div className="pointer-events-none absolute top-6 right-0 rounded-md bg-zinc-900 px-2 py-1.5 text-xs text-white shadow dark:bg-zinc-100 dark:text-zinc-900">
          <p className="font-medium">Turn {h.turn}: {ms(h.total)}</p>
          <p>End of turn: {ms(h.end_of_turn)}</p>
          <p>Speech to text: {ms(h.transcription)}</p>
          <p>AI first word: {ms(h.llm_first_token)}</p>
          <p>First audio: {ms(h.tts_first_audio)}</p>
        </div>
      )}
      <details className="mt-1 text-xs">
        <summary className="cursor-pointer text-zinc-500">Table view</summary>
        <table className="mt-1 w-full text-left">
          <thead className="text-zinc-500">
            <tr>
              <th>Turn</th>
              <th>Total</th>
              <th>End of turn</th>
              <th>STT</th>
              <th>AI</th>
              <th>Audio</th>
            </tr>
          </thead>
          <tbody>
            {measured.map((t) => (
              <tr key={t.turn}>
                <td>{t.turn}</td>
                <td>{ms(t.total)}</td>
                <td>{ms(t.end_of_turn)}</td>
                <td>{ms(t.transcription)}</td>
                <td>{ms(t.llm_first_token)}</td>
                <td>{ms(t.tts_first_audio)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}

// --- layout -------------------------------------------------------------------------

function Panel({ title, aside, children }: { title: string; aside?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="rounded-2xl border border-zinc-200 p-4 dark:border-zinc-800">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}
