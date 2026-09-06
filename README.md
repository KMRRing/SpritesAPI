# SpritesAPI

Type what you want drawn; get a pixel art sprite back. The drawing is done by
[SpriteLab](https://spritelab.dev/docs/api) over its REST API — this is the thing that sends the prompt,
keeps every sprite it gets back, and shows them all in one place across three devices.

    Start.bat / Start.command             a laptop with GitHub    newest release, data in and out
    Start-Offline.bat / .command          a laptop without        newest spritesapi-vN.zip in Downloads
    launcher.py in Pythonista             the phone               same release, same data, one tap

All three run `launcher.py`. It is the only file a device needs, and it replaces itself. `BASIS.md` describes
that delivery system and the rules for changing anything in here.

## What it does

Four ways to turn text into sprites, each priced in SpriteLab credits:

    sprite    one sprite, 16-512 px tall, any facing, optional isometric      1 CR epic / 6 CR mythic
    micro     an exact NxN icon, 16-64 px, every pixel on the grid            3 CR epic / 10 CR mythic
    pack      a whole grid of related sprites in one call                     2 CR epic / 9 CR mythic
    unit      a named character in several states, drawn as one run           anchor + 1 CR per state after

A **unit** is the shape a game asset actually has: one description of the character, then a line per state
appended to it (`front_idle`, `front_attack`, `back_idle`, …). The first state is drawn on its own — at
`mythic` by default, because it sets the standard — and every state after it carries that sprite's
`style_reference_id`, so the set shares one palette, outline weight and proportions. Mark any sprite as the
**anchor** and later units match it instead of starting fresh, which is what keeps ninety units looking like
one game. A unit downloads as `<Unit>.zip` containing `<Unit>/<state>.png`.

SpriteLab caps a prompt at **500 characters**, and for a unit the prompt is the description plus one
state's line — so the count under the description shows the description plus the longest state line, turns
red when over, and Draw waits until it fits. The app refuses before anything is sent, per state, rather than
after an anchor has been paid for. With state lines of 110–130 characters, a description has about 370 to
work with.

**The rotation flow** is what Omen does now. The first request is one `/rotate` with the attack: one
character, drawn once, returned in eight facings (6 CR epic, 16 mythic; four facings — front, right, back,
left — for 4 / 12). Every facing is a state named by compass — `attack_S` (front), `attack_N` (back), `attack_SW`, `attack_W`,
`attack_NW`, `attack_NE`, `attack_E`, `attack_SE` — and the game reads all eight, since ranged units do
attack sideways. The idles stay `front_idle` and `back_idle`. Sprites drawn under the older names
(`front_attack`, `back_attack`, `front_attack_diag`, `back_attack_diag`) still push, under the compass
names. Then **Create variants** merges the idles from the attacks — front idle from front attack, back idle
from back attack — at the unit's quality. `versions` draws that many rotations to choose from.

**The anchor flow** is the same idea without the rotation. Each state in a unit either comes *from the words* or *from
another state*: the attack is drawn from the words (as many versions as you ask for, to choose from) and
nothing else is spent; then **Create variants** on the version you like turns it into every other state
through `/merge` with `apply_as: custom` and the instruction "Change pose: <that state's line>" — the
back attack from the front attack, the back idle from the back attack, and so on, at the unit's quality
(mythic variants for a mythic anchor, 6 CR each; epic, 2 CR). All of it starts from the one picture you
approved, which is what keeps it one character. The old flow — every state from the words, matched by
`style_reference_id` — is still there: leave every state "from the words".

One thing SpriteLab does that is easy to trip over: `direction` is **ignored** whenever
`style_reference_id` is set. Every matched state therefore gets its facing from the wording of its line, not
from the facing field, which is why a back view has to say "seen from directly behind" in the prompt.

**Files for the game.** `Crop all` squares every sprite: side = the sprite's height (128 for a 128-tall
generate), art centred, lowest opaque pixel on the bottom edge — the frame a board loader wants, with no
margin under the feet. A crop survives a retune. `Export to folder` writes every sprite as a PNG —
`<Unit>/<state>.png`, the rest under `sprites/` — and opens the folder; `Zip all` writes one zip of the
same tree and opens the folder it landed in. Both go to `<home>/exports`, beside the data folder and
deliberately not inside it: PNG files under `data/` would sync as binaries, one commit each, and these are
only ever a copy of what the records hold. The PNG reading and writing is the standard library's `zlib`
plus a small decoder in `app.py`, because there is no image library on the offline laptop or the phone.

