package cmds

import (
	"strings"
	"testing"
)

func TestActivationHintOnlyOnFirstBoot(t *testing.T) {
	first := activationHint(true)
	if !strings.Contains(first, "boots disconnected") {
		t.Fatalf("a new install must explain activation: %q", first)
	}

	again := activationHint(false)
	if strings.Contains(again, "boots disconnected") {
		t.Fatalf("an upgrade must not claim the factory was reset: %q", again)
	}
	if !strings.Contains(again, "preserved") {
		t.Fatalf("an existing install should be told its setup survived: %q", again)
	}
}
