"""
Data Management Lambda for Edge CV Portal
Handles S3 bucket creation, folder management, and file uploads
Supports both same-account and cross-account data storage
"""
import json
import os
import logging
import re
from typing import Dict, Any, Optional, List
from datetime import datetime
import boto3
from botocore.exceptions import ClientError

# Import shared utilities
import sys
sys.path.append('/opt/python')
from shared_utils import (
    create_response, get_user_from_event, log_audit_event,
    check_user_access, validate_required_fields, get_usecase,
    get_s3_client_for_bucket, assert_bucket_allowed, allowed_s3_buckets,
    audit_bucket_allowed, regionalize_s3_client,
    BucketConfigError, bucket_config_error_response,
    # portal-authorization-and-iam-scoping (design I1, I5): the account
    # grammar of the data-account triple, the Attach_Step, the deployed
    # Data_Plane_Scoping and the registration remedies list_buckets offers.
    validate_account_id, validate_role_arn, attach_bucket, data_plane_scoping,
    REGISTRATION_REMEDY_ENABLE_ABAC, REGISTRATION_REMEDY_CROSS_ACCOUNT,
    REGISTRATION_REMEDY_REDEPLOY,
)

# Configure logging
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Bucket CORS for browser uploads lives in the shared layer so every presigned-PUT
# route configures a bucket the same way (detector-checkpoint-import task 5.2).
from s3_cors import ensure_bucket_cors  # noqa: E402

# AWS clients
dynamodb = boto3.resource('dynamodb')
sts = boto3.client('sts')

# Environment variables
USECASES_TABLE = os.environ.get('USECASES_TABLE')


def get_data_account_credentials(usecase: Dict) -> Optional[Dict]:
    """
    Get credentials for the data account.
    For single-account setups: Returns None (use default Lambda credentials)
    For multi-account setups: Assumes the data_account_role_arn
    """
    # Check if separate data account is configured
    data_role_arn = usecase.get('data_account_role_arn')
    
    if not data_role_arn:
        # Single-account setup - use default Lambda credentials
        logger.info(f"Single-account setup detected. Using Lambda execution role credentials")
        return None
    
    # Separate data account - assume the data account role
    external_id = usecase.get('data_account_external_id')
    if not external_id:
        raise ValueError(
            "data_account_external_id is required when using a separate Data Account. "
            "Please update the UseCase configuration with the external ID."
        )
    
    session_name = f"data-mgmt-{int(datetime.utcnow().timestamp())}"[:64]
    
    try:
        # Build assume role params
        assume_params = {
            'RoleArn': data_role_arn,
            'RoleSessionName': session_name,
            'DurationSeconds': 3600
        }
        
        # Only include ExternalId if it's set (some roles don't require it)
        if external_id:
            assume_params['ExternalId'] = external_id
            
        response = sts.assume_role(**assume_params)
        return response['Credentials']
    except ClientError as e:
        logger.error(f"Error assuming role {data_role_arn}: {str(e)}")
        logger.error(f"External ID provided: {'Yes' if external_id else 'No'}")
        raise


def get_data_bucket(usecase: Dict) -> str:
    """Get the data bucket name from usecase config."""
    return usecase.get('data_s3_bucket') or usecase.get('s3_bucket')


def create_s3_client(credentials: Dict = None) -> boto3.client:
    """Create S3 client with assumed credentials or default credentials."""
    if credentials:
        return boto3.client(
            's3',
            aws_access_key_id=credentials['AccessKeyId'],
            aws_secret_access_key=credentials['SecretAccessKey'],
            aws_session_token=credentials['SessionToken']
        )
    else:
        # Use default credentials (single-account setup)
        return boto3.client('s3')


