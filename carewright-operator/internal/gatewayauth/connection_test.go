// Copyright 2026. Licensed under the Apache License, Version 2.0.

package gatewayauth

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	openshellv1 "github.com/ai-openshell/sdk-go/openshell/v1"
	pb "github.com/ai-openshell/sdk-go/proto/openshellv1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

func validConfig() Config {
	return Config{Mode: ModeOIDC, Endpoint: "https://gateway.test:8080", Issuer: "https://issuer.test/realm", ClientID: "controller", Audience: "openshell", ClientSecretFile: "/projected/client-secret"}
}

func TestGatewayConfigFailsClosed(t *testing.T) {
	tests := []struct {
		name   string
		change func(*Config)
	}{
		{"missing endpoint", func(c *Config) { c.Endpoint = "" }},
		{"plaintext", func(c *Config) { c.Endpoint = "http://gateway.test:8080" }},
		{"userinfo", func(c *Config) { c.Endpoint = "https://sensitive@gateway.test" }},
		{"path", func(c *Config) { c.Endpoint += "/other" }},
		{"query", func(c *Config) { c.Endpoint += "?token=sensitive" }},
		{"fragment", func(c *Config) { c.Endpoint += "#sensitive" }},
		{"port", func(c *Config) { c.Endpoint = "https://gateway.test:65536" }},
		{"missing issuer", func(c *Config) { c.Issuer = "" }},
		{"plaintext issuer", func(c *Config) { c.Issuer = "http://issuer.test" }},
		{"missing client", func(c *Config) { c.ClientID = "" }},
		{"missing audience", func(c *Config) { c.Audience = "" }},
		{"missing secret reference", func(c *Config) { c.ClientSecretFile = "" }},
		{"unknown mode", func(c *Config) { c.Mode = "apikey" }},
		{"anonymous without acknowledgement", func(c *Config) { *c = Config{Endpoint: c.Endpoint, Mode: ModeNone} }},
		{"anonymous discards credentials", func(c *Config) { c.Mode = ModeNone; c.DevInsecure = true }},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			config := validConfig()
			tt.change(&config)
			_, err := New(config)
			if !errors.Is(err, ErrConfiguration) {
				t.Fatalf("expected configuration refusal, got %v", err)
			}
			if strings.Contains(err.Error(), "sensitive") {
				t.Fatal("configuration error disclosed input")
			}
		})
	}
}

func TestGatewayEndpointBinding(t *testing.T) {
	connection, err := New(validConfig())
	if err != nil {
		t.Fatal(err)
	}
	for _, endpoint := range []string{"http://gateway.test:8080", "https://attacker.test", "https://gateway.test:8081", "https://gateway.test:8080/path", "https://gateway.test:8080?x=y"} {
		if _, err := connection.ClientConfig(endpoint, false); !errors.Is(err, ErrConfiguration) {
			t.Errorf("untrusted endpoint accepted: %s", endpoint)
		}
	}
	for _, endpoint := range []string{"", "https://gateway.test:8080", "https://GATEWAY.test:8080/"} {
		cfg, err := connection.ClientConfig(endpoint, false)
		if err != nil {
			t.Fatal(err)
		}
		if cfg.Address != validConfig().Endpoint || !cfg.Auth.RequireTransportSecurity() {
			t.Fatal("unexpected connection configuration")
		}
	}
	if _, err := connection.ClientConfig("", true); !errors.Is(err, ErrConfiguration) {
		t.Fatal("TLS bypass accepted")
	}
}

func TestGatewayAnonymousRequiresExplicitOptIn(t *testing.T) {
	connection, err := New(Config{Endpoint: "http://gateway.test:8080", Mode: ModeNone, DevInsecure: true})
	if err != nil {
		t.Fatal(err)
	}
	config, err := connection.ClientConfig("", true)
	if err != nil {
		t.Fatal(err)
	}
	headers, err := config.Auth.GetRequestMetadata(context.Background())
	if err != nil || len(headers) != 0 {
		t.Fatal("anonymous provider sent credentials")
	}
	if _, err := connection.ClientConfig("http://attacker.test", true); !errors.Is(err, ErrConfiguration) {
		t.Fatal("anonymous endpoint override accepted")
	}
}

