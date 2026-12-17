package storage

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

type Repository struct{ pool *pgxpool.Pool }

type ClusterNode struct {
	ID              int64
	NodeHost        string
	Role            string
	Weight          int
	IsActive        bool
	ForceOverride   bool
	LastSeen        *time.Time
	VisibleExternal []string
	IsLive          bool
}

type ClusterState struct {
	ID                int64
	LastValidExternal []string
	UpdatedAt         *time.Time
}

type SwitchResult struct {
	Winner          *ClusterNode
	IsForceOverride bool
}

type IPv4Resolver interface {
	ResolveIPv4(ctx context.Context, host string) (string, error)
}

type ResolverFunc func(ctx context.Context, host string) (string, error)

func (f ResolverFunc) ResolveIPv4(ctx context.Context, host string) (string, error) {
	return f(ctx, host)
}

type DynuUpdater interface {
	UpdatePublicARecord(ctx context.Context, publicHost string, targetIPv4 string) error
}

type queryRower interface {
	QueryRow(ctx context.Context, sql string, args ...any) pgx.Row
}

type SwitchOutcome struct {
	Updated  bool
	Reason   string
	TargetIP string
	Skipped  bool
}

func Open(ctx context.Context, databaseURL string) (*Repository, error) {
	poolConfig, err := pgxpool.ParseConfig(databaseURL)
	if err != nil {
		return nil, fmt.Errorf("parse PostgreSQL configuration: %w", err)
	}
	poolConfig.MaxConns = 2
	poolConfig.MinConns = 0
	poolConfig.MaxConnIdleTime = 15 * time.Second
	poolConfig.MaxConnLifetime = 5 * time.Minute
	poolConfig.ConnConfig.DefaultQueryExecMode = pgx.QueryExecModeSimpleProtocol

	pool, err := pgxpool.NewWithConfig(ctx, poolConfig)
	if err != nil {
		return nil, fmt.Errorf("create PostgreSQL pool: %w", err)
	}
	if err := pool.Ping(ctx); err != nil {
		pool.Close()
		return nil, fmt.Errorf("ping PostgreSQL: %w", err)
	}
	return &Repository{pool: pool}, nil
}

func (r *Repository) Close() { r.pool.Close() }

func (r *Repository) RegisterNode(ctx context.Context, nodeHost, role string, weight int) error {
	_, err := r.pool.Exec(ctx, `
		INSERT INTO integrations_clusternode (node_host, role, weight, is_active, force_override, visible_external)
		VALUES ($1, $2, $3, TRUE, FALSE, '[]'::jsonb)
		ON CONFLICT (node_host) DO NOTHING
	`, nodeHost, role, weight)
	if err != nil {
		return fmt.Errorf("register cluster node %q: %w", nodeHost, err)
	}
	_, err = r.pool.Exec(ctx, `
		INSERT INTO integrations_clusterstate (id, last_valid_external, updated_at)
		VALUES (1, '[]'::jsonb, NOW())
		ON CONFLICT (id) DO NOTHING
	`)
	if err != nil {
		return fmt.Errorf("ensure cluster state: %w", err)
	}
	return nil
}

func (r *Repository) UpdateHeartbeat(ctx context.Context, nodeHost string) error {
	commandTag, err := r.pool.Exec(ctx, `
		UPDATE integrations_clusternode SET last_seen = NOW() WHERE node_host = $1
	`, nodeHost)
	if err != nil {
		return fmt.Errorf("update heartbeat for cluster node %q: %w", nodeHost, err)
	}
	if commandTag.RowsAffected() == 0 {
		return fmt.Errorf("cluster node %q was not found", nodeHost)
	}
	return nil
}

func (r *Repository) GetClusterNodes(ctx context.Context) ([]ClusterNode, error) {
	rows, err := r.pool.Query(ctx, `
		SELECT id, node_host, role, weight, is_active, force_override, last_seen, visible_external
		FROM integrations_clusternode
	`)
	if err != nil {
		return nil, fmt.Errorf("load cluster nodes: %w", err)
	}
	defer rows.Close()

	now := time.Now()
	nodes := make([]ClusterNode, 0)
	for rows.Next() {
		var node ClusterNode
		var visibleJSON []byte
		if err := rows.Scan(
			&node.ID, &node.NodeHost, &node.Role, &node.Weight, &node.IsActive,
			&node.ForceOverride, &node.LastSeen, &visibleJSON,
		); err != nil {
			return nil, fmt.Errorf("scan cluster node: %w", err)
		}
		if len(visibleJSON) > 0 {
			if err := json.Unmarshal(visibleJSON, &node.VisibleExternal); err != nil {
				return nil, fmt.Errorf("decode visible_external for cluster node %q: %w", node.NodeHost, err)
			}
		}
		node.IsLive = node.IsActive && node.LastSeen != nil && now.Sub(*node.LastSeen) <= 180*time.Second
		nodes = append(nodes, node)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate cluster nodes: %w", err)
	}
	return nodes, nil
}

