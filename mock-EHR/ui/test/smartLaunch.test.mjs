import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
const compiled = ts.transpileModule(readFileSync(new URL('../src/smartLaunch.ts', import.meta.url), 'utf8'),
  { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText;
const { reviewLaunchUri } = await import('data:text/javascript;base64,' + Buffer.from(compiled).toString('base64'));

test('review launch is the review path beside the registered launch address', () => {
  assert.equal(reviewLaunchUri('https://writer.test/api/v1/launch'), 'https://writer.test/api/v1/launch/review');
  assert.equal(reviewLaunchUri('https://writer.test/api/v1/launch/'), 'https://writer.test/api/v1/launch/review');
  assert.equal(reviewLaunchUri('http://localhost:3001/api/v1/launch?x=1'), 'http://localhost:3001/api/v1/launch/review?x=1');
});

test('the path survives the launch parameters the EHR adds afterwards', () => {
  // The launch link sets iss and launch on whatever address the client carries.
  const url = new URL(reviewLaunchUri('https://writer.test/api/v1/launch'));
  url.searchParams.set('iss', 'https://ehr.test/fhir/R4/');
  url.searchParams.set('launch', 'synthetic-launch');
  assert.equal(url.pathname, '/api/v1/launch/review');
  assert.deepEqual(Object.fromEntries(url.searchParams), { iss: 'https://ehr.test/fhir/R4/', launch: 'synthetic-launch' });
});

test('an absent or malformed launch address yields no review address', () => {
  for (const value of [undefined, '', 'not a url', '/api/v1/launch']) {
    assert.equal(reviewLaunchUri(value), undefined);
  }
});
