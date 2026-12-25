import shutil
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
HEALTH_MARKER = '{"service": "Zebra Print", "ready": true}'


def _write_command(path: Path, contents: str) -> None:
    path.write_text(f"#!/bin/bash\n{contents}\n", encoding="utf-8")
    path.chmod(0o755)


def _commands(tmp_path: Path, *, include_docker: bool = False) -> tuple[dict[str, str], Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "bash").symlink_to("/usr/bin/bash")
    (bin_dir / "dirname").symlink_to("/usr/bin/dirname")
    trace = tmp_path / "commands.log"
    _write_command(
        bin_dir / "curl",
        'printf "curl" >> "$COMMAND_TRACE"\n'
        'printf " <%q>" "$@" >> "$COMMAND_TRACE"\n'
        'printf "\\n" >> "$COMMAND_TRACE"\n'
        'printf "%s" "$HEALTH_BODY"\n'
        'printf "\\n__HTTP_STATUS__%s" "$HEALTH_STATUS"\n'
        'exit "${CURL_EXIT:-0}"',
    )
    _write_command(bin_dir / "zenity", 'printf "zenity %s\\n" "$*" >> "$COMMAND_TRACE"')
    _write_command(bin_dir / "chromium", 'printf "chromium %s\\n" "$*" >> "$COMMAND_TRACE"')
    _write_command(bin_dir / "sleep", "exit 0")
    if include_docker:
        _write_command(bin_dir / "docker", 'printf "docker %s\\n" "$*" >> "$COMMAND_TRACE"')

    data_home = tmp_path / "data with spaces"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "XDG_DATA_HOME": str(data_home),
        "COMMAND_TRACE": str(trace),
        "HEALTH_BODY": HEALTH_MARKER,
        "HEALTH_STATUS": "200",
    }
    return env, trace


def _run(script: Path, env: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(script), *arguments],
        cwd=REPO_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )


def test_health_check_requires_exact_marker_status_and_direct_curl(tmp_path):
    env, trace = _commands(tmp_path)
    health_check = SCRIPTS / "zebra-print-health-check"

    valid = _run(health_check, env)
    assert valid.returncode == 0
    curl_call = trace.read_text(encoding="utf-8").splitlines()[0]
    assert curl_call.startswith("curl <-q> <--noproxy>")
    assert "<--max-time> <10> <--max-filesize> <128>" in curl_call

    env["HEALTH_BODY"] = '{"service": "Another service", "ready": true}'
    assert _run(health_check, env).returncode != 0

    env["HEALTH_BODY"] = HEALTH_MARKER
    env["HEALTH_STATUS"] = "302"
    assert _run(health_check, env).returncode != 0

    env["HEALTH_STATUS"] = "200"
    env["HEALTH_BODY"] = f"{HEALTH_MARKER}\n"
    assert _run(health_check, env).returncode != 0

    env["HEALTH_BODY"] = HEALTH_MARKER
    env["CURL_EXIT"] = "7"
    assert _run(health_check, env).returncode != 0