def is_valid_bucket_name(name: str) -> bool:
    """Validate S3 bucket name according to AWS rules."""
    # Must be 3-63 characters
    if len(name) < 3 or len(name) > 63:
        return False
    
    # Must start and end with letter or number
    if not re.match(r'^[a-z0-9]', name) or not re.search(r'[a-z0-9]$', name):
        return False
    
    # Can only contain lowercase letters, numbers, hyphens, and periods
    if not re.match(r'^[a-z0-9][a-z0-9.\-]*[a-z0-9]$', name):
        return False
    
    # Cannot contain consecutive periods or hyphens
    if '..' in name or '--' in name:
        return False
    
    # Cannot be formatted as IP address
    if re.match(r'^\d+\.\d+\.\d+\.\d+$', name):
        return False
    
    return True


def handler(event: Dict, context: Any) -> Dict:
    """Main Lambda handler for data management operations."""
    try:
        http_method = event.get('httpMethod')
        path = event.get('path', '')
        
        # Handle CORS preflight requests
        if http_method == 'OPTIONS':
            return {
                'statusCode': 200,
                'headers': {
                    'Access-Control-Allow-Origin': '*',
                    'Access-Control-Allow-Headers': 'Content-Type,Authorization,X-Amz-Date,X-Api-Key,X-Amz-Security-Token',
                    'Access-Control-Allow-Methods': 'GET,POST,PUT,DELETE,OPTIONS',
                    'Access-Control-Max-Age': '86400'
                },
                'body': ''
            }
        
        # Route requests
        if '/buckets' in path:
            if http_method == 'GET':
                return list_buckets(event)
            elif http_method == 'POST':
                return create_bucket(event)
        elif '/folders' in path:
            if http_method == 'GET':
                return list_folders(event)
            elif http_method == 'POST':
                return create_folder(event)
        elif '/upload-url' in path and http_method == 'POST':
            return get_upload_url(event)
        elif '/batch-upload-urls' in path and http_method == 'POST':
            return get_batch_upload_urls(event)
        elif '/configure' in path and http_method == 'POST':
            return configure_data_account(event)
        
        return create_response(404, {'error': 'Not found'})
        
    except Exception as e:
        logger.error(f"Handler error: {str(e)}")
        return create_response(500, {'error': 'Internal server error'})



def _is_access_denied(error: ClientError) -> bool:
    response = getattr(error, 'response', None) or {}
    code = str((response.get('Error') or {}).get('Code') or '')
    status = (response.get('ResponseMetadata') or {}).get('HTTPStatusCode')
    return code in ('AccessDenied', '403') or status == 403


def _listing_remedy(bucket: str, *, assumed_role: bool) -> str:
    """The remedy list_buckets reports for a tagged bucket whose
    GetBucketLocation was denied (portal-authorization-and-iam-scoping,
    design I5). With an assumed role the bucket's own account decides
    (DDAPortalAccessRole's tag condition applies once ABAC is on there);
    on the execution role under 'tag-objects-only' the bucket-level grant
    names the deployed allowlist, so the portal must be redeployed; under
    'tag' the bucket's ABAC is off."""
    if assumed_role:
        return REGISTRATION_REMEDY_CROSS_ACCOUNT.format(bucket=bucket)
    if data_plane_scoping() == 'tag-objects-only':
        return REGISTRATION_REMEDY_REDEPLOY
    return REGISTRATION_REMEDY_ENABLE_ABAC.format(bucket=bucket)


