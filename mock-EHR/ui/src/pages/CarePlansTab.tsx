import { Group, Stack } from '@mantine/core';
import { Operator } from '@medplum/core';
import { SearchControl } from '@medplum/react';
import { useParams } from 'react-router';
import { SmartLaunchButton } from '../components/SmartLaunchButton';

export function CarePlansTab() {
  const { patientId } = useParams();
  return (
    <Stack gap="sm">
      {/* For reviews and demos: opens the writer on this patient's runs and plans. */}
      <Group justify="flex-end">
        <SmartLaunchButton patientId={patientId!} reviewOnly />
      </Group>
      <SearchControl
        search={{
          resourceType: 'CarePlan',
          fields: ['status', 'intent', 'category', '_lastUpdated'],
          filters: [{ code: 'patient', operator: Operator.EQUALS, value: `Patient/${patientId}` }],
          sortRules: [{ code: '-_lastUpdated' }],
        }}
        hideToolbar
      />
    </Stack>
  );
}
