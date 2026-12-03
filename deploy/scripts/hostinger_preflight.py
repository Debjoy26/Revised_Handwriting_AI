"""Read-only checks for the private Hostinger VPS staging configuration."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
import sys


DEPLOY = Path(__file__).resolve().parents[1]
MODEL_MANIFEST = DEPLOY.parent / "models" / "checksums.sha256"
MODELS = {"det.onnx", "det.yml", "rec.onnx", "rec.yml"}


def docker(*args):
    return subprocess.run(["docker", *args], cwd=DEPLOY, check=True, stdout=subprocess.PIPE, text=True).stdout


def require_digest(image, name):
    if not re.fullmatch(r"[^\s@<>]+@sha256:[0-9a-f]{64}", image) or ".invalid/" in image:
        raise ValueError(f"{name} must reference the reviewed registry manifest digest")


def verify_models(directory, manifest):
    if not directory.is_dir():
        raise ValueError("model bind source must be an existing directory")
    if (directory / "checksums.sha256").read_bytes() != manifest.read_bytes():
        raise ValueError("mounted model manifest differs from the checked-in manifest")
    entries = re.findall(r"(?m)^([0-9a-f]{64})[ \t]+\*?(\S+)$", manifest.read_text(encoding="utf-8"))
    expected = {name: digest for digest, name in entries}
    if expected.keys() != MODELS:
        raise ValueError("checked-in model manifest does not list exactly the four expected files")
    for name, digest in expected.items():
        with (directory / name).open("rb") as model:
            if hashlib.file_digest(model, "sha256").hexdigest() != digest:
                raise ValueError(f"model checksum mismatch: {name}")


def verify_token(path):
    token_stat = path.stat()
    mode = stat.S_IMODE(token_stat.st_mode)
    private_parent = stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    if not stat.S_ISREG(token_stat.st_mode) or not (
            (mode == 0o444 and private_parent) or (token_stat.st_uid == 10001 and mode == 0o400)):
        raise ValueError("token must be a regular file: mode 0444 in a 0700 directory, or uid 10001 and mode 0400")
    with path.open("rb") as token_file:
        data = token_file.read(4097)
    if len(data) > 4096 or not re.fullmatch(rb"[!-~]{24,}\r?\n?", data):
        raise ValueError("token file must contain one printable-ASCII token of at least 24 characters")


def verify_config(config, manifest=MODEL_MANIFEST):
    services = config["services"]
    api, proxy = services["api"], services["proxy"]
    require_digest(api["image"], "OCR_API_IMAGE")
    require_digest(proxy["image"], "PROXY_IMAGE")
    environment = api["environment"]
    if api.get("ports") or api.get("build") or environment.get("NBAI_AUTH_MODE") != "staging-token" or environment.get("NBAI_STAGING") != "1":
        raise ValueError("expected prebuilt, private staging API with no published API ports")
    hostname = proxy["environment"]["NBAI_DOMAIN"]
    if not re.fullmatch(r"(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}", hostname) or hostname.lower().endswith((".invalid", ".localhost", ".test", ".example")):
        raise ValueError("NBAI_DOMAIN must be a real DNS hostname, not a URL or placeholder")
    email = proxy["environment"]["ACME_EMAIL"]
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) or email.lower().endswith(".invalid"):
        raise ValueError("ACME_EMAIL must be a real certificate contact address")
    mounts = [mount for mount in api["volumes"] if mount.get("target") == "/models"]
    if len(mounts) != 1 or mounts[0]["type"] != "bind" or not mounts[0].get("read_only"):
        raise ValueError("expected one read-only model bind mount")
    verify_models(Path(mounts[0]["source"]), manifest)
    verify_token(Path(config["secrets"]["nbai_api_token"]["file"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("env_file", nargs="?", type=Path, default=DEPLOY / ".env.staging")
    args = parser.parse_args()
    try:
        engine = docker("info", "--format", "{{.OSType}}/{{.Architecture}}").strip()
        if engine not in {"linux/x86_64", "linux/amd64"}:
            raise ValueError("expected a Linux x86-64 Docker engine")
        rendered = docker("compose", "-p", "nbai-hostinger-staging", "-f", "compose.yaml", "-f", "compose.staging.yaml",
                          "--env-file", str(args.env_file.resolve()), "config", "--format", "json")
        verify_config(json.loads(rendered))
    except (KeyError, OSError, subprocess.CalledProcessError, ValueError) as exc:
        print(f"Hostinger staging preflight failed: {exc}", file=sys.stderr)
        return 1
    print("Hostinger staging preflight passed. Verify DNS, TLS ports and tester restrictions before starting.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
