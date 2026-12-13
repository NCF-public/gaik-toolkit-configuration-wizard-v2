"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

/** The settings' pages, as tabs; a user who is no admin has one page and no tabs. */
export function SettingsNav({ label, tabs }: { label: string; tabs: Array<{ href: string; label: string }> }) {
  const pathname = usePathname();
  return (
    <nav aria-label={label} className="-mb-px flex gap-1 overflow-x-auto">
      {tabs.map((tab) => (
        <Link
          key={tab.href}
          href={tab.href}
          aria-current={pathname === tab.href ? "page" : undefined}
          className="whitespace-nowrap border-b-2 border-transparent px-3 py-2 text-sm font-medium text-text-secondary transition-colors hover:text-text aria-[current=page]:border-brand aria-[current=page]:text-brand-text pointer-coarse:py-3"
        >
          {tab.label}
        </Link>
      ))}
    </nav>
  );
}
