package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

const (
	defaultConsulAddr   = "http://127.0.0.1:8500"
	defaultReaderLMURL  = "http://fabio.service.consul:9999/readerlm"
	consulKVReaderLMURL = "services/readerlm-litserve/url"
	consulServiceName   = "readerlm-litserve"
)

type consulServiceInstance struct {
	Node struct {
		Address string `json:"Address"`
	} `json:"Node"`
	Service struct {
		Address string `json:"Address"`
		Port    int    `json:"Port"`
	} `json:"Service"`
}

// discoverReaderLMURL returns the best readerlm service URL to use.
// Priority: --url flag > READERLM_URL env > Consul KV > Consul catalog
// service address > Fabio fallback.
//
// The catalog address is the task's own host:port. Requests go there
// directly so Fabio does not collapse the "//" in a target URL path.
func discoverReaderLMURL(flagURL string, timeout time.Duration) string {
	if flagURL != "" {
		return strings.TrimRight(flagURL, "/")
	}

	if envURL := os.Getenv("READERLM_URL"); envURL != "" {
		return strings.TrimRight(envURL, "/")
	}

	if u := consulKVGet(consulKVReaderLMURL, timeout); u != "" {
		return strings.TrimRight(u, "/")
	}

	if u := consulServiceURL(timeout); u != "" {
		return u
	}

	return defaultReaderLMURL
}

// consulServiceURL returns http://address:port for a passing
// readerlm-litserve instance. Service.Address wins over Node.Address.
// Returns "" when Consul has no usable instance.
func consulServiceURL(timeout time.Duration) string {
	path := "/v1/health/service/" + consulServiceName + "?passing=true"
	body, status, err := consulGet(path, timeout)
	if err != nil || status != http.StatusOK {
		return ""
	}

	var instances []consulServiceInstance
	if err := json.Unmarshal(body, &instances); err != nil {
		return ""
	}

	for _, instance := range instances {
		address := instance.Service.Address
		if address == "" {
			address = instance.Node.Address
		}
		if address == "" || instance.Service.Port == 0 {
			continue
		}
		return serviceBaseURL(address, instance.Service.Port)
	}
	return ""
}

func serviceBaseURL(address string, port int) string {
	if strings.Contains(address, ":") && !strings.HasPrefix(address, "[") {
		address = "[" + address + "]"
	}
	return fmt.Sprintf("http://%s:%d", address, port)
}

// consulKVGet fetches a raw string value from the Consul KV HTTP API.
// Returns "" on any failure — callers fall back to the next source.
func consulKVGet(key string, timeout time.Duration) string {
	body, status, err := consulGet("/v1/kv/"+key+"?raw", timeout)
	if err != nil || status != http.StatusOK {
		return ""
	}
	return strings.TrimSpace(string(body))
}

// consulGet performs one Consul HTTP GET. A non-200 status is returned
// with a nil error so callers can fall through the discovery chain.
func consulGet(path string, timeout time.Duration) ([]byte, int, error) {
	consulAddr := os.Getenv("CONSUL_HTTP_ADDR")
	if consulAddr == "" {
		consulAddr = defaultConsulAddr
	}

	reqURL := strings.TrimRight(consulAddr, "/") + path
	client := &http.Client{Timeout: timeout}
	req, err := http.NewRequest(http.MethodGet, reqURL, nil)
	if err != nil {
		return nil, 0, fmt.Errorf("building consul request: %w", err)
	}
	req.Header.Set("User-Agent", "web_fetch-cli/1.0")

	resp, err := client.Do(req)
	if err != nil {
		return nil, 0, fmt.Errorf("calling consul: %w", err)
	}
	defer resp.Body.Close()

	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return nil, resp.StatusCode, fmt.Errorf("reading consul response: %w", err)
	}
	return body, resp.StatusCode, nil
}
