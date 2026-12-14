// Copyright 2026. Licensed under the Apache License, Version 2.0.

package gatewayauth

import (
	"context"
	"crypto/ecdsa"
	"crypto/ed25519"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/base64"
	"encoding/json"
	"encoding/pem"
	"fmt"
	"math/big"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	openshellv1 "github.com/ai-openshell/sdk-go/openshell/v1"
	authenticationv1 "k8s.io/api/authentication/v1"
	corev1 "k8s.io/api/core/v1"
	rbacv1 "k8s.io/api/rbac/v1"
	apiextensionsv1 "k8s.io/apiextensions-apiserver/pkg/apis/apiextensions/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/rest"
	"k8s.io/client-go/tools/clientcmd"
	clientcmdapi "k8s.io/client-go/tools/clientcmd/api"
	"sigs.k8s.io/controller-runtime/pkg/envtest"
)

const investigationAudience = "carewright-openshell-controller"

// Exercises the production token-file provider, including the explicitly accepted
// broad issuer/audience authority of authentication-only gateway configuration.
// Run explicitly with a version-checked native gateway and envtest assets.
func TestGatewayKubeTokenInvestigation(t *testing.T) {
	binary := os.Getenv("OPENSHELL_GATEWAY_TEST_BINARY")
	if binary == "" {
		t.Skip("set OPENSHELL_GATEWAY_TEST_BINARY to investigate a real gateway")
	}
	expectedVersion := os.Getenv("OPENSHELL_GATEWAY_TEST_VERSION")
	if expectedVersion == "" {
		expectedVersion = "0.1.12"
	}
	version, err := exec.Command(binary, "--version").CombinedOutput()
	if err != nil || strings.TrimSpace(string(version)) != "openshell-gateway "+expectedVersion {
		t.Fatalf("investigation requires explicitly selected gateway %s", expectedVersion)
	}
	t.Logf("investigating gateway %s with real Kubernetes-issued tokens", expectedVersion)
	cluster, config := investigationCluster(t)
	client, err := kubernetes.NewForConfig(config)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
	defer cancel()
	issuer := investigationIssuer(t, ctx, client, config)
	for _, name := range []string{"controller", "unrelated"} {
		_, err := client.CoreV1().ServiceAccounts("gateway-auth-test").Create(ctx, &corev1.ServiceAccount{ObjectMeta: metav1.ObjectMeta{Name: name}}, metav1.CreateOptions{})
		if err != nil {
			t.Fatal(err)
		}
	}
	controller := investigationToken(t, ctx, client, "controller", []string{investigationAudience}, "controller-first")
	unrelated := investigationToken(t, ctx, client, "unrelated", []string{investigationAudience}, "unrelated")
	wrongAudience := investigationToken(t, ctx, client, "controller", []string{"not-openshell"}, "wrong-audience")
	fixture := investigationFixture{binary: binary, issuer: issuer, controller: controller, unrelated: unrelated, wrongAudience: wrongAudience, client: client, cluster: cluster, config: config}
	for _, mode := range []string{"auth-only", "required-roles", "audience-as-role"} {
		t.Run(mode, func(t *testing.T) { fixture.runMode(t, ctx, mode) })
	}
}

type investigationFixture struct {
	binary, issuer, controller, unrelated, wrongAudience string
	client                                               kubernetes.Interface
	cluster                                              dynamic.ResourceInterface
	config                                               *rest.Config
}

