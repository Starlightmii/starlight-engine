# Native PipeWire acoustic echo cancellation (experimental)

The Python fallback historically had no real playback reference and therefore
passed the microphone through. A process-owned C sidecar now loads the installed
PipeWire WebRTC echo-cancel module. It makes an explicit per-session virtual
source and sink, pins capture/playback to their chosen physical devices, and
exits with its parent. No global PipeWire config or defaults are modified.

Build once with engines/audio/build_native_aec.sh (requires the installed
PipeWire development headers, pkg-config, and C compiler). The helper is stored
in ~/.cache/starlight/native-aec/sidecar. Both the voice and GSV-Lite TTS services
must explicitly set STARLIGHT_EXPERIMENTAL_NATIVE_AEC=1 and restart while idle.
This feature is disabled by default. The cleaned capture route is advertised
only after its graph and SoundCard recorder have opened. A private runtime
manifest binds the route to live owner/sidecar process identities. Only managed
paplay output is sent through the virtual sink. Old/no manifest preserves
the existing playback path. The source/sink disappear when the sidecar exits.

The old Python filter is bypassed only for an active native capture route.
The existing VAD and conservative barge-in echo guard remain unchanged.
Native AEC is a startup-level routing choice; the existing Python AEC toggle
does not tear down the graph, and device changes need a clean restart.
Backchannels/legacy direct sounddevice output and other applications are
outside the dedicated playback-reference path. A physical device disconnect
requires the existing capture recovery/restart path. Do not enable by default
until both services and actual acoustic mic/speaker behavior are validated.

Live isolated graph probe: native module created its four streams and linked
the explicit virtual master source and sink; system defaults remained unchanged.
No physical acoustic attenuation or full-duplex latency claim is made.