def list_buckets(event: Dict) -> Dict:
    """
    List S3 buckets in the data account that have the dda-portal:managed tag.
    GET /api/v1/usecases/{usecase_id}/data/buckets
    
    Only returns buckets tagged with dda-portal:managed=true
    """
    try:
        user = get_user_from_event(event)
        user_id = user['user_id']
        
        # Get usecase_id from path
        path_params = event.get('pathParameters', {}) or {}
        usecase_id = path_params.get('id') or path_params.get('usecase_id')
        
        if not usecase_id:
            return create_response(400, {'error': 'usecase_id is required'})
        
        # Check access
        if not check_user_access(user_id, usecase_id, user_info=user):
            return create_response(403, {'error': 'Access denied'})
        
        # Get usecase details
        usecase = get_usecase(usecase_id)
        
        # Determine which account we're querying
        # Priority: data_account_id (if separate data account) → account_id (usecase account)
        data_role_arn = usecase.get('data_account_role_arn')
        if data_role_arn:
            # Separate data account is configured
            target_account = usecase.get('data_account_id', data_role_arn.split(':')[4])
            logger.info(f"Querying Data Account {target_account} using data_account_role_arn")
        else:
            # No separate data account - use the usecase account
            target_account = usecase.get('account_id', 'unknown')
            logger.info(f"No data_account_role_arn configured, using UseCase Account {target_account}")
        
        # Get credentials and create resource tagging client
        credentials = get_data_account_credentials(usecase)
        
        # Use Resource Groups Tagging API to find tagged buckets
        if credentials:
            # Multi-account setup - use assumed role credentials
            tagging_client = boto3.client(
                'resourcegroupstaggingapi',
                aws_access_key_id=credentials['AccessKeyId'],
                aws_secret_access_key=credentials['SecretAccessKey'],
                aws_session_token=credentials['SessionToken']
            )
            s3 = create_s3_client(credentials)
        else:
            # Single-account setup - use Lambda execution role credentials
            tagging_client = boto3.client('resourcegroupstaggingapi')
            s3 = boto3.client('s3')
        
        # The use case's configured buckets (s3_bucket, data_s3_bucket and the
        # additional list): each listed bucket says whether it is already
        # allowed for this use case and whether the portal created it.
        allowed_names = allowed_s3_buckets(usecase)
        
        # Find buckets with dda-portal:managed tag
        buckets = []
        paginator = tagging_client.get_paginator('get_resources')
        
        for page in paginator.paginate(
            TagFilters=[
                {
                    'Key': 'dda-portal:managed',
                    'Values': ['true']
                }
            ],
            ResourceTypeFilters=['s3:bucket']
        ):
            for resource in page.get('ResourceTagMappingList', []):
                # ARN format: arn:aws:s3:::bucket-name
                arn = resource['ResourceARN']
                bucket_name = arn.split(':::')[-1]
                
                # Get bucket tags for additional info
                tags = {tag['Key']: tag['Value'] for tag in resource.get('Tags', [])}
                entry = {
                    'name': bucket_name,
                    'tags': tags,
                    'allowed': bucket_name in allowed_names,
                    'portal_created': tags.get('dda-portal:created-by') == 'portal',
                }
                try:
                    # Get bucket location
                    location = s3.get_bucket_location(Bucket=bucket_name)
                    entry['region'] = location.get('LocationConstraint') or 'us-east-1'
                except ClientError as e:
                    logger.warning(f"Could not get details for bucket {bucket_name}: {str(e)}")
                    # Still include the bucket but with limited info
                    entry['region'] = 'unknown'
                    if _is_access_denied(e):
                        # GetBucketLocation is tag-conditioned: a denied
                        # tagged bucket is reported, with its remedy, rather
                        # than failing the listing (design I5).
                        entry['abac_enabled'] = False
                        entry['remedy'] = _listing_remedy(bucket_name, assumed_role=bool(credentials))
                buckets.append(entry)
        
        # Also include the configured data bucket if it exists
        current_bucket = get_data_bucket(usecase)
        if current_bucket:
            # Check if it's already in the list
            bucket_names = [b['name'] for b in buckets]
            if current_bucket not in bucket_names:
                try:
                    location = s3.get_bucket_location(Bucket=current_bucket)
                    region = location.get('LocationConstraint') or 'us-east-1'
                    buckets.insert(0, {
                        'name': current_bucket,
                        'region': region,
                        'tags': {},
                        'is_configured': True,
                        'allowed': current_bucket in allowed_names,
                        'portal_created': False
                    })
                except ClientError:
                    pass
        
        log_audit_event(
            user_id, 'list_buckets', 'data_management', usecase_id,
            'success', {'bucket_count': len(buckets), 'target_account': target_account}
        )
        
        return create_response(200, {
            'buckets': buckets,
            'current_data_bucket': current_bucket,
            'target_account': target_account,
            'has_data_account_role': bool(data_role_arn),
            'message': (
                f"Showing {len(buckets)} bucket(s). To make another bucket visible, tag it "
                f"dda-portal:managed=true with the S3 Control TagResource API "
                f"(aws s3control tag-resource --account-id ACCOUNT_ID "
                f"--resource-arn arn:aws:s3:::BUCKET --tags Key=dda-portal:managed,Value=true); "
                f"a visible bucket that is not yet allowed for this use case can be allowed "
                f"with the Allow action (Additional S3 buckets)."
            )
        })
        
    except ClientError as e:
        logger.error(f"AWS error listing buckets: {str(e)}")
        return create_response(500, {'error': f"Failed to list buckets: {str(e)}"})
    except Exception as e:
        logger.error(f"Error listing buckets: {str(e)}")
        return create_response(500, {'error': 'Failed to list buckets'})



