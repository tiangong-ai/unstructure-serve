"""Local-only administration of project policies and high-entropy Bearer keys."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time

MODES = ("parse", "images", "two-stage")
FLAGS = ("urgent", "require_key", "require_urgent", "monitor", "resume")


def _read(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Private owner-only file required")
        return json.load(f)


def _policy(p):
    if (
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", p["name"])
        or not isinstance(p["modes"], list)
        or not p["modes"]
        or not set(p["modes"]) <= set(MODES)
        or any(type(p[k]) is not int or p[k] < 1 for k in ("window", "max_bytes"))
        or any(type(p.get(flag, False)) is not bool for flag in FLAGS)
        or "urgent" not in p
        or (p.get("require_urgent") and not p["urgent"])
        or set(p) - {"name", "modes", "window", "max_bytes", *FLAGS}
    ):
        raise ValueError("Invalid project policy")
    return p


def _digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _add(data, name, token, expires):
    key_id = secrets.token_hex(8)
    if key_id in data["keys"] or name not in data["projects"]:
        raise ValueError("Unknown project or duplicate ID")
    data["keys"][key_id] = dict(project=name, digest=_digest(token), expires=expires, revoked=False)
    return key_id


def _import(clients):
    data = {"projects": {}, "keys": {}}
    for token, policy in clients.items():
        if len(token) < 24 or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError("Dedicated API credentials required")
        name = policy["name"]
        if data["projects"].setdefault(name, _policy(policy)) != policy:
            raise ValueError("Conflicting policies for one project")
        _add(data, name, token, None)
    return data


def _load(path):
    data = _read(path)
    if not isinstance(data, dict) or set(data) != {"projects", "keys"}:
        raise ValueError("Invalid access store")
    for name, policy in data["projects"].items():
        if _policy(policy)["name"] != name:
            raise ValueError("Inconsistent project name")
    for key_id, key in data["keys"].items():
        if (
            not re.fullmatch("[a-f0-9]{16}", key_id)
            or set(key) != {"project", "digest", "expires", "revoked"}
            or key["project"] not in data["projects"]
            or not re.fullmatch("[a-f0-9]{64}", key["digest"])
            or type(key["revoked"]) is not bool
            or (
                key["expires"] is not None
                and (type(key["expires"]) is not int or not 0 <= key["expires"] < 253402300800)
            )
        ):
            raise ValueError("Invalid key record")
    return data


def _state(key):
    if key["revoked"]:
        return "revoked"
    return "expired" if key["expires"] is not None and key["expires"] <= time.time() else "active"


def resolver(clients):
    """Keep legacy inline deployments static. Read one complete snapshot per request."""
    if not clients:
        raise ValueError("Dedicated API credentials required")
    if isinstance(clients, str):
        path = Path(clients)
        if not path.is_absolute():
            raise ValueError("Use an absolute access file path")
        _load(path)
    else:
        inline = _import(clients)
        path = None

    def resolve(token):
        data = _load(path) if path else inline
        digest = _digest(token)
        for key in data["keys"].values():
            if hmac.compare_digest(digest, key["digest"]) and _state(key) == "active":
                return data["projects"][key["project"]]
        return None

    return resolve


def _save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        try:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


@contextmanager
def _lock(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
        os.fsync(fd)
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True, type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("init").add_argument("--from-config", type=Path)
    sub.add_parser("list")
    sub.add_parser("revoke").add_argument("key_id")
    for cmd in ("create", "issue", "set"):
        p = sub.add_parser(cmd)
        p.add_argument("project")
        if cmd != "set":
            p.add_argument("--out", type=Path, required=True)
            p.add_argument("--days", type=int, default=90)
        if cmd != "issue":
            p.add_argument("--modes", choices=MODES, nargs="+")
            p.add_argument("--queue", choices=("normal", "both", "urgent"))
            p.add_argument("--window", type=int)
            p.add_argument("--max-mib", type=int)
    args = parser.parse_args(argv)
    path = args.store.absolute()
    try:
        if args.action == "list":
            data = _load(path)
            for key in data["keys"].values():
                del key["digest"]
                key["state"] = _state(key)
                if key["expires"] is not None:
                    key["expires"] = time.strftime(
                        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(key["expires"])
                    )
            print(json.dumps(data, indent=2))
            return
        with _lock(path.parent):
            if args.action == "init":
                if os.path.lexists(path):
                    parser.error("Store already exists")
                clients = _read(args.from_config)["clients"] if args.from_config else {}
                _save(path, _import(clients))
                return
            data = _load(path)
            if args.action == "revoke":
                if args.key_id not in data["keys"]:
                    parser.error("Unknown key ID. Use list to check the correct ID")
                data["keys"][args.key_id]["revoked"] = True
                _save(path, data)
                return
            name = args.project
            if args.action == "create":
                if name in data["projects"]:
                    parser.error("Project exists. Use issue for another key")
                data["projects"][name] = dict(
                    name=name,
                    modes=["parse"],
                    urgent=False,
                    require_key=True,
                    window=1,
                    max_bytes=32 * 1024**2,
                )
            if name not in data["projects"]:
                parser.error("Unknown project. Use create for a new project")
            policy = data["projects"][name]
            if args.action != "issue":
                if args.modes:
                    policy["modes"] = args.modes
                if args.queue:
                    policy.update(
                        urgent=args.queue != "normal", require_urgent=args.queue == "urgent"
                    )
                if args.max_mib is not None:
                    policy["max_bytes"] = args.max_mib * 1024**2
                if args.window is not None:
                    policy["window"] = args.window
                _policy(policy)
            if args.action == "set":
                _save(path, data)
                return
            if not 1 <= args.days <= 3650:
                parser.error("Specify 1 to 3650 days")
            token = secrets.token_urlsafe(36)
            key_id = _add(data, name, token, int(time.time()) + 86400 * args.days)
            with os.fdopen(
                os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
            ) as f:
                f.write(token + "\n")
                f.flush()
                os.fsync(f.fileno())
            _save(path, data)
            print(f"project={name} key_id={key_id}")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.error(f"{type(exc).__name__}: check private files, project, key ID and policy")


if __name__ == "__main__":
    main()
