"""Presigned upload URLs must use the bucket's regional endpoint.

A presigned PUT on the global endpoint for a bucket outside us-east-1 gets a
301 redirect from S3 with no CORS headers, so the browser upload fails with
"CORS Missing Allow Origin". `regionalize_s3_client` rebuilds the client in
the bucket's region, keeping the same credentials.
"""
from urllib.parse import urlparse

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

import shared_utils as su

BUCKET = "bathtubchassis"


def _client(region="us-east-1"):
    return boto3.client("s3", region_name=region, aws_access_key_id="AKIDEXAMPLE",
                        aws_secret_access_key="secret", aws_session_token="token")


def _with_head_bucket(client, region=None, status=200):
    """Stub HeadBucket on `client` to answer `status` with the region header."""
    headers = {"x-amz-bucket-region": region} if region else {}
    stubber = Stubber(client)
    if status == 200:
        stubber.add_response("head_bucket", {"ResponseMetadata": {"HTTPHeaders": headers,
                                                                  "HTTPStatusCode": 200}})
    else:
        stubber.add_client_error("head_bucket", service_error_code=str(status),
                                 http_status_code=status, response_meta={"HTTPHeaders": headers})
    stubber.activate()
    return stubber


def _presign_host(client):
    url = client.generate_presigned_url(
        "put_object", Params={"Bucket": BUCKET, "Key": "captures/a.png"}, ExpiresIn=60)
    return urlparse(url).netloc


def test_unpatched_client_signs_the_global_endpoint():
    # The bug: a default-region client names the global host for this bucket.
    assert _presign_host(_client()) == f"{BUCKET}.s3.amazonaws.com"


@pytest.mark.parametrize("status", [200, 301, 403])
def test_region_header_gives_regional_url(status):
    client = _client()
    _with_head_bucket(client, region="us-east-2", status=status)
    regional = su.regionalize_s3_client(client, BUCKET)
    assert regional is not client
    assert regional.meta.region_name == "us-east-2"
    assert _presign_host(regional) == f"{BUCKET}.s3.us-east-2.amazonaws.com"


def test_credentials_are_kept():
    client = _client()
    _with_head_bucket(client, region="us-east-2")
    regional = su.regionalize_s3_client(client, BUCKET)
    frozen = regional._request_signer._credentials.get_frozen_credentials()
    assert (frozen.access_key, frozen.secret_key, frozen.token) == ("AKIDEXAMPLE", "secret", "token")


def test_same_region_returns_client_unchanged():
    # Keeps wrappers and test seams around the caller's client intact.
    client = _client("us-east-2")
    _with_head_bucket(client, region="us-east-2")
    assert su.regionalize_s3_client(client, BUCKET) is client


def test_missing_header_returns_client_unchanged():
    client = _client()
    _with_head_bucket(client, region=None, status=404)
    assert su.regionalize_s3_client(client, BUCKET) is client


def test_any_failure_returns_client_unchanged():
    class Broken:
        def head_bucket(self, Bucket):
            raise RuntimeError("boom")

    broken = Broken()
    assert su.regionalize_s3_client(broken, BUCKET) is broken


def test_upload_routes_use_the_wrapper():
    import inspect
    import data_management as dm
    for handler in (dm.get_upload_url, dm.get_batch_upload_urls):
        assert "regionalize_s3_client(s3, bucket)" in inspect.getsource(handler)
