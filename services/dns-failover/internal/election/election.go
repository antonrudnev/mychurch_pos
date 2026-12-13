package election

import (
	"slices"

	"dns-failover/internal/storage"
)

type Result struct {
	Winner          *storage.ClusterNode
	IsForceOverride bool
	Confirmed       bool
	Reason          string
}

type Debouncer struct {
	candidateHost   string
	consecutiveWins int
	debounceCount   int
}

func NewDebouncer(debounceCount int) *Debouncer {
	if debounceCount <= 0 {
		debounceCount = 2
	}
	return &Debouncer{debounceCount: debounceCount}
}

func (d *Debouncer) Reset() {
	d.candidateHost = ""
	d.consecutiveWins = 0
}

func (d *Debouncer) Evaluate(winner *storage.ClusterNode, isForceOverride bool) Result {
	result := Result{
		Winner:          winner,
		IsForceOverride: isForceOverride,
		Confirmed:       false,
		Reason:          "CANDIDATE_NOT_DEBOUNCED",
	}
	if isForceOverride {
		d.Reset()
		result.Confirmed = true
		result.Reason = "FORCE_OVERRIDE"
		return result
	}
	if winner == nil {
		d.Reset()
		return result
	}
	if winner.NodeHost == d.candidateHost {
		d.consecutiveWins++
	} else {
		d.candidateHost = winner.NodeHost
		d.consecutiveWins = 1
	}
	if d.consecutiveWins >= d.debounceCount {
		result.Confirmed = true
		result.Reason = "DEBOUNCED"
	}
	return result
}

func SelectWinner(nodes []storage.ClusterNode, state storage.ClusterState) (*storage.ClusterNode, bool) {
	for _, node := range nodes {
		if node.IsActive && node.ForceOverride {
			return copyNode(node), true
		}
	}

	liveInternals := make([]storage.ClusterNode, 0)
	liveExternal := make([]storage.ClusterNode, 0)
	for _, node := range nodes {
		if !node.IsLive {
			continue
		}
		if node.Role == "INTERNAL" {
			liveInternals = append(liveInternals, node)
		} else if node.Role == "EXTERNAL" {
			liveExternal = append(liveExternal, node)
		}
	}

	candidates := make(map[string]storage.ClusterNode)
	if len(liveInternals) > 0 {
		for _, node := range liveInternals {
			candidates[node.NodeHost] = node
		}

		intersection := make(map[string]bool)
		for _, host := range liveInternals[0].VisibleExternal {
			intersection[host] = true
		}
		for _, internal := range liveInternals[1:] {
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
		for _, external := range liveExternal {
			if intersection[external.NodeHost] {
				candidates[external.NodeHost] = external
			}
		}
	} else {
		validSet := make(map[string]bool, len(state.LastValidExternal))
		for _, host := range state.LastValidExternal {
			validSet[host] = true
		}
		for _, external := range liveExternal {
			if len(validSet) == 0 || validSet[external.NodeHost] {
				candidates[external.NodeHost] = external
			}
		}
	}

	if len(candidates) == 0 {
		return nil, false
	}

	pool := make([]storage.ClusterNode, 0, len(candidates))
	for _, node := range candidates {
		pool = append(pool, node)
	}
	slices.SortFunc(pool, func(a, b storage.ClusterNode) int {
		if a.Weight != b.Weight {
			if a.Weight > b.Weight {
				return -1
			}
			return 1
		}
		if a.NodeHost < b.NodeHost {
			return -1
		}
		if a.NodeHost > b.NodeHost {
			return 1
		}
		return 0
	})
	selected := pool[0]
	return copyNode(selected), false
}

func copyNode(node storage.ClusterNode) *storage.ClusterNode {
	copied := node
	return &copied
}
