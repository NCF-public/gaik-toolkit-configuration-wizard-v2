import Link from "next/link";
import { notFound } from "next/navigation";
import { ChatMarkdown } from "@/components/chat-markdown";
import { ADMIN_DOCS, adminDocOf, readAdminDoc } from "@/lib/admin-docs";
import { getI18n } from "@/lib/i18n";
import { getAdminProfile } from "@/lib/profile";
import { TIER_STRINGS } from "@/lib/tier-strings";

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
      <article key={current} data-testid="admin-doc" className="doc-md-body admin-doc">
        <ChatMarkdown content={content} final labels={diagramLabels} />
      </article>
    </>
  );
}
