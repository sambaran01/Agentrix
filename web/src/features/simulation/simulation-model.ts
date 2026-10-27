import type {
  StudioRunFault,
  StudioScenarioListItem,
} from "@/lib/studio-api";

const MAX_RECIPE_BYTES = 65_536;

export interface SimulationRecipe {
  schema_version: 1;
  artifact_type: "agentrix_simulation_recipe";
  scenario: { scenario_id: string; schema_version: number; agent_id: string };
  baseline: { scenario_id: string; faults: [] };
  injected: { scenario_id: string; faults: StudioRunFault[] };
  note: "Uses the server-registered scenario definition; scenario inputs and initial state are not exported.";
}

export function createSimulationRecipe({
  scenario,
  faults,
}: {
  scenario: StudioScenarioListItem;
  faults: StudioRunFault[];
}): SimulationRecipe {
  const recipe: SimulationRecipe = {
    schema_version: 1,
    artifact_type: "agentrix_simulation_recipe",
    scenario: {
      scenario_id: scenario.scenario_id,
      schema_version: scenario.schema_version,
      agent_id: scenario.agent_id,
    },
    baseline: { scenario_id: scenario.scenario_id, faults: [] },
    injected: { scenario_id: scenario.scenario_id, faults },
    note: "Uses the server-registered scenario definition; scenario inputs and initial state are not exported.",
  };
  if (new TextEncoder().encode(JSON.stringify(recipe)).byteLength > MAX_RECIPE_BYTES) {
    throw new Error("The selected fault configuration is too large to export.");
  }
  return recipe;
}
