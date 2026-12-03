import { useState } from "react";
import {
  Card,
  CardBody,
  CardTitle,
  DescriptionList,
  DescriptionListDescription,
  DescriptionListGroup,
  DescriptionListTerm,
  ExpandableSection,
} from "@patternfly/react-core";
import type { PlanGoal } from "@app/api/models";
import { ProvenanceSources } from "./ProvenanceSources";
import { provenanceListStyle } from "./provenanceStyle";

export function GoalCard({
  goal,
  highlightProvenance = false,
}: {
  goal: PlanGoal;
  highlightProvenance?: boolean;
}) {
  const [provenanceOpen, setProvenanceOpen] = useState(highlightProvenance);
  const hasProvenance =
    goal.rationale ||
    goal.target ||
    goal.sourceCpgId ||
    goal.sourceRecommendationId ||
    goal.sourceGuideline ||
    goal.sourceRecommendations?.length;
  return (
    <Card isCompact>
      <CardTitle>{goal.description}</CardTitle>
      {hasProvenance && (
        <CardBody>
          <ExpandableSection
            toggleText="Provenance"
            isIndented
            isExpanded={provenanceOpen}
            onToggle={(_event, expanded) => setProvenanceOpen(expanded)}
          >
            <DescriptionList isHorizontal isCompact style={provenanceListStyle}>
              {goal.target && (
                <DescriptionListGroup>
                  <DescriptionListTerm>Target</DescriptionListTerm>
                  <DescriptionListDescription>{goal.target}</DescriptionListDescription>
                </DescriptionListGroup>
              )}
              {goal.rationale && (
                <DescriptionListGroup>
                  <DescriptionListTerm>Rationale</DescriptionListTerm>
                  <DescriptionListDescription>{goal.rationale}</DescriptionListDescription>
                </DescriptionListGroup>
              )}
              {goal.sourceCpgId && (
                <DescriptionListGroup>
                  <DescriptionListTerm>Source guideline</DescriptionListTerm>
                  <DescriptionListDescription>{goal.sourceCpgId}</DescriptionListDescription>
                </DescriptionListGroup>
              )}
              {goal.sourceRecommendationId && (
                <DescriptionListGroup>
                  <DescriptionListTerm>Source recommendation</DescriptionListTerm>
                  <DescriptionListDescription>{goal.sourceRecommendationId}</DescriptionListDescription>
                </DescriptionListGroup>
              )}
              <ProvenanceSources item={goal} />
            </DescriptionList>
          </ExpandableSection>
        </CardBody>
      )}
    </Card>
  );
}
