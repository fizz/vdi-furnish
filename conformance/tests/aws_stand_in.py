"""A stand-in for the few AWS calls that the playbooks make. It listens on this computer only."""

import base64
import hashlib
import http.server
import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


# The leading zero checks that nothing reads an account id as a number.
ACCOUNT = "012345678901"
OTHER_ACCOUNT = "999999999999"
REGION = "us-west-2"
INSTALLERS = f"vdi-furnish-installers-{ACCOUNT}-{REGION}-an"
TRANSFER = f"vdi-furnish-transfer-{ACCOUNT}-{REGION}-an"

NOT_SET = {
    "publicAccessBlock": "NoSuchPublicAccessBlockConfiguration",
    "encryption": "ServerSideEncryptionConfigurationNotFoundError",
    "ownershipControls": "OwnershipControlsNotFoundError",
    "lifecycle": "NoSuchLifecycleConfiguration",
}
IDENTITY = f"""<GetCallerIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">
<GetCallerIdentityResult><Account>{ACCOUNT}</Account><Arn>arn:aws:iam::{ACCOUNT}:user/test</Arn>
<UserId>test</UserId></GetCallerIdentityResult></GetCallerIdentityResponse>"""
INSTANCES = f"""<DescribeInstancesResponse xmlns="http://ec2.amazonaws.com/doc/2016-11-15/"><reservationSet><item>
<reservationId>r-1</reservationId><ownerId>{ACCOUNT}</ownerId><instancesSet><item><instanceId>i-0abc</instanceId>
<instanceState><code>16</code><name>running</name></instanceState>
<placement><availabilityZone>{REGION}b</availabilityZone></placement>
</item></instancesSet></item></reservationSet></DescribeInstancesResponse>"""


class Aws:
    def __init__(self, test):
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        os.chmod(self.root, 0o755)
        self.owners, self.settings, self.checksums, self.source = {}, {}, {}, {}
        self.calls, self.without_owner = [], []
        self.seen_late = set()  # buckets that the first HEAD does not find
        aws = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def answer(self, code, body=b"", **headers):
                body = body.encode() if isinstance(body, str) else body
                self.send_response(code)
                for name, value in headers.items():
                    self.send_header(name.replace("_", "-"), value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def refuse(self, code, name):
                self.answer(code, f"<Error><Code>{name}</Code><Message>{name}</Message></Error>")

            def handle_call(self):
                sent = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                link = urlsplit(self.path)
                if self.command == "POST":
                    return self.answer(200, INSTANCES if b"DescribeInstances" in sent else IDENTITY)
                if link.path.startswith("/source/"):
                    found = aws.source.get(link.path.removeprefix("/source/"))
                    return self.answer(200, found) if found is not None else self.answer(404)
                bucket, _, key = link.path.lstrip("/").partition("/")
                setting = next((name for name in NOT_SET if name in parse_qs(link.query, True)), None)
                creating = self.command == "PUT" and not key and not setting
                aws.calls.append((self.command, bucket, key or setting))
                owner = self.headers.get("x-amz-expected-bucket-owner")
                if owner is None and not creating:
                    aws.without_owner.append((self.command, self.path))
                if creating:
                    if self.headers.get("x-amz-bucket-namespace") != "account-regional":
                        return self.refuse(400, "InvalidBucketNamespace")
                    if bucket in aws.owners:
                        return self.refuse(409, "BucketAlreadyOwnedByYou")
                    aws.add_bucket(bucket)
                    return self.answer(200)
                if self.command == "HEAD" and bucket in aws.seen_late:
                    aws.seen_late.remove(bucket)
                    return self.refuse(404, "NoSuchBucket")
                if bucket not in aws.owners:
                    return self.refuse(404, "NoSuchBucket")
                if aws.owners[bucket] != ACCOUNT or owner != ACCOUNT:
                    return self.refuse(403, "AccessDenied")
                if setting:
                    if self.command == "PUT":
                        aws.settings[bucket, setting] = sent.decode()
                    elif (bucket, setting) not in aws.settings:
                        return self.refuse(404, NOT_SET[setting])
                    return self.answer(200, aws.settings[bucket, setting])
                if not key:
                    return self.answer(200)
                path = aws.root / bucket / key
                if self.command == "PUT":
                    checksum = self.headers.get("x-amz-checksum-sha256")
                    if checksum != base64.b64encode(hashlib.sha256(sent).digest()).decode():
                        return self.refuse(400, "BadDigest")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(sent)
                    aws.checksums[bucket, key] = checksum
                    return self.answer(200)
                if not path.is_file():
                    return self.refuse(404, "NoSuchKey")
                self.answer(200, path.read_bytes(), x_amz_checksum_sha256=aws.checksums[bucket, key])

            do_GET = do_HEAD = do_PUT = do_POST = handle_call

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)

    def add_bucket(self, name, owner=ACCOUNT):
        self.owners[name] = owner
        (self.root / name).mkdir(exist_ok=True)

    def objects(self, bucket):
        folder = self.root / bucket
        return sorted(str(path.relative_to(folder)) for path in folder.rglob("*") if path.is_file())

    def run(self, root, *command, **variables):
        """Run a command that can reach this stand-in and no real AWS account."""
        return subprocess.run(
            command, capture_output=True, text=True, timeout=900,
            env={
                **{name: value for name, value in os.environ.items() if not name.startswith("AWS_")},
                "ANSIBLE_LOCAL_TEMP": str(root / "local"),
                "ANSIBLE_NOCOLOR": "1",
                "AWS_ACCESS_KEY_ID": "not-a-real-key",
                "AWS_SECRET_ACCESS_KEY": "not-a-real-secret",
                "AWS_CONFIG_FILE": os.devnull,
                "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
                "AWS_ENDPOINT_URL": self.url,
                "AWS_REGION": REGION,
                "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES",
                "no_proxy": "*",
                **variables,
            },
        )
