// Copyright 2026. Licensed under the Apache License, Version 2.0.

// Package gatewayauth configures administrator-owned OpenShell connections.
// Request resources never supply an issuer, credential, or trust decision.
package gatewayauth

import (
	"context"
	"errors"
	"fmt"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	openshellv1 "github.com/ai-openshell/sdk-go/openshell/v1"
	"github.com/ai-openshell/sdk-go/openshell/v1/oidc"
)

// Supported authentication modes. Anonymous mode also requires a development opt-in.
const (
	ModeServiceAccount = "serviceaccount"
	ModeOIDC           = "oidc"
	ModeNone           = "none"
)

var (
	ErrConfiguration  = errors.New("OpenShell gateway authentication configuration is invalid")
	ErrAuthentication = errors.New("OpenShell gateway authentication failed")
	ErrPermission     = errors.New("OpenShell gateway permission denied")
	ErrTLS            = errors.New("OpenShell gateway TLS configuration could not be loaded")
)

// Config contains only administrator-provided connection settings. Credential
// files use whole projected volumes, NOT subPath mounts or environment values.
type Config struct {
	Endpoint         string
	Issuer           string
	ClientID         string
	Audience         string
	ClientSecretFile string
	TokenFile        string
	CAFile           string
	Scopes           []string
	Mode             string
	DevInsecure      bool
}

// Connection retains one renewable auth provider across short-lived SDK clients.
// Settings are fixed for the process lifetime. ServiceAccount token bytes are
// read per RPC; OIDC client-secret bytes are read on each token exchange.
type Connection struct {
	config Config
	auth   openshellv1.AuthProvider
}

// FromEnvironment loads settings from the controller's environment, not CR fields.
func FromEnvironment() (*Connection, error) {
	insecure, err := strconv.ParseBool(envDefault("OPENSHELL_GATEWAY_INSECURE", "false"))
	if err != nil || insecure {
		return nil, fmt.Errorf("%w: OPENSHELL_GATEWAY_INSECURE is not supported; use a trusted CA", ErrConfiguration)
	}
	return New(Config{
		Endpoint:         os.Getenv("OPENSHELL_GATEWAY_ENDPOINT"),
		Issuer:           os.Getenv("OPENSHELL_OIDC_ISSUER"),
		ClientID:         os.Getenv("OPENSHELL_OIDC_CLIENT_ID"),
		Audience:         os.Getenv("OPENSHELL_OIDC_AUDIENCE"),
		ClientSecretFile: os.Getenv("OPENSHELL_OIDC_CLIENT_SECRET_FILE"),
		TokenFile:        os.Getenv("OPENSHELL_SERVICE_ACCOUNT_TOKEN_FILE"),
		CAFile:           os.Getenv("OPENSHELL_GATEWAY_CA_FILE"),
		Scopes:           strings.Fields(os.Getenv("OPENSHELL_OIDC_SCOPES")),
		Mode:             envDefault("OPENSHELL_AUTH_MODE", ModeServiceAccount),
		DevInsecure:      os.Getenv("OPENSHELL_DEV_INSECURE") == "1",
	})
}

func envDefault(name, fallback string) string {
	if value := os.Getenv(name); value != "" {
		return value
	}
	return fallback
}

// New validates configuration before any credential can be acquired or sent.
func New(config Config) (*Connection, error) {
	if config.Mode == "" {
		config.Mode = ModeServiceAccount
	}
	endpoint, err := connectionURL(config.Endpoint, true)
	if err != nil {
		return nil, fmt.Errorf("%w: endpoint must be an HTTP(S) origin without credentials, query, or fragment", ErrConfiguration)
	}
	config.Endpoint = endpoint
	connection := &Connection{config: config}
	switch config.Mode {
	case ModeServiceAccount:
		if !strings.HasPrefix(endpoint, "https://") || config.TokenFile == "" || config.hasOIDC() {
			return nil, fmt.Errorf("%w: serviceaccount requires HTTPS and a token file, without OIDC client settings", ErrConfiguration)
		}
		connection.auth = projectedTokenAuth{path: config.TokenFile}
	case ModeOIDC:
		if config.TokenFile != "" {
			return nil, fmt.Errorf("%w: OIDC must not discard a ServiceAccount token file", ErrConfiguration)
		}
		if !strings.HasPrefix(endpoint, "https://") {
			return nil, fmt.Errorf("%w: OIDC requires an HTTPS gateway", ErrConfiguration)
		}
		if _, err := connectionURL(config.Issuer, false); err != nil || !strings.HasPrefix(config.Issuer, "https://") {
			return nil, fmt.Errorf("%w: OIDC issuer must use HTTPS", ErrConfiguration)
		}
		if config.ClientID == "" || config.Audience == "" || config.ClientSecretFile == "" {
			return nil, fmt.Errorf("%w: issuer, client ID, audience, and client-secret file are required", ErrConfiguration)
		}
		auth, err := oidc.NewClientCredentialsAuth(
			oidc.WithIssuer(config.Issuer), oidc.WithClientID(config.ClientID),
			oidc.WithAudience(config.Audience), oidc.WithScopes(config.Scopes...),
			oidc.WithTimeout(15*time.Second),
			oidc.WithClientSecretProvider(func(context.Context) (string, error) {
				// Read at each exchange so Kubernetes Secret volume symlink swaps are seen.
				// Do not expose the path, secret bytes, or filesystem error in status/logs.
				secret, err := os.ReadFile(config.ClientSecretFile)
				if err != nil || strings.TrimSpace(string(secret)) == "" {
					return "", ErrAuthentication
				}
				return strings.TrimSpace(string(secret)), nil
			}),
		)
		if err != nil {
			return nil, ErrConfiguration
		}
		connection.auth = auth
	case ModeNone:
		if !config.DevInsecure {
			return nil, fmt.Errorf("%w: anonymous mode requires OPENSHELL_DEV_INSECURE=1", ErrConfiguration)
		}
		if config.hasOIDC() || config.TokenFile != "" {
			return nil, fmt.Errorf("%w: anonymous mode must not discard credential settings", ErrConfiguration)
		}
		connection.auth = openshellv1.NoAuth()
	default:
		return nil, fmt.Errorf("%w: supported modes are serviceaccount, oidc, and none", ErrConfiguration)
	}
	return connection, nil
}

