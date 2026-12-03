import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
const compiled = ts.transpileModule(readFileSync(new URL('../src/smartLaunch.ts', import.meta.url), 'utf8'),
  { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText;
const { reviewLaunchUri } = await import('data:text/javascript;base64,' + Buffer.from(compiled).toString('base64'));

test('review launch keeps the registered address and adds only the intent', () => {
  assert.equal(reviewLaunchUri('https://writer.test/api/v1/launch'), 'https://writer.test/api/v1/launch?intent=review');
  assert.equal(reviewLaunchUri('https://writer.test/api/v1/launch?intent=other&x=1'),
    'https://writer.test/api/v1/launch?intent=review&x=1');
});

test('the intent survives the launch parameters the EHR adds afterwards', () => {
  // The launch link sets iss and launch on whatever address the client carries.
  const url = new URL(reviewLaunchUri('https://writer.test/api/v1/launch'));
  url.searchParams.set('iss', 'https://ehr.test/fhir/R4/');
  url.searchParams.set('launch', 'synthetic-launch');
  assert.deepEqual(Object.fromEntries(url.searchParams),
    { intent: 'review', iss: 'https://ehr.test/fhir/R4/', launch: 'synthetic-launch' });
});

test('an absent or malformed launch address yields no review address', () => {
  for (const value of [undefined, '', 'not a url', '/api/v1/launch']) {
    assert.equal(reviewLaunchUri(value), undefined);
  }
});
