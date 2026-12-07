"use client";

import { useEffect, useState } from "react";
import { formatTimeRemaining, SLAStatus } from "../lib/slaFormat";

export { formatTimeRemaining };
export type { SLAStatus };

type Props = {
  dueAt?: string | null;
  solvedAt?: string | null;
  isPaused?: boolean;
  isClosed?: boolean;
  remainingMinutes?: number | null;
  health?: SLAStatus | string;
  showIcon?: boolean;
};

export default function SLALiveBadge({
  dueAt,
  solvedAt,
  isPaused,
  isClosed,
  remainingMinutes,
  health: initialHealth,
  showIcon = true,
}: Props) {
  const [, setTick] = useState(0);

  useEffect(() => {
    if (solvedAt || isClosed || isPaused || (!dueAt && typeof remainingMinutes !== "number")) return;
    const interval = setInterval(() => setTick((t) => t + 1), 30000); // refresh every 30s
    return () => clearInterval(interval);
  }, [dueAt, solvedAt, isClosed, isPaused, remainingMinutes]);

  const calc = formatTimeRemaining(dueAt, solvedAt, isPaused, isClosed, remainingMinutes, initialHealth);

  return (
    <span
      className={`sla-live-badge sla-${calc.status} font-mono`}
      title={`SLA Target: ${dueAt ? new Date(dueAt).toLocaleString() : "Not set"}`}
    >
      {showIcon && <span className={`sla-dot sla-dot-${calc.status}`} aria-hidden="true" />}
      <span>{calc.text}</span>
    </span>
  );
}