func TestGatewayEnvironment(t *testing.T) {
	for _, name := range []string{"OPENSHELL_SERVICE_ACCOUNT_TOKEN_FILE", "OPENSHELL_GATEWAY_ENDPOINT", "OPENSHELL_OIDC_ISSUER", "OPENSHELL_OIDC_CLIENT_ID", "OPENSHELL_OIDC_AUDIENCE", "OPENSHELL_OIDC_CLIENT_SECRET_FILE", "OPENSHELL_GATEWAY_CA_FILE", "OPENSHELL_OIDC_SCOPES", "OPENSHELL_AUTH_MODE", "OPENSHELL_DEV_INSECURE", "OPENSHELL_GATEWAY_INSECURE"} {
		t.Setenv(name, "")
	}
	if _, err := FromEnvironment(); !errors.Is(err, ErrConfiguration) {
		t.Fatal("empty configuration did not fail closed")
	}
	c := validConfig()
	t.Setenv("OPENSHELL_AUTH_MODE", ModeOIDC)
	t.Setenv("OPENSHELL_GATEWAY_ENDPOINT", c.Endpoint)
	t.Setenv("OPENSHELL_OIDC_ISSUER", c.Issuer)
	t.Setenv("OPENSHELL_OIDC_CLIENT_ID", c.ClientID)
	t.Setenv("OPENSHELL_OIDC_AUDIENCE", c.Audience)
	t.Setenv("OPENSHELL_OIDC_CLIENT_SECRET_FILE", c.ClientSecretFile)
	if _, err := FromEnvironment(); err != nil {
		t.Fatal(err)
	}
	t.Setenv("OPENSHELL_GATEWAY_INSECURE", "true")
	if _, err := FromEnvironment(); !errors.Is(err, ErrConfiguration) {
		t.Fatal("environment TLS bypass accepted")
	}
}

func newTestIssuer(t *testing.T) (*httptest.Server, *atomic.Int32) {
	t.Helper()
	var exchanges atomic.Int32
	issuer := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		issuerURL := "https://" + r.Host
		switch r.URL.Path {
		case "/.well-known/openid-configuration":
			_ = json.NewEncoder(w).Encode(map[string]any{"issuer": issuerURL, "token_endpoint": issuerURL + "/token", "authorization_endpoint": issuerURL + "/authorize"})
		case "/token":
			if err := r.ParseForm(); err != nil {
				http.Error(w, "bad form", 400)
				return
			}
			n := exchanges.Add(1)
			want := "first-secret"
			expiry := 1
			if n > 1 {
				want = "second-secret"
				expiry = 120
			}
			if r.PostForm.Get("client_secret") != want || r.PostForm.Get("client_id") != "controller" || r.PostForm.Get("audience") != "openshell" || r.PostForm.Get("grant_type") != "client_credentials" {
				w.WriteHeader(http.StatusUnauthorized)
				_, _ = w.Write([]byte(`{"error":"invalid_client","error_description":"sensitive upstream detail"}`))
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"access_token": fmt.Sprintf("fixture-token-%d", n), "token_type": "Bearer", "expires_in": expiry})
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(issuer.Close)
	// The pinned SDK uses the default HTTP transport for issuer discovery/token
	// exchange. Test-only trust is isolated to this non-parallel test process.
	oldTransport := http.DefaultTransport
	http.DefaultTransport = issuer.Client().Transport
	t.Cleanup(func() { http.DefaultTransport = oldTransport })

	return issuer, &exchanges
}

