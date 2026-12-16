package lobby

import (
	"strings"
	"testing"
	"time"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"

	"github.com/mynameis-nigel/ssh-arcadelobby/internal/banner"
	"github.com/mynameis-nigel/ssh-arcadelobby/internal/registry"
	"github.com/mynameis-nigel/ssh-arcadelobby/internal/version"
)

type fakeSource struct {
	games  []registry.GameStatus
	probes int
}

func (f *fakeSource) Games() []registry.GameStatus { return f.games }
func (f *fakeSource) ProbeNow()                    { f.probes++ }

type fakeBanner struct {
	notice banner.Notice
}

func (f *fakeBanner) Notice() banner.Notice { return f.notice }

type fakePrefs struct {
	acked map[string]bool
	acks  []string
}

func (f *fakePrefs) HasAlphaAck(gameID string) bool {
	return f.acked != nil && f.acked[gameID]
}

func (f *fakePrefs) AckAlpha(gameID string) error {
	if f.acked == nil {
		f.acked = make(map[string]bool)
	}
	f.acked[gameID] = true
	f.acks = append(f.acks, gameID)
	return nil
}

func twoGames() *fakeSource {
	return &fakeSource{games: []registry.GameStatus{
		{Game: registry.Game{ID: "moon", Name: "MOON MINER", Tagline: "Drill.", Descriptors: []string{"x"}}, Online: true},
		{Game: registry.Game{ID: "farm", Name: "IDLE FARMER", Tagline: "Grow.", Descriptors: []string{"y"}}, Online: false},
	}}
}

type fixture struct {
	src   *fakeSource
	now   time.Time
	model Model
}

func newFixture(t *testing.T, src *fakeSource, opts ...Option) *fixture {
	t.Helper()
	f := &fixture{src: src, now: time.Unix(1_700_000_000, 0)}
	opts = append(opts, WithClock(func() time.Time { return f.now }))
	f.model = New(src, nil, nil, nil, "SHA256:testfingerprint", nil, 80, 24, 5*time.Minute, opts...)
	return f
}

func (f *fixture) update(t *testing.T, msg tea.Msg) tea.Cmd {
	t.Helper()
	next, cmd := f.model.Update(msg)
	m, ok := next.(Model)
	if !ok {
		t.Fatalf("Update returned %T, want Model", next)
	}
	f.model = m
	return cmd
}

func (f *fixture) press(t *testing.T, key string) tea.Cmd {
	t.Helper()
	var msg tea.KeyPressMsg
	switch key {
	case "up":
		msg = tea.KeyPressMsg{Code: tea.KeyUp}
	case "down":
		msg = tea.KeyPressMsg{Code: tea.KeyDown}
	case "enter":
		msg = tea.KeyPressMsg{Code: tea.KeyEnter}
	case "esc":
		msg = tea.KeyPressMsg{Code: tea.KeyEscape}
	case "space":
		msg = tea.KeyPressMsg{Code: tea.KeySpace, Text: " "}
	case "ctrl+c":
		msg = tea.KeyPressMsg{Code: 'c', Mod: tea.ModCtrl}
	default:
		msg = tea.KeyPressMsg{Code: rune(key[0]), Text: key}
	}
	return f.update(t, msg)
}

// isQuit reports whether cmd (possibly a batch) yields tea.QuitMsg.
func isQuit(cmd tea.Cmd) bool {
	if cmd == nil {
		return false
	}
	switch msg := cmd().(type) {
	case tea.QuitMsg:
		return true
	case tea.BatchMsg:
		for _, c := range msg {
			if isQuit(c) {
				return true
			}
		}
	}
	return false
}

func TestCursorMovementClamps(t *testing.T) {
	f := newFixture(t, twoGames())
	if f.model.cursor != 0 {
		t.Fatal("cursor should start at 0")
	}
	f.press(t, "up")
	if f.model.cursor != 0 {
		t.Fatal("up at top moved the cursor")
	}
	f.press(t, "down")
	if f.model.cursor != 1 {
		t.Fatal("down did not move")
	}
	f.press(t, "down")
	if f.model.cursor != 1 {
		t.Fatal("down at bottom moved the cursor")
	}
	f.press(t, "k") // vim aliases
	if f.model.cursor != 0 {
		t.Fatal("k did not move up")
	}
	f.press(t, "j")
	if f.model.cursor != 1 {
		t.Fatal("j did not move down")
	}
}

