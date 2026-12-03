import {
  DescriptionListDescription,
  DescriptionListGroup,
  DescriptionListTerm,
} from "@patternfly/react-core";
import type { PlanActivity, PlanGoal } from "@app/api/models";

type Sourced = Pick<PlanActivity, "sourceGuideline" | "sourceRecommendations">;

export function guidelineLabel(
  guideline: NonNullable<PlanGoal["sourceGuideline"]>,
): string {
  if (!guideline.title) return guideline.cpgId;
  return `${guideline.title} (${guideline.version ?? "version not recorded"})`;
}

export function ProvenanceSources({ item }: { item: Sourced }) {
  return (
    <>
      {item.sourceGuideline && (
        <DescriptionListGroup>
          <DescriptionListTerm>Guideline</DescriptionListTerm>
          <DescriptionListDescription>
            {guidelineLabel(item.sourceGuideline)}
          </DescriptionListDescription>
        </DescriptionListGroup>
      )}
      {(item.sourceRecommendations ?? []).map((recommendation) => (
        <DescriptionListGroup key={recommendation.id}>
          <DescriptionListTerm>Recommendation</DescriptionListTerm>
          <DescriptionListDescription>
            <div>{recommendation.title ?? recommendation.id}</div>
            {(recommendation.section || recommendation.pages) && (
              <div>
                {[recommendation.section, recommendation.pages]
                  .filter(Boolean)
                  .join(" · ")}
              </div>
            )}
            {recommendation.text && (
              <details>
                <summary>Source text</summary>
                <p>{recommendation.text}</p>
              </details>
            )}
          </DescriptionListDescription>
        </DescriptionListGroup>
      ))}
    </>
  );
}
