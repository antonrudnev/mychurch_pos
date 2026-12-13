package config

import (
	"fmt"
	"os"
	"strconv"
	"strings"
)

type Config struct {
	PublicHost       string
	NodeHost         string
	NodeRole         string
	NodeWeight       int
	LocalHealthURL   string
	DatabaseURL      string
	DynuClientID     string
	DynuClientSecret string
	TestEnvironment  bool
	PollInterval     int
	DebounceCount    int
	Disabled         bool
}

func Load() (Config, error) {
	testEnvironment, err := optionalBool("TEST_ENVIRONMENT", false)
	if err != nil {
		return Config{}, err
	}

	cfg := Config{
		PublicHost:       strings.TrimSpace(os.Getenv("PUBLIC_HOST")),
		NodeHost:         strings.TrimSpace(os.Getenv("NODE_HOST")),
		NodeRole:         strings.TrimSpace(os.Getenv("NODE_ROLE")),
		NodeWeight:       10,
		LocalHealthURL:   strings.TrimSpace(os.Getenv("LOCAL_HEALTH_URL")),
		DatabaseURL:      strings.TrimSpace(os.Getenv("DATABASE_URL")),
		DynuClientID:     strings.TrimSpace(os.Getenv("DYNU_CLIENT_ID")),
		DynuClientSecret: strings.TrimSpace(os.Getenv("DYNU_CLIENT_SECRET")),
		TestEnvironment:  testEnvironment,
		PollInterval:     60,
		DebounceCount:    2,
	}

	if cfg.NodeRole == "" {
		cfg.NodeRole = "EXTERNAL"
	}
	if cfg.LocalHealthURL == "" {
		cfg.LocalHealthURL = "http://web:8000/health/"
	}
	cfg.NodeWeight, err = optionalInt("NODE_WEIGHT", 10)
	if err != nil {
		return Config{}, err
	}
	cfg.PollInterval, err = optionalInt("DDNS_POLL_INTERVAL", 60)
	if err != nil {
		return Config{}, err
	}
	cfg.DebounceCount, err = optionalInt("DDNS_DEBOUNCE_COUNT", 2)
	if err != nil {
		return Config{}, err
	}

	if testEnvironment || cfg.NodeHost == "" {
		cfg.Disabled = true
		return cfg, nil
	}

	if cfg.NodeRole != "INTERNAL" && cfg.NodeRole != "EXTERNAL" {
		return Config{}, fmt.Errorf("NODE_ROLE must be INTERNAL or EXTERNAL")
	}
	if cfg.PollInterval <= 0 {
		return Config{}, fmt.Errorf("DDNS_POLL_INTERVAL must be positive")
	}
	if cfg.DebounceCount <= 0 {
		return Config{}, fmt.Errorf("DDNS_DEBOUNCE_COUNT must be positive")
	}

	for name, value := range map[string]string{
		"PUBLIC_HOST":        cfg.PublicHost,
		"DATABASE_URL":       cfg.DatabaseURL,
		"DYNU_CLIENT_ID":     cfg.DynuClientID,
		"DYNU_CLIENT_SECRET": cfg.DynuClientSecret,
	} {
		if value == "" {
			return Config{}, fmt.Errorf("%s is required", name)
		}
	}

	return cfg, nil
}

func optionalBool(name string, defaultValue bool) (bool, error) {
	value := strings.TrimSpace(os.Getenv(name))
	if value == "" {
		return defaultValue, nil
	}
	parsed, err := strconv.ParseBool(value)
	if err != nil {
		return false, fmt.Errorf("%s must be a boolean: %w", name, err)
	}
	return parsed, nil
}

func optionalInt(name string, defaultValue int) (int, error) {
	value := strings.TrimSpace(os.Getenv(name))
	if value == "" {
		return defaultValue, nil
	}
	parsed, err := strconv.Atoi(value)
	if err != nil {
		return 0, fmt.Errorf("%s must be an integer: %w", name, err)
	}
	return parsed, nil
}