def create_bucket(event: Dict) -> Dict:
    """
    Create a new S3 bucket in the data account.
    POST /api/v1/usecases/{usecase_id}/data/buckets
    
    NOTE: This endpoint is disabled. Buckets must be created before UseCase onboarding
    and tagged with dda-portal:managed=true to be visible in the portal.
    """
    return create_response(400, {
        'error': 'Bucket creation via portal is not supported. Please create the bucket in AWS Console before onboarding the UseCase, then tag it with dda-portal:managed=true.',
        'instructions': [
            '1. Create bucket in AWS Console: aws s3 mb s3://your-bucket-name',
            '2. Tag the bucket with the S3 Control TagResource API: aws s3control tag-resource '
            '--account-id ACCOUNT_ID --resource-arn arn:aws:s3:::BUCKET '
            '--tags Key=dda-portal:managed,Value=true (for a bucket without ABAC, the '
            'alternative is aws s3api put-bucket-tagging --bucket BUCKET '
            '--tagging \'TagSet=[{Key=dda-portal:managed,Value=true}]\')',
            '3. The bucket will appear in the portal after tagging'
        ]
    })


def list_folders(event: Dict) -> Dict:
    """
    List folders and files in a bucket prefix.
    GET /api/v1/usecases/{usecase_id}/data/folders?bucket={bucket}&prefix={prefix}
    """
    try:
        user = get_user_from_event(event)
        user_id = user['user_id']
        
        # Get usecase_id from path
        path_params = event.get('pathParameters', {}) or {}
        usecase_id = path_params.get('id') or path_params.get('usecase_id')
        
        if not usecase_id:
            return create_response(400, {'error': 'usecase_id is required'})
        
        # Check access
        if not check_user_access(user_id, usecase_id, user_info=user):
            return create_response(403, {'error': 'Access denied'})
        
        # Get query parameters
        query_params = event.get('queryStringParameters', {}) or {}
        bucket = query_params.get('bucket')
        prefix = query_params.get('prefix', '')
        
        # Get usecase details
        usecase = get_usecase(usecase_id)
        
        # Use default bucket if not specified
        if not bucket:
            bucket = get_data_bucket(usecase)
        
        if not bucket:
            return create_response(400, {'error': 'bucket is required'})
        
        # Bind the bucket to the use case's configured buckets before any
        # credential step; the client then follows the bucket (use-case
        # bucket configuration, design §3). BucketConfigError -> 400 below.
        assert_bucket_allowed(usecase, bucket, 'data-list-folders', actor=user, event=event)
        
        # Ensure prefix ends with / if not empty
        if prefix and not prefix.endswith('/'):
            prefix += '/'
        
        # S3 client for the bucket (Data Account role for data_s3_bucket on a
        # separate-Data-Account use case, the use case's role otherwise)
        s3 = get_s3_client_for_bucket(usecase, bucket, 'data-list-folders')
        
        # List objects with delimiter to get folders
        response = s3.list_objects_v2(
            Bucket=bucket,
            Prefix=prefix,
            Delimiter='/'
        )
        
        folders = []
        files = []
        
        # Get folders (common prefixes)
        for cp in response.get('CommonPrefixes', []):
            folder_path = cp['Prefix']
            folder_name = folder_path[len(prefix):].rstrip('/')
            folders.append({
                'name': folder_name,
                'path': folder_path
            })
        
        # Get files (contents)
        for obj in response.get('Contents', []):
            key = obj['Key']
            # Skip the prefix itself (folder marker)
            if key == prefix:
                continue
            
            filename = key[len(prefix):]
            # Skip if it's a subfolder marker
            if '/' in filename:
                continue
            
            files.append({
                'name': filename,
                'key': key,
                'size': obj['Size'],
                'last_modified': obj['LastModified'].isoformat()
            })
        
        return create_response(200, {
            'bucket': bucket,
            'prefix': prefix,
            'folders': folders,
            'files': files,
            'is_truncated': response.get('IsTruncated', False)
        })
        
    except BucketConfigError as e:
        return bucket_config_error_response(e)
    except ClientError as e:
        logger.error(f"AWS error listing folders: {str(e)}")
        return create_response(500, {'error': f"Failed to list folders: {str(e)}"})
    except Exception as e:
        logger.error(f"Error listing folders: {str(e)}")
        return create_response(500, {'error': 'Failed to list folders'})



