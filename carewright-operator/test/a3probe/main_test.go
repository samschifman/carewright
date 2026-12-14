// Copyright 2026. Licensed under the Apache License, Version 2.0.
package main

import (
	"context"
	"crypto/tls"
	"encoding/base64"
	"encoding/json"
	"encoding/pem"
	"fmt"
	"net"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"

	pb "github.com/ai-openshell/sdk-go/proto/openshellv1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/status"
)

type fixture struct {
	pb.UnimplementedOpenShellServer
	code codes.Code
}

func (f *fixture) CreateSandbox(context.Context, *pb.CreateSandboxRequest) (*pb.SandboxResponse, error) {
	if f.code != codes.OK {
		return nil, status.Error(f.code, "fixture-only detail must not enter evidence")
	}
	return &pb.SandboxResponse{}, nil
}

func TestRefusalRequiresUnauthenticated(t *testing.T) {
	for _, code := range []codes.Code{codes.Unauthenticated,
		codes.PermissionDenied,
		codes.InvalidArgument,
		codes.DeadlineExceeded,
		codes.Unavailable,
		codes.OK} {
		t.Run(code.String(), func(t *testing.T) {
			tlsFixture := httptest.NewTLSServer(nil)
			defer tlsFixture.Close()
			cert := tlsFixture.TLS.Certificates[0]
			listener, err := net.Listen("tcp", "127.0.0.1:0")
			if err != nil {
				t.Fatal(err)
			}
			server := grpc.NewServer(grpc.Creds(credentials.NewTLS(&tls.Config{MinVersion: tls.VersionTLS12,
				Certificates: []tls.Certificate{cert}})))
			pb.RegisterOpenShellServer(server, &fixture{code: code})
			go func() { _ = server.Serve(listener) }()
			defer server.Stop()
			ca := filepath.Join(t.TempDir(), "ca.crt")
			if err = os.WriteFile(ca,
				pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE",
					Bytes: cert.Certificate[0]}),
				0600); err != nil {
				t.Fatal(err)
			}
			value := refusal("https://"+listener.Addr().String(), ca, "", "synthetic", "fixture-image")
			if value.Passed != (code == codes.Unauthenticated) {
				t.Fatalf("incorrect acceptance for %s", code)
			}
			data, _ := json.Marshal(value)
			if string(data) == "" {
				t.Fatal("missing structured output")
			}
		})
	}
	if value := refusal("http://gateway.invalid", "/ca", "", "synthetic", "fixture"); value.Passed {
		t.Fatal("plaintext accepted")
	}
	if value := refusal("https://gateway.invalid", "/missing-ca", "", "synthetic", "fixture"); value.Passed {
		t.Fatal("TLS setup failure counted as authentication")
	}
}
func TestTokenStateDisclosesNoCredential(t *testing.T) {
	path := filepath.Join(t.TempDir(), "token")
	payload := base64.RawURLEncoding.EncodeToString([]byte(fmt.Sprintf(`{"exp":%d}`, time.Now().Add(time.Minute).Unix())))
	token := "header." + payload + ".synthetic-signature"
	if err := os.WriteFile(path, []byte(token), 0600); err != nil {
		t.Fatal(err)
	}
	value, err := tokenState(path)
	if err != nil || !value.Passed || len(value.Fingerprint) != 64 {
		t.Fatal("cannot observe fixture token")
	}
	data, err := json.Marshal(value)
	if err != nil {
		t.Fatal(err)
	}
	var exported map[string]any
	if json.Unmarshal(data, &exported) != nil {
		t.Fatal("invalid output")
	}
	if _, exists := exported["token"]; exists {
		t.Fatal("token bytes disclosed")
	}
	if err = os.WriteFile(path, []byte("not-a-jwt"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err = tokenState(path); err == nil {
		t.Fatal("invalid state accepted")
	}
}
