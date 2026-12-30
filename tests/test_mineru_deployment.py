"""Keep the three-GPU deployment from silently reverting to a single replica."""

import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import tempfile

import pytest

ROOT = Path(__file__).parents[1]


def test_application_profiles_pin_cpu_onnx():
    for relative in (".env.example", "deploy/gpustack/application.env.example"):
        settings = dict(
            line.split("=", 1)
            for line in (ROOT / relative).read_text().splitlines()
            if line and not line.startswith("#") and "=" in line
        )
        assert settings["MINERU_MODEL_SMALL_BACKEND"] == "onnx", relative
        assert settings["MINERU_MODEL_ONNX_DEVICE"] == "cpu", relative
        assert settings["MINERU_INTRA_OP_NUM_THREADS"] == "16", relative
        assert settings["MINERU_INTER_OP_NUM_THREADS"] == "1", relative


@pytest.mark.parametrize(
    "filename",
    [
        "ecosystem.config.json",
        "ecosystem.quatro.json",
        "ecosystem.celery.json",
        "ecosystem.two_stage.celery.json",
        "ecosystem.two_stage.parse4.json",
    ],
)
def test_application_pm2_entries_pin_cpu_onnx(filename):
    apps = json.loads((ROOT / "deploy/pm2" / filename).read_text())["apps"]
    for app in apps:
        assert app["script"] in {".venv/bin/gunicorn", ".venv/bin/celery"}
        settings = app["env"]
        assert settings["MINERU_MODEL_SMALL_BACKEND"] == "onnx", app["name"]
        assert settings["MINERU_MODEL_ONNX_DEVICE"] == "cpu", app["name"]
        assert settings["MINERU_INTRA_OP_NUM_THREADS"] == "16", app["name"]
        assert settings["MINERU_INTER_OP_NUM_THREADS"] == "1", app["name"]


def test_model_image_uses_compatible_cpu_onnx_generation():
    dockerfile = (ROOT / "deploy/mineru-vllm/Dockerfile").read_text()
    assert "ARG VLLM_IMAGE=vllm/vllm-openai:v0.35.0" in dockerfile
    assert "ARG MINERU_VERSION=4.5.7" in dockerfile
    assert "ARG DOCVORTEX_VERSION=0.11.3" in dockerfile
    assert "ARG MINERU_VL_UTILS_VERSION=2.1.2" in dockerfile
    assert "MINERU_MODEL_SMALL_BACKEND=onnx" in dockerfile
    assert "MINERU_MODEL_ONNX_DEVICE=cpu" in dockerfile
    backend = json.loads((ROOT / "deploy/gpustack/mineru-backend.example.json").read_text())
    assert backend["default_version"] == "4.5.7-vllm0.35.0-custom"
    assert backend["version_configs"][backend["default_version"]]["image_name"] == (
        "tiangong/mineru-vlm:4.5.7-dv0.11.3-vllm0.35.0"
    )
    # Registering the new default must retain the version used by existing
    # deployments until their independent model rollout or rollback completes.
    assert backend["version_configs"]["4.1.4-vllm0.28.0-custom"]["image_name"] == (
        "tiangong/mineru-vlm:4.1.4-dv0.6.11-vllm0.28.0"
    )
    assert backend["version_configs"]["4.1.3-vllm0.28.0-custom"]["image_name"] == (
        "tiangong/mineru-vlm:4.1.3-dv0.6.8-vllm0.28.0"
    )
    assert backend["version_configs"]["4.1.2-vllm0.28.0-custom"]["image_name"] == (
        "tiangong/mineru-vlm:4.1.2-dv0.6.8-vllm0.28.0"
    )
    assert backend["version_configs"]["4.0.12-vllm0.28.0-custom"]["image_name"] == (
        "tiangong/mineru-vlm:4.0.12-dv0.5.16-vllm0.28.0"
    )
    assert backend["default_env"]["MINERU_MODEL_SMALL_BACKEND"] == "onnx"
    assert backend["default_env"]["MINERU_MODEL_ONNX_DEVICE"] == "cpu"