func (f investigationFixture) runMode(t *testing.T, ctx context.Context, mode string) {
	t.Helper()
	binary, issuer, controller, wrongAudience := f.binary, f.issuer, f.controller, f.wrongAudience
	client, config := f.client, f.config
	controllerToken := controller
	if mode != "auth-only" {
		controllerToken = investigationToken(t, ctx, client, "controller", []string{investigationAudience}, "controller-"+mode)
	}
	directory := investigationPKI(t)
	investigationWriteKubeconfig(t, directory, config)
	endpoint := startInvestigationGateway(t, binary, directory, issuer, config.CAData, mode)
	tokenPath := filepath.Join(directory, "projected-token")
	investigationProjectToken(t, tokenPath, controllerToken)
	connection, err := New(Config{Endpoint: endpoint, TokenFile: tokenPath, CAFile: filepath.Join(directory, "server-ca.crt")})
	if err != nil {
		t.Fatal(err)
	}
	cfg, err := connection.ClientConfig("", false)
	if err != nil {
		t.Fatal(err)
	}
	sdk, err := openshellv1.NewClient(cfg)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = sdk.Close() })
	healthContext, healthCancel := context.WithTimeout(ctx, 15*time.Second)
	defer healthCancel()
	investigationWaitHealthy(t, healthContext, sdk)
	user, err := sdk.Health().GetCurrentUser(ctx)
	if err != nil {
		t.Fatalf("Kubernetes token identity validation failed: %v", err)
	}
	if user.Subject != "system:serviceaccount:gateway-auth-test:controller" || user.IdentityProvider != "oidc" {
		t.Fatalf("unexpected token identity: %+v", user)
	}
	t.Logf("real Kubernetes-issued token accepted as %s; roles=%v", user.Subject, user.Roles)
	guest := investigationSDK(t, endpoint, directory, openshellv1.NoAuth())
	if _, err := guest.Sandboxes().Create(ctx, "default", "anonymous", &openshellv1.SandboxSpec{}); !openshellv1.IsUnauthenticated(err) {
		t.Fatalf("anonymous create should fail authentication: %v", err)
	}
	investigationProjectToken(t, tokenPath, wrongAudience)
	if _, err := sdk.Health().GetCurrentUser(ctx); !openshellv1.IsUnauthenticated(err) {
		t.Fatalf("wrong audience accepted: %v", err)
	}
	parts := strings.Split(controllerToken, ".")
	signature, err := base64.RawURLEncoding.DecodeString(parts[2])
	if err != nil || len(signature) == 0 {
		t.Fatal("invalid API-issued test signature")
	}
	signature[0] ^= 1
	parts[2] = base64.RawURLEncoding.EncodeToString(signature)
	investigationProjectToken(t, tokenPath, strings.Join(parts, "."))
	if _, err := sdk.Health().GetCurrentUser(ctx); !openshellv1.IsUnauthenticated(err) {
		t.Fatalf("invalid signature accepted: %v", err)
	}
	investigationProjectToken(t, tokenPath, "not-a-jwt")
	if _, err := sdk.Health().GetCurrentUser(ctx); !openshellv1.IsUnauthenticated(err) {
		t.Fatalf("malformed token accepted: %v", err)
	}
	investigationProjectToken(t, tokenPath, controllerToken)
	if mode == "required-roles" {
		if _, err := sdk.Workspaces().Create(ctx, "controller-roles-test", nil); !openshellv1.IsPermissionDenied(err) {
			t.Fatalf("expected roles policy to reject role-less Kubernetes token: %v", err)
		}
		if _, err := sdk.Sandboxes().Create(ctx, "default", "controller-roles-test", &openshellv1.SandboxSpec{}); !openshellv1.IsPermissionDenied(err) {
			t.Fatalf("expected role-less controller sandbox creation refusal: %v", err)
		}
		t.Log("BLOCKER: standard role policy rejects controller; projected token supplies no gateway role array")
		return
	}
	if mode == "audience-as-role" {
		if _, err := sdk.Workspaces().Create(ctx, "controller-audience-role", nil); !openshellv1.IsPermissionDenied(err) {
			t.Fatalf("controller should not be a platform admin under user-role policy: %v", err)
		}
		escalated := investigationToken(t, ctx, client, "unrelated", []string{investigationAudience, "openshell-admin"}, "unrelated-escalation")
		investigationProjectToken(t, tokenPath, escalated)
		if _, err := sdk.Workspaces().Create(ctx, "unrelated-escalated", nil); err != nil {
			t.Fatalf("expected demonstration of caller-chosen audience privilege escalation: %v", err)
		}
		t.Log("UNSAFE WORKAROUND: unrelated SA requested admin role in aud and created a workspace")
		return
	}

	investigationCLI(t, ctx, endpoint, directory, issuer, tokenPath)
	f.authOnly(t, ctx, sdk, tokenPath, controllerToken)
}

