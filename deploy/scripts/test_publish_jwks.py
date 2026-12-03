import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import publish_jwks


ISSUER = "https://issuer.example.invalid/tenant/"
DISCOVERY = ISSUER + ".well-known/openid-configuration"
JWKS_URI = "https://keys.example.invalid/jwks"


def encode(value, length):
    return base64.urlsafe_b64encode(value.to_bytes(length, "big")).decode("ascii").rstrip("=")


def rsa_key(kid="rsa"):
    return {"kty": "RSA", "kid": kid, "n": encode(2**2048 - 159, 256), "e": "AQAB"}


def ec_key():
    return {"kty": "EC", "kid": "ec", "crv": "P-256",
            "x": encode(0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296, 32),
            "y": encode(0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5, 32)}


class PublisherTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.snapshot = self.directory / "jwks.json"

    def publish(self, *keys, refreshed_at):
        documents = [{"issuer": ISSUER, "jwks_uri": JWKS_URI}, {"keys": list(keys)}]
        with patch.object(publish_jwks, "fetch_json", side_effect=documents) as fetch:
            with patch.object(publish_jwks.time, "time", return_value=refreshed_at):
                publish_jwks.publish_snapshot(ISSUER, self.directory)
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [DISCOVERY, JWKS_URI])
        self.assertEqual(list(self.directory.iterdir()), [self.snapshot])
        return json.loads(self.snapshot.read_bytes())

    def test_usable_public_keys_only(self):
        rsa = dict(rsa_key(), d="private", x5c=["certificate"])
        ec = dict(ec_key(), key_ops=["verify"])
        snapshot = self.publish(rsa, ec, {"kty": "oct", "kid": "skipped"}, refreshed_at=100)
        self.assertEqual(snapshot, {"keys": [dict(rsa_key(), alg="RS256", use="sig"),
                                            dict(ec_key(), alg="ES256", use="sig")], "refreshed_at": 100})

    def test_same_keys_renew_and_rotation_retires_key(self):
        first = self.publish(rsa_key(), refreshed_at=100)
        unchanged = self.publish(rsa_key(), refreshed_at=200)
        rotated = self.publish(rsa_key("next"), refreshed_at=300)
        self.assertEqual(unchanged, dict(first, refreshed_at=200))
        self.assertEqual([entry["kid"] for entry in rotated["keys"]], ["next"])

    def test_invalid_keys_preserve_snapshot(self):
        self.snapshot.write_bytes(b"existing")
        rejected = [[], [dict(rsa_key(), e="Ag")], [rsa_key(), rsa_key()],
                    [dict(ec_key(), y=encode(1, 32))], [dict(rsa_key(), n="AAAA")]]
        for entries in rejected:
            with self.subTest(entries=entries):
                with self.assertRaises(ValueError):
                    self.publish(*entries, refreshed_at=200)
                self.assertEqual(self.snapshot.read_bytes(), b"existing")

    def test_discovery_must_match_and_use_https(self):
        for metadata in [{"issuer": ISSUER.rstrip("/"), "jwks_uri": JWKS_URI},
                         {"issuer": ISSUER, "jwks_uri": "http://keys.example.invalid/jwks"}]:
            with self.subTest(metadata=metadata):
                with patch.object(publish_jwks, "fetch_json", return_value=metadata) as fetch:
                    with self.assertRaises(ValueError):
                        publish_jwks.publish_snapshot(ISSUER, self.directory)
                fetch.assert_called_once_with(DISCOVERY)
                self.assertFalse(self.snapshot.exists())

    def test_fetch_failure_preserves_snapshot(self):
        self.snapshot.write_bytes(b"existing")
        with patch.object(publish_jwks, "fetch_json", side_effect=ValueError("provider failed")):
            with self.assertRaises(ValueError):
                publish_jwks.publish_snapshot(ISSUER, self.directory)
        self.assertEqual(self.snapshot.read_bytes(), b"existing")

    def test_failed_replace_removes_temporary_file(self):
        self.snapshot.write_bytes(b"existing")
        with patch.object(Path, "replace", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                self.publish(rsa_key(), refreshed_at=200)
        self.assertEqual(self.snapshot.read_bytes(), b"existing")
        self.assertEqual(list(self.directory.iterdir()), [self.snapshot])

    def test_fetch_rejects_redirect_and_oversized_or_ambiguous_json(self):
        with patch.object(publish_jwks.request, "build_opener") as build_opener:
            opener = build_opener.return_value
            opener.open.side_effect = HTTPError(JWKS_URI, 302, "found", {}, None)
            with self.assertRaisesRegex(ValueError, "HTTP 302"):
                publish_jwks.fetch_json(JWKS_URI)
            self.assertIsNone(build_opener.call_args.args[0].redirect_request(None, None, None, None, None, None))
            opener.open.side_effect = None
            response = Mock(status=200)
            opener.open.return_value.__enter__.return_value = response
            for body, message in [(b" " * (publish_jwks.MAX_BYTES + 1), "size limit"),
                                  (b'{"keys":[],"keys":[]}', "duplicate JSON member")]:
                with self.subTest(message=message):
                    response.read.return_value = body
                    with self.assertRaisesRegex(ValueError, message):
                        publish_jwks.fetch_json(JWKS_URI)
                    response.read.assert_called_with(publish_jwks.MAX_BYTES + 1)


if __name__ == "__main__":
    unittest.main()
