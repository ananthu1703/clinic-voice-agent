import type { Metadata } from "next";

import { Dashboard } from "./dashboard";

export const metadata: Metadata = { title: "Front desk · Clinic Voice Receptionist" };

export default function DashboardPage() {
  return <Dashboard />;
}
