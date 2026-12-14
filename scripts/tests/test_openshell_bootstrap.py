"""Mocked shared-bootstrap regressions, not cluster acceptance evidence."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
MOCK_KUBE = r'''#!/usr/bin/env python3
import base64,json,os,sys
args=sys.argv[1:]
with open(os.environ['CALLS'],'a') as stream: stream.write(json.dumps([os.path.basename(sys.argv[0])]+args)+'\n')
if '--raw' in args:
    if any(arg.startswith('--as=') for arg in args) and os.environ.get('REFUSE_DISCOVERY')=='1': sys.exit(1)
    print(json.dumps({'issuer':'https://kubernetes.default.svc', 'jwks_uri':os.environ.get('JWKS_URI','https://10.0.0.1:6443/openid/v1/jwks')}))
elif 'apply' in args: sys.stdin.read()
elif 'create' in args: print('{}')
elif 'rollout' in args or 'adm' in args: pass
elif 'statefulset' in args or 'service' in args: sys.exit(1)
elif 'namespace' in args and any('jsonpath=' in arg for arg in args): print('1000700000/10000',end='')
elif 'secret' in args: print(json.dumps({'data':{'ca.crt':base64.b64encode(b'fixture public CA').decode()}}))
elif 'configmap' in args: print(json.dumps({'data':{'ca.crt':'fixture public issuer CA'}}))
elif 'storageclasses' in args: print(json.dumps({'items':[{'metadata':{'name':'standard','annotations':{'storageclass.kubernetes.io/is-default-class':'true'}}}]}))
else: print('{}')
'''
MOCK_HELM = r'''#!/usr/bin/env python3
import json,os,pathlib,sys
args=sys.argv[1:]
with open(os.environ['CALLS'],'a') as stream: stream.write(json.dumps(['helm']+args)+'\n')
if args[:1]==['--kube-context']: args=args[2:]
state=pathlib.Path(os.environ['HELM_STATE'])
if args[0]=='status': sys.exit(0 if state.exists() else 1)
elif args[0]=='list': print('[{"chart":"openshell-0.1.12"}]')
elif args[:2]==['get','values']: print(state.read_text())
elif args[0]=='upgrade': state.write_text(pathlib.Path(args[args.index('-f')+1]).read_text())
else: sys.exit(1)
'''


class SharedBootstrapTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        for name, code in [('kubectl', MOCK_KUBE), ('oc', MOCK_KUBE), ('helm', MOCK_HELM)]:
            path = self.directory / name
            path.write_text(code)
            path.chmod(0o755)
        self.environment = {
            **os.environ, 'PATH': str(self.directory)+os.pathsep+os.environ['PATH'],
            'CAREWRIGHT_NAMESPACE': 'auth-test', 'OPENSHELL_RELEASE': 'auth-test-openshell',
            'KUBE_CONTEXT': 'explicit-candidate-context', 'KUBECTL': 'kubectl',
            'HELM_STATE': str(self.directory/'values.json'), 'CALLS': str(self.directory/'calls.jsonl'),
            'OPENSHELL_ENABLE_PUBLIC_DISCOVERY': '0', 'OPENSHELL_AUTH_MODE': 'serviceaccount',
            'OPENSHELL_VERSION': '0.1.12', 'OPENSHELL_TLS_MODE': 'chart',
        }
        for name in ['OPENSHELL_MIGRATE_GATEWAY', 'OPENSHELL_ISSUER_CA_FILE', 'STORAGE_CLASS']:
            self.environment.pop(name, None)

    def run_bootstrap(self, platform='kind', success=True):
        env = {**self.environment, 'OPENSHELL_PLATFORM': platform}
        result = subprocess.run(['bash', str(ROOT/'carewright-operator/scripts/bootstrap-openshell.sh')],
                                env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode == 0, success, result.stdout+result.stderr)
        return result

    def calls(self):
        return [json.loads(line) for line in (self.directory/'calls.jsonl').read_text().splitlines()]

    def test_same_auth_contract_on_kind_and_openshift(self):
        self.run_bootstrap()
        first = json.loads((self.directory/'values.json').read_text())
        self.run_bootstrap()  # Exactly one install; second invocation reuses.
        upgrades = [args for args in self.calls() if args[0]=='helm' and 'upgrade' in args]
        self.assertEqual(len(upgrades), 1)
        (self.directory/'values.json').unlink()
        self.run_bootstrap('openshift')
        second = json.loads((self.directory/'values.json').read_text())
        self.assertEqual(first['server'], second['server'])
        self.assertEqual(first['gatewayConfig'], second['gatewayConfig'])
        self.assertFalse(first['server']['auth']['allowUnauthenticatedUsers'])
        self.assertFalse(first['server']['tls']['enableMtls'])
        self.assertEqual(first['server']['oidc']['jwksAllowedOrigins'], ['https://10.0.0.1:6443'])
        self.assertEqual(first['server']['oidc']['adminRole'], '')
        self.assertEqual(first['securityContext']['runAsUser'], 10001)
        self.assertEqual(second['securityContext']['runAsUser'], 1000700000)
        for args in self.calls():
            if args[0] in ['helm', 'kubectl', 'oc']:
                self.assertIn('explicit-candidate-context', args)
            self.assertNotIn('use-context', args)

    def test_plaintext_jwks_refused(self):
        self.environment['JWKS_URI'] = 'http://untrusted.example/jwks'
        self.run_bootstrap(success=False)
        self.assertFalse((self.directory/'values.json').exists())

    def test_discovery_permission_not_silently_granted(self):
        self.environment['REFUSE_DISCOVERY'] = '1'
        self.run_bootstrap(success=False)
        self.assertFalse(any('clusterrolebinding' in call for call in self.calls()))
        self.assertFalse((self.directory/'values.json').exists())

    def test_insecure_existing_settings_require_explicit_migration(self):
        self.run_bootstrap()
        path = self.directory/'values.json'
        values = json.loads(path.read_text())
        values['server']['disableTls'] = True
        path.write_text(json.dumps(values))
        self.run_bootstrap(success=False)
        self.assertTrue(json.loads(path.read_text())['server']['disableTls'])


if __name__ == '__main__':
    unittest.main()
