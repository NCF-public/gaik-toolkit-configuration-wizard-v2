import { readFile } from "node:fs/promises";
import path from "node:path";
import type { Locale } from "@/lib/i18n";

/**
 * The documentation an admin reads in the settings (content/admin-docs, one
 * Markdown file for each document and language). It describes the wizard in any
 * installation: no hosting platform, address or project status belongs in it
 * (admin-docs.test.ts).
 */
export const ADMIN_DOCS = ["architecture", "security", "aiops"] as const;
export type AdminDoc = (typeof ADMIN_DOCS)[number];

/** The document a `?doc=` names; the first one for anything else. */
export function adminDocOf(value: string | string[] | undefined): AdminDoc {
  return ADMIN_DOCS.find((doc) => doc === value) ?? ADMIN_DOCS[0];
}

/** Takes names from the lists above only, so no request chooses a path. */
export function readAdminDoc(doc: AdminDoc, locale: Locale): Promise<string> {
  return readFile(path.join(process.cwd(), "content", "admin-docs", `${doc}.${locale}.md`), "utf8");
}
