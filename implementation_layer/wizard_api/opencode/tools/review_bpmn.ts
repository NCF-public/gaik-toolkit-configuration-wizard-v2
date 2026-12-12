// One of the wizard's own tools for an agent on OpenCode; wizard_api runs it
// (POST /agent/tools/review_bpmn, routers/agent_callbacks.py) for the agent's session.
import { tool } from "@opencode-ai/plugin"
import { callWizard } from "../wizard"

export default tool({
  description:
    "A fresh snapshot of the workflow diagram the user sees in the Workflow tab, drawn now from the " +
    "current blueprint: its BPMN XML, the element → blueprint mapping and the blueprint itself, under " +
    'one digest. purpose: "review" for the review before Gate 2, "verify" once after correcting what ' +
    "the review found. The server allows one review and one verification per cycle; it never approves " +
    "a gate or changes the blueprint.",
  args: {
    purpose: tool.schema.string().describe('"review" or "verify"'),
  },
  async execute(args) {
    return callWizard("review_bpmn", args, 120000)
  },
})
