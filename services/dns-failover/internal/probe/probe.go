package probe

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"slices"
	"sync"
	"time"

	"dns-failover/internal/storage"
)

const timeout = 5 * time.Second

type healthResponse struct {
	Status   string `json:"status"`
	NodeHost string `json:"node_host"`
}

func Probe(ctx context.Context, targets []storage.ClusterNode) ([]string, error) {
	return External(ctx, targets)
}

func External(ctx context.Context, targets []storage.ClusterNode) ([]string, error) {
	client := &http.Client{Timeout: timeout}
	return ExternalWithClient(ctx, targets, client)
}

func ExternalWithClient(ctx context.Context, targets []storage.ClusterNode, client *http.Client) ([]string, error) {
	if client == nil {
		return nil, fmt.Errorf("HTTP client is nil")
	}

	available := make([]string, 0)
	var mutex sync.Mutex
	var waitGroup sync.WaitGroup

	for _, target := range targets {
		if !target.IsActive || target.Role != "EXTERNAL" {
			continue
		}
		waitGroup.Add(1)
		go func(target storage.ClusterNode) {
			defer waitGroup.Done()

			request, err := http.NewRequestWithContext(
				ctx,
				http.MethodGet,
				"https://"+target.NodeHost+"/health/",
				nil,
			)
			if err != nil {
				return
			}
			response, err := client.Do(request)
			if err != nil {
				return
			}
			defer response.Body.Close()
			if response.StatusCode != http.StatusOK {
				return
			}

			var payload healthResponse
			decoder := json.NewDecoder(io.LimitReader(response.Body, 64*1024))
			if err := decoder.Decode(&payload); err != nil {
				return
			}
			if payload.Status != "ok" || payload.NodeHost != target.NodeHost {
				return
			}

			mutex.Lock()
			available = append(available, target.NodeHost)
			mutex.Unlock()
		}(target)
	}
	waitGroup.Wait()

	slices.Sort(available)
	return available, nil
}
