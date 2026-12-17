package dynu

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

type Client struct {
	BaseURL      string
	ClientID     string
	ClientSecret string
	HTTPClient   *http.Client
}

func NewClient(clientID, clientSecret string) *Client {
	return &Client{
		BaseURL:      "https://api.dynu.com/v2",
		ClientID:     clientID,
		ClientSecret: clientSecret,
		HTTPClient:   &http.Client{Timeout: 10 * time.Second},
	}
}

type tokenResponse struct {
	AccessToken string `json:"access_token"`
}

type domainResponse struct {
	ID   int64  `json:"id"`
	Name string `json:"name"`
}

type recordResponse struct {
	ID          int64  `json:"id"`
	NodeName    string `json:"nodeName"`
	RecordType  string `json:"recordType"`
	IPv4Address string `json:"ipv4Address"`
}

func (c *Client) UpdatePublicARecord(ctx context.Context, publicHost string, targetIPv4 string) error {
	token, err := c.getToken(ctx)
	if err != nil {
		return err
	}
	domainID, err := c.findDomain(ctx, token, publicHost)
	if err != nil {
		return err
	}

	if err := c.updateRootRecord(ctx, token, domainID, publicHost, targetIPv4); err != nil {
		return err
	}
	if err := c.updateRootDomain(ctx, token, domainID, publicHost, targetIPv4); err != nil {
		return err
	}
	return nil
}

func (c *Client) getToken(ctx context.Context) (string, error) {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, c.BaseURL+"/oauth2/token", nil)
	if err != nil {
		return "", fmt.Errorf("create Dynu OAuth request: %w", err)
	}
	credentials := base64.StdEncoding.EncodeToString([]byte(c.ClientID + ":" + c.ClientSecret))
	request.Header.Set("Authorization", "Basic "+credentials)

	response, err := c.HTTPClient.Do(request)
	if err != nil {
		return "", fmt.Errorf("request Dynu OAuth token: %w", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		body, _ := io.ReadAll(io.LimitReader(response.Body, 4096))
		return "", fmt.Errorf("Dynu OAuth token returned HTTP %d: %s", response.StatusCode, strings.TrimSpace(string(body)))
	}
	var payload tokenResponse
	if err := json.NewDecoder(io.LimitReader(response.Body, 64*1024)).Decode(&payload); err != nil {
		return "", fmt.Errorf("decode Dynu OAuth token: %w", err)
	}
	if payload.AccessToken == "" {
		return "", fmt.Errorf("Dynu OAuth token is empty")
	}
	return payload.AccessToken, nil
}

func (c *Client) findDomain(ctx context.Context, token, publicHost string) (int64, error) {
	endpoint := c.BaseURL + "/dns/getroot/" + url.PathEscape(publicHost)
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return 0, fmt.Errorf("create Dynu root-domain request: %w", err)
	}
	request.Header.Set("Authorization", "Bearer "+token)

	response, err := c.HTTPClient.Do(request)
	if err != nil {
		return 0, fmt.Errorf("request Dynu root domain: %w", err)
	}
	defer response.Body.Close()
	if response.StatusCode == http.StatusOK {
		var payload domainResponse
		if err := json.NewDecoder(io.LimitReader(response.Body, 64*1024)).Decode(&payload); err == nil && payload.ID != 0 {
			return payload.ID, nil
		}
	}

	endpoint = c.BaseURL + "/dns"
	request, err = http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return 0, fmt.Errorf("create Dynu domain-list request: %w", err)
	}
	request.Header.Set("Authorization", "Bearer "+token)
	response, err = c.HTTPClient.Do(request)
	if err != nil {
		return 0, fmt.Errorf("request Dynu domains: %w", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		body, _ := io.ReadAll(io.LimitReader(response.Body, 4096))
		return 0, fmt.Errorf("Dynu domain lookup returned HTTP %d: %s", response.StatusCode, strings.TrimSpace(string(body)))
	}
	var domainsPayload struct {
		Domains []domainResponse `json:"domains"`
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 64*1024)).Decode(&domainsPayload); err != nil {
		return 0, fmt.Errorf("decode Dynu domains: %w", err)
	}
	for _, domain := range domainsPayload.Domains {
		if domain.Name == publicHost {
			return domain.ID, nil
		}
	}
	return 0, fmt.Errorf("Dynu domain %q was not found", publicHost)
}

func (c *Client) updateRootRecord(ctx context.Context, token string, domainID int64, publicHost, targetIPv4 string) error {
	endpoint := fmt.Sprintf("%s/dns/%d/record", c.BaseURL, domainID)
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return fmt.Errorf("create Dynu record-list request: %w", err)
	}
	request.Header.Set("Authorization", "Bearer "+token)
	response, err := c.HTTPClient.Do(request)
	if err != nil {
		return fmt.Errorf("request Dynu DNS records: %w", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		body, _ := io.ReadAll(io.LimitReader(response.Body, 4096))
		return fmt.Errorf("Dynu record lookup returned HTTP %d: %s", response.StatusCode, strings.TrimSpace(string(body)))
	}
	var recordsPayload struct {
		DNSRecords []recordResponse `json:"dnsRecords"`
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 64*1024)).Decode(&recordsPayload); err != nil {
		return fmt.Errorf("decode Dynu DNS records: %w", err)
	}
	for _, record := range recordsPayload.DNSRecords {
		if record.RecordType == "A" && record.NodeName == "" {
			if record.IPv4Address != "" && record.IPv4Address == targetIPv4 {
				return nil
			}
			payload := map[string]any{
				"nodeName":    "",
				"recordType":  "A",
				"ttl":         60,
				"state":       true,
				"group":       "",
				"ipv4Address": targetIPv4,
			}
			if err := c.postJSON(ctx, token, fmt.Sprintf("%s/dns/%d/record/%d", c.BaseURL, domainID, record.ID), payload); err != nil {
				return err
			}
			_ = publicHost
			return nil
		}
	}
	return nil
}

func (c *Client) updateRootDomain(ctx context.Context, token string, domainID int64, publicHost, targetIPv4 string) error {
	payload := map[string]any{
		"name":        publicHost,
		"group":       "",
		"ipv4Address": targetIPv4,
		"ttl":         60,
		"ipv4":        true,
	}
	return c.postJSON(ctx, token, fmt.Sprintf("%s/dns/%d", c.BaseURL, domainID), payload)
}

func (c *Client) postJSON(ctx context.Context, token, endpoint string, payload any) error {
	body, err := json.Marshal(payload)
	if err != nil {
		return fmt.Errorf("encode Dynu request: %w", err)
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(body))
	if err != nil {
		return fmt.Errorf("create Dynu POST request: %w", err)
	}
	request.Header.Set("Authorization", "Bearer "+token)
	request.Header.Set("Content-Type", "application/json")
	response, err := c.HTTPClient.Do(request)
	if err != nil {
		return fmt.Errorf("send Dynu POST request: %w", err)
	}
	defer response.Body.Close()
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		responseBody, _ := io.ReadAll(io.LimitReader(response.Body, 4096))
		return fmt.Errorf("Dynu POST %s returned HTTP %d: %s", endpoint, response.StatusCode, strings.TrimSpace(string(responseBody)))
	}
	return nil
}
