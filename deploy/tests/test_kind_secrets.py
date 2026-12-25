"""The files ``just kind-secrets`` writes, and the check of ``just kind-deploy``."""

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

from slm_kube import kind_secrets

DEPLOY = Path(__file__).resolve().parents[1]


def _read(directory: Path) -> dict[str, str]:
    return {f.name: f.read_text(encoding="utf-8") for f in directory.iterdir()}


def test_each_users_password_is_stored_in_the_acl_file_as_its_sha_256(
    tmp_path: Path,
) -> None:
    kind_secrets.write(tmp_path)
    files = _read(tmp_path)
    users = {line.split()[1]: line.split() for line in files["users.acl"].splitlines()}
    assert set(users) == {"default", "api", "worker", "keda", "probe", "inspect"}
    assert users["default"] == ["user", "default", "off"]
    for user in ("api", "worker", "keda", "probe", "inspect"):
        password = files[f"{user}.password"]
        assert len(password) >= 32
        assert password == password.strip()
        assert f"#{hashlib.sha256(password.encode()).hexdigest()}" in users[user]
        assert password not in files["users.acl"]
    assert files["api-redis.url"] == (
        f"redis://api:{files['api.password']}@valkey:6379/0"
    )
    assert files["worker-redis.url"] == (
        f"redis://worker:{files['worker.password']}@valkey:6379/0"
    )
    assert files["keda.username"] == "keda"


def test_writing_again_keeps_the_passwords(tmp_path: Path) -> None:
    kind_secrets.write(tmp_path)
    first = _read(tmp_path)
    (tmp_path / "users.acl").write_text("stale", encoding="utf-8")
    assert kind_secrets.problem(tmp_path)
    kind_secrets.write(tmp_path)
    assert _read(tmp_path) == first
    assert kind_secrets.problem(tmp_path) is None


def test_the_passwords_differ(tmp_path: Path) -> None:
    kind_secrets.write(tmp_path)
    passwords = [f.read_text() for f in tmp_path.glob("*.password")]
    assert len(set(passwords)) == len(passwords) == 5


def test_kind_deploy_without_the_files_names_kind_secrets(tmp_path: Path) -> None:
    copy = tmp_path / "deploy"
    shutil.copytree(
        DEPLOY,
        copy,
        ignore=shutil.ignore_patterns(
            "*.password", "users.acl", "*.url", "*.username", "__pycache__"
        ),
    )
    ran = subprocess.run(
        [sys.executable, "-m", "slm_kube", "deploy"],
        cwd=copy,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert ran.returncode != 0
    assert "just kind-secrets" in ran.stderr
