// starlight_vad_gate.cpp — Zero-Python C++20 streaming VAD gate using libdusky_vad.so (Silero v6.2)
// Reads 16 kHz mono int16 PCM from stdin (e.g., pw-record --rate 16000 --channels 1 --format s16 -)
// Emits JSONL events on speech start / end to stdout.
//
// Build: g++ -O3 -std=c++20 -Wall -Wextra starlight_vad_gate.cpp -ldl -o starlight-vad-gate

#include <dlfcn.h>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <string>

using vad_create_fn  = void *(*)(const char *, int);
using vad_reset_fn   = void (*)(void *);
using vad_step_fn    = float (*)(void *, const int16_t *, int);
using vad_destroy_fn = void (*)(void *);

int main(int argc, char **argv) {
    const char *home = std::getenv("HOME");
    std::string h = home ? home : ".";
    std::string so_path = h + "/.local/share/dusky_model/lib/libdusky_vad.so";
    std::string model_path = h + "/.local/share/dusky_model/models/silero_vad.onnx";
    float threshold = 0.55f;
    int min_speech_ms = 256;
    int min_silence_ms = 600;

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--so" && i + 1 < argc) so_path = argv[++i];
        else if (a == "--model" && i + 1 < argc) model_path = argv[++i];
        else if (a == "--threshold" && i + 1 < argc) threshold = std::strtof(argv[++i], nullptr);
        else if (a == "--min-speech-ms" && i + 1 < argc) min_speech_ms = std::atoi(argv[++i]);
        else if (a == "--min-silence-ms" && i + 1 < argc) min_silence_ms = std::atoi(argv[++i]);
    }

    void *lib = dlopen(so_path.c_str(), RTLD_NOW);
    if (!lib) {
        std::cerr << "dlopen failed: " << dlerror() << "\n";
        return 1;
    }
    auto vad_create  = reinterpret_cast<vad_create_fn>(dlsym(lib, "vad_create"));
    auto vad_step    = reinterpret_cast<vad_step_fn>(dlsym(lib, "vad_step"));
    auto vad_destroy = reinterpret_cast<vad_destroy_fn>(dlsym(lib, "vad_destroy"));
    if (!vad_create || !vad_step || !vad_destroy) {
        std::cerr << "dlsym failed\n";
        return 1;
    }

    void *vad = vad_create(model_path.c_str(), 1);
    if (!vad) {
        std::cerr << "vad_create failed for " << model_path << "\n";
        return 1;
    }

    constexpr int FRAME = 512; // 32 ms @ 16 kHz
    constexpr int FRAME_MS = 32;
    int16_t buf[FRAME];
    bool in_speech = false;
    int speech_ms = 0;
    int silence_ms = 0;
    uint64_t frame_idx = 0;

    while (fread(buf, sizeof(int16_t), FRAME, stdin) == FRAME) {
        float p = vad_step(vad, buf, FRAME);
        double t_s = (frame_idx * FRAME_MS) / 1000.0;
        if (p >= threshold) {
            speech_ms += FRAME_MS;
            silence_ms = 0;
            if (!in_speech && speech_ms >= min_speech_ms) {
                in_speech = true;
                std::printf("{\"event\":\"speech_start\",\"t\":%.3f,\"prob\":%.4f}\n", t_s, p);
                std::fflush(stdout);
            }
        } else {
            silence_ms += FRAME_MS;
            speech_ms = 0;
            if (in_speech && silence_ms >= min_silence_ms) {
                in_speech = false;
                std::printf("{\"event\":\"speech_end\",\"t\":%.3f,\"prob\":%.4f}\n", t_s, p);
                std::fflush(stdout);
            }
        }
        ++frame_idx;
    }

    vad_destroy(vad);
    dlclose(lib);
    return 0;
}
