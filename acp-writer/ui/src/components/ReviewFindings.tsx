import {
  Alert,
  Checkbox,
  ExpandableSection,
  List,
  ListItem,
  Stack,
  StackItem,
} from "@patternfly/react-core";
import type { ReviewFinding } from "@app/api/models";

interface ReviewFindingsProps {
  findings: ReviewFinding[];
  acknowledged: string[];
  onToggle?: (id: string, checked: boolean) => void;
}

export function ReviewFindings({ findings, acknowledged, onToggle }: ReviewFindingsProps) {
  if (findings.length === 0) return null;
  const blocking = findings.filter((f) => f.severity === "blocking");
  const advisory = findings.filter((f) => f.severity === "advisory");
  const info = findings.filter((f) => f.severity === "info");

  return (
    <Stack hasGutter>
      {blocking.length > 0 && (
        <StackItem>
          <Alert variant="danger" isInline title="This plan cannot be approved">
            <List>
              {blocking.map((finding) => (
                <ListItem key={finding.id}>
                  <div>{finding.message}</div>
                  {finding.detail && finding.detail.length > 0 && (
                    <ExpandableSection toggleText="Details" isIndented>
                      <List>
                        {finding.detail.map((line, index) => (
                          <ListItem key={index}>{line}</ListItem>
                        ))}
                      </List>
                    </ExpandableSection>
                  )}
                </ListItem>
              ))}
            </List>
          </Alert>
        </StackItem>
      )}
      {advisory.length > 0 && (
        <StackItem>
          <strong>Review and accept before approving</strong>
          <List isPlain>
            {advisory.map((finding) => (
              <ListItem key={finding.id}>
                <Checkbox
                  id={`finding-${finding.id}`}
                  label={finding.message}
                  description={
                    finding.detail && finding.detail.length > 0
                      ? finding.detail.join(" ")
                      : undefined
                  }
                  isChecked={acknowledged.includes(finding.id)}
                  onChange={(_event, checked) => onToggle?.(finding.id, checked)}
                />
              </ListItem>
            ))}
          </List>
        </StackItem>
      )}
      {info.length > 0 && (
        <StackItem>
          <List isPlain>
            {info.map((finding) => (
              <ListItem key={finding.id}>{finding.message}</ListItem>
            ))}
          </List>
        </StackItem>
      )}
    </Stack>
  );
}
