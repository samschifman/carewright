import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ trisotechUrl: null as string | null, toViewerXml: vi.fn((xml: string) => xml) }));

vi.mock('@cpg-to-acp/ui-shared', () => ({
  getViewerConfig: () => ({ trisotechUrl: mocks.trisotechUrl }),
  TrisotechViewer: ({ notation, xml, baseUrl }: { notation: string; xml: string; baseUrl: string }) => (
    <div data-testid="trisotech-viewer" data-notation={notation} data-base-url={baseUrl}>{xml}</div>
  ),
}));
vi.mock('dmn-js', () => ({
  default: vi.fn(function MockDmnViewer() {
    return { importXML: vi.fn(async () => ({ warnings: [] })), destroy: vi.fn() };
  }),
}));
vi.mock('../utils/dmnViewerCompat', () => ({ toViewerXml: mocks.toViewerXml }));

import { DmnDecisionTable } from './DmnDecisionTable';

describe('DmnDecisionTable', () => {
  it('sends the original DMN to the Trisotech DES viewer when configured', () => {
    mocks.trisotechUrl = 'https://des.example.com';
    render(<DmnDecisionTable xml="<definitions/>" />);

    const viewer = screen.getByTestId('trisotech-viewer');
    expect(viewer.dataset.notation).toBe('dmn');
    expect(viewer.dataset.baseUrl).toBe('https://des.example.com');
    expect(viewer.textContent).toBe('<definitions/>');
    expect(mocks.toViewerXml).not.toHaveBeenCalled();
  });
});
