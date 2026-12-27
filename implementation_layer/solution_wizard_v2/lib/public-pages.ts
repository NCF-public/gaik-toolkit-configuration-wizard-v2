/** Where the security contact is published (RFC 9116): open without signing in. */
export const SECURITY_TXT = "/.well-known/security.txt";

/** Pages anyone can open. Everything else needs a signed-in, allowed user. */
export function isPublicPage(path: string): boolean {
  return path.startsWith("/login") || path === "/privacy" || path === SECURITY_TXT;
}
