package probe

import (
	"context"
	"crypto/tls"
	"net"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"

	"dns-failover/internal/storage"
)

func targetFromServer(server *httptest.Server) storage.ClusterNode {
	return storage.ClusterNode{
		NodeHost: strings.TrimPrefix(server.URL, "https://"),
		Role:     "EXTERNAL",
		IsActive: true,
	}
}

func TestExternalSuccessAndAlphabeticSort(t *testing.T) {
	serverZ := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, request *http.Request) {
		_, _ = w.Write([]byte(`{"status":"ok","node_host":"` + request.Host + `"}`))
	}))
	defer serverZ.Close()
	targetZ := targetFromServer(serverZ)

	serverA := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, request *http.Request) {
		_, _ = w.Write([]byte(`{"status":"ok","node_host":"` + request.Host + `"}`))
	}))
	defer serverA.Close()
	targetA := targetFromServer(serverA)

	available, err := ExternalWithClient(
		context.Background(),
		[]storage.ClusterNode{targetZ, targetA},
		&http.Client{
			Timeout: 5 * time.Second,
			Transport: &http.Transport{
				TLSClientConfig: &tls.Config{InsecureSkipVerify: true},
				DialContext:     (&net.Dialer{Timeout: 5 * time.Second}).DialContext,
			},
		},
	)
	if err != nil {
		t.Fatal(err)
	}
	if len(available) != 2 {
		t.Fatalf("available = %v, want both servers", available)
	}
	if !slices.IsSorted(available) {
		t.Fatalf("available = %v, want alphabetic sort", available)
	}
}

func TestExternalRejectsMismatchedNodeHost(t *testing.T) {
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"status":"ok","node_host":"different.example"}`))
	}))
	defer server.Close()

	available, err := ExternalWithClient(
		context.Background(),
		[]storage.ClusterNode{targetFromServer(server)},
		server.Client(),
	)
	if err != nil {
		t.Fatal(err)
	}
	if len(available) != 0 {
		t.Fatalf("available = %v, want mismatch rejected", available)
	}
}

func TestExternalTimeoutIsFiveSeconds(t *testing.T) {
	if timeout != 5*time.Second {
		t.Fatalf("timeout = %v, want 5s", timeout)
	}
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		time.Sleep(6 * time.Second)
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"status":"ok","node_host":"node.example"}`))
	}))
	defer server.Close()

	client := server.Client()
	client.Timeout = timeout
	start := time.Now()
	available, err := ExternalWithClient(
		context.Background(),
		[]storage.ClusterNode{targetFromServer(server)},
		client,
	)
	if err != nil {
		t.Fatal(err)
	}
	if len(available) != 0 {
		t.Fatalf("available = %v, want timed out probe rejected", available)
	}
	if elapsed := time.Since(start); elapsed > 5500*time.Millisecond {
		t.Fatalf("probe timeout took %v", elapsed)
	}
}