func TestEnterOnOnlineGameQuitsWithPlayResult(t *testing.T) {
	f := newFixture(t, twoGames())
	cmd := f.press(t, "enter")
	if !isQuit(cmd) {
		t.Fatal("enter on online game did not quit the program")
	}
	res := f.model.Result()
	if res.Kind != KindPlay || res.Game.ID != "moon" {
		t.Fatalf("result = %+v", res)
	}
}

func TestSpaceActivatesToo(t *testing.T) {
	f := newFixture(t, twoGames())
	if cmd := f.press(t, "space"); !isQuit(cmd) {
		t.Fatal("space did not activate")
	}
}

func TestNumberKeysActivateGameSlots(t *testing.T) {
	src := twoGames()
	src.games[1].Online = true
	f := newFixture(t, src)
	if cmd := f.press(t, "9"); isQuit(cmd) || f.model.cursor != 0 || f.model.Result().Kind != KindNone {
		t.Fatal("unassigned slot changed the selection or launched a game")
	}
	if cmd := f.press(t, "2"); !isQuit(cmd) {
		t.Fatal("number did not activate the game")
	}
	if res := f.model.Result(); res.Kind != KindPlay || res.Game.ID != "farm" {
		t.Fatalf("result = %+v, want to launch farm", res)
	}
}

func TestEnterOnOfflineGameFlashes(t *testing.T) {
	f := newFixture(t, twoGames())
	f.press(t, "down")
	cmd := f.press(t, "enter")
	if isQuit(cmd) {
		t.Fatal("enter on offline game quit the program")
	}
	if !strings.Contains(f.model.flash, "OFFLINE") {
		t.Fatalf("flash = %q, want offline notice", f.model.flash)
	}
	if f.model.Result().Kind != KindNone {
		t.Fatal("offline enter set a result")
	}
}

func TestQuitKeys(t *testing.T) {
	for _, key := range []string{"q", "ctrl+c"} {
		f := newFixture(t, twoGames())
		if cmd := f.press(t, key); !isQuit(cmd) {
			t.Fatalf("%s did not quit", key)
		}
		if f.model.Result().Kind != KindQuit {
			t.Fatalf("%s: result = %+v", key, f.model.Result())
		}
	}
}

func TestRefreshKeyProbes(t *testing.T) {
	f := newFixture(t, twoGames())
	f.press(t, "r")
	if f.src.probes != 1 {
		t.Fatalf("probes = %d, want 1", f.src.probes)
	}
}

func TestAboutOverlayCapturesInput(t *testing.T) {
	f := newFixture(t, twoGames())
	f.press(t, "?")
	if !f.model.aboutOpen {
		t.Fatal("? did not open about")
	}
	view := renderPlain(f.model)
	if !strings.Contains(view, "ABOUT SSHARCADE") {
		t.Fatal("about text not rendered")
	}
	// While open, navigation keys only close the overlay.
	f.press(t, "down")
	if f.model.aboutOpen {
		t.Fatal("key press did not close about")
	}
	if f.model.cursor != 0 {
		t.Fatal("overlay leaked the key to the menu")
	}
}

func TestMenuShowsGameVersionWithoutChannel(t *testing.T) {
	src := &fakeSource{games: []registry.GameStatus{
		{Game: registry.Game{ID: "moon", Name: "MOON MINER", Tagline: "Drill.", Descriptors: []string{"x"}, Version: "1.0.0"}, Online: true},
		{Game: registry.Game{ID: "farm", Name: "IDLE FARMER", Tagline: "Grow.", Descriptors: []string{"y"}, Version: "2.0.0"}, Online: true},
		{Game: registry.Game{ID: "derby", Name: "PACKET DERBY", Tagline: "Soon.", Descriptors: []string{"z"}}, Online: false},
	}}
	f := newFixture(t, src)
	view := renderPlain(f.model)
	if strings.Contains(view, " alpha") || strings.Contains(view, " beta") {
		t.Fatal("version inferred a release channel")
	}
	if !strings.Contains(view, "v1.0.0") {
		t.Fatal("alpha game version not rendered")
	}
	if !strings.Contains(view, "v2.0.0") {
		t.Fatal("beta game version not rendered")
	}
	if strings.Contains(view, "z · v") {
		t.Fatal("unversioned game grew a version label")
	}
}

