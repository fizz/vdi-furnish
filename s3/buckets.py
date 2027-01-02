#!/usr/bin/env python
"""The two S3 buckets: their names, their settings, and the files in them.

    buckets.py create transfer installers   create them if they are missing
    buckets.py check transfer ACCOUNT REGION
    buckets.py stock FOLDER                 copy the listed installers from FOLDER
    buckets.py links ACCOUNT REGION         make a one-hour link to each listed installer

`stock` and `links` read the list from standard input, as JSON. create and stock work in the
account and Region of your credentials. The playbooks run this on your computer.

AWS reserves names that end in -<account id>-<region>-an for that account. Every call also says which
account must own the bucket.
"""

import base64
import json
import os
import sys
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError


# AWS does not reserve names in Bahrain and the UAE.
NOT_RESERVED = ("me-south-1", "me-central-1")
CLOSED = dict.fromkeys(
    ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"), True
)
NO_ACLS = {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]}
ENCRYPTED = {"Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]}
EXPIRE = {
    "ID": "vdi-furnish-transfer",
    "Filter": {"Prefix": ""},
    "Status": "Enabled",
    "Expiration": {"Days": 1},
    "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1},
}


def bucket_name(purpose, account, region):
    return f"vdi-furnish-{purpose}-{account}-{region}-an"


def client(service, region):
    # The regional address, which an S3 gateway endpoint can route.
    regional = Config(
        signature_version="s3v4",
        s3={"addressing_style": "virtual", "us_east_1_regional_endpoint": "regional"},
    )
    return boto3.client(service, region_name=region, config=regional if service == "s3" else None)


def here():
    """The account and Region of the credentials on this computer."""
    region = (
        os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or boto3.Session().region_name
    )
    if not region:
        sys.exit("Set AWS_REGION to the Region of the workspace.")
    return client("sts", region).get_caller_identity()["Account"], region


def code(error):
    return error.response["ResponseMetadata"]["HTTPStatusCode"]


class Bucket:
    def __init__(self, purpose, account, region):
        if region in NOT_RESERVED:
            sys.exit(f"{region} does not have bucket names that are reserved for your account. Use another Region.")
        self.name = bucket_name(purpose, account, region)
        self.account, self.region = account, region
        self.s3 = client("s3", region)
        self.owned = {"Bucket": self.name, "ExpectedBucketOwner": account}

    def refuse(self):
        sys.exit(
            f"Your credentials cannot use {self.name}. It is a bucket of account {self.account}. "
            "Nothing was written to it."
        )

    def exists(self):
        try:
            self.s3.head_bucket(**self.owned)
        except ClientError as error:
            if code(error) == 404:
                return False
            if code(error) in (301, 400, 403):
                self.refuse()
            raise
        return True

    def must_exist(self, playbook):
        if not self.exists():
            sys.exit(f"{self.name} does not exist. Run {playbook} first.")

    def create(self):
        if self.exists():
            return False
        if "BucketNamespace" not in self.s3.meta.service_model.operation_model("CreateBucket").input_shape.members:
            sys.exit(f"boto3 {boto3.__version__} cannot create this kind of bucket. Install boto3 1.42.67 or newer.")
        where = {} if self.region == "us-east-1" else {"CreateBucketConfiguration": {"LocationConstraint": self.region}}
        try:
            self.s3.create_bucket(
                Bucket=self.name, BucketNamespace="account-regional", ObjectOwnership="BucketOwnerEnforced", **where
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "BucketAlreadyOwnedByYou":
                return False
            raise
        self.s3.get_waiter("bucket_exists").wait(**self.owned)
        return True

    def setting(self, call, field):
        """A setting of the bucket, or None if it has none."""
        try:
            return call(**self.owned).get(field)
        except ClientError as error:
            if code(error) == 404:
                return None
            raise

    def configure(self, expire):
        """Change only what differs. An encryption setting that is already there stays."""
        changed = False
        if self.setting(self.s3.get_public_access_block, "PublicAccessBlockConfiguration") != CLOSED:
            self.s3.put_public_access_block(**self.owned, PublicAccessBlockConfiguration=CLOSED)
            changed = True
        if self.setting(self.s3.get_bucket_ownership_controls, "OwnershipControls") != NO_ACLS:
            self.s3.put_bucket_ownership_controls(**self.owned, OwnershipControls=NO_ACLS)
            changed = True
        if not self.setting(self.s3.get_bucket_encryption, "ServerSideEncryptionConfiguration"):
            self.s3.put_bucket_encryption(**self.owned, ServerSideEncryptionConfiguration=ENCRYPTED)
            changed = True
        if expire:
            rules = self.setting(self.s3.get_bucket_lifecycle_configuration, "Rules") or []
            if EXPIRE not in rules:
                rules = [rule for rule in rules if rule.get("ID") != EXPIRE["ID"]] + [EXPIRE]
                self.s3.put_bucket_lifecycle_configuration(**self.owned, LifecycleConfiguration={"Rules": rules})
                changed = True
        return changed

    def checksum(self, key):
        """The SHA-256 that S3 has for an object, or None if there is no object."""
        try:
            found = self.s3.head_object(**self.owned, Key=key, ChecksumMode="ENABLED")
        except ClientError as error:
            if code(error) == 404:
                return None
            raise
        return found.get("ChecksumSHA256", "")

    def put(self, key, path, sha256):
        """S3 calculates the checksum too, and refuses a file that does not match."""
        expected = base64.b64encode(bytes.fromhex(sha256)).decode()
        if self.checksum(key) == expected:
            return False
        with open(path, "rb") as file:
            self.s3.put_object(**self.owned, Key=key, Body=file, ChecksumSHA256=expected)
        return True


def link(s3, bucket, key):
    # A link cannot name the expected owner: the workspace would have to send a header with it.
    return s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=3600)


def file_name(installer):
    return installer["url"].rsplit("/", 1)[1]


def object_key(installer):
    return f"installers/{installer['sha256']}/{file_name(installer)}"


def create(*purposes):
    changed = False
    names = []
    account, region = here()
    for purpose in purposes:
        bucket = Bucket(purpose, account, region)
        created = bucket.create()
        changed = bucket.configure(expire=purpose == "transfer") or created or changed
        names.append(bucket.name)
    return {"changed": changed, "buckets": names}


def check(purpose, account, region):
    Bucket(purpose, account, region).must_exist("buckets.yml")
    return {"changed": False}


def stock(folder):
    bucket = Bucket("installers", *here())
    bucket.must_exist("buckets.yml")
    copied = [
        file_name(installer)
        for installer in json.load(sys.stdin)
        if bucket.put(object_key(installer), Path(folder, installer["sha256"], file_name(installer)), installer["sha256"])
    ]
    return {"changed": bool(copied), "bucket": bucket.name, "copied": copied}


def links(account, region):
    bucket = Bucket("installers", account, region)
    bucket.must_exist("stock.yml")
    made = {}
    for installer in json.load(sys.stdin):
        if bucket.checksum(object_key(installer)) is None:
            sys.exit(f"{file_name(installer)} is not in {bucket.name}. Run stock.yml first, for this processor.")
        made[installer["url"]] = link(bucket.s3, bucket.name, object_key(installer))
    return {"changed": False, "links": made}


if __name__ == "__main__":
    action, *values = sys.argv[1:]
    try:
        print(json.dumps({"create": create, "check": check, "stock": stock, "links": links}[action](*values)))
    except (BotoCoreError, ClientError) as error:
        sys.exit(f"AWS: {error}")
