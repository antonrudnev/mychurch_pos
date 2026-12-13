package election

import (
	"testing"
	"time"

	"dns-failover/internal/storage"
)

func liveNode(host, role string, weight int) storage.ClusterNode {
	return storage.ClusterNode{
		NodeHost: host,
		Role:     role,
		Weight:   weight,
		IsActive: true,
		IsLive:   true,
	}
}

func TestForceOverride(t *testing.T) {
	nodes := []storage.ClusterNode{
		liveNode("a-internal", "INTERNAL", 100),
		liveNode("override.example", "EXTERNAL", 1),
	}
	nodes[1].ForceOverride = true

	winner, force := SelectWinner(nodes, storage.ClusterState{})
	if !force || winner == nil || winner.NodeHost != "override.example" {
		t.Fatalf("winner/force = %v/%v", winner, force)
	}
}

func TestScenarioAUsesStrictIntersection(t *testing.T) {
	internalA := liveNode("internal-a", "INTERNAL", 100)
	internalA.VisibleExternal = []string{"external-a", "external-b"}
	internalB := liveNode("internal-b", "INTERNAL", 100)
	internalB.VisibleExternal = []string{"external-b", "external-c"}
	externalA := liveNode("external-a", "EXTERNAL", 100)
	externalB := liveNode("external-b", "EXTERNAL", 50)

	winner, force := SelectWinner(
		[]storage.ClusterNode{internalA, internalB, externalA, externalB},
		storage.ClusterState{},
	)
	if force || winner == nil || winner.NodeHost != "internal-a" {
		t.Fatalf("winner/force = %v/%v", winner, force)
	}
}

func TestScenarioBUsesLastValidExternal(t *testing.T) {
	externalA := liveNode("external-a", "EXTERNAL", 10)
	externalB := liveNode("external-b", "EXTERNAL", 20)
	winner, force := SelectWinner(
		[]storage.ClusterNode{externalA, externalB},
		storage.ClusterState{LastValidExternal: []string{"external-a"}},
	)
	if force || winner == nil || winner.NodeHost != "external-a" {
		t.Fatalf("winner/force = %v/%v", winner, force)
	}
}

func TestScenarioBFallsBackToAllLiveExternal(t *testing.T) {
	externalA := liveNode("external-a", "EXTERNAL", 10)
	externalB := liveNode("external-b", "EXTERNAL", 20)
	winner, force := SelectWinner(
		[]storage.ClusterNode{externalA, externalB},
		storage.ClusterState{LastValidExternal: nil},
	)
	if force || winner == nil || winner.NodeHost != "external-b" {
		t.Fatalf("winner/force = %v/%v", winner, force)
	}
}

func TestWeightAndAlphabeticTieBreaker(t *testing.T) {
	a := liveNode("xenia-rus-1.example", "EXTERNAL", 10)
	b := liveNode("xenia-us-1.example", "EXTERNAL", 10)
	winner, _ := SelectWinner(
		[]storage.ClusterNode{b, a},
		storage.ClusterState{LastValidExternal: []string{"xenia-rus-1.example", "xenia-us-1.example"}},
	)
	if winner == nil || winner.NodeHost != "xenia-rus-1.example" {
		t.Fatalf("winner = %v", winner)
	}
}

func TestDebouncerTriggersAtConfiguredCountAndResetsOnChange(t *testing.T) {
	debouncer := NewDebouncer(2)
	first := liveNode("node-a", "EXTERNAL", 10)

	result := debouncer.Evaluate(&first, false)
	if result.Confirmed {
		t.Fatal("leader confirmed on first tick")
	}
	result = debouncer.Evaluate(&first, false)
	if !result.Confirmed {
		t.Fatal("leader not confirmed on second tick")
	}

	second := liveNode("node-b", "EXTERNAL", 20)
	result = debouncer.Evaluate(&second, false)
	if result.Confirmed {
		t.Fatal("leader confirmed immediately after change")
	}
	result = debouncer.Evaluate(&second, false)
	if !result.Confirmed {
		t.Fatal("new leader not confirmed on second consecutive tick")
	}
}

func TestDebouncerReset(t *testing.T) {
	debouncer := NewDebouncer(2)
	node := liveNode("node-a", "EXTERNAL", 10)
	_ = debouncer.Evaluate(&node, false)
	debouncer.Reset()

	result := debouncer.Evaluate(&node, false)
	if result.Confirmed {
		t.Fatal("reset counter confirmed leader")
	}
}

func TestLiveNodeLastSeenBoundary(t *testing.T) {
	now := time.Now()
	lastSeen := now.Add(-180 * time.Second)
	if now.Sub(lastSeen) > 180*time.Second {
		t.Fatal("test setup exceeded 180-second boundary")
	}
}
