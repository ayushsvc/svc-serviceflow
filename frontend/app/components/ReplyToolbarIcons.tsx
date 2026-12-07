"use client";

export type CannedMacro = {
  id: string;
  label: string;
  html: string;
};

export const CANNED_MACROS: CannedMacro[] = [
  {
    id: "diagnostics",
    label: "Request Diagnostics",
    html: "<p>Hello,</p><p>To assist you further with this issue, could you please provide:</p><ol><li>Exact error message or screenshot</li><li>Device name / OS version</li><li>Steps to reproduce the incident</li></ol><p>Thank you,<br>Support Team</p>",
  },
  {
    id: "workaround",
    label: "Propose Known Workaround",
    html: "<p>Hello,</p><p>A verified workaround is available in our Knowledge Base:</p><ul><li>Verify your network connection and flush DNS cache.</li><li>Restart the application and attempt sign-in.</li></ul><p>Please reply to let us know if this resolves your issue.</p>",
  },
  {
    id: "closure",
    label: "Ready for Closure",
    html: "<p>Hello,</p><p>The solution for your request has been implemented and verified. Please confirm everything is working smoothly on your end. This ticket will automatically close once confirmed.</p>",
  },
  {
    id: "access-reset",
    label: "Password / Access Reset",
    html: "<p>Hello,</p><p>Your temporary access credentials have been reset and dispatched securely. Please log in and set a new password upon your first session.</p><p>Best regards,<br>SVC Support Team</p>",
  },
];

export const QUICK_EMOJIS = [
  "👍", "✅", "⚠️", "❌", "🔥", "🚀", "💡", "📌",
  "🛠️", "📋", "🔒", "⏱️", "🎉", "😊", "🙏", "👀",
  "💬", "📎", "🧩", "✨", "📞", "🖥️", "🌐", "📊",
];

function Svg({ children, size = 16 }: { children: React.ReactNode; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {children}
    </svg>
  );
}

export function CaretDownIcon() {
  return (
    <svg width={10} height={10} viewBox="0 0 12 12" fill="currentColor" aria-hidden="true">
      <path d="M3 4.5L6 8l3-3.5H3z" />
    </svg>
  );
}

export function ExpandIcon({ active = false }: { active?: boolean }) {
  return active ? (
    <Svg>
      <path d="M8 3v3a2 2 0 0 1-2 2H3m18 0h-3a2 2 0 0 1-2-2V3m0 18v-3a2 2 0 0 1 2-2h3M3 16h3a2 2 0 0 1 2 2v3" />
    </Svg>
  ) : (
    <Svg>
      <path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7" />
    </Svg>
  );
}

export function TextFormatIcon() {
  return (
    <svg width={18} height={16} viewBox="0 0 24 20" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M4 16L9.5 4L15 16" />
      <path d="M6 12h7" />
      <circle cx="19" cy="6" r="1" fill="currentColor" stroke="none" />
      <circle cx="19" cy="10" r="1" fill="currentColor" stroke="none" />
      <circle cx="19" cy="14" r="1" fill="currentColor" stroke="none" />
    </svg>
  );
}

export function AlignIcon({ mode = "left" }: { mode?: "left" | "center" | "right" | "justify" }) {
  if (mode === "center") {
    return (
      <Svg>
        <path d="M4 6h16M7 10h10M4 14h16M7 18h10" />
      </Svg>
    );
  }
  if (mode === "right") {
    return (
      <Svg>
        <path d="M4 6h16M10 10h10M4 14h16M10 18h10" />
      </Svg>
    );
  }
  if (mode === "justify") {
    return (
      <Svg>
        <path d="M4 6h16M4 10h16M4 14h16M4 18h16" />
      </Svg>
    );
  }
  return (
    <Svg>
      <path d="M4 6h16M4 10h10M4 14h16M4 18h10" />
    </Svg>
  );
}

export function BulletListIcon() {
  return (
    <Svg>
      <circle cx="5" cy="6" r="1" fill="currentColor" />
      <circle cx="5" cy="12" r="1" fill="currentColor" />
      <circle cx="5" cy="18" r="1" fill="currentColor" />
      <path d="M9 6h11M9 12h11M9 18h11" />
    </Svg>
  );
}

export function OrderedListIcon() {
  return (
    <Svg>
      <path d="M4 6h2v4M4 10h2M4 14h2l-2 3h2" />
      <path d="M10 6h10M10 12h10M10 18h10" />
    </Svg>
  );
}

export function QuoteIcon() {
  return (
    <Svg>
      <path d="M10 7H6a2 2 0 0 0-2 2v3a2 2 0 0 0 2 2h3v3l-2 2" />
      <path d="M20 7h-4a2 2 0 0 0-2 2v3a2 2 0 0 0 2 2h3v3l-2 2" />
    </Svg>
  );
}

export function LinkIcon() {
  return (
    <Svg>
      <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
      <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
    </Svg>
  );
}

export function ImageIcon() {
  return (
    <Svg>
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <circle cx="8.5" cy="9" r="1.5" />
      <path d="M21 15l-5-5L5 20" />
    </Svg>
  );
}

export function TableIcon() {
  return (
    <Svg>
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <path d="M3 10h18M3 15h18M9 4v16M15 4v16" />
    </Svg>
  );
}

export function EmojiIcon() {
  return (
    <Svg>
      <circle cx="12" cy="12" r="9" />
      <path d="M8 14s1.5 2 4 2 4-2 4-2" />
      <circle cx="9" cy="9.5" r="0.8" fill="currentColor" />
      <circle cx="15" cy="9.5" r="0.8" fill="currentColor" />
    </Svg>
  );
}

export function MacroPlusIcon() {
  return (
    <svg width={18} height={16} viewBox="0 0 24 20" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" aria-hidden="true">
      <path d="M9 4v12M3 10h12" />
      <circle cx="19" cy="6" r="1" fill="currentColor" stroke="none" />
      <circle cx="19" cy="10" r="1" fill="currentColor" stroke="none" />
      <circle cx="19" cy="14" r="1" fill="currentColor" stroke="none" />
    </svg>
  );
}

export function PlusIcon() {
  return (
    <Svg>
      <path d="M12 5v14M5 12h14" />
    </Svg>
  );
}

export function DividerIcon() {
  return (
    <Svg>
      <path d="M4 12h16" />
    </Svg>
  );
}

export function ClearFormatIcon() {
  return (
    <Svg>
      <path d="M6 19L11 5h2l5 14M8.5 14h7" />
      <path d="M3 3l18 18" />
    </Svg>
  );
}

export function CodeBlockIcon() {
  return (
    <Svg>
      <path d="M9 7l-5 5 5 5M15 7l5 5-5 5" />
    </Svg>
  );
}

export function PaperclipIcon() {
  return (
    <Svg>
      <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48" />
    </Svg>
  );
}
