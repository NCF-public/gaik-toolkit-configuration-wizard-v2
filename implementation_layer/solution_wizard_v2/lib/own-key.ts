// A user's own Anthropic API key. wizard_api keeps it encrypted in its database
// (PUT /me/key) and gives it only to the agent of the user's own sessions; this
// app passes it on once, when it is saved, and never logs or returns it.

/** The form of an Anthropic API key; Anthropic itself is asked before one is kept. */
export const OWN_KEY_FORMAT = /^sk-ant-[A-Za-z0-9_-]{20,250}$/;
