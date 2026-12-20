"""Run the loopback ingress or its single local Redis dispatcher."""

import argparse
import json
import os
from pathlib import Path
import signal
from threading import Event

from .dispatch import Dispatcher, Nodes
from .queue import Queue


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, required=True)
    sub = p.add_subparsers(dest="command", required=True)
    api = sub.add_parser("api")
    api.add_argument("--port", type=int, default=27750)
    sub.add_parser("dispatch")
    args = p.parse_args()
    os.umask(0o077)
    if args.config.stat().st_mode & 0o077:
        p.error("Private config required")
    config = json.loads(args.config.read_bytes())
    queue = Queue(config)
    nodes = Nodes(config)
    try:
        if args.command == "api":
            import uvicorn
            from .api import create_app

            uvicorn.run(
                create_app(queue, nodes, config["clients"]),
                host="127.0.0.1",
                port=args.port,
                access_log=False,
            )
        else:
            stop = Event()
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, lambda *_: stop.set())
            Dispatcher(queue, nodes).run(stop)
    finally:
        nodes.close()
        queue.db.close()


if __name__ == "__main__":
    main()