Three free things: **Fill out** rewrites a rough prompt before you spend anything; the credit balance in the
corner is read from SpriteLab rather than guessed; and **Retune** re-runs SpriteLab's own pipeline on a
sprite it already holds (`/resize`), so the colour count and outline thickness can be argued with afterwards
without another model call. Generate first, then tune — it costs nothing to change your mind.

The API charges purchased top-up credits only, never a subscription's monthly allowance, and refunds failed
generations — so the worst a mistake here costs is time. A unit run stops at the first refusal rather than
spending the rest.

## Forge

The **Forge** ribbon is SpritesAPI's own model: Stable Diffusion with a ControlNet for the pose and an
IP-Adapter for the character, running as its own service on a machine with a GPU — the `forge/` folder,
with its own README. It exists for the thing SpriteLab cannot do: one character in several stances. A Forge
unit draws its states *together*: up to four on one canvas, each in its own pose (the six the game reads, as
skeletons the model is made to follow), so the model invents the character once and the views agree — the
back does not contradict the front, the attack matches the idle. A larger unit is split by facing: the front-facing states on one sheet, the back-facing on another drawn
against the front sheet's first state. **Omen (Forge)** has six states — idle, attack and a three-quarter
attack, front and back; the game mirrors the three-quarter ones for the left, once its loader knows the
two names. **Reroll the sheet** redraws a sheet's states together again.
Drawing is free and seeded, so **Reroll** on any Forge sprite tries the same words, pose and character
again with a new seed. **Training set** under View writes your sprites with their captions as the zip
Forge's trainer eats, so the model can learn your game's style from your approved sprites.

Everything in Forge except the model call runs and is tested without a GPU, against a fake that paints a
figure over the skeleton; the app's suite starts the real Forge server with that fake. Keys → Forge is where
the service's address goes, with a Test that asks it what it has loaded.

## The page

Three ribbons. **SpriteLab** has five tabs — sprite, micro, pack, unit, and **preset**: a preset is everything a
tab holds except the words, saved under a name from any of the other four with **Save to presets** (a saved
preset never replaces a built-in: one saved as "Omen" lists as "Omen (saved)" beside it), and it
travels, so it is on every device. **Omen** is built in: the unit shape the game asked for, four states,
128 px, shading 2, 24 colours, 1 px outline, the style line, matched to the army anchor once there is one —
type the unit's name and its description, press Draw. **View** is the gallery: units as downloadable zips,
Crop all / Export to folder / Zip all, and a line saying whether this session is linked to GitHub and how
many sprites travel. Tap a sprite for the edit screen: crop, retune, download, match style, make anchor,
delete.

The preset tab loads a preset *into the form* — every setting, the states, the anchor quality, a
**Reference id** box — and drawing reads the form, so anything can be changed before pressing Draw and
saved back under the same name. The reference id is the SpriteLab id the sprites are matched to; paste one
from anywhere, or leave it empty for the army anchor. **Use as preset** on any sprite under View rebuilds all
of this from what that sprite (and, for a unit, its siblings) was made with, and lands it in the preset tab
unsaved. The **paste box** on unit-shaped tabs takes what the game asks for — a description, then a line per
state as `* front_idle — "…"` — and **Extract** fills the description and the state rows; the parser is keyed
on the shape, not on any particular state names, so a new name gets its facing from the name itself and a
name the form already has keeps its facing.

