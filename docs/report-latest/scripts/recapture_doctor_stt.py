"""Re-capture doctor (with a real run) and stt panels, with page-state logging."""
import asyncio
import os
import sys

sys.path.insert(0, "/home/starlight/Projects/starlight")

from engines.voice.tui4.app import StarlightApp  # noqa: E402

OUT = "/home/starlight/Projects/starlight/docs/report-latest/screenshots"
PAGES = ["dash", "chat", "workers", "miclab", "settings", "doctor", "memory", "stt"]


def visible_pages(app) -> list:
    out = []
    for name in PAGES:
        try:
            w = app.query_one(f"#page-{name}")
            if w.display:
                out.append(name)
        except Exception:
            pass
    return out


async def main() -> None:
    app = StarlightApp(no_login=True)
    async with app.run_test(size=(120, 40)) as pilot:
        await asyncio.sleep(4.0)
        await pilot.pause()

        # doctor: show, trigger a run, give it time
        await pilot.press("f6")
        await asyncio.sleep(1.2)
        print("after f6:", visible_pages(app))
        await pilot.press("r")
        await asyncio.sleep(5.0)
        await pilot.pause()
        with open(os.path.join(OUT, "06-doctor.svg"), "w") as f:
            f.write(app.export_screenshot())
        print("doctor captured")

        # stt: plain f8, then fall back to "8"
        await pilot.press("f8")
        await asyncio.sleep(1.5)
        await pilot.pause()
        vis = visible_pages(app)
        print("after f8:", vis)
        if "stt" not in vis:
            await pilot.press("8")
            await asyncio.sleep(1.5)
            await pilot.pause()
            vis = visible_pages(app)
            print("after 8:", vis)
        with open(os.path.join(OUT, "08-stt.svg"), "w") as f:
            f.write(app.export_screenshot())
        print("stt captured")


if __name__ == "__main__":
    asyncio.run(main())