func newTestGateway(t *testing.T, issuer *httptest.Server) (string, string, *atomic.Int32) {
	t.Helper()
	caPath := filepath.Join(t.TempDir(), "ca.crt")
	cert := issuer.TLS.Certificates[0]
	if err := os.WriteFile(caPath, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: cert.Certificate[0]}), 0600); err != nil {
		t.Fatal(err)
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	var creates atomic.Int32
	server := grpc.NewServer(grpc.Creds(credentials.NewTLS(&tls.Config{MinVersion: tls.VersionTLS12, Certificates: []tls.Certificate{cert}})), grpc.UnaryInterceptor(func(ctx context.Context, req any, _ *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
		md, _ := metadata.FromIncomingContext(ctx)
		auth := md.Get("authorization")
		if len(auth) != 1 || (auth[0] != "Bearer fixture-token-1" && auth[0] != "Bearer fixture-token-2") {
			return nil, status.Error(codes.Unauthenticated, "sensitive invalid credential detail")
		}
		if req.(*pb.CreateSandboxRequest).Name == "forbidden" {
			return nil, status.Error(codes.PermissionDenied, "sensitive permission detail")
		}
		creates.Add(1)
		return handler(ctx, req)
	}))
	pb.RegisterOpenShellServer(server, &fixtureGateway{})
	go func() { _ = server.Serve(listener) }()
	t.Cleanup(server.Stop)

	return "https://" + listener.Addr().String(), caPath, &creates
}

// TestGatewayOIDCRotationAndRefusal exercises the real SDK's TLS/gRPC transport
// and renewable OIDC provider against protocol fixtures, NOT a real gateway or
// a cryptographic JWT validator. The pinned-gateway exit test is separate work.
func TestGatewayOIDCRotationAndRefusal(t *testing.T) {
	directory := t.TempDir()
	secretPath := filepath.Join(directory, "client-secret")
	// Model kubelet's projected-volume pattern: a stable file symlink through
	// ..data, with an atomic replacement of the ..data directory symlink.
	if err := os.Symlink("..data/client-secret", secretPath); err != nil {
		t.Fatal(err)
	}
	revision := 0
	writeSecret := func(value string) {
		t.Helper()
		revision++
		name := fmt.Sprintf("revision-%d", revision)
		path := filepath.Join(directory, name)
		if err := os.Mkdir(path, 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(path, "client-secret"), []byte(value), 0600); err != nil {
			t.Fatal(err)
		}
		next := filepath.Join(directory, "..data.next")
		if err := os.Symlink(name, next); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(next, filepath.Join(directory, "..data")); err != nil {
			t.Fatal(err)
		}
	}
	writeSecret("first-secret")
	issuer, exchanges := newTestIssuer(t)
	endpoint, caPath, creates := newTestGateway(t, issuer)
	config := validConfig()
	config.Endpoint = endpoint
	config.Issuer = issuer.URL
	config.ClientSecretFile = secretPath
	config.CAFile = caPath
	connection, err := New(config)
	if err != nil {
		t.Fatal(err)
	}
	newClient := func(auth openshellv1.AuthProvider) *openshellv1.Client {
		t.Helper()
		cfg, err := connection.ClientConfig("", false)
		if err != nil {
			t.Fatal(err)
		}
		if auth != nil {
			cfg.Auth = auth
		}
		sdk, err := openshellv1.NewClient(cfg)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = sdk.Close() })
		return sdk
	}
	create := func(c *openshellv1.Client, name string) error {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_, err := c.Sandboxes().Create(ctx, "default", name, &openshellv1.SandboxSpec{})
		return err
	}
	for _, auth := range []openshellv1.AuthProvider{openshellv1.NoAuth(), openshellv1.StaticToken("invalid")} {
		if err := create(newClient(auth), "unauthorized"); !openshellv1.IsUnauthenticated(err) {
			t.Fatalf("wanted explicit authentication refusal, got %v", err)
		}
	}
	if creates.Load() != 0 {
		t.Fatal("unauthorized creation reached handler")
	}
	if err := create(newClient(nil), "first"); err != nil {
		t.Fatal(err)
	}
	// Rotate the projected file between exchanges; recreate SDK clients while
	// retaining Connection so token caching survives those client lifetimes.
	writeSecret("second-secret")
	if err := create(newClient(nil), "rotated"); err != nil {
		t.Fatal(err)
	}
	if err := create(newClient(nil), "cached"); err != nil {
		t.Fatal(err)
	}
	if exchanges.Load() != 2 {
		t.Fatalf("wanted two exchanges with cached token reuse, got %d", exchanges.Load())
	}
	err = create(newClient(nil), "forbidden")
	if !openshellv1.IsPermissionDenied(err) {
		t.Fatalf("wanted permission denied, got %v", err)
	}
	reason, safe := Failure(err)
	if reason != "GatewayPermissionDenied" || strings.Contains(safe.Error(), "sensitive") {
		t.Fatal("permission error was not safely classified")
	}
	// A fresh provider must not silently become anonymous when credentials fail.
	writeSecret("wrong-secret")
	broken, err := New(config)
	if err != nil {
		t.Fatal(err)
	}
	cfg, err := broken.ClientConfig("", false)
	if err != nil {
		t.Fatal(err)
	}
	_, err = cfg.Auth.GetRequestMetadata(context.Background())
	reason, safe = Failure(err)
	if reason != "GatewayAuthenticationFailed" || safe == nil || strings.Contains(err.Error(), "sensitive") {
		t.Fatalf("unsafe renewal refusal: %v", err)
	}
	// The gateway CA is not globally trusted by the SDK gRPC client.
	untrusted, err := openshellv1.NewClient(openshellv1.Config{Address: config.Endpoint, Auth: openshellv1.StaticToken("fixture-token-2")})
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = untrusted.Close() }()
	if err := create(untrusted, "untrusted"); err == nil {
		t.Fatal("untrusted TLS certificate accepted")
	}
}

