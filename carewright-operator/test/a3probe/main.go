// Copyright 2026. Licensed under the Apache License, Version 2.0.

// A3probe is a synthetic, PHI-free test executable. It never prints credentials,
// upstream errors or response bodies. It is not included in production images.
package main

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"flag"
	"net/http"
	"os"
	"strings"
	"time"

	"carewright.io/carewright-operator/internal/gatewayauth"
	openshellv1 "github.com/ai-openshell/sdk-go/openshell/v1"
)

type result struct {
	Probe       string `json:"probe"`
	Passed      bool   `json:"passed"`
	Code        string `json:"grpcCode,omitempty"`
	Fingerprint string `json:"fingerprint,omitempty"`
	ExpiresAt   int64  `json:"expiresAt,omitempty"`
}

func main() {
	mode := flag.String("mode", "refusal", "refusal, token-state, or serve")
	endpoint := flag.String("endpoint", "", "HTTPS gateway origin")
	ca := flag.String("ca-file", "", "public gateway CA path")
	token := flag.String("token-file", "", "optional projected token path")
	name := flag.String("sandbox", "a3-anonymous-refusal", "synthetic attempted sandbox name")
	image := flag.String("image", "", "synthetic test image")
	flag.Parse()
	switch *mode {
	case "serve":
		server := &http.Server{Addr: ":8080",
			ReadHeaderTimeout: 5 * time.Second,
			Handler: http.HandlerFunc(func(w http.ResponseWriter,
				_ *http.Request) {
				_, _ = w.Write([]byte("a3-synthetic-ok\n"))
			})}
		if err := server.ListenAndServe(); err != nil {
			os.Exit(1)
		}
	case "token-state":
		state, err := tokenState(*token)
		if err != nil {
			emit(result{Probe: "token-state", Code: "CredentialUnavailable"})
			return
		}
		emit(state)
	case "refusal":
		emit(refusal(*endpoint, *ca, *token, *name, *image))
	default:
		emit(result{Probe: "configuration", Code: "InvalidMode"})
	}
}

func emit(value result) {
	_ = json.NewEncoder(os.Stdout).Encode(value)
	if !value.Passed {
		os.Exit(1)
	}
}

func tokenState(path string) (result, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return result{}, gatewayauth.ErrAuthentication
	}
	parts := strings.Split(strings.TrimSpace(string(data)), ".")
	if len(parts) != 3 {
		return result{}, gatewayauth.ErrAuthentication
	}
	payload, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return result{}, gatewayauth.ErrAuthentication
	}
	var claims struct {
		Exp int64 `json:"exp"`
	}
	if json.Unmarshal(payload, &claims) != nil || claims.Exp <= time.Now().Unix() {
		return result{}, gatewayauth.ErrAuthentication
	}
	digest := sha256.Sum256(data)
	return result{Probe: "token-state",
			Passed:      true,
			Fingerprint: hex.EncodeToString(digest[:]),
			ExpiresAt:   claims.Exp},
		nil
}

func refusal(endpoint, ca, tokenFile, name, image string) result {
	value := result{Probe: "gateway-create-refusal", Code: "ConfigurationError"}
	if !strings.HasPrefix(endpoint, "https://") || ca == "" {
		return value
	}
	cfg := openshellv1.Config{Address: endpoint, Auth: openshellv1.NoAuth(), TLS: &openshellv1.TLSConfig{CAFile: ca}}
	if tokenFile != "" {
		connection, err := gatewayauth.New(gatewayauth.Config{Endpoint: endpoint, TokenFile: tokenFile, CAFile: ca})
		if err != nil {
			return value
		}
		cfg, err = connection.ClientConfig("", false)
		if err != nil {
			return value
		}
	}
	sdk, err := openshellv1.NewClient(cfg)
	if err != nil {
		return value
	}
	defer func() { _ = sdk.Close() }()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	_, err = sdk.Sandboxes().Create(ctx,
		"default",
		name,
		&openshellv1.SandboxSpec{Template: &openshellv1.SandboxTemplate{Image: image},
			Command: []string{"/usr/local/bin/a3-probe",
				"-mode=serve"}})
	switch {
	case openshellv1.IsUnauthenticated(err):
		value.Passed, value.Code = true, "Unauthenticated"
	case err == nil:
		// An authentication regression must fail, and only our attempted resource
		// may be cleaned up. Do not let this probe leave a running test workload.
		cleanup, stop := context.WithTimeout(context.Background(), 20*time.Second)
		defer stop()
		_, _ = sdk.Sandboxes().Delete(cleanup, "default", name)
		value.Code = "UnexpectedSuccess"
	default:
		// Includes TLS, timeout, DNS, RBAC, invalid request, and permission errors.
		// None proves the required authentication refusal.
		value.Code = "NotAuthenticationRefusal"
	}
	return value
}
