import { VoiceCall } from "./voice-call";

const TRY_SAYING = [
  "Do you take Aetna?",
  "Where can I park?",
  "I'd like to book a check-up with Dr. Raman next week.",
  "I need to move my appointment.",
  "Can I get a refill of my blood pressure pills?",
];

export default function Home() {
  return (
    <main className="mx-auto grid min-h-screen max-w-5xl gap-10 p-8 md:grid-cols-[1fr_18rem]">
      <section className="flex flex-col gap-6">
        <header className="flex flex-col gap-2">
          <p className="text-sm font-medium text-emerald-700">Maple Grove Family Clinic</p>
          <h1 className="text-3xl font-semibold">Talk to the AI receptionist</h1>
          <p className="text-zinc-600 dark:text-zinc-400">
            Ask about the clinic, or book, move and cancel appointments by voice. You can
            interrupt her at any time, just like on a real call.
          </p>
        </header>
        <VoiceCall />
      </section>

      <aside className="flex flex-col gap-6 text-sm">
        <div className="rounded-2xl border border-zinc-200 p-4 dark:border-zinc-800">
          <h2 className="mb-2 font-medium">Demo patient</h2>
          <p>Emily Carter</p>
          <p className="text-zinc-500">Born April 12, 1988</p>
          <p className="mt-2 text-xs text-zinc-500">
            All clinic and patient data is fake. Audio is not stored; call transcripts appear on the staff dashboard.
          </p>
        </div>
        <div className="rounded-2xl border border-zinc-200 p-4 dark:border-zinc-800">
          <h2 className="mb-2 font-medium">Try saying</h2>
          <ul className="flex list-disc flex-col gap-1.5 pl-4 text-zinc-600 dark:text-zinc-400">
            {TRY_SAYING.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </div>
      </aside>
    </main>
  );
}