func TestMenuPrefersDetectedVersionOverStatic(t *testing.T) {
	src := &fakeSource{games: []registry.GameStatus{
		{Game: registry.Game{ID: "moon", Name: "MOON MINER", Tagline: "Drill.", Descriptors: []string{"x"}, Version: "1.0.0"},
			Online: true, DetectedVersion: "1.2.0"},
	}}
	f := newFixture(t, src)
	view := renderPlain(f.model)
	if !strings.Contains(view, "v1.2.0") {
		t.Fatal("live-detected version should win over the static games.toml value")
	}
	if strings.Contains(view, "v1.0.0") {
		t.Fatal("stale static version should not render once a live one is detected")
	}
}

func TestAboutShowsRouterVersion(t *testing.T) {
	f := newFixture(t, twoGames())
	f.press(t, "?")
	view := renderPlain(f.model)
	if !strings.Contains(view, "router v"+version.Version) {
		t.Fatal("router version not rendered on about screen")
	}
}

func TestWheelMovesSelection(t *testing.T) {
	f := newFixture(t, twoGames())
	f.update(t, tea.MouseWheelMsg{Button: tea.MouseWheelDown})
	if f.model.cursor != 1 {
		t.Fatal("wheel down did not move selection")
	}
	f.update(t, tea.MouseWheelMsg{Button: tea.MouseWheelUp})
	if f.model.cursor != 0 {
		t.Fatal("wheel up did not move selection")
	}
}

// clickOn renders (rebuilding hitboxes) and clicks the given game row.
func (f *fixture) clickOn(t *testing.T, idx int) tea.Cmd {
	t.Helper()
	_ = f.model.View()
	var target Box
	found := false
	for _, b := range f.model.hits.boxes {
		if d, ok := b.Data.(int); ok && d == idx {
			target = b
			found = true
		}
	}
	if !found {
		t.Fatalf("no hitbox for game %d", idx)
	}
	return f.update(t, tea.MouseClickMsg{X: target.X + 1, Y: target.Y, Button: tea.MouseLeft})
}

func TestClickSelectsThenActivates(t *testing.T) {
	f := newFixture(t, twoGames())
	f.src.games[1].Online = true

	// First click on an unselected row selects it.
	if cmd := f.clickOn(t, 1); isQuit(cmd) {
		t.Fatal("first click activated instead of selecting")
	}
	if f.model.cursor != 1 {
		t.Fatal("click did not select")
	}
	// Click on the already-selected row activates. (Well past the
	// double-click window, to prove selected-click alone activates.)
	f.now = f.now.Add(5 * time.Second)
	if cmd := f.clickOn(t, 1); !isQuit(cmd) {
		t.Fatal("click on selected row did not activate")
	}
	if f.model.Result().Game.ID != "farm" {
		t.Fatalf("activated %q", f.model.Result().Game.ID)
	}
}

func TestDoubleClickActivates(t *testing.T) {
	f := newFixture(t, twoGames())
	f.src.games[1].Online = true
	f.clickOn(t, 1)  // click 1: selects row 1
	f.press(t, "up") // selection moved off row 1 — a plain click would only re-select
	f.now = f.now.Add(300 * time.Millisecond)
	if cmd := f.clickOn(t, 1); !isQuit(cmd) {
		t.Fatal("double click within 400ms did not activate")
	}
}

func TestDoubleClickWindowExpires(t *testing.T) {
	f := newFixture(t, twoGames())
	f.src.games[1].Online = true
	f.clickOn(t, 1)
	f.press(t, "up")
	f.now = f.now.Add(time.Second) // past the 400ms window
	if cmd := f.clickOn(t, 1); isQuit(cmd) {
		t.Fatal("slow second click still counted as double click")
	}
}

func TestIdleTimeoutQuits(t *testing.T) {
	f := newFixture(t, twoGames())
	f.now = f.now.Add(5*time.Minute + time.Second)
	cmd := f.update(t, tickMsg(f.now))
	if !isQuit(cmd) {
		t.Fatal("idle timeout did not quit")
	}
	if f.model.Result().Kind != KindIdle {
		t.Fatalf("result = %+v", f.model.Result())
	}
}

