// One of the wizard's own tools for an agent on OpenCode; wizard_api runs it
// (POST /agent/tools/offer_language, routers/agent_callbacks.py) for the agent's session.
import { tool } from "@opencode-ai/plugin"
import { callWizard } from "../wizard"

export default tool({
  description:
    "Offer the user a button that switches the interface, and with it your replies, to Finnish " +
    '("fi") or English ("en"). Call it when the user asks you to answer in the other language.',
  args: {
    language: tool.schema.string().describe('"fi" or "en"'),
  },
  async execute(args) {
    return callWizard("offer_language", args, 30000)
  },
})
