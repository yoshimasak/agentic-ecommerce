import asyncio


async def fetch_schedule(day: str) -> list[str]:
    await asyncio.sleep(0)
    return [day + " 09:00", day + " 10:30"]


async def gather_day(day: str) -> int:
    slots = await fetch_schedule(day)
    return len(slots)


def run_day(day: str) -> int:
    return asyncio.run(gather_day(day))
