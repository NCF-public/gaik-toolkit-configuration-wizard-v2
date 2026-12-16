import { fillTemplate } from "@/lib/chat-template";
import type { TierStrings } from "@/lib/tier-strings";
import type { ApiApproval } from "@/lib/wizard-api-client";

/** Who sent and who approved the session's gates, closed under one line until it is opened. */
export function ApprovalHistory({
  approval,
  s,
  locale,
}: {
  approval?: ApiApproval | null;
  s: TierStrings;
  locale: "fi" | "en";
}) {
  const history = approval?.history ?? [];
  if (history.length === 0) return null;
  const at = new Intl.DateTimeFormat(locale === "fi" ? "fi-FI" : "en-GB", {
    dateStyle: "short",
    timeStyle: "short",
    timeZone: "Europe/Helsinki",
  });
  return (
    <details data-testid="approval-history" className="shrink-0 border-t border-border px-4 py-2 text-sm sm:px-6">
      <summary className="cursor-pointer text-text-secondary hover:text-text">{s.approvals.history}</summary>
      <ol className="mt-2 space-y-1.5 pb-1">
        {history.map((entry, i) => (
          <li key={i} className="flex flex-wrap gap-x-3 text-text">
            <time dateTime={entry.at} className="tabular-nums text-text-muted">
              {at.format(new Date(entry.at))}
            </time>
            <span className="min-w-0 break-words">
              {fillTemplate(s.approvals.actions[entry.action] ?? "", {
                n: entry.gate.slice(-1),
                name: entry.by_name ?? s.approvals.someone,
                reason: entry.reason ?? "",
              })}
              {entry.waiting ? ` ${fillTemplate(s.approvals.leftUndecided, { n: String(entry.waiting) })}` : ""}
            </span>
          </li>
        ))}
      </ol>
    </details>
  );
}
