# engines/llm/client.py
"""Cloud LLM client for OmniRouter."""
import asyncio
import logging

log = logging.getLogger("starlight.llm")


class CloudLLM:
    def __init__(self, config, bus):
        self.url = config.get("llm", {}).get("url", "@url:`http://localhost:20128/v1`")
        self.model = config.get("llm", {}).get("model", "alive")
        self.bus = bus

    async def generate(self, messages: list) -> str:
        """Call OmniRouter, get response."""
        import httpx
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{self.url}/chat/completions",
                json={"model": self.model, "messages": messages, "stream": False},
            )
            data = resp.json()
            return data["choices"][0]["message"]["content"]