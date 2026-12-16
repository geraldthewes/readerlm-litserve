package main

import (
	"net"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestDiscoverReaderLMURL_FlagOverride(t *testing.T) {
	t.Setenv("READERLM_URL", "http://env-url:8000")

	got := discoverReaderLMURL("http://flag-url:8000", time.Second)
	if got != "http://flag-url:8000" {
		t.Errorf("expected flag URL %q, got %q", "http://flag-url:8000", got)
	}
}

func TestDiscoverReaderLMURL_EnvOverride(t *testing.T) {
	t.Setenv("READERLM_URL", "http://env-url:8000")

	got := discoverReaderLMURL("", time.Second)
	if got != "http://env-url:8000" {
		t.Errorf("expected env URL %q, got %q", "http://env-url:8000", got)
	}
}

func TestDiscoverReaderLMURL_ConsulKV(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/v1/kv/services/readerlm-litserve/url" {
			_, _ = w.Write([]byte("http://consul-readerlm:8000"))
			return
		}
		w.WriteHeader(http.StatusNotFound)
	}))
	defer srv.Close()

	t.Setenv("CONSUL_HTTP_ADDR", srv.URL)
	t.Setenv("READERLM_URL", "")

	got := discoverReaderLMURL("", time.Second)
	if got != "http://consul-readerlm:8000" {
		t.Errorf("expected Consul URL %q, got %q", "http://consul-readerlm:8000", got)
	}
}

func TestDiscoverReaderLMURL_Fallback(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := ln.Addr().String()
	if err := ln.Close(); err != nil {
		t.Fatal(err)
	}

	t.Setenv("READERLM_URL", "")
	t.Setenv("CONSUL_HTTP_ADDR", "http://"+addr)

	got := discoverReaderLMURL("", 100*time.Millisecond)
	if got != defaultReaderLMURL {
		t.Errorf("expected fallback URL %q, got %q", defaultReaderLMURL, got)
	}
}

func TestDiscoverReaderLMURL_KVBeforeCatalog(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/v1/kv/services/readerlm-litserve/url":
			_, _ = w.Write([]byte("http://kv-readerlm:8000"))
		case "/v1/health/service/readerlm-litserve":
			t.Errorf("catalog must not be queried when KV has a URL")
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	t.Setenv("CONSUL_HTTP_ADDR", srv.URL)
	t.Setenv("READERLM_URL", "")

	got := discoverReaderLMURL("", time.Second)
	if got != "http://kv-readerlm:8000" {
		t.Errorf("expected KV URL %q, got %q", "http://kv-readerlm:8000", got)
	}
}

func TestDiscoverReaderLMURL_ConsulCatalog(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/v1/kv/services/readerlm-litserve/url":
			w.WriteHeader(http.StatusNotFound)
		case "/v1/health/service/readerlm-litserve":
			if r.URL.Query().Get("passing") != "true" {
				t.Errorf("expected %q, got %q", "passing=true", r.URL.RawQuery)
			}
			_, _ = w.Write([]byte(`[
				{"Node":{"Address":"10.0.0.9"},"Service":{"Address":"","Port":0}},
				{"Node":{"Address":"10.0.0.8"},"Service":{"Address":"10.1.2.3","Port":30545}}
			]`))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	t.Setenv("CONSUL_HTTP_ADDR", srv.URL)
	t.Setenv("READERLM_URL", "")

	got := discoverReaderLMURL("", time.Second)
	if got != "http://10.1.2.3:30545" {
		t.Errorf("expected catalog task URL %q, got %q", "http://10.1.2.3:30545", got)
	}
}

func TestDiscoverReaderLMURL_CatalogUsesNodeAddress(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/health/service/readerlm-litserve" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		_, _ = w.Write([]byte(`[{"Node":{"Address":"2001:db8::1"},"Service":{"Address":"","Port":30545}}]`))
	}))
	defer srv.Close()

	t.Setenv("CONSUL_HTTP_ADDR", srv.URL)
	t.Setenv("READERLM_URL", "")

	got := discoverReaderLMURL("", time.Second)
	if got != "http://[2001:db8::1]:30545" {
		t.Errorf("expected node address URL %q, got %q", "http://[2001:db8::1]:30545", got)
	}
}

func TestDiscoverReaderLMURL_EmptyCatalogFallsBack(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusNotFound)
	}))
	defer srv.Close()

	t.Setenv("CONSUL_HTTP_ADDR", srv.URL)
	t.Setenv("READERLM_URL", "")

	got := discoverReaderLMURL("", time.Second)
	if got != defaultReaderLMURL {
		t.Errorf("expected fallback URL %q, got %q", defaultReaderLMURL, got)
	}
}

func TestDiscoverReaderLMURL_UnparseableCatalogFallsBack(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/health/service/readerlm-litserve" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		_, _ = w.Write([]byte("{invalid"))
	}))
	defer srv.Close()

	t.Setenv("CONSUL_HTTP_ADDR", srv.URL)
	t.Setenv("READERLM_URL", "")

	got := discoverReaderLMURL("", time.Second)
	if got != defaultReaderLMURL {
		t.Errorf("expected fallback URL %q, got %q", defaultReaderLMURL, got)
	}
}

func TestDiscoverReaderLMURL_EmptyInstanceArrayFallsBack(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/health/service/readerlm-litserve" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		_, _ = w.Write([]byte("[]"))
	}))
	defer srv.Close()

	t.Setenv("CONSUL_HTTP_ADDR", srv.URL)
	t.Setenv("READERLM_URL", "")

	got := discoverReaderLMURL("", time.Second)
	if got != defaultReaderLMURL {
		t.Errorf("expected fallback URL %q, got %q", defaultReaderLMURL, got)
	}
}

func TestDiscoverReaderLMURL_CatalogPortZeroFallsBack(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/health/service/readerlm-litserve" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		_, _ = w.Write([]byte(`[{"Node":{"Address":"10.0.0.9"},"Service":{"Address":"10.1.2.3","Port":0}}]`))
	}))
	defer srv.Close()

	t.Setenv("CONSUL_HTTP_ADDR", srv.URL)
	t.Setenv("READERLM_URL", "")

	got := discoverReaderLMURL("", time.Second)
	if got != defaultReaderLMURL {
		t.Errorf("expected fallback URL %q, got %q", defaultReaderLMURL, got)
	}
}

func TestDiscoverReaderLMURL_CatalogHTTP500FallsBack(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/health/service/readerlm-litserve" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		w.WriteHeader(http.StatusInternalServerError)
	}))
	defer srv.Close()

	t.Setenv("CONSUL_HTTP_ADDR", srv.URL)
	t.Setenv("READERLM_URL", "")

	got := discoverReaderLMURL("", time.Second)
	if got != defaultReaderLMURL {
		t.Errorf("expected fallback URL %q, got %q", defaultReaderLMURL, got)
	}
}
