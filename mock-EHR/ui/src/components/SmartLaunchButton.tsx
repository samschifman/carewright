import { Button } from '@mantine/core';
import type { ClientApplication } from '@medplum/fhirtypes';
import { SmartAppLaunchLink } from '@medplum/react';
import { useMedplum } from '@medplum/react-hooks';
import { IconExternalLink, IconSparkles } from '@tabler/icons-react';
import { useEffect, useState } from 'react';
import { reviewLaunchUri } from '../smartLaunch';

const SMART_APP_NAME = 'ACP Writer';

interface SmartLaunchButtonProps {
  patientId: string;
  /** Open the writer on this patient's existing runs and plans; start no new run. */
  reviewOnly?: boolean;
}

export function SmartLaunchButton({ patientId, reviewOnly = false }: SmartLaunchButtonProps) {
  const medplum = useMedplum();
  const [client, setClient] = useState<ClientApplication | null>(null);

  useEffect(() => {
    medplum
      .searchOne('ClientApplication', { name: SMART_APP_NAME })
      .then((result) => setClient(result ?? null))
      .catch(() => setClient(null));
  }, [medplum]);

  const label = reviewOnly ? 'Open Care Plan Writer' : 'Generate Care Plan';
  const appearance = reviewOnly
    ? { size: 'sm', variant: 'default', leftSection: <IconExternalLink size={16} /> }
    : { size: 'md', variant: 'filled', leftSection: <IconSparkles size={18} /> };
  const launchUri = reviewOnly ? reviewLaunchUri(client?.launchUri) : client?.launchUri;

  if (!client || !launchUri) {
    return (
      <Button {...appearance} disabled title="SMART app not configured">
        {label}
      </Button>
    );
  }

  return (
    <SmartAppLaunchLink
      client={{ ...client, launchUri }}
      patient={{ reference: `Patient/${patientId}` }}
      style={{ textDecoration: 'none' }}
    >
      <Button {...appearance} component="span">
        {label}
      </Button>
    </SmartAppLaunchLink>
  );
}
