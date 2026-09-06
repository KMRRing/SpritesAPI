# Forge

SpritesAPI's own sprite service: Stable Diffusion with a ControlNet for the pose and an IP-Adapter for the
character, behind the same request shape SpriteLab has, with a cleanup pipeline that turns the model's
picture into a game sprite. Its reason to exist is the thing SpriteLab cannot do — one character, several
stances — and, once a LoRA is trained on your approved sprites, a model that draws your game natively.

    poses.py       eight pose templates — the game's six plus a three-quarter attack front and back — as OpenPose skeletons
    cleanup.py     chroma key, crop, box-filter downscale, median-cut palette, outline — standard library
    pipeline.py    the model: Diffusion (diffusers) and Fake (for everything that is not a GPU)
    server.py      the HTTP service, port 5040
    train_lora.py  a style LoRA from SpritesAPI's training-set zip
    test_forge.py  the poses, the cleanup and the service, against the fake — no GPU needed

## Setting up the GPU box

1. Python 3.10–3.12 from python.org (tick "Add python.exe to PATH"). An NVIDIA driver for a GPU with 8 GB
   or more (SDXL; 6 GB for the sd15 family). A Mac with Apple Silicon works, slowly.
2. Double-click **Install-Forge.bat** (or .command). Several GB, once. It looks for Python 3.12, 3.11 or
   3.10 by itself — PyTorch has no wheels for newer ones, so a machine whose only Python is 3.13 or 3.14
   needs 3.12 installed beside it (python.org, keep the "py launcher" ticked). On a laptop behind a proxy
   that re-signs HTTPS it notices, and tells pip not to verify the package hosts — the same switch
   SpritesAPI's launcher needed. `doctor.py check` says what it found without installing anything;
   `doctor.py install-cpu` is for a machine with no NVIDIA GPU (slow, but the plumbing can be tried).
3. Double-click **Start-Forge.bat**. The first start downloads the models, about 10 GB, once. When it says
   `Forge is at http://127.0.0.1:5040/api/v1`, it is up.
4. In SpritesAPI, **Keys → Forge**: the address, then Test. Then the **Forge** ribbon.

A Hugging Face token saved as `hf_token.txt` beside `server.py` lifts the hub's unauthenticated download
limit — downloads have been seen to halve in speed without one. Optional.

Windows keeps ranges of ports for Hyper-V and WSL and refuses to let anything listen inside them (WinError
10013); 5040 has been seen inside one. Forge tries a spread of ports until one binds, prints the address it
took, and writes it to `forge-address.txt` beside the server. SpritesAPI on the same machine notices the
saved address is dead and tries the same spread, so nothing needs typing; on another machine, copy the
address from the window into Keys → Forge.

If Forge runs on a different machine from SpritesAPI, double-click **Start-Forge-LAN.bat** instead: it
listens for the other machines on your network and prints this machine's addresses; put one of them, with
the port Forge names, under Keys → Forge on the other laptop. There is no password; a network you trust.

`--model sd15` picks the lighter family. `--lora <repo or folder>` swaps the style LoRA; `--lora ""`
runs without one. `--model fake` is the stand-in the tests use.

## Left to itself

Start-Forge asks nothing. The server is up from the first second and loads the model in the background;
if a step fails it waits — a minute, then two, five, ten, then every quarter hour — and tries again, so a
network drop or a rate limit costs time, not the evening. Each optional piece loads on its own: a ControlNet
that will not load means poses are ignored for now, a missing IP-Adapter means references are, a missing
LoRA means the style is — and `/health` (Keys → Forge → Test in SpritesAPI) says which. Once loaded it draws
one small sprite unprompted, so the log carries proof the whole path works, or the exact error, by the time
anyone looks. Everything is written to `forge.log` beside the server as well as to the window. Between attempts the
loader re-reads its own code from disk, so when a load keeps failing on a line of code, the fix is a file
copied over the old one — the next attempt uses it, with nothing restarted. A generation
that runs out of memory is retried at a smaller canvas before it is given up.

## Jobs

