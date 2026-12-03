import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import hostinger_preflight


class HostingerPreflightTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.models = self.root / "models"
        self.models.mkdir()
        checksums = []
        for name in sorted(hostinger_preflight.MODELS):
            data = name.encode()
            (self.models / name).write_bytes(data)
            checksums.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
        self.manifest = self.root / "manifest"
        self.manifest.write_bytes("".join(checksums).encode())
        (self.models / "checksums.sha256").write_bytes(self.manifest.read_bytes())
        self.token = self.root / "token"
        self.api = {"image": "registry.example.org/nbai@sha256:" + "a" * 64,
                    "environment": {"NBAI_STAGING": "1", "NBAI_AUTH_MODE": "staging-token"},
                    "volumes": [{"type": "bind", "target": "/models", "source": str(self.models), "read_only": True}]}
        self.proxy = {"image": "docker.io/library/caddy@sha256:" + "b" * 64,
                      "environment": {"NBAI_DOMAIN": "ocr.example.org", "ACME_EMAIL": "ops@example.org"}}
        self.config = {"services": {"api": self.api, "proxy": self.proxy},
                       "secrets": {"nbai_api_token": {"file": str(self.token)}}}

    def test_reads_models_and_uses_rendered_token_path(self):
        with patch.object(hostinger_preflight, "verify_token") as verify_token:
            hostinger_preflight.verify_config(self.config, self.manifest)
        verify_token.assert_called_once_with(self.token)

    def test_bad_digest_and_public_api_port_are_rejected(self):
        image = self.api["image"]
        self.api["image"] = "registry.example.org/nbai:latest"
        with self.assertRaisesRegex(ValueError, "manifest digest"):
            hostinger_preflight.verify_config(self.config, self.manifest)
        self.api["image"] = image
        self.api["ports"] = [{"target": 8080, "published": "8080"}]
        with self.assertRaisesRegex(ValueError, "no published API ports"):
            hostinger_preflight.verify_config(self.config, self.manifest)

    def test_model_tampering_and_untrusted_manifest_are_rejected(self):
        (self.models / "det.onnx").write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "model checksum mismatch: det.onnx"):
            hostinger_preflight.verify_config(self.config, self.manifest)
        (self.models / "checksums.sha256").write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "manifest differs"):
            hostinger_preflight.verify_config(self.config, self.manifest)

    def test_placeholder_domain_is_rejected(self):
        self.proxy["environment"]["NBAI_DOMAIN"] = "ocr.example.invalid"
        with self.assertRaisesRegex(ValueError, "real DNS hostname"):
            hostinger_preflight.verify_config(self.config, self.manifest)


if __name__ == "__main__":
    unittest.main()