@pytest.fixture
def compose_env_file():
    # Snap Docker cannot see pytest's default host /tmp namespace.
    private_output = ROOT / "output"
    private_output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="compose-env-", dir=private_output) as path:
        yield Path(path) / ".env"


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Compose CLI required")
@pytest.mark.parametrize("mode", ["single", "parallel", "parallel4"])
def test_public_env_selects_the_pinned_model_image(mode):
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("MINERU_", "COMPOSE_"))
    }
    files = ["-f", str(ROOT / "deploy/mineru-vllm/compose.mineru.yaml")]
    if mode != "single":
        files += ["-f", str(ROOT / f"deploy/mineru-vllm/compose.mineru.{mode}.yaml")]

    images = []
    for env_file in ("/dev/null", str(ROOT / ".env.example")):
        result = subprocess.run(
            ["docker", "compose", "--env-file", env_file, *files, "config", "--format", "json"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        service = json.loads(result.stdout)["services"]["mineru-vlm"]
        images.append(service["image"])
        assert service["environment"]["MINERU_MODEL_SMALL_BACKEND"] == "onnx"
        assert service["environment"]["MINERU_MODEL_ONNX_DEVICE"] == "cpu"
    assert images[1] == images[0], "Public bootstrap must select the pinned Compose model image"


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Compose CLI required")
def test_parallel_compose_exposes_three_gpus_and_internal_load_balancing():
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("MINERU_", "COMPOSE_"))
    }
    env["MINERU_DOCKER_GPU_ID"] = "0"  # Legacy single-GPU setting must not win.
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-f",
            str(ROOT / "deploy/mineru-vllm/compose.mineru.yaml"),
            "-f",
            str(ROOT / "deploy/mineru-vllm/compose.mineru.parallel.yaml"),
            "config",
            "--format",
            "json",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    services = json.loads(result.stdout)["services"]
    assert set(services) == {"mineru-vlm"}
    service = services["mineru-vlm"]
    devices = service["deploy"]["resources"]["reservations"]["devices"]
    assert len(devices) == 1
    assert devices[0]["device_ids"] == ["0", "1", "2"]
    mapped = {item["source"] for item in service.get("devices", [])}
    assert {"/dev/nvidia-uvm", "/dev/nvidia-uvm-tools"} <= mapped
    command = service["command"]
    assert command[command.index("--data-parallel-size") + 1] == "3"
    assert command[command.index("--tensor-parallel-size") + 1] == "1"
    assert "--data-parallel-rank" not in command
    assert "--data-parallel-hybrid-lb" not in command
    assert "--headless" not in command


def test_pm2_parallel_runs_one_foreground_compose_service():
    apps = json.loads((ROOT / "deploy/pm2/ecosystem.vllm.parallele.config.json").read_text())[
        "apps"
    ]
    assert len(apps) == 1
    app = apps[0]
    assert app["name"] == "mineru-vlm-docker-parallel"
    assert app["script"] == "deploy/mineru-vllm/serve.sh"
    assert app["args"] == "parallel"
    assert app["kill_timeout"] >= 70000
    assert "MINERU_DOCKER_GPU_MEMORY" not in app.get("env", {})