func TestInputResetsIdleClock(t *testing.T) {
	f := newFixture(t, twoGames())
	f.now = f.now.Add(4 * time.Minute)
	f.press(t, "down")
	f.now = f.now.Add(4 * time.Minute) // 8m total, but input 4m ago
	if cmd := f.update(t, tickMsg(f.now)); isQuit(cmd) {
		t.Fatal("idle fired despite recent input")
	}
}

func TestFlashExpires(t *testing.T) {
	f := newFixture(t, twoGames(), WithFlash("TEST NOTICE"))
	if !strings.Contains(renderPlain(f.model), "TEST NOTICE") {
		t.Fatal("flash not rendered")
	}
	f.now = f.now.Add(4 * time.Second)
	f.update(t, tickMsg(f.now))
	if strings.Contains(renderPlain(f.model), "TEST NOTICE") {
		t.Fatal("flash did not expire")
	}
}

func TestPokeRefreshesGames(t *testing.T) {
	f := newFixture(t, twoGames())
	f.src.games[1].Online = true
	f.update(t, pokeMsg{})
	if !f.model.games[1].Online {
		t.Fatal("poke did not refresh game statuses")
	}
}

func TestTickRefreshesGamesToo(t *testing.T) {
	f := newFixture(t, twoGames())
	f.src.games = f.src.games[:1]
	f.press(t, "down") // cursor to 1, about to become invalid
	f.update(t, tickMsg(f.now))
	if len(f.model.games) != 1 || f.model.cursor != 0 {
		t.Fatalf("tick refresh: games=%d cursor=%d", len(f.model.games), f.model.cursor)
	}
}

func TestViewShowsMenu(t *testing.T) {
	f := newFixture(t, twoGames())
	view := renderPlain(f.model)
	for _, want := range []string{
		"SSHARCADE",
		"ssharcade.dev",
		"1 ▸ ● MOON MINER",
		"2   ○ IDLE FARMER",
		"Drill.",
		"OFFLINE — back soon", // offline game's tagline is replaced
		"Your key is your account",
		"ENTER/NUMBER PLAY",
		"SHA256:testfingerprint",
	} {
		if !strings.Contains(view, want) {
			t.Errorf("view missing %q", want)
		}
	}
	if strings.Contains(view, "Grow.") {
		t.Error("offline game should not show its tagline")
	}
	if strings.Contains(view, "play."+"ssharcade.dev") {
		t.Error("view still advertises the retired play subdomain")
	}
}

func TestViewPaintsEntireTerminalWithFixedBackground(t *testing.T) {
	f := newFixture(t, twoGames())
	f.update(t, tea.WindowSizeMsg{Width: 120, Height: 40})

	view := f.model.View()
	if view.BackgroundColor != screenBackground {
		t.Fatalf("terminal background = %v, want %v", view.BackgroundColor, screenBackground)
	}
	if !strings.Contains(view.Content, "\x1b[48;5;234m") {
		t.Fatal("view does not set the fixed 256-color background")
	}

	lines := strings.Split(stripANSI(view.Content), "\n")
	if len(lines) != 40 {
		t.Fatalf("painted view height = %d, want 40", len(lines))
	}
	for i, line := range lines {
		if width := lipgloss.Width(line); width != 120 {
			t.Fatalf("painted row %d width = %d, want 120", i, width)
		}
	}
}

func TestViewTooSmallSuspendsHitboxes(t *testing.T) {
	f := newFixture(t, twoGames())
	f.update(t, tea.WindowSizeMsg{Width: 60, Height: 20})
	view := renderPlain(f.model)
	if !strings.Contains(view, "RESIZE TERMINAL") {
		t.Fatal("no resize prompt below 80×24")
	}
	if len(f.model.hits.boxes) != 0 {
		t.Fatal("hitboxes registered on the too-small screen")
	}
}

func TestViewCentersOnLargerTerminals(t *testing.T) {
	f := newFixture(t, twoGames())
	f.update(t, tea.WindowSizeMsg{Width: 120, Height: 40})
	_ = f.model.View()
	// The first game's hitbox must shift by the centering offsets.
	box, ok := f.model.hits.At((120-80)/2+1, (40-24)/2+1+gamesTopRow)
	if !ok || box.ID != "game:moon" {
		t.Fatalf("hitbox not at centered coords: %+v ok=%v", box, ok)
	}
}

