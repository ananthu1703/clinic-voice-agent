import { CLINIC } from "@/lib/clinic";

import { VoiceCall } from "./voice-call";

export default function Home() {
  return (
    <div className="flex min-h-screen flex-col bg-white text-zinc-900 dark:bg-zinc-950 dark:text-zinc-100">
      <header className="border-b border-zinc-200 dark:border-zinc-800">
        <div className="mx-auto flex max-w-3xl items-center gap-3 px-6 py-4">
          <span className="grid h-9 w-9 place-items-center rounded-lg bg-emerald-700 font-semibold text-white">
            {CLINIC.initial}
          </span>
          <span className="text-lg font-semibold">{CLINIC.name}</span>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-6 py-16">
        <h1 className="text-4xl font-semibold tracking-tight">We&apos;re here to help</h1>
        <VoiceCall />
      </main>
    </div>
  );
}