def create_folder(event: Dict) -> Dict:
    """
    Create a new folder in the bucket.
    POST /api/v1/usecases/{usecase_id}/data/folders
    """
    try:
        user = get_user_from_event(event)
        user_id = user['user_id']
        
        # Get usecase_id from path
        path_params = event.get('pathParameters', {}) or {}
        usecase_id = path_params.get('id') or path_params.get('usecase_id')
        
        if not usecase_id:
            return create_response(400, {'error': 'usecase_id is required'})
        
        # Check access
        if not check_user_access(user_id, usecase_id, 'DataScientist', user_info=user):
            return create_response(403, {'error': 'Insufficient permissions'})
        
        # Parse request body
        body = json.loads(event.get('body', '{}'))
        
        bucket = body.get('bucket')
        folder_path = body.get('folder_path')
        
        # Get usecase details
        usecase = get_usecase(usecase_id)
        
        # Use default bucket if not specified
        if not bucket:
            bucket = get_data_bucket(usecase)
        
        if not bucket or not folder_path:
            return create_response(400, {'error': 'bucket and folder_path are required'})
        
        # Bind the bucket before any credential step (design §3)
        assert_bucket_allowed(usecase, bucket, 'data-create-folder', actor=user, event=event)
        
        # Ensure folder path ends with /
        if not folder_path.endswith('/'):
            folder_path += '/'
        
        # S3 client for the bucket (the credential path follows the bucket)
        s3 = get_s3_client_for_bucket(usecase, bucket, 'data-create-folder')
        
        # Create folder (empty object with trailing /)
        s3.put_object(Bucket=bucket, Key=folder_path, Body='')
        
        log_audit_event(
            user_id, 'create_folder', 'data_management', usecase_id,
            'success', {'bucket': bucket, 'folder_path': folder_path}
        )
        
        return create_response(201, {
            'bucket': bucket,
            'folder_path': folder_path,
            'created': True
        })
        
    except BucketConfigError as e:
        return bucket_config_error_response(e)
    except ClientError as e:
        logger.error(f"AWS error creating folder: {str(e)}")
        return create_response(500, {'error': f"Failed to create folder: {str(e)}"})
    except Exception as e:
        logger.error(f"Error creating folder: {str(e)}")
        return create_response(500, {'error': 'Failed to create folder'})