A picture can take minutes, and on a card that is paging, an hour. SpritesAPI never waits on the line for
that: it sends `"wait": false`, gets a job number back at once, and polls `/api/v1/jobs/<id>` every two
seconds — step, total steps, an estimate of the time left, and the result when done. The progress list in
the app shows *drawing 12/24 · 48s left*. One job runs at a time; a GPU is one card.

## Drawn together

`/sheet` takes two to four poses and draws them in one image — two side by side, three or four in a grid —
each in its own cell with its own skeleton, then splits and cleans them. The model invents the character
once, so what the figures share, they share: the back does not contradict the front, the attack matches
the idle. This is how SpritesAPI draws a Forge unit: up to four states on one sheet; a larger unit is split by
facing — the front-facing states on one sheet, the back-facing ones on another drawn against the front
sheet's first state — so an attack is always on the same sheet as its idle, and the back agrees with the
front through the reference. Three on a sheet go in a row on a wide canvas, four in a grid.

The two three-quarter attacks (`front_attack_diag`, `back_attack_diag`) are turned toward the viewer's
right; the game mirrors them for the left. Its loader reads six fixed sheet names today, so those two need
adding on the game's side before they show on the board. Rerolling a sheet redraws all of
its states together, so they stay consistent with each other. A figure that reached its cell's edge is
flagged (`touched_edge`), since it may have been clipped; the skeletons sit inside their cells with a
margin to make that rare.

## A 10 GB card on Windows

The base SDXL VAE overflows in half precision, so diffusers upcasts it to full precision on every decode
and leaves it there; with the ControlNet and the IP-Adapter's image encoder also aboard, a 10 GB card is
full after one picture. On Windows that does not raise an error: the NVIDIA driver pages the model into
system RAM and carries on at a thirtieth of the speed — 4 s a step becomes 120. Forge now uses the fp16-fix
VAE (one more small download, once), turns attention slicing on for cards under 14 GB, releases memory
after every run, and watches the step clock: a step that takes many times what the card can do is treated
like running out of memory, and the canvas is shrunk and the run retried. Turning the driver's *CUDA —
Sysmem Fallback Policy* to *Prefer No Sysmem Fallback* in the NVIDIA control panel makes the failure an
honest error instead; optional.

## How a sprite is made

The description becomes a prompt asking for pixel art isolated on flat magenta — the colour sprite sheets
use for transparency. The model rarely paints exactly what it is asked, so the cleanup keys on whatever
colour the picture's border actually shows: a flood from the edges over everything near that colour, a
tighter pass for pockets the figure encloses, then the tinted rim taken off the figure's edge. (The first
real self-test asked for bright green, got a muted grey-green, and a fixed key missed it entirely.)
`cleanup.py` and `poses.py` are re-read whenever they change on disk, so tuning takes effect on the next
request with nothing restarted. The pose template for the
state is drawn as a skeleton and given to the ControlNet, so the figure takes that pose. When a reference
sprite is sent — the unit's first state, or any sprite you pick — it goes to the IP-Adapter, and the model
draws *that* character. The picture comes back at 1024 (sdxl) or 512 (sd15); the cleanup keys out the
green, crops to the figure, averages it down to the requested height on a pixel grid, snaps every pixel to
the palette size, draws a one-pixel outline, and answers with PNG bytes and the seed. The same seed with the
same inputs draws the same sprite, so a good seed is worth keeping.

## Training the style

Under View, **Training set** writes a zip of the sprites you choose with their captions. Then, on the box:

    .venv\Scripts\python.exe train_lora.py --data <that zip> --out lora\omen --steps 800

and start Forge with `--lora lora\omen`. Fifty to a hundred sprites is enough to teach a style. The trainer
was written from the diffusers examples and has not been run here; it is short on purpose, so the first
failure on the box is one line to fix.

## What is tested, and what is not

Everything except the model: the poses render as OpenPose expects; the cleanup makes a small, outlined,
palette-snapped sprite out of a green picture; the service answers exactly as SpritesAPI expects, keeps
the same seed reproducible, and carries a reference's character across poses — all against `Fake`, which
paints a figure over the skeleton. `Diffusion` and `train_lora.py` run only where there is a GPU.