func (f investigationFixture) authOnly(t *testing.T, ctx context.Context, sdk *openshellv1.Client, tokenPath, controllerToken string) {
	t.Helper()
	client, cluster, unrelated, controller := f.client, f.cluster, f.unrelated, f.controller
	if _, err := sdk.Workspaces().Create(ctx, "controller-accepted", nil); err != nil {
		t.Fatalf("controller management mutation: %v", err)
	}
	investigationProjectToken(t, tokenPath, unrelated)
	user, err := sdk.Health().GetCurrentUser(ctx)
	if err != nil || user.Subject != "system:serviceaccount:gateway-auth-test:unrelated" {
		t.Fatalf("per-RPC token file replacement not observed: %v", err)
	}
	if _, err := sdk.Workspaces().Create(ctx, "unrelated-accepted", nil); err != nil {
		t.Fatalf("expected to demonstrate unsafe broad issuer authority: %v", err)
	}
	t.Log("ACCEPTED LIMITATION: auth-only mode grants unrelated SA management authority, despite distinct subject")
	renewed := investigationToken(t, ctx, client, "controller", []string{investigationAudience}, "controller-renewed")
	if renewed == controller {
		t.Fatal("TokenRequest did not produce a fresh bound token")
	}
	investigationProjectToken(t, tokenPath, renewed)
	user, err = sdk.Health().GetCurrentUser(ctx)
	if err != nil || user.Subject != "system:serviceaccount:gateway-auth-test:controller" {
		t.Fatalf("renewed token not accepted by existing SDK client: %v", err)
	}
	if err := os.Remove(tokenPath); err != nil {
		t.Fatal(err)
	}
	if _, err := sdk.Health().GetCurrentUser(ctx); err == nil {
		t.Fatal("missing token file silently reused cached credential")
	}
	investigationProjectToken(t, tokenPath, controllerToken)
	if err := client.CoreV1().Pods("gateway-auth-test").Delete(ctx, "controller-first", metav1.DeleteOptions{GracePeriodSeconds: new(int64)}); err != nil {
		t.Fatal(err)
	}
	// Independent online check demonstrates the bound credential is revoked.
	review, err := client.AuthenticationV1().TokenReviews().Create(ctx, &authenticationv1.TokenReview{Spec: authenticationv1.TokenReviewSpec{Token: controller, Audiences: []string{investigationAudience}}}, metav1.CreateOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if review.Status.Authenticated {
		t.Fatal("deleted-pod token still passed Kubernetes TokenReview")
	}
	if _, err := sdk.Health().GetCurrentUser(ctx); err != nil {
		t.Fatalf("expected to demonstrate offline JWT validation after bound pod deletion: %v", err)
	}
	t.Log("REVOCATION LIMIT: TokenReview rejects deleted-pod token, but gateway offline JWT verifier still accepts it")
	investigationProjectToken(t, tokenPath, renewed)
	// Prove controller sandbox create crosses auth and reaches the real driver.
	created := make(chan error, 1)
	go func() {
		_, err := sdk.Sandboxes().Create(ctx, "default", "kube-token-accepted", &openshellv1.SandboxSpec{Template: &openshellv1.SandboxTemplate{Image: "quay.io/carewright/auth-test:never-pulled"}})
		created <- err
	}()
	investigationWaitSandboxCount(t, ctx, cluster, 1)
	t.Log("controller token authenticated sandbox create and persisted an AgentSandbox CR")
	select {
	case err := <-created:
		if err == nil || !strings.Contains(err.Error(), "timed out waiting for gated workload Pod") {
			t.Fatalf("expected only envtest missing-workload limitation: %v", err)
		}
	case <-ctx.Done():
		t.Fatal("accepted sandbox create did not finish")
	}
	investigationWaitSandboxCount(t, ctx, cluster, 0)
}

func investigationSDK(t *testing.T, endpoint, directory string, auth openshellv1.AuthProvider) *openshellv1.Client {
	t.Helper()
	client, err := openshellv1.NewClient(openshellv1.Config{Address: endpoint, Auth: auth, TLS: &openshellv1.TLSConfig{CAFile: filepath.Join(directory, "server-ca.crt")}})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = client.Close() })
	return client
}

