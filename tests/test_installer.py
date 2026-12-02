"""install.sh writes the settings file nobody has to edit, and a fresh install
leads to "create your account" instead of a key in a log."""

import asyncio
import os
import shutil
import stat
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from routers import auth as auth_router

REPO = Path(__file__).resolve().parent.parent
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")


@pytest.fixture
def checkout(tmp_path):
    """A directory that looks like a checkout to the installer — no containers involved."""
    shutil.copy(REPO / "install.sh", tmp_path / "install.sh")
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    return tmp_path


def run_env_only(checkout):
    return subprocess.run([BASH, "install.sh", "--env-only"], cwd=checkout,
                          capture_output=True, text=True, timeout=60)


def read_env(checkout) -> dict:
    out = {}
    for line in (checkout / ".env").read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            out[key] = value
    return out


def test_fresh_install_gets_generated_secrets_and_a_private_file(checkout):
    result = run_env_only(checkout)
    assert result.returncode == 0, result.stderr
    env = read_env(checkout)
    for key in ("AGENT_SERVICE_TOKEN", "BUZZOWL_SECRET_KEY", "SEARXNG_SECRET"):
        assert len(env[key]) == 64 and set(env[key]) <= set("0123456789abcdef")
    assert len({env["AGENT_SERVICE_TOKEN"], env["BUZZOWL_SECRET_KEY"], env["SEARXNG_SECRET"]}) == 3
    assert env["CAMOFOX_ARCH"] in ("aarch64", "x86_64") and env["CAMOFOX_BUILD_ARCH"] in ("arm64", "x86_64")
    assert stat.S_IMODE(os.stat(checkout / ".env").st_mode) == 0o600      # nobody else on the machine reads it
    assert (checkout / "data").is_dir()
    # no secret is echoed to the terminal, and no admin password is invented
    for secret in (env["AGENT_SERVICE_TOKEN"], env["BUZZOWL_SECRET_KEY"]):
        assert secret not in result.stdout + result.stderr
    assert "ADMIN_PASSWORD" not in env


def test_running_it_again_changes_nothing(checkout):
    run_env_only(checkout)
    before = (checkout / ".env").read_text()
    result = run_env_only(checkout)
    assert result.returncode == 0 and (checkout / ".env").read_text() == before
    assert "Kept your existing .env" in result.stdout


def test_existing_values_and_other_lines_are_kept(checkout):
    (checkout / ".env").write_text(
        "# my notes\nAGENT_SERVICE_TOKEN=\nOPENROUTER_API_KEY=sk-or-keep=me\nBUZZOWL_SECRET_KEY=\nSEARXNG_SECRET=mine\n")
    assert run_env_only(checkout).returncode == 0
    env = read_env(checkout)
    assert len(env["AGENT_SERVICE_TOKEN"]) == 64                  # blank → filled
    assert len(env["BUZZOWL_SECRET_KEY"]) == 64                   # nothing was encrypted yet → safe to create
    assert env["SEARXNG_SECRET"] == "mine" and env["OPENROUTER_API_KEY"] == "sk-or-keep=me"
    assert "# my notes" in (checkout / ".env").read_text()


def test_an_install_already_running_without_a_secret_key_does_not_get_one(checkout):
    # its saved API keys are encrypted with a key derived from the service token;
    # a new BUZZOWL_SECRET_KEY would make every one of them unreadable
    (checkout / ".env").write_text("AGENT_SERVICE_TOKEN=" + "a" * 64 + "\n")
    result = run_env_only(checkout)
    assert result.returncode == 0
    env = read_env(checkout)
    assert env["AGENT_SERVICE_TOKEN"] == "a" * 64
    assert not env.get("BUZZOWL_SECRET_KEY")
    assert "leaving it that way" in result.stderr


def test_unknown_option_is_refused(checkout):
    result = subprocess.run([BASH, "install.sh", "--frobnicate"], cwd=checkout, capture_output=True, text=True)
    assert result.returncode != 0 and "unknown option" in result.stderr
    assert not (checkout / ".env").exists()


