import Link from "next/link";
import { notFound } from "next/navigation";
import { fillTemplate } from "@/lib/chat-template";
import { getI18n } from "@/lib/i18n";
import { getProfile } from "@/lib/profile";
import { TIER_STRINGS } from "@/lib/tier-strings";
import { apiListWaiting } from "@/lib/wizard-api-client";

/** The sessions of others that await the signed-in user's approval. */
export default async function ApprovalsPage() {
  if (!(await getProfile())) notFound();
  const { locale, t } = await getI18n();
  const s = TIER_STRINGS[locale].approvals;
  const waiting = await apiListWaiting();
  return (
    <main id="main-content" className="scroll-thin min-h-0 flex-1 overflow-y-auto max-lg:mt-12">
      <div className="mx-auto w-full max-w-3xl px-4 pb-16 pt-2 sm:px-6 lg:pt-8">
        <h1 className="text-xl font-semibold tracking-tight text-text-strong">{s.title}</h1>
        {waiting.length === 0 ? (
          <p className="mt-4 text-sm text-text-secondary">{s.none}</p>
        ) : (
          <ul className="mt-4 divide-y divide-border border-y border-border" data-testid="waiting-approvals">
            {waiting.map((item) => (
              <li key={item.id}>
                <Link
                  href={`/approvals/${item.id}`}
                  className="-mx-2 block rounded-md px-2 py-3 transition-colors hover:bg-surface-muted"
                >
                  <span className="block break-words text-sm font-medium text-text">{item.title}</span>
                  <span className="mt-0.5 block text-xs text-text-muted">
                    {[
                      fillTemplate(s.gate, { n: String(item.gate), topic: t.gateTopics[item.gate - 1] ?? "" }),
                      fillTemplate(s.by, { name: item.maker ?? s.someone }),
                      ...(item.role === "override" ? [s.noApprover] : []),
                    ].join(" · ")}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
    </main>
  );
}