func investigationIssuer(t *testing.T, ctx context.Context, client kubernetes.Interface, config *rest.Config) string {
	t.Helper()
	anonymousHTTP, err := rest.HTTPClientFor(&rest.Config{Host: config.Host, TLSClientConfig: rest.TLSClientConfig{CAData: config.CAData}})
	if err != nil {
		t.Fatal(err)
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, config.Host+"/.well-known/openid-configuration", nil)
	if err != nil {
		t.Fatal(err)
	}
	response, err := anonymousHTTP.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("issuer discovery before explicit public-discovery grant: HTTP %d", response.StatusCode)
	if err := response.Body.Close(); err != nil {
		t.Fatal(err)
	}
	_, err = client.RbacV1().ClusterRoleBindings().Create(ctx, &rbacv1.ClusterRoleBinding{ObjectMeta: metav1.ObjectMeta{Name: "gateway-test-public-issuer-discovery"}, RoleRef: rbacv1.RoleRef{APIGroup: "rbac.authorization.k8s.io", Kind: "ClusterRole", Name: "system:service-account-issuer-discovery"}, Subjects: []rbacv1.Subject{{APIGroup: "rbac.authorization.k8s.io", Kind: "Group", Name: "system:unauthenticated"}}}, metav1.CreateOptions{})
	if err != nil {
		t.Fatal(err)
	}
	data, err := client.CoreV1().RESTClient().Get().AbsPath("/.well-known/openid-configuration").DoRaw(ctx)
	if err != nil {
		t.Fatal(err)
	}
	var discovery struct {
		Issuer string `json:"issuer"`
	}
	if err := json.Unmarshal(data, &discovery); err != nil || discovery.Issuer == "" {
		t.Fatal("missing issuer discovery metadata")
	}
	return discovery.Issuer
}

func investigationToken(t *testing.T, ctx context.Context, client kubernetes.Interface, serviceAccount string, audiences []string, podName string) string {
	t.Helper()
	pod, err := client.CoreV1().Pods("gateway-auth-test").Create(ctx, &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: podName}, Spec: corev1.PodSpec{ServiceAccountName: serviceAccount, Containers: []corev1.Container{{Name: "not-started", Image: "quay.io/carewright/auth-test:never-pulled"}}}}, metav1.CreateOptions{})
	if err != nil {
		t.Fatal(err)
	}
	lifetime := int64(600)
	token, err := client.CoreV1().ServiceAccounts("gateway-auth-test").CreateToken(ctx, serviceAccount, &authenticationv1.TokenRequest{Spec: authenticationv1.TokenRequestSpec{Audiences: audiences, ExpirationSeconds: &lifetime, BoundObjectRef: &authenticationv1.BoundObjectReference{APIVersion: "v1", Kind: "Pod", Name: pod.Name, UID: pod.UID}}}, metav1.CreateOptions{})
	if err != nil {
		t.Fatal("TokenRequest failed; response details suppressed")
	}
	return token.Status.Token
}