def test_default_install_runs_compose_and_installs_after_health_check(tmp_path):
    env, trace = _commands(tmp_path, include_docker=True)
    installer = SCRIPTS / "install-desktop.sh"

    installed = _run(installer, env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    calls = trace.read_text(encoding="utf-8")
    assert "docker compose version" in calls
    assert "docker compose up --build -d" in calls
    assert (Path(env["XDG_DATA_HOME"]) / "applications/zebra-print.desktop").is_file()
    assert "curl <-q> <--noproxy>" in calls


def test_launcher_only_does_not_require_compose_and_rejects_foreign_service(tmp_path):
    env, trace = _commands(tmp_path)
    installer = SCRIPTS / "install-desktop.sh"
    launcher = SCRIPTS / "zebra-print-launcher"
    data_home = Path(env["XDG_DATA_HOME"])

    installed = _run(installer, env, "--launcher-only")
    assert installed.returncode == 0, installed.stderr
    desktop_file = data_home / "applications/zebra-print.desktop"
    assert desktop_file.is_file()
    assert "docker " not in trace.read_text(encoding="utf-8")

    env["HEALTH_BODY"] = '{"service": "Another service", "ready": true}'
    result = _run(launcher, env)
    assert result.returncode != 0
    calls = trace.read_text(encoding="utf-8")
    assert "zenity " in calls
    assert "chromium " not in calls


def test_launcher_stops_on_unavailable_service_or_missing_browser(tmp_path):
    env, trace = _commands(tmp_path)
    launcher = SCRIPTS / "zebra-print-launcher"
    browser = Path(env["PATH"].split(":", 1)[0]) / "chromium"

    env["CURL_EXIT"] = "7"
    stopped = _run(launcher, env)
    assert stopped.returncode != 0
    assert "zenity " in trace.read_text(encoding="utf-8")
    assert "chromium " not in trace.read_text(encoding="utf-8")

    env.pop("CURL_EXIT")
    browser.unlink()
    env["PATH"] = str(browser.parent)
    missing_browser = _run(launcher, env)
    assert missing_browser.returncode != 0
    assert "Не знайдено Chromium" in trace.read_text(encoding="utf-8")


def test_installer_preserves_unmanaged_files_and_removes_only_managed_files(tmp_path):
    env, trace = _commands(tmp_path)
    installer = SCRIPTS / "install-desktop.sh"
    data_home = Path(env["XDG_DATA_HOME"])
    desktop_file = data_home / "applications/zebra-print.desktop"
    desktop_file.parent.mkdir(parents=True)
    custom_entry = "[Desktop Entry]\nName=Personal shortcut\nType=Application\nExec=/bin/true\n"
    desktop_file.write_text(custom_entry, encoding="utf-8")

    removal = _run(installer, env, "--remove")
    assert removal.returncode == 0
    assert desktop_file.read_text(encoding="utf-8") == custom_entry

    conflict = _run(installer, env, "--launcher-only")
    assert conflict.returncode != 0
    assert desktop_file.read_text(encoding="utf-8") == custom_entry

    desktop_file.unlink()
    installed = _run(installer, env, "--launcher-only")
    assert installed.returncode == 0, installed.stderr
    marker = data_home / "zebra-print/.managed-install"
    assert marker.is_file()
    assert marker.read_text(encoding="utf-8").splitlines()[0] == "zebra-print-managed-v2"
    profile = data_home / "zebra-print/printer.json"
    profile.write_text("{}", encoding="utf-8")

    updated = _run(installer, env, "--launcher-only")
    assert updated.returncode == 0, updated.stderr
    removed = _run(installer, env, "--remove")
    assert removed.returncode == 0, removed.stderr
    assert not desktop_file.exists()
    assert profile.read_text(encoding="utf-8") == "{}"


def test_installer_preserves_managed_file_changed_by_user(tmp_path):
    env, _ = _commands(tmp_path)
    installer = SCRIPTS / "install-desktop.sh"
    data_home = Path(env["XDG_DATA_HOME"])

    installed = _run(installer, env, "--launcher-only")
    assert installed.returncode == 0, installed.stderr

    desktop_file = data_home / "applications/zebra-print.desktop"
    user_entry = "[Desktop Entry]\nName=My Zebra shortcut\nType=Application\nExec=/bin/true\n"
    desktop_file.write_text(user_entry, encoding="utf-8")

    update = _run(installer, env, "--launcher-only")
    assert update.returncode != 0
    assert desktop_file.read_text(encoding="utf-8") == user_entry

    removal = _run(installer, env, "--remove")
    assert removal.returncode == 0, removal.stderr
    assert desktop_file.read_text(encoding="utf-8") == user_entry
    assert not (data_home / "zebra-print/zebra-print-launcher").exists()
    assert not (data_home / "zebra-print/.managed-install").exists()


def test_failed_first_install_leaves_no_marker_that_can_claim_later_file(tmp_path):
    env, _ = _commands(tmp_path)
    bin_dir = Path(env["PATH"].split(":", 1)[0])
    _write_command(bin_dir / "desktop-file-validate", "exit 1")
    installer = SCRIPTS / "install-desktop.sh"
    data_home = Path(env["XDG_DATA_HOME"])

    failed = _run(installer, env, "--launcher-only")
    assert failed.returncode != 0

    marker = data_home / "zebra-print/.managed-install"
    desktop_file = data_home / "applications/zebra-print.desktop"
    assert not marker.exists()
    assert not desktop_file.exists()

    (bin_dir / "desktop-file-validate").unlink()
    user_entry = "[Desktop Entry]\nName=Created after failure\nType=Application\nExec=/bin/true\n"
    desktop_file.write_text(user_entry, encoding="utf-8")
    removal = _run(installer, env, "--remove")
    assert removal.returncode == 0, removal.stderr
    assert desktop_file.read_text(encoding="utf-8") == user_entry


def test_desktop_exec_escapes_paths_and_ignores_relative_xdg_data_home(tmp_path):
    env, trace = _commands(tmp_path)
    installer = SCRIPTS / "install-desktop.sh"
    path_chars = "data & 50% `label` $tag \"quoted\" \\tail"
    data_home = tmp_path / path_chars
    env["XDG_DATA_HOME"] = str(data_home)

    installed = _run(installer, env, "--launcher-only")
    assert installed.returncode == 0, installed.stderr
    desktop_file = data_home / "applications/zebra-print.desktop"
    assert desktop_file.is_file()
    validator_path = shutil.which("desktop-file-validate", path=env["PATH"])
    if validator_path:
        validator = subprocess.run(
            [validator_path, str(desktop_file)],
            text=True,
            capture_output=True,
            check=False,
        )
        assert validator.returncode == 0, validator.stdout + validator.stderr

    gio = shutil.which("gio", path=env["PATH"])
    if gio:
        launch = subprocess.run(
            [gio, "launch", str(desktop_file)],
            cwd=tmp_path,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
        )
        assert launch.returncode == 0, launch.stdout + launch.stderr
        assert "chromium --app=http://127.0.0.1:8765" in trace.read_text(encoding="utf-8")

    local_env = dict(env)
    local_env["XDG_DATA_HOME"] = "relative-data-home"
    local_env["HOME"] = str(tmp_path / "home fallback")
    fallback = Path(local_env["HOME"]) / ".local/share"
    result = _run(installer, local_env, "--launcher-only")
    assert result.returncode == 0, result.stderr
    assert (fallback / "applications/zebra-print.desktop").is_file()
    assert not (REPO_ROOT / "relative-data-home").exists()


def test_desktop_install_does_not_require_optional_system_validator(tmp_path):
    env, _ = _commands(tmp_path)
    bin_dir = Path(env["PATH"].split(":", 1)[0])
    for command in ("mkdir", "mktemp", "cp", "chmod", "mv", "sha256sum", "ln", "rm", "rmdir"):
        (bin_dir / command).symlink_to(f"/usr/bin/{command}")
    env["PATH"] = str(bin_dir)

    result = _run(SCRIPTS / "install-desktop.sh", env, "--launcher-only")

    assert result.returncode == 0, result.stdout + result.stderr
    desktop_file = Path(env["XDG_DATA_HOME"]) / "applications/zebra-print.desktop"
    assert desktop_file.is_file()


def test_install_checks_hash_tool_before_creating_targets(tmp_path):
    env, _ = _commands(tmp_path)
    env["PATH"] = env["PATH"].split(":", 1)[0]

    result = _run(SCRIPTS / "install-desktop.sh", env, "--launcher-only")

    assert result.returncode != 0
    assert "sha256sum" in result.stderr
    assert not Path(env["XDG_DATA_HOME"]).exists()
