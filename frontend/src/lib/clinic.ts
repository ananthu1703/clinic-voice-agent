// The clinic's public details, as on any clinic website. Kept in step with app/seed.py and
// knowledge/hours-and-location.md (all invented).
export const CLINIC = {
  name: "Anan's Family Clinic",
  initial: "A",
  phone: "+1 (555) 010-0100",
  address: "120 Lakeview Ave, Springfield",
  hours: [
    { days: "Monday – Friday", time: "9:00 AM – 5:00 PM" },
    { days: "Lunch break", time: "12:00 – 1:00 PM" },
    { days: "Saturday – Sunday", time: "Closed" },
  ],
  nurseLine: "+1 (555) 010-0199",
} as const;