func startInvestigationGateway(t *testing.T, binary, directory, issuer string, issuerCA []byte, mode string) string {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := listener.Addr().String()
	if err := listener.Close(); err != nil {
		t.Fatal(err)
	}
	public, private, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	privateDER, err := x509.MarshalPKCS8PrivateKey(private)
	if err != nil {
		t.Fatal(err)
	}
	publicDER, err := x509.MarshalPKIXPublicKey(public)
	if err != nil {
		t.Fatal(err)
	}
	investigationWriteFile(t, filepath.Join(directory, "signing.pem"), pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: privateDER}))
	investigationWriteFile(t, filepath.Join(directory, "public.pem"), pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: publicDER}))
	investigationWriteFile(t, filepath.Join(directory, "kid"), []byte("gateway-test"))
	investigationWriteFile(t, filepath.Join(directory, "issuer-ca.crt"), issuerCA)
	issuerTrust := ""
	if os.Getenv("OPENSHELL_GATEWAY_TEST_VERSION") != "0.1.3" {
		issuerTrust = fmt.Sprintf("ca_bundle = %q\n", filepath.Join(directory, "issuer-ca.crt"))
	}
	adminRole, userRole, rolesClaim := "", "", "roles"
	if mode != "auth-only" {
		adminRole = "openshell-admin"
		userRole = "openshell-user"
	}
	if mode == "audience-as-role" {
		userRole = investigationAudience
		rolesClaim = "aud"
	}
	config := fmt.Sprintf(`[openshell]
version = 2
[openshell.gateway]
bind_address = %q
compute_driver = "kubernetes"
[openshell.gateway.tls]
cert_path = %q
key_path = %q
[openshell.gateway.mtls_auth]
enabled = false
[openshell.gateway.auth]
allow_unauthenticated_users = false
[openshell.gateway.oidc]
issuer = %q
audience = %q
roles_claim = %q
admin_role = %q
user_role = %q
%s[openshell.gateway.gateway_jwt]
signing_key_path = %q
public_key_path = %q
kid_path = %q
[openshell.drivers.kubernetes]
namespace = "gateway-auth-test"
grpc_endpoint = %q
sandbox_uid = 10001
sandbox_gid = 10001
`, address, filepath.Join(directory, "server.crt"), filepath.Join(directory, "server.key"), issuer, investigationAudience, rolesClaim, adminRole, userRole, issuerTrust, filepath.Join(directory, "signing.pem"), filepath.Join(directory, "public.pem"), filepath.Join(directory, "kid"), "https://"+address)
	path := filepath.Join(directory, "gateway.toml")
	investigationWriteFile(t, path, []byte(config))
	logs, err := os.OpenFile(filepath.Join(directory, "gateway.log"), os.O_CREATE|os.O_WRONLY, 0600)
	if err != nil {
		t.Fatal(err)
	}
	command := exec.Command(binary, "--config", path, "--db-url", "sqlite:"+filepath.Join(directory, "gateway.db"))
	command.Env = []string{"PATH=" + os.Getenv("PATH"), "HOME=" + directory, "XDG_CONFIG_HOME=" + directory, "XDG_STATE_HOME=" + directory, "KUBECONFIG=" + filepath.Join(directory, "kubeconfig")}
	if issuerTrust == "" {
		command.Env = append(command.Env, "SSL_CERT_FILE="+filepath.Join(directory, "issuer-ca.crt"))
	}
	command.Stdout, command.Stderr = logs, logs
	if err := command.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		_ = command.Process.Kill()
		_ = command.Wait()
		_ = logs.Close()
		if t.Failed() {
			t.Logf("isolated gateway diagnostics: %s", investigationReadFile(t, filepath.Join(directory, "gateway.log")))
		}
	})
	return "https://" + address
}

