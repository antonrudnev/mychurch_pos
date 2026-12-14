package health

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestLocalSelfCheckSuccess(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"status":"ok","node_host":"node.example"}`))
	}))
	defer server.Close()

	if err := LocalSelfCheck(context.Background(), server.URL, ""); err != nil {
		t.Fatalf("LocalSelfCheck returned error: %v", err)
	}
}

func TestLocalSelfCheckServiceUnavailable(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		http.Error(w, "unavailable", http.StatusServiceUnavailable)
	}))
	defer server.Close()

	if err := LocalSelfCheck(context.Background(), server.URL, ""); err == nil {
		t.Fatal("LocalSelfCheck succeeded for HTTP 503")
	}
}

func TestLocalSelfCheckTimeout(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		time.Sleep(4 * time.Second)
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"status":"ok"}`))
	}))
	defer server.Close()

	start := time.Now()
	err := LocalSelfCheck(context.Background(), server.URL, "")
	if err == nil {
		t.Fatal("LocalSelfCheck succeeded after timeout")
	}
	if elapsed := time.Since(start); elapsed > 3500*time.Millisecond {
		t.Fatalf("LocalSelfCheck timeout took %s", elapsed)
	}
}
