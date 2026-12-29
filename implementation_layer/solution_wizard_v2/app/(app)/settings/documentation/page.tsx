import Link from "next/link";
import { notFound } from "next/navigation";
import { ChatMarkdown } from "@/components/chat-markdown";
import { ArchitectureDiagram } from "@/components/settings/architecture-diagram";
import { ADMIN_DOCS, adminDocOf, readAdminDoc } from "@/lib/admin-docs";
import { ARCHITECTURE, architectureParts, type SignIn } from "@/lib/architecture";
import { getI18n } from "@/lib/i18n";
import { getAdminProfile } from "@/lib/profile";
import { proxyAuthEnabled } from "@/lib/proxy-auth";
import { supabaseAuthEnabled } from "@/lib/supabase-auth";
import { TIER_STRINGS } from "@/lib/tier-strings";
import { apiGetSettings } from "@/lib/wizard-api-client";

function signIn(): SignIn {
  if (proxyAuthEnabled()) return "proxy";
  return supabaseAuthEnabled() ? "supabase" : "dev";
}

/** How the wizard is built, protected and monitored, in any installation. */
export default async function DocumentationPage({
  searchParams,
}: {
  searchParams: Promise<{ doc?: string | string[] }>;
}) {
  if (!(await getAdminProfile())) notFound();
  const { locale, t } = await getI18n();
  const s = TIER_STRINGS[locale].documentation;
  const current = adminDocOf((await searchParams).doc);
  // Without the component words: a page about the wizard needs no component cards.
  const { components: _components, ...diagramLabels } = t.chatActivity;
  const content = await readAdminDoc(current, locale);
  // The live diagram stands between the architecture's introduction and the rest.
  const cut = current === "architecture" ? content.indexOf("\n## ") : -1;
  const [intro, rest] = cut < 0 ? [content, ""] : [content.slice(0, cut), content.slice(cut)];
  const architecture = ARCHITECTURE[locale];
  // The documentation opens without the api too, and then the diagram tells no states.
  const security = rest ? await apiGetSettings().then((settings) => settings.security, () => undefined) : undefined;
  return (
    <>
      <nav aria-label={s.choose} className="mb-6 flex flex-wrap gap-2">
        {ADMIN_DOCS.map((doc) => (
          <Link
            key={doc}
            href={`/settings/documentation?doc=${doc}`}
            aria-current={doc === current ? "page" : undefined}
            className="rounded-full border border-border px-3 py-1 text-sm text-text-secondary transition-colors hover:text-text aria-[current=page]:border-brand aria-[current=page]:text-brand-text pointer-coarse:py-2"
          >
            {s.docs[doc]}
          </Link>
        ))}
      </nav>
      <div key={current} data-testid="admin-doc">
        <article className="doc-md-body admin-doc">
          <ChatMarkdown content={intro} final labels={diagramLabels} />
        </article>
        {rest && (
          <>
            <ArchitectureDiagram
              parts={architectureParts(locale, signIn(), security)}
              flows={architecture.flows}
              ui={architecture.ui}
            />
            <article className="doc-md-body admin-doc">
              <ChatMarkdown content={rest} final labels={diagramLabels} />
            </article>
          </>
        )}
      </div>
    </>
  );
}
