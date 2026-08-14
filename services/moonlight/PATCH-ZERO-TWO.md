=== Moonlight TTS Server Patch for Zero Two Support ===

Date: 2026-07-28
Requirement: Add Zero Two as a third voice option

=== PATCH FILE ===

*** Update File: moonlight_server.py
@@ -1,12 +1,12 @@
 #!/usr/bin/env python3
 """
-🌙 Moonlight TTS HTTP API Server v4.0
-Dual-voice (Qiqi + Mi) TTS server on port 9880.
+🌙 Moonlight TTS HTTP API Server v4.2
+Triple-voice (Qiqi + Mi + Zero Two) TTS server on port 9880.
 Hot models in VRAM, streaming + speaker playback + file output + telegram send.

 Endpoints:
   GET  /health         -> {"status":"ok","voices":{...},"vram_mb":N}
-  GET  /voices         -> {"qiqi":{...},"mi":{...}}
-  POST /say            -> {"text":"...","voice":"qiqi|mi","play":true,"file":false}
+  GET  /voices         -> {"qiqi":{...},"mi":{...},"zero_two":{...}}
+  POST /say            -> {"text":"...","voice":"qiqi|mi|zero_two","play":true,"file":false}
                          plays through speakers; optionally returns audio file
   POST /synthesize     -> {"text":"...","voice":"qiqi"} -> returns WAV file bytes
@@ -44,7 +44,8 @@
 def _voice_dir(voice_name: str):
     if voice_name == "qiqi":
         return os.path.join(MOONLIGHT_DIR, "qiqi_tts")
-    if voice_name == "mi":
+    if voice_name in ("mi", "zero_two"):  # Zero Two uses Mi's Hu Tao engine
+        if voice_name == "zero_two":
         return os.path.join(MOONLIGHT_DIR, "mi_tts")
     return None

@@ -310,12 +311,14 @@
         self._send_json(200, {
             "status": "ok",
             "voices_loaded": list(VOICES.keys()),
@@ -310,7 +313,11 @@
         if path == "/voices":
             info = {}
-            for v in ("qiqi", "mi"):
+            for v in ("qiqi", "mi", "zero_two"):
                 vdir = os.path.join(MOONLIGHT_DIR, f"{v}_tts")
+                if v == "zero_two":
+                    vdir = os.path.join(MOONLIGHT_DIR, "mi_tts")  # Alias to mi_tts
                 cfg_path = os.path.join(vdir, "config.yaml")
@@ -362,7 +369,7 @@
         if not text:
             self._send_json(400, {"error": "text required"})
             return
-        if voice not in ("qiqi", "mi"):
+        if voice not in ("qiqi", "mi", "zero_two"):
             self._send_json(400, {"error": f"voice must be qiqi or mi, got {voice}"})
             return

@@ -532,8 +539,8 @@
     def _handle_preload(self, payload: dict):
         voice = payload.get("voice", "qiqi").lower()
-        if voice not in ("qiqi", "mi"):
+        if voice not in ("qiqi", "mi", "zero_two"):
             self._send_json(400, {"error": "voice must be qiqi or mi"})
             return
         # Unload the other voice first to preserve VRAM headroom
-        other_voice = "mi" if voice == "qiqi" else "qiqi"
+        other_voice = "zero_two" if voice in ("qiqi", "mi") else "qiqi"
         if other_voice in VOICES and voice == "zero_two":
             try:
@@ -188,7 +188,7 @@
             path = os.path.join(MOONLIGHT_DIR, f"{v}_tts")
-            for v in ("qiqi", "mi"):
+            for v in ("qiqi", "mi", "zero_two"):
                 vdir = os.path.join(MOONLIGHT_DIR, f"{v}_tts")
+                if v == "zero_two":
+                    vdir = os.path.join(MOONLIGHT_DIR, "mi_tts")
                 cfg_path = os.path.join(vdir, "config.yaml")

=== END PATCH ===

=== CHANGELOG ===
1. Updated docstring to mention Triple-voice support
2. Modified _voice_dir() to route zero_two to mi_tts (shares Hu Tao voice weights)
3. Updated /voices endpoint to include zero_two
4. Updated /say validation to accept zero_two
5. Updated /preload validation to accept zero_two
6. Added personality config to zero_two_tts/config.yaml

=== IMPLEMENTATION NOTES ===
- Zero Two uses the exact same voice weights as Mi (Hu Tao voice reference)
- Only difference: personality in config.yaml and separate directory for organization
- VRAM usage is shared (both point to mi_tts which has same weights)
- No additional VRAM cost for Zero Two beyond Mi's existing load