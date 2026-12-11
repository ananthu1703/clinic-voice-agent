export default function Home() {
  return (
    <main className="mx-auto flex min-h-screen max-w-2xl flex-col justify-center gap-4 p-8">
      <h1 className="text-3xl font-semibold">Clinic Voice Receptionist</h1>
      <p className="text-zinc-600 dark:text-zinc-400">
        An AI receptionist for a clinic. Talk to it to ask questions or book, move and cancel
        appointments. All clinic and patient data is fake.
      </p>
      <p className="text-sm text-zinc-500">Voice demo coming in Phase 2.</p>
    </main>
  );
}