// ClientConfig rejects untrusted request endpoints before SDK initialization.
// TLS and endpoint restrictions also apply to cleanup using historical status.
func (c *Connection) ClientConfig(endpoint string, insecure bool) (openshellv1.Config, error) {
	if insecure && c.config.Mode != ModeNone {
		return openshellv1.Config{}, fmt.Errorf("%w: authenticated requests cannot disable TLS verification", ErrConfiguration)
	}
	if insecure && strings.HasPrefix(c.config.Endpoint, "https://") {
		return openshellv1.Config{}, fmt.Errorf("%w: certificate verification cannot be disabled", ErrConfiguration)
	}
	if endpoint != "" {
		normalized, err := connectionURL(endpoint, true)
		if err != nil || normalized != c.config.Endpoint {
			return openshellv1.Config{}, fmt.Errorf("%w: request endpoint is not the administrator-configured gateway", ErrConfiguration)
		}
	}
	config := openshellv1.Config{Address: c.config.Endpoint, Auth: c.auth}
	if c.config.CAFile != "" {
		config.TLS = &openshellv1.TLSConfig{CAFile: c.config.CAFile}
	}
	return config, nil
}

func (c Config) hasOIDC() bool {
	return c.Issuer != "" || c.ClientID != "" || c.Audience != "" || c.ClientSecretFile != "" || len(c.Scopes) != 0
}

// projectedTokenAuth reads the stable projected-volume path on EVERY RPC. Do not
// resolve/cache symlinks or token bytes: kubelet renews them via atomic swaps.
// The gateway validates signature, issuer, audience and expiry; no local JWT
// decoding or token exchange is needed. Missing credentials never become NoAuth.
type projectedTokenAuth struct{ path string }

func (a projectedTokenAuth) RequireTransportSecurity() bool { return true }

func (a projectedTokenAuth) GetRequestMetadata(context.Context, ...string) (map[string]string, error) {
	data, err := os.ReadFile(a.path)
	token := strings.TrimSpace(string(data))
	if err != nil || token == "" || strings.ContainsAny(token, " \t\r\n") {
		return nil, ErrAuthentication
	}
	return map[string]string{"authorization": "Bearer " + token}, nil
}

func connectionURL(value string, originOnly bool) (string, error) {
	u, err := url.Parse(value)
	if err != nil || u.Hostname() == "" || u.Opaque != "" || u.User != nil || u.RawQuery != "" || u.ForceQuery || u.Fragment != "" || (u.Scheme != "https" && u.Scheme != "http") {
		return "", ErrConfiguration
	}
	if originOnly && u.Path != "" && u.Path != "/" {
		return "", ErrConfiguration
	}
	if port := u.Port(); port != "" {
		n, err := strconv.Atoi(port)
		if err != nil || n < 1 || n > 65535 {
			return "", ErrConfiguration
		}
	}
	if originOnly {
		u.Path = ""
		u.RawPath = ""
	}
	u.Host = strings.ToLower(u.Host)
	return u.String(), nil
}

// Failure classifies authentication/authorization failures without returning
// upstream messages, tokens, issuer responses, or filesystem paths.
func Failure(err error) (reason string, safe error) {
	switch {
	case errors.Is(err, ErrConfiguration):
		return "GatewayConfigurationInvalid", ErrConfiguration
	case errors.Is(err, ErrTLS):
		return "GatewayTLSConfigurationInvalid", ErrTLS
	case errors.Is(err, ErrAuthentication), openshellv1.IsUnauthenticated(err), errors.Is(err, oidc.ErrClientCredentials), errors.Is(err, oidc.ErrDiscovery), errors.Is(err, oidc.ErrOIDCConfig):
		return "GatewayAuthenticationFailed", ErrAuthentication
	case errors.Is(err, ErrPermission), openshellv1.IsPermissionDenied(err):
		return "GatewayPermissionDenied", ErrPermission
	}
	return "", nil
}