// Keep this harness independent of mTLS so that feature can be reverted
// without deleting the Kubernetes-token investigation evidence.
func investigationCluster(t *testing.T) (dynamic.ResourceInterface, *rest.Config) {
	t.Helper()
	preserve := true
	environment := &envtest.Environment{CRDs: []*apiextensionsv1.CustomResourceDefinition{{
		ObjectMeta: metav1.ObjectMeta{Name: "sandboxes.agents.x-k8s.io"},
		Spec: apiextensionsv1.CustomResourceDefinitionSpec{
			Group: "agents.x-k8s.io", Scope: apiextensionsv1.NamespaceScoped,
			Names:    apiextensionsv1.CustomResourceDefinitionNames{Plural: "sandboxes", Singular: "sandbox", Kind: "Sandbox", ListKind: "SandboxList"},
			Versions: []apiextensionsv1.CustomResourceDefinitionVersion{{Name: "v1beta1", Served: true, Storage: true, Schema: &apiextensionsv1.CustomResourceValidation{OpenAPIV3Schema: &apiextensionsv1.JSONSchemaProps{Type: "object", XPreserveUnknownFields: &preserve}}}},
		},
	}}}
	// Envtest otherwise advertises a host-network address different from its
	// loopback bind address in jwks_uri. No discovery proxy or fake issuer is used.
	environment.ControlPlane.GetAPIServer().Configure().Set("advertise-address", "127.0.0.1")
	config, err := environment.Start()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := environment.Stop(); err != nil {
			t.Error(err)
		}
	})
	client, err := kubernetes.NewForConfig(config)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if _, err := client.CoreV1().Namespaces().Create(ctx, &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: "gateway-auth-test"}}, metav1.CreateOptions{}); err != nil {
		t.Fatal(err)
	}
	dynamicClient, err := dynamic.NewForConfig(config)
	if err != nil {
		t.Fatal(err)
	}
	return dynamicClient.Resource(schema.GroupVersionResource{Group: "agents.x-k8s.io", Version: "v1beta1", Resource: "sandboxes"}).Namespace("gateway-auth-test"), config
}

func investigationWriteKubeconfig(t *testing.T, directory string, config *rest.Config) {
	t.Helper()
	kubeconfig := clientcmdapi.Config{Clusters: map[string]*clientcmdapi.Cluster{"test": {Server: config.Host, CertificateAuthorityData: config.CAData}}, AuthInfos: map[string]*clientcmdapi.AuthInfo{"test": {ClientCertificateData: config.CertData, ClientKeyData: config.KeyData}}, Contexts: map[string]*clientcmdapi.Context{"test": {Cluster: "test", AuthInfo: "test"}}, CurrentContext: "test"}
	data, err := clientcmd.Write(kubeconfig)
	if err != nil {
		t.Fatal(err)
	}
	investigationWriteFile(t, filepath.Join(directory, "kubeconfig"), data)
}

func investigationPKI(t *testing.T) string {
	t.Helper()
	directory := t.TempDir()
	authority, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	root := &x509.Certificate{SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: "Investigation server CA"}, NotBefore: time.Now().Add(-time.Minute), NotAfter: time.Now().Add(time.Hour), IsCA: true, BasicConstraintsValid: true, KeyUsage: x509.KeyUsageCertSign}
	rootDER, err := x509.CreateCertificate(rand.Reader, root, root, &authority.PublicKey, authority)
	if err != nil {
		t.Fatal(err)
	}
	serverKey, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	server := &x509.Certificate{SerialNumber: big.NewInt(2), Subject: pkix.Name{CommonName: "Investigation gateway"}, NotBefore: root.NotBefore, NotAfter: root.NotAfter, DNSNames: []string{"localhost"}, IPAddresses: []net.IP{net.ParseIP("127.0.0.1")}, KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
	serverDER, err := x509.CreateCertificate(rand.Reader, server, root, &serverKey.PublicKey, authority)
	if err != nil {
		t.Fatal(err)
	}
	keyDER, err := x509.MarshalPKCS8PrivateKey(serverKey)
	if err != nil {
		t.Fatal(err)
	}
	investigationWriteFile(t, filepath.Join(directory, "server-ca.crt"), pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: rootDER}))
	investigationWriteFile(t, filepath.Join(directory, "server.crt"), pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: serverDER}))
	investigationWriteFile(t, filepath.Join(directory, "server.key"), pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: keyDER}))
	return directory
}

