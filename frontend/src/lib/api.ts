// Types and fetchers for the FastAPI dashboard endpoints (proxied under /api by Next.js).

export type Doctor = { id: string; name: string; specialty: string };
export type ClinicInfo = { name: string; timezone: string; doctors: Doctor[] };

export type Appointment = {
  id: string;
  starts_at: string;
  ends_at: string;
  doctor_id: string;
  doctor_name: string;
  patient_name: string;
  reason: string | null;
  status: "booked" | "cancelled";
  confirmation_code: string;
  late_cancellation: boolean;
  created_at: string;
  cancelled_at: string | null;
  booked_by_receptionist: boolean;
};

export type StaffRequest = {
  id: string;
  kind: "prescription_refill" | "urgent_symptoms" | "billing" | "other";
  summary: string;
  status: "pending" | "approved" | "rejected";
  patient_name: string | null;
  decision_note: string | null;
  created_at: string;
  decided_at: string | null;
};

export type TurnLatency = {
  total: number | null;
  end_of_turn: number | null;
  transcription: number | null;
  llm_first_token: number | null;
  tts_first_audio: number | null;
};

export type CallSummary = {
  id: string;
  status: "active" | "ended";
  started_at: string;
  ended_at: string | null;
  llm_model: string;
  patient_name: string | null;
  actions: string[];
  emergency: boolean;
  turns: number;
  p50_ms: number | null;
  p95_ms: number | null;
  cost_usd: Record<"llm" | "speech_to_text" | "text_to_speech" | "voice_platform" | "total", number> | null;
};

export type CallDetail = CallSummary & {
  transcript: { role: "user" | "assistant"; text: string; at: string; interrupted?: boolean }[];
  turn_latencies: TurnLatency[];
};

export async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(`/api/v1${path}`, { cache: "no-store" });
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return response.json();
}

export async function decideRequest(
  id: string,
  decision: "approved" | "rejected",
  note: string,
): Promise<void> {
  const response = await fetch(`/api/v1/requests/${id}/decision`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ decision, note: note || null }),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail ?? `HTTP ${response.status}`);
  }
}
