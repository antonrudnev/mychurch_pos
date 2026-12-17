package dynu

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestUpdatePublicARecord(t *testing.T) {
	var recordUpdate map[string]any
	var domainUpdate map[string]any

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/oauth2/token":
			credentials := base64.StdEncoding.EncodeToString([]byte("client-id:client-secret"))
			if r.Header.Get("Authorization") != "Basic "+credentials {
				t.Errorf("Authorization = %q", r.Header.Get("Authorization"))
			}
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"access_token":"test-token"}`))
		case "/dns/getroot/example.org":
			if r.Header.Get("Authorization") != "Bearer test-token" {
				t.Errorf("Authorization = %q", r.Header.Get("Authorization"))
			}
			_, _ = w.Write([]byte(`{"id":42,"name":"example.org"}`))
		case "/dns/42/record":
			if r.Method == http.MethodGet {
				_, _ = w.Write([]byte(`{"statusCode":200,"dnsRecords":[{"id":7,"nodeName":"","recordType":"A"}]}`))
				return
			}
		case "/dns/42/record/7":
			if err := json.NewDecoder(r.Body).Decode(&recordUpdate); err != nil {
				t.Error(err)
			}
			w.WriteHeader(http.StatusOK)
		case "/dns/42":
			if err := json.NewDecoder(r.Body).Decode(&domainUpdate); err != nil {
				t.Error(err)
			}
			w.WriteHeader(http.StatusOK)
		default:
			http.NotFound(w, r)
		}
	}))
	defer server.Close()

	client := NewClient("client-id", "client-secret")
	client.BaseURL = server.URL
	client.HTTPClient = server.Client()
	if err := client.UpdatePublicARecord(context.Background(), "example.org", "203.0.113.10"); err != nil {
		t.Fatal(err)
	}

	if recordUpdate["ipv4Address"] != "203.0.113.10" || recordUpdate["ttl"] != float64(60) {
		t.Fatalf("record update = %#v", recordUpdate)
	}
	if domainUpdate["ipv4Address"] != "203.0.113.10" || domainUpdate["ttl"] != float64(60) {
		t.Fatalf("domain update = %#v", domainUpdate)
	}
}

func TestUpdatePublicARecordSkipsUnchangedRootRecord(t *testing.T) {
	recordPostCount := 0

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/oauth2/token":
			_, _ = w.Write([]byte(`{"access_token":"test-token"}`))
		case "/dns/getroot/example.org":
			_, _ = w.Write([]byte(`{"id":42,"name":"example.org"}`))
		case "/dns/42/record":
			_, _ = w.Write([]byte(`{"statusCode":200,"dnsRecords":[{"id":7,"nodeName":"","recordType":"A","ipv4Address":"203.0.113.10"}]}`))
		case "/dns/42/record/7":
			recordPostCount++
			w.WriteHeader(http.StatusOK)
		case "/dns/42":
			w.WriteHeader(http.StatusOK)
		default:
			http.NotFound(w, r)
		}
	}))
	defer server.Close()

	client := NewClient("client-id", "client-secret")
	client.BaseURL = server.URL
	client.HTTPClient = server.Client()
	if err := client.UpdatePublicARecord(context.Background(), "example.org", "203.0.113.10"); err != nil {
		t.Fatal(err)
	}

	if recordPostCount != 0 {
		t.Fatalf("root record POST count = %d, want 0", recordPostCount)
	}
}
