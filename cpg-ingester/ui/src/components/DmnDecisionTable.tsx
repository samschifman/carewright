import { useEffect, useRef, useState } from 'react';
import DmnViewer from 'dmn-js';
import { Alert } from '@patternfly/react-core';
import { getViewerConfig, TrisotechViewer } from '@cpg-to-acp/ui-shared';

import 'dmn-js/dist/assets/dmn-js-shared.css';
import 'dmn-js/dist/assets/dmn-js-decision-table.css';
import 'dmn-js/dist/assets/dmn-js-decision-table-controls.css';
import 'dmn-js/dist/assets/dmn-font/css/dmn-embedded.css';
import { toViewerXml } from '../utils/dmnViewerCompat';

interface DmnDecisionTableProps {
  xml: string;
}

const ERROR_TITLE = 'Decision table could not be rendered';

export function DmnDecisionTable({ xml }: DmnDecisionTableProps) {
  const { trisotechUrl } = getViewerConfig();
  if (trisotechUrl) {
    // DES reads DMN 1.4 natively, so it gets the original XML.
    return (
      <TrisotechViewer
        notation="dmn"
        xml={xml}
        baseUrl={trisotechUrl}
        title="DMN decision model"
        errorTitle={ERROR_TITLE}
      />
    );
  }
  return <DmnJsDecisionTable xml={xml} />;
}

function DmnJsDecisionTable({ xml }: DmnDecisionTableProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<InstanceType<typeof DmnViewer> | null>(null);
  const [importError, setImportError] = useState<string | null>(null);

  useEffect(() => {
    if (!containerRef.current) return;

    const viewer = new DmnViewer({
      container: containerRef.current,
    });
    viewerRef.current = viewer;

    return () => {
      viewer.destroy();
      viewerRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!viewerRef.current || !xml) return;

    viewerRef.current.importXML(toViewerXml(xml)).then(({ warnings }) => {
      setImportError(null);
      if (warnings?.length) {
        console.warn('DMN import warnings:', warnings);
      }
    }).catch((err: Error) => {
      console.error('DMN import failed:', err);
      setImportError(err.message);
    });
  }, [xml]);

  return (
    <>
      {importError && (
        <Alert
          variant="danger"
          title={ERROR_TITLE}
          isInline
          style={{ marginBottom: 8 }}
        >
          {importError}
        </Alert>
      )}
      <div
        ref={containerRef}
        hidden={importError !== null}
        style={{ width: '100%', minHeight: 200, overflow: 'auto' }}
      />
    </>
  );
}
