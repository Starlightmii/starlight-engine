# Starlight hardware and performance doctor

On ArchSTAR or another machine, run from the checkout:

    python3 scripts/hardware_doctor.py
    python3 scripts/hardware_doctor.py --json
    python3 scripts/hardware_doctor.py --workspace /path/to/model-storage

Optional: compare exact existing workflow reports from the same model, reasoning
mode, voice, hardware, browser/player state, and workload:

    python3 scripts/hardware_doctor.py \
      --workflow-report reports/agent-workflows-baseline-20261212.json \
      --workflow-report reports/agent-workflows-cwd-20261212.json

The tool runs no inference or training and makes no service, model, config, file,
or network changes. It looks at the selected filesystem, Linux kernel counters
and display devices, plus a short NVIDIA driver query if present. It does not
collect speech, account details, hostname, conversation text, prompts or
workflow answers. JSON is versioned (schema 1) and missing measurements are null.
Reports show success rates and latency over successful timed cases only; with
small samples p95 may just be the maximum, not a stable tail estimate.

## Reading the results

- **CPU:** currently visible affinity and cgroup-v2 quota are bounded by the
  tighter setting. This is a scheduling budget, not a model throughput estimate.
- **RAM:** usable headroom is bounded by the smaller of Linux MemAvailable and
  measurable cgroup memory headroom. Unknown/unreadable counters are not
  counted as zero. These are point-in-time readings on this process, not the
  service's effective limits or guaranteed allocations.
- **GPU:** enumerates detected NVIDIA, AMD, Intel and Apple-class display
  hardware. Not all drivers expose VRAM. VRAM figures represent reported
  dedicated pools and do not estimate shared RAM or claim the active LLM uses
  that device. A NVIDIA driver query confirms reachability, not CUDA inference.
- **Disk:** the 8 GiB warning is a conservative stop-and-check threshold, not
  a storage requirement for every model or permission to clear caches. Check
  exact model, training assets and temporary/output storage before downloading.
- **Outside Linux:** basic OS/CPU/filesystem identification still works. An
  Apple-Silicon Metal hint refers to upstream llama.cpp, not Starlight's
  Linux-only desktop, audio, or service orchestration being supported there.
- **Tuning workflow:** keep the current TTS checkpoint. Measure a first
  request after a known idle state separately from repeated warm requests.
  Compare the same test list and success rate before changing context,
  offload or model size. Measure physical talk/listen latency independently
  from these local workflow timings.

Sources: [llama.cpp backend build guide](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md)
and [Linux cgroup v2 reference](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html).

Fixture tests (standard library only):

    python3 -m unittest discover -s tests -p 'test_hardware_doctor.py' -v
