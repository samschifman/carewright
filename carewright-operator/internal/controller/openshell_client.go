// Copyright 2026. Licensed under the Apache License, Version 2.0.

package controller

import (
	"errors"
	"sync"

	appsv1alpha1 "carewright.io/carewright-operator/api/v1alpha1"
	"carewright.io/carewright-operator/internal/gatewayauth"
	openshellv1 "github.com/ai-openshell/sdk-go/openshell/v1"
)

// SDKOpenShellClientFactory shares renewable auth across per-operation clients.
// Initialization is lazy: a manager without configured OpenShell can still serve
// other controllers, while SandboxRequests fail closed with actionable status.
type SDKOpenShellClientFactory struct {
	once       sync.Once
	connection *gatewayauth.Connection
	err        error
}

func (f *SDKOpenShellClientFactory) NewClient(gateway appsv1alpha1.SandboxGatewaySpec) (*OpenShellClientSession, error) {
	if gateway.Name != "" {
		return nil, gatewayauth.ErrConfiguration
	}
	f.once.Do(func() { f.connection, f.err = gatewayauth.FromEnvironment() })
	if f.err != nil {
		return nil, f.err
	}
	config, err := f.connection.ClientConfig(gateway.Endpoint, gateway.Insecure)
	if err != nil {
		return nil, err
	}
	sdkClient, err := openshellv1.NewClient(config)
	if err != nil {
		// SDK setup can include filesystem paths and certificate parser details.
		return nil, gatewayauth.ErrTLS
	}
	return &OpenShellClientSession{Client: sdkClient, Close: sdkClient.Close}, nil
}

func sanitizeGatewayFailure(err error) error {
	if _, safe := gatewayauth.Failure(err); safe != nil {
		return safe
	}
	return errors.New("OpenShell operation failed; sensitive details suppressed")
}