func (r *Repository) UpdateHeartbeatAndVisibility(ctx context.Context, nodeHost, role string, visibleExternal []string) error {
	if role == "INTERNAL" {
		if visibleExternal == nil {
			visibleExternal = []string{}
		}
		visibleJSON, err := json.Marshal(visibleExternal)
		if err != nil {
			return fmt.Errorf("encode visible_external for cluster node %q: %w", nodeHost, err)
		}
		tag, err := r.pool.Exec(ctx, `
			UPDATE integrations_clusternode
			SET last_seen = NOW(), visible_external = $2::jsonb
			WHERE node_host = $1
		`, nodeHost, string(visibleJSON))
		if err != nil {
			return fmt.Errorf("update heartbeat and visibility for cluster node %q: %w", nodeHost, err)
		}
		if tag.RowsAffected() == 0 {
			return fmt.Errorf("cluster node %q was not found", nodeHost)
		}
		return nil
	}
	if role == "EXTERNAL" {
		tag, err := r.pool.Exec(ctx, `
			UPDATE integrations_clusternode SET last_seen = NOW() WHERE node_host = $1
		`, nodeHost)
		if err != nil {
			return fmt.Errorf("update heartbeat for cluster node %q: %w", nodeHost, err)
		}
		if tag.RowsAffected() == 0 {
			return fmt.Errorf("cluster node %q was not found", nodeHost)
		}
		return nil
	}
	return fmt.Errorf("unsupported cluster node role %q", role)
}

func (r *Repository) GetClusterState(ctx context.Context) (ClusterState, error) {
	var state ClusterState
	var lastValidJSON []byte
	err := r.pool.QueryRow(ctx, `
		SELECT id, last_valid_external, updated_at
		FROM integrations_clusterstate
		WHERE id = 1
	`).Scan(&state.ID, &lastValidJSON, &state.UpdatedAt)
	if err == pgx.ErrNoRows {
		return ClusterState{ID: 1, LastValidExternal: []string{}}, nil
	}
	if err != nil {
		return ClusterState{}, fmt.Errorf("load cluster state: %w", err)
	}
	if len(lastValidJSON) > 0 {
		if err := json.Unmarshal(lastValidJSON, &state.LastValidExternal); err != nil {
			return ClusterState{}, fmt.Errorf("decode last_valid_external: %w", err)
		}
	}
	return state, nil
}

func (r *Repository) SyncLastValidExternal(ctx context.Context) error {
	nodes, err := r.GetClusterNodes(ctx)
	if err != nil {
		return err
	}
	liveInternal := make([]ClusterNode, 0)
	for _, node := range nodes {
		if node.IsLive && node.Role == "INTERNAL" {
			liveInternal = append(liveInternal, node)
		}
	}
	if len(liveInternal) == 0 {
		return nil
	}

	intersection := make(map[string]bool)
	for _, host := range liveInternal[0].VisibleExternal {
		intersection[host] = true
	}
	for _, internal := range liveInternal[1:] {
		present := make(map[string]bool, len(internal.VisibleExternal))
		for _, host := range internal.VisibleExternal {
			present[host] = true
		}
		for host := range intersection {
			if !present[host] {
				delete(intersection, host)
			}
		}
	}
	sorted := make([]string, 0, len(intersection))
	for host := range intersection {
		sorted = append(sorted, host)
	}
	slices.Sort(sorted)

	var state ClusterState
	var lastValidJSON []byte
	err = r.pool.QueryRow(ctx, `
		SELECT id, last_valid_external, updated_at
		FROM integrations_clusterstate
		WHERE id = 1
	`).Scan(&state.ID, &lastValidJSON, &state.UpdatedAt)
	if err != nil && err != pgx.ErrNoRows {
		return fmt.Errorf("load cluster state: %w", err)
	}
	if len(lastValidJSON) > 0 {
		if err := json.Unmarshal(lastValidJSON, &state.LastValidExternal); err != nil {
			return fmt.Errorf("decode last_valid_external: %w", err)
		}
	}
	if err == pgx.ErrNoRows {
		newJSON, err := json.Marshal(sorted)
		if err != nil {
			return fmt.Errorf("encode last_valid_external: %w", err)
		}
		_, err = r.pool.Exec(ctx, `
			INSERT INTO integrations_clusterstate (id, last_valid_external, updated_at)
			VALUES (1, $1::jsonb, NOW())
			ON CONFLICT (id) DO NOTHING
		`, string(newJSON))
		if err != nil {
			return fmt.Errorf("create cluster state: %w", err)
		}
		return nil
	}
	if slices.Equal(sorted, state.LastValidExternal) {
		return nil
	}
	newJSON, err := json.Marshal(sorted)
	if err != nil {
		return fmt.Errorf("encode last_valid_external: %w", err)
	}
	_, err = r.pool.Exec(ctx, `
		UPDATE integrations_clusterstate
		SET last_valid_external = $1::jsonb
		WHERE id = 1
	`, string(newJSON))
	if err != nil {
		return fmt.Errorf("update cluster state: %w", err)
	}
	return nil
}

