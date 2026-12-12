import { CLINIC } from "@/lib/clinic";

import { VoiceCall } from "./voice-call";

export default function Home() {
  return (
    <div className="min-h-screen bg-white text-zinc-900 dark:bg-zinc-950 dark:text-zinc-100">
      <header className="border-b border-zinc-200 dark:border-zinc-800">
        <div className="mx-auto flex max-w-5xl items-center justify-between gap-4 px-6 py-4">
          <div className="flex items-center gap-3">
            <span className="grid h-9 w-9 place-items-center rounded-lg bg-emerald-700 font-semibold text-white">
              {CLINIC.initial}
            </span>
            <span className="text-lg font-semibold">{CLINIC.name}</span>
          </div>
          <nav className="hidden gap-6 text-sm text-zinc-600 sm:flex dark:text-zinc-400">
            <span>Services</span>
            <span>Our doctors</span>
            <span>Insurance</span>
            <span className="font-medium text-zinc-900 dark:text-zinc-100">{CLINIC.phone}</span>
          </nav>
        </div>
      </header>

      <main className="mx-auto grid max-w-5xl gap-12 px-6 py-14 md:grid-cols-[1fr_20rem]">
        <section className="flex flex-col gap-6">
          <div className="flex flex-col gap-3">
            <h1 className="text-4xl font-semibold tracking-tight">We&apos;re here to help</h1>
            <p className="max-w-xl text-lg text-zinc-600 dark:text-zinc-400">
              Book, move or cancel an appointment, or ask us a question. Our front desk answers
              right away.
            </p>
          </div>
          <VoiceCall />
        </section>

        <aside className="flex flex-col gap-6 text-sm">
          <div className="flex flex-col gap-3 rounded-xl border border-zinc-200 p-5 dark:border-zinc-800">
            <h2 className="font-semibold">Opening hours</h2>
            <dl className="flex flex-col gap-1.5">
              {CLINIC.hours.map((h) => (
                <div key={h.days} className="flex justify-between gap-4">
                  <dt className="text-zinc-600 dark:text-zinc-400">{h.days}</dt>
                  <dd className="tabular-nums">{h.time}</dd>
                </div>
              ))}
            </dl>
          </div>
          <div className="flex flex-col gap-1.5 rounded-xl border border-zinc-200 p-5 dark:border-zinc-800">
            <h2 className="font-semibold">Visit us</h2>
            <p>{CLINIC.address}</p>
            <p className="text-zinc-600 dark:text-zinc-400">Free parking behind the building.</p>
          </div>
          <p className="text-xs leading-relaxed text-zinc-500">
            Medical emergency? Call 911. After hours, our nurse line is {CLINIC.nurseLine}.
          </p>
        </aside>
      </main>
    </div>
  );
}
