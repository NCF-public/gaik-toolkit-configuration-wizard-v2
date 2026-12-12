// Who is the installation's admin. The sign-in says it, never the wizard's own
// database: a Keycloak group or role in proxy mode, WIZARD_ADMIN_EMAILS with the
// other sign-ins. wizard_api is told with each call (X-Wizard-User-Admin).

/** The addresses of the admins where the sign-in has no roles (dev login, Supabase). */
export function isAdminEmail(email: string, env: NodeJS.ProcessEnv = process.env): boolean {
  const listed = (env.WIZARD_ADMIN_EMAILS ?? "")
    .split(",")
    .map((e) => e.trim().toLowerCase())
    .filter(Boolean);
  return listed.includes(email.trim().toLowerCase());
}

/**
 * The dev login. A local checkout (`next dev`) has one person at it, who is its
 * admin; a deployed instance with the dev login names its admins.
 */
export function isDevAdmin(email: string, env: NodeJS.ProcessEnv = process.env): boolean {
  if (env.WIZARD_ADMIN_EMAILS === undefined && env.NODE_ENV !== "production") return true;
  return isAdminEmail(email, env);
}

/**
 * Whether a verified token names its user an admin: the value WIZARD_OIDC_ADMIN
 * (`wizard-admin`) in the claim at WIZARD_OIDC_ADMIN_CLAIM (`groups`), a dotted
 * path such as `realm_access.roles`. A group path's leading slash is left out.
 */
export function isAdminByClaims(
  claims: Record<string, unknown>,
  env: NodeJS.ProcessEnv = process.env,
): boolean {
  const wanted = env.WIZARD_OIDC_ADMIN?.trim() || "wizard-admin";
  let value: unknown = claims;
  for (const part of (env.WIZARD_OIDC_ADMIN_CLAIM?.trim() || "groups").split(".")) {
    if (!value || typeof value !== "object" || Array.isArray(value)) return false;
    value = (value as Record<string, unknown>)[part];
  }
  return Array.isArray(value) && value.some((v) => typeof v === "string" && v.replace(/^\//, "") === wanted);
}