@pytest.mark.parametrize(
    ("mode", "override", "memory", "kv_cache"),
    [
        ("parallel", "compose.mineru.parallel.yaml", "0.10", "3221225472"),
        ("parallel4", "compose.mineru.parallel4.yaml", "0.45", "3221225472"),
    ],
)
@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Compose CLI required")
def test_model_memory_defaults_are_specific_to_topology(mode, override, memory, kv_cache):
    env = {key: value for key, value in os.environ.items() if not key.startswith("MINERU_")}
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-f",
            str(ROOT / "deploy/mineru-vllm/compose.mineru.yaml"),
            "-f",
            str(ROOT / "deploy/mineru-vllm" / override),
            "config",
            "--format",
            "json",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    service = json.loads(result.stdout)["services"]["mineru-vlm"]
    assert service["environment"]["MINERU_DOCKER_GPU_MEMORY"] == memory
    assert service["environment"]["MINERU_DOCKER_KV_CACHE_MEMORY_BYTES"] == kv_cache
    assert "--gpu-memory-utilization" not in service["command"]
    assert "--kv-cache-memory-bytes" not in service["command"]
    assert service["entrypoint"] == ["/bin/bash", "/usr/local/bin/mineru-model-entrypoint"]
    assert any("model-entrypoint.sh" in volume["source"] for volume in service["volumes"])
    pm2 = json.loads(
        (
            ROOT
            / f"deploy/pm2/ecosystem.vllm.{mode if mode == 'parallel4' else 'parallele'}.config.json"
        ).read_text()
    )["apps"][0]
    assert "MINERU_DOCKER_GPU_MEMORY" not in pm2.get("env", {})


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Compose CLI required")
@pytest.mark.parametrize("kv_value", ["4294967296", ""])
@pytest.mark.parametrize(
    ("override", "kv_key", "expected_memory"),
    [
        ("compose.mineru.parallel.yaml", "MINERU_DOCKER_KV_CACHE_MEMORY_BYTES", "0.10"),
        (
            "compose.mineru.parallel4.yaml",
            "MINERU_DOCKER_KV_CACHE_MEMORY_BYTES_MODEL4",
            "0.22",
        ),
    ],
)
def test_parallel_memory_uses_topology_specific_private_overrides(
    compose_env_file, override, kv_key, expected_memory, kv_value
):
    compose_env_file.write_text(
        "MINERU_DOCKER_GPU_MEMORY=0.10\n"
        "MINERU_DOCKER_GPU_MEMORY_MODEL4=0.22\n"
        f"{kv_key}={kv_value}\n"
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("MINERU_")}
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            str(compose_env_file),
            "-f",
            str(ROOT / "deploy/mineru-vllm/compose.mineru.yaml"),
            "-f",
            str(ROOT / "deploy/mineru-vllm" / override),
            "config",
            "--format",
            "json",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    memory = json.loads(result.stdout)["services"]["mineru-vlm"]["environment"]
    assert memory["MINERU_DOCKER_GPU_MEMORY"] == expected_memory
    assert memory["MINERU_DOCKER_KV_CACHE_MEMORY_BYTES"] == kv_value


@pytest.mark.parametrize(
    ("memory", "kv_cache", "expected"),
    [
        ("0.22", "", ["--gpu-memory-utilization", "0.22"]),
        (
            "0.22",
            "3221225472",
            [
                "--gpu-memory-utilization",
                "0.22",
                "--kv-cache-memory-bytes",
                "3221225472",
            ],
        ),
    ],
)
def test_model_entrypoint_passes_memory_options(tmp_path, memory, kv_cache, expected):
    fake = tmp_path / "mineru-kit"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CAPTURE"\n')
    fake.chmod(0o755)
    capture = tmp_path / "args"
    subprocess.run(
        ["bash", str(ROOT / "deploy/mineru-vllm/model-entrypoint.sh"), "--port", "30000"],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "CAPTURE": str(capture),
            "MINERU_DOCKER_GPU_MEMORY": memory,
            "MINERU_DOCKER_KV_CACHE_MEMORY_BYTES": kv_cache,
        },
        check=True,
    )
    args = capture.read_text().splitlines()
    assert args[:4] == ["vlm-server", "--engine", "vllm", "--port"]
    assert args[5:] == expected


