package version

import "testing"

// Release images bake the release tag ("v" included) into the backend, so
// every "v%s" formatting site must strip the prefix first or a release
// install prints "vv1.2.14".
func TestStripV(t *testing.T) {
	cases := []struct{ in, want string }{
		{"v1.2.14", "1.2.14"},
		{"1.2.14", "1.2.14"},
		{"0.0.0-dev", "0.0.0-dev"},
		{"", ""},
	}
	for _, tc := range cases {
		if got := StripV(tc.in); got != tc.want {
			t.Errorf("StripV(%q) = %q, want %q", tc.in, got, tc.want)
		}
	}
}