func TestBorderLinesAreFrameWidth(t *testing.T) {
	f := newFixture(t, twoGames())
	m := f.model
	if w := lipgloss.Width(m.topBorder()); w != frameW {
		t.Fatalf("top border width = %d, want %d", w, frameW)
	}
	if w := lipgloss.Width(m.bottomBorder()); w != frameW {
		t.Fatalf("bottom border width = %d, want %d", w, frameW)
	}
	m.blink = true
	if w := lipgloss.Width(m.bottomBorder()); w != frameW {
		t.Fatalf("bottom border width with cursor = %d, want %d", w, frameW)
	}
}

func TestViewShowsOperatorBanner(t *testing.T) {
	b := &fakeBanner{notice: banner.Notice{
		Enabled: true,
		Level:   banner.LevelWarning,
		Title:   "Scheduled maintenance",
		Message: "Farm offline 02:00 UTC.",
	}}
	f := &fixture{src: twoGames(), now: time.Unix(1_700_000_000, 0)}
	f.model = New(f.src, b, nil, nil, "SHA256:testfingerprint", nil, 80, 24, 5*time.Minute,
		WithClock(func() time.Time { return f.now }))
	view := renderPlain(f.model)
	if !strings.Contains(view, "Scheduled maintenance") || !strings.Contains(view, "Farm offline") {
		t.Fatalf("banner not rendered:\n%s", view)
	}
}

func TestAlphaWarningBlocksUntilContinue(t *testing.T) {
	src := &fakeSource{games: []registry.GameStatus{
		{Game: registry.Game{ID: "moon", Name: "MOON MINER", Tagline: "Drill.", Version: "2.4.3", AlphaWarning: true}, Online: true},
	}}
	f := newFixture(t, src)
	cmd := f.press(t, "1")
	if isQuit(cmd) {
		t.Fatal("alpha game entered without warning")
	}
	if !f.model.alphaOpen {
		t.Fatal("alpha overlay not opened")
	}
	view := renderPlain(f.model)
	if !strings.Contains(view, "ALPHA SOFTWARE") || !strings.Contains(view, "Don't show this again") || !strings.Contains(view, "ESC/Q BACK") {
		t.Fatalf("alpha overlay missing:\n%s", view)
	}
	cmd = f.press(t, "enter")
	if !isQuit(cmd) {
		t.Fatal("continue did not launch game")
	}
	if f.model.Result().Game.ID != "moon" {
		t.Fatalf("result = %+v", f.model.Result())
	}
}

func TestAlphaWarningBackKeys(t *testing.T) {
	for _, key := range []string{"q", "esc"} {
		t.Run(key, func(t *testing.T) {
			src := twoGames()
			src.games[1].Online = true
			src.games[1].AlphaWarning = true
			f := newFixture(t, src)
			prefs := &fakePrefs{}
			f.model.prefs = prefs
			f.press(t, "2")
			f.press(t, "space")
			if cmd := f.press(t, "1"); isQuit(cmd) || !f.model.alphaOpen {
				t.Fatal("number shortcut bypassed the alpha warning")
			}
			if cmd := f.press(t, key); isQuit(cmd) || f.model.alphaOpen || f.model.Result().Kind != KindNone {
				t.Fatal("back key did not return to the lobby")
			}
			if f.model.cursor != 1 || len(prefs.acks) != 0 {
				t.Fatal("back changed selection or saved the alpha acknowledgement")
			}
		})
	}
}

func TestAlphaWarningDontShowPersistsPerGame(t *testing.T) {
	src := &fakeSource{games: []registry.GameStatus{
		{Game: registry.Game{ID: "moon", Name: "MOON MINER", Tagline: "Drill.", Version: "2.4.3", AlphaWarning: true}, Online: true},
		{Game: registry.Game{ID: "derby", Name: "PACKET DERBY", Tagline: "Soon.", Version: "2.4.3", AlphaWarning: true}, Online: true},
	}}
	prefs := &fakePrefs{}
	f := &fixture{src: src, now: time.Unix(1_700_000_000, 0)}
	f.model = New(src, nil, nil, nil, "SHA256:testfingerprint", prefs, 80, 24, 5*time.Minute,
		WithClock(func() time.Time { return f.now }))

	f.press(t, "enter")
	f.press(t, "space")
	f.press(t, "enter")
	if len(prefs.acks) != 1 || prefs.acks[0] != "moon" {
		t.Fatalf("acks = %v", prefs.acks)
	}

	f.model = New(src, nil, nil, nil, "SHA256:testfingerprint", prefs, 80, 24, 5*time.Minute,
		WithClock(func() time.Time { return f.now }))
	if cmd := f.press(t, "enter"); !isQuit(cmd) {
		t.Fatal("second moon entry should skip warning")
	}

	f.model = New(src, nil, nil, nil, "SHA256:testfingerprint", prefs, 80, 24, 5*time.Minute,
		WithClock(func() time.Time { return f.now }))
	f.press(t, "down")
	if cmd := f.press(t, "enter"); isQuit(cmd) {
		t.Fatal("other alpha game should still warn")
	}
	if !f.model.alphaOpen {
		t.Fatal("expected warning for second alpha game")
	}
}