func DetermineSwitchReason(forceOverride bool, lastTargetHost, winnerHost string) string {
	if forceOverride {
		return "FORCE_OVERRIDE"
	}
	if lastTargetHost != "" && lastTargetHost == winnerHost {
		return "DYNAMIC_IP_CHANGED"
	}
	return "AUTO_SWITCH"
}

func resolveCurrentState(
	ctx context.Context,
	q queryRower,
	resolver IPv4Resolver,
	publicHost string,
	winnerHost string,
	isForceOverride bool,
) (string, string, error) {
	var lastTargetHost string
	var lastResolvedIP string
	err := q.QueryRow(ctx, `
		SELECT target_host, host(resolved_ip)
		FROM integrations_dnsswitchlog
		ORDER BY created_at DESC, id DESC
		LIMIT 1
	`).Scan(&lastTargetHost, &lastResolvedIP)
	if err == nil {
		return lastResolvedIP, DetermineSwitchReason(isForceOverride, lastTargetHost, winnerHost), nil
	}
	if err != pgx.ErrNoRows {
		return "", "", fmt.Errorf("load latest DNS switch: %w", err)
	}

	currentIP, err := resolver.ResolveIPv4(ctx, publicHost)
	if err != nil {
		return "", "", fmt.Errorf("resolve public host %q: %w", publicHost, err)
	}
	return currentIP, DetermineSwitchReason(isForceOverride, "", winnerHost), nil
}

func (r *Repository) ExecuteFailoverSwitch(
	ctx context.Context,
	initiatorHost string,
	publicHost string,
	result SwitchResult,
	resolver IPv4Resolver,
	dynuClient DynuUpdater,
) (SwitchOutcome, error) {
	outcome := SwitchOutcome{}
	if result.Winner == nil {
		return outcome, nil
	}

	targetIP, err := resolver.ResolveIPv4(ctx, result.Winner.NodeHost)
	if err != nil {
		return outcome, fmt.Errorf("resolve winner %q: %w", result.Winner.NodeHost, err)
	}
	lastResolvedIP, reason, err := resolveCurrentState(
		ctx,
		r.pool,
		resolver,
		publicHost,
		result.Winner.NodeHost,
		result.IsForceOverride,
	)
	if err != nil {
		return outcome, err
	}
	if targetIP == lastResolvedIP {
		return outcome, nil
	}
	tx1, err := r.pool.Begin(ctx)
	if err != nil {
		return outcome, fmt.Errorf("begin failover switch capture transaction: %w", err)
	}
	defer tx1.Rollback(ctx)

	var recentlyCaptured bool
	err = tx1.QueryRow(ctx, `
		SELECT (updated_at > NOW() - INTERVAL '45 seconds')
		FROM integrations_clusterstate
		WHERE id = 1
		FOR UPDATE SKIP LOCKED
	`).Scan(&recentlyCaptured)
	if err == pgx.ErrNoRows {
		outcome.Skipped = true
		return outcome, nil
	}
	if err != nil {
		return outcome, fmt.Errorf("lock cluster state: %w", err)
	}

	currentIP, reason, err := resolveCurrentState(
		ctx,
		tx1,
		resolver,
		publicHost,
		result.Winner.NodeHost,
		result.IsForceOverride,
	)
	if err != nil {
		return outcome, err
	}
	if targetIP == currentIP {
		if err := tx1.Commit(ctx); err != nil {
			return outcome, fmt.Errorf("commit unchanged failover switch: %w", err)
		}
		return outcome, nil
	}

	if currentIP == lastResolvedIP && recentlyCaptured {
		outcome.Skipped = true
		return outcome, nil
	}

	_, err = tx1.Exec(ctx, `
		UPDATE integrations_clusterstate SET updated_at = NOW() WHERE id = 1
	`)
	if err != nil {
		return outcome, fmt.Errorf("mark failover switch capture: %w", err)
	}
	if err := tx1.Commit(ctx); err != nil {
		return outcome, fmt.Errorf("commit failover switch capture: %w", err)
	}

	if err := dynuClient.UpdatePublicARecord(ctx, publicHost, targetIP); err != nil {
		return outcome, fmt.Errorf("update Dynu public A record: %w", err)
	}
	_, err = r.pool.Exec(ctx, `
		INSERT INTO integrations_dnsswitchlog (created_at, initiator_host, target_host, resolved_ip, reason)
		VALUES (NOW(), $1, $2, $3::inet, $4)
	`, initiatorHost, result.Winner.NodeHost, targetIP, reason)
	if err != nil {
		return outcome, fmt.Errorf("insert DNS switch audit: %w", err)
	}
	outcome.Updated = true
	outcome.Reason = reason
	outcome.TargetIP = targetIP
	return outcome, nil
}
