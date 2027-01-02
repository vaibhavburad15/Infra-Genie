"""Infra Genie monitor: checks every deployed project every 30 seconds.

Start it next to the API and the worker:   python monitor.py

It is a separate process because a deployment can keep the worker busy for half
an hour, and monitoring must not stop during that time.
"""
import asyncio
import logging

from monitoring.runner import run_forever

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    print("InfraGenie monitor started. Press Ctrl+C to stop.")
    try:
        asyncio.run(run_forever())
    except KeyboardInterrupt:
        print("InfraGenie monitor stopped.")
