import { ExpandableSection } from "@patternfly/react-core";
import type { DecisionSummary } from "@app/api/models";

const COLUMNS = ["Input", "Value", "Source unit", "Expected unit", "Status"];

export function DecisionInputs({ decisions }: { decisions: DecisionSummary[] }) {
  if (decisions.length === 0) return null;
  return (
    <ExpandableSection toggleText={`Decision inputs (${decisions.length})`} isIndented>
      {decisions.map((decision) => (
        <div key={decision.modelId}>
          <div>
            <strong>{decision.modelName ?? decision.modelId}</strong>
            {decision.sourceCpg ? ` — ${decision.sourceCpg}` : ""}
            {decision.status === "failed" ? " (evaluation failed)" : ""}
          </div>
          <table>
            <thead>
              <tr>
                {COLUMNS.map((column) => (
                  <th key={column}>{column}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {decision.inputs.map((input) => (
                <tr key={input.name}>
                  <td>{input.name}</td>
                  <td>{input.value === null || input.value === undefined ? "—" : String(input.value)}</td>
                  <td>{input.sourceUnit ?? "—"}</td>
                  <td>{input.expectedUnit ?? "—"}</td>
                  <td>{input.unitStatus ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </ExpandableSection>
  );
}