type fixtureGateway struct {
	pb.UnimplementedOpenShellServer
}

func (*fixtureGateway) CreateSandbox(_ context.Context, _ *pb.CreateSandboxRequest) (*pb.SandboxResponse, error) {
	return &pb.SandboxResponse{}, nil
}

func TestGatewayFailureClassification(t *testing.T) {
	for _, tt := range []struct {
		err    error
		reason string
	}{
		{fmt.Errorf("wrapper: %w", ErrConfiguration), "GatewayConfigurationInvalid"},
		{ErrTLS, "GatewayTLSConfigurationInvalid"},
		{&openshellv1.StatusError{Code: openshellv1.ErrorUnauthenticated, Message: "sensitive"}, "GatewayAuthenticationFailed"},
		{&openshellv1.StatusError{Code: openshellv1.ErrorPermissionDenied, Message: "sensitive"}, "GatewayPermissionDenied"},
	} {
		reason, safe := Failure(tt.err)
		if reason != tt.reason || safe == nil || strings.Contains(safe.Error(), "sensitive") {
			t.Fatalf("unexpected safe failure: %s %v", reason, safe)
		}
	}
	if reason, safe := Failure(errors.New("ordinary error")); reason != "" || safe != nil {
		t.Fatal("non-auth error misclassified")
	}
}

func TestGatewayExpiredTokenIsNotSentAfterRenewalFailure(t *testing.T) {
	issuer, exchanges := newTestIssuer(t)
	secretPath := filepath.Join(t.TempDir(), "client-secret")
	if err := os.WriteFile(secretPath, []byte("first-secret"), 0600); err != nil {
		t.Fatal(err)
	}
	config := validConfig()
	config.Issuer = issuer.URL
	config.ClientSecretFile = secretPath
	connection, err := New(config)
	if err != nil {
		t.Fatal(err)
	}
	cfg, err := connection.ClientConfig("", false)
	if err != nil {
		t.Fatal(err)
	}
	headers, err := cfg.Auth.GetRequestMetadata(context.Background())
	if err != nil || headers["authorization"] != "Bearer fixture-token-1" {
		t.Fatalf("initial acquisition failed: %v", err)
	}
	if err := os.WriteFile(secretPath, []byte(""), 0600); err != nil {
		t.Fatal(err)
	}
	// The first fixture token has a one-second lifetime. After expiry there must
	// be an acquisition failure, not a cached token or anonymous fallback.
	time.Sleep(1100 * time.Millisecond)
	headers, err = cfg.Auth.GetRequestMetadata(context.Background())
	if err == nil || len(headers) != 0 {
		t.Fatal("expired token was reused after renewal failure")
	}
	if reason, safe := Failure(err); reason != "GatewayAuthenticationFailed" || safe == nil {
		t.Fatalf("unexpected renewal error: %v", err)
	}
	if exchanges.Load() != 1 {
		t.Fatal("empty secret was sent to the issuer")
	}
}