def get_upload_url(event: Dict) -> Dict:
    """
    Get a presigned URL for uploading a file.
    POST /api/v1/usecases/{usecase_id}/data/upload-url
    """
    try:
        user = get_user_from_event(event)
        user_id = user['user_id']
        
        # Get usecase_id from path
        path_params = event.get('pathParameters', {}) or {}
        usecase_id = path_params.get('id') or path_params.get('usecase_id')
        
        if not usecase_id:
            return create_response(400, {'error': 'usecase_id is required'})
        
        # Check access
        if not check_user_access(user_id, usecase_id, 'DataScientist', user_info=user):
            return create_response(403, {'error': 'Insufficient permissions'})
        
        # Parse request body
        body = json.loads(event.get('body', '{}'))
        
        bucket = body.get('bucket')
        key = body.get('key')
        content_type = body.get('content_type', 'application/octet-stream')
        expires_in = body.get('expires_in', 3600)  # Default 1 hour
        
        # Get usecase details
        usecase = get_usecase(usecase_id)
        
        # Use default bucket if not specified
        if not bucket:
            bucket = get_data_bucket(usecase)
        
        if not bucket or not key:
            return create_response(400, {'error': 'bucket and key are required'})
        
        # Bind the bucket before any credential step (design §3)
        assert_bucket_allowed(usecase, bucket, 'data-upload-url', actor=user, event=event)
        
        # S3 client for the bucket (the credential path follows the bucket)
        s3 = get_s3_client_for_bucket(usecase, bucket, 'data-upload-url')
        # Browser PUTs need the regional endpoint (no CORS on S3's redirect)
        s3 = regionalize_s3_client(s3, bucket)
        
        # Ensure bucket has CORS configured for browser uploads
        ensure_bucket_cors(s3, bucket)
        
        # Generate presigned URL for PUT
        upload_url = s3.generate_presigned_url(
            'put_object',
            Params={
                'Bucket': bucket,
                'Key': key,
                'ContentType': content_type
            },
            ExpiresIn=expires_in
        )
        
        return create_response(200, {
            'upload_url': upload_url,
            'bucket': bucket,
            'key': key,
            'expires_in': expires_in
        })
        
    except BucketConfigError as e:
        return bucket_config_error_response(e)
    except ClientError as e:
        logger.error(f"AWS error generating upload URL: {str(e)}")
        return create_response(500, {'error': f"Failed to generate upload URL: {str(e)}"})
    except Exception as e:
        logger.error(f"Error generating upload URL: {str(e)}")
        return create_response(500, {'error': 'Failed to generate upload URL'})



def get_batch_upload_urls(event: Dict) -> Dict:
    """
    Get presigned URLs for uploading multiple files.
    POST /api/v1/usecases/{usecase_id}/data/batch-upload-urls
    """
    try:
        user = get_user_from_event(event)
        user_id = user['user_id']
        
        # Get usecase_id from path
        path_params = event.get('pathParameters', {}) or {}
        usecase_id = path_params.get('id') or path_params.get('usecase_id')
        
        if not usecase_id:
            return create_response(400, {'error': 'usecase_id is required'})
        
        # Check access
        if not check_user_access(user_id, usecase_id, 'DataScientist', user_info=user):
            return create_response(403, {'error': 'Insufficient permissions'})
        
        # Parse request body
        body = json.loads(event.get('body', '{}'))
        
        bucket = body.get('bucket')
        prefix = body.get('prefix', '')
        files = body.get('files', [])
        expires_in = body.get('expires_in', 3600)
        
        # Get usecase details
        usecase = get_usecase(usecase_id)
        
        # Use default bucket if not specified
        if not bucket:
            bucket = get_data_bucket(usecase)
        
        if not bucket or not files:
            return create_response(400, {'error': 'bucket and files are required'})
        
        # Limit batch size
        if len(files) > 100:
            return create_response(400, {'error': 'Maximum 100 files per batch'})
        
        # Bind the bucket before any credential step (design §3)
        assert_bucket_allowed(usecase, bucket, 'data-batch-upload-urls', actor=user, event=event)
        
        # Ensure prefix ends with / if not empty
        if prefix and not prefix.endswith('/'):
            prefix += '/'
        
        # S3 client for the bucket (the credential path follows the bucket)
        s3 = get_s3_client_for_bucket(usecase, bucket, 'data-batch-upload-urls')
        # Browser PUTs need the regional endpoint (no CORS on S3's redirect)
        s3 = regionalize_s3_client(s3, bucket)
        
        # Ensure bucket has CORS configured for browser uploads
        ensure_bucket_cors(s3, bucket)
        
        # Generate presigned URLs for each file
        uploads = []
        for file_info in files:
            filename = file_info.get('filename')
            content_type = file_info.get('content_type', 'application/octet-stream')
            
            if not filename:
                continue
            
            key = f"{prefix}{filename}"
            
            try:
                upload_url = s3.generate_presigned_url(
                    'put_object',
                    Params={
                        'Bucket': bucket,
                        'Key': key,
                        'ContentType': content_type
                    },
                    ExpiresIn=expires_in
                )
                
                uploads.append({
                    'filename': filename,
                    'key': key,
                    'upload_url': upload_url,
                    'content_type': content_type
                })
            except Exception as e:
                logger.warning(f"Failed to generate URL for {filename}: {str(e)}")
                uploads.append({
                    'filename': filename,
                    'error': str(e)
                })
        
        log_audit_event(
            user_id, 'batch_upload_urls', 'data_management', usecase_id,
            'success', {'bucket': bucket, 'file_count': len(uploads)}
        )
        
        return create_response(200, {
            'bucket': bucket,
            'prefix': prefix,
            'uploads': uploads,
            'expires_in': expires_in
        })
        
    except BucketConfigError as e:
        return bucket_config_error_response(e)
    except ClientError as e:
        logger.error(f"AWS error generating batch upload URLs: {str(e)}")
        return create_response(500, {'error': f"Failed to generate upload URLs: {str(e)}"})
    except Exception as e:
        logger.error(f"Error generating batch upload URLs: {str(e)}")
        return create_response(500, {'error': 'Failed to generate upload URLs'})



