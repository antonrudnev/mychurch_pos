package config

import (
	"testing"
)

func setRequiredEnvironment(t *testing.T) {
	t.Helper()
	t.Setenv("PUBLIC_HOST", "xenia.webredirect.org")
	t.Setenv("NODE_HOST", "xenia-rus-1.lavka.webredirect.org")
	t.Setenv("DATABASE_URL", "postgres://example")
	t.Setenv("DYNU_CLIENT_ID", "client-id")
	t.Setenv("DYNU_CLIENT_SECRET", "client-secret")
}

func clearEnvironment(t *testing.T) {
	t.Helper()
	for _, name := range []string{
		"PUBLIC_HOST", "NODE_HOST", "NODE_ROLE", "NODE_WEIGHT",
		"LOCAL_HEALTH_URL", "DATABASE_URL", "DYNU_CLIENT_ID",
		"DYNU_CLIENT_SECRET", "TEST_ENVIRONMENT", "DDNS_POLL_INTERVAL",
		"DDNS_DEBOUNCE_COUNT",
	} {
		t.Setenv(name, "")
	}
}

func TestLoadDefaults(t *testing.T) {
	clearEnvironment(t)
	setRequiredEnvironment(t)

	cfg, err := Load()
	if err != nil {
		t.Fatal(err)
	}
	if cfg.NodeRole != "EXTERNAL" {
		t.Fatalf("NodeRole = %q", cfg.NodeRole)
	}
	if cfg.NodeWeight != 10 {
		t.Fatalf("NodeWeight = %d", cfg.NodeWeight)
	}
	if cfg.LocalHealthURL != "http://web:8000/health/" {
		t.Fatalf("LocalHealthURL = %q", cfg.LocalHealthURL)
	}
	if cfg.PollInterval != 60 || cfg.DebounceCount != 2 {
		t.Fatalf("interval/debounce = %d/%d", cfg.PollInterval, cfg.DebounceCount)
	}
}

func TestLoadTestEnvironmentDisablesBeforeRequiredValidation(t *testing.T) {
	clearEnvironment(t)
	t.Setenv("TEST_ENVIRONMENT", "true")

	cfg, err := Load()
	if err != nil {
		t.Fatal(err)
	}
	if !cfg.Disabled || !cfg.TestEnvironment {
		t.Fatalf("config = %#v, want disabled test environment", cfg)
	}
}

func TestLoadEmptyNodeHostDisables(t *testing.T) {
	clearEnvironment(t)

	cfg, err := Load()
	if err != nil {
		t.Fatal(err)
	}
	if !cfg.Disabled {
		t.Fatalf("config = %#v, want disabled empty NODE_HOST", cfg)
	}
}

func TestLoadEmptyPublicHostDisables(t *testing.T) {
	clearEnvironment(t)
	setRequiredEnvironment(t)
	t.Setenv("PUBLIC_HOST", "")

	cfg, err := Load()
	if err != nil {
		t.Fatal(err)
	}
	if !cfg.Disabled {
		t.Fatalf("config = %#v, want disabled empty PUBLIC_HOST", cfg)
	}
}

func TestLoadMissingRequiredVariable(t *testing.T) {
	clearEnvironment(t)
	setRequiredEnvironment(t)
	t.Setenv("DATABASE_URL", "")

	if _, err := Load(); err == nil {
		t.Fatal("Load succeeded without DATABASE_URL")
	}
}