**View** is one row per unit and, inside it, one row per *version* — every run of a unit is a version,
labelled 1, 2, 3 in the order they were made, the variants belonging to the version they came from, each
with its own zip and → game when there is more than one — states in the game's order, with a search box and
a unit list down the left;
sprites without a unit sit under *Other*. Tap a sprite for the sheet; **Edit** opens the pixel editor.

## The editor

Full screen, checkerboard, a grid from 4× up. Tools down the left — Draw, Erase, Line, Rect (shift fills),
Fill, Pick (or right-click), Replace (click a colour and every pixel of it becomes the current colour), Pan
(or space + drag) — a brush from 1 to 8, and Mirror to paint both halves. Wheel or +/− to zoom. Across the
top: Undo/Redo, Flip ⇄ ⇅, Rotate, Grid, BG, Download, Revert, Close, Save as new, Save (Ctrl+S). Down the
right: the colour (hex or a picker), the sprite's own palette as swatches (right-click one to replace it
with the current colour), **Crop** as a cell size and where the art sits in it — Feet on floor, Centre, and
arrow nudges — and **Overlay**: any other state of the same unit at a chosen opacity, aligned
bottom-centre, so a mismatch in feet or width shows as a mismatch.

Every operation is a pure function in `static/pixels.js` over an RGBA array, tested headless in node
(`tests/pixels_test.js`); `static/editor.js` only paints the result and reads the pointer. The browser
never encodes or decodes a PNG: `/api/sprite/pixels` hands raw rows out and takes them back, and the
server's own decoder writes the record.

Two rules follow from what SpriteLab holds. **Retune** re-runs SpriteLab's pipeline on *its* copy, so once a
sprite is hand-edited Retune refuses unless told to discard the edits. **Revert** downloads SpriteLab's
copy back (free); for a sprite SpriteLab never held, the first edit keeps the original so Revert still has
one. Style matching uses SpriteLab's copy too — editing the anchor does not change what later units match.

`tests/page_boot.js` boots the real page in jsdom against the app and clicks through it; the suite runs it
when `node` and `jsdom` are installed and skips it otherwise. It exists because v0.2 shipped a page whose
startup threw before it asked for the sprites, and every laptop showed "Nothing drawn yet" over a folder
full of them.

## Transform: an instruction against an anchor

SpriteLab's public API has no "smart transform" — that is a web-app feature, or a route the docs do not
show. Three routes do take an image plus words, and **Transform** on any sprite's sheet sends the sprite
and an instruction ("Change pose: …") through whichever is picked: **animate** (20 CR; frames of *that*
character doing it, saved as a game-ready `<state>@N` strip plus each frame), **merge** with
`apply_as: custom` (2 CR a variant), or **reskin** with the instruction as the theme (2 CR a variant).
Results land under the anchor's unit with the state name given. Keys → SpriteLab → *List every route the
API serves* pulls the API's own spec, so an undocumented transform route would show up there.

Strips push to the game as strips: each frame squared to the unit's common cell with the feet on the floor,
then stitched back, width = height × frames, named `front_attack@6.png`.

## Pushing to the game

The play repository is `KMRRingQA/tlo-play`, branch `gh-pages`, and it reads `sprites/<UnitId>/<sheet>.png`
for exactly six sheet names — `front_idle`, `front_attack`, `back_idle`, `back_attack`, `front_death`,
`back_death` — plus `sprites/manifest.json`, a flat list of unit ids. A SpritesAPI unit is that folder and
its states are those sheets. **→ game** next to a unit under View checks everything first and says what it
found: the id must be in the game's `sprites/UNIT_IDS.txt` exactly (case and spaces; a near miss is named),
which states map onto sheets and which are left out, the cell size, and whether the id is already in the
manifest. **Push to the game** then writes one PNG per sheet — newest sprite per sheet, squared with the
feet on the bottom edge, and every sheet of the unit padded to one common cell so a unit never changes size
between idle and attack — and appends the id to the manifest only when it is new there. Ids with spaces are
URL-encoded on the wire and land under their plain name. Animation strips (`front_idle@4.png`) are not made
here yet.