def test_model_entrypoint_rejects_invalid_kv_cache_bytes():
    result = subprocess.run(
        ["bash", str(ROOT / "deploy/mineru-vllm/model-entrypoint.sh")],
        env={**os.environ, "MINERU_DOCKER_KV_CACHE_MEMORY_BYTES": "3GiB"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "positive integer" in result.stderr


@pytest.mark.parametrize("image_present", [True, False])
def test_launcher_resolves_repo_and_keeps_compose_attached(tmp_path, image_present):
    # Exercise the launcher without requiring NVIDIA devices on the test host.
    # /dev/null is a real character device; only the hardware paths are replaced.
    repo = tmp_path / "repo"
    launcher = repo / "deploy/mineru-vllm/serve.sh"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(
        (ROOT / "deploy/mineru-vllm/serve.sh")
        .read_text()
        .replace("/dev/nvidia-uvm-tools", "/dev/null")
        .replace("/dev/nvidia-uvm", "/dev/null")
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker = fake_bin / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "image" ]; then '
        'printf "%s\\n" "$3" > "$IMAGE_CAPTURE"; exit "$IMAGE_INSPECT_EXIT"; fi\n'
        'case " $* " in\n'
        '  *" config --images "*) printf "%s\\n" "tiangong/mineru-vlm:test" ;;\n'
        '  *" up "*) printf "%s\\n" "$@" > "$CAPTURE" ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    capture = tmp_path / "args"
    image_capture = tmp_path / "image"
    subprocess.run(
        ["bash", str(launcher), "parallel"],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "CAPTURE": str(capture),
            "IMAGE_CAPTURE": str(image_capture),
            "IMAGE_INSPECT_EXIT": "0" if image_present else "1",
        },
        check=True,
    )
    args = capture.read_text().splitlines()
    assert image_capture.read_text().strip() == "tiangong/mineru-vlm:test"
    assert str(repo / "deploy/mineru-vllm/compose.mineru.parallel.yaml") in args
    assert "mineru-vlm-parallel" in args
    assert "--exit-code-from" in args
    assert "--abort-on-container-exit" in args
    assert "-d" not in args
    if image_present:
        assert "--no-build" in args
        assert args[args.index("--pull") + 1] == "never"
        assert "--build" not in args
    else:
        assert "--build" in args
        assert "--no-build" not in args


def test_launcher_drops_stale_pm2_memory_overrides(tmp_path):
    launcher = tmp_path / "repo/deploy/mineru-vllm/serve.sh"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(
        (ROOT / "deploy/mineru-vllm/serve.sh")
        .read_text()
        .replace("/dev/nvidia-uvm-tools", "/dev/null")
        .replace("/dev/nvidia-uvm", "/dev/null")
    )
    fake = tmp_path / "docker"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "image" ]; then exit 0; fi\n'
        'case " $* " in *" config --images "*) echo "tiangong/mineru-vlm:test"; exit 0;; esac\n'
        'printf "%s\\n" '
        '"${MINERU_DOCKER_GPU_MEMORY-}" '
        '"${MINERU_DOCKER_GPU_MEMORY_MODEL4-}" '
        '"${MINERU_DOCKER_KV_CACHE_MEMORY_BYTES-}" '
        '"${MINERU_DOCKER_KV_CACHE_MEMORY_BYTES_MODEL4-}" > "$CAPTURE"\n'
    )
    fake.chmod(0o755)
    capture = tmp_path / "env"
    subprocess.run(
        ["bash", str(launcher), "parallel4"],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "CAPTURE": str(capture),
            "MINERU_DOCKER_GPU_MEMORY": "0.45",
            "MINERU_DOCKER_GPU_MEMORY_MODEL4": "0.45",
            "MINERU_DOCKER_KV_CACHE_MEMORY_BYTES": "1",
            "MINERU_DOCKER_KV_CACHE_MEMORY_BYTES_MODEL4": "1",
        },
        check=True,
    )
    assert capture.read_text().splitlines() == ["", "", "", ""]