func TestGatewayServiceAccountConfiguration(t *testing.T) {
	valid := Config{Endpoint: "https://gateway.test:8080", TokenFile: "/projected/token"}
	for _, change := range []func(*Config){
		func(c *Config) { c.Endpoint = "http://gateway.test:8080" },
		func(c *Config) { c.TokenFile = "" },
		func(c *Config) { c.Issuer = "https://issuer.test" },
		func(c *Config) { c.Mode = ModeNone; c.DevInsecure = true },
		func(c *Config) { *c = validConfig(); c.TokenFile = "/projected/token" },
	} {
		config := valid
		change(&config)
		if _, err := New(config); !errors.Is(err, ErrConfiguration) {
			t.Fatalf("expected configuration refusal: %v", err)
		}
	}
	for _, name := range []string{"OPENSHELL_AUTH_MODE", "OPENSHELL_GATEWAY_INSECURE", "OPENSHELL_OIDC_ISSUER", "OPENSHELL_OIDC_CLIENT_ID", "OPENSHELL_OIDC_AUDIENCE", "OPENSHELL_OIDC_CLIENT_SECRET_FILE", "OPENSHELL_OIDC_SCOPES"} {
		t.Setenv(name, "")
	}
	t.Setenv("OPENSHELL_GATEWAY_ENDPOINT", valid.Endpoint)
	t.Setenv("OPENSHELL_SERVICE_ACCOUNT_TOKEN_FILE", valid.TokenFile)
	connection, err := FromEnvironment()
	if err != nil {
		t.Fatal(err)
	}
	if connection.config.Mode != ModeServiceAccount {
		t.Fatal("default is not serviceaccount")
	}
	for _, endpoint := range []string{"https://attacker.test", "http://gateway.test:8080"} {
		if _, err := connection.ClientConfig(endpoint, false); !errors.Is(err, ErrConfiguration) {
			t.Fatal("untrusted credential destination accepted")
		}
	}
	if _, err := connection.ClientConfig("", true); !errors.Is(err, ErrConfiguration) {
		t.Fatal("TLS bypass accepted")
	}
}

func TestGatewayServiceAccountProjectionRotation(t *testing.T) {
	directory := t.TempDir()
	tokenPath := filepath.Join(directory, "token")
	if err := os.Symlink("..data/token", tokenPath); err != nil {
		t.Fatal(err)
	}
	project := func(generation, value string) {
		t.Helper()
		if err := os.Mkdir(filepath.Join(directory, generation), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(directory, generation, "token"), []byte(value), 0600); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(generation, filepath.Join(directory, "..next")); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(filepath.Join(directory, "..next"), filepath.Join(directory, "..data")); err != nil {
			t.Fatal(err)
		}
	}
	project("first", "fixture-token-1\n")
	issuer, _ := newTestIssuer(t)
	endpoint, caPath, creates := newTestGateway(t, issuer)
	connection, err := New(Config{Endpoint: endpoint, TokenFile: tokenPath, CAFile: caPath})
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
	defer func() { _ = sdk.Close() }()
	create := func() error {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_, err := sdk.Sandboxes().Create(ctx, "default", "controller", &openshellv1.SandboxSpec{})
		return err
	}
	if err := create(); err != nil {
		t.Fatal(err)
	}
	project("renewed", "fixture-token-2")
	headers, err := cfg.Auth.GetRequestMetadata(context.Background())
	if err != nil || headers["authorization"] != "Bearer fixture-token-2" {
		t.Fatal("projected generation not reloaded")
	}
	if err := create(); err != nil {
		t.Fatal(err)
	}
	project("invalid", "sensitive\nheader")
	if _, err := cfg.Auth.GetRequestMetadata(context.Background()); err != ErrAuthentication {
		t.Fatalf("unsafe metadata error: %v", err)
	}
	project("empty", "\n")
	if err := create(); err == nil {
		t.Fatal("empty file did not fail closed")
	}
	if err := os.Remove(tokenPath); err != nil {
		t.Fatal(err)
	}
	if err := create(); err == nil {
		t.Fatal("missing file reused credential")
	} else if reason, safe := Failure(err); reason != "GatewayAuthenticationFailed" || safe != ErrAuthentication {
		t.Fatalf("missing token was not classified safely: %v", err)
	}
	if creates.Load() != 2 {
		t.Fatal("invalid credential reached sandbox handler")
	}
}
