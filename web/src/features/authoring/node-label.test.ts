import { describe, expect, it } from "vitest";

import { friendlyHandlerName } from "./node-label";

describe("friendlyHandlerName", () => {
  it("uses Agentrix labels for the deterministic worker nodes", () => {
    expect(friendlyHandlerName("python.agentrix.workflow_input")).toBe("Workflow Input");
    expect(friendlyHandlerName("python.agentrix.prompt_template")).toBe("Prompt Template");
    expect(friendlyHandlerName("python.agentrix.llm_fixture")).toBe("LLM Model Call · Offline Fixture");
    expect(friendlyHandlerName("python.agentrix.workflow_output")).toBe("Workflow Output");
  });

  it("keeps a readable fallback for coordinator registered handlers", () => {
    expect(friendlyHandlerName("python.agent.echo")).toBe("Echo");
  });
});