The launcher's token is scoped to this app's own repository. Pushing art needs one that can see the play
repository too: re-scope that token to both, or paste a second one under Key → The game. It is kept on this
device and checked against the play repository before it is kept. The destination can be changed there too.

## When sprites go missing

View says where the records live and how many are showing, and has four ways back:

* **Open folder** — the sprites folder in this device's file manager.
* **Find sprites** — looks everywhere on this machine a `sprites/` folder could have been written by
  mistake (the app run without the launcher writes `data/` beside its own code; a run under another
  Windows account writes to that account's LOCALAPPDATA), lists what it finds, and **Adopt** copies the
  records into the real folder.
* **Import PNGs** — files from anywhere, the SpriteLab web app's downloads included, become records. No
  SpriteLab id, so no retune or matching, but crop, export and the unit zip work on them.
* **Fetch by SpriteLab id** — the one retrieval the API offers, `GET /sprites/{id}/download`, free. There
  is no endpoint that lists your sprites; your history is in the SpriteLab web app.

## The footer

**Keys** — the three keys, each with Save, Test and forget, and **Test all three**: the SpriteLab key
(tested with `/credits`), the GitHub token for this app's repository (the launcher's; replaceable from here),
and the GitHub token for the play repository (its own, or the same one if it covers both). The GitHub tests
check *writing* as well as reading — with a git blob, a dangling object that leaves nothing in the repository
— because a token made with Contents: Read-only passes the launcher's read check and then fails every push
with a 403. Below them, this device's two switches. **Sync** — push, then pull, now, and say what
happened. **Update** — asks GitHub whether a newer release exists than the one running; press it again and
the page leaves a flag for the launcher and stops: the launcher pushes the data, runs itself again, finds
the newest release, installs it, and the page reloads onto it. **Stop** — closes the app cleanly: the
launcher pushes the data and exits. Closing the window does the same two minutes later, when the heartbeat
stops; Stop is the same thing now.

## The files

    launcher.py        what every device runs. Self-updating. Finds a version, installs it, syncs, runs the app.
    Start*.bat         the double-click files. Windows.
    Start*.command     the same, macOS and Linux.
    Publish.bat        cut a version: a window with a version, a note, and two buttons.
    app/
      app.py           the application: the SpriteLab client, the sprite store, the routes.
      frame.py         the HTTP frame the launchers depend on. Not edited.
      datasync.py      repo-data/ ⇄ GitHub: pull on start, push on close, newest-wins per file.
      appinfo.json     name, slug, repo, port.
      templates/, static/   one page, sized for a phone first.
    make_zip.py        the release zip. One artifact; all three transports consume it.
    publish.py         what Publish.bat runs.
    test_system.py     the three ways in, end to end, plus SpritesAPI against a stub SpriteLab.

## Where the sprites live

One file per sprite, under the data folder the launcher hands the app:

    <data>/sprites/<id>.json     the prompt, the settings, the dimensions, the cost, the PNG as base64
    <data>/sprites/.<id>.json    the same record, kept off GitHub
    <data>/.spritelab-key        the SpriteLab key
    <data>/.settings.json        this device's choices
    <data>/devices.json          which devices have opened this folder
    <home>/exports/              PNG files and zips written for the game — not synced

One file per sprite because the sync is newest-wins per file and never a merge: an index file that every
device rewrote is the one thing two devices could both lose. There is no index — the directory is the index.

Deleting a sprite rewrites its record as a tombstone without the pixels rather than removing the file. A
removed file is not removed on GitHub, so the next pull would simply fetch it back; a tombstone is the one
form of forgetting this sync understands, and it propagates.

The key is the exception to everything travelling. `datasync` refuses any file whose name starts with a dot,
so `.spritelab-key` stays on the device it was typed into and never reaches the repository. Each device is
keyed once, in the app, under **Key**.