def _is_clear(value) -> bool:
    """A Clear of the data bucket (design §5.3 step 4): None, '' or
    whitespace-only; absent, None and '' compare equal for change detection."""
    return value is None or (isinstance(value, str) and not value.strip())


DATA_ACCOUNT_FIELDS = ('data_account_id', 'data_account_role_arn', 'data_account_external_id')
DATA_ACCESS_ROLE_NAME = 'DDAPortalDataAccessRole'


def _data_account_triple_refusal(record: Dict, body: Dict):
    """(error_code, message) when a body touching the data-account triple
    leaves it malformed, else None (portal-authorization-and-iam-scoping,
    Requirement 3.1: the same grammar as POST /usecases, on the body merged
    over the stored record).

    A separate data account (an id other than the use case's own account)
    needs a twelve-digit id and exactly its DDAPortalDataAccessRole; a role
    ARN or an external id with no data account id anywhere is refused. A
    data account id equal to the use case's account names no separate data
    account and gets no grammar, as on creation. No STS call.
    """
    if not any(field in body for field in DATA_ACCOUNT_FIELDS):
        return None
    merged = {field: (body[field] if field in body else record.get(field))
              for field in DATA_ACCOUNT_FIELDS}
    data_account_id = merged['data_account_id']
    if _is_clear(data_account_id):
        if not _is_clear(merged['data_account_role_arn']) or \
                not _is_clear(merged['data_account_external_id']):
            return 'INVALID_ACCOUNT_ID', 'supply data_account_id for the data account role'
        return None
    if data_account_id == record.get('account_id'):
        return None
    if not validate_account_id(data_account_id):
        return 'INVALID_ACCOUNT_ID', 'data_account_id must be a twelve-digit AWS account id'
    role_arn = merged['data_account_role_arn']
    if _is_clear(role_arn):
        return 'INVALID_ROLE_ARN', 'supply data_account_role_arn for the separate data account'
    if not validate_role_arn(role_arn, data_account_id, role_name=DATA_ACCESS_ROLE_NAME):
        return ('INVALID_ROLE_ARN',
                f'data_account_role_arn must be arn:aws:iam::{data_account_id}:role/{DATA_ACCESS_ROLE_NAME}')
    return None


