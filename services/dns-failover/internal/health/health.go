package health

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"time"
)

const selfCheckTimeout = 3 * time.Second

func LocalSelfCheck(ctx context.Context, healthURL string, hostHeader string) error {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, healthURL, nil)
	if err != nil {
		return fmt.Errorf("create local health request: %w", err)
	}

	if hostHeader != "" {
		request.Host = hostHeader
	}

	client := &http.Client{Timeout: selfCheckTimeout}
	response, err := client.Do(request)
	if err != nil {
		return fmt.Errorf("local health request failed: %w", err)
	}
	defer response.Body.Close()

	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("local health returned HTTP %d", response.StatusCode)
	}

	var payload struct {
		Status string `json:"status"`
	}
	if err := json.NewDecoder(response.Body).Decode(&payload); err != nil {
		return fmt.Errorf("decode local health response: %w", err)
	}
	if payload.Status != "ok" {
		return fmt.Errorf("local health status is %q", payload.Status)
	}
	return nil
}
