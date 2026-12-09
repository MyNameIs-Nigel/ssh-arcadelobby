package lobby

import (
	"flag"
	"os"
	"path/filepath"
	"strings"
	"testing"

	tea "charm.land/bubbletea/v2"

	"github.com/mynameis-nigel/ssh-arcadelobby/internal/registry"
	"github.com/mynameis-nigel/ssh-arcadelobby/internal/version"
)

var update = flag.Bool("update", false, "rewrite the golden files in testdata/golden")

// sampleFingerprint is made up; it reads like a real key in published images.
const sampleFingerprint = "SHA256:7qXn2JvR9cTm4LpWbE8sHkYdA1fU"

// productionGames mirrors deploy/games.toml, all online at fixed versions,
// so the goldens double as README and social-preview source.
func productionGames() *fakeSource {
	game := func(id, name, tagline string, alpha bool, ver string, desc ...string) registry.GameStatus {
		return registry.GameStatus{
			Game:            registry.Game{ID: id, Name: name, Tagline: tagline, Descriptors: desc, AlphaWarning: alpha},
			Online:          true,
			DetectedVersion: ver,
		}
	}
	return &fakeSource{games: []registry.GameStatus{
		game("farm", "IDLE FARMER", "Crops grow while you're away.", false, "2.6.0", "idle", "prestige", "market", "leaderboard"),
		game("moonminer", "MOON MINER", "Drill asteroids, dodge pirates.", false, "2.0.0", "extraction", "4 worlds", "push-your-luck"),
		game("chess", "GAMBIT", "Bots or humans. Real clocks.", true, "0.9.0", "chess", "strategy", "multiplayer"),
		game("bulletin", "BULLETIN", "Post under your key.", true, "1.3.0", "community", "boards", "live"),
	}}
}

func assertGolden(t *testing.T, name, got string) {
	t.Helper()
	path := filepath.Join("testdata", "golden", name+".ans")
	if *update {
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(got), 0o644); err != nil {
			t.Fatal(err)
		}
		t.Logf("updated %s", path)
		return
	}
	want, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("%v\n\nrun: go test ./internal/lobby -run TestGolden -update", err)
	}
	if got == string(want) {
		return
	}
	gotLines := strings.Split(stripANSI(got), "\n")
	wantLines := strings.Split(stripANSI(string(want)), "\n")
	for i := 0; i < max(len(gotLines), len(wantLines)); i++ {
		var gl, wl string
		if i < len(gotLines) {
			gl = gotLines[i]
		}
		if i < len(wantLines) {
			wl = wantLines[i]
		}
		if gl != wl {
			t.Errorf("%s: first visible difference on line %d:\n got: %q\nwant: %q", name, i, gl, wl)
			break
		}
	}
	if stripANSI(got) == stripANSI(string(want)) {
		t.Errorf("%s: text matches but styling changed", name)
	}
	t.Fatalf("%s differs from its golden; re-run with -update to accept", name)
}

// TestGolden pins the styled 80×24 menu and About screen. Goldens store the
// ANSI so a colour change fails as loudly as a layout change.
func TestGolden(t *testing.T) {
	cases := []struct {
		name  string
		about bool
	}{
		{"menu-80x24", false},
		{"about-80x24", true},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			// About prints the ldflags-injected router version; the
			// releasecheck run in scripts/ci/verify.sh sets it to a release.
			if c.about && version.Version != "dev" {
				t.Skipf("about golden pins router vdev; built with %q", version.Version)
			}
			f := newFixture(t, productionGames())
			f.model.fingerprint = sampleFingerprint
			f.update(t, tea.WindowSizeMsg{Width: frameW, Height: frameH})
			if c.about {
				f.press(t, "?")
			}
			assertGolden(t, c.name, f.model.View().Content)
		})
	}
}
