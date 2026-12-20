"""Separate entrypoint. No automatic schema migration or worker registration of unknown nodes."""

import argparse
import json
import os
import logging
import psycopg
from pathlib import Path
import signal
from threading import Event

from .storage import Objects
from .ledger import Ledger


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--config", required=True, type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    node = sub.add_parser("node")
    node.add_argument("name")
    for arg in ["slots", "normal", "urgent"]:
        node.add_argument("--" + arg, type=int, required=True)
    node.add_argument("--drain", action="store_true")
    api = sub.add_parser("api")
    api.add_argument("--port", type=int, default=17770)
    worker = sub.add_parser("worker")
    worker.add_argument("node")
    worker.add_argument("roles", nargs="+", choices=["parse", "vision", "merge"])
    sub.add_parser("reaper")
    gc = sub.add_parser("gc")
    gc.add_argument("--retention", type=int, required=True)
    args = p.parse_args()
    if args.config.stat().st_mode & 0o077:
        p.error("Use a private config file")
    cfg = json.loads(args.config.read_bytes())
    queue = Ledger(**cfg["queue"])
    if args.command == "init":
        queue.init()
        return
    if args.command == "node":
        queue.configure(args.name, args.slots, args.normal, args.urgent, args.drain)
        return
    stop = Event()
    if args.command in ("worker", "reaper"):
        for sig in [signal.SIGINT, signal.SIGTERM]:
            signal.signal(sig, lambda *_: stop.set())
    if args.command == "reaper":
        while not stop.is_set():
            try:
                queue.reap()
            except psycopg.OperationalError:
                logging.warning("Database unavailable")
            stop.wait(2)
        return
    storage = Objects(queue.db, **cfg["storage"])
    if args.command == "gc":
        print("expired", queue.expire(args.retention), "removed", storage.collect())
    elif args.command == "api":
        import uvicorn
        from .api import create_app

        uvicorn.run(
            create_app(queue, storage, cfg["clients"]),
            host="127.0.0.1",
            port=args.port,
            access_log=False,
        )
    else:
        from .worker import Worker

        # One dedicated process per slot. Exit on lease loss even if a native
        # call is blocked. A supervisor must restart the isolated worker.
        Worker(queue, storage, args.node, args.roles, abort=lambda: os._exit(75)).run(stop)


if __name__ == "__main__":
    main()