That same dot is the escape hatch for volume. Ninety units is 360 files, and every file is its own commit on
every push. Turning off **Push sprites to GitHub** under Key writes new records under a dotted name instead,
so they stay on the device that made them — the gallery and the zip export work exactly the same.

## What a launch does

1. **Find the newest code** — a GitHub release, or the newest `spritesapi-vN.zip` in Downloads, or the folder
   the launcher was unpacked into. `--source github` / `--source zip` picks one; on its own it tries them in
   that order, so a laptop with the network down still starts.
2. **Install it** into `<home>/versions/<tag>`. The previous version stays, for a fallback. That code carries
   `launcher.py`; when the copy inside is newer, the launcher writes it over itself — keeping this device's
   identity block — and starts again.
3. **Pull the data** from `repo-data/` into `<home>/data`, if this device has a repository and a token.
4. **Run the app** and open a browser. The page holds a heartbeat; when it stops, the app stops.
5. **Push the data** back, file by file, with a manifest saying when each was written and by which device.

Home is `%LOCALAPPDATA%\SpritesAPI` on Windows, `~/SpritesAPI` elsewhere, `SpritesAPI/` beside the script in
Pythonista. The data folder is `<home>/data` — outside the code, so an update never touches it.

## What you provide

A SpriteLab key with top-up credits on it (**Account → API keys** in the SpriteLab app). Python 3 on the
device. For the two devices that use GitHub, a repository and a fine-grained token with **Contents: read and
write**. Nothing else: no server, no account, no pip.

The offline laptop needs no GitHub — but it cannot reach SpriteLab either, so it draws nothing. It runs, and
shows whatever sprites reached it.

## A laptop behind a proxy

A corporate laptop usually sits behind a proxy that re-signs every HTTPS connection with its own certificate.
Windows trusts it, so the browser is fine; Python's OpenSSL often cannot build the chain, and every call —
SpriteLab, GitHub — fails with `CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate`. The app
names this when it happens and offers two ways out, both per device, neither of which travels:

* **Trust this network's certificates**, under Key. Stops verifying on this device. Use it on a network whose
  proxy you would trust with the key anyway — it then sees it.
* The proxy's root certificate saved as `<data>/.ca-bundle.pem`. Verification stays on, with that root added.
  The same file, pointed at by a user environment variable `SSL_CERT_FILE`, makes every Python on the
  machine trust it — including the launcher.

The launcher reads the same setting, and offers the switch itself the first time a GitHub call dies on the
certificate — a yes/no dialog, then it carries on: token kept, release downloaded, data synced. `datasync`
reads it too, so the sync on start and close goes out the same way. One switch, three readers, one device.

## The rules

* **Code is disposable, data is sacred.** Code is replaced whole; `data/` is never in a zip and never written
  by one.
* **Versions only go forwards**, unless you `--pin` or `--rollback`. A version that will not start is marked
  and skipped, and the device falls back to the one before it on its own.
* **One owner at a time per file.** The data sync is newest-wins per file, not a merge. Two devices editing
  the same file in the same minute is the case it cannot help with — which for this app means two devices
  drawing at the same second, and even then they write different files.
* **The standard library only.** `requirements.txt` is empty and stays empty: the offline laptop cannot reach
  PyPI and Pythonista has no pip, so a dependency is a dependency two of the three devices will not have.

## Weight

Every sprite is base64 inside its record, and every data file round-trips through the GitHub contents API on
each push. A 128 px sprite is a few kilobytes, which the sync carries comfortably; a few hundred of them is
still small. This is why the app does not call SpriteLab's `/backgrounds`, `/tileset` or `/animate` — those
return megabytes, and megabytes do not belong in this sync.

## The phone

Put `launcher.py` in Pythonista and run it once; it asks for the repository and the token, then installs the
release into `SpritesAPI/` beside itself. It detects iOS and runs the app inside its own process — Pythonista
has no subprocesses — and presents the page as a web view. Closing the view pushes the data.

For a home-screen tap, a Shortcut with one **Open URL** action:

    pythonista3://launcher.py?action=run
