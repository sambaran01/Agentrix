export function friendlyHandlerName(handlerId: string): string {
  const labels: Record<string, string> = {
    "python.agentrix.workflow_input": "Workflow Input",
    "python.agentrix.prompt_template": "Prompt Template",
    "python.agentrix.llm_fixture": "LLM Model Call · Offline Fixture",
    "python.agentrix.llm_model_call": "LLM Model Call · Saved Provider",
    "python.agentrix.workflow_output": "Workflow Output",
  };
  const knownLabel = labels[handlerId];
  if (knownLabel) return knownLabel;
  const part = handlerId.split(".").at(-1)?.replaceAll(/[-_]/g, " ") ?? handlerId;
  return part.replace(/\b\w/g, (character) => character.toUpperCase());
}
