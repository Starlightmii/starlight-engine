def pytest_configure(config):
    config.addinivalue_line("markers", "gpu: requires CUDA + the ASR model (run in moonlight-v2 venv)")