def configure_data_account(event: Dict) -> Dict:
    """
    Configure data account settings for a usecase.
    POST /api/v1/usecases/{usecase_id}/data/configure
    """
    try:
        user = get_user_from_event(event)
        user_id = user['user_id']
        
        # Get usecase_id from path
        path_params = event.get('pathParameters', {}) or {}
        usecase_id = path_params.get('id') or path_params.get('usecase_id')
        
        if not usecase_id:
            return create_response(400, {'error': 'usecase_id is required'})
        
        # Check access (require UseCaseAdmin or higher)
        if not check_user_access(user_id, usecase_id, 'UseCaseAdmin', user_info=user):
            return create_response(403, {'error': 'Insufficient permissions'})
        
        # Parse request body
        body = json.loads(event.get('body', '{}'))
        
        # Update usecase with data account settings
        table = dynamodb.Table(USECASES_TABLE)
        timestamp = int(datetime.utcnow().timestamp() * 1000)
        
        # Optional data account fields
        data_fields = [
            'data_account_id',
            'data_account_role_arn', 
            'data_account_external_id',
            'data_s3_bucket'
        ]
        
        # Use-case bucket configuration (design §5.6): the route follows the
        # same rules as PUT /usecases/{id} — the record must exist, and a
        # changed data bucket (a Clear — None / '' / whitespace — is stored as
        # today and never probed) must be Eligible and Unclaimed before the
        # write; the probe uses the role fields as they will be after it.
        record = table.get_item(Key={'usecase_id': usecase_id}).get('Item')
        if record is None:
            return create_response(404, {'error': 'Use case not found',
                                         'error_code': 'usecase_not_found'})
        # The data-account triple's grammar, before the bucket attach and the
        # write (portal-authorization-and-iam-scoping, Requirement 3.1).
        grammar_error = _data_account_triple_refusal(record, body)
        if grammar_error:
            code, message = grammar_error
            logger.warning(f"Data account grammar refused ({code}): {message}")
            return create_response(400, {'error': message, 'error_code': code})
        effective = dict(record)
        effective.update({field: body[field] for field in data_fields if field in body})
        new_bucket = body.get('data_s3_bucket')
        bucket_changed = (
            'data_s3_bucket' in body and not _is_clear(new_bucket)
            and new_bucket != (None if _is_clear(record.get('data_s3_bucket'))
                               else record.get('data_s3_bucket')))
        # The Attach_Step (design I5): the sibling's validator, then ABAC on a
        # tagged portal-account data bucket and its reachability reported.
        attached = None
        if bucket_changed:
            try:
                attached = attach_bucket(
                    target_usecase_id=usecase_id, usecase_like=effective, bucket=new_bucket,
                    user=user, event=event, purpose='configure-data-s3-bucket', retry=False,
                    source='configure_data_account')
            except BucketConfigError as e:
                return bucket_config_error_response(e)
        
        update_expr = "SET updated_at = :updated"
        expr_values = {':updated': timestamp}
        
        for field in data_fields:
            if field in body:
                update_expr += f", {field} = :{field}"
                expr_values[f":{field}"] = body[field]
        
        try:
            table.update_item(
                Key={'usecase_id': usecase_id},
                UpdateExpression=update_expr,
                ExpressionAttributeValues=expr_values,
                ConditionExpression='attribute_exists(usecase_id)'
            )
        except ClientError as e:
            if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
                raise
            return create_response(404, {'error': 'Use case not found',
                                         'error_code': 'usecase_not_found'})
        
        details = {'updated_fields': list(body.keys())}
        if bucket_changed:
            details['bucket'] = new_bucket
        log_audit_event(
            user_id, 'configure_data_account', 'data_management', usecase_id,
            'success', details
        )
        if bucket_changed:
            audit_bucket_allowed(user, usecase_id, new_bucket, 'data_s3_bucket',
                                 'configure', attached.eligibility, event)
        
        return create_response(200, {
            'message': 'Data account configuration updated',
            'usecase_id': usecase_id,
            # The Registration_Report of the bucket this request attached.
            'registration': {new_bucket: attached.report()} if bucket_changed else {},
        })
        
    except ClientError as e:
        logger.error(f"AWS error configuring data account: {str(e)}")
        return create_response(500, {'error': f"Failed to configure data account: {str(e)}"})
    except Exception as e:
        logger.error(f"Error configuring data account: {str(e)}")
        return create_response(500, {'error': 'Failed to configure data account'})
