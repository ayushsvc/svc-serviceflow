export type SLAStatus = "on_track" | "warning_1" | "warning_2" | "paused" | "breached" | "met" | "none";

function formatWorkingMinutesLeft(minutes: number): string {
  const rounded = Math.max(0, Math.round(minutes));
  if (rounded < 60) {
    return `${rounded}m left`;
  }
  const hrs = Math.floor(rounded / 60);
  const remMin = rounded % 60;
  return `${hrs}h ${remMin}m left`;
}

export function formatTimeRemaining(
  dueAtStr?: string | null,
  solvedAtStr?: string | null,
  isPaused?: boolean,
  isClosed?: boolean,
  remainingMinutes?: number | null,
  healthHint?: string,
): {
  text: string;
  status: SLAStatus;
} {
  const hint = healthHint as SLAStatus | undefined;

  if (hint === "breached") {
    if (isClosed || solvedAtStr) {
      return { text: "Breached", status: "breached" };
    }
    if (dueAtStr) {
      const due = new Date(dueAtStr).getTime();
      if (!Number.isNaN(due) && due < Date.now()) {
        const overdueMin = Math.max(1, Math.round((Date.now() - due) / 60000));
        if (overdueMin < 60) {
          return { text: `${overdueMin}m overdue`, status: "breached" };
        }
        return { text: `${Math.floor(overdueMin / 60)}h ${overdueMin % 60}m overdue`, status: "breached" };
      }
    }
    return { text: "Breached", status: "breached" };
  }

  if (isPaused || hint === "paused") {
    return { text: "On Hold", status: "paused" };
  }

  if (hint === "met") {
    return { text: "Met", status: "met" };
  }

  if (isClosed || solvedAtStr) {
    if (dueAtStr && solvedAtStr) {
      const due = new Date(dueAtStr).getTime();
      const targetTime = new Date(solvedAtStr).getTime();
      if (!Number.isNaN(due) && !Number.isNaN(targetTime)) {
        return due - targetTime >= 0
          ? { text: "Met", status: "met" }
          : { text: "Breached", status: "breached" };
      }
    }
    return { text: "Met", status: "met" };
  }

  if (typeof remainingMinutes === "number" && Number.isFinite(remainingMinutes)) {
    const safeStatus: SLAStatus =
      hint && ["on_track", "warning_1", "warning_2", "paused", "breached", "met"].includes(hint)
        ? hint
        : "on_track";
    return {
      text: formatWorkingMinutesLeft(remainingMinutes),
      status: safeStatus,
    };
  }

  if (!dueAtStr) {
    return { text: "No SLA", status: "none" };
  }

  const due = new Date(dueAtStr).getTime();
  if (Number.isNaN(due)) {
    return { text: "Invalid date", status: "none" };
  }

  const diffMs = due - Date.now();
  if (diffMs <= 0) {
    const overdueMin = Math.abs(Math.round(diffMs / 60000));
    if (overdueMin < 60) {
      return { text: `${overdueMin}m overdue`, status: "breached" };
    }
    const overdueHrs = Math.floor(overdueMin / 60);
    const remMin = overdueMin % 60;
    return { text: `${overdueHrs}h ${remMin}m overdue`, status: "breached" };
  }

  const leftMin = Math.round(diffMs / 60000);
  const derivedStatus: SLAStatus = hint || (leftMin < 15 ? "warning_2" : leftMin < 60 ? "warning_1" : "on_track");
  if (leftMin < 60) {
    return { text: `${leftMin}m left`, status: derivedStatus };
  }
  const leftHrs = Math.floor(leftMin / 60);
  const remMin = leftMin % 60;
  return { text: `${leftHrs}h ${remMin}m left`, status: derivedStatus };
}
