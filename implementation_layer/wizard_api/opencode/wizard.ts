// Shared by the wizard's tools (tools/*.ts): the call to wizard_api with the agent's token.
// A refusal or a failure comes back as an error, which OpenCode shows the model as such.
export async function callWizard(name: string, args: unknown, timeoutMs: number): Promise<string> {
  const res = await fetch(`${process.env.WIZARD_AGENT_TOOLS_URL ?? ""}/${name}`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      authorization: `Bearer ${process.env.WIZARD_AGENT_TOKEN ?? ""}`,
    },
    body: JSON.stringify(args ?? {}),
    signal: AbortSignal.timeout(timeoutMs),
    redirect: "error",
  })
  if (!res.ok) throw new Error(`The wizard could not run ${name} (${res.status}).`)
  const answer = (await res.json()) as { text?: unknown; error?: unknown }
  const text = typeof answer.text === "string" ? answer.text : ""
  if (answer.error === true) throw new Error(text || `The wizard refused ${name}.`)
  return text
}
