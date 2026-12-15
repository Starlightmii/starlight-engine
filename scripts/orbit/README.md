# Starlight Orbit 2.9 · cloud-built installer preview

Orbit is a self-contained Linux terminal demo for the Starlight Engine setup experience. It makes **no network requests, installs no packages, writes no setup files, and starts no services**. The only real checks are read-only observations of Python, available storage, and commands found on PATH. Success and failure states for the simulated installer are deliberately labeled. Neither a detected executable nor a successful demo is a certification that a real installer can run.

## Start here

Unzip this folder and run the launcher (Python 3.9+; no pip packages needed):

```sh
bash orbit-demo.sh --explore --sound
```

The Explore Orbit menu is also available with **E** from the dashboard or Guided Setup. Use the arrow keys to browse, **Enter** to open an item, and **Esc** to go back. Recovery drills open their plan before any simulation runs. Sound stays off unless you enable it.

Or run the standalone Python file directly:

```sh
python3 starlight-orbit-demo.py --profile studio --scenario offline --sound
```

In guided setup, use Tab or Up/Down to select a row, Left/Right to change it, and Enter to review the plan and launch. In the offline or checksum scenario, press **R** after the preview halts. Offline retry keeps already staged chunks. Checksum retry discards the corrupted sample and transfers it again. Orbit computes a real SHA-256 over 24 KiB of generated sample bytes held only in memory. It never verifies a real release. Optional sound cues are synthesized in memory for start, stage changes, failures, retries, success, and cancellation. Add `--sound` or press **B** to hear them using your installed audio player, with a terminal-bell fallback. A terminal mute setting can suppress the fallback. For the full ring view, use a terminal at least 68 columns wide and 21 lines tall. At smaller sizes Orbit uses a compact view, down to 48 × 15.

| Key | Action |
|---|---|
| E | Explore setup, recovery drills, model reuse, and Sound Lab |
| Enter | Start or replay; confirm in guided setup |
| G | Open guided setup before a run |
| P / S | Switch profile / switch scenario before launching |
| C | Check the unconfirmed result in the lost-ack drill |
| R | Retry the simulated step that failed |
| Space / F | Pause/resume / switch between 1× and 3× |
| I / L | Local capability checks / flight recorder |
| Up / Down | Scroll in an open panel |
| V | Review sample destination paths and components, or open the result receipt |
| X | Review and confirm a simulated rollback of an active run |
| M / B | Toggle motion / mute or unmute |
| T / A | Switch sound tone / audition the current theme (when unmuted) |
| Y | Rehearse using a verified existing sample or choose UI-only |
| U | Open Sound Lab and audition individual cues |
| [ / ] | Reduce or increase sound volume |
| ? / Esc / Q | Help / close a panel / quit |

For unattended use: `bash orbit-demo.sh --plain` or `bash orbit-demo.sh --json`. The JSON describes the **preview plan**, not completion results. To exercise all four sample scenarios and get machine-readable pass/fail results with a corresponding exit code, run `bash orbit-demo.sh --verify-demo --profile studio`. Use `--reduced-motion`, `--ascii`, or `--no-color` as needed. `NO_COLOR` is honored. Non-interactive pipes default to plain output.

## Development and design references

Run `PYTHONDONTWRITEBYTECODE=1 python3 test_orbit.py` on Linux. The tests use both the state machine and real pseudo-terminals, including resize, recovery, plan review, cancellation, and receipt view. The optional audio test decodes and plays the cue into SDL’s dummy sink; it does not check physical speakers.

- [Command Line Interface Guidelines](https://clig.dev/): keep output usable in a pipe, respect NO_COLOR, and expose useful failure information.
- [Python curses documentation](https://docs.python.org/3/library/curses.html): restore terminal settings through the wrapper and handle terminal resize events.
- [FFplay documentation](https://www.ffmpeg.org/ffplay.html) and [Python anonymous RAM files](https://docs.python.org/3/library/os.html#os.memfd_create): optional windowless playback without leaving audio files behind.
- [uv installer documentation](https://docs.astral.sh/uv/getting-started/installation/): let users inspect installer scripts. For a future live release, keep this preview separate and provide a pinned, inspectable download; this demo does not publish or bootstrap a real installer.


## Timeline and shareable receipts

The live stage timeline labels active, paused, blocked, recovering, and completed sample stages.
It switches to a six-step strip in narrow terminals. The footer names the next keys available
for the current state. No status relies on color alone.

- `bash orbit-demo.sh --guided --receipt`: after pressing **Q**, print one JSON result after
  the terminal returns to normal. It describes the latest simulated run, including cancellation
  or an early exit, and includes no host paths, environment variables, or device data.
- `bash orbit-demo.sh --verify-demo`: exercise all four scenarios without a TTY and print
  JSON. The offline and checksum rows report how many sample bytes were resumed versus
  discarded. The elapsed field measures simulated time, not install or wall-clock performance.


## Sound design

With `--sound`, **Orbit** plays layered synth chords and short, distinct motifs for launch,
transfer, verification, a fault, retry, completion, and cancellation. **Soft** keeps the same
signals but uses gentler attacks and fewer upper harmonics. No voice, network, sound samples,
or extra Python packages are needed.

```sh
bash orbit-demo.sh --guided --sound --sound-theme soft --volume 35
bash orbit-demo.sh --audio-preview --sound-theme orbit > orbit-cues.wav
```

**Sound Lab:** Press **U** from the main dashboard. Use arrow keys to choose one of seven cues, **T** to compare themes, **[ / ]** for volume, and **Enter** to audition when unmuted. **B** mutes or enables audio; **Esc** returns to the dashboard. The waveform is calculated from the generated cue, including the chosen volume; it does not measure physical playback. The simulation waits when the Sound Lab is open. No sound plays on entry.

Playback uses an installed Linux player when available; a terminal bell is the fallback.
Sound is opt-in, volume zero is silent, and mute stops the currently playing cue.
On the cloud, the player path is verified using a dummy audio sink, not a physical speaker.


## Compact and reduced-motion rendering

Narrow terminals at least 18 lines tall display a three-row orb below the six-stage strip.
At 15–17 lines the strip remains available without the orb. The preview renders active
stages more frequently than idle stages. In idle, the orb settles after a short animation;
in pause, reduced-motion idle, and panels, it waits for input rather than continually
redrawing. Motion can be toggled with **M**. Audio remains independent and opt-in.

## Existing-model rehearsal

Press **Y** from Guided Setup, the review screen or a completed run. Select a known-good
or deliberately corrupted in-memory fixture and press Enter to check its SHA-256.
A match can proceed to a plan that skips transfer; a mismatch cannot continue as a model run.
Choose **UI ONLY / NO MODEL** to skip both model transfer and verification. Press Enter on
the plan to rehearse it. The run and receipt identify skipped stages. This is independent of
the offline and checksum transfer drills. It never searches a real models folder, and
the 24 KiB test fixture says nothing about model size or runtime VRAM.

## Lost confirmation drill

Run `bash orbit-demo.sh --scenario lost-ack --sound` and press Enter. The fake setup
records a single apply in memory, then simulates a lost acknowledgement. It stops
at **Result not confirmed**. Press **V** to inspect the selected plan, or **C** from
the dashboard to confirm the original operation by reading the simulation fixture.
There is no second apply and no automatic success sound while waiting.
