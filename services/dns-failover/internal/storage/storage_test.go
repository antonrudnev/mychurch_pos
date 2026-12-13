package storage

import "testing"

func TestDetermineSwitchReason(t *testing.T) {
	tests := []struct {
		name           string
		force          bool
		lastTarget     string
		winnerHost     string
		expectedReason string
	}{
		{"force override", true, "old.example", "new.example", "FORCE_OVERRIDE"},
		{"automatic switch", false, "old.example", "new.example", "AUTO_SWITCH"},
		{"dynamic IP changed", false, "same.example", "same.example", "DYNAMIC_IP_CHANGED"},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			reason := DetermineSwitchReason(test.force, test.lastTarget, test.winnerHost)
			if reason != test.expectedReason {
				t.Fatalf("reason = %q, want %q", reason, test.expectedReason)
			}
		})
	}
}
