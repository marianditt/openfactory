package release

import "testing"

func TestParseSemver(t *testing.T) {
	cases := []struct {
		tag    string
		want   [3]int
		wantOK bool
	}{
		{"v1.2.3", [3]int{1, 2, 3}, true},
		{"1.2.3", [3]int{1, 2, 3}, true},
		{"v0.1", [3]int{0, 1, 0}, true},
		{"v2", [3]int{2, 0, 0}, true},
		{"v1.2.3-rc1", [3]int{}, false},
		{"dev", [3]int{}, false},
		{"", [3]int{}, false},
	}
	for _, tc := range cases {
		got, ok := ParseSemver(tc.tag)
		if ok != tc.wantOK {
			t.Fatalf("ParseSemver(%q) ok = %v, want %v", tc.tag, ok, tc.wantOK)
		}
		if ok && got != tc.want {
			t.Fatalf("ParseSemver(%q) = %v, want %v", tc.tag, got, tc.want)
		}
	}
}

func TestNewer(t *testing.T) {
	if !Newer("v1.2.3", "v1.2.2") {
		t.Fatal("v1.2.3 should be newer than v1.2.2")
	}
	if !Newer("v1.10.0", "v1.9.0") {
		t.Fatal("v1.10.0 should be newer than v1.9.0 (numeric, not lexical)")
	}
	if Newer("v1.2.3", "v1.2.3") {
		t.Fatal("the same version is not newer")
	}
	if Newer("v1.2.2", "v1.2.3") {
		t.Fatal("downgrades are not newer")
	}
	// A dev build never compares as upgradable.
	if Newer("v1.2.3", "0.0.0-dev") {
		t.Fatal("a dev build must never trigger an upgrade")
	}
}
