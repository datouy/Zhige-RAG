"""Ensure the configured S3-compatible bucket exists for deployment tests."""
from __future__ import annotations

import os
import sys

import boto3
from botocore.exceptions import ClientError


def main() -> int:
    bucket = os.getenv("RAW_STORAGE_S3_BUCKET", "").strip()
    if not bucket:
        print("RAW_STORAGE_S3_BUCKET is required", file=sys.stderr)
        return 2
    kwargs = {
        "endpoint_url": os.getenv("RAW_STORAGE_S3_ENDPOINT", "").strip() or None,
        "region_name": os.getenv("RAW_STORAGE_S3_REGION", "us-east-1"),
        "aws_access_key_id": os.getenv("RAW_STORAGE_S3_ACCESS_KEY", "").strip() or None,
        "aws_secret_access_key": os.getenv("RAW_STORAGE_S3_SECRET_KEY", "").strip() or None,
    }
    client = boto3.client("s3", **kwargs)
    try:
        client.head_bucket(Bucket=bucket)
    except ClientError as exc:
        code = str((getattr(exc, "response", {}) or {}).get("Error", {}).get("Code", ""))
        if code not in {"404", "NoSuchBucket", "NotFound"}:
            raise
        create_kwargs = {"Bucket": bucket}
        region = str(kwargs["region_name"] or "")
        if region and region != "us-east-1":
            create_kwargs["CreateBucketConfiguration"] = {
                "LocationConstraint": region
            }
        client.create_bucket(**create_kwargs)
    print(f"object storage bucket ready: {bucket}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