def test_launcher_fails_when_uvm_devices_never_appear(tmp_path):
    launcher = tmp_path / "repo/deploy/mineru-vllm/serve.sh"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(
        (ROOT / "deploy/mineru-vllm/serve.sh")
        .read_text()
        .replace("/dev/nvidia-uvm", str(tmp_path / "missing-device"))
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for name, body in {
        "sleep": '#!/bin/sh\necho waiting >> "$CAPTURE"\n',
        "docker": '#!/bin/sh\necho docker >> "$CAPTURE"\n',
    }.items():
        executable = fake_bin / name
        executable.write_text(body)
        executable.chmod(0o755)
    capture = tmp_path / "calls"
    result = subprocess.run(
        ["bash", str(launcher), "parallel"],
        env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}", "CAPTURE": str(capture)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert "CUDA UVM devices missing" in result.stderr
    assert capture.read_text().splitlines() == ["waiting"] * 59


def test_parse_workers_have_unique_names_and_bounded_concurrency():
    apps = json.loads((ROOT / "deploy/pm2/ecosystem.two_stage.celery.json").read_text())["apps"]
    fourth = json.loads((ROOT / "deploy/pm2/ecosystem.two_stage.parse4.json").read_text())["apps"]
    parsers = [app for app in [*apps, *fourth] if app["name"].startswith("celery-two-stage-parse")]
    assert len(parsers) == 4
    names = set()
    for app in parsers:
        args = shlex.split(app["args"])
        names.add(args[args.index("-n") + 1])
        assert args[args.index("-P") + 1] == "solo"
        assert args[args.index("-c") + 1] == "1"
        assert "-Q" not in args, "Use the app queue so CELERY_SHARED_PARSE_QUEUE is honored"
        assert args[args.index("-A") + 1] == "src.services.shared_parse_app:celery_app"
        assert "--prefetch-multiplier=1" in args
        assert app["kill_timeout"] >= 1900000
        assert app["env"]["MINERU_PROCESSING_WINDOW_SIZE"] == "64"
        assert app["env"]["MINERU_MODEL_VLM_MAX_CONCURRENCY"] == "8"
        assert app["env"]["MINERU_INTRA_OP_NUM_THREADS"] == "16"
        assert app["env"]["MINERU_INTER_OP_NUM_THREADS"] == "1"
    assert len(names) == 4
    api = json.loads((ROOT / "deploy/pm2/ecosystem.config.json").read_text())["apps"][0]
    assert api["env"]["MINERU_PROCESSING_WINDOW_SIZE"] == "64"
    assert api["env"]["MINERU_INTRA_OP_NUM_THREADS"] == "16"
    assert api["env"]["MINERU_INTER_OP_NUM_THREADS"] == "1"


def test_ordinary_worker_does_not_steal_two_stage_merge_tasks():
    ordinary = json.loads((ROOT / "deploy/pm2/ecosystem.celery.json").read_text())["apps"]
    staged = json.loads((ROOT / "deploy/pm2/ecosystem.two_stage.celery.json").read_text())["apps"]

    def queues(apps):
        result = set()
        for app in apps:
            args = shlex.split(app["args"])
            if "-Q" in args:
                result.update(args[args.index("-Q") + 1].split(","))
            else:
                assert args[args.index("-A") + 1] == "src.services.shared_parse_app:celery_app"
                result.add("queue_parse_shared")
        return result

    assert not (queues(ordinary) & queues(staged))


def test_api_stop_window_covers_gunicorn_graceful_timeout(monkeypatch):
    import runpy

    monkeypatch.setenv("API_WORKERS", "4")
    monkeypatch.setenv("API_WORKER_TIMEOUT", "1900")
    monkeypatch.setenv("API_MAX_REQUESTS", "5000")
    config = runpy.run_path(str(ROOT / "deploy/gunicorn.conf.py"))
    api = json.loads((ROOT / "deploy/pm2/ecosystem.config.json").read_text())["apps"][0]
    assert config["worker_class"] == "uvicorn_worker.UvicornWorker"
    assert config["preload_app"] is False
    assert config["workers"] == 4
    assert config["max_requests"] == 5000
    assert api["kill_timeout"] >= config["graceful_timeout"] * 1000


@pytest.mark.skipif(shutil.which("node") is None, reason="Node required for PM2 config")
def test_pm2_config_has_absolute_paths_from_any_directory(tmp_path):
    config = ROOT / "deploy/pm2/ecosystem.config.cjs"
    result = subprocess.run(
        ["node", "-e", "console.log(JSON.stringify(require(process.argv[1])))", str(config)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    apps = json.loads(result.stdout)["apps"]
    assert len({app["name"] for app in apps}) == len(apps)
    for app in apps:
        assert app["cwd"] == str(ROOT)
        assert Path(app["script"]).is_absolute()
        assert Path(app["out_file"]).is_absolute()


@pytest.mark.skipif(shutil.which("node") is None, reason="Node required by PM2 launcher")
@pytest.mark.parametrize("slots,threads", [(2, 4), (6, 12), (12, 16), (0, 4), (13, 4), (4, 17)])
def test_parse_pool_launcher(tmp_path, slots, threads):
    shutil.copytree(ROOT / "deploy/pm2", tmp_path / "deploy/pm2")
    launcher = tmp_path / "deploy/manage.sh"
    shutil.copy(ROOT / "deploy/manage.sh", launcher)
    (tmp_path / ".env").write_text(
        f"MINERU_PARSE_SLOTS={slots}\nMINERU_PARSE_POOL_THREADS={threads}\n"
    )
    pm2 = tmp_path / "pm2"
    pm2.write_text("""#!/bin/bash
if [[ $1 = jlist ]]; then echo '[]'; exit 0; fi
node -e 'console.log(JSON.stringify([require(process.argv[1]).apps,process.argv[2]]))' "$2" "$4"
""")
    pm2.chmod(0o755)
    for group in ("workers4", "app4"):
        call = subprocess.run(
            ["bash", str(launcher), "start", group],
            env={**os.environ, "PATH": f'{tmp_path}:{os.environ["PATH"]}'},
            capture_output=True, text=True,
        )
        if not (1 <= slots <= 12 and 1 <= threads <= 16):
            assert call.returncode and "MINERU_PARSE_SLOTS" in call.stderr
            continue
        call.check_returncode()
        apps, names = json.loads(call.stdout)
        workers = [a for a in apps if a["name"].startswith("celery-two-stage-parse")]
        assert len(workers) == len({a["args"] for a in workers}) == slots
        assert {a["name"] for a in workers} == {
            n for n in names.split(",") if n.startswith("celery-two-stage-parse")
        }
        assert all(a["env"]["MINERU_INTRA_OP_NUM_THREADS"] == str(threads) for a in workers)
        assert all(a["env"]["MINERU_PARSE_SLOTS"] == str(slots) for a in workers)
        assert "mineru-vlm" not in names


@pytest.mark.skipif(shutil.which("node") is None, reason="Node required by PM2 launcher")
@pytest.mark.parametrize("group", ["app", "vision-health"])
def test_manage_starts_shared_vision_monitor(tmp_path, group):
    fake = tmp_path / "pm2"
    fake.write_text("""#!/usr/bin/python3
import json,os,sys
if sys.argv[1]=='jlist': print('[]')
else:
 with open(os.environ['TEST_PM2_CAPTURE'],'w') as f: json.dump(sys.argv[1:],f)
""")
    fake.chmod(0o755)
    capture = tmp_path / "calls.json"
    subprocess.run(
        ["bash", str(ROOT / "deploy/manage.sh"), "start", group],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f'{tmp_path}:{os.environ["PATH"]}',
            "TEST_PM2_CAPTURE": str(capture),
        },
        check=True,
        capture_output=True,
    )
    names = json.loads(capture.read_text())[-1].split(",")
    assert "vision-health-monitor" in names
    assert "mineru-vlm-docker-parallel" not in names
    app = json.loads((ROOT / "deploy/pm2/ecosystem.vision_health.json").read_text())["apps"][0]
    assert app["args"] == "-m src.services.vision_health"
    assert "VLLM_BASE_URLS" not in app.get("env", {})


@pytest.mark.skipif(shutil.which("node") is None, reason="Node required by PM2 launcher")
@pytest.mark.parametrize("state", ["online", "launching", "stopped"])
def test_manage_start_does_not_restart_healthy_api(tmp_path, state):
    fake = tmp_path / "pm2"
    fake.write_text("""#!/usr/bin/python3
import json,os,sys
if sys.argv[1]=='jlist':
 print(json.dumps([{'name':'unstructured-gunicorn','pm2_env':{'status':os.environ['TEST_PM2_STATE']}}]))
else:
 with open(os.environ['TEST_PM2_CAPTURE'],'w') as f: json.dump(sys.argv[1:],f)
""")
    fake.chmod(0o755)
    capture = tmp_path / "calls.json"
    subprocess.run(
        ["bash", str(ROOT / "deploy/manage.sh"), "start", "api"],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f'{tmp_path}:{os.environ["PATH"]}',
            "TEST_PM2_STATE": state,
            "TEST_PM2_CAPTURE": str(capture),
        },
        check=True,
        capture_output=True,
        text=True,
    )
    if state in {"online", "launching"}:
        assert not capture.exists()
    else:
        args = json.loads(capture.read_text())
        assert args == [
            "start",
            str(ROOT / "deploy/pm2/ecosystem.config.cjs"),
            "--only",
            "unstructured-gunicorn",
        ]