func investigationReadFile(t *testing.T, path string) []byte {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return data
}
func investigationWriteFile(t *testing.T, path string, data []byte) {
	t.Helper()
	if err := os.WriteFile(path, data, 0600); err != nil {
		t.Fatal(err)
	}
}
func investigationWaitHealthy(t *testing.T, ctx context.Context, sdk *openshellv1.Client) {
	t.Helper()
	for ctx.Err() == nil {
		attempt, cancel := context.WithTimeout(ctx, time.Second)
		_, err := sdk.Health().Check(attempt)
		cancel()
		if err == nil {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	t.Fatal("pinned gateway did not become healthy")
}
func investigationWaitSandboxCount(t *testing.T, ctx context.Context, client dynamic.ResourceInterface, count int) {
	t.Helper()
	for ctx.Err() == nil {
		resources, err := client.List(ctx, metav1.ListOptions{})
		if err != nil {
			t.Fatal(err)
		}
		if len(resources.Items) == count {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	t.Fatalf("timed out awaiting %d Sandbox resources", count)
}

func investigationProjectToken(t *testing.T, path, token string) {
	t.Helper()
	// Atomic replacement, like the file-generation change a projected mount exposes.
	investigationWriteFile(t, path+".next", []byte(token))
	if err := os.Rename(path+".next", path); err != nil {
		t.Fatal(err)
	}
}

// The real release CLI must consume bootstrap tokens without certificates or a
// persistent profile in the developer's home directory.
func investigationCLI(t *testing.T, ctx context.Context, endpoint, directory, issuer, tokenPath string) {
	t.Helper()
	binary := os.Getenv("OPENSHELL_CLI_TEST_BINARY")
	if binary == "" {
		t.Log("CLI integration skipped; set OPENSHELL_CLI_TEST_BINARY")
		return
	}
	root := filepath.Join(directory, "cli-config")
	library, err := filepath.Abs("../../scripts/lib/openshell-auth.sh")
	if err != nil {
		t.Fatal(err)
	}
	command := exec.CommandContext(ctx, "bash", "-c", `source "$1"; openshell_cli_credentials "$2" "$3" "$4" "$5" "$6"`, "bootstrap-cli", library, root, endpoint, issuer, tokenPath, filepath.Join(directory, "server-ca.crt"))
	if output, err := command.CombinedOutput(); err != nil {
		t.Fatalf("CLI credential preparation: %v: %s", err, output)
	}
	run := func(args ...string) []byte {
		t.Helper()
		command := exec.CommandContext(ctx, binary, append([]string{"--gateway", "carewright-bootstrap", "--gateway-endpoint", endpoint}, args...)...)
		command.Env = []string{"PATH=" + os.Getenv("PATH"), "HOME=" + directory, "XDG_CONFIG_HOME=" + root, "OPENSHELL_NO_BROWSER=1", "OPENSHELL_GATEWAY_INSECURE=false"}
		output, err := command.CombinedOutput()
		if err != nil {
			t.Fatalf("authenticated CLI profile operation: %v: %s", err, output)
		}
		return output
	}
	catalog := run("provider", "profile", "list", "--workspace", "default", "-o", "json")
	var profiles []json.RawMessage
	if err := json.Unmarshal(catalog, &profiles); err != nil {
		t.Fatal("CLI catalog changed from bootstrap array contract")
	}
	profileSource, err := filepath.Abs("../../config/bootstrap/profiles/carewright-service-tokens.yaml.tmpl")
	if err != nil {
		t.Fatal(err)
	}
	profile := filepath.Join(directory, "carewright-service-tokens.yaml")
	investigationWriteFile(t, profile, investigationReadFile(t, profileSource))
	run("provider", "profile", "lint", "--file", profile, "--workspace", "default")
	run("provider", "profile", "import", "--file", profile, "--workspace", "default")
	exported := run("provider", "profile", "export", "carewright-service-tokens", "--workspace", "default", "-o", "json")
	var imported struct {
		ID      string `json:"id"`
		Version int64  `json:"resource_version"`
	}
	if err := json.Unmarshal(exported, &imported); err != nil || imported.ID != "carewright-service-tokens" || imported.Version < 1 {
		t.Fatal("CLI export changed from bootstrap id/resource_version contract")
	}
	t.Log("real release CLI authenticated profile list/lint/import/export using isolated token/CA files and no client certificate")
}
