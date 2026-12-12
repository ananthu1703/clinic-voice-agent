"use client";

import {
  BarVisualizer,
  RoomAudioRenderer,
  RoomContext,
  StartAudio,
  useTranscriptions,
  useVoiceAssistant,
} from "@livekit/components-react";
import { Room, RoomEvent } from "livekit-client";
import { useEffect, useRef, useState } from "react";

type CallToken = { server_url: string; room_name: string; participant_token: string };
type Status = "idle" | "connecting" | "in-call" | "error";

const STATE_LABEL: Record<string, string> = {
  connecting: "Connecting…",
  "pre-connect-buffering": "Connecting…",
  initializing: "Maya is joining…",
  listening: "Listening",
  thinking: "Thinking…",
  speaking: "Speaking",
  idle: "Listening",
  disconnected: "Call ended",
  failed: "Couldn't connect",
};

export function VoiceCall() {
  const [room] = useState(() => new Room({ adaptiveStream: true, dynacast: true }));
  const [status, setStatus] = useState<Status>("idle");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const onDisconnected = () => setStatus("idle");
    room.on(RoomEvent.Disconnected, onDisconnected);
    return () => {
      room.off(RoomEvent.Disconnected, onDisconnected);
      room.disconnect();
    };
  }, [room]);

  async function startCall() {
    setStatus("connecting");
    setError(null);
    try {
      const response = await fetch("/api/v1/voice/token", { method: "POST" });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.detail ?? `Server error (${response.status})`);
      }
      const call: CallToken = await response.json();
      await room.connect(call.server_url, call.participant_token);
      await room.localParticipant.setMicrophoneEnabled(true);
      setStatus("in-call");
    } catch (e) {
      setStatus("error");
      setError(e instanceof Error ? e.message : "Couldn't start the call");
      await room.disconnect();
    }
  }

  return (
    <RoomContext.Provider value={room}>
      <div className="flex flex-col gap-6">
        {status === "in-call" ? (
          <InCall onEnd={() => room.disconnect()} />
        ) : (
          <div className="flex flex-col items-start gap-3">
            <button
              onClick={startCall}
              disabled={status === "connecting"}
              className="rounded-full bg-emerald-600 px-6 py-3 font-medium text-white shadow hover:bg-emerald-700 disabled:opacity-60"
            >
              {status === "connecting" ? "Connecting…" : "Call now"}
            </button>
            <p className="text-sm text-zinc-500">
              Calls are answered by Maya, our AI assistant. Your browser will ask for the microphone.
            </p>
            {error && <p className="text-sm text-red-600">{error}</p>}
          </div>
        )}
        <RoomAudioRenderer />
        <StartAudio
          label="Click to allow audio"
          className="rounded bg-amber-500 px-3 py-1 text-sm text-white"
        />
      </div>
    </RoomContext.Provider>
  );
}

function InCall({ onEnd }: { onEnd: () => void }) {
  const { state, audioTrack } = useVoiceAssistant();

  return (
    <div className="flex flex-col gap-5">
      <div className="flex items-center gap-5 rounded-2xl border border-zinc-200 p-5 dark:border-zinc-800">
        <BarVisualizer state={state} track={audioTrack} barCount={7} className="voice-bars" />
        <div className="flex-1">
          <p className="font-medium">Maya · Front desk</p>
          <p className="text-sm text-zinc-500" aria-live="polite">
            {STATE_LABEL[state] ?? state}
          </p>
        </div>
        <button
          onClick={onEnd}
          className="rounded-full bg-red-600 px-5 py-2 text-sm font-medium text-white hover:bg-red-700"
        >
          End call
        </button>
      </div>
      <Transcript />
    </div>
  );
}

function Transcript() {
  const transcriptions = useTranscriptions();
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [transcriptions]);

  if (transcriptions.length === 0) {
    return <p className="text-sm text-zinc-500">Live captions will appear here.</p>;
  }
  return (
    <div className="flex max-h-[28rem] flex-col gap-3 overflow-y-auto rounded-2xl bg-zinc-50 p-4 dark:bg-zinc-900">
      {transcriptions.map((t) => {
        const isCaller = t.participantInfo.identity.startsWith("caller-");
        return (
          <div
            key={t.streamInfo.id}
            className={`max-w-[85%] rounded-2xl px-4 py-2 text-sm ${
              isCaller
                ? "self-end bg-emerald-600 text-white"
                : "self-start bg-white text-zinc-900 shadow-sm dark:bg-zinc-800 dark:text-zinc-100"
            }`}
          >
            <span className="mb-0.5 block text-xs opacity-70">{isCaller ? "You" : "Maya"}</span>
            {t.text}
          </div>
        );
      })}
      <div ref={end} />
    </div>
  );
}