def test_help_names_the_commands(checkout):
    result = subprocess.run([BASH, "install.sh", "--help"], cwd=checkout, capture_output=True, text=True)
    assert result.returncode == 0
    for word in ("stop", "status", "link", "--no-browser"):
        assert word in result.stdout


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_piped_from_the_web_it_downloads_a_checkout_and_continues_there(tmp_path):
    # `curl …/install.sh | bash`: there is no checkout yet, so the script fetches one
    origin = tmp_path / "origin"
    origin.mkdir()
    shutil.copy(REPO / "install.sh", origin / "install.sh")
    (origin / "docker-compose.yml").write_text("services: {}\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main"]
    subprocess.run(git + ["init", "-q"], cwd=origin, check=True)
    subprocess.run(git + ["add", "."], cwd=origin, check=True)
    subprocess.run(git + ["commit", "-qm", "x"], cwd=origin, check=True)

    target = tmp_path / "elsewhere" / "buzzowl"
    workdir = tmp_path / "home"
    workdir.mkdir()
    env = {**os.environ, "BUZZOWL_REPO_URL": origin.as_uri(), "BUZZOWL_DIR": str(target)}
    result = subprocess.run([BASH, "-s", "--", "--env-only"], input=(REPO / "install.sh").read_text(),
                            cwd=workdir, env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert (target / "docker-compose.yml").exists()
    assert len(read_env(target)["AGENT_SERVICE_TOKEN"]) == 64
    assert not (workdir / ".env").exists()                    # nothing is written where the user happened to stand


# -- the server side of a first run ----------------------------------------------

def test_signup_status_says_when_no_account_exists_yet():
    with (patch.object(auth_router, "DB_AVAILABLE", True),
          patch.object(auth_router.db_module, "list_orgs", AsyncMock(return_value=[]))):
        out = asyncio.run(auth_router.signup_status())
    assert out["first_run"] is True and out["single_org_slug"] is None


def test_signup_status_is_not_first_run_once_a_workspace_exists():
    with (patch.object(auth_router, "DB_AVAILABLE", True),
          patch.object(auth_router.db_module, "list_orgs", AsyncMock(return_value=[{"id": 1, "slug": "acme"}]))):
        out = asyncio.run(auth_router.signup_status())
    assert out["first_run"] is False and out["single_org_slug"] == "acme"


def test_login_page_understands_the_setup_link():
    html = (REPO / "static" / "login.html").read_text()
    assert "setup=([^&]+)" in html and "showFirstAccountForm" in html
    assert "history.replaceState(null, '', location.pathname)" in html     # the key leaves the address bar


# -- Windows: install.ps1 and install.cmd ------------------------------------------
#
# Windows PowerShell itself is not available on the Linux CI runner; PowerShell 7
# (pwsh) is, and runs the same script. The files' form is checked everywhere.

PWSH = shutil.which("pwsh")
needs_pwsh = pytest.mark.skipif(PWSH is None, reason="PowerShell (pwsh) not available")


@pytest.fixture
def win_checkout(tmp_path):
    shutil.copy(REPO / "install.ps1", tmp_path / "install.ps1")
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    return tmp_path


def run_ps_env_only(checkout):
    return subprocess.run([PWSH, "-NoProfile", "-File", "install.ps1", "-EnvOnly"], cwd=checkout,
                          capture_output=True, text=True, timeout=180)


def test_windows_scripts_are_plain_ascii_without_a_byte_order_mark():
    # Windows PowerShell 5.1 reads a file without a BOM as ANSI: one typographic
    # dash or quote in the script would turn into garbage, or a syntax error.
    for name in ("install.ps1", "install.cmd"):
        raw = (REPO / name).read_bytes()
        assert raw[:3] != b"\xef\xbb\xbf", name
        assert all(byte < 128 for byte in raw), f"{name} contains a non-ASCII character"


def test_powershell_script_avoids_syntax_windows_powershell_does_not_have():
    code = "\n".join(line for line in (REPO / "install.ps1").read_text().splitlines()
                     if not line.lstrip().startswith("#"))
    for newer_only in (" ?? ", " ? $", "&& ", "|| ", "$IsWindows", "-AsHashtable", "ConvertFrom-Json -Depth"):
        assert newer_only not in code, f"PowerShell 7-only syntax: {newer_only!r}"


def test_double_click_wrapper_has_windows_line_endings_and_only_starts_the_script():
    raw = (REPO / "install.cmd").read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n") > 5              # cmd.exe misreads LF-only batch files
    text = raw.decode()
    assert '-File "%~dp0install.ps1" %*' in text and "pause" in text
    assert "http" not in text.lower()                              # downloads nothing itself


def test_gitattributes_keeps_container_scripts_on_unix_line_endings():
    rules = (REPO / ".gitattributes").read_text()
    assert "*.sh            text eol=lf" in rules                 # the server container dies on CRLF
    assert "*.cmd           text eol=crlf" in rules
    assert b"\r" not in (REPO / "docker-entrypoint.sh").read_bytes()


def test_both_installers_generate_the_same_settings():
    sh, ps = (REPO / "install.sh").read_text(), (REPO / "install.ps1").read_text()
    for key in ("AGENT_SERVICE_TOKEN", "BUZZOWL_SECRET_KEY", "SEARXNG_SECRET", "CAMOFOX_ARCH", "CAMOFOX_BUILD_ARCH"):
        assert key in sh and key in ps
    key_query = ("SELECT reg_key FROM registration_keys WHERE used_at IS NULL "
                 "AND (expires_at IS NULL OR expires_at > NOW()) ORDER BY id LIMIT 1")
    assert key_query in sh and key_query in ps


@needs_pwsh
def test_windows_fresh_install_gets_generated_secrets(win_checkout):
    result = run_ps_env_only(win_checkout)
    assert result.returncode == 0, result.stdout + result.stderr
    raw = (win_checkout / ".env").read_bytes()
    assert raw[:3] != b"\xef\xbb\xbf" and b"\r" not in raw         # a BOM would become part of the first name
    env = read_env(win_checkout)
    for key in ("AGENT_SERVICE_TOKEN", "BUZZOWL_SECRET_KEY", "SEARXNG_SECRET"):
        assert len(env[key]) == 64 and set(env[key]) <= set("0123456789abcdef")
        assert env[key] not in result.stdout + result.stderr
    assert len({env["AGENT_SERVICE_TOKEN"], env["BUZZOWL_SECRET_KEY"], env["SEARXNG_SECRET"]}) == 3
    assert env["CAMOFOX_ARCH"] in ("aarch64", "x86_64") and "ADMIN_PASSWORD" not in env
    assert (win_checkout / "data").is_dir()


@needs_pwsh
def test_windows_running_it_again_changes_nothing(win_checkout):
    run_ps_env_only(win_checkout)
    before = (win_checkout / ".env").read_bytes()
    result = run_ps_env_only(win_checkout)
    assert result.returncode == 0 and (win_checkout / ".env").read_bytes() == before


@needs_pwsh
def test_windows_keeps_existing_values_and_repairs_line_endings(win_checkout):
    (win_checkout / ".env").write_bytes(
        b"# my notes\r\nAGENT_SERVICE_TOKEN=\r\nOPENROUTER_API_KEY=sk-or-keep=me\r\nSEARXNG_SECRET=mine\r\n")
    (win_checkout / "docker-entrypoint.sh").write_bytes(b"#!/bin/sh\r\necho hi\r\n")
    result = run_ps_env_only(win_checkout)
    assert result.returncode == 0, result.stdout + result.stderr
    env = read_env(win_checkout)
    assert len(env["AGENT_SERVICE_TOKEN"]) == 64 and len(env["BUZZOWL_SECRET_KEY"]) == 64
    assert env["SEARXNG_SECRET"] == "mine" and env["OPENROUTER_API_KEY"] == "sk-or-keep=me"
    assert "# my notes" in (win_checkout / ".env").read_text()
    assert (win_checkout / "docker-entrypoint.sh").read_bytes() == b"#!/bin/sh\necho hi\n"


@needs_pwsh
def test_windows_does_not_add_a_secret_key_to_a_running_install(win_checkout):
    (win_checkout / ".env").write_text("AGENT_SERVICE_TOKEN=" + "a" * 64 + "\n")
    result = run_ps_env_only(win_checkout)
    assert result.returncode == 0
    env = read_env(win_checkout)
    assert env["AGENT_SERVICE_TOKEN"] == "a" * 64 and not env.get("BUZZOWL_SECRET_KEY")
    assert "leaving it that way" in result.stdout


# -- a server on the internet: --domain, the HTTPS front, copying a checkout -------

def run_installer(checkout, *args):
    return subprocess.run([BASH, "install.sh", "--env-only", *args], cwd=checkout,
                          capture_output=True, text=True, timeout=60)


def test_domain_switches_https_on_and_is_remembered(checkout):
    result = run_installer(checkout, "--domain", "Buzzowl.Example.com")
    assert result.returncode == 0, result.stderr
    env = read_env(checkout)
    assert env["BUZZOWL_DOMAIN"] == "buzzowl.example.com"
    assert env["COMPOSE_FILE"] == "docker-compose.yml:docker-compose.https.yml"
    token = env["AGENT_SERVICE_TOKEN"]

    assert run_installer(checkout).returncode == 0             # a later plain start keeps it
    env = read_env(checkout)
    assert env["BUZZOWL_DOMAIN"] == "buzzowl.example.com" and env["AGENT_SERVICE_TOKEN"] == token

    assert run_installer(checkout, "--domain=other.example.org").returncode == 0
    assert read_env(checkout)["BUZZOWL_DOMAIN"] == "other.example.org"
    assert (checkout / ".env").read_text().count("BUZZOWL_DOMAIN=") == 1


def test_domain_off_goes_back_to_local_only(checkout):
    run_installer(checkout, "--domain", "buzzowl.example.com")
    result = run_installer(checkout, "--domain", "off")
    assert result.returncode == 0
    env = read_env(checkout)
    assert "BUZZOWL_DOMAIN" not in env and "COMPOSE_FILE" not in env
    assert len(env["AGENT_SERVICE_TOKEN"]) == 64               # the secrets are untouched


@pytest.mark.parametrize("bad", ["https://buzzowl.example.com", "buzzowl.example.com/app", "203.0.113.10",
                                 "2001:db8::1", "no-dots", "a b.example.com", "-x.example.com", "x.example.com;id"])
def test_domain_must_be_a_bare_name(checkout, bad):
    result = run_installer(checkout, "--domain", bad)
    assert result.returncode != 0
    assert "BUZZOWL_DOMAIN" not in ((checkout / ".env").read_text() if (checkout / ".env").exists() else "")


def test_https_front_never_publishes_the_app_port_itself():
    import yaml
    base = yaml.safe_load((REPO / "docker-compose.yml").read_text())
    https = yaml.safe_load((REPO / "docker-compose.https.yml").read_text())
    # the app's own port stays on loopback; only the proxy's 80/443 face the internet
    assert base["services"]["server"]["ports"] == ["${BUZZOWL_BIND:-127.0.0.1}:8000:8000"]
    published = https["services"]["server"]["ports"]
    assert all(":80" in p or ":443" in p for p in published) and not any("8000" in p for p in published)
    caddy = https["services"]["caddy"]
    assert caddy["network_mode"] == "service:server"           # the app sees the proxy as 127.0.0.1
    assert "ports" not in caddy
    assert "FORWARDED_ALLOW_IPS" not in str(https)             # trust is not widened for it
    caddyfile = (REPO / "docker" / "caddy" / "Caddyfile").read_text()
    assert "reverse_proxy 127.0.0.1:8000" in caddyfile and "admin off" in caddyfile


@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not available")
def test_copying_a_checkout_to_a_server_leaves_secrets_and_data_behind(tmp_path):
    source, server = tmp_path / "src", tmp_path / "server"
    (source / "data" / "raw").mkdir(parents=True)
    (source / "scripts").mkdir()
    (source / ".git").mkdir()
    for name, text in ((".env", "AGENT_SERVICE_TOKEN=local-secret"), (".env.example", "x"), ("install.sh", "x"),
                       ("config.local.yaml", "secret: 1"), ("data/raw/meeting.txt", "client talk"),
                       (".git/config", "x"), ("server.py", "x")):
        (source / name).write_text(text)
    shutil.copy(REPO / "scripts" / "deploy-exclude.txt", source / "scripts" / "deploy-exclude.txt")
    server.mkdir()
    (server / ".env").write_text("AGENT_SERVICE_TOKEN=server-secret")     # what the server generated itself
    (server / "data").mkdir()
    (server / "data" / "upload.bin").write_text("server data")
    (server / "old-file.py").write_text("gone in this version")

    # the same rsync call scripts/deploy-to-server.sh makes, to a local folder
    script = (REPO / "scripts" / "deploy-to-server.sh").read_text()
    assert "--filter='protect /.env' --filter='protect /data/'" in script and "--exclude-from=" in script
    subprocess.run(["rsync", "-a", "--delete", f"--exclude-from={source / 'scripts' / 'deploy-exclude.txt'}",
                    "--filter=protect /.env", "--filter=protect /data/", "--filter=protect /config.local.yaml",
                    f"{source}/", f"{server}/"], check=True)

    assert (server / "install.sh").exists() and (server / ".env.example").exists()
    assert (server / ".env").read_text() == "AGENT_SERVICE_TOKEN=server-secret"   # not replaced by the laptop's
    assert (server / "data" / "upload.bin").exists() and not (server / "data" / "raw").exists()
    assert not (server / "config.local.yaml").exists() and not (server / ".git").exists()
    assert not (server / "old-file.py").exists()               # files removed from the code are removed there too
