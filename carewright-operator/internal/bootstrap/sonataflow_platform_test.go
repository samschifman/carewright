/*
Copyright 2026.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

package bootstrap_test

import "testing"

func TestBootstrapSonataFlowPlatform(t *testing.T) {
	for _, tc := range []struct {
		name, setup, failure string
		contains, excludes   []string
	}{
		{name: "new platform omits service objects", contains: []string{"services: {}", "observedGeneration}=2", "Succeed"}, excludes: []string{"enabled: false", "dataIndex:", "jobService:", "rollout status"}},
		{name: "existing platform is not overwritten", setup: `existing=1`, contains: []string{"Reusing SonataFlowPlatform"}, excludes: []string{"create", "patch", "apply", "rollout status"}},
		{name: "disabled data index rejected", setup: `existing=1; services='{"dataIndex":{"enabled":false}}'`, failure: "contains disabled service objects", excludes: []string{"create", "patch", "rollout status", "wait"}},
		{name: "disabled job service rejected", setup: `existing=1; services='{"jobService":{"enabled":false}}'`, failure: "contains disabled service objects", excludes: []string{"rollout status", "wait"}},
		{name: "enabled owned service checked", setup: `existing=1; services='{"jobService":{"enabled":true}}'; owned=1`, contains: []string{"rollout status deployment/platform-jobs"}, excludes: []string{"rollout status deployment/unrelated", "create", "patch"}},
		{name: "unready owned service fails", setup: `existing=1; owned=1; ready=0`, failure: "workload deployment/platform-jobs is not ready"},
		{name: "stale generation fails", setup: `observed=0`, failure: "has not reconciled its current generation", excludes: []string{"rollout status"}},
		{name: "unsuccessful platform fails", setup: `succeeded=0`, failure: "did not become ready", excludes: []string{"rollout status"}},
		{name: "workload inventory failure fails closed", setup: `inventory=0`, failure: "Cannot check SonataFlowPlatform workloads"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			setup := `
existing=0; owned=0; ready=1; observed=1; succeeded=1; inventory=1; services='{}'
exists() { [[ "$existing" == 1 ]]; }
kube() {
  printf 'kube %s\n' "$*" >&2
  case "$*" in
    'create -f -') cat ;;
    'get sonataflowplatform sonataflow-platform -n carewright -o json')
      printf '{"metadata":{"uid":"platform-uid","generation":2},"spec":{"services":%s}}' "$services" ;;
    'wait --for=jsonpath={.status.observedGeneration}=2 '*) [[ "$observed" == 1 ]] ;;
    'wait --for=jsonpath={.status.conditions'* ) [[ "$succeeded" == 1 ]] ;;
    'get deployments,statefulsets -n carewright -o json')
      [[ "$inventory" == 1 ]] || return 1
      if [[ "$owned" == 1 ]]; then
        printf '%s' '{"items":[{"kind":"Deployment","metadata":{"name":"platform-jobs","ownerReferences":[{"uid":"platform-uid","controller":true}]}},{"kind":"Deployment","metadata":{"name":"unrelated","ownerReferences":[{"uid":"other-uid","controller":true}]}}]}'
      else printf '%s' '{"items":[]}'
      fi ;;
    'rollout status deployment/platform-jobs -n carewright --timeout=300s') [[ "$ready" == 1 ]] ;;
    *) echo 'unexpected Kubernetes call' >&2; exit 97 ;;
  esac
}
` + tc.setup
			output, err := bootstrapRun(t, setup, "ensure_sonataflow_platform")
			bootstrapExpect(t, output, err, tc.failure, tc.contains, tc.excludes)
		})
	}
}
