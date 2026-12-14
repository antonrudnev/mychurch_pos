package main

import (
	"context"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"runtime/debug"
	"syscall"
	"time"

	"dns-failover/internal/config"
	"dns-failover/internal/dnsresolve"
	"dns-failover/internal/dynu"
	"dns-failover/internal/election"
	"dns-failover/internal/health"
	"dns-failover/internal/probe"
	"dns-failover/internal/storage"
)

func main() {
	debug.SetMemoryLimit(24 * 1024 * 1024)
	if err := run(); err != nil {
		slog.Error("dns-failover stopped with an error", "error", err)
		os.Exit(1)
	}
}

func run() error {
	logger := slog.New(slog.NewTextHandler(os.Stdout, nil))
	cfg, err := config.Load()
	if err != nil {
		return fmt.Errorf("load configuration: %w", err)
	}
	if cfg.Disabled {
		logger.Info("dns-failover disabled: TEST_ENVIRONMENT is true, or PUBLIC_HOST / NODE_HOST is empty")
		return nil
	}

	rootCtx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	repository, err := storage.Open(rootCtx, cfg.DatabaseURL)
	if err != nil {
		return fmt.Errorf("open PostgreSQL storage: %w", err)
	}
	defer repository.Close()

	if err := repository.RegisterNode(
		rootCtx,
		cfg.NodeHost,
		cfg.NodeRole,
		cfg.NodeWeight,
	); err != nil {
		return err
	}

	logger.Info(
		"Starting dns-failover",
		"node_host", cfg.NodeHost,
		"node_role", cfg.NodeRole,
		"poll_interval_seconds", cfg.PollInterval,
	)

	debouncer := election.NewDebouncer(cfg.DebounceCount)
	dynuClient := dynu.NewClient(cfg.DynuClientID, cfg.DynuClientSecret)
	runCheck := func() {
		if err := health.LocalSelfCheck(rootCtx, cfg.LocalHealthURL, cfg.NodeHost); err != nil {
			logger.Error("Local self-check failed", "error", err)
			debouncer.Reset()
			return
		}

		visibleExternal := []string{}
		if cfg.NodeRole == "INTERNAL" {
			nodes, err := repository.GetClusterNodes(rootCtx)
			if err != nil {
				logger.Error("Database cluster node load failed", "error", err)
				debouncer.Reset()
				return
			}
			targets := make([]storage.ClusterNode, 0)
			for _, node := range nodes {
				if node.Role == "EXTERNAL" && node.IsActive {
					targets = append(targets, node)
				}
			}
			visibleExternal, err = probe.Probe(rootCtx, targets)
			if err != nil {
				logger.Error("External probe failed", "error", err)
				debouncer.Reset()
				return
			}
		}

		if err := repository.UpdateHeartbeatAndVisibility(
			rootCtx,
			cfg.NodeHost,
			cfg.NodeRole,
			visibleExternal,
		); err != nil {
			logger.Error("Database heartbeat failed", "error", err)
			debouncer.Reset()
			return
		}
		if cfg.NodeRole == "INTERNAL" {
			if err := repository.SyncLastValidExternal(rootCtx); err != nil {
				logger.Error("Cluster state synchronization failed", "error", err)
				debouncer.Reset()
				return
			}
		}
		logger.Info("Local health check successful", "node_host", cfg.NodeHost)

		nodes, err := repository.GetClusterNodes(rootCtx)
		if err != nil {
			logger.Error("Database cluster node load failed", "error", err)
			debouncer.Reset()
			return
		}
		state, err := repository.GetClusterState(rootCtx)
		if err != nil {
			logger.Error("Database cluster state load failed", "error", err)
			debouncer.Reset()
			return
		}
		winner, isForceOverride := election.SelectWinner(nodes, state)
		result := debouncer.Evaluate(winner, isForceOverride)
		if result.Winner != nil {
			logger.Info(
				"Cluster leader result",
				"winner", result.Winner.NodeHost,
				"confirmed", result.Confirmed,
				"reason", result.Reason,
			)
			if result.Confirmed {
				outcome, err := repository.ExecuteFailoverSwitch(
					rootCtx,
					cfg.NodeHost,
					cfg.PublicHost,
					storage.SwitchResult{
						Winner:          result.Winner,
						IsForceOverride: result.IsForceOverride,
					},
					storage.ResolverFunc(dnsresolve.ResolveIPv4),
					dynuClient,
				)
				if err != nil {
					logger.Error("DNS failover switch failed", "error", err)
				} else if outcome.Skipped {
					logger.Info("DNS failover switch skipped: cluster state is locked by another server")
				} else if outcome.Updated {
					logger.Info(
						"DNS failover switch completed",
						"winner", result.Winner.NodeHost,
						"resolved_ip", outcome.TargetIP,
						"reason", outcome.Reason,
					)
				}
			}
		} else {
			logger.Info("Cluster leader not selected", "reason", "EMPTY_CANDIDATE_POOL")
		}
	}

	runCheck()
	ticker := time.NewTicker(time.Duration(cfg.PollInterval) * time.Second)
	defer ticker.Stop()

	for {
		select {
		case <-ticker.C:
			runCheck()
		case <-rootCtx.Done():
			logger.Info("dns-failover shutting down")
			return nil
		}
	}
}