func TestUnflaggedGameSkipsAlphaWarning(t *testing.T) {
	src := &fakeSource{games: []registry.GameStatus{
		{Game: registry.Game{ID: "farm", Name: "IDLE FARMER", Tagline: "Grow.", Version: "1.0.0"}, Online: true},
	}}
	f := newFixture(t, src)
	if cmd := f.press(t, "enter"); !isQuit(cmd) {
		t.Fatal("unflagged game should launch directly")
	}
}

func TestAlphaWarningIgnoresDetectedVersion(t *testing.T) {
	src := &fakeSource{games: []registry.GameStatus{
		{Game: registry.Game{ID: "moon", Name: "MOON MINER", Tagline: "Drill.", Version: "1.0.0"},
			Online: true, DetectedVersion: "1.2.0"},
	}}
	f := newFixture(t, src)
	f.press(t, "enter")
	if f.model.alphaOpen {
		t.Fatal("version must not trigger an alpha warning")
	}
}

// renderPlain renders the view and strips ANSI sequences.
func renderPlain(m Model) string {
	return stripANSI(m.View().Content)
}

func stripANSI(s string) string {
	var b strings.Builder
	for i := 0; i < len(s); {
		c := s[i]
		if c != '\x1b' {
			b.WriteByte(c)
			i++
			continue
		}
		i++
		if i >= len(s) {
			break
		}
		switch s[i] {
		case '[':
			i++
			for i < len(s) && (s[i] < '@' || s[i] > '~') {
				i++
			}
			i++
		case ']':
			i++
			for i < len(s) && s[i] != '\a' {
				if s[i] == '\x1b' && i+1 < len(s) && s[i+1] == '\\' {
					i++
					break
				}
				i++
			}
			i++
		default:
			i++
		}
	}
	return b.String()
}

func TestSelectCommand(t *testing.T) {
	src := &fakeSource{}
	for _, id := range []string{"farm", "moonminer", "chess", "bulletin", "future"} {
		src.games = append(src.games, registry.GameStatus{Game: registry.Game{ID: id}, Online: true})
	}
	m := newFixture(t, src).model
	for command, want := range map[string]string{
		" Moon ": "moonminer", "moonminer": "moonminer",
		"farm":     "farm",
		"chess":    "chess",
		"bulletin": "bulletin", "future": "future",
	} {
		got := m.SelectCommand(command).Result()
		if got.Kind != KindPlay || got.Game.ID != want {
			t.Errorf("%q: got %+v, want %s", command, got, want)
		}
	}
	for _, command := range []string{"unknown", "moon farm", "moon; echo", "gambit", "farmer", "bbs"} {
		got := m.SelectCommand(command)
		if got.Result().Kind != KindNone || !strings.Contains(got.flash, "UNKNOWN GAME") {
			t.Errorf("%q: expected unknown game notice", command)
		}
	}
}

func TestSelectCommandHonorsGamePolicy(t *testing.T) {
	src := twoGames()
	src.games[0].AlphaWarning = true
	m := newFixture(t, src).model
	if got := m.SelectCommand("moon"); got.Result().Kind != KindNone || !got.alphaOpen {
		t.Fatal("direct selection bypassed alpha warning")
	}
	if got := m.SelectCommand("farm"); got.Result().Kind != KindNone || got.flash != registry.ErrUnavailable.Error() {
		t.Fatal("direct selection bypassed offline check")
	}
	guest := newFixture(t, src, WithGuest()).model.SelectCommand("moon")
	if guest.Result().Kind != KindNone || guest.alphaOpen || guest.flash != registry.ErrKeyRequired.Error() {
		t.Fatal("direct selection bypassed guest restrictions")
	}
}
